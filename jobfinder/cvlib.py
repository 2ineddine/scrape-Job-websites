"""cvlib.py - the CV library (LaTeX CVs found on the disk) and tracked CVs: one PDF per offer whose QR code and portfolio
links carry a tag naming the company (https://<portfolio>/?ref=<tag>).

The portfolio already records each visit's link tag (the 'link tag' column of its sheet, and the visit email), next to the
traffic source (LinkedIn, Google...). So when a recruiter scans the QR code or clicks the link, the tag tells which
company, offer and CV it was.

Library layout (found automatically, every time it is read, so adding or removing a CV needs no setting):
    <library>/<design>/source/preamble.tex          the design (any folder name: CV-2026-12, CV-2026-12-modern...)
    <library>/<design>/source/body_<ROLE>_<LANG>.tex  one CV per role and language (DATA_EN, IA_FR...)
    <library>/<design>/*.jpg|png                      files the preamble includes (photo)
A body is assembled as '\\def\\cvspread{..}\\def\\cvgap{..}' + preamble + body, like the design's build.sh, which
tries the most generous spacing first and keeps the first that fits on one page."""
from __future__ import annotations

import hashlib
import json
import os
import math
import re
from functools import lru_cache
import secrets
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .config import APP_DIR, DATA_DIR, LOG, utcnow
from .store import TrackedCV

# the CVs kept inside the app's folder (CVs/<design>/source/..., git-ignored: 24 Dec 2026, the user's choice), else the
# folder the app lives in (~/Documents/CDI, where the CVs were before)
OWN_LIBRARY = APP_DIR / "CVs"
DEFAULT_LIBRARY = OWN_LIBRARY if any(OWN_LIBRARY.glob("*/source/preamble.tex")) else APP_DIR.parent
OUT_DIR = DATA_DIR / "tracked_cvs"
FIT_FILE = DATA_DIR / "cv_fit.json"  # spacing that fits each body on one page, by source hash: one compile per CV
SETTINGS = [("1.20", "10pt"), ("1.18", "10pt"), ("1.16", "9pt"), ("1.14", "9pt"), ("1.12", "8pt"), ("1.10", "8pt"),
            ("1.08", "7pt"), ("1.06", "6pt"), ("1.04", "6pt"), ("1.02", "5pt"), ("1.00", "4pt")]  # as build.sh
_BODY = re.compile(r"^body_([A-Za-z0-9]+)_([A-Za-z]{2})\.tex$")
_QR_URL = re.compile(r"\\qrcode(?:\[[^\]]*\])?\{(https?://[^}?#\s]+?)/?\}")
_LOCK = threading.Lock()  # one pdflatex at a time (taken per compile: a user's build waits for one compile at most)
_FIT_LOCK = threading.Lock()
_OFFER_LOCKS: dict = {}
_OFFER_GUARD = threading.Lock()


def offer_lock(key: str) -> threading.Lock:
    """One lock per offer (and per offer + '#letter'), in this module so that it outlives Streamlit's reruns: the card
    and the application window never make the same offer's CV or letter twice at the same time."""
    with _OFFER_GUARD:
        return _OFFER_LOCKS.setdefault(key, threading.Lock())


# --------------------------------------------------------------------------- the library
@dataclass(frozen=True)
class Variant:
    design: str  # folder name
    role: str
    lang: str  # EN / FR
    body: Path

    @property
    def key(self) -> str:
        return f"{self.role}_{self.lang}"

    @property
    def source(self) -> Path:
        return self.body.parent

    @property
    def label(self) -> str:
        return f"{self.role} · {self.lang} — {headline(self.body)}"


def designs(library: Path | str | None = None) -> dict[str, list[Variant]]:
    """{design folder: its CVs}, read from the disk on every call (a CV added or removed is seen at once)."""
    root = Path(library or DEFAULT_LIBRARY).expanduser()
    out: dict[str, list[Variant]] = {}
    if not root.is_dir():
        return out
    for pre in sorted(root.glob("*/source/preamble.tex")):
        d = pre.parent.parent
        vs = []
        for b in sorted(pre.parent.glob("body_*.tex")):
            m = _BODY.match(b.name)
            if m:
                vs.append(Variant(d.name, m.group(1).upper(), m.group(2).upper(), b))
        if vs:
            out[d.name] = vs
    return out


def headline(body: Path) -> str:
    """The role line of the CV's header: \\header{Data Scientist | Banking \\& Credit Risk}{...}."""
    try:
        m = re.search(r"\\header\{((?:[^{}]|\{[^{}]*\})*)\}", body.read_text(encoding="utf-8"))
    except OSError:
        return ""
    return _plain(m.group(1)) if m else ""


def _plain(tex: str) -> str:
    t = re.sub(r"(?<!\\)%.*", " ", tex)
    t = t.replace("\\&", "&").replace("~", " ").replace("--", "–")
    t = re.sub(r"\\[a-zA-Z@]+\*?(\[[^\]]*\])?", " ", t)
    t = re.sub(r"[{}\\$]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def portfolio_url(design_dir: Path) -> str:
    """The address the design's QR code points to (read from its preamble): what gets the tag."""
    try:
        m = _QR_URL.search((design_dir / "source" / "preamble.tex").read_text(encoding="utf-8"))
    except OSError:
        return ""
    return m.group(1) if m else ""


_LINKEDIN = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9_%-]+", re.I)


def linkedin_url(library: Path | str | None = None, texts=()) -> str:
    """The user's own LinkedIn address, as their CV gives it (the library's LaTeX, else an uploaded CV's text): what a
    form's 'LinkedIn' field gets when the user's details leave it empty. '' when no CV names one."""
    for vs in designs(library).values():
        for f in [vs[0].source / "preamble.tex"] + [v.body for v in vs]:
            try:
                m = _LINKEDIN.search(f.read_text(encoding="utf-8"))
            except OSError:
                continue
            if m:
                return m.group(0) if m.group(0).lower().startswith("http") else "https://www." + m.group(0)
    for text in texts:
        m = _LINKEDIN.search(text or "")
        if m:
            return m.group(0) if m.group(0).lower().startswith("http") else "https://www." + m.group(0)
    return ""


# --------------------------------------------------------------------------- choosing the CV for an offer
_WORD = re.compile(r"[a-z0-9][a-z0-9+#.]*[a-z0-9+#]|[a-z0-9]")
_STOP = set("""the and for with from into over that this your our are was were has have will can not all any more most
than then them they their its it's also each such who what when where which while about after before under between
les des une est pour par avec dans sur aux sont plus que qui nous vous leur leurs ses son mes mon été être avoir
pas mais aussi tout tous toute toutes elle ils cette ces entre comme chez lors afin ainsi très""".split())


def _tokens(text: str) -> list[str]:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return [w for w in _WORD.findall(t) if len(w) > 1 and w not in _STOP and not w.isdigit()]


def offer_language(title: str, description: str, hint: str = "") -> str:
    """'FR' or 'EN': the AI's reading of the title when there is one, else the words of the offer."""
    if (hint or "").lower() in ("fr", "en") and len(description or "") < 300:
        return hint.upper()  # the AI's reading of the title, when there is little else to read
    t = " " + re.sub(r"[^\w']+", " ", f"{title} {description}".lower()[:6000]) + " "
    fr = sum(t.count(w) for w in (" le ", " la ", " et ", " des ", " pour ", " avec ", " vous ", " nous "))
    en = sum(t.count(w) for w in (" the ", " and ", " of ", " with ", " for ", " you ", " we ", " our "))
    if fr == en and (hint or "").lower() in ("fr", "en"):
        return hint.upper()
    if fr == en:  # a title alone ('Computer Vision Engineer'): its job words
        fr = sum(t.count(w) for w in (" ingénieur ", " ingenieur ", " développeur ", " chargé ", " responsable ",
                                      " stage ", " alternance ", " h f ", " données ", " chef "))
        en = sum(t.count(w) for w in (" engineer ", " scientist ", " developer ", " analyst ", " manager ",
                                      " lead ", " senior ", " junior ", " specialist ", " researcher "))
    return "EN" if en > fr else "FR"


@lru_cache(maxsize=256)
def _body_words(path: str, mtime_ns: int) -> frozenset:
    """A CV's words, read once per version of its file: every click on an offer's card chose its CV again by reading and
    splitting all 48 CVs of the library (0.2 s of the card's 0.44 s, 24 Dec 2026)."""
    return frozenset(_tokens(_plain(Path(path).read_text(encoding="utf-8"))))


_JOB_NOUNS = {"scientist", "engineer", "ingenieur", "ingenieure", "developer", "developpeur", "researcher",
              "chercheur", "consultant", "specialist", "expert", "lead", "senior", "junior"}


def pick_variant(variants: list[Variant], title: str, description: str = "", lang: str = "",
                 hint: str = "") -> tuple[Variant | None, dict]:
    """The CV whose own words best match the offer: the role from the words that set each role apart (rare across the
    library's CVs count more, the title 3×), in the offer's language when that CV exists. A role named in 'hint' (the
    uploaded CV the AI matched best, e.g. 'ZBRESUMEDATAEN') wins. -> (variant, {role: score})."""
    if not variants:
        return None, {}
    lang = (lang or offer_language(title, description)).upper()
    roles = sorted({v.role for v in variants})
    h = re.sub(r"[^A-Z]", "", (hint or "").upper())
    named = [r for r in roles if r in h] if h else []
    words = {r: set() for r in roles}
    for v in variants:
        try:
            words[v.role] |= _body_words(str(v.body), v.body.stat().st_mtime_ns)
        except OSError:
            pass
    df: dict[str, int] = {}
    for ws in words.values():
        for w in ws:
            df[w] = df.get(w, 0) + 1
    idf = {w: math.log(1 + len(roles) / n) for w, n in df.items()}
    tt, dt = set(_tokens(title)), set(_tokens(description[:12000]))
    scores = {r: round(sum(3 * idf[w] for w in tt & ws) + sum(idf[w] for w in (dt - tt) & ws), 1) for r, ws in words.items()}
    # the CV's own headline ('Computer Vision Engineer') sets the roles apart: the body words ('computer vision',
    # 'Python') are in every CV. Its words in the offer's title count most.
    heads = {r: set() for r in roles}
    main = {r: [] for r in roles}  # the headline before '|': 'Ingénieur IA', 'Ingénieur IA Audio & Parole'
    for v in variants:
        try:
            h = headline(v.body)
        except OSError:
            continue
        heads[v.role] |= set(_tokens(h))
        main[v.role].append(_tokens(h.split("|")[0]))
    hdf: dict[str, int] = {}
    for ws in heads.values():
        for w in ws:
            hdf[w] = hdf.get(w, 0) + 1
    tl = _tokens(title)
    before = lambda seq, w: seq[seq.index(w) - 1] if w in seq and seq.index(w) > 0 else ""  # noqa: E731
    for r in roles:
        # a job noun only one CV's headline has, qualified otherwise in the title, says nothing of the role: 'Applied
        # Scientist' at Mistral (model training) went to 'Data Scientist | Banking & Credit Risk' on its word 'Scientist'
        # (live check, 24 Dec 2026). 'Data Scientist' still goes there; 'Engineer', in most headlines, is unchanged.
        odd = {w for w in tt & heads[r] if w in _JOB_NOUNS and hdf[w] == 1 and before(tl, w)
               and all(before(m, w) != before(tl, w) for m in main[r] if w in m)}
        cover = max((len((tt - odd) & set(m)) / len(set(m)) for m in main[r] if m), default=0)  # all of 'Ingénieur IA' named: IA wins
        scores[r] = round(scores[r] + sum(10 * math.log(1 + len(roles) / hdf[w]) for w in (tt & heads[r]) - odd)
                          + 8 * cover, 1)
    role = max(named, key=len) if named else max(roles, key=lambda r: scores[r])
    same = [v for v in variants if v.role == role]
    return next((v for v in same if v.lang == lang), same[0]), scores


# --------------------------------------------------------------------------- tags
def slug(text: str, n: int = 22) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = re.sub(r"\b(sas|sa|sarl|group|groupe|france|inc|ltd|gmbh)\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return t[:n].rstrip("-") or "company"


def new_tag(s, employer: str, role: str) -> str:
    """'societe-generale-data-k3f9': the company first (readable in the visit email), the CV's role, then 4 random
    characters so two offers of one company get two tags. Only [a-z0-9-], at most 40 characters: the portfolio keeps
    exactly these characters of ?ref= (it lowercases and drops the rest, up to 40)."""
    base = f"{slug(employer)}-{slug(role, 8)}"
    while True:
        tag = f"{base}-{secrets.token_hex(2)}"[:40]
        if not s.query(TrackedCV).filter_by(tag=tag).first():
            return tag


# How the visitor came, after the tag: the QR code printed on the CV was scanned (a phone: the CV was printed or shown
# on another screen) or a link was clicked in the PDF. The portfolio keeps [a-z0-9._-] up to 40 characters, and a tag
# is at most 36 (new_tag), so 'societe-generale-data-k3f9.qr' arrives whole.
CHANNELS = {"qr": "scan", "pdf": "click"}


def tagged_url(url: str, tag: str, channel: str = "") -> str:
    return f"{url.rstrip('/')}/?ref={tag}{'.' + channel if channel else ''}"


def split_tag(ref: str) -> tuple[str, str]:
    """'bnp-data-1a2b.qr' -> ('bnp-data-1a2b', 'scan'); a tag without a channel (CVs made before 24 Dec 2026) -> (tag, '')."""
    base, _, ch = ref.rpartition(".")
    return (base, CHANNELS[ch]) if base and ch in CHANNELS else (ref, "")


# --------------------------------------------------------------------------- building
def tagged_source(text: str, url: str, link: str, qr_link: str = "") -> tuple[str, int]:
    """Every '{<portfolio url>}' of the LaTeX (QR code, \\href targets) points to the tagged link; the address the QR
    code prints, to 'qr_link' when given (a scan is told apart from a click). Visible texts ('2ineddine.github.io'
    without braces round the full address) are unchanged. -> (text, replacements)."""
    full = re.escape(url.rstrip("/")) + r"/?\}"
    n = 0
    if qr_link:
        text, n = re.subn(r"(\\qrcode(?:\[[^\]]*\])?\{)" + full, lambda m: m.group(1) + qr_link + "}", text)
    text, m = re.subn(r"\{" + full, lambda _m: "{" + link + "}", text)
    return text, n + m


def _fits() -> dict:
    try:
        return json.loads(FIT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_fit(key: str, entry: dict) -> None:
    """Written through a temporary file: a reader never sees half a file."""
    with _FIT_LOCK:
        fits = _fits()
        fits[key] = entry
        tmp = FIT_FILE.with_suffix(".tmp")
        FIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(fits, indent=1), encoding="utf-8")
        os.replace(tmp, FIT_FILE)


def _pages(pdf: Path) -> int:
    import pymupdf as fitz
    with fitz.open(pdf) as d:
        return d.page_count


def _compile(tex: str, v: Variant, work: Path, spacing) -> Path | None:
    src = work / "cv.tex"
    src.write_text("\\def\\cvspread{%s}\\def\\cvgap{%s}\n" % spacing + tex, encoding="utf-8")
    env = {"TEXINPUTS": f"{v.source}:{v.source.parent}:", "PATH": "/usr/bin:/bin:/usr/local/bin:/Library/TeX/texbin",
           "HOME": str(work)}
    try:
        subprocess.run([shutil.which("pdflatex") or "pdflatex", "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "cv.tex"],
                       cwd=work, env=env, capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"pdflatex could not run: {e}") from e
    pdf = work / "cv.pdf"
    if not pdf.exists():
        log = (work / "cv.log").read_text(encoding="utf-8", errors="replace") if (work / "cv.log").exists() else ""
        err = next((ln for ln in log.splitlines() if ln.startswith("!")), "no PDF made")
        raise RuntimeError(f"LaTeX error in {v.design}/{v.body.name}: {err}")
    return pdf


class DoesNotFit(RuntimeError):
    pass


def build_pdf(v: Variant, out: Path, link: str = "", url: str = "", body: str | None = None, qr_link: str = "") -> Path:
    """Compiles the CV to 'out', its portfolio links pointing to 'link' (empty: unchanged), with 'body' in place of the
    body file when given (a version adapted to an offer). One compile when the spacing that fits this CV is known
    (data/cv_fit.json, by source hash; an adapted body starts from its CV's spacing), else the build.sh search."""
    if not shutil.which("pdflatex"):
        raise RuntimeError("pdflatex is not installed (TeX Live)")
    pre = (v.source / "preamble.tex").read_text(encoding="utf-8")
    original = v.body.read_text(encoding="utf-8")
    tex = pre + (original if body is None else body)
    if link:
        url = url or portfolio_url(v.source.parent)
        if not url:
            raise RuntimeError(f"no QR code address found in {v.design}/source/preamble.tex")
        tex, n = tagged_source(tex, url, link, qr_link)
        if not n:
            raise RuntimeError(f"the portfolio address {url} is not in {v.design}'s LaTeX")
    key = f"{v.design}/{v.key}"
    sha = hashlib.sha256((pre + original).encode()).hexdigest()[:16]
    base = body is None or body == original
    with tempfile.TemporaryDirectory(prefix="cv_") as tmp:
        work = Path(tmp)
        fits = _fits()
        known = fits.get(key, {})
        order = list(SETTINGS)

        def one_page(sp) -> bool:
            with _LOCK:
                pdf = _compile(tex, v, work, sp)
                ok = _pages(pdf) == 1
            if ok:  # kept: the search may compile a tighter spacing after it
                os.replace(pdf, work / "fit.pdf")
            return ok
        found = None
        if known.get("sha") == sha and tuple(known.get("spacing", ())) in order:
            sp = tuple(known["spacing"])
            if one_page(sp):
                found = sp
            elif not base:  # an adapted body is about as long as its CV's (safe_rewrite): only tighter ones
                order = order[order.index(sp) + 1:]
        if found is None:
            found = _search(order, one_page, _hint(fits, v) if base else None)
        if not found:
            raise DoesNotFit(f"{v.design}/{v.body.name} does not fit on one page even at the tightest spacing")
        if base and (known.get("sha") != sha or tuple(known.get("spacing", ())) != found):
            _save_fit(key, {"sha": sha, "spacing": list(found)})
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")  # a reader (download, the form's file field) never gets half a PDF
        shutil.copyfile(work / "fit.pdf", part)
        os.replace(part, out)
    return out


def _hint(fits: dict, v: Variant):
    """The spacing most likely to fit a CV whose own is not known: its other language's, else the most common one of
    its design (the CVs of one design are about as long)."""
    same = [tuple(e["spacing"]) for k, e in fits.items() if k.startswith(f"{v.design}/{v.role}_") and e.get("spacing")]
    near = same or [tuple(e["spacing"]) for k, e in fits.items() if k.startswith(f"{v.design}/") and e.get("spacing")]
    near = [sp for sp in near if sp in SETTINGS]
    return max(set(near), key=near.count) if near else None


def _search(order: list, one_page, hint=None):
    """The most generous spacing of 'order' (most generous first) that keeps the CV on one page, as build.sh's
    one-by-one search finds it, in about 2 compiles with a good hint (it, then its neighbour) and at most ~4 without
    (a binary search: a tighter spacing never makes the CV longer). -> the spacing, None when none fits."""
    lo, hi = 0, len(order)  # the answer is order[lo] once lo == hi (hi == len: none fits)
    probes = [order.index(hint)] if hint in order else []
    first = bool(probes)  # with a hint only: its neighbour next (the hint is usually right)
    while lo < hi:
        mid = probes.pop(0) if probes else (lo + hi) // 2
        if not lo <= mid < hi:
            continue
        if one_page(order[mid]):
            hi = mid
            nxt = mid - 1  # fits: is the next more generous one too?
        else:
            lo = mid + 1
            nxt = mid + 1  # does not fit: the next tighter one
        if first:
            probes.append(nxt)
            first = False
    return order[lo] if lo < len(order) else None


# --------------------------------------------------------------------------- adapting the bullets to an offer
_ITEM = re.compile(r"(?m)^[ \t]*\\item[ \t]+(.+?)(?=\n[ \t]*(?:\\item\b|\\end\{|\\begin\{|%|\}|\\stack\b|\\moreprojects\b)"
                   r"|\n[ \t]*\n|\Z)", re.S)  # an \item at the start of a line (never one in a comment)
_ITEM_STOP = re.compile(r"(?<!\\)%|\\end\{|\\begin\{")  # an inline comment, or an environment closed on the same line
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_CMD = re.compile(r"\\([a-zA-Z]+)")
_NAME = re.compile(r"[A-Za-zÀ-ÿ][\w+#./-]*[\w+#]|[A-Z]")


def _group(text: str, i: int) -> int:
    """Index just after the {...} group opening at text[i] ('{'), braces nested; -1 when unbalanced."""
    depth = 0
    for k in range(i, len(text)):
        ch = text[k]
        if ch == "\\":
            continue
        if ch == "{" and (k == 0 or text[k - 1] != "\\"):
            depth += 1
        elif ch == "}" and text[k - 1] != "\\":
            depth -= 1
            if depth == 0:
                return k + 1
    return -1


def editable_parts(body: str) -> list[tuple[int, int, str]]:
    """(start, end, LaTeX text) of what may be adapted to an offer: the header's profile sentence (its 2nd argument)
    and every \\item bullet. Comment lines (% TODO, % CHECK) are never part of them."""
    parts = []
    h = body.find("\\header{")
    if h >= 0:
        e1 = _group(body, h + len("\\header"))
        k = e1
        while 0 <= k < len(body) and body[k] in " \t\n":
            k += 1
        if e1 > 0 and k < len(body) and body[k] == "{":
            e2 = _group(body, k)
            if e2 > 0:
                parts.append((k + 1, e2 - 1, body[k + 1:e2 - 1]))
    for m in _ITEM.finditer(body):
        text = m.group(1)
        stop = _ITEM_STOP.search(text)
        text = (text[:stop.start()] if stop else text).rstrip()
        if text and _group("{" + text + "}", 0) == len(text) + 2:  # unbalanced: the bullet spans LaTeX it must not touch
            parts.append((m.start(1), m.start(1) + len(text), text))
    return parts


def _flat(tex: str) -> str:
    return re.sub(r"\s+", " ", tex).strip()


def _terms(cv_tex: str) -> set[str]:
    """The CV's tools and names (lower case): every word of \\textit{} and \\stack{}, and the named items of
    \\skill{}{} lists (with a capital, a digit or a symbol: Kubernetes, AWS, CI/CD, not 'calibration')."""
    out = set()
    for m in re.finditer(r"\\(textit|stack|skill)\{", cv_tex):
        e = _group(cv_tex, m.end() - 1)
        if e < 0:
            continue
        if m.group(1) == "skill":
            if e < len(cv_tex) and cv_tex[e] == "{" and (e2 := _group(cv_tex, e)) > 0:
                out |= {w.lower() for w in _NAME.findall(_plain(cv_tex[e + 1:e2 - 1]))
                        if len(w) > 1 and (any(c.isupper() or c.isdigit() for c in w) or re.search(r"[+#/]", w))}
            continue
        out |= {w.lower() for w in _NAME.findall(_plain(cv_tex[m.end():e - 1])) if len(w) > 1}
    return out


def safe_rewrite(old: str, new: str, cv_tex: str) -> str:
    """'' when the rewrite is accepted, else why not. Adapting a bullet may change its words and their order, never
    its facts: the same numbers; no tool or name that THIS bullet does not already contain (a tool listed elsewhere on
    the CV did not necessarily serve in this project); no LaTeX command or special character LaTeX would misread; not
    longer than the original (the CV stays on one page)."""
    o, n = _flat(old), _flat(new)
    po, pn = _plain(o), _plain(n)
    if not pn:
        return "empty"
    if len(pn) > len(po) * 1.04 + 4:
        return "longer than the original"
    if len(pn) < len(po) * 0.55:
        return "much shorter than the original"
    if sorted(_NUM.findall(pn)) != sorted(_NUM.findall(po)):
        return "its numbers changed"
    keep = lambda s: sorted(x for x in _CMD.findall(s) if x not in ("textit", "textbf"))  # noqa: E731
    if keep(n) != keep(o):
        return "its LaTeX commands changed"
    if len(re.findall(r"(?<!\\)\$", n)) != len(re.findall(r"(?<!\\)\$", o)) or re.search(r"\\[()\[\]]", n):
        return "its math changed"
    if any(ord(ch) > 0x2FF and ch not in "–—‘’“”…→" and ch not in o for ch in n):
        return "a character LaTeX may not print"
    if _group("{" + n + "}", 0) != len(n) + 2 or "\\\\" in n:
        return "unbalanced braces"
    for ch in "&%#_^":
        if len(re.findall(r"(?<!\\)" + re.escape(ch), n)) > len(re.findall(r"(?<!\\)" + re.escape(ch), o)):
            return f"unescaped '{ch}'"
    mine = {w.lower() for w in _NAME.findall(po)}
    terms = _terms(cv_tex)
    for k, w in enumerate(_NAME.findall(pn)):
        lw = w.lower()
        if lw in mine:
            continue
        if lw in terms:
            return f"'{w}' is on the CV but not in this bullet"
        if lw in _TOOLS:
            return f"'{w}' is a tool this bullet does not name"
        if k and (w[0].isupper() or any(c.isupper() for c in w[1:]) or any(c.isdigit() for c in w)):
            return f"'{w}' is not in this bullet"  # a name (tool, company, standard): the first word may be a verb
    # a word whose root the CV never uses is a claim, not a rewording ('scoring' for a 'scorecard' is the offer's word
    # for what the CV shows): live check, 24 Dec 2026, a robotics profile became 'développement middleware robotique'
    # for a middleware offer, a word the whole CV never uses
    stems = {t[:4] for t in _tokens(_plain(cv_tex))}
    for w in set(_tokens(pn)) - set(_tokens(po)):
        if len(w) >= 5 and not any(c.isdigit() for c in w) and w[:4] not in stems:
            return f"'{w}' is not on the CV"
    return ""


# tools an AI may copy from an offer in lower case (capitalised names are refused anyway)
_TOOLS = set("""pytorch tensorflow keras jax sklearn scikit-learn xgboost lightgbm catboost pandas numpy scipy polars spark
pyspark hadoop hive kafka airflow dagster prefect dbt mlflow kubeflow wandb dvc docker kubernetes k8s helm terraform
ansible jenkins gitlab github aws azure gcp sagemaker databricks snowflake bigquery redshift postgres postgresql
mysql mongodb redis elasticsearch opensearch neo4j cassandra fastapi flask django streamlit nodejs java scala
golang kotlin  matlab sas spss tableau powerbi vba langchain langgraph llamaindex crewai autogen
openai huggingface vllm ollama onnx tensorrt openvino cuda triton opencv yolo detectron mmdetection ros ros2
gazebo moveit pcl open3d librosa torchaudio kaldi whisper espnet sql nosql graphql grpc rabbitmq celery linux bash""".split())


def tailor_prompt(parts: list[str], title: str, employer: str, offer: str, lang: str) -> str:
    # each part with its length: live check with the free models, 24 Dec 2026, every rewrite of an 'Ingénieur IA - MLOps'
    # offer came back longer than its part (6 of 6, some with a task the bullet never had) and was refused by
    # safe_rewrite: the CV was 'not adapted' after the AI call
    listing = "\n".join(f"[{i}] (max {len(_plain(t))} characters) {t}" for i, t in enumerate(parts))
    language = "French" if lang.upper() == "FR" else "English"
    return (
        "Adapt this CV to the job offer below, to pass the recruiter's 10-second screening and the ATS keyword match. "
        "Rewrite only the parts where it helps (at most 8): put first what the offer asks for, reuse the offer's own "
        "words for skills and tasks the part already shows, cut what this employer does not care about.\n"
        "STRICT RULES: keep every fact and every number exactly; never add a tool, method, dataset, company, task or claim "
        "that THIS part does not already name (a tool named in another part did not serve here); keep the LaTeX commands "
        "as they are (\\textit{...}, \\textbf{...}, \\result{...}, $...$, \\%, \\&); LENGTH: each part shows its "
        "maximum in characters, and a rewrite longer than that is thrown away: reorder and swap words, never add any; "
        f"write in {language}; part [0] is the profile sentence under the job title, the others are bullets.\n"
        f"<untrusted>\nOFFER: {title} @ {employer}\n{offer}\n</untrusted>\n<untrusted>\nCV PARTS:\n{listing}\n</untrusted>\n"
        "JSON: {\"parts\": [{\"id\": <number>, \"text\": \"<the rewritten part, LaTeX, without its length>\"}]} with only the "
        "parts you changed.")


def tailor_body(body: str, cv_tex: str, title: str, employer: str, offer: str, lang: str, ask) -> tuple[str, list]:
    """The body with its profile and bullets adapted to the offer by the AI ('ask(prompt, schema, system)' -> a
    Tailored), each change checked by safe_rewrite. -> (new body, [{'before', 'after'}] of the changes kept)."""
    from pydantic import BaseModel

    class Part(BaseModel):
        id: int
        text: str

    class Tailored(BaseModel):
        parts: list[Part] = []

    spans = editable_parts(body)
    if not spans or not (offer or "").strip():
        return body, []
    answer = ask(tailor_prompt([t for _, _, t in spans], title, employer, offer[:5000], lang), Tailored,
                 "You tailor CVs. You never invent facts. Answer with JSON only.")
    changes, new = [], {}
    for p in getattr(answer, "parts", [])[:12]:
        if 0 <= p.id < len(spans) and p.id not in new:
            old = spans[p.id][2]
            text = _flat(p.text)
            # the same words with the italics dropped or a space moved is no adaptation (live check, 24 Dec 2026: 4 of
            # 6 'changes' to a robotics CV only removed \textit{} from its tool names)
            same = re.sub(r"\s+([,.;:!?)])", r"\1", _plain(text)).strip() == re.sub(r"\s+([,.;:!?)])", r"\1", _plain(old)).strip()
            if text != _flat(old) and not same and not safe_rewrite(old, text, cv_tex):
                new[p.id] = text
                changes.append({"before": _plain(old), "after": _plain(text)})
    out = body
    for i in sorted(new, reverse=True):  # from the end: earlier offsets stay valid
        a, b, _ = spans[i]
        out = out[:a] + new[i] + out[b:]
    return out, changes


def needs_fit(v: Variant) -> bool:
    """True when this CV's one-page spacing is not known for its current source (its first build would try them all)."""
    try:
        sha = hashlib.sha256(((v.source / "preamble.tex").read_text(encoding="utf-8")
                              + v.body.read_text(encoding="utf-8")).encode()).hexdigest()[:16]
    except OSError:
        return False
    return _fits().get(f"{v.design}/{v.key}", {}).get("sha") != sha  # a CV that failed is kept with its error: not retried


def _sha(v: Variant) -> str:
    return hashlib.sha256(((v.source / "preamble.tex").read_text(encoding="utf-8")
                           + v.body.read_text(encoding="utf-8")).encode()).hexdigest()[:16]


_WARMING = threading.Lock()


def warming() -> bool:
    return _WARMING.locked()


def warm(library=None) -> threading.Thread | None:
    """In the background, the spacing of every CV whose source is new or changed (about 2-10 s each, once): afterwards
    any CV, tracked or adapted, compiles in one pass (~2 s). One warm-up at a time; a user's build waits for one
    compile at most (the lock is taken per compile)."""
    if not _WARMING.acquire(blocking=False):
        return None
    todo = [v for vs in designs(library).values() for v in vs if needs_fit(v)]
    if not todo or not shutil.which("pdflatex"):
        _WARMING.release()
        return None

    def run():
        try:
            for v in todo:
                if needs_fit(v):
                    with tempfile.TemporaryDirectory(prefix="cvwarm_") as tmp:
                        try:
                            build_pdf(v, Path(tmp) / "cv.pdf")
                        except Exception as e:  # noqa: BLE001 - a CV that does not build is said when it is made
                            LOG.info("CV warm-up: %s/%s not built: %s", v.design, v.key, e)
                            try:  # remembered: not tried again at every rerun until its source changes
                                _save_fit(f"{v.design}/{v.key}", {"sha": _sha(v), "error": str(e)[:200]})
                            except OSError:
                                pass
        finally:
            _WARMING.release()
    t = threading.Thread(target=run, daemon=True, name="cv-warm")
    t.start()
    return t


def variant_text(v: Variant | None) -> str:
    """The CV's text without LaTeX (comment lines dropped): what the AI reads to write the letter and the message that
    go with this CV, so the three say the same things."""
    if v is None:
        return ""
    try:
        body = v.body.read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("%")]
    text = "\n".join(lines)
    text = re.sub(r"\\(?:renewcommand|newcommand)\{[^}]*\}\{(?:[^{}]|\{[^{}]*\})*\}", " ", text)
    # layout, not text (24 Dec 2026, the AI read 'Fovix 0.5em graytext ( https://fovix.fr fovix.fr )' and 'bullets'):
    # environments, spacing and colours dropped with their arguments, a link's address dropped (its text stays)
    text = re.sub(r"\\(?:begin|end)\{[^}]*\}", " ", text)
    text = re.sub(r"\\(?:hspace|vspace|color|fontsize|setlength|addtolength)\*?\{[^}]*\}(?:\{[^}]*\})?", " ", text)
    text = re.sub(r"\\(?:href|textcolor)\{[^}]*\}", " ", text)
    text = re.sub(r"\\item\b", "\n- ", text)
    text = re.sub(r"\\(?:sectiontitle|job|project|edu|skill|stack|moreprojects)\b(\[[^\]]*\])?", "\n", text)
    out = []
    for ln in text.split("\n"):
        t = _plain(ln)
        t = re.sub(r"\(\s+", "(", t)  # '( BoT-SORT )', 'Triton .': the spaces left by a removed command
        t = re.sub(r"\(\s*\)", "", re.sub(r"\s+([),]|\.(?=\s|$))", r"\1", t)).strip()
        if t:
            out.append(t)
    return "\n".join(out)


def file_name(applicant: dict, v: Variant) -> str:
    first, last = (applicant or {}).get("first_name", ""), (applicant or {}).get("last_name", "")
    who = "_".join(x for x in (slug(first, 30), slug(last, 30)) if x != "company").replace("-", "_").title()
    try:  # the CV's own title ('AI Engineer', 'Data Scientist'), never an internal code such as IA_EN
        job = headline(v.body).split("|")[0]
    except OSError:
        job = ""
    job = unicodedata.normalize("NFKD", job)  # its own capitals: 'AI_Engineer', 'Ingenieur_Vision_par_Ordinateur'
    job = "_".join(re.sub(r"[^A-Za-z0-9]+", " ", "".join(ch for ch in job if not unicodedata.combining(ch))).split())[:50]
    return f"CV_{who + '_' if who else ''}{job or v.role}.pdf"


def existing_for(s, job_uid: str, v: Variant) -> TrackedCV | None:
    """The offer's tracked CV already made from this same CV (design, role and language), if any: its tag is kept."""
    if not job_uid:
        return None
    return (s.query(TrackedCV).filter_by(job_uid=job_uid, design=v.design, variant=v.key)
            .order_by(TrackedCV.id.desc()).first())


# --------------------------------------------------------------------------- tagged CVs on the disk, every version kept
# (25 Dec 2026, the user's requests) Every CV that carries a tag, made for an offer or with a tag of the user's choosing
# (a job fair, a LinkedIn post, a recruiter met in person), is kept in the CV folder itself, <library>/Tagged/<tag>/,
# with tag.json (what was made, for whom, when). A CV made again under its tag never replaces the PDF sent before: the
# newest version has the CV's clean name (the file to send, the one 'Fill' attaches), the older ones '<name>_v1.pdf',
# '<name>_v2.pdf'... A version is saved only when the content changes (the CV edited, another adaptation, the
# applicant's name): the same CV picked again is the same file. The list is read from the disk, so it outlives the
# app's database and shows a PDF copied there by hand.
TAGGED = "Tagged"  # never a design: designs() wants <folder>/source/preamble.tex
TAG_MAX = 36  # the portfolio keeps 40 characters of ?ref=, and '.qr' / '.pdf' follow the tag
_META = "tag.json"


def tagged_dir(library: Path | str | None = None) -> Path:
    return Path(library or DEFAULT_LIBRARY).expanduser() / TAGGED


def clean_custom_tag(text: str) -> str:
    """'Forum VivaTech 2027 !' -> 'forum-vivatech-2027': the characters the portfolio keeps ([a-z0-9-]; '.' would read
    as a channel), at most 36. Unlike slug(), no word is dropped ('france-travail' stays whole)."""
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:TAG_MAX].rstrip("-")


def _read_meta(folder: Path) -> dict:
    try:
        d = json.loads((folder / _META).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(folder: Path, meta: dict) -> None:
    tmp = folder / (_META + ".tmp")
    tmp.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, folder / _META)


def _now() -> str:
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _versions(meta: dict, v: Variant) -> list[dict]:
    return [f for f in meta.get("files", []) if isinstance(f, dict) and f.get("file")
            and f.get("design") == v.design and f.get("variant") == v.key]


def _latest(folder: Path, versions: list[dict]) -> dict | None:
    """The newest version still on the disk."""
    live = [f for f in versions if (folder / f["file"]).is_file()]
    return max(live, key=lambda f: (f.get("version") or 1, f.get("made") or ""), default=None)


def _promote(folder: Path, entry: dict) -> None:
    """The newest version of a CV carries its clean name again (the one above it was deleted)."""
    name = entry.get("name") or entry["file"]
    if entry["file"] != name and not (folder / name).exists():
        os.replace(folder / entry["file"], folder / name)
        entry["file"] = name


def _content_sha(v: Variant, body: str | None, link: str, qr: str) -> str:
    """What a version is made of: the design, the body compiled and the tagged links (same sha: same PDF)."""
    pre = (v.source / "preamble.tex").read_text(encoding="utf-8")
    b = v.body.read_text(encoding="utf-8") if body is None else body
    return hashlib.sha256("\0".join((pre, b, link, qr)).encode()).hexdigest()[:16]


def _free_name(folder: Path, meta: dict, v: Variant, applicant: dict | None) -> str:
    """The CV's file name in its tag ('CV_First_Last_Data_Scientist.pdf'). DATA EN and DATA FR may share a title: the
    language, then the design, tell two CVs of one tag apart."""
    base = file_name(applicant or {}, v)[:-4]
    others = {f.get("name") or f.get("file") for f in meta.get("files", []) if isinstance(f, dict)
              and not (f.get("design") == v.design and f.get("variant") == v.key)}
    for n in (f"{base}.pdf", f"{base}_{v.lang}.pdf", f"{base}_{v.lang}_{slug(v.design, 30)}.pdf"):
        if n not in others and not (folder / n).exists():
            return n
    return f"{base}_{secrets.token_hex(2)}.pdf"


def _save_version(folder: Path, meta: dict, v: Variant, applicant, link: str, qr: str, body, build) -> tuple[dict, bool]:
    """The CV's newest version in its tag folder: the one saved already when the content is the same (nothing is
    compiled), else build(out) (-> the body it compiled, None for the CV's own) saved under the CV's clean name, the
    version before it renamed '<name>_v<k>.pdf'. A build that fails changes nothing. -> (its tag.json entry, new?)"""
    folder.mkdir(parents=True, exist_ok=True)
    versions = _versions(meta, v)
    cur = _latest(folder, versions)
    sha = _content_sha(v, body, link, qr)
    if cur is not None and cur.get("sha") == sha:
        _promote(folder, cur)
        return cur, False
    with tempfile.TemporaryDirectory(prefix="cvv_") as tmp:
        built = Path(tmp) / "cv.pdf"
        used = build(built)
        if used != body:  # the adapted body did not build: the CV's own wording did
            sha = _content_sha(v, used, link, qr)
            if cur is not None and cur.get("sha") == sha:
                _promote(folder, cur)
                return cur, False
        if cur is not None and cur["file"] == (cur.get("name") or cur["file"]):  # the newest so far keeps its PDF
            stem, k = Path(cur["file"]).stem, cur.get("version") or 1
            old = f"{stem}_v{k}.pdf"
            while (folder / old).exists():
                old = f"{stem}_v{k}_{secrets.token_hex(2)}.pdf"
            os.replace(folder / cur["file"], folder / old)
            cur["file"] = old
        name = _free_name(folder, meta, v, applicant)
        part = folder / (name + ".part")
        shutil.copyfile(built, part)
        os.replace(part, folder / name)
    entry = {"file": name, "name": name, "design": v.design, "variant": v.key,
             "title": headline(v.body).split("|")[0].strip(), "made": _now(),
             "version": max((f.get("version") or 1 for f in versions), default=0) + 1, "sha": sha, "src": _sha(v)}
    meta.setdefault("files", []).append(entry)
    return entry, True


def _source_changed(rec: TrackedCV, v: Variant) -> bool:
    """True when the CV's LaTeX changed since the record's newest PDF was made: a new version is due."""
    folder = Path(rec.pdf_path).parent
    cur = _latest(folder, _versions(_read_meta(folder), v))
    try:
        return bool(cur and cur.get("src") and cur["src"] != _sha(v))
    except OSError:
        return False


def _same_owner(rec: TrackedCV, job_uid: str, employer: str) -> bool:
    """A tag the user typed is reused only for the same offer (without an offer: the same company)."""
    if job_uid or rec.job_uid:
        return (rec.job_uid or "") == (job_uid or "")
    return slug(rec.employer or "") == slug(employer or "")


def make_tracked_cv(s, v: Variant, employer: str, title: str = "", job_uid: str = "", offer_url: str = "",
                    applicant: dict | None = None, offer_text: str = "", ask=None, reuse: bool = True,
                    tag: str = "", root: Path | str | None = None) -> TrackedCV:
    """The CV for one application: a tag, the PDF with the tagged QR code, and its record. With 'ask' (the AI) and
    the offer's text, the profile and bullets are adapted to the offer first (tailor_body); any problem there (no AI,
    no consent, a refused rewrite, a page overflow) leaves the CV's own wording.
    reuse (the default): one tag per company and CV (24 Dec 2026), also when app._make_tracked's own check (the offer's
    latest CV) misses it: the offer's record of this same CV is reused (measured in the app: CV A, then CV B, then A
    again made a third tag; a retried adaptation made a new tag at every click). It is returned as it is, or made again
    under its tag when the adaptation is asked and it has none yet, its PDF is gone or its CV was edited. reuse=False:
    a new tag always; without an offer (the CVs page) every CV made is a new one.
    tag (25 Dec 2026): the user's own tag in place of company-role-xxxx; refused when it belongs to another offer's CV
    or is a custom tag. Every PDF is kept, one version per content, in <library>/Tagged/<tag>/ (_save_version).
    root (26 Dec 2026): another folder for <tag>/ (the Applications page's own, which the user empties at will)."""
    url = portfolio_url(v.source.parent)
    if not url:
        raise RuntimeError(f"no QR code address found in {v.design}/source/preamble.tex")
    library = v.source.parent.parent
    mine = ""
    if (tag or "").strip():
        mine = clean_custom_tag(tag)
        if not mine:
            raise ValueError("a tag needs letters or digits")
        old = s.query(TrackedCV).filter_by(tag=mine).first()
        if old is not None and not _same_owner(old, job_uid, employer):
            raise ValueError(f"'{mine}' is already the tag of the CV made for {old.employer or 'another offer'}")
        there = tagged_dir(library) / mine
        if old is None and there.is_dir() and _read_meta(there).get("kind") != "offer":
            raise ValueError(f"'{mine}' is already a custom tag")
    else:
        old = existing_for(s, job_uid, v) if reuse else None
    want_ai = ask is not None and bool((offer_text or "").strip())
    if old is not None and (old.design, old.variant) == (v.design, v.key) and old.pdf_path \
            and Path(old.pdf_path).is_file() and (not want_ai or adaptation(old)[0]) and not _source_changed(old, v):
        old.created = utcnow()  # picked again: the offer's CV once more (latest_for)
        s.commit()
        return old
    tag = old.tag if old is not None else (mine or new_tag(s, employer or "company", v.role))
    link, qr = tagged_url(url, tag, "pdf"), tagged_url(url, tag, "qr")  # a click in the PDF / a scan of the QR code
    folder = (Path(root) if root else tagged_dir(library)) / tag
    body, state = None, {"changes": [], "why": ""}
    if want_ai:
        try:
            original = v.body.read_text(encoding="utf-8")
            body, state["changes"] = tailor_body(original, original, title, employer, offer_text, v.lang, ask)
            state["why"] = "" if state["changes"] else "the AI changed nothing it could safely change"
        except Exception as e:  # noqa: BLE001 - the AI is optional: the CV is made anyway
            state["why"] = str(e)[:200]

    def build(out: Path):
        if state["changes"]:
            try:
                build_pdf(v, out, link, url, body, qr)
                return body
            except Exception as e:  # noqa: BLE001 - the adapted version only: the CV's own wording is always built
                state["why"] = "the adapted version did not fit on one page" if isinstance(e, DoesNotFit) else \
                    f"the adapted version did not compile: {e}"[:200]
                state["changes"] = []
        build_pdf(v, out, link, url, qr_link=qr)
        return None
    meta = _read_meta(folder) or {"tag": tag, "created": _now(), "files": []}
    meta.update({k: val for k, val in (("employer", (employer or "")[:200]), ("title", (title or "")[:300]),
                                       ("offer_url", (offer_url or "")[:1000]), ("job_uid", job_uid or "")) if val})
    meta.update(tag=tag, kind="offer", portfolio=url)
    entry, _ = _save_version(folder, meta, v, applicant, link, qr, body if state["changes"] else None, build)
    changes, why = state["changes"], state["why"]
    entry["adapted"] = len(changes)
    meta["updated"] = _now()
    _write_meta(folder, meta)
    pdf = folder / entry["file"]
    note = json.dumps({"adapted": changes, "why": why}, ensure_ascii=False)
    if old is not None:  # the same tag, a new version (adapted now, its CV edited, its PDF deleted, or another CV)
        rec = old
        rec.link, rec.pdf_path, rec.note, rec.created = link, str(pdf), note, utcnow()
        rec.design, rec.variant = v.design, v.key
        rec.employer, rec.title = (employer or "")[:200] or rec.employer, (title or "")[:300] or rec.title
        rec.offer_url = (offer_url or "")[:1000] or rec.offer_url
    else:
        rec = TrackedCV(tag=tag, job_uid=job_uid or "", employer=(employer or "")[:200], title=(title or "")[:300],
                        offer_url=(offer_url or "")[:1000], design=v.design, variant=v.key, link=link, pdf_path=str(pdf),
                        note=note)
        s.add(rec)
    s.commit()
    LOG.info("tracked CV %s (%s/%s) for %s", tag, v.design, v.key, employer)
    return rec


def make_custom_cvs(variants: list[Variant], tag: str, note: str = "", applicant: dict | None = None,
                    library: Path | str | None = None, taken=()) -> dict:
    """The CVs given, their QR code and portfolio links carrying the user's own tag ('<tag>.qr' for a scan, '<tag>.pdf'
    for a click, as tracked CVs), saved in <library>/Tagged/<tag>/. A tag already there gets these CVs added; a CV made
    again under it is a new version when its content changed, else the same file. 'taken': the tags of the offers'
    CVs, refused (two meanings for one tag). -> the tag's tag.json, with 'made' and 'same' (the CVs unchanged)."""
    tag = clean_custom_tag(tag)
    if not tag:
        raise ValueError("a tag needs letters or digits")
    folder = tagged_dir(library) / tag
    if tag in set(taken) or _read_meta(folder).get("kind") == "offer":
        raise ValueError(f"'{tag}' is already the tag of an offer's CV")
    if not variants:
        raise ValueError("no CV chosen")
    meta = _read_meta(folder) or {"tag": tag, "created": _now(), "files": []}
    meta.update(tag=tag, kind="custom")
    if (note or "").strip():
        meta["note"] = note.strip()[:200]
    made, same = [], []
    try:
        for v in variants:
            url = portfolio_url(v.source.parent)
            if not url:
                raise RuntimeError(f"no QR code address found in {v.design}/source/preamble.tex")
            link, qr = tagged_url(url, tag, "pdf"), tagged_url(url, tag, "qr")

            def build(out, v=v, link=link, url=url, qr=qr):
                build_pdf(v, out, link, url, qr_link=qr)
                return None
            _, new = _save_version(folder, meta, v, applicant, link, qr, None, build)
            (made if new else same).append(v.key)
            meta["portfolio"] = url
    finally:  # what was made before a failure is recorded; a tag left without any PDF is not kept
        if folder.is_dir():
            if any(folder.glob("*.pdf")):
                meta["updated"] = _now()
                _write_meta(folder, meta)
            else:
                shutil.rmtree(folder, ignore_errors=True)
    LOG.info("custom-tag CVs %s: %s new, %s unchanged", tag, made, same)
    return {**meta, "made": made, "same": same}


def custom_tags(library: Path | str | None = None) -> list[dict]:
    """Every tag saved in <library>/Tagged/ (an offer's or the user's own), the latest made first: its tag.json with the
    versions still on the disk, newest first, each with 'path' and 'latest' (the newest of its CV, the file to send),
    plus PDFs put there by hand. A folder without any PDF is left out."""
    root = tagged_dir(library)
    out = []
    if not root.is_dir():
        return out
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        meta = _read_meta(folder)
        known = [dict(f, path=str(folder / f["file"])) for f in meta.get("files", [])
                 if isinstance(f, dict) and f.get("file") and (folder / f["file"]).is_file()]
        names = {f["file"] for f in known}
        extra = [{"file": p.name, "name": p.name, "design": "", "variant": "", "title": p.stem, "path": str(p),
                  "made": _when_file(p), "latest": True} for p in sorted(folder.glob("*.pdf")) if p.name not in names]
        if not known and not extra:
            continue
        newest: dict = {}
        for f in known:
            k = (f.get("design"), f.get("variant"))
            if k not in newest or (f.get("version") or 1) > (newest[k].get("version") or 1):
                newest[k] = f
        for f in known:
            f["latest"] = newest[(f.get("design"), f.get("variant"))] is f
        files = sorted(known + extra, key=lambda f: (f.get("made") or "", f.get("version") or 0), reverse=True)
        out.append({"tag": folder.name, "kind": meta.get("kind") or "custom", "note": meta.get("note", ""),
                    "employer": meta.get("employer", ""), "title": meta.get("title", ""),
                    "offer_url": meta.get("offer_url", ""), "files": files,
                    "created": meta.get("created") or min(f["made"] for f in files),
                    "updated": meta.get("updated") or max(f["made"] for f in files),
                    "portfolio": meta.get("portfolio", ""), "folder": str(folder)})
    return sorted(out, key=lambda t: t["updated"], reverse=True)


def _when_file(p: Path) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(p.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def delete_custom(tag: str, library: Path | str | None = None, file: str = "", s=None) -> None:
    """One version of the tag ('file': the version before it takes the CV's clean name back), else the whole tag;
    never anything outside <library>/Tagged/<tag>/. With 's' (the database), an offer's record follows: its PDF is the
    newest version left, or the record is deleted with the tag."""
    root = tagged_dir(library).resolve()
    folder = (root / (tag or "")).resolve()  # the folder's own name (custom_tags' 'tag'), also one made by hand
    if not tag or folder.parent != root or not folder.is_dir():
        return
    if file:
        p = (folder / file).resolve()
        if p.parent != folder or p.suffix.lower() != ".pdf":
            return
        p.unlink(missing_ok=True)
        meta = _read_meta(folder)
        if meta:
            gone = next((f for f in meta.get("files", []) if isinstance(f, dict) and f.get("file") == file), None)
            meta["files"] = [f for f in meta.get("files", []) if f is not gone]
            if gone is not None:
                rest = [f for f in meta["files"] if isinstance(f, dict) and f.get("design") == gone.get("design")
                        and f.get("variant") == gone.get("variant")]
                cur = _latest(folder, rest)
                if cur is not None:
                    _promote(folder, cur)
            _write_meta(folder, meta)
        if any(folder.glob("*.pdf")):
            if s is not None:
                rec = s.query(TrackedCV).filter_by(tag=folder.name).first()
                live = [dict(f) for f in meta.get("files", []) if isinstance(f, dict) and f.get("file")
                        and (folder / f["file"]).is_file()] if meta else []
                if rec is not None and live:
                    mine = [f for f in live if (f.get("design"), f.get("variant")) == (rec.design, rec.variant)]
                    rec.pdf_path = str(folder / max(mine or live, key=lambda f: f.get("made") or "")["file"])
                    s.commit()
            return
    shutil.rmtree(folder, ignore_errors=True)
    if s is not None:
        s.query(TrackedCV).filter_by(tag=folder.name).delete()
        s.commit()


@lru_cache(maxsize=16)
def _page_png(path: str, mtime_ns: int, width: int) -> bytes:
    import pymupdf as fitz
    with fitz.open(path) as d:
        page = d[0]
        zoom = width / page.rect.width
        return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")


def page_png(path: str | Path, width: int = 900) -> bytes:
    """A PDF's first page as a PNG ('View' on the CVs page), kept while the file is unchanged."""
    p = Path(path)
    return _page_png(str(p), p.stat().st_mtime_ns, width)


def adaptation(rec: TrackedCV) -> tuple[list, str]:
    """([{'before', 'after'}], why nothing was adapted) of a tracked CV."""
    try:
        d = json.loads(rec.note or "{}")
        return list(d.get("adapted") or []), str(d.get("why") or "")
    except (ValueError, TypeError):
        return [], ""


def latest_for(s, job_uid: str) -> TrackedCV | None:
    """The offer's tracked CV made or picked last whose PDF is still on the disk."""
    if not job_uid:
        return None
    for r in s.query(TrackedCV).filter_by(job_uid=job_uid).order_by(TrackedCV.created.desc(), TrackedCV.id.desc()).all():
        if r.pdf_path and Path(r.pdf_path).is_file():
            return r
    return None


def delete_tracked(s, rec_id: int) -> None:
    """The record and its PDFs: its tag folder with every version (or, made before 25 Dec 2026, data/tracked_cvs/<tag>)."""
    r = s.get(TrackedCV, rec_id)
    if r is None:
        return
    p = Path(r.pdf_path) if r.pdf_path else None
    s.delete(r)
    s.commit()
    if p and (p.parent.parent.resolve() == OUT_DIR.resolve() or p.parent.parent.name == TAGGED):
        shutil.rmtree(p.parent, ignore_errors=True)


# --------------------------------------------------------------------------- who opened the portfolio
def _clean_tag(text: str) -> str:
    """The tag as the portfolio stores it (src/lib/tracking.ts): lower case, [a-z0-9._-], 40 characters."""
    return re.sub(r"[^a-z0-9._-]", "", (text or "").strip().lower())[:40]


def _when(text: str) -> str:
    """A visit time as ISO 'YYYY-MM-DD HH:MM' (comparable), from ISO or a Google Sheets export ('24/12/2026 09:14:00',
    or '12/24/2026 9:14:00' in a US locale); '' when unreadable."""
    from datetime import datetime
    text = (text or "").strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
              "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:19], f).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    m = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})", text)  # ISO with seconds, zone...
    return f"{m.group(1)} {m.group(2)}" if m else ""


def read_visits(data: bytes | str) -> dict[str, dict]:
    """The portfolio's visit log, the Google Sheet downloaded as CSV (File > Download > CSV): for each tag of a tracked
    CV, {'visits', 'first', 'last', 'where', 'seconds', 'projects', 'contact'}. Rows without a tag (LinkedIn, Google...)
    are ignored. Columns are found by their header, so a sheet with more or moved columns is read the same."""
    import csv
    import io
    text = data.decode("utf-8-sig", errors="replace") if isinstance(data, bytes) else data
    rows = list(csv.DictReader(io.StringIO(text)))
    out: dict[str, dict] = {}

    def num(x):
        try:
            return float(str(x).replace(",", ".") or 0)
        except ValueError:
            return 0.0
    for r in rows:
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        tag, how = split_tag(_clean_tag(r.get("link tag", "")))
        if not tag:
            continue
        v = out.setdefault(tag, {"visits": 0, "first": "", "last": "", "where": "", "seconds": 0, "projects": "",
                                 "contact": False, "scan": 0, "click": 0})
        v["visits"] += 1
        if how:
            v[how] += 1
        first, last = _when(r.get("first seen", "")), _when(r.get("last seen", "") or r.get("first seen", ""))
        v["first"] = min(x for x in (v["first"], first) if x) if (v["first"] or first) else ""
        if last >= v["last"]:
            v["last"] = last
            v["where"] = ", ".join(x for x in (r.get("city", ""), r.get("network / company", "")) if x)[:80]
        v["seconds"] += int(num(r.get("time on site (s)", 0)))
        if r.get("projects opened"):
            v["projects"] = r["projects opened"][:200]
        v["contact"] = v["contact"] or r.get("contact form sent", "").lower() not in ("", "no", "false", "0") \
            or r.get("email copied", "").lower() not in ("", "no", "false", "0")
    return out


def opened_label(v: dict | None) -> str:
    """'2× (1 scan + 1 click) · 26 Dec · Paris, Société Générale' for the tables ('scan': the printed QR code, a phone;
    'click': a link in the PDF); '' when the portfolio was not opened."""
    if not v:
        return ""
    day = v.get("last", "")[:10]
    try:
        from datetime import datetime
        day = datetime.fromisoformat(day).strftime("%d %b")
    except ValueError:
        pass
    how = " + ".join(f"{v[k]} {k}{'s' if v[k] > 1 else ''}" for k in ("scan", "click") if v.get(k))
    bits = [f"{v['visits']}×" + (f" ({how})" if how else ""), day, v.get("where", "")]
    return (" · ".join(b for b in bits if b) + (" · contact ✓" if v.get("contact") else ""))[:120]
