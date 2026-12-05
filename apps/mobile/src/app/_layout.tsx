import {GeistMono_500Medium} from '@expo-google-fonts/geist-mono/500Medium';
import {Inter_400Regular} from '@expo-google-fonts/inter/400Regular';
import {Inter_500Medium} from '@expo-google-fonts/inter/500Medium';
import {Inter_600SemiBold} from '@expo-google-fonts/inter/600SemiBold';
import {
  focusManager,
  QueryCache,
  QueryClient,
  QueryClientProvider,
} from '@tanstack/react-query';
import {useFonts} from 'expo-font';
import {Stack} from 'expo-router';
import * as SplashScreen from 'expo-splash-screen';
import {StatusBar} from 'expo-status-bar';
import {useEffect, useState} from 'react';
import {AppState} from 'react-native';

import {ApiError} from '~/data/api';
import {SessionProvider, useSession} from '~/data/session';
import {useTheme} from '~/ui/theme';
import {ToastProvider, useToast} from '~/ui/toast';

void SplashScreen.preventAutoHideAsync();

/** The screens, behind the pairing screen until a server is paired. */
function Screens() {
  const {colors} = useTheme();
  const {server, forget} = useSession();
  const toast = useToast();
  const [queries] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            // An answer from core is final; only a dropped connection is
            // worth a second try.
            retry: (failures, error) =>
              failures < 1 &&
              error instanceof ApiError &&
              error.problem.code === 'unreachable',
            staleTime: 10_000,
          },
        },
        queryCache: new QueryCache({
          onError(error) {
            // The device was revoked from the dashboard: pair again.
            if (error instanceof ApiError && error.problem.status === 401) {
              toast('This phone was unpaired from Bloom.');
              void forget();
            }
          },
        }),
      }),
  );

  // What one Bloom said must not show up after pairing with another.
  useEffect(() => {
    if (!server) queries.clear();
  }, [server, queries]);

  // What was read while the app was away is stale when it comes back.
  useEffect(() => {
    const subscription = AppState.addEventListener('change', state =>
      focusManager.setFocused(state === 'active'),
    );
    return () => subscription.remove();
  }, []);

  return (
    <QueryClientProvider client={queries}>
      <Stack
        screenOptions={{
          headerShown: false,
          contentStyle: {backgroundColor: colors.background},
        }}
      >
        <Stack.Protected guard={!!server}>
          <Stack.Screen name="index" />
          <Stack.Screen name="server" />
          <Stack.Screen name="m/[id]" />
        </Stack.Protected>
        <Stack.Protected guard={!server}>
          <Stack.Screen name="pair" />
        </Stack.Protected>
      </Stack>
    </QueryClientProvider>
  );
}

export default function RootLayout() {
  const {theme} = useTheme();
  const [loaded, error] = useFonts({
    Inter_400Regular,
    Inter_500Medium,
    Inter_600SemiBold,
    GeistMono_500Medium,
  });
  useEffect(() => {
    if (loaded || error) void SplashScreen.hideAsync();
  }, [loaded, error]);
  if (!loaded && !error) return null;
  return (
    <ToastProvider>
      <StatusBar style={theme === 'dark' ? 'light' : 'dark'} />
      <SessionProvider>
        <Screens />
      </SessionProvider>
    </ToastProvider>
  );
}
