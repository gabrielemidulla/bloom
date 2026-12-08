const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

/** Formats a byte count the way model files are talked about: `4.7 GB`. */
export function formatBytes(bytes: number): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < UNITS.length - 1) {
    value /= 1000;
    unit++;
  }
  const digits = value >= 100 || unit < 2 ? 0 : 1;
  return `${Number(value.toFixed(digits))} ${UNITS[unit]}`;
}

const COMPACT = new Intl.NumberFormat('en', {
  notation: 'compact',
  maximumSignificantDigits: 3,
});
const FULL = new Intl.NumberFormat('en');

/** A count at a glance, `12.3K`, or in full, `12,345`. */
export function formatCount(count: number, full = false): string {
  return (full ? FULL : COMPACT).format(count);
}

/**
 * Formats memory as the model manager counts it, in MiB, the way people say
 * it: `844 MB`, `12 GB`.
 */
export function formatMemory(mb: number): string {
  if (mb < 1024) return `${Math.round(mb)} MB`;
  const gb = mb / 1024;
  return `${Number(gb.toFixed(gb >= 100 ? 0 : 1))} GB`;
}

const RELATIVE = new Intl.RelativeTimeFormat('en', {numeric: 'auto'});
const STEPS: Array<[Intl.RelativeTimeFormatUnit, number]> = [
  ['year', 31_536_000],
  ['month', 2_592_000],
  ['day', 86_400],
  ['hour', 3600],
  ['minute', 60],
];

/** `3 hours ago`, `in 9 minutes`, `now`. */
export function formatRelative(iso: string): string {
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  for (const [unit, size] of STEPS) {
    if (Math.abs(seconds) >= size) {
      return RELATIVE.format(Math.round(seconds / size), unit);
    }
  }
  return 'just now';
}

/**
 * `Jun 18, 2025`, the day as the server dated it: in UTC, so a date-only
 * one (midnight UTC) is not the day before west of Greenwich.
 */
export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString('en', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
}
