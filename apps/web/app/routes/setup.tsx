import {
  BadgeCheckIcon,
  CheckIcon,
  CpuIcon,
  DownloadIcon,
  MemoryStickIcon,
  MicrochipIcon,
  TriangleAlertIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Navigate, useNavigate} from 'react-router';

import {
  Badge,
  Button,
  cn,
  Field,
  Form,
  FormError,
  Input,
  ModelMark,
  PasswordInput,
  Skeleton,
  SubmitButton,
  Switch,
} from '@bloom/ui';
import {ModuleTile} from '~/components/module-bits';
import {
  useCatalog,
  useEnableModule,
  useHardware,
  useModulePlan,
  useModules,
  useSetup,
  useSetupStatus,
  useStartDownload,
} from '~/data/queries';
import type {CatalogVariant, Hardware} from '~/data/types';
import {formatBytes, formatMemory} from '~/lib/format';

function Steps({current}: {current: 1 | 2 | 3}) {
  return (
    <div
      className="flex gap-1.5"
      role="img"
      aria-label={`Step ${current} of 3`}
    >
      {[1, 2, 3].map(step => (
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

function AccountStep({onDone}: {onDone: (name: string) => void}) {
  const status = useSetupStatus();
  const setup = useSetup();

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = String(form.get('name'));
    setup.mutate(
      {
        name,
        email: String(form.get('email')),
        password: String(form.get('password')),
        setup_token: form.get('token')?.toString(),
      },
      {onSuccess: () => onDone(name)},
    );
  }

  return (
    <Form onSubmit={submit} className="flex flex-col gap-6">
      <Steps current={1} />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          Welcome to Bloom
        </h1>
        <p className="text-muted-foreground">
          Create the admin account. It stays on this machine.
        </p>
      </div>
      <Field label="Name">
        {id => (
          <Input
            id={id}
            name="name"
            autoComplete="name"
            placeholder="Ada Marchetti"
            required
            autoFocus
          />
        )}
      </Field>
      <Field label="Email">
        {id => (
          <Input
            id={id}
            name="email"
            type="email"
            autoComplete="username"
            placeholder="you@example.com"
            required
          />
        )}
      </Field>
      <Field label="Password" hint="At least 8 characters.">
        {id => (
          <PasswordInput
            id={id}
            name="password"
            autoComplete="new-password"
            minLength={8}
            required
          />
        )}
      </Field>
      {status.data?.requires_token && (
        <Field
          label="Setup token"
          hint="The value of BLOOM_SETUP_TOKEN on the server."
        >
          {id => (
            <Input
              id={id}
              name="token"
              autoComplete="off"
              spellCheck={false}
              className="font-mono"
              required
            />
          )}
        </Field>
      )}
      <FormError error={setup.error} />
      <SubmitButton size="lg" pending={setup.isPending}>
        Create account
      </SubmitButton>
    </Form>
  );
}

function HardwareSummary({hardware}: {hardware: Hardware}) {
  const rows = [
    ...hardware.gpus.map(gpu => ({
      icon: <MicrochipIcon />,
      label: gpu.name,
      value: `${formatMemory(gpu.total_mb)} VRAM`,
    })),
    {
      icon: <MemoryStickIcon />,
      label: 'Memory',
      value: formatMemory(hardware.ram_total_mb),
    },
    {
      icon: <CpuIcon />,
      label: hardware.cpu_name ?? hardware.platform,
      value: `${hardware.cpu_count} threads`,
    },
  ];
  return (
    <ul className="divide-y rounded-xl border">
      {rows.map(row => (
        <li
          key={row.label + row.value}
          className="flex items-center gap-3 px-3.5 py-3 [&>svg]:size-4 [&>svg]:shrink-0 [&>svg]:text-muted-foreground"
        >
          {row.icon}
          <span className="min-w-0 flex-1 truncate font-medium">
            {row.label}
          </span>
          <span className="shrink-0 text-muted-foreground">{row.value}</span>
        </li>
      ))}
    </ul>
  );
}

/** What enabling a module costs here, so a first pick is not a surprise. */
function PlanNote({id}: {id: string}) {
  const plan = useModulePlan(id).data;
  if (!plan) return <Skeleton className="mt-1 h-3.5 w-32" />;
  return (
    <span
      className={cn(
        'mt-1 flex items-center gap-1.5 text-caption text-muted-foreground [&_svg]:size-3.5',
        !plan.can_enable && 'text-warning',
      )}
    >
      {!plan.can_enable ? (
        <>
          <TriangleAlertIcon />
          Too large for this machine
        </>
      ) : plan.download_bytes > 0 ? (
        <>
          <DownloadIcon />
          Needs {formatBytes(plan.download_bytes)}
        </>
      ) : (
        <>
          <CheckIcon />
          Ready
        </>
      )}
    </span>
  );
}

function NextStep({name, onDone}: {name: string; onDone: () => void}) {
  const hardware = useHardware();
  const modules = useModules();
  const enable = useEnableModule();
  const [picked, setPicked] = useState<Record<string, boolean>>({});

  // First-party modules ship with Bloom, so they are safe first picks.
  const bundled = modules.data?.filter(
    module => module.builtin && module.manifest_errors.length === 0,
  );

  async function finish(event: React.FormEvent) {
    event.preventDefault();
    const toEnable = bundled?.filter(
      module => module.status === 'disabled' && picked[module.id],
    );
    await Promise.all(
      toEnable?.map(module => enable.mutateAsync(module.id)) ?? [],
    );
    onDone();
  }

  return (
    <form onSubmit={finish} className="flex flex-col gap-6">
      <Steps current={2} />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          You’re in, {name.split(' ')[0]}
        </h1>
        <p className="text-muted-foreground">
          This is what Bloom found. A GPU makes it faster; everything also runs
          without one.
        </p>
      </div>
      {hardware.data ? (
        <HardwareSummary hardware={hardware.data} />
      ) : (
        <Skeleton className="h-36 rounded-xl" />
      )}
      {bundled && bundled.length > 0 && (
        <fieldset className="flex min-w-0 flex-col gap-3">
          <legend className="mb-3 font-medium">Start with</legend>
          {bundled.map(module => (
            <label
              key={module.id}
              className="flex cursor-pointer items-start gap-3.5 rounded-xl border p-3.5 transition-colors hover:bg-accent/50"
            >
              <ModuleTile module={module} />
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2 font-medium">
                  {module.name}
                  {module.first_party && (
                    <BadgeCheckIcon
                      aria-label="Bloom team"
                      className="size-3.5 text-muted-foreground"
                    />
                  )}
                </span>
                <span className="line-clamp-2 text-caption text-muted-foreground">
                  {module.description}
                </span>
                <PlanNote id={module.id} />
              </span>
              <Switch
                checked={picked[module.id] ?? module.status !== 'disabled'}
                disabled={module.status !== 'disabled'}
                onCheckedChange={checked =>
                  setPicked(current => ({...current, [module.id]: checked}))
                }
              />
            </label>
          ))}
        </fieldset>
      )}
      <SubmitButton size="lg" pending={enable.isPending}>
        Continue
      </SubmitButton>
    </form>
  );
}

const sizeOf = (variant: CatalogVariant) =>
  variant.source.files.reduce((sum, file) => sum + file.bytes, 0);

const FITS = {gpu: 'Fits the GPU', cpu: 'Runs on CPU', none: 'Too large'};

/**
 * The model the Assistant talks with. The best three that fit, the best
 * first; the download carries on in the background.
 */
function ModelStep() {
  const catalog = useCatalog();
  const start = useStartDownload();
  const navigate = useNavigate();
  const options = (catalog.data?.models ?? [])
    .filter(model => model.capability === 'chat')
    .flatMap(model =>
      model.variants
        .filter(variant => variant.fit.kind !== 'none')
        .map(variant => ({model, variant})),
    )
    .sort(
      (a, b) =>
        Number(b.variant.downloaded) - Number(a.variant.downloaded) ||
        Number(b.variant.fit.kind === 'gpu') -
          Number(a.variant.fit.kind === 'gpu') ||
        b.variant.quality - a.variant.quality,
    )
    // One build per model: the choice here is which model, not which build.
    .filter(
      (option, index, all) =>
        all.findIndex(other => other.model.id === option.model.id) === index,
    )
    .slice(0, 3);
  const [choice, setChoice] = useState<string>();
  const picked = options.find(
    option => option.variant.id === (choice ?? options[0]?.variant.id),
  );

  async function finish(event: React.FormEvent) {
    event.preventDefault();
    if (picked && !picked.variant.downloaded) {
      await start.mutateAsync(picked.variant.id);
    }
    await navigate('/', {viewTransition: true});
  }

  return (
    <form onSubmit={finish} className="flex flex-col gap-6">
      <Steps current={3} />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          Pick a chat model
        </h1>
        <p className="text-muted-foreground">
          The Assistant thinks with it. You can change it any time.
        </p>
      </div>
      {catalog.isPending ? (
        <Skeleton className="h-48 rounded-xl" />
      ) : options.length === 0 ? (
        <p className="text-muted-foreground">
          No chat model in the catalog fits this machine.
        </p>
      ) : (
        <fieldset className="flex min-w-0 flex-col gap-2.5">
          <legend className="sr-only">Chat model</legend>
          {options.map(({model, variant}) => (
            <label
              key={variant.id}
              className="flex cursor-pointer items-center gap-3.5 rounded-xl border p-3.5 transition-colors hover:bg-accent/50 has-checked:border-foreground"
            >
              <input
                type="radio"
                name="model"
                value={variant.id}
                checked={picked?.variant.id === variant.id}
                onChange={() => setChoice(variant.id)}
                className="size-4 accent-current"
              />
              <ModelMark model={model} />
              <span className="min-w-0 flex-1">
                <span className="block font-medium">{model.name}</span>
                <span className="block text-caption text-muted-foreground">
                  {variant.downloaded
                    ? 'Downloaded'
                    : `${formatBytes(sizeOf(variant))} download`}
                </span>
              </span>
              <Badge variant="outline">{FITS[variant.fit.kind]}</Badge>
            </label>
          ))}
        </fieldset>
      )}
      <FormError error={start.error} />
      <div className="flex flex-col gap-2">
        <SubmitButton size="lg" pending={start.isPending}>
          {picked && !picked.variant.downloaded
            ? 'Download and open Bloom'
            : 'Open Bloom'}
        </SubmitButton>
        {picked && !picked.variant.downloaded && (
          <Button
            variant="ghost"
            onClick={() => void navigate('/', {viewTransition: true})}
          >
            Skip for now
          </Button>
        )}
      </div>
    </form>
  );
}

export default function Setup() {
  const status = useSetupStatus();
  const [adminName, setAdminName] = useState<string>();
  const [choosingModel, setChoosingModel] = useState(false);

  if (choosingModel) return <ModelStep />;
  if (adminName !== undefined) {
    return <NextStep name={adminName} onDone={() => setChoosingModel(true)} />;
  }
  if (status.data && !status.data.needs_setup) {
    return <Navigate to="/login" replace />;
  }
  return (
    <>
      <title>Set up · Bloom</title>
      <AccountStep onDone={setAdminName} />
    </>
  );
}
