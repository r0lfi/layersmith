#!/usr/bin/env bash
# AI POC / MaaS: a throwaway Kubernetes cluster in one Podman container, and what MaaS needs on it.
# Run as root on a test host with internet access. See docs/ai-poc-maas.md.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
. ./versions.env
export PATH=$PATH:/usr/local/bin KIND_EXPERIMENTAL_PROVIDER=podman
step() { echo; echo "==> $*"; }

step "Kubernetes in Podman (kind)"
sysctl -q -w fs.inotify.max_user_instances=1024 fs.inotify.max_user_watches=524288
kind get clusters 2>/dev/null | grep -qx maas-poc || kind create cluster --name maas-poc --image "$KIND_NODE_IMAGE" --wait 180s

step "Gateway API, cert-manager"
kubectl apply --server-side -f "https://github.com/kubernetes-sigs/gateway-api/releases/download/$GATEWAY_API_VERSION/standard-install.yaml" >/dev/null
kubectl apply --server-side -f "https://github.com/cert-manager/cert-manager/releases/download/$CERT_MANAGER_VERSION/cert-manager.yaml" >/dev/null
kubectl wait --for=condition=Available deployment --all -n cert-manager --timeout=300s

step "Istio (the gateway)"
helm repo add istio https://istio-release.storage.googleapis.com/charts --force-update >/dev/null
helm upgrade -i istio-base istio/base --version "$ISTIO_VERSION" -n istio-system --create-namespace --wait >/dev/null
helm upgrade -i istiod istio/istiod --version "$ISTIO_VERSION" -n istio-system --wait \
  --set pilot.env.ENABLE_GATEWAY_API_INFERENCE_EXTENSION=true \
  --set pilot.resources.requests.cpu=100m --set pilot.resources.requests.memory=256Mi >/dev/null

step "Kuadrant (Authorino for keys, Limitador for token limits)"
helm repo add kuadrant https://kuadrant.io/helm-charts --force-update >/dev/null
helm upgrade -i kuadrant-operator kuadrant/kuadrant-operator --version "${KUADRANT_VERSION#v}" -n kuadrant-system --create-namespace --wait >/dev/null
kubectl apply -f - <<YAML
apiVersion: kuadrant.io/v1beta1
kind: Kuadrant
metadata:
  name: kuadrant
  namespace: kuadrant-system
YAML
kubectl wait --for=condition=Ready kuadrant/kuadrant -n kuadrant-system --timeout=300s

step "KServe LLMInferenceService (llm-d)"
kubectl create namespace kserve --dry-run=client -o yaml | kubectl apply -f - >/dev/null
helm upgrade -i kserve-llmisvc-crd oci://ghcr.io/kserve/charts/kserve-llmisvc-crd --version "$KSERVE_VERSION" -n kserve >/dev/null
helm upgrade -i kserve-llmisvc-resources oci://ghcr.io/kserve/charts/kserve-llmisvc-resources --version "$KSERVE_VERSION" -n kserve \
  --set kserve.controller.deploymentMode=Standard \
  --set kserve.controller.gateway.ingressGateway.enableGatewayApi=true \
  --set kserve.controller.gateway.ingressGateway.createGateway=false \
  --set kserve.controller.gateway.ingressGateway.kserveGateway=maas-gateway/maas-default-gateway \
  --set kserve.controller.gateway.ingressGateway.className=istio \
  --set kserve.controller.gateway.disableIstioVirtualHost=true \
  --set kserve.controller.gateway.disableIngressCreation=false \
  --set kserve.controller.knativeAddressableResolver.enabled=false \
  --set kserve.controller.gateway.localGateway.gateway="" \
  --set kserve.controller.gateway.localGateway.gatewayService="" >/dev/null
kubectl rollout status deployment/llmisvc-controller-manager -n kserve --timeout=300s
# After the KServe chart, which brings its own transitional copy of these CRDs.
kubectl apply --server-side -f "https://github.com/kubernetes-sigs/gateway-api-inference-extension/releases/download/$GAIE_VERSION/manifests.yaml" --force-conflicts >/dev/null
helm upgrade -i kserve-runtime-configs oci://ghcr.io/kserve/charts/kserve-runtime-configs --version "$KSERVE_VERSION" -n kserve \
  --set kserve.llmisvcConfigs.enabled=true >/dev/null
echo; echo "Dependencies are in place. Next: install-maas.sh"
