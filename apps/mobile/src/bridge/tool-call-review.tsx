import type {ToolCallDecision} from '@bloom/ui/protocol';
import {Eye, Pencil, Trash2} from 'lucide-react-native';
import {useEffect, useRef, useState} from 'react';
import {Modal, Pressable, ScrollView, StyleSheet, View} from 'react-native';
import {useSafeAreaInsets} from 'react-native-safe-area-context';

import type {ToolCall} from '~/api/generated';
import {approveToolCall, denyToolCall, getToolCall} from '~/data/queries';
import {Button} from '~/ui/button';
import {Text} from '~/ui/text';
import {font, radius, space, useTheme} from '~/ui/theme';

import {BridgeRefusal} from './audio-recorder';

const RISKS = {
  read: {icon: Eye, label: 'Reads'},
  write: {icon: Pencil, label: 'Changes'},
  destructive: {icon: Trash2, label: 'Deletes'},
};

/** What a call that no longer waits came to, as the module learns it. */
function decided(call: ToolCall): ToolCallDecision {
  if (call.status === 'expired') return 'expired';
  if (call.status === 'denied' || call.status === 'invalid') return 'denied';
  return 'approved';
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

interface Review {
  call: ToolCall;
  resolve(decision: ToolCallDecision): void;
  reject(error: BridgeRefusal): void;
}

/**
 * Shows a tool call a module's assistant wants to make, as core has it,
 * and lets the person approve or deny it. Only the host can: a module's
 * page learns the decision, never a way to make it.
 */
export function useToolCallReview(moduleName: string) {
  const {colors} = useTheme();
  const insets = useSafeAreaInsets();
  const [review, setReview] = useState<Review>();
  const [deciding, setDeciding] = useState<'approve' | 'deny'>();
  const current = useRef<Review>(undefined);
  current.current = review;
  // Taken before core answers, so two requests cannot both get a sheet.
  const busy = useRef(false);

  // A review still open ends with the page that asked for it.
  useEffect(
    () => () =>
      current.current?.reject(
        new BridgeRefusal('The page closed.', 'cancelled'),
      ),
    [],
  );

  async function show(id: string): Promise<ToolCallDecision> {
    if (busy.current) {
      throw new BridgeRefusal('A tool call is already shown.', 'unavailable');
    }
    busy.current = true;
    let call: ToolCall;
    try {
      call = await getToolCall(id);
    } catch (error) {
      busy.current = false;
      throw new BridgeRefusal(message(error), 'unavailable');
    }
    if (call.status !== 'awaiting_approval') {
      busy.current = false;
      return decided(call);
    }
    return new Promise((resolve, reject) => setReview({call, resolve, reject}));
  }

  function close() {
    busy.current = false;
    setDeciding(undefined);
    setReview(undefined);
  }

  async function decide(choice: 'approve' | 'deny') {
    if (!review) return;
    setDeciding(choice);
    try {
      const call = await (choice === 'approve'
        ? approveToolCall(review.call.id)
        : denyToolCall(review.call.id));
      review.resolve(decided(call));
    } catch (error) {
      review.reject(new BridgeRefusal(message(error), 'unavailable'));
    } finally {
      close();
    }
  }

  function cancel() {
    // An answer on its way to core is not taken back by a tap outside.
    if (deciding) return;
    review?.reject(new BridgeRefusal('The review was closed.', 'cancelled'));
    close();
  }

  const call = review?.call;
  const destructive = call?.risk === 'destructive';
  const risk = call && RISKS[call.risk];
  const args = Object.entries(call?.args ?? {});
  const sheet = (
    <Modal
      visible={review !== undefined}
      transparent
      statusBarTranslucent
      navigationBarTranslucent
      animationType="fade"
      onRequestClose={cancel}
    >
      <Pressable
        accessibilityLabel="Close without deciding"
        style={[styles.overlay, {backgroundColor: colors.overlay}]}
        onPress={cancel}
      />
      {call && risk && (
        <View
          style={[
            styles.sheet,
            {
              backgroundColor: colors.background,
              paddingBottom: insets.bottom + space.page,
            },
          ]}
        >
          <View style={styles.header}>
            {/* Core's titles are imperatives ("Delete a model"). */}
            <Text variant="heading">
              {`Bloom wants to ${call.title.charAt(0).toLowerCase()}${call.title.slice(1)}`}
            </Text>
            <Text tone="muted">
              {`${call.description} ${moduleName} asks to do it as you.`}
            </Text>
          </View>
          <View style={styles.risk}>
            <risk.icon
              size={16}
              color={destructive ? colors.destructive : colors.mutedForeground}
            />
            <Text
              variant="small"
              tone={destructive ? 'destructive' : 'muted'}
              style={styles.riskLabel}
            >
              {risk.label}
            </Text>
            <Text variant="small" tone="muted" style={styles.code}>
              {call.tool}
            </Text>
          </View>
          {args.length > 0 && (
            <ScrollView
              style={[styles.args, {backgroundColor: colors.muted}]}
              contentContainerStyle={styles.argsContent}
            >
              {args.map(([name, value]) => (
                <View key={name}>
                  <Text variant="small" tone="muted" style={styles.code}>
                    {name}
                  </Text>
                  <Text variant="small" style={styles.code}>
                    {typeof value === 'string'
                      ? value
                      : JSON.stringify(value, null, 2)}
                  </Text>
                </View>
              ))}
            </ScrollView>
          )}
          <View style={styles.actions}>
            <View style={styles.action}>
              <Button
                label="Deny"
                variant="secondary"
                disabled={deciding === 'approve'}
                busy={deciding === 'deny'}
                onPress={() => void decide('deny')}
              />
            </View>
            <View style={styles.action}>
              <Button
                label={destructive ? call.title.split(' ')[0] : 'Allow once'}
                variant={destructive ? 'destructive' : 'primary'}
                disabled={deciding === 'deny'}
                busy={deciding === 'approve'}
                onPress={() => void decide('approve')}
              />
            </View>
          </View>
        </View>
      )}
    </Modal>
  );

  return {show, sheet};
}

const styles = StyleSheet.create({
  overlay: {flex: 1},
  sheet: {
    position: 'absolute',
    left: 0,
    right: 0,
    bottom: 0,
    padding: space.page,
    paddingTop: 28,
    gap: 20,
    borderTopLeftRadius: radius.dialog,
    borderTopRightRadius: radius.dialog,
  },
  header: {gap: 8},
  risk: {flexDirection: 'row', alignItems: 'center', gap: 6},
  riskLabel: {flex: 1},
  code: {fontFamily: font.code},
  args: {maxHeight: 200, borderRadius: radius.item},
  argsContent: {padding: 16, gap: 10},
  actions: {flexDirection: 'row', gap: 12},
  action: {flex: 1},
});
