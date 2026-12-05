import * as url from 'node:url';

import {expect, request, test, type Page} from '@playwright/test';

import {startFakeMcp} from './fake-mcp.ts';

// The admin from smoke.spec.ts, which runs first (see playwright.config.ts).
const ADMIN = {
  email: process.env.E2E_EMAIL ?? 'smoke@bloom.test',
  password: process.env.E2E_PASSWORD ?? 'smoke-test-password',
};

// Core connects to it, so it must run where core runs: on this machine.
const MCP_PORT = Number(process.env.E2E_MCP_PORT ?? 4139);
const MCP = `http://127.0.0.1:${MCP_PORT}`;

let mcp: Awaited<ReturnType<typeof startFakeMcp>>;
test.beforeAll(async () => {
  mcp = await startFakeMcp(MCP_PORT);
});
test.afterAll(() => {
  mcp.close();
});

async function signIn(page: Page) {
  const response = await page.request.post('/api/v1/auth/login', {
    data: {email: ADMIN.email, password: ADMIN.password},
  });
  expect(response.ok()).toBe(true);
}

test('creates a role and gives it to someone', async ({page, baseURL}) => {
  await signIn(page);
  const stamp = Date.now();
  const person = `Rowan ${stamp}`;
  const role = `Editors ${stamp}`;

  // Someone to give the role to: invited and joined through the API.
  const invite = await page.request.post('/api/v1/invitations', {data: {}});
  const {token} = await invite.json();
  const guest = await request.newContext({baseURL});
  const joined = await guest.post('/api/v1/invitations/accept', {
    data: {
      token,
      name: person,
      email: `rowan-${stamp}@bloom.test`,
      password: 'rowan-test-password',
    },
  });
  expect(joined.ok()).toBe(true);
  await guest.dispose();

  await page.goto('/people?tab=roles');
  await page.getByRole('button', {name: 'New role'}).click();
  await page.getByLabel('Role name').fill(role);
  await page.getByRole('switch', {name: /^Use connectors/}).click();
  await page.getByRole('button', {name: 'Create role'}).click();
  await expect(page.getByRole('navigation', {name: 'Roles'})).toContainText(
    role,
  );

  await page.getByRole('tab', {name: 'People'}).click();
  await page.getByLabel(`${person}’s role`).click();
  await page.getByRole('option', {name: role}).click();
  await expect(page.getByLabel(`${person}’s role`)).toContainText(role);
});

test('adds a connector and marks what it reads', async ({page}) => {
  await signIn(page);
  const name = `notes-${Date.now()}`;
  await page.goto('/connectors?add=1');
  await page.getByLabel('URL').fill(`${MCP}/notes/mcp`);
  await page.getByLabel('Name').fill(name);
  await page.getByRole('button', {name: 'Connect', exact: true}).click();
  await expect(page.getByText(/^Found \d+ tools?$/)).toBeVisible();
  await page.getByRole('button', {name: /^Add \d+ tools?$/}).click();
  await expect(page.getByRole('link', {name})).toBeVisible();

  await page.getByRole('link', {name}).click();
  await expect(
    page.getByRole('main').getByRole('heading', {name}),
  ).toBeVisible();
  await expect(page.getByText('Search notes')).toBeVisible();
});

test('approves a waiting call from Activity', async ({page}) => {
  // Installing builds the fixture's environment, which takes a while.
  test.setTimeout(180_000);
  await signIn(page);
  const asker = await page.request.get('/api/v1/modules/asker');
  if (asker.status() === 404) {
    const source = url.fileURLToPath(new URL('./asker', import.meta.url));
    const installed = await page.request.post('/api/v1/modules', {
      data: {source},
    });
    expect(installed.ok()).toBe(true);
  }
  await expect
    .poll(
      async () =>
        (await (await page.request.get('/api/v1/modules/asker')).json()).status,
      {timeout: 150_000, intervals: [1000]},
    )
    .not.toBe('installing');
  const {status} = await (
    await page.request.get('/api/v1/modules/asker')
  ).json();
  if (status === 'disabled') {
    await page.request.post('/api/v1/modules/asker/enable');
  }

  const name = `inbox-${Date.now()}`;
  const added = await page.request.post('/api/v1/connectors', {
    data: {name, url: `${MCP}/notes/mcp`},
  });
  expect(added.ok()).toBe(true);

  // A module's change waits for the person's approval.
  const title = `E2E ${Date.now()}`;
  const asked = await page.request.post('/api/modules/asker/ask', {
    data: {tool: `mcp.${name}.create_note`, args: {title, body: 'From e2e'}},
  });
  expect(asked.ok()).toBe(true);
  expect((await asked.json()).status).toBe('awaiting_approval');

  await page.goto('/activity');
  const waiting = page.getByRole('region', {name: 'Waiting for approval'});
  const card = waiting.getByRole('listitem').filter({hasText: title});
  await card.getByRole('button', {name: 'Allow once'}).click();
  await expect(card).toHaveCount(0);
});
