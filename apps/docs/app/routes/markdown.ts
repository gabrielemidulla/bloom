import {pageForMarkdownPath, pageMarkdown} from '~/lib/agent';

export async function loader({request}: {request: Request}) {
  const page = pageForMarkdownPath(new URL(request.url).pathname);
  if (!page) throw new Response('Not found', {status: 404});
  return new Response(await pageMarkdown(page), {
    headers: {'Content-Type': 'text/markdown; charset=utf-8'},
  });
}
