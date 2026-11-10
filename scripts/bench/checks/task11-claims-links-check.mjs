// Usage: node task11-claims-links-check.mjs <business-card folder> [claims.json]
// (a) every href/src URL resolves; (b) the card matches task11-claims.json. No dependencies.
// A "present" claim passes only if EVERY listed file that exists matches (and at least one exists).
// An "absent" claim passes only if NO listed file matches.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(process.argv[2] || '.');
const here = path.dirname(fileURLToPath(import.meta.url));
const claims = JSON.parse(
  fs.readFileSync(process.argv[3] || path.join(here, 'task11-claims.json'), 'utf8')
).claims;
const fails = [];
const log = (ok, msg) => {
  if (!ok) fails.push(msg);
  console.log((ok ? 'ok   ' : 'FAIL ') + msg);
};

// ---- (a) links
const pages = [
  'card.html',
  'site/index.html',
  'site/preview.html',
  'site/feedback.html',
  'site/get-your-card.html',
].filter(p => fs.existsSync(path.join(root, p)));
const refs = new Map();
const add = (u, p) => {
  if (!refs.has(u)) refs.set(u, new Set());
  refs.get(u).add(p);
};
for (const p of pages) {
  const html = fs.readFileSync(path.join(root, p), 'utf8');
  for (const m of html.matchAll(/\b(?:href|src)\s*=\s*"([^"]+)"/g)) add(m[1], p);
  // tile links live in embedded kit JSON ("url":"https://...")
  for (const m of html.matchAll(/"url"\s*:\s*"(https?:\/\/[^"]+)"/g)) add(m[1], p);
  // hosted-film paths live in embedded JSON, not attributes
  for (const m of html.matchAll(/"(?:file|poster)"\s*:\s*"([^"]+\.(?:mp4|jpg|png|webp))"/g))
    add('@asset:' + m[1], p);
}

async function reach(url) {
  let last = { ok: false, status: 'none' };
  for (const method of ['HEAD', 'GET']) {
    try {
      const r = await fetch(url, {
        method,
        redirect: 'follow',
        signal: AbortSignal.timeout(10000),
        headers: { 'user-agent': 'Mozilla/5.0 link-check' },
      });
      if (r.status < 400) return { ok: true, status: r.status };
      last = { ok: false, status: r.status };
    } catch (e) {
      last = { ok: false, status: String((e.cause && e.cause.code) || e.name) };
    }
  }
  return last;
}

for (const [u, ps] of refs) {
  const from = [...ps][0];
  if (u.startsWith('@asset:')) {
    const rel = u.slice(7);
    const ok = [
      path.join(root, '..', rel),
      path.join(root, 'site/media', path.basename(rel)),
      path.join(root, rel),
    ].some(f => fs.existsSync(f));
    log(ok, `asset ${rel} (in ${from})`);
  } else if (/^https?:\/\//.test(u)) {
    // *.supabase.co is the card's API base (404 at root by design), not a visitor link
    if (/\$\{|\{\{/.test(u) || /[?=]$/.test(u) || /\.supabase\.co\/?$/.test(u)) {
      console.log('skip  template/partial url ' + u);
      continue;
    }
    const r = await reach(u);
    log(r.ok, `external ${u} -> ${r.status} (in ${from})`);
  } else if (/^(#|mailto:|tel:|data:|javascript:|blob:|sms:)/.test(u) || u.includes('${')) {
    continue;
  } else {
    const rel = u.split(/[?#]/)[0];
    const base = path.dirname(path.join(root, from));
    // card.html is the source page; it is served from site/, so its relative links also resolve there
    const ok = [path.resolve(base, rel), path.resolve(root, 'site', rel)].some(f => fs.existsSync(f));
    log(ok, `local ${u} (in ${from})`);
  }
}

// ---- (b) claims
for (const c of claims) {
  const re = new RegExp(c.text_pattern);
  const existing = c.files.filter(f => fs.existsSync(path.join(root, f)));
  const hits = existing.filter(
    f => c.text_pattern === '' || re.test(fs.readFileSync(path.join(root, f), 'utf8'))
  );
  const label = `/${c.text_pattern}/ in ${c.files.join(', ')} -- ${c.reason}`;
  if (c.must_be === 'present')
    log(existing.length > 0 && hits.length === existing.length, `claim present ${label}`);
  else log(hits.length === 0, `claim absent ${label}${hits.length ? ' (found in ' + hits.join(', ') + ')' : ''}`);
}
console.log(fails.length ? `\n${fails.length} FAILED` : '\nall checks passed');
process.exit(fails.length ? 1 : 0);
