import {
  CableIcon,
  CornerDownLeftIcon,
  MessageSquareIcon,
  MoonIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  SlidersHorizontalIcon,
  SmartphoneIcon,
  SquarePenIcon,
  SunIcon,
  UserPlusIcon,
  WaypointsIcon,
} from 'lucide-react';
import {useEffect, useId, useMemo, useRef, useState} from 'react';
import {useNavigate} from 'react-router';

import {
  cn,
  Dialog,
  DialogDescription,
  DialogPanel,
  DialogTitle,
  useAdvanced,
} from '@bloom/ui';
import {useInstallBlocked} from '~/components/access';
import {CHAT, chatHref, ItemState} from '~/components/chats';
import {useSwitchMode} from '~/components/mode';
import {ModuleIcon} from '~/components/module-icon';
import {managePages, openableModules} from '~/components/shell/sidebar';
import {useTheme} from '~/components/theme';
import {
  useCatalog,
  useCurrentUser,
  useModuleItems,
  useModules,
} from '~/data/queries';

interface Command {
  id: string;
  group: string;
  label: string;
  icon: React.ReactNode;
  /** Shown muted after the label. */
  hint?: string;
  /** Shown at the right end. */
  trailing?: React.ReactNode;
  keywords?: string;
  /** Offered in Advanced only. */
  advanced?: boolean;
  run: () => void;
}

/** Opens Home with a prompt, which it sends straight away. */
export const askPath = (prompt: string) =>
  `/?prompt=${encodeURIComponent(prompt)}`;

function useCommands(close: () => void): Command[] {
  const me = useCurrentUser();
  const modules = useModules().data;
  const canModels = me.permissions.includes('models:read');
  const catalog = useCatalog();
  const navigate = useNavigate();
  const {resolved, setTheme} = useTheme();
  const installBlocked = useInstallBlocked();
  const advanced = useAdvanced();
  const mode = useSwitchMode();
  const go = (to: string) => () => {
    close();
    void navigate(to, {viewTransition: true});
  };
  const can = (permission: string) => me.permissions.includes(permission);

  const pages: Command[] = [
    {
      id: 'new',
      group: 'Go to',
      label: 'New chat',
      icon: <SquarePenIcon />,
      run: go('/'),
    },
    ...managePages(me).map(page => ({
      id: page.to,
      group: 'Go to',
      label: page.label,
      icon: <page.icon />,
      run: go(page.to),
    })),
    {
      id: 'settings',
      group: 'Go to',
      label: 'Settings',
      icon: <SettingsIcon />,
      run: go('/settings'),
    },
  ];
  // The Assistant is New chat, above.
  const apps: Command[] = (openableModules(me, modules, advanced) ?? [])
    .filter(module => module.id !== CHAT)
    .map(module => ({
      id: `m/${module.id}`,
      group: 'Modules',
      label: module.name,
      icon: <ModuleIcon name={module.icon} />,
      keywords: module.description,
      run: go(`/m/${module.id}`),
    }));
  // Which model each role uses is Advanced's: Simple lets Bloom choose.
  const assignments: Command[] =
    canModels && advanced
      ? [
          {
            id: 'models/assignments',
            group: 'Models',
            label: 'Assignments',
            icon: <WaypointsIcon />,
            keywords: 'models roles bindings',
            run: go('/models?tab=assignments'),
          },
        ]
      : [];
  const models: Command[] = canModels
    ? (catalog.data?.models ?? []).map(model => ({
        id: `model/${model.id}`,
        group: 'Models',
        label: model.name,
        icon: <ModuleIcon name="box" />,
        hint: model.description,
        keywords: model.capability,
        run: go(`/models?tab=library&q=${encodeURIComponent(model.name)}`),
      }))
    : [];
  const actions: Command[] = [
    can('users:manage') && {
      id: 'invite',
      label: 'Invite someone',
      icon: <UserPlusIcon />,
      run: go('/people?invite'),
    },
    (can('connectors:manage') || can('connectors:use')) && {
      id: 'connector',
      label: 'Add a connector',
      icon: <CableIcon />,
      run: go('/connectors?add'),
    },
    can('modules:manage') &&
      !installBlocked && {
        id: 'install',
        label: 'Install from Git',
        icon: <PlusIcon />,
        advanced: true,
        run: go('/modules?install'),
      },
    {
      id: 'pair',
      label: 'Pair a device',
      icon: <SmartphoneIcon />,
      run: go('/pair'),
    },
    {
      id: 'theme',
      label: resolved === 'dark' ? 'Switch to light' : 'Switch to dark',
      icon: resolved === 'dark' ? <SunIcon /> : <MoonIcon />,
      keywords: 'theme appearance',
      run: () => {
        close();
        setTheme(resolved === 'dark' ? 'light' : 'dark');
      },
    },
    {
      id: 'mode',
      label: advanced ? 'Turn off Advanced mode' : 'Turn on Advanced mode',
      icon: <SlidersHorizontalIcon />,
      keywords: 'simple advanced mode details',
      run: () => {
        close();
        mode.switchTo(!advanced);
      },
    },
  ]
    .filter(command => command !== false)
    .filter(command => advanced || !command.advanced)
    .map(command => ({...command, group: 'Actions'}));
  return [...pages, ...apps, ...actions, ...assignments, ...models];
}

function matches(command: Command, query: string): boolean {
  const text = `${command.label} ${command.keywords ?? ''}`.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .every(word => text.includes(word));
}

/** Chats show once this much is typed. */
const CHAT_QUERY_MIN = 2;

/**
 * ⌘K: a question for Bloom first, then chats, pages, modules and actions
 * matching what is typed.
 */
function CommandPalette({
  open,
  onOpenChange,
  onSearchChats,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Opens All chats searching for `query`. */
  onSearchChats: (query: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  const me = useCurrentUser();
  const modules = useModules().data;
  const navigate = useNavigate();
  const close = () => onOpenChange(false);
  const commands = useCommands(close);
  const trimmed = query.trim();
  const asks =
    me.permissions.includes('modules:use') &&
    (openableModules(me, modules, true) ?? []).some(
      module => module.id === CHAT,
    );
  const chats = useModuleItems(CHAT, {
    q: trimmed,
    limit: 5,
    enabled: open && asks && trimmed.length >= CHAT_QUERY_MIN,
  });

  const shown = useMemo(() => {
    const found = trimmed
      ? commands.filter(command => matches(command, trimmed)).slice(0, 30)
      : commands.filter(command => command.group !== 'Models');
    if (!trimmed || !asks) return found;
    const ask: Command = {
      id: 'ask',
      group: '',
      label: `Ask Bloom: “${trimmed}”`,
      icon: <SquarePenIcon />,
      run: () => {
        close();
        void navigate(askPath(trimmed), {viewTransition: true});
      },
    };
    const items =
      trimmed.length >= CHAT_QUERY_MIN ? (chats.data?.items ?? []) : [];
    const matching: Command[] = items.length
      ? [
          ...items.map(item => ({
            id: `chat/${item.id}`,
            group: 'Chats',
            label: item.title,
            icon: <MessageSquareIcon />,
            trailing: <ItemState state={item.state} />,
            run: () => {
              close();
              void navigate(chatHref(item), {viewTransition: true});
            },
          })),
          {
            id: 'chats',
            group: 'Chats',
            label: 'Search all chats',
            icon: <SearchIcon />,
            run: () => onSearchChats(trimmed),
          },
        ]
      : [];
    return [ask, ...matching, ...found];
  }, [commands, trimmed, asks, chats.data, navigate, onSearchChats]);

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    if (!open) setQuery('');
  }, [open]);
  useEffect(() => {
    list.current
      ?.querySelector(`[data-index="${active}"]`)
      ?.scrollIntoView({block: 'nearest'});
  }, [active]);

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActive(index => Math.min(index + 1, shown.length - 1));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive(index => Math.max(index - 1, 0));
    } else if (event.key === 'Enter' && shown[active]) {
      event.preventDefault();
      shown[active].run();
    }
  }

  let last = '';
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogPanel
        aria-describedby={undefined}
        className="fixed top-[12dvh] left-1/2 z-50 flex max-h-[min(32rem,76dvh)] w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 flex-col overflow-hidden rounded-2xl border bg-popover shadow-lg outline-none data-[state=closed]:motion-exit data-[state=open]:motion-enter data-[state=open]:zoom-in-[0.98]"
      >
        <DialogTitle className="sr-only">Search Bloom</DialogTitle>
        <DialogDescription className="sr-only">
          Ask Bloom, open a chat, go to a page or a module, or run an action.
        </DialogDescription>
        <div className="flex items-center gap-3 border-b px-4">
          <SearchIcon className="size-4 shrink-0 text-muted-foreground" />
          <input
            autoFocus
            value={query}
            onChange={event => setQuery(event.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Search, or ask Bloom"
            role="combobox"
            aria-expanded
            aria-controls={id}
            aria-activedescendant={
              shown[active] ? `${id}-${active}` : undefined
            }
            className="h-14 min-w-0 flex-1 bg-transparent text-[0.9375rem] outline-none placeholder:text-muted-foreground"
          />
        </div>
        <ul
          ref={list}
          id={id}
          role="listbox"
          aria-label="Results"
          className="min-h-0 flex-1 overflow-y-auto p-2"
        >
          {shown.length === 0 && (
            <li className="px-3 py-8 text-center text-muted-foreground">
              Nothing matches “{query}”.
            </li>
          )}
          {shown.map((command, index) => {
            const heading = command.group !== last && command.group;
            last = command.group;
            return (
              <li key={command.id} role="presentation">
                {heading && (
                  <p className="px-3 pt-3 pb-1.5 text-xs font-medium text-muted-foreground">
                    {heading}
                  </p>
                )}
                <div
                  id={`${id}-${index}`}
                  data-index={index}
                  role="option"
                  aria-selected={index === active}
                  onMouseMove={() => setActive(index)}
                  onClick={command.run}
                  className={cn(
                    'flex h-10 cursor-pointer items-center gap-3 rounded-lg px-3 [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-muted-foreground',
                    index === active && 'bg-accent',
                  )}
                >
                  {command.icon}
                  <span className="truncate">{command.label}</span>
                  {command.hint && (
                    <span className="min-w-0 flex-1 truncate text-muted-foreground">
                      {command.hint}
                    </span>
                  )}
                  {command.trailing && (
                    <span className="ml-auto flex">{command.trailing}</span>
                  )}
                  {index === active && (
                    <CornerDownLeftIcon
                      className={cn(!command.trailing && 'ml-auto')}
                    />
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </DialogPanel>
    </Dialog>
  );
}

export {CommandPalette};
