import {expect, test} from '@playwright/test';

// The admin this test sets up on a fresh instance, or signs in as. Set
// BLOOM_SETUP_TOKEN if the server requires one.
const ADMIN = {
  name: 'Smoke Test',
  email: process.env.E2E_EMAIL ?? 'smoke@bloom.test',
  password: process.env.E2E_PASSWORD ?? 'smoke-test-password',
};

test('sets up or signs in, then lists the modules', async ({page}) => {
  await page.goto('/');
  // A fresh instance passes by /login on its way to /setup: the page says
  // which it is once it has settled.
  const setup = page.getByRole('button', {name: 'Create account'});
  await expect(
    setup.or(page.getByRole('button', {name: 'Sign in'})),
  ).toBeVisible();

  if (await setup.isVisible()) {
    await page.getByLabel('Name').fill(ADMIN.name);
    await page.getByLabel('Email').fill(ADMIN.email);
    await page.getByLabel('Password', {exact: true}).fill(ADMIN.password);
    const token = page.getByLabel('Setup token');
    if (await token.isVisible()) {
      await token.fill(process.env.BLOOM_SETUP_TOKEN ?? '');
    }
    await page.getByRole('button', {name: 'Create account'}).click();
    await page.getByRole('button', {name: 'Continue'}).click();
    // Opens Bloom with no download: a smoke test fetches no model.
    await page
      .getByRole('button', {name: /^(Open Bloom|Skip for now)$/})
      .click();
    // Setup signs the admin in; sign out to cover signing in too.
    await page.getByLabel('Account').click();
    await page.getByRole('menuitem', {name: 'Sign out'}).click();
    await page.waitForURL(/\/login$/);
  }

  await page.getByLabel('Email').fill(ADMIN.email);
  await page.getByLabel('Password', {exact: true}).fill(ADMIN.password);
  await page.getByRole('button', {name: 'Sign in'}).click();
  await expect(page.getByRole('textbox', {name: 'Ask Bloom'})).toBeVisible();

  await page.getByRole('link', {name: 'Modules'}).first().click();
  await expect(
    page.getByRole('heading', {level: 1, name: 'Modules'}),
  ).toBeVisible();
  // First-party modules are always installed.
  await expect(page.getByRole('main').getByRole('listitem')).not.toHaveCount(0);
});
