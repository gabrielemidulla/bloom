import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Catalog, Provider, RoleBinding} from '~/data/types';

import {slotModelsOf} from './slot-choices.ts';

const CATALOG = {
  models: [
    {
      id: 'small',
      name: 'Small',
      capability: 'chat',
      variants: [{id: 'small-q4', downloaded: true, fit: {kind: 'cpu'}}],
    },
  ],
} as unknown as Catalog;

const REMOTE = {
  provider: 'openai',
  provider_name: 'OpenAI',
  kind: 'openai',
  model: 'gpt-5',
  name: 'GPT-5',
  host: 'api.openai.com',
  logo: 'openai',
  features: [],
};

const role = (name: string, plan: object) =>
  ({role: name, plan}) as unknown as RoleBinding;

const SLOT = {role: 'notes.writer', capability: 'chat'};

void test('a slot without its own plan takes the default’s local model', () => {
  const roles = [role('chat.default', {model: 'small', variant: 'small-q4'})];
  const {current} = slotModelsOf(CATALOG, roles, [], SLOT, false);
  assert.equal(current?.variant, 'small-q4');
});

void test('a slot never claims the default’s cloud model', () => {
  const roles = [
    role('chat.default', {
      model: null,
      variant: 'openai:gpt-5',
      remote: REMOTE,
    }),
  ];
  const {current} = slotModelsOf(CATALOG, roles, [], SLOT, false);
  assert.equal(current, null);
});

void test('a slot bound to a cloud model says so', () => {
  const roles = [
    role('notes.writer', {
      model: null,
      variant: 'openai:gpt-5',
      remote: REMOTE,
    }),
  ];
  const {current} = slotModelsOf(CATALOG, roles, [], SLOT, false);
  assert.deepEqual(current?.remote, {
    provider: 'OpenAI',
    host: 'api.openai.com',
  });
});

const PROVIDERS = [
  {
    id: 'gpu',
    name: 'GPU box',
    host: 'gpu.example.com',
    logo: 'cloud',
    models: [
      {
        variant: 'gpu:klein-q4',
        model: 'klein-q4',
        name: 'FLUX.2 klein 4B',
        capability: 'image',
        features: [],
        exposed: true,
      },
    ],
  },
  {
    id: 'openai',
    name: 'OpenAI',
    host: 'api.openai.com',
    logo: 'openai',
    models: [
      {
        variant: 'openai:gpt-5',
        model: 'gpt-5',
        name: 'GPT-5',
        capability: 'chat',
        features: [],
        exposed: true,
      },
    ],
  },
] as unknown as Provider[];

void test('an image slot is offered a worker’s image models only', () => {
  const slot = {role: 'images.painter', capability: 'image'};
  const {choices} = slotModelsOf(CATALOG, [], PROVIDERS, slot, true);
  assert.deepEqual(
    choices.map(choice => [choice.variant, choice.remote?.provider]),
    [['gpu:klein-q4', 'GPU box']],
  );
});

void test('a local-only slot is offered no worker', () => {
  const slot = {
    role: 'images.painter',
    capability: 'image',
    local_only: true,
  };
  const {choices} = slotModelsOf(CATALOG, [], PROVIDERS, slot, true);
  assert.deepEqual(choices, []);
});

void test('a model the worker no longer has is not offered', () => {
  const slot = {role: 'images.painter', capability: 'image'};
  const [worker] = PROVIDERS;
  const gone = [
    {...worker, models: worker.models.map(m => ({...m, missing: true}))},
  ];
  const {choices} = slotModelsOf(CATALOG, [], gone, slot, true);
  assert.deepEqual(choices, []);
});
