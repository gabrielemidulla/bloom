#!/bin/sh
# Runs the e2e suite against a Bloom of its own: core, serving the built
# dashboard (`make web` first), with core's test fake as the model manager
# behind the storyteller in models.py. Needs BLOOM_DATABASE_URL, a database
# the run may fill. Arguments go to Playwright.
set -eu

repo=$(cd "$(dirname "$0")/../../.." && pwd)
port=${E2E_PORT:-4400}
data=$(mktemp -d)
# `uv run` does not pass the signal on: its children are stopped too.
stop() {
  for pid in $pids; do pkill -P "$pid"; kill "$pid"; done 2>/dev/null
  # Core is still stopping its modules, which write here until they exit;
  # a leftover temporary directory is no reason to fail a green run.
  wait $pids 2>/dev/null || true
  rm -rf "$data" || true
}
pids=
trap stop EXIT INT TERM

cd "$repo/apps/core"
# Everything core reads is set here, so a developer's .env changes nothing.
export BLOOM_SECRET_KEY=e2e BLOOM_DATA_DIR="$data" \
  BLOOM_CORE_URL=http://127.0.0.1:$port \
  BLOOM_MODELS_URL=http://127.0.0.1:$((port + 1)) \
  BLOOM_MODELS_TOKEN=models-secret \
  BLOOM_WEB_DIR=../web/build/client BLOOM_SDK_JS_DIR=../../packages/ui/dist \
  BLOOM_PUBLIC_URL= BLOOM_SETUP_TOKEN= BLOOM_LAUNCHER_SOCKET=
uv run alembic upgrade head
uv run uvicorn tests.fake_models:app --port $((port + 2)) \
  --log-level warning &
pids="$pids $!"
BLOOM_E2E_UPSTREAM=http://127.0.0.1:$((port + 2)) \
  uv run uvicorn --app-dir ../web/e2e models:app --port $((port + 1)) \
  --log-level warning &
pids="$pids $!"
uv run uvicorn app.main:app --port $port --log-level warning &
pids="$pids $!"

until curl -sf http://127.0.0.1:$port/healthz >/dev/null; do sleep 1; done
cd "$repo/apps/web"
BLOOM_URL=http://127.0.0.1:$port pnpm test:e2e "$@"
