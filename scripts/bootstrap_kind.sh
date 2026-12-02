#!/usr/bin/env bash
set -euo pipefail

cluster_name="uowd-ai"
context="kind-${cluster_name}"
namespace="ai-support"
image="uowd-ai-support:kind"
metrics_server_version="v0.9.1"

for command in docker kind kubectl ollama curl uv; do
  if ! command -v "$command" >/dev/null 2>&1; then
    echo "Required command '$command' was not found." >&2
    exit 2
  fi
done
if [[ ! -f .env ]]; then
  echo "Create .env from .env.example and replace every placeholder first." >&2
  exit 2
fi
set -a
source .env
set +a

required=(
  AI_SUPPORT_SESSION_SECRET
  AI_SUPPORT_DEMO_LOGIN_CODE
  AI_SUPPORT_POSTGRES_PASSWORD
  AI_SUPPORT_MINIO_USER
  AI_SUPPORT_MINIO_PASSWORD
)
for name in "${required[@]}"; do
  if [[ -z "${!name:-}" ]]; then
    echo "Missing required setting ${name} in .env." >&2
    exit 2
  fi
done
if grep -Eq '=(change-me|replace-)' .env; then
  echo "Replace every change-me/replace-* placeholder in .env." >&2
  exit 2
fi
if [[ ! "$AI_SUPPORT_POSTGRES_PASSWORD" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "AI_SUPPORT_POSTGRES_PASSWORD must be URL-safe for the local kind demonstration." >&2
  exit 2
fi

model="${AI_SUPPORT_OLLAMA_MODEL:-llama3.1:latest}"
if ! curl --fail --silent --show-error http://127.0.0.1:11434/api/version >/dev/null; then
  echo "Start the native Ollama application on macOS before bootstrapping kind." >&2
  exit 2
fi
if ! ollama show "$model" >/dev/null 2>&1; then
  echo "Native Ollama model '$model' is not installed. Run: ollama pull '$model'" >&2
  exit 2
fi

export AI_SUPPORT_GIT_COMMIT
AI_SUPPORT_GIT_COMMIT="$(git rev-parse HEAD)"
export AI_SUPPORT_GIT_DIRTY=false
if [[ -n "$(git status --short)" ]]; then
  AI_SUPPORT_GIT_DIRTY=true
fi

docker compose config --quiet
docker compose build api minio
docker compose up -d --remove-orphans postgres minio mailpit mlflow
docker compose run --rm --no-deps api ai-support bootstrap-demo --rows 600

student_release="$(docker compose run --rm --no-deps api python -c \
  "from pathlib import Path; from ai_support.rag.pipeline import load_latest_release; print(load_latest_release(Path('/app'), 'student'))" \
  | tail -n 1)"
staff_release="$(docker compose run --rm --no-deps api python -c \
  "from pathlib import Path; from ai_support.rag.pipeline import load_latest_release; print(load_latest_release(Path('/app'), 'staff'))" \
  | tail -n 1)"

docker build \
  --build-arg "AI_SUPPORT_GIT_COMMIT=${AI_SUPPORT_GIT_COMMIT}" \
  --build-arg "AI_SUPPORT_GIT_DIRTY=${AI_SUPPORT_GIT_DIRTY}" \
  --tag "$image" .

if ! kind get clusters | grep -qx "$cluster_name"; then
  kind create cluster --name "$cluster_name" --config deployment/kubernetes/kind/cluster.yaml
fi
kind load docker-image "$image" --name "$cluster_name"

kubectl --context "$context" apply -f \
  "https://github.com/kubernetes-sigs/metrics-server/releases/download/${metrics_server_version}/components.yaml"
kubectl --context "$context" -n kube-system patch deployment metrics-server --type=json -p='[
  {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"},
  {"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-preferred-address-types=InternalIP,Hostname,ExternalIP"}
]'
kubectl --context "$context" -n kube-system rollout status deployment/metrics-server \
  --timeout=180s

kubectl --context "$context" apply -f deployment/kubernetes/kind/namespace.yaml
kubectl --context "$context" -n "$namespace" create configmap ai-support-runtime \
  --from-literal=AI_SUPPORT_ENV=kubernetes \
  --from-literal=AI_SUPPORT_ROUTER_MODEL_REFERENCE="${AI_SUPPORT_ROUTER_MODEL_REFERENCE:-champion}" \
  --from-literal=AI_SUPPORT_MLFLOW_TRACKING_URI="http://host.docker.internal:${AI_SUPPORT_MLFLOW_PORT:-5050}" \
  --from-literal=AI_SUPPORT_OLLAMA_HOST="${AI_SUPPORT_CONTAINER_OLLAMA_HOST:-http://host.docker.internal:11434}" \
  --from-literal=AI_SUPPORT_OLLAMA_MODEL="$model" \
  --from-literal=AI_SUPPORT_MAILPIT_HOST=host.docker.internal \
  --from-literal=AI_SUPPORT_MAILPIT_PORT="${AI_SUPPORT_MAILPIT_SMTP_PORT:-1025}" \
  --from-literal=AI_SUPPORT_STUDENT_RAG_RELEASE="$student_release" \
  --from-literal=AI_SUPPORT_STAFF_RAG_RELEASE="$staff_release" \
  --from-literal=HF_HOME=/app/.cache/huggingface \
  --from-literal=MLFLOW_DISABLE_AGENT_HINT=1 \
  --dry-run=client -o yaml | kubectl --context "$context" apply -f -

database_url="postgresql://ai_support:${AI_SUPPORT_POSTGRES_PASSWORD}@host.docker.internal:${AI_SUPPORT_POSTGRES_PORT:-15432}/ai_support"
kubectl --context "$context" -n "$namespace" create secret generic ai-support-runtime \
  --from-literal=AI_SUPPORT_SESSION_SECRET="$AI_SUPPORT_SESSION_SECRET" \
  --from-literal=AI_SUPPORT_DEMO_LOGIN_CODE="$AI_SUPPORT_DEMO_LOGIN_CODE" \
  --from-literal=AI_SUPPORT_DATABASE_URL="$database_url" \
  --dry-run=client -o yaml | kubectl --context "$context" apply -f -

kubectl --context "$context" apply -k deployment/kubernetes/kind
kubectl --context "$context" -n "$namespace" rollout restart deployment/ai-support-api
kubectl --context "$context" -n "$namespace" rollout restart deployment/ai-support-streamlit
kubectl --context "$context" -n "$namespace" rollout status deployment/ai-support-api \
  --timeout=300s
kubectl --context "$context" -n "$namespace" rollout status deployment/ai-support-streamlit \
  --timeout=180s

curl --fail --retry 30 --retry-delay 2 --retry-all-errors http://127.0.0.1:28000/health
AI_SUPPORT_DEMO_LOGIN_CODE="$AI_SUPPORT_DEMO_LOGIN_CODE" \
  uv run python -m ai_support.deployment.verify --base-url http://127.0.0.1:28000

echo
echo "kind deployment and authenticated acceptance verification completed successfully."
echo "API:       http://127.0.0.1:28000"
echo "Streamlit: http://127.0.0.1:28501"
echo "HPA:       kubectl --context ${context} -n ${namespace} get hpa,pods"
