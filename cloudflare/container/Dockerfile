# Cloudflare Container image for the Python pipeline (job runner).
# Multi-stage port of backend/Dockerfile's shape: deps (incl. the `nlp` extras
# so spaCy/sklearn/presidio/model2vec run at full strength) are installed in a
# builder stage, then the app ships lean in the final image.
# NOTE: wrangler fixes the docker build context to this directory (wrangler.jsonc
# containers[].image = "./container"), so the backend sources must be staged
# here first:  sh cloudflare/container/stage_backend.sh   (prebuild/predeploy
# npm scripts do this automatically). Verify manually with:
#   sh stage_backend.sh && docker build -t testset-pipeline .
FROM python:3.12-slim AS builder
WORKDIR /build
# pip install needs the package source (setuptools auto-discovery of `app`).
COPY .stage/pyproject.toml ./
COPY .stage/app ./app
RUN pip install --no-cache-dir --prefix=/install . \
 && pip install --no-cache-dir --prefix=/install ".[nlp]" || true

FROM python:3.12-slim
WORKDIR /app
# Runtime deps from the builder (core + nlp extras, best-effort like backend/).
COPY --from=builder /install /usr/local
# Alembic assets ship for parity with the backend image (unused by the runner;
# keeps the image drop-in compatible with the self-hosted shape).
COPY .stage/alembic.ini ./
COPY .stage/alembic ./alembic
COPY .stage/app ./app
COPY job_runner.py ./job_runner.py
# Runner-local sqlite scratch for §8.2 llm_calls logging (D1 is the source of
# truth; the Workflow copies the rollup + rows back).
ENV DATABASE_URL=sqlite:////tmp/runner.db \
    PYTHONUNBUFFERED=1
# Best-effort model caches — every code path degrades to pure python when
# missing (backend/Dockerfile contract), so a flaky download never breaks the build.
RUN python -m spacy download en_core_web_sm || true
RUN python -c "from model2vec import StaticModel; StaticModel.from_pretrained('minishlab/potion-base-8M')" || true
RUN mkdir -p /tmp
EXPOSE 8000
CMD ["uvicorn", "job_runner:app", "--host", "0.0.0.0", "--port", "8000"]
