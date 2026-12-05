import assert from 'node:assert/strict';
import {test} from 'node:test';

import {
  choose,
  fromBody,
  modeOf,
  presetGrants,
  presetOf,
  rowsFor,
  toBody,
  type GrantRow,
} from './grants.ts';

const tools = [
  {permission: 'modules:read', risk: 'read' as const},
  {permission: 'modules:use', risk: 'read' as const},
  {permission: 'modules:use', risk: 'write' as const},
  {permission: 'models:read', risk: 'read' as const},
  {permission: 'models:manage', risk: 'write' as const},
  {permission: 'models:manage', risk: 'destructive' as const},
  {permission: 'connectors:use', risk: 'write' as const},
];
const member = ['modules:read', 'modules:use', 'models:read', 'connectors:use'];
const rows = rowsFor([...member, 'models:manage'], tools);
const row = (permission: string) =>
  rows.find(row => row.permission === permission) as GrantRow;

void test('no grants is Ask first, and shows the defaults', () => {
  assert.equal(presetOf({}, rows, true), 'ask-first');
  assert.equal(modeOf(row('models:read'), {}, true), 'allow');
  assert.equal(modeOf(row('modules:use'), {}, true), 'ask');
});

void test('a permission the role lacks shows as refused', () => {
  assert.equal(modeOf(row('users:manage'), {}, true), 'deny');
  assert.equal(
    modeOf(row('users:manage'), {'users:manage': 'allow'}, true),
    'deny',
  );
});

void test('without the assistant, every row is refused and nothing is sent', () => {
  const grants = {'models:read': 'deny' as const};
  assert.equal(modeOf(row('models:read'), grants, false), 'deny');
  assert.deepEqual(toBody(grants, rows, false), []);
});

void test('Read only denies every row that changes things', () => {
  const grants = presetGrants('read-only', rows, true);
  assert.deepEqual(grants, {
    'modules:use': 'deny',
    'models:manage': 'deny',
    'connectors:use': 'deny',
  });
  assert.equal(presetOf(grants, rows, true), 'read-only');
});

void test('Trusted allows everything that can run unasked', () => {
  const grants = presetGrants('trusted', rows, true);
  assert.deepEqual(grants, {
    'modules:use': 'allow',
    'models:manage': 'allow',
    'connectors:use': 'allow',
  });
  assert.equal(presetOf(grants, rows, true), 'trusted');
});

void test('a row whose tools all delete never goes past Ask', () => {
  const destructive = rowsFor(
    ['models:manage'],
    [{permission: 'models:manage', risk: 'destructive'}],
  );
  assert.deepEqual(presetGrants('trusted', destructive, true), {});
});

void test('one changed row makes it Custom; choosing the default undoes it', () => {
  const trusted = presetGrants('trusted', rows, true);
  const custom = choose(trusted, row('models:manage'), 'deny');
  assert.equal(presetOf(custom, rows, true), 'custom');
  const back = choose(custom, row('models:manage'), 'ask');
  assert.equal(back['models:manage'], undefined);
});

void test('core grants that repeat the default are dropped, unknown ones too', () => {
  const grants = fromBody(
    [
      {permission: 'models:read', mode: 'allow'},
      {permission: 'modules:use', mode: 'deny'},
      {permission: 'audit:read', mode: 'deny'},
    ],
    rows,
  );
  assert.deepEqual(grants, {'modules:use': 'deny'});
  assert.deepEqual(toBody(grants, rows, true), [
    {permission: 'modules:use', mode: 'deny'},
  ]);
});
