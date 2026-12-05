import {defineConfig} from '@hey-api/openapi-ts';

// Generates the typed API client from the schema core exports to
// apps/core/openapi.json. Regenerate both with `make api` from the root.
export default defineConfig({
  input: '../core/openapi.json',
  output: 'app/api/generated',
  plugins: [
    // The base URL is set at runtime in app/api/index.ts.
    {name: '@hey-api/client-fetch', baseUrl: false, throwOnError: true},
    '@hey-api/sdk',
  ],
});
