import {CloudIcon} from 'lucide-react';

import {cn} from '../cn';

// The files are the owners' marks, unaltered (sources in the docs). A mark
// with a `dark` file is black or white only: `light` is the one for light
// backgrounds. The coloured marks read on both themes, so they have one.
const LOGOS = {
  bfl: {
    label: 'Black Forest Labs',
    light: new URL('../logos/bfl-light.svg', import.meta.url).href,
    dark: new URL('../logos/bfl-dark.svg', import.meta.url).href,
  },
  claude: {
    label: 'Claude',
    light: new URL('../logos/claude.svg', import.meta.url).href,
  },
  codex: {
    label: 'Codex',
    light: new URL('../logos/codex-light.svg', import.meta.url).href,
    dark: new URL('../logos/codex-dark.svg', import.meta.url).href,
  },
  cursor: {
    label: 'Cursor',
    light: new URL('../logos/cursor-light.svg', import.meta.url).href,
    dark: new URL('../logos/cursor-dark.svg', import.meta.url).href,
  },
  docker: {
    label: 'Docker',
    light: new URL('../logos/docker.svg', import.meta.url).href,
  },
  gemini: {
    label: 'Gemini',
    light: new URL('../logos/gemini.svg', import.meta.url).href,
  },
  gemma: {
    label: 'Gemma',
    light: new URL('../logos/gemma.svg', import.meta.url).href,
  },
  github: {
    label: 'GitHub',
    light: new URL('../logos/github-light.svg', import.meta.url).href,
    dark: new URL('../logos/github-dark.svg', import.meta.url).href,
  },
  google: {
    label: 'Google',
    light: new URL('../logos/google.svg', import.meta.url).href,
  },
  huggingface: {
    label: 'Hugging Face',
    light: new URL('../logos/huggingface.svg', import.meta.url).href,
  },
  mcp: {
    label: 'Model Context Protocol',
    light: new URL('../logos/mcp-light.svg', import.meta.url).href,
    dark: new URL('../logos/mcp-dark.svg', import.meta.url).href,
  },
  meta: {
    label: 'Meta',
    light: new URL('../logos/meta.svg', import.meta.url).href,
  },
  mistral: {
    label: 'Mistral AI',
    light: new URL('../logos/mistral.svg', import.meta.url).href,
  },
  modal: {
    label: 'Modal',
    light: new URL('../logos/modal.svg', import.meta.url).href,
  },
  nomic: {
    label: 'Nomic',
    light: new URL('../logos/nomic-light.svg', import.meta.url).href,
    dark: new URL('../logos/nomic-dark.svg', import.meta.url).href,
  },
  nvidia: {
    label: 'NVIDIA',
    light: new URL('../logos/nvidia.svg', import.meta.url).href,
  },
  openai: {
    label: 'OpenAI',
    light: new URL('../logos/openai-light.svg', import.meta.url).href,
    dark: new URL('../logos/openai-dark.svg', import.meta.url).href,
  },
  openrouter: {
    label: 'OpenRouter',
    light: new URL('../logos/openrouter-light.svg', import.meta.url).href,
    dark: new URL('../logos/openrouter-dark.svg', import.meta.url).href,
  },
  qwen: {
    label: 'Qwen',
    light: new URL('../logos/qwen.svg', import.meta.url).href,
  },
  runpod: {
    label: 'Runpod',
    light: new URL('../logos/runpod-light.svg', import.meta.url).href,
    dark: new URL('../logos/runpod-dark.svg', import.meta.url).href,
  },
  stability: {
    label: 'Stability AI',
    light: new URL('../logos/stability.svg', import.meta.url).href,
  },
} satisfies Record<string, {label: string; light: string; dark?: string}>;

type BrandName = keyof typeof LOGOS;

// Padding is fixed per size: a percentage would follow the parent's width.
const SIZES = {
  20: 'size-5 rounded-sm p-1',
  36: 'size-9 rounded-md p-2',
  64: 'size-16 rounded-xl p-3.5',
};

/** A mark's file, or its light and dark pair, filling its box. */
function LogoImage({name, alt = ''}: {name: BrandName; alt?: string}) {
  const logo: {light: string; dark?: string} = LOGOS[name];
  const image = 'size-full object-contain';
  return (
    <>
      <img
        src={logo.light}
        alt={alt}
        draggable={false}
        className={cn(image, logo.dark && 'dark:hidden')}
      />
      {logo.dark && (
        <img
          src={logo.dark}
          alt={alt}
          draggable={false}
          className={cn(image, 'hidden dark:block')}
        />
      )}
    </>
  );
}

/**
 * Another product's logo in a neutral tile, so every mark gets the same
 * frame and the colourful ones stay contained. Always show the product's
 * name in text beside it: the logo alone is decoration.
 */
function BrandLogo({
  name,
  size = 36,
  className,
}: {
  name: BrandName;
  /** 20 inline, 36 in rows, 64 on cards. */
  size?: 20 | 36 | 64;
  className?: string;
}) {
  return (
    <span
      data-brand={name}
      className={cn(
        'inline-flex shrink-0 items-center justify-center border bg-card',
        SIZES[size],
        className,
      )}
    >
      <LogoImage name={name} />
    </span>
  );
}

/** The product's name, for a logo's caption. */
const brandLabel = (name: BrandName): string => LOGOS[name].label;

/** What `MakerLogo` needs of a catalog model. */
interface LogoModel {
  /**
   * A `BrandName`; `cloud` is a neutral mark for a cloud provider whose
   * logo may not be shown; anything else shows Hugging Face's.
   */
  logo?: string;
  maker?: {name: string} | null;
}

// The mark is 55% of the plate's side.
const PLATES = {
  28: 'size-7 p-1.5',
  40: 'size-10 p-[0.5625rem]',
  48: 'size-12 p-[0.6875rem]',
};

/**
 * A model's mark: its family's, else its maker's, else Hugging Face's.
 * `plate` puts it on a muted tile (40 in lists, 28 in menus, 48 heading a
 * model); `bare` is the 16 px mark alone, for chips and select triggers.
 * Never tinted, never on art.
 */
function MakerLogo({
  model,
  variant = 'plate',
  size = 40,
  className,
}: {
  model: LogoModel;
  variant?: 'plate' | 'bare';
  size?: 28 | 40 | 48;
  className?: string;
}) {
  const frame = cn(
    'inline-flex shrink-0 items-center justify-center',
    variant === 'bare'
      ? 'size-4'
      : cn('rounded-(--radius-item) bg-muted', PLATES[size]),
    className,
  );
  if (model.logo === 'cloud') {
    return (
      <span
        data-brand="cloud"
        role="img"
        aria-label={model.maker?.name ?? 'Cloud provider'}
        className={cn(frame, 'text-muted-foreground')}
      >
        <CloudIcon className="size-full" />
      </span>
    );
  }
  const name: BrandName =
    model.logo && model.logo in LOGOS
      ? (model.logo as BrandName)
      : 'huggingface';
  const label = LOGOS[name].label;
  const maker = model.maker?.name;
  // Hugging Face's mark stands in for a maker without one: it names no one.
  const alt =
    name === 'huggingface'
      ? (maker ?? '')
      : !maker || maker === label
        ? label
        : `${label}, by ${maker}`;
  return (
    <span data-brand={name} className={frame}>
      <LogoImage name={name} alt={alt} />
    </span>
  );
}

export {BrandLogo, brandLabel, MakerLogo, type BrandName, type LogoModel};
