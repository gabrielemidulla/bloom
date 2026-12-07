import type {Page} from '@playwright/test';

import {expect, test} from './fixtures.ts';

// Needs the stand-in model manager (e2e/models.py): adding a provider of
// kind `bloom` adds its worker `gpu`, GPU box, which offers SDXL Base as
// `gpu:sdxl-e2e-q8` and draws it as if there.

const WORKER = 'gpu:sdxl-e2e-q8';

// The worker and Images' binding are everyone's: remove both after each
// test, failed or not.
test.afterEach(async ({page}) => {
  await page.request.delete('/api/v1/models/roles/images.painter');
  await page.request.delete('/api/v1/models/providers/gpu');
});

async function openImages(page: Page) {
  const enabled = await page.request.post('/api/v1/modules/images/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);
  await page.goto('/m/images');
  return page.frameLocator('iframe[title="Module"]');
}

/** The variant each picture of a prompt was drawn with. */
async function drawnWith(page: Page, prompt: string): Promise<string[]> {
  const response = await page.request.get('/api/modules/images/generations');
  expect(response.ok()).toBe(true);
  const generations: Array<{recipe: {prompt: string; variant?: string}}> =
    await response.json();
  return generations
    .filter(generation => generation.recipe.prompt === prompt)
    .map(generation => generation.recipe.variant ?? '');
}

test('a Bloom worker is added and draws for Images, in Advanced', async ({
  page,
  mode,
}) => {
  await page.goto('/models?tab=providers');
  if (mode === 'simple') {
    // Providers are Advanced; Simple has no way to add one.
    await expect(page.getByText('This is part of Advanced')).toBeVisible();
    await expect(page.getByRole('button', {name: 'Add provider'})).toHaveCount(
      0,
    );
    return;
  }

  await page.getByRole('button', {name: 'Add provider'}).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText('Bloom worker', {exact: true}).click();
  await dialog
    .getByRole('textbox', {name: 'Address'})
    .fill('https://gpu.example.com:4101');
  await dialog.getByLabel('Token').fill('wrong');
  await dialog.getByRole('button', {name: 'Connect'}).click();
  await expect(dialog.getByText('Bloom worker refused the key')).toBeVisible();

  await dialog.getByLabel('Token').fill('the-token');
  await dialog.getByRole('button', {name: 'Connect'}).click();
  await dialog.getByRole('switch', {name: 'Offer SDXL Base'}).click();
  await dialog.getByRole('button', {name: 'Offer 1 model'}).click();
  await expect(page).toHaveURL(/\/models\/providers\/gpu$/);
  await expect(page.getByText('SDXL Base')).toBeVisible();
  // A worker says what its models can do: nothing to declare here.
  await expect(page.getByRole('group', {name: /What SDXL/})).toHaveCount(0);

  const images = await openImages(page);
  await images.getByRole('button', {name: /^Model: /}).click();
  await images
    .getByRole('menuitemradio', {name: 'SDXL Base Leaves this machine'})
    .click();
  const consent = page.getByRole('dialog', {name: 'Send to GPU box?'});
  await expect(consent.getByText(/\(gpu\.example\.com\)/)).toBeVisible();
  await consent.getByRole('button', {name: 'Use GPU box'}).click();
  await expect(
    images.getByRole('button', {name: 'Model: SDXL Base'}),
  ).toBeVisible();

  const prompt = `A harbour at night, worker ${Date.now()}`;
  const box = images.getByRole('textbox', {name: 'Describe a picture'});
  await box.fill(prompt);
  await box.press('Enter');
  await expect(
    images.getByRole('button', {name: `Open “${prompt}”`}),
  ).toBeVisible();
  expect(await drawnWith(page, prompt)).toEqual([WORKER]);
});

test('Images bound to a worker draws there, in both modes', async ({
  page,
  mode,
}) => {
  // An admin added the worker and bound Images to it, as above.
  const added = await page.request.post('/api/v1/models/providers', {
    data: {
      kind: 'bloom',
      base_url: 'https://gpu.example.com:4101',
      api_key: 'the-token',
    },
  });
  expect(added.ok()).toBe(true);
  const offered = await page.request.put(
    '/api/v1/models/providers/gpu/models',
    {data: {models: [{model: 'sdxl-e2e-q8'}]}},
  );
  expect(offered.ok()).toBe(true);
  const bound = await page.request.put('/api/v1/models/roles/images.painter', {
    data: {variant: WORKER},
  });
  expect(bound.ok()).toBe(true);

  const images = await openImages(page);
  // Consent is never Advanced-only: both modes say where pictures go.
  await expect(images.getByText('Leaves this machine · GPU box')).toBeVisible();
  // The chooser is Advanced; the picture is drawn there either way.
  await expect(images.getByRole('button', {name: /^Model: /})).toHaveCount(
    mode === 'advanced' ? 1 : 0,
  );
  const prompt = `A harbour at dawn, ${mode} ${Date.now()}`;
  const box = images.getByRole('textbox', {name: 'Describe a picture'});
  await box.fill(prompt);
  await box.press('Enter');
  await expect(
    images.getByRole('button', {name: `Open “${prompt}”`}),
  ).toBeVisible();
  expect(await drawnWith(page, prompt)).toEqual([WORKER]);
});
