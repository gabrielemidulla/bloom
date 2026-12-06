import {request} from '@playwright/test';
import type {APIRequestContext, FrameLocator, Page} from '@playwright/test';

import {ADMIN, expect, test} from './fixtures.ts';

// Needs the stand-in model manager (e2e/models.py): its chat model answers
// "Sure, here you are." and its image model draws a gradient.

async function openLab(page: Page): Promise<FrameLocator> {
  const enabled = await page.request.post('/api/v1/modules/lab/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);
  // Each test starts from no workflows: the empty page offers starters.
  const listed = await page.request.get('/api/modules/lab/workflows');
  for (const {id} of (await listed.json()) as {id: string}[]) {
    await page.request.delete(`/api/modules/lab/workflows/${id}`);
  }
  await page.goto('/m/lab');
  return page.frameLocator('iframe[title="Module"]');
}

test('the Lab is in Advanced only', async ({page, mode}) => {
  const lab = await openLab(page);
  const shown = mode === 'advanced' ? 1 : 0;

  await expect(page.getByRole('heading', {level: 1}).first()).toBeVisible();
  await expect(
    page.getByRole('navigation').getByRole('link', {name: 'Lab'}),
  ).toHaveCount(shown);
  if (mode === 'simple') {
    // The link someone shared says where the page went, and nothing loads.
    await expect(page.getByText('This is part of Advanced')).toBeVisible();
    await expect(page.locator('iframe[title="Module"]')).toHaveCount(0);
    return;
  }
  await expect(lab.getByRole('heading', {name: 'Lab'})).toBeVisible();
  await expect(
    lab.getByRole('button', {name: /Chat writes the prompt/}),
  ).toBeVisible();
});

test('a starter runs, and shows what it made after a reload', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  let lab = await openLab(page);

  await lab.getByRole('button', {name: /Chat writes the prompt/}).click();
  await expect(lab.getByRole('textbox', {name: 'Workflow name'})).toHaveValue(
    'Chat writes the prompt',
  );
  await lab.getByRole('button', {name: 'Run', exact: true}).click();

  const writer = lab.getByRole('group', {name: 'Chat “writer”'});
  await expect(writer.getByText('Sure, here you are.')).toBeVisible();
  const picture = lab.getByRole('button', {
    name: /^Open the picture of “draw”/,
  });
  await expect(picture).toBeVisible({timeout: 30_000});
  await expect(
    lab.getByRole('button', {name: 'Run', exact: true}),
  ).toBeVisible();

  // Opened again, the canvas reads the run's log and shows the same.
  await page.reload();
  lab = page.frameLocator('iframe[title="Module"]');
  await expect(
    lab.getByRole('button', {name: /^Open the picture of “draw”/}),
  ).toBeVisible();
  await picture.click();
  await expect(lab.getByRole('dialog').getByRole('img')).toBeVisible();
  await page.keyboard.press('Escape');

  // The breadcrumb leads back; the saved picture is in the gallery.
  await page
    .getByRole('navigation', {name: 'Breadcrumb'})
    .getByRole('link', {name: 'Lab'})
    .click();
  await expect(lab.getByRole('button', {name: 'Open picture 1'})).toBeVisible();
});

test('a phone lists the steps, with the graph a tap away', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  await page.setViewportSize({width: 390, height: 844});
  const lab = await openLab(page);
  await lab.getByRole('button', {name: /Chat writes the prompt/}).click();

  const steps = lab.getByRole('list', {
    name: 'Steps, in the order a run takes them',
  });
  await expect(steps.getByRole('listitem')).toHaveCount(4);
  await expect(steps.getByRole('listitem').first()).toContainText('idea');
  await expect(lab.getByRole('group', {name: 'Zoom'})).toHaveCount(0);

  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  await expect(
    steps.getByRole('button', {name: /^Open the picture of “draw”/}),
  ).toBeVisible({timeout: 30_000});

  await lab.getByRole('radio', {name: 'Graph'}).click();
  await expect(steps).toHaveCount(0);
  await expect(lab.getByRole('group', {name: 'Zoom'})).toBeVisible();
  await expect(lab.getByRole('group', {name: 'Chat “writer”'})).toBeVisible();
});

test('nodes are added, wired and undone from the keyboard', async ({
  page,
  mode,
}) => {
  test.skip(mode === 'simple', 'The Lab is absent from Simple (above).');
  const lab = await openLab(page);
  await lab.getByRole('button', {name: 'New workflow'}).click();
  await expect(lab.getByText('Nothing here yet')).toBeVisible();

  const add = lab.getByRole('button', {name: 'Add a node'});
  for (const name of ['Text', 'Chat']) {
    await add.click();
    await lab.getByRole('textbox', {name: 'Find a node'}).fill(name);
    await page.keyboard.press('Enter');
  }
  const text = lab.getByRole('group', {name: 'Text “text”'});
  const chat = lab.getByRole('group', {name: 'Chat “chat”'});
  await expect(chat).toBeVisible();
  await text.getByRole('textbox', {name: 'Text'}).fill('a heron');

  // Only outputs that fit, and never one that would make a loop.
  await chat.getByRole('button', {name: 'Connect Prompt'}).click();
  const menu = lab.getByRole('menu');
  await expect(menu.getByRole('menuitem')).toHaveCount(1);
  await menu.getByRole('menuitem', {name: /Text of “text”/}).click();
  await expect(chat.getByText('from “text”')).toBeVisible();

  await chat.getByRole('button', {name: 'Disconnect Prompt'}).click();
  await expect(chat.getByText('from “text”')).toHaveCount(0);
  await lab.getByRole('button', {name: 'Undo'}).click();
  await expect(chat.getByText('from “text”')).toBeVisible();
  await lab.getByRole('button', {name: 'Redo'}).click();
  await expect(chat.getByText('from “text”')).toHaveCount(0);

  // A run says what is missing, on the node.
  await lab.getByRole('button', {name: 'Run', exact: true}).click();
  await expect(
    chat.getByText('“Chat” needs its prompt', {exact: false}),
  ).toBeVisible();
});

/**
 * Signs in a person whose role may open only `modules`, in `mode`, making
 * the role and the person the first time.
 */
async function personWith(
  baseURL: string | undefined,
  modules: string[],
  mode: string,
): Promise<{admin: APIRequestContext; person: APIRequestContext}> {
  const admin = await request.newContext({baseURL});
  expect((await admin.post('/api/v1/auth/login', {data: ADMIN})).ok()).toBe(
    true,
  );
  const roles = await admin.get('/api/v1/roles');
  const name = `Only ${modules.join(', ')}`;
  let role = ((await roles.json()) as {id: string; name: string}[]).find(
    each => each.name === name,
  );
  if (!role) {
    const made = await admin.post('/api/v1/roles', {
      data: {name, permissions: ['modules:read', 'modules:use'], modules},
    });
    expect(made.ok()).toBe(true);
    role = await made.json();
  }
  const enabled = await admin.post('/api/v1/modules/lab/enable', {
    timeout: 120_000,
  });
  expect(enabled.ok()).toBe(true);

  const person = await request.newContext({baseURL});
  const email = `only-${modules.join('-')}-${mode}@bloom.test`;
  const password = 'mode-test-password';
  if (
    !(await person.post('/api/v1/auth/login', {data: {email, password}})).ok()
  ) {
    const invitation = await admin.post('/api/v1/invitations', {
      data: {role_id: role!.id},
    });
    const {token} = await invitation.json();
    const joined = await person.post('/api/v1/invitations/accept', {
      data: {token, name: 'Ines Only', email, password},
    });
    expect(joined.ok()).toBe(true);
  }
  expect((await person.patch('/api/v1/auth/me', {data: {mode}})).ok()).toBe(
    true,
  );
  return {admin, person};
}

test('a role that may open the Lab uses it in either mode', async ({
  mode,
  baseURL,
}) => {
  const {admin, person} = await personWith(baseURL, ['lab'], mode);

  // Simple hides the Lab's page; its API answers the same as in Advanced.
  const listed = await person.get('/api/modules/lab/workflows');
  expect(listed.status()).toBe(200);
  expect(await listed.json()).toEqual([]);
  await person.dispose();
  await admin.dispose();
});

test('a role that may not open the Lab is refused in either mode', async ({
  mode,
  baseURL,
}) => {
  const {admin, person} = await personWith(baseURL, ['images'], mode);

  // The same answer in Simple and Advanced: the mode only changes what
  // is shown, never what may be done.
  for (const [method, path] of [
    ['GET', '/api/modules/lab/workflows'],
    ['POST', '/api/modules/lab/workflows'],
    ['GET', '/api/modules/lab/gallery'],
  ]) {
    const response = await person.fetch(path, {
      method,
      data: method === 'POST' ? {name: 'Mine', nodes: {}} : undefined,
    });
    expect(response.status(), `${method} ${path}`).toBe(404);
    expect((await response.json()).code).toBe('module_not_found');
  }
  await person.dispose();
  await admin.dispose();
});
