import {defineConfig} from 'tsup';

export default defineConfig({
  entry: ['src/bloom.ts'],
  format: 'esm',
  target: 'es2022',
  dts: true,
  minify: true,
  clean: true,
});
