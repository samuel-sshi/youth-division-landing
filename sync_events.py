#!/usr/bin/env python3
"""Sync ONEIGHTY events from Google Sheets -> events.json -> GitHub Pages.

Reads the "ONEIGHTY Events (Website)" sheet, filters to rows where
Published == TRUE, writes events.json (sorted by date), and pushes
to the gh-pages branch. Safe to run repeatedly; no-op if nothing changed.

Any failure exits non-zero with a clear message so the cron watchdog
alerts instead of the site silently going stale.

Columns: Date | Name | Time | Location | Description | Link | Published
"""
import json
import re
import subprocess
import sys
from datetime import datetime, date, timedelta
from pathlib import Path
from urllib.parse import urlparse

RANGE = "A2:G"  # all data rows, no hard row cap

REPO_DIR = Path.home() / "youth-division-landing"
EVENTS_FILE = REPO_DIR / "events.json"

# Google Sheets serial dates count days from 1899-12-30.
SHEETS_EPOCH = date(1899, 12, 30)
# Serials below this are times / junk, not calendar dates (1900-01-01 == 2).
MIN_DATE_SERIAL = 1
MAX_DATE_SERIAL = 2958465  # 9999-12-31

MONTH_MAP = {
    "jan": 1, "januari": 1, "feb": 2, "februari": 2,
    "mar": 3, "maret": 3, "apr": 4, "april": 4,
    "may": 5, "mei": 5, "jun": 6, "juni": 6,
    "jul": 7, "juli": 7, "aug": 8, "agustus": 8, "agu": 8,
    "sep": 9, "september": 9, "oct": 10, "oktober": 10,
    "nov": 11, "november": 11, "dec": 12, "desember": 12,
}

TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})\s*(?:wib|ist)?$", re.IGNORECASE)
SERIAL_RE = re.compile(r"^\d+(?:\.\d+)?$")


def fail(msg):
    print(f"❌ {msg}", file=sys.stderr)
    sys.exit(1)


def _runtime_config():
    """Load private auth paths. Kept out of import time so tests can run."""
    scripts_dir = str(Path.home() / ".hermes/skills/productivity/google-workspace/scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    from _hermes_home import get_hermes_home

    hermes_home = get_hermes_home()
    token_path = hermes_home / "google_token.json"
    # Sheet ID is intentionally NOT stored in the public repo.
    # The live pipeline reads it from ~/.hermes/oneighty_sheet_id (private),
    # created once with:  echo "<SHEET_ID>" > ~/.hermes/oneighty_sheet_id
    sheet_id = (hermes_home / "oneighty_sheet_id").read_text(encoding="utf-8").strip()
    return token_path, sheet_id


def get_creds():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    token_path, _sheet_id = _runtime_config()
    try:
        data = json.loads(token_path.read_text())
        creds = Credentials.from_authorized_user_info(data)
    except FileNotFoundError:
        fail(f"Google token missing at {token_path} — re-auth the google-workspace skill.")
    except Exception as e:
        fail(f"Could not load Google credentials: {e}")
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            fail(f"OAuth token refresh failed ({e}). Re-auth the google-workspace skill, "
                 "otherwise website events will go stale.")
    return creds


def read_sheet():
    from googleapiclient.discovery import build

    creds = get_creds()
    _token_path, sheet_id = _runtime_config()
    svc = build("sheets", "v4", credentials=creds)
    try:
        # UNFORMATTED_VALUE returns the stored serial for date cells, so a
        # display format like "28 Aug" cannot hide the year.
        result = svc.spreadsheets().values().get(
            spreadsheetId=sheet_id,
            range=RANGE,
            valueRenderOption="UNFORMATTED_VALUE",
            dateTimeRenderOption="SERIAL_NUMBER",
        ).execute()
    except Exception as e:
        fail(f"Could not read the events sheet: {e}")
    return result.get("values", [])


def cell_text(value):
    """Normalize a sheet cell to a stripped string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def sheets_serial_to_date(serial):
    """Convert a Google Sheets date serial to a date, or None if invalid."""
    try:
        serial = float(serial)
    except (TypeError, ValueError):
        return None
    if serial < MIN_DATE_SERIAL or serial > MAX_DATE_SERIAL:
        return None
    whole_days = int(serial)
    try:
        return SHEETS_EPOCH + timedelta(days=whole_days)
    except OverflowError:
        return None


def parse_date(raw):
    """Parse a date from the Date cell only (no description fallback).

    Prefers the stored sheet value: a Google Sheets serial number, ISO
    (2026-08-28), day-first (28-08-2026, 28/08/2026), or a month name
    that includes a year (28 Aug 2026, 28 Agustus 2026).

    Display strings without a year (e.g. "28 Aug") are rejected. The
    sync never invents a year from the current date.
    Returns date object or None.
    """
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, (int, float)):
        return sheets_serial_to_date(raw)

    s = str(raw).strip().lower()
    if not s:
        return None

    if SERIAL_RE.match(s):
        return sheets_serial_to_date(s)

    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass

    # e.g. "28 Agustus 2026" / "28 Aug 2026" — year is required
    m = re.match(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})$", s)
    if m:
        day, mon, year = int(m.group(1)), m.group(2), int(m.group(3))
        mon_num = MONTH_MAP.get(mon)
        if mon_num:
            try:
                return date(year, mon_num, day)
            except ValueError:
                return None

    return None


def normalize_time(raw):
    """Normalize a time value to HH.MM (validated), or pass text through."""
    s = cell_text(raw)
    if not s:
        return ""

    m = TIME_RE.match(s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if h <= 23 and mi <= 59:
            return f"{h:02d}.{mi:02d}"
        print(f"  ⚠️  invalid time '{raw}' (out of range) — kept as typed", file=sys.stderr)
        return s

    # Bare number from Sheets, e.g. "19" -> 19.00, "19.5" -> 19.50
    try:
        f = float(s.replace(",", "."))
    except ValueError:
        return s  # free text like "TBA" — pass through untouched

    if f == int(f):
        h, mi = int(f), 0
    else:
        h = int(f)
        mi = round((f - h) * 100)
    if h <= 23 and mi <= 59:
        return f"{h:02d}.{mi:02d}"
    print(f"  ⚠️  invalid time '{raw}' (out of range) — kept as typed", file=sys.stderr)
    return s


def normalize_link(raw):
    """Validate an event link down to http(s) or reject it.

    Blocks javascript:, data:, file:, etc. even if a sheet row is compromised.
    Control/whitespace chars are stripped first — browsers ignore them inside
    a URL scheme, so 'java\\tscript:alert(1)' must not smuggle a scheme past.
    """
    s = re.sub(r"[\x00-\x1f\x7f]", "", cell_text(raw))
    s = s.strip()
    if not s:
        return ""
    # Explicit scheme gate, case-insensitive — urlparse alone would accept
    # 'javascript:alert(1)' as scheme='javascript', netloc='alert(1)'.
    if re.match(r"^https?://", s, re.IGNORECASE):
        url = s
    elif re.match(r"^[a-z][a-z0-9+.-]*:", s, re.IGNORECASE):
        print(f"  ⚠️  dropping non-http(s) link: {raw!r}", file=sys.stderr)
        return ""
    else:
        url = "https://" + s
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print(f"  ⚠️  dropping malformed link: {raw!r}", file=sys.stderr)
        return ""
    return parsed.geturl()


def parse_rows(rows):
    """Convert raw sheet rows into a list of event dicts."""
    events = []
    for i, row in enumerate(rows):
        row = list(row) + [""] * 7
        row = row[:7]
        date_raw, name, time_raw, location, desc, link, published = row

        name = cell_text(name)
        date_display = cell_text(date_raw)
        if not name and not date_display:
            continue

        is_published = cell_text(published).upper() != "FALSE"
        if not is_published:
            continue

        d = parse_date(date_raw)
        if d is None:
            print(f"  ⚠️  row {i+2}: skipping — bad date '{date_raw}' "
                  f"(need a stored date with a year, e.g. YYYY-MM-DD)", file=sys.stderr)
            continue

        ev = {"name": name, "date": d.isoformat()}
        t = normalize_time(time_raw)
        if t:
            ev["time"] = t
        location = cell_text(location)
        if location:
            ev["location"] = location
        desc = cell_text(desc)
        if desc:
            ev["description"] = desc
        if cell_text(link):
            ev["link"] = normalize_link(link)

        events.append(ev)

    events.sort(key=lambda e: e["date"])
    return events


def write_events_json(events):
    payload = {"events": events}
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if EVENTS_FILE.exists() and EVENTS_FILE.read_text(encoding="utf-8") == text:
        return False
    EVENTS_FILE.write_text(text, encoding="utf-8")
    return True


def git_push():
    def run(cmd):
        p = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True)
        if p.returncode != 0:
            print(f"  git {' '.join(cmd[1:])} failed:\n{p.stderr.strip()}",
                  file=sys.stderr)
        return p

    run(["git", "add", "events.json"])
    if run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return False

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    if run(["git", "commit", "-m", f"Sync events from Google Sheets ({stamp})"]).returncode != 0:
        fail("Could not commit events.json — check ~/youth-division-landing repo state.")

    for attempt in (1, 2):
        if run(["git", "push", "origin", "gh-pages"]).returncode == 0:
            return True
        # Push failed — likely non-fast-forward (repo edited elsewhere). Sync & retry once.
        print(f"  push attempt {attempt} failed — pulling --rebase and retrying",
              file=sys.stderr)
        if run(["git", "pull", "--rebase", "origin", "gh-pages"]).returncode != 0:
            fail("git pull --rebase failed — resolve ~/youth-division-landing manually.")

    fail("git push failed twice — website events NOT updated.")


def main():
    print("Reading sheet...")
    rows = read_sheet()
    events = parse_rows(rows)
    print(f"  {len(events)} published events found")

    changed = write_events_json(events)
    if not changed:
        print("No changes — events.json is already up to date. Nothing to push.")
        return

    print("events.json updated. Pushing to GitHub...")
    git_push()
    print("✅ Pushed to gh-pages. Site will update within ~1 minute.")


if __name__ == "__main__":
    main()
