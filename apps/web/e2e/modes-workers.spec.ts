import type {Page} from '@playwright/test';

import {expect, test} from './fixtures.ts';

// Needs the stand-in model manager (e2e/models.py): adding a provider of
// kind `bloom` adds its worker `gpu`, GPU box, which offers SDXL Base as
// `gpu:sdxl-e2e-q8` and draws it as if there.

const WORKER = 'gpu:sdxl-e2e-q8';

// The Lab workflow a test made, if any.
let workflow: string | undefined;

// The worker and the bindings are everyone's: remove them after each test,
// failed or not, with what the test made.
test.afterEach(async ({page}) => {
  await page.request.delete('/api/v1/models/roles/images.painter');
  await page.request.delete('/api/v1/models/roles/lab.painter');
  await page.request.delete('/api/v1/models/providers/gpu');
  if (workflow) {
    await page.request.delete(`/api/modules/lab/workflows/${workflow}`);
    workflow = undefined;
  }
});

/** Adds the worker and offers its model, as an admin. */
async function addWorker(page: Page) {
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
}

/** Adds the worker, offers its model and binds `role` to it, as an admin. */
async function bindToWorker(page: Page, role: string) {
  await addWorker(page);
  const bound = await page.request.put(`/api/v1/models/roles/${role}`, {
    data: {variant: WORKER},
  });
  expect(bound.ok()).toBe(true);
}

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
  await expect(
    dialog.getByText('Bloom worker refused the token'),
  ).toBeVisible();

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
  // The worker's model is told apart from a local one by its worker.
  await images
    .getByRole('menuitemradio', {
      name: 'SDXL Base GPU box Leaves this machine',
    })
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
  ).toBeVisible({timeout: 30_000});
  expect(await drawnWith(page, prompt)).toEqual([WORKER]);
});

test('Images bound to a worker draws there, in both modes', async ({
  page,
  mode,
}) => {
  // An admin added the worker and bound Images to it, as above.
  await bindToWorker(page, 'images.painter');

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
  ).toBeVisible({timeout: 30_000});
  expect(await drawnWith(page, prompt)).toEqual([WORKER]);
});

test('a model deleted on the worker is shown gone, in Advanced', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'Providers are absent from Simple (above).');
  await addWorker(page);
  // Its admin deletes the model there.
  const deleted = await page.request.post(
    `${process.env.BLOOM_MODELS_URL}/e2e/worker/delete`,
  );
  expect(deleted.ok()).toBe(true);

  await page.goto('/models/providers/gpu');
  await expect(page.getByText(/^No longer on GPU box/)).toHaveCount(0);
  await page.getByRole('button', {name: 'Test', exact: true}).click();
  await expect(page.getByText('It no longer has SDXL Base.')).toBeVisible();
  await expect(
    page.getByText('No longer on GPU box: download it there again, then test.'),
  ).toBeVisible();

  // Images offers it no more.
  const images = await openImages(page);
  await images.getByRole('button', {name: /^Model: /}).click();
  await expect(images.getByRole('menuitemradio').first()).toBeVisible();
  await expect(
    images.getByRole('menuitemradio', {name: /GPU box/}),
  ).toHaveCount(0);
});

test('a Lab graph runs on a worker’s model, in Advanced', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (modes-lab).');
  const enabled = await page.request.post('/api/v1/modules/lab/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);
  await bindToWorker(page, 'lab.painter');
  const link = (from: string, output: string) => ({from, output});
  const encode = (text: string) => ({
    type: 'sd.encode_prompt',
    inputs: {clip: link('ckpt', 'clip'), text},
  });
  const name = `On the worker ${Date.now()}`;
  const made = await page.request.post('/api/modules/lab/workflows', {
    data: {
      name,
      nodes: {
        ckpt: {type: 'sd.load_checkpoint'},
        pos: encode('a heron on a worker'),
        neg: encode(''),
        empty: {type: 'sd.empty_latent'},
        sample: {
          type: 'sd.sampler',
          inputs: {
            model: link('ckpt', 'model'),
            positive: link('pos', 'conditioning'),
            negative: link('neg', 'conditioning'),
            latent_image: link('empty', 'latent'),
            seed: 5,
          },
        },
        out: {
          type: 'sd.vae_decode',
          inputs: {samples: link('sample', 'latent'), vae: link('ckpt', 'vae')},
        },
      },
    },
  });
  expect(made.ok()).toBe(true);
  workflow = ((await made.json()) as {id: string}).id;
  // What the stand-in model manager was sent, and with which variant.
  const sent = async () =>
    (await (
      await page.request.get(`${process.env.BLOOM_MODELS_URL}/e2e/images`)
    ).json()) as {model: string; prompt: string; variant: string}[];
  const before = (await sent()).length;

  await page.goto('/m/lab');
  const lab = page.frameLocator('iframe[title="Module"]');
  await lab.getByRole('button', {name: new RegExp(`^${name}`)}).click();
  // Its model is told apart from a local SDXL Base by its worker.
  await expect(
    lab.getByRole('group', {name: 'Load Checkpoint “ckpt”'}),
  ).toContainText(/SDXL Base\s*· GPU box/);
  await lab.getByRole('button', {name: 'Run', exact: true}).click();

  await expect(
    lab.getByRole('button', {name: /^Open the picture of “out”/}),
  ).toBeVisible({timeout: 30_000});
  expect(
    (await sent())
      .slice(before)
      .map(({model, prompt, variant}) => [model, prompt, variant]),
  ).toEqual([['lab.painter', 'a heron on a worker', WORKER]]);
});
