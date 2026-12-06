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

test.describe('on a touch screen', () => {
  test.use({
    viewport: {width: 390, height: 844},
    hasTouch: true,
    isMobile: true,
  });

  test('small controls are 44 px targets', async ({page}) => {
    await page.goto('/modules');
    for (const control of [
      page.getByRole('button', {name: 'Open navigation'}),
      page.getByRole('button', {name: 'All', exact: true}),
      page.getByRole('switch').first(),
    ]) {
      await expect(control).toBeVisible();
      // 21 px above its centre is outside a 32 px control, inside 44 px.
      // (Below, a chip's area may meet the next row's: the later wins.)
      const reached = await control.evaluate(element => {
        const box = element.getBoundingClientRect();
        const above = document.elementFromPoint(
          box.left + box.width / 2,
          box.top + box.height / 2 - 21,
        );
        return element.contains(above);
      });
      expect(reached).toBe(true);
    }
  });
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
