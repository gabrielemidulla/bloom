import {CpuIcon, MemoryStickIcon, MicrochipIcon} from 'lucide-react';
import {useState} from 'react';
import {Navigate, useNavigate} from 'react-router';

import {Field, FormError, PasswordInput, SubmitButton} from '~/components/form';
import {ModuleTile} from '~/components/module-bits';
import {Input} from '~/components/ui/input';
import {Skeleton} from '~/components/ui/skeleton';
import {Switch} from '~/components/ui/switch';
import {
  useEnableModule,
  useHardware,
  useModulePlan,
  useModules,
  useSetup,
  useSetupStatus,
} from '~/data/queries';
import type {Hardware} from '~/data/types';
import {formatBytes, formatMemory} from '~/lib/format';
import {cn} from '~/lib/utils';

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
    <form onSubmit={submit} className="flex flex-col gap-6">
      <Steps current={1} />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          Welcome to Bloom
        </h1>
        <p className="text-muted-foreground">
          Create the admin account for this machine. It lives here and nowhere
          else.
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
    </form>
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
    <ul className="divide-y rounded-lg border">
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
    <span className="block text-[0.8125rem] text-muted-foreground">
      {!plan.can_enable
        ? 'Can’t run on this machine yet'
        : plan.download_bytes > 0
          ? `Downloads ${formatBytes(plan.download_bytes)} of models`
          : 'Ready to run'}
    </span>
  );
}

function NextStep({name}: {name: string}) {
  const hardware = useHardware();
  const modules = useModules();
  const enable = useEnableModule();
  const navigate = useNavigate();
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
    await navigate('/', {viewTransition: true});
  }

  return (
    <form onSubmit={finish} className="flex flex-col gap-6">
      <Steps current={2} />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          You’re in, {name.split(' ')[0]}
        </h1>
        <p className="text-muted-foreground">
          Here is what Bloom found on this machine. A GPU makes things faster;
          everything also runs without one.
        </p>
      </div>
      {hardware.data ? (
        <HardwareSummary hardware={hardware.data} />
      ) : (
        <Skeleton className="h-36 rounded-lg" />
      )}
      {bundled && bundled.length > 0 && (
        <fieldset className="flex min-w-0 flex-col gap-3">
          <legend className="mb-3 font-medium">Start with</legend>
          {bundled.map(module => (
            <label
              key={module.id}
              className="flex cursor-pointer items-center gap-3.5 rounded-lg border p-3 transition-colors hover:bg-accent/50"
            >
              <ModuleTile icon={module.icon} className="size-10" />
              <span className="min-w-0 flex-1">
                <span className="block font-medium">{module.name}</span>
                <span className="block truncate text-[0.8125rem] text-muted-foreground">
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
        Open Bloom
      </SubmitButton>
    </form>
  );
}

export default function Setup() {
  const status = useSetupStatus();
  const [adminName, setAdminName] = useState<string>();

  if (adminName !== undefined) return <NextStep name={adminName} />;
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
