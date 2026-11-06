#!/usr/bin/env bash
# AI POC / MaaS: API keys from the terminal. Nothing here is stored: a key is shown once, when it is issued.
#
#   ./keys.sh forward                     open the gateway on https://localhost:18443 (leave it running)
#   ./keys.sh issue NAME SUBSCRIPTION     issue a key for the test user, bound to one subscription
#   ./keys.sh list                        every key of the test user, as the administrator sees them
#   ./keys.sh find NAME                   the ID of the active key with this name
#   ./keys.sh revoke ID                   block one key, as the administrator
set -euo pipefail
export PATH=$PATH:/usr/local/bin
MAAS_URL=${MAAS_URL:-https://localhost:18443}
TOKEN_NS=maas-poc-users
AUDIENCE=https://kubernetes.default.svc
# In a private folder, and always fresh from the cluster: a CA file left in /tmp could be someone else's.
CA=/run/maas-poc/ca.crt
install -d -m 0700 /run/maas-poc
kubectl get secret maas-poc-ca -n cert-manager -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"

token() { kubectl create token "$1" -n "$TOKEN_NS" --duration=15m --audience="$AUDIENCE"; }
api() {  # METHOD PATH TOKEN [BODY]
  local args=(-sS --cacert "$CA" -X "$1" "$MAAS_URL$2" -H "Authorization: Bearer $3" -H 'Content-Type: application/json')
  [ $# -ge 4 ] && args+=(-d "$4")
  curl "${args[@]}"
}
search() {  # all of poc-user's keys, as poc-admin
  api POST /maas-api/v1/api-keys/search "$(token poc-admin)" \
    '{"filters":{"username":"system:serviceaccount:maas-poc-users:poc-user","status":["active","revoked","expired"]},"pagination":{"limit":100}}'
}

command=${1:-help}; shift || true
case "$command" in
  forward) exec kubectl port-forward -n maas-gateway svc/maas-default-gateway-istio 18443:443 ;;
  issue)
    [ $# = 2 ] || { echo "issue NAME SUBSCRIPTION" >&2; exit 2; }
    api POST /maas-api/v1/api-keys "$(token poc-user)" "$(jq -nc --arg n "$1" --arg s "$2" '{name:$n,subscription:$s,expiresIn:"24h"}')" ;;
  list) search | jq -r '.data[] | [.id, .name, .subscription, .status, .username] | @tsv' ;;
  find)
    [ $# = 1 ] || { echo "find NAME" >&2; exit 2; }
    search | jq -er --arg n "$1" '[.data[] | select(.name == $n and .status == "active")][0].id' ;;
  revoke)
    [ $# = 1 ] || { echo "revoke ID" >&2; exit 2; }
    api DELETE "/maas-api/v1/api-keys/$1" "$(token poc-admin)" ;;
  *) sed -n '2,/^set/p' "${BASH_SOURCE[0]}" | grep '^#' | sed 's/^# \{0,1\}//' ;;
esac
