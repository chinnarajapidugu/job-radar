# Job Radar

Daily job collector for Raja's search. Runs in **GitHub Actions** (free, no laptop needed) every day
around 13:17 Berlin time, and on demand via *Actions → Job Radar → Run workflow*.

**Sources:** the Bundesagentur für Arbeit job board API (free, includes many Mittelstand and
partner-board postings) and Indeed (via `python-jobspy`). LinkedIn stays in the Claude digest
(Apify), because LinkedIn blocks free scrapers.

**What happens in code (free):** last-5-days filter, Germany only, drops senior/lead, Werkstudent,
Praktikum, finance/controlling, sales, developer/technician roles and staffing agencies, merges
duplicates across sources, fetches full descriptions, flags German C1+, 5+ years and people
leadership, ranks by a keyword score against the profile, and keeps the best 50.

**Output:** `out/latest.json` (+ dated copies for 14 days). Each candidate has `new_today`, so the
digest reads full descriptions only for postings it has not seen before. `watchlist_hits` lists any
relevant posting at a company in `watchlist.txt`.

**Health:** every run writes `out/health.json` (`ok` / `degraded` / `broken` + the problems found: too few rows from a
source, failed searches, missing descriptions, requirements not found). A `broken` run fails the workflow, so GitHub
e-mails the owner. Scheduled slots 06:17, 09:41, 12:11 and 13:47 Berlin (GitHub often starts schedules hours late); every slot after the first successful run of the day is skipped.

**Descriptions** are trimmed by section: the requirements part ("Ihr Profil") is always kept in full, then tasks,
intro and a short contact block; benefits and company boilerplate are dropped (`requirements_found` says whether a
requirements section was recognised).

**Flags** (regex hints, verify in the text): `german_level` (c1 / very_good / good), `years_required` (digits, number
words, "mehrjährige" = 3, "langjährige" = 5), `leadership`, `junior`, `nrw`, `off_profile_title`, `domain_gap`
(banking / insurance / pharma / retail employers - kept but ranked lower).

**Used by:** the Claude scheduled tasks *Daily Job Digest* and *Pipeline Health Check*, which download
`job_radar/out/latest.json` / `health.json` from this public repo (no login needed - that is why this repo is public;
it contains no personal data or secrets).

Edit `watchlist.txt` to add companies (one per line). Tests: `cd job_radar && python -m pytest -q tests`.
