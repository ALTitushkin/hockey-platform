#!/usr/bin/env bash
# Executed on the VPS by ci-ssh.sh. The same lock covers checkout, images and Compose.
set -euo pipefail

fail() { echo "FAILED: $*" >&2; return 1; }

valid_operation() {
    local service=$1 selection=$2 image=$3 repo=$4
    if [[ "$selection" == false && -z "$image" ]]; then return 0; fi
    [[ "$selection" == true ]] || { fail "invalid selection for $service"; return 1; }
    if [[ "$DEPLOY_MODE" == manual ]]; then
        [[ "$image" =~ ^(previous|[0-9a-f]{40})$ ]]
    else
        [[ "$image" == "$repo@sha256:"* && "${image#"$repo@sha256:"}" =~ ^[0-9a-f]{64}$ ]]
    fi || fail "invalid image for $service"
}

# Results are grouped by component. The ref records the highest successful forward
# deploy, even when an operator temporarily switches the image by hand.
prepare() {
    local service=$1 repo=$2 tag=$3
    local -n candidate=$4
    [[ -n "$tag" ]] || return 0
    local ref="refs/hockey-deploy/$service" last revision
    if [[ "$DEPLOY_MODE" == forward ]]; then
        last=$(git rev-parse --verify --quiet "$ref" || true)
        if [[ -n "$last" && "$last" != "$DEPLOY_SHA" ]] &&
            git merge-base --is-ancestor "$DEPLOY_SHA" "$last"; then
            echo "SKIP: $service already deployed from newer revision $last"
            superseded=true
            return 0
        fi
        if [[ -n "$last" ]] && ! git merge-base --is-ancestor "$last" "$DEPLOY_SHA"; then
            fail "$service history diverged"
            return 1
        fi
    fi

    if [[ "$tag" == previous ]]; then
        candidate=$(docker image inspect -f '{{.Id}}' "$repo:previous" 2>/dev/null) ||
            { fail "$service has no previous working image"; return 1; }
        return 0
    fi

    if [[ -z "$registry_config" ]]; then
        : "${GHCR_USER:?}" "${GHCR_TOKEN:?}"
        registry_config=$(mktemp -d) || return 1
        export DOCKER_CONFIG="$registry_config"
        # A nonempty auth map makes Docker use this file instead of auto-selecting
        # the user's OS credential helper.
        printf '%s\n' '{"auths":{"ghcr.io":{}}}' > "$DOCKER_CONFIG/config.json" || return 1
        printf '%s\n' "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin >/dev/null || return 1
        unset GHCR_TOKEN
    fi
    local ref_image=$tag
    if [[ "$DEPLOY_MODE" == manual ]]; then ref_image="$repo:$tag"; fi
    docker pull -q "$ref_image" || { fail "cannot pull $service image"; return 1; }
    revision=$(docker image inspect -f '{{with index .Config.Labels "org.opencontainers.image.revision"}}{{.}}{{end}}' "$ref_image") || return 1
    if [[ "$DEPLOY_MODE" == forward && "$revision" != "$DEPLOY_SHA" ||
          "$DEPLOY_MODE" == manual && -n "$revision" && "$revision" != "$tag" ]]; then
        fail "$service image revision does not match"
        return 1
    fi
    local inspected_id
    inspected_id=$(docker image inspect -f '{{.Id}}' "$ref_image") || return 1
    tag_exit=0
    docker tag "$ref_image" "$repo:candidate" || { tag_exit=$?; return 1; }
    candidate=$inspected_id
    # A digest removal on the containerd store also untags aliases in this repo.
    # Explicit recovery pulls by SHA tag, which can be removed independently.
    if [[ "$DEPLOY_MODE" == manual ]]; then
        docker image rm "$ref_image" >/dev/null 2>&1 || true
    fi
}

report_failure() {
    local service=$1 repo=$2 stage=$3 tag_exit=$4 name=${5:-hockey-$1} marker=${6:-}
    local candidate id image status restarts started logs log_status marker_result=not-run
    candidate=$(docker image inspect -f '{{.Id}}' "$repo:candidate" 2>/dev/null) || candidate=unavailable
    if read -r id image status restarts started < <(docker inspect -f \
        '{{.Id}} {{.Image}} {{.State.Status}}:{{.State.ExitCode}}:{{.State.OOMKilled}} {{.RestartCount}} {{.State.StartedAt}}' \
        "$name" 2>/dev/null); then
        if [[ "$stage" == startup || "$stage" == final-startup ]]; then
            if [[ "$name" == hockey-shadow ]]; then
                if read_startup_logs_before 2 "$started" "$id"; then
                    log_status=0
                else
                    log_status=$?
                fi
            else
                if logs=$(docker logs --since "$started" "$id" 2>&1); then
                    log_status=0
                else
                    log_status=$?
                fi
            fi
            if [[ "$log_status" == 0 ]]; then
                marker_result=missing
                if [[ "$logs" == *"$marker"* ]]; then marker_result=found; fi
            else
                marker_result=unavailable
            fi
        fi
    elif [[ "$stage" == startup || "$stage" == final-startup ]]; then
        marker_result=unavailable
    fi
    printf 'DEPLOY_DIAGNOSTIC service=%s stage=%s tag_exit=%s candidate_id=%s container=%s container_image=%s state_exit_oom=%s restarts=%s startup_marker=%s\n' \
        "$service" "$stage" "$tag_exit" "${candidate:-unavailable}" "$name" "${image:-unavailable}" \
        "${status:-unavailable}" "${restarts:-unavailable}" "$marker_result" >&2
}

prepare_component() {
    local tag_exit=not-run
    prepare "$@" || { report_failure "$1" "$2" prepare "$tag_exit"; return 1; }
}

read_startup_logs_before() {
    local seconds=$1 started=$2 id=$3 deadline status
    deadline=$((SECONDS + seconds))
    if [[ $(type -t docker) == function ]]; then
        export -f docker
        if logs=$(timeout --signal=TERM --kill-after=1s "${seconds}s" \
            bash -c 'docker logs --since "$1" "$2"' _ "$started" "$id" 2>&1); then
            status=0
        else
            status=$?
        fi
    elif logs=$(timeout --signal=TERM --kill-after=1s "${seconds}s" \
        docker logs --since "$started" "$id" 2>&1); then
        status=0
    else
        status=$?
    fi
    (( status == 0 && SECONDS < deadline ))
}

check_service() {
    local name=$1 expected=$2 marker=$3 phase=${4:-startup}
    local id image status restarts started logs timeout=${5:-0} deadline remaining
    deadline=$((SECONDS + timeout))
    while :; do
        read -r id image status restarts started < <(docker inspect -f \
            '{{.Id}} {{.Image}} {{.State.Status}}:{{.State.ExitCode}}:{{.State.OOMKilled}} {{.RestartCount}} {{.State.StartedAt}}' \
            "$name" 2>/dev/null) || return 1
        [[ "$image" == "$expected" && "$restarts" == 0 ]] || return 1
        if [[ "$name" == hockey-shadow && "$status" == exited:0:false ]]; then
            python3 -c 'import json,time; s=json.load(open("news-shadow-runtime/shadow_state.json")); assert s["status"] == "completed" and time.time() >= s["ends_at"]' \
                >/dev/null 2>&1 || return 1
        elif [[ "$status" != running:0:false ]]; then
            return 1
        fi
        if [[ "$phase" == state ]]; then return 0; fi
        if [[ "$name" == hockey-shadow && "$phase" == startup && "$timeout" -gt 0 ]]; then
            remaining=$((deadline - SECONDS))
            (( remaining > 0 )) || return 1
            read_startup_logs_before "$remaining" "$started" "$id" || return 1
            (( SECONDS < deadline )) || return 1
        else
            logs=$(docker logs --since "$started" "$id" 2>&1) || return 1
        fi
        [[ "$logs" == *"$marker"* ]] && return 0
        # Only the optional shadow gets a bounded startup grace period. A stopped,
        # restarted, wrong-image, or otherwise unhealthy container still fails now.
        [[ "$name" == hockey-shadow && "$phase" == startup && "$status" == running:0:false ]] || return 1
        (( SECONDS < deadline )) || return 1
        sleep 1
    done
}

check_target() {
    local service=$1 repo=$2 image=$3 phase=${4:-startup} latest
    local default_name default_marker
    local -n target_name=${5:-default_name} target_marker=${6:-default_marker}
    target_name=hockey-$service
    if [[ "$service" == bot ]]; then
        target_marker='Бот запущен'
    else
        target_marker='новостник: сбор после'
    fi
    latest=$(docker image inspect -f '{{.Id}}' "$repo:latest" 2>/dev/null) || return 1
    [[ -n "$image" && "$latest" == "$image" ]] || return 1
    if [[ "$service" == bot ]]; then
        check_service "$target_name" "$image" "$target_marker" "$phase"
        return
    fi
    if [[ -f news/.env ]]; then
        check_service "$target_name" "$image" "$target_marker" "$phase" || return 1
    elif [[ $(docker inspect -f '{{.State.Running}}' hockey-news 2>/dev/null) == true ]]; then
        return 1
    fi
    if [[ -f news-shadow-runtime/enabled ]]; then
        target_name=hockey-shadow target_marker='shadow: started'
        check_service "$target_name" "$image" "$target_marker" "$phase" || return 1
    fi
}

check_final_target() {
    local service=$1 repo=$2 image=$3 phase=$4 label=$5 name marker
    if ! check_target "$service" "$repo" "$image" "$phase" name marker; then
        report_failure "$service" "$repo" "final-$phase" not-run "$name" "$marker"
        fail "$label target image is not healthy"
        return 1
    fi
}

# The optional shadow runs on the same candidate as the news service.
# Legacy rollback images predating the pilot may have no shadow module.
apply_image() {
    local service=$1 repo=$2 image=$3 allow_legacy=$4
    stage=apply-tag
    tag_exit=0
    docker tag "$image" "$repo:candidate" || { tag_exit=$?; return 1; }
    stage=compose
    name=hockey-$service
    if [[ "$service" == bot ]]; then
        BOT_IMAGE="$repo:candidate" docker compose up -d --no-deps --no-build --pull never --force-recreate bot ||
            return 1
        sleep 8
        stage=startup marker='Бот запущен'
        check_service "$name" "$image" "$marker" || return 1
        return 0
    fi

    if [[ -f news/.env ]]; then
        mkdir -p news-runtime || return 1
        NEWS_IMAGE="$repo:candidate" docker compose --profile news up -d --no-deps --no-build --pull never --force-recreate news ||
            return 1
        sleep 8
        stage=startup marker='новостник: сбор после'
        check_service "$name" "$image" "$marker" || return 1
    elif [[ $(docker inspect -f '{{.State.Running}}' hockey-news 2>/dev/null) == true ]]; then
        docker stop hockey-news >/dev/null || return 1
    else
        echo "SKIP: news service disabled (news/.env missing)"
    fi

    if [[ -f news-shadow-runtime/enabled ]]; then
        stage=shadow-probe name=hockey-shadow
        local probe=0
        if [[ "$allow_legacy" == true ]]; then
            docker run --rm --network none --memory 128m --memory-swap 128m --read-only "$image" \
                python -c 'from importlib.util import find_spec; raise SystemExit(0 if find_spec("news.shadow_runner") else 3)' \
                >/dev/null 2>&1 || probe=$?
        fi
        case "$probe" in
            0)
                stage=compose
                NEWS_IMAGE="$repo:candidate" docker compose --profile source-shadow up -d --no-deps --no-build --pull never --force-recreate shadow ||
                    return 1
                stage=startup marker='shadow: started'
                check_service "$name" "$image" "$marker" startup 10 || return 1
                ;;
            3)
                stage=compose
                docker compose --profile source-shadow stop shadow || return 1
                echo "SKIP: shadow module absent from legacy news image"
                ;;
            *) return 1 ;;
        esac
    fi
    # Recheck news after the optional shadow step as well.
    if [[ -f news/.env ]]; then
        stage=startup name=hockey-news marker='новостник: сбор после'
        check_service "$name" "$image" "$marker"
    fi
}

deploy_component() {
    local service=$1 repo=$2 tag=$3 image=$4
    [[ -n "$image" ]] || return 0
    # A forward ref is a history watermark. A manual operation can change
    # the active image without moving the ref.
    if [[ "$DEPLOY_MODE" == forward && $(git rev-parse --verify --quiet "refs/hockey-deploy/$service") == "$DEPLOY_SHA" ]] &&
        check_target "$service" "$repo" "$image"; then
        echo "SKIP: $service already running the target image at $DEPLOY_SHA"
        return 0
    fi
    local old allow_legacy=false stage tag_exit=not-run name=hockey-$service marker=
    old=$(docker image inspect -f '{{.Id}}' "$repo:latest" 2>/dev/null || true)
    # First dictionary deploy migrates from the running, locally built hockey-bot.
    if [[ -z "$old" && "$service" == bot ]]; then
        old=$(docker inspect -f '{{if and .State.Running (eq .RestartCount 0)}}{{.Image}}{{end}}' hockey-bot 2>/dev/null || true)
        if [[ -n "$old" ]]; then docker tag "$old" "$repo:latest"; fi
    fi
    if [[ "$DEPLOY_MODE" == manual ]]; then allow_legacy=true; fi
    if ! apply_image "$service" "$repo" "$image" "$allow_legacy"; then
        report_failure "$service" "$repo" "$stage" "$tag_exit" "$name" "$marker"
        if [[ -n "$old" && "$old" != "$image" ]]; then
            echo "Restoring last working $service image" >&2
            if ! apply_image "$service" "$repo" "$old" true; then
                echo "FAILED: $service recovery also failed; inspect on the VPS" >&2
            fi
        fi
        fail "$service failed startup or stability checks; inspect container logs on the VPS"
        return 1
    fi
    if [[ -n "$old" && "$old" != "$image" ]]; then
        if [[ "$tag" == previous ]]; then
            docker tag "$old" "$repo:before-rollback"
        else
            docker tag "$old" "$repo:previous"
        fi
    fi
    docker tag "$image" "$repo:latest"
    if [[ "$tag" != previous ]]; then docker image rm "$repo:before-rollback" >/dev/null 2>&1 || true; fi
    if [[ "$DEPLOY_MODE" == forward ]]; then git update-ref "refs/hockey-deploy/$service" "$DEPLOY_SHA"; fi
    echo "OK: $service image $image"
}

cleanup() {
    if [[ -n "$bot_candidate" ]]; then docker image rm "$bot_repo:candidate" >/dev/null 2>&1 || true; fi
    if [[ -n "$news_candidate" ]]; then docker image rm "$news_repo:candidate" >/dev/null 2>&1 || true; fi
    if [[ -n "$registry_config" ]]; then
        rm -f -- "$registry_config/config.json"
        rmdir -- "$registry_config"
    fi
}

main() {
    local timeout_version
    : "${DEPLOY_SHA:?}" "${DEPLOY_MODE:?}" "${SELECT_BOT:?}" "${SELECT_NEWS:?}"
    [[ "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ && "$DEPLOY_MODE" =~ ^(forward|manual)$ ]] ||
        { fail "invalid checkout or deployment mode"; return 1; }
    if [[ "$SELECT_BOT" == "$SELECT_NEWS" ]] &&
        [[ "$DEPLOY_MODE" == manual || "$SELECT_BOT" != true ]]; then
        fail "invalid number of selected services"
        return 1
    fi
    valid_operation bot "$SELECT_BOT" "${BOT_TAG:-}" "$bot_repo"
    valid_operation news "$SELECT_NEWS" "${NEWS_TAG:-}" "$news_repo"

    cd "${HOCKEY_DEPLOY_ROOT:-/opt/hockey-platform}"
    if [[ "$SELECT_NEWS" == true && -f news-shadow-runtime/enabled ]]; then
        timeout_version=$(timeout --version 2>/dev/null) || timeout_version=
        if [[ "$timeout_version" != *"GNU coreutils"* ]]; then
            fail "GNU coreutils timeout is required for shadow readiness checks"
            return 1
        fi
    fi
    exec 9>"$(git rev-parse --git-path hockey-deploy.lock)"
    flock -x -w 900 9 || { fail "timed out waiting for deployment lock"; return 1; }
    git diff --quiet && git diff --cached --quiet || { fail "checkout has tracked edits"; return 1; }
    git fetch --no-tags origin refs/heads/main
    local head tip checkout
    head=$(git rev-parse HEAD)
    tip=$(git rev-parse FETCH_HEAD)
    git merge-base --is-ancestor "$DEPLOY_SHA" "$tip" ||
        { fail "requested revision is not on origin/main"; return 1; }
    git merge-base --is-ancestor "$head" "$tip" ||
        { fail "VPS checkout is not on origin/main"; return 1; }
    checkout=$head
    if git merge-base --is-ancestor "$head" "$DEPLOY_SHA"; then checkout=$DEPLOY_SHA; fi

    prepare_component bot "$bot_repo" "${BOT_TAG:-}" bot_candidate
    prepare_component news "$news_repo" "${NEWS_TAG:-}" news_candidate
    if [[ -n "$bot_candidate$news_candidate" && "$head" != "$checkout" ]]; then
        git switch --no-overwrite-ignore --detach "$checkout"
    fi
    deploy_component bot "$bot_repo" "${BOT_TAG:-}" "$bot_candidate"
    deploy_component news "$news_repo" "${NEWS_TAG:-}" "$news_candidate"
    if [[ "$DEPLOY_MODE" == forward && "$superseded" == false ]]; then
        # Finish all log reads before taking fresh runtime snapshots.
        local phase
        for phase in startup state; do
            if [[ "$SELECT_BOT" == true ]]; then
                check_final_target bot "$bot_repo" "$bot_candidate" "$phase" dictionary || return 1
            fi
            if [[ "$SELECT_NEWS" == true ]]; then
                check_final_target news "$news_repo" "$news_candidate" "$phase" news || return 1
            fi
        done
        echo RELEASE_APPLIED
    fi
}

bot_repo=ghcr.io/altitushkin/hockey-bot
news_repo=ghcr.io/altitushkin/hockey-news
bot_candidate= news_candidate= registry_config= superseded=false
trap cleanup EXIT
main "$@"
