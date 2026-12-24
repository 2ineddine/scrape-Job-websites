"""market.py - the statistics, and their history to compare one run with another.

Each scan deletes its offers; the facts the statistics need are copied first into market_offers (kept 6 months):
company, city, contract, dates, relevance, CV match, and what the AI read in the text (skills, degree, seniority,
languages, remote, salary). Every time statistics are computed, a row is stored in stats_runs (kept until the user deletes
it): at the end of every scan (that scan's own figures: kind 'scan'), every 15 days and when a scan asks for it (the
market of the last 15 days: 'market'), and with the Statistics page's 'Compute now' ('manual'). The page compares two
rows (compare, insights): no AI call, only the stored figures."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import timedelta
from statistics import median
from urllib.parse import urlparse

from .config import LOG, utcnow
from .store import CVDocument, Job, MarketOffer, MarketStats, Source, StatsRun

PERIOD_DAYS = 15
KEEP_DAYS = 183
_ALIAS = {"pytorch": "PyTorch", "tensorflow": "TensorFlow", "python": "Python", "c++": "C++", "cpp": "C++", "c": "C",
          "ros": "ROS", "ros2": "ROS 2", "ros 2": "ROS 2", "sql": "SQL", "aws": "AWS", "gcp": "GCP", "azure": "Azure",
          "docker": "Docker", "kubernetes": "Kubernetes", "k8s": "Kubernetes", "linux": "Linux", "git": "Git",
          "computer vision": "Computer vision", "vision par ordinateur": "Computer vision", "deep learning": "Deep learning",
          "apprentissage profond": "Deep learning", "machine learning": "Machine learning",
          "apprentissage automatique": "Machine learning", "llm": "LLMs", "llms": "LLMs", "nlp": "NLP", "mlops": "MLOps",
          "cuda": "CUDA", "matlab": "MATLAB", "scikit-learn": "scikit-learn", "sklearn": "scikit-learn", "opencv": "OpenCV",
          "large language model": "LLMs", "large language models": "LLMs", "gpu": "GPU", "gpus": "GPU",
          "reinforcement learning": "Reinforcement learning", "rl": "Reinforcement learning",
          "anglais": "English", "english": "English", "français": "French", "francais": "French", "french": "French"}


_COUNTRIES = {"france", "fr", "europe", "emea", "remote", "teletravail", "télétravail", "worldwide"}
_KNOWN = {"airliquidehr": "Air Liquide", "infiniteorbits": "Infinite Orbits", "gehealthcare": "GE HealthCare",
          "gevernova": "GE Vernova", "pernodricard": "Pernod Ricard", "arianegroup": "ArianeGroup", "mistral": "Mistral AI",
          "alicebob": "Alice & Bob"}


def company_name(x) -> str:
    """One readable name per company: 'mistral.ai' -> 'Mistral AI', 'GE HEALTHCARE' -> 'GE HealthCare', 'Airliquidehr'
    (a name read from the website address) -> 'Air Liquide'."""
    raw = re.sub(r"\s+", " ", str(x or "")).strip()
    if not raw:
        return ""
    key = re.sub(r"[^a-z0-9]", "", raw.lower())
    m = re.fullmatch(r"([a-z0-9-]+)\.(ai|com|io|fr|co|eu|tech)", raw.lower())
    if m:
        key = re.sub(r"[^a-z0-9]", "", m[1])
        raw = m[1].replace("-", " ").title() + (" AI" if m[2] == "ai" else "")
    if key in _KNOWN:
        return _KNOWN[key]
    if raw.islower():  # a name read from an address: 'alta-ares' -> 'Alta Ares', 'quandela' -> 'Quandela'
        return raw.replace("-", " ").replace("_", " ").title()
    return raw.title() if raw.isupper() and len(raw) > 4 else raw


_ACRONYMS = {"nlp": "natural language processing", "llm": "large language model", "llms": "large language models",
             "ml": "machine learning", "dl": "deep learning", "rl": "reinforcement learning", "cv": "computer vision",
             "ai": "artificial intelligence", "ia": "intelligence artificielle", "mlops": "machine learning operations",
             "ci/cd": "continuous integration", "hpc": "high performance computing", "slam": "simultaneous localization and mapping"}


def grounded(items, text) -> list:
    """The skills the offer really names: every word of the skill appears in the text, compared on its first 5 letters
    without accents ('optimization' ~ 'optimisation', 'robotics' ~ 'robotique', 'modeling' ~ 'models'); a short word may be
    in the plural ('LLM' ~ 'LLMs', 'GPU' ~ 'GPUs'). A skill the model only guessed ('Python' for an offer that never says
    it) is dropped."""
    from .web import norm
    words = set(re.findall(r"[a-z0-9+#]+", norm(text or "")))
    stems = {w[:5] for w in words}
    found = lambda w: (w[:5] in stems) if len(w) >= 5 else (w in words or w + "s" in words or w + "es" in words)
    named = lambda s: bool(s) and all(found(w) for w in s)
    out = []
    for x in items or []:
        n = norm(str(x)).strip()
        toks = [w for w in re.findall(r"[a-z0-9+#]+", n) if len(w) >= 2 or w in ("c", "r")]
        # an acronym and its words are the same skill: 'NLP' is named by 'natural language processing', and back
        alt = _ACRONYMS.get(n) or next((a for a, full in _ACRONYMS.items() if full == n), "")
        alt_toks = re.findall(r"[a-z0-9+#]+", alt)
        if named(toks) or named(alt_toks):
            out.append(x)
    return out


def norm_term(x) -> str:
    """The comparison key of a skill or language: 'pytorch', 'PyTorch ' and 'Py Torch' -> 'PyTorch'."""
    k = re.sub(r"\s+", " ", str(x or "")).strip().strip(".;:,").lower()
    if not k or len(k) > 40:
        return ""
    return _ALIAS.get(k) or _ALIAS.get(k.replace(" ", "")) or k


def count_terms(lists) -> Counter:
    """Each offer counts once per skill; a skill is shown as the offers mostly write it ('HPC', 'JAX', 'CI/CD'), an
    all-lowercase one with a capital ('robotics' -> 'Robotics')."""
    keys, spellings = Counter(), {}
    for items in lists:
        seen = set()
        for x in items or []:
            k = norm_term(x)
            if not k or k in seen:
                continue
            seen.add(k)
            keys[k] += 1
            raw = re.sub(r"\s+", " ", str(x)).strip().strip(".;:,")
            spellings.setdefault(k, Counter())[raw if raw != raw.lower() else raw[:1].upper() + raw[1:]] += 1
    show = lambda k: k if k in _ALIAS.values() else spellings[k].most_common(1)[0][0]
    return Counter({show(k): n for k, n in keys.items()})


def _cv_texts(s) -> dict:
    return {c.name: c.text or "" for c in s.query(CVDocument).filter_by(enabled=True) if c.status == "ok"}


def _skills_gaps(j, cvs) -> tuple[list, list]:
    """The skills the offer really names (the model sometimes adds 'Python' to an offer that never says it), and those the
    best-matching CV does not mention: what to learn or to make visible."""
    skills = grounded((j.relevance_json or {}).get("skills") or [], f"{j.title or ''} {j.description or ''}")
    cv = cvs.get(j.best_cv or "") or (next(iter(cvs.values())) if len(cvs) == 1 else "")
    return skills, ([x for x in skills if not grounded([x], cv)] if cv else [])


def archive_offers(s, now=None) -> int:
    """Copy the analysed offers of the current session into the market history (new ones, and updates of known ones)."""
    now = now or utcnow()
    srcs = {x.id: x.label for x in s.query(Source).all()}
    cvs = _cv_texts(s)
    n = 0
    for j in s.query(Job).filter(Job.relevance_score.isnot(None), Job.status != "out_of_range"):
        ai = j.relevance_json or {}
        row = s.get(MarketOffer, j.uid) or MarketOffer(uid=j.uid, seen=now)
        row.pub_date, row.title, row.company = j.pub_date, (j.title or "")[:200], (j.employer or srcs.get(j.source_id, ""))[:120]
        row.city, row.contract = (j.city or "")[:80], ai.get("contract_kind") or ""
        row.relevant, row.score, row.match = j.status == "relevant", j.relevance_score, j.match_score
        skills, gaps = _skills_gaps(j, cvs)
        row.data = {"skills": skills, "degree": ai.get("degree") or "unknown",
                    "seniority": ai.get("seniority") or "unknown", "languages": ai.get("languages") or [],
                    "remote": ai.get("remote") or "unknown", "salary": ai.get("salary_text") or "",
                    "gaps": gaps,
                    "website": srcs.get(j.source_id, ""),
                    "contract_type": contract_type(j.employment_type, j.title, j.description, ai.get("contract_kind")),
                    "model": str((j.extra or {}).get("ai_model") or "")[:60]}
        s.merge(row)
        n += 1
    s.query(MarketOffer).filter(MarketOffer.seen < now - timedelta(days=KEEP_DAYS)).delete(synchronize_session=False)
    s.commit()
    return n


def _cities(text):
    """'Paris & Aubervilliers' -> ['Paris', 'Aubervilliers']; a country or 'remote' is not a city."""
    parts = re.split(r"\s*(?:&|;|/|,|\bet\b|\band\b)\s*", str(text or ""))
    return list(dict.fromkeys(p.strip() for p in parts if p.strip() and p.strip().lower() not in _COUNTRIES))


def _top(counter, n):
    """The n most frequent, ties in alphabetical order (a stable page from one view to the next)."""
    return [[k[:80] if isinstance(k, str) else k, v] for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))[:n]
            if k]


# --------------------------------------------------------------------------- the figures of every stored run
FAMILIES = (  # the user's target roles, read from the offer's title; first match wins (the most specific first)
    ("Robotics", ("robotique", "robotics", "robot", "roboticien", "roboticienne", "ros", "ros2", "ros 2", "cobot",
                  "humanoid", "humanoide", "slam", "motion planning", "mecatronique", "mechatronics", "drone", "uav",
                  "autonomous navigation", "navigation autonome", "manipulation robotique")),
    ("Computer vision", ("computer vision", "vision par ordinateur", "vision", "image", "imagerie", "imaging", "video",
                         "perception", "camera", "3d", "traitement d'image", "lidar", "point cloud", "photogrammetrie")),
    ("Audio & speech", ("audio", "speech", "parole", "acoustic", "acoustique", "voice", "voix", "sound", "music", "musique",
                        "asr", "tts", "speaker", "locuteur")),
    ("LLM & AI agents", ("llm", "genai", "gen ai", "generative", "generative ai", "ia generative", "agentic", "agentique",
                         "ai agent", "agent ia", "agents ia", "multi agent", "rag", "nlp", "prompt", "large language",
                         "langchain", "chatbot", "conversational", "conversationnelle", "tal")),
    ("Data science & risk", ("data scientist", "data science", "data analyst", "credit", "risk", "risque", "quant",
                             "quantitative", "quantitatif", "scoring", "actuaire", "actuarial", "fraud", "fraude",
                             "statisticien", "statisticienne", "statistician", "pricing", "bale", "basel", "ifrs")),
    ("Machine learning", ("machine learning", "apprentissage automatique", "ml", "mlops", "deep learning", "ai", "ia",
                          "intelligence artificielle", "artificial intelligence")),
)
OTHER = "Other"
FAMILY_NAMES = tuple(f for f, _ in FAMILIES) + (OTHER,)
_FAMILY_RX = [(f, re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(t) for t in sorted(ts, key=len, reverse=True))
                             + r")(?:s|es|x)?(?![a-z0-9])")) for f, ts in FAMILIES]
_CONTRACT_RX = [(k, re.compile(rx)) for k, rx in (
    ("CDI", r"\bcdi\b|permanent contract|contrat permanent|unbefristet"),
    ("CDD", r"\bcdd\b|fixed[ -]term|contrat a duree determinee|temporary contract"),
    ("Freelance", r"\bfreelance\b|\bindependant\b|\bportage salarial\b"),
    ("Internship", r"\bstage\b|\binternship\b|\bstagiaire\b"),
    ("Apprenticeship", r"\balternance\b|\bapprentie?s?\b|\bapprentissage\b|\bapprenticeship\b"),
    ("PhD / post-doc", r"\bthese\b|\bphd\b|post ?doc|\bdoctora"))]
_AI_KIND = {"internship": "Internship", "apprenticeship": "Apprenticeship", "phd_postdoc": "PhD / post-doc"}
MARKET_KINDS = ("market", "manual")
KIND_NAME = {"scan": "Scan", "market": "Last 15 days", "manual": "Manual"}
MAX_JSON = 60_000  # bytes of one stored run: its longest list is halved until it fits


def _plain(text) -> str:
    from .web import norm
    return re.sub(r"\s+", " ", re.sub(r"[-_/.,:;()\[\]|–—·&+]", " ", norm(text or ""))).strip()


def family(title) -> str:
    """'Ingénieur IA – Vision embarquée' -> 'Computer vision', 'Data Scientist – Risque de crédit' -> 'Data science & risk',
    'Ingénieur robotique ROS2' -> 'Robotics'; a title naming none of the families -> 'Other'."""
    t = _plain(title)
    return next((f for f, rx in _FAMILY_RX if rx.search(t)), OTHER)


def contract_type(employment_type="", title="", text="", ai_kind="") -> str:
    """CDI, CDD... as the offer states it: its contract field, else its title, else the first of 'CDI' / 'CDD' its text
    names, else the AI's reading of the offer type; 'Not stated' otherwise."""
    from .web import norm
    for field in (employment_type, title):
        f = norm(field or "")
        hit = next((k for k, rx in _CONTRACT_RX if rx.search(f)), None)
        if hit:
            return hit
    t = norm(text or "")
    found = [(m.start(), k) for k, rx in _CONTRACT_RX[:2] for m in [rx.search(t)] if m]
    return min(found)[1] if found else _AI_KIND.get(ai_kind or "", "Not stated")


def _site_label(x) -> str:
    return (x.label or (urlparse(x.url or "").hostname or x.url or "").removeprefix("www."))[:60]


def _job_fact(j, sites, cvs) -> dict:
    """One offer of the current session, as the statistics read it."""
    skills, gaps = _skills_gaps(j, cvs) if j.relevance_score is not None else ([], [])
    return {"title": j.title or "", "company": j.employer or sites.get(j.source_id, ""), "city": j.city or "",
            "website": sites.get(j.source_id, ""), "relevant": j.status in ("relevant", "shortlisted"),
            "score": j.relevance_score, "match": j.match_score, "skills": skills, "gaps": gaps,
            "contract_type": contract_type(j.employment_type, j.title, j.description, (j.relevance_json or {}).get("contract_kind")),
            "model": str((j.extra or {}).get("ai_model") or "")[:60]}


def _market_fact(r) -> dict:
    """One offer of the 6-month history, as the statistics read it."""
    d = r.data or {}
    return {"title": r.title or "", "company": r.company or "", "city": r.city or "", "website": d.get("website") or "",
            "relevant": bool(r.relevant), "score": r.score, "match": r.match, "skills": d.get("skills") or [],
            "gaps": d.get("gaps") or [], "contract_type": d.get("contract_type") or contract_type("", r.title, "", r.contract),
            "model": d.get("model") or ""}


def _dist(values) -> dict:
    v = [float(x) for x in values if x is not None]
    if not v:
        return {"n": 0, "avg": None, "median": None, "ge70": None}
    return {"n": len(v), "avg": round(sum(v) / len(v), 1), "median": round(median(v), 1),
            "ge70": round(100 * sum(x >= 70 for x in v) / len(v))}


def _ckey(name) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def figures(facts) -> dict:
    """What every stored run holds, from one fact per offer (_job_fact, _market_fact). Skills, CV gaps, companies, cities
    and contracts describe the field's market: the relevant offers (the analysed ones until some are relevant)."""
    names = {}  # one spelling per company: the first readable one met
    for f in facts:
        n = company_name(f["company"])
        names.setdefault(_ckey(n), n)
    company = lambda f: names.get(_ckey(company_name(f["company"])), "")
    rel = [f for f in facts if f["relevant"]]
    analysed = [f for f in facts if f["score"] is not None]
    base = rel or analysed or facts
    fam, fam_rel = Counter(family(f["title"]) for f in facts), Counter(family(f["title"]) for f in rel)
    companies = Counter(company(f) for f in base if company(f))
    sites = Counter(f["website"] for f in facts if f["website"])
    sites_rel = Counter(f["website"] for f in rel if f["website"])
    match = _dist(f["match"] for f in base)
    return {
        "v": 2, "offers": len(facts), "analysed": len(analysed), "relevant": len(rel),
        "base": "relevant" if rel else "analysed" if analysed else "found", "base_n": len(base),
        "relevance": _dist(f["score"] for f in facts), "match": match, "avg_match": match["avg"],
        "families": [[k, fam[k], fam_rel[k]] for k in FAMILY_NAMES if fam[k]],
        "contract_types": _top(Counter(f["contract_type"] or "Not stated" for f in base), 8),
        "top_skills": _top(count_terms(f["skills"] for f in base), 40),
        "skill_gaps": _top(count_terms(f["gaps"] for f in base), 25),
        "companies": len(companies), "top_companies": _top(companies, 15),
        "company_names": [k for k, _ in _top(companies, 300)],
        "cities": _top(Counter(c for f in base for c in _cities(f["city"])), 10),
        "websites": [[w, n, sites_rel[w]] for w, n in _top(sites, 300)],
        "models": _top(Counter(f["model"] for f in analysed if f["model"]), 6),
    }


def _bound(data, limit=MAX_JSON) -> dict:
    """A stored run stays small: its longest list is halved until the whole fits in `limit` bytes."""
    while len(json.dumps(data, default=str)) > limit:
        lists = [k for k, v in data.items() if isinstance(v, list) and len(v) > 5]
        if not lists:
            break
        k = max(lists, key=lambda k: len(json.dumps(data[k], default=str)))
        data[k] = data[k][: len(data[k]) // 2]
    return data


def compute_snapshot(s, now=None, days=PERIOD_DAYS, kind="market"):
    """Statistics of the offers analysed in the last `days` days, stored in the history. -> the stored StatsRun (None
    without offers). kind: 'market' (the 15-day schedule, or asked by a scan) | 'manual' (Compute now)."""
    now = now or utcnow()
    start = now - timedelta(days=days)
    rows = s.query(MarketOffer).filter(MarketOffer.seen >= start).all()
    if not rows:
        return None
    names = {}  # one spelling per company: the first readable one met
    for r in rows:
        n = company_name(r.company)
        names.setdefault(re.sub(r"[^a-z0-9]", "", n.lower()), n)
    company = lambda r: names.get(re.sub(r"[^a-z0-9]", "", company_name(r.company).lower()), "")
    rel = [r for r in rows if r.relevant]
    base = rel or rows  # the market of the client's field; all analysed offers until some are relevant
    d = lambda r: r.data or {}
    weeks = Counter((r.pub_date or r.seen).strftime("%G-W%V") for r in base)
    matched = [r for r in base if r.match is not None]
    titles = Counter(re.sub(r"\s*[(\[].*?[)\]]\s*", " ", r.title or "").strip() for r in base)
    data = {
        "days": days,
        "contracts": _top(Counter(r.contract or "unknown" for r in base), 6),
        "degree": _top(Counter(d(r).get("degree", "unknown") for r in base), 6),
        "seniority": _top(Counter(d(r).get("seniority", "unknown") for r in base), 6),
        "remote": _top(Counter(d(r).get("remote", "unknown") for r in base), 4),
        "languages": _top(count_terms(d(r).get("languages", []) for r in base), 6),
        "salaries": [[r.title, company(r), d(r)["salary"]] for r in base if re.search(r"\d", d(r).get("salary") or "")][:15],
        "weeks": sorted(weeks.items()),
        "top_titles": _top(titles, 10),
        "best_titles": [[r.title, company(r), round(r.match)] for r in sorted(matched, key=lambda r: -r.match)[:10]],
        **figures([_market_fact(r) for r in rows]),
    }
    snap = StatsRun(kind=kind, label=f"{start:%d %b} – {now:%d %b}", created=now, period_start=start, period_end=now,
                    data=_bound(data))
    s.add(snap)
    s.commit()
    return snap


def due(s, now=None) -> bool:
    """The 15-day schedule: the last market snapshot (scheduled, asked by a scan, or 'Compute now') is 15 days old."""
    last = s.query(StatsRun.created).filter(StatsRun.kind.in_(MARKET_KINDS)).order_by(StatsRun.created.desc()).first()
    old = s.query(MarketStats.created).order_by(MarketStats.created.desc()).first()
    times = [x[0] for x in (last, old) if x and x[0]]
    return not times or max(times) <= (now or utcnow()) - timedelta(days=PERIOD_DAYS)


def run_if_due(s, now=None, force=False):
    """The 15-day schedule: called when the app starts and after each AI analysis. force: the scan was started with
    'Update the statistics at the end of this scan' ticked."""
    try:
        archive_offers(s, now)
        if force or due(s, now):
            snap = compute_snapshot(s, now)
            if snap:
                LOG.info("market statistics computed for %s - %s", f"{snap.period_start:%Y-%m-%d}", f"{snap.period_end:%Y-%m-%d}")
            return snap
    except Exception as e:  # pragma: no cover - statistics never stop a scan
        s.rollback()
        LOG.warning("market statistics failed: %s", e)
    return None


def record_scan(s, prog=None, usage=None, now=None):
    """A scan's own figures, stored at its end (finished or not): its offers, websites, duration and AI calls.
    prog: scan.Progress.snap()[0]; usage: llm.USAGE. -> the stored StatsRun, None when the scan read nothing."""
    from .store import scan_record
    try:
        now, prog, usage = now or utcnow(), prog or {}, usage or {}
        srcs = s.query(Source).all()
        jobs = s.query(Job).filter(Job.status != "out_of_range").all()
        if not jobs and all((x.status or "not_started") == "not_started" for x in srcs):
            return None
        sites = {x.id: _site_label(x) for x in srcs}
        cvs = _cv_texts(s)
        data = figures([_job_fact(j, sites, cvs) for j in jobs])
        per = Counter(j.source_id for j in jobs)
        closed = sorted({sites[x.id] for x in srcs if getattr(x, "outcome", "") == "temporarily_closed"})  # holidays: not a gap
        zero = sorted({sites[x.id] for x in srcs if x.status == "completed" and not per[x.id]} - set(closed))
        errors = sorted({sites[x.id] for x in srcs if x.status in ("failed", "blocked")})
        t0, t1 = prog.get("started"), prog.get("finished")
        secs = max(0, round((t1 - t0).total_seconds())) if t0 and t1 else None
        data.update(status=dict(Counter(j.status or "new" for j in jobs)),
                    sites={"total": len(srcs), "read": sum(x.status in ("completed", "partially_completed") for x in srcs),
                           "with_offers": sum(1 for x in srcs if per[x.id]), "zero": len(zero), "errors": len(errors)},
                    zero_sites=zero[:300], error_sites=errors[:300], closed_sites=closed[:300], duration_s=secs, ai_calls=usage.get("calls"),
                    cache_hits=usage.get("cache_hits"), pages=prog.get("pages"), pages_failed=prog.get("pages_failed"))
        info = scan_record(s)
        label = "unfinished" if info.get("state") == "interrupted" else "resumed" if info.get("resumed") else ""
        row = StatsRun(kind="scan", label=label, created=now, period_start=now - timedelta(seconds=secs or 0), period_end=now,
                       data=_bound(data))
        s.add(row)
        s.commit()
        LOG.info("scan statistics stored: %s offers, %s relevant", data["offers"], data["relevant"])
        return row
    except Exception as e:  # pragma: no cover - statistics never fail a scan
        s.rollback()
        LOG.warning("scan statistics not stored: %s", e)
        return None


# --------------------------------------------------------------------------- the history: list, delete, compare
def migrate_legacy(s) -> int:
    """The snapshots stored before the history (market_stats) move into it once, as 15-day market snapshots."""
    old = s.query(MarketStats).all()
    for m in old:
        s.add(StatsRun(kind="market", created=m.created, period_start=m.period_start, period_end=m.period_end, data=m.data or {},
                       label=f"{m.period_start:%d %b} – {m.period_end:%d %b}" if m.period_start and m.period_end else ""))
        s.delete(m)
    if old:
        s.commit()
    return len(old)


def runs(s, kinds=None) -> list:
    """Every stored run, newest first (kinds: only those)."""
    migrate_legacy(s)
    q = s.query(StatsRun)
    if kinds:
        q = q.filter(StatsRun.kind.in_(list(kinds)))
    return q.order_by(StatsRun.created.desc(), StatsRun.id.desc()).all()


def snapshots(s, n=2):
    """The last n market snapshots (15-day schedule and 'Compute now'), newest first."""
    return runs(s, MARKET_KINDS)[:n]


def delete_runs(s, ids) -> int:
    """Delete these stored runs. Only statistics rows: never an offer, an application or a tracked CV."""
    ids = [int(i) for i in ids or []]
    n = s.query(StatsRun).filter(StatsRun.id.in_(ids)).delete(synchronize_session=False) if ids else 0
    s.commit()
    return n


def delete_all_runs(s) -> int:
    """Delete every stored run (and any snapshot left from before the history). The offers' history is kept."""
    n = s.query(StatsRun).delete(synchronize_session=False) + s.query(MarketStats).delete(synchronize_session=False)
    s.commit()
    return n


def group(kind) -> str:
    """Runs comparable with each other: scans with scans, market snapshots (15-day or manual) with market snapshots."""
    return "scan" if kind == "scan" else "market"


def default_pair(rows):
    """rows newest first -> (older, newer): the latest run and the previous one of the same group (None if none)."""
    if not rows:
        return None, None
    b = rows[0]
    return next((r for r in rows[1:] if group(r.kind) == group(b.kind)), None), b


def view(data) -> dict:
    """A stored run's figures with every key the page reads. A snapshot stored before the history (no 'v') gets what can
    be read from it: its websites without relevant counts, its top 15 companies, no role families."""
    d = dict(data or {})
    if d.get("v") != 2:
        d.setdefault("offers", d.get("analysed", 0))
        d.setdefault("base_n", d.get("relevant", 0) if d.get("base") == "relevant" else d.get("analysed", 0))
        d.setdefault("match", {"avg": d.get("avg_match")})
        d.setdefault("company_names", [k for k, _ in d.get("top_companies") or []])
    d["websites"] = [(list(r) + [None, None])[:3] for r in d.get("websites") or []]
    for k in ("top_skills", "skill_gaps", "top_companies", "cities", "contract_types", "families", "company_names",
              "zero_sites", "error_sites", "models"):
        d[k] = d.get(k) or []
    for k in ("relevance", "match", "sites", "status"):
        d[k] = d.get(k) or {}
    for k in ("offers", "analysed", "relevant", "base_n", "companies"):
        d[k] = d.get(k) or 0
    d["base"] = d.get("base") or "analysed"
    return d


def _share(d, n) -> float:
    return 100 * n / d["base_n"] if d["base_n"] else 0.0


_CAPS = {"top_skills": 40, "skill_gaps": 25}


def shift(a, b, key="top_skills", n=6):
    """Skills whose share of the offers rose / fell from run a to run b -> (rising, falling), each [[skill, share in b (%),
    change (points)], ...], largest first. A skill under a full stored list counts at that list's lowest share."""
    def table(d):
        rows = {norm_term(k) or k: (k, _share(d, v)) for k, v in d[key]}
        low = min((x[1] for x in rows.values()), default=0.0) if len(d[key]) >= _CAPS.get(key, 40) else 0.0
        return rows, low
    (ra, la), (rb, lb) = table(view(a)), table(view(b))
    out = []
    for k in set(ra) | set(rb):
        pa, pb = ra[k][1] if k in ra else la, rb[k][1] if k in rb else lb
        out.append([(rb.get(k) or ra[k])[0], round(pb), round(pb) - round(pa)])
    return (sorted((r for r in out if r[2] > 0), key=lambda r: (-r[2], r[0]))[:n],
            sorted((r for r in out if r[2] < 0), key=lambda r: (r[2], r[0]))[:n])


def new_companies(a, b):
    """Companies hiring in run b that run a did not have, most offers first. None when a was stored before the history
    (it kept only its top 15 companies)."""
    if (a or {}).get("v") != 2:
        return None
    seen = {_ckey(x) for x in view(a)["company_names"]}
    return [x for x in view(b)["company_names"] if _ckey(x) not in seen]


def _dead(d) -> set:
    return set(d["zero_sites"]) | set(d["error_sites"])


def stopped_sites(a, b) -> list:
    """Websites that gave offers in scan a and none in scan b (read with 0 offers, or failed), most offers first."""
    A, B = view(a), view(b)
    return [w for w, n, _ in A["websites"] if n and w in _dead(B)] if B["sites"] else []


def zero_both(a, b) -> list:
    """Websites with 0 offers (or failed) in both scans."""
    A, B = view(a), view(b)
    return sorted(_dead(A) & _dead(B)) if A["sites"] and B["sites"] else []


def family_counts(data) -> dict:
    """Offers per role family in a run: its relevant offers (all its offers when none is relevant)."""
    d = view(data)
    i = 2 if d["base"] == "relevant" else 1
    return {r[0]: r[i] for r in d["families"]}


def family_trend(rows) -> list:
    """[[when, family, offers], ...] over the given runs, oldest first; a family absent from a run counts 0 there. Runs
    stored before the history (no families) are left out."""
    pts = [(r.created, family_counts(r.data)) for r in sorted(rows, key=lambda r: r.created) if (r.data or {}).get("families")]
    fams = [f for f in FAMILY_NAMES if any(c.get(f) for _, c in pts)]
    return [[t, f, c.get(f, 0)] for t, c in pts for f in fams]


def _pick(d, path):
    for p in path.split("."):
        d = d.get(p) if isinstance(d, dict) else None
    return d


def _remote(d):
    """The share of remote or hybrid offers among those that say it (None when none says it)."""
    rows = dict(d.get("remote") or [])
    known = sum(rows.get(k, 0) for k in ("remote", "hybrid", "onsite"))
    return round(100 * (rows.get("remote", 0) + rows.get("hybrid", 0)) / known) if known else None


def metrics(a, b, kind="scan") -> list[dict]:
    """The page's cards for run b (its figures; kind: its kind) against run a (None: no comparison):
    [{label, value, delta, unit, better: 'up' | 'down' | 'off'}]."""
    B, A = view(b), view(a) if a is not None else None
    if group(kind) == "scan":
        spec = [("Offers", "offers", "", "up"), ("Relevant", "relevant", "", "up"), ("Average CV match", "match.avg", "", "up"),
                ("Match ≥ 70", "match.ge70", "%", "up"), ("Companies", "companies", "", "up"),
                ("Websites with 0 offers", "sites.zero", "", "down"), ("Duration", "duration_s", "s", "down"),
                ("AI calls", "ai_calls", "", "off")]
    else:
        spec = [("Analysed offers", "offers", "", "up"), ("Relevant", "relevant", "", "up"),
                ("Average CV match", "match.avg", "", "up"), ("Match ≥ 70", "match.ge70", "%", "up"),
                ("Companies", "companies", "", "up"), ("New companies", None, "", "off"), ("Websites", None, "", "up"),
                ("Remote or hybrid", None, "%", "up")]
    special = {"New companies": lambda d, other: None if other is None or new_companies(other, d) is None
               else len(new_companies(other, d)),
               "Websites": lambda d, other: len(view(d)["websites"]) or None,
               "Remote or hybrid": lambda d, other: _remote(d)}
    out = []
    for label, path, unit, better in spec:
        if path:
            v, p = _pick(B, path), (_pick(A, path) if A is not None else None)
        else:
            v = special[label](b, a)
            p = None if label == "New companies" or a is None else special[label](a, None)
        # the change between the numbers shown (78 against 73: +5, never the +6 of 78.1 - 72.6)
        delta = round(v) - round(p) if isinstance(v, (int, float)) and isinstance(p, (int, float)) else None
        out.append({"label": label, "value": v, "delta": delta, "unit": unit, "better": better})
    return out


def _when(dt) -> str:
    return f"{dt.day} {dt:%b}" if dt else "the previous run"


def _signed(x, unit="") -> str:
    x = round(x)
    return f"+{x}{unit}" if x > 0 else f"−{abs(x)}{unit}" if x < 0 else f"0{unit}"


def duration(secs) -> str:
    """1100 -> '18 min', 3900 -> '1 h 05'."""
    if secs is None:
        return "—"
    m = round(secs / 60)
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{max(m, 1) if secs else 0} min"


def insights(a, b, consecutive=True, n=5) -> list[str]:
    """Up to n short sentences on run b (against the older run a, when given), most important first. Deterministic: only
    the stored figures, never an AI call. a, b: StatsRun rows (created, data)."""
    B = view(b.data)
    A = view(a.data) if a is not None else None
    of = {"relevant": "relevant offers", "analysed": "analysed offers"}.get(B["base"], "offers")
    out = []  # (weight, sentence)
    if B["skill_gaps"] and B["base_n"]:
        k, v = B["skill_gaps"][0]
        sh = round(_share(B, v))
        if sh >= 20:
            before = {norm_term(x): _share(A, c) for x, c in A["skill_gaps"]}.get(norm_term(k)) if A else None
            tail = f" ({_signed(sh - round(before), ' pts')})" if before is not None and abs(sh - round(before)) >= 5 else ""
            out.append((72 + sh / 10, f"{k} missing from your CV, asked in {sh}%{tail}"))
    if A is None:
        fams = sorted(((v, f) for f, v in family_counts(b.data).items() if f != OTHER and v), key=lambda t: (-t[0], t[1]))
        if fams and B["base_n"]:
            v, f = fams[0]
            out.append((50, f"{f}: {v} of {B['base_n']} {of} ({round(100 * v / B['base_n'])}%)"))
        if B["top_skills"] and B["base_n"]:
            k, v = B["top_skills"][0]
            out.append((45, f"{k} asked in {round(_share(B, v))}% of {of}"))
        if B["match"].get("avg") is not None:
            out.append((40, f"Average CV match {B['match']['avg']:.0f}"))
        dead = len(_dead(B))
        if B["sites"] and dead:
            out.append((30, f"{dead} website{'s' if dead > 1 else ''} gave 0 offers"))
    else:
        since = _when(a.created)
        fa, fb, fam = family_counts(a.data), family_counts(b.data), []
        for f in FAMILY_NAMES[:-1]:
            x, y = fa.get(f, 0), fb.get(f, 0)
            if x == 0 and y >= 3 and A["families"]:
                fam.append((85 + min(y, 10) / 2, f"{y} {f} offers, none on {since}"))
            elif x >= 2 and y >= 1.5 * x and y - x >= 2:
                fam.append((88 + min(y / x, 5), f"{f} offers ×{round(y / x, 1):g} since {since}"))
            elif x >= 3 and y <= x / 2:
                fam.append((70 + min(x - y, 10) / 2, f"{f} offers {y} ({_signed(y - x)}) since {since}"))
        out += sorted(fam, key=lambda t: (-t[0], t[1]))[:2]
        x, y = A["relevant"], B["relevant"]
        if x and abs(y - x) >= max(3, 0.2 * x):
            out.append((80 + min(abs(y - x) / x * 10, 10), f"Relevant offers {y} ({_signed(y - x)}, {_signed(100 * (y - x) / x, '%')})"))
        elif not x and y >= 3:
            out.append((78, f"Relevant offers {y}, none on {since}"))
        ma, mb = A["match"].get("avg"), B["match"].get("avg")
        if ma is not None and mb is not None and abs(round(mb) - round(ma)) >= 3:
            out.append((75 + min(abs(mb - ma), 10) / 2, f"Average CV match {round(mb)} ({_signed(round(mb) - round(ma))})"))
        ga, gb = A["match"].get("ge70"), B["match"].get("ge70")
        if ga is not None and gb is not None and abs(gb - ga) >= 10:
            out.append((68, f"{gb}% of {of} match your CV at 70+ ({_signed(gb - ga, ' pts')})"))
        rising, falling = shift(a.data, b.data)
        moved = sorted([r for r in rising if r[1] >= 15 and r[2] >= 8] + [r for r in falling if r[2] <= -8],
                       key=lambda r: (-abs(r[2]), r[0]))
        if moved:
            k, sh, d = moved[0]
            out.append((70 + min(abs(d), 30) / 3, f"{k} asked in {sh}% of {of} ({_signed(d, ' pts')})"))
        new = new_companies(a.data, b.data)
        if new:
            out.append((60 + min(len(new), 10), f"{len(new)} new compan{'y' if len(new) == 1 else 'ies'} hiring: "
                                                f"{', '.join(new[:3])}"))
        stop = stopped_sites(a.data, b.data)
        if stop:
            out.append((65 + min(len(stop), 10) / 2, f"{len(stop)} website{'s' if len(stop) > 1 else ''} stopped giving offers: "
                                                     f"{', '.join(stop[:2])}"))
        both = zero_both(a.data, b.data)
        if both:
            out.append((55 + min(len(both), 10) / 2, f"{len(both)} website{'s' if len(both) > 1 else ''} gave 0 offers "
                                                     f"{'twice in a row' if consecutive else 'in both runs'}"))
        da, db = A.get("duration_s"), B.get("duration_s")
        if da and db and abs(db - da) >= max(120, 0.25 * da):
            out.append((40, f"Scan took {duration(db)} ({_signed((db - da) / 60, ' min')})"))
    return [t for _, t in sorted(out, key=lambda x: (-x[0], x[1]))[:n]]
