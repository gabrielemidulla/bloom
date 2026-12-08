import {request, type Browser, type Page} from '@playwright/test';

import {ADMIN, expect, test} from './fixtures.ts';

// The model manager is core's test fake: a Civitai search finds Paper Cut
// (already added), Film Grain, Ink Wash (blurred), Clay Figures (refused)
// and, on a second page, four more, Screen Legend a real person and Night
// Market one Civitai gives only with a key, most downloaded first; "later"
// finds nothing on its first page, "again" the same page every time. Hugging
// Face is always busy. An import moves a step each time the imports are
// listed.

const MEMBER_ROLE_ID = '00000000-0000-0000-0000-00000000000b';

async function openFind(page: Page) {
  await page.goto('/models?tab=find');
  await expect(
    page.getByRole('searchbox', {name: 'Search LoRAs'}),
  ).toBeVisible();
}

const card = (page: Page, name: string) =>
  page.getByRole('button', {name, exact: true});

test.beforeEach(async ({page}) => {
  // Film Grain is added by a test: each starts without it.
  const gone = await page.request.delete(
    '/api/v1/models/library/entries/film-grain',
  );
  expect(gone.status()).toBe(204);
});

test('Find adds a LoRA, says how far it is, and deletes it', async ({page}) => {
  await openFind(page);
  await card(page, 'Film Grain').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByRole('heading', {name: 'Film Grain'})).toBeVisible();
  await expect(sheet.getByText('Uses 151 MB')).toBeVisible();
  await expect(sheet.getByText('· 18 GB stays free')).toBeVisible();
  await expect(
    sheet.getByText('You may sell pictures you make with it.'),
  ).toBeVisible();
  await expect(
    sheet.getByRole('button', {name: 'Copy 35mm photo'}),
  ).toBeVisible();

  await sheet.getByRole('button', {name: 'Add', exact: true}).click();
  await expect(
    sheet.getByRole('progressbar', {name: 'Adding Film Grain'}),
  ).toBeVisible();
  await expect(sheet.getByText('Checking the file is safe to use')).toBeVisible(
    {timeout: 10_000},
  );
  await expect(sheet.getByText('In your library')).toBeVisible({
    timeout: 10_000,
  });
  await page.keyboard.press('Escape');

  await page.getByRole('button', {name: /^Added/}).click();
  const row = page.getByRole('listitem').filter({hasText: 'Film Grain'});
  await expect(row).toContainText('SDXL · 151 MB');
  await row.getByRole('button', {name: 'Delete Film Grain'}).click();
  await page
    .getByRole('dialog')
    .getByRole('button', {name: 'Delete', exact: true})
    .click();
  await expect(page.getByText('Film Grain deleted')).toBeVisible();
  await expect(row).toHaveCount(0);
});

test('a LoRA Bloom can’t add says why in place of Add', async ({page}) => {
  await openFind(page);
  await card(page, 'Clay Figures').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Bloom can’t add this')).toBeVisible();
  await expect(
    sheet.getByText('Bloom only adds safetensors and GGUF files.', {
      exact: false,
    }),
  ).toBeVisible();
  await expect(
    sheet.getByRole('button', {name: 'Add', exact: true}),
  ).toHaveCount(0);
});

test('a picture over PG shows blurred, and an added LoRA says so', async ({
  page,
}) => {
  await openFind(page);
  const ink = page.getByRole('listitem').filter({hasText: 'Ink Wash'});
  await expect(ink.getByText('Blurred')).toBeVisible();
  const paper = page.getByRole('listitem').filter({hasText: 'Paper Cut'});
  await expect(paper.getByText('Added', {exact: true})).toBeVisible();
  await loadMore(page);
  await expect(card(page, 'Line Art')).toBeVisible();
});

/** Scrolls to the end of the results, where the next page loads. */
async function loadMore(page: Page) {
  await page.getByRole('tabpanel').hover();
  await page.mouse.wheel(0, 4000);
}

test('a result shows its downloads, likes and age, in full when asked', async ({
  page,
}) => {
  await openFind(page);
  const film = page.getByRole('listitem').filter({hasText: 'Film Grain'});
  await expect(film).toContainText('216K');
  await expect(film).toContainText('12.5K');
  await expect(film.getByText('215,870 downloads')).toBeAttached();
  await expect(film.getByText('12,455 likes')).toBeAttached();
  await card(page, 'Film Grain').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('215,870')).toBeVisible();
  await expect(sheet.getByText('Jun 18, 2025')).toBeVisible();
  await expect(
    sheet.getByRole('link', {name: 'Civitai'}).locator('[data-brand=civitai]'),
  ).toBeVisible();
});

test('the source switch shows each source’s logo', async ({page}) => {
  await openFind(page);
  for (const [name, brand] of [
    ['Civitai', 'civitai'],
    ['Hugging Face', 'huggingface'],
  ]) {
    await expect(
      page.getByRole('radio', {name}).locator(`[data-brand=${brand}]`),
    ).toBeVisible();
  }
});

test('the order and filters are in the address and are cleared at once', async ({
  page,
}) => {
  await openFind(page);
  await page.getByRole('combobox', {name: 'Sort'}).click();
  await page.getByRole('option', {name: 'Newest'}).click();
  await expect(page).toHaveURL(/sort=newest/);
  await expect(page.getByRole('listitem').first()).toContainText(
    'Night Market',
  );

  await page.getByRole('button', {name: 'Filters', exact: true}).click();
  await page.getByLabel('Creator').fill('lumen');
  await page.keyboard.press('Escape');
  await expect(page).toHaveURL(/creator=lumen/);
  await expect(card(page, 'Film Grain')).toBeVisible();
  await expect(card(page, 'Paper Cut')).toHaveCount(0);

  // Shared or reloaded, the search is the same.
  await page.reload();
  await expect(page.getByRole('combobox', {name: 'Sort'})).toHaveText('Newest');
  await expect(
    page.getByRole('button', {name: 'Filters, 1 set'}),
  ).toBeVisible();
  await expect(card(page, 'Paper Cut')).toHaveCount(0);

  await page.getByRole('button', {name: 'Clear filters'}).click();
  await expect(page).not.toHaveURL(/sort=|creator=/);
  await expect(card(page, 'Paper Cut')).toBeVisible();
  await expect(page.getByRole('button', {name: 'Clear filters'})).toHaveCount(
    0,
  );
});

test('a shared link sets only filters the page shows', async ({page, mode}) => {
  const searched: URL[] = [];
  page.on('request', sent => {
    if (sent.url().includes('/library/search'))
      searched.push(new URL(sent.url()));
  });
  // A tag Civitai would refuse, and a kind of LoRA Simple has no control for.
  await page.goto('/models?tab=find&creator=lumen&tag=-x&type=dora');
  await expect(card(page, 'Film Grain')).toBeVisible();
  await expect(card(page, 'Paper Cut')).toHaveCount(0);
  await expect(
    page.getByRole('button', {
      name: {simple: 'Filters, 1 set', advanced: 'Filters, 2 set'}[mode],
    }),
  ).toBeVisible();
  const asked = searched.at(-1)!.searchParams;
  expect(asked.get('creator')).toBe('lumen');
  expect(asked.get('tag')).toBeNull();
  expect(asked.get('lora_type')).toBe({simple: null, advanced: 'dora'}[mode]);
});

test('the search field follows the address back and forward', async ({
  page,
}) => {
  await page.goto('/models?tab=find&q=ink');
  const field = page.getByRole('searchbox', {name: 'Search LoRAs'});
  await expect(field).toHaveValue('ink');
  await page.evaluate(() => {
    history.pushState(history.state, '', '/models?tab=find&q=film');
    history.pushState(history.state, '', '/models?tab=find&q=clay');
  });
  await page.goBack();
  await expect(field).toHaveValue('film');
  await expect(card(page, 'Film Grain')).toBeVisible();
  await expect(card(page, 'Ink Wash')).toHaveCount(0);
});

test('a first page with nothing yet offers to keep looking', async ({page}) => {
  await page.goto('/models?tab=find&q=later');
  await expect(
    page.getByText('Nothing Bloom can use on Civitai so far.'),
  ).toBeVisible();
  await expect(page.getByText('No LoRAs match')).toHaveCount(0);
  await page.getByRole('button', {name: 'Keep looking'}).click();
  await expect(card(page, 'Film Grain')).toBeVisible();
});

test('scrolling stops loading at a page that added nothing', async ({page}) => {
  let searches = 0;
  page.on('request', sent => {
    if (sent.url().includes('/library/search')) searches++;
  });
  // The stand-in sends the same four however far it is asked.
  await page.goto('/models?tab=find&q=again');
  await expect(card(page, 'Film Grain')).toBeVisible();
  await loadMore(page);
  await expect.poll(() => searches).toBe(2);
  await loadMore(page);
  await page.waitForTimeout(1000);
  expect(searches).toBe(2);
  // Each card once, though two pages listed it.
  await expect(card(page, 'Film Grain')).toHaveCount(1);
  await page.getByRole('button', {name: 'Load more'}).click();
  await expect.poll(() => searches).toBe(3);
});

test('an admin without a Civitai key is told what one is for', async ({
  page,
}) => {
  const hint = page.getByText(
    'Many Civitai files can only be added with a Civitai key.',
  );
  await openFind(page);
  await expect(hint).toBeVisible();
  await page.getByRole('button', {name: 'Add a key'}).click();
  await expect(
    page.getByRole('dialog').getByLabel('Civitai API key', {exact: true}),
  ).toBeVisible();
  await page.keyboard.press('Escape');

  await page.getByRole('radio', {name: 'Hugging Face'}).click();
  await expect(hint).toHaveCount(0);
  await page.getByRole('radio', {name: 'Civitai'}).click();
  await page.getByRole('button', {name: 'Hide this hint'}).click();
  await expect(hint).toHaveCount(0);
  // Hidden for the rest of the visit.
  await page.reload();
  await expect(card(page, 'Film Grain')).toBeVisible();
  await expect(hint).toHaveCount(0);
});

test('an admin with a Civitai key is not told to add one', async ({page}) => {
  await settle(page, {civitai_key: 'a-civitai-key'});
  try {
    await openFind(page);
    await expect(card(page, 'Film Grain')).toBeVisible();
    await expect(
      page.getByText('Many Civitai files can only be added', {exact: false}),
    ).toHaveCount(0);
  } finally {
    await settle(page, {civitai_key: ''});
  }
});

test('each source offers only the orders and filters it has', async ({
  page,
  mode,
}) => {
  await openFind(page);
  await expect(page.getByRole('combobox', {name: 'Period'})).toBeVisible();
  await page.getByRole('combobox', {name: 'Sort'}).click();
  await expect(
    page.getByRole('option', {name: 'Recently updated'}),
  ).toHaveCount(0);
  await page.keyboard.press('Escape');
  // The kind of LoRA is Advanced, and Civitai's alone.
  await page.getByRole('button', {name: 'Filters', exact: true}).click();
  await expect(
    page.getByRole('radiogroup', {name: 'Kind of LoRA'}),
  ).toHaveCount({simple: 0, advanced: 1}[mode]);
  await page.keyboard.press('Escape');

  await page.getByRole('radio', {name: 'Hugging Face'}).click();
  await expect(page.getByRole('combobox', {name: 'Period'})).toHaveCount(0);
  await page.getByRole('combobox', {name: 'Sort'}).click();
  await expect(
    page.getByRole('option', {name: 'Recently updated'}),
  ).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', {name: 'Filters', exact: true}).click();
  await expect(
    page.getByRole('radiogroup', {name: 'Kind of LoRA'}),
  ).toHaveCount(0);
});

test('a file that needs a key says so, and leads an admin to the key', async ({
  page,
}) => {
  await openFind(page);
  await loadMore(page);
  await card(page, 'Night Market').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('A Civitai key is needed')).toBeVisible();
  await expect(
    sheet.getByRole('link', {name: 'Make one on Civitai'}),
  ).toHaveAttribute('href', 'https://civitai.com/user/account');
  await expect(
    sheet.getByRole('button', {name: 'Add', exact: true}),
  ).toHaveCount(0);
  await sheet.getByRole('button', {name: 'Add a key'}).click();
  await expect(
    page.getByRole('dialog').getByLabel('Civitai API key', {exact: true}),
  ).toBeVisible();
});

test('a blurred picture shows when clicked, on its card and in its sheet', async ({
  page,
}) => {
  await openFind(page);
  const ink = page.getByRole('listitem').filter({hasText: 'Ink Wash'});
  await expect(ink.locator('img')).not.toHaveAttribute('src', /reveal/);
  await ink.getByRole('button', {name: 'Show the picture of Ink Wash'}).click();
  await expect(ink.locator('img')).toHaveAttribute('src', /\?reveal=true$/);
  await expect(ink.getByText('Blurred')).toHaveCount(0);

  // Shown until the page loads again; then the sheet asks too.
  await page.reload();
  await card(page, 'Ink Wash').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Blurred')).toBeVisible();
  await sheet
    .getByRole('button', {name: 'Show the picture of Ink Wash'})
    .click();
  await expect(sheet.locator('img')).toHaveAttribute('src', /\?reveal=true$/);
  await expect(sheet.getByText('Blurred')).toHaveCount(0);
});

/** Sets the library's settings as an admin, through core. */
async function settle(page: Page, change: Record<string, unknown>) {
  const set = await page.request.patch('/api/v1/models/library/settings', {
    data: change,
  });
  expect(set.ok()).toBe(true);
}

test('a model of a real person is refused until an admin allows them', async ({
  page,
}) => {
  await settle(page, {allow_real_people: false});
  try {
    await openFind(page);
    await loadMore(page);
    await card(page, 'Screen Legend').click();
    const sheet = page.getByRole('dialog');
    await expect(sheet.getByText('Bloom can’t add this')).toBeVisible();
    await expect(
      sheet.getByText(
        'An admin can allow models of real people in Models › Find › Settings.',
        {exact: false},
      ),
    ).toBeVisible();
    await expect(
      sheet.getByRole('button', {name: 'Add', exact: true}),
    ).toHaveCount(0);
    await page.keyboard.press('Escape');

    await page.getByRole('button', {name: 'Library settings'}).click();
    const dialog = page.getByRole('dialog');
    const people = dialog.getByRole('switch', {
      name: 'Allow models of real people',
    });
    await expect(people).toHaveAttribute('aria-checked', 'false');
    await people.click();
    await dialog.getByRole('button', {name: 'Save'}).click();
    await expect(dialog).toHaveCount(0);

    await card(page, 'Screen Legend').click();
    await expect(
      page.getByRole('dialog').getByRole('button', {name: 'Add', exact: true}),
    ).toBeVisible();
  } finally {
    await settle(page, {allow_real_people: false});
  }
});

test('families that take no LoRAs say so, and are not offered', async ({
  page,
}) => {
  await openFind(page);
  const filters = page.getByRole('toolbar', {name: 'Filter LoRAs'});
  await expect(filters.getByRole('button', {name: 'SDXL'})).toBeVisible();
  await expect(
    filters.getByRole('button', {name: 'Stable Diffusion 3'}),
  ).toHaveCount(0);
  // Why is behind the hint at the end of the chips, not under them.
  await expect(page.getByText('cannot yet check')).toHaveCount(0);
  await page.getByRole('button', {name: 'About families'}).click();
  const hint = page.getByRole('dialog', {name: 'About families'});
  await expect(hint).toContainText('Stable Diffusion 3');
  await expect(hint).toContainText(
    'Bloom cannot yet check that a LoRA fits SD 3.5.',
  );
  await expect(hint).not.toContainText('SDXL');
});

for (const width of [1280, 1512, 390]) {
  test(`the toolbar stays inside the page at ${width} px`, async ({page}) => {
    await page.setViewportSize({width, height: 900});
    for (const kind of ['lora', 'checkpoint']) {
      await page.goto(`/models?tab=find&kind=${kind}`);
      const chips = page.getByRole('toolbar', {name: /^Filter /});
      await expect(chips.getByRole('button', {name: 'All'})).toBeVisible();
      const column = page.getByRole('searchbox', {name: /^Search /});
      // The content column: the search field's container row.
      const right = await column.evaluate(field => {
        const toolbar = field.closest('.space-y-3');
        return toolbar ? toolbar.getBoundingClientRect().right : 0;
      });
      const overflowing = await page.evaluate(limit => {
        const toolbar = document.querySelector(
          '[role=toolbar][aria-label^="Filter "]',
        );
        const row = toolbar?.closest('.space-y-3');
        return [...(row?.querySelectorAll('*') ?? [])]
          .filter(each => !each.closest('[role=toolbar]') || each === toolbar)
          .filter(each => each.getBoundingClientRect().right > limit + 0.5)
          .map(each => each.outerHTML.slice(0, 80));
      }, right);
      expect(overflowing).toEqual([]);
      // The page itself never scrolls sideways.
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
      ).toBe(true);
    }
  });
}

test('families show their maker’s mark, and All none', async ({page}) => {
  await openFind(page);
  const chips = page.getByRole('toolbar', {name: 'Filter LoRAs'});
  await expect(chips.getByRole('button', {name: 'FLUX.1'})).toBeVisible();
  await expect(chips.locator('[data-mark="bfl"]')).toHaveCount(3);
  await expect(chips.locator('[data-mark="stability"]')).toHaveCount(2);
  await expect(
    chips.getByRole('button', {name: 'All'}).locator('[data-mark]'),
  ).toHaveCount(0);
});

test('a rating narrows within the ceiling, whose higher levels are absent', async ({
  page,
}) => {
  const ratings = () =>
    page.getByRole('group', {name: 'Rating'}).getByRole('checkbox');
  const openFilters = async () => {
    await page.getByRole('button', {name: /^Filters/}).click();
  };
  try {
    // PG-13 alone is nothing to choose.
    await settle(page, {max_level: 'pg13'});
    await openFind(page);
    await openFilters();
    await expect(page.getByRole('group', {name: 'Rating'})).toHaveCount(0);
    await page.keyboard.press('Escape');

    await settle(page, {max_level: 'x'});
    await openFind(page);
    await openFilters();
    await expect(ratings()).toHaveCount(3);
    await expect(page.getByRole('checkbox', {name: 'XXX'})).toHaveCount(0);
    // What each level counts is in a hint, not under the boxes.
    await page.getByRole('button', {name: 'About ratings'}).click();
    await expect(
      page.getByRole('dialog', {name: 'About ratings'}),
    ).toContainText('counts as R');

    await settle(page, {max_level: 'r'});
    await openFind(page);
    await openFilters();
    await expect(ratings()).toHaveCount(2);
    await expect(
      page.getByRole('checkbox', {name: 'X', exact: true}),
    ).toHaveCount(0);
    const searched = page.waitForRequest(request =>
      request.url().includes('rating=pg13'),
    );
    await page.getByRole('checkbox', {name: 'R'}).click();
    await searched;
    await expect(page).toHaveURL(/rating=pg13/);
    // The last one ticked stays so.
    await expect(page.getByRole('checkbox', {name: 'PG-13'})).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(
      page.getByRole('button', {name: 'Filters, 1 set'}),
    ).toBeVisible();
    await page.getByRole('button', {name: 'Clear filters'}).click();
    await expect(page).not.toHaveURL(/rating=/);

    // A link past the ceiling is read within it.
    await page.goto('/models?tab=find&rating=xxx');
    await expect(page.getByRole('button', {name: 'Filters'})).toBeVisible();
  } finally {
    await settle(page, {max_level: 'pg13'});
  }
});

test('the endpoint refuses a rating past the ceiling', async ({page}) => {
  const past = await page.request.get('/api/v1/models/library/search', {
    params: {rating: 'r'},
  });
  expect(past.status()).toBe(400);
  expect((await past.json()).code).toBe('rating_above_ceiling');
});

test('a busy source says so and to try again', async ({page}) => {
  await openFind(page);
  await page.getByRole('radio', {name: 'Hugging Face'}).click();
  const alert = page.getByRole('alert').filter({hasText: 'The source is busy'});
  await expect(alert).toContainText('Try again in a minute');
  await expect(alert.getByRole('button', {name: 'Try again'})).toBeVisible();
});

test('a LoRA in use is kept, and the dashboard says why', async ({page}) => {
  await openFind(page);
  await page.getByRole('button', {name: /^Added/}).click();
  const row = page.getByRole('listitem').filter({hasText: 'Soft Focus'});
  await expect(row.getByText('In use')).toBeVisible();
  await row.getByRole('button', {name: 'Delete Soft Focus'}).click();
  await page
    .getByRole('dialog')
    .getByRole('button', {name: 'Delete', exact: true})
    .click();
  await expect(
    page.getByText('A picture is being drawn with it.', {exact: false}),
  ).toBeVisible();
  await expect(row).toHaveCount(1);
});

test('what a LoRA changes is in Advanced only', async ({page, mode}) => {
  await openFind(page);
  await page.getByRole('button', {name: /^Added/}).click();
  const row = page.getByRole('listitem').filter({hasText: 'Paper Cut'});
  await expect(row).toContainText('SDXL');
  await expect(row.getByText('changes the model', {exact: false})).toHaveCount(
    {simple: 0, advanced: 1}[mode],
  );
});

test('a LoRA’s file and version are in Advanced only', async ({page, mode}) => {
  const count = {simple: 0, advanced: 1}[mode];
  await openFind(page);
  await card(page, 'Film Grain').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Family', {exact: true})).toBeVisible();
  // What it was trained on is for everyone: it may act weakly on another
  // model of its family.
  await expect(sheet.getByText('Trained on', {exact: true})).toBeVisible();
  await expect(sheet.getByText('SDXL 1.0', {exact: true})).toBeVisible();
  await expect(sheet.getByText('File', {exact: true})).toHaveCount(count);
  await expect(sheet.getByText('film-grain.safetensors')).toHaveCount(count);
});

test('the library’s keys are set and removed, never shown', async ({page}) => {
  await openFind(page);
  await page.getByRole('button', {name: 'Library settings'}).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Not set', {exact: true})).toHaveCount(2);
  await expect(dialog.getByRole('link', {name: 'Get a key'})).toHaveAttribute(
    'href',
    /civitai\.com/,
  );
  await expect(dialog.getByRole('link', {name: 'Get a token'})).toHaveAttribute(
    'href',
    /huggingface\.co/,
  );
  await dialog
    .getByLabel('Civitai API key', {exact: true})
    .fill('secret-civitai-key');
  await dialog.getByRole('radio', {name: 'XXX', exact: true}).click();
  const people = dialog.getByRole('switch', {
    name: 'Allow models of real people',
  });
  await expect(people).toHaveAttribute('aria-checked', 'false');
  await people.click();
  await dialog.getByRole('button', {name: 'Save'}).click();
  await expect(page.getByText('Library settings saved')).toBeVisible();

  await page.getByRole('button', {name: 'Library settings'}).click();
  await expect(
    dialog.getByRole('radio', {name: 'XXX', exact: true}),
  ).toHaveAttribute('aria-checked', 'true');
  await expect(people).toHaveAttribute('aria-checked', 'true');
  await expect(dialog.getByLabel('Civitai API key', {exact: true})).toHaveValue(
    '',
  );
  await expect(dialog.getByText('Set', {exact: true})).toHaveCount(1);
  await dialog.getByRole('button', {name: 'Remove'}).click();
  await expect(page.getByText('Civitai API key removed')).toBeVisible();
  await expect(dialog.getByText('Not set', {exact: true})).toHaveCount(2);
  await dialog.getByRole('radio', {name: 'PG-13'}).click();
  await people.click();
  await dialog.getByRole('button', {name: 'Save'}).click();
  // Saved and closed: the toast from the first save may still show.
  await expect(dialog).toHaveCount(0);
});

test('a library setting explains itself from the keyboard', async ({page}) => {
  await openFind(page);
  await page.getByRole('button', {name: 'Library settings'}).click();
  const dialog = page.getByRole('dialog', {name: 'Library settings'});
  const about = dialog.getByRole('button', {
    name: 'About most mature content',
  });
  await expect(about).toHaveAttribute('aria-expanded', 'false');
  await about.focus();
  await page.keyboard.press('Enter');
  await expect(about).toHaveAttribute('aria-expanded', 'true');
  const hint = page.getByRole('dialog', {name: 'About most mature content'});
  await expect(hint).toContainText('Civitai counts what it hasn’t rated as R.');
  await page.keyboard.press('Escape');
  await expect(hint).toHaveCount(0);
  await expect(about).toBeFocused();
  // Escape closed the hint only.
  await expect(dialog).toBeVisible();
});

/**
 * A page signed in as a member in `mode`: they may see models, not manage
 * them. Made the first time.
 */
async function memberPage(
  browser: Browser,
  baseURL: string | undefined,
  mode: string,
): Promise<Page> {
  const email = `member-${mode}@bloom.test`;
  const password = 'mode-test-password';
  const context = await browser.newContext({baseURL});
  const page = await context.newPage();
  if (
    !(
      await page.request.post('/api/v1/auth/login', {data: {email, password}})
    ).ok()
  ) {
    const admin = await request.newContext({baseURL});
    expect((await admin.post('/api/v1/auth/login', {data: ADMIN})).ok()).toBe(
      true,
    );
    const invitation = await admin.post('/api/v1/invitations', {
      data: {role_id: MEMBER_ROLE_ID},
    });
    const {token} = await invitation.json();
    const joined = await page.request.post('/api/v1/invitations/accept', {
      data: {token, name: 'Mel Member', email, password},
    });
    expect(joined.ok()).toBe(true);
    await admin.dispose();
  }
  const set = await page.request.patch('/api/v1/auth/me', {data: {mode}});
  expect(set.ok()).toBe(true);
  return page;
}

test('someone who may not manage models is asked to find an admin', async ({
  browser,
  baseURL,
  mode,
}) => {
  const page = await memberPage(browser, baseURL, mode);
  await openFind(page);
  await expect(
    page.getByRole('button', {name: 'Library settings'}),
  ).toHaveCount(0);
  // Only an admin can add a key: a member is not told about one.
  await expect(card(page, 'Film Grain')).toBeVisible();
  await expect(
    page.getByText('Many Civitai files can only be added', {exact: false}),
  ).toHaveCount(0);
  await card(page, 'Film Grain').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByText('Ask an admin to add this.')).toBeVisible();
  await expect(
    sheet.getByRole('link', {name: 'Open on Civitai'}),
  ).toHaveAttribute('href', /civitai\.com/);
  await expect(
    sheet.getByRole('button', {name: 'Add', exact: true}),
  ).toHaveCount(0);
  await page.keyboard.press('Escape');
  await loadMore(page);
  await card(page, 'Night Market').click();
  await expect(
    sheet.getByText('Ask an admin to add a Civitai key to Bloom.'),
  ).toBeVisible();
  await expect(sheet.getByRole('button', {name: 'Add a key'})).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.getByRole('button', {name: /^Added/}).click();
  await expect(page.getByText('Paper Cut')).toBeVisible();
  await expect(page.getByRole('button', {name: /^Delete /})).toHaveCount(0);

  // The mode only hides: the endpoint refuses them the same in both.
  const added = await page.request.post('/api/v1/models/library/imports', {
    data: {source: 'civitai', id: '104'},
  });
  expect(added.status()).toBe(403);
  expect((await added.json()).code).toBe('permission_denied');
  await page.context().close();
});
