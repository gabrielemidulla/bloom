import {Button, Spinner} from '@bloom/ui';
import {
  Composer,
  CopyButton,
  Markdown,
  Message,
  MessageList,
  ToolCallCard,
  Typing,
  type ToolCallView,
} from '@bloom/ui/chat';
import {Notice, SplitView} from '@bloom/ui/page';
import {useApi, useBloom, useRoute} from '@bloom/ui/react';
import {MenuIcon, SquarePenIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {
  createConversation,
  listConversations,
  listMessages,
  stopReply,
  type Conversation,
  type Message as Saved,
} from './api';
import {client} from './api/client.gen';
import {Conversations} from './conversations';
import {explain, MODEL_PROBLEMS, type Problem} from './problems';
import {readEvents, type StreamEvent} from './stream';

/** A turn of the thread: saved, or the reply being written. */
interface Turn {
  key: string;
  role: 'user' | 'assistant';
  content: string;
  stopped: boolean;
  tools: ToolCallView[];
}

/** Why the last question got no answer, and the question, to ask again. */
interface Failure {
  problem: Problem;
  question?: string;
}

const turnOf = (message: Saved): Turn => ({
  key: String(message.id),
  role: message.role,
  content: message.content,
  stopped: message.stopped,
  tools: message.tools ?? [],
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
    case 'delta':
      return {...reply, content: reply.content + event.text};
    case 'tool_call':
      return {
        ...reply,
        tools: [
          ...reply.tools,
          {
            id: event.id,
            title: event.title,
            risk: event.risk,
            status: 'running',
          },
        ],
      };
    case 'approval_required':
      return update(event.id, {status: 'awaiting_approval'});
    case 'tool_result':
      return update(event.id, {status: event.status, summary: event.summary});
    default:
      return reply;
  }
}

function conversationOf(route: string): string | undefined {
  return /^\/c\/([\w-]+)/.exec(route)?.[1];
}

/** A question handed over in the route, as Bloom's home sends one. */
function promptOf(route: string): string | null {
  if (!route.startsWith('/new')) return null;
  return new URLSearchParams(route.split('?')[1] ?? '').get('prompt');
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const route = useRoute();
  const current = conversationOf(route);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [loading, setLoading] = useState(false);
  const [replying, setReplying] = useState(false);
  const [slow, setSlow] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [showList, setShowList] = useState(false);
  const [reviewing, setReviewing] = useState<string | null>(null);
  // The conversation a reply streams into, whose turns are already here.
  const streaming = useRef<string | null>(null);

  useEffect(() => {
    listConversations().then(setConversations, () =>
      bloom.toast('Could not load your conversations.', 'error'),
    );
  }, [bloom]);

  useEffect(() => {
    setShowList(false);
    if (current && current === streaming.current) return;
    setTurns([]);
    setFailure(null);
    if (!current) return;
    let live = true;
    setLoading(true);
    listMessages({conversation_id: current})
      .then(
        messages => live && setTurns(messages.map(turnOf)),
        () => live && bloom.navigate('/', {replace: true}),
      )
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [bloom, current]);

  const title = conversations.find(c => c.id === current)?.title;
  useEffect(() => bloom.setTitle(title || 'New chat'), [bloom, title]);

  useEffect(() => {
    if (!replying) return setSlow(false);
    const timer = setTimeout(() => setSlow(true), 6000);
    return () => clearTimeout(timer);
  }, [replying]);

  const setReply = (change: (reply: Turn) => Turn) =>
    setTurns(all => [...all.slice(0, -1), change(all.at(-1)!)]);

  // Asked once: the conversation then replaces `/new?prompt=` in history,
  // so going back never asks it again.
  const handed = useRef(false);
  const sendRef = useRef<typeof send>(undefined);
  useEffect(() => {
    const prompt = promptOf(route);
    if (prompt && !handed.current) {
      handed.current = true;
      void sendRef.current?.(prompt, {replace: true});
    }
  }, [route]);

  async function send(question: string, options?: {replace?: boolean}) {
    const asked: Turn = {
      key: `asked-${Date.now()}`,
      role: 'user',
      content: question,
      stopped: false,
      tools: [],
    };
    const reply: Turn = {
      ...asked,
      key: 'reply',
      role: 'assistant',
      content: '',
    };
    // A question that got no answer is asked anew, not twice.
    const unanswered = failure?.question !== undefined;
    setTurns(all => [...(unanswered ? all.slice(0, -1) : all), asked, reply]);
    setFailure(null);
    setReplying(true);
    let saved = false;
    let id = current;
    try {
      if (!id) {
        const conversation = await createConversation();
        setConversations(all => [conversation, ...all]);
        id = conversation.id;
        bloom.navigate(`/c/${id}`, options);
      }
      streaming.current = id;
      const response = await bloom.fetch(`/conversations/${id}/messages`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({content: question}),
      });
      if (!response.ok) {
        throw (await response.json().catch(() => ({}))) as Problem;
      }
      for await (const event of readEvents(response)) {
        if (event.type === 'done') {
          saved = true;
          setFailure(failure => failure && {problem: failure.problem});
          const message = event.message;
          setReply(reply => (message ? turnOf(message) : reply));
        } else if (event.type === 'title') {
          const named = event.title;
          setConversations(all =>
            all.map(c => (c.id === id ? {...c, title: named} : c)),
          );
        } else if (event.type === 'error') {
          if (event.code === 'tools_unavailable') {
            bloom.toast(
              'Tools are unavailable: the Assistant answers without them.',
            );
          } else {
            setFailure({
              problem: event,
              question: saved ? undefined : question,
            });
          }
        } else {
          setReply(reply => apply(reply, event));
        }
      }
    } catch (error) {
      const problem = error instanceof TypeError ? {code: 'offline'} : error;
      setFailure({problem: problem as Problem, question});
    } finally {
      setReplying(false);
      streaming.current = null;
      // Nothing was saved: the question stays, to be asked again.
      if (!saved) setTurns(all => all.filter(turn => turn.key !== 'reply'));
    }
  }

  sendRef.current = send;

  async function stop() {
    if (!current) return;
    try {
      await stopReply({conversation_id: current});
    } catch {
      bloom.toast('Could not stop the reply.', 'error');
    }
  }

  async function review(id: string) {
    setReviewing(id);
    try {
      await bloom.approveToolCall?.(id);
    } catch {
      bloom.toast('Could not show the tool call.', 'error');
    } finally {
      setReviewing(null);
    }
  }

  const reply = replying ? turns.at(-1) : undefined;
  const [problemTitle, problemHint] = failure
    ? explain(failure.problem)
    : ['', ''];
  const firstName = bloom.user.name.split(' ')[0];

  const aside = (
    <Conversations
      conversations={conversations}
      current={current}
      onNew={() => bloom.navigate('/')}
      onOpen={id => bloom.navigate(`/c/${id}`)}
      onClose={() => setShowList(false)}
      onChange={changed =>
        setConversations(all =>
          all.map(c => (c.id === changed.id ? changed : c)),
        )
      }
      onDelete={id => {
        setConversations(all => all.filter(c => c.id !== id));
        if (id === current) bloom.navigate('/', {replace: true});
      }}
    />
  );

  return (
    <SplitView aside={aside} asideLabel="Conversations" showAside={showList}>
      {/* The host names the conversation; here is only the way around. */}
      <div className="flex shrink-0 justify-between px-2 pt-2 md:hidden">
        <Button
          variant="ghost"
          size="icon"
          aria-label="Conversations"
          className="text-muted-foreground"
          onClick={() => setShowList(true)}
        >
          <MenuIcon />
        </Button>
        {current && (
          <Button
            variant="ghost"
            size="icon"
            aria-label="New chat"
            className="text-muted-foreground"
            onClick={() => bloom.navigate('/')}
          >
            <SquarePenIcon />
          </Button>
        )}
      </div>
      {loading ? (
        <div className="flex flex-1 items-center justify-center text-muted-foreground">
          <Spinner />
        </div>
      ) : turns.length || failure ? (
        <MessageList key={current}>
          {turns.map(turn =>
            turn.role === 'user' ? (
              <Message key={turn.key} role="user">
                {turn.content}
              </Message>
            ) : (
              <Message
                key={turn.key}
                role="assistant"
                actions={
                  turn !== reply &&
                  turn.content && (
                    <CopyButton
                      text={turn.content}
                      onError={() =>
                        bloom.toast('Copying is not allowed here.', 'error')
                      }
                    />
                  )
                }
              >
                {turn.tools.length > 0 && (
                  <div className="flex flex-col gap-2">
                    {turn.tools.map(call => (
                      <ToolCallCard
                        key={call.id}
                        call={call}
                        reviewing={reviewing === call.id}
                        onReview={
                          bloom.approveToolCall && (() => void review(call.id))
                        }
                      />
                    ))}
                  </div>
                )}
                {turn.content && <Markdown text={turn.content} />}
                {turn === reply && !turn.content && !turn.tools.length && (
                  <Typing note={slow ? 'Starting the model…' : undefined} />
                )}
                {turn.stopped && (
                  <p className="text-[0.8125rem] text-muted-foreground">
                    Stopped
                  </p>
                )}
              </Message>
            ),
          )}
          {failure && (
            <li>
              <Notice title={problemTitle} description={problemHint}>
                {failure.question && (
                  <Button onClick={() => void send(failure.question!)}>
                    Try again
                  </Button>
                )}
                {MODEL_PROBLEMS.has(failure.problem.code ?? '') && (
                  <Button
                    variant="secondary"
                    onClick={() => bloom.navigate('/models', {host: true})}
                  >
                    Open Models
                  </Button>
                )}
              </Notice>
            </li>
          )}
        </MessageList>
      ) : (
        <div className="flex flex-1 flex-col items-center justify-center px-(--space-page) pb-16">
          <h1 className="text-2xl font-semibold tracking-tight md:text-3xl">
            Hello, {firstName}
          </h1>
          <p className="mt-2 text-muted-foreground">What can I help with?</p>
        </div>
      )}
      <Composer
        placeholder={current ? 'Reply' : 'Ask anything'}
        replying={replying}
        onSend={question => void send(question)}
        onStop={() => void stop()}
      />
    </SplitView>
  );
}
