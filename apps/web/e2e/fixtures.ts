import {expect, request, test as base} from '@playwright/test';
import type {Page} from '@playwright/test';

/** What a project's person sees; see the `simple` and `advanced` projects. */
export type Mode = 'simple' | 'advanced';

// The first admin, from smoke.spec.ts, which runs first.
export const ADMIN = {
  email: process.env.E2E_EMAIL ?? 'smoke@bloom.test',
  password: process.env.E2E_PASSWORD ?? 'smoke-test-password',
};

const ADMIN_ROLE_ID = '00000000-0000-0000-0000-00000000000a';
const PASSWORD = 'mode-test-password';

/**
 * Tests run as the project's fixture person: an admin in Simple
 * (`simple@bloom.test`) or in Advanced (`advanced@bloom.test`), made once
 * per Bloom and signed in for each test.
 */
export const test = base.extend<
  {mode: Mode},
  {account: {email: string; password: string}; projectMode: Mode}
>({
  projectMode: ['simple', {option: true, scope: 'worker'}],
  account: [
    async ({projectMode}, use, workerInfo) => {
      const baseURL = workerInfo.project.use.baseURL;
      const email = `${projectMode}@bloom.test`;
      const person = await request.newContext({baseURL});
      const signedIn = await person.post('/api/v1/auth/login', {
        data: {email, password: PASSWORD},
      });
      if (!signedIn.ok()) {
        const admin = await request.newContext({baseURL});
        expect(
          (await admin.post('/api/v1/auth/login', {data: ADMIN})).ok(),
        ).toBe(true);
        const invitation = await admin.post('/api/v1/invitations', {
          data: {role_id: ADMIN_ROLE_ID, note: `E2E ${projectMode}`},
        });
        const {token} = await invitation.json();
        const joined = await person.post('/api/v1/invitations/accept', {
          data: {
            token,
            name: projectMode === 'simple' ? 'Sam Simple' : 'Ada Advanced',
            email,
            password: PASSWORD,
          },
        });
        expect(joined.ok()).toBe(true);
        await admin.dispose();
      }
      const set = await person.patch('/api/v1/auth/me', {
        data: {mode: projectMode},
      });
      expect(set.ok()).toBe(true);
      // A new Bloom starts with the Assistant off. A database from an earlier
      // run says it is on, but the stack's data directory is new each run,
      // so its dependencies are gone: enabling installs them again.
      const enabled = await person.post('/api/v1/modules/chat/enable', {
        timeout: 120_000,
      });
      expect(enabled.ok()).toBe(true);
      await person.dispose();
      await use({email, password: PASSWORD});
    },
    {scope: 'worker', timeout: 180_000},
  ],
  mode: async ({projectMode}, use) => use(projectMode),
  page: async ({page, account}, use) => {
    const login = await page.request.post('/api/v1/auth/login', {
      data: account,
    });
    expect(login.ok()).toBe(true);
    // E2E_CPU_SLOWDOWN=4 runs the page as on a slow CI runner, to catch
    // races that only show there.
    const slowdown = Number(process.env.E2E_CPU_SLOWDOWN ?? 1);
    if (slowdown > 1) {
      const cdp = await page.context().newCDPSession(page);
      await cdp.send('Emulation.setCPUThrottlingRate', {rate: slowdown});
    }
    await use(page);
    // A request a route was still passing on when the test ended is no
    // failure of the next test.
    if (!page.isClosed()) {
      await page.unrouteAll({behavior: 'ignoreErrors'});
    }
  },
});

/**
 * Opens Home once it knows whether a chat model is ready, and returns its
 * composer. Skips the test when no chat model is: a real one, or a stand-in
 * behind BLOOM_MODELS_URL.
 */
export async function askBloom(page: Page) {
  await page.goto('/');
  const ask = page.getByRole('textbox', {name: 'Ask Bloom'});
  await expect(ask).toBeVisible();
  await expect(page.locator('[aria-busy]', {has: ask})).toHaveAttribute(
    'aria-busy',
    'false',
  );
  test.skip(
    await page.getByText('Bloom needs a chat model.').isVisible(),
    'No chat model is ready on this Bloom.',
  );
  return ask;
}

// No provider is ever called: what the model manager would answer is
// served to the page instead.
const REMOTE = {
  provider: 'openai',
  provider_name: 'OpenAI',
  kind: 'openai',
  model: 'gpt-5',
  name: 'GPT-5',
  host: 'api.openai.com',
  logo: 'openai',
  capability: 'chat',
  features: ['tools'],
};

/**
 * Answers the role list as if `chat.default` and the Assistant's own role
 * were bound to GPT-5: a cloud default is never shared with a module.
 */
export async function bindChatToCloud(page: Page) {
  await page.route('**/api/v1/models/roles', async route => {
    const response = await route.fetch();
    const roles: Array<{role: string; plan: Record<string, unknown>}> =
      await response.json();
    const fallback = roles.find(role => role.role === 'chat.default')!;
    if (!roles.some(role => role.role === 'chat.assistant')) {
      roles.push({...fallback, role: 'chat.assistant'});
    }
    for (const role of roles) {
      if (role.role === 'chat.default' || role.role === 'chat.assistant') {
        role.plan = {...role.plan, model: null, variant: 'openai:gpt-5'};
        role.plan.remote = REMOTE;
      }
    }
    await route.fulfill({response, json: roles});
  });
}

export {expect};
