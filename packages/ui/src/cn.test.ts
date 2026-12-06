import assert from 'node:assert/strict';
import {test} from 'node:test';

import {cn} from './cn.ts';

void test('a colour and a type token both survive', () => {
  assert.equal(
    cn('text-primary-foreground', 'text-caption'),
    'text-primary-foreground text-caption',
  );
  assert.equal(
    cn('text-caption', 'text-destructive'),
    'text-caption text-destructive',
  );
});

void test('a later type token still replaces an earlier one', () => {
  assert.equal(cn('text-body', 'text-caption'), 'text-caption');
  assert.equal(cn('text-sm', 'text-caption'), 'text-caption');
});

void test('a leading survives a type token on either side', () => {
  assert.equal(cn('leading-snug', 'text-lead'), 'leading-snug text-lead');
  assert.equal(cn('text-caption leading-none'), 'text-caption leading-none');
  assert.equal(cn('leading-tight', 'text-sm'), 'leading-tight text-sm');
  assert.equal(cn('leading-tight', 'text-sm/6'), 'text-sm/6');
});
