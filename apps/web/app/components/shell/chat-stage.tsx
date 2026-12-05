import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import {useLocation} from 'react-router';

import {cn} from '@bloom/ui';
import {usePhoneWidth} from '@bloom/ui/chat';
import type {Compose} from '@bloom/ui/protocol';
import {
  ModuleFrame,
  type FrameHandle,
  type FrameStatus,
} from '~/bridge/module-frame';
import {CHAT} from '~/components/chats';
import {isUsable} from '~/components/module-bits';
import {openableModules} from '~/components/shell/sidebar';
import {useCurrentUser, useModules} from '~/data/queries';

/** Where the chat's page waits on Home for the first message. */
const HANDOFF_ROUTE = '/new?handoff=1';

/**
 * The chat's page, kept across Home and the chat it starts: Home hands it
 * the first message and it takes over in place, with no reload.
 */
export interface ChatStage {
  /** The page is there and has said `ready`. */
  ready: boolean;
  /** The content area is as narrow as a phone. */
  phone: boolean;
  /** The content area, which the composer docks in. */
  area: HTMLElement | null;
  /** What the page calls the chat it shows. */
  title: string;
  /** Shows the page over Home, fading in. */
  reveal(): void;
  /** Hands the page a first message; resolves with its route once shown. */
  compose(compose: Compose): Promise<string>;
  /** Hands the page the focus, once the host's composer is gone. */
  focusComposer(): void;
}

const ChatStageContext = createContext<ChatStage | null>(null);

/** The chat's page, on Home and in a chat; null where it is not mounted. */
export const useChatStage = () => useContext(ChatStageContext);

/**
 * Mounts the chat's page over the content area on Home (hidden, waiting)
 * and in a chat (shown). `children` is the content area's own content.
 */
export function ChatStageProvider({
  area,
  children,
}: {
  area: HTMLElement | null;
  children: React.ReactNode;
}) {
  const me = useCurrentUser();
  const modules = useModules().data;
  const {pathname} = useLocation();
  const chat = openableModules(me, modules, true)?.find(
    module => module.id === CHAT,
  );
  const inChat = pathname.startsWith(`/m/${CHAT}/`);
  const mounted =
    chat !== undefined && isUsable(chat) && (pathname === '/' || inChat);
  const [status, setStatus] = useState<FrameStatus>('loading');
  const [revealed, setRevealed] = useState(false);
  const [title, setTitle] = useState('');
  const frame = useRef<FrameHandle>(null);
  const composing = useRef<(path: string) => void>(undefined);
  const phone = usePhoneWidth(area);
  // Anywhere but a chat, the page waits hidden for the next first message.
  useEffect(() => {
    if (!pathname.startsWith(`/m/${CHAT}/`)) setRevealed(false);
  }, [pathname]);

  const onComposed = useCallback((path: string) => {
    composing.current?.(path);
    composing.current = undefined;
  }, []);

  const stage: ChatStage | null = mounted
    ? {
        ready: status === 'ready',
        phone,
        area,
        title,
        reveal: () => setRevealed(true),
        compose: compose =>
          new Promise(resolve => {
            composing.current = resolve;
            frame.current?.post({type: 'compose', ...compose});
          }),
        focusComposer: () => {
          frame.current?.focus();
          frame.current?.post({type: 'focusComposer'});
        },
      }
    : null;

  return (
    <ChatStageContext value={stage}>
      {children}
      {mounted && (
        <div
          aria-hidden={!inChat && !revealed}
          className={cn(
            'absolute inset-0 z-10 flex flex-col bg-background transition-[opacity,visibility] duration-(--duration-fast) ease-out',
            !inChat && !revealed && 'invisible opacity-0',
          )}
        >
          <ModuleFrame
            moduleId={CHAT}
            moduleName={chat.name}
            route={inChat ? undefined : HANDOFF_ROUTE}
            onTitle={setTitle}
            onStatus={setStatus}
            onComposed={onComposed}
            handle={frame}
          />
        </div>
      )}
    </ChatStageContext>
  );
}
