#!/usr/bin/env bash
# The runner streams its checked-out script and arguments over pinned SSH.
set -euo pipefail
: "${VPS_HOST:?}" "${VPS_USER:?}" "${VPS_SSH_KEY:?}" "${VPS_HOST_KEY:?}"
: "${DEPLOY_SHA:?}" "${DEPLOY_MODE:?}" "${SELECT_BOT:?}" "${SELECT_NEWS:?}"
umask 077
key_file=$(mktemp)
known_file=
trap 'rm -f -- "$key_file"; if [[ -n "$known_file" ]]; then rm -f -- "$known_file"; fi' EXIT
known_file=$(mktemp)
printf '%s\n' "$VPS_SSH_KEY" > "$key_file"
printf '%s %s\n' "$VPS_HOST" "$VPS_HOST_KEY" > "$known_file"
script_dir=$(dirname -- "${BASH_SOURCE[0]}")
status=0
output=$(
    {
        for name in DEPLOY_SHA DEPLOY_MODE SELECT_BOT SELECT_NEWS BOT_TAG NEWS_TAG GHCR_USER GHCR_TOKEN; do
            printf '%s=%q\n' "$name" "${!name-}"
        done
        cat -- "$script_dir/deploy.sh"
    } | ssh -T -i "$key_file" -o BatchMode=yes -o IdentitiesOnly=yes \
        -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$known_file" \
        -o ConnectTimeout=30 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        "$VPS_USER@$VPS_HOST" bash -s
) || status=$?
printf '%s\n' "$output"
if [[ "$status" == 0 && -n "${GITHUB_OUTPUT:-}" ]]; then
    if [[ $'\n'"$output"$'\n' == *$'\nRELEASE_APPLIED\n'* ]]; then
        echo 'applied=true' >> "$GITHUB_OUTPUT"
    else
        echo 'applied=false' >> "$GITHUB_OUTPUT"
    fi
fi
exit "$status"
