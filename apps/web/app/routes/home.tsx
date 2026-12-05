import {ArrowUpRightIcon, PlusIcon} from 'lucide-react';
import {Link} from 'react-router';

import {
  isEnabled,
  ModuleStateBadge,
  ModuleTile,
} from '~/components/module-bits';
import {useCrumbs} from '~/components/shell/crumbs';
import {EmptyState, QueryView, SectionTitle} from '~/components/states';
import {Button} from '~/components/ui/button';
import {Card} from '~/components/ui/card';
import {Progress} from '~/components/ui/progress';
import {Skeleton} from '~/components/ui/skeleton';
import {
  useCurrentUser,
  useHardware,
  useLoaded,
  useModules,
  useStorage,
} from '~/data/queries';
import type {Module} from '~/data/types';
import {formatBytes} from '~/lib/format';

function greeting(): string {
  const hour = new Date().getHours();
  if (hour < 5) return 'Still up';
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

/** One figure about the machine, linking to where it is managed. */
function Glance({
  to,
  label,
  value,
  detail,
  children,
}: {
  to: string;
  label: string;
  value?: string;
  detail?: string;
  children?: React.ReactNode;
}) {
  return (
    <Link to={to} viewTransition className="group rounded-xl">
      <Card className="flex h-full flex-col gap-4 transition-colors group-hover:border-foreground/20">
        <div className="flex items-center justify-between text-muted-foreground">
          <span>{label}</span>
          <ArrowUpRightIcon className="size-4 opacity-0 transition-opacity group-hover:opacity-100" />
        </div>
        {value === undefined ? (
          <div className="space-y-2.5">
            <Skeleton className="h-7 w-28" />
            <Skeleton className="h-4 w-40" />
          </div>
        ) : (
          <div className="space-y-1.5">
            <p className="text-2xl font-semibold tracking-tight">{value}</p>
            <p className="truncate text-muted-foreground">{detail}</p>
          </div>
        )}
        {children && <div className="mt-auto">{children}</div>}
      </Card>
    </Link>
  );
}

function AtAGlance() {
  const hardware = useHardware().data;
  const loaded = useLoaded().data;
  const storage = useStorage().data;
  const gpu = hardware?.gpus[0];
  const memory = gpu
    ? {used: gpu.vramUsedBytes, total: gpu.vramTotalBytes, name: gpu.name}
    : hardware && {
        used: hardware.ram.usedBytes,
        total: hardware.ram.totalBytes,
        name: hardware.cpu.name,
      };
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <Glance
        to="/models"
        label={gpu || !hardware ? 'GPU memory' : 'Memory'}
        value={
          memory &&
          `${formatBytes(memory.used)} of ${formatBytes(memory.total)}`
        }
        detail={memory?.name}
      >
        {memory && (
          <Progress value={memory.used / memory.total} label="Memory in use" />
        )}
      </Glance>
      <Glance
        to="/models"
        label="Loaded models"
        value={loaded && (loaded.length === 0 ? 'None' : String(loaded.length))}
        detail={
          loaded?.length
            ? loaded.map(model => model.name.split(' · ')[0]).join(', ')
            : 'Models load when a module needs them'
        }
      />
      <Glance
        to="/models?tab=storage"
        label="Model storage"
        value={storage && formatBytes(storage.usedBytes)}
        detail={storage && `${formatBytes(storage.freeDiskBytes)} free on disk`}
      />
    </div>
  );
}

function ModuleCard({module}: {module: Module}) {
  const open = isEnabled(module) && module.hasUi;
  return (
    <Link
      to={open ? `/m/${module.id}` : `/modules/${module.id}`}
      viewTransition
      className="group rounded-xl"
    >
      <Card className="flex h-full flex-col gap-8 transition-[border-color,box-shadow] group-hover:border-foreground/20 group-hover:shadow-sm">
        <div className="flex items-start justify-between">
          <ModuleTile icon={module.icon} className="size-12" />
          <ModuleStateBadge state={module.state} />
        </div>
        <div className="space-y-1.5">
          <h3 className="text-base font-medium tracking-tight">
            {module.name}
          </h3>
          <p className="text-muted-foreground">{module.description}</p>
        </div>
      </Card>
    </Link>
  );
}

const moduleSkeleton = (
  <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
    {[1, 2, 3].map(card => (
      <Skeleton key={card} className="h-48 rounded-xl" />
    ))}
  </div>
);

export default function Home() {
  useCrumbs({label: 'Home'});
  const user = useCurrentUser();
  const modules = useModules();
  return (
    <div className="page">
      <header className="mb-10 space-y-2">
        <h1 className="text-[1.75rem] leading-tight font-semibold tracking-tight">
          {greeting()}, {user.name.split(' ')[0]}
        </h1>
        <p className="text-[0.9375rem] text-muted-foreground">
          Everything here runs on your own hardware.
        </p>
      </header>

      <section className="mb-(--space-section)">
        <AtAGlance />
      </section>

      <section>
        <SectionTitle title="Your modules" />
        <QueryView query={modules} skeleton={moduleSkeleton}>
          {list =>
            list.length === 0 ? (
              <EmptyState
                title="No modules yet"
                description="Modules add features to Bloom: chat, voice notes, search over your files. Install your first one."
                action={
                  <Button asChild>
                    <Link to="/modules?install" viewTransition>
                      <PlusIcon />
                      Install a module
                    </Link>
                  </Button>
                }
              />
            ) : (
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {list.map(module => (
                  <ModuleCard key={module.id} module={module} />
                ))}
                <Link
                  to="/modules?install"
                  viewTransition
                  className="flex min-h-48 flex-col items-center justify-center gap-3 rounded-xl border border-dashed text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                >
                  <PlusIcon className="size-5" />
                  Add a module
                </Link>
              </div>
            )
          }
        </QueryView>
      </section>
    </div>
  );
}
