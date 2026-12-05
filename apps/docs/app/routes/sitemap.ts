import {site} from '~/lib/agent';
import {source} from '~/lib/source';

export function loader() {
  const urls = source
    .getPages()
    .map((page) => page.url)
    .sort()
    .map((url) => `  <url><loc>${site}${url}</loc></url>`);
  const xml =
    '<?xml version="1.0" encoding="UTF-8"?>\n' +
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' +
    `${urls.join('\n')}\n</urlset>\n`;
  return new Response(xml, {
    headers: {'Content-Type': 'application/xml; charset=utf-8'},
  });
}
