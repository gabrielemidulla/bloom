import {reactRouter} from '@react-router/dev/vite';
import tailwindcss from '@tailwindcss/vite';
import {defineConfig, loadEnv} from 'vite';

export default defineConfig(({mode}) => {
  const {BACKEND_URL = 'http://127.0.0.1:4100'} = loadEnv(
    mode,
    process.cwd(),
    '',
  );
  return {
    plugins: [tailwindcss(), reactRouter()],
    resolve: {tsconfigPaths: true},
    server: {
      // Module UIs have an opaque origin; Vite's own CORS handling would
      // answer their preflights and refuse them. Core answers instead.
      cors: false,
      // Core serves the API, module UIs and the SDK; the dashboard's own
      // /modules/:id page must stay with the SPA.
      proxy: {
        '/api': {
          target: BACKEND_URL,
          // The proxy leaves a streamed response open when core goes away
          // mid-stream, so /events would never end and never reconnect.
          configure: proxy =>
            proxy.on('proxyRes', (upstream, _request, response) =>
              upstream.on('close', () => {
                if (!response.writableEnded) response.destroy();
              }),
            ),
        },
        '/sdk': BACKEND_URL,
        '^/modules/[^/]+/ui(/|$)': BACKEND_URL,
      },
    },
  };
});
