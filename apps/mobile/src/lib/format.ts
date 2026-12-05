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

/**
 * Formats memory as the model manager counts it, in MiB, the way people say
 * it: `844 MB`, `12 GB`.
 */
export function formatMemory(mb: number): string {
  if (mb < 1024) return `${Math.round(mb)} MB`;
  const gb = mb / 1024;
  return `${Number(gb.toFixed(gb >= 100 ? 0 : 1))} GB`;
}

/** `0:07`, `12:30`. */
export function formatClock(seconds: number): string {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}
