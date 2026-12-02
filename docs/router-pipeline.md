# Router Pipeline Operations

## Data and labels

Each audience has an independent deterministic dataset containing 600 synthetic tickets over twelve fixed months. Required fields are `ticket_id`, `audience`, `created_date`, subject, description, initially assigned department, rule-based intent, final resolving department, and status.

The final resolving department is the supervised label. Initial assignment has controlled noise to prevent the implementation from assuming that assignment equals resolution. Intent rules operate on keywords and do not derive intent from a department.

Source and derived chronological evaluation CSV files are represented by separate DVC pointer files. The configured development remote is `.dvc-storage`, which is local and ignored by Git.

## Commands

Install exactly the locked environment:

```bash
uv sync --locked
```

There are two execution modes:

- Local `uv run` commands are intended for development, unit tests, and isolated experiments.
- In the hybrid kind deployment, PostgreSQL, MLflow/MinIO, and Mailpit remain in Docker Compose;
  FastAPI and Streamlit run in Kubernetes; and router training runs in a temporary Compose `api`
  container. Run the Compose commands from the repository root on macOS, not inside a live API pod.

The Compose `api` image supplies the locked offline pipeline environment. It does not need to run as
a long-lived web container when the application is served by Kubernetes.

Generate both source datasets and refresh their DVC pointers:

```bash
uv run ai-support data generate --audience all --rows 600
uv run dvc add data/router/student/tickets.csv data/router/staff/tickets.csv
```

Run one independently executable Metaflow pipeline:

```bash
uv run ai-support router train --audience student
uv run ai-support router train --audience staff
```

Run both from data generation through prediction output:

```bash
uv run ai-support routers run-all --generate --rows 600
```

After a run, refresh evaluation pointers and push all four datasets to the configured local remote:

```bash
uv run dvc add data/router/student/evaluation.csv data/router/staff/evaluation.csv
uv run dvc push
uv run dvc status
```

## Five pipeline stages

1. Ingestion loads the configured CSV, validates exact columns, Pydantic row types, unique IDs, audience, departments, and class coverage.
2. Preprocessing sorts chronologically, reserves the newest 20%, and removes any normalized duplicate text from training when it appears in evaluation.
3. Training builds one scikit-learn Pipeline containing the shared text transformer, TF-IDF, and logistic regression.
4. Evaluation reports accuracy, macro-F1, per-department precision/recall/F1, top-k accuracy, confusion matrix, and expected calibration error; configured thresholds form the promotion gate.
5. Registration always logs the run and model artifact. A passing model is registered under its audience-specific name and assigned `candidate`; holdout predictions are written as JSON Lines.

## Tracking and inspection

Each MLflow run records the experiment/run IDs, Git commit and dirty flag, source DVC hash, Metaflow execution ID, configuration, seed, UV lock digest, evaluation dataset version, parameters, metrics, and artifacts.

Start the local UI:

```bash
uv run mlflow server \
  --backend-store-uri sqlite:///artifacts/mlflow/mlflow.db \
  --default-artifact-root ./artifacts/mlflow/files \
  --host 127.0.0.1 --port 5000
```

Do not expose this development server publicly.

For the hybrid deployment, use the already bootstrapped Compose MLflow service instead. Display its
configured host URL with:

```bash
set -a
source .env
set +a
echo "http://127.0.0.1:${AI_SUPPORT_MLFLOW_PORT:-5050}"
```

## Train and deploy a router to kind

Keep the required data plane running:

```bash
docker compose up -d postgres minio mlflow mailpit
```

Build the pipeline image and train one audience in a temporary container:

```bash
docker compose build api
docker compose run --rm --no-deps api \
  ai-support router train --audience student
```

The validation gate registers a passing model as `candidate`; it does not silently replace the
approved runtime model. Inspect the MLflow run, then explicitly promote it:

```bash
docker compose run --rm --no-deps api \
  ai-support router approve --audience student --model-reference candidate
```

The API pods cache loaded models. Restart them so each replica resolves the new `champion` alias:

```bash
kubectl --context docker-desktop -n ai-support \
  rollout restart deployment/ai-support-api
kubectl --context docker-desktop -n ai-support \
  rollout status deployment/ai-support-api --timeout=300s
```

Do **not** run `docker compose up -d --no-deps --force-recreate api` for the kind deployment. That
starts or replaces a separate Compose API and does not update the Kubernetes pods.

Pure retraining does not require a new Kubernetes image because the model is loaded from MLflow. If
application code, dependencies, or runtime router configuration changed, also rebuild and load the
kind image before restarting:

```bash
docker build -t uowd-ai-support:kubernetes .
kind load docker-image uowd-ai-support:kubernetes --name desktop
```

Verify the authenticated vertical slice after the rollout:

```bash
set -a
source .env
set +a
uv run python -m ai_support.deployment.verify \
  --base-url http://127.0.0.1:8000
```

Replace `student` with `staff` for the independent staff router.

## Promotion and rollback

Promotion is a separate approval action:

```bash
uv run ai-support router approve --audience student --model-reference candidate
```

An explicit existing version can be approved instead, which reassigns `champion` without retraining:

```bash
uv run ai-support router approve --audience student --model-reference 1
```

Test an alias or immutable version directly:

```bash
uv run ai-support router predict \
  --audience student \
  --subject 'Timetable missing' \
  --description 'I cannot see my class timetable' \
  --model-reference 1
```

The same commands apply to staff. Automatic production rollback is intentionally not implemented.
For a kind rollback, run the approval command in the one-off Compose container with the required
explicit version, then restart `deployment/ai-support-api` using the commands above.

## Reproduction record

To reproduce a historical result, check out its Git commit, restore the DVC dataset hash from that commit and remote, run `uv sync --locked`, and execute the matching version-controlled configuration. Compare the resulting MLflow run's seed, configuration, lock digest, DVC hash, evaluation version, and metrics with the saved run. Metaflow retains the local execution graph and artifacts under its ignored datastore for development; durable shared metadata is future deployment work.
