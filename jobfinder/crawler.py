"""crawler.py - which reader handles a website, and the generic crawler for career pages built on no known platform.

Order for every website (crawl_source):
  1. a platform adapter (adapters.py) when the URL or the page reveals the platform - exact dates, no browser;
  2. the generic crawler: JSON-LD JobPosting, job data embedded in the page (Next.js...), job links + listing-card dates,
     pagination; a page that is empty without JavaScript is rendered once in a headless browser;
  3. the AI browser (browser.py) when nothing was found (automatic mode) - it clicks through any website."""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from .adapters import (ADAPTERS, FT_HOSTS, JP_HOSTS, NOT_JOB, Page, _Budget, _open_detail, _raw, is_job_path, _jsonld_jobs, _parse_detail, date_order, detect_from_page, detect_from_url,
                       detect_one_hop, embedded_jobs, find_board, guess_board, jobs_from_json, raw_verdict, worth_opening)
from .classify import classify_location, is_boilerplate_title, location_from_text
from .sitefilters import filtered_url, own_date_filter, with_own_filters
from .dates import _UPDATE_WORDS, _dayfirst, parse_date, text_publication_date
from .config import HW_KEYWORDS_URL, utcnow
from .boards import JOBSPY_URL, LI_ACCOUNT_URL, company_name, crawl_company_on_indeed, crawl_jobspy, crawl_linkedin_account
from .urlclean import JOB_BOARDS, is_job_board
from .web import (PARSER, SCAN_BROWSERS, UA, AccessError, Closed, RobotsRefused, browser_guard, check_url, closed_notice,
                  norm, normalize_url, syntactic_ok)

# job platforms: their offer links count on a company's page whatever their address. Every platform the app reads must be
# here: Inserm's page lists its 152 offers on its Softy board, and without 'softy.pro' the app kept none (17 Nov 2026)
_ATS_HOSTS = ("greenhouse", "lever.co", "ashby", "smartrecruiters", "myworkdayjobs", "myworkdaysite", "breezy.hr", "recruitee",
              "teamtailor", "icims", "welcomekit", "welcometothejungle", "jobteaser", "taleez", "flatchr", "digitalrecruiters",
              "personio", "softy.pro", "workable.com", "eightfold.ai", "talent-soft.com", "successfactors", "jobaffinity",
              "join.com")


# (H/F), (F/H), (M/F), and the three-letter marks: (H/F/X), (m/w/d), (m/w/x) (Sii's German offers, 26 Nov 2026), (m/f/d),
# (f/m/x), (m/w/divers)
_GENDER = re.compile(r"[(\[]?\b(?:h\s*/\s*f|f\s*/\s*h|m\s*/\s*f|f\s*/\s*m|"
                     r"[hfmw]\s*/\s*[hfmw]\s*/\s*(?:[xnd]|div(?:ers)?)|all genders)\b[)\]]?", re.I)
_CONTRACT = re.compile(r"\b(?:cdi|cdd|stage|stagiaire|internship|intern|alternance|apprenti\w*|th[eè]se|phd|post-?doc\w*|"
                       r"vie|freelance)\b", re.I)


def _looks_like_job_title(text) -> bool:
    """'Ingénieur DevOps Réseau Cloud (F/H)', 'Stage - Data Scientist 6 mois': an offer, whatever its URL
    ('/node/23383'). A gender mark is enough; a contract word only in a title-length text (not the menu 'Stages')."""
    if not 8 <= len(text) <= 160:
        return False
    return bool(_GENDER.search(text)) or (len(text) >= 20 and bool(_CONTRACT.search(text)))


# CGI: 'xweb.asp?Page=JobDetails&Jobid=J1026'; Ingeniance: 'carrieres-offre/?ingeniance_job_id=1076'
_JOB_QUERY = re.compile(r"(?:^|&)(?:[a-z]+_)?(?:job_?id|req_?id|offer_?id|id_?offre)=[\w-]+", re.I)
_CODE = re.compile(r"[\w-]*\d[\w-]*")  # 'J1026-2917': the reference of an offer, the row's next link holds its title
_PLACEHOLDER = re.compile(r"@@|\{\{|\}\}|\$\{|%7B%7B|%24%7B|/:[a-z]\w*(?:/|$)|\[[a-z]\w*\]", re.I)


def _job_links(soup, base, exclude, by_text=True):
    host = urlparse(base).hostname
    out = []
    site = ".".join((host or "").split(".")[-2:])
    for a in soup.find_all("a", href=True):
        if _PLACEHOLDER.search(a["href"]):
            continue  # a template link ('/offers/@@LINK@@', '/job/{{id}}'): the real links come with JavaScript
        u = urljoin(base, a["href"])
        pu = urlparse(u)
        if "//" in pu.path:  # '/fr/jobs//ingenieur-ia': same page as '/fr/jobs/ingenieur-ia'
            pu = pu._replace(path=re.sub(r"/{2,}", "/", pu.path))
            u = urlunparse(pu)
        ats = any(x in (pu.hostname or "") for x in _ATS_HOSTS)
        text = a.get_text(" ", strip=True)
        jobish = (is_job_path(pu.path) or (ats and re.search(r"\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}", pu.path)) or _JOB_QUERY.search(pu.query)
                  or (by_text and len(pu.path) > 2 and not NOT_JOB.search(pu.path) and _looks_like_job_title(text)))
        if pu.scheme in ("http", "https") and jobish and normalize_url(u) not in exclude:
            if pu.hostname == host or ats or (pu.hostname or "").endswith("." + site) or pu.hostname == site:
                nu = normalize_url(u)
                if nu not in out and nu != normalize_url(base):
                    out.append(nu)
    return _offer_links(out, base)[:300]


# websites whose offers all have one address form: their other links that look like offers are lists (Hellowork's keyword
# pages link 32 other keyword pages, 'Offres d'emploi Intelligence artificielle', beside their 20 offers)
_OFFER_ADDRESS = {"www.hellowork.com": re.compile(r"/fr-fr/emplois/\d+\.html$")}


def _offer_links(links, base):
    rx = _OFFER_ADDRESS.get((urlparse(base).hostname or "").lower())
    return [u for u in links if rx.search(urlparse(u).path)] if rx else links


_PAGE_CALL = re.compile(r"\w*page\w*\((?:[^()]*,\s*)?(\d+)\)", re.I)


def _next_page(soup, base, n):
    ln = soup.find("link", rel=lambda v: v and "next" in v)
    if ln and ln.get("href"):
        return urljoin(base, ln["href"])
    for a in soup.find_all("a", href=True):
        label = norm(a.get_text(" ") + " " + (a.get("aria-label") or "") + " " + (a.get("title") or ""))
        if "next" in a.get("rel", []) or re.fullmatch(r"\s*(next( page)?|suivant(e)?|page suivante|aller a la page suivante|"
                                                      r">|>>|›|»|→)\s*", label.strip()):
            return urljoin(base, a["href"])
    for a in soup.find_all("a", href=True):
        # '2', 'Page : 2' (a screen-reader prefix: Crédit Agricole, 1,304 offers of which only page 1 was read), data-page="2"
        label = re.sub(r"^(?:page|p\.?)\s*:?\s*", "", norm(a.get_text(" ", strip=True)))
        if label == str(n + 1) or a.get("data-page") == str(n + 1):
            return urljoin(base, a["href"])
    field = soup.find("input", attrs={"type": "hidden", "name": re.compile(r"^(pn|page|pageno|pagenum|pagenumber)$", re.I)})
    for a in soup.find_all("a") if field else ():  # CGI: 'javascript:gotopage(2)' + field 'pn'; CNRS: onclick="toPage('SearchForm', 2)"
        call = _PAGE_CALL.search(a.get("href") or "") or _PAGE_CALL.search(a.get("onclick") or "")
        if call and int(call[1]) == n + 1:
            sep = "&" if urlparse(base).query else "?"
            kept = re.sub(rf"([?&]){re.escape(field['name'])}=\d+", "", base)
            return f"{kept}{sep}{field['name']}={n + 1}"
    return None


def _form_post(soup, base, nxt):
    """The next page of an ASP.NET-style list is a form sent with POST (CNRS: onclick="toPage('SearchForm', 2)" sets the
    hidden field 'Page'): -> (form address, its fields with the next page number), like a browser sends it; else None."""
    m = re.search(r"[?&](\w+)=(\d+)$", nxt or "")
    field = soup.find("input", attrs={"type": "hidden", "name": m[1]}) if m else None
    form = field.find_parent("form") if field else None
    if not form or (form.get("method") or "get").lower() != "post":
        return None
    data = []
    for i in form.find_all(["input", "select", "textarea"]):
        name, kind = i.get("name"), (i.get("type") or "").lower()
        if not name or kind in ("submit", "button", "image", "file") or (kind in ("checkbox", "radio") and not i.has_attr("checked")):
            continue
        if i.name == "select":
            opt = i.find("option", selected=True) or i.find("option")
            value = opt.get("value", opt.get_text(strip=True)) if opt else ""
        else:
            value = i.get_text() if i.name == "textarea" else i.get("value", "")
        data.append((name, m[2] if name == m[1] else value))
    return urljoin(base, form.get("action") or base), data


_COOKIE_OK = re.compile(r"^\s*(tout accepter|accepter( tout| et fermer)?|j'accepte|accept( all)?( cookies)?|allow all|"
                        r"i agree|ok)\s*$", re.I)
_MORE_CONTROL = re.compile(r"load more|show more|voir plus|charger plus|afficher plus|plus d'offres|plus d’offres|more jobs|"
                           r"plus de r[ée]sultats", re.I)
_NEXT_CONTROL = re.compile(r"^\s*(?:suivant(?:e)?|page suivante|next(?: page)?)\s*[→›»>]?\s*$|^\s*[›»→]\s*$", re.I)
_BROWSERS = SCAN_BROWSERS  # shared with the AI reader; many browsers at once also miss data a page downloads late (IBM: 1 of 29)


def render_js(f, url, cfg):
    """One headless-browser rendering (no AI) for pages that are empty without JavaScript: clicks 'load more', scrolls,
    and keeps the JSON job lists the page downloads. -> (html, jobs_from_network) or (None, [])."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, []
    if (cfg.get("_cancel") is not None and cfg["_cancel"].is_set()) or not check_url(url)[0] or not f.robots_ok(url):
        return None, []  # (stopped: a browser is never opened after Stop)
    found = []

    def grab(resp):
        try:
            if resp.request.resource_type in ("xhr", "fetch") and "json" in (resp.headers.get("content-type") or "") \
                    and len(found) < 2000:
                found.extend(jobs_from_json(resp.json(), url))
        except Exception:
            pass

    try:
        with _BROWSERS, sync_playwright() as pw:
            b = pw.chromium.launch()
            ctx = b.new_context(user_agent=UA, locale="fr-FR")
            ctx.route("**/*", browser_guard(f))  # SSRF, and robots.txt for the page's own data requests
            pg = ctx.new_page()
            pg.on("response", grab)
            pg.goto(url, timeout=cfg["timeout"] * 1000, wait_until="domcontentloaded")
            try:
                pg.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            try:  # a cookie banner often covers the list and its buttons: its optional cookies are refused, as the
                # application window does ('Tout refuser': Groupama's banner covered its 'Suivant →', 26 Nov 2026), else
                # its only choice is pressed ('Accepter', 'OK')
                from .apply import refuse_cookies  # imported late: the application module is not needed otherwise
                if refuse_cookies(pg):
                    pg.wait_for_timeout(800)
                else:
                    ok = pg.get_by_role("button", name=_COOKIE_OK)
                    if not ok.count():  # its accessible name differs from what it shows (Crédit Mutuel's 'Accepter')
                        ok = pg.locator("button, [role=button]").filter(has_text=_COOKIE_OK)
                    if ok.count() and ok.first.is_visible():
                        ok.first.click(timeout=3000)
                        pg.wait_for_timeout(800)
            except Exception:
                pass
            # cfg['_more_clicks'] > 8: the list announces far more offers than it shows (Crédit Mutuel: 15 of 523, more with
            # a 'Plus de résultats' LINK; Groupama: 10 of 581, pages '2', '3', 'Suivant →' run by a script): 'more' is
            # clicked until the list stops growing, else 'next' page after page, each page kept
            limit, clicks, pages, still, last = int(cfg.get("_more_clicks", 8)), True, [], 0, None
            controls = "button, a, [role=button], [role=link], input[type=button], input[type=submit]"
            for _ in range(limit):
                if cfg.get("_cancel") is not None and cfg["_cancel"].is_set():
                    break  # Stop: the offers already shown are kept
                btn = pg.locator(controls).filter(has_text=_MORE_CONTROL)
                try:
                    if clicks and btn.count() and btn.first.is_visible():
                        btn.first.click(timeout=4000)
                    elif limit > 8:
                        step = pg.locator(controls).filter(has_text=_NEXT_CONTROL)
                        if not (step.count() and step.first.is_visible()):
                            break
                        pages.append(pg.content())
                        step.first.click(timeout=4000)
                    else:
                        pg.mouse.wheel(0, 4000)
                except Exception:
                    clicks = False  # the button cannot be clicked (covered, disabled): scrolling only
                pg.wait_for_timeout(700 if limit <= 8 else 1800)  # a list loading its next offers can be slow
                if limit > 8:  # the list stopped changing: its end
                    sig = hash(tuple(pg.eval_on_selector_all("a[href]", "xs => xs.map(x => x.href)")))
                    still, last = (still + 1 if sig == last else 0), sig
                    if still >= 3:
                        break
            html = pg.content()
            if pages:  # every page of a list paged by a script, in one document
                body = lambda h: (re.search(r"<body[^>]*>(.*)</body>", h, re.S | re.I) or [h, h])[1]  # noqa: E731
                html = "<html><body>" + "\n".join(body(h) for h in pages + [html]) + "</body></html>"
            b.close()
            return html, found
    except Exception as e:
        f.note(f"browser rendering failed: {str(e)[:120]}")
        return None, found


def _card_dates(soup, base, now=None, dayfirst=None):
    """url -> (date, conf, source, text): the date written on the LISTING card of each job link ('Posted 3 days ago',
    'Publiée le 01/10/2026'). Only labelled or relative dates: a bare date could be a deadline. Lets the crawler skip
    jobs that are already older than the range without opening them."""
    now, out = now or utcnow(), {}
    for a in soup.find_all("a", href=True):
        u = urljoin(base, a["href"])
        if urlparse(u).scheme not in ("http", "https") or not is_job_path(urlparse(u).path):
            continue
        nu = normalize_url(u)
        if nu in out:
            continue
        node, best = a, None
        for _ in range(5):  # the smallest container that holds this job link and no other job link
            node = node.parent
            if node is None or node.name in ("body", "html", "main", "ul", "ol", "table", "tbody", "section"):
                break
            others = {normalize_url(urljoin(base, x["href"])) for x in node.find_all("a", href=True)
                      if is_job_path(urlparse(urljoin(base, x["href"])).path)}
            if len(others) > 1:
                break
            best = node
        if best is None:
            continue
        txt = best.get_text(" ", strip=True)
        if len(txt) > 700:
            continue
        d, c, t, _rel = text_publication_date(txt, now, dayfirst, loose=True)
        if d is None:
            for tm in best.find_all("time"):
                ctx = norm(tm.parent.get_text(" ", strip=True)[:160]) if tm.parent else ""
                if _UPDATE_WORDS.search(ctx):
                    continue
                v = tm.get("datetime") or tm.get_text(" ", strip=True)
                d, c = parse_date(v, now, dayfirst)
                t = v
                if d is not None and c >= 0.5 and d <= now + timedelta(days=1):
                    break
                d = None
        if d is not None:
            out[nu] = (d, min(c, 0.75), "listing card", t)
    return out


def _card_places(soup, base, url, title=""):
    """Every place written on the job's card in the list ('CDI | Gard (30) | Bagnols Sur Cèze' -> ['Gard (30)', ...])."""
    for a in soup.find_all("a", href=True):
        if normalize_url(urljoin(base, a["href"])) != url:
            continue
        box = a
        for _ in range(3):
            if box.parent is None or len(box.parent.get_text(" ", strip=True)) > 600:
                break
            other = lambda x: (normalize_url(urljoin(base, x["href"])) != url and is_job_path(urlparse(urljoin(base, x["href"])).path))
            if any(other(x) for x in box.parent.find_all("a", href=True)):
                break  # the parent holds another offer's card too: this card ends here
            box = box.parent
        return [p for p in (x.strip() for x in box.get_text("|", strip=True).split("|"))
                if p and p != title.strip() and len(p) <= 60 and classify_location(p)["location_verified"]]
    return []


def _card_location(soup, base, url, title=""):
    """The place written on the job's card in the list, for job pages without one: its first place ('Gard (30) | Bagnols'
    -> 'Gard (30)'). When that first place is abroad and another one is in France ('Bruxelles | Île-de-France', Davidson),
    every place is kept: the offer is open in France too, and its first place alone excluded it."""
    places = list(dict.fromkeys(_card_places(soup, base, url, title)))
    if len(places) > 1 and not classify_location(places[0])["france_eligible"] and any(
            classify_location(x)["france_eligible"] for x in places[1:]):
        return " ; ".join(places)
    return places[0] if places else ""


def _card_abroad(soup, base, url, title=""):
    """The card's place when the card places the offer outside France only ('Bruxelles, Belgique'), else ''. A card that
    also names a French place ('Londres | Paris'), or no place at all, is opened as before."""
    places = _card_places(soup, base, url, title)
    return places[0] if places and not any(classify_location(p)["france_eligible"] for p in places) else ""


_FIELD_LABEL = re.compile(r"\s*(?:url|date|lieu|localisation|location|ville|city|type de contrat|contrat|contract(?: type)?|"
                          r"cat[ée]gorie|category|r[ée]f[ée]rence|ref|secteur|m[ée]tier|exp[ée]rience)\s*:?\s*", re.I)


def _title_in(box):
    """The card's heading, or its 'title' element: 'Assistant.e de direction (F/H)' over 'title_etablissement' (PSL).
    Headings that only name a field ('Date', 'Localisation', 'URL': Ingeniance) are skipped; a heading that reads like
    an offer wins over the others."""
    heads = [h for h in box.find_all(["h1", "h2", "h3", "h4", "h5"]) if not _FIELD_LABEL.fullmatch(h.get_text(" ", strip=True))]
    if heads:
        return next((h for h in heads if _looks_like_job_title(h.get_text(" ", strip=True))), heads[0])
    found = box.find_all(class_=re.compile(r"title", re.I))
    return next((x for x in found if _looks_like_job_title(x.get_text(" ", strip=True))), found[0] if found else None)


_SLUG_FOLDERS = {"job", "jobs", "offre", "offres", "offer", "offers", "emploi", "emplois", "career", "careers", "carriere",
                 "carrieres", "poste", "postes", "detail", "details", "view", "annonce", "annonces", "vacancy", "position", "html",
                 "php", "aspx", "the", "and", "des", "les", "pour", "with"}


def _plain(w):
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def _words(text) -> set:
    return {_plain(w) for w in re.findall(r"[a-z]{3,}", norm(unquote(text or "")))}


def _slug_words(url) -> set:
    """The words of the offer's address ('.../career/manager-ai-transformation-bureau-de-lille' -> {'manager',
    'transformation', 'bureau', 'lille'}): its last segment, or the one before an offer number ('/ingenieur-ia/12345').
    Empty for an address made of numbers and codes ('/job/12345') or of one word ('/trainee5'): nothing to compare."""
    segs = [x for x in urlparse(url).path.split("/") if x]
    for seg in reversed(segs[-2:]):
        tokens = re.split(r"[-_.+,~]+", norm(unquote(re.sub(r"\.(?:html?|php|aspx?)$", "", seg, flags=re.I))))
        words = {_plain(re.sub(r"\d+$", "", t)) for t in tokens if re.fullmatch(r"[a-z]{3,}\d*", t)}
        if words:
            words -= _SLUG_FOLDERS
            return words if len(words) >= 2 else set()
    return set()


def _anchor_title(a):
    """The title one link to an offer gives: its heading when the whole card is the link, else its text; for a button
    ('Lire la suite'), the heading of the card around it. '' when the link names nothing ('I'm interested', a reference)."""
    head = _title_in(a)
    t = (head or a).get_text(" ", strip=True)
    box = a
    for _ in range(4):  # 'Lire la suite' / 'Read more': the title is the heading of the card around the button
        if not _CTA.fullmatch(t):
            break
        box = box.parent
        if box is None:
            return ""
        h = _title_in(box)
        t = h.get_text(" ", strip=True) if h else t
    if _CTA.fullmatch(t) or _CODE.fullmatch(t):
        return ""
    t = _CARD_LABELS.split(t, 1)[0].strip() or t
    return t if 3 <= len(t) <= 200 else ""


def _card_box(soup, base, a, url):
    """The offer's card: the largest box around its link that holds no other offer's link (at most 4 levels up)."""
    box = a
    for _ in range(4):
        up = box.parent
        if up is None or up.name in ("body", "html", "main", "ul", "ol", "table", "tbody") or len(up.get_text(" ", strip=True)) > 800:
            break
        if any(normalize_url(urljoin(base, x["href"])) != url and is_job_path(urlparse(urljoin(base, x["href"])).path)
               for x in up.find_all("a", href=True)):
            break
        box = up
    return box


def _card_title(soup, base, url):
    """The offer's title on the list, used to skip a clearly unwanted offer without opening it. When the offer's address
    is written in words, the title must share one of them: the first link of a card may only show the offer's category
    (Sia Partners: 'Consulting' over 'Manager AI Transformation - Bureau de Lille', in another element of the card); the
    card's element that agrees with the address is taken then, and '' when none does (the offer's page is opened)."""
    anchors = [a for a in soup.find_all("a", href=True) if normalize_url(urljoin(base, a["href"])) == url]
    texts = [t for t in (_anchor_title(a) for a in anchors) if t]
    slug = _slug_words(url)
    if not slug:
        return texts[0] if texts else ""
    agree = [t for t in texts if _words(t) & slug]
    if agree:
        return agree[0]
    if not anchors:
        return ""
    box = _card_box(soup, base, anchors[0], url)
    parts = box.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"]) + box.find_all(class_=re.compile(r"title", re.I)) \
        + box.find_all(["p", "span", "div", "li"])
    for el in parts:
        t = el.get_text(" ", strip=True)
        t = _CARD_LABELS.split(t, 1)[0].strip() or t
        if 3 <= len(t) <= 200 and len(_words(t) & slug) >= min(2, len(slug)) and not _CTA.fullmatch(t):
            return t
    return ""


_CTA = re.compile(r"\s*(lire la suite|en savoir plus|voir (?:l'|l’)?offre|voir le poste|d[ée]couvrir(?: l'offre)?|postuler|"
                  r"read more|learn more|see (?:the )?(?:job|offer)(?: details)?|view (?:job|offer|details)|apply(?: now)?|details?|job details|"
                  r"plus d'infos?|more)\s*[>›→]?\s*", re.I)
_CARD_LABELS = re.compile(r"\s+(?:offer published|published on|posted on|date de publication|publi[ée]e? le|location\s*:|"
                          r"lieu\s*:|localisation\s*:|job category\s*:|cat[ée]gorie\s*:|contract type\s*:|type de contrat\s*:)",
                          re.I)


_OFFER_WORDS = re.compile(r"\b(missions?|profil|profile|poste|position|responsabilit\w+|responsibilit\w+|competences|skills|"
                          r"requirements|qualifications|experience|candidat\w*|apply|postuler|contrat|contract|salaire|salary|"
                          r"remuneration|teletravail|remote|vos taches|your role|we are looking|nous recherchons|"
                          r"description du poste|job description|stage|internship|these|phd|diplome|degree)\b")


def looks_like_offer(text) -> bool:
    """A page that really describes an offer: long enough and with several job-ad words (FR + EN)."""
    t = norm(text or "")
    return len(t) >= 500 and len(set(_OFFER_WORDS.findall(t))) >= 3


_OFFER_NUMBER = re.compile(r"\d{4,}")


def _drop_odd_links(jobs):
    """Page data that mixes other content with its offers (Ubisoft's search also returns 'Anti-Cheat Software',
    '/careers/anti-cheat-software'): when the offers' addresses carry an offer number in one folder
    ('/careers/search/744000160215749-video-editor'), an entry outside that folder with no number, no place and no
    contract is not an offer."""
    def folder(u):
        return urlparse(u or "").path.rstrip("/").rsplit("/", 1)[0]

    def numbered(u):
        return bool(_OFFER_NUMBER.search(urlparse(u or "").path.rstrip("/").rsplit("/", 1)[-1]))
    folders = Counter(folder(j["url"]) for j in jobs if numbered(j["url"]))
    if len(jobs) < 5 or not folders:
        return jobs
    main, n = folders.most_common(1)[0]
    if n < 5 or n < 0.5 * len(jobs):  # the numbered folder must hold the offers ('working-at-ubisoft' pages around them)
        return jobs
    return [j for j in jobs if folder(j["url"]) == main or numbered(j["url"]) or j.get("location") or j.get("employment_type")]


def _drop_listing_pages(jobs, listing_soup):
    """Links that looked like jobs but opened the listing page itself ('Our jobs', 'Nos offres') or a page that is no offer
    are dropped, and one page behind several links (the same heading AND the same text) is kept once. Several offers with
    one title are offers: an ESN posts one role in several cities (Alteca, 17 Nov 2026: 'Business Analyst (H/F)' in Dijon
    and in Vannes, twice 'Ingénieur Développement Fullstack Java/Angular', all four dropped as 'one heading on several
    pages'); their pages differ. Structured jobs (JSON-LD, page data) are kept."""
    head = lambda s: norm((s.find("h1") or s.title or s).get_text(" ", strip=True))[:120] if s else ""
    own = head(listing_soup)
    out, pages = [], set()
    for j in jobs:
        if is_boilerplate_title(j["title"]):
            continue
        if j.get("provenance") == "html-fallback":
            heading = norm(j.get("page_title") or j["title"])  # the page's own heading (the list card names the offer)
            if not looks_like_offer(j["description"]) or own in (norm(j["title"]), heading) or len(norm(j["title"])) < 4:
                continue
            page = (norm(j["title"]), heading, norm(j["description"])[:3000])
            if page in pages:
                continue  # the same page behind another link of the same name
            pages.add(page)
        out.append(j)
    return out


# the website's own words for an empty list: 'We have no job openings at the moment!' (Welcome Kit), 'Nous n'avons pas
# d'offres en ce moment !', 'Aucune offre disponible pour le moment'. Never 'Aucune offre ne vous correspond ?' (the
# spontaneous application box under a full list) nor 'no job matches your search' (a filter's empty result).
_NO_OPENINGS = re.compile(
    r"\b(?:we (?:currently )?(?:have|don't have) (?:no|any) (?:current |open )?(?:job )?(?:openings|positions|vacancies)"
    r"|there (?:are|is) (?:currently )?no (?:current |open )?(?:job )?(?:openings?|positions?|vacanc(?:y|ies)|opportunit(?:y|ies))"
    r"|no (?:current |open )?(?:job )?(?:openings|positions|vacancies|opportunities) (?:are )?(?:available |open )?"
    r"(?:at the moment|at this time|right now|currently|for now|available)"
    r"|nous n'avons (?:actuellement )?(?:pas|aucune?) (?:d'|de )?(?:offres?|postes?)(?: d'emploi)?(?: ouverts?| disponibles?)?"
    r" (?:en ce moment|pour le moment|actuellement|pour l'instant|a pourvoir)"
    r"|aucune offre (?:d'emploi |de stage )?(?:n'est |n'est actuellement )?(?:disponible|ouverte|en cours|a pourvoir)s?"
    r" (?:pour le moment|en ce moment|actuellement|pour l'instant)"
    r"|aucune offre (?:d'emploi |de stage )?(?:pour le moment|en ce moment|actuellement|pour l'instant)"
    r"|(?:pas|aucun) (?:de )?postes? (?:n'est )?(?:ouverts?|disponibles?|a pourvoir) (?:pour le moment|en ce moment|"
    r"actuellement|pour l'instant))")
_HIDDEN_CLASS = re.compile(r"^(?:hidden|d-none|is-hidden|hide|invisible)$")


def no_openings(soup) -> str:
    """The sentence where a career page says it has no offer now, or ''. Hidden blocks are left out: a template may hold
    its 'no openings' message next to a list its script fills."""
    soup = BeautifulSoup(str(soup), PARSER)
    for t in soup.find_all(["script", "style", "template", "noscript"]):
        t.decompose()
    for t in soup.find_all(lambda t: t.has_attr("hidden") or "display:none" in (t.get("style") or "").replace(" ", "")
                           or any(_HIDDEN_CLASS.match(c) for c in t.get("class") or [])):
        t.decompose()
    text = re.sub(r"\s+", " ", norm(soup.get_text(" ", strip=True)))
    m = _NO_OPENINGS.search(text)
    return re.match(r"[^.!?]{0,100}", text[m.start():])[0].strip() if m else ""  # to the end of its sentence


# An address that now shows another business: the company's domain expired and was bought (tuito.fr, 18 Dec 2026: an online
# casino), or it is parked for sale. Read in the page's title and first headings only, words no career page uses there
# (the retailer Casino's career site says 'Casino', never 'casino en ligne').
_TAKEN_OVER = (
    ("an online casino or betting site", re.compile(
        r"casinos? (?:en ligne|online|sans (?:kyc|verification|depot)|crypto|francais en ligne)|online casinos?|crypto casinos?"
        r"|meilleurs? casinos?|paris sportifs en ligne|sports? betting|betting sites?|machines? a sous en ligne|free spins")),
    ("a domain name for sale or parked", re.compile(
        r"(?:this |ce )?(?:domain|domaine|nom de domaine)(?: name)? (?:is |est )?(?:for sale|a vendre|en vente|parked|disponible a l'achat)"
        r"|buy this domain|acheter ce (?:nom de )?domaine|domain (?:parking|parked)|parked (?:free|domain)|sedoparking|hugedomains")),
)


# A website out of service for everyone (Crédit Mutuel's recruitment site, 18 Dec 2026: 'Notre site rencontre un problème
# technique. Veuillez réessayer ultérieurement.' on every page, to any browser): a passing error, read again, never 'no offer'
# Said of the WEBSITE only: a job's own words never match ('Technicien en maintenance', 'Gestionnaire des incidents
# techniques', 'maintenance planifiée' are offers, never outages)
_OUT_OF_SERVICE = re.compile(
    r"(?:rencontre|connait|subit) (?:actuellement )?(?:un|une|des) (?:probleme|incident|difficulte|panne)s? techniques?"
    r"|(?:site|service|page|plateforme) (?:est )?(?:actuellement |momentanement )?(?:temporairement )?indisponible"
    r"|(?:site|website|service|page|plateforme) (?:est |is )?(?:actuellement |currently )?(?:en (?:cours de )?maintenance"
    r"|under maintenance|down for maintenance)|(?:we are|we're|nous sommes) (?:currently )?(?:en maintenance|down for maintenance)"
    r"|(?:temporarily|currently) unavailable|reessayer (?:plus tard|ulterieurement)|(?:please )?try again later")


def out_of_service(soup) -> str:
    """The sentence where a short page says the website is out of service for now, or '': read in its title, headings and
    first lines only (a job page may name 'maintenance' anywhere else)."""
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if len(text) > 3000:
        return ""
    heads = norm(" ".join(t.get_text(" ", strip=True) for t in [soup.title] + soup.find_all(["h1", "h2"])[:3] if t))
    for where in (heads, norm(text[:400])):
        m = _OUT_OF_SERVICE.search(where)
        if m:
            return re.match(r"[^.!?]{0,120}", where[m.start():])[0].strip()  # to the end of its sentence
    return ""


# A job platform's answer for a career site that does not exist, sent as a normal page (HTTP 200): Welcome Kit's
# 'No career website for xxii-group.welcomekit.co.' (XXII, 18 Dec 2026: the company publishes on Welcome to the Jungle only)
_NO_SITE = re.compile(r"no career (?:website|site) for [\w.-]+\.?")


def no_site(soup) -> str:
    text = norm(re.sub(r"\s+", " ", soup.get_text(" ", strip=True)))
    return text if len(text) < 200 and _NO_SITE.fullmatch(text) else ""


# job platforms whose companies each have their own address on the platform's name ('arturia.recruitee.com')
_PLATFORM_HOMES = ("recruitee.com", "teamtailor.com", "welcomekit.co", "breezy.hr", "workable.com", "personio.de",
                   "personio.com", "softy.pro", "taleez.com", "talentview.io")


def left_platform(url, final) -> str:
    """A company's own address on a job platform that now leads to the platform's home page: the company left that
    platform (Arturia and Livestorm, 24 Dec 2026: 'arturia.recruitee.com' -> recruitee.com, read as a page without offers).
    -> the reason, or ''."""
    src, dst = (urlparse(url).hostname or "").lower(), (urlparse(final or "").hostname or "").lower()
    base = next((b for b in _PLATFORM_HOMES if src.endswith("." + b)), "")
    if base and dst in (base, "www." + base) and src not in (base, "www." + base):
        return f"no career site for {src} any more: it leads to {dst}, the job platform's own home page"
    return ""


def taken_over(soup) -> str:
    """What the page shows instead of a company's site ('an online casino or betting site'), or ''. A page whose title or
    headings speak of jobs is a career page, whatever the company's trade (a betting company's 'Careers' page)."""
    heads = [soup.title] + soup.find_all(["h1", "h2"])[:4]
    text = norm(" ".join(t.get_text(" ", strip=True) for t in heads if t))
    if _CAREER_WORDS.search(text):
        return ""
    return next((what for what, rx in _TAKEN_OVER if rx.search(text)), "")


# (never 'offres': a casino's 'offres de bienvenue')
_CAREER_WORDS = re.compile(r"\b(?:careers?|carrieres?|recrut\w*|emplois?|jobs?|join us|rejoign\w*|internships?|vacancies"
                           r"|hiring|offres? d'emploi)\b")


def _error_page(soup) -> bool:
    # the first heading that says something: an empty <h1> is no 'Error' (Zama's Welcome Kit page, 26 Nov 2026: read as dead,
    # then 'moved' to one of its own offers)
    head = next((h for h in soup.find_all("h1") if h.get_text(strip=True)), None) or soup.title
    return bool(head) and is_boilerplate_title(head.get_text(" ", strip=True)) and len(soup.get_text(" ", strip=True)) < 4000


_HOME_PATH = re.compile(r"/?(?:[a-z]{2}(?:[-_][a-z]{2})?/?)?(?:home|homepage|accueil|index\.\w+)?/?", re.I)


def sent_home(url, final) -> bool:
    """A career page whose address now leads to the website's home page: the page is gone, said without an error (LIP6, 24
    Dec 2026: '/recherche/emplois.php' -> '/', read as a page without offers). Its new address is looked for like a dead
    page's."""
    a, b = urlparse(url or ""), urlparse(final if isinstance(final, str) else "")
    if not b.hostname or (a.hostname or "").removeprefix("www.") != b.hostname.removeprefix("www."):
        return False
    return (bool(a.path.strip("/")) and not _HOME_PATH.fullmatch(a.path or "/")
            and _HOME_PATH.fullmatch(b.path or "/") is not None and not b.query)


def _parent_list(url):
    """https://jobs.inria.fr/public/classic/fr/offres/2025-08639 -> .../offres: the list an expired offer belonged to."""
    p = urlparse(url)
    seg = [x for x in p.path.split("/") if x]
    return urlunparse(p._replace(path="/" + "/".join(seg[:-1]), query="")) if len(seg) >= 2 else None


_OLD_RUN = 2  # offers in a row older than the range that end a newest-first list (one may be pinned at the top)
_SORT_KEY = re.compile(r"sort|order|tri", re.I)


def _sort_params(url) -> set:
    """The sort written in a list's address: {('sortBy', 'date')}."""
    return {(k, v) for k, v in parse_qsl(urlparse(url).query) if _SORT_KEY.search(k)}
_DATE_SORT = re.compile(r"[?&](?:sort|sortby|sort_by|order|orderby|tri)=(?:[^&]*date|[^&]*recent|[^&]*newest|[^&]*publi)", re.I)


def _ids_to_links(jobs):
    """Offers that came with an id but no address ('?jbid=2283'), next to offers whose address holds their id
    ('/carriere/2437' for id 2437): the same pattern gives the missing addresses ('/carriere/2283')."""
    real = [j for j in jobs if "jbid=" not in j["url"] and str(j.get("platform_id") or "")]
    pattern = None
    for j in real:
        pid = str(j["platform_id"])
        seg = urlparse(j["url"]).path.split("/")
        if len(pid) >= 2 and pid in seg:
            p = urlparse(j["url"])._replace(path="/".join("{id}" if x == pid else x for x in seg), query="", fragment="")
            cand = urlunparse(p)
            if pattern is None:
                pattern, votes = cand, 1
            elif cand == pattern:
                votes += 1
    if pattern is None or votes < 2:
        return jobs  # one example is not a pattern
    for j in jobs:
        if "jbid=" in j["url"] and str(j.get("platform_id") or ""):
            j["url"] = j["apply_url"] = pattern.replace("{id}", str(j["platform_id"]))
    return jobs


def _real_links(jobs, links):
    """Page data often gives a bare slug or id ('Ingenieur-FPGA-F-H', 90901): the page's own link that contains it
    ('/offers/90901/Ingenieur-FPGA-F-H') is the real address of the offer."""
    have = set(links)
    words = {lk: urlparse(lk).path.split("/") + [v for _, v in parse_qsl(urlparse(lk).query)] for lk in links}
    for j in jobs:
        if normalize_url(j["url"]) in have:
            continue
        u = urlparse(j["url"])
        keys = [k for k in (u.path.rstrip("/").rsplit("/", 1)[-1], str(j.get("platform_id") or ""),
                            *(v for _, v in parse_qsl(u.query))) if len(k) >= 4]
        # only a key that names ONE link: IBM (26 Nov 2026) gave '.../careers/JobDetail?jobId=118352' for links
        # '.../en_US/careers/JobDetail?jobId=118352&source=...': 'JobDetail' is in every link, and its 24 offers all
        # took the first one; the jobId names one
        hit = next((m[0] for k in keys for m in [[lk for lk in links if k in words[lk]]] if len(m) == 1), None)
        if hit:
            if j.get("apply_url") == j["url"]:
                j["apply_url"] = hit
            j["url"] = hit
    return jobs


def closed_page(html, url, soup=None):
    """web.closed_notice for a page read with status 200, parsed only when it may be a holding page: almost no link, or a
    '/maintenance' address (a job list is never parsed twice)."""
    if soup is None:
        soup = BeautifulSoup(html or "", PARSER)
    if len(soup.find_all("a", href=True)) > 15 and not re.search(r"/(?:maintenance|page-d-attente|closed?)(?:[/.]|$)",
                                                                 urlparse(url or "").path, re.I):
        return None
    return closed_notice(html, url)


def _same_site(a, b) -> bool:
    return (urlparse(a or "").hostname or "").removeprefix("www.") == (urlparse(b or "").hostname or "").removeprefix("www.")


def crawl_generic(f, url, cfg, known, st):
    seen_pages, seen_links, page_url, n, details, guessed_next, rendered = set(), set(known), url, 0, 0, False, False
    posts = {}  # next pages sent as a form (POST), by their address
    budget, filtered, retry, hopped = _Budget(cfg, st), False, False, False
    by_date = bool(_DATE_SORT.search(url))  # the URL already asks the website for its newest offers first
    wants_fr = norm(cfg.get("site_filter_location") or "") in ("france", "fr")
    while page_url:
        guessed, guessed_next = guessed_next, False
        if n >= cfg["max_pages"]:
            st.truncated = True
            return
        key = normalize_url(page_url)
        if key in seen_pages:
            return  # loop protection
        seen_pages.add(key)
        n += 1
        try:
            dead, err = False, None
            try:
                r = f.request("POST", posts[key][0], data=posts[key][1]) if key in posts else f.get(page_url)
                soup = BeautifulSoup(r.text, PARSER)
                final = getattr(r, "url", None)
                if isinstance(final, str) and final.startswith("http") and normalize_url(final) != key:
                    # the address redirected (NAVER LABS Europe, 27 Nov 2026: 'europe.naverlabs.com/careers' -> its WeRecruit
                    # career site): the page's links are read against the address it is at, as a browser does
                    page_url = final
                    seen_pages.add(normalize_url(final))
                shut = n == 1 and closed_page(r.text, final if isinstance(final, str) else page_url, soup)
                if shut:
                    raise Closed(*shut, url=url)
                dead = n == 1 and (_error_page(soup) or sent_home(url, final))
            except ConnectionError as e:
                if not (n == 1 and re.search(r"HTTP 40[49]|HTTP 410", str(e))):
                    raise
                dead, err = True, e
            if dead:
                parent = _parent_list(page_url)
                if parent and "+parent" not in st.platform:  # an expired offer: read the list it belonged to
                    f.note(f"page not found (expired offer?): reading the list {parent}")
                    st.platform += "+parent"
                    page_url, n = parent, 0
                    continue
                moved = suggest_page(f, url) if "+moved" not in st.platform else ""
                if moved and normalize_url(moved) not in seen_pages:
                    # the career page has a new address (LISN: /job-offers -> /nous-rejoindre): the one the website's home
                    # page links is read, and the note tells the user to update the address
                    f.note(f"page not found: the website's home page links its career page, read instead: {moved} "
                           "(update this website's address)")
                    st.platform += "+moved"
                    st.moved = moved
                    page_url, n = moved, 0
                    continue
                if err:
                    raise err
            if n == 1 and not filtered:  # the website's own filters first: France, posted within, newest first
                filtered = True
                fu, used = filtered_url(soup, page_url, cfg)
                if fu and normalize_url(fu) != key and f.robots_ok(fu):
                    try:
                        s2 = BeautifulSoup(f.get(fu).text, PARSER)
                        if _job_links(s2, fu, set()) or _jsonld_jobs(s2, fu) or embedded_jobs(s2, fu):
                            f.note(f"website filters used: {', '.join(used)} ({fu[:100]})")
                            if any(u.startswith("posted within") for u in used):
                                st.stopped_by_date = True  # the recent offers only: not comparable with its usual size
                            soup, page_url, key = s2, fu, normalize_url(fu)
                            st.announced = None  # the page's total counted the offers before these filters
                            # only a newest-first SORT orders the list: 'posted within 7 days' keeps its own order, and
                            # can hold offers older than a shorter range of the user's (24 hours)
                            by_date = by_date or "newest first" in used
                            seen_pages.add(key)
                    except AccessError:
                        raise
                    except Exception as e:
                        f.note(f"website filters not usable: {str(e)[:80]}")
            jobs = _jsonld_jobs(soup, page_url) or embedded_jobs(soup, page_url)
            links = _job_links(soup, page_url, set())
            if n == 1 and len(links) < 10:  # a short preview: the page links its full list ('Voir toutes nos offres')
                full = _all_offers_link(soup, page_url)
                if full and normalize_url(full) not in seen_pages and f.robots_ok(full):
                    try:
                        r2 = f.get(full)
                        full = r2.url if isinstance(getattr(r2, "url", None), str) and r2.url.startswith("http") else full
                        s2 = BeautifulSoup(r2.text, PARSER)
                        links2 = _job_links(s2, full, set())
                        # its offers as links, or as the page's own data (WeRecruit, 27 Nov 2026: 'window.allOffers', one
                        # link: the spontaneous application)
                        more = max(len(links2), len(_jsonld_jobs(s2, full) or embedded_jobs(s2, full)))
                        if more > 2 * max(len(links), len(jobs), 1) and more >= 5:
                            f.note(f"the page shows {len(links)} offers and links all of them: reading {full[:100]}")
                            soup, page_url, key, links = s2, full, normalize_url(full), links2
                            jobs = _jsonld_jobs(soup, page_url) or embedded_jobs(soup, page_url)
                            seen_pages.add(key)
                    except AccessError:
                        raise
                    except Exception as e:
                        f.note(f"full list not usable: {str(e)[:80]}")
            if n == 1 and not st.announced:
                st.announced = announced_total(soup)
            # the page announces far more offers than it shows, with no next page to open: its 'more' / 'next' controls are
            # run by a script, clicked in the browser until the list is complete
            short = bool(st.announced) and len(links) < st.announced * 0.5 and not _next_page(soup, page_url, 1)
            # a page holding next to nothing of what it announces (Crédit Mutuel, 28 Nov 2026: '528 offres', 2 offers in its
            # page's data and a 'next page' giving none: 15 offers read, 300 the day before when the page had no data and was
            # rendered): rendered too, its 'more' clicked
            tiny = bool(st.announced) and st.announced >= 20 and max(len(jobs), len(links)) < min(5, st.announced * 0.1)
            if (not jobs or tiny) and (len(links) < 3 or retry or short or tiny) and n == 1 and not rendered:
                rendered = True  # (nearly) empty without JavaScript
                html2, net = render_js(f, page_url, {**cfg, "_more_clicks": 80} if short or tiny else cfg)
                if html2:
                    soup2 = BeautifulSoup(html2, PARSER)
                    jobs2 = _jsonld_jobs(soup2, page_url) or embedded_jobs(soup2, page_url) or net
                    links2 = _job_links(soup2, page_url, set())
                    if len(jobs2) + len(links2) > len(jobs) + len(links):  # keep the richer of the two pages
                        soup, jobs, links = soup2, jobs2, links2
                        st.announced = st.announced or announced_total(soup2)
                        f.note(f"page rendered with JavaScript: {len(jobs)} jobs, {len(links)} job links")
                    if (not short and not jobs and st.announced and len(links) < st.announced * 0.5
                            and not _next_page(soup, page_url, 1)):
                        # the total shows only once rendered (Groupama: '581 offres', 10 shown, pages run by a script):
                        # rendered once more, its 'more' / 'next' controls clicked until the list is complete
                        html3, _ = render_js(f, page_url, {**cfg, "_more_clicks": 80})
                        links3 = _job_links(BeautifulSoup(html3, PARSER), page_url, set()) if html3 else []
                        if len(links3) > len(links):
                            soup, links = BeautifulSoup(html3, PARSER), links3
                            f.note(f"the list announces {st.announced} offers: its next pages were opened in the browser, "
                                   f"{len(links)} job links")
            if n == 1 and not jobs and len(links) <= 2:  # an empty list (a spontaneous application link at most): the
                st.no_openings = st.no_openings or no_openings(soup)  # website may say so itself (or its job platform did).
                # Used only when no offer is found at all
                st.taken_over = taken_over(soup)        # or the address now shows another business (its domain was sold)
                st.out_of_service = out_of_service(soup)  # or the website is out of service for now
                st.no_site = no_site(soup) or left_platform(url, page_url)  # or the job platform has no career site here
            if jobs and links:
                jobs = _real_links(jobs, links)
                if (len(links) >= max(5, 2 * len(jobs)) and all(j.get("provenance") == "network-json" for j in jobs)
                        and not {normalize_url(j["url"]) for j in jobs} & set(links)):
                    # the page data held a few other items (Extia: 3 culture pages) beside many offer links: the links
                    f.note(f"page data gave {len(jobs)} items that are not among its {len(links)} offer links: the links are read")
                    jobs = []
            jobs = _ids_to_links(jobs) if jobs else jobs
            if n == 1 and jobs and not is_job_board(url):  # offers published on a job platform: read there, with their exact dates
                plats = [p for p in (detect_from_url(j.get("apply_url") or "") for j in jobs[:50]) if p and p[0] in ADAPTERS]
                plat = plats[0] if plats else None
                if plat and sum(str(p) == str(plat) for p in plats) * 2 < min(len(jobs), 50) and any(j.get("date") for j in jobs):
                    plat = None  # only a few links there, and the page gives dates: the page is the source
                if plat:
                    f.note(f"the offers of this page are published on {plat[0]} ('{str(plat[1])[:40]}'): reading them there")
                    st.redirect, st.held = plat, jobs
                    return
            if n == 1 and not jobs and links and not is_job_board(url):
                # the page's offer LINKS lead to one job platform the app reads (Inserm's page, once rendered, links the 152
                # offers of its Softy board; the AI page reader kept 13): read them there, each offer with its own date.
                # Not when this page IS that platform (its reader failed and this is the fallback)
                plats = [p for p in (detect_from_url(u) for u in links[:50]) if p and p[0] in ADAPTERS]
                plat = plats[0] if plats else None
                if (plat and sum(str(p) == str(plat) for p in plats) * 2 >= min(len(links), 50)
                        and str(detect_from_url(page_url)) != str(plat) and str(detect_from_url(url)) != str(plat)):
                    f.note(f"the {len(links)} offers of this page are published on {plat[0]} ('{str(plat[1])[:40]}'): "
                           "reading them there")
                    held = [_list_only(soup, page_url, lk, _card_title(soup, page_url, lk), None) for lk in links]
                    st.redirect, st.held = plat, [x for x in held if x]
                    return
            new_links = [u for u in links if u not in seen_links]
            seen_links.update(links)
            gate = cfg.get("_gate")
            page_out = sum(1 for u in links if u in st.out_known)  # already known to be too old
            page_seen = sum(1 for u in links if u in known and u not in st.out_known)
            # the page's data may hold only part of its offers (Alteca, 17 Nov 2026: 48 offers in its data, 89 offer links; the
            # 41 others, 4 of them published the day before, were never read): the links the data does not cover are read too
            covered = {normalize_url(j["url"]) for j in jobs} | {normalize_url(j.get("apply_url") or "") for j in jobs}
            todo_links = [u for u in new_links if u not in covered] if jobs else new_links
            if jobs and todo_links:
                f.note(f"the page's data gives {len(jobs)} offers, its links {len(todo_links)} more: those are read too")
            cards = _card_dates(soup, page_url, dayfirst=_dayfirst(soup)) if todo_links else {}
            page_dates = []  # the dates of this page's offers in list order (cards, or the offers' own pages)
            if todo_links:
                older, old_run = False, 0
                for lk in todo_links:
                    cd = cards.get(lk)
                    if cd:
                        page_dates.append(cd[0])
                    if lk in known:
                        continue
                    if older or (cd and gate and gate(cd[0], cd[1], cd[3]) is False):  # DATE FIRST: too old -> never opened
                        page_out += 1
                        # a list PROVED newest first (its dates so far): every next card is older too
                        older = older or (by_date and date_order(st.order + page_dates) is True)
                        continue
                    title = _card_title(soup, page_url, lk)
                    if title and not worth_opening(cfg, {"title": title, "date": None}):
                        st.skipped += 1
                        continue  # clearly irrelevant title on the list: not opened
                    if wants_fr and _card_abroad(soup, page_url, lk, title or ""):
                        st.abroad += 1
                        continue  # the list places it outside France only ('Bruxelles, Belgique'): not opened
                    capped = (st.deadline and time.time() > st.deadline) or details >= cfg["max_details_per_source"]
                    if capped or not f.robots_ok(lk):
                        # this website's time or job-page budget is used up, or robots.txt closes the offer's page: the
                        # offer is kept as its card shows it, never dropped (the AI analysis reads its page when allowed)
                        st.details_capped = st.details_capped or bool(capped)
                        kept = _list_only(soup, page_url, lk, title, cd)
                        if kept:
                            jobs.append(kept)
                        continue
                    details += 1
                    try:
                        dhtml = f.get(lk).text
                        job = _parse_detail(dhtml, lk, card=cd)
                        if job["provenance"] == "html-fallback" and title:
                            # the list knows the title; the job page's first heading may be the website's ('Découvrir l'Ircam')
                            job["page_title"], job["title"] = job["title"], title
                            if len(job["description"]) < 200 and _ID_IN_LINK.search(lk):
                                job["provenance"] = "list-only"  # the job page needs JavaScript: the offer is kept as the list shows it
                        job["location"] = job["location"] or _card_location(soup, page_url, lk, job["title"])
                        # a list page has many offer ADDRESSES ('similar offers' titles on a real offer do not count)
                        if job["provenance"] == "html-fallback" and len(_job_links(BeautifulSoup(dhtml, PARSER), lk, set(), False)) >= 8:
                            continue  # the link opened another list ('Account Executive jobs', '170 jobs found'), not a job
                        jobs.append(job)
                        if job.get("date") and not cd:
                            page_dates.append(job["date"])
                        if by_date and gate and job.get("date"):  # the list's cards have no date: the offer's page has one
                            if raw_verdict(cfg, dict(job)) is False:
                                old_run += 1
                                # one old offer may be pinned at the top: two in a row, in a list whose dates so far go
                                # from newest to oldest
                                if old_run >= _OLD_RUN and not older and date_order(st.order + page_dates) is True:
                                    older = True  # newest-first list: every next offer is older too -> not opened
                                    f.note(f"newest-first list: {_OLD_RUN} offers in a row older than the range -> "
                                           "the next offers of the list are not opened")
                            else:
                                old_run = 0
                        if by_date and date_order(st.order + page_dates) is False:
                            by_date = False  # the website's 'newest first' is not the publication date: every offer is read
                            f.note("the website's date sort does not follow the publication dates: every offer of the list is read")
                    except RobotsRefused as e:  # robots.txt closes this one document: the offer is kept without it
                        f.note(f"detail failed {lk}: {e}")
                    except AccessError:
                        raise
                    except Exception as e:
                        f.note(f"detail failed {lk}: {e}")
            jobs = [_open_detail(f, cfg, j, budget) if j["provenance"] == "network-json" and len(j["description"]) < 300
                    and normalize_url(j["url"]) not in known and "jbid=" not in j["url"] else j for j in jobs]
            jobs = _drop_odd_links(_drop_listing_pages(jobs, soup))
            # a page whose offers are all known already (read under another keyword, kept from the last 24 hours) is not empty
            if n == 1 and not jobs and not page_out and not page_seen and not hopped and not new_links:
                hopped, listing = True, _list_page(soup, page_url)
                if listing:
                    f.note(f"no offers on this page, reading its list: {listing}")
                    seen_pages.discard(key)
                    page_url, n, rendered, filtered = listing, 0, False, False
                    continue
            if n == 1 and not jobs and not page_out and not page_seen and not rendered and not retry:
                retry = True  # the links of the static page gave no offer (menus): read the page again, rendered
                seen_pages.discard(key)
                n = 0
                continue
            yield Page(key, page_url, jobs, out=page_out, seen=page_seen, sorted=by_date, dates=page_dates if not jobs or cards else None)
            if not new_links and not jobs and n > 1:
                return  # no new content: reliable end condition
            nxt = _next_page(soup, page_url, n)
            if not nxt and re.search(r"[?&](page|p|pg|start|offset)=\d+", page_url) and (new_links or jobs):
                nxt = re.sub(r"([?&](?:page|p|pg)=)(\d+)", lambda m: m[1] + str(int(m[2]) + 1), page_url)
                guessed_next = nxt != page_url
            if nxt and not urlparse(nxt).scheme.startswith("http") and not re.search(r"\(\s*'?[1-9]", nxt):
                nxt = None  # 'javascript:;' / 'javascript:void(0)': no next page behind it
            if nxt and (not urlparse(nxt).scheme.startswith("http") or not f.robots_ok(nxt)):
                st.more_pages = True  # 'javascript:pagination(2)' or a page robots.txt closes: the sitemap lists the rest
                f.note(f"the next list page cannot be opened ({nxt[:60]}): the website's sitemap is read instead")
                return
            form = _form_post(soup, page_url, nxt) if nxt else None
            if form:
                posts[normalize_url(nxt)] = form
            if nxt and by_date and not form and not _sort_params(page_url) <= _sort_params(nxt):
                # Randstad Digital: page 1 is '?sortBy=date', its next page '/page-2/' drops the sort: the website's own
                # order there says nothing about the dates (its first two offers were old, offers of the week came after)
                by_date = False
                f.note("the next pages do not keep the website's date sort: every offer of the list is read")
            page_url = nxt
        except AccessError:
            raise
        except Exception as e:
            if n == 1:
                raise
            if guessed and re.search(r"HTTP (404|410)", str(e)):
                return  # the guessed page after the last one does not exist: normal end of the list
            yield Page(key, page_url, [], error=f"pagination_failed: {e}")
            return


_SITEMAP_JOB = re.compile(r"/(?:jobs?|offres?|offers?|vacanc\w*|positions?|postings?|emplois?|annonces?|job-offers?)/"
                          r"(?=[^?#]*(?:\d{3,}|[a-z]+-[a-z]+-[a-z]+))", re.I)


def sitemap_jobs(f, url, limit=5000):
    """[(job url, lastmod)] from the website's sitemaps (robots.txt 'Sitemap:' lines, else /sitemap.xml). Index files are
    followed one level, job sitemaps first ('vacanciessitemap.xml')."""
    host, out, queue, done = urlparse(url).hostname, {}, list(f.sitemaps(url)), set()
    while queue and len(done) < 12 and len(out) < limit:
        sm = queue.pop(0)
        if sm in done or sm.endswith(".gz"):
            continue
        done.add(sm)
        try:
            xml = f.get(sm).text
        except AccessError:
            continue
        except Exception as e:
            f.note(f"sitemap not read {sm[:80]}: {e}")
            continue
        children = re.findall(r"<sitemap>\s*<loc>\s*([^<\s]+)", xml)
        jobs_first = sorted(children, key=lambda u: not re.search(r"job|vacanc|offre|offer|position|emploi|career", u, re.I))
        queue += [u for u in jobs_first if urlparse(u).hostname == host]
        for m in re.finditer(r"<url>\s*<loc>\s*([^<\s]+)\s*</loc>(?:\s*<lastmod>\s*([^<\s]+))?", xml):
            u = m[1].replace("&amp;", "&")
            if urlparse(u).hostname == host and (_SITEMAP_JOB.search(urlparse(u).path) or is_job_path(urlparse(u).path)) and f.robots_ok(u):
                out.setdefault(normalize_url(u), m[2] or "")
    return list(out.items())[:limit]


def _list_only(soup, base, url, title, card_date):
    """An offer kept as its card on the list shows it, its page not opened: title (or the words of its address), the card's
    date and place. None when nothing names it (no title on the card, no words in its address)."""
    title = title or (_slug_title(url) if _slug_words(url) else "")
    if not title or len(title) < 4:
        return None
    raw = _raw(title, url, location=_card_location(soup, base, url, title), description=title, conf=0.4,
               provenance="list-only")
    if card_date:
        raw.update(date=card_date[0], date_conf=card_date[1], date_source=card_date[2], date_text=card_date[3])
    return raw


def _slug_title(u):
    """'/en/job/vitry-sur-seine/technicien-de-production-dsp/2649/464' -> 'technicien de production dsp' (a provisional
    title for the title filter; the job page gives the real one)."""
    segs = [s for s in urlparse(u).path.split("/") if re.search(r"[a-z]{3}", s, re.I)]
    best = max(segs[1:] or segs or [""], key=lambda s: s.count("-"))
    return re.sub(r"-(?:jid-)?\d+$", "", best).replace("-", " ").strip()


_SITEMAP_OLD_RUN = 50


def _stamp(lastmod):
    """A sitemap 'lastmod' -> the gate's (date, confidence, text)."""
    d, c = parse_date(lastmod) if lastmod else (None, 0.0)
    return d, max(c, 0.9), lastmod


def crawl_sitemap(f, url, cfg, known, st):
    """The jobs a list does not let the crawler page through, from the sitemap: newest 'lastmod' first. An offer cannot be
    published after its last modification, so a lastmod older than the range proves the offer too old (never opened)."""
    gate, details, seen, batch = cfg.get("_gate"), 0, set(known), []
    entries = sitemap_jobs(f, url)
    top, n = (Counter(lm[:10] for _, lm in entries if lm).most_common(1) or [("", 0)])[0]
    if gate and len(entries) >= 20 and n >= 0.9 * len(entries) and gate(*_stamp(top)) is not False:
        # one RECENT day for (nearly) every offer: the day the sitemap was made, not the offers' (jobs.sanofi.com, 26 Nov
        # 2026: 1,423 offers, one minute). It never proves an offer old, and it switched off the stop after a run of old
        # offers: 300 pages opened each scan. One OLD day for nearly all (SNCF) is a real date: it still ends the reading
        f.note(f"sitemap: its offers all carry the same recent 'lastmod' ({top}): the date it was made, not theirs; "
               "its own order is kept")
        entries = [(u, "") for u, _ in entries]
    entries = sorted(entries, key=lambda e: e[1], reverse=True)
    f.note(f"sitemap: {len(entries)} job pages listed")
    out, old_run = 0, 0  # old_run: offers opened in a row whose own date is older than the range
    for u, lastmod in entries:
        if u in seen:
            continue
        seen.add(u)
        lm, c = parse_date(lastmod) if lastmod else (None, 0.0)
        if lm and gate and gate(lm, max(c, 0.9), lastmod) is False:
            st.stopped_by_date = True
            out += 1  # last modified before the range: published before it too - and so is every next entry
            f.note("sitemap: the next offers were last modified before the range -> finished")
            break
        if _slug_words(u) and not worth_opening(cfg, {"title": _slug_title(u), "date": None}):
            continue  # the address names an offer outside the profile. An address of numbers names none: its page is read
            # (SNCF, 17 Nov 2026: '/nos-offres/892312' was judged as the title 'nos offres', and every recent offer skipped)
        if details >= cfg["max_details_per_source"] or (st.deadline and time.time() > st.deadline):
            st.details_capped = True
            break
        details += 1
        try:
            job = _parse_detail(f.get(u).text, u)
            job["provenance"] += "+sitemap"
            batch.append(job)
            verdict = raw_verdict(cfg, dict(job)) if job.get("date") else None
            old_run = old_run + 1 if verdict is False else 0 if verdict is True else old_run
        except RobotsRefused as e:  # robots.txt closes this one document: the offer is kept without it
            f.note(f"detail failed {u}: {e}")
        except AccessError:
            raise
        except Exception as e:
            f.note(f"detail failed {u}: {e}")
        if not lastmod and old_run >= _SITEMAP_OLD_RUN and cfg.get("date_preset") != "All dates":
            # no lastmod to sort by, but the sitemap's own order is clearly newest first (3DS): the rest is older
            st.stopped_by_date = True
            f.note(f"sitemap: {old_run} offers in a row older than the range -> finished")
            break
        if len(batch) >= 25:
            yield Page("sitemap", url, batch, out=out, ordered=False)
            batch, out = [], 0
    yield Page("sitemap", url, batch, out=out, ordered=False)


_COUNT = re.compile(r"\W*(?:(?:\d+\s*(?:-|–|à|to)\s*\d+\s*)(?:of|sur|de)\s*)?(\d{1,3}(?:[\s.,]?\d{3})*|\d+)\s*"
                    r"(?:r[ée]sultats?|results?|offres?(?: d.emploi)?|jobs?(?: found)?|postes?|emplois?|open positions|positions|"
                    r"opportunit(?:y|ies|[ée]s?))?\W*", re.I)
_COUNT_WORD = re.compile(r"r[ée]sultat|result|offre|job|poste|emploi|position|opportunit", re.I)


def announced_total(soup):
    """The number of results a list announces in its own counter ('154 results', '1 - 6 of 154 jobs'). A marketing sentence
    ('plus de 5000 postes ouverts') is not a counter: the text must hold nothing else. -> int or None."""
    for node in soup.find_all(string=_COUNT_WORD):
        if len(node) > 60 or node.parent.name in ("script", "style", "a", "option", "title"):
            continue
        m = _COUNT.fullmatch(node.strip())
        if m:
            n = int(re.sub(r"\D", "", m[1]))
            if 0 < n < 100000:
                return n
    return None


def _page_titles(soup, url):
    links = _job_links(soup, url, set(), False)[:40]
    return [norm(t) for t in (_card_title(soup, url, u) for u in links) if t]


def wrong_reader(titles, jobs, url) -> bool:
    """A reader found by a word in the page's code gave other offers than the page shows, from another website: that word
    was not the page's platform. On its own website a reader may differ from the page: it applies the France filter."""
    host = (urlparse(url).hostname or "").removeprefix("www.")
    if len(titles) < 5 or not jobs or any((urlparse(j["url"]).hostname or "").endswith(host) for j in jobs):
        return False
    return not {norm(j["title"]) for j in jobs} & set(titles)


def detect_platform(f, url, st=None):
    """-> (name, argument) of the reader for this website ('generic', url) when no platform is recognised."""
    found = detect_from_url(url)
    if found:
        return found
    try:
        r = f.get(url)
        html = r.text
    except (AccessError, Closed):
        raise
    except Exception:
        return "generic", url  # the generic crawler reports the error itself
    # an address that redirects is read where it leads, as a browser does: its platform, and its links against that address
    # (Parrot, 24 Dec 2026: parrot.com/en/jobs -> parrot.recruitee.com, whose '/nos-offres' was asked of parrot.com: 404,
    # and the website was read as having no offer)
    final = getattr(r, "url", None)
    base = final if isinstance(final, str) and final.startswith("http") else url
    shut = closed_page(html, base)
    if shut:  # closed for a while (Amundi, Crédit Agricole, 24 Dec 2026): no platform searched, no job board guessed
        raise Closed(*shut, url=url)
    if normalize_url(base) != normalize_url(url) and not is_job_board(url):
        found = detect_from_url(base)
        if found:
            f.note(f"the address leads to {base[:100]}: read with its {found[0]} reader")
            return found
    found = detect_from_page(f, base, html)
    if st is not None:
        soup = BeautifulSoup(html, PARSER)
        st.announced = announced_total(soup)
        st.page_titles = _page_titles(soup, base) if found else []
    if is_job_board(url):  # its page names the platforms of the employers it lists: only Talentsoft can be its own
        return found if found and found[0] == "talentsoft" else ("generic", url)
    if not found:  # the job list page one link away names the platform (and every board: mirakl.com)
        hop = detect_one_hop(f, base, html)
        if hop:
            f.note(f"platform found on the job list page {hop[1][:80]}")
            found = hop[0]
    if not found and re.search(r"ashbyhq|greenhouse\.io|lever\.co", html, re.I):  # names the board's platform, not the board
        found = guess_board(f, url)
    return found or ("generic", url)


_ID_IN_LINK = re.compile(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}", re.I)
_LIST_HREF = re.compile(r"(?:job|offer|offre|emploi)[\w-]*(?:list|result|search|recherche)|"
                        r"(?:list|liste|search|recherche|result)[\w-]*(?:job|offer|offre|emploi)", re.I)


_ALL_OFFERS = re.compile(r"\s*(?:voir |see |view |browse )?(?:toutes (?:nos|les) offres|all (?:our |the )?(?:jobs|offers|"
                         r"openings|positions|opportunities)|l'ensemble (?:de nos|des) offres)\s*[>›→]?\s*", re.I)


def _all_offers_link(soup, url):
    """'Voir toutes nos offres' (Davidson: '/nos-offres?expertise=all&subsidiary=all&search=all'): the full list, when
    the career page itself shows only a few offers. Only a link to another address of the same website."""
    host = urlparse(url).hostname
    for a in soup.find_all("a", href=True):
        u = urljoin(url, a["href"])
        text = a.get_text(" ", strip=True)  # 'Voir toutes nos offres Voir toutes nos offres': the text shown twice (Davidson)
        if (len(text) <= 80 and _ALL_OFFERS.match(text) and urlparse(u).hostname == host
                and urlparse(u).scheme in ("http", "https") and normalize_url(u) != normalize_url(url)):
            return u
    return ""


def _list_page(soup, url):
    """A careers home page without offers usually links its list ('/en/job-offer-result-list'): the address of that link."""
    site = (urlparse(url).hostname or "").removeprefix("www.")
    for a in soup.find_all("a", href=True):
        u = normalize_url(urljoin(url, a["href"]))
        if _LIST_HREF.search(urlparse(u).path.rstrip("/").rsplit("/", 1)[-1]) and (urlparse(u).hostname or "").endswith(site) and u != normalize_url(url):
            return u
    return ""


_CAREER_LINK = re.compile(r"carri[eè]re|career|recrut|emploi|\bjobs?\b|offres|nous rejoindre|join us|rejoignez", re.I)


# a careers sub-site whose home page is the job list (Quobly, 26 Nov 2026: /careers gone, 'careers.quobly.io' linked)
_CAREER_HOST = re.compile(r"(?:careers?|jobs?|recrutement|recrute|emplois?|talents?|join|carrieres?)\.", re.I)


# a company's own page on a job board the app reads (never one that refuses automated readers: WTTJ, Jobteaser, Indeed)
_BOARD_PAGE = re.compile(r"https?://(?:www\.)?(?:hellowork\.com/fr-fr/entreprises/[\w-]+\.html|[\w-]+\.welcomekit\.co/?|"
                         r"jobs\.stationf\.co/companies/[\w-]+)", re.I)


def company_board_page(f, url) -> str:
    """The company's page on a job board the app reads, linked from its career page (one link, a single company)."""
    try:
        html = f.get(url).text
    except Exception:
        return ""
    # never the page itself: a Hellowork company page names its own address (Adentis, 26 Nov 2026: read twice)
    me = normalize_url(url).rstrip("/").split("://", 1)[-1].removeprefix("www.")
    found = list(dict.fromkeys(m.group(0).rstrip("/") for m in _BOARD_PAGE.finditer(html)
                               if normalize_url(m.group(0)).rstrip("/").split("://", 1)[-1].removeprefix("www.") != me))
    return found[0] if len(found) == 1 else ""


_LIST_WORDS = re.compile(r"positions?|openings?|vacanc|opportunit|postes?|annonces?|search|recherche", re.I)


def suggest_page(f, url):
    """A dead career page: the website's home page usually links its new address. Only a suggestion, for the user to check."""
    p = urlparse(url)
    home = f"{p.scheme}://{p.netloc}/"
    try:
        r = f.get(home)
        soup = BeautifulSoup(r.text, PARSER)
    except Exception:
        return ""
    # the home page moved to another name (Astek, 27 Nov 2026: 'astekgroup.fr' -> 'astek.net', its career page there;
    # Margo: 'margo-group.com' -> 'margo.com'): its links are read against the address it is at
    final = getattr(r, "url", None)
    if isinstance(final, str) and final.startswith("http") and urlparse(final).hostname:
        home, p = final, urlparse(final)
    site = (p.hostname or "").removeprefix("www.")
    cands = []
    for a in soup.find_all("a", href=True):
        u = normalize_url(urljoin(home, a["href"]))
        text = a.get_text(" ", strip=True)
        last = urlparse(u).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        if is_job_path(urlparse(u).path) and not (_CAREER_LINK.search(text) or _CAREER_LINK.search(last)
                                                  or _LIST_WORDS.search(last)):
            continue  # one offer of the list ('/jobs/it-administrator_paris'), never the career page
        if (_CAREER_LINK.search(text) or _JOIN_TEXT.match(text) or _CAREER_LINK.search(urlparse(u).path.replace("-", " "))) \
                and (urlparse(u).hostname or "").endswith(site) and u != normalize_url(url) and syntactic_ok(u) \
                and (urlparse(u).path.strip("/") or _CAREER_HOST.match(urlparse(u).hostname or "")) and u not in cands:
            cands.append(u if not _NAMES_OFFERS.search(f"{text} {urlparse(u).path}") else (u, 0))
    # the link naming the offers first (Margo, 27 Nov 2026: its menu 'Carrières internationales' before 'Nos offres')
    cands = [c[0] for c in cands if isinstance(c, tuple)] + [c for c in cands if not isinstance(c, tuple)]
    for u in list(dict.fromkeys(cands)):
        try:
            if f.robots_ok(u) and not _error_page(BeautifulSoup(f.get(u).text, PARSER)):
                return u
        except Exception:
            continue
    return ""


# a link saying 'join' + the company ('Rejoindre Ekimetrics', 27 Nov 2026), never a newsletter, a community, an event
_JOIN_TEXT = re.compile(r"\s*(?:rejoindre|join)\b(?!.*(?:newsletter|communaut|community|webinar|event|[ée]v[ée]nement|club))",
                        re.I)
# a link naming the offers ('Nos offres'). Its own name: _OFFER_WORDS (above) is the words of an offer's page (27 Nov 2026:
# this list once took that name and the job pages were no longer recognised)
_NAMES_OFFERS = re.compile(r"\b(?:nos |our |les |all )?(?:offres?|offers?|jobs?|emplois?|postes?|positions|opportunit\w*|vacanc\w*)\b",
                          re.I)


_UNSUPPORTED = {"linkedin.com": "LinkedIn shows jobs only to signed-in members: add the company's own career page instead",
                "indeed.": "Indeed blocks automated reading: add the company's own career page instead",
                "apec.fr": "Apec protects its whole website with an anti-bot service and has no public API for its offers: "
                           "add the companies' own career pages instead"}


_HW_WORDS = {"stage", "stages", "stagiaire", "alternance", "apprentissage", "cdi", "cdd", "interim", "freelance",
             "independant", "emploi", "emplois", "job", "jobs", "offre", "offres", "h", "f"}


_SHARED_HOSTS = ("jobs.stationf.co", "werecruit.io")  # one career site per company, on the host's own name


def _board_host(url) -> bool:
    """The address is on a job board or a platform that hosts many companies' career sites (any page of it): its name is
    the platform's, not the company's, so no job board is guessed from it ('welcometothejungle' -> Welcome to the Jungle's
    own test board, 'welcomekit' for 'devialet.welcomekit.co', 'stationf' for every STATION F startup)."""
    host = (urlparse(url).hostname or "").lower()
    return any(b in host for b in JOB_BOARDS + _ATS_HOSTS + _SHARED_HOSTS)


_WTTJ_WHY = ("Welcome to the Jungle loads its offers with a script, and its servers refuse automated browsers (HTTP 403): add "
             "the company's own career site instead (for a STATION F startup, its page 'https://jobs.stationf.co/companies/...')")


def wttj_alternative(f, url):
    """A Welcome to the Jungle company page ('/fr/companies/devialet/jobs') -> the company's own career site on the same
    platform ('https://devialet.welcomekit.co/'), whose pages list the same offers in plain HTML. None when the company
    has none (the platform answers 'No career website for ...')."""
    m = re.search(r"/companies/([\w-]+)", urlparse(url).path)
    if not m:
        return None
    cand = f"https://{m[1].lower()}.welcomekit.co/"
    if not f.robots_ok(cand):
        return None
    try:
        r = f.get(cand)
    except AccessError:
        raise
    except Exception:
        return None
    page = "html" in (r.headers.get("content-type") or "text/html") and "no career website" not in r.text[:300].lower()
    return cand if page else None


def open_alternative(f, url):
    """A job board whose SEARCH page robots.txt closes, but which shows the same offers on open pages. Hellowork closes
    '/fr-fr/emploi/recherche.html?k=stage+deep+learning' (and every address with '?') and opens its keyword pages:
    '/fr-fr/emploi/mot-cle_deep-learning.html' lists the newest offers of that keyword in all of France (the app filters the
    place, the contract and the date). -> the open page, or None."""
    p = urlparse(url)
    if not (p.hostname or "").endswith("hellowork.com") or "/emploi/recherche" not in p.path:
        return None
    words = re.findall(r"[a-z0-9]+", norm(dict(parse_qsl(p.query)).get("k", "")))
    core = [w for w in words if w not in _HW_WORDS]  # 'stage deep learning' -> 'deep learning' (a page exists per keyword)
    for ws in dict.fromkeys(tuple(x) for x in (words, core) if x):
        cand = f"https://www.hellowork.com/fr-fr/emploi/mot-cle_{'-'.join(ws)}.html"
        if not f.robots_ok(cand):
            continue
        try:
            f.get(cand)
            return cand
        except AccessError:
            raise
        except Exception:
            continue  # no page for these words (HTTP 404)
    return None


def hellowork_keyword_pages(cfg) -> list[str]:
    """The open Hellowork pages of each keyword of the search profile, in the profile's order: its keyword page
    ('/fr-fr/emploi/mot-cle_vision-par-ordinateur.html') and its job-title page ('/fr-fr/emploi/metier_data-scientist.html':
    the titles 'data scientist' and 'research engineer' have no keyword page). Each lists different offers."""
    words = (cfg.get("_profile") or {}).get("keywords") or []
    slugs = [re.sub(r"[^a-z0-9]+", "-", norm(w)).strip("-") for w in words]
    return [f"https://www.hellowork.com/fr-fr/emploi/{kind}_{x}.html"
            for x in dict.fromkeys(x for x in slugs if len(x) >= 2) for kind in ("mot-cle", "metier")]


def crawl_hellowork_keywords(f, url, cfg, known, st):
    """Hellowork searched with the profile's keywords. robots.txt closes its search engine and every address with '?' (so
    its own date filter and its page 2), and opens one page per keyword with the 20 newest offers in France. Each page is
    read like any list: an offer whose card date is outside the date range is never opened, an offer whose card title is
    clearly unwanted neither; the others are opened and dated from their own page. An offer found under several keywords
    is read once. A word without a page (HTTP 404) is skipped. When the user switched robots.txt off, Hellowork's own
    search is read first for every keyword (newest first, page after page, until the range ends: hellowork_search)."""
    searched = 0
    pages = hellowork_keyword_pages(cfg)
    if not pages:
        raise ConnectionError("no keyword in the search profile: nothing to search on Hellowork")
    if not cfg.get("respect_robots", True):  # the user allowed it: Hellowork's own search, every page, newest first
        words = list(dict.fromkeys(w.strip() for w in (cfg.get("_profile") or {}).get("keywords") or [] if len(w.strip()) >= 2))
        f.note(f"robots.txt not respected (setting): Hellowork's search is read for the {len(words)} keywords of the profile, "
               "newest first, page after page until the offers are older than the date range")
        seen = set(known)
        for w in words:
            if st.deadline and time.time() > st.deadline:
                f.note(f"Hellowork: the time for this search is up at the keyword '{w}'")
                st.details_capped = True
                break
            n_pages = n_kept = 0  # ('pages' is the keyword pages' list, read below)
            for pg in hellowork_search(f, "https://www.hellowork.com/fr-fr/emploi/recherche.html?" + urlencode({"k": w}),
                                       cfg, seen, st):
                searched += len(pg.jobs) + pg.out + pg.seen
                n_pages, n_kept = n_pages + 1, n_kept + len(pg.jobs)
                yield pg
            f.note(f"Hellowork search '{w}': {n_pages} page(s), {n_kept} offer(s) kept")
        # the keyword and job-title pages match offers differently from the search (40 more offers of the last 24 hours on
        # 2026-11-12, beside the search's 191): read them too, each offer once
        known = seen
    f.note(f"Hellowork: the {len(pages) // 2} keywords of the profile, their keyword and job-title pages (the 20 newest offers "
           "in France on each)")
    seen, read, none = set(known), [], []
    for u in pages:
        if st.deadline and time.time() > st.deadline:
            f.note(f"Hellowork: the time for this search is up after {len(read)} keywords")
            st.details_capped = True
            break
        if not f.robots_ok(u):
            continue
        try:
            f.get(u)  # the keyword has a page (no page: HTTP 404)
        except AccessError:
            raise
        except Exception:
            none.append(u.rsplit("/", 1)[-1][:-5])
            continue
        read.append(u)
        for pg in crawl_generic(f, u, cfg, seen, st):
            seen |= {normalize_url(j["url"]) for j in pg.jobs}
            # each keyword page is its own list: one without recent offers never ends the search
            pg.ordered, pg.sorted = False, False
            yield pg
        st.announced, st.more_pages = None, False  # a keyword's total ('1 393 offres') is not this search's
    words = {u.rsplit("_", 1)[-1] for u in read}
    lost = sorted({x.split("_", 1)[1] for x in none} - {w[:-5] for w in words})
    f.note(f"Hellowork: {len(read)} keyword and job-title pages read" + (f"; no page for: {', '.join(lost)}" if lost else ""))
    if not read and none and not searched:
        raise ConnectionError("Hellowork has no keyword page for the profile's keywords")


_HW_PAGE = 30  # offers per page of Hellowork's search
# Hellowork's own filter 'Depuis 3 jours / 1 semaine / 1 mois' (d=d|w|m): the smallest that holds the whole date range (the
# range counts calendar days: 'Last 24 hours' starts yesterday at 00:00, up to 48 hours back)
_HW_SINCE = {"Last 24 hours": "d", "Last 3 days": "w", "Last 7 days": "m", "Last 14 days": "m"}
_HW_LOOK_AHEAD = 5  # pages that end in old offers read before the second block is found ('traitement du signal': 3)


def hellowork_search(f, url, cfg, seen, st):
    """Hellowork's search ('recherche.html?k=...', with the user's own place / contract filters when the address has them),
    sorted newest first ('st=date'), page after page ('p=2'...): read only when the user switched robots.txt off. The cards
    are dated: an offer older than the range is never opened. seen: the offers already read (by address), updated.

    'Newest first' is TWO lists one after the other (17 Nov 2026): first the offers naming the words in their title, then the
    others, each newest first. The app stopped at the first block's old offers ('data science': page 1, 9 recent offers, 21
    older ones), and the second block, from page 3, held 124 offers of the last 2 days. So Hellowork's own date filter is
    applied, and the list is left at its old offers only once recent offers came back after older ones (the second block)
    and then went past the range too; until then up to _HW_LOOK_AHEAD more pages are read to find that second block."""
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if k not in ("p", "st")] + [("st", "date")]
    since = _HW_SINCE.get(cfg.get("date_preset"))
    if since and not any(k == "d" for k, _ in q):
        q.append(("d", since))
    gate, budget = cfg.get("_gate"), _Budget(cfg, st)
    went_out = back_in = False  # an offer older than the range seen / a recent one after it (the second block)
    past = 0  # pages that ended in old offers before the second block was found
    for n in range(1, int(cfg["max_pages"]) + 1):
        page = urlunparse(p._replace(query=urlencode(q + ([("p", str(n))] if n > 1 else []))))
        soup = BeautifulSoup(f.get(page).text, PARSER)
        links = _job_links(soup, page, set())
        if not links:
            return
        cards = _card_dates(soup, page, dayfirst=_dayfirst(soup))
        jobs, out, known_here = [], 0, 0
        for lk in links:
            cd = cards.get(lk)
            verdict = gate(cd[0], cd[1], cd[3]) if cd and gate else None
            if verdict is False:  # DATE FIRST: too old -> never opened
                out, went_out = out + 1, True
                continue
            if verdict and went_out:
                back_in = True  # a recent offer after older ones: the list's second block
            if lk in seen:
                known_here += 1
                continue
            seen.add(lk)
            title = _card_title(soup, page, lk)
            if title and not worth_opening(cfg, {"title": title, "date": None}):
                st.skipped += 1
                continue
            if _card_abroad(soup, page, lk, title or ""):
                st.abroad += 1
                continue
            if not budget.take():  # this source's time or job-page budget is used up: kept as its card shows it
                kept = _list_only(soup, page, lk, title, cd)
                if kept:
                    jobs.append(kept)
                continue
            try:
                job = _parse_detail(f.get(lk).text, lk, card=cd)
                job["location"] = job["location"] or _card_location(soup, page, lk, job["title"])
                jobs.append(job)
            except AccessError:
                raise
            except Exception as e:
                f.note(f"job page not read {lk}: {str(e)[:100]}")
        yield Page(page, page, jobs, out=out, seen=known_here, ordered=False)
        if len(links) < _HW_PAGE:
            return  # the last page
        dates = [cards[x][0] for x in links if x in cards]
        if out and date_order(dates) is not False:
            if back_in:
                return  # the second block, newest first, is past the range too: every next page is older
            past += 1
            if past > _HW_LOOK_AHEAD:
                return  # no second block in sight


# ---------------------------------------------------------------------------- offers published as PDF files
_PDF_OFFER = re.compile(r"annonce|offre|offer|stage|intern|th[eè]se|phd|post-?doc|poste|position|job|sujet|subject|"
                        r"proposal|proposition|recrut|vacanc|fiche|m2", re.I)
_PDF_SKIP_LINE = re.compile(r"https?://|www\.|@|\+?\d[\d .-]{7,}|\b\d{5}\b|^\W*(?:laboratoire|laboratory|universit|sorbonne|"
                            r"campus|institut|cnrs|inserm|inria|umr|rue|avenue|bd|boulevard|page \d|sous la (?:co-?)?tutelle|"
                            r"en partenariat|in partnership|with the support)|^[^:]{2,30}:\s", re.I)  # letterhead, 'Service : ...' 
_PDF_LABEL = re.compile(r"^\s*(?:titre|title|sujet|subject|intitul[ée]|offre de stage|internship)\s*(?:du stage|of the internship)?"
                        r"\s*[:\-]\s*(.{10,200})$", re.I | re.M)


_GENERIC_WORDS = set("""internship internships intern stage stages stagiaire phd thesis these theses proposal proposals position
positions post doc docs postdoc postdocs doctoral doctorat doctorant doctorante postdoctoral postdoctorat sujet sujets pourvoir
offre offres offer offers job jobs emploi emplois recrutement recruitment cdd cdi ans mois year years month months open
available disponible disponibles announcement annonce annonces description fiche poste postes vacancy vacancies opportunity
opportunities master research recherche call candidature candidatures application applications""".split())


def _generic_title(text) -> bool:
    """'Internship', 'PhD Thesis proposal', 'Post-doctorat (CDD 2 ans)', 'Sujet de thèse à pourvoir': a section heading or a
    kind of offer, not the offer's own title (fewer than two words that are not offer words)."""
    return len([w for w in re.findall(r"[a-z]{3,}", norm(text or "")) if w not in _GENERIC_WORDS]) < 2


def _pdf_read(data):
    """-> (text with its lines, creation date or None) of a PDF offer (at most 10 MB, 20 pages)."""
    if not data.startswith(b"%PDF") or len(data) > 10 * 1024 * 1024:
        return "", None
    import pymupdf as fitz
    try:
        doc = fitz.open(stream=data, filetype="pdf")
        text = "\n".join(p.get_text() for p in list(doc)[:20])
        m = re.match(r"D:(\d{8})", (doc.metadata or {}).get("creationDate") or "")
        return text, (datetime.strptime(m[1], "%Y%m%d") if m else None)
    except Exception:
        return "", None


def _pdf_place(text) -> str:
    """'Lieu : Paris', else the letterhead's address ('15 rue de l'École de Médecine, 75006 Paris') -> 'Paris, France'."""
    found = location_from_text(text)
    if found:
        return found
    m = re.search(r"\b(?:F-)?\d{5}\s+([A-ZÀ-Ý][\wÀ-ÿ'’ -]{1,30}?)(?=\s*(?:,|\n|(?i:cedex)|$))", text[:3000], re.M)
    return f"{m[1].strip()}, France" if m else ""


def _pdf_title(text) -> str:
    """'Titre : ...' when the PDF names it, else its first line that is not the lab's letterhead (name, address, phone)."""
    m = _PDF_LABEL.search(text)
    if m:
        return m[1].strip()
    lines = [x.strip() for x in text.splitlines()[:60]]
    for i, ln in enumerate(lines):
        if len(ln) >= 15 and not _PDF_SKIP_LINE.search(ln) and not _generic_title(ln) and re.search(r"[a-zà-ÿ]{3}", ln, re.I):
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            if nxt and nxt[:1].islower() and len(ln) + len(nxt) < 200:  # a title written on two lines
                ln = f"{ln} {nxt}"
            return ln[:200]
    return ""


def _upload_end(u):
    """'/uploads/2026/10/x.pdf' -> 2026-10-31: the file was online by the end of that month at the latest."""
    up = re.search(r"/(20\d\d)/(0[1-9]|1[0-2])/", urlparse(u).path)
    return (datetime(int(up[1]) + int(up[2]) // 12, int(up[2]) % 12 + 1, 1) - timedelta(days=1)) if up else None


def _pdf_boxes(soup, url):
    """[(pdf address, heading of its card, the card's own offer page or '')] for every PDF that looks like an offer."""
    root = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
    out, seen = [], set()
    for a in root.find_all("a", href=True):
        u = urljoin(url, a["href"])
        name = unquote(urlparse(u).path.rsplit("/", 1)[-1])
        if (not urlparse(u).path.lower().endswith(".pdf") or a.find_parent(["nav", "footer", "header"]) or normalize_url(u) in seen
                or not _PDF_OFFER.search(f"{a.get_text(' ', strip=True)} {name}")):
            continue
        seen.add(normalize_url(u))
        box, head = a, None
        for _ in range(4):  # the smallest block around the link that has a heading: the offer's card
            box = box.parent
            if box is None or box.name in ("body", "main"):
                break
            head = box.find(["h2", "h3", "h4", "h5"])
            if head:
                break
        title = head.get_text(" ", strip=True) if head else ""
        page = ""
        if head:
            links = [urljoin(url, x["href"]) for x in ([head] if head.name == "a" else []) + head.find_all("a", href=True) + box.find_all("a", href=True)]
            page = next((x for x in links if not urlparse(x).path.lower().endswith(".pdf") and urlparse(x).hostname == urlparse(url).hostname
                         and normalize_url(x) != normalize_url(url)), "")
        out.append((u, title if 10 <= len(title) <= 250 and not _generic_title(title) else "", normalize_url(page) if page else ""))
    shared = Counter(t for _, t, _ in out if t)  # one heading above several PDFs is the section's ('Internships 2027')
    return [(u, "" if shared[t] > 1 else t, page if shared[t] <= 1 else "") for u, t, page in out]


def _wp_post_date(f, html):
    """A WordPress post links its own data ('<link rel="alternate" type="application/json" href=".../wp-json/wp/v2/posts/4387">'),
    which holds the day it was published even when the page shows no date."""
    ln = BeautifulSoup(html, PARSER).find("link", rel="alternate", type="application/json", href=re.compile(r"/wp-json/wp/v2/"))
    if not ln or not f.robots_ok(ln["href"]):
        return None
    try:
        return f.get(ln["href"]).json().get("date")
    except AccessError:
        raise
    except Exception:
        return None


def crawl_pdfs(f, url, cfg, known, st):
    """Offers published as PDF files ('Télécharger le sujet de stage' -> /uploads/2026/10/Annonce_Stage_LIB.pdf). For each
    one: the offer's own page when its card links one, else the PDF itself, else (robots.txt closes both) the card's title.
    Date: one written in the offer, else the day the PDF was made, never later than the month of the address
    ('/uploads/2026/10/'); that month alone only proves that an offer is too old."""
    boxes = [b for b in _pdf_boxes(BeautifulSoup(f.get(url).text, PARSER), url) if b[0] not in known and b[2] not in known]
    if not boxes:
        return
    f.note(f"{len(boxes)} offers published as PDF files: reading them")
    budget, gate, jobs = _Budget(cfg, st), cfg.get("_gate"), []
    for pdf, head, page in boxes:
        up_end, job = _upload_end(pdf), None
        if page and f.robots_ok(page) and budget.take():
            try:
                html = f.get(page).text
                job = _parse_detail(html, page)
                if head and (job["provenance"] == "html-fallback" or not job["title"]):
                    job["title"] = head  # the card's heading, not the website's ('LIB - Laboratoire...')
                if not job.get("date"):
                    wp = _wp_post_date(f, html)
                    d, c = parse_date(wp) if wp else (None, 0.0)
                    if d:
                        job.update(date=d, date_conf=min(c, 0.85), date_text=wp, date_source="wordpress api post date")
            except RobotsRefused as e:  # robots.txt closes this one document: the offer is kept without it
                f.note(f"offer page not read {page[:80]}: {e}")
            except AccessError:
                raise
            except Exception as e:
                f.note(f"offer page not read {page[:80]}: {e}")
        if job is None and f.robots_ok(pdf) and budget.take():
            try:
                text, made = _pdf_read(f.get(pdf).content)
            except RobotsRefused as e:  # robots.txt closes this one document: the offer is kept without it
                f.note(f"pdf not read {pdf[:80]}: {e}")
                text, made = "", None
            except AccessError:
                raise
            except Exception as e:
                f.note(f"pdf not read {pdf[:80]}: {e}")
                text, made = "", None
            flat = re.sub(r"\s+", " ", text).strip()
            if len(flat) >= 200:  # else a scanned image: no text to read
                d, c, t, _ = text_publication_date(flat, dayfirst=True)
                src = "date written in the PDF"
                if d is None and made and (up_end is None or made <= up_end + timedelta(days=1)):
                    d, c, t, src = made, 0.6, f"{made:%Y-%m-%d}", "pdf creation date"
                job = _raw(head or _pdf_title(text) or unquote(pdf.rsplit("/", 1)[-1]).rsplit(".", 1)[0].replace("_", " "), pdf,
                           description=flat[:15000], location=_pdf_place(text), date=d, date_conf=c or 0.0,
                           date_source=src if d else "", date_text=t or "", conf=0.5, provenance="pdf")
        if job is None and head:  # robots.txt closes the PDF and there is no offer page: the card is all there is
            job = _raw(head, page or pdf, description=head, conf=0.4, provenance="list-only")
        if job is None:
            continue
        if not job.get("date") and up_end:  # the month in the PDF's address: proof only when it is already too old
            c = 0.8 if gate and gate(up_end, 0.8, "") is False else 0.45
            job.update(date=up_end, date_conf=c, date_text=f"uploaded {up_end:%Y-%m}",
                       date_source="pdf upload month (latest possible day)")
        job["apply_url"] = job.get("apply_url") or pdf
        jobs.append(job)
    yield Page(f"{url}#pdf", url, jobs, ordered=False)


# job platforms that host the career site itself: a refusal of their API is a refusal of the site
_PLATFORM_HOSTS = re.compile(r"(?:^|\.)(?:myworkdayjobs\.com|myworkdaysite\.com|smartrecruiters\.com|workable\.com|"
                             r"recruitee\.com|teamtailor\.com|greenhouse\.io|lever\.co|ashbyhq\.com|eightfold\.ai|"
                             r"talent-soft\.com|breezy\.hr|jobs\.personio\.(?:de|com))$")


_TRANSIENT = re.compile(r"HTTP 5\d\d|HTTP 429|source_unreachable|Timeout", re.I)


# A website's address -> where its offers are read INSTEAD, first: the company's own career site when its Workday board
# refuses the app, or its open job platform when its own site does. Workday paces all its websites together and refuses
# the app for hours once asked too much (16 Dec 2026: Renault's Workday read first, 146 s, then 13 other Workday websites
# refused); these give the same offers in a few requests (Renault's own site: 290 in 11 s), so Workday's patience is kept
# for the companies that have nothing else. The address itself is read only when that gives nothing.
OWN_SITES = {
    "nvidia.wd5.myworkdayjobs.com": "https://jobs.nvidia.com/careers",  # Eightfold (pcsx): 19 offers in France
    "dxctechnology.wd1.myworkdayjobs.com": "https://careers.dxc.com/job-search-results/?compliment=France",  # its France filter
    "alliancewd.wd3.myworkdayjobs.com": "https://www.renaultgroup.com/carrieres-renault/nos-offres-monde/",  # Renault's service
    "kyndryl.wd5.myworkdayjobs.com":  # Avature: its search for France (2 offers in Courbevoie; none on Indeed)
        "https://kyndryl.avature.net/en_US/careersmarketplace/SearchJobs/?semanticSearch=France&listFilterMode=1",
    "www.inetum.com": "https://careers.smartrecruiters.com/Inetum2",  # its site: HTTP 406; its board: 303 offers in France
    # its site: Cloudflare's HTTP 403; its iCIMS site (where its offers send applicants) answered 504 on 18 Dec 2026, as
    # every iCIMS site did then: read when iCIMS answers, else the address and Indeed as before
    "recrute.carrefour.fr": "https://recrute1-carrefour.icims.com/jobs/search?ss=1",
}
_NO_DISCOVERY = ("workday", "generic")  # Workday refuses Python clients wherever its boards are (its challenge, 26 Nov 2026)


def board_of_offers(jobs, blocked_url):
    """The job platform a company's offers on a job board send their applicants to (their 'apply' links): -> (platform,
    its argument) when most of them go to ONE open platform the app reads, not on the blocked website's own host."""
    from collections import Counter
    blocked_host = (urlparse(blocked_url).hostname or "").lower()
    found = Counter()
    for j in jobs:
        link = j.get("apply_url") or ""
        if (urlparse(link).hostname or "").lower() in ("", blocked_host):
            continue
        plat = detect_from_url(link)
        if plat and plat[0] in ADAPTERS and plat[0] not in _NO_DISCOVERY and not isinstance(plat[1], dict):
            found[(plat[0], plat[1] if not isinstance(plat[1], list) else tuple(plat[1]))] += 1
    if not found:
        return None
    (board, n), = found.most_common(1)
    return board if n >= 2 and n * 2 >= len(jobs) else None


def crawl_source(f, url, cfg, known, st):
    """Every offer of one website (see the module's docstring for the order of the readers). A job platform that failed for
    a passing reason (HTTP 503, a timeout) while nothing else found an offer makes the website FAIL with that reason, so
    the scan's second try reads it again; 'completed, no offer' would have hidden the failure (Parrot: Talentview 503)."""
    seen = 0
    own = None if cfg.get("_own_site") else OWN_SITES.get((urlparse(url).hostname or "").lower())
    if own:  # read there first (see OWN_SITES); this address only if that gives nothing
        f.note(f"this website's offers are read at {own} first (see OWN_SITES)")
        try:
            for pg in crawl_source(f, own, {**cfg, "_own_site": True}, known, st):
                seen += len(pg.jobs) + pg.out + pg.seen
                yield pg
        except Exception as e:  # noqa: BLE001 - the address itself next
            f.note(f"{own} could not be read ({str(e)[:100]}): this website's own address is read")
        if seen or st.skipped or st.abroad:  # read there (its offers left out by their title or place count too)
            st.platform = f"{st.platform or 'generic'} (read at {urlparse(own).hostname} instead of this address)"
            return
    try:
        for pg in _crawl_source(f, url, cfg, known, st):
            seen += len(pg.jobs) + pg.out + pg.seen
            yield pg
    except Closed as shut:
        # the website's own page says it is closed for a while (holidays, maintenance, 24 Dec 2026: Amundi, Crédit Agricole
        # until 4 Jan 2027, ENS Paris-Saclay's labs' HTTP 503): 'temporarily closed until ...', completed, never failed nor
        # 'no offer found'. Its job platform's maintenance (another server) stays a failure, read again at the second try
        if seen or not _same_site(shut.url, url):
            raise
        day = datetime.strptime(shut.until, "%Y-%m-%d") if shut.until else None
        st.closed, st.closed_until = (f"temporarily closed until {day.day} {day:%B %Y}" if day else "temporarily closed"
                                      ) + f" ('{shut.notice[:160]}')", shut.until
        st.no_openings = st.no_openings or st.closed  # its outcome: 'no_openings' (no offer now, said by the website)
        st.platform = f"{(st.platform or 'generic').split(' (')[0]} (temporarily closed{' until ' + shut.until if day else ''})"
        f.note(f"the website is {st.closed}: not a failure, read again at the next scan")
        return
    except AccessError as blocked:
        # the company's own site refuses the app (never got around): its offers are searched on Indeed by its name (when
        # the boards' search is on); where those offers send their applicants shows the company's real job platform: read
        # whole when it is an open one (Inetum: SmartRecruiters 'Inetum2', 11 Dec 2026), and remembered for the next scans.
        # Still 'blocked', with its reason, when neither has any of its offers
        # (not for a company's own site read first: its address, read next, searches Indeed once if that is blocked too)
        name = ("" if seen or isinstance(blocked, RobotsRefused) or not cfg.get("jobspy", True) or cfg.get("_own_site")
                else company_name(url))
        if not name:
            raise
        f.note(f"this website refuses automated reading ({str(blocked)[:90]}): {name}'s offers are searched on Indeed")
        pages = list(crawl_company_on_indeed(f, url, name, cfg, known, st))
        board = board_of_offers([j for pg in pages for j in pg.jobs], url)
        if board:
            f.note(f"{name}'s offers on Indeed are taken from its {board[0]} board ('{board[1]}'): read whole there")
            n = 0
            try:
                for pg in ADAPTERS[board[0]](f, board[1], cfg, known, st):
                    n += len(pg.jobs) + pg.out + pg.seen
                    yield pg
            except Exception as e:  # noqa: BLE001 - the offers found on Indeed are kept
                f.note(f"its {board[0]} board could not be read ({str(e)[:90]}): its offers on Indeed are kept")
            if n:
                st.platform, st.board = f"{board[0]} (site blocked: found from its offers on Indeed)", board
                return
        n = 0
        for pg in pages:
            n += len(pg.jobs) + pg.out
            yield pg
        if not n and st.indeed_checked:  # still blocked, with what Indeed answered: covered, nothing new (see site_problem)
            raise AccessError(f"{blocked} - {st.indeed_checked}") from blocked
        if not n:
            raise
        st.platform = f"indeed (site blocked: {name}'s offers read on Indeed)"
        return
    if st.platform_error and not (seen or st.skipped or st.abroad):
        raise ConnectionError(st.platform_error)


def _crawl_source(f, url, cfg, known, st):
    hint = (cfg.get("_reader_hints") or {}).get(normalize_url(url))
    if hint and hint[0] in ADAPTERS:
        # the job platform this website's offers were found on at an earlier scan (from the company's name): read first,
        # without searching for it again (27 Nov 2026: Sia Partners, Valtech, Quobly, Inventiv IT, each scan)
        arg = tuple(hint[1]) if isinstance(hint[1], list) else hint[1]
        listed = 0
        try:
            for pg in ADAPTERS[hint[0]](f, arg, cfg, known, st):
                listed += len(pg.jobs) + pg.out + pg.seen
                yield pg
        except AccessError:
            raise
        except Exception as e:
            f.note(f"the job platform remembered for this website ({hint[0]}) failed: {str(e)[:100]}")
        if listed:
            st.platform, st.board = f"{hint[0]} (remembered board)", (hint[0], arg)
            return
        st.board_failed = True
        f.note(f"the job platform remembered for this website ({hint[0]}) gave nothing now: searching again")
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("welcometothejungle.com"):
        alt = wttj_alternative(f, url)
        if not alt:
            raise AccessError(f"access_restricted: {_WTTJ_WHY}")
        f.note(f"Welcome to the Jungle page: reading the company's own career site on the same platform ({alt})")
        url, host = alt, urlparse(alt).hostname
    if normalize_url(url) == normalize_url(JOBSPY_URL):  # LinkedIn & Indeed with the profile's keywords (JobSpy, no account)
        st.platform = "jobspy (linkedin, indeed)"
        yield from crawl_jobspy(f, url, cfg, known, st)
        return
    if normalize_url(url) == normalize_url(LI_ACCOUNT_URL):  # LinkedIn signed in, in the app's browser
        st.platform = "linkedin (your account)"
        yield from crawl_linkedin_account(f, url, cfg, known, st)
        return
    for k, why in _UNSUPPORTED.items():
        if k in host:
            raise AccessError(f"access_restricted: {why}")
    if FT_HOSTS.search(host):  # France Travail: its official API only (with your access), never its pages
        st.platform = "francetravail (official API)"
        yield from ADAPTERS["francetravail"](f, url, cfg, known, st)
        return
    if JP_HOSTS.search(host):  # JobsPipe: its API with your key (offers of many companies in France)
        st.platform = "jobspipe (API, your key)"
        yield from ADAPTERS["jobspipe"](f, url, cfg, known, st)
        return
    if normalize_url(url) == normalize_url(HW_KEYWORDS_URL):  # Hellowork searched with the profile's keywords
        st.platform = "hellowork (profile keywords)"
        yield from crawl_hellowork_keywords(f, url, cfg, known, st)
        return
    if host.endswith("hellowork.com") and "/emploi/recherche" in urlparse(url).path and not cfg.get("respect_robots", True):
        st.platform = "hellowork search (robots.txt not respected)"
        f.note("robots.txt not respected (setting): Hellowork's search is read with its own filters, page after page")
        yield from hellowork_search(f, url, cfg, set(known), st)
        return
    own = with_own_filters(url, cfg)
    if own != url:
        f.note(f"this website's own filters are applied: {own[len(url):][:80]}")
        if own_date_filter(url, cfg):
            # its list holds the recent offers only: never compared with its usual size (28 Nov 2026: Choisir le service
            # public, 63 offers 'usually about 1418: the website may have changed') nor with the total it used to announce
            st.stopped_by_date = True
        url = own
    bare = urlunparse(urlparse(url)._replace(query="", fragment=""))
    if hasattr(f, "robots_ok") and not f.robots_ok(url) and bare != url and f.robots_ok(bare):
        f.note(f"robots.txt closes this search URL but not the page itself: reading {bare} (and its sitemap)")
        url = bare
        st.more_pages = True
    if hasattr(f, "robots_ok") and not f.robots_ok(url):
        alt = open_alternative(f, url)
        if alt:
            f.note(f"robots.txt closes this search page: reading the website's open page for the same words instead ({alt})")
            url = alt
        elif "hellowork.com" in host:
            raise RobotsRefused("access_restricted: robots.txt closes Hellowork's search pages. Add its open pages instead: a "
                                "keyword page ('https://www.hellowork.com/fr-fr/emploi/mot-cle_deep-learning.html') or a "
                                "company page ('https://www.hellowork.com/fr-fr/entreprises/...html')")
    mode = cfg.get("nav_mode", "auto")
    try:
        name, arg = ("generic", url) if mode == "ai" else detect_platform(f, url, st)
    except AccessError as blocked:
        alt = None if _board_host(url) else find_board(f, url)
        if not alt:
            raise  # blocked, and no open job platform carries this company's offers
        f.note(f"this website blocks automated reading: its offers are read on its {alt[0]} board ('{alt[2]}')")
        st.platform = f"{alt[0]} (site blocked: offers read on its {alt[0]} board)"
        n = 0
        for pg in ADAPTERS[alt[0]](f, alt[1], cfg, known, st):
            n += len(pg.jobs) + pg.out
            yield pg
        if not n:
            raise blocked  # the board gave nothing either: the website stays 'blocked', with its real reason
        return
    st.platform = name
    found, read, places, dates, listed_out, listed_seen = 0, set(), Counter(), [], 0, 0
    refused = None  # the company's job platform refused the app (its page is read instead): see below, 'refused'
    if name in ADAPTERS:
        f.note(f"platform: {name}")
        # a company's own page read through its platform: the platform's anti-bot challenge is not waited out, the page
        # itself is read (web._CHALLENGED). An address ON the platform has nothing else: it waits, as before
        f.fail_fast = not _PLATFORM_HOSTS.search(host)
        try:
            for pg in ADAPTERS[name](f, arg, cfg, known, st):
                if not found and name == "successfactors" and wrong_reader(st.page_titles, pg.jobs, url):  # found from words in the code
                    f.note(f"{name} gives other offers than this page shows: reading the page itself")
                    st.platform = f"{name}->generic"
                    break
                found += len(pg.jobs)
                read.update(normalize_url(j["url"]) for j in pg.jobs)
                dates += [j["date"] for j in pg.jobs if j.get("date")]
                yield pg
        except Exception as e:  # refused (robots.txt) or failed: the company page itself may still be readable
            if found:
                raise
            if isinstance(e, AccessError) and not isinstance(e, RobotsRefused) and _PLATFORM_HOSTS.search(host):
                # the address IS the platform ('sanofi.wd3.myworkdayjobs.com'): its pages are served by the same servers that
                # just refused, so the generic reader and the AI browser would only meet the same refusal (shown as a
                # 'captcha wall') and spend AI calls. The platform's own reason is reported.
                raise
            f.note(f"{name} reader failed ({str(e)[:120]}): trying the generic crawler")
            st.platform = f"{name}->generic"
            if isinstance(e, AccessError) and not isinstance(e, RobotsRefused):
                refused = e
            if _TRANSIENT.search(f"{type(e).__name__} {e}"):
                st.platform_error = f"{name} reader: {str(e)[:200]}"
        finally:
            f.fail_fast = False
        gate = cfg.get("_gate")
        # a feed holds only the newest offers: when even its oldest one is inside the range, older ones may be on the page
        full = name == "rss" and found >= 10 and len(dates) == found and gate and gate(min(dates), 0.9, "") is not False
        if found and name == "rss" and ((st.announced and found < st.announced * 0.8) or full):
            f.note(f"the feed holds {found} offers" + (f" of the {st.announced} announced" if st.announced else
                                                        ", the oldest still inside the range") + ": reading the list too")
            st.platform, known = "rss+generic", set(known) | read
        elif found:
            return
    if mode != "ai":
        got = set()
        for pg in crawl_generic(f, url, cfg, known, st):
            found += len(pg.jobs)
            listed_out += pg.out
            listed_seen += pg.seen
            got.update(normalize_url(j["url"]) for j in pg.jobs)
            for j in pg.jobs:
                loc = classify_location(j.get("location"), j.get("country_hint"), j.get("remote_hint"))
                places[loc["france_eligible"]] += bool(loc["location_verified"])
            yield pg
        if st.moved:  # the page moved: the next readers (sitemap, AI page reader, PDFs) read its new address
            url = st.moved
        if st.redirect:
            name, arg = st.redirect
            st.platform = f"{name} (from the page's offers)"
            try:
                for pg in ADAPTERS[name](f, arg, cfg, known, st):
                    found += len(pg.jobs)
                    yield pg
            except AccessError as e:
                # the platform refuses the app (Workday's challenge, 11 Dec 2026: Accenture's own page, rendered, lists its
                # offers, their links go to Workday): the offers read on the company's own page are kept, never got around
                if found or not st.held:
                    raise
                f.note(f"{name} refuses the app ({str(e)[:80]}): the offers read on the company's own page are kept")
                st.platform = f"generic (its page; {name} refused)"
            except Exception as e:
                f.note(f"{name} not readable ({str(e)[:100]}): the page's own offers are kept")
            if not found:  # the platform gave nothing: the page's own offers, cleaned like any page's
                held = _drop_odd_links(_drop_listing_pages(st.held, None))
                found = len(held)
                yield Page(url, url, held, ordered=False)
        if st.announced and found < st.announced * 0.5 and not st.stopped_by_date and not st.more_pages:
            f.note(f"the website announces {st.announced} offers, {found} found on its page: trying its sitemap")
            st.more_pages = True
        if st.more_pages:
            try:
                for pg in crawl_sitemap(f, url, cfg, set(known) | got, st):
                    found += len(pg.jobs)
                    yield pg
            except AccessError as e:
                # its sitemap refuses the app after its page gave offers (Carrefour, 24 Dec 2026: 4 offers in range on its
                # page, then HTTP 403 on its sitemap, and the whole website was 'blocked'): partly read, its offers kept
                if not found:
                    raise
                f.note(f"its sitemap refused the app ({str(e)[:80]}): the {found} offers read on its page are kept")
                yield Page(url, url, [], error=f"pagination_failed: its sitemap refused the app ({str(e)[:120]})")
        if found == 0 and "+board-page" not in st.platform:
            # the company's career page shows no offer but links its page on a job board the app reads (Synchrone, 26 Nov
            # 2026: 'hellowork.com/fr-fr/entreprises/synchrone-100336.html'): that page is read
            ext = company_board_page(f, url)
            if ext:
                f.note(f"the page shows no offer but links the company's offers on a job board: reading {ext}")
                st.platform += "+board-page"
                for pg in crawl_generic(f, ext, cfg, known, st):
                    found += len(pg.jobs)
                    yield pg
        if found == 0:  # a page that loads its jobs from a job board without naming the board
            board = None if _board_host(url) else guess_board(f, url) or (lambda b: b[:2] if b else None)(find_board(f, url))
            if board:
                f.note(f"job board found from the company name: {board[0]} '{board[1]}'")
                st.platform = f"{board[0]} (guessed board)"
                listed = 0
                try:
                    for pg in ADAPTERS[board[0]](f, board[1], cfg, known, st):
                        found += len(pg.jobs)
                        listed += len(pg.jobs) + pg.out + pg.seen
                        yield pg
                except Exception as e:
                    if found:
                        raise
                    f.note(f"{board[0]} board not read: {str(e)[:120]}")
                if listed:  # remembered for the next scans (read first, no search)
                    st.board = (board[0], board[1])
    if (mode == "auto" and cfg.get("_keys") is not None and own == url and not is_job_board(url) and name == "generic"
            and found and places[False] >= 5 and places[False] > 3 * places[True] and norm(cfg.get("site_filter_location") or "") in ("france", "fr")):
        # nothing above could set this website's filter to France: the AI uses its filters like a person would
        f.note(f"{places[False]} offers outside France for {places[True]} in France: the AI browser sets the website's filters")
        st.platform = "generic+ai-browser"
        from .browser import crawl_ai  # imported late: needs Playwright and the AI model
        yield from crawl_ai(f, url, cfg, set(known) | got, st)
        return
    # offers written on the page itself (lab pages). Not when the list was read and its offers, with their own pages, were all
    # before the date range: the AI page reader only met them again and gave them invented addresses ('?jboffer=' in place of
    # Hellowork's '/fr-fr/emplois/85312976.html': Adentis on 24 and 26 Nov 2026, one AI call per scan for nothing). Nor when
    # they were left out by their title or place (Zama, 27 Nov 2026: its one offer 'IT Administrator' and its spontaneous
    # application, read again). Unless the page announces far more offers than the list gave (most of them not recognised),
    # or its lists usually hold at least twice as many (the website's memory): a lab page whose offers are written on it
    # and whose few links the list took as offers (LIRIS internships: 4 links read, 23 offers on the page; Master IASD 6 of
    # 21; Centre Borelli 1 of 3, 27 Nov 2026: all before the range, the AI page reader skipped, 15 offers lost). Never on a
    # job board, whose lists are what they are (Adentis on Hellowork)
    left_out = listed_out + st.skipped + st.abroad
    usual = (cfg.get("_usual") or {}).get(normalize_url(url), 0)
    short = usual >= 2 and 2 * (left_out + listed_seen) <= usual and not is_job_board(url) and not st.stopped_by_date
    read_all = left_out and not (st.announced and left_out + listed_seen < 0.5 * st.announced) and not short
    if left_out and short and found == 0 and mode == "auto" and cfg.get("_keys") is not None:
        f.note(f"the list gave {left_out + listed_seen} offers, usually {usual}: the AI page reader reads the page")
    if found == 0 and mode == "auto" and cfg.get("_keys") is not None and not read_all:
        from .pagereader import read_page
        try:
            ai = [j for pg in read_page(f, url, cfg, known, st) for j in pg.jobs]
            if ai:
                # the offers' cards with PDFs, read without AI, carry what the model cannot see: the WordPress / PDF date, and
                # the offers it left out. Same offer (same address): the model's title, the card reader's date.
                cards = {normalize_url(j["url"]): j for pg in crawl_pdfs(f, url, cfg, known, st) for j in pg.jobs}
                same = lambda t: re.sub(r"[^a-z0-9]", "", norm(t or ""))[:40]
                for j in ai:
                    c = cards.pop(normalize_url(j["url"]), None)
                    if c is None:  # the model linked the PDF, the card reader the offer's page: same offer by its title
                        k = next((u for u, x in cards.items() if same(x["title"]) and same(x["title"]) == same(j["title"])), None)
                        c = cards.pop(k) if k else None
                        if c and not f.robots_ok(j["url"]):
                            j["url"] = j["apply_url"] = c["url"]  # the page that opens, not the PDF robots.txt closes
                    if c and c.get("date") and not j.get("date"):
                        j.update({k: c[k] for k in ("date", "date_conf", "date_source", "date_text")})
                    if c and len(c.get("description") or "") > len(j.get("description") or ""):
                        j["description"] = c["description"]
                ai += list(cards.values())
                found = len(ai)
                st.platform = "ai-page-reader" + ("+pdf" if cards else "")
                f.note(f"AI page reader: {found} offers written on the page")
                yield Page("ai-page", url, ai, ordered=False)
                return
        except AccessError:
            raise
        except Exception as e:
            f.note(f"AI page reader: {str(e)[:120]}")
    if found == 0 and mode != "ai":  # offers published as PDF files ('Télécharger le sujet de stage'). After the AI page
        # reader, which reads the same PDFs with their context; without AI keys (or when it found nothing), this reads them
        for pg in crawl_pdfs(f, url, cfg, known, st):
            found += len(pg.jobs)
            if pg.jobs:
                st.platform = f"{st.platform}+pdf"
            yield pg
        if found:
            return
    # 'refused': the company's job platform refused the app and its own page gave no offer of its own, none dated nor known
    # (Banque de France, 18 Dec 2026: its page links Workday only; 3 of its links taken for offers and left out by their
    # title made it 'completed', its offers never searched anywhere else). Blocked, with the platform's own reason, so that
    # crawl_source searches its offers on Indeed. Only where the reading would end here with nothing, the AI browser unused
    refused = refused if found == 0 and not (listed_out or listed_seen) else None
    if found == 0 and mode == "auto" and (st.skipped or st.abroad or listed_out):
        # the list was read: its offers were all left out by their title, place or date (a Welcome Kit page with one sales
        # offer). The AI browser would only find them again (checked on 7 websites: nothing new, 25-50 s each)
        if refused is not None:
            f.note(f"the page's {st.skipped + st.abroad} links left out are all it has; {name} refused the app: blocked")
            raise refused
        f.note(f"the list's {st.skipped + st.abroad + listed_out} offers were read and left out (title, place or date): "
               "no AI browser")
        return
    if found == 0 and st.no_site:
        # the job platform says this career site does not exist: a page not found (its 'possible new address' looked for)
        st.platform_error = f"HTTP 404 - the job platform has no career site at this address ('{st.no_site[:80]}')"
        return
    if found == 0 and st.out_of_service and not st.taken_over:
        # the website is down for everyone (Crédit Mutuel, 18 Dec 2026): failed with a passing error, read again at the
        # scan's second try and at the next scan; the AI browser would meet the same page
        st.platform_error = f"HTTP 503 - the website is out of service for now ('{st.out_of_service[:80]}')"
        return
    if found == 0 and st.taken_over:
        # the company's domain now shows another business (tuito.fr, 18 Dec 2026: an online casino, 41 s of AI browser)
        f.note(f"the address now shows {st.taken_over}, not the company's site: no AI browser")
        return
    if found == 0 and mode == "auto" and st.no_openings:
        # the page says it has none ('We have no job openings at the moment!': Animaj, Fieldbox, Whitelab Genomics on
        # 2026-11-12): the AI browser would only meet the same empty list
        f.note(f"the website says it has no offer now ('{st.no_openings}'): no AI browser")
        return
    if found == 0 and mode in ("auto", "ai") and not known and cfg.get("_keys") is not None:
        if mode == "auto":
            f.note("no job found by reading the page: switching to the AI browser")
        st.platform = "ai-browser"
        from .browser import crawl_ai  # imported late: needs Playwright and the AI model
        yield from crawl_ai(f, url, cfg, known, st)
        return
    if refused is not None:  # nothing read and no AI browser: the platform's refusal is the website's state (see above)
        raise refused
