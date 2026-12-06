import {expect, test} from './fixtures.ts';

test('Models has Assignments in Advanced only', async ({page, mode}) => {
  const count = {simple: 0, advanced: 1}[mode];
  await page.goto('/models');
  await expect(page.getByRole('tab', {name: 'Library'})).toBeVisible();
  await expect(page.getByRole('tab', {name: 'Assignments'})).toHaveCount(count);

  // A shared link says where the page lives instead of showing it.
  await page.goto('/models?tab=assignments');
  await expect(page.getByText('This is part of Advanced')).toHaveCount(
    1 - count,
  );
  await expect(
    page.getByRole('combobox', {name: /^Model for /}).first(),
  ).toHaveCount(count);
});

test('the library offers builds and the Fits filter in Advanced only', async ({
  page,
  mode,
}) => {
  const count = {simple: 0, advanced: 1}[mode];
  await page.goto('/models?tab=library');
  await expect(
    page.getByRole('searchbox', {name: 'Search models'}),
  ).toBeVisible();
  await expect(page.getByRole('button', {name: 'Fits'})).toHaveCount(count);
  const details = page.getByRole('button', {name: /^Show details of /});
  if (count === 0) {
    await expect(details).toHaveCount(0);
    return;
  }
  await details.first().click();
  await expect(page.getByText('Builds', {exact: true})).toBeVisible();
});

test('⌘K offers Assignments in Advanced only', async ({page, mode}) => {
  await page.goto('/');
  await page.getByRole('button', {name: 'Search'}).click();
  await page.getByRole('dialog').getByRole('combobox').fill('Assignments');
  await expect(
    page.getByRole('option', {name: 'Assignments', exact: true}),
  ).toHaveCount({simple: 0, advanced: 1}[mode]);
});

test('the overview names what holds memory in Advanced only', async ({
  page,
  mode,
}) => {
  await page.goto('/models');
  await expect(page.getByText('Memory', {exact: true})).toBeVisible();
  await expect(page.getByText(/\d+ threads$/)).toHaveCount(
    {simple: 0, advanced: 1}[mode],
  );
});

test('a loaded model’s notes are in Advanced only', async ({page, mode}) => {
  const why =
    'Loading again, because FLUX.2 klein needed the memory it was using.';
  await page.route('**/api/v1/models/loaded', route =>
    route.fulfill({
      json: [
        {
          id: 'tiny-q4',
          model: 'tiny',
          variant: 'tiny-q4',
          engine: 'llamacpp',
          device: 'cuda:0',
          state: 'loading',
          estimate_mb: 19_727,
          measured_mb: null,
          reserved_mb: 8807,
          pinned: false,
          busy: 0,
          keep_alive: 300,
          unloads_in: null,
          loaded_at: null,
          roles: ['chat.default'],
          notes: [{code: 'reloaded', message: why}],
        },
      ],
    }),
  );
  await page.goto('/models');
  await expect(page.getByText('Chat', {exact: true})).toBeVisible();
  const count = {simple: 0, advanced: 1}[mode];
  await expect(page.getByText(why)).toHaveCount(count);
  await expect(page.getByText('Loading · GPU · 8.6 GB of 19.3 GB')).toHaveCount(
    count,
  );
});

test('the overview says it could not check, not that nothing is ready', async ({
  page,
}) => {
  const failure = {
    status: 502,
    contentType: 'application/problem+json',
    json: {
      type: 'about:blank',
      title: 'Bad Gateway',
      status: 502,
      code: 'models_unreachable',
      detail: 'The model manager did not answer. Try again in a moment.',
    },
  };
  await page.route('**/api/v1/models/loaded', route => route.fulfill(failure));
  await page.route('**/api/v1/models/downloads', route =>
    route.fulfill(failure),
  );
  await page.goto('/models');
  await expect(
    page.getByText('Couldn’t check which models are ready'),
  ).toBeVisible();
  await expect(page.getByText('Couldn’t check the downloads')).toBeVisible();
  await expect(page.getByText('No models yet')).toHaveCount(0);
});

test('a download that shares its files offers no removal', async ({page}) => {
  // Two windows of one model over the same files, as Qwen4's are.
  await page.route('**/api/v1/models/catalog', async route => {
    const body = await (await route.fetch()).json();
    const model = body.models[0];
    model.variants.push({...model.variants[0], id: 'tiny-q4-1k'});
    for (const variant of model.variants) {
      variant.downloaded = true;
      variant.missing_bytes = 0;
    }
    await route.fulfill({json: body});
  });
  await page.route('**/api/v1/models/storage', route =>
    route.fulfill({
      json: {
        disk_total_bytes: 1000,
        disk_free_bytes: 500,
        used_bytes: 10,
        partial_bytes: 0,
        reclaimable_bytes: 0,
        variants: ['tiny-q4', 'tiny-q4-1k'].map(variant => ({
          model: 'tiny',
          variant,
          bytes: 10,
          frees_bytes: 0,
          complete: true,
          roles: [],
          reclaimable: true,
        })),
      },
    }),
  );
  await page.goto('/models?tab=storage');

  await expect(
    page.getByText('Shares its files with another download'),
  ).toHaveCount(2);
  await page
    .getByRole('button', {name: /^More for /})
    .first()
    .click();
  await expect(
    page.getByText(/removing it would\s+free nothing/),
  ).toBeVisible();
  await expect(page.getByRole('menuitem', {name: /^Remove/})).toHaveCount(0);
});
