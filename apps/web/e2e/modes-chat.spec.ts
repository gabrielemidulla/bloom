import {expect, test} from './fixtures.ts';

// Needs a chat model that answers with tool calls: a real one, or the
// stand-in behind BLOOM_MODELS_URL, which runs steps when asked to.
// Without one the test says so and is skipped.
test('a step names its tool and offers Raw in Advanced only', async ({
  page,
  mode: viewing,
}) => {
  await page.goto('/');
  const ask = page.getByRole('textbox', {name: 'Ask Bloom'});
  await expect(ask).toBeVisible();
  test.skip(
    await page.getByText('Bloom needs a chat model.').isVisible(),
    'No chat model is ready on this Bloom.',
  );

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
