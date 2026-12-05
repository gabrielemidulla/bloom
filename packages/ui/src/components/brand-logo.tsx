import {cn} from '../cn';

// The files are the owners' marks, unaltered (sources in the docs). A mark
// with a `dark` file is black or white only: `light` is the one for light
// backgrounds. The coloured marks read on both themes, so they have one.
const LOGOS = {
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
  github: {
    label: 'GitHub',
    light: new URL('../logos/github-light.svg', import.meta.url).href,
    dark: new URL('../logos/github-dark.svg', import.meta.url).href,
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
  nvidia: {
    label: 'NVIDIA',
    light: new URL('../logos/nvidia.svg', import.meta.url).href,
  },
  openai: {
    label: 'OpenAI',
    light: new URL('../logos/openai-light.svg', import.meta.url).href,
    dark: new URL('../logos/openai-dark.svg', import.meta.url).href,
  },
} satisfies Record<string, {label: string; light: string; dark?: string}>;

type BrandName = keyof typeof LOGOS;

// Padding is fixed per size: a percentage would follow the parent's width.
const SIZES = {
  20: 'size-5 rounded-sm p-1',
  36: 'size-9 rounded-md p-2',
  64: 'size-16 rounded-xl p-3.5',
};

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
  const logo: {light: string; dark?: string} = LOGOS[name];
  const image = 'size-full object-contain';
  return (
    <span
      data-brand={name}
      className={cn(
        'inline-flex shrink-0 items-center justify-center border bg-card',
        SIZES[size],
        className,
      )}
    >
      <img
        src={logo.light}
        alt=""
        draggable={false}
        className={cn(image, logo.dark && 'dark:hidden')}
      />
      {logo.dark && (
        <img
          src={logo.dark}
          alt=""
          draggable={false}
          className={cn(image, 'hidden dark:block')}
        />
      )}
    </span>
  );
}

/** The product's name, for a logo's caption. */
const brandLabel = (name: BrandName): string => LOGOS[name].label;

export {BrandLogo, brandLabel, type BrandName};
