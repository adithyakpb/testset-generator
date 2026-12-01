#!/bin/sh
# Stage the backend sources into the container build context.
# wrangler fixes the docker build context to the image directory
# (wrangler.jsonc containers[].image = "./container"), so backend/app,
# backend/alembic and pyproject.toml must be copied in before the build.
# Runs automatically via the "prebuild"/"predeploy" npm scripts; safe to
# re-run (overwrites, never deletes anything outside .stage).
set -eu
cd "$(dirname "$0")/../.."   # repo root = cloudflare/container/../..
ROOT="$(pwd)"
DEST="$ROOT/cloudflare/container/.stage"
mkdir -p "$DEST"
rm -rf "$DEST/app" "$DEST/alembic"
cp "$ROOT/backend/pyproject.toml" "$DEST/"
cp "$ROOT/backend/alembic.ini" "$DEST/"
cp -r "$ROOT/backend/app" "$DEST/app"
cp -r "$ROOT/backend/alembic" "$DEST/alembic"
cp -r "$ROOT/backend/alembic" "$DEST/alembic"
echo "staged backend sources -> $DEST"
