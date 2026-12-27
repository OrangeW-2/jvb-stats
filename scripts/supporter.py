"""Manage hashed supporter entries in data/supporters.json.

Accepts a SteamID64, Steam profile URL (/profiles/... or /id/...), or Steam
Friend Code, hashes the SteamID64 with SHA-256, and updates data/supporters.json
without ever writing a raw SteamID to disk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SUPPORTERS_PATH = REPO_ROOT / "data" / "supporters.json"
STEAMID64_BASE = 76561197960265728
_SID64_RE = re.compile(r"^7656119\d{10}$")
_PROFILE_URL_RE = re.compile(r"steamcommunity\.com/profiles/(7656119\d{10})(?:[/?#]|$)", re.I)
_VANITY_URL_RE = re.compile(r"steamcommunity\.com/id/([A-Za-z0-9_-]{2,64})(?:[/?#]|$)", re.I)
_FRIEND_CODE_RE = re.compile(r"^\d{1,10}$")


def _fetch_vanity_xml(vanity: str) -> bytes:
    url = f"https://steamcommunity.com/id/{vanity}/?xml=1"
    req = urllib.request.Request(url, headers={"User-Agent": "jvb-stats-supporter/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.read(256 * 1024)
    except urllib.error.URLError as exc:
        raise ValueError(f"Could not look up Steam profile '{vanity}': {exc}") from exc


def _parse_vanity_xml(xml_bytes: bytes, vanity: str) -> str:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML returned by Steam for '{vanity}'") from exc
    sid_el = root.find("steamID64")
    sid = (sid_el.text or "").strip() if sid_el is not None else ""
    if not _SID64_RE.fullmatch(sid):
        raise ValueError(f"Steam profile '{vanity}' was not found or returned no SteamID64")
    return sid


def resolve_steamid64(raw: str, fetch_vanity=_fetch_vanity_xml) -> tuple[str, str]:
    """Return (steamid64, source_label) from a SteamID64, Steam URL, or Friend Code."""
    text = raw.strip()
    if not text:
        raise ValueError("Empty identifier")
    if _SID64_RE.fullmatch(text):
        return text, "SteamID64"
    m_prof = _PROFILE_URL_RE.search(text)
    if m_prof:
        return m_prof.group(1), "Steam profile URL"
    m_van = _VANITY_URL_RE.search(text)
    if m_van:
        vanity = m_van.group(1)
        return _parse_vanity_xml(fetch_vanity(vanity), vanity), f"Steam vanity URL ({vanity})"
    if _FRIEND_CODE_RE.fullmatch(text):
        account_id = int(text)
        if not (1 <= account_id <= 0xFFFFFFFF):
            raise ValueError(f"Steam Friend Code out of range: {text}")
        return str(STEAMID64_BASE + account_id), "Steam Friend Code"
    raise ValueError(
        "Unrecognized Steam identifier. Pass a Steam profile URL "
        "(steamcommunity.com/profiles/... or /id/...), Steam Friend Code, or 17-digit SteamID64."
    )


def hash_steamid64(sid64: str) -> str:
    if not _SID64_RE.fullmatch(sid64):
        raise ValueError(f"Expected 17-digit SteamID64, got {sid64!r}")
    return hashlib.sha256(sid64.encode("utf-8")).hexdigest()


def _load_doc(path: pathlib.Path) -> dict:
    if not path.exists():
        return {
            "note": "SHA-256 hex digests of supporter SteamID64s. Never commit raw SteamID64s.",
            "sha256": [],
        }
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("sha256"), list):
        raise ValueError(f"{path}: expected JSON object with a 'sha256' list")
    return doc


def _save_doc(path: pathlib.Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def update_supporter(action: str, raw: str, path: pathlib.Path = SUPPORTERS_PATH, fetch_vanity=_fetch_vanity_xml) -> tuple[bool, str]:
    sid64, source = resolve_steamid64(raw, fetch_vanity=fetch_vanity)
    digest = hash_steamid64(sid64)
    doc = _load_doc(path)
    items = sorted({str(x).strip().lower() for x in doc["sha256"] if str(x).strip()})
    tail = f"…{sid64[-4:]}"
    if action == "add":
        if digest in items:
            return False, f"Already listed ({source}, ID {tail})."
        items.append(digest)
        items.sort()
        doc["sha256"] = items
        _save_doc(path, doc)
        return True, f"Added supporter ({source}, ID {tail}). Total supporters: {len(items)}."
    if action == "remove":
        if digest not in items:
            return False, f"Not found in {path.name} ({source}, ID {tail})."
        items.remove(digest)
        doc["sha256"] = items
        _save_doc(path, doc)
        return True, f"Removed supporter ({source}, ID {tail}). Total supporters: {len(items)}."
    raise ValueError(f"Unsupported action: {action}")


def _git_push_supporters(action: str, path: pathlib.Path) -> None:
    rel = path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    other_staged = [f for f in staged if f and f != rel]
    if other_staged:
        raise RuntimeError(
            f"Refusing --push because other files are already staged: {', '.join(other_staged)}"
        )
    msg = "Add supporter" if action == "add" else "Remove supporter"
    subprocess.run(["git", "add", rel], cwd=REPO_ROOT, check=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=REPO_ROOT, check=True)
    subprocess.run(["git", "push"], cwd=REPO_ROOT, check=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Add, remove, or count hashed supporters in data/supporters.json.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_txt in (("add", "Add a supporter"), ("remove", "Remove a supporter")):
        sp = sub.add_parser(name, help=help_txt)
        sp.add_argument("steam", help="Steam profile URL, Steam Friend Code, or 17-digit SteamID64")
        sp.add_argument("--push", action="store_true", help="Commit and push data/supporters.json immediately")
    sub.add_parser("list", help="Show supporter count")
    args = ap.parse_args(argv)

    if args.cmd == "list":
        doc = _load_doc(SUPPORTERS_PATH)
        print(f"{len(doc['sha256'])} supporter(s) in {SUPPORTERS_PATH.relative_to(REPO_ROOT).as_posix()}.")
        return 0

    changed, msg = update_supporter(args.cmd, args.steam)
    print(msg)
    if args.push:
        if not changed:
            print("Nothing changed; skipping git push.")
            return 0
        _git_push_supporters(args.cmd, SUPPORTERS_PATH)
        print("Pushed data/supporters.json. Site rebuild will start shortly.")
    elif changed:
        print('Run: git add data/supporters.json; git commit -m "Update supporters"; git push')
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
