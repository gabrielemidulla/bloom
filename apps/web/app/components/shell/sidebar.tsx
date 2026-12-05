import {
  BoxesIcon,
  LayoutGridIcon,
  PanelLeftIcon,
  PlugIcon,
  ScrollTextIcon,
  SearchIcon,
  SettingsIcon,
  SquarePenIcon,
  UsersIcon,
} from 'lucide-react';
import {Link, NavLink} from 'react-router';

import {Button, cn, Skeleton, Tooltip} from '@bloom/ui';
import {BloomIcon, BloomWordmark} from '~/components/brand';
import {isEnabled, ModuleStatus} from '~/components/module-bits';
import {ModuleIcon} from '~/components/module-icon';
import {UserMenu} from '~/components/shell/user-menu';
import {useCurrentUser, useModules} from '~/data/queries';
import type {Me, Module} from '~/data/types';

/** The pages people manage Bloom with, and who sees each. */
export const MANAGE = [
  {
    to: '/modules',
    label: 'Modules',
    icon: LayoutGridIcon,
    can: ['modules:read', 'modules:manage'],
  },
  {
    to: '/models',
    label: 'Models',
    icon: BoxesIcon,
    can: ['models:read', 'models:manage'],
  },
  {
    to: '/connectors',
    label: 'Connectors',
    icon: PlugIcon,
    can: ['connectors:use', 'connectors:manage'],
  },
  {to: '/people', label: 'People', icon: UsersIcon, can: ['users:manage']},
  {
    to: '/activity',
    label: 'Activity',
    icon: ScrollTextIcon,
    can: ['audit:read'],
  },
];

/** The pages in `MANAGE` this person may open. */
export function managePages(me: Me) {
  return MANAGE.filter(page =>
    page.can.some(permission => me.permissions.includes(permission)),
  );
}

/** Modules this person can open: enabled, with a page, and theirs to use. */
export function openableModules(me: Me, modules: Module[] | undefined) {
  return modules?.filter(
    module =>
      module.has_ui &&
      isEnabled(module) &&
      (me.modules === '*' || me.modules.includes(module.id)),
  );
}

const ROW =
  'flex h-9 w-full items-center gap-3 rounded-full px-3 text-muted-foreground transition-colors hover:bg-foreground/5 hover:text-foreground [&_svg]:size-4 [&_svg]:shrink-0';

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
          ROW,
          isActive &&
            'bg-background font-medium text-foreground shadow-xs hover:bg-background dark:bg-accent dark:hover:bg-accent',
          collapsed && 'w-9 justify-center px-0',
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

function Group({
  label,
  collapsed,
  children,
}: {
  label?: string;
  collapsed: boolean;
  children: React.ReactNode;
}) {
  return (
    <nav
      aria-label={label}
      className={cn('flex flex-col gap-0.5', collapsed && 'items-center')}
    >
      {label &&
        (collapsed ? (
          <span className="mx-auto my-2 h-px w-5 bg-border" />
        ) : (
          <p className="mt-2 mb-1 px-3 text-xs font-medium text-muted-foreground">
            {label}
          </p>
        ))}
      {children}
    </nav>
  );
}

const isMac = () =>
  typeof navigator !== 'undefined' &&
  /Mac|iP(hone|ad)/.test(navigator.platform);

function Sidebar({
  collapsed = false,
  onNavigate,
  onSearch,
  onToggle,
}: {
  collapsed?: boolean;
  onNavigate?: () => void;
  onSearch: () => void;
  /** Collapses the sidebar; absent in the phone's sheet. */
  onToggle?: () => void;
}) {
  const me = useCurrentUser();
  const modules = useModules();
  const apps = openableModules(me, modules.data);
  const assistant = apps?.find(module => module.id === 'chat');
  const others = apps?.filter(module => module !== assistant);
  const manage = managePages(me);
  const shared = {collapsed, onNavigate};

  return (
    <div
      className={cn(
        'flex h-full flex-col gap-4 px-3 py-3',
        collapsed && 'items-center px-2.5',
      )}
    >
      <div
        className={cn(
          'flex h-11 items-center justify-between',
          collapsed ? 'flex-col' : 'pl-2',
        )}
      >
        {collapsed ? (
          <Tooltip label="Expand sidebar" side="right">
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Expand sidebar"
              onClick={onToggle}
              className="group relative"
            >
              <BloomIcon className="size-5 transition-opacity group-hover:opacity-0" />
              <PanelLeftIcon className="absolute opacity-0 transition-opacity group-hover:opacity-100" />
            </Button>
          </Tooltip>
        ) : (
          <>
            <Link
              to="/"
              viewTransition
              onClick={onNavigate}
              aria-label="Bloom home"
              className="flex items-center gap-2.5 rounded-md"
            >
              <BloomIcon className="size-6" />
              <BloomWordmark className="h-3.5" />
            </Link>
            {onToggle && (
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="Collapse sidebar"
                onClick={onToggle}
                className="text-muted-foreground"
              >
                <PanelLeftIcon />
              </Button>
            )}
          </>
        )}
      </div>

      <Group collapsed={collapsed}>
        <NavItem
          to="/"
          end
          label="New chat"
          icon={<SquarePenIcon />}
          {...shared}
        />
        <button
          type="button"
          onClick={() => {
            onNavigate?.();
            onSearch();
          }}
          aria-label="Search"
          aria-keyshortcuts="Meta+K"
          className={cn(ROW, collapsed && 'w-9 justify-center px-0')}
        >
          <SearchIcon />
          {!collapsed && (
            <>
              <span className="flex-1 text-left">Search</span>
              <kbd className="rounded-sm border bg-background px-1.5 font-sans pointer-coarse:hidden text-[0.6875rem] text-muted-foreground">
                {isMac() ? '⌘K' : 'Ctrl K'}
              </kbd>
            </>
          )}
        </button>
      </Group>

      <div className="-mx-1 flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-1">
        <Group collapsed={collapsed}>
          {modules.isPending &&
            [1, 2, 3].map(row => (
              <Skeleton
                key={row}
                className={cn('h-9 rounded-full', collapsed && 'w-9')}
              />
            ))}
          {me.permissions.includes('modules:use') && (
            <NavItem
              to="/m/chat"
              label="Assistant"
              icon={<BloomIcon />}
              trailing={assistant && <ModuleStatus module={assistant} />}
              {...shared}
            />
          )}
          {others?.map(module => (
            <NavItem
              key={module.id}
              to={`/m/${module.id}`}
              label={module.name}
              icon={<ModuleIcon name={module.icon} />}
              trailing={<ModuleStatus module={module} />}
              {...shared}
            />
          ))}
        </Group>

        {manage.length > 0 && (
          <Group label="Manage" collapsed={collapsed}>
            {manage.map(page => (
              <NavItem
                key={page.to}
                to={page.to}
                label={page.label}
                icon={<page.icon />}
                {...shared}
              />
            ))}
          </Group>
        )}
      </div>

      <Group collapsed={collapsed}>
        <NavItem
          to="/settings"
          label="Settings"
          icon={<SettingsIcon />}
          {...shared}
        />
        <UserMenu collapsed={collapsed} />
      </Group>
    </div>
  );
}

export {Sidebar};
