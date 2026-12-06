"""Offline tests for ~/.claude/bin/find-cred.

No network, no 1Password, no gh. The test that matters most is
test_a_failed_source_is_never_reported_as_absence: the whole tool exists because
"I checked three files and found nothing" was being presented as "the key does not
exist". If a store cannot be searched, the run must say INCOMPLETE and exit 2.
"""
import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

# This checkout's copy, not ~/.claude's: a CI runner has no ~/.claude (25/09/2026), and on a
# machine where ~/.claude is another checkout the test would judge the wrong file.
_LOADER = importlib.machinery.SourceFileLoader(
    "find_cred", str(Path(__file__).resolve().parents[1] / "bin/find-cred"))
_SPEC = importlib.util.spec_from_loader("find_cred", _LOADER)
fc = importlib.util.module_from_spec(_SPEC)
_LOADER.exec_module(fc)


def _plant(d, name):
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("#!/bin/sh\n")
    (d / name).chmod(0o755)
    return str(d / name)


def test_cli_paths_belong_to_this_machine_not_one_user(tmp_path, monkeypatch):
    # The Mini's user is phill-mac; a hardcoded /Users/phillmcgurk path hid two stores there.
    # The constants the sweep runs must come from this machine's lookup, not a literal.
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    op = _plant(home / ".local/bin", "op")
    gh = _plant(home / ".local/bin", "gh")
    loader = importlib.machinery.SourceFileLoader("find_cred_fresh", _LOADER.path)
    fresh = importlib.util.module_from_spec(importlib.util.spec_from_loader("find_cred_fresh", loader))
    loader.exec_module(fresh)
    assert (fresh.OP, fresh.GH) == (op, gh)


def test_cli_lookup_searches_install_dirs_before_path(tmp_path, monkeypatch):
    home, brew, on_path = tmp_path / "home", tmp_path / "brew", tmp_path / "path"
    path_gh = _plant(on_path, "gh")
    monkeypatch.setenv("PATH", str(on_path))
    # found only on PATH -> PATH
    assert fc._tool("gh", home=home, system_dirs=(brew,)) == path_gh
    # an install dir wins over PATH, and is distinguishable from the fallback
    brew_gh = _plant(brew, "gh")
    assert fc._tool("gh", home=home, system_dirs=(brew,)) == brew_gh
    # found nowhere -> the per-user path, which the sweep reports as INCOMPLETE
    assert fc._tool("op", home=home, system_dirs=(brew,)) == str(home / ".local/bin/op")


def test_aliases_resolve_to_the_real_vendor():
    assert fc.resolve("grok") == "xai"
    assert fc.resolve("GROK") == "xai"
    assert fc.resolve("claude-code") == "anthropic"
    assert fc.resolve("11labs") == "elevenlabs"
    assert fc.resolve("jev") == "typesafe"
    assert fc.resolve("not-a-vendor") is None


def test_state_separates_empty_placeholder_and_real():
    assert fc.state_of("") == "EMPTY"
    assert fc.state_of("your-key-here") == "PLACEHOLDER"
    assert fc.state_of("<REPLACE_ME>") == "PLACEHOLDER"
    assert fc.state_of("sk-ant-api03-abcdef") == "POPULATED(len=19)"


def test_state_never_leaks_a_value_character():
    secret = "sk-ant-api03-SUPERSECRETVALUE"
    assert secret not in fc.state_of(secret)
    assert "SUPERSECRET" not in fc.state_of(secret)


def test_only_credential_shaped_names_count():
    # the noise that buried the real answer: model settings and prose
    assert not fc.CRED_NAME.search("ANTHROPIC_MODEL")
    assert not fc.CRED_NAME.search("ANTHROPIC_TEMPERATURE")
    assert fc.CRED_NAME.search("ANTHROPIC_API_KEY")
    assert fc.CRED_NAME.search("XAI_TOKEN")


def _write(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body)
    return path


def test_example_files_are_labelled_not_counted_as_a_real_key(tmp_path):
    _write(tmp_path, ".env.example", "XAI_API_KEY=xai-PLACEHOLDERVALUE\n")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path)
    assert status == ""
    assert len(hits) == 1
    assert hits[0][3] == "EXAMPLE-ONLY"


def test_a_real_env_file_reports_populated_with_a_length(tmp_path):
    _write(tmp_path, ".env", "XAI_API_KEY=xai-abcdefghij0123456789\n# comment\nOTHER=1\n")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path)
    assert status == ""
    assert hits[0][2] == "XAI_API_KEY"
    assert hits[0][3].startswith("POPULATED(len=")


def test_prose_lines_are_not_mistaken_for_credentials(tmp_path):
    # a real .hermes config line that the first version reported as a Grok key
    _write(tmp_path, "notes.env", "topic = Grok 4.3 truth-check via TRUTH-CHECK\n")
    hits, _ = fc.src_env_files(fc.SERVICES["xai"], tmp_path)
    assert hits == []


def test_key_shapes_have_a_working_positive_control():
    """A shape matcher that matches nothing returns the same empty list as a clean
    estate. Prove each one fires before trusting any 'not found'."""
    import re
    probes = {"xai": "xai-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123",
              "anthropic": "sk-ant-api03-xxxx",
              "openrouter": "sk-or-v1-abcdef",
              "groq": "gsk_abcdefghijklmnopqrstuvwx",
              "gemini": "AIzaSyA-abcdefghijklmnopqrstuvwxyz0123"}
    for service, probe in probes.items():
        shape = fc.SERVICES[service]["shape"]
        assert shape, f"{service} has no shape to control"
        assert re.match(shape, probe), f"{service} shape does NOT fire on a real-shaped key"


def test_desktop_app_encryption_keys_are_not_counted_as_api_credentials():
    """'Grok Bot Safe Storage' is Chromium's local encryption entry. Counting it as a
    credential reported an xAI key the founder does not have."""
    assert fc.SAFE_STORAGE.search("Grok Bot Safe Storage")
    assert fc.SAFE_STORAGE.search("Claude Safe Storage")
    assert not fc.SAFE_STORAGE.search("Claude Code-credentials")
    assert not fc.SAFE_STORAGE.search("ANTHROPIC_API_KEY")


def test_a_dead_key_is_called_dead_even_when_the_vendor_answers_400():
    """Real bodies captured 16/09/2026. xAI and Gemini reject a bad key with 400, not
    401; calling that 'the endpoint answered' would hide a dead key."""
    xai = '{"code":"invalid-argument","error":"Incorrect API key provided. You can obtain an API key from https://console.x.ai."}'
    gemini = '{"error":{"code":400,"message":"API key not valid. Please pass a valid API key.","status":"INVALID_ARGUMENT"}}'
    assert fc.classify_http_error(400, xai).startswith("DEAD")
    assert fc.classify_http_error(400, gemini).startswith("DEAD")
    assert fc.classify_http_error(401, "") == "DEAD(401)"
    assert fc.classify_http_error(403, "") == "DEAD(403)"
    # a genuine other failure must NOT be dressed up as a key verdict
    assert fc.classify_http_error(429, "rate limit exceeded") == "REACHED(429)"
    assert fc.classify_http_error(500, "internal error") == "REACHED(500)"


def test_every_probe_is_https_and_declared():
    """A vendor we own no key for still needs a wired probe, so the day a key arrives
    the verdict is trustworthy. --selftest proves it live; this guards the shape."""
    for service, spec in fc.SERVICES.items():
        assert "shape" in spec and "probe" in spec, service
        if spec["probe"] is None:
            continue
        url, headers = spec["probe"]
        assert url.startswith("https://"), f"{service} probe is not https"
        assert headers is None or callable(headers), f"{service} headers must be callable"


def test_keys_we_do_not_own_yet_are_still_known_to_the_tool():
    for service in ("xai", "deepseek"):
        assert fc.SERVICES[service]["shape"], f"{service} has no key shape to match on"
        assert fc.SERVICES[service]["probe"], f"{service} has no liveness probe"


def test_a_subscription_account_is_looked_for_not_just_an_api_key():
    """Max/monthly plans are the estate's default. Their credential is a login the
    vendor's client stores, never a *_API_KEY in a .env, so the sweep must check both."""
    assert ("subscription logins", fc.src_accounts) == fc.SOURCES[0]
    for service in ("anthropic", "openai", "xai", "deepseek"):
        assert fc.ACCOUNTS.get(service), f"{service} declares no subscription login store"
    kinds = {kind for entries in fc.ACCOUNTS.values() for kind, _ in entries}
    assert kinds <= {"cli", "file", "keychain"}


def test_a_missing_client_reads_as_not_installed_not_as_a_missing_key(tmp_path, monkeypatch):
    monkeypatch.setattr(fc, "ACCOUNTS", {"xai": [("cli", "definitely-not-a-real-cli"),
                                                 ("file", str(tmp_path / "nope.json"))]})
    hits, status = fc.src_accounts({"_service": "xai"})
    assert status == ""
    assert hits[0][3] == "NOT INSTALLED"
    assert hits[1][3] == "NO LOGIN STORED"


def test_login_expiry_reads_a_jwt_without_returning_the_token(tmp_path):
    import base64
    import time
    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    token = f"eyJhbGciOiJIUzI1NiJ9.{payload}.sig"
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"tokens": {"access_token": token}}))
    out = fc.login_expiry(path)
    assert "valid until" in out
    assert token not in out and payload not in out

    stale = base64.urlsafe_b64encode(json.dumps({"exp": 1000000000}).encode()).decode().rstrip("=")
    path.write_text(json.dumps({"tokens": {"access_token": f"eyJhbGciOiJIUzI1NiJ9.{stale}.sig"}}))
    assert "EXPIRED" in fc.login_expiry(path)


def test_a_failed_source_is_never_reported_as_absence(monkeypatch, capsys):
    """The core contract. A store that could not be searched must not read as empty."""
    def exploding(spec):
        raise RuntimeError("1Password is locked")

    monkeypatch.setattr(fc, "SOURCES", [("1password", exploding)])
    code = fc.main(["xai"])
    out = capsys.readouterr().out
    assert code == 2, "an unsearched store must fail the run"
    assert "INCOMPLETE" in out
    assert "1Password is locked" in out
    assert "Do not read this as" in out
    assert "COMPLETE - all" not in out


def test_a_clean_empty_sweep_is_allowed_to_say_so(monkeypatch, capsys):
    """The opposite control: when every store really was searched, exit 0."""
    monkeypatch.setattr(fc, "SOURCES", [("environment", lambda spec: ([], ""))])
    code = fc.main(["xai"])
    out = capsys.readouterr().out
    assert code == 0
    assert "COMPLETE - all" in out
    assert "no matching credential in any store that was searched" in out


def test_unknown_service_fails_loudly_rather_than_returning_empty(capsys):
    assert fc.main(["nonsense-vendor"]) == 2
    assert "unknown service" in capsys.readouterr().err


def test_json_output_carries_the_completeness_flag(monkeypatch, capsys):
    import json
    monkeypatch.setattr(fc, "SOURCES", [("keychain", lambda spec: ([], "keychain locked"))])
    code = fc.main(["xai", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["complete"] is False
    assert payload["failed_sources"] == {"keychain": "keychain locked"}


# ---------------------------------------------------------------- linear (UNI-3301)
# 'find-cred linear' used to print 'unknown service', which sessions read as "no
# Linear key" while a working LINEAR_API_KEY sat in ~/.hermes/.env.

FAKE_LINEAR = "lin_api_FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"


def test_linear_is_a_known_service_not_unknown(monkeypatch, capsys):
    assert fc.resolve("linear") == "linear"
    assert fc.resolve("LINEAR") == "linear"
    monkeypatch.setattr(fc, "SOURCES", [("environment", lambda spec: ([], ""))])
    assert fc.main(["linear"]) == 0
    captured = capsys.readouterr()
    assert "unknown service" not in captured.err
    assert "LINEAR - searched" in captured.out


def test_linear_env_names_are_found_and_the_value_never_printed(tmp_path, monkeypatch, capsys):
    _write(tmp_path, ".env", f"LINEAR_API_KEY={FAKE_LINEAR}\nLINEAR_TOKEN={FAKE_LINEAR}\n"
                             "LINEAR_TEAM_ID=not-a-credential\n")
    hits, status = fc.src_env_files(fc.SERVICES["linear"], tmp_path)
    assert status == ""
    assert sorted(h[2] for h in hits) == ["LINEAR_API_KEY", "LINEAR_TOKEN"]
    assert all(h[3].startswith("POPULATED(len=") for h in hits)

    monkeypatch.setattr(fc, "SOURCES", [("env files",
                                         lambda spec: fc.src_env_files(spec, tmp_path))])
    assert fc.main(["linear", "--all"]) == 0
    out = capsys.readouterr().out
    # the store is named (long paths are shown by their tail), the value never is
    assert "LINEAR_API_KEY" in out and "LINEAR_TOKEN" in out
    assert f"{tmp_path.name}/.env" in out
    assert FAKE_LINEAR not in out and "FAKEFAKE" not in out


def test_linear_key_shape_fires_on_a_real_shaped_key():
    import re
    assert re.match(fc.SERVICES["linear"]["shape"], FAKE_LINEAR)
    assert not re.match(fc.SERVICES["linear"]["shape"], "sk-ant-api03-xxxx")


class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_linear_probe_posts_the_viewer_query_with_the_raw_key(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["req"] = req
        return _Resp(200, b'{"data":{"viewer":{"id":"abc"}}}')

    monkeypatch.setattr(fc.urllib.request, "urlopen", fake_urlopen)
    assert fc.probe("linear", lambda: FAKE_LINEAR) == "LIVE(200)"
    req = seen["req"]
    assert req.full_url == "https://api.linear.app/graphql"
    assert req.get_method() == "POST"
    assert json.loads(req.data) == {"query": "{ viewer { id } }"}
    # Linear takes a personal key raw; "Bearer <key>" is rejected
    assert req.get_header("Authorization") == FAKE_LINEAR
    assert req.get_header("Content-type") == "application/json"


def test_linear_probe_calls_a_rejected_key_dead(monkeypatch):
    import io
    # real body captured 07/11/2026 from api.linear.app with a fake key: HTTP 401
    body = (b'{"errors":[{"message":"Authentication required, not authenticated",'
            b'"extensions":{"code":"AUTHENTICATION_ERROR","statusCode":401}}]}')

    def http_401(req, timeout=None):
        raise fc.urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(body))

    monkeypatch.setattr(fc.urllib.request, "urlopen", http_401)
    assert fc.probe("linear", lambda: FAKE_LINEAR) == "DEAD(401)"

    # GraphQL servers may answer 200 with an auth error; that is not a live key
    monkeypatch.setattr(fc.urllib.request, "urlopen", lambda req, timeout=None: _Resp(200, body))
    assert fc.probe("linear", lambda: FAKE_LINEAR).startswith("DEAD")


def test_selftest_covers_the_linear_probe(monkeypatch, capsys):
    called = []

    def fake_probe(service, getter):
        called.append(service)
        return "DEAD(401)"

    monkeypatch.setattr(fc, "probe", fake_probe)
    assert fc.selftest() == 0
    assert "linear" in called
    assert "linear" in capsys.readouterr().out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ---------------------------------------------------------------- speed + budget (06/12/2026)
# The env-file walk took ~10 min on the Windows PC, so agents that waited 2 min called
# credentials missing. The walk now has a time budget; running out must read INCOMPLETE
# and name what was not searched, never an empty clean result.

class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _costly_listing(monkeypatch, clock, seconds):
    """Every folder listing costs clock time. Patches os.scandir itself, so any walk built on
    it (os.walk included) pays the same cost."""
    import os as _os
    real = _os.scandir

    def scandir(path="."):
        clock.now += seconds
        return real(path)
    monkeypatch.setattr(_os, "scandir", scandir)


def test_budget_exhaustion_is_incomplete_and_names_unsearched_folders(tmp_path, monkeypatch):
    for name in ("aaa", "bbb", "ccc"):
        (tmp_path / name).mkdir()
        (tmp_path / name / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    clock = FakeClock()
    _costly_listing(monkeypatch, clock, 10.0)
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=15, clock=clock)
    assert status.startswith("INCOMPLETE") and "budget" in status, status
    assert "bbb" in status and "ccc" in status, status


def test_a_walk_inside_budget_reports_clean(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60)
    assert status == "" and len(hits) == 1


def test_env_in_appdata_local_app_is_still_found(tmp_path):
    d = tmp_path / "AppData" / "Local" / "hermes"
    d.mkdir(parents=True)
    (d / ".env").write_text("OPENROUTER_API_KEY=abcdefghij\n")
    hits, status = fc.src_env_files(fc.SERVICES["openrouter"], tmp_path, budget=60)
    assert status == ""
    assert any(str(d / ".env") == h[1] for h in hits)


def test_app_cache_folders_are_searched_not_skipped(tmp_path):
    """Review of bed6e694 (P1): three caches measured empty once were skipped, so a .env
    placed there later read as a clean NOT FOUND. Nothing is skipped for speed now."""
    caches = ("AppData/Local/claude-cli-nodejs", "AppData/Local/pnpm", "AppData/Local/npm-cache")
    for rel in caches:
        p = tmp_path / rel
        p.mkdir(parents=True)
        (p / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60)
    assert status == "", status
    assert sorted(Path(h[1]).parent.name for h in hits) == sorted(Path(c).name for c in caches)


def test_keychain_on_a_non_mac_os_is_unavailable_not_a_crash(monkeypatch):
    monkeypatch.setattr(fc.sys, "platform", "win32")
    hits, status = fc.src_keychain(fc.SERVICES["xai"])
    assert hits == []
    assert status.startswith(fc.NOT_APPLICABLE)
    assert "not available on this OS" in status


def test_not_applicable_store_is_reported_but_does_not_fail_the_sweep(monkeypatch, capsys):
    monkeypatch.setattr(fc, "SOURCES", [("keychain", lambda spec: ([], fc.NOT_APPLICABLE + "not available on this OS")),
                                        ("environment", lambda spec: ([], ""))])
    code = fc.main(["xai", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["complete"] is True
    assert "keychain" in payload["not_applicable"]
    assert payload["failed_sources"] == {}


def test_rel_survives_a_windows_reserved_name_entry(tmp_path):
    """A stray `nul` file in the home dir made os.path.relpath raise ValueError and the whole
    env-file source died (found in the 06/12/2026 end-to-end run)."""
    assert fc._rel(tmp_path, "\\.\nul") == "\\.\nul"
    assert fc._rel(tmp_path, tmp_path / "AppData" / "Local" / "pnpm") == "AppData/Local/pnpm"


def test_cloud_only_placeholder_files_are_not_read_and_are_reported(tmp_path):
    """Reading an iCloud/OneDrive placeholder downloads it and blocked the sweep for ~9 minutes
    (06/12/2026 measurement: iCloudDrive .env.example, attrs 0x400000). Skip the read, say so."""
    (tmp_path / "ok").mkdir()
    (tmp_path / "ok" / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    (tmp_path / "cloud").mkdir()
    cloud = tmp_path / "cloud" / ".env"
    cloud.write_text("XAI_API_KEY=abcdefghij\n")
    reads = []
    real_read = Path.read_text

    def spy(self, *a, **k):
        reads.append(self)
        return real_read(self, *a, **k)
    Path.read_text = spy
    try:
        hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60,
                                        is_cloud_only=lambda p: p == cloud)
    finally:
        Path.read_text = real_read
    assert cloud not in reads
    assert len(hits) == 1
    assert "INCOMPLETE" in status and "cloud-only" in status and str(cloud) in status


def test_slow_reads_spend_the_same_budget_and_are_reported(tmp_path):
    for n in ("a", "b", "c"):
        (tmp_path / n).mkdir()
        (tmp_path / n / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    clock = FakeClock()
    real_read = Path.read_text

    def slow(self, *a, **k):
        clock.now += 40
        return real_read(self, *a, **k)
    Path.read_text = slow
    try:
        hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60, clock=clock)
    finally:
        Path.read_text = real_read
    assert len(hits) < 3
    assert "INCOMPLETE" in status and "not read" in status


def _deny(monkeypatch, *, list_name=None, type_name=None):
    """Real traversal, with one folder that cannot be listed (list_name) or one entry whose
    type cannot be read (type_name). Patches os.scandir, so os.walk sees it too."""
    import os as _os
    real = _os.scandir

    class Entry:
        def __init__(self, e):
            self._e, self.name, self.path = e, e.name, e.path

        def is_dir(self, follow_symlinks=True):
            if self.name == type_name:
                raise PermissionError(13, "Permission denied", self.path)
            return self._e.is_dir(follow_symlinks=follow_symlinks)

        def is_file(self, follow_symlinks=True):
            return self._e.is_file(follow_symlinks=follow_symlinks)

        def is_symlink(self):
            return self._e.is_symlink()

    class Listing:
        def __init__(self, it):
            self._it = it

        def __iter__(self):
            return self

        def __next__(self):
            return Entry(next(self._it))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()

        def close(self):
            self._it.close()

    def scandir(path="."):
        if list_name and Path(path).name == list_name:
            raise PermissionError(13, "Permission denied", str(path))
        return Listing(real(path))
    monkeypatch.setattr(_os, "scandir", scandir)


def test_an_unreadable_subfolder_is_reported_not_dropped(tmp_path, monkeypatch):
    """A folder that cannot be listed vanished from the search, so the sweep could say NOT
    FOUND for a place it never looked."""
    (tmp_path / "proj" / "locked").mkdir(parents=True)
    (tmp_path / "proj" / "locked" / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    _deny(monkeypatch, list_name="locked")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60)
    assert status.startswith("INCOMPLETE") and "locked" in status, status


def test_a_nested_entry_whose_type_cannot_be_read_is_reported(tmp_path, monkeypatch):
    """Review of 01f12db8 (P1): os.walk catches an is_dir() error on a nested entry itself
    and never calls onerror, so that folder was dropped and the result read clean."""
    (tmp_path / "proj" / "locked").mkdir(parents=True)
    (tmp_path / "proj" / "locked" / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    _deny(monkeypatch, type_name="locked")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60)
    assert status.startswith("INCOMPLETE") and "locked" in status, status


def test_one_slow_final_read_past_the_budget_is_incomplete(tmp_path):
    """Review of 01f12db8 (P1): the budget was checked only before each read, so a single
    slow last read finished past the budget and the sweep still returned clean."""
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / ".env").write_text("XAI_API_KEY=abcdefghij\n")
    clock = FakeClock()
    real_read = Path.read_text

    def slow(self, *a, **k):
        clock.now += 100
        return real_read(self, *a, **k)
    Path.read_text = slow
    try:
        hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60, clock=clock)
    finally:
        Path.read_text = real_read
    assert status.startswith("INCOMPLETE") and "budget" in status, status


def _slow_listing_of(monkeypatch, clock, path, seconds):
    """Listing `path` (and only it) costs `seconds` of clock time."""
    import os as _os
    real = _os.scandir

    def scandir(p="."):
        if Path(p) == Path(path):
            clock.now += seconds
        return real(p)
    monkeypatch.setattr(_os, "scandir", scandir)


@pytest.mark.parametrize("which", ["final-folder", "home"])
def test_one_slow_listing_past_the_budget_is_incomplete(tmp_path, monkeypatch, capsys, which):
    """Review of d689b629 (P1): a slow LAST folder listing, or a slow listing of the home folder
    itself, ran past the budget and the sweep still returned clean, so the CLI could exit 0."""
    # Nothing is left queued after the slow listing, so only an overrun check can catch it.
    if which == "final-folder":
        (tmp_path / "proj").mkdir()
    slow = tmp_path / "proj" if which == "final-folder" else tmp_path
    clock = FakeClock()
    _slow_listing_of(monkeypatch, clock, slow, 70)
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60, clock=clock)
    assert status.startswith("INCOMPLETE") and "overrun" in status, status
    clock.now = 0.0
    monkeypatch.setattr(fc, "SOURCES", [("env files", lambda spec: fc.src_env_files(
        spec, tmp_path, budget=60, clock=clock))])
    assert fc.main(["xai"]) == 2
    capsys.readouterr()


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "0", "-1"])
def test_a_budget_that_is_not_a_finite_positive_number_is_refused(tmp_path, bad):
    """Review of 01f12db8 (P2): --env-budget nan made every 'elapsed > budget' false, which
    switched the time guard off."""
    with pytest.raises(ValueError):
        fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=float(bad))
    with pytest.raises(SystemExit) as exit_info:
        fc.main(["xai", "--env-budget", bad])
    assert exit_info.value.code == 2


def test_every_place_not_searched_is_named_in_full(tmp_path, monkeypatch):
    """Review of 01f12db8 (P1): the report showed 12 folders and '(+1 more)', and 6 cloud
    files and '(+1 more)', so the only record of what was skipped lost names."""
    names = [f"dir{i:02d}" for i in range(13)]
    for n in names:
        (tmp_path / n).mkdir()
    clock = FakeClock()
    _costly_listing(monkeypatch, clock, 10.0)
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=5, clock=clock)
    missing = [n for n in names if n not in status]
    assert missing == [], f"not named: {missing}"
    monkeypatch.undo()
    (tmp_path / "cloud").mkdir()
    cloud = [tmp_path / "cloud" / f"{i}.env" for i in range(7)]
    for c in cloud:
        c.write_text("XAI_API_KEY=abcdefghij\n")
    hits, status = fc.src_env_files(fc.SERVICES["xai"], tmp_path, budget=60,
                                    is_cloud_only=lambda p: p in cloud)
    missing = [str(c) for c in cloud if str(c) not in status]
    assert missing == [], f"not named: {missing}"


def test_an_unlistable_home_is_incomplete_not_clean(tmp_path):
    missing = tmp_path / "does-not-exist"
    files, unsearched = fc.env_files_budgeted(missing, budget=60)
    assert files == [] and unsearched and str(missing) in unsearched[0]
    hits, status = fc.src_env_files(fc.SERVICES["xai"], missing, budget=60)
    assert status.startswith("INCOMPLETE"), status
