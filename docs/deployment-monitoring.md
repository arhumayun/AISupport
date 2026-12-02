# Deployment, Monitoring, and Rollback

## Configure and start

Copy `.env.example` to `.env`, replace all credential and session placeholders, then run the
complete build, model/index bootstrap, startup, and authenticated acceptance verification:

```bash
./scripts/bootstrap_demo.sh --pull-model
```

Omit `--pull-model` after the configured model is installed in native Ollama. See
`operations-report.md` for the release gate, alert thresholds, maintenance ownership, cost,
limitations, and reflection.

The application is available at Streamlit `127.0.0.1:8501` and FastAPI
`127.0.0.1:8000`. MLflow (`5050`), MinIO (`9000`/`9001`), Prometheus (`9090`), Grafana
(`3000`) and Mailpit (`8025`/`1025`) bind only to loopback. Native Ollama listens on its normal
loopback port (`11434`) and containers reach it through `host.docker.internal`. PostgreSQL is
not published. Compose's `backend` network is internal; services with loopback ports also
join a separate admin bridge because Docker cannot publish a port from an internal-only
network. Replace the assessment passwords; the defaults are intentionally conspicuous and
unsuitable for a shared host.

All published host ports can be changed with the `AI_SUPPORT_*_PORT` settings listed in
`.env.example`. Internal service ports and service-to-service URLs do not change. This is useful for
an isolated rehearsal when another local stack already owns a default loopback port.

MLflow uses host port `5050` because macOS AirPlay commonly reserves `5000`; it still listens
on port `5000` inside the private Compose network.

The first build compiles the pinned final MinIO release from its immutable official source
commit because upstream withdrew public images. It also builds the API strictly from
`uv.lock`. The API image runs as non-root UID/GID 10001. Install a native Ollama model explicitly:

```bash
ollama pull llama3.1:latest
```

This is intentionally never automatic. Stop without deleting data using `docker compose
down`. Delete named volumes only as an explicit data-destruction operation.

For the Docker Desktop Kubernetes deployment, HPA demonstration, concurrent Locust tests, and
CPU/memory collection, follow `kubernetes-scaling.md`. Its bootstrap keeps Ollama native and scales
only the application compute pods, which are visible in Docker Desktop under `ai-support`.

## Verify and measure

```bash
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/metrics
uv run ai-support benchmark-api --requests 100 \
  --output docs/performance-baseline.json
uv run ai-support catalog build
```

Prometheus recording rules calculate API p50/p95 latency and error rate plus RAG and LLM p95
latency. Grafana provisions `UOWD AI Support Overview`. Its dashboard shows actual collected
series; no sample or fabricated time series are included. The generated experiment catalog
at `artifacts/catalog/experiments.jsonl` contains Git, DVC, Metaflow, MLflow, environment,
evaluation, configuration, metric, model, and RAG release references for future export.

The checked-in `performance-baseline.json` is a real 100-request sequential measurement of
the containerized `/health` endpoint on the arm64 development host on 2026-11-24. It recorded
0 errors, 0.678 ms p50, and 1.315 ms p95. This is a smoke baseline for that machine, not a
chat/RAG throughput claim or a production capacity estimate.

## Reproduce and roll back

Use the Git commit, `uv.lock` digest, DVC hash, configuration, random seed, evaluation version,
Metaflow ID, and MLflow run ID recorded in a manifest to reproduce an experiment. Restore its
Git revision, run `uv sync --locked`, retrieve the matching DVC data, and rerun the relevant
documented flow. Compare the new run instead of silently replacing the old artifact.

Router rollback is explicit and uses an already registered MLflow version or alias:

```bash
uv run ai-support router approve --audience student --model-reference 3
```

RAG rollback selects an immutable release that already passed its gate:

```bash
uv run ai-support rag select-release --audience student \
  --release-id ae122094e87aa5d47549352f
```

Restart the API after a version selection so its version gauges and cached services match.
Neither path performs automatic rollback.

## Troubleshooting

- `docker compose config` fails: ensure `.env` syntax is valid and Docker Compose v2 is used.
- API waits for MLflow: inspect `docker compose logs postgres minio-init minio mlflow`.
- RAG is unavailable: confirm PostgreSQL is healthy and the selected release was indexed into
  that database; a manifest alone is not an index backup.
- Ollama errors: run `ollama list`, verify `curl http://127.0.0.1:11434/api/version`, and install
  the configured native model.
- Mail is absent: only confirmed drafts are sent, and recipients must end in `example.test`.
- Grafana is empty: call the API, then confirm Prometheus target health at `127.0.0.1:9090`.
