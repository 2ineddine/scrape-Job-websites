"""LinkedIn and Indeed with the profile's keywords (boards.py, the user's choice of 7 Dec 2026, off by default): JobSpy
without an account, LinkedIn signed in in the app's browser. Little read, stopped at the first refusal or security check."""
import http.server
import threading
from datetime import date, datetime, timedelta

import pytest

from jobfinder import boards
from jobfinder.adapters import ScanState
from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config
from jobfinder.scan import make_gate


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):  # the memory of LinkedIn's cards and its page snapshots: never the user's
    monkeypatch.setattr(boards, "CARDS_FILE", tmp_path / "linkedin_cards.json")
    monkeypatch.setattr(boards, "SNAPSHOTS", tmp_path / "linkedin_pages")


def CFG(**k):
    c = run_config({**CONFIG_DEFAULT, "date_preset": "Last 7 days", "delay": 0, **k})
    c["_gate"] = make_gate(c)
    c["_profile"] = {**PROFILE_DEFAULT, "keywords": ["machine learning", "computer vision", "data scientist"]}
    return c


class Notes:
    def __init__(self):
        self.notes = []

    def note(self, m):
        self.notes.append(m)


def _post(i, title, site="linkedin", posted=None, desc=None):
    from jobspy.model import JobPost, Location
    url = f"https://www.linkedin.com/jobs/view/{4000000 + i}" if site == "linkedin" else f"https://fr.indeed.com/viewjob?jk=a{i}"
    return JobPost(id=f"li-{4000000 + i}" if site == "linkedin" else f"in-a{i}", job_url=url, title=title, company=f"Company {i}",
                   location=Location(city="Paris", country="France"), date_posted=posted or date.today(), description=desc)


class FakeScraper:
    def __init__(self, error="", fail_details=False):
        self.error, self.warnings, self.details = error, [], []
        self.fail_details = fail_details

    def _fetch_details(self, job_id):
        self.details.append(job_id)
        return {"description": f"Full description of {job_id}"}


def test_jobspy_reads_linkedin_and_indeed_with_the_keywords_and_stops_a_board_that_refuses(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    asked, scrapers = [], {}

    def run(site, term, cfg, n):
        asked.append((site, term))
        if site == "linkedin" and term == "computer vision":  # LinkedIn refuses from the second keyword on
            sc = FakeScraper(error="response status code 429 (blocked: use a proxy)")
            return sc, []
        sc = scrapers.setdefault((site, term), FakeScraper())
        k = len(asked) * 10
        return sc, [_post(k, f"Ingénieur {term} (H/F)", site, desc=None if site == "linkedin" else "Indeed text"),
                    _post(k + 1, "Commercial grands comptes", site), _post(0, "Ingénieur machine learning (H/F)", site)]
    f, st = Notes(), ScanState()
    pages = list(boards.crawl_jobspy(f, boards.JOBSPY_URL, CFG(linkedin_account=False), set(), st, run=run))
    # the keywords in order, both boards each; LinkedIn never asked again once it refused
    assert asked == [("linkedin", "machine learning"), ("indeed", "machine learning"), ("linkedin", "computer vision"),
                     ("indeed", "computer vision"), ("indeed", "data scientist")]
    jobs = [j for pg in pages for j in pg.jobs]
    li = [j for j in jobs if j["provenance"] == "jobspy-linkedin"]
    assert li and all(j["url"].startswith("https://www.linkedin.com/jobs/view/") for j in li)
    assert len({j["url"] for j in jobs}) == len(jobs)  # an offer found under two keywords: once
    assert li[0]["employer"] and li[0]["location"] == "Paris, France" and li[0]["date"] is not None
    wanted = next(j for j in li if j["title"].startswith("Ingénieur"))
    assert wanted["description"].startswith("Full description")  # its page read: the title may be wanted
    sales = next(j for j in li if j["title"].startswith("Commercial"))
    assert sales["description"] == ""  # a clearly unwanted title: its page never opened
    assert any("refuses more reading" in n and "never got around" in n for n in f.notes)
    # both boards refusing, nothing found: the website is 'blocked' with the reason
    with pytest.raises(Exception) as e:
        list(boards.crawl_jobspy(Notes(), boards.JOBSPY_URL, CFG(linkedin_account=False), set(), ScanState(),
                                 run=lambda site, term, cfg, n: (FakeScraper(error="response status code 403"), [])))
    # LinkedIn read with the account: JobSpy asks Indeed only
    asked.clear()
    list(boards.crawl_jobspy(Notes(), boards.JOBSPY_URL, CFG(), set(), ScanState(), run=run))
    assert {site for site, _ in asked} == {"indeed"}
    assert "refused the reading for now" in str(e.value)


def test_the_boards_searches_are_added_only_when_switched_on(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from jobfinder import store
    engine = create_engine(f"sqlite:///{tmp_path / 'j.db'}")
    store.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as s:
        labels = lambda: {x.label for x in s.query(store.Source)}
        ids = store.keyword_sources(s, {**CONFIG_DEFAULT})  # on by default (the user's choice, 8 Dec 2026)
        assert len(ids) == 3 and labels() == {"Hellowork (your keywords)", "LinkedIn & Indeed (JobSpy)", "LinkedIn (your account)"}
        store.keyword_sources(s, {**CONFIG_DEFAULT, "jobspy": False, "linkedin_account": False})
        assert labels() == {"Hellowork (your keywords)"}
    from jobfinder.config import upgrade_config  # settings saved before: switched on once, then the user's choice is kept
    cfg, changed = upgrade_config({"settings_rev": 2, "jobspy": False, "linkedin_account": False, "respect_robots": True})
    assert changed and cfg["jobspy"] and cfg["linkedin_account"] and cfg["respect_robots"] is True
    assert upgrade_config({**cfg, "jobspy": False}) == ({**cfg, "jobspy": False}, False)


def test_linkedin_pages_are_told_apart_and_a_card_gives_its_offer():
    assert boards.li_state("https://www.linkedin.com/checkpoint/challenge/AgF", "") == "check"
    assert boards.li_state("https://www.linkedin.com/jobs/search/", "Let's do a quick security check") == "check"
    assert boards.li_state("https://www.linkedin.com/login?session_redirect=x", "Sign in\nEmail") == "signed_out"
    assert boards.li_state("https://www.linkedin.com/authwall?trk=x", "") == "signed_out"
    assert boards.li_state("https://www.linkedin.com/jobs/search/?keywords=ml", "Machine Learning Engineer") == "ok"
    raw = boards.card_raw({"id": "4012345678", "title": "Machine Learning Engineer with verification",
                           "lines": ["Machine Learning Engineer", "Machine Learning Engineer with verification", "Mistral AI",
                                     "Paris, Île-de-France, France (Hybrid)", "Promoted", "Easy Apply"],
                           "time": "2026-12-06"})
    assert raw["title"] == "Machine Learning Engineer" and raw["employer"] == "Mistral AI"
    assert raw["location"].startswith("Paris") and raw["url"] == "https://www.linkedin.com/jobs/view/4012345678"
    assert raw["date"] is not None


SEARCH = """<html><body><main><ul class="jobs-search-results-list">{cards}</ul></main></body></html>"""
CARD = """<li data-occludable-job-id="{id}"><div class="job-card-container"><a href="/jobs/view/{id}/?trk=x"
aria-label="{title}">{title}</a><div>{company}</div><div>Paris, Île-de-France, France</div>
<time datetime="{day}">1 day ago</time></div></li>"""
VIEW = """<html><body><main><div class="jobs-unified-top-card">{title} · Paris · 1 day ago</div>
<div id="job-details">Nous recherchons {title}: Python, PyTorch, vision par ordinateur.</div></main></body></html>"""


def _site(pages):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_linkedin_signed_in_reads_the_results_and_the_wanted_offers_pages_and_stops_at_a_check(monkeypatch):
    pytest.importorskip("playwright.sync_api")
    day = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
    offers = [("4100000001", "Ingénieur Machine Learning (H/F)", "Exemplia"), ("4100000002", "Commercial grands comptes", "Vendo")]
    state = {"check": False}

    def pages(path):
        if path.startswith("/jobs/view/"):
            jid = path.split("/")[3]
            if state["check"]:
                return "<html><body><h1>Let's do a quick security check</h1></body></html>"
            return VIEW.format(title=dict((i, t) for i, t, _ in offers)[jid])
        return SEARCH.format(cards="".join(CARD.format(id=i, title=t, company=c, day=day) for i, t, c in offers))
    srv = _site(pages)
    monkeypatch.setattr(boards, "LI_BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(boards, "LI_PAUSE", 0.1)
    monkeypatch.setattr(boards, "LI_KEYWORDS", 1)
    from playwright.sync_api import sync_playwright as real

    def open_page(pw):
        br = pw.chromium.launch()
        return br, br.new_page()
    try:
        f, st = Notes(), ScanState()
        jobs = [j for pg in boards.crawl_linkedin_account(f, boards.LI_ACCOUNT_URL, CFG(), set(), st, open_page=open_page)
                for j in pg.jobs]
        assert [j["title"] for j in jobs] == ["Ingénieur Machine Learning (H/F)", "Commercial grands comptes"]
        ml, sales = jobs
        assert "PyTorch" in ml["description"] and ml["employer"] == "Exemplia" and ml["date"] is not None
        assert sales["description"] == ""  # a clearly unwanted title: its page never opened
        state["check"] = True  # LinkedIn asks for a security check: stopped at once, said
        with pytest.raises(Exception) as e:
            list(boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), open_page=open_page))
        assert "security check" in str(e.value) and "never got around" in str(e.value)
    finally:
        srv.shutdown()
    assert real


def test_linkedin_jobs_scraper_runs_on_the_app_s_browser_without_patchright_and_stops_at_the_first_refusal(monkeypatch):
    """The user's choice (7 Dec 2026): linkedin-jobs-scraper itself, on the app's ordinary Playwright and browser - its
    'patchright' (a Playwright patched against bot detection) is never installed nor used, its retries after a 429 are off.
    Its offers become the app's; a 429 stops it (what was read is kept); no session: said; a page it does not understand:
    the app's own reader takes over."""
    import sys
    cls = boards._lijs()  # (it names Playwright for the package's 'patchright' before importing it)
    if cls is None:
        pytest.skip("linkedin-jobs-scraper is not installed")
    assert sys.modules["patchright"] is sys.modules["playwright"]
    from linkedin_jobs_scraper.strategies import authenticated_strategy
    assert authenticated_strategy.THROTTLE_BACKOFF_DELAYS == ()
    with pytest.raises(cls.Stop):
        authenticated_strategy.AuthenticatedStrategy._slow_down(None, "[q]")  # its 'slow down' on a 429 now stops
    from linkedin_jobs_scraper.events import EventData, Events
    from linkedin_jobs_scraper.exceptions import InvalidCookieException, PageStructureError

    def fake(behaviour):
        class Fake:
            Stop = cls.Stop

            def __init__(self, **kw):
                self.kw, self.cb = kw, {}

            def on(self, ev, cb):
                self.cb[ev] = cb

            def run(self, queries):
                assert [q.query for q in queries] == ["machine learning", "computer vision", "data scientist"]
                assert self.kw["slow_mo"] == boards.LIJS_PACE and self.kw["adaptive_slow_mo"] is False
                for i in range(2):
                    self.cb[Events.DATA](EventData(query=queries[0].query, job_id=str(4200000000 + i), title=f"ML Engineer {i}",
                                                   company="Exemplia", place="Paris, Île-de-France, France",
                                                   link=f"https://www.linkedin.com/jobs/view/{4200000000 + i}/",
                                                   description="PyTorch, vision", date=date.today().isoformat()))
                if behaviour == "429":
                    raise cls.Stop("LinkedIn answered 429 (too many requests)")
                if behaviour == "signed_out":
                    raise InvalidCookieException("no session")
                if behaviour == "structure":
                    raise PageStructureError("no results list")
        return Fake
    f = Notes()
    jobs = [j for pg in boards.crawl_linkedin_lijs(f, boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), cls=fake(""))
            for j in pg.jobs]
    assert [j["url"] for j in jobs] == ["https://www.linkedin.com/jobs/view/4200000000", "https://www.linkedin.com/jobs/view/4200000001"]
    assert jobs[0]["employer"] == "Exemplia" and jobs[0]["description"] and jobs[0]["date"] is not None
    jobs = [j for pg in boards.crawl_linkedin_lijs(f, boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), cls=fake("429")) for j in pg.jobs]
    assert len(jobs) == 2 and any("never got around" in n for n in f.notes)  # what was read before the 429: kept
    with pytest.raises(Exception) as e:
        list(boards.crawl_linkedin_lijs(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), cls=fake("signed_out")))
    assert "not signed in to LinkedIn" in str(e.value)
    # the app's readers first (LinkedIn's new page, then its older layout); the package only when neither finds results
    def no_results(*a, **k):
        raise LookupError("no result block")
        yield
    monkeypatch.setattr(boards, "_linkedin_semantic", no_results)
    monkeypatch.setattr(boards, "_linkedin_own", lambda *a, **k: iter(()))
    monkeypatch.setattr(boards, "_lijs", lambda: fake(""))
    got = [j for pg in boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState()) for j in pg.jobs]
    assert len(got) == 2 and got[0]["provenance"] == "linkedin-jobs-scraper"
    monkeypatch.setattr(boards, "_lijs", lambda: None)  # not installed: said, nothing more
    assert list(boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState())) == []


NEW_SEARCH = """<html><head><meta charset="utf-8"></head><body><main><div id=list>{cards}</div>
<div id=panel></div></main><script>
const offers = {offers};
for (const e of document.querySelectorAll('[role=button][componentkey]')) e.addEventListener('click', () => {
  const o = offers[e.getAttribute('componentkey')];
  history.replaceState(null, '', location.pathname + '?currentJobId=' + o.id + '&keywords=x');
  document.getElementById('panel').innerText = 'À propos de l’offre d’emploi\\n' + o.desc + '\\nÀ propos de l’entreprise\\nAutre'; });
</script></body></html>"""
NEW_CARD = """<div role="button" tabindex="0" componentkey="{key}"><figure><img alt=""></figure><div>{title} (offre d’emploi vérifiée)</div>
<div>{title}</div><div>{company}</div><div>Paris (Hybride)</div><div>Publication il y a 5 heures</div><div>il y a 5 heures</div></div>"""


def test_linkedin_s_new_search_page_is_read_by_clicking_each_result_the_last_24_hours_only(monkeypatch):
    """LinkedIn's new search page (9 Dec 2026, '/jobs/search-results/', the user's account in French): no link per offer,
    its id shows once its block is clicked, its description in the panel beside. The place is in the search's words, the
    last 24 hours always (the user's choice); the account menu (a block with a name) is never taken for an offer."""
    pytest.importorskip("playwright.sync_api")
    import json as _json
    offers = {"k1": {"id": "4500405709", "desc": "Industrialiser des modèles PyTorch."},
              "k2": {"id": "4500476625", "desc": "Alassio recherche son AI Engineer."},
              "k3": {"id": "4500000003", "desc": "Vente."}}
    asked = []

    def pages(path):
        asked.append(path)
        cards = '<div role="button" componentkey="me" aria-label="Moi : X"><figure></figure><div>a</div><div>b</div><div>c</div></div>'
        cards += "".join(NEW_CARD.format(key=k, title=t, company=c) for k, t, c in
                         (("k1", "Machine Learning Engineer – H/F", "STORM GROUP"), ("k2", "AI Engineer", "Alassio"),
                          ("k3", "Commercial grands comptes", "Vendo")))  # an unwanted title: never clicked
        return NEW_SEARCH.replace("{cards}", cards).replace("{offers}", _json.dumps(offers))
    srv = _site(pages)
    monkeypatch.setattr(boards, "LI_BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(boards, "LI_PAUSE", 0.1)
    monkeypatch.setattr(boards, "LI_CLICK", 0.1)
    monkeypatch.setattr(boards, "LI_KEYWORDS", 1)
    monkeypatch.setattr(boards, "LI_ALL_KEYWORDS", 1)

    def open_page(pw):
        br = pw.chromium.launch()
        return br, br.new_page()
    try:
        jobs = [j for pg in boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(date_preset="Last 30 days"), set(),
                                                          ScanState(), open_page=open_page) for j in pg.jobs]
    finally:
        srv.shutdown()
    assert [(j["title"], j["employer"], j["url"].rsplit("/", 1)[-1]) for j in jobs] == [
        ("Machine Learning Engineer – H/F", "STORM GROUP", "4500405709"), ("AI Engineer", "Alassio", "4500476625")]
    assert jobs[0]["description"] == "Industrialiser des modèles PyTorch." and jobs[0]["location"] == "Paris (Hybride)"
    assert jobs[0]["date"] is not None
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(asked[0]).query)
    assert urlparse(asked[0]).path == "/jobs/search-results/" and q["f_TPR"] == ["r86400"]  # 24 h, even for a 30-day scan
    assert len(asked) == 1  # fewer than 20 results: the last page, no page 2 asked
    assert q["keywords"] == ["machine learning in France"]
    # the next scan: both blocks known (their ids remembered, the offers still kept): none clicked again
    clicked = []
    monkeypatch.setattr(boards, "_PANEL_JS", "k => { window.__clicked = (window.__clicked || 0) + 1; return null; }")
    srv = _site(pages)
    monkeypatch.setattr(boards, "LI_BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    f = Notes()
    try:
        known = {f"{boards.LI_BASE}/jobs/view/{j['url'].rsplit('/', 1)[-1]}" for j in jobs}
        again = [j for pg in boards._linkedin_semantic(f, boards.LI_ACCOUNT_URL, CFG(), known, ScanState(),
                                                       open_page=open_page) for j in pg.jobs]
    finally:
        srv.shutdown()
    assert again == [] and any("2 already known, 0 clicked" in n for n in f.notes), f.notes
    assert set(boards.load_cards()) == {boards.card_key([f"{t} (offre d’emploi vérifiée)", t, c, "Paris (Hybride)"]) for t, c in
                                        (("Machine Learning Engineer – H/F", "STORM GROUP"), ("AI Engineer", "Alassio"))}
    assert clicked == []


def test_linkedin_s_reader_goes_on_in_a_fresh_tab_when_its_tab_crashes(monkeypatch):
    """The live run of 10 Dec 2026 stopped after 154 offers on 'Page.evaluate: Target crashed': the offers read before the
    crash are kept, a fresh tab reads the same page again, the results already read are not clicked again."""
    pytest.importorskip("playwright.sync_api")
    import json as _json
    offers = {"k1": {"id": "4500405709", "desc": "Industrialiser des modèles PyTorch."},
              "k2": {"id": "4500476625", "desc": "Alassio recherche son AI Engineer."}}

    def pages(path):
        cards = "".join(NEW_CARD.format(key=k, title=t, company=c) for k, t, c in
                        (("k1", "Machine Learning Engineer – H/F", "STORM GROUP"), ("k2", "AI Engineer", "Alassio")))
        return NEW_SEARCH.replace("{cards}", cards).replace("{offers}", _json.dumps(offers))
    srv = _site(pages)
    monkeypatch.setattr(boards, "LI_BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    for k, v in (("LI_PAUSE", 0.1), ("LI_CLICK", 0.1), ("LI_ALL_KEYWORDS", 1)):
        monkeypatch.setattr(boards, k, v)
    reads, opened = [0], []

    class Crashy:  # the tab dies at its second read
        def __init__(self, p):
            self.p = p

        def __getattr__(self, a):
            return getattr(self.p, a)

        def evaluate(self, js, *a):
            if js == boards._READ_JS:
                reads[0] += 1
                if reads[0] == 2:
                    raise Exception("Page.evaluate: Target crashed")
            return self.p.evaluate(js, *a)

    def open_page(pw):
        br = pw.chromium.launch()
        opened.append(br)
        return br, Crashy(br.new_page())
    f = Notes()
    try:
        jobs = [j for pg in boards._linkedin_semantic(f, boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), open_page=open_page)
                for j in pg.jobs]
    finally:
        srv.shutdown()
    assert [j["url"].rsplit("/", 1)[-1] for j in jobs] == ["4500405709", "4500476625"]
    assert len(opened) == 2 and any("a fresh one reads the same page again" in n for n in f.notes), f.notes
    assert any("1 already known, 2 clicked" in n for n in f.notes), f.notes  # the first offer not clicked again
    # a crash again and again: the reading stops (LI_CRASHES), it never loops
    monkeypatch.setattr(boards, "LI_CRASHES", 0)
    reads[0], opened[:] = 1, []
    srv = _site(pages)
    monkeypatch.setattr(boards, "LI_BASE", f"http://127.0.0.1:{srv.server_address[1]}")
    boards.save_cards({})
    try:
        with pytest.raises(Exception, match="Target crashed"):
            list(boards._linkedin_semantic(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState(), open_page=open_page))
    finally:
        srv.shutdown()


def test_a_blocked_company_s_offers_are_searched_on_indeed_by_its_name_and_only_its_own_are_kept(monkeypatch):
    """11 Dec 2026: 22 Workday sites refused the app (Workday's challenge to Python clients), and Inetum, Equans, Acensi
    (403/406 anti-bot pages): never got around. Each company's offers are searched on Indeed, ONE search with its name and
    every keyword ('company:"Airbus" (...)': 41 Airbus offers live); another company's offer is never taken for its."""
    pytest.importorskip("jobspy")
    from jobfinder import crawler
    from jobfinder.web import AccessError, RobotsRefused
    assert boards.company_name("https://ag.wd3.myworkdayjobs.com/Airbus") == "Airbus"
    assert boards.company_name("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite") == "NVIDIA"
    assert boards.company_name("https://murex.wd3.myworkdayjobs.com/MurexCareerPage1") == "Murex"
    assert boards.company_name("https://arianegroup.wd3.myworkdayjobs.com/fr-FR/EXTERNALALL") == "ArianeGroup"
    assert boards.company_name("https://www.inetum.com/fr/accueil/carrieres/jobs.html") == "Inetum"
    assert boards.company_name("https://www.welcometothejungle.com/en/companies/dxo/jobs") == "DXO"
    assert boards.company_name("https://www.glassdoor.fr/Emploi/stage-ia.htm") == ""  # a job board's search: no company
    assert boards.same_employer("AIRBUS PROTECT", "Airbus") and boards.same_employer("Groupe OPEN", "Groupe Open")
    assert boards.same_employer("NEOSOFT", "Neo-Soft") and not boards.same_employer("OpenClassrooms", "Groupe Open")
    asked = []

    def run(site, term, cfg, n):
        asked.append((site, term, n))
        posts = [_post(1, "AI Platform Engineer H/F", "indeed"), _post(2, "Data Scientist", "indeed"),
                 _post(3, "Ingénieur IA Agentique", "indeed")]
        posts[0].company, posts[1].company, posts[2].company = "Airbus", "Capgemini", "AIRBUS PROTECT"
        return FakeScraper(), posts
    monkeypatch.setattr(boards, "_jobspy", run)
    monkeypatch.setattr(boards, "INDEED_PAUSE", 0)
    monkeypatch.setitem(boards._INDEED_REST, "until", 0.0)

    def blocked(f, url, cfg, known, st):
        raise AccessError("access_restricted: HTTP 429 - Workday's anti-bot protection refused every request")
        yield
    monkeypatch.setattr(crawler, "_crawl_source", blocked)
    f, st = Notes(), ScanState()
    jobs = [j for pg in crawler.crawl_source(f, "https://ag.wd3.myworkdayjobs.com/Airbus", CFG(), set(), st) for j in pg.jobs]
    assert [j["title"] for j in jobs] == ["AI Platform Engineer H/F", "Ingénieur IA Agentique"]  # Capgemini's left out
    assert asked == [("indeed", 'company:"Airbus" ("machine learning" OR "computer vision" OR "data scientist")', 150)]
    assert st.platform.startswith("indeed (site blocked") and jobs[0]["provenance"] == "indeed-company"
    # Indeed has none of its offers: the website stays blocked, with its own reason
    monkeypatch.setattr(boards, "_jobspy", lambda *a: (FakeScraper(), []))
    with pytest.raises(AccessError, match="Workday"):
        list(crawler.crawl_source(Notes(), "https://ag.wd3.myworkdayjobs.com/Airbus", CFG(), set(), ScanState()))
    # Indeed refuses: no other company is searched there for a while (never got around)
    monkeypatch.setattr(boards, "_jobspy", lambda *a: (FakeScraper(error="HTTP 429 Too Many Requests"), []))
    with pytest.raises(AccessError):
        list(crawler.crawl_source(Notes(), "https://www.inetum.com/fr/carrieres", CFG(), set(), ScanState()))
    monkeypatch.setattr(boards, "_jobspy", run)
    f = Notes()
    with pytest.raises(AccessError):
        list(crawler.crawl_source(f, "https://ag.wd3.myworkdayjobs.com/Airbus", CFG(), set(), ScanState()))
    assert any("not asked again" in n for n in f.notes)
    # never for a job board's own search, nor when the boards' search is off, nor for robots.txt
    monkeypatch.setitem(boards._INDEED_REST, "until", 0.0)
    asked.clear()
    for url, cfg in (("https://www.glassdoor.fr/Emploi/stage-ia.htm", CFG()), ("https://ag.wd3.myworkdayjobs.com/Airbus", CFG(jobspy=False))):
        with pytest.raises(AccessError):
            list(crawler.crawl_source(Notes(), url, cfg, set(), ScanState()))

    def robots(f, url, cfg, known, st):
        raise RobotsRefused("robots.txt closes it")
        yield
    monkeypatch.setattr(crawler, "_crawl_source", robots)
    with pytest.raises(RobotsRefused):
        list(crawler.crawl_source(Notes(), "https://ag.wd3.myworkdayjobs.com/Airbus", CFG(), set(), ScanState()))
    assert asked == []


def test_a_blocked_company_s_real_job_platform_is_found_from_where_its_indeed_offers_send_applicants(monkeypatch):
    """11 Dec 2026: Inetum's site answers 406, but its 30 offers on Indeed all send applicants to SmartRecruiters 'Inetum2'
    (the app had looked for 'inetum'): that board is read whole, and remembered (st.board) for the next scans. Workday
    links are never followed (it refuses Python clients everywhere); a one-off link (1 Airbus offer of 30) is no board."""
    pytest.importorskip("jobspy")
    from jobfinder import crawler
    from jobfinder.adapters import Page, _raw
    from jobfinder.web import AccessError
    sr = "https://jobs.smartrecruiters.com/Inetum2/7440001662604{}-data-scientist"
    jobs = [{"apply_url": sr.format(i)} for i in range(5)] + [{"apply_url": "https://www.inetum.com/fr/jobs/1"}]
    assert crawler.board_of_offers(jobs, "https://www.inetum.com/fr/accueil/carrieres/jobs.html") == ("smartrecruiters", "Inetum2")
    wd = [{"apply_url": f"https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/Paris/AI_{i}"} for i in range(29)]
    assert crawler.board_of_offers(wd + [{"apply_url": "https://airbus-flight-academy-europe.talentview.io/jobs/1"}],
                                   "https://ag.wd3.myworkdayjobs.com/Airbus") is None
    assert crawler.board_of_offers([{"apply_url": sr.format(1)}], "https://www.inetum.com/") is None  # one link: no board

    def run(site, term, cfg, n):
        posts = [_post(i, f"Data Scientist {i}", "indeed") for i in range(3)]
        for i, p in enumerate(posts):
            p.company, p.job_url_direct = "Inetum", sr.format(i)
        return FakeScraper(), posts
    monkeypatch.setattr(boards, "_jobspy", run)
    monkeypatch.setattr(boards, "INDEED_PAUSE", 0)
    monkeypatch.setitem(boards._INDEED_REST, "until", 0.0)

    def blocked(f, url, cfg, known, st):
        raise AccessError("access_restricted: HTTP 406 / anti-bot page")
        yield
    read = []

    def smartrecruiters(f, arg, cfg, known, st):
        read.append(arg)
        yield Page("api", "https://api.smartrecruiters.com", [_raw(f"Offer {i}", f"https://jobs.smartrecruiters.com/Inetum2/{i}")
                                                              for i in range(12)], ordered=False)
    monkeypatch.setattr(crawler, "_crawl_source", blocked)
    monkeypatch.setitem(crawler.ADAPTERS, "smartrecruiters", smartrecruiters)
    f, st = Notes(), ScanState()
    got = [j for pg in crawler.crawl_source(f, "https://www.inetum.com/fr/accueil/carrieres/jobs.html", CFG(), set(), st)
           for j in pg.jobs]
    assert read == ["Inetum2"] and len(got) == 12 and all("smartrecruiters" in j["url"] for j in got)  # the whole board
    assert st.board == ("smartrecruiters", "Inetum2") and "found from its offers on Indeed" in st.platform
    # the board gives nothing: the offers found on Indeed are kept
    monkeypatch.setitem(crawler.ADAPTERS, "smartrecruiters", lambda *a: iter(()))
    st = ScanState()
    got = [j for pg in crawler.crawl_source(Notes(), "https://www.inetum.com/fr/carrieres", CFG(), set(), st) for j in pg.jobs]
    assert len(got) == 3 and st.board is None and st.platform.startswith("indeed (site blocked")


def test_a_company_not_found_on_indeed_by_its_full_name_is_searched_once_more_by_its_own_words(monkeypatch):
    """18 Dec 2026: Sii's site refuses the app (403); on Indeed 'Sii Group' gives 0 offers, 'Sii' gives 8 (Indeed writes the
    employer 'SII'). The full name first (a short name alone, 'Open', would bring many other companies); found: no second
    search."""
    pytest.importorskip("jobspy")
    assert boards.core_name("Sii Group") == "Sii" and boards.core_name("Groupe Open") == "Open"
    assert boards.core_name("Airbus") == "" and boards.core_name("Groupe") == ""
    asked = []

    def run(site, term, cfg, n):
        asked.append(term.split(" (")[0])
        if term.startswith('company:"Sii"'):
            p = _post(1, "Ingénieur IA Python LLM RAG (F/H)", "indeed")
            p.company = "SII"
            return FakeScraper(), [p]
        return FakeScraper(), []
    monkeypatch.setattr(boards, "_jobspy", run)
    monkeypatch.setattr(boards, "INDEED_PAUSE", 0)
    monkeypatch.setitem(boards._INDEED_REST, "until", 0.0)
    jobs = [j for pg in boards.crawl_company_on_indeed(Notes(), "https://sii-group.com/en-FR/join-us", "Sii Group", CFG(),
                                                         set(), ScanState()) for j in pg.jobs]
    assert asked == ['company:"Sii Group"', 'company:"Sii"'] and [j["title"] for j in jobs] == ["Ingénieur IA Python LLM RAG (F/H)"]
    asked.clear()
    list(boards.crawl_company_on_indeed(Notes(), "https://ag.wd3.myworkdayjobs.com/Airbus", "Airbus", CFG(), set(), ScanState()))
    assert asked == ['company:"Airbus"']  # no shorter name: one search


def test_a_blocked_company_indeed_answered_for_is_reported_as_checked_there_not_as_never_searched(monkeypatch):
    """16 Dec 2026: 13 Workday companies were 'Blocked' with 0 offers. Their offers WERE searched on Indeed, which answered:
    none new for the profile in the 'Last 24 hours' range. The website stays blocked, with what Indeed answered in its
    reason, and the report puts it apart ('Blocked, checked on Indeed', nothing to do); Indeed refusing is not 'checked'."""
    pytest.importorskip("jobspy")
    from types import SimpleNamespace as S
    from jobfinder import crawler
    from jobfinder.scan import PROBLEM_ORDER, site_problem
    from jobfinder.web import AccessError
    monkeypatch.setattr(boards, "INDEED_PAUSE", 0)
    monkeypatch.setitem(boards._INDEED_REST, "until", 0.0)

    def blocked(f, url, cfg, known, st):
        raise AccessError("access_restricted: HTTP 429 - Workday's anti-bot protection refused every request")
        yield
    monkeypatch.setattr(crawler, "_crawl_source", blocked)
    monkeypatch.setattr(boards, "_jobspy", lambda *a: (FakeScraper(), []))
    with pytest.raises(AccessError) as e:
        list(crawler.crawl_source(Notes(), "https://ag.wd3.myworkdayjobs.com/Airbus", CFG(date_preset="Last 24 hours"), set(),
                                  ScanState()))
    why = str(e.value)
    assert why.startswith("access_restricted: HTTP 429 - Workday") and why.endswith(
        "its offers searched on Indeed instead: none for your keywords (last 24 hours)")
    p = site_problem(S(status="blocked", outcome="", last_error=why, health=""))
    assert p[0] == "Blocked, checked on Indeed" and p[2].startswith("Nothing to do")
    assert PROBLEM_ORDER.index("Blocked, checked on Indeed") > PROBLEM_ORDER.index("Possibly incomplete")  # amber, not red
    # its offers on Indeed were all found before (an earlier scan): said so
    p1 = _post(1, "Machine Learning Engineer", "indeed")
    p1.company = "Airbus"
    monkeypatch.setattr(boards, "_jobspy", lambda *a: (FakeScraper(), [p1]))
    st = ScanState()
    assert list(boards.crawl_company_on_indeed(Notes(), "https://ag.wd3.myworkdayjobs.com/Airbus", "Airbus", CFG(),
                                               {boards.normalize_url(p1.job_url)}, st)) == []
    assert st.indeed_checked == "its offers searched on Indeed instead: 1 already found, none new for your keywords"
    # Indeed refused the search: not checked, a plain 'Blocked'
    monkeypatch.setattr(boards, "_jobspy", lambda *a: (FakeScraper(error="HTTP 429 Too Many Requests"), []))
    with pytest.raises(AccessError) as e:
        list(crawler.crawl_source(Notes(), "https://murex.wd3.myworkdayjobs.com/MurexCareerPage1", CFG(), set(), ScanState()))
    assert "Indeed" not in str(e.value)
    assert site_problem(S(status="blocked", outcome="", last_error=str(e.value), health=""))[0] == "Blocked"
