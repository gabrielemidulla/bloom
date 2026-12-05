import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  type PressableProps,
} from 'react-native';

import {Text} from './text';
import {radius, space, useTheme} from './theme';

/** One action. `primary` is the view's main one; use it once. */
export function Button({
  label,
  variant = 'primary',
  busy = false,
  disabled,
  icon,
  ...props
}: Omit<PressableProps, 'children' | 'style'> & {
  label: string;
  variant?: 'primary' | 'secondary' | 'ghost' | 'destructive';
  /** Shows a spinner and takes no presses. */
  busy?: boolean;
  icon?: (props: {size: number; color: string}) => React.ReactNode;
}) {
  const {colors} = useTheme();
  const [background, foreground] = {
    primary: [colors.primary, colors.primaryForeground],
    secondary: [colors.secondary, colors.secondaryForeground],
    ghost: ['transparent', colors.foreground],
    destructive: ['transparent', colors.destructive],
  }[variant];
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{disabled: !!disabled, busy}}
      disabled={disabled || busy}
      style={({pressed}) => [
        styles.button,
        {backgroundColor: background},
        variant === 'destructive' && {
          borderWidth: StyleSheet.hairlineWidth,
          borderColor: colors.input,
        },
        (pressed || disabled) && styles.dimmed,
      ]}
      {...props}
    >
      {busy ? (
        <ActivityIndicator color={foreground} />
      ) : (
        <>
          {icon?.({size: 18, color: foreground})}
          <Text variant="label" style={{color: foreground}}>
            {label}
          </Text>
        </>
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  button: {
    height: space.control,
    borderRadius: radius.control,
    paddingHorizontal: 20,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
  },
  dimmed: {opacity: 0.6},
});
