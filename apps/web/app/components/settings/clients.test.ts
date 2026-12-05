import assert from 'node:assert/strict';
import {test} from 'node:test';

import {clientOf, snippetsFor} from './clients.ts';

const URL = 'https://bloom.home/mcp';

void test('Cursor gets an mcp.json entry with a bearer header', () => {
  const [snippet] = snippetsFor('cursor', URL, 'tok');
  assert.deepEqual(JSON.parse(snippet.code), {
    mcpServers: {
      bloom: {url: URL, headers: {Authorization: 'Bearer tok'}},
    },
  });
});

void test('Claude gets one command with the URL and header', () => {
  const [snippet] = snippetsFor('claude', URL, 'tok');
  assert.match(snippet.code, /^claude mcp add --transport http bloom https:/);
  assert.match(snippet.code, /--header "Authorization: Bearer tok"$/);
});

void test('Codex reads the token from the environment', () => {
  const [env, config] = snippetsFor('codex', URL, 'tok');
  assert.equal(env.code, 'export BLOOM_TOKEN="tok"');
  assert.ok(!config.code.includes('tok"'));
  assert.match(config.code, /bearer_token_env_var = "BLOOM_TOKEN"/);
});

void test('a token is matched to its client by either name', () => {
  assert.equal(clientOf('Laptop', 'claude-code'), 'claude');
  assert.equal(clientOf('Cursor', null), 'cursor');
  assert.equal(clientOf('Scripts', 'curl'), undefined);
});
