/**
 * Dev-only stand-ins for what core serves next to the dashboard, so the
 * module bridge can be exercised end to end before core exists:
 *
 *   /sdk/v1/*              the built @bloom/sdk (packages/sdk-js/dist)
 *   /modules/{id}/ui/*     a demo module page, sandboxed like the real thing
 *   /api/modules/{id}/*    an echo that insists on the module token
 *
 * A module page has an opaque origin, so everything it loads is cross-origin
 * and needs CORS headers. Core has to send the same ones.
 */

import {createReadStream, existsSync, statSync} from 'node:fs';
import type {ServerResponse} from 'node:http';
import {extname, join, resolve} from 'node:path';
import type {Plugin} from 'vite';

const SDK_DIR = resolve(import.meta.dirname, '../../../packages/sdk-js/dist');
const DEMO_DIR = resolve(import.meta.dirname, 'demo-module');

const TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.woff2': 'font/woff2',
};

function sendFile(res: ServerResponse, root: string, path: string) {
  const file = join(root, path === '' ? 'index.html' : path);
  if (!file.startsWith(root) || !existsSync(file) || !statSync(file).isFile()) {
    res.statusCode = 404;
    res.end('Not found. Did you run `pnpm build` in packages/sdk-js?');
    return;
  }
  res.setHeader('Content-Type', TYPES[extname(file)] ?? 'text/plain');
  createReadStream(file).pipe(res);
}

export function bloomDev(): Plugin {
  return {
    name: 'bloom-dev',
    apply: 'serve',
    // Vite's own CORS handling answers preflights first and refuses the
    // opaque origin; the middleware below sets the headers itself.
    config: () => ({server: {cors: false}}),
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const {pathname} = new URL(req.url ?? '/', 'http://localhost');
        const sdk = pathname.match(/^\/sdk\/v1\/(.*)$/);
        const ui = pathname.match(/^\/modules\/[^/]+\/ui\/(.*)$/);
        const api = pathname.match(/^\/api\/modules\/([^/]+)(\/.*)$/);
        if (!sdk && !ui && !api) return next();

        res.setHeader('Access-Control-Allow-Origin', '*');
        res.setHeader('Access-Control-Allow-Headers', '*, Authorization');
        res.setHeader('Access-Control-Allow-Methods', '*');
        if (req.method === 'OPTIONS') {
          res.statusCode = 204;
          return res.end();
        }
        if (sdk) return sendFile(res, SDK_DIR, sdk[1]);
        if (ui) {
          res.setHeader(
            'Content-Security-Policy',
            'sandbox allow-scripts allow-forms allow-downloads',
          );
          return sendFile(res, DEMO_DIR, ui[1]);
        }

        const [, id, path] = api!;
        const authorised = req.headers.authorization?.startsWith(
          `Bearer fixture-${id}-`,
        );
        res.statusCode = authorised ? 200 : 401;
        res.setHeader(
          'Content-Type',
          authorised ? 'application/json' : 'application/problem+json',
        );
        res.end(
          JSON.stringify(
            authorised
              ? {module: id, path, method: req.method, authorised: true}
              : {
                  status: 401,
                  code: 'invalid_token',
                  title: 'The module token is missing or not valid',
                },
          ),
        );
      });
    },
  };
}
