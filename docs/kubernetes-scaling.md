# Local Kubernetes Scaling Demonstration

This deployment is an assessment-scale hybrid: kind runs the FastAPI and Streamlit workloads,
while Docker Compose supplies PostgreSQL/pgvector, MLflow/MinIO, and Mailpit. Ollama runs natively
on macOS and is reached from the pods through `host.docker.internal`. It is not a production or
multi-node high-availability design.

## Prerequisites

- Docker Desktop with at least 8 GB memory allocated; 10–12 GB is more comfortable for three API
  pods and the data services.
- kind 0.33.0, `kubectl`, UV, Git, and the native Ollama application. The cluster manifest pins the
  Kubernetes 1.37.0 node image by digest.
- An installed model matching `AI_SUPPORT_OLLAMA_MODEL`, for example:

  ```bash
  ollama serve
  ollama pull llama3.1:latest
  ollama list
  ```

- A `.env` copied from `.env.example`, with every placeholder replaced. Keep
  `AI_SUPPORT_CONTAINER_OLLAMA_HOST=http://host.docker.internal:11434`.

## Bootstrap and verify

From the repository root, run:

```bash
./scripts/bootstrap_kind.sh
```

The script validates native Ollama, builds the UV-locked non-root image, starts the Compose data
plane, creates or updates the `uowd-ai` kind cluster, installs Metrics Server v0.9.1, applies the
Kubernetes resources, and runs an authenticated routing/RAG/chat acceptance check. Secrets are
created from `.env` at runtime and are not stored in the manifests.

Open:

- Streamlit: <http://127.0.0.1:28501>
- FastAPI health: <http://127.0.0.1:28000/health>
- FastAPI documentation: <http://127.0.0.1:28000/docs>

Inspect the deployment and CPU metrics:

```bash
kubectl --context kind-uowd-ai -n ai-support get deployment,hpa,pods
kubectl --context kind-uowd-ai -n ai-support top pods
kubectl --context kind-uowd-ai -n ai-support describe hpa ai-support-api
```

## Run load tests

The load generator authenticates server-side synthetic sessions and supports `router`, `rag`,
`chat`, and `mixed` profiles. It records CSV, history, and HTML results under the ignored
`artifacts/performance` directory.

Single-user behavior:

```bash
./scripts/run_load_test.sh 1 5m mixed artifacts/performance/single-user
```

Concurrent API behavior:

```bash
./scripts/run_load_test.sh 50 5m router artifacts/performance/50-users
```

The report contains request count/throughput, failures/error rate, and p50/p95 latency. At the same
time, capture application CPU and memory with:

```bash
kubectl --context kind-uowd-ai -n ai-support top pods --containers
docker stats --no-stream
```

## Demonstrate threshold-based scaling

Run the repeatable three-stage demonstration:

```bash
./scripts/demonstrate_kind_scaling.sh 50 5m router
```

In another terminal, show the audience the threshold crossing and new pods:

```bash
kubectl --context kind-uowd-ai -n ai-support get hpa,pods -w
```

The script first fixes the HPA at one replica and records a baseline. It then allows one to three
replicas and repeats the same workload while recording HPA, pod, CPU, and memory observations every
15 seconds. Finally, it waits for all three pods to be ready and repeats the workload so cold model
loading is not confused with steady-state performance. It also calls `/health` 30 times and groups
the `X-AI-Support-Instance` header to prove that the Service distributed requests among pods.

The HPA target is 60% of each pod's 250 millicore CPU request—an average of 150 millicores per pod.
When observed utilization remains above that target, Kubernetes increases the API replica count up
to three. Scale-down waits five minutes to avoid oscillation. p95 latency and error rate are measured
service-level indicators; this HPA does not scale directly on them. A Prometheus Adapter and custom
metrics would be required to make latency or queue depth a scaling trigger.

The first verified local run used 20 concurrent users for one minute and observed CPU at 152% of the
request against the 60% target, followed by a scale from one to three ready pods with no failures.
Captured three-pod samples ranged from 77 to 469 millicores and 373 to 553 MiB per API pod.
The one-replica router result was 8,281 requests, 140.11 requests/second, 4 ms p50, and 17 ms p95.
The warm three-replica result was 8,327 requests, 140.78 requests/second, 5 ms p50, and 12 ms p95.
The client workload—not the service—limited throughput at that concurrency, so use 50–100 users and
at least five minutes when demonstrating the throughput ceiling. Preserve the generated files as
machine-specific evidence; do not present these local figures as production capacity.

## Ollama and scaling interpretation

Native Ollama is intentionally one shared inference endpoint. Scaling FastAPI pods improves router,
retrieval, API concurrency, and failure isolation, but it does not multiply LLM inference capacity.
Use the `chat` profile separately to measure the Mac's real generation queue:

```bash
./scripts/run_load_test.sh 5 5m chat artifacts/performance/chat-native-ollama
```

Start with few chat users because a single local model can serialize or memory-limit generation.
For production, inference needs its own measured concurrency limits, queue, replicas or managed
service. Do not infer LLM scalability from the fast router-only result.

Pending email confirmations, message ownership, feedback, and privacy-safe audit events are stored
in PostgreSQL, so a request may safely reach a different API pod. The deterministic profile SQLite
database is read-only after pod initialization. The Hugging Face cache uses a single-node kind PVC;
it is not a multi-node ReadWriteMany storage design.

## Cleanup and troubleshooting

Delete only the kind compute plane:

```bash
kind delete cluster --name uowd-ai
```

Stop the separate data plane without deleting its named volumes:

```bash
docker compose down
```

- If HPA shows `<unknown>`, wait for Metrics Server, then check
  `kubectl --context kind-uowd-ai -n kube-system logs deployment/metrics-server`.
- If chat fails, check `curl http://127.0.0.1:11434/api/version`, `ollama list`, and the configured
  model name. There is deliberately no Ollama container.
- If a pod is pending, increase Docker Desktop memory and inspect `kubectl describe pod`.
- New pods load router and embedding models on first use. Compare the transition run with the warm
  three-replica run instead of hiding cold-start latency.

