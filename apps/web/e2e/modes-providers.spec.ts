import type {Page} from '@playwright/test';

import {bindChatToCloud, expect, test} from './fixtures.ts';

test('Models has Providers in Advanced only', async ({page, mode}) => {
  const count = {simple: 0, advanced: 1}[mode];
  await page.goto('/models');
  await expect(page.getByRole('tab', {name: 'Library'})).toBeVisible();
  await expect(page.getByRole('tab', {name: 'Providers'})).toHaveCount(count);

  await page.goto('/models?tab=providers');
  await expect(page.getByText('This is part of Advanced')).toHaveCount(
    1 - count,
  );
  await expect(page.getByRole('button', {name: 'Add provider'})).toHaveCount(
    count,
  );

  await page.goto('/models/providers/openai');
  await expect(page.getByText('This is part of Advanced')).toHaveCount(
    1 - count,
  );
});

test('a refused key is said next to the key', async ({page, mode}) => {
  test.skip(mode === 'simple', 'Adding providers is Advanced only.');
  await page.route('**/api/v1/models/providers', route =>
    route.request().method() === 'POST'
      ? route.fulfill({
          status: 502,
          contentType: 'application/problem+json',
          json: {
            type: 'about:blank',
            title: 'Bad Gateway',
            status: 502,
            code: 'provider_key_rejected',
            detail: 'OpenAI refused the API key.',
          },
        })
      : route.fulfill({json: []}),
  );
  await page.goto('/models?tab=providers');
  await page.getByRole('button', {name: 'Add provider'}).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('OpenAI API key').fill('sk-wrong');
  await dialog.getByRole('button', {name: 'Connect'}).click();
  await expect(dialog.getByText('OpenAI refused the key')).toBeVisible();
});

test('a cloud model in use says it leaves this machine, in both modes', async ({
  page,
}) => {
  await bindChatToCloud(page);
  await page.goto('/models');
  await expect(
    page.getByText('Leaves this machine · OpenAI').first(),
  ).toBeVisible();
});

const PROVIDER = {
  id: 'openai',
  kind: 'openai',
  name: 'OpenAI',
  base_url: 'https://api.openai.com/v1',
  host: 'api.openai.com',
  logo: 'openai',
  has_key: true,
  private: false,
  status: 'ok',
  status_detail: null,
  checked_at: null,
  models: [
    {
      model: 'gpt-5',
      name: 'GPT-5',
      variant: 'openai:gpt-5',
      capability: 'chat',
      features: ['tools'],
      context: null,
      roles: [],
    },
  ],
};

/** Answers as if OpenAI were added, offering GPT-5 to roles. */
async function withProvider(page: Page) {
  await page.route('**/api/v1/models/providers', route =>
    route.request().method() === 'GET'
      ? route.fulfill({json: [PROVIDER]})
      : route.fallback(),
  );
  await page.route('**/api/v1/models/providers/openai', route =>
    route.request().method() === 'GET'
      ? route.fulfill({json: PROVIDER})
      : route.fallback(),
  );
}

/**
 * Answers as if a module Vault were installed whose one chat slot keeps
 * what it is sent on this machine.
 */
async function withLocalOnlyModule(page: Page) {
  await page.route('**/api/v1/modules', async route => {
    const response = await route.fetch();
    const modules: Array<Record<string, unknown>> = await response.json();
    const vault = {
      ...modules[0],
      id: 'vault',
      name: 'Vault',
      models: [
        {
          slot: 'notes',
          capability: 'chat',
          features: [],
          required: true,
          local_only: true,
        },
      ],
    };
    await route.fulfill({response, json: [...modules, vault]});
  });
  await page.route('**/api/v1/models/roles', async route => {
    const response = await route.fetch();
    const roles: Array<Record<string, unknown>> = await response.json();
    const notes = {
      role: 'vault.notes',
      capability: 'chat',
      system: false,
      binding: null,
      plan: {role: 'vault.notes', status: 'unsatisfied', reason: 'Unbound.'},
    };
    await route.fulfill({response, json: [...roles, notes]});
  });
}

test('binding a cloud model asks first, and cancelling binds nothing', async ({
  page,
  mode,
}) => {
  await withProvider(page);
  const puts: string[] = [];
  page.on('request', request => {
    if (request.method() === 'PUT' && request.url().includes('/roles/')) {
      puts.push(request.url());
    }
  });
  await page.goto('/models?tab=assignments');
  const picker = page.getByRole('combobox', {name: 'Model for Chat'});
  if (mode === 'simple') {
    // Assigning models is Advanced; Simple lets Bloom assign.
    await expect(page.getByText('This is part of Advanced')).toBeVisible();
    await expect(picker).toHaveCount(0);
    return;
  }
  await picker.click();
  await page.getByRole('option', {name: /GPT-5/}).click();
  const consent = page.getByRole('dialog', {name: 'Send to OpenAI?'});
  await expect(consent).toBeVisible();
  await expect(consent.getByText(/\(api\.openai\.com\)/)).toBeVisible();
  await consent.getByRole('button', {name: 'Cancel'}).click();
  await expect(consent).toHaveCount(0);
  await expect(picker).not.toContainText('GPT-5');
  expect(puts).toEqual([]);
});

test('a local-only slot offers no cloud model', async ({page, mode}) => {
  await withProvider(page);
  await withLocalOnlyModule(page);
  await page.goto('/models?tab=assignments');
  const picker = page.getByRole('combobox', {name: 'Model for Vault'});
  if (mode === 'simple') {
    await expect(page.getByText('This is part of Advanced')).toBeVisible();
    await expect(picker).toHaveCount(0);
    return;
  }

  await picker.click();
  await expect(page.getByRole('option', {name: 'Automatic'})).toBeVisible();
  await expect(page.getByRole('option', {name: /GPT-5/})).toHaveCount(0);
  await page.keyboard.press('Escape');

  await page.getByRole('combobox', {name: 'Model for Chat'}).click();
  await expect(page.getByRole('option', {name: /GPT-5/})).toBeVisible();
});

test('a provider page shows its models in Advanced only', async ({
  page,
  mode,
}) => {
  const count = {simple: 0, advanced: 1}[mode];
  await withProvider(page);
  await page.goto('/models/providers/openai');
  await expect(page.getByText('This is part of Advanced')).toHaveCount(
    1 - count,
  );
  await expect(page.getByText('GPT-5').first()).toHaveCount(count);
});
