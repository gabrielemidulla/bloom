import type {ToastKind} from '@bloom/sdk/protocol';
import {createContext, use, useEffect, useRef, useState} from 'react';
import {Animated, Easing, StyleSheet} from 'react-native';
import {useSafeAreaInsets} from 'react-native-safe-area-context';

import {Text} from './text';
import {duration, radius, space, useTheme} from './theme';

type Show = (message: string, kind?: ToastKind) => void;

const SHOWN_MS = 4000;
const ToastContext = createContext<Show>(() => {});

/** Shows one short message at a time over whatever screen is up. */
export function ToastProvider({children}: {children: React.ReactNode}) {
  const {colors} = useTheme();
  const insets = useSafeAreaInsets();
  const [toast, setToast] = useState<{message: string; kind: ToastKind}>();
  const shown = useRef(new Animated.Value(0)).current;
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const show: Show = (message, kind = 'info') => {
    clearTimeout(timer.current);
    setToast({message, kind});
    Animated.timing(shown, {
      toValue: 1,
      duration: duration.base,
      easing: Easing.out(Easing.cubic),
      useNativeDriver: true,
    }).start();
    timer.current = setTimeout(() => {
      Animated.timing(shown, {
        toValue: 0,
        duration: duration.base,
        easing: Easing.out(Easing.cubic),
        useNativeDriver: true,
      }).start(() => setToast(undefined));
    }, SHOWN_MS);
  };
  useEffect(() => () => clearTimeout(timer.current), []);

  return (
    <ToastContext value={show}>
      {children}
      {toast && (
        <Animated.View
          accessibilityLiveRegion="polite"
          pointerEvents="none"
          style={[
            styles.toast,
            {
              bottom: insets.bottom + space.page,
              backgroundColor: colors.primary,
              opacity: shown,
              transform: [
                {
                  translateY: shown.interpolate({
                    inputRange: [0, 1],
                    outputRange: [8, 0],
                  }),
                },
              ],
            },
          ]}
        >
          <Text
            variant="label"
            style={{
              color:
                toast.kind === 'error'
                  ? colors.destructive
                  : colors.primaryForeground,
            }}
          >
            {toast.message}
          </Text>
        </Animated.View>
      )}
    </ToastContext>
  );
}

export const useToast = () => use(ToastContext);

const styles = StyleSheet.create({
  toast: {
    position: 'absolute',
    alignSelf: 'center',
    maxWidth: 420,
    marginHorizontal: space.page,
    paddingHorizontal: 18,
    paddingVertical: 12,
    borderRadius: radius.control,
  },
});
