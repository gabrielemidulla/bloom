import gts from 'gts';
import {globals, mode} from '@bloom/ui/eslint';

export default [{ignores: ['dist/', 'src/api/']}, ...gts, mode, globals];
