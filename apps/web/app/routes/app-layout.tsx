import {
  ChevronRightIcon,
  EllipsisIcon,
  LayoutGridIcon,
  PanelLeftIcon,
  PencilIcon,
  SettingsIcon,
  SquarePenIcon,
  Trash2Icon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {Link, Navigate, Outlet, useLocation} from 'react-router';

import {ErrorState} from '@bloom/ui/page';
import {
  BloomIcon,
  Button,
  cn,
  Dialog,
  DialogDescription,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  ModeProvider,
  SheetContent,
} from '@bloom/ui';
import {
  AllChatsDialog,
  CHAT,
  RenameInput,
  StatusPill,
  useChatActions,
} from '~/components/chats';
import {ModuleIcon} from '~/components/module-icon';
import {ChatStageProvider, useChatStage} from '~/components/shell/chat-stage';
import {CommandPalette} from '~/components/shell/command-palette';
import {
  ActionsSlotContext,
  CrumbsContext,
  useWaitingCount,
  type Crumb,
} from '~/components/shell/crumbs';
import {MANAGE, Sidebar} from '~/components/shell/sidebar';
import {
  useMe,
  useModuleItems,
  useModules,
  useServerEvents,
  useSetupStatus,
} from '~/data/queries';
import {ApiError} from '~/data/types';

const COLLAPSED_KEY = 'bloom.sidebar.collapsed';

/** The icon of the page at `pathname`, as the sidebar shows it. */
function PageIcon({pathname}: {pathname: string}) {
  const modules = useModules().data;
  const moduleId = /^\/m\/([^/]+)/.exec(pathname)?.[1];
  if (moduleId) {
    const icon = modules?.find(module => module.id === moduleId)?.icon;
    return <ModuleIcon name={icon ?? 'box'} />;
  }
  if (pathname.startsWith('/settings')) return <SettingsIcon />;
  const page = MANAGE.find(
    page => pathname === page.to || pathname.startsWith(`${page.to}/`),
  );
  if (page) return <page.icon />;
  if (pathname.startsWith('/connector')) {
    const connectors = MANAGE.find(page => page.to === '/connectors')!;
    return <connectors.icon />;
  }
  return pathname === '/' ? <SquarePenIcon /> : <LayoutGridIcon />;
}

/** The top bar's title: the page's name, after the way back to its parent. */
function Title({crumbs}: {crumbs: Crumb[]}) {
  return (
    <nav
      aria-label="Breadcrumb"
      className="flex min-w-0 items-center gap-1.5 text-body"
    >
      {crumbs.map((crumb, index) => {
        const last = index === crumbs.length - 1;
        return (
          <span
            key={index}
            className={cn(
              'flex min-w-0 items-center gap-1.5',
              !last && 'max-sm:hidden',
            )}
          >
            {index > 0 && (
              <ChevronRightIcon className="size-3.5 shrink-0 text-muted-foreground" />
            )}
            {crumb.to && !last ? (
              <Link
                to={crumb.to}
                viewTransition
                className="truncate text-muted-foreground transition-colors hover:text-foreground"
              >
                {crumb.label}
              </Link>
            ) : crumb.to ? (
              // A page without a title of its own: the last crumb is the
              // heading, and the way back to the start of its section.
              <h1 className="truncate font-medium">
                <Link
                  to={crumb.to}
                  viewTransition
                  className="transition-colors hover:text-muted-foreground"
                >
                  {crumb.label}
                </Link>
              </h1>
            ) : (
              <h1 className="truncate font-medium" aria-current="page">
                {crumb.label}
              </h1>
            )}
          </span>
        );
      })}
    </nav>
  );
}

/**
 * A chat's title, renamed in place, and its menu. Titles come from the
 * sidebar's list once there, else from the chat's page.
 */
function ChatBar({pathname}: {pathname: string}) {
  const stage = useChatStage();
  const recents = useModuleItems(CHAT, {limit: 8});
  const actions = useChatActions();
  const [renaming, setRenaming] = useState(false);
  const [renamed, setRenamed] = useState<{id: string; title: string}>();
  // Rename from the menu waits for the menu to give the focus back.
  const renameFromMenu = useRef(false);
  const id = /^\/m\/chat\/c\/([\w-]+)/.exec(pathname)?.[1];
  useEffect(() => setRenaming(false), [id]);
  if (!id) return <div className="flex-1" />;
  const listed = recents.data?.items.find(item => item.id === id);
  const title =
    (renamed?.id === id ? renamed.title : undefined) ??
    listed?.title ??
    stage?.title ??
    '';
  const item = listed ?? {id, title, path: `/c/${id}`, updated_at: ''};
  return (
    <>
      <div className="flex min-w-0 flex-1 items-center">
        {renaming ? (
          <RenameInput
            initial={title}
            className="h-8 max-w-md text-body font-medium"
            onDone={next => {
              setRenaming(false);
              if (!next) return;
              setRenamed({id, title: next});
              void actions.rename(item, next).then(done => {
                if (!done) setRenamed(undefined);
              });
            }}
          />
        ) : (
          <h1 className="min-w-0">
            <button
              type="button"
              title="Rename"
              onClick={() => setRenaming(true)}
              className="block max-w-full truncate rounded-sm px-1.5 py-1 text-left text-body font-medium transition-colors hover:bg-accent"
            >
              {title}
            </button>
          </h1>
        )}
      </div>
      <StatusPill status={stage?.status ?? null} />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Chat options"
            className="text-muted-foreground"
          >
            <EllipsisIcon />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          align="end"
          onCloseAutoFocus={event => {
            if (!renameFromMenu.current) return;
            renameFromMenu.current = false;
            event.preventDefault();
            setRenaming(true);
          }}
        >
          <DropdownMenuItem
            onSelect={() => {
              renameFromMenu.current = true;
            }}
          >
            <PencilIcon />
            Rename
          </DropdownMenuItem>
          <DropdownMenuItem
            variant="destructive"
            onSelect={() => void actions.remove(item)}
          >
            <Trash2Icon />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}

/** Typing in a field must not open the palette with `/`. */
const typing = (target: EventTarget | null) =>
  target instanceof HTMLElement &&
  (target.isContentEditable ||
    ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName));

function Shell() {
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem(COLLAPSED_KEY) === 'true',
  );
  const [sheetOpen, setSheetOpen] = useState(false);
  const [searching, setSearching] = useState(false);
  const [allChats, setAllChats] = useState<{query: string} | null>(null);
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const [actions, setActions] = useState<HTMLElement | null>(null);
  const [area, setArea] = useState<HTMLElement | null>(null);
  const {pathname} = useLocation();
  const main = useRef<HTMLElement>(null);
  useServerEvents();
  const recents = useModuleItems(CHAT, {limit: 8});
  useWaitingCount(recents.data?.needs_you ?? 0);

  useEffect(() => {
    localStorage.setItem(COLLAPSED_KEY, String(collapsed));
  }, [collapsed]);

  // A new page starts at the top.
  useEffect(() => {
    main.current?.scrollTo(0, 0);
  }, [pathname]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      const command =
        (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k';
      if (command || (event.key === '/' && !typing(event.target))) {
        event.preventDefault();
        setSearching(open => (command ? !open : true));
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const search = () => setSearching(true);
  const openAllChats = (query = '') => setAllChats({query});
  const home = pathname === '/';
  const chat = pathname.startsWith(`/m/${CHAT}/`);
  // The module's page draws its own: the frame shows only its name.
  const frame = pathname.startsWith('/m/') && !chat;

  return (
    <div className="flex h-dvh">
      <aside
        className={cn(
          'hidden shrink-0 transition-[width] md:block',
          collapsed ? 'w-14' : 'w-64',
        )}
      >
        <Sidebar
          collapsed={collapsed}
          onSearch={search}
          onAllChats={openAllChats}
          onToggle={() => setCollapsed(value => !value)}
        />
      </aside>
      <Dialog open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent aria-describedby={undefined}>
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <DialogDescription className="sr-only">
            Pages and your modules
          </DialogDescription>
          <Sidebar
            onNavigate={() => setSheetOpen(false)}
            onSearch={search}
            onAllChats={openAllChats}
          />
        </SheetContent>
      </Dialog>
      <CommandPalette
        open={searching}
        onOpenChange={setSearching}
        onSearchChats={query => {
          setSearching(false);
          openAllChats(query);
        }}
      />
      <AllChatsDialog
        open={allChats !== null}
        query={allChats?.query}
        onOpenChange={open => !open && setAllChats(null)}
      />

      <div
        ref={setArea}
        className="relative flex min-w-0 flex-1 flex-col overflow-hidden bg-background md:my-2 md:mr-2 md:rounded-2xl md:border md:shadow-xs"
      >
        <ChatStageProvider area={area}>
          <header
            className={cn(
              'flex h-14 shrink-0 items-center gap-2.5 px-3 md:px-5',
              (home || chat) && 'absolute inset-x-0 top-0 z-20',
              frame && 'border-b',
            )}
          >
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Open navigation"
              onClick={() => setSheetOpen(true)}
              className="-ml-1 text-muted-foreground md:hidden"
            >
              <PanelLeftIcon />
            </Button>
            {chat ? (
              <ChatBar pathname={pathname} />
            ) : (
              !home && (
                <>
                  <span className="flex shrink-0 text-muted-foreground [&_svg]:size-4">
                    <PageIcon pathname={pathname} />
                  </span>
                  <Title crumbs={crumbs} />
                </>
              )
            )}
            <div
              ref={setActions}
              className="ml-auto flex shrink-0 items-center gap-2"
            />
            {!home && (
              <Button
                asChild
                variant="ghost"
                size="icon-sm"
                className="text-muted-foreground md:hidden"
              >
                <Link to="/" aria-label="New chat" viewTransition>
                  <SquarePenIcon />
                </Link>
              </Button>
            )}
          </header>
          <CrumbsContext value={setCrumbs}>
            <ActionsSlotContext value={actions}>
              <main
                ref={main}
                className={cn(
                  'flex min-h-0 flex-1 flex-col overflow-y-auto',
                  // Home's composer travels above the chat's page, so Home
                  // must not be a stacking context of its own.
                  !home && 'content-transition',
                )}
              >
                <Outlet />
              </main>
            </ActionsSlotContext>
          </CrumbsContext>
        </ChatStageProvider>
      </div>
    </div>
  );
}

export default function AppLayout() {
  const setup = useSetupStatus();
  const me = useMe();

  if (setup.data?.needs_setup) return <Navigate to="/setup" replace />;
  if (me.error instanceof ApiError && me.error.problem.status === 401) {
    return <Navigate to="/login" replace />;
  }
  const error = setup.error ?? me.error;
  if (error) {
    return (
      <div className="flex min-h-dvh items-center justify-center p-(--space-page)">
        <ErrorState
          error={error}
          className="w-full max-w-md"
          onRetry={() => {
            void setup.refetch();
            void me.refetch();
          }}
        />
      </div>
    );
  }
  if (!setup.data || !me.data) {
    return (
      <div className="flex min-h-dvh items-center justify-center">
        <BloomIcon className="size-8 animate-pulse text-muted-foreground" />
      </div>
    );
  }
  return (
    <ModeProvider of={me.data}>
      <Shell />
    </ModeProvider>
  );
}
