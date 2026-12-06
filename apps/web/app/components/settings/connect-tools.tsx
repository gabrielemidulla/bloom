import {
  CableIcon,
  CheckIcon,
  KeyRoundIcon,
  PlugZapIcon,
  TriangleAlertIcon,
} from 'lucide-react';
import {useState} from 'react';

import {
  Advanced,
  BrandLogo,
  brandLabel,
  Button,
  DialogDescription,
  DialogTitle,
  FormError,
  Label,
  Skeleton,
  Spinner,
  Switch,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {QueryView} from '~/components/states';
import {
  useCreateToken,
  useRevokeToken,
  useSystemInfo,
  useTokens,
} from '~/data/queries';
import type {AccessToken} from '~/data/types';
import {formatDate, formatRelative} from '~/lib/format';

import {clientOf, CLIENTS, NO_TOKEN, snippetsFor, type Client} from './clients';
import {CopyButton, CopyField, IconTile, SidePanel} from './parts';

/** The address other tools reach Bloom at, as they see it. */
function useBase(): string {
  const system = useSystemInfo();
  return (system.data?.public_url ?? location.origin).replace(/\/$/, '');
}

/** The most recently used token of a client, if it ever called in. */
function lastUsedBy(client: Client, tokens: AccessToken[]) {
  return tokens
    .filter(
      token =>
        token.last_used_at &&
        clientOf(token.name, token.client_name) === client,
    )
    .sort((a, b) => (b.last_used_at ?? '').localeCompare(a.last_used_at ?? ''))
    .at(0);
}

function Step({
  n,
  title,
  children,
}: {
  n: number;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="grid grid-cols-[1.5rem_minmax(0,1fr)] gap-x-3 gap-y-3">
      <span className="flex size-6 items-center justify-center rounded-full bg-foreground text-xs font-semibold text-background tabular-nums">
        {n}
      </span>
      <h3 className="self-center font-medium">{title}</h3>
      <div className="col-start-2 space-y-3">{children}</div>
    </section>
  );
}

function Code({
  code,
  where,
  what,
}: {
  code: string;
  where: string;
  what: string;
}) {
  return (
    <div className="overflow-hidden rounded-xl border bg-muted/50">
      <div className="flex items-center justify-between gap-2 border-b py-1 pr-1 pl-3.5">
        <span className="truncate font-mono text-xs text-muted-foreground">
          {where}
        </span>
        <CopyButton
          value={code}
          what={what}
          label={null}
          className="border-0 bg-transparent shadow-none"
        />
      </div>
      <pre className="px-3.5 py-3 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap">
        {code}
      </pre>
    </div>
  );
}

function ConnectSheet({
  client,
  onClose,
}: {
  client?: Client;
  onClose: () => void;
}) {
  const base = useBase();
  const create = useCreateToken();
  const [write, setWrite] = useState(false);
  const [testing, setTesting] = useState(false);
  const tokens = useTokens(testing);
  const made = create.data;
  const fresh = made
    ? tokens.data?.find(token => token.id === made.access_token.id)
    : undefined;
  const connected = Boolean(fresh?.last_used_at);
  const label = client ? brandLabel(client) : '';

  function close() {
    create.reset();
    setWrite(false);
    setTesting(false);
    onClose();
  }

  return (
    <SidePanel
      open={client !== undefined}
      onOpenChange={open => !open && close()}
    >
      {client && (
        <div className="flex flex-col gap-8 p-6">
          <div className="flex items-center gap-4 pr-8">
            <BrandLogo name={client} />
            <div className="min-w-0 space-y-0.5">
              <DialogTitle className="text-lg font-semibold tracking-tight">
                Connect {label}
              </DialogTitle>
              <DialogDescription>
                Bloom’s tools, inside {label}, over MCP.
              </DialogDescription>
            </div>
          </div>
          <Step n={1} title="Create a token">
            {made ? (
              <>
                <CopyField value={made.token} what="Token" />
                <p className="flex items-center gap-2 text-caption text-muted-foreground">
                  <TriangleAlertIcon className="size-3.5 shrink-0" />
                  Shown once. It’s already in the config below.
                </p>
              </>
            ) : (
              <>
                <div className="flex items-start justify-between gap-4 rounded-xl border p-3.5">
                  <div className="space-y-0.5">
                    <Label htmlFor="allow-write">Let it change things</Label>
                    <p className="text-caption text-muted-foreground">
                      Each change still waits for you in Activity.
                    </p>
                  </div>
                  <Switch
                    id="allow-write"
                    checked={write}
                    onCheckedChange={setWrite}
                  />
                </div>
                <FormError error={create.error} />
                <Button
                  disabled={create.isPending}
                  onClick={() =>
                    create.mutate({name: label, allow_write: write})
                  }
                >
                  {create.isPending ? <Spinner /> : <KeyRoundIcon />}
                  Create token
                </Button>
              </>
            )}
          </Step>
          <Step n={2} title="Add Bloom">
            {snippetsFor(client, `${base}/mcp`, made?.token ?? NO_TOKEN).map(
              snippet => (
                <Code key={snippet.where} {...snippet} />
              ),
            )}
          </Step>
          <Step n={3} title="Check it works">
            {connected && fresh?.last_used_at ? (
              <p className="flex items-center gap-2 font-medium motion-enter">
                <span className="flex size-6 items-center justify-center rounded-full bg-success/15 text-success">
                  <CheckIcon className="size-3.5" />
                </span>
                Connected · {formatRelative(fresh.last_used_at)}
              </p>
            ) : testing ? (
              <p className="flex items-center gap-2 text-muted-foreground">
                <Spinner />
                Waiting for {label} to call in. Ask it to list Bloom’s tools.
              </p>
            ) : (
              <Button
                variant="secondary"
                disabled={!made}
                onClick={() => setTesting(true)}
              >
                <PlugZapIcon />
                Test connection
              </Button>
            )}
          </Step>
        </div>
      )}
    </SidePanel>
  );
}

function ClientCard({
  client,
  last,
  onConnect,
}: {
  client: Client;
  last?: AccessToken;
  onConnect: () => void;
}) {
  return (
    <li className="flex items-center gap-4 rounded-2xl border bg-card p-4 sm:flex-col sm:items-start sm:p-5">
      <BrandLogo name={client} size={64} />
      <div className="min-w-0 flex-1 space-y-0.5">
        <p className="font-medium">{brandLabel(client)}</p>
        <p className="flex items-center gap-1.5 text-caption text-muted-foreground">
          {last?.last_used_at ? (
            <>
              <CheckIcon className="size-3.5 text-success" />
              Used {formatRelative(last.last_used_at)}
            </>
          ) : (
            'Not connected'
          )}
        </p>
      </div>
      <Button size="sm" variant="secondary" onClick={onConnect}>
        Connect
      </Button>
    </li>
  );
}

function TokenRow({token}: {token: AccessToken}) {
  const confirm = useConfirm();
  const revoke = useRevokeToken();
  const client = clientOf(token.name, token.client_name);

  async function onRevoke() {
    const confirmed = await confirm({
      title: `Revoke ${token.name}?`,
      message: 'Whatever uses it loses access at once.',
      confirmLabel: 'Revoke',
      destructive: true,
    });
    if (confirmed) revoke.mutate(token.id);
  }

  return (
    <li className="flex items-center gap-4 py-3.5">
      {client ? <BrandLogo name={client} /> : <IconTile icon={KeyRoundIcon} />}
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-2">
          <span className="truncate font-medium">{token.name}</span>
          {token.allow_write && (
            <span className="shrink-0 rounded-full border px-2 text-xs text-muted-foreground">
              Can change things
            </span>
          )}
        </p>
        <p className="text-caption text-muted-foreground sm:truncate">
          Created {formatDate(token.created_at)} ·{' '}
          {token.last_used_at
            ? `last used ${formatRelative(token.last_used_at)}`
            : 'never used'}
          {token.client_name && ` · ${token.client_name}`}
        </p>
      </div>
      <Button
        variant="ghost"
        size="sm"
        disabled={revoke.isPending}
        onClick={onRevoke}
      >
        Revoke
      </Button>
    </li>
  );
}

/** How to use Bloom from other tools: MCP for its tools, OpenAI for models. */
export function ConnectTools() {
  const base = useBase();
  const tokens = useTokens();
  const [connecting, setConnecting] = useState<Client>();
  const list = tokens.data ?? [];

  return (
    <div className="space-y-10">
      <section>
        <SectionLabel icon={<CableIcon />}>
          Use Bloom from your tools
        </SectionLabel>
        <p className="mb-5 -mt-1 text-muted-foreground">
          <Advanced fallback="Ask Bloom, and use its models, from the apps you already use.">
            Bloom speaks MCP and the OpenAI API.
          </Advanced>
        </p>
        <ul className="grid gap-3 sm:grid-cols-3">
          {CLIENTS.map(client => (
            <ClientCard
              key={client}
              client={client}
              last={lastUsedBy(client, list)}
              onConnect={() => setConnecting(client)}
            />
          ))}
        </ul>
        <Advanced>
          <ul className="mt-6 divide-y border-y">
            <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-4">
              <BrandLogo name="mcp" />
              <div className="min-w-0 flex-1 basis-40">
                <p className="font-medium">MCP endpoint</p>
                <p className="text-caption text-muted-foreground">
                  Streamable HTTP, with a token as Bearer.
                </p>
              </div>
              <CopyField
                value={`${base}/mcp`}
                what="MCP address"
                className="w-full sm:w-auto sm:min-w-72"
              />
            </li>
            <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-4">
              <BrandLogo name="openai" />
              <div className="min-w-0 flex-1 basis-40">
                <p className="font-medium">OpenAI-compatible API</p>
                <p className="text-caption text-muted-foreground">
                  Name a model role as the model.
                </p>
              </div>
              <CopyField
                value={`${base}/api/v1/inference/v1`}
                what="API address"
                className="w-full sm:w-auto sm:min-w-72"
              />
            </li>
          </ul>
        </Advanced>
      </section>
      <section>
        <SectionLabel icon={<KeyRoundIcon />}>Tokens</SectionLabel>
        <QueryView
          query={tokens}
          skeleton={<Skeleton className="h-32 rounded-xl" />}
        >
          {items =>
            items.length ? (
              <ul className="divide-y border-y">
                {items.map(token => (
                  <TokenRow key={token.id} token={token} />
                ))}
              </ul>
            ) : (
              <EmptyState
                icon={<KeyRoundIcon />}
                title="No tokens"
                description="Connect a tool above to make one."
              />
            )
          }
        </QueryView>
      </section>
      <ConnectSheet
        client={connecting}
        onClose={() => setConnecting(undefined)}
      />
    </div>
  );
}
