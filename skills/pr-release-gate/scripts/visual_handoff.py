#!/usr/bin/env python3
"""visual_handoff.py - required visual check before any UI handoff to Phill.

Usage:
  visual_handoff.py --base http://HOST:PORT --routes /c/sample /cards \
      [--video-route /c/sample] [--video-seconds 10] [--out DIR]

For each route: desktop 1440x900 + mobile 390x844 full-page PNGs.
Records a short webm (+mp4 if ffmpeg exists) of --video-route.
Fails (exit 1) on: HTTP >=400, page errors, console errors, failed
requests (same-origin or media/image), broken <img>, <video> that never plays.
One failed-request shape is allow-listed and COUNTED, not failed (UNI-3506): a same-origin
Next.js RSC prefetch (`_rsc` query key, or `rsc: 1` / `next-router-prefetch` header) that the
browser cancelled with exactly net::ERR_ABORTED. See failed_request().
Writes report.json + REPORT.md in the out dir.
A page that needs new tables: run this under ephemeral_db.py (throwaway Postgres container).
Runs with: ~/.local/share/visual-handoff-venv/bin/python
"""
import argparse, json, os, shutil, subprocess, sys, time
from urllib.parse import parse_qs, urlparse
from playwright.sync_api import sync_playwright

VIEWS = {"desktop": {"width": 1440, "height": 900}, "mobile": {"width": 390, "height": 844}}
IGNORE = ("favicon", "_vercel/insights", "_vercel/speed-insights", "webpack-hmr", "__nextjs", "_next/hmr")

MEDIA_JS = """async () => {
  const imgs=[...document.images].filter(i=>i.complete && i.naturalWidth===0 && i.src)
     .map(i=>i.currentSrc||i.src);
  const vids=[...document.querySelectorAll('video')];
  const res=[];
  for (const v of vids){
    let played=false, err=v.error?v.error.code:null;
    try{ v.muted=true; await Promise.race([v.play(), new Promise(r=>setTimeout(r,4000))]);}catch(e){err=err||String(e);}
    const t0=v.currentTime; await new Promise(r=>setTimeout(r,1500));
    played = v.currentTime>t0 || (!v.paused && v.readyState>=2);
    res.push({src:v.currentSrc||v.src||'(source child)', played, readyState:v.readyState, error:err});
  }
  const iframes=[...document.querySelectorAll('iframe')].map(f=>f.src);
  return {brokenImages:imgs, videos:res, iframes};
}"""

def message_url(location):
    """The source URL of a console message, from Playwright's `location` dict, else ''."""
    url = location.get("url") if isinstance(location, dict) else None
    return url if isinstance(url, str) else ""

def console_error_ignored(text, url):
    """True when a console error is noise from an IGNORE'd URL (in its text or its source).

    Chromium words a failed load "Failed to load resource: ... 404" and keeps the URL
    only in the message location, so the text alone never matched (RA-8310)."""
    return any(s in (text or "") or s in (url or "") for s in IGNORE)

def slug(r): return (r.strip("/").replace("/", "_") or "home")

def is_rsc_request(url, headers):
    """True for a Next.js React Server Components fetch: the `_rsc` query KEY, or the
    `rsc: 1` / `next-router-prefetch` request header (Playwright lower-cases names)."""
    if "_rsc" in parse_qs(urlparse(url).query, keep_blank_values=True):
        return True
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    return h.get("rsc") == "1" or "next-router-prefetch" in h

def failed_request(url, resource_type, failure, headers, origin):
    """'ignore', 'rsc-abort' or 'fail' for one requestfailed event.

    'rsc-abort' is the one allow-listed shape (UNI-3506): a same-origin Next.js RSC
    prefetch that the browser itself cancelled (failure exactly net::ERR_ABORTED), as
    every signed-in page does when navigation supersedes its sidebar prefetches. It is
    counted, never silent. Any other error, origin or request still fails."""
    if any(s in url for s in IGNORE): return "ignore"
    # media range requests are routinely aborted by the browser; playback is checked separately
    if resource_type == "media" and failure and "ERR_ABORTED" in failure: return "ignore"
    same_origin = urlparse(url).netloc == origin
    if same_origin and (failure or "").strip() == "net::ERR_ABORTED" and is_rsc_request(url, headers):
        return "rsc-abort"
    if same_origin or resource_type in ("image", "media"): return "fail"
    return "ignore"

def failed_response(url, status, resource_type, origin):
    """The failure text for an HTTP >= 400 response that counts, else None."""
    if status >= 400 and not any(s in url for s in IGNORE):
        if urlparse(url).netloc == origin or resource_type in ("image", "media"):
            return f"HTTP {status} {url[:200]}"
    return None

def ignored_note(r):
    n = r.get("ignoredRscAborts", 0)
    return f"ignored {n} cancelled Next.js RSC prefetch(es)" if n else ""

def check(page, base, route, view, out, issues, settle):
    origin = urlparse(base).netloc
    errs, fails, rsc_aborts = [], [], []
    page.on("console", lambda m: m.type == "error" and not console_error_ignored(m.text, message_url(m.location)) and errs.append(m.text[:300]))
    page.on("pageerror", lambda e: errs.append("pageerror: " + str(e)[:300]))
    def onfail(req):
        verdict = failed_request(req.url, req.resource_type, req.failure, req.headers, origin)
        if verdict == "rsc-abort": rsc_aborts.append(req.url[:200])
        elif verdict == "fail": fails.append(f"{req.resource_type} {req.url[:200]} {req.failure}")
    page.on("requestfailed", onfail)
    def onresp(resp):
        f = failed_response(resp.url, resp.status, resp.request.resource_type, origin)
        if f: fails.append(f)
    page.on("response", onresp)
    resp = page.goto(base.rstrip("/") + route, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(settle)
    status = resp.status if resp else 0
    media = page.evaluate(MEDIA_JS)
    shot = os.path.join(out, f"{slug(route)}-{view}.png")
    page.screenshot(path=shot, full_page=True)
    r = {"route": route, "view": view, "status": status, "screenshot": shot,
         "consoleErrors": errs, "failedRequests": sorted(set(fails)),
         "ignoredRscAborts": len(rsc_aborts), "ignoredRscAbortUrls": sorted(set(rsc_aborts)), **media}
    p = []
    if status >= 400 or status == 0: p.append(f"HTTP {status}")
    if errs: p.append(f"{len(errs)} console errors")
    if r["failedRequests"]: p.append(f"{len(r['failedRequests'])} failed requests")
    if media["brokenImages"]: p.append(f"{len(media['brokenImages'])} broken images")
    bad = [v for v in media["videos"] if not v["played"]]
    if bad: p.append(f"{len(bad)} videos did not play")
    r["problems"] = p; r["pass"] = not p
    if p: issues.append(f"{route} [{view}]: " + "; ".join(p))
    return r

def main():
    a = argparse.ArgumentParser()
    a.add_argument("--base", required=True)
    a.add_argument("--routes", nargs="+", required=True)
    a.add_argument("--video-route")
    a.add_argument("--video-seconds", type=int, default=10)
    a.add_argument("--settle-ms", type=int, default=2500)
    a.add_argument("--out", default=os.path.expanduser(f"~/visual-handoff/{time.strftime('%Y%m%d-%H%M%S')}"))
    o = a.parse_args()
    os.makedirs(o.out, exist_ok=True)
    results, issues = [], []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for route in o.routes:
            for view, vp in VIEWS.items():
                ctx = b.new_context(viewport=vp, is_mobile=(view == "mobile"),
                                    device_scale_factor=2 if view == "mobile" else 1)
                pg = ctx.new_page()
                try: results.append(check(pg, o.base, route, view, o.out, issues, o.settle_ms))
                except Exception as e:
                    issues.append(f"{route} [{view}]: load failed {e}"[:400])
                    results.append({"route": route, "view": view, "pass": False, "problems": [str(e)[:300]]})
                ctx.close()
        video = None
        if o.video_route:
            vdir = os.path.join(o.out, "_vid"); os.makedirs(vdir, exist_ok=True)
            ctx = b.new_context(viewport=VIEWS["desktop"], record_video_dir=vdir, record_video_size=VIEWS["desktop"])
            pg = ctx.new_page()
            pg.goto(o.base.rstrip("/") + o.video_route, wait_until="networkidle", timeout=60000)
            pg.evaluate("()=>document.querySelectorAll('video').forEach(v=>{v.muted=true;v.play().catch(()=>{})})")
            pg.wait_for_timeout(o.video_seconds * 1000)
            src = pg.video.path(); ctx.close()
            video = os.path.join(o.out, f"{slug(o.video_route)}-demo.webm")
            shutil.move(src, video); shutil.rmtree(vdir, ignore_errors=True)
            ff = shutil.which("ffmpeg")
            if ff:
                mp4 = video[:-5] + ".mp4"
                if subprocess.run([ff, "-y", "-loglevel", "error", "-i", video, "-c:v", "libx264", "-pix_fmt", "yuv420p", mp4]).returncode == 0:
                    video = [video, mp4]
            if not os.path.getsize(video[0] if isinstance(video, list) else video):
                issues.append("video capture empty")
        b.close()
    ok = not issues
    ignored = sum(r.get("ignoredRscAborts", 0) for r in results)
    rep = {"base": o.base, "pass": ok, "issues": issues, "video": video,
           "ignoredRscAborts": ignored, "results": results}
    json.dump(rep, open(os.path.join(o.out, "report.json"), "w"), indent=2)
    with open(os.path.join(o.out, "REPORT.md"), "w") as f:
        f.write(f"# Visual handoff: {'PASS' if ok else 'FAIL'}\nBase: {o.base}\n\n")
        for r in results:
            note = ignored_note(r)
            f.write(f"- {'PASS' if r['pass'] else 'FAIL'} {r['route']} [{r['view']}] {'; '.join(r.get('problems', []))}"
                    f"{' (' + note + ')' if note else ''}\n")
        f.write(f"\nIgnored cancelled Next.js RSC prefetches (net::ERR_ABORTED, same origin): {ignored}\n")
        f.write(f"\nVideo: {video}\n")
    print(open(os.path.join(o.out, "REPORT.md")).read()); print("OUT:", o.out)
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
