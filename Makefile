# Runs the same checks as CI, so `make ci` before pushing means a green build.
# `test` needs PostgreSQL at BLOOM_DATABASE_URL (apps/core/.env); `make db`
# starts one on port 54329.

PYTHON_PROJECTS := apps/core apps/models packages/sdk-py
MODULES := modules/chat modules/hello modules/voice

.PHONY: ci install lint lint-python lint-node test sandbox-test web mobile docs api api-client compose workflows images db

ci: lint test sandbox-test web mobile api-client compose workflows

install:
	for p in $(PYTHON_PROJECTS); do (cd $$p && uv sync --locked) || exit 1; done
	pnpm install --frozen-lockfile
	cd apps/mobile && pnpm install --frozen-lockfile
	cd apps/docs && pnpm install --frozen-lockfile

lint: lint-python lint-node

lint-python:
	for p in $(PYTHON_PROJECTS); do (cd $$p && uv run ruff check . && uv run ruff format --check .) || exit 1; done

# Every project of the pnpm workspace: @bloom/ui, the dashboard, module UIs.
lint-node:
	pnpm --recursive lint

test:
	cd apps/core && uv run alembic upgrade head && uv run alembic check
	for p in $(PYTHON_PROJECTS) $(MODULES); do (cd $$p && uv run pytest) || exit 1; done

# Proves the module sandbox: builds core's image, runs it with Docker's
# default security options and attacks it from hostile modules. Needs Docker,
# the internet and PostgreSQL; the database is emptied, the image removed.
SANDBOX_DATABASE_URL ?= postgresql+psycopg://bloom:bloom@localhost:54329/bloom_sandbox_test
SANDBOX_IMAGE := bloom-core:sandbox-test
sandbox-test:
	cd apps/core && BLOOM_SANDBOX_DATABASE_URL=$(SANDBOX_DATABASE_URL) \
		BLOOM_SANDBOX_IMAGE=$(SANDBOX_IMAGE) uv run pytest sandbox_tests; \
		status=$$?; docker image rm $(SANDBOX_IMAGE) >/dev/null 2>&1; exit $$status

# @bloom/ui, the dashboard and the module UIs; packages/ui/dist is /sdk/v1.
web:
	pnpm --recursive typecheck
	pnpm --recursive build

# The mobile app is outside the pnpm workspace: Expo pins its own toolchain.
mobile:
	cd apps/mobile && pnpm typecheck && pnpm lint

docs:
	cd apps/docs && pnpm check:reference && pnpm typecheck && pnpm build && pnpm check:links

# Exports the OpenAPI schemas and regenerates the dashboard's and the mobile
# app's clients and the first-party modules' (`bloom-module gen` writes
# ui/openapi.json and builds).
api:
	cd apps/models && uv run python -m app.export_openapi
	cd apps/core && uv run python -m app.export_openapi
	cd apps/web && pnpm gen:api
	cd apps/mobile && pnpm gen:api
	for m in $(MODULES); do (cd $$m && uv run bloom-module gen) || exit 1; done

# Fails, showing the diff, if a committed schema or a client is out of date.
api-client: api
	git diff --exit-code -- apps/core/openapi.json apps/models/openapi.json \
		apps/web/app/api/generated apps/mobile/src/api/generated \
		'modules/*/ui/openapi.json' 'modules/*/ui/src/api'

compose:
	BLOOM_POSTGRES_PASSWORD=x BLOOM_SECRET_KEY=x BLOOM_MODELS_TOKEN=x \
		docker compose -f compose.yaml -f compose.gpu.yaml config -q

workflows:
	docker run --rm -v "$(CURDIR)":/repo -w /repo rhysd/actionlint:1.7.12

images:
	docker build -f apps/core/Dockerfile .
	docker build -f apps/models/Dockerfile .

db:
	docker start bloom-dev-postgres 2>/dev/null || docker run -d --name bloom-dev-postgres \
		-e POSTGRES_USER=bloom -e POSTGRES_PASSWORD=bloom -e POSTGRES_DB=bloom \
		-p 54329:5432 postgres:18-alpine
