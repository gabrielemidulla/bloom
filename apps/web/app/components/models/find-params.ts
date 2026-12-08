import type {LibraryFilters} from '~/data/queries';
import type {LibraryCard} from '~/data/types';

export type Source = LibraryCard['source'];
export type Kind = NonNullable<LibraryCard['kind']>;
export type Sort = NonNullable<LibraryFilters['sort']>;
export type Period = NonNullable<LibraryFilters['period']>;
export type LoraType = NonNullable<LibraryFilters['lora_type']>;
export type Level = NonNullable<LibraryFilters['rating']>[number];

/** The orders each source has; Civitai keeps no time of last change. */
export const SORTS_OF: Record<Source, Sort[]> = {
  civitai: ['downloads', 'likes', 'trending', 'newest'],
  hf: ['downloads', 'likes', 'trending', 'newest', 'updated'],
};
const PERIODS: Period[] = ['all', 'year', 'month', 'week', 'day'];
const LORA_TYPES: LoraType[] = ['lora', 'locon', 'dora'];
/** The ratings, mildest first; PG-13 brings PG. */
export const LEVELS: Level[] = ['pg13', 'r', 'x', 'xxx'];

/** The ratings the admin's ceiling allows. */
export function levelsUpTo(ceiling: Level): Level[] {
  return LEVELS.slice(0, LEVELS.indexOf(ceiling) + 1);
}

// The model manager's limits, so a link never asks for a search it refuses.
const Q = /^[^]{1,100}$/u;
const FAMILY = /^[^]{1,64}$/u;
const TAG = /^[\p{L}\p{N}_][\p{L}\p{N}_ .-]{0,63}$/u;
const CREATOR = /^[\p{L}\p{N}_.-]{1,64}$/u;

const isOf = <T extends string>(values: readonly T[], value: string | null) =>
  values.includes(value as T) ? (value as T) : undefined;

const matching = (pattern: RegExp, value: string | null) =>
  value !== null && pattern.test(value) ? value : undefined;

/** A search as the address asks for it. */
export interface FindParams {
  kind: Kind;
  source: Source;
  q?: string;
  family?: string;
  sort?: Sort;
  period?: Period;
  tag?: string;
  creator?: string;
  type?: LoraType;
  /** Only these ratings: some, never all, of those the ceiling allows. */
  rating?: Level[];
}

/**
 * Reads the search from the address, as a shared link or a reload gives
 * it. What the model manager would refuse, or what this source, this
 * mode or the admin's `ceiling` has no control for, is left out rather
 * than failing the search: a filter in effect is always one the page
 * shows.
 */
export function readFind(
  params: URLSearchParams,
  advanced: boolean,
  ceiling: Level = 'pg13',
): FindParams {
  const source = isOf(['civitai', 'hf'] as const, params.get('source'));
  const kind = isOf(['lora', 'checkpoint'] as const, params.get('kind'));
  const at = source ?? 'civitai';
  const civitai = at === 'civitai';
  const loras = kind !== 'checkpoint';
  const allowed = levelsUpTo(ceiling);
  const rating = allowed.filter(level =>
    (params.get('rating') ?? '').split(',').includes(level),
  );
  return {
    kind: kind ?? 'lora',
    source: at,
    q: matching(Q, params.get('q')),
    family: matching(FAMILY, params.get('family')),
    sort: isOf(SORTS_OF[at], params.get('sort')),
    period: civitai ? isOf(PERIODS, params.get('period')) : undefined,
    tag: matching(TAG, params.get('tag')),
    creator: matching(CREATOR, params.get('creator')),
    // Its control is in Advanced only, and for LoRAs.
    type:
      civitai && advanced && loras
        ? isOf(LORA_TYPES, params.get('type'))
        : undefined,
    // Hugging Face rates nothing; none or all of what is allowed narrows
    // nothing.
    rating:
      civitai && rating.length > 0 && rating.length < allowed.length
        ? rating
        : undefined,
  };
}

/**
 * The cards of every page loaded, each once: a source can list a LoRA on
 * two pages as its numbers change. `grew` says whether the last page added
 * any, so loading on scroll stops at a page that added nothing.
 */
export function cardsOf(pages: ReadonlyArray<{items: LibraryCard[]}>): {
  cards: LibraryCard[];
  grew: boolean;
} {
  const seen = new Set<string>();
  const cards: LibraryCard[] = [];
  let grew = false;
  pages.forEach((page, index) => {
    const before = cards.length;
    for (const card of page.items) {
      const key = `${card.source}:${card.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      cards.push(card);
    }
    grew = index === pages.length - 1 && cards.length > before;
  });
  return {cards, grew};
}
