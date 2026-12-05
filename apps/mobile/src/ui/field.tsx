import {StyleSheet, TextInput, View, type TextInputProps} from 'react-native';

import {Text} from './text';
import {font, radius, space, useTheme} from './theme';

/** A labelled text input. */
export function Field({
  label,
  code = false,
  style,
  ...props
}: TextInputProps & {
  label: string;
  /** Sets the value in Geist Mono, for things read letter by letter. */
  code?: boolean;
}) {
  const {colors} = useTheme();
  return (
    <View style={styles.field}>
      <Text variant="label">{label}</Text>
      <TextInput
        accessibilityLabel={label}
        placeholderTextColor={colors.mutedForeground}
        selectionColor={colors.foreground}
        autoCorrect={false}
        style={[
          styles.input,
          {
            color: colors.foreground,
            borderColor: colors.input,
            fontFamily: code ? font.code : font.regular,
          },
          code && styles.code,
          style,
        ]}
        {...props}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  field: {gap: 8},
  input: {
    height: space.control,
    borderRadius: radius.control,
    borderWidth: 1,
    paddingHorizontal: 16,
    fontSize: 16,
  },
  code: {letterSpacing: 2},
});
