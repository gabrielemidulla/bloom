import assert from 'node:assert/strict';
import {test} from 'node:test';

import {fieldProblem, type Checked} from './field-problem.ts';

const VALID = {
  valid: true,
  valueMissing: false,
  typeMismatch: false,
  tooShort: false,
  tooLong: false,
  rangeUnderflow: false,
  rangeOverflow: false,
  stepMismatch: false,
  badInput: false,
  patternMismatch: false,
};

const control = (
  broken: Partial<typeof VALID>,
  rest: Partial<Checked> = {},
): Checked => ({
  validity: {...VALID, valid: false, ...broken},
  type: 'text',
  value: '',
  ...rest,
});

void test('a valid control has nothing to say', () => {
  assert.equal(fieldProblem({validity: VALID, type: 'text', value: 'x'}), null);
});

void test('each constraint is said in words, never the browser’s', () => {
  assert.equal(fieldProblem(control({valueMissing: true})), 'Fill this in.');
  assert.equal(
    fieldProblem(control({valueMissing: true}, {type: 'select-one'})),
    'Choose one.',
  );
  assert.equal(
    fieldProblem(control({typeMismatch: true}, {type: 'email'})),
    'Enter an email address, like name@example.com.',
  );
  assert.equal(
    fieldProblem(control({typeMismatch: true}, {type: 'url'})),
    'Enter a web address, starting with https://.',
  );
  assert.equal(
    fieldProblem(control({tooShort: true}, {minLength: 8, value: 'abc'})),
    'Use at least 8 characters. This has 3.',
  );
  assert.equal(
    fieldProblem(control({rangeOverflow: true}, {type: 'number', max: '10'})),
    'Use 10 or less.',
  );
  assert.equal(
    fieldProblem(control({stepMismatch: true}, {type: 'number', step: ''})),
    'Use a whole number.',
  );
});

void test('a pattern says what it wants with its title', () => {
  assert.equal(
    fieldProblem(control({patternMismatch: true}, {title: 'Use a-z.'})),
    'Use a-z.',
  );
  assert.equal(
    fieldProblem(control({patternMismatch: true})),
    'This isn’t in the form it needs.',
  );
});
