/** What `fieldProblem` reads of a form control. */
export interface Checked {
  validity: Pick<
    ValidityState,
    | 'valid'
    | 'valueMissing'
    | 'typeMismatch'
    | 'tooShort'
    | 'tooLong'
    | 'rangeUnderflow'
    | 'rangeOverflow'
    | 'stepMismatch'
    | 'badInput'
    | 'patternMismatch'
  >;
  type: string;
  minLength?: number;
  maxLength?: number;
  min?: string;
  max?: string;
  step?: string;
  title?: string;
  value: string;
}

/**
 * What is wrong with a control by its own constraints (`required`,
 * `type`, `minLength`, `pattern`, …), said the way Bloom says things, or
 * null when nothing is. The browser's own bubble never shows.
 */
export function fieldProblem(control: Checked): string | null {
  const {validity} = control;
  if (validity.valid) return null;
  if (validity.valueMissing) {
    if (control.type === 'checkbox') return 'Tick this to go on.';
    if (control.type.startsWith('select') || control.type === 'radio') {
      return 'Choose one.';
    }
    return 'Fill this in.';
  }
  if (validity.typeMismatch) {
    if (control.type === 'email') {
      return 'Enter an email address, like name@example.com.';
    }
    if (control.type === 'url') {
      return 'Enter a web address, starting with https://.';
    }
  }
  if (validity.tooShort) {
    return `Use at least ${control.minLength} characters. This has ${control.value.length}.`;
  }
  if (validity.tooLong) return `Use at most ${control.maxLength} characters.`;
  if (validity.badInput) return 'Enter a number.';
  if (validity.rangeUnderflow) return `Use ${control.min} or more.`;
  if (validity.rangeOverflow) return `Use ${control.max} or less.`;
  if (validity.stepMismatch) {
    return !control.step || control.step === '1'
      ? 'Use a whole number.'
      : `Use a multiple of ${control.step}.`;
  }
  // A pattern's `title` says what it wants, in the form's own words.
  return control.title || 'This isn’t in the form it needs.';
}
