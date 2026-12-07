import assert from 'node:assert/strict';
import {test} from 'node:test';

import {explain} from './problems.ts';

void test('a model that can never fit sends the person to an admin', () => {
  assert.deepEqual(explain({code: 'insufficient_memory'}), [
    'The image model does not fit in memory.',
    'Ask an admin to choose a smaller model, or to unload another one.',
  ]);
});

void test('how many reference pictures fit is told in every mode', () => {
  const detail =
    'FLUX.2 klein 4B cannot take 3 reference pictures: it needs at least ' +
    '4.4 GB on the GPU, where pinned models hold 8.6 GB, leaving 2.5 GB. ' +
    'Send at most 1 reference picture, or unpin a model.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'These are more reference pictures than fit in memory.',
    'Use at most 1 reference picture, or ask an admin to choose a smaller model.',
  ]);
  assert.equal(
    explain({
      code: 'insufficient_memory',
      detail: 'Send at most 2 reference pictures.',
    })[1],
    'Use at most 2 reference pictures, or ask an admin to choose a smaller model.',
  );
});

void test('a picture that ran out of memory while drawing gets the hint', () => {
  const detail =
    'FLUX.2 klein 4B needs more memory than it was given for 2 reference ' +
    'pictures. Send at most 1 reference picture, or try again when other ' +
    'models are idle.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'These are more reference pictures than fit in memory.',
    'Use at most 1 reference picture, or ask an admin to choose a smaller model.',
  ]);
});

void test('an unknown problem says so', () => {
  assert.deepEqual(explain({code: 'nope'}), [
    'Something went wrong.',
    'Try again in a moment.',
  ]);
});
