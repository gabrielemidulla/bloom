import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

import type {Link, NodeType} from './api/index.ts';
import {across, numberText, type Output, shownValues} from './made.ts';

// The Lab's own node types, as `/node-types` serves them.
const SERVED = new Map<string, NodeType>(
  (
    JSON.parse(
      readFileSync(
        new URL('testdata/node-types.json', import.meta.url),
        'utf8',
      ),
    ) as NodeType[]
  ).map(type => [type.type, type]),
);

const served = (type: string) => SERVED.get(type)!;
const nothing = () => undefined;

// A node of two outputs, as a Math Expression's: a number and a text.
const SUMS: NodeType = {
  type: 'comfy.sums',
  title: 'Sums',
  category: 'Custom Scripts',
  description: '',
  folded: false,
  advanced: true,
  inputs: [
    {name: 'expression', label: 'Expression', required: true},
    {name: 'a', label: 'a', type: 'number', required: false},
  ],
  outputs: [
    {name: 'int', label: 'Int', type: 'number'},
    {name: 'float', label: 'Float', type: 'number'},
    {name: 'said', label: 'Said', type: 'text'},
    {name: 'image', label: 'Image', type: 'image'},
  ],
};

void test('a node shows its texts and numbers, one line each, in order', () => {
  const shown = shownValues(
    SUMS,
    {type: SUMS.type, inputs: {expression: 'a + 1'}},
    {
      float: {type: 'number', value: 0.1 + 0.2},
      int: {type: 'number', value: 3},
      said: {type: 'text', value: 'three'},
      image: {type: 'image', id: 'p', width: 8, height: 8},
    },
    nothing,
  );
  assert.deepEqual(shown, [
    {name: 'int', label: 'Int', kind: 'number', text: '3'},
    {name: 'float', label: 'Float', kind: 'number', text: '0.3'},
    {
      name: 'said',
      label: 'Said',
      kind: 'text',
      text: 'three',
      length: undefined,
    },
  ]);
});

void test('a value its field already shows is not shown again', () => {
  const text = served('lab.text');
  const set = {type: 'lab.text', inputs: {text: 'a fox'}};
  const made = {text: {type: 'text', value: 'a fox'}} as const;
  assert.deepEqual(shownValues(text, set, made, nothing), []);
  const number = served('lab.number');
  // Left at its default, a Number's field still shows it.
  const plain = {type: 'lab.number'};
  const zero = {number: {type: 'number', value: 0}} as const;
  assert.deepEqual(shownValues(number, plain, zero, nothing), []);
});

void test('a seed that shows in a line of its own is not shown again', () => {
  const seed = served('lab.seed');
  const drawn = {seed: {type: 'number', value: 42}} as const;
  assert.deepEqual(shownValues(seed, {type: 'lab.seed'}, drawn, nothing), []);
});

void test('Show Text shows what it passes on, cut as the run cut it', () => {
  const show = served('comfy.custom_scripts.show_text');
  const data = {
    type: show.type,
    inputs: {text: {from: 'idea', output: 'text'}},
  };
  const made = {string: {type: 'text', value: 'abc', length: 12_000}} as const;
  const [shown] = shownValues(show, data, made, nothing);
  assert.equal(shown.kind, 'text');
  assert.equal(shown.text, 'abc');
  assert.equal(shown.length, 12_000);
});

void test('Display Any shows what it is given, through what reads it', () => {
  const display = served('comfy.rgthree.display_any');
  const link: Link = {from: 'sum', output: 'int'};
  const data = {type: display.type, inputs: {source: link}};
  const given = (asked: Link): Output | undefined =>
    asked.from === 'sum' ? {type: 'number', value: 1 / 3} : undefined;
  assert.deepEqual(shownValues(display, data, {}, given), [
    {name: 'source', label: 'Source', kind: 'number', text: '0.333333333333'},
  ]);
  assert.deepEqual(shownValues(display, data, {}, nothing), []);
  assert.deepEqual(shownValues(display, {type: display.type}, {}, given), []);
});

void test('a number is whole, or to twelve figures', () => {
  assert.equal(numberText(7), '7');
  assert.equal(numberText(-2.5), '-2.5');
  assert.equal(numberText(0.1 + 0.2), '0.3');
  assert.equal(numberText(1e21), '1e+21');
});

void test("the comparer's slider is where the pointer is, held to it", () => {
  assert.equal(across(150, 100, 200), 25);
  assert.equal(across(50, 100, 200), 0);
  assert.equal(across(400, 100, 200), 100);
  assert.equal(across(100, 100, 0), 50);
});
