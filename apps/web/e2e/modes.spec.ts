import type {Page} from '@playwright/test';

import {expect, test, type Mode} from './fixtures.ts';

const OTHER: Record<Mode, Mode> = {simple: 'advanced', advanced: 'simple'};

/** The mode the page shows, as `<html data-mode>` says. */
const shown = (page: Page) => page.locator('html');

/**
 * A switch's save, to await before the test ends: the page shows the new
 * mode at once, and a save landing after `afterEach` would undo it.
 */
const savedMode = (page: Page) =>
  page.waitForResponse(
    response =>
      response.url().endsWith('/api/v1/auth/me') &&
      response.request().method() === 'PATCH' &&
      response.ok(),
  );

test.afterEach(async ({page, mode}) => {
  // Each switch below is put back, so the next test sees the project's mode
  // even when this one failed half way.
  await page.request.patch('/api/v1/auth/me', {data: {mode}});
});

test('Settings › Profile switches the mode', async ({page, mode}) => {
  await page.goto('/settings');
  await expect(shown(page)).toHaveAttribute('data-mode', mode);
  const picker = page.getByRole('radiogroup', {name: 'Mode'});
  await expect(
    picker.getByRole('radio', {
      name: mode === 'simple' ? 'Simple' : 'Advanced',
    }),
  ).toHaveAttribute('aria-checked', 'true');

  await picker
    .getByRole('radio', {name: mode === 'simple' ? 'Advanced' : 'Simple'})
    .click();
  await expect(shown(page)).toHaveAttribute('data-mode', OTHER[mode]);
  await expect(page.getByText('Saved')).toBeVisible();
  if (mode === 'simple') {
    await expect(page.getByText('Advanced is on')).toBeVisible();
  }
  // It is the person's, not the browser's.
  const me = await (await page.request.get('/api/v1/auth/me')).json();
  expect(me.mode).toBe(OTHER[mode]);
});

test('the arrow keys move the mode picker', async ({page, mode}) => {
  await page.goto('/settings');
  const picker = page.getByRole('radiogroup', {name: 'Mode'});
  const current = picker.getByRole('radio', {checked: true});
  await expect(current).toHaveAttribute('tabindex', '0');
  await current.focus();
  await page.keyboard.press(mode === 'simple' ? 'ArrowRight' : 'ArrowLeft');
  await expect(shown(page)).toHaveAttribute('data-mode', OTHER[mode]);
  // The choice keeps the focus: it is the group's one tab stop.
  await expect(picker.getByRole('radio', {checked: true})).toBeFocused();
  // Saved before the test ends, so putting the mode back comes after it.
  await expect(page.getByText('Saved')).toBeVisible();
});

test('the user menu switches the mode', async ({page, mode}) => {
  await page.goto('/');
  await page.getByRole('button', {name: 'Account'}).click();
  const item = page.getByRole('menuitemcheckbox', {name: 'Advanced mode'});
  await expect(item).toHaveAttribute(
    'aria-checked',
    String(mode === 'advanced'),
  );
  const saved = savedMode(page);
  await item.click();
  await expect(shown(page)).toHaveAttribute('data-mode', OTHER[mode]);
  await saved;
});

test('the palette switches the mode', async ({page, mode}) => {
  await page.goto('/');
  await page.getByRole('button', {name: 'Search'}).click();
  const palette = page.getByRole('dialog');
  await palette.getByRole('combobox').fill('mode');
  const saved = savedMode(page);
  await palette
    .getByRole('option', {
      name:
        mode === 'simple' ? 'Turn on Advanced mode' : 'Turn off Advanced mode',
    })
    .click();
  await expect(shown(page)).toHaveAttribute('data-mode', OTHER[mode]);
  await saved;
});

test('the palette offers Install from Git in Advanced only', async ({
  page,
  mode,
}) => {
  await page.goto('/');
  await page.getByRole('button', {name: 'Search'}).click();
  await page.getByRole('dialog').getByRole('combobox').fill('install');
  await expect(
    page.getByRole('option', {name: 'Install from Git'}),
  ).toHaveCount(mode === 'advanced' ? 1 : 0);
});

test('the catalog installs from Git in Advanced only', async ({page, mode}) => {
  await page.goto('/modules');
  await expect(
    page.getByRole('link', {name: /Assistant/}).first(),
  ).toBeVisible();
  await expect(
    page.getByRole('button', {name: 'Install from Git'}),
  ).toHaveCount(mode === 'advanced' ? 1 : 0);
  // A shared link to the install dialog opens nothing in Simple.
  await page.goto('/modules?install');
  await expect(page.getByLabel('Source')).toHaveCount(
    mode === 'advanced' ? 1 : 0,
  );
});

test('a module page shows its machinery in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  await page.goto('/modules/chat');
  await expect(page.getByText('Made by', {exact: true})).toBeVisible();
  // Source shows only for what was installed from somewhere: not the Assistant.
  for (const fact of ['Version', 'Id']) {
    await expect(page.getByText(fact, {exact: true})).toHaveCount(count);
  }
  await expect(page.getByRole('button', {name: 'Raw'})).toHaveCount(count);
  await expect(page.getByText(/^Up to .+ of memory$/)).toHaveCount(count);
  // The e2e Bloom runs modules unsandboxed: Simple says what that means,
  // Advanced what the machine said.
  await expect(page.getByText(/runs without a sandbox here/)).toHaveCount(
    count,
  );
  await expect(
    page.getByText('It isn’t fully isolated from the rest of this machine.'),
  ).toHaveCount(1 - count);
});

test('the assistant’s choice per permission is in Advanced only', async ({
  page,
  mode,
}) => {
  await page.goto('/settings?tab=assistant');
  await expect(page.getByText('Ask first')).toBeVisible();
  await expect(page.getByRole('radiogroup', {name: 'See modules'})).toHaveCount(
    mode === 'advanced' ? 1 : 0,
  );
});

test('Activity names tools and targets in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  // A call of one's own, so the list has a header to read.
  const called = await page.request.post(
    '/api/v1/tools/core.get_system_info/calls',
    {data: {args: {}}},
  );
  expect(called.ok()).toBe(true);
  await page.goto('/activity');
  await expect(page.getByRole('list', {name: 'Tool calls'})).toBeVisible();
  await expect(page.getByText('Tool', {exact: true})).toHaveCount(count);
  await expect(page.getByText('What', {exact: true})).toHaveCount(1 - count);
});

test('Settings shows endpoints and system rows in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  await page.goto('/settings?tab=tools');
  await expect(page.getByText('Use Bloom from your tools')).toBeVisible();
  await expect(page.getByText('MCP endpoint')).toHaveCount(count);
  await expect(page.getByText('OpenAI-compatible API')).toHaveCount(count);
  await expect(
    page.getByText('Bloom speaks MCP and the OpenAI API.'),
  ).toHaveCount(count);
  await expect(
    page.getByText('Ask Bloom, and use its models, from the apps'),
  ).toHaveCount(1 - count);

  await page.goto('/settings?tab=system');
  await expect(page.getByText('Address', {exact: true})).toBeVisible();
  await expect(page.getByText('Model manager', {exact: true})).toHaveCount(
    count,
  );
  await expect(page.getByText('Sandbox', {exact: true})).toHaveCount(count);
  // Unsandboxed here: the notice is for both, how it falls short Advanced's.
  await expect(
    page.getByText('Modules aren’t fully isolated on this machine.'),
  ).toBeVisible();
  await expect(page.getByText(/Core runs outside its container/)).toHaveCount(
    count,
  );
});

test('Home shows the machine at a glance in Advanced only', async ({
  page,
  mode,
}) => {
  await page.goto('/');
  await expect(page.getByRole('textbox', {name: 'Ask Bloom'})).toBeVisible();
  // Healthy here, so Simple has nothing to say about the machine.
  await expect(page.getByText(/\d+ modules? on/)).toHaveCount(
    mode === 'advanced' ? 1 : 0,
  );
});

/** The name of the Assistant's model now, as its chip shows it. */
async function chatModelName(page: Page): Promise<string | undefined> {
  const catalog = await (
    await page.request.get('/api/v1/models/catalog')
  ).json();
  const roles: Array<{role: string; plan?: {model?: string}}> = await (
    await page.request.get('/api/v1/models/roles')
  ).json();
  const plan = (
    roles.find(role => role.role === 'chat.assistant') ??
    roles.find(role => role.role === 'chat.default')
  )?.plan;
  return catalog.models.find(
    (model: {id: string; name: string}) => model.id === plan?.model,
  )?.name;
}

test('the composers offer the model in Advanced only', async ({page, mode}) => {
  const name = await chatModelName(page);
  test.skip(!name, 'No chat model is ready on this Bloom.');
  const count = mode === 'advanced' ? 1 : 0;

  await page.goto('/');
  const ask = page.getByRole('textbox', {name: 'Ask Bloom'});
  await expect(ask).toBeVisible();
  await expect(page.getByRole('button', {name})).toHaveCount(count);

  await ask.fill('Say hello in one word.');
  await ask.press('Enter');
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  const chat = page.frameLocator('iframe[title="Module"]');
  await expect(chat.getByRole('textbox')).toBeVisible({timeout: 30_000});
  await expect(chat.getByRole('button', {name})).toHaveCount(count);
});
