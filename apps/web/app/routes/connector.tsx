import {
  CircleAlertIcon,
  ClockIcon,
  KeyRoundIcon,
  RefreshCwIcon,
  Trash2Icon,
  UsersIcon,
  WrenchIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, useNavigate, useParams} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  FormError,
  PasswordInput,
  RiskMark,
  Skeleton,
  Spinner,
  SubmitButton,
  Switch,
  useAdvanced,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {
  canChange,
  ConnectorLogo,
  ScopeChip,
} from '~/components/connectors/connector-bits';
import {CopyButton} from '~/components/settings/parts';
import {useCrumbs} from '~/components/shell/crumbs';
import {QueryView} from '~/components/states';
import {
  useConnectors,
  useCurrentUser,
  useDeleteConnector,
  useRefreshConnector,
  useUpdateConnector,
} from '~/data/queries';
import type {Connector} from '~/data/types';
import {formatRelative} from '~/lib/format';

function SecretDialog({
  connector,
  open,
  onOpenChange,
}: {
  connector: Connector;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateConnector({inlineError: true});
  const advanced = useAdvanced();

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const secret = String(new FormData(event.currentTarget).get('secret'));
    update.mutate(
      {id: connector.id, update: {secret}},
      {
        onSuccess: result => {
          onOpenChange(false);
          if (result.status === 'error') {
            toast.error('Saved, but the server didn’t answer', {
              description: advanced
                ? (result.error ?? undefined)
                : 'Check the address, then reconnect.',
            });
          } else {
            toast.success(secret ? 'Secret replaced' : 'Secret removed');
          }
        },
      },
    );
  }

  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (!next) update.reset();
      }}
    >
      <DialogContent className="max-w-md">
        <form onSubmit={submit} className="flex flex-col gap-6">
          <DialogHeader>
            <DialogTitle>Replace the secret</DialogTitle>
            <DialogDescription>
              Bloom never shows the old one. Leave it empty to remove it.
            </DialogDescription>
          </DialogHeader>
          <Field label="New secret">
            {id => (
              <PasswordInput
                id={id}
                name="secret"
                autoComplete="off"
                autoFocus
              />
            )}
          </Field>
          <FormError error={update.error} />
          <DialogFooter>
            <SubmitButton pending={update.isPending}>
              Save and reconnect
            </SubmitButton>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Meta({
  icon: Icon,
  label,
  children,
}: {
  icon: typeof ClockIcon;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <dt className="flex items-center gap-2 text-muted-foreground">
        <Icon aria-hidden className="size-4 stroke-[1.75]" />
        {label}
      </dt>
      <dd className="min-w-0 truncate text-right">{children}</dd>
    </div>
  );
}

function ConnectorPage({connector}: {connector: Connector}) {
  const me = useCurrentUser();
  const editable = canChange(connector, me);
  const update = useUpdateConnector();
  const refresh = useRefreshConnector();
  const remove = useDeleteConnector();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const [secretOpen, setSecretOpen] = useState(false);
  const advanced = useAdvanced();
  const read = connector.tools.filter(tool => tool.read).map(tool => tool.name);

  async function onRemove() {
    const confirmed = await confirm({
      title: `Remove ${connector.name}?`,
      message: 'Its tools and secret are removed for everyone who used it.',
      confirmLabel: 'Remove',
      destructive: true,
    });
    if (!confirmed) return;
    remove.mutate(connector.id, {
      onSuccess: () => {
        toast.success(`${connector.name} removed`);
        void navigate('/connectors', {replace: true});
      },
    });
  }

  function reconnect() {
    refresh.mutate(connector.id, {
      onSuccess: result =>
        result.status === 'ok'
          ? toast.success(`${connector.name} is connected`, {
              description: `${result.tools.length} tools`,
            })
          : toast.error(`Couldn’t connect to ${connector.name}`, {
              description: advanced
                ? (result.error ?? undefined)
                : 'Check the address, or try again later.',
            }),
    });
  }

  function markRead(name: string, on: boolean) {
    update.mutate({
      id: connector.id,
      update: {
        read_tools: on ? [...read, name] : read.filter(other => other !== name),
      },
    });
  }

  return (
    <div className="mx-auto grid w-full max-w-5xl gap-10 px-(--space-page) pt-(--space-page) pb-(--space-section) lg:grid-cols-[minmax(0,1fr)_17.5rem]">
      <div className="min-w-0">
        <header className="flex flex-wrap items-center gap-5">
          <ConnectorLogo url={connector.url} size={64} />
          <div className="min-w-0 flex-1 basis-60 space-y-1.5">
            <h1 className="truncate text-2xl font-semibold tracking-tight">
              {connector.name}
            </h1>
            <Advanced>
              <p className="flex min-w-0 items-center gap-1">
                <span className="truncate font-mono text-[0.8125rem] text-muted-foreground">
                  {connector.url}
                </span>
                <CopyButton
                  value={connector.url}
                  what="Address"
                  label={null}
                  className="border-0 shadow-none"
                />
              </p>
            </Advanced>
          </div>
          {editable && (
            <div className="flex items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                disabled={refresh.isPending}
                onClick={reconnect}
              >
                {refresh.isPending ? <Spinner /> : <RefreshCwIcon />}
                Reconnect
              </Button>
              <Switch
                checked={connector.enabled}
                aria-label="Offer its tools"
                onCheckedChange={enabled =>
                  update.mutate({id: connector.id, update: {enabled}})
                }
              />
            </div>
          )}
        </header>

        {connector.status === 'error' && (
          <div
            role="alert"
            className="mt-8 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl bg-destructive/8 px-4 py-3.5 motion-enter"
          >
            <CircleAlertIcon className="size-4 shrink-0 text-destructive" />
            <p className="min-w-0 flex-1 basis-56 break-words">
              <span className="font-medium">Bloom can’t connect to it.</span>{' '}
              <Advanced
                fallback={
                  <span className="text-muted-foreground">
                    Try again, or check that the server is up.
                  </span>
                }
              >
                <span className="block font-mono text-xs text-muted-foreground">
                  {connector.error}
                </span>
              </Advanced>
            </p>
            {editable && (
              <Button
                variant="secondary"
                size="sm"
                disabled={refresh.isPending}
                onClick={reconnect}
              >
                Try again
              </Button>
            )}
          </div>
        )}

        <section className="mt-10">
          <SectionLabel icon={<WrenchIcon />}>
            {connector.tools.length}{' '}
            {connector.tools.length === 1 ? 'tool' : 'tools'}
          </SectionLabel>
          {connector.tools.length === 0 ? (
            <EmptyState
              icon={<WrenchIcon />}
              title="No tools yet"
              description="Reconnect to list what the server offers."
            />
          ) : (
            <>
              <p className="mb-3 text-[0.8125rem] text-muted-foreground">
                Tools that only read run without asking. The rest ask first.
              </p>
              <ul className="divide-y border-y">
                {connector.tools.map(tool => (
                  <li key={tool.name}>
                    <label className="flex items-center gap-4 py-3.5">
                      <RiskMark risk={tool.read ? 'read' : 'write'} />
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-baseline gap-x-2">
                          <span className="truncate font-medium">
                            {tool.title}
                          </span>
                          <Advanced>
                            <code className="truncate font-mono text-xs text-muted-foreground">
                              {tool.name}
                            </code>
                          </Advanced>
                        </span>
                        <span className="block text-[0.8125rem] text-muted-foreground">
                          {tool.description}
                        </span>
                      </span>
                      <span className="flex items-center gap-2.5 text-[0.8125rem] text-muted-foreground">
                        <span className="max-sm:hidden">Only reads</span>
                        <Switch
                          checked={tool.read}
                          disabled={!editable || update.isPending}
                          aria-label={`${tool.title} only reads`}
                          onCheckedChange={on => markRead(tool.name, on)}
                        />
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      </div>

      <aside className="lg:sticky lg:top-(--space-page) lg:self-start">
        <dl className="divide-y border-y text-[0.8125rem]">
          <Meta icon={UsersIcon} label="Who can use it">
            <ScopeChip shared={connector.shared} />
          </Meta>
          <Meta icon={KeyRoundIcon} label="Secret">
            {connector.has_secret ? 'Set' : 'None'}
          </Meta>
          <Meta icon={ClockIcon} label="Last checked">
            {connector.refreshed_at
              ? formatRelative(connector.refreshed_at)
              : 'Never'}
          </Meta>
        </dl>
        {editable && (
          <div className="mt-4 flex flex-col gap-2">
            <Button
              variant="secondary"
              className="justify-start"
              onClick={() => setSecretOpen(true)}
            >
              <KeyRoundIcon />
              Replace secret
            </Button>
            <Button
              variant="destructive-ghost"
              className="justify-start"
              disabled={remove.isPending}
              onClick={onRemove}
            >
              <Trash2Icon />
              Remove
            </Button>
          </div>
        )}
      </aside>
      <SecretDialog
        connector={connector}
        open={secretOpen}
        onOpenChange={setSecretOpen}
      />
    </div>
  );
}

export default function ConnectorDetail() {
  const {id} = useParams();
  const connectors = useConnectors();
  const connector = connectors.data?.find(item => item.id === id);
  useCrumbs(
    {label: 'Connectors', to: '/connectors'},
    {label: connector?.name ?? ''},
  );
  return (
    <QueryView
      query={connectors}
      skeleton={
        <div className="mx-auto w-full max-w-5xl space-y-6 px-(--space-page) pt-(--space-page)">
          <Skeleton className="h-16 w-80 rounded-xl" />
          <Skeleton className="h-64 rounded-xl" />
        </div>
      }
    >
      {() =>
        connector ? (
          <ConnectorPage connector={connector} />
        ) : (
          <EmptyState
            className="mt-16"
            icon={<CircleAlertIcon />}
            title="No such connector"
            description="It was removed, or it isn’t yours to see."
            action={
              <Button variant="secondary" asChild>
                <Link to="/connectors">All connectors</Link>
              </Button>
            }
          />
        )
      }
    </QueryView>
  );
}
