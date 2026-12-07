import {
  BracesIcon,
  BrainIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  CloudIcon,
  EyeIcon,
  PlugIcon,
  PlusIcon,
  SearchIcon,
  WrenchIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, useNavigate} from 'react-router';
import {toast} from 'sonner';

import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  Form,
  FormError,
  Input,
  ModelMark,
  PasswordInput,
  Skeleton,
  Spinner,
  Switch,
  Tooltip,
} from '@bloom/ui';
import {EmptyState} from '@bloom/ui/page';
import {QueryView} from '~/components/states';
import {
  useCan,
  useCreateProvider,
  useProviders,
  useSetProviderModels,
} from '~/data/queries';
import {
  ApiError,
  type Provider,
  type ProviderIn,
  type RemoteModel,
} from '~/data/types';

import {UsedBy} from './parts';

type Kind = ProviderIn['kind'];

/** The kinds people pick from, with the mark each may show. */
const KINDS: Array<{kind: Kind; name: string; logo: string; hint: string}> = [
  {kind: 'openai', name: 'OpenAI', logo: 'openai', hint: 'GPT'},
  {kind: 'gemini', name: 'Gemini', logo: 'gemini', hint: 'Google'},
  {kind: 'anthropic', name: 'Claude', logo: 'anthropic', hint: 'Anthropic'},
  {
    kind: 'openrouter',
    name: 'OpenRouter',
    logo: 'openrouter',
    hint: 'Many makers',
  },
  {
    kind: 'openai_compatible',
    name: 'Your server',
    logo: 'cloud',
    hint: 'Any address',
  },
  {kind: 'bloom', name: 'Bloom worker', logo: 'cloud', hint: 'Pictures'},
];

/** What the address field says for a kind people type an address for. */
const ADDRESSES: Partial<
  Record<Kind, {label: string; hint: string; placeholder: string}>
> = {
  openai_compatible: {
    label: 'Base URL',
    hint: 'Up to and including /v1. https, or http on this network.',
    placeholder: 'https://api.runpod.ai/v2/…/openai/v1',
  },
  bloom: {
    label: 'Address',
    hint: 'Where its model manager answers. https, or http on this network.',
    placeholder: 'https://gpu.example.com:4101',
  },
};

/** Features a person may declare for a cloud model, in the order shown. */
export const REMOTE_FEATURES = [
  {id: 'tools', short: 'Tools', label: 'Uses tools', icon: WrenchIcon},
  {
    id: 'reasoning',
    short: 'Thinking',
    label: 'Reasons step by step',
    icon: BrainIcon,
  },
  {id: 'vision', short: 'Vision', label: 'Reads images', icon: EyeIcon},
  {
    id: 'json_schema',
    short: 'JSON',
    label: 'Structured output',
    icon: BracesIcon,
  },
] as const;

/** The shape `PUT /providers/{id}/models` takes of a model. */
export const modelIn = (model: RemoteModel) => ({
  model: model.model,
  name: model.name,
  features: model.features.filter(feature =>
    REMOTE_FEATURES.some(known => known.id === feature),
  ) as Array<(typeof REMOTE_FEATURES)[number]['id']>,
  context: model.context,
});

/** What a provider's secret is called: a Bloom worker's is its token. */
export function secretOf(kind: Kind): 'key' | 'token' {
  return kind === 'bloom' ? 'token' : 'key';
}

/** Why a provider could not be reached, for people, and which field. */
export function providerFailure(
  error: unknown,
  name: string,
  kind: Kind,
): {title: string; detail: string; field?: 'key' | 'url'} {
  if (!(error instanceof ApiError)) {
    return {title: 'Not added', detail: String(error)};
  }
  const {code, detail, title} = error.problem;
  const said = detail ?? title;
  const secret = secretOf(kind);
  switch (code) {
    case 'provider_key_rejected':
      return {
        title: `${name} refused the ${secret}`,
        detail:
          kind === 'bloom'
            ? 'Enter the worker’s BLOOM_MODELS_TOKEN, copied whole.'
            : 'Check that it was copied whole and is still active.',
        field: 'key',
      };
    case 'provider_key_required':
      // A saved key is only sent to the address it was entered for.
      return {
        title: `Enter the ${secret} again`,
        detail: `A new address needs ${name}’s ${secret} with it.`,
        field: 'key',
      };
    case 'provider_refused':
      return {title: `${name} refused`, detail: said};
    case 'provider_url_invalid':
    case 'base_url_required':
      return {title: 'Check the address', detail: said, field: 'url'};
    case 'provider_unreachable':
      return {title: `Couldn’t reach ${name}`, detail: said};
    case 'not_a_worker':
      return {title: 'Not a Bloom worker', detail: said, field: 'url'};
    case 'worker_incompatible':
      return {title: 'Versions don’t match', detail: said};
    case 'provider_rate_limited':
      return {title: `${name} is busy`, detail: said};
    case 'permission_denied':
      return {
        title: 'You can’t add providers',
        detail: 'Ask someone who manages models.',
      };
    default:
      return {title: `${name} didn’t answer as expected`, detail: said};
  }
}

function Problem({problem}: {problem: {title: string; detail: string}}) {
  return (
    <div
      role="alert"
      className="flex gap-3 rounded-xl bg-destructive/10 px-4 py-3 text-destructive motion-enter"
    >
      <CircleAlertIcon className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0 break-words">
        <p className="font-medium">{problem.title}</p>
        <p className="text-caption opacity-90">{problem.detail}</p>
      </div>
    </div>
  );
}

function ConnectStep({
  onConnected,
}: {
  onConnected: (provider: Provider, available: RemoteModel[]) => void;
}) {
  const create = useCreateProvider();
  const [kind, setKind] = useState<Kind>('openai');
  const [url, setUrl] = useState('');
  const [problem, setProblem] = useState<ReturnType<typeof providerFailure>>();
  const chosen = KINDS.find(option => option.kind === kind)!;
  const address = ADDRESSES[kind];
  const own = Boolean(address);
  // A server of your own may take no key; a worker never does.
  const optionalKey = kind === 'openai_compatible';

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const key = String(form.get('key') ?? '');
    const name = String(form.get('name') ?? '').trim();
    setProblem(undefined);
    try {
      const check = await create.mutateAsync({
        kind,
        name: name || null,
        base_url: own ? url.trim() : null,
        api_key: key || null,
      });
      onConnected(check.provider, check.available);
    } catch (error) {
      setProblem(providerFailure(error, name || chosen.name, kind));
    }
  }

  return (
    <Form onSubmit={submit} className="flex flex-col gap-6">
      <DialogHeader>
        <DialogTitle>Add a provider</DialogTitle>
        <DialogDescription>
          Its models can answer for Bloom. What they are sent leaves this
          machine.
        </DialogDescription>
      </DialogHeader>
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Provider</legend>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {KINDS.map(option => (
            <label
              key={option.kind}
              className={cn(
                'flex cursor-pointer items-center gap-2.5 rounded-xl border p-2.5 text-muted-foreground transition-[color,border-color] duration-(--duration-fast) ease-out has-focus-visible:outline-2 has-focus-visible:outline-ring',
                kind === option.kind && 'border-foreground text-foreground',
              )}
            >
              <input
                type="radio"
                name="kind"
                className="sr-only"
                checked={kind === option.kind}
                onChange={() => {
                  setKind(option.kind);
                  setProblem(undefined);
                }}
              />
              <ModelMark model={option} size={20} />
              <span className="min-w-0">
                <span className="block truncate text-sm font-medium text-foreground">
                  {option.name}
                </span>
                <span className="block truncate text-xs">{option.hint}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      {address && (
        <>
          <Field
            label={address.label}
            hint={
              problem?.field === 'url' ? (
                <span className="text-destructive">{problem.detail}</span>
              ) : (
                address.hint
              )
            }
          >
            {id => (
              <Input
                id={id}
                type="url"
                required
                placeholder={address.placeholder}
                value={url}
                aria-invalid={problem?.field === 'url'}
                onChange={event => setUrl(event.target.value)}
                className="font-mono text-caption"
              />
            )}
          </Field>
          <Field label="Name" hint="How Bloom shows it.">
            {id => (
              <Input
                id={id}
                name="name"
                maxLength={40}
                placeholder={chosen.name}
              />
            )}
          </Field>
        </>
      )}
      <Field
        label={
          kind === 'bloom' ? 'Token' : own ? 'Key' : `${chosen.name} API key`
        }
        hint={
          problem?.field === 'key' ? (
            <span role="alert" className="text-destructive">
              {problem.title}. {problem.detail}
            </span>
          ) : kind === 'bloom' ? (
            'The worker’s BLOOM_MODELS_TOKEN. Stored encrypted.'
          ) : optionalKey ? (
            'Optional. Sent as a Bearer token, stored encrypted.'
          ) : (
            'Stored encrypted. Bloom never shows it again.'
          )
        }
      >
        {id => (
          <PasswordInput
            id={id}
            key={kind}
            name="key"
            required={!optionalKey}
            autoComplete="off"
            placeholder={optionalKey ? 'None' : undefined}
            aria-invalid={problem?.field === 'key'}
          />
        )}
      </Field>
      {problem && !problem.field && <Problem problem={problem} />}
      <DialogFooter>
        <Button
          type="submit"
          disabled={create.isPending || (own && !url.trim())}
        >
          {create.isPending ? <Spinner /> : <PlugIcon />}
          {create.isPending ? 'Connecting' : 'Connect'}
        </Button>
      </DialogFooter>
    </Form>
  );
}

/**
 * Which of a provider's models answer for Bloom. A model a role uses
 * stays: the role has to change first.
 */
export function ChooseModels({
  provider,
  available,
  onDone,
}: {
  provider: Provider;
  available: RemoteModel[];
  onDone: () => void;
}) {
  const save = useSetProviderModels();
  const [chosen, setChosen] = useState(
    () => new Set(available.filter(m => m.exposed).map(m => m.model)),
  );
  const [query, setQuery] = useState('');
  const needle = query.trim().toLowerCase();
  const shown = available.filter(
    model =>
      !needle ||
      model.model.toLowerCase().includes(needle) ||
      model.name.toLowerCase().includes(needle),
  );

  function toggle(model: string, on: boolean) {
    const next = new Set(chosen);
    if (on) next.add(model);
    else next.delete(model);
    setChosen(next);
  }

  function finish() {
    const models = available
      .filter(model => chosen.has(model.model))
      .map(modelIn);
    save.mutate(
      {id: provider.id, models},
      {
        onSuccess: () => {
          toast.success(`${provider.name} saved`, {
            description: `${models.length} ${models.length === 1 ? 'model' : 'models'} offered`,
          });
          onDone();
        },
      },
    );
  }

  return (
    <div className="flex min-h-0 flex-col gap-5">
      <DialogHeader>
        <div className="flex items-center gap-3.5">
          <ModelMark model={provider} />
          <div className="min-w-0">
            <DialogTitle className="truncate">{provider.name}</DialogTitle>
            <DialogDescription>
              {available.length} {available.length === 1 ? 'model' : 'models'}.
              Choose the ones Bloom may offer.
            </DialogDescription>
          </div>
        </div>
      </DialogHeader>
      {available.length > 8 && (
        <div className="relative">
          <SearchIcon
            aria-hidden
            className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-muted-foreground"
          />
          <Input
            type="search"
            aria-label="Find a model"
            placeholder="Find a model"
            value={query}
            onChange={event => setQuery(event.target.value)}
            className="pl-10"
          />
        </div>
      )}
      {available.length === 0 ? (
        <EmptyState
          icon={<CloudIcon />}
          title="It lists no models"
          description="Bloom can only offer models the provider lists."
        />
      ) : (
        <ul className="max-h-80 divide-y overflow-y-auto rounded-xl border">
          {shown.map(model => {
            const inUse = model.roles.length > 0;
            const on = chosen.has(model.model);
            const toggleSwitch = (
              <Switch
                checked={on}
                disabled={inUse}
                aria-label={`Offer ${model.name}`}
                onCheckedChange={value => toggle(model.model, value)}
              />
            );
            return (
              <li key={model.model}>
                <label className="flex cursor-pointer items-center gap-3 px-4 py-3">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">
                      {model.name}
                    </span>
                    {model.name !== model.model && (
                      <code className="block truncate font-mono text-xs text-muted-foreground">
                        {model.model}
                      </code>
                    )}
                  </span>
                  <UsedBy roles={model.roles} />
                  {inUse ? (
                    <Tooltip label="In use: change its roles first">
                      <span className="flex">{toggleSwitch}</span>
                    </Tooltip>
                  ) : (
                    toggleSwitch
                  )}
                </label>
              </li>
            );
          })}
          {shown.length === 0 && (
            <li className="px-4 py-6 text-center text-caption text-muted-foreground">
              No model matches “{query.trim()}”.
            </li>
          )}
        </ul>
      )}
      <FormError error={save.error} />
      <DialogFooter>
        <Button disabled={save.isPending} onClick={finish}>
          {save.isPending && <Spinner />}
          {chosen.size
            ? `Offer ${chosen.size} ${chosen.size === 1 ? 'model' : 'models'}`
            : 'Offer none'}
        </Button>
      </DialogFooter>
    </div>
  );
}

/** Connect to a provider, then choose which of its models Bloom offers. */
function AddProviderDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const navigate = useNavigate();
  const [connected, setConnected] = useState<{
    provider: Provider;
    available: RemoteModel[];
  }>();
  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (!next) setConnected(undefined);
      }}
    >
      <DialogContent className="max-w-lg">
        {connected ? (
          <ChooseModels
            provider={connected.provider}
            available={connected.available}
            onDone={() => {
              onOpenChange(false);
              setConnected(undefined);
              void navigate(`/models/providers/${connected.provider.id}`);
            }}
          />
        ) : (
          <ConnectStep
            onConnected={(provider, available) =>
              setConnected({provider, available})
            }
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

/** A provider's state in words, when it is not simply working. */
export function ProviderStatus({provider}: {provider: Provider}) {
  if (provider.status === 'ok') return null;
  return (
    <span className="flex shrink-0 items-center gap-1.5 text-xs text-destructive">
      <span className="size-1.5 rounded-full bg-destructive" />
      {provider.status === 'key_rejected'
        ? provider.kind === 'bloom'
          ? 'Token refused'
          : 'Key refused'
        : provider.status === 'incompatible'
          ? 'Versions differ'
          : 'Can’t reach'}
    </span>
  );
}

function ProviderRow({provider}: {provider: Provider}) {
  const count = provider.models.length;
  const used = provider.models.flatMap(model => model.roles);
  return (
    <li className="group relative flex items-center gap-4 py-3.5 motion-enter">
      <ModelMark model={provider} />
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-2">
          <Link
            to={`/models/providers/${provider.id}`}
            className="truncate font-medium after:absolute after:inset-0 after:rounded-lg"
          >
            {provider.name}
          </Link>
          <ProviderStatus provider={provider} />
        </p>
        <p className="flex min-w-0 items-center gap-2 text-caption text-muted-foreground">
          <span className="truncate font-mono text-xs">{provider.host}</span>
          <span aria-hidden>·</span>
          <span className="shrink-0">
            {count
              ? `${count} ${count === 1 ? 'model' : 'models'} offered`
              : 'No models offered'}
          </span>
        </p>
      </div>
      <span className="relative z-10 max-sm:hidden">
        <UsedBy roles={used} />
      </span>
      <ChevronRightIcon
        aria-hidden
        className="size-4 shrink-0 text-muted-foreground transition-transform duration-(--duration-fast) ease-out group-hover:translate-x-0.5"
      />
    </li>
  );
}

/** Cloud providers whose models can answer for Bloom. */
export function ProvidersTab() {
  const manage = useCan('models:manage');
  const providers = useProviders();
  const [adding, setAdding] = useState(false);
  const add = (
    <Button onClick={() => setAdding(true)}>
      <PlusIcon />
      Add provider
    </Button>
  );
  return (
    <div>
      <QueryView
        query={providers}
        skeleton={
          <ul className="divide-y border-y">
            {[0, 1].map(i => (
              <li key={i} className="flex items-center gap-4 py-3.5">
                <Skeleton className="size-10 rounded-(--radius-item)" />
                <Skeleton className="h-10 flex-1" />
              </li>
            ))}
          </ul>
        }
      >
        {list =>
          list.length === 0 ? (
            <EmptyState
              icon={<CloudIcon />}
              title="No cloud providers"
              description="Use models from OpenAI, Gemini, Claude, OpenRouter, a server of your own or a Bloom worker’s GPU. What they are sent leaves this machine."
              action={manage ? add : undefined}
            />
          ) : (
            <>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <p className="text-caption text-muted-foreground">
                  Only roles you bind to their models use them. Bloom never
                  picks one on its own.
                </p>
                {manage && add}
              </div>
              <ul className="divide-y border-y">
                {list.map(provider => (
                  <ProviderRow key={provider.id} provider={provider} />
                ))}
              </ul>
            </>
          )
        }
      </QueryView>
      {manage && <AddProviderDialog open={adding} onOpenChange={setAdding} />}
    </div>
  );
}
