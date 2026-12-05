import * as SecureStore from 'expo-secure-store';
import {createContext, use, useEffect, useState} from 'react';

import * as api from './api';

/** The Bloom this phone is paired with. */
export interface Server {
  url: string;
  /** The device's bearer token; it lives only in the phone's secure store. */
  token: string;
  deviceId: string;
}

interface Session {
  server?: Server;
  remember(server: Server): Promise<void>;
  /** Drops the server and its token from this phone. */
  forget(): Promise<void>;
}

const KEY = 'bloom.server';
const SessionContext = createContext<Session | undefined>(undefined);

/** Loads the paired server before showing anything that needs it. */
export function SessionProvider({children}: {children: React.ReactNode}) {
  const [state, setState] = useState<{server?: Server}>();

  function apply(server?: Server) {
    api.setServer(server);
    setState({server});
  }

  useEffect(() => {
    void SecureStore.getItemAsync(KEY)
      .then(stored => apply(stored ? JSON.parse(stored) : undefined))
      // An unreadable store is the same as no pairing: pair again.
      .catch(() => apply(undefined));
  }, []);

  if (!state) return null;
  const session: Session = {
    server: state.server,
    async remember(server) {
      await SecureStore.setItemAsync(KEY, JSON.stringify(server));
      apply(server);
    },
    async forget() {
      await SecureStore.deleteItemAsync(KEY);
      apply(undefined);
    },
  };
  return <SessionContext value={session}>{children}</SessionContext>;
}

export function useSession(): Session {
  const session = use(SessionContext);
  if (!session) throw new Error('useSession needs a SessionProvider.');
  return session;
}

/** The paired server, on screens only shown once there is one. */
export function useServer(): Server {
  const {server} = useSession();
  if (!server) throw new Error('This screen needs a paired server.');
  return server;
}
