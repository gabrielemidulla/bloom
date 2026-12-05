import {StyleSheet, View, type ViewProps} from 'react-native';

import {radius, useTheme} from './theme';

/** A bordered surface for one thing. */
export function Card({style, ...props}: ViewProps) {
  const {colors} = useTheme();
  return (
    <View
      style={[
        styles.card,
        {backgroundColor: colors.card, borderColor: colors.border},
        style,
      ]}
      {...props}
    />
  );
}

const styles = StyleSheet.create({
  card: {
    borderRadius: radius.card,
    borderWidth: 1,
    overflow: 'hidden',
  },
});
