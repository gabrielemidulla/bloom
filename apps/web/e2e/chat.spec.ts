import type {Page} from '@playwright/test';

import {askBloom, expect, test} from './fixtures.ts';

// Needs a chat model that answers: a real one, or a stand-in behind
// BLOOM_MODELS_URL. Without one the test says so and is skipped.
test('a chat starts on Home, then is renamed, found and deleted', async ({
  page,
}) => {
  const ask = await askBloom(page);

  // A word only this chat has, to find it by.
  const word = `picnic${Date.now()}`;
  await ask.fill(`Plan a ${word} for Saturday`);
  await ask.press('Enter');

  // It lands in the chat, whose composer has the focus at once.
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  const chat = page.frameLocator('iframe[title="Module"]');
  const composer = chat.getByRole('textbox', {name: 'Message'});
  await expect(composer).toBeFocused();
  await page.keyboard.type('and bring water');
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
  await dialog.getByRole('combobox', {name: 'Search chats'}).fill(word);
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

/** Starts a chat through the chat module's API, and returns its id. */
async function startChat(page: Page, text: string) {
  const api = '/api/modules/chat/conversations';
  const {id} = await (await page.request.post(api)).json();
  await page.request.post(`${api}/${id}/messages`, {data: {content: text}});
  return id as string;
}

test('Rename in the chat’s menu edits its title in place', async ({page}) => {
  const word = `kite${Date.now()}`;
  await page.goto(`/m/chat/c/${await startChat(page, `Say ${word}`)}`);
  await page.getByRole('button', {name: 'Chat options'}).click();
  await page.getByRole('menuitem', {name: 'Rename'}).click();
  // Typed straight away, without a click: the field has the focus.
  await expect(page.getByRole('textbox', {name: 'Title'})).toBeFocused();
  await page.keyboard.type(`Kites ${word}`);
  await page.keyboard.press('Enter');
  await expect(
    page.getByRole('heading', {name: `Kites ${word}`}),
  ).toBeVisible();
});

test.describe('on a touch phone', () => {
  test.use({
    viewport: {width: 390, height: 844},
    hasTouch: true,
    isMobile: true,
  });

  test('a chat can be renamed and deleted', async ({page}) => {
    const word = `reef${Date.now()}`;
    await page.goto(`/m/chat/c/${await startChat(page, `Say ${word}`)}`);
    await page.getByRole('button', {name: 'Chat options'}).tap();
    await expect(page.getByRole('menuitem', {name: 'Rename'})).toBeVisible();
    await expect(page.getByRole('menuitem', {name: 'Delete'})).toBeVisible();
    await page.keyboard.press('Escape');
    // And from the navigation, without a hover.
    await page.getByRole('button', {name: 'Open navigation'}).tap();
    const navigation = page.getByRole('dialog', {name: 'Navigation'});
    await expect(
      navigation.getByRole('button', {name: /^More for /}).first(),
    ).toBeVisible();
  });
});

test('a rename that fails puts the title back', async ({page}) => {
  const word = `lamp${Date.now()}`;
  await page.goto(`/m/chat/c/${await startChat(page, `Say ${word}`)}`);
  const heading = page.getByRole('heading', {level: 1});
  await expect(heading).not.toHaveText('');
  const before = await heading.innerText();
  await page.route('**/api/v1/modules/chat/items/*', route =>
    route.request().method() === 'PATCH'
      ? route.fulfill({
          status: 500,
          contentType: 'application/problem+json',
          json: {title: 'Internal Server Error', status: 500, code: 'boom'},
        })
      : route.fallback(),
  );
  await heading.getByRole('button').click();
  const title = page.getByRole('textbox', {name: 'Title'});
  await title.fill(`Lamps ${word}`);
  await title.press('Enter');
  await expect(heading).toHaveText(before);
});

test('a message the chat refuses stays on Home, and is sent once', async ({
  page,
}) => {
  const ask = await askBloom(page);
  const word = `harbour${Date.now()}`;
  const tried: string[] = [];
  await page.route('**/api/modules/chat/conversations/*/messages', route => {
    if (route.request().method() !== 'POST') return route.fallback();
    tried.push(new URL(route.request().url()).pathname.split('/').at(-2)!);
    return route.fulfill({
      status: 429,
      contentType: 'application/problem+json',
      json: {
        title: 'Too Many Requests',
        status: 429,
        code: 'too_many_waiting',
        detail: '4 of your chats are already waiting for their turn.',
      },
    });
  });
  await ask.fill(`Draw a ${word}`);
  await ask.press('Enter');

  // Home stays, with the message back and the reason by it.
  await expect(page.getByText('Your message wasn’t sent')).toBeVisible();
  await expect(
    page.getByText('4 of your chats are already waiting for their turn.'),
  ).toBeVisible();
  // Said once: the title says it wasn’t sent, the line only why.
  await expect(page.getByText(/Could not send/)).toHaveCount(0);
  await expect(ask).toHaveValue(`Draw a ${word}`);
  await expect(page).toHaveURL(/\/$/);

  // Tried again, it goes to the chat made the first time.
  await page.unrouteAll();
  await page.getByRole('button', {name: 'Try again'}).click();
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  expect(tried).toHaveLength(1);
  expect(new URL(page.url()).pathname.split('/').at(-1)).toBe(tried[0]);
});

test('a question reaches Home from ⌘K, never from a link', async ({page}) => {
  await askBloom(page);
  const word = `meadow${Date.now()}`;
  // A link could otherwise make anyone who opens it send its words.
  await page.goto(`/?prompt=${word}`);
  await expect(page.getByRole('textbox', {name: 'Ask Bloom'})).toBeEnabled();
  await page.waitForTimeout(1_000);
  await expect(page).toHaveURL(/\/\?prompt=/);

  await page.keyboard.press('ControlOrMeta+k');
  await page.getByPlaceholder('Search, or ask Bloom').fill(`Plant a ${word}`);
  await page.getByRole('option', {name: /^Ask Bloom/}).click();
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  await expect(
    page.frameLocator('iframe[title="Module"]').getByText(`Plant a ${word}`),
  ).toBeVisible();
});

test('a message sent to a chat deleted elsewhere says so', async ({page}) => {
  const id = await startChat(page, `Say tulip${Date.now()}`);
  await page.goto(`/m/chat/c/${id}`);
  const chat = page.frameLocator('iframe[title="Module"]');
  const composer = chat.getByRole('textbox', {name: 'Message'});
  await expect(composer).toBeVisible();
  // Deleted in another tab just now: the send is the first to hear of it.
  await page.route(`**/api/modules/chat/conversations/${id}/messages`, route =>
    route.fulfill({
      status: 404,
      contentType: 'application/problem+json',
      json: {
        title: 'Not Found',
        status: 404,
        code: 'conversation_not_found',
        detail: 'No such conversation.',
      },
    }),
  );

  await composer.fill('And one more thing');
  await composer.press('Enter');
  await expect(
    page.getByText('This chat was deleted, so your message wasn’t sent.'),
  ).toBeVisible();
  await expect(chat.getByText('This chat is gone')).toBeVisible();
});

// Bloom is often opened at a plain http address on the local network,
// where a browser has neither `crypto.randomUUID` nor a clipboard.
test('a chat starts where the address is plain http', async ({page}) => {
  await page.context().addInitScript(() => {
    Object.defineProperty(crypto, 'randomUUID', {value: undefined});
    Object.defineProperty(navigator, 'clipboard', {value: undefined});
  });
  const ask = await askBloom(page);

  const word = `ferry${Date.now()}`;
  await ask.fill(`Is the ${word} running?`);
  await ask.press('Enter');

  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  const chat = page.frameLocator('iframe[title="Module"]');
  await expect(chat.getByText(`Is the ${word} running?`)).toBeVisible();
  // The chat kept it: it is there after a reload, not only on this page.
  await page.reload();
  await expect(chat.getByText(`Is the ${word} running?`)).toBeVisible();
});

// Chrome does not paint a frame it holds hidden, nor a tab behind another:
// the chat must not wait for a paint to say a message is sent.
test('a chat starts though its page is never painted', async ({page}) => {
  await page.context().addInitScript(() => {
    if (window.parent !== window) window.requestAnimationFrame = () => 0;
  });
  const ask = await askBloom(page);

  await ask.fill('Is the mill running?');
  await ask.press('Enter');

  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
});
