# Runs the same checks as CI, so `make ci` before pushing means a green build.
# `test` needs PostgreSQL at DATABASE_URL (apps/backend/.env); `make db` starts
# the local stack's (needs `.env.local`).

BACKEND := apps/backend
FRONTEND := apps/frontend

.PHONY: ci lint test frontend api api-client compose workflows images db platform deploy

ci: lint test frontend api-client compose workflows

lint:
	cd $(BACKEND) && uv run ruff check . && uv run ruff format --check .

test:
	cd $(BACKEND) && uv run alembic upgrade head && uv run alembic check
	cd $(BACKEND) && uv run pytest

frontend:
	cd $(FRONTEND) && pnpm typecheck && pnpm build

# Exports the backend's OpenAPI schema and regenerates the frontend client.
api:
	cd $(BACKEND) && uv run python -m app.export_openapi
	cd $(FRONTEND) && pnpm gen:api

# Fails, showing the diff, if the committed schema or client is out of date.
api-client: api
	git diff --exit-code -- $(BACKEND)/openapi.json $(FRONTEND)/app/api/generated

compose:
	docker compose --env-file .env.local.example -f docker-compose.local.yml config -q

workflows:
	docker run --rm -v "$(CURDIR)":/repo -w /repo rhysd/actionlint:1.7.12

images:
	docker build -f $(BACKEND)/Dockerfile.prod $(BACKEND)
	docker build -f $(FRONTEND)/Dockerfile.prod $(FRONTEND)

db:
	docker compose --env-file .env.local -f docker-compose.local.yml up -d --wait postgres

# Applies infra/platform: the SSH key and servers every service shares. Once
# per Dokploy. Needs `infra/platform/terraform.tfvars`.
platform:
	terraform -chdir=infra/platform init -input=false
	terraform -chdir=infra/platform apply

# Applies infra/service: staging and production on Dokploy. Needs
# `infra/service/secrets.auto.tfvars` and the servers from `make platform`.
deploy:
	terraform -chdir=infra/service init -input=false
	terraform -chdir=infra/service apply
