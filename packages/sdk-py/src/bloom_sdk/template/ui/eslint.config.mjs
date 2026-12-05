import gts from 'gts';
import {mode} from '@bloom/ui/eslint';

export default [{ignores: ['dist/', 'src/api/']}, ...gts, mode];
