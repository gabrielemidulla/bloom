import {DownloadIcon, MoonIcon, PlusIcon, SunIcon} from 'lucide-react';
import {useState} from 'react';
import {Link} from 'react-router';
import {toast} from 'sonner';

import {BloomIcon, BloomWordmark} from '~/components/brand';
import {useConfirm} from '~/components/confirm';
import {Field, FormError, PasswordInput, Spinner} from '~/components/form';
import {ModelPlanView} from '~/components/model-plan';
import {ModuleStateBadge, ModuleTile} from '~/components/module-bits';
import {Petals} from '~/components/petals';
import {EmptyState, ErrorState} from '~/components/states';
import {useTheme} from '~/components/theme';
import {Avatar} from '~/components/ui/avatar';
import {Badge} from '~/components/ui/badge';
import {Button} from '~/components/ui/button';
import {Card, CardDescription, CardTitle} from '~/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '~/components/ui/dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '~/components/ui/dropdown-menu';
import {Input, Textarea} from '~/components/ui/input';
import {Progress} from '~/components/ui/progress';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '~/components/ui/select';
import {Skeleton} from '~/components/ui/skeleton';
import {Switch} from '~/components/ui/switch';
import {Tabs, TabsContent, TabsList, TabsTrigger} from '~/components/ui/tabs';
import {Tooltip} from '~/components/ui/tooltip';
import type {ModelPlan, ModuleState, PlanSlot} from '~/data/types';

const COLOURS = [
  'frame',
  'background',
  'card',
  'popover',
  'primary',
  'secondary',
  'muted',
  'accent',
  'border',
  'input',
  'foreground',
  'muted-foreground',
  'destructive',
  'success',
  'warning',
];
const RADII = ['chip', 'item', 'control', 'card', 'dialog'];
const SHADOWS = ['soft', 'raised', 'overlay'];
const DURATIONS = ['fast', 'base', 'slow'];
const STATES: ModuleState[] = [
  'running',
  'idle',
  'starting',
  'installing',
  'downloading',
  'disabled',
  'crashed',
  'blocked',
  'failed',
];

const SLOT: PlanSlot = {
  slot: 'writer',
  role: 'notes.writer',
  capability: 'chat',
  required: true,
  status: 'ready',
  source: 'tier',
  model: 'qwen3.5-4b',
  model_name: 'Qwen3.5 4B',
  variant: 'qwen3.5-4b-q4_k_m',
  external: null,
  device: 'cuda:0',
  memory_mb: 3777,
  download_bytes: 0,
  license: {spdx: 'Apache-2.0', commercial: true},
  shared_with: ['chat.default'],
  reason: '',
};

/** A plan with one slot in each state, to see them side by side. */
const PLAN: ModelPlan = {
  can_enable: false,
  download_bytes: 148_000_000,
  disk_free_bytes: 17_000_000_000,
  slots: [
    SLOT,
    {
      ...SLOT,
      slot: 'transcriber',
      capability: 'stt',
      status: 'download',
      model_name: 'Whisper base',
      variant: 'whisper-base-ct2',
      device: 'cpu',
      memory_mb: 442,
      download_bytes: 148_000_000,
      license: {spdx: 'MIT', commercial: true},
      shared_with: [],
    },
    {
      ...SLOT,
      slot: 'artist',
      capability: 'image',
      status: 'unsatisfied',
      reason: 'No catalog model has the image capability yet.',
    },
  ],
};

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-5">
      <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
      {children}
    </section>
  );
}

function Swatch({
  name,
  style,
  className,
}: {
  name: string;
  style?: React.CSSProperties;
  className?: string;
}) {
  return (
    <div className="space-y-2">
      <div className={`h-16 border ${className ?? ''}`} style={style} />
      <p className="font-mono text-xs text-muted-foreground">{name}</p>
    </div>
  );
}

function Motion({name}: {name: string}) {
  const [on, setOn] = useState(false);
  return (
    <button
      onClick={() => setOn(value => !value)}
      className="space-y-2 text-left"
    >
      <div className="h-16 rounded-lg border p-2">
        <div
          className="size-12 rounded-md bg-primary transition-transform ease-out"
          style={{
            transitionDuration: `var(--duration-${name})`,
            transform: on ? 'translateX(8rem)' : undefined,
          }}
        />
      </div>
      <p className="font-mono text-xs text-muted-foreground">
        --duration-{name}
      </p>
    </button>
  );
}

export default function Design() {
  const {resolved, setTheme} = useTheme();
  const confirm = useConfirm();
  return (
    <div className="min-h-dvh bg-background">
      <title>Design · Bloom</title>
      <div className="page space-y-(--space-section)">
        <header className="flex flex-wrap items-center justify-between gap-6">
          <div className="flex items-center gap-3">
            <BloomIcon className="size-8" />
            <BloomWordmark className="h-[1.125rem]" />
            <span className="ml-2 text-muted-foreground">Design</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              onClick={() => setTheme(resolved === 'dark' ? 'light' : 'dark')}
            >
              {resolved === 'dark' ? <SunIcon /> : <MoonIcon />}
              {resolved === 'dark' ? 'Light' : 'Dark'}
            </Button>
            <Button asChild variant="secondary">
              <Link to="/">Dashboard</Link>
            </Button>
          </div>
        </header>

        <Section title="Colour">
          <div className="grid grid-cols-3 gap-4 sm:grid-cols-5">
            {COLOURS.map(name => (
              <Swatch
                key={name}
                name={`--${name}`}
                className="rounded-lg"
                style={{background: `var(--${name})`}}
              />
            ))}
          </div>
        </Section>

        <Section title="Radius, shadow, motion">
          <div className="grid grid-cols-3 gap-4 sm:grid-cols-5">
            {RADII.map(name => (
              <Swatch
                key={name}
                name={`--radius-${name}`}
                className="bg-muted"
                style={{borderRadius: `var(--radius-${name})`}}
              />
            ))}
          </div>
          <div className="grid grid-cols-3 gap-4">
            {SHADOWS.map(name => (
              <Swatch
                key={name}
                name={`--shadow-${name}`}
                className="rounded-xl bg-card"
                style={{boxShadow: `var(--shadow-${name})`}}
              />
            ))}
          </div>
          <div className="grid gap-4 sm:grid-cols-3">
            {DURATIONS.map(name => (
              <Motion key={name} name={name} />
            ))}
          </div>
        </Section>

        <Section title="Type">
          <div className="space-y-3">
            <p className="text-[1.75rem] leading-tight font-semibold tracking-tight">
              Page title, 28 semibold
            </p>
            <p className="text-2xl font-semibold tracking-tight">
              Figure or dialog title, 24 semibold
            </p>
            <p className="text-base font-semibold tracking-tight">
              Section title, 16 semibold
            </p>
            <p>Body, 14 regular. Everything here runs on your own hardware.</p>
            <p className="text-muted-foreground">
              Secondary, 14 muted. Models load when a module needs them.
            </p>
            <p className="font-mono text-[0.8125rem]">
              voice-notes.summarizer → qwen2.5-7b:q4_k_m
            </p>
          </div>
        </Section>

        <Section title="Buttons">
          <div className="flex flex-wrap items-center gap-3">
            <Button>
              <PlusIcon />
              Primary
            </Button>
            <Button variant="secondary">Secondary</Button>
            <Button variant="ghost">Ghost</Button>
            <Button variant="destructive">Destructive</Button>
            <Button variant="destructive-ghost">Remove</Button>
            <Button disabled>
              <Spinner />
              Working
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg">Large</Button>
            <Button>Default</Button>
            <Button size="sm">Small</Button>
            <Button size="icon" variant="secondary" aria-label="Download">
              <DownloadIcon />
            </Button>
            <Tooltip label="A tooltip">
              <Button size="icon-sm" variant="ghost" aria-label="Add">
                <PlusIcon />
              </Button>
            </Tooltip>
          </div>
        </Section>

        <Section title="Forms">
          <Card className="grid max-w-3xl gap-6 sm:grid-cols-2">
            <Field label="Name" hint="A hint sits under the control.">
              {id => <Input id={id} placeholder="Ada Marchetti" />}
            </Field>
            <Field label="Password">{id => <PasswordInput id={id} />}</Field>
            <Field label="Language">
              {id => (
                <Select defaultValue="auto">
                  <SelectTrigger id={id}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="auto">Auto</SelectItem>
                    <SelectItem value="en">English</SelectItem>
                    <SelectItem value="it">Italiano</SelectItem>
                  </SelectContent>
                </Select>
              )}
            </Field>
            <Field label="Invalid">
              {id => <Input id={id} aria-invalid defaultValue="not an email" />}
            </Field>
            <Field label="Notes" className="sm:col-span-2">
              {id => <Textarea id={id} placeholder="Anything else" />}
            </Field>
            <label className="flex items-center gap-3">
              <Switch defaultChecked />
              Keep the audio
            </label>
            <div className="sm:col-span-2">
              <FormError
                error={new Error('That email and password don’t match')}
              />
            </div>
          </Card>
        </Section>

        <Section title="Badges and states">
          <div className="flex flex-wrap gap-2">
            {STATES.map(state => (
              <ModuleStateBadge key={state} state={state} />
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="default">Default</Badge>
            <Badge>Secondary</Badge>
            <Badge variant="outline">Outline</Badge>
            <Badge variant="success">Fits the GPU</Badge>
            <Badge variant="warning">CPU only</Badge>
            <Badge variant="destructive">Too large</Badge>
            <Avatar name="Ada Marchetti" />
            <ModuleTile icon="mic" />
          </div>
        </Section>

        <Section title="Cards, tabs, progress">
          <div className="grid gap-4 sm:grid-cols-2">
            <Card className="space-y-4">
              <div className="space-y-1">
                <CardDescription>GPU memory</CardDescription>
                <CardTitle>NVIDIA GeForce RTX 4070</CardTitle>
              </div>
              <Progress value={0.62} label="Example" />
            </Card>
            <Card className="space-y-3">
              <Skeleton className="h-5 w-1/2" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-4/5" />
            </Card>
          </div>
          <Tabs defaultValue="one">
            <TabsList>
              <TabsTrigger value="one">Overview</TabsTrigger>
              <TabsTrigger value="two">Library</TabsTrigger>
              <TabsTrigger value="three">Roles</TabsTrigger>
            </TabsList>
            <TabsContent value="one" className="mt-4 text-muted-foreground">
              Tab content fades in.
            </TabsContent>
            <TabsContent value="two" className="mt-4 text-muted-foreground">
              The library.
            </TabsContent>
            <TabsContent value="three" className="mt-4 text-muted-foreground">
              The roles.
            </TabsContent>
          </Tabs>
        </Section>

        <Section title="Overlays">
          <div className="flex flex-wrap gap-3">
            <Dialog>
              <DialogTrigger asChild>
                <Button variant="secondary">Dialog</Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>A dialog</DialogTitle>
                  <DialogDescription>
                    Centred on a desk, a bottom sheet on a phone.
                  </DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <Button>Done</Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
            <Button
              variant="secondary"
              onClick={() =>
                confirm({
                  title: 'Uninstall Voice notes?',
                  message: 'Its data is kept.',
                  confirmLabel: 'Uninstall',
                  destructive: true,
                })
              }
            >
              Confirm
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="secondary">Menu</Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start">
                <DropdownMenuLabel>Module</DropdownMenuLabel>
                <DropdownMenuItem>Open</DropdownMenuItem>
                <DropdownMenuItem>Disable</DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive">
                  Uninstall
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            <Button variant="secondary" onClick={() => toast('Settings saved')}>
              Toast
            </Button>
            <Button
              variant="secondary"
              onClick={() => toast.error('Bloom could not reach the models')}
            >
              Error toast
            </Button>
          </div>
        </Section>

        <Section title="Model plan">
          <div className="max-w-2xl">
            <ModelPlanView plan={PLAN} />
          </div>
        </Section>

        <Section title="Empty, error, artwork">
          <div className="grid gap-4 lg:grid-cols-2">
            <EmptyState
              title="No modules yet"
              description="Modules add features to Bloom. Install your first one."
              action={<Button>Install a module</Button>}
            />
            <ErrorState
              error={new Error('It may still be starting. Try again.')}
              onRetry={() => {}}
            />
          </div>
          <div className="flex justify-center overflow-hidden rounded-xl border">
            <Petals className="size-[30rem] opacity-20" />
          </div>
        </Section>
      </div>
    </div>
  );
}
