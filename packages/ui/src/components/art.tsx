import {cn} from '../cn';

/**
 * A soft shape on a 100×100 field: centre, radii, colour and an optional
 * rotation in degrees. Order is back to front.
 */
type Form = readonly [
  cx: number,
  cy: number,
  rx: number,
  ry: number,
  colour: string,
  rotate?: number,
];

/** A painting: a ground and the forms laid on it. */
interface Painting {
  ground: string;
  forms: readonly Form[];
}

/**
 * A composed scene. Each one tells a small story, never shown to anyone,
 * that the colours come from. `dark` is the same story told for the dark
 * theme, for scenes that sit behind text on the page.
 */
interface Scene extends Painting {
  name: string;
  story: string;
  dark?: Painting;
}

const SCENES = {
  // The assistant module: something waking up, ready to help.
  chat: {
    name: 'First light',
    story: 'The minute before sunrise, the sky warming at the horizon.',
    ground: '#1d2247',
    forms: [
      [50, 8, 90, 34, '#2b2f6b'],
      [50, 52, 80, 16, '#8a5a9c'],
      [50, 64, 60, 12, '#f08f6a'],
      [50, 70, 26, 10, '#ffd49a'],
      [50, 104, 90, 28, '#141a36'],
    ],
  },
  voice: {
    name: 'Breath',
    story: 'A warm voice spreading into cool evening air.',
    ground: '#aebfd0',
    forms: [
      [24, 56, 74, 62, '#c9c3d6'],
      [24, 56, 54, 44, '#eab9b0'],
      [24, 56, 34, 28, '#f39a78'],
      [24, 56, 15, 13, '#ffe3c2'],
    ],
  },
  images: {
    name: 'Developing',
    story: 'A picture surfacing in a darkroom tray.',
    ground: '#0f1a2a',
    forms: [
      [50, 50, 70, 40, '#1e3d5c', -12],
      [56, 46, 40, 20, '#4f8fa6', -12],
      [60, 43, 22, 9, '#bfe3df', -12],
      [8, 96, 40, 26, '#0a111d'],
      [98, 4, 30, 22, '#0a111d'],
    ],
  },
  lab: {
    name: 'Bench lamp',
    story: 'Late at the workbench, one lamp split into colour by glass.',
    ground: '#101a1c',
    forms: [
      [50, 40, 90, 46, '#1d3236', 8],
      [30, 52, 26, 40, '#3f7f7a', -18],
      [52, 46, 22, 36, '#c9a24f', -6],
      [72, 52, 24, 38, '#b5566a', 12],
      [52, 30, 12, 10, '#f4e7c4'],
      [50, 104, 90, 26, '#0a1112'],
    ],
  },
  hello: {
    name: 'Garden, 9 a.m.',
    story: 'Low morning sun through new leaves: the first hello.',
    ground: '#e9eedb',
    forms: [
      [84, 10, 44, 34, '#fbf3cf'],
      [18, 86, 62, 34, '#8fb58a', 18],
      [70, 96, 50, 22, '#bcd3a6', -8],
      [0, 30, 26, 40, '#cfe0c0'],
    ],
  },
  notes: {
    name: 'Ink settling',
    story: 'Ink sinking through water onto warm paper.',
    ground: '#f3eadc',
    forms: [
      [50, 4, 80, 22, '#f8f2e8'],
      [44, 70, 50, 26, '#b9c2d3', 6],
      [40, 88, 44, 20, '#56678f', 4],
      [36, 104, 40, 16, '#27304f'],
    ],
  },
  music: {
    name: 'Last song',
    story: 'Amber stage lights through haze, the crowd in the dark below.',
    ground: '#160f1c',
    forms: [
      [50, 30, 80, 30, '#4a2a5e'],
      [26, 18, 20, 30, '#f2a04e', 20],
      [62, 12, 18, 32, '#e2603d', -14],
      [88, 22, 14, 26, '#f6c27a', 10],
      [50, 100, 90, 30, '#0d0912'],
    ],
  },
  // Home: the bloom opening. Light unfolds from a centre behind the
  // composer, through gold and coral petals into the cool sky of the hour
  // before sunrise; the composer is the bud the light comes from.
  home: {
    name: 'Opening',
    story: 'A bud parting at dawn, light spilling from its centre.',
    ground: '#dcdaf3',
    forms: [
      [50, 66, 96, 58, '#c4bff0'],
      [24, 58, 32, 42, '#f2a3c4', -28],
      [76, 58, 32, 42, '#f7ae8c', 28],
      [50, 76, 46, 28, '#f4bfd8'],
      [50, 54, 30, 20, '#ffcf98'],
      [50, 50, 14, 9, '#fff1d8'],
    ],
    dark: {
      ground: '#0c0b17',
      forms: [
        [50, 66, 96, 58, '#231d52'],
        [24, 58, 32, 42, '#5c2152', -28],
        [76, 58, 32, 42, '#6f3020', 28],
        [50, 76, 46, 28, '#3b2066'],
        [50, 54, 28, 18, '#a4582f'],
        [50, 50, 12, 8, '#e09a62'],
      ],
    },
  },
  // Sign in, set up, accept an invitation: arriving at your own machine.
  welcome: {
    name: 'Home at blue hour',
    story: 'Walking up to the house at dusk; one window is lit, waiting.',
    ground: '#1b2547',
    forms: [
      [50, 0, 90, 40, '#33407a'],
      [80, 30, 40, 30, '#6b6aa8'],
      [38, 66, 22, 26, '#f2a45e'],
      [38, 64, 10, 14, '#ffe0a8'],
      [70, 100, 80, 26, '#0f1530'],
      [0, 92, 40, 30, '#141c3b'],
    ],
  },
} as const satisfies Record<string, Scene>;

type SceneName = keyof typeof SCENES;

/**
 * Palettes for seeded art, each from a small story too. Ground first, then
 * colours from the back of the painting to its brightest light.
 */
const PALETTES: ReadonlyArray<readonly string[]> = [
  // Tidepool: rock, kelp, shallow water catching the sun.
  ['#123033', '#1f5a5a', '#3f8f86', '#9fd3c2', '#f1e7c4'],
  // Orchard at dusk: plum sky over late apricots.
  ['#2a1630', '#5a2b4f', '#b4566a', '#f0a074', '#ffd9a8'],
  // Lichen on granite after rain.
  ['#d9dccf', '#b9c4a4', '#8fa77a', '#e8e0b8', '#f6f2e2'],
  // Kiln: clay glowing through the spy hole.
  ['#2b1a14', '#6b2d1d', '#c2502c', '#f08a3c', '#ffd28a'],
  // Polar night with a thread of aurora.
  ['#0b1324', '#16284a', '#245e6e', '#4fc3a1', '#d4f5e3'],
  // Saffron market, morning shade under awnings.
  ['#f3e6cf', '#e9c98f', '#e0a64a', '#c9662f', '#fff4dc'],
  // Rain on a window, streetlights behind it.
  ['#202833', '#36465a', '#6f86a3', '#c7a77a', '#f2dfb6'],
  // Peony opening in a cold room.
  ['#efe8ee', '#dcc6d8', '#e8a3b8', '#c9667f', '#fff3f0'],
];

/** Where the light falls, as fractions to jitter: the composition. */
const COMPOSITIONS: ReadonlyArray<ReadonlyArray<readonly number[]>> = [
  // A horizon band with a glow on it.
  [
    [50, 10, 90, 34],
    [50, 56, 80, 16],
    [50, 64, 50, 10],
    [50, 68, 20, 8],
  ],
  // A light rising from a corner.
  [
    [30, 70, 80, 70],
    [26, 72, 54, 46],
    [24, 74, 32, 28],
    [22, 76, 14, 12],
  ],
  // Two lights drifting apart.
  [
    [50, 50, 90, 60],
    [30, 40, 34, 26],
    [72, 62, 30, 22],
    [70, 60, 12, 10],
  ],
  // A pool in the middle.
  [
    [50, 50, 70, 50],
    [50, 54, 46, 30],
    [52, 52, 26, 16],
    [54, 50, 10, 7],
  ],
  // A diagonal drift.
  [
    [20, 20, 60, 40],
    [50, 50, 50, 24],
    [74, 70, 30, 18],
    [80, 76, 12, 9],
  ],
];

function hash(text: string): number {
  let h = 2166136261;
  for (const char of text) h = Math.imul(h ^ char.charCodeAt(0), 16777619);
  return h >>> 0;
}

function random(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s ^ (s >>> 15), 2246822507) + 0x9e3779b9) >>> 0;
    return s / 4294967296;
  };
}

/** A painting of its own for anything without a scene: a module's id. */
function seeded(seed: string): Painting {
  const next = random(hash(seed));
  const [ground, ...colours] = PALETTES[hash(seed) % PALETTES.length];
  const composition = COMPOSITIONS[hash(`${seed}/c`) % COMPOSITIONS.length];
  const tilt = (next() - 0.5) * 40;
  return {
    ground,
    forms: composition.map(([cx, cy, rx, ry], index) => [
      cx + (next() - 0.5) * 16,
      cy + (next() - 0.5) * 16,
      rx,
      ry,
      colours[index],
      tilt,
    ]),
  };
}

const cache = new Map<string, string>();

/**
 * The painting as an SVG image: forms blurred, displaced by low noise and
 * blurred again, so colours melt with no edges. As an image it has its own
 * document (filter ids cannot collide) and the browser rasterises it once,
 * so a page of covers scrolls smoothly.
 */
function render(key: string, {ground, forms}: Painting): string {
  const cached = cache.get(key);
  if (cached) return cached;
  const seed = hash(key);
  const next = random(seed);
  const shapes = forms
    .map(
      ([cx, cy, rx, ry, colour, rotate = 0]) =>
        `<ellipse cx="${cx}" cy="${cy}" rx="${rx}" ry="${ry}" fill="${colour}" transform="rotate(${rotate} ${cx} ${cy})"/>`,
    )
    .join('');
  const frequency = `${(0.004 + next() * 0.003).toFixed(4)} ${(0.009 + next() * 0.006).toFixed(4)}`;
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" preserveAspectRatio="none">' +
    '<filter id="m" x="-60%" y="-60%" width="220%" height="220%" color-interpolation-filters="sRGB">' +
    '<feGaussianBlur stdDeviation="7"/>' +
    `<feTurbulence type="fractalNoise" baseFrequency="${frequency}" numOctaves="1" seed="${seed % 997}" result="n"/>` +
    '<feDisplacementMap in="SourceGraphic" in2="n" scale="22" xChannelSelector="R" yChannelSelector="G" result="d"/>' +
    '<feGaussianBlur in="d" stdDeviation="8"/>' +
    '</filter>' +
    `<rect width="100" height="100" fill="${ground}"/>` +
    `<g filter="url(#m)">${shapes}</g>` +
    '</svg>';
  const url = `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
  cache.set(key, url);
  return url;
}

/**
 * Bloom's art: colour melting on a grainy ground. The only colour in the
 * interface besides state and other products' logos. A first-party surface
 * names its `scene`; anything else passes a `seed` (a module's id) and gets
 * a cover of its own, the same every time.
 */
function Art({
  scene,
  seed,
  className,
  children,
  ...props
}: Omit<React.ComponentProps<'div'>, 'style'> & {
  scene?: SceneName;
  seed?: string;
}) {
  const named: Scene | undefined = scene && SCENES[scene];
  const light = named
    ? render(`scene/${scene}`, named)
    : render(`seed/${seed ?? ''}`, seeded(seed ?? ''));
  const dark = named?.dark ? render(`scene/${scene}/dark`, named.dark) : light;
  return (
    <div
      aria-hidden={children ? undefined : true}
      className={cn(
        'art relative isolate overflow-hidden bg-[image:var(--art-light)] bg-size-[100%_100%] motion-enter dark:bg-[image:var(--art-dark)]',
        className,
      )}
      style={{'--art-light': light, '--art-dark': dark} as React.CSSProperties}
      {...props}
    >
      {children}
    </div>
  );
}

/** The scenes, for the design page: what each one is and its story. */
const ART_SCENES = Object.entries(SCENES).map(([key, scene]) => ({
  key: key as SceneName,
  name: scene.name,
  story: scene.story,
}));

export {Art, ART_SCENES, type SceneName};
