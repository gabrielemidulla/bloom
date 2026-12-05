import {
  ChevronRightIcon,
  LayoutGridIcon,
  PanelLeftIcon,
  SettingsIcon,
  SquarePenIcon,
} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {Link, Navigate, Outlet, useLocation} from 'react-router';

import {ErrorState} from '@bloom/ui/page';
import {
  Button,
  cn,
  Dialog,
  DialogDescription,
  DialogTitle,
  SheetContent,
} from '@bloom/ui';
import {BloomIcon} from '~/components/brand';
import {ModuleIcon} from '~/components/module-icon';
import {CommandPalette} from '~/components/shell/command-palette';
import {
  ActionsSlotContext,
  CrumbsContext,
  type Crumb,
} from '~/components/shell/crumbs';
import {MANAGE, Sidebar} from '~/components/shell/sidebar';
import {
  useMe,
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
  if (moduleId === 'chat') return <BloomIcon />;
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
      className="flex min-w-0 items-center gap-1.5 text-[0.9375rem]"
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
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const [actions, setActions] = useState<HTMLElement | null>(null);
  const {pathname} = useLocation();
  const main = useRef<HTMLElement>(null);
  useServerEvents();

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
  // The module's page draws its own: the frame shows only its name.
  const frame = pathname.startsWith('/m/');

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
          onToggle={() => setCollapsed(value => !value)}
        />
      </aside>
      <Dialog open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent aria-describedby={undefined}>
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <DialogDescription className="sr-only">
            Pages and your modules
          </DialogDescription>
          <Sidebar onNavigate={() => setSheetOpen(false)} onSearch={search} />
        </SheetContent>
      </Dialog>
      <CommandPalette open={searching} onOpenChange={setSearching} />

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-background md:my-2 md:mr-2 md:rounded-2xl md:border md:shadow-xs">
        <header
          className={cn(
            'flex h-14 shrink-0 items-center gap-2.5 px-3 md:px-5',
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
          <span className="flex shrink-0 text-muted-foreground [&_svg]:size-4">
            <PageIcon pathname={pathname} />
          </span>
          <Title crumbs={crumbs} />
          <div
            ref={setActions}
            className="ml-auto flex shrink-0 items-center gap-2"
          />
          {pathname !== '/' && (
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
              className="content-transition flex min-h-0 flex-1 flex-col overflow-y-auto"
            >
              <Outlet />
            </main>
          </ActionsSlotContext>
        </CrumbsContext>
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
  return <Shell />;
}
