import type {Page} from '@playwright/test';

import {askBloom, expect, test} from './fixtures.ts';

// Replies outlive the page. Needs a chat model slow enough to be caught at
// work: `stack.sh` puts one behind BLOOM_MODELS_URL (models.py), which tells
// a story of some 50 words over 20 s and asks to turn Voice off.

/** Asks from Home and lands in the new chat, whose page it returns. */
async function ask(page: Page, text: string) {
  const box = await askBloom(page);
  await box.fill(text);
  await box.press('Enter');
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  return page.frameLocator('iframe[title="Module"]');
}

/** Waits for the assistant to be at work. */
async function working(page: Page) {
  await expect(
    page.getByRole('status').filter({hasText: /^Working/}),
  ).toBeVisible({timeout: 15_000});
}

// Replies outlive their tests: stopped, so this one's runs at once.
test.beforeEach(async ({page}) => {
  const listed = await page.request.get('/api/v1/modules/chat/items?limit=100');
  for (const item of (await listed.json()).items) {
    if (item.state) {
      await page.request.post(
        `/api/modules/chat/conversations/${item.id}/stop`,
      );
    }
  }
});

test('a reply goes on when its page is closed', async ({page, context}) => {
  await ask(page, 'Tell me a story, a long one');
  await working(page);
  const url = page.url();
  await page.close();

  const again = await context.newPage();
  await again.goto(url);
  const chat = again.frameLocator('iframe[title="Module"]');
  await expect(chat.getByText('Tell me a story, a long one')).toBeVisible();
  // Finished without anyone watching, and shown whole from its log.
  await expect(chat.getByRole('button', {name: 'Try again'})).toBeVisible({
    timeout: 60_000,
  });
  await expect(chat.getByText('Stopped')).toHaveCount(0);
});

test('a message sent while it works is read after the step', async ({page}) => {
  const chat = await ask(page, 'Tell me a story, a long one');
  await working(page);
  const composer = chat.getByRole('textbox', {name: 'Message'});
  await expect(composer).toHaveAttribute(
    'placeholder',
    'Tell Bloom what to change',
  );
  await composer.fill('Make it about a cat');
  await composer.press('Enter');

  await expect(chat.getByText('Make it about a cat')).toBeVisible();
  // Answered in the same reply: no second run, and the note goes once read.
  await expect(chat.getByRole('button', {name: 'Try again'})).toBeVisible({
    timeout: 60_000,
  });
  await expect(
    chat.getByText('Bloom will read this after the current step'),
  ).toHaveCount(0);
});

test('a reply can be stopped and continued', async ({page}) => {
  const chat = await ask(page, 'Tell me a story, a long one');
  await working(page);
  await chat.getByRole('button', {name: 'Stop'}).click();

  await expect(chat.getByText('Stopped', {exact: true})).toBeVisible();
  await expect(
    page.getByRole('status').filter({hasText: 'Stopped'}),
  ).toBeVisible();
  await chat.getByRole('button', {name: 'Continue'}).click();
  await expect(chat.getByRole('button', {name: 'Try again'})).toBeVisible({
    timeout: 60_000,
  });
  await expect(chat.getByRole('button', {name: 'Continue'})).toHaveCount(0);
});

test('a step that needs approval says Needs you', async ({page, mode}) => {
  const chat = await ask(page, 'Turn off the Voice module');
  // Asked at once; closed undecided, the chat waits for you.
  const approval = page.getByRole('dialog').filter({hasText: 'Allow once'});
  await expect(approval).toBeVisible({timeout: 30_000});
  // Core names the module and says what the tool does, for people.
  await expect(
    approval.getByRole('heading', {
      name: 'Bloom wants to disable module “Voice”',
    }),
  ).toBeVisible();
  await expect(approval).toContainText('Turns a module off, until someone');
  await expect(approval.getByText('core.disable_module')).toHaveCount(
    mode === 'advanced' ? 1 : 0,
  );
  await approval.getByRole('button', {name: 'Close'}).click();
  await expect(
    page.getByRole('status').filter({hasText: 'Needs you'}),
  ).toBeVisible();
  // The tab counts the chats that need the person.
  await expect(page).toHaveTitle(/^\(\d+\) /);
  await chat.getByRole('button', {name: /^Review/}).click();
  await approval.getByRole('button', {name: 'Deny'}).click();
  await expect(approval).toHaveCount(0);
});

test('a second chat waits its turn while the first works', async ({page}) => {
  await ask(page, 'Tell me a story, a long one');
  await working(page);

  const chat = await ask(page, 'Tell me a story about a cat');
  await expect(
    page.getByRole('status').filter({hasText: 'Waiting its turn'}),
  ).toBeVisible();
  await expect(
    chat.getByText('Waiting for your other chat to finish'),
  ).toBeVisible();
  // Once the first is done, it has its turn.
  await expect(
    page.getByRole('status').filter({hasText: /^Working/}),
  ).toBeVisible({timeout: 30_000});
  await chat.getByRole('button', {name: 'Stop'}).click();
});

test('what came while away is marked New', async ({page}) => {
  const chat = await ask(page, 'Tell me a story, a long one');
  await working(page);
  // Something on screen, then away until the story is told.
  await expect(chat.getByText(/^Once upon/)).toBeVisible();
  const url = page.url();
  const id = url.split('/').at(-1);
  await page.goto('/settings');
  await expect
    .poll(
      async () => {
        const items = await page.request.get('/api/v1/modules/chat/items');
        const {items: listed} = await items.json();
        return listed.find((item: {id: string}) => item.id === id)?.state;
      },
      {timeout: 40_000},
    )
    .not.toMatch(/working|queued/);

  await page.goto(url);
  await expect(
    chat.getByRole('separator', {name: 'New since you left'}),
  ).toBeVisible();
});
