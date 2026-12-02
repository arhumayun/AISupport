#!/usr/bin/env bash
set -euo pipefail

users="${1:-30}"
duration="${2:-3m}"
profile="${3:-router}"
namespace="ai-support"
deployment="ai-support-api"
output_dir="artifacts/performance/kubernetes-scaling"

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi
context="${AI_SUPPORT_KUBERNETES_CONTEXT:-docker-desktop}"
if [[ -z "${AI_SUPPORT_DEMO_LOGIN_CODE:-}" ]]; then
  echo "AI_SUPPORT_DEMO_LOGIN_CODE must be exported or present in .env." >&2
  exit 2
fi

mkdir -p "$output_dir"
export AI_SUPPORT_LOAD_HOST="${AI_SUPPORT_KUBERNETES_API_URL:-http://127.0.0.1:8000}"
export AI_SUPPORT_LOAD_WAIT_MIN="${AI_SUPPORT_LOAD_WAIT_MIN:-0.05}"
export AI_SUPPORT_LOAD_WAIT_MAX="${AI_SUPPORT_LOAD_WAIT_MAX:-0.20}"

echo "Stage 1: holding one replica for the baseline."
kubectl --context "$context" -n "$namespace" patch hpa "$deployment" --type=merge \
  -p '{"spec":{"minReplicas":1,"maxReplicas":1}}'
kubectl --context "$context" -n "$namespace" scale deployment "$deployment" --replicas=1
kubectl --context "$context" -n "$namespace" rollout status deployment/"$deployment" \
  --timeout=180s
./scripts/run_load_test.sh "$users" "$duration" "$profile" \
  "$output_dir/one-replica"

echo "Stage 2: allowing HPA to scale from one to three replicas at 60% average CPU."
kubectl --context "$context" -n "$namespace" patch hpa "$deployment" --type=merge \
  -p '{"spec":{"minReplicas":1,"maxReplicas":3}}'

./scripts/run_load_test.sh "$users" "$duration" "$profile" \
  "$output_dir/autoscaled" &
load_pid=$!
while kill -0 "$load_pid" 2>/dev/null; do
  {
    date -u +%Y-%m-%dT%H:%M:%SZ
    kubectl --context "$context" -n "$namespace" get hpa "$deployment"
    kubectl --context "$context" -n "$namespace" top pods -l app.kubernetes.io/name=ai-support-api
    kubectl --context "$context" -n "$namespace" get pods \
      -l app.kubernetes.io/name=ai-support-api -o wide
  } | tee -a "$output_dir/scaling-observations.txt"
  sleep 15
done
wait "$load_pid"

echo "Stage 3: measuring the same workload after all three replicas are warm."
ready_replicas=0
for _ in {1..36}; do
  ready_replicas="$(kubectl --context "$context" -n "$namespace" get deployment "$deployment" \
    -o jsonpath='{.status.readyReplicas}')"
  ready_replicas="${ready_replicas:-0}"
  if (( ready_replicas >= 3 )); then
    break
  fi
  sleep 5
done
if (( ready_replicas < 3 )); then
  echo "HPA did not produce three ready replicas within 180 seconds." >&2
  exit 1
fi
./scripts/run_load_test.sh 6 15s "$profile" "$output_dir/warmup" >/dev/null
./scripts/run_load_test.sh "$users" "$duration" "$profile" \
  "$output_dir/three-replica-steady"

echo "Observed API instances through the Kubernetes Service:"
for _ in {1..30}; do
  curl --fail --silent --show-error --dump-header - "${AI_SUPPORT_LOAD_HOST}/health" \
    --output /dev/null | awk -F': ' 'tolower($1) == "x-ai-support-instance" {print $2}' \
    | tr -d '\r'
done | sort | uniq -c | tee "$output_dir/instance-distribution.txt"

echo "Scaling evidence is in $output_dir. Compare one-replica_stats.csv with"
echo "three-replica-steady_stats.csv. Use autoscaled_stats.csv and"
echo "scaling-observations.txt to show the threshold crossing and scale-up transition."
