import type {Page} from '@playwright/test';

import {startFakeMcp} from './fake-mcp.ts';
import {expect, test} from './fixtures.ts';

// Core connects to it, so it must run where core runs: on this machine.
const MCP_PORT = Number(process.env.E2E_MODES_MCP_PORT ?? 4121);
const MCP = `http://127.0.0.1:${MCP_PORT}`;
const HOST = `127.0.0.1:${MCP_PORT}`;

let mcp: Awaited<ReturnType<typeof startFakeMcp>>;
test.beforeAll(async () => {
  mcp = await startFakeMcp(MCP_PORT);
});
test.afterAll(() => {
  mcp.close();
});

/** A connector of the person's own to the fake notes server. */
async function addNotes(page: Page): Promise<{id: string; name: string}> {
  const name = `modes-${Date.now()}`;
  const added = await page.request.post('/api/v1/connectors', {
    data: {name, url: `${MCP}/notes/mcp`, shared: false},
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
  await expect(row.getByText(HOST)).toHaveCount(shown);
  await expect(row.getByText('4 tools · 4 write')).toHaveCount(shown);

  await page.goto(`/connectors/${id}`);
  await expect(page.getByText('Search notes')).toBeVisible();
  await expect(page.getByText(`${MCP}/notes/mcp`)).toHaveCount(shown);
  await expect(page.getByText('search_notes', {exact: true})).toHaveCount(
    shown,
  );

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

  await page.getByLabel('Address').fill(`${MCP}/nowhere/mcp`);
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
