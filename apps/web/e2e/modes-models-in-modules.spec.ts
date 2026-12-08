import type {Page} from '@playwright/test';

import type {ModulePlan} from '../app/api/generated/types.gen.ts';
import {formatMemory} from '../app/lib/format.ts';
import {expect, test} from './fixtures.ts';

// What a slot is called on the page, from the plan the stack serves: these
// tests run against a stand-in model manager as well as a real one.
const slotModel = (slot: ModulePlan['slots'][number]) =>
  slot.remote?.name ?? slot.model_name ?? slot.model ?? '';

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const startsWith = (text: string) => new RegExp(`^${escape(text)}`);
const word = (text: string) => new RegExp(`\\b${escape(text)}\\b`);

async function planOf(page: Page, id: string): Promise<ModulePlan> {
  const response = await page.request.get(`/api/v1/modules/${id}/plan`);
  expect(response.ok()).toBe(true);
  return response.json();
}

test('a module page names its models’ details in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  const [slot] = (await planOf(page, 'chat')).slots;
  expect(slot.status).not.toBe('unsatisfied');
  await page.goto('/modules/chat');
  const models = page.locator('section').filter({
    has: page.getByText('Models', {exact: true}),
  });
  // The model and where it runs, in both.
  await expect(models.getByText(startsWith(slotModel(slot)))).toBeVisible();
  await expect(models.getByText('Assistant', {exact: true})).toHaveCount(count);
  if (slot.license) {
    await expect(models.getByText(word(slot.license.spdx))).toHaveCount(count);
  }
  if (typeof slot.memory_mb === 'number') {
    // Memory it needs where it runs, not what it downloads.
    await expect(
      models.getByText(word(formatMemory(slot.memory_mb))),
    ).toHaveCount(count);
  }
  if (slot.shared_with.length > 0) {
    await expect(models.getByText(/Shared with/)).toHaveCount(count);
  }
});

test('turning a module on names its models in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  // Off, whatever an earlier run left: only then does the switch ask.
  await page.request.post('/api/v1/modules/voice/disable');
  const plan = await planOf(page, 'voice');
  await page.goto('/modules');
  const voice = page.getByRole('listitem').filter({hasText: 'Voice'});
  await voice.getByRole('switch').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Models it will use')).toBeVisible();
  if (plan.can_enable) {
    // The decision has the focus, not the first model's picture.
    await expect(dialog.getByRole('button', {name: /turn on$/i})).toBeFocused();
  }
  if (plan.download_bytes === 0) {
    // Simple hears of the disk only when something is to be downloaded.
    await expect(dialog.getByText('Nothing to download')).toHaveCount(count);
  }
  // Slots may share a model: each row names its own.
  const names = plan.slots.map(slotModel);
  for (const name of new Set(names)) {
    const rows = names.filter(other => other === name).length;
    await expect(dialog.getByText(startsWith(name))).toHaveCount(count * rows);
  }
  await expect(
    dialog.getByText('Bloom picked models that fit this machine.'),
  ).toHaveCount(1 - count);
  // Dismissed: nothing is turned on.
  await dialog.getByRole('button', {name: 'Not now'}).click();
  await expect(dialog).toHaveCount(0);
});
