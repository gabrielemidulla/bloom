import {expect, test} from './fixtures.ts';

// A locator by name passes over a label painted in its own background: these
// look at what is drawn.

test('a small filled button shows its label', async ({page}) => {
  await page.goto('/people');
  const invite = page.getByRole('button', {name: 'Invite'}).first();
  await expect(invite).toBeVisible();
  const paint = await invite.evaluate(button => {
    const style = getComputedStyle(button);
    return {color: style.color, background: style.backgroundColor};
  });
  expect(paint.color).not.toBe(paint.background);
});

test('an unknown address stays in the shell and the theme', async ({page}) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.emulateMedia({colorScheme: 'dark'});
  await page.goto('/nope');
  await expect(page.getByText('Page not found')).toBeVisible();
  await expect(page.locator('html')).toHaveClass(/\bdark\b/);
  await page.getByRole('link', {name: 'Go home'}).click();
  await expect(page.getByRole('textbox', {name: 'Ask Bloom'})).toBeVisible();
  expect(errors).toEqual([]);
});
