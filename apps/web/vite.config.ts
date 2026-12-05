import {reactRouter} from '@react-router/dev/vite';
import tailwindcss from '@tailwindcss/vite';
import {defineConfig, loadEnv} from 'vite';

import {bloomDev} from './dev/vite-plugin.ts';

export default defineConfig(({mode}) => {
  const {BACKEND_URL} = loadEnv(mode, process.cwd(), '');
  return {
    plugins: [tailwindcss(), reactRouter(), bloomDev()],
    resolve: {tsconfigPaths: true},
    server: {
      // Core serves the API, module UIs and the SDK; the dashboard's own
      // /modules/:id page must stay with the SPA.
      proxy: BACKEND_URL
        ? {'/api': BACKEND_URL, '^/modules/[^/]+/ui/': BACKEND_URL}
        : undefined,
    },
  };
});
