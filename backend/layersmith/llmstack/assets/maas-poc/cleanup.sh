#!/usr/bin/env bash
# AI POC / MaaS: remove the POC. `keys` blocks the test user's active keys and leaves the cluster running;
# `all` deletes the cluster container, and with it everything that was installed in it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PATH=$PATH:/usr/local/bin KIND_EXPERIMENTAL_PROVIDER=podman
case "${1:-}" in
  keys)
    # keys.sh talks to the gateway. If a port-forward is already open, this second one just exits.
    ./keys.sh forward >/dev/null 2>&1 & forward=$!
    trap 'kill "$forward" 2>/dev/null || true' EXIT
    sleep 3
    ./keys.sh list | awk -F'\t' '$4 == "active" {print $1}' | while read -r id; do
      ./keys.sh revoke "$id" | jq -r '"revoked \(.id) \(.name)"'
    done ;;
  poc)
    # The models first: their routes must be gone before the rules that protect them.
    kubectl delete -f manifests/poc/10-models.yaml -f manifests/poc/20-maas-model-refs.yaml \
      -f manifests/poc/40-maas-subscriptions.yaml -f manifests/poc/30-maas-auth-policy.yaml --ignore-not-found ;;
  all)
    kind delete cluster --name maas-poc
    podman network rm kind >/dev/null 2>&1 || true
    podman image rm "localhost/maas-controller:$(. ./versions.env; echo "$MAAS_VERSION")" 2>/dev/null || true
    rm -rf /run/maas-poc ;;
  *) echo "cleanup.sh keys|poc|all" >&2; exit 2 ;;
esac
