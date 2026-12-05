import {Advanced, Art, Button, cn, useAdvanced} from '@bloom/ui';
import {
  ApprovalRequest,
  Composer,
  CopyButton,
  EditMessage,
  ErrorRow,
  Markdown,
  Message,
  ReasoningRow,
  Steps,
  StoppedRow,
  ModelChip,
  ThinkingMark,
  ThinkToggle,
  Thread,
  usePhoneWidth,
  type ToolCallView,
} from '@bloom/ui/chat';
import {BloomBridgeError, type SlotModels} from '@bloom/ui/bridge';
import {EmptyState, Notice} from '@bloom/ui/page';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {MessageSquareOffIcon, PencilIcon, RefreshCwIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {flushSync} from 'react-dom';

import {
  createConversation,
  getConversation,
  listMessages,
  stopReply,
  type Message as Saved,
} from './api';
import {client} from './api/client.gen';
import {CONNECTION_LOST, explain, type Problem} from './problems';
import {readEvents, type StreamEvent} from './stream';

/** A turn of the thread: saved, or the reply being written. */
interface Turn {
  key: string;
  role: 'user' | 'assistant';
  content: string;
  stopped: boolean;
  tools: ToolCallView[];
  reasoning: string;
  thoughtSeconds: number | null;
  /** When the reply started, while it is written. */
  since?: number;
}

/** Why the last question got no answer, and how to ask it again. */
interface Failure {
  problem: Problem;
  question: string;
  /** The exchange was saved (with what was written), so asking again replaces it. */
  saved: boolean;
}

const turnOf = (message: Saved): Turn => ({
  key: String(message.id),
  role: message.role,
  content: message.content,
  stopped: message.stopped,
  tools: message.tools ?? [],
  reasoning: message.reasoning ?? '',
  thoughtSeconds: message.thought_seconds ?? null,
});

const asked = (content: string): Turn => ({
  key: `asked-${Date.now()}`,
  role: 'user',
  content,
  stopped: false,
  tools: [],
  reasoning: '',
  thoughtSeconds: null,
});

/** Applies an event of the reply stream to the reply being written. */
function apply(reply: Turn, event: StreamEvent): Turn {
  const update = (id: string, change: Partial<ToolCallView>) => ({
    ...reply,
    tools: reply.tools.map(call =>
      call.id === id ? {...call, ...change} : call,
    ),
  });
  switch (event.type) {
    case 'reasoning':
      return {...reply, reasoning: reply.reasoning + event.text};
    case 'delta': {
      // The thinking is over once the answer starts.
      const thought =
        reply.reasoning && reply.thoughtSeconds === null
          ? Math.max(1, Math.round((Date.now() - reply.since!) / 1000))
          : reply.thoughtSeconds;
      return {
        ...reply,
        content: reply.content + event.text,
        thoughtSeconds: thought,
      };
    }
    case 'tool_call':
      return {
        ...reply,
        tools: [
          ...reply.tools,
          {
            id: event.id,
            name: event.name,
            title: event.title,
            risk: event.risk,
            args: event.args,
            status: 'running',
          },
        ],
      };
    case 'approval_required':
      return update(event.id, {
        status: 'awaiting_approval',
        expiresAt: event.expires_at,
      });
    case 'tool_result':
      return update(event.id, {
        status: event.status,
        summary: event.summary,
        preview: event.preview,
      });
    default:
      return reply;
  }
}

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

/** Where the last turn of `role` is, or -1. */
function lastOf(turns: Turn[], role: Turn['role']): number {
  for (let index = turns.length - 1; index >= 0; index--) {
    if (turns[index].role === role) return index;
  }
  return -1;
}

const nextPaint = () =>
  new Promise(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(resolve)),
  );

export function App() {
  const bloom = useBloom();
  useApi(client);
  const route = useRoute();
  const current = conversationOf(route);
  const handoff = isHandoff(route);
  const phone = usePhoneWidth(document.documentElement);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [replying, setReplying] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [noTools, setNoTools] = useState(false);
  const [gone, setGone] = useState(false);
  const [title, setTitle] = useState('');
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState(false);
  const [thinking, setThinking] = useState<boolean | null>(null);
  // While Home's composer travels to the dock, this one waits unseen there:
  // one composer is on screen at a time.
  const [handedOver, setHandedOver] = useState(false);
  const [reviewing, setReviewing] = useState<string | null>(null);
  const [models, setModels] = useState<SlotModels>();
  const composer = useRef<HTMLTextAreaElement>(null);
  // The conversation a reply streams into, whose turns are already here.
  const streaming = useRef<string | null>(null);
  // Bumped when the page shows another conversation: a reply still
  // streaming for the last one must not write into this one.
  const view = useRef(0);
  // A message typed while the reply was written, sent once it stops.
  const queued = useRef<string | null>(null);
  const reviewed = useRef(new Set<string>());

  // Read again as the page changes: Home's chip may have changed the model.
  useEffect(() => {
    bloom.slotModels?.(SLOT).then(setModels, () => setModels(undefined));
  }, [bloom, route]);

  // Neither a chat nor a handoff: the new-chat page is Bloom's Home.
  useEffect(() => {
    if (!current && !handoff) bloom.navigate('/', {host: true});
  }, [bloom, current, handoff]);

  useEffect(() => {
    if (current && current === streaming.current) return;
    view.current += 1;
    streaming.current = null;
    queued.current = null;
    setTurns([]);
    setFailure(null);
    setReplying(false);
    setNoTools(false);
    setGone(false);
    setTitle('');
    setEditing(false);
    setDraft('');
    setHandedOver(false);
    if (!current) return;
    const mine = view.current;
    Promise.all([
      getConversation({conversation_id: current}),
      listMessages({conversation_id: current}),
    ]).then(
      ([conversation, messages]) => {
        if (view.current !== mine) return;
        setTitle(conversation.title);
        setTurns(messages.map(turnOf));
      },
      (problem: Problem) => {
        if (view.current !== mine) return;
        if (problem?.status === 404) setGone(true);
        else bloom.toast('Could not load this chat. Try again.', 'error');
      },
    );
  }, [bloom, current]);

  useEffect(() => bloom.setTitle(title), [bloom, title]);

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

  // The host's dialog opens once by itself while the chat is on screen.
  const waiting = turns
    .at(-1)
    ?.tools.find(call => call.status === 'awaiting_approval');
  useEffect(() => {
    if (!waiting || reviewed.current.has(waiting.id)) return;
    if (document.visibilityState !== 'visible') return;
    reviewed.current.add(waiting.id);
    void review(waiting.id);
  }, [waiting?.id]);

  async function send(
    question: string,
    options: {
      replaceLast?: boolean;
      thinking?: boolean;
      handedOver?: boolean;
    } = {},
  ) {
    const mine = view.current;
    const here = () => view.current === mine;
    const reply: Turn = {
      ...asked(''),
      key: 'reply',
      role: 'assistant',
      since: Date.now(),
    };
    setTurns(all => {
      let kept = all;
      if (options.replaceLast) {
        const last = lastOf(all, 'user');
        kept = last < 0 ? all : all.slice(0, last);
      }
      return [...kept, asked(question), reply];
    });
    setFailure(null);
    setEditing(false);
    setReplying(true);
    const setReply = (change: (reply: Turn) => Turn) =>
      here() &&
      setTurns(all =>
        all.at(-1)?.key === 'reply'
          ? [...all.slice(0, -1), change(all.at(-1)!)]
          : all,
      );
    let saved = false;
    let ended = false;
    let id = current;
    try {
      if (!id) {
        // As the server names it until the model does.
        const line = question.split('\n')[0];
        setTitle(
          line.length <= TITLE_CHARS
            ? line
            : `${line.slice(0, TITLE_CHARS - 1).trimEnd()}…`,
        );
        id = (await createConversation()).id;
        streaming.current = id;
        // The host takes its composer away once the question is on screen.
        await nextPaint();
        if (options.handedOver) bloom.composed(`/c/${id}`);
        else bloom.navigate(`/c/${id}`, {replace: true});
      }
      streaming.current = id;
      const response = await bloom.fetch(`/conversations/${id}/messages`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          content: question,
          thinking: options.thinking ?? thinking ?? undefined,
          replace_last: options.replaceLast ?? false,
        }),
      });
      if (!response.ok) {
        throw (await response.json().catch(() => ({}))) as Problem;
      }
      for await (const event of readEvents(response)) {
        if (!here()) continue;
        if (event.type === 'done') {
          saved = ended = true;
          const message = event.message;
          setReply(reply => (message ? turnOf(message) : reply));
          if (message?.reasoning) setThinking(value => value ?? true);
        } else if (event.type === 'title') {
          setTitle(event.title);
        } else if (event.type === 'error') {
          if (event.code === 'tools_unavailable') {
            setNoTools(true);
          } else {
            ended = true;
            setFailure({problem: event, question, saved});
          }
        } else {
          setReply(reply => apply(reply, event));
        }
      }
      if (!ended && here()) {
        setFailure({problem: {code: CONNECTION_LOST}, question, saved});
      }
    } catch (error) {
      if (here()) {
        const problem =
          error instanceof TypeError ? {code: CONNECTION_LOST} : error;
        setFailure({problem: problem as Problem, question, saved});
      }
    } finally {
      if (here()) {
        setReplying(false);
        streaming.current = null;
        // Nothing was saved: the reply goes, the question stays to ask again.
        if (!saved) setTurns(all => all.filter(turn => turn.key !== 'reply'));
        const next = queued.current;
        queued.current = null;
        if (next) void send(next);
      }
    }
  }

  sendRef.current = send;

  async function stop() {
    if (!current) return;
    try {
      await stopReply({conversation_id: current});
    } catch {
      bloom.toast('Could not stop the reply. Try again.', 'error');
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

  function retry() {
    if (!failure) return;
    if (!failure.saved) {
      // The question was never saved: it is asked anew, not twice.
      setTurns(all => all.slice(0, -1));
    }
    void send(failure.question, {replaceLast: failure.saved});
  }

  function submit(text: string) {
    setDraft('');
    if (replying) {
      queued.current = text;
      void stop();
    } else {
      void send(text);
    }
  }

  const copyRefused = () =>
    bloom.toast('Copying is not allowed here.', 'error');
  const lastUser = lastOf(turns, 'user');
  const lastAssistant = lastOf(turns, 'assistant');
  const lastQuestion = turns[lastUser]?.content;
  const explained = failure && explain(failure.problem);
  const advanced = useAdvanced();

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

  return (
    <div className="flex h-dvh flex-col bg-background">
      <Thread
        key={current ?? 'new'}
        phone={phone}
        horizon={<Art scene="home" className="size-full" />}
        composer={
          <Composer
            value={draft}
            onValueChange={setDraft}
            onSend={submit}
            textareaRef={composer}
            className={cn(handedOver && 'opacity-0')}
            placeholder={
              replying ? 'Tell Bloom what to change' : 'Reply to Bloom'
            }
            working={replying}
            onStop={() => void stop()}
            onEditLast={
              lastQuestion !== undefined && !replying
                ? () => setEditing(true)
                : undefined
            }
            tools={
              <>
                {models && (
                  <Advanced>
                    <ModelChip
                      models={models}
                      caption="Bloom’s model, for everyone"
                      onChange={variant =>
                        void bloom.setSlotModel?.(SLOT, variant).then(setModels)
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
          if (turn.role === 'user') {
            if (editing && index === lastUser) {
              return (
                <EditMessage
                  key={turn.key}
                  initial={turn.content}
                  onCancel={() => setEditing(false)}
                  onSend={text => void send(text, {replaceLast: true})}
                />
              );
            }
            return (
              <Message
                key={turn.key}
                role="user"
                last={index === lastUser}
                actions={
                  <>
                    <CopyButton text={turn.content} onError={copyRefused} />
                    {index === lastUser && !replying && (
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
                {turn.content}
              </Message>
            );
          }
          const live = turn.key === 'reply';
          const waits = turn.tools.some(
            call => call.status === 'awaiting_approval',
          );
          const running = turn.tools.some(call => call.status === 'running');
          return (
            <Message
              key={turn.key}
              role="assistant"
              last={index === lastAssistant}
              actions={
                !live &&
                (turn.content || (index === lastAssistant && !failure)) && (
                  <>
                    {turn.content && (
                      <CopyButton text={turn.content} onError={copyRefused} />
                    )}
                    {index === lastAssistant &&
                      lastQuestion &&
                      !replying &&
                      !failure && (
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
                  lastQuestion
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
                  since={turn.since}
                  label={!turn.content && !turn.reasoning && !turn.tools.length}
                  paused={waits}
                />
              )}
              {/* A failed turn says why under it, in the error row. */}
              {turn.stopped &&
                index === lastAssistant &&
                !replying &&
                !failure && (
                  <StoppedRow onContinue={() => void send('Continue')} />
                )}
            </Message>
          );
        })}
        {noTools && (
          <li>
            <Advanced
              fallback={
                <Notice title="Bloom can only chat right now, not act.">
                  {bloom.user.role === 'admin' && (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => bloom.navigate('/models', {host: true})}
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
          </li>
        )}
        {explained && (
          <li>
            <ErrorRow
              message={explained.message}
              detail={advanced ? failure.problem.code : undefined}
              action={
                explained.action === 'models' ? 'Open Models' : 'Try again'
              }
              onAction={
                explained.action === 'models'
                  ? () => bloom.navigate('/models', {host: true})
                  : retry
              }
            />
          </li>
        )}
      </Thread>
    </div>
  );
}
