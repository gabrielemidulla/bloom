import type {Config} from '@react-router/dev/config';

import {markdownUrl, pageUrls} from './docs-pages.ts';

export default {
  ssr: false,
  prerender() {
    const pages = pageUrls();
    return [
      ...pages,
      ...pages.map(markdownUrl),
      '/llms.txt',
      '/llms-full.txt',
      '/api/search',
      '/sitemap.xml',
    ];
  },
} satisfies Config;
