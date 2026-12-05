/**
 * A tiny MCP server over Streamable HTTP, for the e2e and for seeding a
 * development Bloom: JSON answers only, no sessions, no streams. Each path
 * `/<server>/mcp` is a different server; `/secure/mcp` wants the bearer
 * token `s3cret`.
 *
 *     node e2e/fake-mcp.ts 4128
 */

import * as http from 'node:http';

interface FakeTool {
  name: string;
  title: string;
  description: string;
  properties?: Record<string, {type: string; description?: string}>;
}

const SECRET = 's3cret';

const SERVERS: Record<string, {title: string; tools: FakeTool[]}> = {
  notes: {
    title: 'Notes',
    tools: [
      {
        name: 'search_notes',
        title: 'Search notes',
        description: 'Finds notes whose text matches a query.',
        properties: {query: {type: 'string'}},
      },
      {
        name: 'read_note',
        title: 'Read a note',
        description: 'Returns the text of one note.',
        properties: {id: {type: 'string'}},
      },
      {
        name: 'create_note',
        title: 'Create a note',
        description: 'Writes a new note.',
        properties: {title: {type: 'string'}, body: {type: 'string'}},
      },
      {
        name: 'delete_note',
        title: 'Delete a note',
        description: 'Deletes a note for good.',
        properties: {id: {type: 'string'}},
      },
    ],
  },
  github: {
    title: 'GitHub',
    tools: [
      {
        name: 'list_issues',
        title: 'List issues',
        description: 'Lists the open issues of a repository.',
        properties: {repo: {type: 'string'}},
      },
      {
        name: 'get_pull_request',
        title: 'Get a pull request',
        description: 'Returns a pull request with its diff stats.',
        properties: {repo: {type: 'string'}, number: {type: 'integer'}},
      },
      {
        name: 'search_code',
        title: 'Search code',
        description: 'Searches code across repositories.',
        properties: {query: {type: 'string'}},
      },
      {
        name: 'create_issue',
        title: 'Create an issue',
        description: 'Opens an issue in a repository.',
        properties: {repo: {type: 'string'}, title: {type: 'string'}},
      },
      {
        name: 'comment',
        title: 'Comment',
        description: 'Comments on an issue or pull request.',
        properties: {repo: {type: 'string'}, body: {type: 'string'}},
      },
      {
        name: 'merge_pull_request',
        title: 'Merge a pull request',
        description: 'Merges a pull request into its base branch.',
        properties: {repo: {type: 'string'}, number: {type: 'integer'}},
      },
    ],
  },
  calendar: {
    title: 'Calendar',
    tools: [
      {
        name: 'list_events',
        title: 'List events',
        description: 'Lists the events in a time range.',
        properties: {from: {type: 'string'}, to: {type: 'string'}},
      },
      {
        name: 'create_event',
        title: 'Create an event',
        description: 'Adds an event to the calendar.',
        properties: {title: {type: 'string'}, at: {type: 'string'}},
      },
    ],
  },
  secure: {
    title: 'Secure',
    tools: [
      {
        name: 'whoami',
        title: 'Who am I',
        description: 'Says which token called.',
      },
    ],
  },
};

type Rpc = {id?: number | string; method: string; params?: unknown};

function answer(server: keyof typeof SERVERS, rpc: Rpc): unknown {
  const params = (rpc.params ?? {}) as Record<string, unknown>;
  if (rpc.method === 'initialize') {
    return {
      protocolVersion: params.protocolVersion ?? '2025-06-18',
      capabilities: {tools: {listChanged: false}},
      serverInfo: {name: `fake-${server}`, version: '1.0.0'},
    };
  }
  if (rpc.method === 'tools/list') {
    return {
      tools: SERVERS[server].tools.map(tool => ({
        name: tool.name,
        title: tool.title,
        description: tool.description,
        inputSchema: {type: 'object', properties: tool.properties ?? {}},
      })),
    };
  }
  if (rpc.method === 'tools/call') {
    const text = `${String(params.name)} done`;
    return {content: [{type: 'text', text}], isError: false};
  }
  return {};
}

/** Starts the server on `port` (0: any free one); resolves once it listens. */
export function startFakeMcp(port: number): Promise<http.Server> {
  const server = http.createServer((request, response) => {
    const match = /^\/([a-z]+)\/mcp\/?$/.exec(request.url ?? '');
    const name = match?.[1];
    if (!name || !(name in SERVERS)) {
      response.writeHead(404).end();
      return;
    }
    if (
      name === 'secure' &&
      request.headers.authorization !== `Bearer ${SECRET}`
    ) {
      response.writeHead(401).end();
      return;
    }
    if (request.method !== 'POST') {
      response.writeHead(405).end();
      return;
    }
    let body = '';
    request.on('data', chunk => (body += chunk));
    request.on('end', () => {
      const rpc = JSON.parse(body) as Rpc;
      if (rpc.id === undefined) {
        response.writeHead(202).end();
        return;
      }
      response.writeHead(200, {'content-type': 'application/json'});
      response.end(
        JSON.stringify({jsonrpc: '2.0', id: rpc.id, result: answer(name, rpc)}),
      );
    });
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => resolve(server));
  });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const port = Number(process.argv[2] ?? 4128);
  void startFakeMcp(port).then(() =>
    console.log(`Fake MCP servers on http://127.0.0.1:${port}/<name>/mcp`),
  );
}
