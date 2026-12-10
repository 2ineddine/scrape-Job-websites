"""website_files.py - the website files, read by themselves (the user's request, 10 Dec 2026).

Every 'websites*.html' next to app.py (websites.html, websites2.html ... websites10.html, any added later) and every file
the user added from the app (kept in data/website_files/, read again at each launch) is one list of career websites.
They are loaded when the app has no website yet (at its launch, which starts a fresh session), or when a file changed and
no offer has been found yet; with results on screen, a changed file is only announced (reloading would clear them). A file
added from the app, or pasted URLs, ADD their websites to the others, results kept."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .config import APP_DIR, DATA_DIR
from .web import extract_urls

EXTRA_DIR = DATA_DIR / "website_files"
PASTED = "pasted_urls.html"
MAX_BYTES = 2_000_000


def _natural(p: Path):
    """websites.html, websites2.html ... websites10.html: by their number, not as text ('10' after '9')."""
    n = re.search(r"(\d+)", p.stem)
    return (int(n.group(1)) if n else 1, p.name.lower())


def website_files(root: Path = None, extra: Path = None) -> list[Path]:
    """The project's website files, then the ones added from the app (added ones in the order they were added)."""
    root, extra = root or APP_DIR, extra or EXTRA_DIR
    own = sorted((p for p in root.glob("websites*.htm*") if p.is_file()), key=_natural)
    added = sorted((p for p in extra.glob("*.htm*") if p.is_file()), key=lambda p: (p.stat().st_mtime_ns, p.name)) \
        if extra.is_dir() else []
    return own + added


def signature(files) -> str:
    """Changes when a file is added, removed or edited."""
    return hashlib.sha1("|".join(f"{p.name}:{p.stat().st_size}:{int(p.stat().st_mtime)}" for p in files).encode()).hexdigest()


def read(files) -> tuple[list[str], dict, list[str]]:
    """-> (every website address, {address: [the files listing it]}, the files skipped: over 2 MB)."""
    origins, skipped = {}, []
    for p in files:
        if p.stat().st_size > MAX_BYTES:
            skipped.append(p.name)
            continue
        for u in extract_urls(p.read_text(encoding="utf-8", errors="replace")):
            origins.setdefault(u, []).append(p.name)
    return list(origins), origins, skipped


def counts(files) -> dict:
    """{file name: number of websites it lists}."""
    return {p.name: len(extract_urls(p.read_text(encoding="utf-8", errors="replace"))) if p.stat().st_size <= MAX_BYTES else 0
            for p in files}


def add_file(name: str, data: bytes, extra: Path = None) -> Path:
    """A file chosen in the app, kept (data/website_files/) so it is read again at each launch. A name already used gets a
    number ('my_sites-2.html'). Read as text only, never executed."""
    extra = extra or EXTRA_DIR
    extra.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", Path(name).stem)[:60] or "websites"
    p, k = extra / f"{stem}.html", 2
    while p.exists():
        p, k = extra / f"{stem}-{k}.html", k + 1
    p.write_bytes(data[:MAX_BYTES])
    return p


def add_pasted(urls: list[str], extra: Path = None) -> Path:
    """Pasted addresses, kept with the ones pasted before (data/website_files/pasted_urls.html)."""
    extra = extra or EXTRA_DIR
    extra.mkdir(parents=True, exist_ok=True)
    p = extra / PASTED
    have = extract_urls(p.read_text(encoding="utf-8")) if p.exists() else []
    every = list(dict.fromkeys(have + list(urls)))
    p.write_text("<html><body>\n" + "\n".join(f'<a href="{u}">{u}</a>' for u in every) + "\n</body></html>\n", encoding="utf-8")
    return p


def remove_file(name: str, extra: Path = None) -> bool:
    """A file added from the app taken away (the project's own files are never removed from the app)."""
    p = (extra or EXTRA_DIR) / Path(name).name
    if p.parent == (extra or EXTRA_DIR) and p.is_file():
        p.unlink()
        return True
    return False


def sync(s, force: bool = False) -> dict:
    """The websites of every file loaded when the app has none, or when a file changed and nothing was found yet (or
    force). -> {'loaded': n websites | None, 'changed': a file changed but results are kept, 'skipped': [names]}."""
    from .store import Job, Source, get_setting, load_new_sources, set_setting, unfinished_scan
    files = website_files()
    sig = signature(files)
    have, found = s.query(Source).count(), s.query(Job).count()
    changed = sig != get_setting(s, "website_files", {}).get("sig", "")
    if not files or unfinished_scan(s):
        return {"loaded": None, "changed": False, "skipped": []}
    if force or not have or (changed and not found):
        urls, origins, skipped = read(files)
        load_new_sources(s, urls, origins)
        set_setting(s, "website_files", {"sig": sig})
        return {"loaded": len(urls), "changed": False, "skipped": skipped}
    return {"loaded": None, "changed": changed, "skipped": []}


def add_now(s, files) -> int:
    """The websites of these files ADDED to the ones loaded (results kept). -> websites added."""
    from .store import Source, add_sources, set_setting
    before = s.query(Source).count()
    urls, origins, _ = read(files)
    add_sources(s, urls, origins)
    set_setting(s, "website_files", {"sig": signature(website_files())})
    return s.query(Source).count() - before
