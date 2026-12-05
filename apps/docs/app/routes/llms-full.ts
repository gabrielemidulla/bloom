import {llmsFull} from '~/lib/agent';

export async function loader() {
  return new Response(await llmsFull(), {
    headers: {'Content-Type': 'text/plain; charset=utf-8'},
  });
}
