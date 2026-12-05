/**
 * Bloom's design tokens for React Native: the values of
 * packages/sdk-js/src/tokens.css, with its `oklch()` colours converted to
 * sRGB hex and its rems to points. Change them there first. The typeface is
 * Inter, with Geist Mono for code.
 */

import {useColorScheme} from 'react-native';

import type {Theme} from '@bloom/sdk/protocol';

const light = {
  frame: '#f5f5f5',
  background: '#ffffff',
  foreground: '#0a0a0a',
  card: '#ffffff',
  primary: '#0a0a0a',
  primaryForeground: '#fafafa',
  secondary: '#f2f2f2',
  secondaryForeground: '#171717',
  muted: '#f3f3f3',
  mutedForeground: '#606060',
  border: '#e4e4e4',
  input: '#d7d7d7',
  overlay: '#00000066',
  destructive: '#d40c1a',
  success: '#0e8c41',
  warning: '#bb7400',
};

const dark: typeof light = {
  frame: '#070707',
  background: '#0e0e0e',
  foreground: '#f5f5f5',
  card: '#141414',
  primary: '#f5f5f5',
  primaryForeground: '#0e0e0e',
  secondary: '#202020',
  secondaryForeground: '#f5f5f5',
  muted: '#1e1e1e',
  mutedForeground: '#9b9b9b',
  border: '#ffffff17',
  input: '#ffffff26',
  overlay: '#00000099',
  destructive: '#fc5855',
  success: '#47c86e',
  warning: '#edb345',
};

export type Colors = typeof light;

export const radius = {
  chip: 8,
  item: 12,
  control: 14,
  card: 20,
  dialog: 24,
  full: 999,
};

export const space = {page: 20, section: 36, card: 20, control: 48};

export const duration = {fast: 150, base: 200, slow: 250};

export const font = {
  regular: 'Inter_400Regular',
  medium: 'Inter_500Medium',
  semibold: 'Inter_600SemiBold',
  code: 'GeistMono_500Medium',
};

/** The theme the phone is in, and its colours. */
export function useTheme(): {theme: Theme; colors: Colors} {
  const theme: Theme = useColorScheme() === 'dark' ? 'dark' : 'light';
  return {theme, colors: theme === 'dark' ? dark : light};
}
