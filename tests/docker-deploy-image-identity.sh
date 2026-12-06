#!/usr/bin/env bash
# Pass an immutable test image in a disposable local registry (localhost:5187).
# Use an unused repository and an Alpine-based image with an OCI revision label.
set -euo pipefail

ref=${1:?pass localhost:5187/test-repo@sha256:digest}
script=${2:-deploy/deploy.sh}
[[ "$ref" =~ ^localhost:5187/[a-z0-9/_-]+@sha256:[0-9a-f]{64}$ ]]
repo=${ref%@*}
tmp=$(mktemp -d)
project="hockey-image-test-$$"
trap 'docker compose -p "$project" -f "$tmp/compose.yml" down >/dev/null; rm -f "$tmp/compose.yml"; rmdir "$tmp"' EXIT

# Load production functions without its VPS entry point and cleanup trap.
source <(sed '/^bot_repo=/,$d' "$script")
DEPLOY_MODE=forward
registry_config=local
docker pull -q "$ref"
DEPLOY_SHA=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ref")
[[ "$DEPLOY_SHA" =~ ^[0-9a-f]{40}$ ]]

cat > "$tmp/compose.yml" <<YAML
services:
  fixture:
    image: $repo:candidate
    command: [sh, -c, 'echo identity-ready; exec sleep 120']
YAML

image=
prepare bot "$repo" "$ref" image
docker tag "$image" "$repo:candidate"
docker compose -p "$project" -f "$tmp/compose.yml" up -d --no-deps --no-build --pull never --force-recreate fixture
container=$(docker compose -p "$project" -f "$tmp/compose.yml" ps -q fixture)
check_service "$container" "$image" identity-ready
check_service "$container" "$image" identity-ready state
if check_service "$container" "sha256:$(printf '%064d' 0)" identity-ready state; then
    fail 'accepted a container running a different image'
fi
