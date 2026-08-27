#!/usr/bin/env python3
"""
pe_upload_stats.py - count package upload activities for Canonical Partner Engineering members.

This script fetches team members of 'canonical-partner-eng' (or a specified Launchpad team)
and gathers their package upload activities, by default directly from Launchpad
(~user/+uploaded-packages, reading each upload's 'Uploaded by:' / 'Sponsored by:' fields),
or alternatively from the UDD sponsorship miner (--source udd). It reports:
  1) how often members were sponsored BY others (they needed a sponsor), and
  2) how often members acted AS sponsor for others (they sponsored someone).

Gathered activity records are stored in a timestamped local CSV details file first,
and statistics are generated from there.

Phases:
  - GATHERING phase: query Launchpad/UDD and write a timestamped details CSV.
    Runs by default. Skipped only when reporting on an explicit --csv file, or
    when a report is requested without credentials. With -t/--test the gathering
    phase reuses the latest local CSV instead of querying the network.
  - REPORTING phase: compute and print statistics from the gathered/loaded data.

Reporting options (-r / --report):
  - omitted or 'today' : status as of today
  - YYYYMMDD           : historical status as of that date (e.g. -r=20260101)
  - YYYYQx             : activity within a single quarter only (e.g. -r=2026Q1)
  - lastyear           : shortcut equivalent to --lastyear (last 4 quarters)
  --lastyear           : comparison of the last 4 consecutive quarters

Examples:
  ./pe_upload_stats.py fheimes                 # gather (as fheimes) + report today
  ./pe_upload_stats.py --anonymous -a          # gather anonymously + report
  ./pe_upload_stats.py --anonymous -s          # gather only
  ./pe_upload_stats.py -r                       # report today from the latest local CSV
  ./pe_upload_stats.py -r=20260101              # historical report as of 2026-01-01
  ./pe_upload_stats.py -r=2026Q1                # activity within quarter 2026 Q1 only
  ./pe_upload_stats.py --lastyear               # last 4 consecutive quarters comparison
  ./pe_upload_stats.py -r=2026Q2 --csv FILE.csv # report on a specific existing CSV file
  ./pe_upload_stats.py -t -r                    # test mode: report using latest local CSV
  ./pe_upload_stats.py fheimes --lastyear       # gather (as fheimes) + last 4 quarters

Exit status: 0 = success, 1 = nothing could be analyzed, 2 = finished with partial query failures.
Requires: python3 and launchpadlib (pip install -r requirements.txt)
"""
import argparse
import concurrent.futures
import csv
from datetime import datetime
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

try:
    from launchpadlib.launchpad import Launchpad
    from launchpadlib.credentials import Credentials
except ImportError as _exc:  # pragma: no cover
    raise SystemExit(
        "ERROR: launchpadlib is not installed. "
        "Install it with:  pip install launchpadlib"
    ) from _exc

APP_NAME = "pe-upload-stats"
TOOL_VERSION = "0.1"
DEFAULT_TEAM = "canonical-partner-eng"
CSV_DETAILS_NAME = "pe-upload-stats-details_{timestamp}.csv"

EXIT_OK = 0
EXIT_NO_RESULTS = 1
EXIT_PARTIAL = 2

# Force IPv4 socket resolution if IPv6 is unreachable in the environment
_old_getaddrinfo = socket.getaddrinfo


def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _old_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)


def force_ipv4():
    """Configure socket to force IPv4 resolution."""
    socket.getaddrinfo = _ipv4_getaddrinfo


def get_details_csv_filename(now=None):
    """Return the full-scan CSV details filename with timestamp YYYYMMDD_HH:MM:SS."""
    if now is None:
        now = datetime.now()
    ts = now.strftime("%Y%m%d_%H:%M:%S")
    return CSV_DETAILS_NAME.format(timestamp=ts)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
def parse_args(argv):
    """Parse command-line arguments in *argv* and return namespace."""
    p = argparse.ArgumentParser(
        prog="pe_upload_stats.py",
        add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__,
    )
    p.add_argument("-h", "--help", "-?", action="help",
                   help="show this help message and exit")
    p.add_argument("--version", action="version",
                   version=f"%(prog)s {TOOL_VERSION}",
                   help="show the tool version and exit")
    p.add_argument("lp_user", nargs="?", metavar="LP_USER",
                   help="Launchpad user to authenticate as for the gathering phase. "
                        "Omit only together with --anonymous, or when doing pure "
                        "reporting (-t/--test, --csv, or -r without credentials).")
    p.add_argument("--team", default=DEFAULT_TEAM, metavar="TEAM",
                   help=f"Launchpad team name to analyze (default: {DEFAULT_TEAM})")
    p.add_argument("--source", choices=["launchpad", "udd"], default="launchpad",
                   help="data source for the gathering phase: 'launchpad' (default) or 'udd'")
    p.add_argument("-c", "--csv", metavar="PATH",
                   help="report on a specific existing CSV details file (implies report-only; "
                        "no gathering phase)")
    p.add_argument("--anonymous", action="store_true",
                   help="query Launchpad anonymously (no LP_USER)")
    p.add_argument("--outdir", default=".", metavar="DIR",
                   help="directory for output files (default: current dir)")
    p.add_argument("--no-files", action="store_true",
                   help="only print results; do not write csv/txt files")
    p.add_argument("--json", action="store_true",
                   help="print results as a JSON document to stdout")
    p.add_argument("-s", "-S", "--scan", action="store_true",
                   help="run the gathering phase only (query Launchpad/UDD and write the details CSV)")
    p.add_argument("-r", "-R", "--report", nargs="?", const="today", metavar="WHEN",
                   help="run the reporting phase. WHEN may be omitted/'today' (status as of "
                        "today), YYYYMMDD (historical status, e.g. -r=20260101), YYYYQx "
                        "(activity within one quarter, e.g. -r=2026Q1), or 'lastyear' "
                        "(last 4 quarters, same as --lastyear)")
    p.add_argument("--lastyear", "--last-year", action="store_true",
                   help="report a comparison of the last 4 consecutive quarters")
    p.add_argument("-a", "-A", "--all", action="store_true",
                   help="run gathering phase followed by reporting phase")
    p.add_argument("-t", "--test", action="store_true",
                   help="test mode: gather from the latest local CSV instead of querying Launchpad/UDD")
    p.add_argument("--credentials-file", metavar="PATH",
                   help="where to cache/load OAuth token (default: "
                        "~/.cache/pe-upload-stats/credentials-<user>.txt)")
    p.add_argument("--service-root", default="production", metavar="ROOT",
                   help="Launchpad service root (default: production)")
    p.add_argument("--workers", type=int, default=10, metavar="N",
                   help="number of concurrent worker threads for queries (default: 10)")

    args = p.parse_args(argv)

    # Allow selecting the last-4-quarters mode via -r=lastyear as well.
    if args.report and str(args.report).lower() in ("lastyear", "last-year"):
        args.lastyear = True
        args.report = None

    if args.anonymous and args.lp_user:
        p.error("LP_USER and --anonymous are mutually exclusive")

    has_creds = bool(args.lp_user or args.anonymous)
    report_requested = (args.report is not None) or args.lastyear

    # Resolve which phases to run.
    #
    # A gathering (scan) phase runs by default; it is only skipped for pure
    # reporting: when reporting on an explicit --csv file, or when a report is
    # requested without credentials to gather with. Test mode (-t/--test) still
    # runs the gathering phase, but sources it from the latest local CSV instead
    # of querying Launchpad/UDD.
    if args.csv:
        # Report on a specific existing CSV file; never gather.
        run_scan, run_report = False, True
    elif args.test:
        # Gather from the latest local CSV (no network); report unless scan-only.
        run_scan = True
        run_report = report_requested or not args.scan
    elif args.scan and not (report_requested or args.all):
        # Explicit scan-only.
        run_scan, run_report = True, False
    elif report_requested and not args.scan and not args.all and not has_creds:
        # Report-only from the latest local CSV (no credentials to gather with).
        run_scan, run_report = False, True
    else:
        # Default, --all, or a report requested together with credentials:
        # gather fresh data, then report.
        run_scan, run_report = True, True

    # A real network gather (not test mode, not from an existing CSV) needs
    # Launchpad credentials.
    if run_scan and not args.test and not args.csv and not has_creds:
        p.error("provide LP_USER (a Launchpad username) or use --anonymous")

    args.run_scan = run_scan
    args.run_report = run_report

    return args


# ---------------------------------------------------------------------------
# Launchpad Login
# ---------------------------------------------------------------------------
def _cache_base():
    """Return (creating if needed) base cache directory."""
    base = os.path.expanduser("~/.cache/pe-upload-stats")
    os.makedirs(base, exist_ok=True)
    return base


def login(args):
    """Log in to Launchpad and return an API handle."""
    if args.anonymous:
        sys.stderr.write("Logging in anonymously to Launchpad...\n")
        return Launchpad.login_anonymously(
            APP_NAME, service_root=args.service_root,
            launchpadlib_dir=_cache_base(), version="devel"
        )

    # Primary credential path and fallback path from pe-ppa-package-stats
    cred_path = args.credentials_file or os.path.join(
        _cache_base(), f"credentials-{args.lp_user}.txt"
    )
    fallback_path = os.path.expanduser(
        f"~/.cache/pe-ppa-package-stats/credentials-{args.lp_user}.txt"
    )

    if not os.path.exists(cred_path) and os.path.exists(fallback_path):
        sys.stderr.write(f"Using credentials found in pe-ppa-package-stats cache: {fallback_path}\n")
        cred_path = fallback_path

    if os.path.exists(cred_path):
        sys.stderr.write(f"Using cached Launchpad credentials: {cred_path}\n")
        creds = Credentials.load_from_path(cred_path)
    else:
        creds = Credentials(f"{APP_NAME} ({args.lp_user})")
        url = creds.get_request_token(web_root=args.service_root)
        sys.stderr.write(
            "\n=== Launchpad authorization required ===\n"
            f"1. Log in to launchpad.net as '{args.lp_user}'.\n"
            "2. Open this URL in your browser and click 'Authorize':\n\n"
            f"   {url}\n\n"
            "3. Waiting for browser authorization...\n"
        )
        authorized = False
        for _ in range(60):
            try:
                creds.exchange_request_token_for_access_token(web_root=args.service_root)
                authorized = True
                break
            except Exception:
                time.sleep(2)

        if not authorized:
            sys.exit("\nERROR: Launchpad authorization timed out. Please run again and approve the URL.")

        os.makedirs(os.path.dirname(cred_path), exist_ok=True)
        creds.save_to_path(cred_path)
        os.chmod(cred_path, 0o600)
        sys.stderr.write(f"Saved credentials to {cred_path} (chmod 600)\n")

    cache = os.path.join(_cache_base(), "http-cache")
    lp = Launchpad(creds, None, None, service_root=args.service_root,
                   version="devel", cache=cache)
    try:
        who = lp.me.name
        sys.stderr.write(f"Authenticated as '{who}'.\n")
    except Exception as exc:
        sys.stderr.write(f"WARNING: could not verify identity: {exc}\n")
    return lp


# ---------------------------------------------------------------------------
# Team Members Fetching
# ---------------------------------------------------------------------------
def get_team_members(lp, team_name=DEFAULT_TEAM):
    """Fetch members of the specified Launchpad team.

    Returns a list of dicts:
      [{"lp_name": str, "display_name": str, "emails": set()}]
    """
    sys.stderr.write(f"Fetching members for Launchpad team '~{team_name}'...\n")
    try:
        team = lp.people[team_name]
        if not team:
            sys.exit(f"ERROR: Launchpad team '~{team_name}' not found.")
        members_obj = team.members
    except Exception as exc:
        sys.exit(f"ERROR: failed to fetch members for team '~{team_name}': {exc}")

    member_list = []
    for m in members_obj:
        lp_name = getattr(m, "name", "").strip()
        disp_name = getattr(m, "display_name", "").strip() or lp_name
        emails = {f"{lp_name}@canonical.com"}

        try:
            pref = getattr(m, "preferred_email_address", None)
            if pref and getattr(pref, "email", None):
                emails.add(pref.email.strip().lower())
        except Exception:
            pass

        parts = [p.lower() for p in re.findall(r"\w+", disp_name)]
        if len(parts) >= 2:
            emails.add(f"{parts[0]}.{parts[-1]}@canonical.com")
            emails.add(f"{'.'.join(parts)}@canonical.com")

        member_list.append({
            "lp_name": lp_name,
            "display_name": disp_name,
            "emails": emails,
        })

    sys.stderr.write(f"Found {len(member_list)} members in '~{team_name}'.\n")
    return member_list


# ---------------------------------------------------------------------------
# Data Fetching Engine: Launchpad (+uploaded-packages)
# ---------------------------------------------------------------------------
def fetch_lp_uploaded_packages(lp_name):
    """Fetch all package uploads listed on https://launchpad.net/~<lp_name>/+uploaded-packages.

    Returns a list of dicts:
      [{"package": str, "series": str, "version": str, "href": str, "datetime": str}]
    """
    batch_start = 0
    uploads = []
    while True:
        url = f"https://launchpad.net/~{lp_name}/+uploaded-packages?memo={batch_start}&start={batch_start}"
        req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            sys.stderr.write(f"WARNING: failed to fetch +uploaded-packages for ~{lp_name}: {exc}\n")
            break

        table_m = re.search(r'<table[^>]*class="[^"]*listing[^"]*"[^>]*>(.*?)</table>', html, re.DOTALL)
        if not table_m:
            table_m = re.search(r"<table[^>]*>(.*?)</table>", html, re.DOTALL)
        if not table_m:
            break

        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", table_m.group(1), re.DOTALL)
        page_count = 0
        for r in rows[1:]:
            cols = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.DOTALL)
            if len(cols) >= 4:
                pkg_m = re.search(r"<a[^>]*>(.*?)</a>", cols[0])
                ser_m = re.search(r"<a[^>]*>(.*?)</a>", cols[1])
                ver_m = re.search(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', cols[2])
                dt_m = re.search(r'<time[^>]*title="([^"]+)"', cols[3])
                if not dt_m:
                    dt_m = re.search(r"<time[^>]*>(.*?)</time>", cols[3])

                if pkg_m and ver_m:
                    pkg_name = pkg_m.group(1).strip()
                    series_name = ser_m.group(1).strip() if ser_m else ""
                    rel_href = ver_m.group(1).strip()
                    ver_str = ver_m.group(2).strip()
                    dt_str = dt_m.group(1).strip() if dt_m else ""
                    # Clean up UTC suffix if present
                    if dt_str.endswith(" UTC"):
                        dt_str = dt_str[:-4].strip()
                    uploads.append({
                        "package": pkg_name,
                        "series": series_name,
                        "version": ver_str,
                        "href": rel_href,
                        "datetime": dt_str,
                    })
                    page_count += 1

        if page_count == 0:
            break

        memo_m = re.search(r'memo=(\d+)&amp;start=(\d+)">Next', html)
        if memo_m:
            batch_start = int(memo_m.group(1))
        else:
            batch_start += 75

    return uploads


def fetch_lp_upload_details(item):
    """Fetch package release page on Launchpad to determine Sponsored by and Uploaded by."""
    url = f"https://launchpad.net{item['href']}"
    req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", errors="replace")

        sp_m = re.search(r"<dt>Sponsored by:</dt>\s*<dd>(.*?)</dd>", html, re.DOTALL)
        up_m = re.search(r"<dt>Uploaded by:</dt>\s*<dd>(.*?)</dd>", html, re.DOTALL)

        if sp_m:
            item["sponsor"] = " ".join(re.sub(r"<[^>]+>", "", sp_m.group(1)).strip().split())
        else:
            item["sponsor"] = None

        if up_m:
            item["uploader"] = " ".join(re.sub(r"<[^>]+>", "", up_m.group(1)).strip().split())
        else:
            item["uploader"] = item.get("disp_name", "")
    except Exception:
        item["sponsor"] = None
        item["uploader"] = item.get("disp_name", "")
    return item


def scan_team_launchpad(members, workers=10):
    """Scan all team members using Launchpad +uploaded-packages and release pages."""
    sys.stderr.write(f"Scanning upload statistics via Launchpad for {len(members)} team members (workers={workers})...\n")
    force_ipv4()

    # Step 1: Fetch list of uploaded packages for each member
    all_uploads = []
    skipped = []

    def fetch_member(m):
        uploads = fetch_lp_uploaded_packages(m["lp_name"])
        for u in uploads:
            u["lp_name"] = m["lp_name"]
            u["disp_name"] = m["display_name"]
        return m, uploads

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(fetch_member, m): m for m in members}
        for future in concurrent.futures.as_completed(futures):
            m = futures[future]
            try:
                _, uploads = future.result()
                all_uploads.extend(uploads)
                sys.stderr.write(f"  {m['lp_name']:<20} ({m['display_name']}): {len(uploads)} uploads\n")
            except Exception as exc:
                sys.stderr.write(f"ERROR: failed fetching uploads for {m['lp_name']}: {exc}\n")
                skipped.append((m["lp_name"], str(exc)))

    sys.stderr.write(f"Checking upload release details for {len(all_uploads)} packages...\n")

    # Step 2: Fetch release details to check 'Sponsored by:'
    detailed_uploads = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(fetch_lp_upload_details, u): u for u in all_uploads}
        for future in concurrent.futures.as_completed(futures):
            try:
                res = future.result()
                detailed_uploads.append(res)
            except Exception:
                pass

    # Step 3: Build team lookup maps for sponsors
    # Keys are whitespace-normalized + lowercased to match the sponsor strings
    # extracted from Launchpad (which are also whitespace-collapsed).
    name_to_member = {}
    for m in members:
        norm_disp = " ".join(m["display_name"].split()).lower()
        name_to_member[norm_disp] = m
        name_to_member[m["lp_name"].lower()] = m

    records = []
    for u in detailed_uploads:
        lp_name = u["lp_name"]
        disp_name = u["disp_name"]
        pkg = u["package"]
        ver = u["version"]
        dist = u["series"]
        dt = u["datetime"]
        sponsor_name = u["sponsor"]

        if sponsor_name:
            # Member was sponsored by someone
            records.append({
                "Member_LP_Name": lp_name,
                "Member_Display_Name": disp_name,
                "Role": "sponsoree",
                "Date": dt,
                "Sponsor": sponsor_name,
                "Sponsoree": disp_name,
                "Package": pkg,
                "Version": ver,
                "Distribution": dist,
                "Bugs_Fixed": "",
                "Action": "",
            })

            # Check if sponsor is also a member of the team
            sp_clean = " ".join(sponsor_name.split()).lower()
            if sp_clean in name_to_member:
                sp_m = name_to_member[sp_clean]
                records.append({
                    "Member_LP_Name": sp_m["lp_name"],
                    "Member_Display_Name": sp_m["display_name"],
                    "Role": "sponsor",
                    "Date": dt,
                    "Sponsor": sponsor_name,
                    "Sponsoree": disp_name,
                    "Package": pkg,
                    "Version": ver,
                    "Distribution": dist,
                    "Bugs_Fixed": "",
                    "Action": "",
                })

    return records, skipped


# ---------------------------------------------------------------------------
# Data Fetching Engine: UDD (Fallback)
# ---------------------------------------------------------------------------
def fetch_udd_sponsorship_page(sponsor="", sponsor_search="name", sponsoree="", sponsoree_search="name", retries=3):
    """Query UDD ubuntu-sponsorships.cgi endpoint and parse HTML table."""
    params = {
        "render": "html",
        "sponsor": sponsor,
        "sponsor_search": sponsor_search,
        "sponsoree": sponsoree,
        "sponsoree_search": sponsoree_search,
    }
    url = "https://udd.debian.org/cgi-bin/ubuntu-sponsorships.cgi?" + urllib.parse.urlencode(params)

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
            with urllib.request.urlopen(req, timeout=20) as resp:
                html = resp.read().decode("utf-8", errors="replace")

            records = []
            tbody = re.search(r"<tbody>(.*?)</tbody>", html, re.DOTALL)
            if tbody:
                rows = re.findall(r"<tr>(.*?)</tr>", tbody.group(1), re.DOTALL)
                for r in rows:
                    cols = re.findall(r"<td[^>]*>(.*?)</td>", r, re.DOTALL)
                    clean_cols = [re.sub(r"<[^>]+>", "", c).strip() for c in cols]
                    if len(clean_cols) >= 6:
                        records.append((clean_cols[0], clean_cols[1], clean_cols[2],
                                        clean_cols[3], clean_cols[4], clean_cols[5],
                                        clean_cols[6] if len(clean_cols) > 6 else "",
                                        clean_cols[7] if len(clean_cols) > 7 else ""))
            return records
        except Exception as exc:
            if attempt < retries:
                time.sleep(attempt * 2)
            else:
                sys.stderr.write(f"WARNING: UDD fetch failed for sponsor='{sponsor}', sponsoree='{sponsoree}': {exc}\n")
                return []
    return []


def query_member_sponsorships_udd(member_info):
    """Query UDD for a single member as sponsoree and as sponsor."""
    lp_name = member_info["lp_name"]
    disp_name = member_info["display_name"]
    emails = member_info["emails"]

    search_names = [disp_name]
    if lp_name != disp_name:
        search_names.append(lp_name)

    sponsoree_raw = set()
    for name in search_names:
        sponsoree_raw.update(fetch_udd_sponsorship_page(sponsoree=name, sponsoree_search="name"))
        time.sleep(0.1)

    for em in sorted(emails):
        sponsoree_raw.update(fetch_udd_sponsorship_page(sponsoree=em, sponsoree_search="email"))
        time.sleep(0.1)

    sponsor_raw = set()
    for name in search_names:
        sponsor_raw.update(fetch_udd_sponsorship_page(sponsor=name, sponsor_search="name"))
        time.sleep(0.1)

    for em in sorted(emails):
        sponsor_raw.update(fetch_udd_sponsorship_page(sponsor=em, sponsor_search="email"))
        time.sleep(0.1)

    out_records = []
    for rec in sorted(sponsoree_raw):
        out_records.append({
            "Member_LP_Name": lp_name,
            "Member_Display_Name": disp_name,
            "Role": "sponsoree",
            "Date": rec[0],
            "Sponsor": rec[1],
            "Sponsoree": rec[2],
            "Package": rec[3],
            "Version": rec[4],
            "Distribution": rec[5],
            "Bugs_Fixed": rec[6].replace("\n", " "),
            "Action": rec[7],
        })

    for rec in sorted(sponsor_raw):
        out_records.append({
            "Member_LP_Name": lp_name,
            "Member_Display_Name": disp_name,
            "Role": "sponsor",
            "Date": rec[0],
            "Sponsor": rec[1],
            "Sponsoree": rec[2],
            "Package": rec[3],
            "Version": rec[4],
            "Distribution": rec[5],
            "Bugs_Fixed": rec[6].replace("\n", " "),
            "Action": rec[7],
        })

    sys.stderr.write(f"  {lp_name:<20} ({disp_name}): sponsoree={len(sponsoree_raw):<4} sponsor={len(sponsor_raw):<4}\n")
    return out_records


def scan_team_udd(members, workers=4):
    """Scan all team members via UDD."""
    sys.stderr.write(f"Scanning upload statistics via UDD for {len(members)} team members (workers={workers})...\n")
    all_records = []
    skipped = []
    force_ipv4()

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        future_to_member = {ex.submit(query_member_sponsorships_udd, m): m for m in members}
        for future in concurrent.futures.as_completed(future_to_member):
            m = future_to_member[future]
            try:
                recs = future.result()
                all_records.extend(recs)
            except Exception as exc:
                sys.stderr.write(f"ERROR: scanning failed for member {m['lp_name']}: {exc}\n")
                skipped.append((m["lp_name"], str(exc)))

    return all_records, skipped


# ---------------------------------------------------------------------------
# CSV and Data I/O
# ---------------------------------------------------------------------------
CSV_FIELDNAMES = [
    "Member_LP_Name",
    "Member_Display_Name",
    "Role",
    "Date",
    "Sponsor",
    "Sponsoree",
    "Package",
    "Version",
    "Distribution",
    "Bugs_Fixed",
    "Action",
]


def write_details_csv(filepath, records):
    """Write sponsorship records to a timestamped CSV file."""
    with open(filepath, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        for r in records:
            writer.writerow({k: r.get(k, "") for k in CSV_FIELDNAMES})


def load_details_csv(filepath):
    """Load sponsorship records from a CSV file."""
    records = []
    with open(filepath, "r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            records.append(dict(r))
    return records


def find_latest_csv(outdir="."):
    """Find the latest full-scan CSV details file in outdir.

    Only considers timestamped scan files ('pe-upload-stats-details_YYYYMMDD_HH:MM:SS.csv'),
    deliberately excluding derived per-quarter files ('pe-upload-stats-details_YYYYQx.csv')
    so a partial quarter dataset is never mistaken for the latest full scan.
    """
    import glob
    pattern = os.path.join(
        outdir, "pe-upload-stats-details_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_*.csv"
    )
    files = sorted(glob.glob(pattern))
    if not files:
        raise FileNotFoundError(
            f"no full-scan pe-upload-stats CSV files found in '{os.path.abspath(outdir)}'"
        )
    return files[-1]


# ---------------------------------------------------------------------------
# Date Parsing & Filtering
# ---------------------------------------------------------------------------
def parse_report_date_spec(val):
    """Parse report date specification.

    Supports:
      - Quarters: '2026Q1', '2025q2', '2026Q3', '2026Q4' -> (start_dt, end_dt, label, is_quarter=True)
      - Dates: '20260101', '2026-01-01' -> (None, end_dt, label, is_quarter=False)
      - 'today' or empty -> (None, now_dt, 'today', is_quarter=False)
    """
    if not val or str(val).strip().lower() in ("today", "latest", "true", "none"):
        return None, datetime.now(), "today", False

    s = str(val).strip()
    m_q = re.match(r"^(\d{4})[Qq]([1-4])$", s)
    if m_q:
        yr = int(m_q.group(1))
        q = int(m_q.group(2))
        q_label = f"{yr}Q{q}"
        if q == 1:
            return datetime(yr, 1, 1, 0, 0, 0), datetime(yr, 3, 31, 23, 59, 59), q_label, True
        elif q == 2:
            return datetime(yr, 4, 1, 0, 0, 0), datetime(yr, 6, 30, 23, 59, 59), q_label, True
        elif q == 3:
            return datetime(yr, 7, 1, 0, 0, 0), datetime(yr, 9, 30, 23, 59, 59), q_label, True
        elif q == 4:
            return datetime(yr, 10, 1, 0, 0, 0), datetime(yr, 12, 31, 23, 59, 59), q_label, True

    s_clean = s.replace("-", "").replace("/", "")
    if len(s_clean) == 8 and s_clean.isdigit():
        dt = datetime(int(s_clean[:4]), int(s_clean[4:6]), int(s_clean[6:8]), 23, 59, 59)
        return None, dt, s_clean, False
    try:
        dt = datetime.fromisoformat(s)
        return None, datetime(dt.year, dt.month, dt.day, 23, 59, 59), s, False
    except ValueError:
        return None, datetime.now(), "today", False


def parse_target_date(val):
    """Legacy helper returning end_dt from parse_report_date_spec."""
    _, end_dt, _, _ = parse_report_date_spec(val)
    return end_dt


def parse_record_date(dt_str):
    """Parse record date string into datetime object."""
    if not dt_str or str(dt_str).strip().lower() in ("none", "n/a", ""):
        return None
    s = str(dt_str).strip().replace("T", " ")
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            return datetime.strptime(s, "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                return datetime.strptime(s[:10], "%Y-%m-%d")
            except ValueError:
                return None


def filter_records_by_date(records, start_dt, end_dt=None):
    """Filter records to include only events within start_dt..end_dt (or <= start_dt if end_dt is None)."""
    # Handle callers that pass end_dt as positional 2nd arg vs start_dt
    if isinstance(start_dt, datetime) and end_dt is None:
        end_dt = start_dt
        start_dt = None

    if start_dt is None and (not end_dt or end_dt.date() >= datetime.now().date()):
        return records

    filtered = []
    for r in records:
        r_dt = parse_record_date(r.get("Date"))
        if r_dt is not None:
            if start_dt is not None:
                if start_dt <= r_dt <= end_dt:
                    filtered.append(r)
            else:
                if r_dt <= end_dt:
                    filtered.append(r)
    return filtered


# ---------------------------------------------------------------------------
# Statistics & Rendering
# ---------------------------------------------------------------------------
def calculate_statistics(records, member_list=None):
    """Calculate upload statistics from records.

    Returns dict with per-member stats and overall totals.
    """
    members_map = {}
    if member_list:
        for m in member_list:
            members_map[m["lp_name"]] = {
                "lp_name": m["lp_name"],
                "display_name": m["display_name"],
                "sponsoree_count": 0,
                "sponsor_count": 0,
                "pkgs_as_sponsoree": set(),
                "pkgs_as_sponsor": set(),
                "all_pkgs": set(),
            }

    for r in records:
        lp_name = r.get("Member_LP_Name", "").strip()
        disp_name = r.get("Member_Display_Name", "").strip() or lp_name
        role = r.get("Role", "").strip()
        pkg = r.get("Package", "").strip()

        if lp_name not in members_map:
            members_map[lp_name] = {
                "lp_name": lp_name,
                "display_name": disp_name,
                "sponsoree_count": 0,
                "sponsor_count": 0,
                "pkgs_as_sponsoree": set(),
                "pkgs_as_sponsor": set(),
                "all_pkgs": set(),
            }

        entry = members_map[lp_name]
        if role == "sponsoree":
            entry["sponsoree_count"] += 1
            if pkg:
                entry["pkgs_as_sponsoree"].add(pkg)
                entry["all_pkgs"].add(pkg)
        elif role == "sponsor":
            entry["sponsor_count"] += 1
            if pkg:
                entry["pkgs_as_sponsor"].add(pkg)
                entry["all_pkgs"].add(pkg)

    # Compute overall totals
    tot_sponsoree = sum(m["sponsoree_count"] for m in members_map.values())
    tot_sponsor = sum(m["sponsor_count"] for m in members_map.values())
    tot_activities = tot_sponsoree + tot_sponsor

    global_pkgs_sponsoree = set()
    global_pkgs_sponsor = set()
    global_all_pkgs = set()

    for m in members_map.values():
        global_pkgs_sponsoree.update(m["pkgs_as_sponsoree"])
        global_pkgs_sponsor.update(m["pkgs_as_sponsor"])
        global_all_pkgs.update(m["all_pkgs"])

    active_members = [m for m in members_map.values() if (m["sponsoree_count"] > 0 or m["sponsor_count"] > 0)]

    return {
        "members": sorted(members_map.values(), key=lambda x: (-(x["sponsoree_count"] + x["sponsor_count"]), x["lp_name"])),
        "totals": {
            "total_members": len(members_map),
            "active_members": len(active_members),
            "sponsoree_count": tot_sponsoree,
            "sponsor_count": tot_sponsor,
            "total_activities": tot_activities,
            "unique_pkgs_sponsoree": len(global_pkgs_sponsoree),
            "unique_pkgs_sponsor": len(global_pkgs_sponsor),
            "unique_pkgs_total": len(global_all_pkgs),
        }
    }


def build_table(stats):
    """Render summary table string."""
    members = stats["members"]
    totals = stats["totals"]

    rows = []
    for m in members:
        tot = m["sponsoree_count"] + m["sponsor_count"]
        rows.append((
            m["lp_name"],
            m["display_name"],
            m["sponsoree_count"],
            m["sponsor_count"],
            tot,
            len(m["all_pkgs"])
        ))

    w_lp = max([len(r[0]) for r in rows] + [len("LP Username")])
    w_dp = max([len(r[1]) for r in rows] + [len("Display Name")])
    w_ee = max([len(str(r[2])) for r in rows] + [len(str(totals["sponsoree_count"])), len("Sponsored BY")]) + 2
    w_or = max([len(str(r[3])) for r in rows] + [len(str(totals["sponsor_count"])), len("Acted AS Sponsor")]) + 2
    w_tot = max([len(str(r[4])) for r in rows] + [len(str(totals["total_activities"])), len("Total Uploads")]) + 2
    w_pkg = max([len(str(r[5])) for r in rows] + [len(str(totals["unique_pkgs_total"])), len("Unique Packages")]) + 2

    sep = ("+" + "-" * (w_lp + 2) + "+" + "-" * (w_dp + 2) + "+"
           + "-" * (w_ee + 2) + "+" + "-" * (w_or + 2) + "+"
           + "-" * (w_tot + 2) + "+" + "-" * (w_pkg + 2) + "+")

    def row(a, b, c, d, e, f):
        return (f"| {str(a).ljust(w_lp)} | {str(b).ljust(w_dp)} "
                f"| {str(c).center(w_ee)} | {str(d).center(w_or)} "
                f"| {str(e).center(w_tot)} | {str(f).center(w_pkg)} |")

    lines = [
        sep,
        row("LP Username", "Display Name", "Sponsored BY", "Acted AS Sponsor", "Total Uploads", "Unique Packages"),
        sep
    ]
    for r in rows:
        lines.append(row(*r))
    lines.append(sep)
    lines.append(row("TOTAL", f"Active: {totals['active_members']}/{totals['total_members']}",
                     totals["sponsoree_count"], totals["sponsor_count"],
                     totals["total_activities"], totals["unique_pkgs_total"]))
    lines.append(sep)

    return "\n".join(lines)


def build_txt_report(stats, table_str, target_date_str="today", source_info=""):
    """Build full text report string."""
    start_dt, end_dt, label, is_quarter = parse_report_date_spec(target_date_str)
    exec_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if is_quarter:
        rep_date_str = f"{label} (Quarter Activity: {start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')})"
    elif label != "today":
        rep_date_str = f"{end_dt.strftime('%Y-%m-%d')} (status as of {end_dt.strftime('%Y-%m-%d')})"
    else:
        rep_date_str = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (status as of today)"

    out = []
    a = out.append

    a("Canonical Partner Engineering Package Upload Statistics")
    a("=" * 56)
    a(f"Execution Date: {exec_date}")
    a(f"Reporting Date: {rep_date_str}")
    if source_info:
        a(f"Data Source:    {source_info}")
    a("")
    a("SUMMARY TABLE")
    a("=" * 13)
    a(table_str)
    a("")
    a("OVERALL METRICS")
    a("=" * 15)
    t = stats["totals"]
    a(f"  Total Team Members Analyzed:       {t['total_members']}")
    a(f"  Active Members (with uploads):     {t['active_members']}")
    a(f"  Times Sponsored BY Others:          {t['sponsoree_count']}")
    a(f"  Times Acted AS Sponsor:             {t['sponsor_count']}")
    a(f"  Total Upload Activities:            {t['total_activities']}")
    a(f"  Distinct Packages Sponsored BY:     {t['unique_pkgs_sponsoree']}")
    a(f"  Distinct Packages Sponsored FOR:    {t['unique_pkgs_sponsor']}")
    a(f"  Global Unique Packages (All):       {t['unique_pkgs_total']}")
    a("")
    a("PER-MEMBER BREAKDOWN")
    a("=" * 20)
    for m in stats["members"]:
        tot = m["sponsoree_count"] + m["sponsor_count"]
        if tot == 0:
            continue
        a("")
        title = f"{m['display_name']} (@{m['lp_name']}) - {tot} Total Activities"
        a(title)
        a("-" * len(title))
        a(f"  Sponsored BY others: {m['sponsoree_count']} uploads")
        if m["pkgs_as_sponsoree"]:
            a(f"    Packages ({len(m['pkgs_as_sponsoree'])}): {', '.join(sorted(m['pkgs_as_sponsoree']))}")
        a(f"  Acted AS sponsor:    {m['sponsor_count']} uploads")
        if m["pkgs_as_sponsor"]:
            a(f"    Packages ({len(m['pkgs_as_sponsor'])}): {', '.join(sorted(m['pkgs_as_sponsor']))}")

    return "\n".join(out) + "\n"


def build_json_output(stats, records, target_date_str="today"):
    """Build JSON dict representation."""
    start_dt, end_dt, label, is_quarter = parse_report_date_spec(target_date_str)
    return {
        "execution_date": datetime.now().isoformat(),
        "reporting_period": label,
        "is_quarter": is_quarter,
        "quarter_start": start_dt.strftime("%Y-%m-%d") if start_dt else None,
        "reporting_date": end_dt.strftime("%Y-%m-%d"),
        "totals": stats["totals"],
        "members": [
            {
                "lp_name": m["lp_name"],
                "display_name": m["display_name"],
                "sponsored_by_others_count": m["sponsoree_count"],
                "acted_as_sponsor_count": m["sponsor_count"],
                "total_activities": m["sponsoree_count"] + m["sponsor_count"],
                "unique_packages_count": len(m["all_pkgs"]),
                "packages_sponsored_by_others": sorted(m["pkgs_as_sponsoree"]),
                "packages_acted_as_sponsor": sorted(m["pkgs_as_sponsor"]),
            }
            for m in stats["members"]
        ],
        "records_count": len(records),
    }


def get_last_4_quarters(now_dt=None):
    """Return list of quarter labels (e.g. ['2025Q3', '2025Q4', '2026Q1', '2026Q2']) for the last 4 consecutive quarters."""
    if now_dt is None:
        now_dt = datetime.now()
    year = now_dt.year
    month = now_dt.month
    curr_q = (month - 1) // 3 + 1

    quarters = []
    y = year
    q = curr_q - 1
    if q == 0:
        q = 4
        y -= 1

    for _ in range(4):
        quarters.append(f"{y}Q{q}")
        q -= 1
        if q == 0:
            q = 4
            y -= 1

    return list(reversed(quarters))


def build_last_4_quarters_report(records, member_list=None, outdir=".", write_files=True, source_info=""):
    """Calculate and format comparative report for the last 4 consecutive quarters."""
    q_labels = get_last_4_quarters()
    q_stats_list = []

    for q_label in q_labels:
        start_dt, end_dt, label, is_q = parse_report_date_spec(q_label)
        filtered = filter_records_by_date(records, start_dt, end_dt)
        stats = calculate_statistics(filtered, member_list=member_list)
        q_stats_list.append({
            "label": q_label,
            "start_dt": start_dt,
            "end_dt": end_dt,
            "records": filtered,
            "stats": stats,
        })

        if write_files:
            os.makedirs(outdir, exist_ok=True)
            q_csv_filename = f"pe-upload-stats-details_{q_label}.csv"
            q_csv_path = os.path.join(outdir, q_csv_filename)
            write_details_csv(q_csv_path, filtered)

            table_str = build_table(stats)
            txt_report = build_txt_report(stats, table_str, target_date_str=q_label, source_info=source_info)
            txt_filename = f"pe-upload-stats-report_{q_label}.txt"
            txt_path = os.path.join(outdir, txt_filename)
            with open(txt_path, "w", encoding="utf-8") as fh:
                fh.write(txt_report)

    # Build summary comparison table
    rows = []
    headers = [
        "Quarter",
        "Active Members",
        "Total Uploads",
        "Unique Packages",
        "# Uploaders",
        "Sponsoring needed",
        "# Sponsors",
        "Sponsoring done",
    ]

    for item in q_stats_list:
        lbl = item["label"]
        tot = item["stats"]["totals"]
        st = item["stats"]
        n_uploaders = sum(1 for m in st["members"] if m["sponsoree_count"] > 0)
        n_sponsors = sum(1 for m in st["members"] if m["sponsor_count"] > 0)

        rows.append((
            lbl,
            tot["active_members"],
            tot["total_activities"],
            tot["unique_pkgs_total"],
            n_uploaders,
            tot["sponsoree_count"],
            n_sponsors,
            tot["sponsor_count"],
        ))

    # Calculate overall unique packages across all 4 quarters combined
    all_q_records = []
    for item in q_stats_list:
        all_q_records.extend(item["records"])
    combined_stats = calculate_statistics(all_q_records, member_list=member_list)
    comb_tot = combined_stats["totals"]
    comb_uploaders = sum(1 for m in combined_stats["members"] if m["sponsoree_count"] > 0)
    comb_sponsors = sum(1 for m in combined_stats["members"] if m["sponsor_count"] > 0)

    tot_row = (
        "TOTAL",
        comb_tot["active_members"],
        comb_tot["total_activities"],
        comb_tot["unique_pkgs_total"],
        comb_uploaders,
        comb_tot["sponsoree_count"],
        comb_sponsors,
        comb_tot["sponsor_count"],
    )

    w_q = max([len(r[0]) for r in rows] + [len(headers[0]), len("TOTAL")])
    w_act = max([len(str(r[1])) for r in rows] + [len(str(comb_tot["active_members"])), len(headers[1])]) + 2
    w_tot = max([len(str(r[2])) for r in rows] + [len(str(comb_tot["total_activities"])), len(headers[2])]) + 2
    w_pkg = max([len(str(r[3])) for r in rows] + [len(str(comb_tot["unique_pkgs_total"])), len(headers[3])]) + 2
    w_up = max([len(str(r[4])) for r in rows] + [len(str(comb_uploaders)), len(headers[4])]) + 2
    w_ee = max([len(str(r[5])) for r in rows] + [len(str(comb_tot["sponsoree_count"])), len(headers[5])]) + 2
    w_sp = max([len(str(r[6])) for r in rows] + [len(str(comb_sponsors)), len(headers[6])]) + 2
    w_or = max([len(str(r[7])) for r in rows] + [len(str(comb_tot["sponsor_count"])), len(headers[7])]) + 2

    sep = ("+" + "-" * (w_q + 2) + "+" + "-" * (w_act + 2) + "+"
           + "-" * (w_tot + 2) + "+" + "-" * (w_pkg + 2) + "+"
           + "-" * (w_up + 2) + "+" + "-" * (w_ee + 2) + "+"
           + "-" * (w_sp + 2) + "+" + "-" * (w_or + 2) + "+")

    def row_fmt(a, b, c, d, e, f, g, h):
        return (f"| {str(a).ljust(w_q)} | {str(b).center(w_act)} "
                f"| {str(c).center(w_tot)} | {str(d).center(w_pkg)} "
                f"| {str(e).center(w_up)} | {str(f).center(w_ee)} "
                f"| {str(g).center(w_sp)} | {str(h).center(w_or)} |")

    lines = [
        "LAST 4 CONSECUTIVE QUARTERS COMPARISON",
        "=" * 38,
        "",
        sep,
        row_fmt(*headers),
        sep
    ]
    for r in rows:
        lines.append(row_fmt(*r))
    lines.append(sep)
    lines.append(row_fmt(*tot_row))
    lines.append(sep)

    comp_report_str = "\n".join(lines) + "\n"

    if write_files:
        comp_txt_path = os.path.join(outdir, "pe-upload-stats-report_lastyear.txt")
        with open(comp_txt_path, "w", encoding="utf-8") as fh:
            fh.write(comp_report_str)
        sys.stderr.write(f"Wrote comparison report: {comp_txt_path}\n")

    return comp_report_str, q_stats_list


# ---------------------------------------------------------------------------
# Main Execution Flow
# ---------------------------------------------------------------------------
def run_report_phase(args, records=None, member_list=None, source_csv=""):
    """Execute reporting phase on records."""
    if getattr(args, "csv", None):
        csv_file = args.csv
        sys.stderr.write(f"Loading report data from specified CSV: {csv_file}\n")
        records = load_details_csv(csv_file)
        source_info = os.path.basename(csv_file)
    elif records is None:
        if source_csv:
            csv_file = source_csv
        else:
            csv_file = find_latest_csv(args.outdir)
        sys.stderr.write(f"Loading report data from CSV: {csv_file}\n")
        records = load_details_csv(csv_file)
        source_info = os.path.basename(csv_file)
    else:
        source_info = "In-memory scan data"

    exec_date = datetime.now().strftime("%Y-%m-%d - %H:%M:%S")

    if getattr(args, "lastyear", False):
        if not args.json:
            sys.stdout.write("\n" + "=" * 95 + "\n")
            sys.stdout.write("REPORTING PHASE (Last 4 Consecutive Quarters)\n")
            sys.stdout.write(f"Execution date: {exec_date}\n")
            if source_info:
                sys.stdout.write(f"Data source:    {source_info}\n")
            sys.stdout.write("=" * 95 + "\n\n")

        comp_report_str, q_stats_list = build_last_4_quarters_report(
            records, member_list=member_list, outdir=args.outdir,
            write_files=not args.no_files, source_info=source_info
        )
        if args.json:
            json.dump({
                "execution_date": datetime.now().isoformat(),
                "mode": "last_4_quarters",
                "quarters": [
                    {
                        "quarter": item["label"],
                        "start_date": item["start_dt"].strftime("%Y-%m-%d"),
                        "end_date": item["end_dt"].strftime("%Y-%m-%d"),
                        "totals": item["stats"]["totals"],
                    }
                    for item in q_stats_list
                ]
            }, sys.stdout, indent=2)
            sys.stdout.write("\n")
        else:
            print(comp_report_str)
        return q_stats_list

    target_date_str = getattr(args, "report", "today") or "today"
    start_dt, end_dt, label, is_quarter = parse_report_date_spec(target_date_str)

    filtered_records = filter_records_by_date(records, start_dt, end_dt)
    stats = calculate_statistics(filtered_records, member_list=member_list)
    table_str = build_table(stats)
    txt_report = build_txt_report(stats, table_str, target_date_str=target_date_str, source_info=source_info)

    if not args.no_files:
        os.makedirs(args.outdir, exist_ok=True)
        if is_quarter:
            # Write quarter-specific CSV details file and text report file
            q_csv_filename = f"pe-upload-stats-details_{label}.csv"
            q_csv_path = os.path.join(args.outdir, q_csv_filename)
            write_details_csv(q_csv_path, filtered_records)
            sys.stderr.write(f"Wrote quarter details CSV: {q_csv_path}\n")

            txt_filename = f"pe-upload-stats-report_{label}.txt"
        else:
            ts_suffix = label if label != "today" else datetime.now().strftime("%Y%m%d_%H:%M:%S")
            txt_filename = f"pe-upload-stats-report_{ts_suffix}.txt"

        txt_path = os.path.join(args.outdir, txt_filename)
        with open(txt_path, "w", encoding="utf-8") as fh:
            fh.write(txt_report)
        sys.stderr.write(f"Wrote text report: {txt_path}\n")

    if not args.json:
        if is_quarter:
            rep_date_hdr = f"{label} ({start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')})"
        elif label != "today":
            rep_date_hdr = f"{end_dt.strftime('%Y-%m-%d')} (status as of {end_dt.strftime('%Y-%m-%d')})"
        else:
            rep_date_hdr = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} (status as of today)"

        sys.stdout.write("\n" + "=" * 95 + "\n")
        sys.stdout.write("REPORTING PHASE\n")
        sys.stdout.write(f"Execution date: {exec_date}\n")
        sys.stdout.write(f"Reporting date: {rep_date_hdr}\n")
        if source_info:
            sys.stdout.write(f"Data source:    {source_info}\n")
        sys.stdout.write("=" * 95 + "\n\n")

    if args.json:
        json.dump(build_json_output(stats, filtered_records, target_date_str=target_date_str), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(txt_report)

    return stats


def main(argv):
    """Run scan and/or report phases based on command line options."""
    args = parse_args(argv)

    run_scan = args.run_scan
    run_report = args.run_report

    records = None
    member_list = None
    skipped = []
    source_csv = ""

    if run_scan:
        exec_date = datetime.now().strftime("%Y-%m-%d - %H:%M:%S")
        if not args.json:
            sys.stdout.write("\n" + "=" * 95 + "\n")
            sys.stdout.write("GATHERING PHASE\n")
            sys.stdout.write(f"Execution date: {exec_date}\n")
            sys.stdout.write(f"Data source:    {args.source.upper()}\n")
            sys.stdout.write("=" * 95 + "\n\n")

        if args.test:
            try:
                source_csv = find_latest_csv(args.outdir)
                csv_filename = os.path.basename(source_csv)
                sys.stderr.write(
                    f"Test mode enabled: loading local CSV ({csv_filename}) without querying Launchpad/UDD.\n"
                )
                records = load_details_csv(source_csv)
            except FileNotFoundError as exc:
                sys.exit(f"ERROR: {exc}")
        else:
            lp = login(args)
            member_list = get_team_members(lp, team_name=args.team)
            if not member_list:
                sys.stderr.write("No team members found.\n")
                return EXIT_NO_RESULTS

            if args.source == "udd":
                records, skipped = scan_team_udd(member_list, workers=args.workers)
            else:
                records, skipped = scan_team_launchpad(member_list, workers=args.workers)

            if not args.no_files:
                os.makedirs(args.outdir, exist_ok=True)
                csv_filename = get_details_csv_filename()
                csv_path = os.path.join(args.outdir, csv_filename)
                write_details_csv(csv_path, records)
                sys.stderr.write(f"\nWrote CSV details: {csv_path}\n")

    if run_report:
        run_report_phase(args, records=records, member_list=member_list, source_csv=source_csv)

    if skipped:
        return EXIT_PARTIAL
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
