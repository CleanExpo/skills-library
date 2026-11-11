#!/usr/bin/env python3
"""visual_handoff.py - required visual check before any UI handoff to Phill.

Usage:
  visual_handoff.py --base http://HOST:PORT --routes /c/sample /cards \
      [--video-route /c/sample] [--video-seconds 10] [--out DIR]

For each route: desktop 1440x900 + mobile 390x844 full-page PNGs.
Records a short webm (+mp4 if ffmpeg exists) of --video-route.
Fails (exit 1) on: HTTP >=400, page errors, console errors, failed
requests (same-origin or media/image), broken <img>, <video> that never plays.
Writes report.json + REPORT.md in the out dir.
Runs with: ~/.local/share/visual-handoff-venv/bin/python
"""
import argparse, json, os, shutil, subprocess, sys, time
from urllib.parse import urlparse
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

def check(page, base, route, view, out, issues, settle):
    origin = urlparse(base).netloc
    errs, fails = [], []
    page.on("console", lambda m: m.type == "error" and not console_error_ignored(m.text, message_url(m.location)) and errs.append(m.text[:300]))
    page.on("pageerror", lambda e: errs.append("pageerror: " + str(e)[:300]))
    def onfail(req):
        u = req.url
        if any(s in u for s in IGNORE): return
        # media range requests are routinely aborted by the browser; playback is checked separately
        if req.resource_type == "media" and req.failure and "ERR_ABORTED" in req.failure: return
        if urlparse(u).netloc == origin or req.resource_type in ("image", "media"):
            fails.append(f"{req.resource_type} {u[:200]} {req.failure}")
    page.on("requestfailed", onfail)
    def onresp(resp):
        if resp.status >= 400 and not any(s in resp.url for s in IGNORE):
            if urlparse(resp.url).netloc == origin or resp.request.resource_type in ("image", "media"):
                fails.append(f"HTTP {resp.status} {resp.url[:200]}")
    page.on("response", onresp)
    resp = page.goto(base.rstrip("/") + route, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(settle)
    status = resp.status if resp else 0
    media = page.evaluate(MEDIA_JS)
    shot = os.path.join(out, f"{slug(route)}-{view}.png")
    page.screenshot(path=shot, full_page=True)
    r = {"route": route, "view": view, "status": status, "screenshot": shot,
         "consoleErrors": errs, "failedRequests": sorted(set(fails)), **media}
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
    rep = {"base": o.base, "pass": ok, "issues": issues, "video": video, "results": results}
    json.dump(rep, open(os.path.join(o.out, "report.json"), "w"), indent=2)
    with open(os.path.join(o.out, "REPORT.md"), "w") as f:
        f.write(f"# Visual handoff: {'PASS' if ok else 'FAIL'}\nBase: {o.base}\n\n")
        for r in results:
            f.write(f"- {'PASS' if r['pass'] else 'FAIL'} {r['route']} [{r['view']}] {'; '.join(r.get('problems', []))}\n")
        f.write(f"\nVideo: {video}\n")
    print(open(os.path.join(o.out, "REPORT.md")).read()); print("OUT:", o.out)
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
