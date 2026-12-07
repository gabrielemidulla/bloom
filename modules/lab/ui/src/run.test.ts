import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Entry} from './api/index.ts';
import {apply, started} from './run.ts';

const AT = '2026-01-01T00:00:00Z';

function node(seq: number, event: object, live = false): Entry {
  return {seq, at: AT, live, event: {type: 'node', ...event} as Entry['event']};
}

void test('a run follows its saved events once each', () => {
  let view = started();
  view = apply(view, {seq: 1, at: AT, event: {type: 'run', state: 'running'}});
  view = apply(view, node(2, {node: 'draw', state: 'running'}));
  view = apply(view, node(2, {node: 'draw', state: 'running'}, true));
  const again = apply(view, node(2, {node: 'draw', state: 'done'}));

  assert.equal(view.state, 'running');
  assert.equal(again, view);
  assert.equal(view.seq, 2);
});

void test('live progress stays until the node’s next saved event', () => {
  let view = started('running');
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
  });
  assert.equal(view.seq, 3);

  const outputs = {text: {type: 'text', value: 'Sure.'}};
  const notes = ['Drawn smaller.'];
  view = apply(view, node(4, {node: 'ask', state: 'done', outputs, notes}));
  assert.deepEqual(view.nodes.ask, {
    state: 'done',
    outputs,
    notes,
    error: undefined,
  });
});

void test('a failure keeps its words', () => {
  const error = {code: 'empty_answer', detail: 'The chat model said nothing.'};
  const view = apply(started(), node(1, {node: 'ask', state: 'failed', error}));
  assert.equal(view.nodes.ask.error, error);
});
