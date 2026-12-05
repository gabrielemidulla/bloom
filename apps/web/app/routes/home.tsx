import {
  ActivityIcon,
  AudioLinesIcon,
  BoxesIcon,
  CircleAlertIcon,
  CircleHelpIcon,
  CpuIcon,
  DownloadIcon,
  HardDriveIcon,
  ImageIcon,
  LanguagesIcon,
  LayoutGridIcon,
  PenLineIcon,
  PlugIcon,
  PowerIcon,
  RotateCwIcon,
  UserPlusIcon,
} from 'lucide-react';
import {useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {Link, useNavigate, useSearchParams} from 'react-router';

import {
  Advanced,
  Art,
  BloomIcon,
  Button,
  cn,
  Skeleton,
  useAdvanced,
} from '@bloom/ui';
import {
  Composer,
  ComposerControl,
  ComposerDock,
  DOCK,
  ModelChip,
  ThinkingMark,
  ThinkToggle,
  usePhoneWidth,
} from '@bloom/ui/chat';
import {ErrorState} from '@bloom/ui/page';
import {CHAT} from '~/components/chats';
import {
  isEnabled,
  isUsable,
  ModuleArt,
  ModuleDownloadProgress,
  ModuleTile,
} from '~/components/module-bits';
import {useChatStage} from '~/components/shell/chat-stage';
import {slotModelsOf} from '~/components/slot-models';
import {useCrumbs} from '~/components/shell/crumbs';
import {
  useBindRole,
  useCan,
  useCatalog,
  useConnectors,
  useCurrentUser,
  useDownloads,
  useHardware,
  useLoaded,
  useModules,
  useRoles,
  useStartDownload,
  useStorage,
} from '~/data/queries';
import type {Me, Module} from '~/data/types';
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
const MAKE_AN_IMAGE: Prompt = {
  icon: ImageIcon,
  label: 'Make an image',
  prompt: 'Make an image for me. Ask me what it should show first.',
};

const DRAFT_AN_EMAIL: Prompt = {
  icon: PenLineIcon,
  label: 'Draft an email',
  prompt: 'Help me draft an email.',
};

const EXPLAIN_SIMPLY: Prompt = {
  icon: LanguagesIcon,
  label: 'Explain something simply',
  prompt: 'Explain something to me simply. Ask me what first.',
};

/**
 * Four suggestions for what the person may do and has. For admins, Advanced
 * swaps the everyday ones for the machine's.
 */
function prompts(
  me: Me,
  has: {voice: boolean; images: boolean},
  advanced: boolean,
): Prompt[] {
  const images = has.images ? [MAKE_AN_IMAGE] : [];
  if (can(me, 'models:manage') || can(me, 'modules:manage')) {
    return [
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
      ...(advanced
        ? [
            {
              icon: DownloadIcon,
              label: 'Find a model that fits my GPU',
              prompt:
                'Which models fit my GPU best? Recommend one to download.',
            },
            {
              icon: ActivityIcon,
              label: 'What’s using memory?',
              prompt:
                'Which models are loaded right now, and how much memory do they use?',
            },
          ]
        : [DRAFT_AN_EMAIL, ...images, EXPLAIN_SIMPLY]),
    ].slice(0, 4);
  }
  return [
    has.voice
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
    ...images,
    DRAFT_AN_EMAIL,
    EXPLAIN_SIMPLY,
    {
      icon: CircleHelpIcon,
      label: 'What can you do here?',
      prompt: 'What can you do for me in Bloom?',
    },
  ]
    .filter(
      (prompt, index, all) =>
        all.findIndex(other => other.label === prompt.label) === index,
    )
    .slice(0, 4);
}

/** The model behind the Assistant: its slot's role. */
function useChatModels() {
  const roles = useRoles().data;
  const catalog = useCatalog().data;
  const manage = useCan('models:manage');
  const choose = useCan('models:choose');
  return roles && catalog
    ? slotModelsOf(
        catalog,
        roles,
        {role: `${CHAT}.assistant`, capability: 'chat'},
        manage && choose,
      )
    : undefined;
}

function ConnectorsChip() {
  const connectors = useConnectors();
  const navigate = useNavigate();
  const count = connectors.data?.filter(item => item.enabled).length ?? 0;
  if (!count) return null;
  return (
    <ComposerControl
      aria-label={`${count} connectors`}
      onClick={() => void navigate('/connectors', {viewTransition: true})}
    >
      <PlugIcon />
      {count}
    </ComposerControl>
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

/** Whether a chat model is downloaded; undefined until the catalog says. */
function useHasChatModel(): boolean | undefined {
  const me = useCurrentUser();
  const catalog = useCatalog();
  // Without `models:read` nobody can say; the Assistant says when it asks.
  if (!can(me, 'models:read')) return true;
  return catalog.data?.models.some(
    model =>
      model.capability === 'chat' &&
      model.variants.some(variant => variant.downloaded),
  );
}

/**
 * Said where you would type while no chat model is downloaded. Simple
 * offers the one that fits this machine best; Advanced also lets you choose.
 */
function NoChatModel() {
  const me = useCurrentUser();
  const catalog = useCatalog().data;
  const downloads = useDownloads().data;
  const start = useStartDownload();
  const icon = <BoxesIcon className="size-4 shrink-0 text-muted-foreground" />;
  if (!can(me, 'models:manage')) {
    return (
      <>
        {icon}
        <span className="flex-1">Bloom isn’t ready yet. Ask your admin.</span>
      </>
    );
  }
  const chat = catalog?.models.filter(model => model.capability === 'chat');
  const best = chat
    ?.flatMap(model => model.variants)
    .filter(variant => variant.fit.kind !== 'none')
    .sort(
      (a, b) =>
        Number(b.fit.kind === 'gpu') - Number(a.fit.kind === 'gpu') ||
        b.quality - a.quality,
    )[0];
  const downloading = downloads?.find(
    download =>
      download.status === 'running' &&
      chat?.some(model => model.id === download.model),
  );
  return (
    <>
      {icon}
      <span className="flex-1">
        {downloading
          ? `Getting a chat model · ${Math.floor(
              (100 * downloading.bytes_done) /
                Math.max(downloading.bytes_total, 1),
            )}%`
          : 'Bloom needs a chat model.'}
      </span>
      {best && !downloading && (
        <Button
          size="sm"
          disabled={start.isPending}
          onClick={() => start.mutate(best.id)}
        >
          Download ·{' '}
          {formatBytes(
            best.source.files.reduce((sum, file) => sum + file.bytes, 0),
          )}
        </Button>
      )}
      <Advanced>
        <Button size="sm" variant={best ? 'ghost' : 'default'} asChild>
          <Link to="/models?tab=library&capability=chat" viewTransition>
            Choose one
          </Link>
        </Button>
      </Advanced>
    </>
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

/**
 * One line about the machine, for those who look after it. Simple says only
 * what needs them; Advanced adds the measurements.
 */
function Glance({modules}: {modules: Module[] | undefined}) {
  const me = useCurrentUser();
  const advanced = useAdvanced();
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
    advanced?: boolean;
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
            advanced: true,
          },
        ]
      : []),
    ...(loaded
      ? [
          {
            to: '/models',
            icon: BoxesIcon,
            label: loaded.length ? `${loaded.length} loaded` : 'Nothing loaded',
            advanced: true,
          },
        ]
      : []),
    ...(storage && !diskTight
      ? [
          {
            to: '/models?tab=storage',
            icon: HardDriveIcon,
            label: `${formatBytes(storage.disk_free_bytes)} free`,
            advanced: true,
          },
        ]
      : []),
    ...(modules && can(me, 'modules:read')
      ? [
          {
            to: '/modules',
            icon: LayoutGridIcon,
            label: `${modules.filter(isEnabled).length} modules on`,
            advanced: true,
          },
        ]
      : []),
  ];
  const shown = chips.filter(chip => advanced || !chip.advanced);
  if (!hardware.data) {
    return advanced ? (
      <Skeleton className="mx-auto h-7 w-96 max-w-full rounded-full" />
    ) : null;
  }
  if (!shown.length) return null;
  return (
    <ul
      aria-label="This machine"
      className="flex flex-wrap justify-center gap-1.5"
    >
      {shown.map(chip => (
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

/** The person's other modules, one tap away: the way back to their things. */
function JumpBackIn({
  modules,
  className,
}: {
  modules: Module[];
  className?: string;
}) {
  return (
    <section aria-labelledby="jump-back-in" className={className}>
      <h3
        id="jump-back-in"
        className="mb-3 text-[0.8125rem] text-muted-foreground"
      >
        Jump back in
      </h3>
      <ul className="flex gap-3 overflow-x-auto max-sm:-mx-(--space-page) max-sm:px-(--space-page) max-sm:[scrollbar-width:none]">
        {modules.map(module => (
          <li key={module.id} className="w-32 shrink-0 sm:w-36">
            <Link
              to={`/m/${module.id}`}
              viewTransition
              className="group flex flex-col gap-2 rounded-xl outline-offset-4"
            >
              <ModuleArt
                module={module}
                className="aspect-[4/3] rounded-xl shadow-xs ring-1 ring-foreground/5 transition-transform duration-(--duration-base) ease-out group-hover:-translate-y-0.5"
              >
                <ModuleTile
                  module={module}
                  className="absolute bottom-2 left-2 size-8 rounded-lg bg-background/85 backdrop-blur-sm [&>svg]:size-4"
                />
              </ModuleArt>
              <span className="truncate px-0.5 text-[0.8125rem] font-medium">
                {module.name}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The composer's controls: the model, thinking longer, connectors. */
function ComposerTools({
  thinking,
  onThinking,
}: {
  thinking: boolean;
  onThinking: (on: boolean) => void;
}) {
  const me = useCurrentUser();
  const navigate = useNavigate();
  const models = useChatModels();
  const bind = useBindRole();
  return (
    <>
      {models && (
        <Advanced>
          <ModelChip
            models={models}
            caption="Bloom’s model, for everyone"
            onChange={variant =>
              bind.mutate({role: `${CHAT}.assistant`, variant})
            }
            onManage={() => void navigate('/models', {viewTransition: true})}
          />
        </Advanced>
      )}
      {models?.current?.features.includes('reasoning') && (
        <ThinkToggle on={thinking} onChange={onThinking} />
      )}
      {(can(me, 'connectors:use') || can(me, 'connectors:manage')) && (
        <ConnectorsChip />
      )}
    </>
  );
}

/** How long Home waits for the chat's page before it says so. */
const START_TIMEOUT_MS = 8000;

/** The handoff's moments: the frame shows, then the composer has landed. */
const REVEAL_AT_MS = 100;
const LANDED_AT_MS = 250;

type Phase =
  | {kind: 'idle'}
  | {kind: 'travel'; text: string; thinking: boolean; since: number}
  | {kind: 'stuck'; text: string};

/**
 * Hands a sent message to the chat's page, which takes over in place: the
 * composer travels to the dock while Home fades, the page fades in with the
 * message, and the URL follows once it has (see SPEC: Home → chat).
 */
function useHandoff(
  phase: Phase,
  setPhase: (phase: Phase) => void,
  /** Resolves once the composer is on its way, or has nowhere to go. */
  departure: () => Promise<unknown>,
  /** Resolves once the composer has stopped moving. */
  arrival: () => Promise<unknown>,
) {
  const stage = useChatStage();
  const navigate = useNavigate();
  const latest = useRef(stage);
  latest.current = stage;
  const ready = stage?.ready ?? false;
  const started = useRef(false);

  useEffect(() => {
    if (phase.kind !== 'travel') return;
    started.current = false;
    const timer = setTimeout(
      () => setPhase({kind: 'stuck', text: phase.text}),
      START_TIMEOUT_MS,
    );
    return () => clearTimeout(timer);
  }, [phase, setPhase]);

  useEffect(() => {
    if (phase.kind !== 'travel' || !ready || started.current) return;
    started.current = true;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const at = (ms: number) => (reduced ? 0 : ms);
    let landed = false;
    let path: string | undefined;
    let live = true;
    const finish = () => {
      if (!live || !landed || !path) return;
      live = false;
      // The page shows its composer under this one, which then goes: they
      // are in the same place, so nothing moves.
      latest.current?.focusComposer();
      requestAnimationFrame(() =>
        requestAnimationFrame(
          () => void navigate(`/m/${CHAT}${path}`, {replace: true}),
        ),
      );
    };
    // The page's work would hold up the travel's first frame (it shares
    // this thread): it starts once the composer is on its way.
    const handOver = () =>
      void latest.current
        ?.compose({
          text: phase.text,
          attachmentIds: [],
          agentId: null,
          thinking: phase.thinking,
        })
        .then(composed => {
          path = composed;
          finish();
        });
    const handedOver = departure().then(() => live && handOver());
    // Late (the page was not ready at send), it carries on from there.
    const late = Date.now() - phase.since;
    // Shown once it shows the message too.
    const reveal = setTimeout(
      () =>
        void handedOver.then(() =>
          requestAnimationFrame(() =>
            requestAnimationFrame(() => live && latest.current?.reveal()),
          ),
        ),
      at(Math.max(0, REVEAL_AT_MS - late)),
    );
    // No sooner than the spec's moment, and never mid-flight: a busy main
    // thread can start the travel late.
    const land = setTimeout(
      () =>
        void arrival().then(() => {
          landed = true;
          finish();
        }),
      at(Math.max(0, LANDED_AT_MS - late)),
    );
    return () => {
      live = false;
      clearTimeout(reveal);
      clearTimeout(land);
    };
  }, [phase, ready, navigate, departure, arrival]);
}

export default function Home() {
  useCrumbs({label: 'New chat'});
  const me = useCurrentUser();
  const modules = useModules();
  const stage = useChatStage();
  const hasChatModel = useHasChatModel();
  const [params, setParams] = useSearchParams();
  const [draft, setDraft] = useState('');
  const [thinking, setThinking] = useState(false);
  const [phase, setPhase] = useState<Phase>({kind: 'idle'});
  const [offset, setOffset] = useState(0);
  const [root, setRoot] = useState<HTMLDivElement | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const phone = usePhoneWidth(root);
  const arrival = useCallback(
    () =>
      Promise.allSettled(
        box.current?.getAnimations().map(animation => animation.finished) ?? [],
      ),
    [],
  );
  const departure = useCallback(
    () =>
      new Promise(resolve =>
        requestAnimationFrame(() =>
          Promise.allSettled(
            box.current?.getAnimations().map(animation => animation.ready) ??
              [],
          ).then(resolve),
        ),
      ),
    [],
  );
  useHandoff(phase, setPhase, departure, arrival);

  const assistant = modules.data?.find(module => module.id === CHAT);
  const usable = (id: string) => {
    const module = modules.data?.find(module => module.id === id);
    return module !== undefined && isUsable(module);
  };
  const ready = assistant !== undefined && isUsable(assistant);
  const advanced = useAdvanced();
  const others =
    modules.data?.filter(
      module =>
        module.id !== CHAT &&
        module.has_ui &&
        isUsable(module) &&
        (advanced || !module.advanced),
    ) ?? [];
  const away = phase.kind !== 'idle';

  const send = (text: string) => {
    if (away) return;
    setDraft('');
    setPhase({kind: 'travel', text, thinking, since: Date.now()});
  };

  // A question asked elsewhere (⌘K) arrives as `?prompt=` and is sent.
  const prompt = params.get('prompt');
  useEffect(() => {
    if (!prompt || !ready || hasChatModel === false) return;
    setParams({}, {replace: true});
    send(prompt);
  }, [prompt, ready, hasChatModel]);

  // The composer docks where the chat's page has its own, measured once
  // per send from where it stands then.
  useLayoutEffect(() => {
    if (phase.kind === 'idle') return setOffset(0);
    if (phone || !box.current) return;
    const area = stage?.area ?? document.body;
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    // The page fills the area inside its border, and docks from there.
    const inner =
      area.getBoundingClientRect().top + area.clientTop + area.clientHeight;
    const bottom = inner - parseFloat(DOCK.inset) * rem;
    setOffset(bottom - box.current.getBoundingClientRect().bottom);
  }, [phase.kind]);

  const fade = cn(
    'transition-opacity duration-(--duration-fast) ease-out',
    away && 'pointer-events-none opacity-0',
  );

  const composer = modules.isPending ? (
    <Skeleton className="h-36 rounded-(--radius-composer)" />
  ) : (
    <div className="flex flex-col gap-3">
      {!away && <AssistantState assistant={assistant} />}
      <div
        ref={box}
        className="relative z-30 transition-transform duration-(--duration-slow) ease-out"
        style={{transform: offset ? `translateY(${offset}px)` : undefined}}
      >
        {phase.kind === 'travel' && !stage?.ready && (
          <ThinkingMark className="absolute bottom-full mb-4 left-4.5" />
        )}
        {phase.kind === 'stuck' && (
          <ErrorState
            className="absolute bottom-full mb-3 w-full"
            title="The assistant didn’t start"
            error={
              new Error('Its page did not answer. It may still be starting.')
            }
            onRetry={() => {
              setDraft(phase.text);
              setPhase({kind: 'idle'});
            }}
          />
        )}
        <Composer
          label="Ask Bloom"
          value={draft}
          onValueChange={setDraft}
          onSend={send}
          lines={away ? 1 : 3}
          working={away}
          disabled={!ready || hasChatModel === false}
          autoFocus={!phone && ready}
          placeholder={
            away ? 'Tell Bloom what to change' : 'Ask, or tell Bloom what to do'
          }
          notice={hasChatModel === false && <NoChatModel />}
          tools={
            can(me, 'models:read') || can(me, 'connectors:use') ? (
              <div className={cn('flex min-w-0 items-center gap-1', fade)}>
                {can(me, 'models:read') ? (
                  <ComposerTools thinking={thinking} onThinking={setThinking} />
                ) : (
                  <ConnectorsChip />
                )}
              </div>
            ) : undefined
          }
        />
      </div>
    </div>
  );

  const suggestions = ready && hasChatModel !== false && (
    <ul
      aria-label="Suggestions"
      className={cn(
        'grid gap-2 sm:grid-cols-2 max-sm:-mx-4 max-sm:flex max-sm:overflow-x-auto max-sm:px-4 max-sm:[scrollbar-width:none]',
        fade,
      )}
    >
      {prompts(
        me,
        {voice: usable('voice'), images: usable('images')},
        advanced,
      ).map(prompt => (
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
      ))}
    </ul>
  );

  return (
    <div ref={setRoot} className="relative flex flex-1 flex-col">
      {/* The light opens behind the composer, and fades into the page. */}
      <Art
        scene="home"
        className={cn(
          'pointer-events-none absolute inset-x-0 top-0 h-[40rem] transition-opacity duration-(--duration-slow) ease-out [mask-image:linear-gradient(#000_50%,transparent)] max-md:h-[26rem]',
          away && 'opacity-35',
        )}
      />
      <div
        className="relative flex flex-1 flex-col pt-[calc(3.5rem+min(10dvh,5.5rem))] pb-8 max-md:pt-20"
        style={{
          paddingInline: phone ? DOCK.phoneGutter : DOCK.gutter,
          // On a phone the composer is docked already: keep clear of it.
          paddingBottom: phone ? '12rem' : undefined,
        }}
      >
        <div
          className="mx-auto flex w-full flex-1 flex-col"
          style={{maxWidth: DOCK.width}}
        >
          <div
            className={cn(
              'mb-8 flex flex-col items-center gap-4 text-center max-md:mb-6',
              fade,
            )}
          >
            <BloomIcon className="size-10" />
            <h2 className="text-[2rem] leading-tight font-semibold tracking-tight max-md:text-2xl">
              {greeting()}, {me.name.split(' ')[0]}
            </h2>
          </div>

          {others.length > 0 && (
            <JumpBackIn
              modules={others}
              className={cn(
                'order-1 mt-14 max-md:order-none max-md:mt-0',
                fade,
              )}
            />
          )}

          <div className="flex flex-col gap-4 max-md:mt-auto">
            {!phone && composer}
            {suggestions}
          </div>

          {can(me, 'models:read') && (
            <div
              className={cn(
                'order-2 mt-auto w-[min(48rem,calc(100vw-22rem))] self-center pt-12 max-md:hidden',
                fade,
              )}
            >
              <Glance modules={modules.data} />
            </div>
          )}
        </div>
      </div>
      {phone && (
        <ComposerDock phone className="z-30">
          {composer}
        </ComposerDock>
      )}
    </div>
  );
}
