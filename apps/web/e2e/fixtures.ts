import {expect, request, test as base} from '@playwright/test';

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
      await person.dispose();
      await use({email, password: PASSWORD});
    },
    {scope: 'worker'},
  ],
  mode: async ({projectMode}, use) => use(projectMode),
  page: async ({page, account}, use) => {
    const login = await page.request.post('/api/v1/auth/login', {
      data: account,
    });
    expect(login.ok()).toBe(true);
    await use(page);
  },
});

export {expect};
