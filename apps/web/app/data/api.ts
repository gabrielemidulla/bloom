/**
 * The one seam between the dashboard and core: the generated client, set up
 * once. Every operation resolves to its response body or throws an
 * `ApiError`. Screens only ever import `./queries`.
 */

import {client} from '~/api/generated/client.gen';

import {ApiError, type Problem} from './types';

client.interceptors.error.use((error, response) => {
  const problem = error as Partial<Problem> | undefined;
  if (problem?.title && problem.status) return new ApiError(problem as Problem);
  // No problem document: the server is down or a proxy answered.
  return new ApiError({
    status: response?.status ?? 0,
    code: 'unreachable',
    title: 'Bloom did not answer',
    detail: response
      ? `The server answered ${response.status}. Try again in a moment.`
      : 'Check that Bloom is running and this device is online.',
  });
});

export * from '~/api/generated/sdk.gen';
// For URLs a browser fetches itself, as an `<img>`'s.
export {client};
