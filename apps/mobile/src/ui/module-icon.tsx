import {Box, type LucideIcon} from 'lucide-react-native';
import * as icons from 'lucide-react-native/icons';
import {StyleSheet, View} from 'react-native';

import {radius, useTheme} from './theme';

const pascal = (name: string) =>
  name.replace(/(^|-)([a-z0-9])/g, (_, _dash, letter: string) =>
    letter.toUpperCase(),
  );

/** The lucide icon a module names in its manifest, or a box, on a tile. */
export function ModuleTile({icon}: {icon: string}) {
  const {colors} = useTheme();
  const Icon =
    (icons as Record<string, LucideIcon | undefined>)[pascal(icon)] ?? Box;
  return (
    <View style={[styles.tile, {backgroundColor: colors.secondary}]}>
      <Icon size={22} color={colors.foreground} strokeWidth={1.75} />
    </View>
  );
}

const styles = StyleSheet.create({
  tile: {
    width: 48,
    height: 48,
    borderRadius: radius.item,
    alignItems: 'center',
    justifyContent: 'center',
  },
});
