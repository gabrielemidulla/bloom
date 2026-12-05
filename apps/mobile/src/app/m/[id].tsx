import {router, useLocalSearchParams} from 'expo-router';
import {ActivityIndicator, StyleSheet, View} from 'react-native';

import {ModuleView} from '~/bridge/module-view';
import {useMe, useModules} from '~/data/queries';
import {Button} from '~/ui/button';
import {Text} from '~/ui/text';
import {space, useTheme} from '~/ui/theme';

export default function ModuleScreen() {
  const {colors} = useTheme();
  const {id} = useLocalSearchParams<{id: string}>();
  const me = useMe();
  const modules = useModules();
  const module = modules.data?.find(module => module.id === id);
  const error = me.error ?? modules.error;

  if (me.data && module) {
    return (
      <ModuleView
        moduleId={module.id}
        moduleName={module.name}
        user={me.data}
      />
    );
  }
  return (
    <View style={styles.notice}>
      {error || modules.data ? (
        <>
          <Text tone="muted" style={styles.centered}>
            {error?.message ?? 'This module is no longer installed.'}
          </Text>
          <Button
            label="Back"
            variant="secondary"
            onPress={() => router.back()}
          />
        </>
      ) : (
        <ActivityIndicator color={colors.mutedForeground} />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  notice: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 12,
    padding: space.page,
  },
  centered: {textAlign: 'center'},
});
