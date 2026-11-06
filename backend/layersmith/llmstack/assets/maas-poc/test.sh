#!/usr/bin/env bash
# AI POC / MaaS: proves that access is enforced on real model calls. Run as root on the test host.
# Issues its own keys and restores the subscription it changes. Takes about five minutes.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PATH=$PATH:/usr/local/bin
URL=https://localhost:18443
CA=/run/maas-poc/ca.crt
PASS=0; FAIL=0
ok() { PASS=$((PASS+1)); echo "PASS  $*"; }
no() { FAIL=$((FAIL+1)); echo "FAIL  $*"; }
is() {  # DESCRIPTION EXPECTED ACTUAL
  if [ "$2" = "$3" ]; then ok "$1 -> $3"; else no "$1 -> expected $2, got $3"; fi
}
section() { echo; echo "== $*"; }
call() {  # KEY MODEL [MAX_TOKENS]: the HTTP status of a chat call. Empty KEY: no Authorization header.
  local auth=() model=$2 max=${3:-5}
  [ -n "$1" ] && auth=(-H "Authorization: Bearer $1")
  curl -s -o /dev/null -m 30 --cacert "$CA" -w '%{http_code}' "$URL/llm/$model/v1/chat/completions" "${auth[@]}" \
    -H 'Content-Type: application/json' -d "{\"model\":\"$model\",\"messages\":[{\"role\":\"user\",\"content\":\"hei\"}],\"max_tokens\":$max}"
}
list_once() {  # KEY: model names in one answer from /v1/models; empty when it failed or listed none
  curl -s -m 30 --cacert "$CA" "$URL/v1/models" -H "Authorization: Bearer $1" |
    jq -r '[.data[]?.id | sub(".*/";"")] | sort | join(",")' 2>/dev/null
}
models() {  # KEY: the first non-empty answer. /v1/models fails now and then: see docs/ai-poc-maas.md.
  local i names
  for i in 1 2 3 4 5 6 7 8; do
    names=$(list_once "$1"); [ -n "$names" ] && { echo "$names"; return; }
    sleep 1
  done
}
wait_for() {  # DESCRIPTION EXPECTED SECONDS COMMAND...: repeat until the command prints EXPECTED
  local what=$1 want=$2 limit=$3 got start=$SECONDS; shift 3
  while :; do
    got=$("$@"); [ "$got" = "$want" ] && { ok "$what -> $got (after $((SECONDS-start)) s)"; return; }
    [ $((SECONDS-start)) -ge "$limit" ] && { no "$what -> expected $want, got $got after $limit s"; return; }
    sleep 5
  done
}
direct() {  # NAMESPACE: a call straight at the model server, from a pod that is not the gateway
  kubectl run "probe-$RANDOM" -n "${1:-default}" --rm -i --restart=Never --quiet --image=docker.io/library/alpine:3.22 --command -- \
    sh -c "wget -q -T 6 -O - --post-data='{\"model\":\"model-b\",\"messages\":[{\"role\":\"user\",\"content\":\"hei\"}]}' --header=Content-Type:application/json http://model-b-kserve-workload-svc.llm.svc.cluster.local:8000/v1/chat/completions >/dev/null 2>&1 && echo reached || echo blocked" 2>/dev/null | tail -1
}

install -d -m 0700 /run/maas-poc
kubectl get secret maas-poc-ca -n cert-manager -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
./keys.sh forward >/dev/null 2>&1 & FORWARD=$!
# Whatever happens, leave the access rules and the NetworkPolicy as they were.
trap 'kill $FORWARD 2>/dev/null; kubectl apply -f manifests/poc/40-maas-subscriptions.yaml -f manifests/poc/50-only-the-gateway-reaches-the-models.yaml >/dev/null 2>&1' EXIT
sleep 3
run=$(date +%s)

section "Issue one key per subscription, for the same user"
BASIS_JSON=$(./keys.sh issue "basis-$run" basis); UTVIDET_JSON=$(./keys.sh issue "utvidet-$run" utvidet)
BASIS=$(jq -r .key <<<"$BASIS_JSON"); UTVIDET=$(jq -r .key <<<"$UTVIDET_JSON")
is "Basis key bound to" basis "$(jq -r .subscription <<<"$BASIS_JSON")"
is "Utvidet key bound to" utvidet "$(jq -r .subscription <<<"$UTVIDET_JSON")"
case "$BASIS$UTVIDET" in sk-oai-*sk-oai-*) ok "both keys issued" ;; *) no "keys were not issued"; exit 1 ;; esac
is "A subscription that does not exist" invalid_subscription "$(./keys.sh issue "none-$run" nosuch | jq -r .code)"

section "List the models with each key"
list=$(models "$BASIS"); is "Basis lists" model-a "$list"
list=$(models "$UTVIDET"); is "Utvidet lists" model-a,model-b "$list"

section "Call both models with both keys (the client knows B's address)"
is "Basis   -> model A" 200 "$(call "$BASIS" model-a)"
is "Basis   -> model B" 403 "$(call "$BASIS" model-b)"
is "Utvidet -> model A" 200 "$(call "$UTVIDET" model-a)"
is "Utvidet -> model B" 200 "$(call "$UTVIDET" model-b)"

section "100 calls of each: do the failures of /v1/models ever give the wrong access?"
basis_b=0; basis_ok=0; utvidet_ok=0; chat_ok=0
for _ in $(seq 1 100); do
  case "$(list_once "$BASIS")" in *model-b*) basis_b=$((basis_b+1)) ;; model-a) basis_ok=$((basis_ok+1)) ;; esac
  [ "$(list_once "$UTVIDET")" = model-a,model-b ] && utvidet_ok=$((utvidet_ok+1))
  [ "$(call "$UTVIDET" model-a 1)" = 200 ] && chat_ok=$((chat_ok+1))
done
is "Basis key was shown model B, of 100 lists" 0 "$basis_b"
is "Utvidet -> model A, of 100 calls" 100 "$chat_ok"
echo "INFO  /v1/models gave the full list: Basis $basis_ok of 100, Utvidet $utvidet_ok of 100"
sleep 60  # let the token window pass before the limit test

section "No key, and a made-up key"
is "No key -> model A" 401 "$(call "" model-a)"
is "No key -> model B" 401 "$(call "" model-b)"
is "Made-up key -> model A" 403 "$(call sk-oai-this-key-does-not-exist model-a)"

section "Around the gateway, straight at the model server"
kubectl delete -f manifests/poc/50-only-the-gateway-reaches-the-models.yaml --ignore-not-found >/dev/null
sleep 5
echo "INFO  without the NetworkPolicy, a pod with no key: $(direct)"
kubectl apply -f manifests/poc/50-only-the-gateway-reaches-the-models.yaml >/dev/null
sleep 5
is "With the NetworkPolicy, a pod with no key" blocked "$(direct)"
is "With the NetworkPolicy, a pod in the models' own namespace" blocked "$(direct llm)"
is "The gateway still reaches model B (Utvidet)" 200 "$(call "$UTVIDET" model-b)"

section "Token limit (Basis: 100 tokens per minute on model A)"
status=200; calls=0
while [ "$status" = 200 ] && [ "$calls" -lt 60 ]; do status=$(call "$BASIS" model-a 40); calls=$((calls+1)); done
is "Basis -> model A, after $calls calls" 429 "$status"
is "Utvidet -> model A, while Basis is over its limit" 200 "$(call "$UTVIDET" model-a)"
wait_for "Basis -> model A, after the minute has passed" 200 90 call "$BASIS" model-a

section "Change what a subscription gives: add model B to Basis"
kubectl patch maassubscription basis -n models-as-a-service --type=json -p \
  '[{"op":"add","path":"/spec/modelRefs/-","value":{"name":"model-b","namespace":"llm","tokenRateLimits":[{"limit":100,"window":"1m"}]}}]' >/dev/null
wait_for "Basis -> model B, the same key" 200 120 call "$BASIS" model-b
list=$(models "$BASIS"); is "Basis now lists" model-a,model-b "$list"
kubectl apply -f manifests/poc/40-maas-subscriptions.yaml >/dev/null
wait_for "Basis -> model B, after changing it back" 403 120 call "$BASIS" model-b

section "Block the Basis key"
id=$(./keys.sh find "basis-$run")
[ -n "$id" ] && ok "found the key by name" || no "could not find the key"
is "Revoke, as the administrator" revoked "$(./keys.sh revoke "$id" | jq -r .status)"
wait_for "Basis -> model A" 403 120 call "$BASIS" model-a
is "Utvidet -> model A, still" 200 "$(call "$UTVIDET" model-a)"
# A subscription change refuses that model for a moment: "subscription rate limiting policies are not ready".
wait_for "Utvidet -> model B, still" 200 30 call "$UTVIDET" model-b


echo; echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
