import path from 'node:path';

import {reactRouter} from '@react-router/dev/vite';
import tailwindcss from '@tailwindcss/vite';
import {fumadocsMdx} from 'fumadocs-mdx/vite';
import {defineConfig} from 'vite';

export default defineConfig({
  plugins: [fumadocsMdx(), tailwindcss(), reactRouter()],
  resolve: {
    tsconfigPaths: true,
    alias: [
      {
        find: 'fumadocs-mdx:collections/server',
        replacement: path.resolve(import.meta.dirname, '.source/server.ts'),
      },
    ],
  },
  server: {host: true, port: 4103, strictPort: true},
});
