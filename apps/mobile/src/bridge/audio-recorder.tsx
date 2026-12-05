import type {BridgeErrorCode, EncodedBlob} from '@bloom/sdk/protocol';
import {
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder as useNativeRecorder,
  useAudioRecorderState,
  type RecordingOptions,
} from 'expo-audio';
import {File} from 'expo-file-system';
import {Mic, MicOff} from 'lucide-react-native';
import {useEffect, useRef, useState} from 'react';
import {
  ActivityIndicator,
  Linking,
  Modal,
  Pressable,
  StyleSheet,
  View,
} from 'react-native';
import {useSafeAreaInsets} from 'react-native-safe-area-context';

import {formatClock} from '~/lib/format';
import {Button} from '~/ui/button';
import {Text} from '~/ui/text';
import {radius, space, useTheme} from '~/ui/theme';

/** A request the host turned down, with the code the module sees. */
export class BridgeRefusal extends Error {
  constructor(
    message: string,
    readonly code: BridgeErrorCode,
  ) {
    super(message);
  }
}

// Speech, kept small: the recording crosses the bridge as one base64 string.
const OPTIONS: RecordingOptions = {
  ...RecordingPresets.HIGH_QUALITY,
  numberOfChannels: 1,
  bitRate: 64_000,
  isMeteringEnabled: true,
};
/** The container and codec `OPTIONS` makes on both platforms. */
const TYPE = 'audio/mp4';
/**
 * The longest recording: about 6 MB of base64, which a WebView still takes
 * in one message. It stops by itself there and the page gets what was said.
 */
const MAX_MS = 10 * 60_000;
/** The quietest level the ring still shows, in dBFS. */
const FLOOR_DB = -50;

type Phase = 'starting' | 'recording' | 'saving' | 'denied';

interface Session {
  resolve(audio: EncodedBlob): void;
  reject(error: BridgeRefusal): void;
}

/**
 * Records audio for a module's page with the phone's microphone. `record`
 * opens a small recorder; it resolves with the recording on Stop and
 * rejects on Cancel or when the microphone is refused.
 */
export function useAudioRecorder(moduleName: string) {
  const {colors} = useTheme();
  const insets = useSafeAreaInsets();
  const [phase, setPhase] = useState<Phase>();
  const session = useRef<Session>(undefined);
  const recorder = useNativeRecorder(OPTIONS);
  const {durationMillis, metering = FLOOR_DB} = useAudioRecorderState(
    recorder,
    100,
  );

  /** Stops the microphone and drops the file, returning its contents. */
  async function finish(keep: boolean): Promise<string | undefined> {
    let uri: string | null;
    try {
      if (recorder.isRecording) await recorder.stop();
      uri = recorder.uri;
    } catch {
      // The screen is gone and took the native recorder with it.
      uri = null;
    } finally {
      await setAudioModeAsync({allowsRecording: false});
    }
    if (!uri) return undefined;
    const file = new File(uri);
    try {
      return keep ? await file.base64() : undefined;
    } finally {
      file.delete();
    }
  }

  function refuse(code: BridgeErrorCode, message: string) {
    const current = session.current;
    session.current = undefined;
    setPhase(undefined);
    current?.reject(new BridgeRefusal(message, code));
    void finish(false).catch(() => {});
  }

  // Whatever is still recording stops with the page that asked for it.
  useEffect(() => () => refuse('cancelled', 'The page closed.'), []);

  async function start(current: Session) {
    // The sheet waits for the system's own question to be answered.
    const {granted} = await requestRecordingPermissionsAsync();
    if (session.current !== current) return;
    if (!granted) return setPhase('denied');
    setPhase('starting');
    await setAudioModeAsync({allowsRecording: true, playsInSilentMode: true});
    await recorder.prepareToRecordAsync();
    if (session.current !== current) return;
    recorder.record();
    setPhase('recording');
  }

  function record(): Promise<EncodedBlob> {
    if (session.current) {
      return Promise.reject(
        new BridgeRefusal('A recording is already going.', 'unavailable'),
      );
    }
    return new Promise((resolve, reject) => {
      const current: Session = {resolve, reject};
      session.current = current;
      start(current).catch(() =>
        refuse('unavailable', 'The microphone could not be started.'),
      );
    });
  }

  async function stop() {
    const current = session.current;
    setPhase('saving');
    try {
      const base64 = await finish(true);
      if (!base64) throw new Error('Nothing was recorded.');
      if (session.current !== current) return;
      session.current = undefined;
      setPhase(undefined);
      current?.resolve({type: TYPE, base64});
    } catch {
      refuse('unavailable', 'The recording could not be saved.');
    }
  }

  const atLimit = phase === 'recording' && durationMillis >= MAX_MS;
  useEffect(() => {
    if (atLimit) void stop();
  }, [atLimit]);

  function close() {
    // Saving takes a moment and then closes by itself.
    if (phase === 'saving') return;
    if (phase === 'denied') {
      refuse('denied', 'The microphone was not allowed.');
    } else {
      refuse('cancelled', 'The recording was cancelled.');
    }
  }

  const denied = phase === 'denied';
  const level = Math.min(Math.max(1 - metering / FLOOR_DB, 0), 1);
  const sheet = (
    <Modal
      visible={phase !== undefined}
      transparent
      statusBarTranslucent
      navigationBarTranslucent
      animationType="fade"
      onRequestClose={close}
    >
      <Pressable
        accessibilityLabel="Cancel the recording"
        style={[styles.overlay, {backgroundColor: colors.overlay}]}
        onPress={close}
      />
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
          <Text variant="heading">
            {denied
              ? 'Can’t use the microphone'
              : `Recording for ${moduleName}`}
          </Text>
          <Text tone="muted">
            {denied
              ? 'Bloom is not allowed to use the microphone. Allow it in Settings, then try again.'
              : `When you stop, ${moduleName} gets the recording.`}
          </Text>
        </View>
        <View style={styles.meter}>
          <View style={styles.ring}>
            {phase === 'recording' && (
              <View
                style={[
                  StyleSheet.absoluteFill,
                  styles.round,
                  {
                    backgroundColor: colors.destructive,
                    opacity: 0.12,
                    transform: [{scale: 1 + level * 0.6}],
                  },
                ]}
              />
            )}
            <View
              style={[
                styles.dot,
                styles.round,
                {backgroundColor: denied ? colors.muted : colors.destructive},
              ]}
            >
              {denied ? (
                <MicOff size={24} color={colors.mutedForeground} />
              ) : phase === 'recording' ? (
                <Mic size={24} color={colors.background} />
              ) : (
                <ActivityIndicator color={colors.background} />
              )}
            </View>
          </View>
          {!denied && (
            <Text variant="title" style={styles.clock}>
              {formatClock(
                phase === 'recording' ? Math.floor(durationMillis / 1000) : 0,
              )}
            </Text>
          )}
        </View>
        {denied ? (
          <View style={styles.actions}>
            <View style={styles.action}>
              <Button label="Close" variant="secondary" onPress={close} />
            </View>
            <View style={styles.action}>
              <Button
                label="Open Settings"
                onPress={() => void Linking.openSettings()}
              />
            </View>
          </View>
        ) : (
          <View style={styles.actions}>
            <View style={styles.action}>
              <Button
                label="Cancel"
                variant="secondary"
                disabled={phase === 'saving'}
                onPress={close}
              />
            </View>
            <View style={styles.action}>
              <Button
                label="Stop"
                disabled={phase === 'starting'}
                busy={phase === 'saving'}
                onPress={() => void stop()}
              />
            </View>
          </View>
        )}
      </View>
    </Modal>
  );

  return {record, sheet};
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
    gap: 28,
    borderTopLeftRadius: radius.dialog,
    borderTopRightRadius: radius.dialog,
  },
  header: {gap: 8},
  meter: {alignItems: 'center', gap: 16, paddingVertical: 8},
  ring: {
    width: 96,
    height: 96,
    alignItems: 'center',
    justifyContent: 'center',
  },
  round: {borderRadius: radius.full},
  dot: {
    width: 64,
    height: 64,
    alignItems: 'center',
    justifyContent: 'center',
  },
  clock: {fontVariant: ['tabular-nums']},
  actions: {flexDirection: 'row', gap: 12},
  action: {flex: 1},
});
