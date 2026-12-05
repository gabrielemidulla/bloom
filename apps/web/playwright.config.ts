import {defineConfig} from '@playwright/test';

// `pnpm test:e2e` runs e2e/ against a Bloom that is already running: core
// with its model manager, and the dashboard (served by core, or `pnpm dev`).
// BLOOM_URL says where (default http://localhost:4100).
export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  retries: 0,
  use: {baseURL: process.env.BLOOM_URL ?? 'http://localhost:4100'},
  projects: [
    // Sets up the admin that the other tests sign in as.
    {name: 'smoke', testMatch: 'smoke.spec.ts'},
    {name: 'manage', testMatch: 'manage.spec.ts', dependencies: ['smoke']},
    {name: 'chat', testMatch: 'chat.spec.ts', dependencies: ['smoke']},
  ],
});
