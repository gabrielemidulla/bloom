import gts from 'gts';
import {globals, mode} from '@bloom/ui/eslint';

export default [
  {ignores: ['build/', '.react-router/', 'app/api/generated/']},
  ...gts,
  // End-to-end tests run as a person in each mode and say what each sees.
  {...mode, ignores: ['e2e/**']},
  globals,
];
