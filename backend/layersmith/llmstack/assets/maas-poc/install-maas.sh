#!/usr/bin/env bash
# AI POC / MaaS: the gateway, the key store and the MaaS controller. After install-deps.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
. ./versions.env
export PATH=$PATH:/usr/local/bin KIND_EXPERIMENTAL_PROVIDER=podman
step() { echo; echo "==> $*"; }

step "MaaS $MAAS_VERSION source"
[ -d upstream-maas ] || git clone -q --depth 1 --branch "$MAAS_VERSION" https://github.com/opendatahub-io/models-as-a-service.git upstream-maas

step "MaaS controller image (upstream publishes no $MAAS_VERSION tag, so build it from the tag)"
if ! podman image exists "localhost/maas-controller:$MAAS_VERSION"; then
  podman build -q -t "localhost/maas-controller:$MAAS_VERSION" -f upstream-maas/maas-controller/Dockerfile upstream-maas
fi
private=$(mktemp -d); trap 'rm -rf "$private"' EXIT
podman save -q "localhost/maas-controller:$MAAS_VERSION" -o "$private/maas-controller.tar"
kind load image-archive "$private/maas-controller.tar" --name maas-poc

step "Namespaces"
for ns in maas-gateway opendatahub odh-ai-gateway-infra models-as-a-service ai-tenants; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
done

step "What OpenShift would have provided"
# MaaS always applies a PodMonitor: only the definition is needed here, not Prometheus.
for crd in podmonitors servicemonitors; do
  kubectl apply --server-side -f "https://raw.githubusercontent.com/prometheus-operator/prometheus-operator/$PROMETHEUS_OPERATOR_VERSION/example/prometheus-operator-crd/monitoring.coreos.com_$crd.yaml" >/dev/null
done
# The certificate maas-api expects from service-ca, and the CA under the name its Deployment mounts.
kubectl apply -f manifests/platform/tls.yaml
kubectl wait --for=condition=Ready certificate/maas-poc-ca -n cert-manager --timeout=120s
kubectl wait --for=condition=Ready certificate/maas-api-serving-cert -n odh-ai-gateway-infra --timeout=120s
ca=$private/ca.crt
kubectl get secret maas-poc-ca -n cert-manager -o jsonpath='{.data.ca\.crt}' | base64 -d > "$ca"
kubectl create configmap openshift-service-ca.crt -n odh-ai-gateway-infra --from-file=service-ca.crt="$ca" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
# Authorino calls maas-api over HTTPS to validate each key, so it must trust that CA.
kubectl create configmap maas-poc-ca -n kuadrant-system --from-file=service-ca-bundle.crt="$ca" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl patch authorino authorino -n kuadrant-system --type=merge -p \
  '{"spec":{"volumes":{"items":[{"name":"maas-poc-ca","mountPath":"/etc/ssl/certs/maas-poc-ca","configMaps":["maas-poc-ca"]}]}}}'
kubectl rollout status deployment/authorino -n kuadrant-system --timeout=180s
kubectl set env deployment/authorino -n kuadrant-system SSL_CERT_FILE=/etc/ssl/certs/maas-poc-ca/service-ca-bundle.crt >/dev/null
kubectl rollout status deployment/authorino -n kuadrant-system --timeout=180s

step "Gateway"
kubectl wait --for=condition=Ready certificate/maas-gateway-tls -n maas-gateway --timeout=120s
kubectl apply -f manifests/platform/gateway.yaml
kubectl wait --for=condition=Programmed gateway/maas-default-gateway -n maas-gateway --timeout=180s

step "PostgreSQL for the API keys"
if ! kubectl get secret postgres-creds -n odh-ai-gateway-infra >/dev/null 2>&1; then
  password=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
  kubectl create secret generic postgres-creds -n odh-ai-gateway-infra --from-literal=password="$password" >/dev/null
  kubectl create secret generic maas-db-config -n odh-ai-gateway-infra \
    --from-literal=DB_CONNECTION_URL="postgresql://maas:$password@postgres.odh-ai-gateway-infra.svc.cluster.local:5432/maas?sslmode=disable" >/dev/null
fi
kubectl apply -f manifests/platform/postgres.yaml
kubectl rollout status deployment/postgres -n odh-ai-gateway-infra --timeout=180s

step "MaaS controller"
kustomize build --load-restrictor LoadRestrictionsNone manifests/controller | kubectl apply --server-side --force-conflicts -f -
kubectl rollout status deployment/maas-controller -n opendatahub --timeout=240s
kubectl apply -f manifests/platform/networkpolicy.yaml

step "Waiting for the controller to bootstrap the tenant and maas-api"
for _ in $(seq 1 60); do kubectl get deployment/maas-api -n odh-ai-gateway-infra >/dev/null 2>&1 && break; sleep 5; done
kubectl rollout status deployment/maas-api -n odh-ai-gateway-infra --timeout=300s
kubectl wait --for=condition=Ready maastenantconfig/default-tenant -n models-as-a-service --timeout=300s
echo; echo "Next: bash test.sh after applying manifests/poc (docs/ai-poc-maas.md)"
