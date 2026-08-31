#!/usr/bin/env python3
"""Proves backend_base() cannot be pointed at an unapproved host.

get_token() POSTs {"password": TAO_PASSWORD} to <backend_base()>/api/login.
Before this guard, PICEO_BACKEND_URL was read straight from the environment,
so one env var sent the account password in cleartext to any host.

Every test asserts on backend_base()'s RETURN VALUE, never on a log line the
code under test writes itself -- a test that reads its own subject's log is
vacuous. Run: python hooks/phone/test_backend_allowlist.py
"""
import importlib
import os
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).parent))

PASS, FAIL = [], []


def check(name, got, want):
    if got == want:
        PASS.append(name)
        print("PASS  %s" % name)
    else:
        FAIL.append(name)
        print("FAIL  %s\n        got  %r\n        want %r" % (name, got, want))


def base_with(env_value):
    if env_value is None:
        os.environ.pop("PICEO_BACKEND_URL", None)
    else:
        os.environ["PICEO_BACKEND_URL"] = env_value
    mod = importlib.import_module("_common")
    importlib.reload(mod)
    return mod.backend_base(), mod.DEFAULT_BACKEND.rstrip("/")


# --- the attacks the guard exists to stop -------------------------------
attacker, default = base_with("https://evil.example.com")
check("t1_attacker_https_host_rejected", attacker, default)

attacker, default = base_with("http://evil.example.com")
check("t2_attacker_http_host_rejected", attacker, default)

attacker, default = base_with("http://pi-dev-ops-production.up.railway.app")
check("t3_right_host_wrong_scheme_rejected", attacker, default)

attacker, default = base_with("https://pi-dev-ops-production.up.railway.app.evil.com")
check("t4_suffix_lookalike_rejected", attacker, default)

attacker, default = base_with("https://evil.com/pi-dev-ops-production.up.railway.app")
check("t5_host_in_path_rejected", attacker, default)

attacker, default = base_with("not a url at all")
check("t6_garbage_rejected", attacker, default)

attacker, default = base_with("")
check("t7_empty_rejected", attacker, default)

# --- the traffic the guard must NOT break -------------------------------
ok, default = base_with(None)
check("t8_unset_uses_default", ok, default)

ok, default = base_with("https://pi-dev-ops-production.up.railway.app")
check("t9_approved_host_allowed", ok, "https://pi-dev-ops-production.up.railway.app")

ok, default = base_with("https://pi-dev-ops-production.up.railway.app/")
check("t10_trailing_slash_stripped", ok, "https://pi-dev-ops-production.up.railway.app")

# --- loopback is NOT free passage --------------------------------------
# t11/t12 used to assert that ANY loopback port was allowed. That is the defect:
# get_token() POSTs TAO_PASSWORD to <base>/api/login, and any local process can
# bind any free port, so "localhost" was 65535 credential sinks, not a trust
# boundary. Local dev still works -- it now has to say so out loud.
def base_with_optin(env_value, optin):
    if optin is None:
        os.environ.pop("PICEO_ALLOW_LOCAL_BACKEND", None)
    else:
        os.environ["PICEO_ALLOW_LOCAL_BACKEND"] = optin
    return base_with(env_value)


got, default = base_with_optin("http://localhost:8080", None)
check("t11_loopback_rejected_without_optin", got, default)

got, default = base_with_optin("http://127.0.0.1:3000", None)
check("t12_loopback_ip_rejected_without_optin", got, default)

got, default = base_with_optin("http://127.0.0.1:9999/evil", None)
check("t13_attacker_loopback_port_rejected", got, default)

got, default = base_with_optin("http://localhost:8080", "1")
check("t14_loopback_allowed_with_optin", got, "http://localhost:8080")

# The opt-in is for LOCAL dev only. It must not become a general bypass.
got, default = base_with_optin("https://evil.example.com", "1")
check("t15_optin_does_not_unlock_remote", got, default)

# A hostname that merely starts with a loopback literal is not loopback.
got, default = base_with_optin("http://127.0.0.1.evil.com/x", "1")
check("t16_loopback_lookalike_rejected", got, default)

os.environ.pop("PICEO_ALLOW_LOCAL_BACKEND", None)
os.environ.pop("PICEO_BACKEND_URL", None)
print("\n%d/%d passed" % (len(PASS), len(PASS) + len(FAIL)))
sys.exit(1 if FAIL else 0)
