import {Text as NativeText, type TextProps} from 'react-native';

import {font, useTheme} from './theme';

const VARIANTS = {
  title: {fontFamily: font.semibold, fontSize: 28, lineHeight: 34},
  heading: {fontFamily: font.medium, fontSize: 17, lineHeight: 22},
  body: {fontFamily: font.regular, fontSize: 15, lineHeight: 22},
  label: {fontFamily: font.medium, fontSize: 15, lineHeight: 20},
  small: {fontFamily: font.regular, fontSize: 13, lineHeight: 18},
};

/** Text in Inter, in the theme's colours. */
export function Text({
  variant = 'body',
  tone = 'default',
  style,
  ...props
}: TextProps & {
  variant?: keyof typeof VARIANTS;
  tone?: 'default' | 'muted' | 'destructive';
}) {
  const {colors} = useTheme();
  const color =
    tone === 'muted'
      ? colors.mutedForeground
      : tone === 'destructive'
        ? colors.destructive
        : colors.foreground;
  return (
    <NativeText
      style={[
        VARIANTS[variant],
        // Large sizes are set tight, as in the dashboard.
        variant === 'title' && {letterSpacing: -0.6},
        {color},
        style,
      ]}
      {...props}
    />
  );
}
