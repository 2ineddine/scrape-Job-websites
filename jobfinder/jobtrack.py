"""Tracking IDs for job offers (the Applications page; the user's request of 25 Dec 2026).

Any CV made for one job offer gets a unique tracking ID, '<company>-<6 characters>' ('societe-generale-a1b2c3'), carried
by its portfolio link and its QR code: a visit to the portfolio names the company and, through this record, the job.
The CVs are saved in a folder of their own, <library>/Applications/<ID>/ (cvlib.make_tracked_cv), which the user empties
at will (one CV per offer, the same CV a hundred times but for its ID: clear_cvs).

The record is a CSV file the user can open in a spreadsheet, <library>/job-tracking.csv, outside that folder so the
tracking outlives the PDFs: when the CV was made, the ID, the company, the job title, the offer link, the CV, and its
portfolio and QR code links."""
from __future__ import annotations

import csv
import io
import os
import re
import secrets
import shutil
import unicodedata
from pathlib import Path

from .cvlib import DEFAULT_LIBRARY, TAG_MAX, clean_custom_tag, split_tag, tagged_url

CSV_NAME = "job-tracking.csv"
FOLDER = "Applications"  # never a design: designs() wants <folder>/source/preamble.tex
KEY_PREFIX = "trk-"  # the application window's key for an offer typed on the Applications page
ID_CHARS = 6
# (internal name, the CSV's column header)
FIELDS = [("generated", "Generated"), ("tag", "Tracking ID"), ("company", "Company"), ("title", "Job title"),
          ("offer_url", "Offer link"), ("cv", "CV"), ("cv_file", "CV file"), ("link", "Portfolio link"),
          ("qr_link", "QR code link")]
_HEAD = {h.lower(): k for k, h in FIELDS} | {k: k for k, _ in FIELDS}


def _library(library: Path | str | None = None) -> Path:
    return Path(library or DEFAULT_LIBRARY).expanduser()


def csv_path(library: Path | str | None = None) -> Path:
    return _library(library) / CSV_NAME


def folder(library: Path | str | None = None) -> Path:
    """Where the CVs made with an ID go, one sub-folder per ID."""
    return _library(library) / FOLDER


def cvs_in(library: Path | str | None = None) -> tuple[int, int]:
    """(the PDFs in the folder, their size in bytes)."""
    pdfs = [p for p in folder(library).glob("*/*.pdf") if p.is_file()]
    return len(pdfs), sum(p.stat().st_size for p in pdfs)


def clear_cvs(library: Path | str | None = None) -> int:
    """Everything in the folder deleted (never anything outside it); the CSV, outside, keeps the tracking.
    -> the PDFs deleted."""
    root = folder(library)
    if not root.is_dir():
        return 0
    n = cvs_in(library)[0]
    for p in root.iterdir():
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)
    return n


def new_tag(company: str, taken=()) -> str:
    """'Société Générale' -> 'societe-generale-a1b2c3': the company's name, then 6 random characters (a new ID at every
    CV made). Only [a-z0-9-] and at most 36 characters: the portfolio keeps these."""
    base = clean_custom_tag(company)[:TAG_MAX - ID_CHARS - 1].rstrip("-") or "company"
    taken = set(taken)
    while True:
        tag = f"{base}-{secrets.token_hex(ID_CHARS // 2)}"
        if tag not in taken:
            return tag


def job_key(tag: str) -> str:
    """The application window's key for the offer of this ID."""
    return KEY_PREFIX + tag


def is_typed_key(uid: str) -> bool:
    return (uid or "").startswith(KEY_PREFIX)


def links(portfolio: str, tag: str) -> dict:
    """The ID's addresses in the CV: its portfolio link (a click in the PDF) and its QR code (a scan)."""
    return {"link": tagged_url(portfolio, tag, "pdf"), "qr_link": tagged_url(portfolio, tag, "qr")}


def read(library: Path | str | None = None) -> list[dict]:
    """The record's rows, newest first; columns are found by their header (a column moved or added in a spreadsheet
    is read the same). [] when there is no record yet."""
    try:
        text = csv_path(library).read_text(encoding="utf-8-sig")
    except OSError:
        return []
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        row = {k: "" for k, _ in FIELDS}
        for h, v in r.items():
            k = _HEAD.get((h or "").strip().lower())
            if k:
                row[k] = (v or "").strip()
        if row["tag"]:
            rows.append(row)
    return sorted(rows, key=lambda r: r["generated"], reverse=True)


def write(library: Path | str | None, rows: list[dict]) -> None:
    """The record written, newest first (UTF-8 with a BOM: accents read right in Excel too)."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow([h for _, h in FIELDS])
    for r in sorted(rows, key=lambda r: r.get("generated", ""), reverse=True):
        w.writerow([r.get(k, "") for k, _ in FIELDS])
    p = csv_path(library)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(out.getvalue(), encoding="utf-8-sig")
    os.replace(tmp, p)


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", "".join(ch for ch in t if not unicodedata.combining(ch))).strip()


def tag_in(text: str) -> str:
    """The ID in what the user pastes: an ID, 'ID.qr' / 'ID.pdf' (a visit's tag), or a whole portfolio address
    ('https://site/?ref=ID.qr'). '' when there is none."""
    text = (text or "").strip()
    m = re.search(r"[?&]?ref=([^&#\s]+)", text, re.I)
    if m:
        text = m.group(1)
    tag, _ = split_tag(re.sub(r"[^a-z0-9._-]", "", text.lower())[:40])
    return tag


def search(rows: list[dict], text: str) -> list[dict]:
    """The rows that match what the user typed: the exact ID first (pasted from a visit), else every row whose ID,
    company or job title contains the words."""
    if not (text or "").strip():
        return rows
    tag = tag_in(text)
    exact = [r for r in rows if tag and r["tag"] == tag]
    if exact:
        return exact
    words = _norm(text).split()
    return [r for r in rows if all(w in _norm(" ".join((r["tag"], r["company"], r["title"]))) for w in words)]
