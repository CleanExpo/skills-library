#!/usr/bin/env python3
"""Merge ops/lessons-staging.jsonl into SHARED-KNOWLEDGE.md (AUTO LESSONS block), dedupe, cap 40. Grok Bot 2026-10-26."""
import json, os, re, time, shutil, fcntl
OPS="/Volumes/Mini Mini 2T Storage/ops"; SK=OPS+"/SHARED-KNOWLEDGE.md"; ST=OPS+"/lessons-staging.jsonl"
A,Z="<!-- AUTO-LESSONS:START -->","<!-- AUTO-LESSONS:END -->"; CAP=40
def norm(s): return re.sub(r"[^a-z0-9 ]","",s.lower()).strip()
if not os.path.isfile(ST) or os.path.getsize(ST)==0: raise SystemExit(0)
lk=open(OPS+"/.sot-compact.lock","w"); fcntl.flock(lk,fcntl.LOCK_EX)
new=[json.loads(l) for l in open(ST) if l.strip()]
sk=open(SK,encoding="utf-8").read()
if A not in sk: sk=sk.rstrip()+"\n\n## AUTO LESSONS (merged from every machine/agent by sot_compact.py; newest first, max %d)\n%s\n%s\n"%(CAP,A,Z)
pre,rest=sk.split(A,1); body,post=rest.split(Z,1)
old=[l for l in body.strip().splitlines() if l.startswith("- ")]
seen=set(norm(re.sub(r"^- \[[^\]]*\] ","",l)) for l in old)
seen|=set(norm(l) for l in pre.splitlines())
add=[]
for r in new:
    if r["lesson"].endswith("\u2026"): continue
    k=norm(r["lesson"])
    if k and k not in seen: seen.add(k); add.append("- [%s %s/%s] %s"%(r["ts"][:10],r["machine"],r["tool"],r["lesson"]))
lines=(add[::-1]+old)[:CAP]
open(SK+".tmp","w",encoding="utf-8").write(pre+A+"\n"+"\n".join(lines)+"\n"+Z+post); os.replace(SK+".tmp",SK)
shutil.move(ST, OPS+"/.lessons-merged/%s.jsonl"%time.strftime("%Y%m%d-%H%M%S")) if os.makedirs(OPS+"/.lessons-merged",exist_ok=True) is None else None
print("merged",len(add),"of",len(new))
