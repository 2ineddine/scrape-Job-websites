"""cv.py - CV manager (PDF text extraction), CV / job matching with verified evidence, and LaTeX cover letters (French,
or English when the CV sent with it is English)."""
from __future__ import annotations

import hashlib
import html as _html
import os
import re
import shutil
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import DATA_DIR
from .llm import AIError, call_json, require_cv_consent
from .store import CoverLetter, CVDocument, Job
from .trim import essential_text
from .web import norm


# --------------------------------------------------------------------------- CV manager
def extract_cv(data: bytes):
    """-> (text, language, status). Raises ValueError for non-PDF / oversize files."""
    if len(data) > 15 * 1024 * 1024:
        raise ValueError("PDF larger than 15 MB")
    if not data.startswith(b"%PDF"):
        raise ValueError("Not a PDF file")
    import pymupdf as fitz
    doc = fitz.open(stream=data, filetype="pdf")
    if doc.page_count > 30:
        raise ValueError("More than 30 pages")
    text = "\n".join(p.get_text() for p in doc).strip()
    t = " " + norm(text) + " "
    fr = sum(t.count(w) for w in (" le ", " la ", " et ", " des ", " pour ", " avec "))
    en = sum(t.count(w) for w in (" the ", " and ", " of ", " with ", " for ", " in "))
    lang = "fr" if fr > en else "en" if en else "unknown"
    return text, lang, ("ok" if len(text) >= 200 else "needs_ocr")


def _store_pdf(data: bytes) -> tuple[str, Path]:
    sha = hashlib.sha256(data).hexdigest()
    p = DATA_DIR / "cvs" / f"{sha[:24]}.pdf"
    if not p.exists():
        p.write_bytes(data)
        os.chmod(p, 0o444)  # originals are never modified
    return sha, p


def add_cv(s, filename, data: bytes, name=None):
    text, lang, status = extract_cv(data)
    sha, p = _store_pdf(data)
    ex = s.query(CVDocument).filter_by(sha256=sha).first()
    if ex:
        return ex, False
    cv = CVDocument(name=name or Path(filename).stem, filename=filename, sha256=sha, path=str(p), text=text,
                    language=lang, status=status)
    s.add(cv)
    s.commit()
    return cv, True


def replace_cv(s, cv_id, filename, data: bytes):
    cv = s.get(CVDocument, cv_id)
    text, lang, status = extract_cv(data)
    sha, p = _store_pdf(data)
    cv.sha256, cv.path, cv.text, cv.language, cv.status, cv.filename = sha, str(p), text, lang, status, filename
    s.commit()


def delete_cv(s, cv_id):
    """Removes the CV from the app AND its PDF from the disk."""
    cv = s.get(CVDocument, cv_id)
    if cv:
        path = Path(cv.path) if cv.path else None
        s.delete(cv)
        s.commit()
        if path and path.is_file() and path.resolve().parent == (DATA_DIR / "cvs").resolve():
            path.unlink()


# --------------------------------------------------------------------------- matching
RUBRIC = "skills & tools 30, experience 30, research topics 20, education & seniority 10, languages & location 10"


class Evidence(BaseModel):
    requirement: str
    cv_evidence: str


class CVMatch(BaseModel):
    match_score: float = Field(ge=0, le=100)
    matching_skills: list[str] = []
    matching_experience: list[str] = []
    missing_requirements: list[str] = []  # clearly absent / contradicted
    not_evidenced: list[str] = []  # simply not mentioned in the CV
    evidence: list[Evidence] = []
    recommendation: Literal["apply", "maybe", "skip"] = "maybe"
    confidence: float = Field(ge=0, le=1)
    removed_evidence: int = 0

    @field_validator("match_score", mode="before")
    @classmethod
    def _percent(cls, v):  # '0.85' means 85 / 100
        return v * 100 if isinstance(v, (int, float)) and 0 < v <= 1 else v

    @field_validator("confidence", mode="before")
    @classmethod
    def _unit(cls, v):  # '85' means 0.85
        return v / 100 if isinstance(v, (int, float)) and 1 < v <= 100 else v


def _ws(x):
    return re.sub(r"\s+", " ", norm(x))


def verify_evidence(m: CVMatch, cv_text: str) -> CVMatch:
    """Drop any evidence excerpt that is not literally present in the CV (anti-invention guard)."""
    hay, keep = _ws(cv_text), []
    for e in m.evidence:
        if len(_ws(e.cv_evidence)) >= 8 and _ws(e.cv_evidence) in hay:
            keep.append(e)
    m.removed_evidence = len(m.evidence) - len(keep)
    m.evidence = keep
    return m


def _cv_lang(cv) -> str:
    m = re.search(r"(EN|FR)$", re.sub(r"\.\w+$", "", cv.name or ""), re.I)  # ZBRESUMEDATAEN, cv_fr.pdf
    if m:
        return m.group(1).upper()
    from .cvlib import offer_language
    return offer_language("", (cv.text or "")[:3000])


def pick_cv(cvs: list, job: Job):
    """The ONE uploaded CV an offer is compared with, chosen without the AI (no credit spent): a CV in the offer's
    language, the one whose words the offer uses most (rare words count more, the title 3 times)."""
    if len(cvs) <= 1:
        return cvs[0] if cvs else None
    import math
    from collections import Counter

    from .cvlib import _tokens, offer_language
    ti = (job.extra or {}).get("title_info") or {}
    lang = offer_language(job.title or "", job.description or "", ti.get("lang", ""))
    pool = [c for c in cvs if _cv_lang(c) == lang] or cvs
    words = {c.name: set(_tokens(c.text or "")) for c in pool}
    df = Counter(w for ws in words.values() for w in ws)
    query = _tokens(job.title or "") * 3 + _tokens((job.description or "")[:6000])

    def score(c):
        return sum(math.log((len(pool) + 1) / (df[w] + 0.5)) for w in query if w in words[c.name])
    return max(pool, key=score)


def match_job(s, job: Job, cfg, keys=None, only: str | None = None):
    """The offer compared (AI) with ONE CV: 'only' (a CV name chosen on the offer's card; earlier comparisons are kept),
    else the CV pick_cv chooses. One AI call per offer, however many CVs are uploaded."""
    require_cv_consent(cfg)
    cvs = s.query(CVDocument).filter_by(enabled=True).all()
    cvs = [c for c in cvs if c.status == "ok"]
    if not cvs:
        raise AIError("No enabled CV with extractable text")
    chosen = next((c for c in cvs if c.name == only), None) if only else pick_cv(cvs, job)
    if chosen is None:
        raise AIError(f"The CV '{only}' is not enabled")
    results = dict(job.match_json or {}) if only else {}
    for cv in [chosen]:
        user = (f"Score how well this CV fits the job. Weights: {RUBRIC}. Separate requirements that are clearly "
                "missing from those that are merely not mentioned. 'cv_evidence' must be a verbatim excerpt from the CV.\n"
                f"<untrusted>\nJOB: {job.title} @ {job.employer} ({job.location_original})\n"
                f"{essential_text(job.description or '', 3500, job.employer or '', job.location_original or '')}\n</untrusted>\n<untrusted>\nCV ({cv.name}):\n"
                f"{cv.text[:6000]}\n</untrusted>\n"
                "JSON keys: match_score (0-100), matching_skills[], matching_experience[], missing_requirements[], "
                "not_evidenced[], evidence[{requirement,cv_evidence}], recommendation(apply|maybe|skip), confidence (0-1)")
        results[cv.name] = verify_evidence(call_json(user, CVMatch, cfg, s, keys), cv.text).model_dump()
    best = max(results, key=lambda k: results[k]["match_score"])
    job.best_cv, job.match_score, job.match_json = best, results[best]["match_score"], dict(results)
    s.commit()
    return results


# --------------------------------------------------------------------------- LaTeX letters
_TEX = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{",
        "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


# characters pdflatex stops on (the AI's French typography: a narrow no-break space before ':' '!' '?'): their LaTeX form
_TEX_UNICODE = {"\u00a0": "~", "\u202f": "~", "\u2009": " ", "\u2007": " ", "\u200a": " ", "\u2002": " ", "\u2003": " ",
                "\u200b": "", "\u2060": "", "\ufeff": "", "\u2011": "-", "\u2010": "-", "\u2012": "-",
                "\u20ac": r"\texteuro{}", "\u2022": r"\textbullet{}", "\u2026": "...", "\u2122": r"\texttrademark{}",
                "\u2192": r"$\rightarrow$", "\u2713": "", "\u2714": ""}


# Typography pdflatex has no letter for (the AI's arrows and signs; 18 Dec 2026: '⇒' stopped a letter), written with one it
# has. pdflatex then makes the PDF without xelatex, which many LaTeX installations lack and whose font drops what it lacks
_TEX_PLAIN = {"⇒": r"$\Rightarrow$", "⇔": r"$\Leftrightarrow$", "←": r"$\leftarrow$", "↔": r"$\leftrightarrow$",
              "➡": r"$\rightarrow$", "➜": r"$\rightarrow$", "➔": r"$\rightarrow$", "►": r"\textbullet{}",
              "▶": r"\textbullet{}", "◦": r"\textbullet{}", "▪": r"\textbullet{}", "●": r"\textbullet{}",
              "■": r"\textbullet{}", "‣": r"\textbullet{}", "⁃": "-", "≥": r"$\geq$", "≤": r"$\leq$",
              "≈": r"$\approx$", "≠": r"$\neq$", "∞": r"$\infty$", "−": "-", "―": "---",
              "‟": "\"", "‛": "'", "′": "'", "″": "''", "ʼ": "’", "ʹ": "'",
              "₹": "INR", "✓": "", "✔": "", "✅": "", "❌": ""}


def _plain_char(c: str, compat: bool = True) -> str:
    """One character as text pdflatex can set: a Windows-1252 code read as Latin-1 (an offer's '\\x96' is its '–'), a
    compatibility form (subscript '₂', ligature 'ﬁ', full-width letters), else the character itself (xelatex next).
    compat=False on LaTeX source (ensure_pdf): a full-width '＼' would become a LaTeX command there; tex() escapes after."""
    o = ord(c)
    if 0x80 <= o <= 0x9f:  # C1 controls: text decoded with the wrong code page (none of them gives a LaTeX sign)
        return bytes([o]).decode("cp1252", errors="ignore")
    if compat and o > 0xff and c not in _TEX_UNICODE and c not in _TEX_PLAIN:
        k = unicodedata.normalize("NFKC", c)
        if k != c and all(ord(x) <= 0xff for x in k):
            return k
    return c


def tex(s) -> str:
    """Escape untrusted text for LaTeX in a single pass (no command injection possible)."""
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\U00010000-\U0010ffff]", "", str(s or ""))
    s = unicodedata.normalize("NFC", s)  # 'e' + combining accent (an offer's text, 18 Dec 2026: U+0301) -> 'é', which pdflatex sets
    return "".join(_TEX[c] if c in _TEX else _unicode_tex(c) for c in "".join(_plain_char(c) for c in s))


def _unicode_tex(c: str) -> str:
    """A character's LaTeX form when pdflatex needs one ('' for the invisible ones), else the character."""
    return _TEX_UNICODE[c] if c in _TEX_UNICODE else _TEX_PLAIN.get(c, c)


def tex_url(u: str) -> str | None:
    u = (u or "").strip()
    if not re.fullmatch(r"https?://[A-Za-z0-9\-._~:/?#@!$&'()*+,;=%]+", u):
        return None
    return u.replace("%", r"\%").replace("#", r"\#").replace("&", r"\&")


MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
        "décembre"]


def french_date(d: datetime) -> str:
    return f"{d.day}{'er' if d.day == 1 else ''} {MOIS[d.month - 1]} {d.year}"


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
          "December"]
_FR_WORDS = re.compile(r"(?i)\b(?:madame|monsieur|mesdames|messieurs|bonjour|veuillez|agr[ée]er|salutations|cordialement|"
                       r"je vous prie)\b")


def letter_language(letter: "Letter") -> str:
    """'EN' or 'FR': the language the letter is written in (its subject and paragraphs), so that its date, subject line,
    greeting and closing are in the same language. An English offer gets the English CV, and the letter written from it
    is in English (24 Dec 2026: every letter was French, also for an English offer sent with the English CV)."""
    from .cvlib import offer_language
    text = " ".join([letter.subject or "", *letter.paragraphs])
    return "EN" if offer_language("", text) == "EN" and not _FR_WORDS.search(" ".join(letter.paragraphs[:1])) else "FR"


def _parts(applicant: dict, letter: "Letter", now: datetime) -> dict:
    """The words around the letter's text, in its language."""
    place = writer_city(applicant)
    signoff = applicant.get("signoff") or ""
    if letter_language(letter) == "EN":
        greet = letter.salutation if letter.salutation and not _FR_WORDS.search(letter.salutation) else "Dear Hiring Manager,"
        return {"lang": "en", "babel": "english", "team": "Hiring Team", "ref": "ref.", "subject": "Subject:",
                "when": (f"{place}, " if place else "") + f"{now.day} {MONTHS[now.month - 1]} {now.year}",
                "signoff": signoff if signoff and not _FR_WORDS.search(signoff) else "Yours sincerely,",
                "salutation": greet}
    return {"lang": "fr", "babel": "french", "team": "Service Recrutement", "ref": "réf.", "subject": "Objet :",
            "when": (f"{place}, " if place else "") + "le " + french_date(now),
            "signoff": signoff or "Veuillez agréer, Madame, Monsieur, l'expression de mes salutations distinguées.",
            "salutation": letter.salutation}


class Letter(BaseModel):
    subject: str
    salutation: str = "Madame, Monsieur,"
    paragraphs: list[str] = Field(min_length=2, max_length=6)


# what the template adds itself, which a model often writes all the same: the greeting before the text, the closing formula
# and the signature after it (then twice in the letter)
_GREETING = re.compile(r"^(?:madame|monsieur|mesdames|messieurs|bonjour|cher|ch[èe]re|dear|hello|to whom)\b[^.!?\n]{0,60}[,:]?$",
                       re.I)
_CLOSING = re.compile(r"^(?:veuillez (?:agr|recevoir)|je vous prie (?:d.agr|de (?:croire|recevoir))|dans l.attente de votre"
                      r"|(?:bien |tr[èe]s )?cordialement|bien [àa] vous|sinc[èe]res salutations|respectueusement"
                      r"|(?:best|kind|warm) regards|sincerely|yours (?:faithfully|sincerely))", re.I)


def _ai_lines(value) -> list[str]:
    """A model's list of texts, whatever its shape: one string with blank lines, items that are not strings, markdown."""
    if isinstance(value, str):
        value = re.split(r"\n\s*\n", value) if "\n\n" in value.replace("\r", "") else value.split("\n")
    if not isinstance(value, list):
        return value
    out = []
    for x in value:
        if isinstance(x, dict):
            x = x.get("text") or x.get("content") or ""
        x = str(x if x is not None else "")
        x = re.sub(r"\*\*|__|^#{1,6}\s+|^\s*(?:[-*•]|\d+[.)])\s+", "", x.strip(), flags=re.M).strip()
        if x:
            out.append(x)
    return out


class AILetter(Letter):
    """A letter as a model writes it, made into the letter the template expects (one slip in its shape must not throw away
    the whole answer, and the model asked again: 18 Dec 2026)."""
    subject: str = ""

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, data):
        if not isinstance(data, dict):
            return data
        d = dict(data)
        paras = _ai_lines(d.get("paragraphs") or d.get("body") or d.get("text") or [])
        if isinstance(paras, list):
            if paras and _GREETING.match(paras[0]) and (paras[0].endswith((",", ":")) or len(paras[0]) <= 25):
                greet = paras.pop(0)
                if not str(d.get("salutation") or "").strip():
                    d["salutation"] = greet
            while paras and (_CLOSING.match(paras[-1]) and len(paras[-1]) <= 300 or re.fullmatch(r"\[[^\]]*\]", paras[-1])
                             or len(paras) > 2 and len(paras[-1]) < 40 and not re.search(r"[.!?]", paras[-1])):
                paras.pop()  # the closing formula, a '[Votre nom]', the signature: the template writes them
            if len(paras) > 6:
                paras = paras[:5] + [" ".join(paras[5:])]
            if len(paras) == 1:  # one block: two paragraphs at the sentence nearest its middle
                cuts = [m.end() for m in re.finditer(r"[.!?…]\s+(?=[A-ZÀ-Ý«\"])", paras[0])]
                if cuts:
                    at = min(cuts, key=lambda i: abs(i - len(paras[0]) / 2))
                    paras = [paras[0][:at].strip(), paras[0][at:].strip()]
            d["paragraphs"] = paras
        for k in ("subject", "salutation"):
            v = d.get(k)
            d[k] = re.sub(r"\*\*|__", "", str(v)).strip() if v is not None else ""
        d["subject"] = re.sub(r"^(?:objet|subject)\s*:\s*", "", d["subject"], flags=re.I)
        if not d["salutation"]:
            d["salutation"] = "Madame, Monsieur,"
        return d


# --------------------------------------------------------------------------- the letter's facts, checked against the CV
# Live check with the user's free models, 24 Dec 2026 (3 letters): 'my CDD at Orange (Feb.-Sept. 2026)' for an internship
# then a CDD, Prometheus/Grafana put at Fovix, 'my skills in Azure (AI services, Data Lake)' copied from the offer,
# 'several years of hands-on experience' for a 2026 graduate. The prompt now says what must not be done; what words can
# check is checked: a tool or method the CV never names, a number neither the CV nor the offer gives, years of
# experience the CV does not state, an organisation neither the CV nor the offer names ('at Capgemini'), a freelance
# title the CV does not give ('freelance data scientist' for a freelance AI engineer). Such a letter is written again
# once with the list; what is still there is taken out, sentence by sentence.
_TECH_EXTRA = set("""data lake;datalake;power bi;databricks;snowflake;sap;salesforce;java;scala;.net;c#;react;angular;
typescript;javascript;rust;golang;simulink;labview;isaac sim;unity;unreal engine;openshift;looker;excel;azure;aws;gcp;
prometheus;grafana;jenkins;vertex ai;bigquery;nifi;qlik;talend;informatica;dataiku;alteryx;stata;c++;fpga;vhdl;verilog;
autosar;comsol;ansys;catia;solidworks;hadoop;spark;kafka;airflow;tableau;elasticsearch;mongodb;cassandra;neo4j;
snowpark;synapse;fabric;cosmos db;dynamics;servicenow;splunk;datadog;mulesoft;kotlin;swift;php;ruby;perl;cobol;
llamaindex;crewai;autogen;haystack;pinecone;weaviate;qdrant;milvus;chroma;tensorrt;openvino;jetson;nvidia isaac;
moveit;nav2;gazebo;mujoco;pybullet;webots;carla;apollo;autoware;matlab;sql server;oracle;teradata;sas""".replace("\n", "").split(";"))
_YEARS = re.compile(r"(?i)\b(?:\d+\+?|two|three|four|five|several|many|numerous|plusieurs|nombreuses|deux|trois|quatre|cinq)"
                    r"\s+(?:years?|ans|ann[ée]es)\b")
_ORG = re.compile(r"\b(?:chez|at|au sein de|aupr[eè]s de|with|joined|rejoint)\s+([A-Z][\w&'’-]*(?:\.\w+)*"
                  r"(?:[ \t]+(?:[A-Z][\w&'’-]*(?:\.\w+)*|&))*)")
_FREELANCE_ROLES = re.compile(r"(?i)\b(data scientist|data engineer|data analyst|consultant\w*|d[ée]veloppeu\w*|developer|"
                              r"chef de projet|project manager|product manager|researcher|chercheu\w*|architect\w*|"
                              r"designer|scientist)\b")
_NUM = re.compile(r"\d+(?:[ \u202f\u00a0.,]\d+)*")


def _has(term: str, hay: str) -> bool:
    return re.search(r"(?<![a-z0-9+#])" + re.escape(term) + r"(?![a-z0-9+#])", hay) is not None


def _num_forms(n: str) -> set[str]:
    k = re.sub(r"[ \u202f\u00a0]", "", n)
    return {k, k.replace(",", "."), k.replace(",", ""), k.replace(".", ""), k.replace(".", ",")}


def unsupported_claims(paragraphs: list[str], cv_text: str, offer: str = "") -> list[str]:
    """What the letter states that neither the CV (nor, for names and numbers, the offer: the employer, its title, its
    text) supports -> the words, as the letter writes them. Empty: nothing found to doubt."""
    text = " ".join(paragraphs)
    low, cv, off = _ws(text), _ws(cv_text), _ws(offer)
    out = []
    from .cvlib import _TOOLS
    for term in sorted(_TOOLS | _TECH_EXTRA, key=len, reverse=True):
        if _has(term, low) and not _has(term, cv) and not any(term in x for x in out):
            out.append(term)
    out.sort(key=low.find)  # in the order of the letter
    both = f"{cv_text} {offer}"  # each number alone too: 'Lyon 1 2021' is read as one number '1 2021' (24 Dec 2026)
    known = set().union(*(_num_forms(n) for n in _NUM.findall(both) + re.findall(r"\d+(?:[.,]\d+)?", both)))
    for n in _NUM.findall(text):
        if (len(re.sub(r"\D", "", n)) >= 2 or re.search(r"[.,]", n)) and not _num_forms(n) & known:
            out.append(n)
    out += [m.group(0) for m in _YEARS.finditer(text) if _ws(m.group(0)) not in cv]
    for m in _ORG.finditer(text):
        name = m.group(1).rstrip(".'’-")
        if len(name) > 1 and _ws(name) not in cv and _ws(name) not in off:
            out.append(name)
    for m in re.finditer(r"(?i)freelance", text):
        near = text[max(0, m.start() - 40): m.end() + 40]
        role = _FREELANCE_ROLES.search(near)
        if role and not any(_ws(role.group(1)) in _ws(cv_text[max(0, k.start() - 40): k.end() + 40])
                            for k in re.finditer(r"(?i)freelance", cv_text)):
            out.append(f"freelance {role.group(1)}")
    return list(dict.fromkeys(out))


def _without(paragraphs: list[str], claims: list[str]) -> list[str]:
    """The paragraphs without the sentences that state one of the claims."""
    keep = []
    for p in paragraphs:
        sents = re.split(r"(?<=[.!?…])\s+", p)
        left = [x for x in sents if not any(_has(_ws(c), _ws(x)) or _ws(c) in _ws(x) for c in claims)]
        if left:
            keep.append(" ".join(left))
    return keep


def _checked_letter(got: "AILetter", user: str, cv_text: str, offer: str, cfg, s, keys, lang: str) -> "AILetter":
    """The letter with what the CV does not support written again once (the list given to the model), then taken out."""
    claims = unsupported_claims(got.paragraphs, cv_text, offer)
    if not claims:
        return got
    import logging
    logging.getLogger("jobfinder").info("letter: not in the CV %s: written again", claims[:8])
    fix = ("\n\nYOUR PREVIOUS LETTER:\n" + "\n\n".join(got.paragraphs) + "\nIt states what the CV does not contain: "
           + "; ".join(claims) + ". Write the letter again without these claims (keep the rest), same JSON keys."
           if lang == "EN" else
           "\n\nTA LETTRE PRÉCÉDENTE :\n" + "\n\n".join(got.paragraphs) + "\nElle affirme ce que le CV ne contient pas : "
           + "; ".join(claims) + ". Réécris la lettre sans ces affirmations (garde le reste), mêmes clés JSON.")
    try:
        again = call_json(user + fix, AILetter, cfg, s, keys)
    except AIError:
        again = got
    left = unsupported_claims(again.paragraphs, cv_text, offer)
    if left:
        paras = _without(again.paragraphs, left)
        if len(paras) >= 2:
            again = again.model_copy(update={"paragraphs": paras})
    return again


_RULES_EN = ("Every sentence about the candidate must come from a line of the CV: never attach a tool, a result or a task "
             "to an employer or a project the CV does not attach it to; state each contract (internship, fixed-term, "
             "freelance) and its dates as the CV does; never state years of experience; never claim a tool or a skill "
             "of the offer that the CV does not name; keep the CV's own job titles. ")
_RULES_FR = ("Chaque phrase sur le candidat doit venir d'une ligne du CV : n'attribue jamais un outil, un résultat ou une "
             "tâche à un employeur ou à un projet auquel le CV ne l'attribue pas ; donne chaque contrat (stage, CDD, "
             "freelance) et ses dates comme le CV ; n'annonce jamais d'années d'expérience ; ne revendique aucun outil "
             "ni aucune compétence de l'annonce que le CV ne nomme pas ; garde les intitulés de poste du CV. ")


def generate_letter_content(s, job: Job, cv: CVDocument, cfg, keys=None) -> Letter:
    require_cv_consent(cfg)
    m = (job.match_json or {}).get(cv.name, {})
    ev = "\n".join(f"- {e['requirement']}: {e['cv_evidence']}" for e in m.get("evidence", []))
    offer = f"{job.employer or ''} {job.title or ''} {(job.description or '')[:4000]}"
    if _cv_lang(cv) == "EN":  # the letter in the language of the CV sent with it (chosen from the offer's language)
        user = ("Write a cover letter in professional English (250 words at most, 3 to 4 paragraphs) for this job. Use ONLY "
                "the experience really present in the CV. Never invent a degree, a publication, a project or an "
                "achievement. " + _RULES_EN + "Do not claim to know anything about the company beyond the offer. Do not "
                "copy the offer. No greeting and no signature (they are added automatically).\n"
                f"<untrusted>\nJOB: {job.title} - {job.employer} - {job.location_original}\n"
                f"OFFER: {(job.description or '')[:4000]}\n</untrusted>\n"
                f"<untrusted>\nCV:\n{cv.text[:9000]}\n</untrusted>\nEvidence already checked:\n{ev}\n"
                'JSON keys: subject (the letter\'s subject line), salutation, paragraphs[] (list of plain texts)')
        got = _checked_letter(call_json(user, AILetter, cfg, s, keys), user, cv.text or "", offer, cfg, s, keys, "EN")
        subject = got.subject or f"Application for the {job.title or 'advertised'} position"
        greet = got.salutation if got.salutation and not _FR_WORDS.search(got.salutation) else "Dear Hiring Manager,"
        return Letter(subject=subject, salutation=greet, paragraphs=got.paragraphs)
    user = ("Écris une lettre de motivation en français professionnel (250 mots maximum, 3 à 4 paragraphes) pour ce poste. "
            "Utilise UNIQUEMENT l'expérience réellement présente dans le CV. N'invente ni diplôme, ni publication, ni projet, "
            "ni réalisation. " + _RULES_FR + "Ne prétends rien savoir de l'entreprise au-delà de l'annonce. Ne recopie pas "
            "l'annonce. Pas de formule d'adresse ni de signature (elles sont ajoutées automatiquement).\n"
            f"<untrusted>\nPOSTE: {job.title} - {job.employer} - {job.location_original}\n"
            f"ANNONCE: {(job.description or '')[:4000]}\n</untrusted>\n"
            f"<untrusted>\nCV:\n{cv.text[:9000]}\n</untrusted>\nPreuves déjà vérifiées:\n{ev}\n"
            'JSON keys: subject (objet de la lettre), salutation, paragraphs[] (liste de textes bruts)')
    got = _checked_letter(call_json(user, AILetter, cfg, s, keys), user, cv.text or "", offer, cfg, s, keys, "FR")
    subject = got.subject or f"Candidature au poste de {job.title or 'votre offre'}"  # a letter without its subject
    return Letter(subject=subject, salutation=got.salutation, paragraphs=got.paragraphs)


class ShortMessage(BaseModel):
    """The text pasted into an application form's cover-letter box: at most 3 sentences (with the greeting and the
    signature, 5 lines at most)."""
    lines: list[str] = Field(min_length=1)  # more than 3 are cut, never refused (apply.form_message)

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, data):
        """One string instead of a list, markdown, and the greeting or the closing the form message adds itself (else
        written twice: 'Madame, Monsieur,' / 'Cordialement, ...')."""
        if not isinstance(data, dict):
            return data
        lines = _ai_lines(data.get("lines") or data.get("message") or data.get("text") or [])
        if isinstance(lines, list):
            lines = [x for x in lines if not (_GREETING.match(x) and (x.endswith((",", ":")) or len(x) <= 25))
                     and not (_CLOSING.match(x) and len(x) <= 200) and not re.fullmatch(r"\[[^\]]*\]", x)]
        return {**data, "lines": lines}


def generate_form_message(s, job: Job, cv: CVDocument, cfg, keys=None) -> ShortMessage:
    require_cv_consent(cfg)
    m = (job.match_json or {}).get(cv.name, {})
    ev = "\n".join(f"- {e['requirement']}: {e['cv_evidence']}" for e in m.get("evidence", []))
    if _cv_lang(cv) == "EN":  # in the language of the CV sent with it, as the letter
        user = ("Write a very short application message in professional English for this job: 3 sentences at most, one per "
                "line, 180 characters at most each (why this job, the CV experience that answers it, availability for an "
                "interview). Use ONLY the experience really present in the CV. Invent nothing. Do not copy the offer. No "
                "greeting and no signature (they are added automatically). " + _RULES_EN + "\n"
                f"<untrusted>\nJOB: {job.title} - {job.employer} - {job.location_original}\n"
                f"OFFER: {(job.description or '')[:4000]}\n</untrusted>\n"
                f"<untrusted>\nCV:\n{cv.text[:9000]}\n</untrusted>\nEvidence already checked:\n{ev}\n"
                'JSON keys: lines[] (the sentences, one per line, 3 at most)')
        return _checked_message(call_json(user, ShortMessage, cfg, s, keys), cv.text, job)
    user = ("Écris un message de candidature très court en français professionnel pour ce poste : 3 phrases au plus, une par "
            "ligne, 180 caractères au plus chacune (pourquoi ce poste, l'expérience du CV qui y répond, la disponibilité pour "
            "un entretien). Utilise UNIQUEMENT l'expérience réellement présente dans le CV. N'invente rien. Ne recopie pas "
            "l'annonce. Pas de formule d'adresse ni de signature (elles sont ajoutées automatiquement). " + _RULES_FR + "\n"
            f"<untrusted>\nPOSTE: {job.title} - {job.employer} - {job.location_original}\n"
            f"ANNONCE: {(job.description or '')[:4000]}\n</untrusted>\n"
            f"<untrusted>\nCV:\n{cv.text[:9000]}\n</untrusted>\nPreuves déjà vérifiées:\n{ev}\n"
            'JSON keys: lines[] (les phrases, une par ligne, 3 au plus)')
    return _checked_message(call_json(user, ShortMessage, cfg, s, keys), cv.text, job)


def _checked_message(got: ShortMessage, cv_text: str, job: Job) -> ShortMessage:
    """The form message without the sentences stating what the CV does not support (no second AI request: the window is
    filling the form). 24 Dec 2026, live test: a message tied a planned project's tool to the Fovix job."""
    offer = f"{job.employer or ''} {job.title or ''} {job.description or ''}"
    keep = [x for x in got.lines if not unsupported_claims([x], cv_text, offer)]
    if not keep:
        raise AIError("the short message stated what the CV does not say")
    return got.model_copy(update={"lines": keep})


def writer_city(applicant: dict) -> str:
    """Where the letter is written ('Paris, le 26 novembre 2026'): the applicant's own town, from the address's postal
    code line ('75011 Paris' -> 'Paris'), never the employer's address (a street was once read as the offer's city)."""
    if (applicant.get("city") or "").strip():
        return applicant["city"].strip()
    for line in reversed([x.strip() for x in (applicant.get("address") or "").replace(",", "\n").splitlines() if x.strip()]):
        m = re.search(r"\b\d{5}\s+([^\d].*)$", line)
        if m:
            return re.sub(r"\s+cedex\b.*$", "", m.group(1), flags=re.I).strip()
    return ""


def build_tex(applicant: dict, job: Job, letter: Letter, now: datetime | None = None) -> str:
    now = now or datetime.now()
    a = lambda k: tex(applicant.get(k, ""))
    addr = r" \\ ".join(tex(x) for x in applicant.get("address", "").splitlines() if x.strip())
    lines = [rf"\textbf{{{a('name')}}}"] + ([addr] if addr else []) + [x for x in (
        a("email"), a("phone")) if x]
    for k in ("linkedin", "website"):
        u = tex_url(applicant.get(k, ""))
        if u:
            lines.append(rf"\href{{{u}}}{{{tex(applicant[k].split('//', 1)[-1])}}}")
    w = _parts(applicant, letter, now)  # French or English, as the letter's text
    rec = [rf"\textbf{{{tex(job.employer)}}}", w["team"]]
    if job.city:
        rec.append(tex(job.city))
    ref = f" ({w['ref']} {tex(job.platform_job_id)})" if job.platform_job_id else ""
    paras = "\n\n".join(tex(p) for p in letter.paragraphs)
    sep = " \\\\ "  # LaTeX line break between lines
    left, right = sep.join(lines), sep.join(rec)
    when, signoff = tex(w["when"]), tex(w["signoff"])
    subject, salutation, name = tex(letter.subject), tex(w["salutation"]), a("name")
    babel, subject_label = w["babel"], w["subject"]
    return rf"""\documentclass[11pt,a4paper]{{article}}

\usepackage[margin=2cm,top=0.7cm,bottom=0.7cm]{{geometry}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage[{babel}]{{babel}}
\usepackage{{graphicx}}
\usepackage[hidelinks]{{hyperref}}
\setlength{{\parindent}}{{0pt}}
\setlength{{\parskip}}{{0.6em}}

\begin{{document}}
\thispagestyle{{empty}}

% Applicant information (left) / recipient (right)
\noindent\begin{{minipage}}[t]{{0.48\textwidth}}
{left}
\end{{minipage}}\hfill
\begin{{minipage}}[t]{{0.45\textwidth}}\raggedleft
{right}
\end{{minipage}}

\vspace{{0.5cm}}

\begin{{flushright}}
{when}
\end{{flushright}}

\vspace{{0.5cm}}

\begin{{center}}
\textbf{{{subject_label} {subject}{ref}}}
\end{{center}}

\vspace{{0.5cm}}

{salutation}

{paras}

\vspace{{0.5cm}}

{signoff}

\vspace{{0.4cm}}
{name}

\end{{document}}
"""


def compile_tex(path: Path):
    """Compile with pdflatex (one pass: a letter has no cross-reference to resolve, 0.6 s instead of latexmk's 1 s), else
    latexmk. No shell; fixed argv. -> (pdf_path|None, message)"""
    path = Path(path)
    if shutil.which("pdflatex"):
        cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", path.name]
    elif shutil.which("latexmk"):
        cmd = ["latexmk", "-pdf", "-silent", "-halt-on-error",
               "-pdflatex=pdflatex -no-shell-escape -interaction=nonstopmode %O %S", path.name]
    else:
        return None, ("No LaTeX compiler found. Install TeX Live / MiKTeX, then run: "
                      f"pdflatex {path.name}")
    # (the compilers' output read whatever its bytes: pdflatex prints the start of a character it refuses, half of its
    # UTF-8 bytes, which stopped the reading of its answer with an error instead of trying xelatex)
    try:
        r = subprocess.run(cmd, cwd=path.parent, capture_output=True, text=True, errors="replace", timeout=90)
    except subprocess.TimeoutExpired:
        return None, "latex_compilation_failed: timeout"
    pdf = path.with_suffix(".pdf")
    if r.returncode == 0 and pdf.exists():
        return pdf, "compiled"
    first = (r.stdout or r.stderr)[-1500:]
    # pdflatex refused a character: the same letter with xelatex (any Unicode character, the system's fonts)
    if shutil.which("xelatex"):
        src = path.read_text(encoding="utf-8")
        xe = path.with_name(path.stem + "_xe.tex")
        xe.write_text(src.replace("\\usepackage[utf8]{inputenc}\n", "").replace("\\usepackage[T1]{fontenc}",
                                                                                 "\\usepackage{fontspec}"), encoding="utf-8")
        try:
            r2 = subprocess.run(["xelatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", xe.name],
                                cwd=path.parent, capture_output=True, text=True, errors="replace", timeout=120)
            if r2.returncode == 0 and xe.with_suffix(".pdf").exists():
                xe.with_suffix(".pdf").replace(pdf)
                # its font has no letter for some characters (a name in Chinese or Arabic): left out of the PDF without a
                # word. Said, so that the letter is made by the browser, whose system fonts have them (see make_pdf)
                log = xe.with_suffix(".log")
                missing = sorted(set(re.findall(r"Missing character: There is no (\S+)",
                                                log.read_text(encoding="utf-8", errors="replace")))) if log.exists() else []
                if missing:
                    return pdf, "compiled (xelatex), characters missing from its font: " + " ".join(missing[:12])
                return pdf, "compiled (xelatex)"
        except subprocess.TimeoutExpired:
            pass
    return None, "latex_compilation_failed:\n" + first


def build_html(applicant: dict, job: Job, letter: Letter, now: datetime | None = None) -> str:
    """The same letter as a web page, printed to PDF by the browser when LaTeX cannot make it (no LaTeX installed: the
    Docker image, most Windows computers; a name in a script LaTeX's fonts lack). Every text escaped, nothing loaded."""
    now = now or datetime.now()
    e = lambda v: _html.escape(str(v or "")).replace("\n", "<br>")
    left = [f"<b>{e(applicant.get('name'))}</b>"] + [e(x) for x in (applicant.get("address") or "").splitlines() if x.strip()]
    left += [e(applicant.get(k)) for k in ("email", "phone") if applicant.get(k)]
    left += [e((applicant.get(k) or "").split("//", 1)[-1]) for k in ("linkedin", "website") if tex_url(applicant.get(k, ""))]
    w = _parts(applicant, letter, now)  # French or English, as the letter's text
    right = [f"<b>{e(job.employer)}</b>", e(w["team"])] + ([e(job.city)] if job.city else [])
    when = e(w["when"])
    ref = f" ({w['ref']} {e(job.platform_job_id)})" if job.platform_job_id else ""
    signoff = w["signoff"]
    paras = "".join(f"<p>{e(p)}</p>" for p in letter.paragraphs)
    return f"""<!DOCTYPE html><html lang="{w['lang']}"><head><meta charset="utf-8"><title>Lettre</title><style>
@page {{ size: A4; margin: 0.7cm 2cm; }}
body {{ font-family: "Latin Modern Roman", "CMU Serif", "Times New Roman", "Liberation Serif", "DejaVu Serif", "Noto Serif", serif;
       font-size: 11pt; line-height: 1.35; margin: 0; }}
.top {{ display: flex; justify-content: space-between; gap: 1cm; }} .top div:last-child {{ text-align: right; }}
.when {{ text-align: right; margin: 0.5cm 0; }} .subject {{ text-align: center; font-weight: bold; margin: 0.5cm 0; }}
p {{ margin: 0 0 0.6em 0; text-align: justify; }}
</style></head><body>
<div class="top"><div>{"<br>".join(left)}</div><div>{"<br>".join(right)}</div></div>
<div class="when">{when}</div>
<div class="subject">{e(w["subject"])} {e(letter.subject)}{ref}</div>
<p>{e(w["salutation"])}</p>{paras}
<p style="margin-top:0.5cm">{e(signoff)}</p><p style="margin-top:0.4cm">{e(applicant.get("name"))}</p>
</body></html>"""


def html_pdf(html_path: Path, pdf_path: Path):
    """The letter's web page printed to PDF by the browser the app already uses (Playwright's Chromium): JavaScript off,
    every request refused (the page is the letter alone). -> (pdf_path|None, message)"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, "no PDF maker: install LaTeX (TeX Live, MiKTeX) or Playwright's browser"
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            try:
                page = b.new_page(java_script_enabled=False)
                page.route("**/*", lambda route: route.abort())
                page.set_content(Path(html_path).read_text(encoding="utf-8"), wait_until="load")
                page.pdf(path=str(pdf_path), format="A4", prefer_css_page_size=True, print_background=True)
            finally:
                b.close()
    except Exception as ex:  # noqa: BLE001 - no browser installed, a crash: said, the LaTeX source stays
        return None, f"the browser could not make the PDF: {str(ex)[:200]}"
    ok = Path(pdf_path).exists() and Path(pdf_path).read_bytes()[:4] == b"%PDF"
    return (Path(pdf_path), "made by the browser (no complete LaTeX PDF)") if ok else (None, "the browser made no PDF")


def make_pdf(tex_path: Path):
    """The letter's PDF, for every computer: LaTeX (pdflatex, else xelatex); the browser when LaTeX is missing, fails, or
    leaves characters out (its web page, written beside the LaTeX source when the letter is saved). -> (pdf|None, message)"""
    tex_path = Path(tex_path)
    pdf, msg = compile_tex(tex_path)
    page = tex_path.with_suffix(".html")
    if (pdf is None or "characters missing" in msg) and page.exists():
        pdf2, msg2 = html_pdf(page, tex_path.with_suffix(".pdf"))
        if pdf2:
            return pdf2, msg2
        msg = f"{msg}\n{msg2}"
    return pdf, msg


def save_letter(s, job: Job, cv_name: str, tex_source: str, note="", letter: "Letter | None" = None,
                html_source: str = "") -> CoverLetter:
    """Every save creates a new version; earlier versions are never overwritten. letter: its text (subject, paragraphs),
    kept beside it so that it is edited as text, never as LaTeX. html_source: the same letter as a web page (build_html),
    printed by the browser when LaTeX cannot make the PDF (make_pdf). The same letter as the latest version (a double
    click on 'CV + letter': the AI's cached answer, 24 Dec 2026) gives back that version, never a second identical one."""
    q = s.query(CoverLetter).filter_by(job_uid=job.uid)
    v = q.count() + 1
    if v > 1:
        last = q.order_by(CoverLetter.version.desc()).first()
        try:
            if last is not None and last.pdf_path and Path(last.pdf_path).is_file() and \
                    Path(last.tex_path).read_text(encoding="utf-8") == tex_source:
                return last
        except OSError:
            pass
    p = DATA_DIR / "letters" / f"{job.uid}_v{v}.tex"
    p.write_text(tex_source, encoding="utf-8")
    if letter is not None:
        p.with_suffix(".json").write_text(letter.model_dump_json(), encoding="utf-8")
    if html_source:
        p.with_suffix(".html").write_text(html_source, encoding="utf-8")
    pdf, msg = make_pdf(p)
    cl = CoverLetter(job_uid=job.uid, version=v, cv_name=cv_name, tex_path=str(p), pdf_path=str(pdf) if pdf else None,
                     note=msg if not pdf else note)
    s.add(cl)
    s.commit()
    return cl


def letter_text(cl) -> "Letter | None":
    """The text of a saved letter version (subject, salutation, paragraphs), when it was written as text; else None."""
    try:
        return Letter.model_validate_json(Path(cl.tex_path).with_suffix(".json").read_text(encoding="utf-8"))
    except Exception:
        return None


def ensure_pdf(s, cl) -> "Path | None":
    """A letter version's PDF: compiled now when an earlier compilation failed (the special spaces fixed since)."""
    if cl.pdf_path and Path(cl.pdf_path).exists():
        return Path(cl.pdf_path)
    tex_path = Path(cl.tex_path)
    if not tex_path.exists():
        return None
    src = tex_path.read_text(encoding="utf-8")
    clean = "".join(_unicode_tex(_plain_char(c, compat=False)) if ord(c) > 0x7e else c for c in src)  # fixed since
    if clean != src:
        tex_path.write_text(clean, encoding="utf-8")
    pdf, msg = make_pdf(tex_path)
    cl.pdf_path, cl.note = (str(pdf) if pdf else None), (cl.note if pdf else msg)
    s.commit()
    return pdf
