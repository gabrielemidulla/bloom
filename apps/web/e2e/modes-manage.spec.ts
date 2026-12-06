import type {AddressInfo} from 'node:net';

import type {Page} from '@playwright/test';

import {startFakeMcp} from './fake-mcp.ts';
import {expect, test} from './fixtures.ts';

// Core connects to it, so it must run where core runs: on this machine, on
// E2E_MODES_MCP_PORT or any free port.
let mcp: Awaited<ReturnType<typeof startFakeMcp>>;
let host = '';
let mcpUrl = '';
test.beforeAll(async () => {
  mcp = await startFakeMcp(Number(process.env.E2E_MODES_MCP_PORT ?? 0));
  host = `127.0.0.1:${(mcp.address() as AddressInfo).port}`;
  mcpUrl = `http://${host}`;
});
test.afterAll(() => {
  mcp.close();
});

/** A connector of the person's own to the fake notes server. */
async function addNotes(page: Page): Promise<{id: string; name: string}> {
  const name = `modes-${Date.now()}`;
  const added = await page.request.post('/api/v1/connectors', {
    data: {name, url: `${mcpUrl}/notes/mcp`, shared: false},
  });
  expect(added.ok()).toBe(true);
  return {id: (await added.json()).id, name};
}

test('a connector names its address and tools in Advanced only', async ({
  page,
  mode: viewing,
}) => {
  const shown = {simple: 0, advanced: 1}[viewing];
  const {id, name} = await addNotes(page);

  await page.goto('/connectors');
  const row = page.getByRole('listitem').filter({hasText: name});
  await expect(row.getByRole('link', {name})).toBeVisible();
  await expect(row.getByText(host)).toHaveCount(shown);
  await expect(row.getByText('4 tools · 4 write')).toHaveCount(shown);

  await page.goto(`/connectors/${id}`);
  await expect(page.getByText('Search notes')).toBeVisible();
  await expect(page.getByText(`${mcpUrl}/notes/mcp`)).toHaveCount(shown);
  await expect(page.getByText('search_notes', {exact: true})).toHaveCount(
    shown,
  );

  await page.request.delete(`/api/v1/connectors/${id}`);
});

test('Connectors offers its filters only once there are connectors', async ({
  page,
}) => {
  const filters = page.getByRole('group', {name: 'Show'});
  const add = page.getByRole('button', {name: 'Add connector'});
  await page.route('**/api/v1/connectors', route =>
    route.request().method() === 'GET'
      ? route.fulfill({json: []})
      : route.fallback(),
  );
  await page.goto('/connectors');
  // The empty state's button is the one way to add.
  await expect(add).toHaveCount(1);
  await expect(filters).toHaveCount(0);

  await page.unrouteAll();
  const {id} = await addNotes(page);
  await page.reload();
  await expect(filters).toBeVisible();
  await expect(add).toHaveCount(1);
  await page.request.delete(`/api/v1/connectors/${id}`);
});

test('adding a connector says what went wrong in either mode', async ({
  page,
  mode: viewing,
}) => {
  const shown = {simple: 0, advanced: 1}[viewing];
  await page.goto('/connectors?add=1');
  await expect(page.getByText(/stored encrypted/i)).toBeVisible();
  await expect(page.getByText(/Sent as a Bearer token/)).toHaveCount(shown);

  await page.getByLabel('Address').fill(`${mcpUrl}/nowhere/mcp`);
  await page.getByLabel('Name').fill(`nowhere-${Date.now()}`);
  await page.getByRole('button', {name: 'Connect', exact: true}).click();
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('Couldn’t reach');
  await expect(alert).toContainText('Check the address.');
  await expect(alert.getByText(/Not Found/)).toHaveCount(shown);
});

test('a role shows permission ids in Advanced only', async ({
  page,
  mode: viewing,
}) => {
  await page.goto('/people?tab=roles');
  await page
    .getByRole('navigation', {name: 'Roles'})
    .getByText('Admin', {exact: true})
    .click();
  await expect(page.getByText('Choose models and parameters')).toBeVisible();
  await expect(page.getByText('models:choose', {exact: true})).toHaveCount(
    {simple: 0, advanced: 1}[viewing],
  );
});

test('activity filters by source and shows raw calls in Advanced only', async ({
  page,
  mode: viewing,
}) => {
  const shown = {simple: 0, advanced: 1}[viewing];
  const {id, name} = await addNotes(page);
  const tool = `mcp.${name}.search_notes`;
  const called = await page.request.post(`/api/v1/tools/${tool}/calls`, {
    data: {args: {query: 'garden plans'}},
  });
  expect(called.ok()).toBe(true);
  const me = await (await page.request.get('/api/v1/auth/me')).json();

  await page.goto(`/activity?who=${me.id}`);
  await expect(page.getByRole('combobox', {name: 'Result'})).toBeVisible();
  await expect(page.getByRole('combobox', {name: 'Source'})).toHaveCount(shown);

  await page
    .getByRole('list', {name: 'Tool calls'})
    .getByRole('button')
    .filter({hasText: /search.notes/i})
    .first()
    .click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('What it used')).toBeVisible();
  await expect(sheet.getByText('garden plans')).toBeVisible();
  await expect(sheet.getByText(tool, {exact: true})).toHaveCount(shown);
  await expect(sheet.getByText('Took')).toHaveCount(shown);
  await expect(sheet.getByRole('button', {name: 'Raw'})).toHaveCount(shown);

  await page.request.delete(`/api/v1/connectors/${id}`);
});
