import assert from 'node:assert/strict';
import {test} from 'node:test';

import {markOf} from './mark-of.ts';

void test("a maker's mark is shown as the data names it", () => {
  assert.deepEqual(markOf({logo: 'qwen', maker: {name: 'Alibaba'}}), {
    mark: 'qwen',
  });
  assert.deepEqual(markOf({logo: 'openai', maker: {name: 'OpenAI'}}), {
    mark: 'openai',
  });
});

void test("an open-weight model without a maker's mark is Hugging Face's", () => {
  // The catalog's default `logo`.
  assert.deepEqual(markOf({logo: 'huggingface', maker: {name: 'hexgrad'}}), {
    mark: 'huggingface',
  });
});

void test("a provider without a mark gets its maker's letter", () => {
  // A cloud provider without a mark, and a product's mark.
  assert.deepEqual(markOf({logo: 'cloud', maker: {name: 'Together'}}), {
    letter: 'T',
  });
  assert.deepEqual(markOf({logo: 'github', maker: {name: 'IDKiro'}}), {
    letter: 'I',
  });
});

void test("without a maker, the model's own letter, else none", () => {
  assert.deepEqual(markOf({name: '  ÉLan 2'}), {letter: 'É'});
  assert.deepEqual(markOf({logo: null, maker: null, name: '7B mix'}), {
    letter: '7',
  });
  assert.deepEqual(markOf({}), {letter: ''});
});
