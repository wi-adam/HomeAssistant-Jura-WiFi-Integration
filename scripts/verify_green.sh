#!/bin/sh
# The test container has loopback only and cannot reach an appliance.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
wheel="$tmp/jura.whl"
curl --fail --silent --show-error --location \
  'https://files.pythonhosted.org/packages/cf/90/2ad225f9fbaf239f62a5bf8f43e48e34d860bd3eaf867c17eea976916736/jura_connect-0.14.0-py3-none-any.whl' -o "$wheel"
echo "8c01b99c8c89e2ff67921f933c741a6e8f785235d1b93e27b1e65079b80283f3  $wheel" | shasum -a 256 -c -
unzip -q "$wheel" -d "$tmp/lib"
image='ghcr.io/home-assistant/green-homeassistant@sha256:6b6d7b643e4fc594953151927b0ae740751690c078ca0fd15e1fdfe159a537bf'
docker run -i --rm --platform linux/arm64 --network none --cap-drop ALL \
  --security-opt no-new-privileges --read-only --user 65534:65534 \
  --tmpfs /tmp:rw,nosuid,size=256m --workdir /review \
  --mount "type=bind,src=$PWD/custom_components,dst=/review/custom_components,readonly" \
  --mount "type=bind,src=$tmp/lib,dst=/review/lib,readonly" \
  --entrypoint python3 "$image" -IB - < scripts/verify_green.py
