import {
  CableIcon,
  CornerDownLeftIcon,
  MoonIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  SmartphoneIcon,
  SquarePenIcon,
  SunIcon,
  UserPlusIcon,
} from 'lucide-react';
import {useEffect, useId, useMemo, useRef, useState} from 'react';
import {useNavigate} from 'react-router';

import {
  cn,
  Dialog,
  DialogDescription,
  DialogPanel,
  DialogTitle,
} from '@bloom/ui';
import {useInstallBlocked} from '~/components/access';
import {BloomIcon} from '~/components/brand';
import {ModuleIcon} from '~/components/module-icon';
import {managePages, openableModules} from '~/components/shell/sidebar';
import {useTheme} from '~/components/theme';
import {useCatalog, useCurrentUser, useModules} from '~/data/queries';

interface Command {
  id: string;
  group: string;
  label: string;
  icon: React.ReactNode;
  /** Shown muted after the label. */
  hint?: string;
  keywords?: string;
  run: () => void;
}

/** Opens the Assistant with a prompt, which it sends straight away. */
export const askPath = (prompt: string) =>
  `/m/chat/new?prompt=${encodeURIComponent(prompt)}`;

function useCommands(close: () => void): Command[] {
  const me = useCurrentUser();
  const modules = useModules().data;
  const canModels = me.permissions.includes('models:read');
  const catalog = useCatalog();
  const navigate = useNavigate();
  const {resolved, setTheme} = useTheme();
  const installBlocked = useInstallBlocked();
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
  const apps: Command[] = (openableModules(me, modules) ?? []).map(module => ({
    id: `m/${module.id}`,
    group: 'Modules',
    label: module.name,
    icon:
      module.id === 'chat' ? <BloomIcon /> : <ModuleIcon name={module.icon} />,
    keywords: module.description,
    run: go(`/m/${module.id}`),
  }));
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
        label: 'Install a module',
        icon: <PlusIcon />,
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
  ]
    .filter(command => command !== false)
    .map(command => ({...command, group: 'Actions'}));
  return [...pages, ...apps, ...actions, ...models];
}

function matches(command: Command, query: string): boolean {
  const text = `${command.label} ${command.keywords ?? ''}`.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .every(word => text.includes(word));
}

/**
 * ⌘K: every page, module and action by name. Anything else typed is a
 * question for the Assistant.
 */
function CommandPalette({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  const me = useCurrentUser();
  const navigate = useNavigate();
  const close = () => onOpenChange(false);
  const commands = useCommands(close);

  const shown = useMemo(() => {
    const trimmed = query.trim();
    const found = trimmed
      ? commands.filter(command => matches(command, trimmed)).slice(0, 30)
      : commands.filter(command => command.group !== 'Models');
    const ask: Command[] =
      trimmed && me.permissions.includes('modules:use')
        ? [
            {
              id: 'ask',
              group: 'Ask the Assistant',
              label: trimmed,
              icon: <BloomIcon />,
              run: () => {
                close();
                void navigate(askPath(trimmed), {viewTransition: true});
              },
            },
          ]
        : [];
    return found.length ? [...found, ...ask] : ask;
  }, [commands, query, me.permissions]);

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
          Go to a page or a module, run an action, or ask the Assistant.
        </DialogDescription>
        <div className="flex items-center gap-3 border-b px-4">
          <SearchIcon className="size-4 shrink-0 text-muted-foreground" />
          <input
            autoFocus
            value={query}
            onChange={event => setQuery(event.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Search, or ask the Assistant"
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
                  {index === active && (
                    <CornerDownLeftIcon className="ml-auto" />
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
