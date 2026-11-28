FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
# Core install must succeed. The optional `nlp` extra (design 05 §5.3: bundle
# spaCy small models + embedding backend so self-hosted installs get the
# enhanced lexicon/clustering/PII paths) and model downloads are best-effort:
# every code path degrades to pure python when they are missing, so a flaky
# download must never break the build.
RUN pip install --no-cache-dir .
RUN pip install --no-cache-dir ".[nlp]" || true
RUN python -m spacy download en_core_web_sm || true
RUN python -c "from model2vec import StaticModel; StaticModel.from_pretrained('minishlab/potion-base-8M')" || true
# Alembic assets must ship in the image: init_db()'s Postgres path runs
# `alembic upgrade head` on startup and resolves /app/alembic.ini + /app/alembic
# (db.py locates them next to the app package). Without them the API never
# boots against Postgres (build-audit P1-3).
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
ENV DATABASE_URL=sqlite:////data/testset.db
RUN mkdir -p /data
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
