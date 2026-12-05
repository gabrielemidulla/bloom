/**
 * The coding tools Bloom offers set-up for, and the config each needs to
 * reach Bloom's MCP endpoint with a personal token. Each snippet follows the
 * client's own documentation (sources in apps/docs, Connect your tools).
 */

export type Client = 'cursor' | 'claude' | 'codex';

export const CLIENTS: Client[] = ['cursor', 'claude', 'codex'];

export interface Snippet {
  /** Where it goes: a file or a terminal. */
  where: string;
  code: string;
  /** What it is, for the copy toast: `Config`. */
  what: string;
}

/** Shown in place of the token before one is made. */
export const NO_TOKEN = '<your token>';

/** What to paste where to give the client Bloom's tools. */
export function snippetsFor(
  client: Client,
  url: string,
  token: string,
): Snippet[] {
  switch (client) {
    case 'cursor':
      return [
        {
          where: '~/.cursor/mcp.json',
          what: 'Config',
          code: JSON.stringify(
            {
              mcpServers: {
                bloom: {url, headers: {Authorization: `Bearer ${token}`}},
              },
            },
            null,
            2,
          ),
        },
      ];
    case 'claude':
      return [
        {
          where: 'Terminal',
          what: 'Command',
          code:
            `claude mcp add --transport http bloom ${url} \\\n` +
            `  --header "Authorization: Bearer ${token}"`,
        },
      ];
    case 'codex':
      // Codex reads the token from the environment, not from the file.
      return [
        {
          where: 'Shell profile',
          what: 'Command',
          code: `export BLOOM_TOKEN="${token}"`,
        },
        {
          where: '~/.codex/config.toml',
          what: 'Config',
          code:
            '[mcp_servers.bloom]\n' +
            `url = "${url}"\n` +
            'bearer_token_env_var = "BLOOM_TOKEN"',
        },
      ];
  }
}

/** Which known client a token belongs to, from its name or the client's. */
export function clientOf(
  ...names: Array<string | null | undefined>
): Client | undefined {
  const text = names.join(' ').toLowerCase();
  return CLIENTS.find(client => text.includes(client));
}
