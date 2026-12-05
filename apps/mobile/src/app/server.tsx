import {router} from 'expo-router';
import {ChevronLeft} from 'lucide-react-native';
import {Alert, Pressable, ScrollView, StyleSheet, View} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';

import {useForget, useMe, useSystemInfo} from '~/data/queries';
import {useServer} from '~/data/session';
import {Button} from '~/ui/button';
import {Card} from '~/ui/card';
import {Text} from '~/ui/text';
import {space, useTheme} from '~/ui/theme';

function Row({label, value}: {label: string; value?: string}) {
  return (
    <View style={styles.row}>
      <Text tone="muted">{label}</Text>
      <Text style={styles.value} numberOfLines={1}>
        {value ?? '…'}
      </Text>
    </View>
  );
}

export default function ServerScreen() {
  const {colors} = useTheme();
  const server = useServer();
  const system = useSystemInfo().data;
  const me = useMe().data;
  const forget = useForget();
  const name = system?.name ?? 'Bloom';
  const rule = <View style={[styles.rule, {backgroundColor: colors.border}]} />;

  function confirmForget() {
    Alert.alert(
      `Forget ${name}?`,
      'This phone is unpaired and signed out. To use it again, pair it from the dashboard.',
      [
        {text: 'Cancel', style: 'cancel'},
        {
          text: 'Forget',
          style: 'destructive',
          onPress: () => forget.mutate(),
        },
      ],
    );
  }

  return (
    <SafeAreaView style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          hitSlop={12}
          onPress={() => router.back()}
          style={({pressed}) => [styles.back, pressed && styles.pressed]}
        >
          <ChevronLeft size={24} color={colors.foreground} />
        </Pressable>
        <View style={styles.header}>
          <Text variant="title">{name}</Text>
          <Text tone="muted">The Bloom this phone is paired with.</Text>
        </View>
        <Card>
          <Row label="Address" value={server.url.replace(/^https?:\/\//, '')} />
          {rule}
          <Row label="Signed in as" value={me?.name} />
          {rule}
          <Row label="Email" value={me?.email} />
          {rule}
          <Row label="Version" value={system?.version} />
        </Card>
        <Button
          label="Forget this server"
          variant="destructive"
          busy={forget.isPending}
          onPress={confirmForget}
        />
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1},
  content: {padding: space.page, gap: space.section},
  back: {marginLeft: -6, alignSelf: 'flex-start'},
  pressed: {opacity: 0.6},
  header: {gap: 8},
  row: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    gap: 16,
    padding: space.card,
  },
  value: {flexShrink: 1},
  rule: {height: StyleSheet.hairlineWidth, marginHorizontal: space.card},
});
