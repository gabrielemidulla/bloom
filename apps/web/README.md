# Bloom dashboard

The React Router SPA core serves at `/`. It talks to core only through the
client generated from `apps/core/openapi.json` (`make api` at the root).

```sh
pnpm dev          # proxies /api, /sdk and module UIs to core (BACKEND_URL, default :4100)
pnpm test:e2e     # smoke test against a running Bloom (BLOOM_URL, default :4100)
```

`pnpm test:e2e` sets up the first admin on a fresh instance (pass
`BLOOM_SETUP_TOKEN` if the server needs one), or signs in as
`E2E_EMAIL`/`E2E_PASSWORD`, and checks the modules list. Run
`pnpm exec playwright install chromium` once beforehand.
