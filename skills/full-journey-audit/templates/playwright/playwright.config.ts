import { defineConfig, devices } from '@playwright/test';

// full-journey-audit: every journey runs on desktop, tablet and mobile.
const baseURL = process.env.PROD_URL || process.env.PREVIEW_URL || 'http://localhost:3000';
const verifier = process.env.VERIFIER || 'claude';
const auditDir = process.env.AUDIT_DIR || `docs/audit/full-journey/${new Date().toISOString().slice(0,10)}`; // set by the run

export default defineConfig({
  testDir: '.',
  retries: 0, // a flake is a defect, never a retry-to-green
  reporter: [['list'], ['json', { outputFile: `../../${auditDir}/evidence/lane-${verifier === 'claude' ? 'a' : 'b'}/results.json` }], ['html', { outputFolder: `../../${auditDir}/evidence/lane-${verifier === 'claude' ? 'a' : 'b'}/html`, open: 'never' }]],
  use: { baseURL, trace: 'on', screenshot: 'on', video: 'retain-on-failure' },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } },
    { name: 'tablet', use: { ...devices['iPad Pro 11'] } },
    { name: 'mobile', use: { ...devices['iPhone 15'] } },
  ],
});
