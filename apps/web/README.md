# Bloom dashboard

The React Router SPA core serves at `/`. It talks to core only through the
client generated from `apps/core/openapi.json` (`make api` at the root).

```sh
pnpm dev          # proxies /api, /sdk and module UIs to core (BACKEND_URL, default :4100)
pnpm test         # unit tests (node --test)
pnpm test:e2e     # e2e against a running Bloom (BLOOM_URL, default :4100)
```

`pnpm test:e2e` sets up the first admin on a fresh instance (pass
`BLOOM_SETUP_TOKEN` if the server needs one), or signs in as
`E2E_EMAIL`/`E2E_PASSWORD`, and checks the modules list. Run
`pnpm exec playwright install chromium` once beforehand.

`e2e/manage.spec.ts` runs after the smoke test, as the same admin. It creates
a role and gives it to a new person, adds a connector against a fake MCP
server it starts on this machine (`e2e/fake-mcp.ts`, port `E2E_MCP_PORT`,
default 4139, which core must be able to reach), approves a call from
Activity, and approves and denies calls from inside a module's frame through
the host's dialog. The calls come from the `e2e/asker` fixture module (a page
on the frozen `/sdk/v1/bloom.js` bridge, no build), which the test
installs from its path on first run, so core and the test must share a disk;
the install builds the module's environment with uv and takes a minute.
`--project manage --no-deps` runs it alone against an existing admin.

`node e2e/fake-mcp.ts 4128` serves the same fake servers for development.
