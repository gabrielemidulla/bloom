import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {LibraryCard} from '~/data/types';

import {cardsOf, readFind} from './find-params.ts';

// Through JSON: a value left out is `undefined`, the same as no key.
const read = (query: string, advanced = true): Record<string, string> =>
  JSON.parse(JSON.stringify(readFind(new URLSearchParams(query), advanced)));

void test('a shared link gives the search it names', () => {
  assert.deepEqual(
    read(
      'q=pixel+art&family=sdxl&sort=likes&period=month&tag=style' +
        '&creator=neon.studio&type=locon',
    ),
    {
      kind: 'lora',
      source: 'civitai',
      q: 'pixel art',
      family: 'sdxl',
      sort: 'likes',
      period: 'month',
      tag: 'style',
      creator: 'neon.studio',
      type: 'locon',
    },
  );
  assert.equal(read('tag=ánime 2.0').tag, 'ánime 2.0');
});

void test('what the model manager would refuse is left out', () => {
  assert.deepEqual(
    read(
      `q=${'a'.repeat(101)}&family=${'f'.repeat(65)}&sort=best` +
        '&period=century&tag=-style&creator=a/b&type=lycoris',
    ),
    {kind: 'lora', source: 'civitai'},
  );
  assert.equal(read(`tag=${'t'.repeat(65)}`).tag, undefined);
  assert.equal(read('creator=a b').creator, undefined);
  assert.equal(read('source=elsewhere&sort=updated').source, 'civitai');
});

void test('what the source has no control for is left out', () => {
  assert.deepEqual(read('source=hf&sort=updated&period=week&type=dora'), {
    kind: 'lora',
    source: 'hf',
    sort: 'updated',
  });
  assert.equal(read('sort=updated').sort, undefined);
});

void test('a link may ask for checkpoints, which have no kind of LoRA', () => {
  assert.deepEqual(read('kind=checkpoint&type=locon&family=sd1'), {
    kind: 'checkpoint',
    source: 'civitai',
    family: 'sd1',
  });
  assert.equal(read('kind=embedding').kind, 'lora');
});

void test('Simple has no kind of LoRA to choose, so a link sets none', () => {
  assert.equal(read('type=dora', false).type, undefined);
  assert.equal(read('type=dora', true).type, 'dora');
});

const card = (id: string) => ({source: 'civitai', id}) as LibraryCard;

void test('a card listed on two pages is shown once', () => {
  const {cards, grew} = cardsOf([
    {items: [card('1'), card('2')]},
    {items: [card('2'), card('3')]},
  ]);
  assert.deepEqual(
    cards.map(each => each.id),
    ['1', '2', '3'],
  );
  assert.equal(grew, true);
});

void test('a page with nothing new did not grow the results', () => {
  assert.equal(
    cardsOf([{items: [card('1')]}, {items: [card('1')]}]).grew,
    false,
  );
  assert.equal(cardsOf([{items: [card('1')]}, {items: []}]).grew, false);
  assert.equal(cardsOf([{items: []}]).grew, false);
});

void test('a link’s ratings are trimmed to the ceiling, and all is none', () => {
  const rating = (query: string, ceiling: 'pg13' | 'r' | 'x' | 'xxx') =>
    readFind(new URLSearchParams(query), false, ceiling).rating;
  assert.deepEqual(rating('rating=r,xxx', 'x'), ['r']);
  assert.deepEqual(rating('rating=xxx,pg13', 'xxx'), ['pg13', 'xxx']);
  // Only what the ceiling allows, or all of it: nothing narrows.
  assert.equal(rating('rating=xxx', 'r'), undefined);
  assert.equal(rating('rating=pg13,r', 'r'), undefined);
  assert.equal(rating('rating=pg13', 'pg13'), undefined);
  // Hugging Face rates nothing.
  assert.equal(rating('source=hf&rating=pg13', 'xxx'), undefined);
});
