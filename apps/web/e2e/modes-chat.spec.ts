import type {ModulePlan} from '../app/api/generated/types.gen.ts';
import {askBloom, bindChatToCloud, expect, test} from './fixtures.ts';

// Needs a chat model that answers with tool calls: a real one, or the
// stand-in behind BLOOM_MODELS_URL, which runs steps when asked to.
// Without one the test says so and is skipped.
test('a step names its tool and offers Raw in Advanced only', async ({
  page,
  mode: viewing,
}) => {
  const ask = await askBloom(page);

  await ask.fill('Run some steps: what runs on Bloom?');
  await ask.press('Enter');
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  const chat = page.frameLocator('iframe[title="Module"]');
  await expect(chat.getByRole('button', {name: 'Try again'})).toBeVisible({
    timeout: 30_000,
  });
  const steps = chat.getByRole('button', {name: /^\d+ steps/});
  test.skip(
    (await steps.count()) === 0,
    'The chat model answered without using a tool.',
  );

  await steps.click();
  await chat.locator('button[aria-expanded="false"]').first().click();

  // Advanced names the tool and offers its raw JSON; Simple has neither.
  const shown = {simple: 0, advanced: 1}[viewing];
  const raw = chat.getByRole('button', {name: 'Raw'});
  await expect(raw).toHaveCount(shown);
  await expect(chat.getByText('core.get_system_info')).toHaveCount(shown);
  // Either way, what the step found reads as words.
  await expect(chat.getByText('Models reachable')).toBeVisible();
});

test('a chat whose model loads again says why in both modes', async ({
  page,
}) => {
  const ask = await askBloom(page);

  await ask.fill('After a reload, say hi');
  await ask.press('Enter');
  await page.waitForURL(/\/m\/chat\/c\/[0-9a-f]+$/);
  const chat = page.frameLocator('iframe[title="Module"]');

  // Said where the person waits, then gone once the answer comes.
  const why = chat.getByText(
    'Loading again, because FLUX.2 klein needed the memory it was using.',
  );
  await expect(why).toBeVisible();
  await expect(chat.getByText('Sure, here you are.')).toBeVisible({
    timeout: 30_000,
  });
  await expect(why).toHaveCount(0);
});

test('a chat on a cloud model says so in both modes', async ({page, mode}) => {
  await bindChatToCloud(page);
  // The choices, as the model manager would list a connected provider's.
  await page.route('**/api/v1/models/providers', route =>
    route.fulfill({
      json: [
        {
          id: 'openai',
          name: 'OpenAI',
          kind: 'openai',
          host: 'api.openai.com',
          logo: 'openai',
          key_hint: 'sk-…abcd',
          models: [
            {
              model: 'gpt-5',
              name: 'GPT-5',
              variant: 'openai:gpt-5',
              capability: 'chat',
              features: ['tools'],
              context: 400_000,
              exposed: true,
              roles: [],
            },
          ],
          used_by: [],
        },
      ],
    }),
  );
  const api = '/api/modules/chat/conversations';
  const {id} = await (await page.request.post(api)).json();
  await page.request.post(`${api}/${id}/messages`, {data: {content: 'Hi'}});
  await page.goto(`/m/chat/c/${id}`);
  const chat = page.frameLocator('iframe[title="Module"]');

  // Consent is never Advanced-only.
  const notice = chat.getByText('Leaves this machine · OpenAI');
  await expect(notice).toBeVisible();
  // On a phone too it is whole, on its own line: never cut short.
  await page.setViewportSize({width: 390, height: 844});
  await expect(notice).toBeVisible();
  expect(
    await notice.evaluate(text => text.scrollWidth > text.clientWidth),
  ).toBe(false);
  await page.setViewportSize({width: 1280, height: 720});
  const chip = chat.getByRole('button', {name: 'Model: GPT-5'});
  if (mode === 'simple') return await expect(chip).toHaveCount(0);
  await chip.click();
  await expect(
    chat.getByRole('menuitemradio', {name: /GPT-5.*Leaves this machine/}),
  ).toBeVisible();
});

test('a module that picks its model by itself asks first', async ({page}) => {
  const plan: ModulePlan = await (
    await page.request.get('/api/v1/modules/chat/plan')
  ).json();
  const variant = plan.slots.find(slot => slot.slot === 'assistant')?.variant;
  test.skip(!variant, 'The chat has no model on this Bloom.');
  await page.goto('/');
  // Once the chat's page is up, behind Home, and has its bridge.
  await expect(
    page
      .frameLocator('iframe[title="Module"]')
      .getByRole('textbox', {name: 'Message'}),
  ).toBeAttached();
  const frame = await page
    .locator('iframe[title="Module"]')
    .elementHandle()
    .then(handle => handle!.contentFrame());
  // Long after any click or key, as a page would on load. Playwright's
  // own calls into a page count as gestures, so none run meanwhile.
  await frame!.evaluate(
    variant =>
      setTimeout(
        () =>
          window.parent.postMessage(
            {
              protocol: 'bloom/1',
              type: 'setSlotModel',
              id: 1e6,
              slot: 'assistant',
              variant,
            },
            location.origin,
          ),
        6_000,
      ),
    variant,
  );
  await page.waitForTimeout(8_000);
  const dialog = page.getByRole('alertdialog').or(page.getByRole('dialog'));
  await expect(dialog.getByText(/^Assistant wants to use/)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
});
