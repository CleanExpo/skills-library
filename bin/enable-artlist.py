import json, shutil, sys
p = sys.argv[1]
shutil.copy(p, p + ".bak-artlist")
d = json.load(open(p))
L = list(d.get("projects", {}).values()) + [d]
n = sum(sum("rtlist" in x for x in v.get("disabledMcpServers", [])) for v in L)
for v in L:
    if "disabledMcpServers" in v:
        v["disabledMcpServers"] = [x for x in v["disabledMcpServers"] if "rtlist" not in x]
json.dump(d, open(p, "w"), indent=2)
print("Artlist switched back on in", n, "places")
