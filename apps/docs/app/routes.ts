import {index, route, type RouteConfig} from '@react-router/dev/routes';

import {markdownUrl, pageUrls} from '../docs-pages.ts';

// Every page has a markdown twin at <page>.md, for agents and "Copy page".
const markdown = pageUrls().map((url) => {
  const file = markdownUrl(url).slice(1);
  return route(file, 'routes/markdown.ts', {id: `markdown:${file}`});
});

export default [
  route('llms.txt', 'routes/llms-txt.ts'),
  route('llms-full.txt', 'routes/llms-full.ts'),
  route('sitemap.xml', 'routes/sitemap.ts'),
  route('api/search', 'routes/search.ts'),
  ...markdown,
  index('routes/page.tsx'),
  route('*', 'routes/page.tsx', {id: 'routes/page-splat'}),
] satisfies RouteConfig;
