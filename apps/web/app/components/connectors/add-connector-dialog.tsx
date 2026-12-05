import {CircleAlertIcon, GlobeIcon, PlugIcon, UserIcon} from 'lucide-react';
import {useState} from 'react';
import {toast} from 'sonner';

import {
  Advanced,
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  FormError,
  Input,
  PasswordInput,
  RiskMark,
  Spinner,
  Switch,
} from '@bloom/ui';
import {
  useCan,
  useCreateConnector,
  useDeleteConnector,
  useUpdateConnector,
} from '~/data/queries';
import {ApiError, type Connector} from '~/data/types';

import {ConnectorLogo, nameFromUrl} from './connector-bits';

function Steps({current}: {current: 1 | 2}) {
  return (
    <div
      className="flex gap-1.5"
      role="img"
      aria-label={`Step ${current} of 2`}
    >
      {[1, 2].map(step => (
        <span
          key={step}
          className={cn(
            'h-1 w-8 rounded-full transition-colors duration-(--duration-slow)',
            step <= current ? 'bg-primary' : 'bg-border',
          )}
        />
      ))}
    </div>
  );
}

/**
 * Why connecting failed, for people: a title and what to do. `raw` is what
 * the server or the network said, for Advanced.
 */
function failure(
  error: unknown,
  name: string,
): {title: string; detail: string; raw?: string; field?: 'name' | 'secret'} {
  if (error instanceof ApiError) {
    const {code, detail, title, status} = error.problem;
    if (code === 'connector_secret_rejected') {
      return {
        title: 'The secret was refused',
        detail: 'Check it, or add one if the server needs it.',
        raw: detail,
        field: 'secret',
      };
    }
    if (code === 'connector_name_taken') {
      return {
        title: 'That name is taken',
        detail: detail ?? title,
        field: 'name',
      };
    }
    if (code === 'connector_address') {
      return {
        title: `Couldn’t reach ${name}`,
        detail: 'Check the address.',
        raw: detail,
      };
    }
    if (code === 'permission_denied') {
      return {
        title: 'You can’t add connectors for everyone',
        detail: 'Choose “Just me”, or ask someone who manages connectors.',
      };
    }
    return {title: 'Not added', detail: detail ?? title, raw: `HTTP ${status}`};
  }
  const message = error instanceof Error ? error.message : String(error);
  return {
    title: `Couldn’t reach ${name}`,
    detail: 'Check the address.',
    raw: message || undefined,
  };
}

/** What the server or the network said about a failure, in Advanced. */
function RawError({raw}: {raw?: string}) {
  if (!raw) return null;
  return (
    <Advanced>
      <span className="mt-1 block font-mono text-xs break-words text-muted-foreground">
        {raw}
      </span>
    </Advanced>
  );
}

function ConnectStep({
  onConnected,
}: {
  onConnected: (connector: Connector) => void;
}) {
  const manage = useCan('connectors:manage');
  const create = useCreateConnector();
  const remove = useDeleteConnector();
  const [url, setUrl] = useState('');
  const [name, setName] = useState<string>();
  const [shared, setShared] = useState(manage);
  const [problem, setProblem] = useState<ReturnType<typeof failure>>();
  const shownName = name ?? nameFromUrl(url);
  const pending = create.isPending || remove.isPending;

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const secret = String(new FormData(event.currentTarget).get('secret'));
    setProblem(undefined);
    let connector: Connector;
    try {
      connector = await create.mutateAsync({
        name: shownName,
        url: url.trim(),
        secret: secret || null,
        shared,
      });
    } catch (error) {
      setProblem(failure(error, shownName));
      return;
    }
    if (connector.status === 'error') {
      // Core keeps a connector it could not reach; this one never worked.
      await remove.mutateAsync(connector.id).catch(() => {});
      setProblem(failure(new Error(connector.error ?? ''), shownName));
      return;
    }
    onConnected(connector);
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-6">
      <DialogHeader>
        <Steps current={1} />
        <DialogTitle className="mt-3">Add a connector</DialogTitle>
        <DialogDescription>
          Give the assistant the tools of an MCP server.
        </DialogDescription>
      </DialogHeader>
      <Field
        label="Address"
        hint={
          <Advanced fallback="Usually ends in /mcp.">
            Streamable HTTP, usually ending in /mcp.
          </Advanced>
        }
      >
        {id => (
          <Input
            id={id}
            type="url"
            required
            autoFocus
            placeholder="https://example.com/mcp"
            value={url}
            onChange={event => setUrl(event.target.value)}
            className="font-mono text-[0.8125rem]"
          />
        )}
      </Field>
      <Field
        label="Name"
        hint={
          problem?.field === 'name' ? (
            <span className="text-destructive">{problem.detail}</span>
          ) : (
            'Lowercase letters, digits and dashes.'
          )
        }
      >
        {id => (
          <Input
            id={id}
            required
            pattern="[a-z][a-z0-9\-]*"
            maxLength={40}
            placeholder="notes"
            value={shownName}
            aria-invalid={problem?.field === 'name'}
            onChange={event =>
              setName(
                event.target.value.toLowerCase().replace(/[^a-z0-9-]/g, '-'),
              )
            }
          />
        )}
      </Field>
      <Field
        label="Secret"
        hint={
          problem?.field === 'secret' ? (
            <span role="alert">
              <span className="text-destructive">
                {problem.title}. {problem.detail}
              </span>
              <RawError raw={problem.raw} />
            </span>
          ) : (
            <Advanced fallback="Optional. Stored encrypted.">
              Optional. Sent as a Bearer token, stored encrypted.
            </Advanced>
          )
        }
      >
        {id => (
          <PasswordInput
            id={id}
            name="secret"
            autoComplete="off"
            placeholder="None"
            aria-invalid={problem?.field === 'secret'}
          />
        )}
      </Field>
      {manage && (
        <fieldset className="space-y-2">
          <legend className="mb-2 text-sm font-medium">Who can use it</legend>
          <div className="grid grid-cols-2 gap-2">
            {[
              {value: true, label: 'Everyone', icon: GlobeIcon},
              {value: false, label: 'Just me', icon: UserIcon},
            ].map(option => (
              <label
                key={option.label}
                className={cn(
                  'flex h-11 cursor-pointer items-center gap-2.5 rounded-lg border px-3.5 text-muted-foreground transition-[color,border-color] duration-(--duration-fast) ease-out has-focus-visible:outline-2 has-focus-visible:outline-ring [&_svg]:size-4',
                  shared === option.value &&
                    'border-foreground font-medium text-foreground',
                )}
              >
                <input
                  type="radio"
                  name="scope"
                  className="sr-only"
                  checked={shared === option.value}
                  onChange={() => setShared(option.value)}
                />
                <option.icon aria-hidden />
                {option.label}
              </label>
            ))}
          </div>
        </fieldset>
      )}
      {problem && !problem.field && (
        <div
          role="alert"
          className="flex gap-3 rounded-xl bg-destructive/10 px-4 py-3 text-destructive motion-enter"
        >
          <CircleAlertIcon className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 break-words">
            <p className="font-medium">{problem.title}</p>
            <p className="text-[0.8125rem] opacity-90">{problem.detail}</p>
            <RawError raw={problem.raw} />
          </div>
        </div>
      )}
      <DialogFooter>
        <Button type="submit" disabled={pending || !url || !shownName}>
          {pending ? <Spinner /> : <PlugIcon />}
          {pending ? 'Connecting' : 'Connect'}
        </Button>
      </DialogFooter>
    </form>
  );
}

function ToolsStep({
  connector,
  onDone,
}: {
  connector: Connector;
  onDone: () => void;
}) {
  const update = useUpdateConnector({inlineError: true});
  const [read, setRead] = useState<string[]>([]);
  const tools = connector.tools;
  const all = tools.length > 0 && read.length === tools.length;

  function finish() {
    const done = () => {
      toast.success(`${connector.name} added`, {
        description: `${tools.length} ${tools.length === 1 ? 'tool' : 'tools'} for the assistant`,
      });
      onDone();
    };
    if (!read.length) return done();
    update.mutate(
      {id: connector.id, update: {read_tools: read}},
      {onSuccess: done},
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <DialogHeader>
        <Steps current={2} />
        <div className="mt-3 flex items-center gap-3.5">
          <ConnectorLogo url={connector.url} />
          <div className="min-w-0">
            <DialogTitle className="truncate">{connector.name}</DialogTitle>
            <DialogDescription>
              Found {tools.length} {tools.length === 1 ? 'tool' : 'tools'}
            </DialogDescription>
          </div>
        </div>
      </DialogHeader>
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-4">
          <p className="text-[0.8125rem] text-muted-foreground">
            Mark the ones that only read: they run without asking.
          </p>
          <Button
            variant="ghost"
            size="sm"
            disabled={!tools.length}
            onClick={() => setRead(all ? [] : tools.map(tool => tool.name))}
          >
            {all ? 'Clear' : 'All read'}
          </Button>
        </div>
        <ul className="-mx-2 max-h-80 divide-y overflow-y-auto rounded-xl border">
          {tools.map(tool => {
            const on = read.includes(tool.name);
            return (
              <li key={tool.name}>
                <label className="flex cursor-pointer items-center gap-3 px-4 py-3">
                  <RiskMark risk={on ? 'read' : 'write'} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">
                      {tool.title}
                    </span>
                    {tool.description && (
                      <span className="block truncate text-[0.8125rem] text-muted-foreground">
                        {tool.description}
                      </span>
                    )}
                    <Advanced>
                      <code className="block truncate font-mono text-xs text-muted-foreground">
                        {tool.name}
                      </code>
                    </Advanced>
                  </span>
                  <Switch
                    checked={on}
                    aria-label={`${tool.title} only reads`}
                    onCheckedChange={value =>
                      setRead(
                        value
                          ? [...read, tool.name]
                          : read.filter(name => name !== tool.name),
                      )
                    }
                  />
                </label>
              </li>
            );
          })}
        </ul>
      </div>
      <FormError error={update.error} />
      <DialogFooter>
        <Button disabled={update.isPending} onClick={finish}>
          {update.isPending && <Spinner />}
          {tools.length
            ? `Add ${tools.length} ${tools.length === 1 ? 'tool' : 'tools'}`
            : 'Done'}
        </Button>
      </DialogFooter>
    </div>
  );
}

/** Connect to an MCP server, then say which of its tools only read. */
export function AddConnectorDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [connector, setConnector] = useState<Connector>();
  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (!next) setConnector(undefined);
      }}
    >
      <DialogContent className="max-w-lg">
        {connector ? (
          <ToolsStep
            key={connector.id}
            connector={connector}
            onDone={() => {
              onOpenChange(false);
              setConnector(undefined);
            }}
          />
        ) : (
          <ConnectStep onConnected={setConnector} />
        )}
      </DialogContent>
    </Dialog>
  );
}
