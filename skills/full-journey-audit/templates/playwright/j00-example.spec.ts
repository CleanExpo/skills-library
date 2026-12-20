import { test, expect } from '@playwright/test';

// Copy per journey. Naming: jNN-<entry>-to-<completion>.spec.ts. Replace every TODO; a TODO left in = journey not proven.
test.describe('J00 example: landing to first value', () => {
  test('happy path', async ({ page }) => {
    await page.goto('/');
    await expect(page).toHaveTitle(/.+/);
    // TODO: each step of journeys.md, then proveHandoff() on every data handoff and provePersistence() at the end
    test.fail(true, 'template not filled in');
  });
  test('bad and unexpected inputs', async () => { test.fail(true, 'template not filled in'); });
  test('every link and button on the page goes somewhere real', async ({ page, request }) => {
    await page.goto('/');
    const hrefs = await page.locator('a[href]').evaluateAll(as => as.map(a => (a as HTMLAnchorElement).href));
    for (const h of [...new Set(hrefs)].filter(h => h.startsWith(page.url().split('/').slice(0, 3).join('/')))) {
      const r = await request.get(h);
      expect(r.status(), h).toBeLessThan(400);
    }
  });
});
