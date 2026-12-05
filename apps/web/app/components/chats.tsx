import {
  CheckIcon,
  LoaderCircleIcon,
  MessageSquareIcon,
  PencilIcon,
  SearchIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react';
import {Fragment, useEffect, useId, useRef, useState} from 'react';
import {useLocation, useNavigate} from 'react-router';

import {
  Button,
  cn,
  Dialog,
  DialogDescription,
  DialogPanel,
  DialogTitle,
  Skeleton,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, ErrorState, SectionLabel} from '@bloom/ui/page';
import {
  useDeleteModuleItem,
  useModuleItems,
  useRenameModuleItem,
} from '~/data/queries';
import type {Item} from '~/data/types';
import type {PageStatus} from '@bloom/ui/protocol';
import {formatRelative} from '~/lib/format';

/** The Assistant's module, whose items are the person's chats. */
export const CHAT = 'chat';

/** Where a chat opens in the dashboard. */
export const chatHref = (item: Item) => `/m/${CHAT}${item.path}`;

/** What a chat waits for, as a 16 px glyph; nothing when it waits for nothing. */
export function ItemState({state}: {state?: Item['state']}) {
  if (!state) return null;
  if (state === 'working') {
    return (
      <LoaderCircleIcon
        aria-label="Working"
        className="size-4 animate-spin text-muted-foreground"
      />
    );
  }
  const dot = {
    needs_you: ['bg-warning', 'Needs you'],
    unread: ['bg-foreground', 'Unread'],
    failed: ['bg-destructive', 'Failed'],
  }[state];
  return (
    <span
      role="img"
      aria-label={dot[1]}
      className="flex size-4 items-center justify-center"
    >
      <span className={cn('size-1.5 rounded-full', dot[0])} />
    </span>
  );
}

/** A finished chat says so this long, then the pill fades. */
const DONE_SHOWN_MS = 3000;

/** Whole minutes since `since`, kept current. */
function useMinutes(since?: string): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!since) return;
    const timer = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(timer);
  }, [since]);
  return since
    ? Math.max(0, Math.floor((now - Date.parse(since)) / 60_000))
    : 0;
}

/** What a chat's assistant is doing, in the top bar while it matters. */
export function StatusPill({status}: {status: PageStatus | null}) {
  const minutes = useMinutes(
    status?.state === 'working' ? status.since : undefined,
  );
  const [faded, setFaded] = useState(false);
  useEffect(() => {
    setFaded(false);
    if (status?.state !== 'done') return;
    const timer = setTimeout(() => setFaded(true), DONE_SHOWN_MS);
    return () => clearTimeout(timer);
  }, [status?.state]);
  if (!status) return null;
  const spinner = (
    <LoaderCircleIcon className="size-3.5 animate-spin text-muted-foreground" />
  );
  const dot = (tone: string) => (
    <span className="flex size-3.5 items-center justify-center">
      <span className={cn('size-1.5 rounded-full', tone)} />
    </span>
  );
  const [icon, label] = {
    working: [spinner, minutes ? `Working · ${minutes} min` : 'Working'],
    queued: [spinner, 'Waiting its turn'],
    stopping: [spinner, 'Stopping…'],
    needs_you: [dot('bg-warning'), 'Needs you'],
    done: [<CheckIcon className="size-3.5" />, 'Done'],
    stopped: [<XIcon className="size-3.5" />, 'Stopped'],
  }[status.state];
  return (
    <span
      role="status"
      className={cn(
        'flex h-7 shrink-0 items-center gap-1.5 rounded-full bg-muted px-3 text-caption transition-opacity duration-(--duration-slow) ease-out motion-enter',
        faded && 'opacity-0',
      )}
    >
      {icon}
      {label}
    </span>
  );
}

/**
 * Renaming and deleting a chat, from wherever it is listed. Each resolves
 * with whether it was done; a failure has been said in a toast already.
 */
export function useChatActions() {
  const rename = useRenameModuleItem(CHAT);
  const remove = useDeleteModuleItem(CHAT);
  const confirm = useConfirm();
  const navigate = useNavigate();
  const {pathname} = useLocation();
  return {
    rename: (item: Item, title: string): Promise<boolean> =>
      title === item.title
        ? Promise.resolve(true)
        : rename.mutateAsync({id: item.id, title}).then(
            () => true,
            () => false,
          ),
    async remove(item: Item): Promise<boolean> {
      const confirmed = await confirm({
        title: 'Delete this chat?',
        message: 'Its messages and attachments are deleted.',
        confirmLabel: 'Delete',
        destructive: true,
      });
      if (!confirmed) return false;
      try {
        await remove.mutateAsync(item.id);
      } catch {
        return false;
      }
      if (pathname.startsWith(chatHref(item))) {
        void navigate('/', {replace: true});
      }
      return true;
    },
  };
}

/** A title being renamed in place: Enter or leaving saves, Esc cancels. */
export function RenameInput({
  initial,
  onDone,
  className,
}: {
  initial: string;
  /** The new title, or null when cancelled or unchanged. */
  onDone: (title: string | null) => void;
  className?: string;
}) {
  const [title, setTitle] = useState(initial);
  const done = useRef(false);
  const finish = (value: string | null) => {
    if (done.current) return;
    done.current = true;
    const trimmed = value?.trim();
    onDone(trimmed && trimmed !== initial ? trimmed : null);
  };
  return (
    <input
      autoFocus
      value={title}
      maxLength={200}
      aria-label="Title"
      onFocus={event => event.currentTarget.select()}
      onChange={event => setTitle(event.target.value)}
      onBlur={() => finish(title)}
      onClick={event => event.stopPropagation()}
      onKeyDown={event => {
        event.stopPropagation();
        if (event.key === 'Enter') finish(title);
        if (event.key === 'Escape') {
          event.preventDefault();
          finish(null);
        }
      }}
      className={cn(
        'min-w-0 flex-1 rounded-sm bg-background px-1.5 outline-2 outline-ring',
        className,
      )}
    />
  );
}

/** `value`, once it has stopped changing for `ms`. */
export function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

const DAY_MS = 86_400_000;

/** Chats are searched once typing pauses this long. */
const SEARCH_DELAY_MS = 150;

/** "Today", "Yesterday", "Previous 7 days" or "Older". */
function dayGroup(iso: string): string {
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  const at = new Date(iso).getTime();
  if (at >= midnight.getTime()) return 'Today';
  if (at >= midnight.getTime() - DAY_MS) return 'Yesterday';
  if (at >= midnight.getTime() - 7 * DAY_MS) return 'Previous 7 days';
  return 'Older';
}

/** `text` with the words of `query` in medium weight. */
function Marked({text, query}: {text: string; query: string}) {
  const words = query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!words.length) return text;
  const parts = text.split(new RegExp(`(${words.join('|')})`, 'gi'));
  return parts.map((part, index) =>
    index % 2 ? (
      <span key={index} className="font-medium text-foreground">
        {part}
      </span>
    ) : (
      part
    ),
  );
}

function ChatRow({
  id,
  item,
  query,
  active,
  renaming,
  onHover,
  onOpen,
  onRename,
  onRenamed,
  onDelete,
}: {
  id: string;
  item: Item;
  query: string;
  active: boolean;
  renaming: boolean;
  onHover: () => void;
  onOpen: () => void;
  onRename: () => void;
  onRenamed: (title: string | null) => void;
  onDelete: () => void;
}) {
  return (
    <div
      id={id}
      role="option"
      aria-selected={active}
      data-active={active || undefined}
      onMouseMove={onHover}
      onClick={renaming ? undefined : onOpen}
      className={cn(
        'group/row flex h-13 cursor-pointer items-center gap-3 rounded-md px-3',
        active && 'bg-accent',
      )}
    >
      <div className="flex min-w-0 flex-1 flex-col">
        {renaming ? (
          <RenameInput
            initial={item.title}
            onDone={onRenamed}
            className="-mx-1.5 font-medium"
          />
        ) : (
          <span className="truncate font-medium">{item.title}</span>
        )}
        {item.snippet && (
          <span className="truncate text-caption text-muted-foreground">
            <Marked text={item.snippet} query={query} />
          </span>
        )}
      </div>
      <span
        className={cn(
          // No hover on touch: the actions are always there instead.
          'shrink-0 text-xs text-muted-foreground group-hover/row:hidden pointer-coarse:hidden',
          active && 'hidden',
        )}
      >
        {formatRelative(item.updated_at)}
      </span>
      <span
        className={cn(
          'hidden shrink-0 items-center group-hover/row:flex pointer-coarse:flex',
          active && 'flex',
        )}
      >
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Rename"
          title="Rename"
          tabIndex={-1}
          className="text-muted-foreground hover:text-foreground"
          onClick={event => {
            event.stopPropagation();
            onRename();
          }}
        >
          <PencilIcon />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Delete"
          title="Delete"
          tabIndex={-1}
          className="text-muted-foreground hover:text-destructive"
          onClick={event => {
            event.stopPropagation();
            onDelete();
          }}
        >
          <Trash2Icon />
        </Button>
      </span>
      <ItemState state={item.state} />
    </div>
  );
}

/**
 * Every chat, newest first and grouped by day, or ranked by a search over
 * titles and messages. Opened from the sidebar and from ⌘K.
 */
export function AllChatsDialog({
  open,
  query: initialQuery = '',
  onOpenChange,
}: {
  open: boolean;
  /** What to search for when it opens. */
  query?: string;
  onOpenChange: (open: boolean) => void;
}) {
  const [query, setQuery] = useState(initialQuery);
  const [active, setActive] = useState(0);
  const [renaming, setRenaming] = useState<string | null>(null);
  const search = useDebounced(query.trim(), SEARCH_DELAY_MS);
  const items = useModuleItems(CHAT, {q: search, limit: 100, enabled: open});
  const actions = useChatActions();
  const navigate = useNavigate();
  const list = useRef<HTMLDivElement>(null);
  const id = useId();

  useEffect(() => {
    if (open) {
      setQuery(initialQuery);
      setRenaming(null);
    }
  }, [open, initialQuery]);
  useEffect(() => setActive(0), [search]);
  useEffect(() => {
    list.current
      ?.querySelector('[data-active]')
      ?.scrollIntoView({block: 'nearest'});
  }, [active]);

  const shown = items.data?.items ?? [];
  const current = shown[Math.min(active, shown.length - 1)];

  function openChat(item: Item) {
    onOpenChange(false);
    void navigate(chatHref(item), {viewTransition: true});
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActive(index => Math.min(index + 1, shown.length - 1));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive(index => Math.max(index - 1, 0));
    } else if (event.key === 'Enter' && current) {
      event.preventDefault();
      openChat(current);
    } else if (
      event.key === 'Backspace' &&
      (event.metaKey || event.ctrlKey) &&
      current
    ) {
      event.preventDefault();
      void actions.remove(current);
    }
  }

  let body: React.ReactNode;
  if (items.isError) {
    body = (
      <ErrorState
        className="m-3"
        title="Can’t load your chats"
        error={items.error}
        onRetry={() => void items.refetch()}
      />
    );
  } else if (!items.data) {
    body = (
      <div className="flex flex-col gap-1 p-2">
        {[1, 2, 3, 4, 5, 6].map(row => (
          <Skeleton key={row} className="h-13" />
        ))}
      </div>
    );
  } else if (!shown.length) {
    body = search ? (
      <p className="px-6 py-14 text-center text-muted-foreground">
        No chats match “{search}”
      </p>
    ) : (
      <EmptyState
        icon={<MessageSquareIcon />}
        title="No chats yet"
        description="Ask something on Home and it shows up here."
      />
    );
  } else {
    let last = '';
    body = (
      <div
        ref={list}
        id={id}
        role="listbox"
        aria-label="Chats"
        className="min-h-0 flex-1 overflow-y-auto p-2"
      >
        {shown.map((item, index) => {
          // Results of a search are ranked, not dated.
          const group = search ? '' : dayGroup(item.updated_at);
          const heading = group !== last && group;
          last = group;
          return (
            <Fragment key={item.id}>
              {heading && (
                <SectionLabel className="mt-2 mb-0 min-h-7 px-3">
                  {heading}
                </SectionLabel>
              )}
              <ChatRow
                id={`${id}-${index}`}
                item={item}
                query={search}
                active={item === current}
                renaming={renaming === item.id}
                onHover={() => setActive(index)}
                onOpen={() => openChat(item)}
                onRename={() => setRenaming(item.id)}
                onRenamed={title => {
                  setRenaming(null);
                  if (title) void actions.rename(item, title);
                }}
                onDelete={() => void actions.remove(item)}
              />
            </Fragment>
          );
        })}
      </div>
    );
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogPanel
        onKeyDown={onKeyDown}
        className="fixed inset-0 z-50 flex flex-col overflow-hidden bg-popover outline-none data-[state=closed]:motion-exit data-[state=open]:motion-enter sm:inset-auto sm:top-[12dvh] sm:left-1/2 sm:max-h-[70dvh] sm:w-[calc(100%-2rem)] sm:max-w-[40rem] sm:-translate-x-1/2 sm:rounded-2xl sm:border sm:shadow-lg sm:data-[state=open]:zoom-in-[0.98]"
      >
        <DialogTitle className="sr-only">All chats</DialogTitle>
        <DialogDescription className="sr-only">
          Search your chats, then open, rename or delete one.
        </DialogDescription>
        <div className="flex shrink-0 items-center gap-3 border-b pr-2 pl-5 pt-[env(safe-area-inset-top)]">
          <SearchIcon className="size-4 shrink-0 text-muted-foreground" />
          <input
            autoFocus
            value={query}
            onChange={event => setQuery(event.target.value)}
            placeholder="Search chats"
            aria-label="Search chats"
            role="combobox"
            aria-expanded={shown.length > 0}
            aria-controls={id}
            aria-activedescendant={
              current ? `${id}-${shown.indexOf(current)}` : undefined
            }
            className="h-14 min-w-0 flex-1 bg-transparent text-body outline-none placeholder:text-muted-foreground"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={query ? 'Clear' : 'Close'}
            className={cn('text-muted-foreground', !query && 'sm:invisible')}
            onClick={() => (query ? setQuery('') : onOpenChange(false))}
          >
            <XIcon />
          </Button>
        </div>
        {body}
      </DialogPanel>
    </Dialog>
  );
}
