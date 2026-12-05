import {expect, test} from './fixtures.ts';

test('a module page names its models’ details in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  await page.goto('/modules/hello');
  const models = page.locator('section').filter({
    has: page.getByText('Models', {exact: true}),
  });
  // The model and where it runs, in both.
  await expect(models.getByText('Qwen3.5 0.8B')).toBeVisible();
  await expect(models.getByText('Writer', {exact: true})).toHaveCount(count);
  await expect(models.getByText(/Apache-2\.0/)).toHaveCount(count);
  await expect(models.getByText(/844 MB/)).toHaveCount(count);
  await expect(models.getByText(/Shared with/)).toHaveCount(count);
});

test('turning a module on names its models in Advanced only', async ({
  page,
  mode,
}) => {
  const count = mode === 'advanced' ? 1 : 0;
  await page.goto('/modules');
  const voice = page.getByRole('listitem').filter({hasText: 'Voice'});
  await voice.getByRole('switch').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Models it will use')).toBeVisible();
  await expect(dialog.getByText('Nothing to download')).toBeVisible();
  for (const name of ['Whisper tiny', 'Kokoro 82M']) {
    await expect(dialog.getByText(name)).toHaveCount(count);
  }
  await expect(
    dialog.getByText('Bloom picked models that fit this machine.'),
  ).toHaveCount(1 - count);
  // Dismissed: nothing is turned on.
  await dialog.getByRole('button', {name: 'Not now'}).click();
  await expect(dialog).toHaveCount(0);
});
