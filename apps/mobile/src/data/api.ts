/**
 * The one seam between the app and core: the generated client, set up once.
 * Every operation resolves to its response body or throws an `ApiError`.
 * Screens only ever import `./queries`.
 */

import type {ProblemDetails} from '~/api/generated';
import {client} from '~/api/generated/client.gen';

/** An API error: the problem document core sent, or one made up for it. */
export class ApiError extends Error {
  constructor(readonly problem: ProblemDetails) {
    super(problem.detail || problem.title);
    this.name = 'ApiError';
  }
}

let bearer: string | undefined;

/** Points the client at a paired server, or at none. */
export function setServer(server?: {url: string; token: string}) {
  bearer = server?.token;
  client.setConfig({baseUrl: server?.url});
}

client.interceptors.request.use(request => {
  if (bearer) request.headers.set('Authorization', `Bearer ${bearer}`);
  return request;
});

client.interceptors.error.use((error, response) => {
  const problem = error as Partial<ProblemDetails> | undefined;
  if (problem?.title && problem.status) {
    return new ApiError(problem as ProblemDetails);
  }
  // No problem document: the server is down or something else answered.
  return new ApiError({
    status: response?.status ?? 0,
    code: 'unreachable',
    title: 'Bloom did not answer',
    detail: response
      ? `The server answered ${response.status}. Try again in a moment.`
      : 'Check that Bloom is running and this phone is on the same network.',
  });
});

export * from '~/api/generated/sdk.gen';
