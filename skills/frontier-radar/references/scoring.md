# Scoring a release (0-100)

Score what the release would do for one of the named systems in `sources.json`, not how
exciting it is. Read `learned.md` first; Phill's corrections move the weights below.

| Part | Points | Ask |
|---|---|---|
| Fit | 0-35 | Does it solve a problem a named system has today (open gap, audit finding, founder request)? Name the system and the gap. |
| Gain | 0-25 | Quality, speed or cost change you can state in numbers from the vendor's page (benchmark, price, limit). No number, no more than 10. |
| Readiness | 0-15 | GA or public beta with docs and pricing = 15; preview with access form = 5; announcement only = 0. |
| Effort | 0-15 | S (hours, a config or prompt change) = 15; M (a PR) = 8; L (a project) = 3. |
| Fit with the rules | 0-10 | Works on subscription accounts or the client's own key, no new direct cost to Phill, no vendor the routing order bans = 10. Otherwise 0, and say why. |

Bands: 70+ propose and consider for the digest; 40-69 record, no message; under 40 record
as dropped with one line why.

A score of 60+ must cite the vendor's own page. A model release must state the model id
exactly as the vendor writes it, and whether it is available to Phill's accounts today.
