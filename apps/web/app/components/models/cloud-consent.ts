import type {ConfirmOptions} from '@bloom/ui';

/** "Notes", "Notes and Assistant", "Notes, Images and Assistant". */
const listed = (names: string[]) =>
  names.length < 2
    ? names.join('')
    : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;

/**
 * Asks before a role is bound to a cloud model, saying plainly who starts
 * sending what to whom. Consent is never Advanced-only, so every place
 * that binds one asks this.
 */
export function confirmCloud(
  confirm: (options: ConfirmOptions) => Promise<boolean>,
  {
    provider,
    host,
    modules,
  }: {
    provider: string;
    host: string;
    /** Modules whose role it is; none for a system role. */
    modules: string[];
  },
): Promise<boolean> {
  const who = modules.length
    ? listed(modules)
    : 'Apps and scripts using Bloom’s OpenAI address';
  return confirm({
    title: `Send to ${provider}?`,
    message:
      `${who} will start sending what people ask, the files they attach ` +
      `and tool results to ${provider} (${host}). It leaves this machine.`,
    confirmLabel: `Use ${provider}`,
  });
}
