import {
  CableIcon,
  ChevronRightIcon,
  GlobeIcon,
  PlusIcon,
  UserIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, Navigate, useSearchParams} from 'react-router';

import {BrandLogo, Button, cn, Skeleton, Switch, Tooltip} from '@bloom/ui';
import {EmptyState} from '@bloom/ui/page';
import {AddConnectorDialog} from '~/components/connectors/add-connector-dialog';
import {
  canChange,
  ConnectorLogo,
  hostOf,
  ScopeChip,
  toolSummary,
} from '~/components/connectors/connector-bits';
import {TopBarActions, useCrumbs} from '~/components/shell/crumbs';
import {QueryView} from '~/components/states';
import {
  useCan,
  useConnectors,
  useCurrentUser,
  useUpdateConnector,
} from '~/data/queries';
import type {Connector} from '~/data/types';

const FILTERS = [
  {id: 'all', label: 'All', icon: CableIcon},
  {id: 'everyone', label: 'Everyone', icon: GlobeIcon},
  {id: 'me', label: 'Just me', icon: UserIcon},
] as const;

function ConnectorRow({connector}: {connector: Connector}) {
  const me = useCurrentUser();
  const update = useUpdateConnector();
  const editable = canChange(connector, me);
  return (
    <li className="group relative flex items-center gap-4 py-3.5 motion-enter">
      <ConnectorLogo url={connector.url} />
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-2">
          <Link
            to={`/connectors/${connector.id}`}
            className="truncate font-medium after:absolute after:inset-0 after:rounded-lg"
          >
            {connector.name}
          </Link>
          {connector.status === 'error' && (
            <span className="flex shrink-0 items-center gap-1.5 text-xs text-destructive">
              <span className="size-1.5 rounded-full bg-destructive" />
              Can’t connect
            </span>
          )}
          {!connector.enabled && (
            <span className="shrink-0 text-xs text-muted-foreground">Off</span>
          )}
        </p>
        <p className="flex min-w-0 items-center gap-2 text-[0.8125rem] text-muted-foreground">
          <span className="truncate font-mono text-xs">
            {hostOf(connector.url)}
          </span>
          <span aria-hidden className="max-sm:hidden">
            ·
          </span>
          <span className="shrink-0 max-sm:hidden">
            {toolSummary(connector)}
          </span>
        </p>
      </div>
      <ScopeChip shared={connector.shared} className="max-md:hidden" />
      {editable && (
        <Tooltip label={connector.enabled ? 'Turn off' : 'Turn on'}>
          <span className="relative z-10 flex">
            <Switch
              checked={connector.enabled}
              disabled={update.isPending}
              aria-label={`Offer ${connector.name}’s tools`}
              onCheckedChange={enabled =>
                update.mutate({id: connector.id, update: {enabled}})
              }
            />
          </span>
        </Tooltip>
      )}
      <ChevronRightIcon
        aria-hidden
        className="size-4 shrink-0 text-muted-foreground transition-transform duration-(--duration-fast) ease-out group-hover:translate-x-0.5"
      />
    </li>
  );
}

export default function Connectors() {
  useCrumbs({label: 'Connectors'});
  const allowed = useCan('connectors:use');
  const connectors = useConnectors();
  const [params, setParams] = useSearchParams();
  const [adding, setAdding] = useState(params.get('add') === '1');
  if (!allowed) return <Navigate to="/" replace />;
  const filter = params.get('show') ?? 'all';

  const add = (
    <Button size="sm" onClick={() => setAdding(true)}>
      <PlusIcon />
      <span className="max-sm:sr-only">Add connector</span>
    </Button>
  );

  return (
    <div className="page">
      <TopBarActions>
        <Tooltip label="Use Bloom from your tools">
          <Button
            asChild
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground"
          >
            <Link
              to="/settings?tab=tools"
              aria-label="Use Bloom from your tools"
            >
              <CableIcon />
            </Link>
          </Button>
        </Tooltip>
        {add}
      </TopBarActions>
      <div
        role="radiogroup"
        aria-label="Show"
        className="mb-5 inline-flex h-9 rounded-full bg-muted p-0.5"
      >
        {FILTERS.map(option => (
          <button
            key={option.id}
            type="button"
            role="radio"
            aria-checked={filter === option.id}
            onClick={() =>
              setParams(option.id === 'all' ? {} : {show: option.id}, {
                replace: true,
              })
            }
            className={cn(
              'flex items-center gap-1.5 rounded-full px-3.5 text-[0.8125rem] font-medium text-muted-foreground transition-[color,background-color] duration-(--duration-fast) ease-out hover:text-foreground [&_svg]:size-3.5',
              filter === option.id &&
                'bg-background text-foreground shadow-xs dark:bg-accent',
            )}
          >
            <option.icon aria-hidden />
            {option.label}
          </button>
        ))}
      </div>
      <QueryView
        query={connectors}
        skeleton={
          <ul className="divide-y border-y">
            {[0, 1, 2].map(i => (
              <li key={i} className="flex items-center gap-4 py-3.5">
                <Skeleton className="size-9 rounded-md" />
                <Skeleton className="h-9 flex-1" />
              </li>
            ))}
          </ul>
        }
      >
        {list => {
          const shown = list.filter(connector =>
            filter === 'everyone'
              ? connector.shared
              : filter === 'me'
                ? !connector.shared
                : true,
          );
          if (!list.length) {
            return (
              <EmptyState
                icon={
                  <BrandLogo
                    name="mcp"
                    size={20}
                    className="border-0 bg-transparent p-0"
                  />
                }
                title="No connectors"
                description="Give the assistant tools from any MCP server."
                action={
                  <Button onClick={() => setAdding(true)}>
                    <PlusIcon />
                    Add connector
                  </Button>
                }
              />
            );
          }
          if (!shown.length) {
            return (
              <EmptyState
                icon={<CableIcon />}
                title={
                  filter === 'me' ? 'None just for you' : 'None for everyone'
                }
                description={
                  filter === 'me'
                    ? 'Connectors you add for yourself show here.'
                    : 'Shared connectors show here.'
                }
              />
            );
          }
          return (
            <ul className="divide-y border-y">
              {shown.map(connector => (
                <ConnectorRow key={connector.id} connector={connector} />
              ))}
            </ul>
          );
        }}
      </QueryView>
      <AddConnectorDialog open={adding} onOpenChange={setAdding} />
    </div>
  );
}
