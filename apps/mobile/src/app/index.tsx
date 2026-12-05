import {router} from 'expo-router';
import {ChevronRight} from 'lucide-react-native';
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  View,
} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';

import {
  useHardware,
  useLoaded,
  useCan,
  useMe,
  useModules,
  useStorage,
  type Module,
} from '~/data/queries';
import {formatBytes, formatMemory} from '~/lib/format';
import {BloomIcon} from '~/ui/brand';
import {Card} from '~/ui/card';
import {ModuleTile} from '~/ui/module-icon';
import {Text} from '~/ui/text';
import {radius, space, useTheme} from '~/ui/theme';
import {useToast} from '~/ui/toast';

function greeting(): string {
  const hour = new Date().getHours();
  if (hour < 5) return 'Still up';
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

/** What a module that cannot be opened is doing instead. */
const WAITING: Partial<Record<Module['status'], string>> = {
  installing: 'Installing',
  downloading: 'Downloading its models',
  blocked: 'Blocked',
  failed: 'Failed',
};

function ModuleRow({module}: {module: Module}) {
  const {colors} = useTheme();
  const toast = useToast();
  const waiting = WAITING[module.status];
  const open = !waiting && module.has_ui;

  function onPress() {
    if (open) return router.push(`/m/${module.id}`);
    toast(
      waiting
        ? `${module.name} is not ready yet. See the dashboard for details.`
        : `${module.name} has no screen of its own.`,
    );
  }

  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      style={({pressed}) => pressed && styles.pressed}
    >
      <Card style={styles.module}>
        <ModuleTile icon={module.icon} />
        <View style={styles.grow}>
          <Text variant="heading">{module.name}</Text>
          <Text variant="small" tone="muted" numberOfLines={2}>
            {waiting ?? module.description}
          </Text>
        </View>
        {open && <ChevronRight size={18} color={colors.mutedForeground} />}
      </Card>
    </Pressable>
  );
}

/** One figure about the machine. */
function Glance({
  label,
  value,
  detail,
  fraction,
}: {
  label: string;
  value?: string;
  detail?: string;
  /** Draws a bar this full, from 0 to 1. */
  fraction?: number;
}) {
  const {colors} = useTheme();
  return (
    <View style={styles.glance}>
      <View style={styles.glanceLine}>
        <Text tone="muted">{label}</Text>
        <Text variant="label">{value ?? '…'}</Text>
      </View>
      {fraction !== undefined && (
        <View style={[styles.track, {backgroundColor: colors.secondary}]}>
          <View
            style={[
              styles.track,
              {
                backgroundColor: colors.foreground,
                width: `${Math.round(fraction * 100)}%`,
              },
            ]}
          />
        </View>
      )}
      {detail && (
        <Text variant="small" tone="muted" numberOfLines={1}>
          {detail}
        </Text>
      )}
    </View>
  );
}

function AtAGlance() {
  const {colors} = useTheme();
  const hardware = useHardware().data;
  const loaded = useLoaded().data;
  const storage = useStorage().data;
  const gpu = hardware?.gpus[0];
  const memory = gpu
    ? {used: gpu.total_mb - gpu.free_mb, total: gpu.total_mb, name: gpu.name}
    : hardware && {
        used: hardware.ram_total_mb - hardware.ram_available_mb,
        total: hardware.ram_total_mb,
        name: hardware.cpu_name ?? hardware.platform,
      };
  const rule = <View style={[styles.rule, {backgroundColor: colors.border}]} />;
  return (
    <Card>
      <Glance
        label={gpu || !hardware ? 'GPU memory' : 'Memory'}
        value={
          memory &&
          `${formatMemory(memory.used)} of ${formatMemory(memory.total)}`
        }
        detail={memory?.name}
        fraction={memory && memory.used / memory.total}
      />
      {rule}
      <Glance
        label="Loaded models"
        value={loaded && (loaded.length === 0 ? 'None' : String(loaded.length))}
        detail={
          loaded &&
          (loaded.length
            ? loaded.map(instance => instance.model ?? instance.id).join(', ')
            : 'Models load when a module needs them')
        }
      />
      {rule}
      <Glance
        label="Model storage"
        value={storage && formatBytes(storage.used_bytes)}
        detail={
          storage && `${formatBytes(storage.disk_free_bytes)} free on disk`
        }
      />
    </Card>
  );
}

export default function HomeScreen() {
  const {colors} = useTheme();
  const me = useMe();
  const modules = useModules();
  const hardware = useHardware();
  const loaded = useLoaded();
  const storage = useStorage();
  const seesModels = useCan('models:read');
  const enabled = modules.data?.filter(module => module.status !== 'disabled');
  const name = me.data?.name.split(' ')[0];

  function refresh() {
    for (const query of [me, modules, hardware, loaded, storage]) {
      void query.refetch();
    }
  }

  return (
    <SafeAreaView style={styles.screen}>
      <ScrollView
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl
            refreshing={modules.isRefetching && !modules.isFetchedAfterMount}
            onRefresh={refresh}
            tintColor={colors.mutedForeground}
          />
        }
      >
        <View style={styles.bar}>
          <BloomIcon />
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="This phone and its server"
            hitSlop={12}
            onPress={() => router.push('/server')}
            style={({pressed}) => [
              styles.avatar,
              {backgroundColor: colors.secondary},
              pressed && styles.pressed,
            ]}
          >
            <Text variant="label">{name?.[0]?.toUpperCase()}</Text>
          </Pressable>
        </View>

        <View style={styles.header}>
          <Text variant="title">
            {name ? `${greeting()}, ${name}` : greeting()}
          </Text>
          <Text tone="muted">Everything here runs on your own hardware.</Text>
        </View>

        <View style={styles.section}>
          <Text variant="label">Your modules</Text>
          {modules.error ? (
            <Text tone="destructive">{modules.error.message}</Text>
          ) : enabled?.length === 0 ? (
            <Text tone="muted">
              No modules are enabled for you yet. Whoever manages this Bloom can
              enable them in the dashboard.
            </Text>
          ) : (
            enabled?.map(module => (
              <ModuleRow key={module.id} module={module} />
            ))
          )}
        </View>

        {seesModels && (
          <View style={styles.section}>
            <Text variant="label">This machine</Text>
            <AtAGlance />
          </View>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1},
  content: {padding: space.page, gap: space.section},
  bar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  avatar: {
    width: 36,
    height: 36,
    borderRadius: radius.full,
    alignItems: 'center',
    justifyContent: 'center',
  },
  header: {gap: 8},
  section: {gap: 12},
  module: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 16,
    padding: space.card,
  },
  grow: {flex: 1, gap: 2},
  pressed: {opacity: 0.6},
  glance: {padding: space.card, gap: 10},
  glanceLine: {
    flexDirection: 'row',
    alignItems: 'baseline',
    justifyContent: 'space-between',
    gap: 12,
  },
  rule: {height: StyleSheet.hairlineWidth, marginHorizontal: space.card},
  track: {height: 6, borderRadius: radius.chip},
});
