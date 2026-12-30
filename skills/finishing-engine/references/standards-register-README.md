# Standards register v0

`standards-register-v0.json` lists every source the Finishing Engine question bank may cite: IICRC, building codes, electrical, plumbing, HVAC, indoor air quality, WHS, and CARSI's own material. There are 34 entries.

**Sources.** We pull only from known published sources (Phill, 17/12/2026). Each entry gives a citation, an edition and a link, taken from one of three places:
- the publisher's own page;
- an existing RestoreAssist citation (`cited_in_restoreassist`, as file:line);
- CARSI's own files.

Nothing is copied from paid texts, and no clause content is invented.

**Licensing.** Standards Australia, Standards New Zealand, ISO and IICRC texts are paid and licensed. For these, cite clause numbers only. The licensed copies stay on Phill's server. Government codes and legislation (NCC, NZ Building Code, Safe Work Australia, WorkSafe NZ) are free to read.

**`edition_status` values:**
- `VERIFIED`: confirmed on the publisher's page on the date in `verified_on`.
- `CODE-RECORDED`: as RestoreAssist's code records it. Not rechecked today.
- `FOUNDER-RULED`: set by Phill. S500 is AS-IICRC S500:2025.
- `UNVERIFIED`: confirm it before a question cites it.
- `PLACEHOLDER`: CARSI course material and the CARSI WHS manual. Load these from CARSI's own files.

**Check.** Run `python3 ../scripts/check_register.py`. Exit 0 means the register is valid. Add `--self-test` to prove the check rejects broken registers.
