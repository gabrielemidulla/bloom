import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Entry} from './api/index.ts';
import {apply, started} from './run.ts';

const AT = '2026-01-01T00:00:00Z';

function node(seq: number, event: object, live = false): Entry {
  return {seq, at: AT, live, event: {type: 'node', ...event} as Entry['event']};
}

void test('a run follows its saved events once each', () => {
  let view = started('r1');
  view = apply(view, {seq: 1, at: AT, event: {type: 'run', state: 'running'}});
  view = apply(view, node(2, {node: 'draw', state: 'running'}));
  view = apply(view, node(2, {node: 'draw', state: 'running'}, true));
  const again = apply(view, node(2, {node: 'draw', state: 'done'}));

  assert.equal(view.state, 'running');
  assert.equal(again, view);
  assert.equal(view.seq, 2);
});

void test('live progress stays until the node’s next saved event', () => {
  let view = started('r1', 'running');
  view = apply(view, node(3, {node: 'ask', state: 'running'}));
  view = apply(
    view,
    node(3, {node: 'ask', state: 'running', text: 'Su'}, true),
  );
  view = apply(
    view,
    node(3, {node: 'ask', state: 'running', progress: 0.5}, true),
  );

  assert.deepEqual(view.nodes.ask, {
    state: 'running',
    progress: 0.5,
    text: 'Su',
    preview: undefined,
  });
  assert.equal(view.seq, 3);

  const outputs = {text: {type: 'text', value: 'Sure.'}};
  const notes = ['Drawn smaller.'];
  view = apply(view, node(4, {node: 'ask', state: 'done', outputs, notes}));
  // Of this run, to ask it for the whole of a text it cut.
  assert.deepEqual(view.nodes.ask, {
    state: 'done',
    run: 'r1',
    preview: undefined,
    outputs,
    notes,
    error: undefined,
  });
});

const PREVIEW = {data: 'data:image/webp;base64,UklG', step: 2, total_steps: 4};

void test('a sampler keeps its last preview once it is done', () => {
  let view = started('r1', 'running');
  view = apply(view, node(3, {node: 'sampler', state: 'running'}));
  view = apply(
    view,
    node(3, {node: 'sampler', state: 'running', preview: PREVIEW}, true),
  );
  view = apply(
    view,
    node(3, {node: 'sampler', state: 'running', progress: 0.75}, true),
  );
  assert.equal(view.nodes.sampler.preview, PREVIEW);
  assert.equal(view.nodes.sampler.progress, 0.75);

  view = apply(view, node(4, {node: 'sampler', state: 'done'}));
  assert.equal(view.nodes.sampler.preview, PREVIEW);
  assert.equal(view.nodes.sampler.progress, undefined);
});

void test('a new run keeps what the last showed until it shows anew', () => {
  const picture = {type: 'image', id: 'a', width: 4, height: 3};
  let first = started('r1', 'running');
  first = apply(
    first,
    node(1, {node: 'decode', state: 'done', outputs: {image: picture}}),
  );
  first = apply(
    first,
    node(1, {node: 'sampler', state: 'running', preview: PREVIEW}, true),
  );

  const kept = new Set(['decode', 'sampler']);
  const second = started('r2', 'queued', first, kept);
  const third = started('r3', 'queued', {...second, nodes: {}}, kept);
  // The sampler removed: a node later given its id shows nothing of it.
  const fourth = started('r4', 'queued', third, new Set(['decode']));

  assert.deepEqual(second.nodes, {});
  assert.equal(second.before.decode.outputs?.image, picture);
  assert.equal(second.before.sampler.preview, PREVIEW);
  // A node the run between did not reach is still remembered.
  assert.equal(third.before.decode.outputs?.image, picture);
  assert.deepEqual(Object.keys(fourth.before), ['decode']);
});

void test('a failure keeps its words', () => {
  const error = {code: 'empty_answer', detail: 'The chat model said nothing.'};
  const view = apply(
    started('r1'),
    node(1, {node: 'ask', state: 'failed', error}),
  );
  assert.equal(view.nodes.ask.error, error);
});
