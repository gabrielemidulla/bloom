import {defineConfig} from '@hey-api/openapi-ts';

// Generates the typed API client from the schema core exports to
// apps/core/openapi.json. Regenerate with `make api` from the root.
export default defineConfig({
  input: '../core/openapi.json',
  output: 'src/api/generated',
  plugins: [
    // The base URL is the paired server's, set at run time (src/data/api.ts).
    {name: '@hey-api/client-fetch', baseUrl: false, throwOnError: true},
    // Operations resolve to their response body and take one flat object,
    // e.g. `createUiToken({module_id})`.
    {name: '@hey-api/sdk', responseStyle: 'data', paramsStructure: 'flat'},
  ],
});
