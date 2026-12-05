import {defineConfig} from '@hey-api/openapi-ts';

// Generates the typed API client from the schema core exports to
// apps/core/openapi.json. Regenerate both with `make api` from the root.
export default defineConfig({
  input: '../core/openapi.json',
  output: 'app/api/generated',
  plugins: [
    // Same origin: the base URL is the page's own (see app/data/api.ts).
    {name: '@hey-api/client-fetch', baseUrl: false, throwOnError: true},
    // Operations resolve to their response body and take one flat object,
    // e.g. `getModule({module_id})`.
    {name: '@hey-api/sdk', responseStyle: 'data', paramsStructure: 'flat'},
  ],
});
