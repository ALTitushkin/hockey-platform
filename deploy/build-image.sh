#!/usr/bin/env bash
# Build the same image on check-only refs and on main. Only main publishes it.
set -euo pipefail

service=${1:?select bot or news}
case "$service" in
    bot) dockerfile=Dockerfile ;;
    news) dockerfile=news/Dockerfile ;;
    *) echo "Invalid build target" >&2; exit 1 ;;
esac
repo="ghcr.io/altitushkin/hockey-$service"
image="$repo:$GITHUB_SHA"
docker build --label "org.opencontainers.image.revision=$GITHUB_SHA" \
    --label "org.opencontainers.image.source=$GITHUB_SERVER_URL/$GITHUB_REPOSITORY" \
    -f "$dockerfile" -t "$image" .
if [[ "$service" == bot ]]; then
    docker run --rm --network none "$image" python -c "import bot, search, calendar_feature"
else
    docker run --rm --network none --read-only --tmpfs /home/app:uid=1000,gid=1000 "$image" \
        python -c "import news.run, news.card, news.shadow_runner, news.source_events; from PIL import Image"
    docker run --rm --network none --read-only --tmpfs /home/app:uid=1000,gid=1000 "$image" \
        sh -c 'codex --version && ! command -v claude && ls news/prompts/lead.md news/assets/logos/TBL.png news/assets/fonts/Oswald.ttf'
fi

if [[ "${PUBLISH:-}" == true ]]; then
    [[ "$GITHUB_EVENT_NAME" == push && "$GITHUB_REF" == refs/heads/main ]]
    docker push "$image"
    digest=$(docker image inspect -f '{{index .RepoDigests 0}}' "$image")
    printf 'image=%s\n' "$digest" >> "$GITHUB_OUTPUT"
fi
