"""Print OpenRouter account usage in USD (number only). Never prints the key."""
import json
import sys
import urllib.request

sys.path.insert(0, "/Users/phillmcgurk/.claude/skills/pr-release-gate/scripts")
from independent_review import resolve_secret  # noqa: E402

key = resolve_secret("OPENROUTER_API_KEY")
if not key:
    sys.exit("OPENROUTER_API_KEY unresolved")
req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                             headers={"Authorization": f"Bearer {key}"})
data = json.load(urllib.request.urlopen(req, timeout=30))["data"]
print(f"{float(data['usage']):.4f}")
