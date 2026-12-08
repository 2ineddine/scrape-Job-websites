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
    pages = list(boards.crawl_jobspy(f, boards.JOBSPY_URL, CFG(), set(), st, run=run))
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
        list(boards.crawl_jobspy(Notes(), boards.JOBSPY_URL, CFG(), set(), ScanState(),
                                 run=lambda site, term, cfg, n: (FakeScraper(error="response status code 403"), [])))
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
    # a page the package does not understand: the app's own reader takes over (here: nothing read by it yet)
    monkeypatch.setattr(boards, "_lijs", lambda: fake("structure"))
    calls = []
    monkeypatch.setattr(boards, "_linkedin_own", lambda *a, **k: calls.append(1) or iter(()))

    got = list(boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState()))
    assert got and not calls  # it read 2 offers before failing: kept, no takeover
    monkeypatch.setattr(boards, "_lijs", lambda: None)  # not installed
    list(boards.crawl_linkedin_account(Notes(), boards.LI_ACCOUNT_URL, CFG(), set(), ScanState()))
    assert calls == [1]
