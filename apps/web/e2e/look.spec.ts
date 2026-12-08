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

test('an invitation made offers to copy its link', async ({page}) => {
  await page.goto('/people');
  await page.getByRole('button', {name: 'Invite'}).first().click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', {name: 'Create link'}).click();
  await expect(dialog.getByRole('button', {name: 'Copy link'})).toBeVisible();
});

test('a view has one filled button at most', async ({page}) => {
  for (const [path, shown] of [
    ['/settings', 'Save'],
    ['/settings?tab=assistant', 'Ask first'],
    ['/settings?tab=tools', 'Cursor'],
    ['/models?tab=library', 'Tiny'],
    ['/modules', 'Assistant'],
  ]) {
    await page.goto(path);
    await expect(page.getByText(shown).first()).toBeVisible();
    const filled = await page.evaluate(() => {
      const probe = document.createElement('div');
      probe.className = 'bg-primary';
      document.body.append(probe);
      const primary = getComputedStyle(probe).backgroundColor;
      probe.remove();
      // A switch that is on is a state, not an action.
      return [
        ...document.querySelectorAll(
          'button:not([role=switch]), a, [role=radio]',
        ),
      ]
        .filter(
          control =>
            control.checkVisibility() &&
            getComputedStyle(control).backgroundColor === primary,
        )
        .map(control => control.textContent);
    });
    expect(filled.length, `${path}: ${filled.join(', ')}`).toBeLessThan(2);
  }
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

test('a module that isn’t installed says so, not to try again', async ({
  page,
}) => {
  for (const path of ['/m/nope', '/modules/nope']) {
    await page.goto(path);
    await expect(page.getByText('This module isn’t installed')).toBeVisible();
    await expect(page.getByRole('button', {name: 'Try again'})).toHaveCount(0);
  }
  await page.getByRole('link', {name: 'Go to Modules'}).click();
  await expect(page).toHaveURL(/\/modules$/);
});

test('Settings moves between its parts by tabs, as Models does', async ({
  page,
}) => {
  await page.setViewportSize({width: 390, height: 844});
  await page.goto('/settings');
  await page.getByRole('tab', {name: 'Assistant'}).click();
  await expect(page).toHaveURL(/\?tab=assistant$/);
  await expect(page.getByText('Ask first')).toBeVisible();
});

test('a dialog over Home keeps the focus when the window resizes', async ({
  page,
}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.goto('/');
  await expect(page.getByRole('textbox', {name: 'Ask Bloom'})).toBeFocused();
  await page.getByRole('button', {name: 'Search'}).click();
  const search = page.getByRole('dialog').getByRole('combobox');
  await expect(search).toBeFocused();
  // Across a phone's width and back, Home's composer mounts again.
  await page.setViewportSize({width: 390, height: 800});
  await page.setViewportSize({width: 1280, height: 800});
  await page.keyboard.type('mode');
  await expect(search).toHaveValue('mode');
});

test('a field says what is wrong in words, under itself', async ({page}) => {
  await page.goto('/settings');
  const password = page.getByLabel('New password', {exact: true});
  await password.fill('short');
  await page.getByRole('button', {name: 'Save'}).click();
  const problem = page.getByText('Use at least 8 characters. This has 5.');
  await expect(problem).toBeVisible();
  await expect(password).toBeFocused();
  await expect(password).toHaveAttribute('aria-invalid', 'true');
  const described = await password.getAttribute('aria-describedby');
  await expect(page.locator(`[id="${described}"]`)).toHaveText(
    'Use at least 8 characters. This has 5.',
  );
  await password.fill('long enough now');
  await expect(problem).toHaveCount(0);
});
