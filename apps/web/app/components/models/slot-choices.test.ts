import assert from 'node:assert/strict';
import {test} from 'node:test';

import type {Catalog, RoleBinding} from '~/data/types';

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
