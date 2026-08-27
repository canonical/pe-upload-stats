# pe-upload-stats

Package **upload activity statistics** for the members of the
[Canonical Partner Engineering](https://launchpad.net/~canonical-partner-eng)
Launchpad team (or any team you point it at).

For every team member the script measures two things:

1. **Sponsored BY others** — how often the member needed a sponsor to get an
   upload into Ubuntu (they were the *sponsoree*).
2. **Acted AS sponsor** — how often the member sponsored an upload for someone
   else (they were the *sponsor*).

Every activity carries its **date**, so the tool can report the current status
*and* look back in time — as of a given day, for a specific quarter, or as a
rolling comparison of the last four quarters.

---

## How it works

The tool runs in two phases:

- **GATHERING phase** — fetches the team roster from Launchpad and collects each
  member's upload activity, then writes a timestamped **details CSV**.
- **REPORTING phase** — computes and prints statistics from that CSV (or from
  the data just gathered in memory).

Data is gathered from **Launchpad** by default
(`~user/+uploaded-packages`, reading each upload's *Uploaded by:* /
*Sponsored by:* fields). A **UDD** sponsorship-miner backend
(`--source udd`) is available as an alternative.

```
                          ┌───────────────────────────────────────────────┐
                          │                pe_upload_stats.py              │
                          └───────────────────────────────────────────────┘
                                              │
                 ┌────────────────────────────┴───────────────────────────┐
                 │                                                         │
        ┌────────▼─────────┐                                     ┌─────────▼────────┐
        │  GATHERING PHASE │   (skipped for pure reporting)      │  REPORTING PHASE │
        └────────┬─────────┘                                     └─────────┬────────┘
                 │                                                         │
   ┌─────────────▼──────────────┐                            ┌─────────────▼──────────────┐
   │ 1. Launchpad: team members │                            │ Load records:              │
   │    of ~canonical-partner-  │                            │  • in-memory (from a scan  │
   │    eng                     │                            │    just performed), or     │
   └─────────────┬──────────────┘                            │  • --csv FILE, or          │
                 │                                            │  • latest local details CSV│
   ┌─────────────▼──────────────┐                            └─────────────┬──────────────┘
   │ 2. Per member: fetch       │                                          │
   │    ~user/+uploaded-packages│                            ┌─────────────▼──────────────┐
   │    (Launchpad)  ── or ──    │                            │ Filter by date / quarter    │
   │    UDD sponsorship miner   │                            │  • today (default)          │
   └─────────────┬──────────────┘                            │  • -r=YYYYMMDD (historical) │
                 │                                            │  • -r=YYYYQx  (one quarter) │
   ┌─────────────▼──────────────┐                            │  • --lastyear (4 quarters)  │
   │ 3. Per upload: read        │                            └─────────────┬──────────────┘
   │    "Uploaded by / Sponsored│                                          │
   │    by" → classify as       │                            ┌─────────────▼──────────────┐
   │    sponsoree / sponsor     │                            │ Aggregate & render:         │
   └─────────────┬──────────────┘                            │  • summary table            │
                 │                                            │  • per-member breakdown     │
   ┌─────────────▼──────────────┐        writes              │  • overall metrics          │
   │ 4. Write details CSV       │──────────────────────────► │  • text/JSON report files   │
   │  pe-upload-stats-details_  │                            └─────────────────────────────┘
   │  <timestamp>.csv           │
   └────────────────────────────┘

   Test mode (-t/--test): the GATHERING phase sources its data from the latest
   local details CSV instead of querying the network.
```

---

## Requirements

- Python 3
- [`launchpadlib`](https://launchpad.net/launchpadlib)

```bash
pip install -r requirements.txt
```

For authenticated gathering you need a Launchpad account. The first run stores an
OAuth token under `~/.cache/pe-upload-stats/credentials-<user>.txt`
(a token cached by the sibling `pe-ppa-package-stats` tool is reused if present).
Anonymous gathering (`--anonymous`) works too.

---

## Quick start

```bash
# Gather fresh data as Launchpad user "fheimes" and report today's status
./pe_upload_stats.py fheimes

# Same, but query Launchpad anonymously
./pe_upload_stats.py --anonymous

# Report from the most recent local CSV (no gathering, no credentials needed)
./pe_upload_stats.py -r
```

---

## Phases & when gathering happens

A gathering (scan) phase runs **by default**. It is skipped only for *pure
reporting*:

| Situation                                             | Gather? | Report? |
| ----------------------------------------------------- | :-----: | :-----: |
| `fheimes` / `--anonymous` (default)                   |   ✅    |   ✅    |
| `fheimes -a`                                          |   ✅    |   ✅    |
| `fheimes -s`                                          |   ✅    |   ❌    |
| `fheimes -r=2026Q1` / `fheimes --lastyear`            |   ✅    |   ✅    |
| `-r` / `--lastyear` **without** credentials           |   ❌    |   ✅    |
| `-r=... --csv FILE`                                   |   ❌    |   ✅    |
| `-t` / `--test` (any report)                          | ✅*     |   ✅    |
| default with no credentials / `-t` / `--csv`          |   —     |   —     ← errors, asks for `LP_USER` or `--anonymous` |

\* In test mode the gathering phase sources from the latest **local** CSV rather
than the network.

When both a scan and a report run in the same invocation (`-a`, or `-s -r`, or
the default), the report is computed from the **freshly gathered in-memory
data** — it is not re-read from disk.

---

## Reporting modes (`-r` / `--report`)

| Value          | Meaning                                                        | Example            |
| -------------- | -------------------------------------------------------------- | ------------------ |
| *(omitted)*    | status as of today                                             | `-r`               |
| `YYYYMMDD`     | historical **cumulative** status as of that date               | `-r=20260101`      |
| `YYYYQx`       | activity **within that quarter only** (not cumulative)         | `-r=2026Q1`        |
| `lastyear`     | comparison of the last 4 consecutive quarters (= `--lastyear`) | `-r=lastyear`      |

`--lastyear` dynamically resolves the four most recently completed quarters
relative to today.

---

## Output files

Written to `--outdir` (default: current directory) unless `--no-files` is given.

| File                                              | When                         |
| ------------------------------------------------- | ---------------------------- |
| `pe-upload-stats-details_<timestamp>.csv`       | after a gathering phase      |
| `pe-upload-stats-report_<date>.txt`             | point-in-time / historical   |
| `pe-upload-stats-details_<YYYYQx>.csv`          | per-quarter reports          |
| `pe-upload-stats-report_<YYYYQx>.txt`           | per-quarter reports          |
| `pe-upload-stats-report_lastyear.txt`           | `--lastyear` comparison      |

`<timestamp>` has the form `YYYYMMDD_HH:MM:SS`.

> Note: per-quarter detail files are named `..._YYYYQx.csv` on purpose so they
> are never mistaken for a full scan when the tool auto-selects the latest CSV.

---

## Command-line options

| Option                     | Description                                                                  |
| -------------------------- | ---------------------------------------------------------------------------- |
| `LP_USER`                  | Launchpad user to authenticate as for gathering                              |
| `--anonymous`              | query Launchpad anonymously (no `LP_USER`)                                    |
| `--team TEAM`              | Launchpad team to analyze (default: `canonical-partner-eng`)                  |
| `--source {launchpad,udd}` | data source for the gathering phase (default: `launchpad`)                    |
| `-s`, `--scan`             | run the gathering phase only                                                 |
| `-r [WHEN]`, `--report`    | run the reporting phase (`WHEN` = `today`/`YYYYMMDD`/`YYYYQx`/`lastyear`)     |
| `--lastyear`               | report a comparison of the last 4 consecutive quarters                       |
| `-a`, `--all`              | gather, then report                                                          |
| `-t`, `--test`             | gather from the latest local CSV instead of the network                      |
| `-c PATH`, `--csv PATH`    | report on a specific existing details CSV (implies report-only)              |
| `--outdir DIR`             | output directory (default: current dir)                                      |
| `--no-files`               | print only; do not write CSV/TXT files                                       |
| `--json`                   | emit results as JSON to stdout                                               |
| `--workers N`              | concurrent worker threads for queries (default: 10)                          |
| `--credentials-file PATH`  | override the OAuth token cache location                                       |
| `--service-root ROOT`      | Launchpad service root (default: `production`)                               |
| `-h`, `--help`, `-?`       | show help                                                                     |

---

## Examples

```bash
# Gather + report for the whole team, today
./pe_upload_stats.py fheimes

# Gather only (write the details CSV, no report)
./pe_upload_stats.py --anonymous -s

# Historical cumulative status as of 1 Jan 2026 (from the latest local CSV)
./pe_upload_stats.py -r=20260101

# Activity within a single quarter, from a specific CSV
./pe_upload_stats.py -r=2026Q1 --csv pe-upload-stats-details_20260814_09:31:16.csv

# Rolling comparison of the last four quarters
./pe_upload_stats.py --lastyear --csv pe-upload-stats-details_20260814_09:31:16.csv

# Machine-readable output
./pe_upload_stats.py --lastyear --json --csv pe-upload-stats-details_20260814_09:31:16.csv
```

### `--lastyear` sample output

```
LAST 4 CONSECUTIVE QUARTERS COMPARISON
======================================

+---------+----------------+---------------+-----------------+-------------+-------------------+------------+-----------------+
| Quarter | Active Members | Total Uploads | Unique Packages | # Uploaders | Sponsoring needed | # Sponsors | Sponsoring done |
+---------+----------------+---------------+-----------------+-------------+-------------------+------------+-----------------+
| 2025Q3  |       9        |       31      |        14       |      8      |         24        |     1      |        7        |
| 2025Q4  |       10       |       39      |        17       |      9      |         36        |     1      |        3        |
| 2026Q1  |       14       |      130      |       107       |     13      |        121        |     1      |        9        |
| 2026Q2  |       11       |      173      |        91       |     10      |        120        |     2      |       53        |
+---------+----------------+---------------+-----------------+-------------+-------------------+------------+-----------------+
| TOTAL   |       21       |      373      |       195       |     20      |        301        |     2      |       72        |
+---------+----------------+---------------+-----------------+-------------+-------------------+------------+-----------------+
```

Column meanings:

- **Active Members** — members with any upload activity in the quarter.
- **Total Uploads** — `Sponsoring needed` + `Sponsoring done`.
- **Unique Packages** — distinct source packages touched in the quarter.
- **# Uploaders** — members who were sponsored by others.
- **Sponsoring needed** — uploads where members were sponsored by others.
- **# Sponsors** — members who acted as sponsor.
- **Sponsoring done** — uploads where members acted as sponsor for others.

---

## CSV schema (`pe-upload-stats-details_*.csv`)

| Column                | Description                                              |
| --------------------- | ------------------------------------------------------- |
| `Member_LP_Name`      | Launchpad username of the team member                   |
| `Member_Display_Name` | member's display name                                   |
| `Role`                | `sponsoree` or `sponsor`                                |
| `Date`                | activity timestamp (`YYYY-MM-DD HH:MM:SS`)              |
| `Sponsor`             | who sponsored the upload                                |
| `Sponsoree`           | who the upload was sponsored for                        |
| `Package`             | source package name                                     |
| `Version`             | package version                                         |
| `Distribution`        | Ubuntu series                                           |
| `Bugs_Fixed`          | bug references (UDD source only)                        |
| `Action`              | action type (UDD source only)                           |

---

## Exit codes

| Code | Meaning                                    |
| ---- | ------------------------------------------ |
| `0`  | success                                    |
| `1`  | nothing could be analyzed                  |
| `2`  | finished, but one or more queries failed   |

---

## Testing

```bash
python3 -m unittest test_pe_upload_stats.py
```

The suite covers argument/phase resolution, date & quarter parsing, CSV
round-tripping and filtering, statistics aggregation, and the report renderers.

---

## License

Licensed under the **GNU General Public License v3.0**. See [LICENSE](LICENSE)
for the full text.

