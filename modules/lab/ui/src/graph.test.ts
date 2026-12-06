import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {NodeType, Painter, WorkflowIn} from './api/index.ts';
import {
  addNode,
  connect,
  duplicate,
  inputsOf,
  limits,
  order,
  refusal,
  removeNodes,
  supported,
  templateFields,
  wires,
} from './graph.ts';

const TYPES = new Map<string, NodeType>(
  [
    {
      type: 'lab.text',
      title: 'Text',
      category: 'Text',
      description: '',
      inputs: [{name: 'text', label: 'Text', required: true}],
      outputs: [{name: 'text', label: 'Text', type: 'text'}],
    },
    {
      type: 'lab.template',
      title: 'Template',
      category: 'Text',
      description: '',
      inputs: [{name: 'template', label: 'Template', required: true}],
      outputs: [{name: 'text', label: 'Text', type: 'text'}],
      template_fields: true,
    },
    {
      type: 'lab.seed',
      title: 'Seed',
      category: 'Numbers',
      description: '',
      inputs: [{name: 'seed', label: 'Seed'}],
      outputs: [{name: 'seed', label: 'Seed', type: 'number'}],
    },
    {
      type: 'model.chat',
      title: 'Chat',
      category: 'Models',
      description: '',
      inputs: [{name: 'prompt', label: 'Prompt', type: 'text'}],
      outputs: [{name: 'text', label: 'Answer', type: 'text'}],
    },
    {
      type: 'model.generate_image',
      title: 'Generate image',
      category: 'Models',
      description: '',
      inputs: [
        {name: 'prompt', label: 'Prompt', type: 'text'},
        {
          name: 'init_image',
          label: 'Starting picture',
          type: 'image',
          feature: 'init_image',
        },
        {
          name: 'reference_2',
          label: 'Reference 2',
          type: 'image',
          feature: 'ref_images',
        },
      ],
      outputs: [{name: 'image', label: 'Picture', type: 'image'}],
    },
  ].map(type => [type.type, type as NodeType]),
);

const DOC: WorkflowIn = {
  name: 'Test',
  nodes: {
    idea: {type: 'lab.text', inputs: {text: 'a fox'}},
    ask: {
      type: 'model.chat',
      inputs: {prompt: {from: 'idea', output: 'text'}},
    },
    draw: {
      type: 'model.generate_image',
      inputs: {prompt: {from: 'ask', output: 'text'}},
    },
    seed: {type: 'lab.seed'},
    again: {type: 'model.chat'},
  },
};

void test('a template names each field once, in order', () => {
  assert.deepEqual(templateFields('{a} and {b}, {a} {Bad}'), ['a', 'b']);
  const node = {type: 'lab.template', inputs: {template: 'A {subject}'}};
  const names = inputsOf(node, TYPES.get('lab.template')!).map(i => i.name);
  assert.deepEqual(names, ['template', 'subject']);
});

void test('connections keep their types, and numbers feed text', () => {
  const wire = {from: 'idea', output: 'text', to: 'draw', input: 'init_image'};
  assert.equal(
    refusal(DOC, TYPES, wire),
    'Starting picture takes a picture, not text.',
  );
  assert.equal(
    refusal(DOC, TYPES, {
      from: 'seed',
      output: 'seed',
      to: 'ask',
      input: 'prompt',
    }),
    null,
  );
});

void test('a connection that would make a loop is refused', () => {
  const doc = connect(DOC, {
    from: 'ask',
    output: 'text',
    to: 'again',
    input: 'prompt',
  });
  const loop = {from: 'again', output: 'text', to: 'ask', input: 'prompt'};
  assert.equal(refusal(doc, TYPES, loop), 'That would make a loop.');
  const self = {from: 'ask', output: 'text', to: 'ask', input: 'prompt'};
  assert.equal(refusal(DOC, TYPES, self), 'That would make a loop.');
});

void test('a field, a sole socket, cannot be connected', () => {
  const wire = {from: 'idea', output: 'text', to: 'seed', input: 'seed'};
  assert.equal(refusal(DOC, TYPES, wire), 'That input cannot be connected.');
});

void test('connecting replaces what an input had', () => {
  const next = connect(DOC, {
    from: 'seed',
    output: 'seed',
    to: 'ask',
    input: 'prompt',
  });
  assert.deepEqual(next.nodes!.ask.inputs!.prompt, {
    from: 'seed',
    output: 'seed',
  });
  assert.equal(wires(next).length, 2);
  assert.equal(wires(DOC).length, 2);
});

void test('removing a node removes the links from it', () => {
  const next = removeNodes(DOC, ['ask']);
  assert.deepEqual(Object.keys(next.nodes!), ['idea', 'draw', 'seed', 'again']);
  assert.deepEqual(next.nodes!.draw.inputs, {});
});

void test('new nodes get free names', () => {
  const [once, first] = addNode(DOC, TYPES.get('model.chat')!, {x: 1.4, y: 2});
  const [, second] = addNode(once, TYPES.get('model.chat')!, {x: 0, y: 0});
  assert.equal(first, 'chat');
  assert.equal(second, 'chat_2');
  assert.deepEqual(once.nodes!.chat.ui, {x: 1, y: 2});
  const [copied, copy] = duplicate(DOC, 'idea');
  assert.equal(copy, 'text');
  assert.deepEqual(copied.nodes!.text.inputs, {text: 'a fox'});
});

void test('model features show only where the model takes them', () => {
  const [, init, second] = TYPES.get('model.generate_image')!.inputs!;
  const painter = {init_image: true, ref_images: 1} as Painter;
  assert.equal(supported(init, painter), true);
  assert.equal(supported(second, painter), false);
  assert.equal(supported(init, null), false);
});

void test('steps are listed in the order a run takes them', () => {
  const later: WorkflowIn = {
    name: 'Later',
    nodes: {
      draw: {
        type: 'model.generate_image',
        inputs: {
          seed: {from: 'seed', output: 'seed'},
          prompt: {from: 'ask', output: 'text'},
        },
      },
      ask: {
        type: 'model.chat',
        inputs: {prompt: {from: 'idea', output: 'text'}},
      },
      idea: {type: 'lab.text'},
      seed: {type: 'lab.seed'},
    },
  };
  assert.deepEqual(order(later), ['idea', 'ask', 'seed', 'draw']);
});

void test('model settings take the painter’s ranges', () => {
  const steps = {name: 'steps', label: 'Steps', feature: 'steps'};
  const painter = {max_steps: 8} as Painter;
  assert.deepEqual(limits(steps, painter), {minimum: 1, maximum: 8});
  assert.deepEqual(limits(steps, null), {minimum: 1, maximum: undefined});
  const width = {
    name: 'width',
    label: 'Width',
    field: {kind: 'number' as const, minimum: 16, maximum: 4096},
  };
  assert.deepEqual(limits(width, painter), {minimum: 16, maximum: 4096});
});
