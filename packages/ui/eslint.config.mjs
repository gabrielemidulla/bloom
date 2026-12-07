import gts from 'gts';

import {globals, mode} from './src/eslint.js';

export default [
  {ignores: ['dist/']},
  ...gts,
  // The mode's own file and the bridge that carries it.
  {...mode, ignores: ['src/mode.tsx', 'src/react.tsx', 'src/bridge/**']},
  globals,
];
