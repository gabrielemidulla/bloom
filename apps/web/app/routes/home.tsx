import {
  ArrowUpIcon,
  AudioLinesIcon,
  BoxesIcon,
  CircleAlertIcon,
  CircleHelpIcon,
  CpuIcon,
  DownloadIcon,
  GaugeIcon,
  HardDriveIcon,
  LanguagesIcon,
  LayoutGridIcon,
  PenLineIcon,
  PlugIcon,
  PowerIcon,
  RotateCwIcon,
  UserPlusIcon,
} from 'lucide-react';
import {useRef, useState} from 'react';
import {Link, useNavigate} from 'react-router';

import {Art, Button, cn, Skeleton, Spinner} from '@bloom/ui';
import {BloomIcon} from '~/components/brand';
import {
  isEnabled,
  isUsable,
  ModuleDownloadProgress,
} from '~/components/module-bits';
import {askPath} from '~/components/shell/command-palette';
import {useCrumbs} from '~/components/shell/crumbs';
import {
  useCatalog,
  useConnectors,
  useCurrentUser,
  useHardware,
  useLoaded,
  useModelNames,
  useModules,
  useRoles,
  useStartDownload,
  useStorage,
} from '~/data/queries';
import type {CatalogVariant, Me, Module} from '~/data/types';
import {formatBytes, formatMemory} from '~/lib/format';

function greeting(): string {
  const hour = new Date().getHours();
  if (hour < 5) return 'Still up';
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

const can = (me: Me, permission: string) => me.permissions.includes(permission);

interface Prompt {
  icon: React.ComponentType;
  label: string;
  prompt: string;
}

/** Four ways to start, from what this person may actually do. */
function prompts(me: Me, voice: boolean): Prompt[] {
  if (can(me, 'models:manage') || can(me, 'modules:manage')) {
    return [
      {
        icon: DownloadIcon,
        label: 'Find a model that fits my GPU',
        prompt: 'Which models fit my GPU best? Recommend one to download.',
      },
      {
        icon: LayoutGridIcon,
        label: 'What can I install?',
        prompt: 'What modules can I add to Bloom, and what would each need?',
      },
      can(me, 'users:manage')
        ? {
            icon: UserPlusIcon,
            label: 'Invite someone',
            prompt: 'Help me invite someone to Bloom.',
          }
        : {
            icon: CircleHelpIcon,
            label: 'What can you do here?',
            prompt: 'What can you do for me in Bloom?',
          },
      {
        icon: GaugeIcon,
        label: 'What’s using memory?',
        prompt:
          'Which models are loaded right now, and how much memory do they use?',
      },
    ];
  }
  return [
    voice
      ? {
          icon: AudioLinesIcon,
          label: 'Summarise my last voice note',
          prompt: 'Summarise my last voice note.',
        }
      : {
          icon: LanguagesIcon,
          label: 'Translate a message',
          prompt: 'Help me translate a message.',
        },
    {
      icon: PenLineIcon,
      label: 'Draft an email',
      prompt: 'Help me draft an email.',
    },
    {
      icon: LanguagesIcon,
      label: 'Explain something simply',
      prompt: 'Explain something to me simply. Ask me what first.',
    },
    {
      icon: CircleHelpIcon,
      label: 'What can you do here?',
      prompt: 'What can you do for me in Bloom?',
    },
  ].filter(
    (prompt, index, all) =>
      all.findIndex(other => other.label === prompt.label) === index,
  );
}

/** The model behind the Assistant, as the system's default chat role. */
function ModelChip() {
  const roles = useRoles();
  const name = useModelNames();
  const model = roles.data?.find(role => role.role === 'chat.default')?.plan
    .model;
  if (!model) return null;
  return (
    <Link
      to="/models?tab=assignments"
      viewTransition
      className="flex h-8 min-w-0 items-center gap-1.5 rounded-full px-2.5 text-[0.8125rem] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
    >
      <BoxesIcon className="size-3.5 shrink-0" />
      <span className="truncate">{name(model)}</span>
    </Link>
  );
}

function ConnectorsChip() {
  const connectors = useConnectors();
  const count = connectors.data?.filter(item => item.enabled).length ?? 0;
  if (!count) return null;
  return (
    <Link
      to="/connectors"
      viewTransition
      aria-label={`${count} connectors`}
      className="flex h-8 items-center gap-1.5 rounded-full px-2.5 text-[0.8125rem] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
    >
      <PlugIcon className="size-3.5" />
      {count}
    </Link>
  );
}

function Composer({
  disabled,
  onSend,
}: {
  disabled: boolean;
  onSend: (prompt: string) => void;
}) {
  const me = useCurrentUser();
  const [text, setText] = useState('');
  const box = useRef<HTMLTextAreaElement>(null);
  const ready = text.trim().length > 0 && !disabled;

  function submit(event?: React.FormEvent) {
    event?.preventDefault();
    if (ready) onSend(text.trim());
  }

  return (
    <form
      onSubmit={submit}
      onClick={event => {
        if (event.target === event.currentTarget) box.current?.focus();
      }}
      className={cn(
        'relative rounded-2xl border bg-card shadow-sm transition-[border-color,opacity] focus-within:border-foreground/25',
        disabled && 'opacity-60',
      )}
    >
      <label htmlFor="ask" className="sr-only">
        Ask Bloom
      </label>
      <textarea
        id="ask"
        ref={box}
        rows={3}
        value={text}
        disabled={disabled}
        autoFocus={!disabled && window.matchMedia('(min-width: 48rem)').matches}
        onChange={event => setText(event.target.value)}
        onKeyDown={event => {
          // Enter mid-composition picks a character in an IME, not sends.
          if (
            event.key === 'Enter' &&
            !event.shiftKey &&
            !event.nativeEvent.isComposing
          ) {
            event.preventDefault();
            submit();
          }
        }}
        aria-label="Ask Bloom"
        placeholder="Ask, or tell Bloom what to do"
        className="block max-h-[40dvh] min-h-24 w-full resize-none bg-transparent px-5 pt-4 text-[0.9375rem] outline-none field-sizing-content placeholder:text-muted-foreground disabled:cursor-not-allowed"
      />
      <div className="flex items-center gap-1 px-2.5 pb-2.5">
        {can(me, 'models:read') && <ModelChip />}
        {(can(me, 'connectors:use') || can(me, 'connectors:manage')) && (
          <ConnectorsChip />
        )}
        <Button
          type="submit"
          size="icon-sm"
          aria-label="Send"
          disabled={!ready}
          className="ml-auto"
        >
          <ArrowUpIcon />
        </Button>
      </div>
    </form>
  );
}

/** A card in place of the composer's answer: why it can't answer yet. */
function Blocker({
  icon,
  title,
  detail,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  detail?: React.ReactNode;
  children?: React.ReactNode;
}) {
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-4 gap-y-3 rounded-2xl border bg-card p-4 shadow-xs motion-enter"
    >
      <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-muted [&_svg]:size-4">
        {icon}
      </span>
      <div className="min-w-0 flex-1 basis-48">
        <p className="font-medium">{title}</p>
        {detail && <div className="text-muted-foreground">{detail}</div>}
      </div>
      {children}
    </div>
  );
}

/** The best chat build for this machine: on the GPU first, then quality. */
function recommended(
  models: {name: string; capability: string; variants: CatalogVariant[]}[],
) {
  const options = models
    .filter(model => model.capability === 'chat')
    .flatMap(model =>
      model.variants
        .filter(variant => variant.fit.kind !== 'none')
        .map(variant => ({model, variant})),
    );
  return options.sort(
    (a, b) =>
      Number(b.variant.fit.kind === 'gpu') -
        Number(a.variant.fit.kind === 'gpu') ||
      b.variant.quality - a.variant.quality,
  )[0];
}

const sizeOf = (variant: CatalogVariant) =>
  variant.source.files.reduce((sum, file) => sum + file.bytes, 0);

/** Without a chat model, the Assistant cannot answer: offer one. */
function NeedsChatModel() {
  const me = useCurrentUser();
  const catalog = useCatalog();
  const start = useStartDownload();
  const models = catalog.data?.models ?? [];
  const hasChat = models.some(
    model =>
      model.capability === 'chat' &&
      model.variants.some(variant => variant.downloaded),
  );
  if (!catalog.data || hasChat) return null;
  const pick = recommended(models);
  return (
    <Blocker
      icon={<DownloadIcon />}
      title="Bloom needs a chat model"
      detail={
        pick
          ? `${pick.model.name} ${
              pick.variant.fit.kind === 'gpu' ? 'fits your GPU' : 'runs here'
            } · ${formatBytes(sizeOf(pick.variant))}`
          : 'No chat model in the catalog fits this machine.'
      }
    >
      {pick && can(me, 'models:manage') && (
        <Button
          disabled={start.isPending || start.isSuccess}
          onClick={() => start.mutate(pick.variant.id)}
        >
          {start.isPending || start.isSuccess ? <Spinner /> : <DownloadIcon />}
          {start.isSuccess ? 'Downloading' : 'Download'}
        </Button>
      )}
    </Blocker>
  );
}

/** The Assistant module off, or not ready: say so where you would type. */
function AssistantState({assistant}: {assistant: Module | undefined}) {
  const me = useCurrentUser();
  const manage = can(me, 'modules:manage');
  if (!assistant || !isEnabled(assistant)) {
    return (
      <Blocker
        icon={<PowerIcon />}
        title="The Assistant is off"
        detail={
          manage
            ? 'Turn it on to ask Bloom anything.'
            : 'Ask an admin to turn it on.'
        }
      >
        {manage && (
          <Button asChild>
            <Link to="/modules/chat" viewTransition>
              Turn on
            </Link>
          </Button>
        )}
      </Blocker>
    );
  }
  if (assistant.status === 'downloading') {
    return (
      <Blocker
        icon={<DownloadIcon />}
        title="The Assistant is getting its model"
        detail={<ModuleDownloadProgress module={assistant} className="mt-2" />}
      />
    );
  }
  if (!isUsable(assistant)) {
    return (
      <Blocker
        icon={<CircleAlertIcon className="text-destructive" />}
        title="The Assistant can’t start"
        detail={assistant.status_reason ?? 'Its logs say why.'}
      >
        {manage && (
          <Button asChild variant="secondary">
            <Link to="/modules/chat" viewTransition>
              Open
            </Link>
          </Button>
        )}
      </Blocker>
    );
  }
  return null;
}

/** One line about the machine, for those who look after it. */
function Glance({modules}: {modules: Module[] | undefined}) {
  const me = useCurrentUser();
  const hardware = useHardware();
  const loaded = useLoaded().data;
  const storage = useStorage().data;

  if (hardware.isError) {
    return (
      <p className="flex flex-wrap items-center justify-center gap-x-3 gap-y-2 text-[0.8125rem] text-muted-foreground">
        <CircleAlertIcon className="size-3.5 text-destructive" />
        The model manager isn’t responding.
        <Button
          variant="ghost"
          size="sm"
          onClick={() => void hardware.refetch()}
        >
          <RotateCwIcon />
          Retry
        </Button>
      </p>
    );
  }
  const gpu = hardware.data?.gpus[0];
  const failed = modules?.filter(module => module.status === 'failed') ?? [];
  const diskTight =
    storage && storage.disk_free_bytes < storage.disk_total_bytes * 0.05;
  const chips: {
    to: string;
    icon: React.ComponentType<{className?: string}>;
    label: string;
    tone?: 'warning' | 'destructive';
  }[] = [
    ...failed.map(module => ({
      to: `/modules/${module.id}`,
      icon: CircleAlertIcon,
      label: `${module.name} failed`,
      tone: 'destructive' as const,
    })),
    ...(diskTight
      ? [
          {
            to: '/models?tab=storage',
            icon: HardDriveIcon,
            label: 'Disk almost full',
            tone: 'warning' as const,
          },
        ]
      : []),
    ...(gpu
      ? [
          {
            to: '/models',
            icon: CpuIcon,
            label: `${gpu.name.replace(/^NVIDIA (GeForce )?/, '')} · ${formatMemory(
              gpu.total_mb - gpu.free_mb,
            )} / ${formatMemory(gpu.total_mb)}`,
          },
        ]
      : []),
    ...(loaded
      ? [
          {
            to: '/models',
            icon: BoxesIcon,
            label: loaded.length ? `${loaded.length} loaded` : 'Nothing loaded',
          },
        ]
      : []),
    ...(storage && !diskTight
      ? [
          {
            to: '/models?tab=storage',
            icon: HardDriveIcon,
            label: `${formatBytes(storage.disk_free_bytes)} free`,
          },
        ]
      : []),
    ...(modules && can(me, 'modules:read')
      ? [
          {
            to: '/modules',
            icon: LayoutGridIcon,
            label: `${modules.filter(isEnabled).length} modules on`,
          },
        ]
      : []),
  ];
  if (!hardware.data) {
    return <Skeleton className="mx-auto h-7 w-96 max-w-full rounded-full" />;
  }
  return (
    <ul
      aria-label="This machine"
      className="flex flex-wrap justify-center gap-1.5"
    >
      {chips.map(chip => (
        <li key={chip.label}>
          <Link
            to={chip.to}
            viewTransition
            className={cn(
              'flex h-7 items-center gap-1.5 rounded-full px-2.5 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground',
              chip.tone === 'destructive' && 'text-destructive',
              chip.tone === 'warning' && 'text-warning',
            )}
          >
            <chip.icon className="size-3.5" />
            {chip.label}
          </Link>
        </li>
      ))}
    </ul>
  );
}

export default function Home() {
  useCrumbs({label: 'New chat'});
  const me = useCurrentUser();
  const modules = useModules();
  const navigate = useNavigate();
  const assistant = modules.data?.find(module => module.id === 'chat');
  const voice = modules.data?.find(module => module.id === 'voice');
  const ready = assistant !== undefined && isUsable(assistant);
  const send = (prompt: string) =>
    void navigate(askPath(prompt), {viewTransition: true});

  return (
    <div className="relative flex flex-1 flex-col">
      <Art
        scene="home"
        className="pointer-events-none absolute inset-x-0 top-0 h-[34rem] [mask-image:radial-gradient(70%_70%_at_50%_30%,#000_20%,transparent_100%)] max-md:h-80"
      />
      <div className="relative mx-auto flex w-full max-w-2xl flex-1 flex-col px-(--space-page) pt-[min(16dvh,9rem)] pb-8 max-md:pt-6">
        <div className="mb-8 flex flex-col items-center gap-4 text-center max-md:mb-6">
          <BloomIcon className="size-10" />
          <h2 className="text-[2rem] leading-tight font-semibold tracking-tight max-md:text-2xl">
            {greeting()}, {me.name.split(' ')[0]}
          </h2>
        </div>

        <div className="flex flex-col gap-4 max-md:mt-auto max-md:flex-col-reverse">
          {modules.isPending ? (
            <Skeleton className="h-32 rounded-2xl" />
          ) : (
            <div className="flex flex-col gap-3">
              <AssistantState assistant={assistant} />
              {can(me, 'models:read') && <NeedsChatModel />}
              <Composer disabled={!ready} onSend={send} />
            </div>
          )}

          {ready && (
            <ul
              aria-label="Suggestions"
              className="grid gap-2 sm:grid-cols-2 max-sm:-mx-(--space-page) max-sm:flex max-sm:overflow-x-auto max-sm:px-(--space-page) max-sm:[scrollbar-width:none]"
            >
              {prompts(me, voice !== undefined && isUsable(voice)).map(
                prompt => (
                  <li key={prompt.label} className="max-sm:shrink-0">
                    <button
                      type="button"
                      onClick={() => send(prompt.prompt)}
                      className="flex h-11 w-full items-center gap-2.5 rounded-full border bg-background/70 px-4 text-left text-muted-foreground backdrop-blur-sm transition-colors hover:border-foreground/20 hover:text-foreground [&_svg]:size-4 [&_svg]:shrink-0"
                    >
                      <prompt.icon />
                      <span className="truncate">{prompt.label}</span>
                    </button>
                  </li>
                ),
              )}
            </ul>
          )}
        </div>

        {can(me, 'models:read') && (
          <div className="mt-8 w-[min(48rem,calc(100vw-22rem))] self-center max-md:hidden">
            <Glance modules={modules.data} />
          </div>
        )}
      </div>
    </div>
  );
}
