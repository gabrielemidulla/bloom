import {BoxesIcon, HouseIcon, LayoutGridIcon, SettingsIcon} from 'lucide-react';
import {Link, NavLink} from 'react-router';

import {BloomIcon, BloomWordmark} from '~/components/brand';
import {isEnabled} from '~/components/module-bits';
import {ModuleIcon} from '~/components/module-icon';
import {UserMenu} from '~/components/shell/user-menu';
import {Skeleton} from '~/components/ui/skeleton';
import {Tooltip} from '~/components/ui/tooltip';
import {useModules} from '~/data/queries';
import type {Module} from '~/data/types';
import {cn} from '~/lib/utils';

function NavItem({
  to,
  label,
  icon,
  collapsed,
  end,
  trailing,
  onNavigate,
}: {
  to: string;
  label: string;
  icon: React.ReactNode;
  collapsed: boolean;
  end?: boolean;
  trailing?: React.ReactNode;
  onNavigate?: () => void;
}) {
  return (
    <NavLink
      to={to}
      end={end}
      viewTransition
      onClick={onNavigate}
      aria-label={collapsed ? label : undefined}
      className={({isActive}) =>
        cn(
          'flex h-9 items-center gap-3 rounded-md px-2.5 text-muted-foreground transition-colors hover:bg-foreground/5 hover:text-foreground [&_svg]:size-4 [&_svg]:shrink-0',
          isActive &&
            'bg-background font-medium text-foreground shadow-xs hover:bg-background dark:bg-accent dark:hover:bg-accent',
          collapsed && 'w-9 px-0',
        )
      }
    >
      {collapsed ? (
        // The tooltip sits inside the link: NavLink's className is a
        // function, which a tooltip trigger wrapped around it cannot merge.
        <Tooltip label={label} side="right">
          <span className="flex size-full items-center justify-center">
            {icon}
          </span>
        </Tooltip>
      ) : (
        <>
          {icon}
          <span className="flex-1 truncate">{label}</span>
          {trailing}
        </>
      )}
    </NavLink>
  );
}

function StateDot({module}: {module: Module}) {
  if (module.status === 'running' || module.status === 'starting') {
    return <span className="size-1.5 rounded-full bg-success" />;
  }
  if (module.status === 'downloading') {
    return (
      <span className="size-1.5 animate-pulse rounded-full bg-muted-foreground" />
    );
  }
  if (module.status === 'crashed') {
    return <span className="size-1.5 rounded-full bg-warning" />;
  }
  if (module.status === 'failed') {
    return <span className="size-1.5 rounded-full bg-destructive" />;
  }
  return null;
}

function Sidebar({
  collapsed = false,
  onNavigate,
}: {
  collapsed?: boolean;
  onNavigate?: () => void;
}) {
  const modules = useModules();
  const enabled = modules.data?.filter(
    module => module.has_ui && isEnabled(module),
  );
  const shared = {collapsed, onNavigate};
  return (
    <div
      className={cn('flex h-full flex-col p-3', collapsed && 'items-center')}
    >
      <Link
        to="/"
        viewTransition
        onClick={onNavigate}
        aria-label="Bloom home"
        className="mb-5 flex h-11 items-center gap-2.5 rounded-md px-2.5"
      >
        <BloomIcon className="size-6" />
        {!collapsed && <BloomWordmark className="h-3.5" />}
      </Link>

      <nav className="flex flex-col gap-1">
        <NavItem to="/" end label="Home" icon={<HouseIcon />} {...shared} />
        <NavItem
          to="/modules"
          label="Modules"
          icon={<LayoutGridIcon />}
          {...shared}
        />
        <NavItem to="/models" label="Models" icon={<BoxesIcon />} {...shared} />
      </nav>

      <nav className="mt-7 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto">
        {!collapsed && (
          <p className="mb-1 px-2.5 text-xs font-medium text-muted-foreground">
            Your modules
          </p>
        )}
        {modules.isPending &&
          [1, 2, 3].map(row => <Skeleton key={row} className="h-9" />)}
        {enabled?.map(module => (
          <NavItem
            key={module.id}
            to={`/m/${module.id}`}
            label={module.name}
            icon={<ModuleIcon name={module.icon} />}
            trailing={<StateDot module={module} />}
            {...shared}
          />
        ))}
        {enabled?.length === 0 && !collapsed && (
          <p className="px-2.5 py-2 text-muted-foreground">None enabled yet.</p>
        )}
      </nav>

      <div
        className={cn('flex flex-col gap-1 pt-3', collapsed && 'items-center')}
      >
        <NavItem
          to="/settings"
          label="Settings"
          icon={<SettingsIcon />}
          {...shared}
        />
        <UserMenu collapsed={collapsed} />
      </div>
    </div>
  );
}

export {Sidebar};
