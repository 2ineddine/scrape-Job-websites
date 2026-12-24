"""The AI analyses each website's offers while the next websites are read, and no offer is lost on the way: a failed
reading is tried again, the offers wait when every model is at its limit, and a small model's reading is read again by a
better one (jobfinder/scan.py run_scan, jobfinder/analysis.py _pipeline)."""
import threading
import time
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import analysis, llm, scan, store
from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config

TEXT = ("Vous concevrez des modèles de vision par ordinateur pour la robotique, en Python et PyTorch, à Paris, France. " * 12)


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    store.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    for mod in (analysis, scan):
        monkeypatch.setattr(mod, "SessionLocal", Session)
    monkeypatch.setattr(llm, "_LAST", threading.local())
    return Session


def _job(i, title="Ingénieur Vision", status="candidate", source=None, employer=None):
    return store.Job(uid=f"j{i}-{source}", title=title, url=f"https://a{source}.fr/{i}", status=status, description=TEXT,
                     pub_date=datetime.utcnow(), date_conf=0.95, date_source="json-ld", source_id=source,
                     employer=employer or f"Employer {i}", location_original="Paris, France", location_verified=True,
                     france_eligible=True)


def _answer(schema, score=80):
    return schema(is_relevant=score >= 60, relevance_score=score, analysis_confidence=0.9, france_eligible=True,
                  location_evidence="Paris, France")


def _run(Session, n, fake):
    with Session() as s:
        for i in range(n):
            s.add(_job(i))
        s.commit()
    prog = scan.Progress()
    analysis._pipeline(run_config(CONFIG_DEFAULT), PROFILE_DEFAULT, {}, prog, rend=None)
    with Session() as s:
        return prog, {j.uid: j for j in s.query(store.Job)}


def test_the_ai_reads_a_website_s_offers_while_the_next_websites_are_read(db, monkeypatch):
    """Website A is read in 0.1 s, website B in 1.5 s: A's offers are analysed before B is finished. A business title is
    filtered out without an AI call, and the same offer on two websites is shown once."""
    with db() as s:
        for k in range(3):
            s.add(store.Source(url=f"https://site{k}.fr/careers", label=f"Site {k}"))
        s.commit()
        ids = [x.id for x in s.query(store.Source)]
    ended, asked = {}, []

    def fake_source(sid, cfg, fetcher, prog, t0):
        time.sleep({ids[0]: 0.1, ids[1]: 1.5, ids[2]: 0.2}[sid])
        with db() as s:
            s.add(_job(1, status="new", source=sid, employer="Exemplia" if sid != ids[1] else None,
                       title="Ingénieur Vision" if sid != ids[1] else "Ingénieur Audio"))
            s.add(_job(2, "Commercial grands comptes", status="new", source=sid))
            s.commit()
        ended[sid] = time.time()

    def fake_ai(user, schema, cfg, s, keys=None, system=None):
        asked.append((time.time(), user))
        return _answer(schema)

    monkeypatch.setattr(scan, "scan_source", fake_source)
    for name in ("lock_scan", "unlock_scan"):
        monkeypatch.setattr(scan, name, lambda: None)
    monkeypatch.setattr(scan, "keep_recent_offers", lambda s: 0)
    monkeypatch.setattr(analysis, "call_json", fake_ai)
    prog = scan.Progress()
    cfg = {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}
    scan.run_scan(ids, cfg, PROFILE_DEFAULT, prog,
                  lambda pr, feed: analysis._pipeline(run_config(cfg), PROFILE_DEFAULT, {}, pr, None, feed))
    assert asked and asked[0][0] < ended[ids[1]]  # the AI started before the slow website was read
    assert not any("Commercial" in u for _, u in asked)
    with db() as s:
        jobs = s.query(store.Job).all()
        vision = [j for j in jobs if j.title == "Ingénieur Vision"]
        assert sorted(j.status for j in vision) == ["excluded", "relevant"]  # the copy on the second website: merged
        assert any((j.reason or "").startswith("duplicate") for j in vision)
        assert [j.status for j in jobs if j.title == "Ingénieur Audio"] == ["relevant"]
    d = prog.snap()[0]
    assert d["ai_done"] == d["ai_total"] and not d["running"]


def test_a_failed_reading_is_read_again_after_the_others(db, monkeypatch):
    failed = []

    def fake(user, schema, cfg, s, keys=None, system=None):
        if not failed:
            failed.append(1)
            raise llm.MalformedOutput("not JSON")
        return _answer(schema)

    monkeypatch.setattr(analysis, "call_json", fake)
    prog, jobs = _run(db, 3, fake)
    assert all(j.relevance_score is not None for j in jobs.values())
    d = prog.snap()[0]
    assert d["ai_done"] == d["ai_total"] == 3


def test_when_every_model_is_at_its_limit_the_offers_wait_instead_of_being_lost(db, monkeypatch):
    refusals = []

    def fake(user, schema, cfg, s, keys=None, system=None):
        if len(refusals) < 2:
            refusals.append(time.time())
            e = llm.QuotaExhausted("All models have reached their limit")
            e.wait = 0.5
            raise e
        return _answer(schema)

    monkeypatch.setattr(analysis, "call_json", fake)
    prog, jobs = _run(db, 4, fake)
    assert all(j.status == "relevant" for j in jobs.values())
    assert "stopped" not in prog.snap()[0]["ai_msg"]


def test_a_long_quota_out_stops_the_analysis_with_a_message(db, monkeypatch):
    def fake(user, schema, cfg, s, keys=None, system=None):
        e = llm.QuotaExhausted("All models have reached their limit: free again in about 300 min")
        e.wait = 18000
        raise e

    monkeypatch.setattr(analysis, "call_json", fake)
    prog, jobs = _run(db, 3, fake)
    assert "stopped" in prog.snap()[0]["ai_msg"]
    assert all(j.relevance_score is None for j in jobs.values())  # left 'Not analysed', not excluded


def test_a_small_model_s_reading_is_read_again_by_a_better_model(db, monkeypatch):
    weak, strong = ("groq", "openai/gpt-oss-20b", "groq"), ("gemini", "gemini-3.6-flash", "gemini")

    def fake(user, schema, cfg, s, keys=None, system=None):
        better = cfg.get("_max_level")
        llm._LAST.step = strong if better else weak
        return _answer(schema, 85 if better else 30)

    monkeypatch.setattr(analysis, "call_json", fake)
    prog, jobs = _run(db, 2, fake)
    for j in jobs.values():
        assert j.status == "relevant" and j.extra["ai_model"] == "gemini / gemini-3.6-flash"
        assert j.extra["first_reading"] == "groq / openai/gpt-oss-20b: 30"


def test_the_feed_hands_each_offer_over_once_and_the_best_first(db):
    feed = scan.Feed()
    with db() as s:
        a, b = _job(1), _job(2, title="Technicien support")
        a.extra, b.extra = {"title_info": {"verdict": "pass"}}, {"title_info": {"verdict": "maybe"}}
        s.add_all([a, b])
        s.commit()
        assert feed.put([b, a]) == 2 and feed.put([a]) == 0  # pending: not twice
        assert feed.get() == (0, a.id) and feed.get() == (0, b.id) and feed.get() is None
        feed.again(a.id, scan.Feed.AGAIN)
        feed.done(b.id)
        assert feed.put([b]) == 1  # done: may be handed over again
        assert feed.get() == (0, b.id) and feed.get() == (1, a.id)


def _read_pages(db, monkeypatch, pages, website_sort=False):
    """scan_source over a fake reader yielding these pages (lists of publication dates): -> the pages it asked for."""
    from jobfinder.adapters import Page, _raw, make_gate
    with db() as s:
        src = store.Source(url=f"https://s{time.time_ns()}.fr/offres", label="S")
        s.add(src)
        s.commit()
        sid = src.id
    asked = []

    def fake_crawl(f, url, cfg, known, st):
        for k, dates in enumerate(pages):
            asked.append(k)
            yield Page(f"p{k}", url, [_raw(f"Ingénieur vision {k}-{i}", f"{url}/o/{k}-{i}", date=d, date_conf=0.9,
                                          date_source="json-ld", date_text=d.isoformat(), description=TEXT, location="Paris")
                                     for i, d in enumerate(dates)], sorted=website_sort)
    monkeypatch.setattr(scan, "crawl_source", fake_crawl)
    cfg = run_config({**CONFIG_DEFAULT, "date_preset": "Last 7 days"})
    cfg["_gate"] = make_gate(cfg)
    scan.scan_source(sid, cfg, None, scan.Progress(), time.time())
    return asked


def test_a_list_is_left_at_its_old_pages_only_when_its_dates_prove_it_newest_first(db, monkeypatch):
    from datetime import timedelta
    new, old = datetime.utcnow() - timedelta(hours=5), datetime.utcnow() - timedelta(days=40)
    # newest first: two pages of old offers end the list (the fourth page is never asked for)
    assert _read_pages(db, monkeypatch, [[new, new, new], [old, old], [old], [new]]) == [0, 1, 2]
    # Choisir le service public: old and new offers mixed on every page; two pages of old ones prove nothing
    assert _read_pages(db, monkeypatch, [[new, old, new, old, new], [old, old], [old], [new]]) == [0, 1, 2, 3]
    from jobfinder.adapters import date_order
    assert date_order([new, new]) is None and date_order([new, old, old]) is True and date_order([old, new, old, new]) is False
    assert date_order([old, new, new, new]) is True  # an old offer pinned at the top
    days = lambda *ds: [datetime(2026, 11, d) for d in ds]  # Randstad Digital's first ten offers, 'sorted by date'
    assert date_order(days(9, 10, 10, 10, 9, 9, 6, 9, 3, 1)) is False


def test_a_website_sort_is_trusted_only_once_it_holds_across_pages(db, monkeypatch):
    from datetime import timedelta
    new, old = datetime.utcnow() - timedelta(hours=5), datetime.utcnow() - timedelta(days=40)
    # sorted by the website: the first old offer ends the list, once the order held from one page to the next
    assert _read_pages(db, monkeypatch, [[new, new, old], [old, old], [new]], website_sort=True) == [0, 1]
    # Randstad Digital: each page sorted by itself, the next page starts with new offers again: every page is read
    assert _read_pages(db, monkeypatch, [[new, new, old], [new, new, old], [new]], website_sort=True) == [0, 1, 2]


def test_websites_that_did_not_work_are_explained():
    from types import SimpleNamespace as S
    from jobfinder.scan import PROBLEM_ORDER, site_problem
    site = lambda **k: S(**{"status": "completed", "outcome": "offers_found", "last_error": "", "health": "", **k})
    p = site_problem(site(status="blocked", last_error="access_restricted: HTTP 403 / anti-bot page - inspect manually"))
    assert p[0] == "Blocked" and p[1].startswith("HTTP 403") and "open job platform" in p[2]
    p = site_problem(site(status="blocked", last_error="access_restricted: disallowed by robots.txt"), respect_robots=True)
    assert "switch 'Respect robots.txt' off" in p[2]
    p = site_problem(site(status="failed", last_error="HTTP 404; possible new address: https://lisn.fr/nous-rejoindre"))
    assert p[0] == "Page not found" and p[2] == "Replace the address with https://lisn.fr/nous-rejoindre"
    assert site_problem(site(status="failed", last_error="source_unreachable: ConnectTimeout"))[0] == "Not reachable"
    assert site_problem(site(status="failed", last_error="talentview reader: HTTP 503"))[0] == "Website error"
    assert site_problem(site(status="partially_completed", last_error="time limit for this website reached"))[0] == "Partly read"
    assert site_problem(site(outcome="no_offers_detected"))[0] == "No offer found"
    assert site_problem(site(outcome="partial", last_error="the website announces 707 offers, 85 were read"))[0] == "Possibly incomplete"
    assert site_problem(site(health="2 offers on its lists, 55 on 2026-11-11: the website may have changed"))[0] == \
        "Changed since the last scan"
    p = site_problem(site(last_error="page moved: read at https://lisn.fr/nous-rejoindre (update this website's address)"))
    assert p[0] == "Address moved" and "https://lisn.fr/nous-rejoindre" in p[2]
    assert site_problem(site(status="not_started"))[0] == "Not reached" and site_problem(site(status="not_started"), False) is None
    assert site_problem(site()) is None and site_problem(site(outcome="nothing_in_range")) is None  # read normally
    assert all(site_problem(site(status=x, last_error="HTTP 500"))[0] in PROBLEM_ORDER for x in ("blocked", "failed"))


def _resume_setup(db, monkeypatch, read):
    with db() as s:
        for k in range(3):
            s.add(store.Source(url=f"https://site{k}.fr/careers", label=f"Site {k}"))
        s.commit()
        ids = [x.id for x in s.query(store.Source)]

    def fake_source(sid, cfg, fetcher, prog, t0):  # what scan_source records: the website's offers, its end
        read.append(sid)
        with db() as s:
            s.add(_job(1, status="new", source=sid, employer=f"Employer {sid}"))
            src = s.get(store.Source, sid)
            src.status, src.last_scan = "completed", datetime.utcnow()
            s.commit()

    monkeypatch.setattr(scan, "scan_source", fake_source)
    for name in ("lock_scan", "unlock_scan"):
        monkeypatch.setattr(scan, name, lambda: None)
    monkeypatch.setattr(scan, "keep_recent_offers", lambda s: 0)
    monkeypatch.setattr(store, "scan_owner", lambda: None)  # no scan running anywhere
    return ids


def test_a_scan_stopped_when_the_ai_credits_ran_out_is_resumed_with_the_offers_left(db, monkeypatch):
    """Every website is read, but the AI credits run out: the scan is 'not finished', its offers wait. Resumed (credits
    added), no website is read again and only the offers not analysed are sent to the AI."""
    read, credits, asked = [], {"ok": False}, []

    def fake_ai(user, schema, cfg, s, keys=None, system=None):
        if not credits["ok"]:
            raise llm.BudgetExceeded("the credits of the API key are used up")
        asked.append(user)
        return _answer(schema)

    ids = _resume_setup(db, monkeypatch, read)
    monkeypatch.setattr(analysis, "call_json", fake_ai)
    cfg = {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}
    then = lambda pr, feed: analysis._pipeline(run_config(cfg), PROFILE_DEFAULT, {}, pr, None, feed)  # noqa: E731
    scan.run_scan(ids, cfg, PROFILE_DEFAULT, scan.Progress(), then)
    with db() as s:
        left = store.unfinished_scan(s)
        assert left and "credits" in left["why"] and left["todo"] == [] and left["done"] == 3 and left["pending"] == 3
        assert left["cfg"]["date_preset"] == "Last 7 days" and "_keys" not in left["cfg"]
    credits["ok"], read[:] = True, []
    prog = scan.Progress()
    scan.run_scan(left["todo"], cfg, PROFILE_DEFAULT, prog, then, resume=left)
    assert read == [] and len(asked) == 3  # no website read again, the 3 offers analysed
    with db() as s:
        assert store.unfinished_scan(s) is None and store.scan_record(s)["state"] == "finished"
        assert store.scan_record(s)["resumed"] == 1
        assert {j.status for j in s.query(store.Job)} <= {"relevant", "excluded"}
    d = prog.snap()[0]
    assert d["sources_done"] == d["sources_total"] == 3


def test_a_scan_cut_by_closing_the_app_reads_only_the_websites_not_read(db, monkeypatch):
    """The app was closed (or the computer turned off) during the scan: its record still says 'running' and its process
    is gone. The next launch offers to resume it: only the websites not read since it started are read."""
    read = []
    ids = _resume_setup(db, monkeypatch, read)
    monkeypatch.setattr(analysis, "call_json", lambda user, schema, cfg, s, keys=None, system=None: _answer(schema))
    cfg = {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}
    with db() as s:
        store.scan_started(s, ids, cfg, PROFILE_DEFAULT)
        src = s.get(store.Source, ids[0])  # the first website was read before the app was closed
        src.status, src.last_scan = "completed", datetime.utcnow()
        s.add(_job(1, status="candidate", source=ids[0], employer="Read before"))
        s.commit()
        left = store.unfinished_scan(s)
        assert left["why"] == "the app was closed during the scan"
        assert sorted(left["todo"]) == sorted(ids[1:]) and left["done"] == 1 and left["pending"] == 1
    then = lambda pr, feed: analysis._pipeline(run_config(cfg), PROFILE_DEFAULT, {}, pr, None, feed)  # noqa: E731
    scan.run_scan(left["todo"], cfg, PROFILE_DEFAULT, scan.Progress(), then, resume=left)
    assert sorted(read) == sorted(ids[1:])
    with db() as s:
        assert store.unfinished_scan(s) is None
        assert s.query(store.Job).filter(store.Job.relevance_score.is_(None),
                                         store.Job.status.in_(["candidate", "review"])).count() == 0


def test_start_again_clears_the_unfinished_scan_and_keeps_the_websites(db, monkeypatch):
    read = []
    ids = _resume_setup(db, monkeypatch, read)
    monkeypatch.setattr(store, "keep_recent_offers", lambda s: 0)
    with db() as s:
        store.scan_started(s, ids, CONFIG_DEFAULT, PROFILE_DEFAULT)
        s.add(_job(1, status="candidate", source=ids[0]))
        s.commit()
        assert store.unfinished_scan(s)
        store.restart_session(s)
        assert store.unfinished_scan(s) is None and s.query(store.Job).count() == 0
        assert s.query(store.Source).count() == 3


def test_a_big_website_s_offers_are_saved_in_batches_while_they_are_filtered(db):
    """17 Nov 2026: one save for Crédit Agricole's 1,365 offers held the database's single write lock for over a minute, and
    another website's save, waiting more than 30 s, failed with 'database is locked'. The filters save every batch."""
    from sqlalchemy import event
    with db() as s:
        s.add(store.Source(url="https://big.fr/jobs", label="Big"))
        s.commit()
        sid = s.query(store.Source).one().id
        for i in range(2 * scan.FILTER_BATCH + 30):
            s.add(_job(i, status="new", source=sid, employer="Big"))
        s.commit()
        saves = []
        event.listen(s, "after_commit", lambda sess: saves.append(1))
        scan.apply_filters(s, run_config({**CONFIG_DEFAULT, "date_preset": "Last 7 days"}), PROFILE_DEFAULT, merge=False)
        assert len(saves) >= 3  # after each batch of FILTER_BATCH offers, and at the end
        assert s.query(store.Job).filter(store.Job.status == "new").count() == 0


def test_a_website_s_second_try_that_fails_never_skips_the_end_of_the_scan(db, monkeypatch):
    """17 Nov 2026: a website's second try failed on 'database is locked' and that error skipped the end of the scan: the
    duplicates of every website were never merged, the offers still waiting never filtered, the notes never written."""
    import sqlite3
    with db() as s:
        for k in range(2):
            s.add(store.Source(url=f"https://site{k}.fr/careers", label=f"Site {k}"))
        s.commit()
        ids = [x.id for x in s.query(store.Source)]
    tries = []

    def fake_source(sid, cfg, fetcher, prog, t0):
        tries.append((sid, cfg["retries"]))
        if sid == ids[0] and cfg["retries"] == 0:  # its second try (calm: no retries)
            raise sqlite3.OperationalError("database is locked")
        with db() as s:  # both websites publish the same offer: merged only once every website is read
            s.add(_job(7, status="new", source=sid, employer="Same Company"))
            src = s.get(store.Source, sid)
            failed = sid == ids[0]
            src.status, src.last_scan = ("failed" if failed else "completed"), datetime.utcnow()
            src.last_error = "source_unreachable: ReadTimeout" if failed else ""
            s.commit()

    monkeypatch.setattr(scan, "scan_source", fake_source)
    monkeypatch.setattr(scan, "MERGE_EVERY", 10 ** 9)  # no merge while websites are read: only the closing one
    for name in ("lock_scan", "unlock_scan"):
        monkeypatch.setattr(scan, name, lambda: None)
    monkeypatch.setattr(scan, "keep_recent_offers", lambda s: 0)
    monkeypatch.setattr(store, "scan_owner", lambda: None)
    prog = scan.Progress()
    scan.run_scan(ids, {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}, PROFILE_DEFAULT, prog)
    log = "\n".join(prog.snap()[1])
    assert (ids[0], 0) in tries and "crashed on its second try" in log and "FATAL" not in log, log
    with db() as s:
        jobs = s.query(store.Job).all()
        assert len(jobs) == 2 and not [j for j in jobs if j.status == "new"]
        assert sum((j.reason or "").startswith("duplicate") for j in jobs) == 1  # the closing merge ran
        assert all(x.health is not None for x in s.query(store.Source))  # the closing notes were written


def test_workday_websites_are_read_one_at_a_time_beside_the_others(db, monkeypatch):
    """26 Nov 2026: Workday paces all its websites together; read four at a time, each had a quarter of that pace and
    stopped at its 20-minute limit half read (Sanofi). They are read one after another, in a lane of their own, while the
    other websites are read in parallel as before (a Workday site known by its address or by its platform found earlier)."""
    with db() as s:
        for k in range(3):
            s.add(store.Source(url=f"https://t{k}.wd3.myworkdayjobs.com/fr-FR/Careers", label=f"WD {k}"))
            s.add(store.Source(url=f"https://site{k}.fr/careers", label=f"Site {k}"))
        # a company's own page read through Workday at an earlier session: the websites are loaded again each session
        # (platform empty), the site memory remembers it
        s.add(store.Source(url="https://www.big.com/fr-fr/careers/jobsearch", label="Big", platform=""))
        s.add(store.SiteMemory(url="https://www.big.com/fr-fr/careers/jobsearch", last_platform="workday"))
        s.commit()
        wd = {x.id for x in s.query(store.Source) if "WD" in x.label or x.label == "Big"}
        ids = [x.id for x in s.query(store.Source)]
    lock, now, most, seen = threading.Lock(), {"wd": 0, "all": 0}, {"wd": 0, "all": 0}, []

    def fake_source(sid, cfg, fetcher, prog, t0):
        with lock:
            seen.append(sid)
            for k in ("wd", "all") if sid in wd else ("all",):
                now[k] += 1
                most[k] = max(most[k], now[k])
        time.sleep(0.15)
        with lock:
            for k in ("wd", "all") if sid in wd else ("all",):
                now[k] -= 1
        with db() as s:
            src = s.get(store.Source, sid)
            src.status, src.last_scan, src.platform = "completed", datetime.utcnow(), "workday" if sid in wd else "generic"
            s.commit()

    monkeypatch.setattr(scan, "scan_source", fake_source)
    for name in ("lock_scan", "unlock_scan"):
        monkeypatch.setattr(scan, name, lambda: None)
    monkeypatch.setattr(scan, "keep_recent_offers", lambda s: 0)
    monkeypatch.setattr(store, "scan_owner", lambda: None)
    with db() as s:
        assert scan.workday_sites(s, ids) == wd
    scan.run_scan(ids, {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}, PROFILE_DEFAULT, scan.Progress())
    assert sorted(seen) == sorted(ids) and most["wd"] == 1 and most["all"] >= 3
    with db() as s:  # remembered for the next session
        assert {m.url for m in s.query(store.SiteMemory) if m.last_platform == "workday"} == \
            {x.url for x in s.query(store.Source) if x.id in wd}


# ---------------------------------------------------------------------------------------------- memory: browsers in a scan
class _FakeBrowser:
    def __init__(self, log):
        self.log = log

    def new_context(self, **kw):
        class Ctx:
            def route(self, *a):
                pass

            def new_page(self):
                return object()
        return Ctx()

    def close(self):
        self.log.append("close")


def test_ai_browser_reader_waits_for_one_of_the_scans_browser_places(monkeypatch):
    """26 Nov 2026: the AI browser reader started its own browser beside the two the list rendering may hold; 4 websites in
    parallel took the isolated scan past 1.7 GB. It now waits for one of the same places (web.SCAN_BROWSERS)."""
    import contextlib
    import playwright.sync_api as pw_api
    from jobfinder import browser as B, crawler, web

    assert crawler._BROWSERS is web.SCAN_BROWSERS  # the list rendering and the AI reader share them
    launched = []

    class PW:
        class chromium:
            @staticmethod
            def launch():
                launched.append(time.time())
                raise RuntimeError("no real browser in this test")

    @contextlib.contextmanager
    def fake_sync_playwright():
        yield PW()

    monkeypatch.setattr(pw_api, "sync_playwright", fake_sync_playwright)
    monkeypatch.setattr(B, "SessionLocal", contextlib.nullcontext)
    st = type("St", (), {"platform": ""})()
    errors = []

    def read():
        try:
            list(B.crawl_ai(None, "https://example.com/jobs", {"max_details_per_source": 5}, set(), st))
        except RuntimeError as e:
            errors.append(str(e))

    web.SCAN_BROWSERS.acquire()
    web.SCAN_BROWSERS.acquire()  # both places taken by two list renderings
    t = threading.Thread(target=read)
    try:
        t.start()
        time.sleep(0.4)
        assert launched == []  # waits: no third browser
        web.SCAN_BROWSERS.release()
        t.join(5)
        assert len(launched) == 1 and errors == ["no real browser in this test"]
    finally:
        web.SCAN_BROWSERS.release()
        t.join(5)
    assert web.SCAN_BROWSERS.acquire(blocking=False) and web.SCAN_BROWSERS.acquire(blocking=False)  # its place is given back
    web.SCAN_BROWSERS.release()
    web.SCAN_BROWSERS.release()


def test_job_page_browser_is_started_afresh_after_its_page_quota(monkeypatch):
    """26 Nov 2026: the one browser kept for a whole scan's job pages grew from 230 to 500 MB in 35 minutes. It is now closed
    and started again every Renderer.RENEW_AFTER pages; every page is still read."""
    import playwright.sync_api as pw_api
    from jobfinder import browser as B

    log = []

    class PW:
        def __init__(self):
            self.chromium = self

        def launch(self):
            log.append("launch")
            return _FakeBrowser(log)

        def stop(self):
            log.append("stop")

    monkeypatch.setattr(pw_api, "sync_playwright", lambda: type("SP", (), {"start": lambda self: PW()})())
    monkeypatch.setattr(B, "_read_job", lambda pg, url, f, cfg: {"url": url})
    monkeypatch.setattr(B.Renderer, "RENEW_AFTER", 3)
    r = B.Renderer({}, None)
    got = [r.get(f"https://example.com/job/{i}") for i in range(7)]
    assert [g["url"] for g in got] == [f"https://example.com/job/{i}" for i in range(7)]
    assert log == ["launch", "close", "stop", "launch", "close", "stop", "launch"]  # pages 1-3, 4-6, then 7
    r.close()
    assert log[-2:] == ["close", "stop"]


def test_the_scan_keeps_the_job_platform_found_from_the_company_name_for_the_next_scans(db, monkeypatch):
    """27 Nov 2026: a website whose offers were found on a job platform guessed from its name (st.board): the platform is
    kept in the settings ('reader_hints') for the next scans; forgotten when the remembered one gave nothing."""
    from jobfinder.adapters import Page, _raw, make_gate
    from jobfinder.web import normalize_url
    with db() as s:
        src = store.Source(url="https://www.valtech.com/career/jobs", label="Valtech")
        s.add(src)
        s.commit()
        sid = src.id
    outcome = {"board": ("lever", "valtech"), "failed": False}

    def fake_crawl(f, url, cfg, known, st):
        st.board, st.board_failed = outcome["board"], outcome["failed"]
        yield Page("lever", url, [_raw("Data Scientist", f"{url}/1", description=TEXT, location="Paris")], ordered=False)
    monkeypatch.setattr(scan, "crawl_source", fake_crawl)
    cfg = run_config({**CONFIG_DEFAULT, "date_preset": "Last 7 days"})
    cfg["_gate"] = make_gate(cfg)
    scan.scan_source(sid, cfg, None, scan.Progress(), time.time())
    with db() as s:
        assert store.get_setting(s, "reader_hints", {}) == {normalize_url(src.url): ["lever", "valtech"]}
    outcome.update(board=None, failed=True)  # the remembered platform gave nothing, no other found
    scan.scan_source(sid, cfg, None, scan.Progress(), time.time())
    with db() as s:
        assert store.get_setting(s, "reader_hints", {}) == {}


def test_the_offers_the_user_applied_to_are_kept_with_their_title_company_and_date(monkeypatch, tmp_path):
    """The user's request (27 Nov 2026): a check to save the job they applied to. Its title, company, place and link are
    kept in their applications, never cleared with the session's offers; an application made elsewhere is added by hand."""
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"check_same_thread": False})
    store.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(store, "SessionLocal", Session)
    monkeypatch.setattr(store, "scan_running_elsewhere", lambda: False)
    with Session() as s:
        j = _job(1, title="Ingénieur IA", source=None, employer="Thales")
        s.add(j)
        s.commit()
        store.set_applied(s, j, True, "https://careers.thales.com/job/1")
        store.set_applied(s, j, True)  # ticked twice: one application
        a = s.query(store.Application).one()
        assert (a.title, a.employer, a.location, a.url, a.status) == ("Ingénieur IA", "Thales", "Paris, France",
                                                                    "https://careers.thales.com/job/1", "applied")
        assert set(store.applied_offers(s)) == {j.uid, "https://careers.thales.com/job/1"}
        store.add_application(s, "Data Scientist", "Doctolib", "https://jobs.lever.co/doctolib/1/", note="via a job board")
        assert s.query(store.Application).count() == 2 and "https://jobs.lever.co/doctolib/1" in store.applied_offers(s)
    assert store.wipe_session_data()  # a new session: the offers go, the applications stay
    with Session() as s:
        assert s.query(store.Job).count() == 0 and s.query(store.Application).count() == 2
        j = _job(1, title="Ingénieur IA", source=None, employer="Thales")  # read again by the next scan: still applied
        s.add(j)
        s.commit()
        assert j.uid in store.applied_offers(s)
        store.set_applied(s, j, False)  # unticked: removed
        assert [x.title for x in s.query(store.Application)] == ["Data Scientist"]


def test_the_slowest_websites_are_read_first_and_each_reading_is_timed_for_the_next_scan(db, monkeypatch):
    """28 Nov 2026 (the user: 'speed quick'): the reading ends when its last website ends. On 27 Nov, Hellowork's keyword
    searches and Novartis (17 min each) started late and ended the reading 17 min after the others. The websites slowest at
    their last reading are read first, the ones never timed next, the quick ones last; every reading is timed for the next
    scan."""
    with db() as s:
        for k in range(7):
            s.add(store.Source(url=f"https://site{k}.fr/careers", label=f"Site {k}"))
        for k, secs in ((3, 900), (4, 1000), (0, 5), (5, 6), (6, 8)):  # sites 1 and 2 never timed: as long as the middle one
            s.add(store.SiteMemory(url=f"https://site{k}.fr/careers", last_secs=secs))
        s.commit()
        ids = {x.url: x.id for x in s.query(store.Source)}
        assert scan.slowest_first(s, list(ids.values())) == [ids[f"https://site{k}.fr/careers"] for k in (4, 3, 1, 2, 6, 5, 0)]
        # 24 Dec 2026: a built-in keyword search never timed (fresh database) is read first, before the slowest website
        from jobfinder.config import HW_KEYWORDS_URL
        s.add(store.Source(url=HW_KEYWORDS_URL, label="Hellowork (your keywords)"))
        s.commit()
        hw = s.query(store.Source).filter_by(url=HW_KEYWORDS_URL).one().id
        assert scan.slowest_first(s, list(ids.values()) + [hw])[0] == hw
        s.add(store.SiteMemory(url=HW_KEYWORDS_URL, last_secs=950))  # timed once: its own time decides
        s.commit()
        assert scan.slowest_first(s, list(ids.values()) + [hw])[:2] == [ids["https://site4.fr/careers"], hw]
        s.query(store.Source).filter_by(id=hw).delete()
        s.query(store.SiteMemory).filter_by(url=HW_KEYWORDS_URL).delete()
        s.commit()
    seen = []

    def fake_source(sid, cfg, fetcher, prog, t0):
        seen.append(sid)
        time.sleep(0.05)
        with db() as s:
            src = s.get(store.Source, sid)
            src.status, src.last_scan, src.platform = "completed", datetime.utcnow(), "generic"
            s.commit()

    monkeypatch.setattr(scan, "scan_source", fake_source)
    for name in ("lock_scan", "unlock_scan"):
        monkeypatch.setattr(scan, name, lambda: None)
    monkeypatch.setattr(scan, "keep_recent_offers", lambda s: 0)
    monkeypatch.setattr(store, "scan_owner", lambda: None)
    scan.run_scan(list(ids.values()), {**CONFIG_DEFAULT, "date_preset": "Last 7 days", "parallel_sites": 1}, PROFILE_DEFAULT,
                  scan.Progress())
    assert seen[:2] == [ids["https://site4.fr/careers"], ids["https://site3.fr/careers"]] and seen[-1] == ids["https://site0.fr/careers"]
    with db() as s:  # every website timed: the next scan knows (a quick reading counts 1 s)
        assert {m.url: m.last_secs for m in s.query(store.SiteMemory)} == {u: 1 for u in ids}


def test_relevant_offers_are_matched_with_the_cv_while_the_next_websites_are_read(db, monkeypatch):
    """28 Nov 2026 (the user: 'speed quick'): on 27 Nov the CV matching ran 31 min after the whole analysis while the AI had
    been idle for most of the reading. A relevant offer whose reading is final is matched with the CV as soon as the
    analysis has nothing else to read; the end of the analysis matches only what is left, never twice."""
    with db() as s:
        s.add(store.CVDocument(name="cv", filename="cv.pdf", sha256="x", path="/tmp/cv.pdf", text="Python, vision", status="ok"))
        for i in range(3):
            s.add(_job(i))
        s.commit()
    matched, closed_at = [], {}

    def fake_match(ws, j, cfg, keys):
        matched.append((time.time(), j.id))
        j.match_score = 75
    monkeypatch.setattr(analysis, "call_json", lambda user, schema, cfg, s, keys=None, system=None: _answer(schema))
    monkeypatch.setattr(analysis, "match_job", fake_match)
    feed, prog = scan.Feed(), scan.Progress()
    with db() as s:
        feed.put(s.query(store.Job).all())

    def close_later():  # the websites are still being read for 1.5 s: the feed stays open
        time.sleep(1.5)
        closed_at["t"] = time.time()
        feed.close()
    threading.Thread(target=close_later, daemon=True).start()
    analysis._pipeline({**run_config(CONFIG_DEFAULT), "auto_models": False, "model": {"provider": "ollama", "name": "x"}},
                       PROFILE_DEFAULT, {}, prog, rend=None, feed=feed)
    assert len(matched) == 3 and len({jid for _, jid in matched}) == 3  # each offer matched once
    assert matched[0][0] < closed_at["t"]  # before the reading ended
    with db() as s:
        assert all(j.match_score == 75 for j in s.query(store.Job))


def test_a_scan_stopped_by_every_ai_quota_resumes_by_itself_when_the_first_one_frees_up(db, monkeypatch):
    """The user's request (10 Dec 2026): when the AI has no quota left, the scan saves where it ended and resumes. Every
    model's daily quota out for 2 hours (beyond the 30 minutes the analysis waits): the scan ends 'not finished' with the
    moment the first quota frees up; the Search page resumes it by itself then (the app open)."""
    read, asked = [], []

    def fake_ai(user, schema, cfg, s, keys=None, system=None):
        e = llm.QuotaExhausted("every model's daily quota is used up")
        e.wait = 7200
        raise e

    ids = _resume_setup(db, monkeypatch, read)
    monkeypatch.setattr(analysis, "call_json", fake_ai)
    cfg = {**CONFIG_DEFAULT, "date_preset": "Last 7 days"}
    then = lambda pr, feed: analysis._pipeline(run_config(cfg), PROFILE_DEFAULT, {}, pr, None, feed)  # noqa: E731
    t0 = time.time()
    scan.run_scan(ids, cfg, PROFILE_DEFAULT, scan.Progress(), then)
    with db() as s:
        left = store.unfinished_scan(s)
        assert left and left["pending"] == 3 and "quota" in left["why"]
        assert t0 + 7100 < left["resume_at"] < time.time() + 7300
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")
    fns = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
    assert "st.fragment(run_every=60)(_auto_resume)(left)" in fns["unfinished_box"]
    assert 'time.time() >= left["resume_at"]' in fns["_auto_resume"] and "start_scan(resume=still)" in fns["_auto_resume"]


def test_stop_ends_every_reading_in_progress_at_its_next_step():
    """24 Dec 2026: the scan ended 2 min 47 s after Stop, each reading going on to its own deadline. Stop now moves the
    deadline of every reading in progress to the past (the loops inside a reading check it at each step)."""
    import threading
    import time as _t
    from jobfinder.adapters import ScanState
    a, b = ScanState(), ScanState()
    a.deadline = b.deadline = _t.time() + 600
    scan._track(a)
    scan._track(b)
    cancel = threading.Event()
    th = threading.Thread(target=scan.stop_now, args=(cancel,), daemon=True)
    th.start()
    assert a.deadline > _t.time()  # not before Stop
    cancel.set()
    th.join(2)
    assert not th.is_alive() and a.deadline == b.deadline == 1.0 and _t.time() > a.deadline
