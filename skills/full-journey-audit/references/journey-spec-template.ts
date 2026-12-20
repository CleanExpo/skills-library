// Template for one customer journey. Copy to e2e/journeys/<id>.spec.ts, fill the TODO_ lines, commit BEFORE fixing anything (locked test).
// Run: npx playwright test e2e/journeys --project=desktop --project=tablet --project=mobile
// playwright.config.ts needs these three projects:
//   { name: 'desktop', use: { viewport: { width: 1440, height: 900 } } },
//   { name: 'tablet',  use: { viewport: { width: 834, height: 1194 }, isMobile: true, hasTouch: true } },
//   { name: 'mobile',  use: { ...devices['iPhone 14'] } },
// and use: { baseURL: process.env.AUDIT_BASE_URL, trace: 'on', screenshot: 'on' }
import { test, expect, Page } from '@playwright/test';

const JOURNEY = 'J-01';                                  // TODO_ matrix row id
const ROLES = ['owner', 'staff'] as const;               // TODO_ roles from Step 1
const creds = (role: string) => ({                       // test accounts only, from env, never real customers
  email: process.env[`AUDIT_${role.toUpperCase()}_EMAIL`]!,
  password: process.env[`AUDIT_${role.toUpperCase()}_PASSWORD`]!,
});

async function login(page: Page, role: string) {
  const c = creds(role);
  await page.goto('/login');                             // TODO_ login route
  await page.getByLabel(/email/i).fill(c.email);
  await page.getByLabel(/password/i).fill(c.password);
  await page.getByRole('button', { name: /sign in|log in/i }).click();
  await expect(page).not.toHaveURL(/login/);
}

for (const role of ROLES) {
  test.describe(`${JOURNEY} as ${role}`, () => {
    test('happy path saves and the outcome exists', async ({ page }) => {
      await login(page, role);
      // TODO_ walk the journey with real clicks; assert OUTCOMES, not page loads:
      // await expect(page.getByText('Report created')).toBeVisible();
      // const row = await fetch(`${process.env.AUDIT_BASE_URL}/api/...`)  -> assert the record exists
      // assert the email in the test inbox / the PDF has the job's fields / the webhook log line
    });

    test('bad and unexpected input is refused clearly', async ({ page }) => {
      await login(page, role);
      // TODO_ empty fields, 10k chars, wrong types, <script>alert(1)</script>, double-click submit, back button mid-flow
      // expect a clear error and NO record written
    });

    test('work persists across reload and logout', async ({ page, context }) => {
      await login(page, role);
      // TODO_ create something, page.reload(), assert still there
      await context.clearCookies();
      await login(page, role);
      // TODO_ assert the same item is still there and editable
    });
  });
}
