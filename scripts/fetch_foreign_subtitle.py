#!/usr/bin/env python3
"""
Download a foreign-language subtitle from OpenSubtitles by IMDb ID.

Privacy boundary: this script sends only the OpenSubtitles API key, IMDb ID,
language filters, and the selected OpenSubtitles file_id to OpenSubtitles. It
does not accept, read, or upload local video files or local subtitle files.

Usage:
    python3 fetch_foreign_subtitle.py IMDB_ID --output foreign.srt

Exit codes:
    0  Subtitle downloaded
    1  No foreign subtitle available
    2  Skipped or failed due to missing API key, network error, or timeout

Requires: OPENSUBTITLES_API_KEY env var or ~/.config/srt-translate/os_api_key
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://api.opensubtitles.com/api/v1"
USER_AGENT = "srt-translate/1.0"
# Preference order. The first seven are the original list; the rest are
# fallbacks for titles that have no subtitle in those (the comparison itself
# only uses timing, and the translator reads all of these).
LANGUAGE_PREFERENCE = [
    "es", "pt", "fr", "de", "it", "pl", "nl",
    "ro", "sv", "da", "no", "fi", "cs", "hr", "sr", "hu", "tr",
]
# OpenSubtitles has no plain "pt": it files Portuguese under these two codes.
API_LANGUAGE_CODES = {"pt": ["pt-pt", "pt-br"]}


def get_api_key() -> str | None:
    key = os.environ.get("OPENSUBTITLES_API_KEY")
    if key:
        return key.strip()
    config_path = Path.home() / ".config" / "srt-translate" / "os_api_key"
    if config_path.exists():
        return config_path.read_text().strip()
    return None


def normalize_imdb_id(value: str) -> str | None:
    """Return a bare numeric IMDb ID from 'tt123', 'imdb-tt123', or '123'."""
    trimmed = value.strip()
    match = re.fullmatch(r"(?:imdb-)?tt(\d+)", trimmed, re.IGNORECASE)
    if match:
        return match.group(1)
    if re.fullmatch(r"\d+", trimmed):
        return trimmed
    return None


def api_get(path: str, api_key: str, timeout: int) -> dict:
    url = f"{API_BASE}{path}"
    req = urllib.request.Request(url, headers={
        "Api-Key": api_key,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def api_post(path: str, api_key: str, body: dict, timeout: int) -> dict:
    url = f"{API_BASE}{path}"
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Api-Key": api_key,
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


MAX_DOWNLOAD_ATTEMPTS = 3
RETRY_DELAYS = (1.5, 4.0)


def with_retry(call):
    """Run an API call, waiting and retrying when the API says 'too many requests'."""
    for delay in RETRY_DELAYS:
        try:
            return call()
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            time.sleep(delay)
    return call()


def fetch_subtitle_download_url(
    imdb_id: str,
    api_key: str,
    timeout: int,
    languages: list[str],
    season: int | None = None,
    episode: int | None = None,
) -> tuple[str, str] | None:
    """Return (download_url, language) for the best available foreign subtitle.

    With season and episode, imdb_id is the series' ID and one episode is searched.
    """
    if season is not None and episode is not None:
        # OpenSubtitles wants query parameters in alphabetical order.
        query = f"episode_number={episode}&languages={{lang}}&order_by=download_count&parent_imdb_id={imdb_id}&season_number={season}"
    else:
        # No type=movie filter: it hides titles OpenSubtitles files as a TV
        # special, and an IMDb ID already names one title.
        query = f"imdb_id={imdb_id}&languages={{lang}}&order_by=download_count"
    api_codes = sorted(
        code for lang in languages for code in API_LANGUAGE_CODES.get(lang.lower(), [lang.lower()])
    )
    # One search for all languages: a request per language runs into the
    # API's rate limit (HTTP 429) and then reports subtitles as missing.
    try:
        data = with_retry(lambda: api_get(f"/subtitles?{query.format(lang=','.join(api_codes))}", api_key, timeout))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  API search failed: {e}", file=sys.stderr)
        raise

    def language_of(result: dict) -> str:
        return str(result.get("attributes", {}).get("language") or "").lower()

    rank = {lang.lower(): position for position, lang in enumerate(languages)}
    results = [r for r in data.get("data", []) if language_of(r).split("-")[0] in rank]
    # Stable sort: within a language the API's download_count order is kept.
    results.sort(key=lambda r: rank[language_of(r).split("-")[0]])

    for result in results[:MAX_DOWNLOAD_ATTEMPTS]:
        files = result.get("attributes", {}).get("files", [])
        if not files or not files[0].get("file_id"):
            continue
        lang = language_of(result)
        try:
            dl = with_retry(lambda: api_post("/download", api_key, {"file_id": files[0]["file_id"]}, timeout))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            print(f"  Download request failed for {lang}: {e} {detail}", file=sys.stderr)
            if e.code in (406, 429):
                # 406 is the daily allowance; trying more files cannot help.
                raise OSError(f"OpenSubtitles refused the download ({e.code}): {detail}") from e
            continue
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            print(f"  Download request failed for {lang}: {e}", file=sys.stderr)
            continue
        link = dl.get("link")
        if link:
            return link, lang
        # Typically the daily download allowance: say so instead of "not found".
        print(f"  No download link for {lang}: {dl.get('message') or dl}", file=sys.stderr)
        if dl.get("remaining") == 0 or "allowed" in str(dl.get("message", "")).lower():
            raise OSError(f"OpenSubtitles download allowance used up: {dl.get('message')}")

    return None


def download_text(url: str, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def fetch_foreign_subtitle(
    imdb_id: str,
    output_path: Path,
    timeout: int,
    languages: list[str],
    season: int | None = None,
    episode: int | None = None,
) -> tuple[bool, str | None]:
    api_key = get_api_key()
    if not api_key:
        print("SKIP: OPENSUBTITLES_API_KEY not set and ~/.config/srt-translate/os_api_key not found", file=sys.stderr)
        print("      Set the env var or create the config file to enable title card detection.")
        return False, None

    print(f"Searching OpenSubtitles for foreign subtitle (IMDb: tt{imdb_id}, timeout: {timeout}s)...")
    result = fetch_subtitle_download_url(imdb_id, api_key, timeout, languages, season, episode)
    if result is None:
        print("NOT FOUND: No usable foreign subtitle found on OpenSubtitles.")
        return False, None

    download_url, lang = result
    print(f"Found [{lang}] subtitle. Downloading...")
    foreign_text = download_text(download_url, timeout)
    output_path.write_text(foreign_text, encoding="utf-8")
    print(f"Wrote foreign subtitle [{lang}] to {output_path}")
    return True, lang


def list_languages(imdb_id: str, timeout: int, season: int | None, episode: int | None, languages: str = "") -> int:
    """Print how many subtitles OpenSubtitles has per language (diagnosis)."""
    api_key = get_api_key()
    if not api_key:
        print("SKIP: no OpenSubtitles API key", file=sys.stderr)
        return 2
    if season is not None and episode is not None:
        query = f"episode_number={episode}&parent_imdb_id={imdb_id}&season_number={season}"
    else:
        query = f"imdb_id={imdb_id}"
    if languages:
        # Parameters go in alphabetical order: languages sorts after imdb_id/episode_number.
        first, _, rest = query.partition("&")
        query = f"{first}&languages={languages}" + (f"&{rest}" if rest else "")
    data = with_retry(lambda: api_get(f"/subtitles?{query}", api_key, timeout))
    counts: dict[str, int] = {}
    for result in data.get("data", []):
        lang = str(result.get("attributes", {}).get("language"))
        counts[lang] = counts.get(lang, 0) + 1
    print(f"total_count={data.get('total_count')} first page: {counts or 'nothing'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch foreign subtitle by IMDb ID")
    parser.add_argument("imdb_id", metavar="IMDB_ID", help="IMDb ID as tt1234567, imdb-tt1234567, or 1234567")
    parser.add_argument("--output", default="foreign.srt", help="Output SRT path")
    parser.add_argument("--timeout", type=int, default=15, help="Network timeout in seconds (default: 15)")
    parser.add_argument(
        "--languages",
        default=",".join(LANGUAGE_PREFERENCE),
        help="Comma-separated language codes in preference order",
    )
    parser.add_argument("--season", type=int, help="Season number; IMDB_ID is then the series' ID")
    parser.add_argument("--episode", type=int, help="Episode number (with --season)")
    parser.add_argument("--list", action="store_true", help="Only list which subtitle languages OpenSubtitles has")
    args = parser.parse_args()
    if (args.season is None) != (args.episode is None):
        print("SKIP: --season and --episode go together", file=sys.stderr)
        return 2

    imdb_id = normalize_imdb_id(args.imdb_id)
    if not imdb_id:
        print(f"SKIP: Invalid IMDb ID: {args.imdb_id}", file=sys.stderr)
        return 2

    languages = [lang.strip() for lang in args.languages.split(",") if lang.strip()]
    if not languages:
        print("SKIP: No languages requested", file=sys.stderr)
        return 2

    if args.list:
        asked = args.languages if args.languages != ",".join(LANGUAGE_PREFERENCE) else ""
        return list_languages(imdb_id, args.timeout, args.season, args.episode, asked)

    try:
        ok, _lang = fetch_foreign_subtitle(
            imdb_id, Path(args.output), args.timeout, languages, args.season, args.episode
        )
    except Exception as e:
        print(f"SKIP: Unexpected error querying OpenSubtitles: {e}", file=sys.stderr)
        return 2

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
