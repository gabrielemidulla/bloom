/**
 * Lint rules for UIs built with @bloom/ui, for a flat `eslint.config.mjs`:
 *
 *     import gts from 'gts';
 *     import {mode} from '@bloom/ui/eslint';
 *
 *     export default [...gts, mode, globals];
 *
 * `mode`: Simple and Advanced are read only through `<Advanced>` and
 * `useAdvanced()`, so every advanced-only part of a page carries the same
 * greppable mark and none is hidden some other way.
 *
 * `globals`: a browser global with a common word for a name, such as `top`
 * or `name`, is used only through `window.`: bare, it type-checks where a
 * missing variable or prop was meant, and is always there.
 */

const message =
  'Read the mode with <Advanced> or useAdvanced() from @bloom/ui, nowhere else.';

export const mode = {
  files: ['**/*.{ts,tsx,js,jsx,mjs}'],
  rules: {
    'no-restricted-syntax': [
      'error',
      {selector: "MemberExpression[property.name='mode']", message},
      {
        selector:
          "BinaryExpression[operator=/^[!=]==?$/] > Literal[value='advanced']",
        message,
      },
    ],
  },
};

// The browser's globals a missing variable or prop is most often taken
// for; the rest of `window` is rarely named by accident.
const CONFUSING = [
  'close',
  'closed',
  'event',
  'external',
  'find',
  'focus',
  'length',
  'name',
  'open',
  'opener',
  'origin',
  'parent',
  'print',
  'self',
  'status',
  'stop',
  'top',
];

export const globals = {
  files: ['**/*.{ts,tsx,js,jsx,mjs}'],
  rules: {
    'no-restricted-globals': [
      'error',
      ...CONFUSING.map(name => ({
        name,
        message: `Use window.${name} if the browser's is meant; else a variable or prop is missing.`,
      })),
    ],
  },
};
