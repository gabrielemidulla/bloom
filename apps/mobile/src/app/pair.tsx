import {CameraView, useCameraPermissions} from 'expo-camera';
import {useLocalSearchParams} from 'expo-router';
import {ScanLine} from 'lucide-react-native';
import {useEffect, useRef, useState} from 'react';
import {
  KeyboardAvoidingView,
  Linking,
  Platform,
  ScrollView,
  StyleSheet,
  View,
} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';

import {usePair} from '~/data/queries';
import {
  formatPairingCode,
  normalizeServerUrl,
  parsePairing,
} from '~/lib/pairing';
import {BloomIcon} from '~/ui/brand';
import {Button} from '~/ui/button';
import {Field} from '~/ui/field';
import {Text} from '~/ui/text';
import {radius, space, useTheme} from '~/ui/theme';

type Pair = ReturnType<typeof usePair>;

/** The camera, looking for the dashboard's pairing QR code. */
function Scanner({pair, onCancel}: {pair: Pair; onCancel: () => void}) {
  const {colors} = useTheme();
  const [permission, request] = useCameraPermissions();
  const [stray, setStray] = useState(false);
  // The camera reports the same code many times a second; one is enough.
  const seen = useRef<string>(undefined);

  function onScanned(text: string) {
    if (pair.isPending || seen.current === text) return;
    seen.current = text;
    const pairing = parsePairing(text);
    setStray(!pairing);
    // A failed code may be scanned again: Bloom may be reachable by then.
    if (pairing) {
      pair.mutate(pairing, {onError: () => (seen.current = undefined)});
    }
  }

  if (!permission) return null;
  if (!permission.granted) {
    return (
      <View style={styles.stack}>
        <Text tone="muted">
          {permission.canAskAgain
            ? 'Bloom needs the camera to scan the code. Nothing is recorded.'
            : 'Bloom is not allowed to use the camera. Allow it in Settings, or enter the code manually.'}
        </Text>
        {permission.canAskAgain ? (
          <Button label="Allow the camera" onPress={() => void request()} />
        ) : (
          <Button
            label="Open Settings"
            onPress={() => void Linking.openSettings()}
          />
        )}
        <Button label="Back" variant="ghost" onPress={onCancel} />
      </View>
    );
  }
  return (
    <View style={styles.stack}>
      <View style={[styles.camera, {backgroundColor: colors.secondary}]}>
        <CameraView
          style={StyleSheet.absoluteFill}
          barcodeScannerSettings={{barcodeTypes: ['qr']}}
          onBarcodeScanned={({data}) => onScanned(data)}
        />
      </View>
      <Text tone={stray || pair.error ? 'destructive' : 'muted'}>
        {pair.isPending
          ? 'Pairing…'
          : stray
            ? 'That is not a Bloom pairing code. Scan the one in the dashboard.'
            : (pair.error?.message ??
              'Point the camera at the code in the dashboard.')}
      </Text>
      <Button label="Back" variant="ghost" onPress={onCancel} />
    </View>
  );
}

/** The fallback: the server's address and the code, typed. */
function Manual({pair, onCancel}: {pair: Pair; onCancel: () => void}) {
  const [address, setAddress] = useState('');
  const [code, setCode] = useState('');
  const url = normalizeServerUrl(address);
  const complete = code.length === 9;
  return (
    <View style={styles.stack}>
      <Field
        label="Bloom’s address"
        placeholder="192.168.1.20:4100"
        value={address}
        onChangeText={text => {
          pair.reset();
          setAddress(text);
        }}
        autoCapitalize="none"
        keyboardType="url"
        returnKeyType="next"
      />
      <Field
        label="Pairing code"
        placeholder="XXXX-XXXX"
        value={code}
        onChangeText={text => {
          pair.reset();
          setCode(formatPairingCode(text));
        }}
        autoCapitalize="characters"
        code
      />
      {pair.error && <Text tone="destructive">{pair.error.message}</Text>}
      <Button
        label="Pair"
        disabled={!url || !complete}
        busy={pair.isPending}
        onPress={() => url && pair.mutate({urls: [url], code})}
      />
      <Button label="Back" variant="ghost" onPress={onCancel} />
    </View>
  );
}

export default function PairScreen() {
  const pair = usePair();
  const [mode, setMode] = useState<'scan' | 'manual'>();

  // A pairing link that opened the app: bloom://pair?url=<address>&code=<code>.
  const link = useLocalSearchParams<{url?: string; code?: string}>();
  const {mutate} = pair;
  useEffect(() => {
    const url = link.url && normalizeServerUrl(link.url);
    if (url && link.code) mutate({urls: [url], code: link.code});
  }, [link.url, link.code, mutate]);

  function choose(next?: 'scan' | 'manual') {
    pair.reset();
    setMode(next);
  }

  return (
    <SafeAreaView style={styles.screen}>
      <KeyboardAvoidingView
        style={styles.screen}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        <ScrollView
          contentContainerStyle={styles.content}
          keyboardShouldPersistTaps="handled"
        >
          <BloomIcon size={40} />
          <View style={styles.intro}>
            <Text variant="title">Pair with your Bloom</Text>
            <Text tone="muted">
              In the dashboard, open Settings, then Devices, and choose Pair a
              device. It shows a QR code for this phone.
            </Text>
          </View>
          {mode === 'scan' ? (
            <Scanner pair={pair} onCancel={() => choose()} />
          ) : mode === 'manual' ? (
            <Manual pair={pair} onCancel={() => choose()} />
          ) : (
            <View style={styles.stack}>
              <Button
                label="Scan the code"
                icon={props => <ScanLine {...props} />}
                onPress={() => choose('scan')}
              />
              <Button
                label="Enter manually"
                variant="ghost"
                onPress={() => choose('manual')}
              />
              {pair.isPending ? (
                <Text tone="muted">Pairing…</Text>
              ) : (
                pair.error && (
                  <Text tone="destructive">{pair.error.message}</Text>
                )
              )}
            </View>
          )}
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1},
  content: {
    flexGrow: 1,
    justifyContent: 'center',
    padding: space.page,
    gap: space.section,
  },
  intro: {gap: 12},
  stack: {gap: 16},
  camera: {
    aspectRatio: 1,
    borderRadius: radius.dialog,
    overflow: 'hidden',
  },
});
