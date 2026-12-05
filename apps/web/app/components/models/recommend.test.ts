import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Catalog, CatalogVariant, Hardware} from '~/data/types';

import {byFit, chatBuildToGet, recommendedFor} from './recommend.ts';

const build = (id: string, fit: string, quality: number) =>
  ({id, fit: {kind: fit}, quality}) as unknown as CatalogVariant;

const CATALOG = {
  models: [
    {
      id: 'big',
      capability: 'chat',
      variants: [build('big-q4', 'cpu', 1)],
    },
    {
      id: 'mid',
      capability: 'chat',
      variants: [build('mid-q4', 'cpu', 1), build('mid-q8', 'cpu', 2)],
    },
    {
      id: 'small',
      capability: 'chat',
      variants: [build('small-q4', 'gpu', 1), build('small-q8', 'cpu', 2)],
    },
  ],
  roles: {
    'chat.default': {
      capability: 'chat',
      tiers: [
        {model: 'big', min_vram_gb: 23.5},
        {model: 'mid', min_vram_gb: 11.5},
        {model: 'small', device: 'cpu'},
      ],
    },
  },
} as unknown as Catalog;

const machine = (vramMb: number) =>
  ({
    ram_total_mb: 32_000,
    gpus: vramMb ? [{total_mb: vramMb}] : [],
    devices: [{kind: 'cpu'}, ...(vramMb ? [{kind: 'cuda'}] : [])],
  }) as unknown as Hardware;

void test('the first tier this machine meets is recommended', () => {
  assert.equal(
    recommendedFor(CATALOG, machine(12_288)).get('chat.default'),
    'mid',
  );
  assert.equal(
    recommendedFor(CATALOG, machine(0)).get('chat.default'),
    'small',
  );
});

void test('nothing is recommended before the hardware is known', () => {
  assert.equal(recommendedFor(CATALOG, undefined).size, 0);
  assert.equal(chatBuildToGet(CATALOG, undefined), undefined);
});

void test('the chat build to get is the recommended model’s best fit', () => {
  // Not the largest download of all (`big`), nor another model's build.
  assert.equal(chatBuildToGet(CATALOG, machine(12_288))?.id, 'mid-q8');
});

void test('a build on a GPU comes before a better one on the CPU', () => {
  const sorted = [
    build('cpu-best', 'cpu', 3),
    build('none', 'none', 9),
    build('gpu', 'gpu', 1),
  ].sort(byFit);
  assert.deepEqual(
    sorted.map(variant => variant.id),
    ['gpu', 'cpu-best', 'none'],
  );
});
