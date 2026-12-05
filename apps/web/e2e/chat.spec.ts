import {expect, test} from '@playwright/test';

// The admin from smoke.spec.ts, which runs first (see playwright.config.ts).
const ADMIN = {
  email: process.env.E2E_EMAIL ?? 'smoke@bloom.test',
  password: process.env.E2E_PASSWORD ?? 'smoke-test-password',
};

// Needs a chat model that answers: a real one, or a stand-in behind
// BLOOM_MODELS_URL. Without one the test says so and is skipped.
test('a chat starts on Home, then is renamed, found and deleted', async ({
  page,
}) => {
  const login = await page.request.post('/api/v1/auth/login', {
    data: ADMIN,
  });
  expect(login.ok()).toBe(true);
  await page.goto('/');
  const ask = page.getByRole('textbox', {name: 'Ask Bloom'});
  await expect(ask).toBeVisible();
  test.skip(
    await page.getByText('Bloom needs a chat model.').isVisible(),
    'No chat model is ready on this Bloom.',
  );

  // A word only this chat has, to find it by.
  const word = `picnic${Date.now()}`;
  await ask.fill(`Plan a ${word} for Saturday`);
  await ask.press('Enter');

  // It lands in the chat, whose composer has the focus at once.
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  await page.keyboard.type('and bring water');
  const chat = page.frameLocator('iframe[title="Module"]');
  const composer = chat.getByRole('textbox', {name: 'Message'});
  await expect(composer).toHaveValue('and bring water');
  await composer.fill('');
  await expect(chat.getByText(`Plan a ${word} for Saturday`)).toBeVisible();
  // "Try again" is offered once the reply is in.
  await expect(chat.getByRole('button', {name: 'Try again'})).toBeVisible({
    timeout: 30_000,
  });

  // It is the newest of the recent chats: rename it from its menu.
  const id = new URL(page.url()).pathname.split('/').at(-1);
  const recent = page.locator(`nav a[href$="/c/${id}"]`);
  await expect(recent).toBeVisible();
  await recent.hover();
  await recent
    .locator('..')
    .getByRole('button', {name: /^More for/})
    .click();
  await page.getByRole('menuitem', {name: 'Rename'}).click();
  const title = page.getByRole('textbox', {name: 'Title'});
  await title.fill(`Saturday ${word}`);
  await title.press('Enter');
  await expect(recent).toHaveText(`Saturday ${word}`);

  // All chats finds it by a word of its messages, and deletes it.
  await page.getByRole('button', {name: 'All chats'}).click();
  const dialog = page.getByRole('dialog', {name: 'All chats'});
  await dialog.getByRole('textbox', {name: 'Search chats'}).fill(word);
  const found = dialog.getByRole('option', {name: `Saturday ${word}`});
  await expect(found).toBeVisible();
  await found.hover();
  await found.getByRole('button', {name: 'Delete'}).click();
  await page
    .getByRole('alertdialog', {name: 'Delete this chat?'})
    .or(page.getByRole('dialog', {name: 'Delete this chat?'}))
    .getByRole('button', {name: 'Delete'})
    .click();
  await expect(dialog.getByText(`No chats match “${word}”`)).toBeVisible();
  // It was open, so Bloom goes Home.
  await expect(page).toHaveURL(/\/$/);
});
