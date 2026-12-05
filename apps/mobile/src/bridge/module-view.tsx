import {
  HOST_ROUTE,
  PROTOCOL,
  type HostMessage,
  type InitState,
  type ModuleMessage,
} from '@bloom/ui/protocol';
import {getLocales} from 'expo-localization';
import {router} from 'expo-router';
import {ChevronLeft} from 'lucide-react-native';
import {useEffect, useRef, useState} from 'react';
import {
  ActivityIndicator,
  Alert,
  BackHandler,
  KeyboardAvoidingView,
  Linking,
  Platform,
  Pressable,
  StyleSheet,
  View,
} from 'react-native';
import {SafeAreaView} from 'react-native-safe-area-context';
import {WebView, type WebViewMessageEvent} from 'react-native-webview';

import type {User} from '~/api/generated';
import {createUiToken} from '~/data/queries';
import {useServer} from '~/data/session';
import {Button} from '~/ui/button';
import {Text} from '~/ui/text';
import {space, useTheme} from '~/ui/theme';
import {useToast} from '~/ui/toast';

import {BridgeRefusal, useAudioRecorder} from './audio-recorder';
import {useToolCallReview} from './tool-call-review';

/** How long a module's page gets to say `ready` before we call it stuck. */
const READY_TIMEOUT_MS = 10_000;

type HostEvent = HostMessage extends infer M
  ? M extends {protocol: string}
    ? Omit<M, 'protocol'>
    : never
  : never;

/**
 * The host side of the `bloom/1` bridge on a phone: a WebView showing a
 * module's UI under a title bar, and the answers to everything it asks
 * over `ReactNativeWebView.postMessage`.
 */
export function ModuleView({
  moduleId,
  moduleName,
  user,
}: {
  moduleId: string;
  moduleName: string;
  user: User;
}) {
  const {theme, colors} = useTheme();
  const server = useServer();
  const toast = useToast();
  const recorder = useAudioRecorder(moduleName);
  const toolCalls = useToolCallReview(moduleName);
  // `object`: the library's default type argument makes its props `never`.
  const webview = useRef<WebView<object>>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'stuck' | 'left'>(
    'loading',
  );
  const [attempt, setAttempt] = useState(0);
  const [title, setTitle] = useState('');
  // The module's routes, oldest first, so Back steps through them before it
  // leaves the module. Empty until the page has connected.
  const routes = useRef<string[]>([]);
  // Set the moment the WebView starts loading another document, before React
  // gets to take it down: nothing that document sends is answered.
  const left = useRef(false);
  const asking = useRef(false);
  // The message handler outlives renders; it reads the latest values here.
  const latest = useRef({
    user,
    theme,
    record: recorder.record,
    review: toolCalls.show,
  });
  latest.current = {
    user,
    theme,
    record: recorder.record,
    review: toolCalls.show,
  };

  const page = `${server.url}/modules/${moduleId}/ui/`;
  const isPage = (url: string) => url.split('#')[0] === page;

  function post(message: HostEvent) {
    webview.current?.postMessage(
      JSON.stringify({protocol: PROTOCOL, ...message}),
    );
  }

  function back(): boolean {
    if (routes.current.length > 1) {
      routes.current.pop();
      post({type: 'route', path: routes.current.at(-1)!});
    } else {
      router.back();
    }
    return true;
  }

  useEffect(() => {
    setStatus('loading');
    setTitle('');
    routes.current = [];
    left.current = false;
    const timer = setTimeout(
      () => setStatus(current => (current === 'loading' ? 'stuck' : current)),
      READY_TIMEOUT_MS,
    );
    return () => clearTimeout(timer);
  }, [moduleId, attempt]);

  useEffect(() => {
    const subscription = BackHandler.addEventListener(
      'hardwareBackPress',
      back,
    );
    return () => subscription.remove();
  }, []);

  useEffect(() => {
    if (routes.current.length) post({type: 'theme', theme});
  }, [theme]);

  async function token() {
    const {token, expires_at} = await createUiToken(moduleId);
    return {value: token, expiresAt: new Date(expires_at).getTime()};
  }

  function confirm(
    options: Extract<ModuleMessage, {type: 'confirm'}>['options'],
  ) {
    return new Promise<boolean>(resolve =>
      Alert.alert(
        options.title,
        options.message,
        [
          {
            text: options.cancelLabel ?? 'Cancel',
            style: 'cancel',
            onPress: () => resolve(false),
          },
          {
            text: options.confirmLabel ?? 'Confirm',
            style: options.destructive ? 'destructive' : 'default',
            onPress: () => resolve(true),
          },
        ],
        {cancelable: true, onDismiss: () => resolve(false)},
      ),
    );
  }

  function navigateHost(path: string) {
    if (!HOST_ROUTE.test(path)) {
      // Only the module's author sees this; the page stays put.
      return console.warn(
        `Bloom: ${path} is not a dashboard page a module may open.`,
      );
    }
    if (path === '/') return router.dismissTo('/');
    // The app has no models, modules or settings pages: the dashboard does.
    return void Linking.openURL(server.url + path);
  }

  /**
   * Opens a page the module navigated to in the browser. Without a tap behind
   * it the person is asked first, so a page cannot throw them out of the app.
   */
  function openOutside(url: string, tapped: boolean) {
    if (tapped) return void Linking.openURL(url);
    if (asking.current) return;
    asking.current = true;
    const done = () => {
      asking.current = false;
    };
    Alert.alert(
      `Open ${url.split('/')[2]}?`,
      `${moduleName} wants to open this page in your browser.`,
      [
        {text: 'Cancel', style: 'cancel', onPress: done},
        {
          text: 'Open',
          onPress: () => {
            done();
            void Linking.openURL(url);
          },
        },
      ],
      {cancelable: true, onDismiss: done},
    );
  }

  async function answer(message: ModuleMessage) {
    const now = latest.current;
    switch (message.type) {
      case 'connect': {
        routes.current = ['/'];
        const state: InitState = {
          moduleId,
          // Bridge users stay `admin` or `member`; custom roles are members.
          user: {
            ...now.user,
            role: now.user.role === 'admin' ? 'admin' : 'member',
          },
          theme: now.theme,
          locale: getLocales()[0].languageTag,
          platform: Platform.OS === 'ios' ? 'ios' : 'android',
          route: '/',
          token: await token(),
          features: ['recordAudio', 'approveToolCall'],
        };
        return state;
      }
      case 'token':
        return token();
      case 'confirm':
        return confirm(message.options);
      case 'recordAudio':
        return now.record();
      case 'approveToolCall':
        return now.review(message.callId);
      case 'ready':
        return setStatus('ready');
      case 'navigate':
        if (message.host) return navigateHost(message.path);
        if (message.replace) routes.current.pop();
        // Replacing a route with the one before it must not leave Back a
        // step that goes nowhere.
        if (routes.current.at(-1) !== message.path) {
          routes.current.push(message.path);
        }
        return;
      case 'setTitle':
        return setTitle(message.title);
      case 'toast':
        return toast(message.message, message.kind);
    }
  }

  async function receive(event: WebViewMessageEvent) {
    if (left.current) return;
    let message: ModuleMessage | null;
    try {
      message = JSON.parse(event.nativeEvent.data);
    } catch {
      return;
    }
    if (message?.protocol !== PROTOCOL) return;
    if (!('id' in message)) return answer(message);
    try {
      const result = await answer(message);
      if (!left.current)
        post({type: 'reply', id: message.id, ok: true, result});
    } catch (error) {
      if (left.current) return;
      post({
        type: 'reply',
        id: message.id,
        ok: false,
        error: error instanceof Error ? error.message : String(error),
        code: error instanceof BridgeRefusal ? error.code : undefined,
      });
    }
  }

  const failed = status === 'stuck' || status === 'left';
  return (
    <SafeAreaView style={styles.screen}>
      <View style={styles.bar}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Back"
          hitSlop={12}
          onPress={back}
          style={({pressed}) => pressed && styles.pressed}
        >
          <ChevronLeft size={24} color={colors.foreground} />
        </Pressable>
        <Text variant="heading" numberOfLines={1} style={styles.title}>
          {moduleName}
          {/* A page titled like the module itself adds nothing. */}
          {title && title !== moduleName && (
            <Text tone="muted">{`  ${title}`}</Text>
          )}
        </Text>
      </View>
      <KeyboardAvoidingView style={styles.screen} behavior="padding">
        {/* Gone once it fails: nothing keeps running unseen behind the notice. */}
        {!failed && (
          <WebView<object>
            key={attempt}
            ref={webview}
            source={{uri: page}}
            onMessage={event => void receive(event)}
            // The bridge serves one document. If the WebView ever starts
            // loading another, it must not inherit the user and the token.
            onLoadStart={event => {
              if (!isPage(event.nativeEvent.url)) {
                left.current = true;
                routes.current = [];
                setStatus('left');
              }
            }}
            // Anything the page links or navigates to opens in the browser.
            // Only iOS tells frames apart and says what was tapped; Android
            // reports every load as the top frame's, so it always asks.
            onShouldStartLoadWithRequest={request => {
              if (isPage(request.url) || request.isTopFrame === false) {
                return true;
              }
              if (/^https?:/.test(request.url)) {
                openOutside(request.url, request.navigationType === 'click');
              }
              return false;
            }}
            allowFileAccess={false}
            webviewDebuggingEnabled={__DEV__}
            overScrollMode="never"
            bounces={false}
            style={[
              styles.page,
              {backgroundColor: colors.background},
              status !== 'ready' && styles.hidden,
            ]}
            containerStyle={{backgroundColor: colors.background}}
          />
        )}
        {status === 'loading' && (
          <View style={[StyleSheet.absoluteFill, styles.notice]}>
            <ActivityIndicator color={colors.mutedForeground} />
          </View>
        )}
        {failed && (
          <View style={[StyleSheet.absoluteFill, styles.notice]}>
            <Text variant="heading">
              {status === 'left'
                ? `${moduleName} went somewhere else`
                : `${moduleName} did not answer`}
            </Text>
            <Text tone="muted" style={styles.centered}>
              {status === 'left'
                ? 'Its page navigated away, so Bloom stopped serving it. Reload it to carry on.'
                : 'It may still be starting, or its interface failed to load.'}
            </Text>
            <Button
              label="Try again"
              variant="secondary"
              onPress={() => setAttempt(count => count + 1)}
            />
          </View>
        )}
      </KeyboardAvoidingView>
      {recorder.sheet}
      {toolCalls.sheet}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: {flex: 1},
  bar: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingHorizontal: space.page - 6,
    height: space.control,
  },
  title: {flex: 1},
  pressed: {opacity: 0.6},
  page: {flex: 1},
  hidden: {opacity: 0},
  notice: {
    alignItems: 'center',
    justifyContent: 'center',
    gap: 12,
    padding: space.page,
  },
  centered: {textAlign: 'center'},
});
