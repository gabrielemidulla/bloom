/** Where to pair and with what: what a pairing QR code or link holds. */
export interface Pairing {
  urls: string[];
  code: string;
}

/** Reads the JSON payload: `{"v":1,"urls":[...],"code":"..."}`. */
function parsePayload(text: string): Pairing | undefined {
  let payload: Partial<Pairing & {v: number}>;
  try {
    payload = JSON.parse(text);
  } catch {
    return undefined;
  }
  const {v, urls, code} = payload ?? {};
  if (
    v !== 1 ||
    !Array.isArray(urls) ||
    !urls.length ||
    !urls.every(url => typeof url === 'string') ||
    typeof code !== 'string'
  ) {
    return undefined;
  }
  return {urls, code};
}

/** Reads a pairing link: `http://192.168.1.20:4100/pair?code=K7PQM3XW`. */
function parseLink(text: string): Pairing | undefined {
  const match = /^(https?:\/\/[^?#]+)\/pair\?(?:[^#]*&)?code=([^&#]+)/i.exec(
    text.trim(),
  );
  return match
    ? {urls: [match[1]], code: decodeURIComponent(match[2])}
    : undefined;
}

/**
 * Reads a scanned QR code, which holds a pairing link or the JSON payload;
 * `undefined` if it is not a Bloom pairing code.
 */
export function parsePairing(text: string): Pairing | undefined {
  return parseLink(text) ?? parsePayload(text);
}

/**
 * Makes a typed address a base URL: `192.168.1.20:4100/` becomes
 * `http://192.168.1.20:4100`. `undefined` if it cannot be one.
 */
export function normalizeServerUrl(text: string): string | undefined {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  // A home server is usually plain HTTP on the local network.
  const withScheme = /^https?:\/\//i.test(trimmed)
    ? trimmed
    : `http://${trimmed}`;
  try {
    const url = new URL(withScheme);
    return url.host ? `${url.protocol}//${url.host}` : undefined;
  } catch {
    return undefined;
  }
}

/** The code as typed so far, as the dashboard shows it: `K7PQ-M3XW`. */
export function formatPairingCode(text: string): string {
  const code = text
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, '')
    .slice(0, 8);
  return code.length > 4 ? `${code.slice(0, 4)}-${code.slice(4)}` : code;
}
