"""Offline regression tests from the health check of every job source (24 Dec 2026): each test replays, without network,
the answer a real website gave that day."""
import html
import json
from datetime import datetime, timedelta

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config
from jobfinder.web import AccessError


class R:
    def __init__(self, url, text="", status=200, headers=None):
        self.url, self.text, self.status_code = url, text, status
        self.headers = headers or {"content-type": "text/html; charset=utf-8"}
        self.encoding = "utf-8"

    def json(self):
        return json.loads(self.text)


class Fake:
    """Answers by URL substring (a callable may raise); records the addresses asked."""

    def __init__(self, routes):
        self.routes, self.calls, self.notes = routes, [], []

    def get(self, url, **kw):
        self.calls.append(url)
        for k, v in self.routes.items():
            if k in url:
                return v(url) if callable(v) else v
        raise ConnectionError(f"HTTP 404 {url}")

    def note(self, m):
        self.notes.append(m)


def _fetcher(monkeypatch, answer, **cfg):
    from jobfinder.web import Fetcher
    f = Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "timeout": 25, "respect_robots": False, **cfg})
    monkeypatch.setattr(f, "_wait", lambda h, asked=0.0: None)
    monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
    monkeypatch.setattr("jobfinder.web.check_url", lambda u: (True, ""))
    monkeypatch.setattr("jobfinder.web.time.sleep", lambda s: None)
    monkeypatch.setattr(f.s, "request", answer)
    return f


# Optioncarriere's answer on 24 Dec 2026 (10 KB, status 200), its markup shortened
TURNSTILE = """<!DOCTYPE html><html lang="fr"><head><title>Optioncarriere</title><style>.check{position:absolute}</style></head>
<body><div class="check"><h1>Vérification requise</h1><p>Nos systèmes ont détecté un trafic inhabituel provenant de votre réseau
informatique. Cette page vérifie si c'est vraiment vous qui envoyez les requêtes, et non un robot.</p>
<div class="cf-turnstile" data-sitekey="0x4AAAAAAAVTp" data-language="fr"></div>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script></div></body></html>"""


def test_a_turnstile_check_standing_in_for_the_page_is_a_refusal_not_an_empty_list(monkeypatch):
    """Optioncarriere answered a Cloudflare Turnstile check: it was read as a page without offers, rendered in a browser for
    50 s and reported as 'no offer found'. It is a refusal now, said at once (never solved, never got around)."""
    from jobfinder.web import challenge_page
    assert challenge_page(TURNSTILE)
    # a page whose own form merely uses Turnstile (an application form) is a page, not a check
    form = ("<html><body><h1>Data Scientist (H/F)</h1><p>Vos missions ...</p><form><div class='cf-turnstile'></div></form>"
            "<script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script></body></html>")
    assert not challenge_page(form)
    assert not challenge_page(TURNSTILE + "<p>offre</p>" * 4000)  # a large page is never taken for a check
    f = _fetcher(monkeypatch, lambda method, url, **k: R(url, TURNSTILE))
    with pytest.raises(AccessError, match="anti-bot"):
        f.get("https://www.optioncarriere.com/emploi?s=data")


def test_a_server_that_never_accepts_the_connection_is_left_alone_at_once(monkeypatch):
    """Publicis' career site, GdR IASIS and Imagine (ENPC) never accepted a connection: each held its website 160-460 s,
    25 s per try and three pages before being called unreachable. The connection is given 10 s, and a server that never let
    the app connect on any try is not asked for its other pages."""
    calls, timeouts = [], []

    def answer(method, url, timeout=None, **k):
        calls.append(url)
        timeouts.append(timeout)
        if "down.example" in url:
            raise requests.ConnectTimeout("connect timeout")
        return R(url, "<p>ok</p>")
    f = _fetcher(monkeypatch, answer)
    with pytest.raises(ConnectionError, match="source_unreachable: ConnectTimeout"):
        f.get("https://down.example/robots.txt")
    assert len(calls) == 2 and timeouts[0] == (10, 25)  # two tries (not three), 10 s each to connect, 25 s for the page
    with pytest.raises(ConnectionError, match="not asked"):
        f.get("https://down.example/jobs")
    assert len(calls) == 2  # its next page is not asked
    assert f.get("https://up.example/jobs").status_code == 200  # another server as before
    # its robots.txt, asked first (for the pause it may ask), found it unreachable: the page itself is not asked
    from jobfinder.web import Fetcher
    calls.clear()
    h = Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "timeout": 25, "respect_robots": False})
    monkeypatch.setattr(h, "_wait", lambda host, asked=0.0: None)
    monkeypatch.setattr(h.s, "request", answer)
    with pytest.raises(ConnectionError, match="did not answer"):
        h.get("https://down.example/proposition-de-postes")
    assert calls == ["https://down.example/robots.txt"] * 2
    # refused, or a name that does not resolve: the same (nothing listens there)
    from jobfinder.web import never_connected
    assert never_connected(requests.ConnectionError("Failed to establish a new connection: [Errno 111] Connection refused"))
    assert never_connected(requests.ConnectionError("the website's name could not be resolved (network or DNS problem)"))
    # a page that is slow to answer is the page's: counted per page, as before (3 pages in a row)
    assert not never_connected(requests.ReadTimeout("read timed out"))
    slow = []
    g = _fetcher(monkeypatch, lambda method, url, **k: slow.append(url) or (_ for _ in ()).throw(requests.ReadTimeout("slow")))
    with pytest.raises(ConnectionError):
        g.get("https://slow.example/a")
    assert len(slow) == 3 and g._gone("GET", "https://slow.example/b") == ""  # its three tries, its other pages asked


def test_a_start_date_ahead_is_never_an_offer_s_publication_date():
    """SCAI (Sorbonne) lists its offers from its own data, whose only date is 'start_date' (2027-02-01, 2027-04-01): it was
    taken for the publication date of 7 of its 8 offers. A date more than 2 days ahead is skipped; the offer is kept."""
    from jobfinder.adapters import jobs_from_json
    ahead = (datetime.utcnow() + timedelta(days=60)).strftime("%Y-%m-%d")
    past = (datetime.utcnow() - timedelta(days=3)).strftime("%Y-%m-%d")
    data = {"items": [
        {"id": 7, "slug": "internship-formastat-verified-statistics-lean", "title": "Stage M2 : Statistique vérifiée en Lean",
         "job_type": "internship", "start_date": ahead, "deadline": ahead},
        {"id": 8, "slug": "postdoc-physical-ai", "title": "Postdoc in Physical AI for Collaborative Navigation",
         "job_type": "postdoc", "start_date": ahead, "published_at": past}]}
    jobs = {j["title"][:8]: j for j in jobs_from_json(data, "https://scai.sorbonne-universite.fr/jobs")}
    assert set(jobs) == {"Stage M2", "Postdoc "}  # both still offers
    assert jobs["Stage M2"]["date"] is None
    assert f"{jobs['Postdoc ']['date']:%Y-%m-%d}" == past and "publishedat" in jobs["Postdoc "]["date_source"]


def _recruitee_page(offers):
    props = {"appConfig": {"atsHost": "recruitee.com", "offers": offers, "locations": []}}
    return f'<html><body><div data-component="PublicApp" data-props="{html.escape(json.dumps(props))}"></div></body></html>'


PARROT_OFFERS = [  # Parrot's career page on 24 Dec 2026, descriptions shortened
    {"id": 2129106, "slug": "field-executive-italy-spain", "status": "published", "city": "Rome", "countryCode": "IT",
     "remote": True, "employmentType": "fulltime_permanent", "primaryLangCode": "en",
     "translations": {"en": {"title": "Field Executive - Italy & Spain", "country": "Italy", "state": "Lazio",
                             "descriptionHtml": "<p>What if your next challenge was at Parrot?</p>", "requirementsHtml": None}}},
    {"id": 2142811, "slug": "new-process-intoduction-engineer-hf", "status": "published", "city": "Honfleur",
     "countryCode": "FR", "remote": False, "employmentType": "fulltime_permanent", "primaryLangCode": "fr",
     "translations": {"fr": {"title": "New Process Intoduction Engineer (H/F)", "country": "France", "state": "Normandie",
                             "descriptionHtml": "<p>Et si votre prochain défi s'écrivait chez Parrot ?</p>"}}}]


def test_a_recruitee_site_whose_public_api_is_off_is_read_from_its_career_page():
    """Parrot's Recruitee site answers its API with HTTP 403 'Public API disabled' (24 Dec 2026): its two offers, written in
    its career page's own data, were never read."""
    from jobfinder.adapters import ScanState, crawl_recruitee

    def off(url):
        raise AccessError("access_restricted: HTTP 403 / anti-bot page - inspect manually")
    f = Fake({"/api/offers/": off, "parrot.recruitee.com/": R("https://parrot.recruitee.com/", _recruitee_page(PARROT_OFFERS))})
    cfg = run_config({"date_preset": "Last 30 days"})
    jobs = [j for pg in crawl_recruitee(f, "https://parrot.recruitee.com", cfg, set(), ScanState()) for j in pg.jobs]
    assert [j["title"] for j in jobs] == ["Field Executive - Italy & Spain", "New Process Intoduction Engineer (H/F)"]
    assert jobs[1]["url"] == "https://parrot.recruitee.com/o/new-process-intoduction-engineer-hf"
    assert jobs[1]["location"] == "Honfleur, Normandie, France" and jobs[1]["country_hint"] == "FR"
    assert "prochain défi" in jobs[1]["description"] and jobs[1]["date"] is None
    assert any("public API is off" in n for n in f.notes)
    # a page without that data: the API's own refusal stays the reason
    g = Fake({"/api/offers/": off, "x.recruitee.com/": R("https://x.recruitee.com/", "<html><body>Maintenance</body></html>")})
    with pytest.raises(AccessError, match="HTTP 403"):
        list(crawl_recruitee(g, "https://x.recruitee.com", cfg, set(), ScanState()))
    # the API answering: read from the API as before (the page is never asked)
    api = {"offers": [{"id": 1, "title": "Ingénieur Vision (H/F)", "slug": "ingenieur-vision", "city": "Paris",
                       "country": "France", "published_at": "2026-12-20 10:00:00 UTC"}]}
    h = Fake({"/api/offers/": R("https://y.recruitee.com/api/offers/", json.dumps(api))})
    jobs = [j for pg in crawl_recruitee(h, "https://y.recruitee.com", cfg, set(), ScanState()) for j in pg.jobs]
    assert [j["title"] for j in jobs] == ["Ingénieur Vision (H/F)"] and h.calls == ["https://y.recruitee.com/api/offers/"]


def test_an_address_that_redirects_to_a_job_platform_is_read_with_that_platform():
    """parrot.com/en/jobs redirects to parrot.recruitee.com: its links were read against parrot.com ('/nos-offres': 404)
    and the website was read as having no offer."""
    from jobfinder.crawler import detect_platform
    f = Fake({"www.parrot.com/en/jobs": R("https://parrot.recruitee.com/", "<html><a href='/nos-offres'>Nos offres</a></html>")})
    assert detect_platform(f, "https://www.parrot.com/en/jobs") == ("recruitee", "https://parrot.recruitee.com")
    assert f.calls == ["https://www.parrot.com/en/jobs"] and any("leads to https://parrot.recruitee.com" in n for n in f.notes)
    # no redirect: as before
    g = Fake({"acme.fr/careers": R("https://acme.fr/careers", "<html><p>Rejoignez-nous</p></html>")})
    assert detect_platform(g, "https://acme.fr/careers") == ("generic", "https://acme.fr/careers")


def test_a_company_that_left_its_job_platform_is_a_page_not_found_not_a_page_without_offers():
    """arturia.recruitee.com and livestorm.recruitee.com now lead to recruitee.com (both companies left Recruitee, 24 Dec
    2026): read as pages without offers ('No offer found'). The platform's own home page means the company's page is gone."""
    from jobfinder.crawler import left_platform
    assert "no career site for arturia.recruitee.com" in left_platform("https://arturia.recruitee.com/", "https://recruitee.com/")
    assert left_platform("https://acme.teamtailor.com/jobs", "https://www.teamtailor.com/fr/")
    assert not left_platform("https://acme.teamtailor.com/jobs", "https://acme.teamtailor.com/jobs")  # its own page
    assert not left_platform("https://recruitee.com/", "https://recruitee.com/")  # the platform itself
    assert not left_platform("https://www.parrot.com/en/jobs", "https://parrot.recruitee.com/")  # a company page moving TO it


def test_a_page_just_read_is_given_again_to_the_next_reader_not_asked_again(monkeypatch):
    """Paritel's list page was asked five times in 40 s by one website's reading (its platform looked for, its list, its
    filters, its job board guessed...). A plain page read by the same reading less than 2 minutes ago is given again."""
    from jobfinder import web
    calls, now = [], [1000.0]

    def answer(method, url, **k):
        calls.append(url)
        return R(url, "<p>offres</p>", status=404 if "gone" in url else 200)
    f = _fetcher(monkeypatch, answer)
    monkeypatch.setattr("jobfinder.web.time.time", lambda: now[0])
    a = f.get("https://recrutement.paritel.fr/annonces")
    assert f.get("https://recrutement.paritel.fr/annonces") is a and len(calls) == 1
    f.get("https://recrutement.paritel.fr/annonces?q=")  # another address: asked
    f.get("https://recrutement.paritel.fr/annonces", headers={"Accept": "application/json"})  # another request: asked
    f.request("POST", "https://recrutement.paritel.fr/annonces")
    assert len(calls) == 4
    for _ in range(2):  # a page not found is never kept
        with pytest.raises(ConnectionError):
            f.get("https://recrutement.paritel.fr/gone")
    assert len(calls) == 6
    now[0] += web.REUSE_FOR + 1  # later: asked again
    f.get("https://recrutement.paritel.fr/annonces")
    assert calls.count("https://recrutement.paritel.fr/annonces") == 4
    # another website's reading (its own Fetcher) asks for itself
    g = _fetcher(monkeypatch, answer)
    g.get("https://recrutement.paritel.fr/annonces")
    assert calls.count("https://recrutement.paritel.fr/annonces") == 5
    # a small page that sets a cookie (a step before the page itself) is asked again, with its cookie

    def cookie_step(method, url, **k):
        calls.append(url)
        r = R(url, "<p>un instant</p>")
        r.cookies = {"sid": "1"}
        return r
    c = _fetcher(monkeypatch, cookie_step)
    c.get("https://jobs.example/list"), c.get("https://jobs.example/list")
    assert calls.count("https://jobs.example/list") == 2


def test_workday_refusing_again_soon_after_it_was_given_up_is_given_up_in_a_minute_and_a_half(monkeypatch):
    # 24 Dec 2026: Workday given up at 17:45 let one page through now and then (Ag2R, then TDF's first page) and refused the
    # rest: each page let through started its 10 minutes again, and TDF's second try waited 19 minutes for nothing
    from jobfinder import web
    now = [10_000.0]
    host = "tdf.wd103.myworkdayjobs.com"
    assert web._refused(host, now[0]) == ""
    now[0] += web.WORKDAY_GIVE_UP
    assert "refused every request for 10 minutes" in web._refused(host, now[0])  # the first time: 10 minutes
    gave_up = now[0]
    now[0] += 3600
    web._answered(host, now[0])  # an hour later one page comes
    assert not web._given_up(host, now[0])  # asked again
    assert web._refused(host, now[0]) == ""
    now[0] += 60
    assert web._refused(host, now[0]) == ""
    now[0] += 31
    why = web._refused(host, now[0])  # refused again for 91 s: given up, not 10 more minutes
    assert "refused the app again (62 min after" in why and "not asked again for 10 minutes" in why
    assert web._given_up("sonos.wd1.myworkdayjobs.com", now[0] + 1)  # every Workday website, as before
    assert web._REFUSED["myworkdayjobs.com"][1] > gave_up
    # hours later, the memory is gone: 10 minutes again
    now[0] += web.WORKDAY_MEMORY + 1
    web._answered(host, now[0])
    assert "myworkdayjobs.com" not in web._REFUSED
    web._refused(host, now[0])
    assert web._refused(host, now[0] + 120) == ""


def test_a_career_page_that_now_leads_to_the_home_page_is_a_moved_page():
    # LIP6, 24 Dec 2026: '/recherche/emplois.php' answered with the home page, read as a page without offers
    from jobfinder.crawler import sent_home
    assert sent_home("https://www.lip6.fr/recherche/emplois.php", "https://www.lip6.fr/")
    assert sent_home("https://lip6.fr/recherche/emplois.php", "https://www.lip6.fr/fr/")  # www. or not, a language home
    assert not sent_home("https://www.lip6.fr/recherche/emplois.php", "https://www.lip6.fr/recherche/emplois.php")
    assert not sent_home("https://www.lip6.fr/", "https://www.lip6.fr/")  # the home page itself was asked
    assert not sent_home("https://www.lip6.fr/recherche/emplois.php", "https://other.fr/")  # another website
    assert not sent_home("https://www.lip6.fr/recherche/emplois.php", "https://www.lip6.fr/?s=emploi")  # a search
    assert not sent_home("https://www.lip6.fr/recherche/emplois.php", None)


# Holding pages of 24 Dec 2026, shortened: Amundi (status 200, no link), Crédit Agricole ('/fr/nos-offres' -> '/fr/maintenance/'
# behind its cookie banner) and ENS Paris-Saclay's labs (HTTP 503)
AMUNDI_CLOSED = """<html><head><title>Page d'attente</title><style>body{color:#666}</style></head><body><div id="global">
<h1>Fermeture temporaire du site de recrutement</h1><p>Notre site de recrutement est temporairement fermé du 18 décembre 2026
au 4 janvier 2027 inclus. Pendant cette période, il ne sera pas possible de consulter nos offres d'emploi ni de déposer une
candidature. Nous vous invitons à revenir dès le 5 janvier 2027 pour découvrir nos opportunités et postuler.</p>
<h2>Temporary Closure of Our Careers Website</h2><p>Our careers website will be temporarily closed from 18 December 2026 to
4 January 2027, inclusive.</p></div></body></html>"""
CA_MAINTENANCE = ("<html><head><title>Maintenance | Crédit Agricole Carrières</title></head><body><div class='cookies'>"
                  "<h2>GESTION DES COOKIES</h2><p>" + "Le Crédit Agricole utilise des cookies sur ce site : certains cookies "
                  "sont indispensables car utilisés à des fins de bon fonctionnement et de sécurité. " * 12 + "</p></div>"
                  "<main><h2>Fermeture temporaire du site de recrutement</h2><p>Notre site de recrutement est temporairement "
                  "fermé du 18 décembre 2026 au 4 janvier 2027 inclus.</p></main>"
                  "<a href='https://groupecreditagricole.jobs/fr/mentions-legales/'>Mentions légales</a></body></html>")
ENS_503 = """<!DOCTYPE html><html><head><title>Erreur 503</title></head><body><h1>503 — Maintenance</h1><p>Cette partie du site
fait actuellement l'objet d'une opération de maintenance jusqu'au 04/01/2027.</p><p>La campagne de don de l'ENS Paris-Saclay
reste ouverte, rendez-vous sur https://mecenat.ens-paris-saclay.fr/</p></body></html>"""


def test_a_holding_page_says_temporarily_closed_and_until_when():
    from jobfinder.web import closed_notice
    now = datetime(2026, 12, 24, 18).timestamp()
    words, until = closed_notice(AMUNDI_CLOSED, "https://jobs.amundi.com/", 200, now)
    assert words.startswith("temporairement ferme du 18 decembre 2026 au 4 janvier 2027") and until == "2027-01-04"
    assert closed_notice(CA_MAINTENANCE, "https://groupecreditagricole.jobs/fr/maintenance/", 200, now)[1] == "2027-01-04"
    words, until = closed_notice(ENS_503, "https://lurpa.ens-paris-saclay.fr/fr/recrutements", 503, now)
    assert "operation de maintenance jusqu'au 04/01/2027" in words and until == "2027-01-04"
    # the day it reopens, without a year (said in December): closed until the day before, next year
    assert closed_notice("<p>Notre site est en maintenance. Retour le 6 janvier.</p>", "https://a.fr/jobs", 200, now) == \
        ("site est en maintenance", "2027-01-05")
    assert closed_notice("<h1>Maintenance</h1>", "https://a.fr/jobs", 503, now) == ("the website is closed for maintenance", "")
    # never closed: a job list (its offers, its menus) with a holiday notice, a maintenance job, a bare 503
    links = "".join(f"<a href='/offres/{i}'>Technicien de maintenance {i} (H/F)</a>" for i in range(30))
    assert closed_notice(f"<h1>Nos offres</h1><p>Nos bureaux : fermeture temporaire du 24 au 26 décembre.</p>{links}",
                         "https://a.fr/offres", 200, now) is None
    assert closed_notice("<title>Nos offres</title><h1>Maintenance</h1><p>Technicien de maintenance (H/F)</p>",
                         "https://a.fr/offres", 200, now) is None
    assert closed_notice("<h1>Service Unavailable</h1>", "https://a.fr/offres", 503, now) is None


def test_a_closed_website_ends_temporarily_closed_not_failed_nor_without_offers(monkeypatch):
    from jobfinder.adapters import ScanState
    from jobfinder.crawler import crawl_source
    cfg = {**run_config(CONFIG_DEFAULT), "_keys": None, "_reader_hints": {}}

    def site(pages):
        calls = []

        def answer(method, url, **k):
            calls.append(url)
            for key, (status, body, headers) in pages.items():
                if url.startswith(key):
                    return R(url, body, status, CaseInsensitiveDict({"content-type": "text/html; charset=utf-8", **headers}))
            return R(url, "", 404)
        return calls, _fetcher(monkeypatch, answer)
    cases = {  # the address -> its pages
        "https://lurpa.ens-paris-saclay.fr/fr/recrutements": {"https://lurpa.ens-paris-saclay.fr/": (503, ENS_503, {})},
        "https://jobs.amundi.com/": {"https://jobs.amundi.com/": (200, AMUNDI_CLOSED, {})},
        "https://groupecreditagricole.jobs/fr/nos-offres": {
            "https://groupecreditagricole.jobs/fr/nos-offres": (301, "", {"location": "/fr/maintenance/"}),
            "https://groupecreditagricole.jobs/fr/maintenance/": (200, CA_MAINTENANCE, {})}}
    for url, pages in cases.items():
        calls, f = site(pages)
        st = ScanState()
        assert list(crawl_source(f, url, cfg, set(), st)) == []  # no exception: 'completed'
        assert st.closed.startswith("temporarily closed until 4 January 2027 ('") and st.closed_until == "2027-01-04"
        assert st.no_openings == st.closed  # outcome 'no_openings' until the scan knows 'closed'
        assert "temporarily closed until 2027-01-04" in st.platform
        assert len(calls) == len(pages)  # its page only: no retry, no job board guessed, no sitemap
    # its job platform's maintenance, on another server: a failure as before (read again at the second try)
    from jobfinder import crawler
    from jobfinder.web import Closed

    def platform_down(f, url, cfg, known, st):
        raise Closed("en maintenance", "", url="https://api.someplatform.com/v1/jobs")
        yield
    monkeypatch.setattr(crawler, "_crawl_source", platform_down)
    with pytest.raises(ConnectionError, match="temporarily closed"):
        list(crawl_source(Fake({}), "https://acme.fr/careers", cfg, set(), ScanState()))


def test_a_server_that_never_answers_is_not_asked_again_and_again(monkeypatch):
    """Schneider's career site (24 Dec 2026) accepted every connection and never answered: 3 tries of 25 s for its robots.txt,
    3 more for its page, 164 s. A server that has said nothing yet is not asked again: its robots.txt once, its page once."""
    from jobfinder.web import Fetcher
    calls = []

    def make(answer):
        h = Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "timeout": 25, "respect_robots": False})
        monkeypatch.setattr(h, "_wait", lambda host, asked=0.0: None)
        monkeypatch.setattr("jobfinder.web.check_url", lambda u: (True, ""))
        monkeypatch.setattr("jobfinder.web.time.sleep", lambda s: None)
        monkeypatch.setattr(h.s, "request", answer)
        return h

    def silent(method, url, **k):
        calls.append(url)
        raise requests.ReadTimeout("read timed out")
    h = make(silent)
    with pytest.raises(ConnectionError, match="source_unreachable: ReadTimeout"):
        h.get("https://careers.se.example/jobs?lang=en-US")
    assert calls == ["https://careers.se.example/robots.txt", "https://careers.se.example/jobs?lang=en-US"]
    assert "did not answer" in h._gone("GET", "https://careers.se.example/jobs/2")  # its other pages are not asked
    # its robots.txt silent, its page answering: the page is still asked (once is enough)
    calls.clear()
    g = make(lambda method, url, **k: (calls.append(url), R(url, "<p>ok</p>"))[1] if "robots.txt" not in url else silent(method, url))
    assert g.get("https://slow-robots.example/jobs").status_code == 200
    assert calls == ["https://slow-robots.example/robots.txt", "https://slow-robots.example/jobs"]
    # a server that answered (its robots.txt): a page that times out is tried again as before (3 tries)
    calls.clear()
    k = make(lambda method, url, **kw: (calls.append(url), R(url, ""))[1] if "robots.txt" in url else silent(method, url))
    with pytest.raises(ConnectionError):
        k.get("https://busy.example/jobs")
    assert calls.count("https://busy.example/jobs") == 3 and k._gone("GET", "https://busy.example/other") == ""


def test_offers_read_on_the_page_are_kept_when_its_sitemap_refuses_the_app(monkeypatch):
    """Carrefour (24 Dec 2026): 4 offers in range on its page, which announces 913; its sitemap, read next, answered HTTP 403
    and the whole website ended 'blocked'. Partly read now: its offers kept, the refusal said."""
    from jobfinder import crawler
    from jobfinder.adapters import Page, ScanState

    def page(f, url, cfg, known, st):
        st.announced = 913
        yield Page(url, url, [{"title": "Data Scientist (H/F)", "url": "https://recrute.carrefour.fr/offre/1", "date": None}])

    def refused(*a, **k):
        raise AccessError("access_restricted: HTTP 403 / anti-bot page - inspect manually")
        yield
    monkeypatch.setattr(crawler, "detect_platform", lambda f, url, st=None: ("generic", url))
    monkeypatch.setattr(crawler, "crawl_generic", page)
    monkeypatch.setattr(crawler, "crawl_sitemap", refused)
    f = Fake({})
    cfg = {**run_config(CONFIG_DEFAULT), "_keys": None, "_reader_hints": {}}
    pages = list(crawler.crawl_source(f, "https://shop.example/offres", cfg, set(), ScanState()))
    assert [len(p.jobs) for p in pages] == [1, 0] and "its sitemap refused the app" in pages[1].error
    assert pages[1].error.startswith("pagination_failed")  # the scan: 'partially_completed', not 'blocked'
    # nothing on its page: the refusal stays the website's state, as before
    monkeypatch.setattr(crawler, "crawl_generic", lambda f, url, cfg, known, st: (st.__setattr__("more_pages", True), iter([]))[1])
    with pytest.raises(AccessError):
        list(crawler.crawl_source(f, "https://shop.example/offres", {**cfg, "jobspy": False}, set(), ScanState()))


def test_a_long_pause_between_requests_ends_at_stop():
    """24 Dec 2026: 2 min after Stop the scan still waited on Workday's pause (HTTP 429). The pause now ends at Stop."""
    import threading
    import time
    from jobfinder import web
    cancel = threading.Event()
    f = web.Fetcher({**web_cfg(), "_cancel": cancel}, lambda *_: None) if "web_cfg" in globals() else None
    if f is None:
        from jobfinder.config import CONFIG_DEFAULT, run_config
        f = web.Fetcher({**run_config(CONFIG_DEFAULT), "_cancel": cancel}, lambda *_: None)
    web._PACE[web._server("slow.example.com")] = time.time() + 60  # the server asked for a minute
    threading.Timer(0.6, cancel.set).start()
    t0 = time.time()
    try:
        f._wait("slow.example.com")
        raise AssertionError("the pause did not end at Stop")
    except web.Stopped:
        assert time.time() - t0 < 2
    finally:
        web._PACE.pop(web._server("slow.example.com"), None)


def test_no_browser_is_opened_after_stop(monkeypatch):
    import threading
    from jobfinder import crawler
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(crawler, "check_url", lambda u: (_ for _ in ()).throw(AssertionError("read after Stop")))
    assert crawler.render_js(object(), "https://example.com/jobs", {"_cancel": cancel}) == (None, [])


def test_title_keywords_are_compiled_once():
    """24 Dec 2026: more keyword patterns than Python's regex cache: 59 ms per title, 0.3 ms once compiled."""
    import time
    from jobfinder import classify
    from jobfinder.config import PROFILE_DEFAULT
    titles = [f"Ingénieur {w} H/F" for w in ("vision", "data", "robotique", "audio", "commercial", "comptable")] * 50
    classify.analyze_title(titles[0], "", PROFILE_DEFAULT, "")
    t0 = time.time()
    for x in titles:
        classify.analyze_title(x, "", PROFILE_DEFAULT, "")
    assert (time.time() - t0) / len(titles) < 0.01
    assert classify._kw("data scientist", "senior data scientists paris") and not classify._kw("data", "database")


def test_a_reading_cut_by_stop_is_left_to_read_not_a_problem():
    from types import SimpleNamespace as NS
    from jobfinder import scan
    for status in ("failed", "partially_completed"):
        src = NS(status=status, last_error=scan.STOPPED_NOTE, outcome="")
        assert scan.site_problem(src, scan_finished=True)[0] == "Not reached"
        assert scan.site_problem(src, scan_finished=False) is None
    assert scan.site_problem(NS(status="partially_completed", last_error="time limit for this website reached",
                                outcome=""))[0] == "Partly read"


def test_a_bad_certificate_is_told_as_such_not_as_a_silent_website():
    from types import SimpleNamespace as NS
    from jobfinder import scan
    pb = scan.site_problem(NS(status="failed", last_error="source_unreachable: expired HTTPS certificate on the website",
                              outcome=""))
    assert pb[0] == "Not reachable" and "certificate" in pb[2] and "did not answer" not in pb[2]
