/**
 * React for a module's UI: connect to the host once, then read the bridge
 * from hooks.
 *
 *     createRoot(root).render(
 *       <BloomProvider>
 *         <App />
 *       </BloomProvider>,
 *     );
 */

import {
  createContext,
  useContext,
  useEffect,
  useState,
  useSyncExternalStore,
} from 'react';

import {connect, type Bloom, type Mode, type Theme} from './bridge/bloom';
import {Toaster} from './components/sonner';
import {TooltipProvider} from './components/tooltip';
import {ModeProvider} from './mode';

const BloomContext = createContext<Bloom | null>(null);

/**
 * Connects to the host and renders its children once it has answered. The
 * bridge applies the theme to `<html>`; this adds the person's mode for
 * `<Advanced>`, the outlet for toasts shown inside the page, and what
 * tooltips need.
 */
export function BloomProvider({children}: {children: React.ReactNode}) {
  const [bloom, setBloom] = useState<Bloom>();
  useEffect(() => {
    void connect().then(setBloom);
  }, []);
  if (!bloom) return null;
  return (
    <BloomContext value={bloom}>
      <BridgeMode bloom={bloom}>
        <TooltipProvider delayDuration={300}>{children}</TooltipProvider>
      </BridgeMode>
      <PageToaster bloom={bloom} />
    </BloomContext>
  );
}

function BridgeMode({
  bloom,
  children,
}: {
  bloom: Bloom;
  children: React.ReactNode;
}) {
  const mode: Mode = useSyncExternalStore(bloom.onModeChange, () => bloom.mode);
  return <ModeProvider of={{mode}}>{children}</ModeProvider>;
}

function PageToaster({bloom}: {bloom: Bloom}) {
  return <Toaster theme={useThemeOf(bloom)} />;
}

/** The bridge: the user, `api`, `navigate`, `confirm` and the rest. */
export function useBloom(): Bloom {
  const bloom = useContext(BloomContext);
  if (!bloom) throw new Error('useBloom needs a BloomProvider.');
  return bloom;
}

function useThemeOf(bloom: Bloom): Theme {
  return useSyncExternalStore(bloom.onThemeChange, () => bloom.theme);
}

/** The host's theme, `light` or `dark`, kept current. */
export function useTheme(): Theme {
  return useThemeOf(useBloom());
}

/**
 * The module's route, such as `/notes/7`, kept current. Change it with
 * `useBloom().navigate()`.
 */
export function useRoute(): string {
  const bloom = useBloom();
  return useSyncExternalStore(bloom.onRouteChange, () => bloom.route);
}

/** What `useApi` needs of a generated client: the hey-api fetch client. */
interface ApiClient {
  setConfig(config: {fetch?: typeof fetch}): unknown;
}

const bound = new WeakSet<ApiClient>();

/**
 * Sends a generated client's requests through the bridge, which prefixes
 * `/api/modules/{id}` and attaches the module token:
 *
 *     import {client} from './api/client.gen';
 *     import {getGreeting} from './api';
 *
 *     useApi(client);
 *     const {message} = await getGreeting();
 *
 * @return The same client, bound.
 */
export function useApi<T extends ApiClient>(client: T): T {
  const bloom = useBloom();
  // During render, so the first request a child makes is already bound.
  if (!bound.has(client)) {
    bound.add(client);
    client.setConfig({
      fetch: async (input, init) => {
        const request = new Request(input, init);
        const url = new URL(request.url);
        const bodyless = request.method === 'GET' || request.method === 'HEAD';
        return bloom.fetch(url.pathname + url.search, {
          method: request.method,
          headers: request.headers,
          body: bodyless ? undefined : await request.blob(),
          signal: request.signal,
        });
      },
    });
  }
  return client;
}
