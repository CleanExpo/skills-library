// Data-driven journey runner. Reads docs/journeys/journeys.json and walks every journey
// like a customer would, on each viewport project. Each step leaves a screenshot.
// Results go to docs/journeys/results/raw-<lane>.jsonl; collect.py turns them into
// the lane results file that matrix.py judges.
import { test, expect, Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

type Step =
  | { goto: string } | { click: string; wait_for_api?: string } | { fill: string; value: string }
  | { expect_text: string } | { expect_url: string } | { reload: true; expect_text?: string }
  | { login: string } | { logout: true } | { expect_no_console_errors: true };
type Journey = { id: string; title: string; role?: string; steps: Step[]; out_of_scope?: string; money?: boolean; external_comms?: boolean };

const root = process.cwd();
const spec = JSON.parse(fs.readFileSync(path.join(root, 'docs/journeys/journeys.json'), 'utf8'));
const lane = process.env.AUDIT_LANE ?? 'unknown-lane';
const out = path.join(root, `docs/journeys/results/raw-${lane}.jsonl`);
fs.mkdirSync(path.dirname(out), { recursive: true });

// Roles log in with controlled test accounts only. Credentials come from the
// environment at run time (names in journeys.json), never from this file.
async function login(page: Page, roleId: string) {
  const role = (spec.roles ?? []).find((r: any) => r.id === roleId);
  if (!role) throw new Error(`role ${roleId} not in journeys.json`);
  const user = process.env[role.login.env_user]; const pass = process.env[role.login.env_pass];
  if (!user || !pass) throw new Error(`BLOCKED: test account env ${role.login.env_user}/${role.login.env_pass} not set`);
  await page.goto(role.login.url);
  await page.getByLabel(role.login.user_label ?? /email/i).fill(user);
  await page.getByLabel(role.login.pass_label ?? /password/i).fill(pass);
  await page.getByRole('button', { name: role.login.submit ?? /sign in|log in/i }).click();
  await page.waitForURL((u) => !u.pathname.startsWith(new URL(role.login.url, page.url()).pathname));
}

// Draft journeys (no steps yet) are not run: an empty journey would pass and prove nothing.
for (const j of (spec.journeys as Journey[]).filter((x: any) => !x.out_of_scope && !x.draft && x.steps?.length)) {
  test(`${j.id}: ${j.title}`, async ({ page }, info) => {
    // Real charges and outbound messages to real people need the founder's approval first.
    test.skip(!!(j.money || j.external_comms) && process.env.AUDIT_ALLOW_LIVE_MONEY !== 'yes',
      'needs founder approval: real charge or external message');
    const errors: string[] = [];
    page.on('console', (m) => m.type() === 'error' && errors.push(m.text()));
    page.on('pageerror', (e) => errors.push(String(e)));
    const evidence: string[] = [];
    let status = 'pass', notes = '';
    try {
      if (j.role) await login(page, j.role);
      for (const [i, s] of j.steps.entries()) {
        if ('goto' in s) await page.goto(s.goto);
        else if ('click' in s) {
          // Listen BEFORE clicking: a reply that lands before the wait starts is missed and the step fails.
          const reply = s.wait_for_api ? page.waitForResponse((r) => r.url().includes(s.wait_for_api!)) : null;
          await page.getByRole('button', { name: s.click }).or(page.getByRole('link', { name: s.click })).first().click();
          if (reply) { const r = await reply; expect(r.status(), `API ${s.wait_for_api}`).toBeLessThan(400); }
        }
        else if ('fill' in s) await page.getByLabel(s.fill).fill(s.value);
        else if ('expect_text' in s && !('reload' in s)) await expect(page.getByText(s.expect_text).first()).toBeVisible();
        else if ('expect_url' in s) await expect(page).toHaveURL(new RegExp(s.expect_url as string));
        else if ('reload' in s) { await page.reload(); if (s.expect_text) await expect(page.getByText(s.expect_text).first()).toBeVisible(); }
        else if ('logout' in s) { await page.context().clearCookies(); await page.goto('/'); }
        else if ('login' in s) await login(page, s.login);
        else if ('expect_no_console_errors' in s) expect(errors, 'console errors').toEqual([]);
        const shot = info.outputPath(`${j.id}-${info.project.name}-${String(i).padStart(2, '0')}.png`);
        await page.screenshot({ path: shot, fullPage: true });
        evidence.push(path.relative(root, shot));
      }
    } catch (e: any) {
      status = String(e?.message ?? e).startsWith('BLOCKED') ? 'blocked' : 'fail';
      notes = String(e?.message ?? e).slice(0, 400);
      throw e;
    } finally {
      fs.appendFileSync(out, JSON.stringify({ id: j.id, viewport: info.project.name, status, evidence, notes, console_errors: errors.slice(0, 5) }) + '\n');
    }
  });
}
