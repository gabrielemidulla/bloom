import {
  BoxesIcon,
  DownloadIcon,
  GaugeIcon,
  LayoutGridIcon,
  LibraryIcon,
  MoonIcon,
  PlusIcon,
  SunIcon,
} from 'lucide-react';
import {useState} from 'react';
import {Link} from 'react-router';
import {toast} from 'sonner';

import {
  Art,
  ART_SCENES,
  Avatar,
  Badge,
  BloomIcon,
  Button,
  Card,
  CardDescription,
  CardTitle,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Field,
  FormError,
  Input,
  ModelMark,
  PasswordInput,
  Progress,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  Spinner,
  StatusDot,
  Switch,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, ErrorState, SectionLabel} from '@bloom/ui/page';
import {BloomWordmark} from '~/components/brand';
import {ModelChip} from '@bloom/ui/chat';
import {ChatSamples} from '~/components/design-chat';
import {ModelPlanView} from '~/components/model-plan';
import {ModuleTile} from '~/components/module-bits';
import {useTheme} from '~/components/theme';
import type {ModelPlan, PlanSlot} from '~/data/types';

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
  remote: null,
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
      reason: 'FLUX.2 klein 4B needs 7.5 GB of VRAM; this GPU has 4 GB.',
    },
  ],
};

/** Ids of made-up third-party modules: twenty covers on one page. */
const SEEDS = [
  'recipes',
  'garden-log',
  'invoice-reader',
  'bird-sounds',
  'family-photos',
  'homework-helper',
  'podcast-clipper',
  'meal-planner',
  'translate',
  'transcribe-calls',
  'budget',
  'reading-list',
  'smart-home',
  'journal',
  'code-review',
  'sleep-sounds',
  'weather',
  'flashcards',
  'scanner',
  'tutor',
];

// Every mark a model or a cloud provider may name, as `ModelMark` shows
// it, and the letter for one that names none.
const MAKERS = [
  {name: 'Qwen3.5 4B', logo: 'qwen', maker: {name: 'Alibaba'}},
  {name: 'Gemma 4 12B', logo: 'google', maker: {name: 'Google'}},
  {name: 'Nomic Embed', logo: 'nomic', maker: {name: 'Nomic'}},
  {name: 'Whisper small', logo: 'openai', maker: {name: 'OpenAI'}},
  {name: 'Kokoro 82M', logo: 'huggingface', maker: {name: 'hexgrad'}},
  {name: 'FLUX.2 klein', logo: 'bfl', maker: {name: 'Black Forest Labs'}},
  {name: 'Stable Diffusion', logo: 'stability', maker: {name: 'Stability AI'}},
  {name: 'Llama', logo: 'meta', maker: {name: 'Meta'}},
  {name: 'Mistral', logo: 'mistral', maker: {name: 'Mistral AI'}},
  {name: 'Gemma (40 px up)', logo: 'gemma', maker: {name: 'Google'}},
  {name: 'Gemini (external)', logo: 'gemini', maker: {name: 'Google'}},
  {name: 'GPT-5', logo: 'openai', maker: {name: 'OpenAI'}},
  {name: 'OpenRouter', logo: 'openrouter', maker: {name: 'OpenRouter'}},
  {name: 'Runpod server', logo: 'runpod', maker: {name: 'Runpod'}},
  {name: 'Modal server', logo: 'modal', maker: {name: 'Modal'}},
  {name: 'Claude (cloud)', logo: 'cloud', maker: {name: 'Anthropic'}},
  {name: 'SDXS 512', logo: 'huggingface', maker: {name: 'IDKiro'}},
  {name: 'RTX 3060', logo: 'nvidia', maker: {name: 'NVIDIA'}},
];

function ModelMarks() {
  const [chosen, setChosen] = useState('qwen');
  const choices = MAKERS.slice(0, 4).map(model => ({
    ...model,
    variant: model.logo,
    features: ['tools', 'reasoning'],
  }));
  return (
    <div className="space-y-6">
      <ul className="grid gap-x-6 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
        {MAKERS.map(model => (
          <li key={model.name} className="flex items-center gap-3">
            <ModelMark model={model} />
            <ModelMark model={model} size={20} />
            <ModelMark model={model} size={16} />
            <span className="min-w-0 text-caption">
              <span className="block truncate">{model.name}</span>
              <span className="block truncate font-mono text-xs text-muted-foreground">
                {model.logo}
              </span>
            </span>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-2 rounded-(--radius-composer) border bg-card p-2.5 shadow-sm">
        <ModelChip
          models={{
            current: choices.find(model => model.variant === chosen) ?? null,
            choices,
            canChange: true,
          }}
          onChange={setChosen}
          onManage={() => toast('Manage models')}
        />
        <ModelChip
          models={{current: choices[1], choices: [], canChange: false}}
          onChange={() => {}}
          onManage={() => {}}
        />
      </div>
    </div>
  );
}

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
            <p className="text-title leading-tight font-semibold tracking-tight">
              Page title, 28 semibold
            </p>
            <p className="text-2xl font-semibold tracking-tight">
              Figure or dialog title, 24 semibold
            </p>
            <p className="text-base font-semibold tracking-tight">
              Section title, 16 semibold
            </p>
            <p>Body, 14 regular. Inter for everything people read.</p>
            <p className="text-muted-foreground">
              Secondary, 14 muted. Models load when a module needs them.
            </p>
            <p className="font-mono text-caption">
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

        <Section title="Art">
          <p className="max-w-prose text-muted-foreground">
            The only colour besides state and other products’ logos. Each
            first-party surface has its own scene; anything else gets a cover
            seeded by its id.
          </p>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {ART_SCENES.map(scene => (
              <figure key={scene.key} className="space-y-2">
                <Art scene={scene.key} className="aspect-[16/10] rounded-2xl" />
                <figcaption>
                  <span className="font-medium">{scene.name}</span>{' '}
                  <span className="font-mono text-xs text-muted-foreground">
                    {scene.key}
                  </span>
                  <span className="block text-caption text-muted-foreground">
                    {scene.story}
                  </span>
                </figcaption>
              </figure>
            ))}
          </div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-5">
            {SEEDS.map(seed => (
              <figure key={seed} className="space-y-1.5">
                <Art seed={seed} className="aspect-[16/10] rounded-xl" />
                <figcaption className="font-mono text-xs text-muted-foreground">
                  {seed}
                </figcaption>
              </figure>
            ))}
          </div>
        </Section>

        <Section title="Status and badges">
          <div className="flex flex-wrap items-center gap-5">
            <StatusDot state="progress" label="42%" />
            <StatusDot state="pending" label="Starting" />
            <StatusDot state="off" label="Off" />
            <StatusDot state="warning" label="Restarting" />
            <StatusDot state="failed" label="Failed" />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="default">Default</Badge>
            <Badge>Secondary</Badge>
            <Badge variant="outline">Outline</Badge>
            <Badge variant="warning">Restarting</Badge>
            <Badge variant="destructive">Can’t run</Badge>
            <Avatar name="Ada Marchetti" />
            <ModuleTile
              module={{id: 'voice', icon: 'mic', first_party: true}}
            />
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
          <SectionLabel
            icon={<BoxesIcon />}
            action={
              <Button size="sm" variant="ghost">
                Edit
              </Button>
            }
          >
            Section label
          </SectionLabel>
          <Tabs defaultValue="one">
            <TabsList>
              <TabsTrigger value="one">
                <GaugeIcon />
                Overview
              </TabsTrigger>
              <TabsTrigger value="two">
                <LibraryIcon />
                Library
              </TabsTrigger>
              <TabsTrigger value="three">Assignments</TabsTrigger>
            </TabsList>
            <TabsContent value="one" className="mt-4 text-muted-foreground">
              Tab content fades in.
            </TabsContent>
            <TabsContent value="two" className="mt-4 text-muted-foreground">
              The library.
            </TabsContent>
            <TabsContent value="three" className="mt-4 text-muted-foreground">
              The assignments.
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

        <Section title="Chat">
          <ChatSamples />
        </Section>

        <Section title="Model logos">
          <ModelMarks />
        </Section>

        <Section title="Model plan">
          <div className="max-w-2xl">
            <ModelPlanView plan={PLAN} />
          </div>
        </Section>

        <Section title="Empty and error">
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <EmptyState
              icon={<LayoutGridIcon />}
              title="No modules yet"
              description="Modules add features to Bloom."
              action={<Button>Install a module</Button>}
            />
            <ErrorState
              error={new Error('It may still be starting. Try again.')}
              onRetry={() => {}}
            />
          </div>
        </Section>
      </div>
    </div>
  );
}
