import type {FrameLocator, Page} from '@playwright/test';

import {expect, test} from './fixtures.ts';

// Needs the stand-in model manager (e2e/models.py), which offers FLUX.2
// klein 4B and SDXS 512 and draws a gradient for any prompt.

interface Recipe {
  prompt: string;
  seed: number | null;
  steps: number | null;
  sampler: string | null;
  model: string | null;
}

async function openImages(page: Page): Promise<FrameLocator> {
  const enabled = await page.request.post('/api/v1/modules/images/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);
  await page.goto('/m/images');
  return page.frameLocator('iframe[title="Module"]');
}

async function recipes(page: Page, prompt: string): Promise<Recipe[]> {
  const response = await page.request.get('/api/modules/images/generations');
  expect(response.ok()).toBe(true);
  const generations: {recipe: Recipe}[] = await response.json();
  return generations
    .map(generation => generation.recipe)
    .filter(recipe => recipe.prompt === prompt);
}

// "The parameters follow the model chosen" binds Images' painter, for
// everyone: Bloom chooses it again after each test, failed or not.
test.afterEach(async ({page}) => {
  await page.request.delete('/api/v1/models/roles/images.painter');
});

async function draw(images: FrameLocator, prompt: string) {
  const box = images.getByRole('textbox', {name: 'Describe a picture'});
  await box.fill(prompt);
  await box.press('Enter');
}

test('Images shows its settings in Advanced only', async ({page, mode}) => {
  const images = await openImages(page);
  const shown = mode === 'advanced' ? 1 : 0;

  // Both: a prompt, a shape, one action.
  await expect(
    images.getByRole('textbox', {name: 'Describe a picture'}),
  ).toBeVisible();
  await expect(images.getByRole('button', {name: /^Shape: /})).toBeVisible();
  await expect(images.getByRole('button', {name: 'Send'})).toBeVisible();
  // Advanced only, and absent from Simple's page, not hidden.
  await expect(images.getByRole('button', {name: /^Model: /})).toHaveCount(
    shown,
  );
  await expect(images.getByRole('button', {name: 'Parameters'})).toHaveCount(
    shown,
  );
  await expect(images.getByRole('button', {name: /^Pictures: /})).toHaveCount(
    shown,
  );
  await expect(images.getByRole('button', {name: 'Add a picture'})).toHaveCount(
    shown,
  );
});

test('a picture keeps its recipe; Advanced makes it again', async ({
  page,
  mode,
}) => {
  const images = await openImages(page);
  const prompt = `A lighthouse at dusk, ${mode} ${Date.now()}`;

  if (mode === 'advanced') {
    await images.getByRole('button', {name: 'Parameters'}).click();
    await images.getByLabel('Steps', {exact: true}).fill('8');
    await images.getByLabel('Seed', {exact: true}).fill('1234');
    await page.keyboard.press('Escape');
  }
  await draw(images, prompt);
  await images.getByRole('button', {name: `Open “${prompt}”`}).click();
  const viewer = images.getByRole('dialog');
  await expect(viewer.getByRole('heading', {name: prompt})).toBeVisible();

  if (mode === 'simple') {
    // The prompt again, never the settings: Simple sends none.
    await expect(
      viewer.getByRole('button', {name: 'Use this prompt'}),
    ).toBeVisible();
    await expect(
      viewer.getByRole('button', {name: 'Use these settings'}),
    ).toHaveCount(0);
    await expect(viewer.getByText('Seed')).toHaveCount(0);
    await expect(viewer.getByRole('button', {name: 'Copy recipe'})).toHaveCount(
      0,
    );
    // Only the prompt and shape were chosen: the model's steps are not
    // in the recipe.
    const [made] = await recipes(page, prompt);
    expect(made.steps).toBeNull();
    expect(made.model).toBe('flux.2-klein-4b');
    return;
  }

  await expect(viewer.getByText('1234', {exact: true})).toBeVisible();
  await expect(viewer.getByRole('button', {name: 'Copy recipe'})).toBeVisible();
  await viewer.getByRole('button', {name: 'Use these settings'}).click();
  await expect(viewer).toHaveCount(0);
  await expect(
    images.getByRole('textbox', {name: 'Describe a picture'}),
  ).toHaveValue(prompt);
  await images.getByRole('button', {name: 'Send'}).click();
  await expect(
    images.getByRole('button', {name: `Open “${prompt}”`}),
  ).toHaveCount(2);

  const [again, first] = await recipes(page, prompt);
  // What was chosen, and nothing the model chose for itself.
  expect(first).toMatchObject({seed: 1234, steps: 8, sampler: null});
  expect(again).toEqual(first);
});

test('the parameters follow the model chosen', async ({page, mode}) => {
  const images = await openImages(page);
  const chip = images.getByRole('button', {name: /^Model: /});
  await expect(images.getByRole('button', {name: /^Shape: /})).toBeVisible();
  if (mode === 'simple') {
    // No chooser and no parameters: Bloom's model and its defaults.
    await expect(chip).toHaveCount(0);
    await expect(images.getByRole('button', {name: 'Parameters'})).toHaveCount(
      0,
    );
    return;
  }

  await chip.click();
  await images.getByRole('menuitemradio', {name: /SDXS 512/}).click();
  await expect(chip).toHaveAccessibleName('Model: SDXS 512');
  await images.getByRole('button', {name: 'Parameters'}).click();
  // SDXS takes a seed and nothing else to tune.
  await expect(images.getByLabel('Seed', {exact: true})).toBeVisible();
  await expect(images.getByLabel('Steps', {exact: true})).toHaveCount(0);
  await expect(images.getByLabel('CFG scale', {exact: true})).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(images.getByRole('button', {name: 'Add a picture'})).toHaveCount(
    0,
  );

  await chip.click();
  await images.getByRole('menuitemradio', {name: /FLUX\.2 klein 4B/}).click();
  await expect(chip).toHaveAccessibleName('Model: FLUX.2 klein 4B');
  await expect(images.getByRole('button', {name: 'Add a picture'})).toHaveCount(
    1,
  );
});

test('a picture with too many references says how many fit, in both modes', async ({
  page,
}) => {
  const images = await openImages(page);

  await draw(images, `Too many references ${Date.now()}`);

  const failed = images.getByRole('alert');
  await expect(
    failed.getByText('These are more reference pictures than fit in memory.'),
  ).toBeVisible();
  await expect(
    failed.getByText(
      'Use at most 1 reference picture, or ask an admin to choose a smaller model.',
    ),
  ).toBeVisible();
});
