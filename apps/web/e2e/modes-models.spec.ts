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
