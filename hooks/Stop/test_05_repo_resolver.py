import importlib.util

spec = importlib.util.spec_from_file_location(
    "cv", r'C:\Users\Disaster Recovery 4\.claude\hooks\Stop\05_claim_verifier.py')
cv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cv)

CL = r'C:\Users\Disaster Recovery 4\.claude'
cases = [
    ("path with SPACES in a real repo",
     r'see `C:\Users\Disaster Recovery 4\.claude\skills\venture\SKILL.md`', CL),
    ("NESTED repo wins over its parent",
     r'see `C:\Users\Disaster Recovery 4\.claude\skills-library\gstack\README.md`', 'gstack'),
    ("archive repo",
     r'see `D:\_archive\2026-08-09\D__Unite-Hub\package.json`', 'D__Unite-Hub'),
    ("POSIX / git-bash form",
     'see `/c/Users/Disaster Recovery 4/.claude/settings.json`', CL),
    ("nonexistent path", r'see `D:\no_such_dir_zz\file.md`', None),
    ("bare filename, no separator", 'see `README.md`', None),
    ("outside any repo", r'see `C:\Windows\System32\drivers\etc\hosts`', None),
    ("a flag in backticks, not a path", 'pass `--ignore-user-config` to it', None),
]

ok = True
for name, text, expect in cases:
    got = cv.repos_named_in(text)
    norm = lambda s: s.replace(chr(47), chr(92)).lower()
    good = (got == []) if expect is None else any(norm(expect) in norm(g) for g in got)
    ok &= good
    shown = (got[0] if got else "(none)")[:50]
    print(f'{name:34} -> {shown:52} {"PASS" if good else "FAIL"}')

print()
print('--- SAFETY: an unrelated path must NOT admit a foreign SHA ---')
wrong = cv.repos_named_in(
    r'commit `383bcf88` see `C:\Users\Disaster Recovery 4\.claude\settings.json`')
a = cv.sha_resolves('383bcf88', wrong)
right = cv.repos_named_in(
    r'commit `383bcf88` in `D:\_archive\2026-08-09\D__Unite-Hub\package.json`')
b = cv.sha_resolves('383bcf88', right)
print(f'  wrong repo named -> resolves={a}   must be False   {"PASS" if not a else "FAIL"}')
print(f'  right repo named -> resolves={b}   must be True    {"PASS" if b else "FAIL"}')
ok &= (not a) and b
print('\nALL EDGE CASES PASS' if ok else '\nFAILURES REMAIN')
