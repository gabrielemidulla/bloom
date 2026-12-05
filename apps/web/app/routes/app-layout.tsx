import {ChevronRightIcon, PanelLeftIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {Link, Navigate, Outlet, useLocation} from 'react-router';

import {BloomIcon} from '~/components/brand';
import {CrumbsContext, type Crumb} from '~/components/shell/crumbs';
import {Sidebar} from '~/components/shell/sidebar';
import {ErrorState} from '~/components/states';
import {Button} from '~/components/ui/button';
import {
  Dialog,
  DialogDescription,
  DialogTitle,
  SheetContent,
} from '~/components/ui/dialog';
import {useMe, useServerEvents, useSetupStatus} from '~/data/queries';
import {ApiError} from '~/data/types';
import {cn} from '~/lib/utils';

const COLLAPSED_KEY = 'bloom.sidebar.collapsed';

function Breadcrumbs({crumbs}: {crumbs: Crumb[]}) {
  return (
    <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5">
      {crumbs.map((crumb, index) => {
        const last = index === crumbs.length - 1;
        return (
          <span key={index} className="flex min-w-0 items-center gap-1.5">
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
              <span className="truncate font-medium" aria-current="page">
                {crumb.label}
              </span>
            )}
          </span>
        );
      })}
    </nav>
  );
}

function Shell() {
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem(COLLAPSED_KEY) === 'true',
  );
  const [sheetOpen, setSheetOpen] = useState(false);
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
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

  function toggleSidebar() {
    if (window.matchMedia('(min-width: 48rem)').matches) {
      setCollapsed(value => !value);
    } else {
      setSheetOpen(true);
    }
  }

  return (
    <div className="flex h-dvh">
      <aside
        className={cn('hidden shrink-0 md:block', collapsed ? 'w-16' : 'w-64')}
      >
        <Sidebar collapsed={collapsed} />
      </aside>
      <Dialog open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent aria-describedby={undefined}>
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <DialogDescription className="sr-only">
            Pages and your modules
          </DialogDescription>
          <Sidebar onNavigate={() => setSheetOpen(false)} />
        </SheetContent>
      </Dialog>

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-background md:my-2 md:mr-2 md:rounded-2xl md:border md:shadow-xs">
        <header className="flex h-14 shrink-0 items-center gap-2 border-b px-3">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Toggle sidebar"
            onClick={toggleSidebar}
            className="text-muted-foreground"
          >
            <PanelLeftIcon />
          </Button>
          <span className="mr-1.5 h-4 w-px bg-border" />
          <Breadcrumbs crumbs={crumbs} />
        </header>
        <CrumbsContext value={setCrumbs}>
          <main
            ref={main}
            className="content-transition flex min-h-0 flex-1 flex-col overflow-y-auto"
          >
            <Outlet />
          </main>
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
          className="w-full max-w-md border-0"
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
