import type {Page} from '@playwright/test';

import {expect, test} from './fixtures.ts';

// The model manager is core's test fake: checkpoints are found on Civitai
// only, one page of Illustrious Dream (SDXL, which brings the shared VAE),
// Retro Anime (SD 1.5, in the library from the start) and Velvet Hour
// (refused: its scans have not passed). The stand-in (e2e/models.py) draws
// with a checkpoint once a role is bound to it.

async function openCheckpoints(page: Page) {
  await page.goto('/models?tab=find&kind=checkpoint');
  await expect(
    page.getByRole('searchbox', {name: 'Search checkpoints'}),
  ).toBeVisible();
}

const card = (page: Page, name: string) =>
  page.getByRole('button', {name, exact: true});

test.beforeEach(async ({page}) => {
  // Illustrious Dream is added by a test: each starts without it.
  const gone = await page.request.delete(
    '/api/v1/models/library/entries/illustrious-dream',
  );
  expect(gone.status()).toBe(204);
});

test.afterEach(async ({page}) => {
  await page.request.delete('/api/v1/models/roles/image.default');
  await page.request.delete('/api/v1/models/roles/images.painter');
});

test('Find switches to checkpoints, which have their own families', async ({
  page,
}) => {
  await page.goto('/models?tab=find');
  await page.getByRole('radio', {name: 'Checkpoints'}).click();
  await expect(page).toHaveURL(/kind=checkpoint/);
  await expect(card(page, 'Illustrious Dream')).toBeVisible();
  await expect(card(page, 'Retro Anime')).toBeVisible();
  const filters = page.getByRole('toolbar', {name: 'Filter checkpoints'});
  await expect(filters.getByRole('button', {name: 'SD 1.5'})).toBeVisible();
  // klein takes LoRAs, but Bloom adds no checkpoint of it.
  await expect(
    filters.getByRole('button', {name: 'FLUX.2 klein 4B'}),
  ).toHaveCount(0);
  await page.getByRole('button', {name: 'About families'}).click();
  const hint = page.getByRole('dialog', {name: 'About families'});
  await expect(hint).toContainText('text encoders and VAE');
  await expect(hint).toContainText('FLUX.2 klein 4B');
});

test('Hugging Face says checkpoints are found on Civitai', async ({page}) => {
  await openCheckpoints(page);
  await page.getByRole('radio', {name: 'Hugging Face'}).click();
  await expect(
    page.getByText('Checkpoints are found on Civitai'),
  ).toBeVisible();
  await page.getByRole('button', {name: 'Search Civitai'}).click();
  await expect(card(page, 'Illustrious Dream')).toBeVisible();
});

test('a checkpoint is added with its VAE, and is then a model', async ({
  page,
}) => {
  await openCheckpoints(page);
  await card(page, 'Illustrious Dream').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Uses 7.3 GB')).toBeVisible();
  await expect(sheet.getByText('with its 335 MB VAE')).toBeVisible();
  await expect(sheet.getByText('1024 px', {exact: false})).toBeVisible();
  await sheet.getByRole('button', {name: 'Add', exact: true}).click();
  await expect(sheet.getByText('In your library')).toBeVisible({
    timeout: 10_000,
  });
  await page.keyboard.press('Escape');

  await page.getByRole('button', {name: /^Added/}).click();
  const row = page.getByRole('listitem').filter({hasText: 'Illustrious Dream'});
  await expect(row.getByText('Checkpoint', {exact: true})).toBeVisible();
  await expect(row).toContainText('SDXL');

  await page.goto('/models?tab=library');
  await page
    .getByRole('searchbox', {name: 'Search models'})
    .fill('Illustrious');
  await expect(page.getByText('Illustrious Dream').first()).toBeVisible();
});

test('a checkpoint Bloom can’t add says why in place of Add', async ({
  page,
}) => {
  await openCheckpoints(page);
  await card(page, 'Velvet Hour').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Bloom can’t add this')).toBeVisible();
  await expect(
    sheet.getByText('scans of its file did not pass', {exact: false}),
  ).toBeVisible();
  await expect(
    sheet.getByRole('button', {name: 'Add', exact: true}),
  ).toHaveCount(0);
});

test('a checkpoint’s steps and CFG are in Advanced only', async ({
  page,
  mode,
}) => {
  await openCheckpoints(page);
  await card(page, 'Illustrious Dream').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('1024 px', {exact: false})).toBeVisible();
  await expect(sheet.getByText(/· \d+ steps · CFG/)).toHaveCount(
    {simple: 0, advanced: 1}[mode],
  );
});

test('drawing with a checkpoint’s own VAE is offered in Advanced only', async ({
  page,
  mode,
}) => {
  await openCheckpoints(page);
  await card(page, 'Illustrious Dream').click();
  const sheet = page.getByRole('dialog');
  await expect(
    sheet.getByRole('button', {name: 'Add', exact: true}),
  ).toBeVisible();
  await expect(sheet.getByRole('switch', {name: /own VAE/})).toHaveCount(
    {simple: 0, advanced: 1}[mode],
  );
  // An SD 1.5 checkpoint keeps its own VAE: there is nothing to choose.
  await page.keyboard.press('Escape');
  await card(page, 'Retro Anime').click();
  await expect(page.getByRole('switch', {name: /own VAE/})).toHaveCount(0);
});

test('a checkpoint is assigned in Advanced, and by anyone who may', async ({
  page,
  mode,
}) => {
  await page.goto('/models?tab=assignments');
  const picker = page.getByRole('combobox', {name: 'Model for Images'}).first();
  if (mode === 'advanced') {
    const puts: string[] = [];
    page.on('request', request => {
      if (request.method() === 'PUT' && request.url().includes('/roles/')) {
        puts.push(request.postData() ?? '');
      }
    });
    await picker.click();
    await page.getByRole('option', {name: /Retro Anime/}).click();
    await expect(picker).toContainText('Retro Anime');
    expect(puts.some(body => body.includes('retro-anime'))).toBe(true);
    return;
  }
  // Simple has no picker; the mode only hides it, so the endpoint takes
  // the same assignment from the same person.
  await expect(picker).toHaveCount(0);
  const bound = await page.request.put('/api/v1/models/roles/image.default', {
    data: {variant: 'retro-anime'},
  });
  expect(bound.ok()).toBe(true);
});
