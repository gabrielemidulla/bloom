import type {PluginOption} from 'vite';

/**
 * Vite plugins for a Bloom module's UI: Tailwind with Bloom's theme, relative
 * URLs, the host's current tokens, the typed client generated from
 * `openapi.json`, and the build record `bloom-module check` reads.
 */
export function bloom(): PluginOption;
