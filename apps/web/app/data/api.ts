/**
 * The one seam between the dashboard and core's API.
 *
 * Today it re-exports the fixtures. When core's OpenAPI schema lands, run
 * `make api` and re-export the generated operations from `~/api` here
 * instead, then delete `./fixtures`. Screens only ever import `./queries`.
 */
export * from './fixtures/api';
