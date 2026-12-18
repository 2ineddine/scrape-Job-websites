"""boards.py - LinkedIn and Indeed with the profile's keywords, two optional built-in searches (off by default; the user's
choice, 7 Dec 2026, for personal use: their terms forbid automated reading, the user takes that responsibility).

- 'LinkedIn & Indeed (JobSpy)': the open-source JobSpy library (MIT), without any account: LinkedIn's public guest job
  search and Indeed. Only its LinkedIn and Indeed readers are used: they send plain requests (its readers that imitate a
  browser's network fingerprint, Glassdoor or ZipRecruiter, never are), no proxy, at JobSpy's own pace (3-7 s a page).
- 'LinkedIn (your account)': LinkedIn's job search in the app's own browser, where the user signed in to LinkedIn himself
  (the app never types or keeps the LinkedIn password). An ordinary browser, never one disguised against bot detection.

Both read little (a few pages per keyword, a few dozen offers a scan, at a calm pace) and stop at the first refusal, security
check or captcha, which they report and never get around. Their offers go through the same date / France / title filters
and AI analysis as every other website's, and the same offer found on the company's own site is merged with it."""
from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlencode

from .adapters import Page, _date, _raw, worth_opening
from .config import DATA_DIR, PRESET_DAYS
from .web import AccessError, normalize_url

JOBSPY_URL = "https://www.linkedin.com/jobs/"  # the built-in search's address (its own reader, never this page itself)
JOBSPY_LABEL, JOBSPY_ORIGIN = "LinkedIn & Indeed (JobSpy)", "LinkedIn and Indeed searched with your keywords (JobSpy)"
LI_ACCOUNT_URL = "https://www.linkedin.com/jobs/search/"
LI_ACCOUNT_LABEL, LI_ACCOUNT_ORIGIN = "LinkedIn (your account)", "LinkedIn searched with your keywords, signed in"
LI_BASE = "https://www.linkedin.com"

# how much each search reads in one scan (a few dozen offers: what keeps an account and an address out of trouble)
MAX_KEYWORDS, PER_KEYWORD, DETAILS_PER_KEYWORD = 50, 50, 10  # every keyword (10 Dec 2026: miss no offer)
LI_KEYWORDS, LI_PAGES, LI_DETAILS, LI_PAUSE = 6, 2, 40, 5.0
LI_HOURS, LI_CLICK, LI_PER_KEYWORD = 24, 3.0, 25  # LinkedIn: the last 24 hours only (the user's choice, 9 Dec 2026)
# LinkedIn's new search: every keyword of the profile (25 at most), every page while it still holds wanted titles (8 pages
# of 25 at most): its AI search ranks by relevance and announces 'more than 99 results' for 24 hours (10 Dec 2026)
LI_ALL_KEYWORDS, LI_MAX_PAGES = 50, 8
# results clicked in one scan at most: what keeps the account out of LinkedIn's limits (a first full pass of 42 keywords
# went past 120 in its first keyword, 10 Dec 2026). The rest is read at the next scan: one read is never clicked again
LI_MAX_CLICKS = 300
LI_FRESH_TAB, LI_CRASHES = 60, 3  # a fresh tab every 60 clicks; a crashed tab replaced 3 times at most


def keywords(cfg, n) -> list[str]:
    """The profile's keywords, each once, the first n."""
    words = (cfg.get("_profile") or {}).get("keywords") or []
    return list(dict.fromkeys(w.strip() for w in words if len(w.strip()) >= 2))[:n]


def hours(cfg):
    """The date range in hours for the boards' own date filter (None: 'All dates' or a custom range, filtered after)."""
    days = PRESET_DAYS.get(cfg.get("date_preset", "Last 30 days"))
    return days * 24 if days else None


def place(cfg) -> str:
    return (cfg.get("boards_location") or "France").strip() or "France"


def _blocked(error: str) -> bool:
    return bool(re.search(r"\b(?:403|429|999)\b|blocked|captcha|checkpoint|challenge|authwall", error or "", re.I))


# --------------------------------------------------------------------------- JobSpy: LinkedIn (guest) and Indeed
def _jobspy(site, term, cfg, n):
    """One JobSpy search. -> (its scraper, the offers found). Its error, when it stopped on one: scraper.error."""
    from jobspy.indeed import Indeed
    from jobspy.linkedin import LinkedIn
    from jobspy.model import Country, DescriptionFormat, ScraperInput, Site
    where = place(cfg)
    inp = ScraperInput(site_name=[Site(site)], search_term=term, country_indeed=Country.FRANCE, results_wanted=n,
                       hours_old=LI_HOURS if site == "linkedin" else hours(cfg), description_format=DescriptionFormat.PLAIN,
                       location=None if site == "indeed" and where.lower() == "france" else where)
    sc = {"linkedin": LinkedIn, "indeed": Indeed}[site]()
    return sc, sc.scrape(inp)


def _raw_of(p, site) -> dict:
    """A JobSpy offer in the app's own form."""
    where = p.location.display_location() if p.location else ""
    kinds = ", ".join(getattr(k, "value", str(k)) for k in (p.job_type or []))
    return _raw(p.title or "", p.job_url, employer=p.company or "", location=where, description=p.description or "",
                apply_url=p.job_url_direct or p.job_url, employment_type=kinds, remote_hint=p.is_remote or None,
                country_hint="France" if re.search(r"france", where, re.I) else None, conf=0.8, provenance=f"jobspy-{site}",
                **_date(p.date_posted.isoformat() if p.date_posted else "", f"{site} date posted", cap=0.8))


def crawl_jobspy(f, url, cfg, known, st, run=_jobspy):
    """LinkedIn and Indeed searched with the profile's keywords through JobSpy (no account). A board that refuses (HTTP
    403 / 429, 'blocked') is left for the rest of this scan, never asked again in it. On LinkedIn, an offer's description
    is read only when its date and title may be wanted (worth_opening), DETAILS_PER_KEYWORD at most per keyword."""
    words = keywords(cfg, MAX_KEYWORDS)
    if not words:
        raise ConnectionError("no keyword in the search profile: nothing to search on LinkedIn and Indeed")
    f.note(f"JobSpy: LinkedIn and Indeed searched for {len(words)} keywords of the profile, in {place(cfg)}, "
           f"{PER_KEYWORD} offers each at most (no account, no proxy)")
    seen, stopped, found = set(known), {}, 0
    # LinkedIn read with the user's account: JobSpy reads Indeed only (no second reading of LinkedIn, whose guest pages
    # refuse a shared mobile address at once - 8 Dec 2026)
    sites = ("indeed",) if cfg.get("linkedin_account", True) else ("linkedin", "indeed")
    for w in words:
        for site in sites:
            if site in stopped:
                continue
            if st.deadline and time.time() > st.deadline:
                f.note("JobSpy: the time for this search is up")
                st.details_capped = True
                return
            try:
                sc, posts = run(site, w, cfg, PER_KEYWORD)
            except Exception as e:  # noqa: BLE001 - one board's failure never stops the other
                sc, posts = None, []
                err = str(e)
            else:
                err = getattr(sc, "error", "") or ""
            jobs, opened = [], 0
            for p in posts:
                raw = _raw_of(p, site)
                if not raw["url"] or normalize_url(raw["url"]) in seen:
                    continue
                seen.add(normalize_url(raw["url"]))
                if site == "linkedin" and sc is not None and not raw["description"] and opened < DETAILS_PER_KEYWORD \
                        and not stopped.get(site) and worth_opening(cfg, raw):
                    opened += 1
                    try:
                        time.sleep(4)  # JobSpy's own pace between LinkedIn pages
                        d = sc._fetch_details(p.id.split("-")[-1] if p.id else raw["url"].rstrip("/").rsplit("/", 1)[-1])
                    except Exception:  # noqa: BLE001
                        d = {}
                    raw["description"] = d.get("description") or ""
                    if _blocked(" ".join(getattr(sc, "warnings", [])[-1:])):
                        stopped[site] = "it refused the offers' pages"
                jobs.append(raw)
            found += len(jobs)
            yield Page(f"{site}:{w}", url, jobs, ordered=False)
            if err:
                if _blocked(err):
                    stopped[site] = err[:120]
                    f.note(f"JobSpy: {site.title()} refuses more reading for now ({err[:80]}): left for the rest of this "
                           "scan, never got around")
                else:
                    f.note(f"JobSpy {site} '{w}': {err[:100]}")
    f.note(f"JobSpy: {found} offers of LinkedIn and Indeed" + (f"; stopped: {', '.join(stopped)}" if stopped else ""))
    if not found and len(stopped) == len(sites):
        raise AccessError("access_restricted: LinkedIn and Indeed refused the reading for now (" +
                          "; ".join(f"{k}: {v}" for k, v in stopped.items())[:200] + "), never got around")


# --------------------------------------------------------------------------- a blocked company's offers, on Indeed
# A company's career site that refuses the app (Workday's challenge to Python clients, a 403/406 anti-bot page) is never
# got around: its offers are searched where the company also posts them, on Indeed, by its name and the profile's keywords
# in ONE search ('company:"Airbus" ("data scientist" OR ...)': 41 Airbus offers on 11 Dec 2026, AI Platform Engineer,
# Ingénieur IA Agentique...), and only the offers of that company are kept.
COMPANY_RESULTS = 150
INDEED_PAUSE = 2.0  # seconds between two companies' searches
_INDEED_REST = {"until": 0.0, "last": 0.0}
_LI_LOCK = threading.Lock()  # Indeed refused: no other company searched there for a while
# Workday tenants whose address does not give the company's name (its site's name is 'External', 'EXTERNALALL'...)
COMPANY_NAMES = {"ag": "Airbus", "alliancewd": "Renault", "arianegroup": "ArianeGroup", "analogdevices": "Analog Devices",
                 "gevernova": "GE Vernova", "sec": "Samsung", "neosoft": "Neo-Soft", "open": "Groupe Open",
                 "dxctechnology": "DXC Technology", "airliquidehr": "Air Liquide", "pernodricard": "Pernod Ricard"}
_SITE_NOISE = re.compile(r"(?i)external\w*|careers?|carri[eè]res?|site|page\d*|jobs?|all|professional|global|hr|\d+")
_NOT_NAME = {"groupe", "group", "sa", "sas", "se", "france", "the", "de", "la", "le"}


def company_name(url: str, label: str = "") -> str:
    """The company a blocked career site belongs to, as job boards write it ('' for a job board's own search page: it is
    no company). Workday: its tenant's known name, else its site's ('NVIDIAExternalCareerSite' -> 'NVIDIA')."""
    from urllib.parse import urlparse
    from .store import company_from_url
    from .urlclean import JOB_BOARDS
    p = urlparse(url)
    host, seg = (p.hostname or "").lower(), [x for x in p.path.split("/") if x]
    if any(b in host for b in JOB_BOARDS) and not any(x in seg for x in ("companies", "entreprises", "company")):
        return ""
    if "myworkday" in host:
        tenant = host.split(".")[0]
        if tenant in COMPANY_NAMES:
            return COMPANY_NAMES[tenant]
        site = next((x for x in reversed(seg) if not re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", x)), "")
        site = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", re.sub(r"([a-z])([A-Z])", r"\1 \2", site))
        words = [w for w in re.split(r"[\s_\-]+", site) if w and not _SITE_NOISE.fullmatch(w)]
        return " ".join(words) or tenant
    return label or company_from_url(url)


def same_employer(employer: str, name: str) -> bool:
    """An offer's employer is that company ('AIRBUS PROTECT', 'Airbus UpNext SAS' for Airbus; 'Groupe OPEN' for Groupe Open),
    never another one that only shares a word or starts the same ('OpenClassrooms' is not Open)."""
    from .web import norm
    e, n = norm(employer or ""), norm(name or "")
    words = [w for w in re.findall(r"[a-z0-9&]+", n) if w not in _NOT_NAME] or re.findall(r"[a-z0-9&]+", n)
    if not e or not words:
        return False
    if all(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", e) for w in words):
        return True
    glued, e_glued = "".join(words), re.sub(r"[^a-z0-9&]", "", e)
    return len(glued) >= 5 and re.search(rf"(?<![a-z0-9]){re.escape(glued)}", re.sub(r"[^a-z0-9& ]", "", e)) is not None \
        or (len(glued) >= 6 and e_glued.startswith(glued))


def company_query(name: str, words) -> str:
    return f'company:"{name}" (' + " OR ".join(f'"{w}"' for w in words) + ")"


def core_name(name: str) -> str:
    """The company's own words, without 'Group', 'SA', 'France'...: 'Sii Group' -> 'Sii' (Indeed writes its employer 'SII':
    0 offers searched as 'Sii Group', 8 as 'Sii', 18 Dec 2026). '' when nothing is left or nothing was taken out."""
    core = " ".join(w for w in name.split() if w.lower() not in _NOT_NAME)
    return core if core and core != name.strip() else ""


def crawl_company_on_indeed(f, url, name, cfg, known, st, run=None):
    """A blocked company's offers on Indeed: one search with its name and every keyword of the profile, the scan's date
    range (a second with its own words when the first finds none of its offers: core_name); only the offers whose employer
    is that company. -> its pages; nothing when Indeed refuses (never got around)."""
    run = run or _jobspy
    words = keywords(cfg, MAX_KEYWORDS)
    if not words or not name:
        return
    if time.time() < _INDEED_REST["until"]:
        f.note("Indeed refused a search a few minutes ago: not asked again for this company")
        return
    seen, jobs, others, answered, before = set(known), [], 0, False, 0
    # its full name first; nothing of it found: once more with its own words only (a short name alone, 'Open', would
    # bring too many other companies to search with first)
    for asked in [name] + [core_name(name)] * bool(core_name(name)):
        if jobs or time.time() < _INDEED_REST["until"]:
            break
        wait = INDEED_PAUSE - (time.time() - _INDEED_REST["last"])
        if wait > 0:
            time.sleep(wait)
        _INDEED_REST["last"] = time.time()
        try:
            sc, posts = run("indeed", company_query(asked, words), cfg, COMPANY_RESULTS)
            err = getattr(sc, "error", "") or ""
        except Exception as e:  # noqa: BLE001
            posts, err = [], str(e)
        if err and _blocked(err):
            _INDEED_REST["until"] = time.time() + 30 * 60
            f.note(f"Indeed refuses more reading for now ({err[:80]}): never got around")
        answered = answered or not err
        for p in posts:
            raw = _raw_of(p, "indeed")
            if not same_employer(raw["employer"], name):
                others += 1  # another company's offer that names it
                continue
            if raw["url"] and normalize_url(raw["url"]) not in seen:
                seen.add(normalize_url(raw["url"]))
                raw["provenance"] = "indeed-company"
                jobs.append(raw)
            elif raw["url"]:
                before += 1  # already found (at this scan or an earlier one)
    f.note(f"Indeed, {name}: {len(jobs)} offers of {name} for your keywords" + (f" ({others} of other companies left out)"
                                                                                 if others else ""))
    if jobs:
        yield Page(f"indeed:{name}", url, jobs, ordered=False)
    elif answered and st is not None:
        # Indeed answered: the company WAS searched, it simply has nothing new for the profile in the date range (16 Dec
        # 2026: 13 Workday companies, 'Last 24 hours', reported as plainly 'blocked' as if never searched at all)
        preset = cfg.get("date_preset") or ""
        when = f" ({preset.lower()})" if preset.startswith("Last") else " in the date range"
        st.indeed_checked = (f"its offers searched on Indeed instead: {before} already found, none new for your keywords"
                             if before else f"its offers searched on Indeed instead: none for your keywords{when}")


# --------------------------------------------------------------------------- LinkedIn signed in, in the app's browser
# the cards of a search's results, whatever LinkedIn's layout: every link to an offer, with its card's lines of text
_CARDS_JS = r"""() => { const out = [], seen = new Set();
  for (const a of document.querySelectorAll('a[href*="/jobs/view/"]')) {
    const m = a.href.match(/\/jobs\/view\/(?:[^/?#]*-)?(\d{6,})/); if (!m || seen.has(m[1])) continue; seen.add(m[1]);
    const card = a.closest('li, [data-job-id], [data-occludable-job-id], .job-card-container, .base-card') || a.parentElement;
    const t = card.querySelector('time');
    out.push({id: m[1], title: (a.getAttribute('aria-label') || a.innerText || '').split('\n')[0].trim(),
              lines: (card.innerText || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 10),
              time: t ? (t.getAttribute('datetime') || t.innerText || '') : ''}); }
  return out; }"""
_DETAILS_JS = r"""() => { const q = s => document.querySelector(s);
  const d = q('#job-details') || q('.jobs-description__content') || q('.jobs-box__html-content') || q('.show-more-less-html__markup');
  const top = q('.job-details-jobs-unified-top-card__primary-description-container') || q('.jobs-unified-top-card') ||
              q('.topcard__flavor-row') || q('main');
  return {description: d ? d.innerText.trim() : '', top: top ? top.innerText.slice(0, 400) : ''}; }"""
_NOT_A_FACT = re.compile(r"^(?:promoted|promu|easy apply|candidature simplifi|with verification|avec v[ée]rification|"
                         r"actively recruiting|recrutement actif|viewed|vu\b|applied|\d+ (?:applicants|candidats)|"
                         r"publication|posted|reposted|republi|soyez l.un des premiers|be an early applicant|·$)", re.I)
_VERIFIED = re.compile(r"\s*\((?:offre d.emploi v[ée]rifi[ée]e|verified job)\)\s*$|\s+(?:with verification|avec "
                       r"v[ée]rification)$", re.I)
_AGO = re.compile(r"(?:il y a|reposted|republi[ée]e?)?\s*\d+\s*(?:minutes?|hours?|heures?|days?|jours?|weeks?|semaines?|"
                  r"months?|mois)\s*(?:ago)?|\b(?:today|aujourd.hui|yesterday|hier)\b", re.I)


def li_state(url: str, text: str) -> str:
    """What LinkedIn shows the app's browser: 'signed_out' (its sign-in or join page), 'check' (a security check, a
    captcha, 'unusual activity'), else 'ok'."""
    u, t = (url or "").lower(), (text or "")[:3000]
    if re.search(r"/checkpoint/|/challenge|captcha", u) or re.search(
            r"security check|v[ée]rification de s[ée]curit[ée]|unusual activity|activit[ée] inhabituelle|"
            r"let.s do a quick security check|prove you.re not a robot|n.[êe]tes pas un robot", t, re.I):
        return "check"
    if re.search(r"/(?:login|uas/login|signup|authwall)\b", u) or re.search(
            r"^\s*(?:sign in|s.identifier|join linkedin|rejoindre linkedin)\b", t, re.I | re.M) and "/jobs/" not in u:
        return "signed_out"
    return "ok"


def card_raw(c: dict) -> dict:
    """A results card ({id, title, lines, time}) -> the app's offer: its title, company and place from the card's lines."""
    title = _VERIFIED.sub("", c.get("title") or "").strip()
    facts = [x for x in c.get("lines") or [] if x and _VERIFIED.sub("", x).strip() != title and not x.startswith(title)
             and not _NOT_A_FACT.match(x) and not _AGO.fullmatch(x.strip())]
    when = c.get("time") or next((x for x in c.get("lines") or [] if _AGO.search(x)), "")
    return _raw(title, f"{LI_BASE}/jobs/view/{c['id']}", employer=facts[0] if facts else "",
                location=facts[1] if len(facts) > 1 else "", conf=0.75, provenance="linkedin-account",
                **_date(when, "linkedin card", cap=0.7))


def _browser_page(pw):
    """A page in the app's own browser (where the user signed in to LinkedIn), in a minimized window of its own: the
    reading never takes the user's screen. -> (browser, page)."""
    from . import apply as A
    if not A.start_app_browser(pw.chromium.executable_path, A.APP_URL, A.PROFILE_DIR):
        raise ConnectionError("the app's browser did not start")
    br = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{A.CDP_PORT}")
    ctx = br.contexts[0] if br.contexts else br.new_context()
    try:
        cdp = br.new_browser_cdp_session()
        with ctx.expect_page(lambda p: p.url in ("", "about:blank"), timeout=15000) as info:
            cdp.send("Target.createTarget", {"url": "about:blank", "newWindow": True, "background": True,
                                              "windowState": "minimized"})
        return br, info.value
    except Exception:
        return br, ctx.new_page()


# --------------------------------------------------------------------------- linkedin-jobs-scraper, on the app's browser
LIJS_PER_KEYWORD, LIJS_PACE = 15, 5.0  # offers read per keyword (each one's details too), seconds between offers


class LinkedInRefused(Exception):
    """LinkedIn refused the reading (HTTP 429, a security check): stopped at once, never got around."""


def _lijs():
    """The linkedin-jobs-scraper package (MIT, spinlud), on the app's ordinary Playwright: its 'patchright' (a Playwright
    patched against bot detection) is never installed nor used - the package names it in one module, and plain Playwright
    keeps its API. -> the package's scraper class run in the app's own browser, or None when it is not installed."""
    import sys
    try:
        import playwright
        import playwright.async_api
        if "patchright" not in sys.modules:
            sys.modules["patchright"], sys.modules["patchright.async_api"] = playwright, playwright.async_api
        from linkedin_jobs_scraper import LinkedinScraper
        from linkedin_jobs_scraper.exceptions import CallbackException
        from linkedin_jobs_scraper.strategies import authenticated_strategy as strategy
    except Exception:  # noqa: BLE001 - not installed: the app's own reader
        return None
    from contextlib import asynccontextmanager
    strategy.THROTTLE_BACKOFF_DELAYS = ()  # a 429 is never asked again: the first refusal stops the reading

    class Stop(CallbackException):
        pass

    def refused(self, tag):  # the package's own 'slow down' on a 429: here, stop
        raise Stop("LinkedIn answered 429 (too many requests)")
    strategy.AuthenticatedStrategy._slow_down = refused

    class AppBrowserScraper(LinkedinScraper):
        """The package's reading of LinkedIn in the app's own browser, where the user signed in himself: an ordinary
        Chromium, never the package's own browser (its masked User-Agent, its hidden navigator.webdriver)."""

        @asynccontextmanager
        async def _browser(self):
            from playwright.async_api import async_playwright
            from . import apply as A
            async with async_playwright() as pw:
                if not A.start_app_browser(pw.chromium.executable_path, A.APP_URL, A.PROFILE_DIR):
                    raise ConnectionError("the app's browser did not start")
                br = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{A.CDP_PORT}")
                ctx = br.contexts[0] if br.contexts else await br.new_context()
                try:
                    cdp = await br.new_browser_cdp_session()
                    async with ctx.expect_page(lambda p: p.url in ("", "about:blank"), timeout=15000) as info:
                        await cdp.send("Target.createTarget", {"url": "about:blank", "newWindow": True, "background": True,
                                                                "windowState": "minimized"})
                    page = await info.value
                except Exception:  # noqa: BLE001
                    page = await ctx.new_page()
                try:
                    yield page
                finally:
                    try:
                        await page.close()
                    except Exception:  # noqa: BLE001
                        pass
                    await br.close()  # (connected: only disconnected, the browser and its tabs stay open)
    AppBrowserScraper.Stop = Stop
    return AppBrowserScraper


def _lijs_raw(d) -> dict:
    """One offer of linkedin-jobs-scraper (its EventData) in the app's own form."""
    jid = d.job_id or re.search(r"/jobs/view/(?:[^/?#]*-)?(\d+)", d.link or "").group(1)
    return _raw(d.title or "", f"{LI_BASE}/jobs/view/{jid}", employer=d.company or "", location=d.place or "",
                description=d.description or "", apply_url=d.apply_link or f"{LI_BASE}/jobs/view/{jid}", conf=0.8,
                provenance="linkedin-jobs-scraper", **_date(d.date or d.date_text or "", "linkedin date", cap=0.8))


def crawl_linkedin_lijs(f, url, cfg, known, st, cls=None):
    """LinkedIn signed in, read by linkedin-jobs-scraper in the app's browser: the profile's keywords (LI_KEYWORDS at most),
    LIJS_PER_KEYWORD offers each, newest first, in the date range and the chosen place, a fixed LIJS_PACE s between offers
    (its own 'adaptive' pace, faster after a calm while, is off). The first 429, a missing session or a security check
    stops it at once. -> raises LookupError when the package is not installed or does not understand LinkedIn's page (the
    app's own reader takes over)."""
    cls = cls or _lijs()
    if cls is None:
        raise LookupError("linkedin-jobs-scraper is not installed")
    from linkedin_jobs_scraper.events import Events
    from linkedin_jobs_scraper.exceptions import InvalidCookieException, PageStructureError
    from linkedin_jobs_scraper.filters import TimeFilters
    from linkedin_jobs_scraper.query import Query, QueryFilters, QueryOptions
    words = keywords(cfg, LI_KEYWORDS)
    if not words:
        raise ConnectionError("no keyword in the search profile: nothing to search on LinkedIn")
    when = TimeFilters.DAY  # LinkedIn: the last 24 hours only (the user's choice, 9 Dec 2026)
    from . import apply as A
    sc = cls(headless=False, slow_mo=LIJS_PACE, adaptive_slow_mo=False, chrome_user_data_dir=str(A.PROFILE_DIR))
    got, errors = [], []
    sc.on(Events.DATA, lambda d: got.append(d))
    sc.on(Events.ERROR, lambda e: errors.append(str(e)[:300]))
    sc.on(Events.INVALID_SESSION, lambda: errors.append("INVALID_SESSION"))
    queries = [Query(query=w, options=QueryOptions(locations=[place(cfg)], limit=LIJS_PER_KEYWORD, apply_link=True,
                                                   filters=QueryFilters(time=when))) for w in words]
    f.note(f"LinkedIn (your account, linkedin-jobs-scraper): {len(words)} keywords in {place(cfg)}, {LIJS_PER_KEYWORD} "
           f"offers each at most, one every {LIJS_PACE:.0f} s, in the app's own browser")
    try:
        sc.run(queries)
    except cls.Stop as e:
        f.note(f"LinkedIn refuses more reading for now ({e}): stopped for this scan, never got around")
        if not got:
            raise AccessError(f"access_restricted: LinkedIn refused the reading for now ({e}), never got around")
    except InvalidCookieException as e:
        raise AccessError("access_restricted: not signed in to LinkedIn in the app's browser. Open linkedin.com in the "
                          "app's browser and sign in once yourself (the app never types your LinkedIn password), then "
                          f"scan again ({str(e)[:80]})")
    except PageStructureError as e:
        if not got:
            raise LookupError(f"linkedin-jobs-scraper does not understand LinkedIn's page: {str(e)[:120]}")
    if any(li_state("", x) == "check" or re.search(r"checkpoint|captcha|security", x, re.I) for x in errors):
        raise AccessError("access_restricted: LinkedIn asks for a security check (or a captcha): the reading stopped, "
                          "never got around. Pass it yourself in the app's browser before the next scan")
    if not got and "INVALID_SESSION" in errors:
        raise AccessError("access_restricted: not signed in to LinkedIn in the app's browser: sign in once yourself, "
                          "then scan again")
    seen, jobs = set(known), []
    for d in got:
        try:
            raw = _lijs_raw(d)
        except Exception:  # noqa: BLE001 - an offer without its address
            continue
        if normalize_url(raw["url"]) not in seen:
            seen.add(normalize_url(raw["url"]))
            jobs.append(raw)
    f.note(f"LinkedIn (linkedin-jobs-scraper): {len(jobs)} offers" + (f"; {len(errors)} errors" if errors else ""))
    yield Page("lijs", url, jobs, ordered=False)


def crawl_linkedin_account(f, url, cfg, known, st, open_page=None):
    """LinkedIn signed in, in the app's browser, the last 24 hours: LinkedIn's new search page read by the app
    (_linkedin_semantic, whatever the account's language); its older layout (_linkedin_own); linkedin-jobs-scraper (the
    user's choice, 7 Dec 2026) when neither finds the page's results (it needs the account in English)."""
    try:
        yield from _linkedin_semantic(f, url, cfg, known, st, open_page or _browser_page)
        return
    except LookupError as e:
        f.note(f"{e}: its older layout is read")
    got = 0
    for pg in _linkedin_own(f, url, cfg, known, st, open_page or _browser_page):
        got += len(pg.jobs)
        yield pg
    if not got and open_page is None:
        try:
            yield from crawl_linkedin_lijs(f, url, cfg, known, st)
        except LookupError as e:
            f.note(str(e))


# LinkedIn's new search page (December 2026, '/jobs/search-results/', its AI search): the results are blocks to click, an
# offer's id shows only once it is clicked (the page's address, its panel's link), its description in the panel beside
_MARK_JS = r"""() => { const out = []; let n = 0;
  for (const e of document.querySelectorAll('div[role=button][componentkey]')) {
    const lines = (e.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    if (!e.querySelector('figure') || lines.length < 3 || e.getAttribute('aria-label')) continue;
    e.setAttribute('data-jf-card', n); out.push({k: n++, lines: lines.slice(0, 10)}); }
  return out; }"""
_PANEL_JS = r"""k => { const e = document.querySelector(`[data-jf-card="${k}"]`); if (!e) return null;
  e.scrollIntoView({block: 'center'}); e.click(); return true; }"""
_READ_JS = r"""() => { const m = location.href.match(/currentJobId=(\d+)/);
  const ids = [...document.querySelectorAll('a[href*="/jobs/view/"]')].map(a => (a.href.match(/\/jobs\/view\/(\d+)/) || [])[1]).filter(Boolean);
  const t = document.body.innerText; let i = t.indexOf('À propos de l’offre d’emploi'); if (i < 0) i = t.indexOf('About the job');
  let d = i >= 0 ? t.slice(i, i + 8000) : '';
  for (const end of ['À propos de l’entreprise', 'About the company', 'Afficher moins', 'Show less', 'Offres similaires', 'Similar jobs'])
    { const j = d.indexOf(end, 30); if (j > 0) d = d.slice(0, j); }
  return {id: m ? m[1] : (ids[0] || ''), description: d.replace(/^(À propos de l’offre d’emploi|About the job)\s*/, '').trim()}; }"""


CARDS_FILE, SNAPSHOTS, CARD_DAYS = DATA_DIR / "linkedin_cards.json", DATA_DIR / "linkedin_pages", 14


def card_key(lines) -> str:
    """A result block's identity without its id: its title, company and place (never its 'posted 7 hours ago')."""
    from .web import norm
    r = card_raw({"id": "0", "title": (lines or [""])[0], "lines": lines or [], "time": ""})
    return norm(f"{r['title']} | {r['employer']} | {r['location']}")


def load_cards(now=None) -> dict:
    """{card_key: [offer id, last seen]} of the last CARD_DAYS days: a block known at an earlier scan is not clicked again."""
    import json
    now = now or time.time()
    try:
        cards = json.loads(CARDS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in cards.items() if isinstance(v, list) and len(v) == 2 and now - v[1] < CARD_DAYS * 86400}


def save_cards(cards: dict):
    import json
    try:
        CARDS_FILE.parent.mkdir(parents=True, exist_ok=True)
        CARDS_FILE.write_text(json.dumps(cards, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def snapshot(page, why: str, keep: int = 5):
    """The page as LinkedIn drew it when the reader understood nothing of it, kept on this computer (the last `keep`): what
    the reader is adapted from when LinkedIn changes its page again."""
    try:
        SNAPSHOTS.mkdir(parents=True, exist_ok=True)
        name = SNAPSHOTS / f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', why.lower())[:40]}.html"
        name.write_text(f"<!-- {page.url} -->\n" + page.content(), encoding="utf-8")
        for old in sorted(SNAPSHOTS.glob("*.html"))[:-keep]:
            old.unlink()
    except Exception:  # noqa: BLE001 - a snapshot never stops the reading
        pass


def _crashed(e) -> bool:
    """The tab (or the connection to the app's browser) died under the reading: not LinkedIn's doing, a fresh tab goes on."""
    m = str(e).lower()
    return any(x in m for x in ("target crashed", "page crashed", "target closed", "has been closed", "browser closed",
                                "connection closed"))


def _check_page(page):
    state = li_state(page.url, page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''"))
    if state == "signed_out":
        raise AccessError("access_restricted: not signed in to LinkedIn in the app's browser. Open linkedin.com in the app's "
                          "browser and sign in once yourself (the app never types your LinkedIn password), then scan again")
    if state == "check":
        raise AccessError("access_restricted: LinkedIn asks for a security check (or a captcha): the reading stopped at "
                          "once, never got around. Pass it yourself in the app's browser before the next scan")


def _linkedin_semantic(f, url, cfg, known, st, open_page=_browser_page):
    """LinkedIn's new search page, signed in, in the app's browser: '<keyword> in <place>' (its search reads the place in the
    words), the last 24 hours (LI_HOURS), every keyword of the profile (LI_ALL_KEYWORDS at most), page after page while a
    page still holds a wanted title (LI_MAX_PAGES at most). A result whose title, date or place is already unwanted
    (worth_opening) is never clicked; a wanted one is clicked in the page (LI_CLICK s apart, no page loaded for it) for the
    offer's id and its description from the panel beside; one read at an earlier scan, or under another keyword, is not
    clicked again (load_cards). -> raises LookupError when the page shows no result block (an older layout: _linkedin_own)."""
    from playwright.sync_api import sync_playwright
    words = keywords(cfg, LI_ALL_KEYWORDS)
    if not words:
        raise ConnectionError("no keyword in the search profile: nothing to search on LinkedIn")
    f.note(f"LinkedIn (your account): {len(words)} keywords in {place(cfg)}, the last {LI_HOURS} hours, every page while it "
           f"holds wanted titles ({LI_MAX_PAGES} at most), wanted results only clicked, one every {LI_CLICK:.0f} s")
    seen, found, memory = set(known), 0, load_cards()
    tally = {"pages": 0, "results": 0, "unwanted": 0, "known": 0, "clicked": 0, "no_id": 0}
    crashes, fresh_at = 0, 0
    with _LI_LOCK, sync_playwright() as pw:  # one LinkedIn reading at a time in the app's browser (sites read in parallel)
        br, page = open_page(pw)

        def reopen():
            nonlocal br, page
            for old in (page, br):  # (the browser connection is only disconnected: the app's browser stays open)
                try:
                    old.close()
                except Exception:
                    pass
            br, page = open_page(pw)

        def read_page(w, n, prev, jobs):
            """One search page: -> (its blocks' keys, wanted, how many blocks, stop) with `jobs` filled as the results are
            read (kept when the tab crashes halfway). stop: 'end' (no further page), 'budget' (LI_MAX_CLICKS reached)."""
            q = {"keywords": f"{w} in {place(cfg)}", "f_TPR": f"r{LI_HOURS * 3600}", "start": 25 * n}
            page.goto(f"{LI_BASE}/jobs/search-results/?" + urlencode(q), wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(int(LI_PAUSE * 1000))
            _check_page(page)
            cards = page.evaluate(_MARK_JS)
            if not cards:
                if tally["pages"] == 0 and n == 0 and w == words[0]:
                    snapshot(page, f"no result block {w}")
                    raise LookupError("LinkedIn shows no result block of its new search page")
                return None, 0, 0, "end"  # the end of this keyword's results
            keys = [card_key(c["lines"]) for c in cards]
            if keys == prev:
                return keys, 0, len(cards), "end"  # LinkedIn shows the same page again: no further page
            tally["pages"], tally["results"] = tally["pages"] + 1, tally["results"] + len(cards)
            wanted, missed = 0, 0
            for c, key in zip(cards, keys):
                first = card_raw({"id": "0", "title": c["lines"][0], "lines": c["lines"], "time": ""})
                if not worth_opening(cfg, first):
                    tally["unwanted"] += 1  # its title, date or place is already out: never clicked
                    continue
                wanted += 1
                known_id = (memory.get(key) or [None])[0]
                if known_id and normalize_url(f"{LI_BASE}/jobs/view/{known_id}") in seen:
                    tally["known"] += 1  # read at an earlier scan, under another keyword, or before a crash: not again
                    memory[key][1] = time.time()
                    continue
                if tally["clicked"] >= LI_MAX_CLICKS:
                    return keys, wanted, len(cards), "budget"
                if not page.evaluate(_PANEL_JS, c["k"]):
                    continue
                page.wait_for_timeout(int(LI_CLICK * 1000))
                d = page.evaluate(_READ_JS)
                tally["clicked"] += 1
                if not d.get("id"):
                    missed += 1
                    tally["no_id"] += 1
                    continue
                memory[key] = [d["id"], time.time()]
                raw = card_raw({"id": d["id"], "title": c["lines"][0], "lines": c["lines"], "time": ""})
                if normalize_url(raw["url"]) in seen:
                    continue
                seen.add(normalize_url(raw["url"]))
                raw["description"] = d.get("description") or ""
                jobs.append(raw)
            if missed > max(2, wanted // 2):
                snapshot(page, f"no offer id {w}")  # the panel changed: kept to adapt the reader
            _check_page(page)
            return keys, wanted, len(cards), ""

        try:
            for w in words:
                prev, n = None, 0
                if tally["clicked"] - fresh_at >= LI_FRESH_TAB:
                    fresh_at = tally["clicked"]
                    reopen()  # a fresh tab now and then: a tab that clicked hundreds of results ends up crashing
                while n < LI_MAX_PAGES:
                    if st.deadline and time.time() > st.deadline:
                        st.details_capped = True
                        f.note(f"LinkedIn: the time for this search is up at '{w}'")
                        return
                    jobs = []
                    try:
                        prev, wanted, count, stop = read_page(w, n, prev, jobs)
                    except Exception as e:  # noqa: BLE001
                        if not _crashed(e) or crashes >= LI_CRASHES:
                            raise
                        crashes += 1
                        found += len(jobs)
                        if jobs:
                            yield Page(f"li:{w}:{n}", url, jobs, ordered=False)  # what was read before the crash
                        f.note(f"LinkedIn: the tab stopped at '{w}' ({str(e).splitlines()[0][:80]}): a fresh one reads "
                               "the same page again, its results already read are not clicked again")
                        fresh_at = tally["clicked"]
                        reopen()
                        continue
                    found += len(jobs)
                    yield Page(f"li:{w}:{n}", url, jobs, ordered=False)
                    if stop == "budget":
                        f.note(f"LinkedIn: {LI_MAX_CLICKS} results read in this scan (the limit that protects your "
                               "account): the others are read at the next scan")
                        return
                    if stop or not wanted or count < 20:
                        break  # the end, a page without one wanted title (its search ranks by relevance), or the last page
                    n += 1
        finally:
            save_cards(memory)
            try:
                page.close()
            except Exception:
                pass
            try:
                br.close()  # (connected to the app's browser: only disconnected, the browser stays open)
            except Exception:
                pass
    f.note(f"LinkedIn (your account): {found} new offers of the last {LI_HOURS} hours - {tally['pages']} pages, "
           f"{tally['results']} results: {tally['unwanted']} unwanted by their title, date or place (not clicked), "
           f"{tally['known']} already known, {tally['clicked']} clicked" + (f", {tally['no_id']} without an id" if tally["no_id"] else ""))


def _linkedin_own(f, url, cfg, known, st, open_page=_browser_page):
    """LinkedIn's job search, signed in, in the app's browser: each keyword of the profile (LI_KEYWORDS at most), newest
    first, in the date range, LI_PAGES pages each; an offer's own page (its description and date) only when its title
    may be wanted, LI_DETAILS at most a scan. LI_PAUSE seconds between pages. Signed out: said, nothing read. A security
    check or a captcha: stopped at once and said, never got around."""
    from playwright.sync_api import sync_playwright
    words = keywords(cfg, LI_KEYWORDS)
    if not words:
        raise ConnectionError("no keyword in the search profile: nothing to search on LinkedIn")
    f.note(f"LinkedIn (your account): {len(words)} keywords in {place(cfg)}, {LI_PAGES} pages each at most, one page every "
           f"{LI_PAUSE:.0f} s")
    seen, opened, found = set(known), 0, 0
    with sync_playwright() as pw:
        br, page = open_page(pw)
        try:
            for w in words:
                for n in range(LI_PAGES):
                    if st.deadline and time.time() > st.deadline:
                        st.details_capped = True
                        return
                    q = {"keywords": w, "location": place(cfg), "sortBy": "DD", "start": 25 * n,
                         "f_TPR": f"r{LI_HOURS * 3600}"}
                    page.goto(f"{LI_BASE}/jobs/search/?" + urlencode(q), wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(int(LI_PAUSE * 1000))
                    state = li_state(page.url, page.evaluate("() => document.body ? document.body.innerText : ''"))
                    if state == "signed_out":
                        raise AccessError("access_restricted: not signed in to LinkedIn in the app's browser. Open "
                                          "linkedin.com in the app's browser and sign in once yourself (the app never types "
                                          "your LinkedIn password), then scan again")
                    if state == "check":
                        raise AccessError("access_restricted: LinkedIn asks for a security check (or a captcha): the "
                                          "reading stopped at once, never got around. Pass it yourself in the app's browser "
                                          "before the next scan")
                    for _ in range(4):  # the results list loads its cards as it scrolls
                        page.evaluate("() => { const l = document.querySelector('.jobs-search-results-list, "
                                      ".scaffold-layout__list > div, main'); (l || document.scrollingElement).scrollBy(0, 2500); }")
                        page.wait_for_timeout(700)
                    cards = page.evaluate(_CARDS_JS)
                    jobs = []
                    for c in cards:
                        raw = card_raw(c)
                        if normalize_url(raw["url"]) in seen:
                            continue
                        seen.add(normalize_url(raw["url"]))
                        if opened < LI_DETAILS and worth_opening(cfg, raw):
                            opened += 1
                            page.goto(raw["url"], wait_until="domcontentloaded", timeout=45000)
                            page.wait_for_timeout(int(LI_PAUSE * 1000))
                            if li_state(page.url, page.evaluate("() => document.body ? document.body.innerText : ''")) == "check":
                                raise AccessError("access_restricted: LinkedIn asks for a security check: the reading "
                                                  "stopped at once, never got around")
                            d = page.evaluate(_DETAILS_JS)
                            raw["description"] = d.get("description") or ""
                            if not raw["date"] and _AGO.search(d.get("top") or ""):
                                raw.update(_date(_AGO.search(d["top"]).group(0), "linkedin offer page", cap=0.7))
                        jobs.append(raw)
                    found += len(jobs)
                    yield Page(f"li:{w}:{n}", url, jobs, ordered=False)
                    if len(cards) < 20:  # the last page of this keyword's results
                        break
        finally:
            try:
                page.close()
            except Exception:
                pass
            try:
                br.close()  # (connected to the app's browser: only disconnected, the browser stays open)
            except Exception:
                pass
    f.note(f"LinkedIn (your account): {found} offers, {opened} offer pages opened")


def open_linkedin_signin() -> bool:
    """LinkedIn's sign-in page opened in a tab of the app's own browser (started when it is not), for the user to sign in
    once himself: the app never types or keeps the LinkedIn password. -> True once the tab is asked for."""
    import urllib.request
    from playwright.sync_api import sync_playwright
    from . import apply as A
    with sync_playwright() as pw:
        exe = pw.chromium.executable_path
    if not A.start_app_browser(exe, A.APP_URL, A.PROFILE_DIR):
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{A.CDP_PORT}/json/new?{LI_BASE}/login", method="PUT")
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status == 200
