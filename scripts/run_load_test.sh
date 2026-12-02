#!/usr/bin/env bash
set -euo pipefail

if [[ -f .env ]]; then
  set -a
  source .env
  set +a
fi

users="${1:-1}"
duration="${2:-5m}"
profile="${3:-mixed}"
output="${4:-artifacts/performance/${profile}-${users}-users}"
host="${AI_SUPPORT_LOAD_HOST:-${AI_SUPPORT_KUBERNETES_API_URL:-http://127.0.0.1:8000}}"

if [[ -z "${AI_SUPPORT_DEMO_LOGIN_CODE:-}" ]]; then
  echo "Export AI_SUPPORT_DEMO_LOGIN_CODE before running a load test." >&2
  exit 2
fi
if [[ ! "$users" =~ ^[1-9][0-9]*$ ]]; then
  echo "users must be a positive integer" >&2
  exit 2
fi
if [[ ! "$profile" =~ ^(mixed|router|rag|chat)$ ]]; then
  echo "profile must be mixed, router, rag, or chat" >&2
  exit 2
fi

mkdir -p "$(dirname "$output")"
export AI_SUPPORT_LOAD_PROFILE="$profile"
uv run locust \
  --locustfile tests/performance/locustfile.py \
  --headless \
  --users "$users" \
  --spawn-rate "${AI_SUPPORT_LOAD_SPAWN_RATE:-2}" \
  --run-time "$duration" \
  --host "$host" \
  --csv "$output" \
  --csv-full-history \
  --html "${output}.html" \
  --exit-code-on-error 1
