/**
 * Lint rules for UIs built with @bloom/ui, for a flat `eslint.config.mjs`:
 *
 *     import gts from 'gts';
 *     import {mode} from '@bloom/ui/eslint';
 *
 *     export default [...gts, mode];
 *
 * `mode`: Simple and Advanced are read only through `<Advanced>` and
 * `useAdvanced()`, so every advanced-only part of a page carries the same
 * greppable mark and none is hidden some other way.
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
