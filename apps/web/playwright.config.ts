import {defineConfig} from '@playwright/test';

import type {Mode} from './e2e/fixtures.ts';

// `pnpm test:e2e` runs e2e/ against a Bloom that is already running: core
// with its model manager, and the dashboard (served by core, or `pnpm dev`).
// BLOOM_URL says where (default http://localhost:4100). `make e2e` starts
// one of its own for it (e2e/stack.sh).
//
// Every test runs twice, once per mode, as that mode's fixture person (see
// e2e/fixtures.ts), one at a time: they share one Bloom.
export default defineConfig<object, {projectMode: Mode}>({
  testDir: 'e2e',
  timeout: 60_000,
  retries: 0,
  workers: 1,
  use: {baseURL: process.env.BLOOM_URL ?? 'http://localhost:4100'},
  projects: [
    // Sets up the first admin, who makes the fixture people.
    {name: 'smoke', testMatch: 'smoke.spec.ts'},
    {
      name: 'simple',
      testIgnore: 'smoke.spec.ts',
      dependencies: ['smoke'],
      use: {projectMode: 'simple'},
    },
    {
      name: 'advanced',
      testIgnore: 'smoke.spec.ts',
      dependencies: ['smoke'],
      use: {projectMode: 'advanced'},
    },
  ],
});
