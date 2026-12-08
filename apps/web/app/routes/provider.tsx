import {
  CircleAlertIcon,
  ClockIcon,
  CloudIcon,
  GlobeIcon,
  KeyRoundIcon,
  ListChecksIcon,
  RefreshCwIcon,
  Trash2Icon,
} from 'lucide-react';
import {useState} from 'react';
import {Link, useNavigate, useParams} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  Button,
  Chip,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  Form,
  ModelMark,
  PasswordInput,
  Skeleton,
  Spinner,
  SubmitButton,
  Switch,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {PartOfAdvanced} from '~/components/mode';
import {ownerNames, UsedBy, useRoleOwners} from '~/components/models/parts';
import {
  ChooseModels,
  modelIn,
  ProviderStatus,
  providerFailure,
  REMOTE_FEATURES,
  secretOf,
} from '~/components/models/providers';
import {useCrumbs} from '~/components/shell/crumbs';
import {QueryView} from '~/components/states';
import {
  useCan,
  useDeleteProvider,
  useProviders,
  useSetProviderModels,
  useTestProvider,
  useUpdateProvider,
} from '~/data/queries';
import type {Provider, RemoteModel} from '~/data/types';
import {formatRelative} from '~/lib/format';

function KeyDialog({
  provider,
  open,
  onOpenChange,
}: {
  provider: Provider;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateProvider();
  const secret = secretOf(provider.kind);

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const key = String(new FormData(event.currentTarget).get('key'));
    update.mutate(
      {id: provider.id, update: {api_key: key}},
      {
        onSuccess: () => {
          onOpenChange(false);
          toast.success(`${capital(secret)} ${key ? 'replaced' : 'removed'}`);
        },
      },
    );
  }

  const problem = update.error
    ? providerFailure(update.error, provider.name, provider.kind)
    : undefined;
  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (!next) update.reset();
      }}
    >
      <DialogContent className="max-w-md">
        <Form onSubmit={submit} className="flex flex-col gap-6">
          <DialogHeader>
            <DialogTitle>Replace the {secret}</DialogTitle>
            <DialogDescription>
              Bloom keeps it only once {provider.name} accepts it, and never
              shows the old one.
            </DialogDescription>
          </DialogHeader>
          <Field
            label={`New ${secret}`}
            hint={
              problem && (
                <span role="alert" className="text-destructive">
                  {problem.title}. {problem.detail}
                </span>
              )
            }
          >
            {id => (
              <PasswordInput
                id={id}
                name="key"
                autoComplete="off"
                autoFocus
                required={provider.kind !== 'openai_compatible'}
                aria-invalid={Boolean(problem)}
              />
            )}
          </Field>
          <DialogFooter>
            <SubmitButton pending={update.isPending}>
              Check and save
            </SubmitButton>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  );
}

function capital(word: string): string {
  return word.charAt(0).toUpperCase() + word.slice(1);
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

function ModelRow({
  model,
  provider,
  manage,
  pending,
  onChange,
}: {
  model: RemoteModel;
  /** The provider's name. */
  provider: string;
  manage: boolean;
  pending: boolean;
  /** The model's new features, or null to stop offering it. */
  onChange: (features: string[] | null) => void;
}) {
  const inUse = model.roles.length > 0;
  const offer = (
    <Switch
      checked
      disabled={!manage || inUse || pending}
      aria-label={`Offer ${model.name}`}
      onCheckedChange={() => onChange(null)}
    />
  );
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2.5 py-3.5">
      <span className="min-w-0 flex-1 basis-40">
        <span className="block truncate font-medium">{model.name}</span>
        <code className="block truncate font-mono text-xs text-muted-foreground">
          {model.model}
        </code>
        {model.missing && (
          <span className="mt-1 block text-caption text-destructive">
            No longer on {provider}: download it there again, then test.
          </span>
        )}
      </span>
      {/* A worker says what its picture models can do; only chat models
          take features from a person. */}
      {model.capability === 'chat' && (
        <span
          role="group"
          aria-label={`What ${model.name} can do`}
          // A wrapped line sits a touch target below the last, so no chip's
          // target reaches into another's.
          className="flex flex-wrap gap-x-1.5 gap-y-3 max-sm:order-last max-sm:basis-full"
        >
          {REMOTE_FEATURES.map(feature => {
            const on = model.features.includes(feature.id);
            return (
              <Tooltip key={feature.id} label={feature.label}>
                <Chip
                  pressed={on}
                  disabled={!manage || pending}
                  onClick={() =>
                    onChange(
                      on
                        ? model.features.filter(other => other !== feature.id)
                        : [...model.features, feature.id],
                    )
                  }
                  className="disabled:pointer-events-none"
                >
                  <feature.icon aria-hidden />
                  {feature.short}
                </Chip>
              </Tooltip>
            );
          })}
        </span>
      )}
      <UsedBy roles={model.roles} />
      {inUse ? (
        <Tooltip label="In use: change its roles first">
          <span className="flex">{offer}</span>
        </Tooltip>
      ) : (
        offer
      )}
    </li>
  );
}

function ProviderPage({provider}: {provider: Provider}) {
  const manage = useCan('models:manage');
  const test = useTestProvider();
  const save = useSetProviderModels();
  const remove = useDeleteProvider();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const owners = useRoleOwners();
  const [keyOpen, setKeyOpen] = useState(false);
  const secret = secretOf(provider.kind);
  const [available, setAvailable] = useState<RemoteModel[]>();

  function check(then?: (models: RemoteModel[]) => void) {
    test.mutate(provider.id, {
      onSuccess: result => {
        const gone = result.provider.models.filter(model => model.missing);
        if (then) then(result.available);
        else if (gone.length) {
          toast(`${provider.name} answered`, {
            description: `It no longer has ${gone.map(model => model.name).join(', ')}.`,
          });
        } else toast.success(`${provider.name} answered`);
      },
      onError: error => {
        const problem = providerFailure(error, provider.name, provider.kind);
        toast.error(problem.title, {description: problem.detail});
      },
    });
  }

  function change(model: RemoteModel, features: string[] | null) {
    const models = provider.models
      .filter(other => features || other.model !== model.model)
      .map(other =>
        modelIn(
          other.model === model.model
            ? {...other, features: features ?? []}
            : other,
        ),
      );
    save.mutate({id: provider.id, models});
  }

  async function onRemove() {
    const bound = provider.models.flatMap(model => model.roles);
    const using = ownerNames(owners(bound));
    const confirmed = await confirm({
      title: `Remove ${provider.name}?`,
      message: bound.length
        ? `It answers for ${using}. They go back to models on this machine, and its ${secret} is deleted.`
        : `Its ${secret} is deleted. No role uses its models.`,
      confirmLabel: 'Remove',
      destructive: true,
    });
    if (!confirmed) return;
    remove.mutate(provider.id, {
      onSuccess: () => {
        toast.success(`${provider.name} removed`);
        void navigate('/models?tab=providers', {replace: true});
      },
    });
  }

  return (
    <div className="mx-auto grid w-full max-w-5xl gap-10 px-(--space-page) pt-(--space-page) pb-(--space-section) lg:grid-cols-[minmax(0,1fr)_17.5rem]">
      <div className="min-w-0">
        <header className="flex flex-wrap items-center gap-5">
          <ModelMark model={provider} />
          <div className="min-w-0 flex-1 basis-60 space-y-1">
            <h1 className="flex items-center gap-3 truncate text-2xl font-semibold tracking-tight">
              {provider.name}
              <ProviderStatus provider={provider} />
            </h1>
            <p className="flex items-center gap-1.5 text-caption text-muted-foreground">
              <CloudIcon aria-hidden className="size-3.5 shrink-0" />
              {provider.private
                ? 'On your network'
                : 'Models here run elsewhere: what they are sent leaves this machine.'}
            </p>
          </div>
          {manage && (
            <Button
              variant="secondary"
              size="sm"
              disabled={test.isPending}
              onClick={() => check()}
            >
              {test.isPending ? <Spinner /> : <RefreshCwIcon />}
              Test
            </Button>
          )}
        </header>

        {provider.status !== 'ok' && (
          <div
            role="alert"
            className="mt-8 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl bg-destructive/8 px-4 py-3.5 motion-enter"
          >
            <CircleAlertIcon className="size-4 shrink-0 text-destructive" />
            <p className="min-w-0 flex-1 basis-56 break-words">
              <span className="font-medium">
                {provider.status === 'key_rejected'
                  ? `${provider.name} refused the ${secret}.`
                  : provider.status === 'incompatible'
                    ? `${provider.name} runs another Bloom release.`
                    : `Bloom can’t reach ${provider.name}.`}
              </span>{' '}
              <span className="text-muted-foreground">
                Roles using it fail until this is fixed.
              </span>
              {provider.status_detail && (
                <span className="block font-mono text-xs text-muted-foreground">
                  {provider.status_detail}
                </span>
              )}
            </p>
            {manage &&
              (provider.status === 'key_rejected' ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setKeyOpen(true)}
                >
                  Replace {secret}
                </Button>
              ) : (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={test.isPending}
                  onClick={() => check()}
                >
                  Try again
                </Button>
              ))}
          </div>
        )}

        <section className="mt-10">
          <SectionLabel
            icon={<ListChecksIcon />}
            action={
              manage &&
              provider.models.length > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={test.isPending}
                  onClick={() => check(setAvailable)}
                >
                  {test.isPending && <Spinner />}
                  Choose models
                </Button>
              )
            }
          >
            {provider.models.length}{' '}
            {provider.models.length === 1 ? 'model' : 'models'} offered
          </SectionLabel>
          {provider.models.length === 0 ? (
            <EmptyState
              icon={<ListChecksIcon />}
              title="No models offered"
              description="Choose which of its models roles may use."
              action={
                manage ? (
                  <Button
                    disabled={test.isPending}
                    onClick={() => check(setAvailable)}
                  >
                    {test.isPending && <Spinner />}
                    Choose models
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <>
              {provider.kind !== 'bloom' && (
                <p className="mb-3 text-caption text-muted-foreground">
                  Say what each can do: Bloom only offers a model to roles that
                  need what it has.
                </p>
              )}
              <ul className="divide-y border-y">
                {provider.models.map(model => (
                  <ModelRow
                    key={model.model}
                    model={model}
                    provider={provider.name}
                    manage={manage}
                    pending={save.isPending}
                    onChange={features => change(model, features)}
                  />
                ))}
              </ul>
            </>
          )}
        </section>
      </div>

      <aside className="lg:sticky lg:top-(--space-page) lg:self-start">
        <dl className="divide-y border-y text-caption">
          <Meta icon={GlobeIcon} label="Address">
            <Tooltip label={provider.base_url}>
              <span tabIndex={0} className="font-mono text-xs">
                {provider.host}
              </span>
            </Tooltip>
          </Meta>
          <Meta icon={KeyRoundIcon} label={capital(secret)}>
            {provider.has_key ? 'Set' : 'None'}
          </Meta>
          <Meta icon={ClockIcon} label="Last checked">
            {provider.checked_at
              ? formatRelative(provider.checked_at)
              : 'Never'}
          </Meta>
        </dl>
        {manage && (
          <div className="mt-4 flex flex-col gap-2">
            <Button
              variant="secondary"
              className="justify-start"
              onClick={() => setKeyOpen(true)}
            >
              <KeyRoundIcon />
              Replace {secret}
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
      <KeyDialog provider={provider} open={keyOpen} onOpenChange={setKeyOpen} />
      <Dialog
        open={Boolean(available)}
        onOpenChange={open => !open && setAvailable(undefined)}
      >
        <DialogContent className="max-w-lg">
          {available && (
            <ChooseModels
              provider={provider}
              available={available}
              onDone={() => setAvailable(undefined)}
            />
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** A cloud provider: its models, its key, and removing it. */
export default function ProviderDetail() {
  const {id} = useParams();
  const providers = useProviders();
  const provider = providers.data?.find(item => item.id === id);
  useCrumbs(
    {label: 'Models', to: '/models?tab=providers'},
    {label: provider?.name ?? ''},
  );
  return (
    <Advanced fallback={<PartOfAdvanced />}>
      <QueryView
        query={providers}
        skeleton={
          <div className="mx-auto w-full max-w-5xl space-y-6 px-(--space-page) pt-(--space-page)">
            <Skeleton className="h-12 w-80 rounded-xl" />
            <Skeleton className="h-64 rounded-xl" />
          </div>
        }
      >
        {() =>
          provider ? (
            <ProviderPage provider={provider} />
          ) : (
            <EmptyState
              className="mt-16"
              icon={<CircleAlertIcon />}
              title="No such provider"
              description="It was removed."
              action={
                <Button variant="secondary" asChild>
                  <Link to="/models?tab=providers">All providers</Link>
                </Button>
              }
            />
          )
        }
      </QueryView>
    </Advanced>
  );
}
