import assert from 'node:assert/strict';
import {test} from 'node:test';

import {QueryClient} from '@tanstack/react-query';

import type {Download} from './types';

import {patchDownload} from './patches.ts';

const KEY = ['models', 'downloads'];

const download = (id: string, progress: number) =>
  ({id, progress}) as unknown as Download;

void test('a download does not make a list that was never read', () => {
  const client = new QueryClient();
  patchDownload(client, download('a', 0.5));
  assert.equal(client.getQueryData(KEY), undefined);
});

void test('a download replaces itself, or joins the list', () => {
  const client = new QueryClient();
  client.setQueryData(KEY, [download('a', 0.1), download('b', 0.2)]);
  patchDownload(client, download('a', 0.5));
  patchDownload(client, download('c', 0));
  assert.deepEqual(client.getQueryData(KEY), [
    download('a', 0.5),
    download('b', 0.2),
    download('c', 0),
  ]);
});
