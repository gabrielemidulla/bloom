import assert from 'node:assert/strict';
import {test} from 'node:test';

import {
  changesOf,
  copyName,
  toggleModule,
  togglePermission,
  type RoleDraft,
} from './role-draft.ts';

const saved: RoleDraft = {
  name: 'Family',
  permissions: ['modules:read', 'modules:use'],
  modules: ['chat', 'voice'],
};

void test('an untouched draft has no changes', () => {
  assert.deepEqual(changesOf(saved, {...saved}), {count: 0, update: {}});
});

void test('a name with spaces around it is not a change', () => {
  assert.equal(changesOf(saved, {...saved, name: ' Family '}).count, 0);
});

void test('each permission and module counts once, and only they are sent', () => {
  let draft = togglePermission(saved, 'agent:use', true);
  draft = togglePermission(draft, 'modules:use', false);
  draft = toggleModule(draft, 'images', true, ['chat', 'voice', 'images']);
  const {count, update} = changesOf(saved, draft);
  assert.equal(count, 3);
  assert.deepEqual(update, {
    permissions: ['agent:use', 'modules:read'],
    modules: ['chat', 'images', 'voice'],
  });
});

void test('turning a permission off and on again is no change', () => {
  const draft = togglePermission(
    togglePermission(saved, 'modules:use', false),
    'modules:use',
    true,
  );
  assert.equal(changesOf(saved, draft).count, 0);
});

void test('every module is one change either way', () => {
  const all = {...saved, modules: '*' as const};
  assert.deepEqual(changesOf(saved, all), {count: 1, update: {modules: '*'}});
  const one = toggleModule(all, 'voice', false, ['chat', 'voice', 'images']);
  assert.deepEqual(one.modules, ['chat', 'images']);
  assert.equal(changesOf(all, one).count, 1);
});

void test('a copy gets a name no role has', () => {
  assert.equal(copyName('Family', ['admin', 'Family']), 'Family copy');
  assert.equal(
    copyName('Family', ['Family', 'family copy', 'Family copy 2']),
    'Family copy 3',
  );
});
