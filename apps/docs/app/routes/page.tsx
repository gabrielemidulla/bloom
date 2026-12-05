import defaultMdxComponents from 'fumadocs-ui/mdx';
import {useFumadocsLoader} from 'fumadocs-core/source/client';
import {DocsLayout} from 'fumadocs-ui/layouts/docs';
import {
  DocsBody,
  DocsDescription,
  DocsPage,
  DocsTitle,
} from 'fumadocs-ui/layouts/docs/page';

import {CopyPage} from '~/components/copy-page';
import {Logo} from '~/components/logo';
import {docs, source} from '~/lib/source';
import {markdownUrl} from '~/lib/urls';

export async function loader({request}: {request: Request}) {
  const parts = new URL(request.url).pathname.split('/').filter(Boolean);
  const page = source.getPage(parts);
  if (!page) throw new Response('Not found', {status: 404});
  return {
    path: page.path,
    url: page.url,
    pageTree: await source.serializePageTree(source.getPageTree()),
  };
}

function Content({path, url}: {path: string; url: string}) {
  const page = docs.docs.find((item) => item.info.path === path);
  if (!page) throw new Error(`unknown page: ${path}`);
  const Mdx = page.body;
  const title = url === '/' ? 'Bloom Docs' : `${page.title} · Bloom Docs`;
  return (
    <DocsPage toc={page.toc}>
      <title>{title}</title>
      <meta name="description" content={page.description ?? ''} />
      <DocsTitle>{page.title}</DocsTitle>
      <DocsDescription>{page.description}</DocsDescription>
      <CopyPage href={markdownUrl(url)} />
      <DocsBody>
        <Mdx components={defaultMdxComponents} />
      </DocsBody>
    </DocsPage>
  );
}

export default function Page({
  loaderData,
}: {
  loaderData: {path: string; url: string; pageTree: object};
}) {
  const data = useFumadocsLoader(loaderData as never) as typeof loaderData & {
    pageTree: ReturnType<typeof source.getPageTree>;
  };
  return (
    <DocsLayout
      tree={data.pageTree}
      nav={{
        title: (
          <span className="flex items-center gap-2.5">
            <Logo className="size-5" />
            <span className="text-base font-semibold tracking-tight">Bloom</span>
            <span className="rounded-full border border-fd-border px-2 py-0.5 text-xs text-fd-muted-foreground">
              Docs
            </span>
          </span>
        ),
      }}
    >
      <Content path={data.path} url={data.url} />
    </DocsLayout>
  );
}
