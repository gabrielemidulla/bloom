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

void test('a picture that fits only without references is told so', () => {
  const detail =
    'FLUX.2 klein 4B cannot take 1 reference picture: it needs at least ' +
    '3.0 GB on the GPU, where pinned models hold 8.6 GB, leaving 2.5 GB. ' +
    'Send it without reference pictures, or unpin a model.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'Reference pictures do not fit in memory now.',
    'Try without reference pictures, or ask an admin to choose a smaller model.',
  ]);
});

void test('LoRAs that do not fit are told so in every mode', () => {
  const detail =
    'FLUX.2 klein 4B cannot draw with Detail Tweaker and Soft Focus: it ' +
    'needs at least 4.4 GB on the GPU, where pinned models hold 8.6 GB, ' +
    'leaving 2.5 GB. Draw with fewer LoRAs, or unpin a model.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'These LoRAs do not fit in memory now.',
    'Draw with fewer LoRAs, or ask an admin to choose a smaller model.',
  ]);
});

void test('fewer reference pictures or LoRAs: both are offered', () => {
  const detail =
    'FLUX.2 klein 4B cannot take 2 reference pictures and draw with Soft ' +
    'Focus: it needs at least 4.4 GB on the GPU. Send at most 1 reference ' +
    'picture, or draw with fewer LoRAs.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'These are more reference pictures than fit in memory.',
    'Use at most 1 reference picture or fewer LoRAs, or ask an admin to choose a smaller model.',
  ]);
});

void test('only fewer of both fitting is told as such', () => {
  const detail =
    'FLUX.2 klein 4B cannot take 2 reference pictures and draw with Soft ' +
    'Focus: it needs at least 4.4 GB on the GPU. Send fewer reference ' +
    'pictures and draw with fewer LoRAs.';

  assert.deepEqual(explain({code: 'insufficient_memory', detail}), [
    'These reference pictures and LoRAs do not fit in memory together.',
    'Use fewer reference pictures and fewer LoRAs, or ask an admin to choose a smaller model.',
  ]);
});

void test('an unknown problem says so', () => {
  assert.deepEqual(explain({code: 'nope'}), [
    'Something went wrong.',
    'Try again in a moment.',
  ]);
});
