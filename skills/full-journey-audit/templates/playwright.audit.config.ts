// Full journey audit: one config, three real viewports, evidence on every run.
// Copy to the app as playwright.audit.config.ts. Run:
//   AUDIT_BASE_URL=https://<live host> AUDIT_LANE=claude-code AUDIT_VENDOR=anthropic \
//   npx playwright test -c playwright.audit.config.ts
import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './docs/journeys',
  testMatch: /run-journeys\.spec\.ts/,
  timeout: 120_000,
  retries: 0, // a flaky pass is not proof; a retry hides the failure the audit exists to find
  workers: 3,
  reporter: [['list'], ['html', { open: 'never', outputFolder: 'docs/journeys/evidence/html' }]],
  use: {
    baseURL: process.env.AUDIT_BASE_URL,
    trace: 'on',
    screenshot: 'on',
    video: (process.env.AUDIT_VIDEO as any) ?? 'retain-on-failure', // AUDIT_VIDEO=off where ffmpeg is unavailable
    // Installed Chrome works on every machine with no browser download (AUDIT_CHROME_CHANNEL=chrome).
    ...(process.env.AUDIT_CHROME_CHANNEL ? { channel: process.env.AUDIT_CHROME_CHANNEL } : {}),
  },
  outputDir: 'docs/journeys/evidence/artifacts',
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'tablet', use: { ...devices['iPad (gen 7)'], browserName: 'chromium' } },
    { name: 'mobile', use: { ...devices['iPhone 13'], browserName: 'chromium' } },
  ],
});
