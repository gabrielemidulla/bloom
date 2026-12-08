import {Advanced, Art, Button, cn, LeavesMachine, useAdvanced} from '@bloom/ui';
import {
  ApprovalRequest,
  Composer,
  CopyButton,
  EditMessage,
  ErrorRow,
  Markdown,
  Message,
  ModelChip,
  NewDivider,
  ReasoningRow,
  Steps,
  StoppedRow,
  ThinkingMark,
  ThinkToggle,
  Thread,
  usePhoneWidth,
} from '@bloom/ui/chat';
import {
  BloomBridgeError,
  type PageStatus,
  type SlotModels,
} from '@bloom/ui/bridge';
import {EmptyState, Notice} from '@bloom/ui/page';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {MessageSquareOffIcon, PencilIcon, RefreshCwIcon} from 'lucide-react';
import {useEffect, useMemo, useRef, useState} from 'react';
import {flushSync} from 'react-dom';

import {
  continueReply,
  createConversation,
  getConversation,
  markRead,
  sendMessage,
  stopReply,
  type Entry,
} from './api';
import {client} from './api/client.gen';
import {explain, type Problem} from './problems';
import {readEntries} from './stream';
import {
  ACTIVE,
  firstNews,
  fold,
  type AssistantTurn,
  type RunState,
} from './thread';

function conversationOf(route: string): string | undefined {
  return /^\/c\/([\w-]+)/.exec(route)?.[1];
}

/** Home hands its first message to this page, waiting hidden here. */
const isHandoff = (route: string) =>
  route.startsWith('/new') &&
  new URLSearchParams(route.split('?')[1] ?? '').has('handoff');

/** The manifest's model slot this page answers with. */
const SLOT = 'assistant';

/** A new chat's title is its first line, this long at most. */
const TITLE_CHARS = 40;

/** How long to wait before reconnecting to the events, at first and at most. */
const RECONNECT_MS = 500;
const RECONNECT_MAX_MS = 10_000;

/** A message that could not reach the server is sent again this often. */
const SEND_TRIES = 4;

/** What the assistant is called in this chat: no other agents yet. */
const AGENT = 'Bloom';

const QUEUED: Record<string, string> = {
  yours: 'Waiting for your other chat to finish',
  busy: `Waiting its turn: ${AGENT} is answering someone else`,
};

const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const PAINT_WAIT_MS = 250;

// A browser may not paint a page it does not show (a tab behind another, a
// frame the host hides): the wait ends anyway, since a message is sent.
const nextPaint = () =>
  Promise.race([
    new Promise(resolve =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)),
    ),
    sleep(PAINT_WAIT_MS),
  ]);

/** Whether a request failed because the chat was deleted meanwhile. */
const wasDeleted = (error: unknown) =>
  (error as Problem | undefined)?.code === 'conversation_not_found';

/** Resolves once the page is on screen. */
const shown = () =>
  new Promise<void>(resolve => {
    if (document.visibilityState === 'visible') return resolve();
    const onChange = () => {
      if (document.visibilityState !== 'visible') return;
      document.removeEventListener('visibilitychange', onChange);
      resolve();
    };
    document.addEventListener('visibilitychange', onChange);
  });

/** Where the last item that `test` holds for is, or -1. */
function lastIndex<T>(items: T[], test: (item: T) => boolean): number {
  for (let index = items.length - 1; index >= 0; index--) {
    if (test(items[index])) return index;
  }
  return -1;
}

/**
 * Returns an id no one can guess. Not `crypto.randomUUID`: a browser only
 * has it on https or localhost, and Bloom is often opened at a plain http
 * address on the local network.
 */
function newId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

/** A message on its way to the server, shown until its event arrives. */
interface Sending {
  id: string;
  text: string;
  conversation: string | undefined;
}

/** What the host's top bar says about a run. */
function statusOf(run: RunState | null, stopping: boolean): PageStatus | null {
  if (!run || !ACTIVE.has(run.state)) return null;
  if (stopping) return {state: 'stopping'};
  if (run.state === 'waiting') return {state: 'needs_you'};
  if (run.state === 'queued') return {state: 'queued'};
  return {state: 'working', since: run.since};
}

/** Why a run stopped, as its last turn says it. */
function stoppedRow(run: RunState): {message: string; needsYou: boolean} {
  if (run.reason === 'authority') {
    return {message: `${AGENT} needs you to continue`, needsYou: true};
  }
  if (run.reason === 'interrupted') {
    return {
      message: `${AGENT} was interrupted before it finished`,
      needsYou: true,
    };
  }
  return {message: 'Stopped', needsYou: false};
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const route = useRoute();
  const current = conversationOf(route);
  const handoff = isHandoff(route);
  const phone = usePhoneWidth(document.documentElement);
  const advanced = useAdvanced();
  // The conversation's saved events, and the pieces of text being written.
  const [saved, setSaved] = useState<Entry[]>([]);
  const [pieces, setPieces] = useState<Entry[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [newFrom, setNewFrom] = useState<number | null>(null);
  const [sending, setSending] = useState<Sending[]>([]);
  const [stopping, setStopping] = useState(false);
  const [gone, setGone] = useState(false);
  const [named, setNamed] = useState('');
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState(false);
  const [thinking, setThinking] = useState<boolean | null>(null);
  // While Home's composer travels to the dock, this one waits unseen there:
  // one composer is on screen at a time.
  const [handedOver, setHandedOver] = useState(false);
  // The chat made for a handed-over message, until the host shows it; kept
  // when the message is refused, so trying again makes no second chat.
  const [made, setMade] = useState<string>();
  const [reviewing, setReviewing] = useState<string | null>(null);
  const [models, setModels] = useState<SlotModels>();
  const composer = useRef<HTMLTextAreaElement>(null);
  const reviewed = useRef(new Set<string>());
  // The last saved event here, and the last the server knows was read.
  const last = useRef(0);
  const read = useRef(0);

  const {turns, queued, run, title} = useMemo(
    () => fold(saved, pieces),
    [saved, pieces],
  );
  const active = run !== null && ACTIVE.has(run.state);

  // Read again as the page changes: Home's chip may have changed the model.
  useEffect(() => {
    bloom.slotModels?.(SLOT).then(setModels, () => setModels(undefined));
  }, [bloom, route]);

  // Neither a chat nor a handoff: the new-chat page is Bloom's Home.
  useEffect(() => {
    if (!current && !handoff) bloom.navigate('/', {host: true});
  }, [bloom, current, handoff]);

  // The conversation's events: first those saved, then each as it happens.
  // A dropped stream resumes after the last saved event; a hidden page lets
  // go of it until it is shown again.
  useEffect(() => {
    last.current = 0;
    read.current = 0;
    setSaved([]);
    setPieces([]);
    setLoaded(false);
    setNewFrom(null);
    setStopping(false);
    setGone(false);
    setNamed('');
    setEditing(false);
    setDraft('');
    setHandedOver(false);
    setMade(undefined);
    if (!current) return;
    let left = false;
    let reading: AbortController | undefined;
    let until = Infinity;

    const receive = (entry: Entry) => {
      if (entry.partial) {
        if (entry.seq > last.current) setPieces(all => [...all, entry]);
        return;
      }
      if (entry.seq <= last.current) return;
      last.current = entry.seq;
      setSaved(all => [...all, entry]);
      setPieces(all => all.filter(piece => piece.seq > entry.seq));
      if (entry.seq >= until) setLoaded(true);
    };

    async function follow(id: string) {
      try {
        const conversation = await getConversation({conversation_id: id});
        if (left) return;
        setNamed(conversation.title);
        read.current = conversation.read_seq ?? 0;
        until = conversation.last_seq ?? 0;
        if (until === 0) setLoaded(true);
      } catch (error) {
        if (left) return;
        if ((error as Problem | undefined)?.status === 404) setGone(true);
        else bloom.toast('Could not load this chat. Try again.', 'error');
        return;
      }
      let wait = RECONNECT_MS;
      while (!left) {
        await shown();
        if (left) return;
        reading = new AbortController();
        try {
          const response = await bloom.fetch(
            `/conversations/${id}/events?after=${last.current}`,
            {signal: reading.signal, headers: {Accept: 'text/event-stream'}},
          );
          if (response.status === 404) {
            setGone(true);
            return;
          }
          if (response.ok) {
            for await (const entry of readEntries(response)) {
              wait = RECONNECT_MS;
              receive(entry);
            }
          }
        } catch {
          // Dropped, or let go of: it reconnects below.
        }
        if (left) return;
        setPieces([]);
        if (document.visibilityState === 'visible') {
          await sleep(wait);
          wait = Math.min(wait * 2, RECONNECT_MAX_MS);
        }
      }
    }

    const onVisibility = () => {
      if (document.visibilityState === 'hidden') reading?.abort();
    };
    document.addEventListener('visibilitychange', onVisibility);
    void follow(current);
    return () => {
      left = true;
      reading?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [bloom, current]);

  // Where the person left a chat that went on: placed once, on opening.
  useEffect(() => {
    if (!loaded || read.current === 0) return;
    const seq = firstNews(saved, read.current);
    if (seq === null) return;
    setNewFrom(seq);
    requestAnimationFrame(() =>
      document
        .querySelector('[role="separator"]')
        ?.scrollIntoView({block: 'center'}),
    );
    // Only the events loaded on opening count.
  }, [loaded]);

  // What is on screen has been seen.
  const lastSaved = saved.at(-1)?.seq ?? 0;
  useEffect(() => {
    if (!current || !loaded) return;
    const see = () => {
      if (document.visibilityState !== 'visible') return;
      if (last.current <= read.current) return;
      read.current = last.current;
      markRead({conversation_id: current, read: {seq: last.current}}).catch(
        () => undefined,
      );
    };
    see();
    document.addEventListener('visibilitychange', see);
    return () => document.removeEventListener('visibilitychange', see);
  }, [current, loaded, lastSaved]);

  const shownTitle = title ?? named;
  useEffect(() => bloom.setTitle(shownTitle), [bloom, shownTitle]);

  // Tells the host's top bar what the run does; once loaded, a run that
  // ends while on screen says how.
  const wasActive = useRef(false);
  const ending = useRef<PageStatus | null>(null);
  useEffect(() => {
    if (!loaded) return bloom.setStatus(null);
    if (!active) setStopping(false);
    // Kept until the next run, so later renders do not take it back.
    if (active) ending.current = null;
    else if (wasActive.current && run) {
      if (run.state === 'done') ending.current = {state: 'done'};
      else if (run.state === 'stopped' && run.reason === 'person') {
        ending.current = {state: 'stopped'};
      } else if (run.state === 'stopped') {
        ending.current = {state: 'needs_you'};
      }
    }
    wasActive.current = active;
    bloom.setStatus(statusOf(run, stopping) ?? ending.current);
  }, [bloom, loaded, run, active, stopping]);
  useEffect(() => () => bloom.setStatus(null), [bloom]);

  useEffect(
    () =>
      bloom.onFocusComposer(() => {
        // Shown in the frame the host takes its own away.
        flushSync(() => setHandedOver(false));
        composer.current?.focus();
      }),
    [bloom],
  );

  const sendRef = useRef<typeof send>(undefined);
  useEffect(
    () =>
      bloom.onCompose(compose => {
        setHandedOver(true);
        if (compose.thinking) setThinking(true);
        void sendRef.current?.(compose.text, {
          thinking: compose.thinking,
          handedOver: true,
        });
      }),
    [bloom],
  );

  const lastAssistant = lastIndex(turns, turn => turn.kind === 'assistant');
  const lastUser = lastIndex(turns, turn => turn.kind === 'user');
  const lastTurn = turns[lastAssistant] as AssistantTurn | undefined;
  const lastQuestion =
    lastUser >= 0 && turns[lastUser].kind === 'user'
      ? turns[lastUser].text
      : undefined;

  // The host's dialog opens once by itself while the chat is on screen.
  const waiting = active
    ? lastTurn?.tools.find(call => call.status === 'awaiting_approval')
    : undefined;
  useEffect(() => {
    if (!waiting || reviewed.current.has(waiting.id)) return;
    if (document.visibilityState !== 'visible') return;
    reviewed.current.add(waiting.id);
    void review(waiting.id);
  }, [waiting?.id]);

  async function send(
    text: string,
    options: {
      replaceLast?: boolean;
      thinking?: boolean;
      handedOver?: boolean;
    } = {},
  ) {
    const id = newId();
    let conversation = current ?? made;
    setEditing(false);
    setSending(all => [...all, {id, text, conversation}]);
    const forget = () => setSending(all => all.filter(one => one.id !== id));
    try {
      if (!conversation) {
        // As the server names it until the model does.
        const line = text.split('\n')[0];
        setNamed(
          line.length <= TITLE_CHARS
            ? line
            : `${line.slice(0, TITLE_CHARS - 1).trimEnd()}…`,
        );
        const created = (await createConversation()).id;
        conversation = created;
        setMade(created);
        setSending(all =>
          all.map(one =>
            one.id === id ? {...one, conversation: created} : one,
          ),
        );
      }
      for (let tries = 1; ; tries++) {
        try {
          await sendMessage({
            conversation_id: conversation,
            'Idempotency-Key': id,
            messageIn: {
              content: text,
              thinking: options.thinking ?? thinking ?? undefined,
              replace_last: options.replaceLast ?? false,
            },
          });
          break;
        } catch (error) {
          // Not sent, or not heard back: sent again, it is saved once.
          if (!(error instanceof TypeError) || tries === SEND_TRIES)
            throw error;
          await sleep(RECONNECT_MS * 2 ** tries);
        }
      }
      if (!current) {
        // The host takes its composer away once the question is on screen.
        await nextPaint();
        if (options.handedOver) bloom.composed(`/c/${conversation}`);
        else bloom.navigate(`/c/${conversation}`, {replace: true});
      }
    } catch (error) {
      forget();
      setHandedOver(false);
      if (wasDeleted(error)) {
        // Deleted elsewhere (another tab, All chats): this page leaves it.
        if (current) {
          setGone(true);
          return bloom.toast(
            'This chat was deleted, so your message wasn’t sent.',
            'error',
          );
        }
        setMade(undefined);
      }
      const problem = error as Problem | undefined;
      const waiting =
        problem?.code === 'too_many_waiting' &&
        typeof problem.detail === 'string'
          ? problem.detail
          : undefined;
      // The host still has the message, and says that it wasn't sent: only
      // the reason, if there is one, is news to it.
      if (options.handedOver) {
        return bloom.composeFailed(
          waiting ??
            (error instanceof TypeError ? 'The connection was lost.' : ''),
        );
      }
      const message =
        waiting ??
        (error instanceof TypeError
          ? 'Could not send your message: the connection was lost. Try again.'
          : 'Could not send your message. Try again.');
      if (!options.replaceLast) setDraft(value => value || text);
      bloom.toast(message, 'error');
    }
  }

  sendRef.current = send;

  async function stop() {
    if (!current) return;
    setStopping(true);
    try {
      await stopReply({conversation_id: current});
    } catch (error) {
      setStopping(false);
      if (wasDeleted(error)) return setGone(true);
      bloom.toast('Could not stop the reply. Try again.', 'error');
    }
  }

  async function carryOn() {
    if (!current) return;
    try {
      await continueReply({conversation_id: current});
    } catch (error) {
      if (wasDeleted(error)) {
        setGone(true);
        return bloom.toast('This chat was deleted.', 'error');
      }
      const problem = error as Problem | undefined;
      bloom.toast(
        typeof problem?.detail === 'string'
          ? problem.detail
          : 'Could not continue. Try again.',
        'error',
      );
    }
  }

  async function review(id: string) {
    setReviewing(id);
    try {
      await bloom.approveToolCall?.(id);
    } catch (error) {
      // Closed without a decision: it still waits, and "Review" reopens it.
      if (error instanceof BloomBridgeError && error.code === 'cancelled') {
        return;
      }
      bloom.toast('Could not show the step to approve. Try again.', 'error');
    } finally {
      setReviewing(null);
    }
  }

  function submit(text: string) {
    setDraft('');
    void send(text);
  }

  const copyRefused = () =>
    bloom.toast('Copying is not allowed here.', 'error');

  if (gone) {
    return (
      <div className="flex h-dvh items-center justify-center bg-background">
        <EmptyState
          icon={<MessageSquareOffIcon />}
          title="This chat is gone"
          action={
            <Button onClick={() => bloom.navigate('/', {host: true})}>
              New chat
            </Button>
          }
        />
      </div>
    );
  }

  // Sent messages show at once; their events take their place.
  const arrived = new Set([
    ...turns.map(turn => turn.key),
    ...queued.map(message => message.id),
  ]);
  // A handed-over chat is the same thread before and after the host shows
  // it: it is not drawn again.
  const shownChat = current ?? made;
  const outgoing = sending.filter(
    one => one.conversation === shownChat && !arrived.has(one.id),
  );
  // The turn the person left the chat at, when it went on without them.
  const newAt =
    newFrom === null ? -1 : lastIndex(turns, turn => turn.seq <= newFrom);
  const working = active && run.state !== 'queued';
  const openTurn =
    lastTurn && !lastTurn.ended && lastAssistant === turns.length - 1;
  const waitingFor =
    run?.state === 'queued' ? QUEUED[run.reason ?? 'busy'] : undefined;

  return (
    <div className="flex h-dvh flex-col bg-background">
      <Thread
        key={shownChat ?? 'new'}
        phone={phone}
        busy={active}
        horizon={<Art scene="home" className="size-full" />}
        composer={
          <Composer
            value={draft}
            onValueChange={setDraft}
            onSend={submit}
            textareaRef={composer}
            className={cn(handedOver && 'opacity-0')}
            placeholder={
              active ? `Tell ${AGENT} what to change` : `Reply to ${AGENT}`
            }
            working={active}
            onStop={() => void stop()}
            onEditLast={
              lastQuestion !== undefined && !active
                ? () => setEditing(true)
                : undefined
            }
            // Consent is never Advanced-only: both modes say it.
            note={
              models?.current?.remote && (
                <LeavesMachine
                  provider={models.current.remote.provider}
                  host={models.current.remote.host}
                />
              )
            }
            tools={
              <>
                {models && (
                  <Advanced>
                    <ModelChip
                      models={models}
                      onChange={variant =>
                        void bloom
                          .setSlotModel?.(SLOT, variant)
                          .then(setModels, (error: unknown) => {
                            // Kept the model it had: nothing to say.
                            if (
                              error instanceof BloomBridgeError &&
                              error.code === 'cancelled'
                            ) {
                              return;
                            }
                            bloom.toast(
                              'Could not change the model. Try again.',
                              'error',
                            );
                          })
                      }
                      onManage={() => bloom.navigate('/models', {host: true})}
                    />
                  </Advanced>
                )}
                {thinking !== null && (
                  <ThinkToggle on={thinking} onChange={setThinking} />
                )}
              </>
            }
          />
        }
      >
        {turns.map((turn, index) => {
          const divider = index === newAt && <NewDivider key="new" />;
          if (turn.kind === 'user') {
            if (editing && index === lastUser) {
              return [
                divider,
                <EditMessage
                  key={turn.key}
                  initial={turn.text}
                  onCancel={() => setEditing(false)}
                  onSend={text => void send(text, {replaceLast: true})}
                />,
              ];
            }
            return [
              divider,
              <Message
                key={turn.key}
                role="user"
                last={index === lastUser}
                actions={
                  <>
                    <CopyButton text={turn.text} onError={copyRefused} />
                    {index === lastUser && !active && (
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label="Edit"
                        title="Edit"
                        className="text-muted-foreground hover:text-foreground"
                        onClick={() => setEditing(true)}
                      >
                        <PencilIcon />
                      </Button>
                    )}
                  </>
                }
              >
                {turn.text}
              </Message>,
            ];
          }
          const isLast = index === lastAssistant;
          const live = isLast && active && !turn.ended;
          const waits = turn.tools.some(
            call => call.status === 'awaiting_approval',
          );
          const running = turn.tools.some(call => call.status === 'running');
          const explained = turn.error && explain(turn.error);
          const ended = turn.ended;
          return [
            divider,
            <Message
              key={turn.key}
              role="assistant"
              last={isLast}
              actions={
                !live &&
                (turn.content || (isLast && turn.done)) && (
                  <>
                    {turn.content && (
                      <CopyButton text={turn.content} onError={copyRefused} />
                    )}
                    {isLast && lastQuestion && !active && turn.done && (
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label="Try again"
                        title="Try again"
                        className="text-muted-foreground hover:text-foreground"
                        onClick={() =>
                          void send(lastQuestion, {replaceLast: true})
                        }
                      >
                        <RefreshCwIcon />
                      </Button>
                    )}
                  </>
                )
              }
            >
              {turn.reasoning && (
                <ReasoningRow
                  text={turn.reasoning}
                  seconds={turn.thoughtSeconds}
                  live={live && turn.thoughtSeconds === null}
                />
              )}
              <Steps
                calls={turn.tools}
                limit={phone ? 1 : 3}
                onOpen={href => bloom.navigate(href, {host: true})}
                onAskAgain={
                  lastQuestion && !active
                    ? () => void send(lastQuestion, {replaceLast: true})
                    : undefined
                }
              />
              {turn.tools
                .filter(call => call.status === 'awaiting_approval')
                .map(call => (
                  <ApprovalRequest
                    key={call.id}
                    call={call}
                    reviewing={reviewing === call.id}
                    onReview={
                      bloom.approveToolCall && (() => void review(call.id))
                    }
                  />
                ))}
              {turn.content && <Markdown text={turn.content} />}
              {live && !running && (
                <ThinkingMark
                  since={Date.parse(run.since)}
                  label={!turn.content && !turn.reasoning && !turn.tools.length}
                  paused={waits}
                  status={
                    turn.content || turn.reasoning || turn.tools.length
                      ? undefined
                      : (turn.loading ?? undefined)
                  }
                />
              )}
              {turn.noTools && isLast && (
                <Advanced
                  fallback={
                    <Notice title="Bloom can only chat right now, not act.">
                      {bloom.user.role === 'admin' && (
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={() =>
                            bloom.navigate('/models', {host: true})
                          }
                        >
                          Open Models
                        </Button>
                      )}
                    </Notice>
                  }
                >
                  <Notice title="This model can't use tools, so Bloom is only chatting.">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() =>
                        bloom.navigate('/models?tab=assignments', {host: true})
                      }
                    >
                      Choose another
                    </Button>
                  </Notice>
                </Advanced>
              )}
              {explained && (
                <ErrorRow
                  message={explained.message}
                  detail={advanced ? turn.error?.code : undefined}
                  action={
                    !isLast || active
                      ? undefined
                      : explained.action === 'models'
                        ? 'Open Models'
                        : 'Try again'
                  }
                  onAction={
                    explained.action === 'models'
                      ? () => bloom.navigate('/models', {host: true})
                      : () => void carryOn()
                  }
                />
              )}
              {ended?.state === 'stopped' && (
                <StoppedRow
                  {...stoppedRow(ended)}
                  onContinue={
                    isLast && !active ? () => void carryOn() : undefined
                  }
                />
              )}
            </Message>,
          ];
        })}
        {active && !openTurn && (
          <Message key="working" role="assistant">
            <ThinkingMark
              since={Date.parse(run.since)}
              paused={!working}
              status={waitingFor}
            />
          </Message>
        )}
        {queued.map(message => (
          <Message
            key={message.id}
            role="user"
            note={
              active
                ? `${AGENT} will read this after the current step`
                : `${AGENT} will read this when it goes on`
            }
          >
            {message.text}
          </Message>
        ))}
        {outgoing.map(one => (
          <Message key={one.id} role="user">
            {one.text}
          </Message>
        ))}
      </Thread>
    </div>
  );
}
