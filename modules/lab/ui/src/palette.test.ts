import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

import type {NodeType} from './api/index.ts';
import {CATEGORIES, find, setOf} from './palette.ts';

// The Lab's own node types, as `/node-types` serves them.
const SERVED = JSON.parse(
  readFileSync(new URL('testdata/node-types.json', import.meta.url), 'utf8'),
) as NodeType[];

const titles = (types: NodeType[]) => types.map(type => type.title);

void test('the two sets are apart, and together are every node', () => {
  const simple = find(SERVED, '', 'simple').rows;
  const advanced = find(SERVED, '', 'advanced').rows;

  assert.ok(titles(advanced).includes('KSampler'));
  assert.ok(!titles(simple).includes('KSampler'));
  assert.ok(titles(simple).includes('Generate image'));
  assert.ok(titles(simple).includes('Picture'));
  assert.ok(!titles(simple).includes('Load Image'));
  assert.ok(titles(advanced).includes('Load Image'));
  assert.ok(!titles(advanced).includes('Picture'));
  const comfy = /^(sd|comfy)\./;
  assert.ok(advanced.every(type => comfy.test(type.type)));
  assert.ok(simple.every(type => !comfy.test(type.type)));
  assert.equal(simple.length + advanced.length, SERVED.length);
});

void test('nodes are grouped in the order of categories, with no empty group', () => {
  const {groups, rows} = find(SERVED, '', 'simple');

  const order = groups.map(group => CATEGORIES.indexOf(group.category));
  assert.deepEqual(
    order,
    [...order].sort((a, b) => a - b),
  );
  assert.ok(groups.every(group => group.types.length > 0));
  assert.ok(!groups.some(group => group.category === 'Sampling'));
  assert.deepEqual(
    rows,
    groups.flatMap(group => group.types),
  );
});

void test("ComfyUI's nodes are in its sections", () => {
  const {groups} = find(SERVED, '', 'advanced');

  assert.deepEqual(
    groups.map(group => group.category),
    [
      'Loaders',
      'Conditioning',
      'Sampling',
      'Latent',
      'Image',
      'Mask',
      'Utilities',
      'Custom Scripts',
      'Essentials',
      'KJNodes',
      'rgthree',
      'WAS Suite',
    ],
  );
  const section = (title: string) =>
    groups.find(group => group.types.some(type => type.title === title))
      ?.category;
  assert.equal(section('Load Checkpoint'), 'Loaders');
  assert.equal(section('CLIP Text Encode'), 'Conditioning');
  assert.equal(section('KSampler'), 'Sampling');
  assert.equal(section('VAE Decode'), 'Latent');
  assert.equal(section('Load Image'), 'Image');
  assert.equal(section('Grow Mask'), 'Mask');
  assert.equal(section('Int'), 'Utilities');
});

void test("a node pack's nodes are in its section, after ComfyUI's", () => {
  const {groups} = find(SERVED, '', 'advanced');
  const section = (title: string) =>
    groups.find(group => group.types.some(type => type.title === title))
      ?.category;

  assert.equal(section('Image Resize'), 'Essentials');
  assert.equal(section('Math Expression'), 'Custom Scripts');
  assert.equal(section('Text Concatenate'), 'WAS Suite');
  assert.equal(section('Grow Mask With Blur'), 'KJNodes');
  assert.equal(section('Image Comparer'), 'rgthree');
  assert.equal(section('Show Text'), 'Custom Scripts');
  assert.equal(section('Reroute'), 'Utilities');
  const packed = groups.filter(group => group.types.every(type => type.pack));
  assert.equal(packed.length, 5);
  assert.ok(
    groups.indexOf(packed[0]) >
      groups.findIndex(group => group.category === 'Utilities'),
  );
});

void test("a pack's class names find its nodes, in Advanced only", () => {
  for (const [name, title] of [
    ['ImageResize+', 'Image Resize'],
    ['MathExpression|pysssss', 'Math Expression'],
    ['ImageConcanate', 'Image Concatenate'],
    ['GrowMaskWithBlur', 'Grow Mask With Blur'],
  ]) {
    const simple = find(SERVED, name, 'simple');
    const advanced = find(SERVED, name, 'advanced');

    assert.deepEqual(simple.rows, [], name);
    assert.equal(simple.elsewhere, advanced.rows.length, name);
    assert.equal(advanced.rows[advanced.best].title, title, name);
  }
});

void test('the simple set keeps its own sections', () => {
  assert.deepEqual(
    find(SERVED, '', 'simple').groups.map(group => group.category),
    ['Models', 'Text', 'Numbers', 'Pictures', 'Masks'],
  );
});

void test('a search keeps its groups', () => {
  const {groups} = find(SERVED, 'mask', 'simple');

  assert.ok(groups.length > 1);
  assert.ok(
    groups.every(group =>
      group.types.every(type =>
        `${type.title} ${type.description} ${type.category} ${(type.aliases ?? []).join(' ')}`
          .toLowerCase()
          .includes('mask'),
      ),
    ),
  );
});

void test("ComfyUI's names find its twins, never the simple nodes", () => {
  for (const name of ['LoadImage', 'GrowMask', 'ImagePadForOutpaint']) {
    const simple = find(SERVED, name, 'simple');
    const advanced = find(SERVED, name, 'advanced');

    assert.deepEqual(simple.rows, [], name);
    assert.equal(simple.elsewhere, advanced.rows.length, name);
    assert.ok(advanced.rows.length > 0, name);
  }
  const load = find(SERVED, 'LoadImage', 'advanced');
  assert.equal(load.rows[load.best].title, 'Load Image');
  const picture = find(SERVED, 'Picture', 'simple');
  assert.equal(picture.rows[picture.best].title, 'Picture');
});

void test("ComfyUI's names find its nodes, in their own set", () => {
  const simple = find(SERVED, 'KSampler', 'simple');
  const advanced = find(SERVED, 'KSampler', 'advanced');

  assert.deepEqual(simple.rows, []);
  assert.equal(simple.elsewhere, advanced.rows.length);
  assert.equal(advanced.rows[advanced.best].title, 'KSampler');
  assert.equal(advanced.elsewhere, 0);
});

void test('every word must match, in any field', () => {
  const {rows} = find(SERVED, 'grow MASK', 'simple');

  assert.deepEqual(titles(rows), ['Grow or shrink mask']);
});

void test('the node named so is the best, else the first listed', () => {
  const named = find(SERVED, 'chat', 'simple');
  assert.equal(named.rows[named.best].title, 'Chat');

  const described = find(SERVED, 'outpainting', 'simple');
  assert.equal(described.best, 0);

  const none = find(SERVED, 'nothing does this', 'simple');
  assert.deepEqual(none, {groups: [], rows: [], best: 0, elsewhere: 0});
});

void test('with nothing typed, nothing is counted in the other set', () => {
  assert.equal(find(SERVED, '  ', 'simple').elsewhere, 0);
});

void test('a type says its set', () => {
  assert.equal(setOf({...SERVED[0], advanced: true}), 'advanced');
  assert.equal(setOf({...SERVED[0], advanced: false}), 'simple');
});
