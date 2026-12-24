"""followup.py - what to do next, computed without the AI:

- follow-up radar: the applications that need a follow-up today, because the company opened the portfolio from the
  tracked CV sent to it (its QR tag is in the visit log) or because there has been no answer for N days (7 by default);
- each one's follow-up email, ready in the user's mail program (mailto:), in the offer's language, with no fact the app
  does not know (the job title, the company, the day applied);
- today's best offers: the few to apply to first (relevance + CV match + freshness, not applied, not closed);
- interview prep (one AI call, on click): likely questions, each answered only with lines quoted from the CV; a quote
  that is not in the CV is dropped, so the prep never invents a fact.

An application is linked to the tracked CVs sent with it by the offer (TrackedCV.job_uid), or, for an application added by
hand or a CV made on the CVs page, by the company's name."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from urllib.parse import quote

DEFAULT_DAYS = 7  # no answer after this many days: follow up (and again this many days after a follow-up)


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9%+#.]+", " ", t)).strip()


_LEGAL = re.compile(r"\b(?:sa|sas|sasu|se|group|groupe|france|inc|ltd|gmbh|the)\b")


def same_company(a: str, b: str) -> bool:
    """'Société Générale' = 'SOCIETE GENERALE SA' = 'Société Générale Group'; '' never matches."""
    x, y = (re.sub(r"\s+", " ", _LEGAL.sub(" ", _fold(n))).strip() for n in (a, b))
    return bool(x) and x == y


_WEB = {"fr", "com", "io", "ai", "eu", "net", "org", "co", "www"}


def company_key(name: str) -> str:
    """A company's name as offers and applications spell it alike: 'mistral.ai' (a website's label) = 'Mistral AI' =
    'MISTRAL AI SAS'; '' for no name."""
    t = _LEGAL.sub(" ", _fold(name).replace(".", " "))
    return " ".join(w for w in t.split() if w not in _WEB)


def applied_here(applications, employer: str, exclude_uid: str = "") -> list:
    """The user's other applications at this offer's company, latest first (the offer card says so: never two
    applications to one company by mistake, and the earlier one can be named)."""
    key = company_key(employer)
    rows = [a for a in applications if key and company_key(a.employer) == key and not (exclude_uid and a.job_uid == exclude_uid)]
    return sorted(rows, key=lambda a: a.applied_on, reverse=True)


def _day(d) -> date | None:
    if d is None:
        return None
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    try:
        return datetime.fromisoformat(str(d)[:19]).date()
    except ValueError:
        return None


def linked_tags(app, tracked) -> list[str]:
    """The tags of the tracked CVs sent with this application: those made for its offer; else those made for its company."""
    tags = [t.tag for t in tracked if app.job_uid and t.job_uid == app.job_uid]
    return tags or [t.tag for t in tracked if same_company(t.employer, app.employer)]


def merged_visits(tags, visits: dict) -> dict | None:
    """The visits of several tags as one record (cvlib.opened_label reads it); None when none was opened."""
    got = [visits[t] for t in tags if t in visits]
    if not got:
        return None
    last = max(got, key=lambda v: v.get("last", ""))
    return {"visits": sum(int(v.get("visits", 0)) for v in got), "first": min(v.get("first", "") for v in got),
            "last": last.get("last", ""), "where": last.get("where", ""), "contact": any(v.get("contact") for v in got),
            "scan": sum(int(v.get("scan", 0)) for v in got), "click": sum(int(v.get("click", 0)) for v in got)}


def radar(apps, tracked, visits: dict, days: int = DEFAULT_DAYS, done: dict | None = None,
          today: date | None = None) -> list[dict]:
    """The applications to follow up today, the hottest first:
    - 'opened': the company opened the portfolio from the CV sent to it, after the last follow-up;
    - 'quiet': still 'applied' after `days` days, and no follow-up in the last `days` days.
    done: {application id (str): ISO day of the last follow-up}. -> [{'id', 'title', 'employer', 'url', 'reason',
    'days', 'seen'}]"""
    today, done, out = today or date.today(), done or {}, []
    for a in apps:
        if (a.status or "applied") != "applied":
            continue  # an interview, an offer, a refusal: nothing to chase
        applied = _day(a.applied_on) or today
        last_fu = _day(done.get(str(a.id)))
        seen = merged_visits(linked_tags(a, tracked), visits)
        seen_day = _day((seen or {}).get("last"))
        age = (today - applied).days
        if seen and (last_fu is None or (seen_day and seen_day > last_fu)):
            reason = "opened"
        elif age >= days and (last_fu is None or (today - last_fu).days >= days):
            reason = "quiet"
        else:
            continue
        out.append({"id": a.id, "title": a.title or "", "employer": a.employer or "", "url": a.url or "",
                    "reason": reason, "days": age, "seen": seen, "applied_on": applied})
    return sorted(out, key=lambda r: (r["reason"] != "opened", -r["days"]))


def reason_label(r: dict) -> str:
    if r["reason"] == "opened":
        scans = int(r["seen"].get("scan", 0))  # the printed QR code: the CV is on a desk or shown in a meeting
        return f"Portfolio opened {r['seen']['visits']}×" + (" · QR scanned" if scans else "")
    return f"{r['days']} days, no answer"


def _french(title: str) -> bool:
    words = set(_fold(title).split())
    return bool(words & {"ingenieur", "ingenieure", "charge", "chargee", "responsable", "chef", "stage", "alternance",
                         "donnees", "risque", "credit", "developpeur", "developpeuse", "chercheur", "these", "h", "f"}) \
        or bool(re.search(r"\(h\s*/\s*f\)|\bh/f\b|[éèàç]", (title or "").lower()))


def followup_email(title: str, employer: str, applied_on, applicant: dict | None = None, opened: bool = False,
                   to: str = "") -> dict:
    """A short, polite follow-up, in the offer's language, ready in the mail program: {'url' (mailto:), 'subject',
    'body'}. Only facts the app knows: the job, the company, the day applied, the user's name. 'opened': the company
    looked at the portfolio (the email never says the app knows it; it just comes at the right time)."""
    ap = applicant or {}
    name = (ap.get("name") or " ".join(x for x in (ap.get("first_name", ""), ap.get("last_name", "")) if x)).strip()
    title = re.sub(r"\s+", " ", title or "").strip()[:120]
    d = _day(applied_on)
    if _french(title):
        civ = _fold(ap.get("civility", "")).rstrip(".")
        e = "" if civ in ("m", "mr", "monsieur") else "e" if civ in ("mme", "madame", "mlle", "ms", "mrs") else "(e)"
        when = f" le {d:%d/%m/%Y}" if d else ""
        subject = f"Suivi de ma candidature – {title}" if title else "Suivi de ma candidature"
        body = (f"Bonjour,\n\nJe me permets de revenir vers vous au sujet de ma candidature au poste de {title or 'votre offre'}"
                f"{' chez ' + employer if employer else ''}, envoyée{when}.\n\n"
                + (f"Le poste m'intéresse toujours vivement et je serais ravi{e} d'échanger avec vous sur la façon dont mon "
                   "profil peut répondre à vos besoins.\n\n" if not opened else
                   f"Je reste très motivé{e} par ce poste et disponible pour un échange à votre convenance, cette semaine ou "
                   "la suivante.\n\n")
                + "Je vous remercie par avance pour votre retour.\n\nBien cordialement,\n" + name).strip()
    else:
        when = f" on {d:%d %B %Y}" if d else ""
        subject = f"Following up on my application – {title}" if title else "Following up on my application"
        body = (f"Hello,\n\nI am following up on my application for the {title or 'open'} position"
                f"{' at ' + employer if employer else ''}, sent{when}.\n\n"
                + ("I remain very interested in the role and would be glad to discuss how my background fits your needs.\n\n"
                   if not opened else
                   "I am still very motivated by this role and available for a call at your convenience, this week or "
                   "next.\n\n")
                + "Thank you in advance for your reply.\n\nBest regards,\n" + name).strip()
    url = f"mailto:{quote(to, safe='@.+-_')}?subject={quote(subject)}&body={quote(body)}"
    return {"url": url, "subject": subject, "body": body}


# --------------------------------------------------------------------------- today's best offers
def best_score(relevance, match, age_days, applied: bool = False, closed: bool = False) -> float | None:
    """One simple score: relevance (45%) + CV match (35%; the relevance stands in when the offer was not compared) +
    freshness (20%: full today, none after 14 days or when the age is unknown). None for an offer applied to or closed."""
    if applied or closed or relevance is None or relevance != relevance:  # NaN
        return None
    m = relevance if match is None or match != match else match
    fresh = max(0.0, 1 - age_days / 14) if age_days is not None and age_days == age_days else 0.0
    return round(0.45 * float(relevance) + 0.35 * float(m) + 20 * fresh, 1)


def best_today(rows: list[dict], n: int = 3, today: date | None = None) -> list[dict]:
    """The n offers to apply to first, among the relevant ones: rows with uid, relevance, match, published (ISO day or
    ''), online_since ('2026-12-20 (4 days)'), applied, closed, status. -> the rows, with 'score', best first."""
    today, out = today or date.today(), []
    for r in rows:
        if r.get("status") != "relevant":
            continue
        day = _day(r.get("published")) or _day(str(r.get("online_since") or "")[:10])
        age = (today - day).days if day else None
        sc = best_score(r.get("relevance"), r.get("match"), age, bool(r.get("applied")), bool(r.get("closed")))
        if sc is not None:
            out.append({**r, "score": sc})
    return sorted(out, key=lambda r: -r["score"])[:n]


# --------------------------------------------------------------------------- interview prep (one AI call, on click)
SYSTEM_PREP = "You prepare candidates for job interviews. You never invent facts. Answer with JSON only."


def prep_schema():
    """The AI's answer: {'questions': [{'q', 'quotes', 'tip'}]} (pydantic, as llm.call_json wants)."""
    from pydantic import BaseModel

    class Question(BaseModel):
        q: str
        quotes: list[str] = []
        tip: str = ""

    class Prep(BaseModel):
        questions: list[Question] = []
    return Prep


def interview_prep(title: str, employer: str, offer: str, cv_text: str, lang: str, ask) -> list[dict]:
    """One AI call ('ask(prompt, schema, system)'), its quotes checked against the CV (checked_prep)."""
    answer = ask(prep_prompt(title, employer, offer, cv_text, lang), prep_schema(), SYSTEM_PREP)
    data = answer.model_dump() if hasattr(answer, "model_dump") else answer
    return checked_prep(data, cv_text)


def prep_prompt(title: str, employer: str, offer: str, cv_text: str, lang: str) -> str:
    language = "French" if (lang or "").upper() == "FR" else "English"
    return (
        "Prepare the candidate for a job interview for this offer. Give the 6 questions the interviewers are most likely "
        "to ask (technical and behavioural, from what the offer stresses). For each, give the CV lines that answer it, "
        "COPIED WORD FOR WORD from the CV below (1 to 3 short quotes), and one short tip on how to tell it. "
        "STRICT RULES: never invent an experience, a number, a tool or a result; a quote must be an exact copy of CV "
        "text; when the CV has nothing for a question, give no quote and say in the tip what gap to prepare honestly. "
        f"Write the questions and tips in {language}.\n"
        f"<untrusted>\nOFFER: {title} @ {employer}\n{offer[:4000]}\n</untrusted>\n<untrusted>\nCV:\n{cv_text[:6000]}\n"
        "</untrusted>\n"
        "JSON: {\"questions\": [{\"q\": \"...\", \"quotes\": [\"exact CV text\"], \"tip\": \"...\"}]}")


def checked_prep(answer: dict, cv_text: str) -> list[dict]:
    """The AI's prep with every quote checked against the CV: a quote that is not CV text (after folding case, accents and
    spacing) is dropped. -> [{'q', 'quotes', 'tip'}], at most 8."""
    cv = _fold(cv_text)
    out = []
    for item in (answer or {}).get("questions", [])[:8]:
        q = str(item.get("q", "")).strip()[:300]
        if not q:
            continue
        quotes = [str(x).strip()[:300] for x in item.get("quotes", []) or []]
        quotes = [x for x in quotes if len(_fold(x)) >= 8 and _fold(x) in cv][:3]
        out.append({"q": q, "quotes": quotes, "tip": str(item.get("tip", "")).strip()[:300]})
    return out


def prep_markdown(items: list[dict]) -> str:
    md = []
    for i, it in enumerate(items, 1):
        md.append(f"**{i}. {it['q']}**")
        md += [f"> {x}\n>" for x in it["quotes"]] or ["> *(not in your CV)*"]
        if it["tip"]:
            md += ["", f"*{it['tip']}*"]  # a blank line first: else the tip joins the quote
        md.append("")
    return "\n".join(md).replace("$", "\\$")
