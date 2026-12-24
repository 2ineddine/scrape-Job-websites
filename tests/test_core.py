"""Offline tests: URL import, dates, France location, title filter, date-first gate (no network)."""
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from jobfinder.adapters import _parse_detail, _raw, make_gate, raw_verdict
from jobfinder.classify import classify_location, html_location, title_filter
from jobfinder.config import PROFILE_DEFAULT, utcnow
from jobfinder.crawler import _card_dates
from jobfinder.dates import date_decision, html_date, merge_dates, parse_date, refine_raw_date, text_publication_date
from jobfinder.web import check_url, extract_urls, html_to_text, syntactic_ok

S = lambda h: BeautifulSoup(h, "html.parser")
P = PROFILE_DEFAULT
now = datetime(2026, 10, 13, 12)
n16 = datetime(2026, 10, 16, 12)
cfg30 = {"date_preset": "Last 30 days", "unknown_date_policy": "review"}


def test_urls_dates_locations_titles():
    html = """<script>const urls=['https://a.example.com/careers',"https:\\/\\/b.example.org\\/jobs?utm_x=1",
    'http://localhost/x','http://169.254.169.254/latest','javascript:alert(1)','https://a.example.com/careers/'];</script>
    <a href="https://c.example.net/open">x</a><a href="broken"""
    u = extract_urls(html)
    assert u == ["https://a.example.com/careers", "https://b.example.org/jobs", "https://c.example.net/open"], u
    assert parse_date("il y a 3 jours", now)[0] == now - timedelta(days=3)
    assert parse_date("12 janvier 2026")[0] == datetime(2026, 1, 12)
    assert parse_date("March 5, 2026")[0] == datetime(2026, 3, 5)
    assert parse_date("2026-10-10T08:00:00Z")[0] == datetime(2026, 10, 10, 8)
    assert parse_date("n/a")[0] is None
    cfg = {"date_preset": "Last 7 days"}
    assert date_decision(datetime(2026, 10, 10), 0.9, cfg, now)[0] is True
    assert date_decision(datetime(2026, 9, 1), 0.9, cfg, now)[0] is False
    assert date_decision(None, 0, cfg, now)[0] is None
    assert classify_location("Paris, France")["france_eligible"]
    assert classify_location("London, UK")["location_verified"] and not classify_location("London, UK")["france_eligible"]
    assert classify_location("Remote - France")["france_eligible"]
    assert not classify_location("Remote - Germany")["france_eligible"]
    assert classify_location("London; Paris")["france_eligible"]
    assert not classify_location("Remote")["location_verified"]
    assert not classify_location("")["location_verified"]
    assert not classify_location("Paris, Texas, USA")["france_eligible"]
    assert title_filter("Ingénieur de recherche en vision par ordinateur", "", P)[0] == "pass"
    assert title_filter("Applied Scientist — Speech and Audio Intelligence", "", P)[0] in ("pass", "maybe")
    assert title_filter("Senior Accountant", "", P)[0] == "reject"
    assert not check_url("http://127.0.0.1/")[0] and not syntactic_ok("file:///etc/passwd")
    assert html_date(S('<time datetime="2026-10-09">9 Oct</time>'), now)[0] == datetime(2026, 10, 9)
    assert html_date(S('<meta property="article:published_time" content="2026-10-01T10:00:00+02:00">'), now)[0] == datetime(2026, 10, 1, 10)
    assert html_date(S("<p>Publiée le 12 octobre 2026</p>"), now)[0] == datetime(2026, 10, 12)
    assert html_date(S("<p>Posted 3 days ago</p>"), now)[0] == now - timedelta(days=3)
    assert html_date(S("<p>Date de publication : 05/10/2026</p>"), now)[0] == datetime(2026, 10, 5)
    assert html_date(S("<p>Last updated 12 October 2026</p>"), now)[0] is None
    assert html_date(S("<p>Date limite 30/11/2026</p>"), now)[0] is None
    assert html_date(S('<p>Updated <time datetime="2026-10-12">x</time></p>'), now)[0] is None
    for ttl in ("Deploy deep learning model", "Deploying Deep-Learning Models in production", "Ingénieur apprentissage automatique",
                "Machine Learning Engineer", "Research Scientist (PhD)"):
        assert title_filter(ttl, "", P)[0] == "pass", ttl
    assert title_filter("Deploy models on edge devices", "", P)[0] == "maybe"
    for ttl in ("Postdoctoral Researcher - Computer Vision", "Post-doc en traitement du signal", "Internship: Machine Learning",
                "Stage - Ingénieur IA", "Stagiaire Data Scientist", "Alternance Data Scientist", "PhD Student in NLP",
                "PhD - Speech Recognition", "Doctorant en vision par ordinateur", "Thèse CIFRE en IA", "Contrat doctoral - robotique",
                "Working Student Deep Learning", "Apprenti ingénieur IA"):
        assert title_filter(ttl, "", P)[0] == "reject", ttl
    assert title_filter("Machine Learning Engineer", "", P, "Intern")[0] == "reject"
    assert title_filter("Internal Tools Engineer", "", P)[1].startswith("technical")
    assert title_filter("Postdoc Deep Learning", "", {**P, "offer_types": ["job", "phd_postdoc"]})[0] == "pass"
    assert title_filter("Engineer, Transformer Enhancement", "", P)[0] in ("pass", "maybe")
    assert title_filter("Ingénieur de recherche en apprentissage automatique", "", P)[0] == "pass"
    assert title_filter("Research Engineer, Machine Learning", "", P)[0] == "pass"
    assert parse_date("Wed Oct 14 00:00:00 UTC 2026")[0] == datetime(2026, 10, 14)
    assert html_date(S("<p>Publication Date: Oct 14, 2026</p>"), now)[0] == datetime(2026, 10, 14)
    atos = S('<span itemprop="streetAddress"><meta itemprop="streetAddress" content="London, GB"></span>'
             '<span data-careersite-propertyid="location"><p id="job-location"><span class="jobGeoLocation">London, GB</span></p></span>')
    assert html_location(atos) == "London, GB"
    r = classify_location("London, GB")
    assert r["location_verified"] and not r["france_eligible"]
    assert classify_location("Austin, TX")["location_verified"] and not classify_location("Remote, EU")["location_verified"]
    assert classify_location("Paris, FR")["france_eligible"]
    assert title_filter("Specialised Sales Manager - HPC, AI & Quantum Computing", "", {**P, "exclude_titles": []})[0] == "reject"


def test_date_regressions():
    assert parse_date("06 Oct", n16)[0] == datetime(2026, 10, 6) and parse_date("6 octobre", n16)[0] == datetime(2026, 10, 6)
    assert parse_date("Oct 6", n16)[0] == datetime(2026, 10, 6) and parse_date("Posted 06 oct", n16)[0] == datetime(2026, 10, 6)
    assert parse_date("20 dec", n16)[0] == datetime(2025, 12, 20)  # not yet reached this year -> last year
    assert parse_date("06/10/2026") == (datetime(2026, 10, 6), 0.45)  # ambiguous: guessed but marked unsure
    assert parse_date("06/10/2026", dayfirst=True) == (datetime(2026, 10, 6), 0.8)
    assert parse_date("06/10/2026", dayfirst=False) == (datetime(2026, 6, 10), 0.8)
    assert parse_date("13/10/2026")[0] == datetime(2026, 10, 13) and parse_date("10/13/2026")[0] == datetime(2026, 10, 13)
    assert parse_date("posted on 06 oct 2026 - closes in 5 days", n16)[0] == datetime(2026, 10, 6)  # '5 days' is not the date
    assert parse_date("30+ days ago", n16)[1] < 0.5 and parse_date("3 days ago", n16)[1] >= 0.5
    assert parse_date("2026-10-06T00:00:00+02:00")[0] == datetime(2026, 10, 6)  # no shift to the 5th
    assert parse_date("2026-10-05T22:00:00Z")[0] == datetime(2026, 10, 5, 22)
    assert html_date(S("<p>Posted 06 Oct</p>"), n16)[0] == datetime(2026, 10, 6)
    assert html_date(S("<p>Publié le 6 oct.</p>"), n16)[0] == datetime(2026, 10, 6)
    assert html_date(S('<html lang="fr"><p>Date de publication : 06/10/2026</p></html>'), n16)[:2] == (datetime(2026, 10, 6), 0.75)
    assert html_date(S('<html lang="en-US"><p>Posted: 10/06/2026</p></html>'), n16)[0] == datetime(2026, 10, 6)
    assert html_date(S('<time datetime="2026-10-09">a</time><time datetime="2026-09-01">b</time>'), n16)[1] < 0.5
    assert html_date(S('<meta name="date" content="2026-10-16">'), n16)[1] < 0.5  # page date, not the job's
    ld = ('<html><script type="application/ld+json">{"@type":"JobPosting","title":"ML Engineer","datePosted":"2026-10-14",'
          '"description":"x"}</script><body><p>Posted 06 Oct 2026</p></body></html>')
    assert _parse_detail(ld, "https://x.com/jobs/1", n16)["date"] == datetime(2026, 10, 6)  # page text beats a refreshed JSON-LD date
    ld2 = ld.replace("Posted 06 Oct 2026", "Posted 3 days ago")
    assert _parse_detail(ld2, "https://x.com/jobs/1", n16)["date"] == datetime(2026, 10, 14)  # relative text does not override
    assert html_date(S("<p>Publication date: 2026-10-12</p>"), n16)[0] == datetime(2026, 10, 12)  # ISO date written in the text
    assert html_date(S("<p>Posted: 2026-10-06 | Deadline: 2026-11-30</p>"), n16)[0] == datetime(2026, 10, 6)


def test_description_date_beats_feed_date():
    orange = ('<strong>Date de publication :</strong> Jul 01, 2026, 4:19PM</p><p><strong>Durée du contrat : </strong>12 months</p>'
              '<p><br> Vous portez des actions qui contribuent à l’amélioration du Système de Management...')
    r = _raw("Chargé de prévention", "https://orange.jobs/1", description=html_to_text(orange), date=datetime(2026, 10, 15),
             date_text="15/10/2026", date_conf=0.95, date_source="network JSON")
    refine_raw_date(r, n16)
    assert r["date"] == datetime(2026, 7, 1) and r["date_conf"] >= 0.8, r
    assert date_decision(r["date"], r["date_conf"], cfg30, n16, r["date_text"])[0] is False
    ldo = ('<html><script type="application/ld+json">{"@type":"JobPosting","title":"X","datePosted":"2026-10-15",'
           '"description":"' + orange.replace('"', "'").replace("’", "'") + '"}</script></html>')
    assert _parse_detail(ldo, "https://orange.jobs/2", n16)["date"] == datetime(2026, 7, 1)
    for txt, want in (("Date de publication : Jul 01, 2026, 4:19PM", datetime(2026, 7, 1)),
                      ("Publiée le 1er juillet 2026", datetime(2026, 7, 1)), ("Published: 1st of July 2026", datetime(2026, 7, 1)),
                      ("Posted on July 1, 2026", datetime(2026, 7, 1)), ("Date de publication : 01/07/2026", datetime(2026, 7, 1)),
                      ("Date de publication : 01.07.2026", datetime(2026, 7, 1)), ("Date de publication : 01-07-26", datetime(2026, 7, 1)),
                      ("Posted: 2026/07/01", datetime(2026, 7, 1)), ("publication date 20260701", datetime(2026, 7, 1)),
                      ("Veröffentlicht am 1. Juli 2026", datetime(2026, 7, 1)), ("Fecha de publicación: 1 de julio de 2026", datetime(2026, 7, 1)),
                      ("Mise en ligne le 1 juil. 2026 à 16h19", datetime(2026, 7, 1)),
                      ("Offre publiée il y a 3 jours", n16 - timedelta(days=3)), ("Posted 2 weeks ago", n16 - timedelta(weeks=2)),
                      ("Posted 3d ago", n16 - timedelta(days=3)), ("vor 3 Tagen veröffentlicht", n16 - timedelta(days=3)), ("Publiée hier", n16 - timedelta(days=1)),
                      ("Posted Today", n16), ("Date de publication : 2026-10-12T08:00:00+02:00", datetime(2026, 10, 12))):
        got = text_publication_date(txt, n16)[0]
        assert got == want or (want is None and got is None), (txt, got)
    assert parse_date("1760000000")[0] is not None and parse_date("/Date(1760000000000)/")[0].year == 2025
    assert parse_date(1760000000000)[0].year == 2025
    for txt in ("Date limite de candidature : 30/11/2026", "Mis à jour le 12/10/2026", "Début : 01/12/2026",
                "Last updated: Oct 12, 2026", "Closing date 2026-11-30", "Durée du contrat : 12 months", "Expires Nov 30, 2026"):
        assert text_publication_date(txt, n16)[0] is None, txt
    both = text_publication_date("Posted: 2026-10-06 | Updated: 2026-10-15 | Deadline: 2026-11-30", n16)
    assert both[0] == datetime(2026, 10, 6)
    # conflicts between two structured dates: the earliest is kept, with lower confidence
    m = merge_dates((datetime(2026, 10, 15), 0.95, "listing", "15/10/2026"), (datetime(2026, 7, 1), 0.9, "json-ld", "2026-07-01"))
    assert m[0] == datetime(2026, 7, 1) and m[1] <= 0.6
    assert merge_dates((datetime(2026, 10, 14), 0.45, "listing", "30+ days ago"), (datetime(2026, 10, 1), 0.9, "detail", "x"))[0] == datetime(2026, 10, 1)
    # window decision: calendar days, future dates, ambiguous numeric dates
    assert date_decision(datetime(2026, 9, 16), 0.9, cfg30, n16)[0] is True and date_decision(datetime(2026, 9, 15), 0.9, cfg30, n16)[0] is False
    assert date_decision(datetime(2026, 12, 25), 0.9, cfg30, n16)[0] is None  # future = misparsed
    assert date_decision(datetime(2026, 10, 6), 0.45, cfg30, n16, "06/10/2026")[0] is None   # 6 Oct (in) or 10 Jun (out): cannot tell
    assert date_decision(datetime(2026, 10, 12), 0.45, cfg30, n16, "12/10/2026")[0] is True  # 12 Dec would be the future: only 12 Oct
    assert date_decision(datetime(2026, 7, 1), 0.45, cfg30, n16, "01/07/2026")[0] is False   # 1 Jul or 7 Jan: both too old
    assert date_decision(datetime(2026, 10, 6), 0.45, {**cfg30, "date_preset": "Last 7 days"}, n16, "06/10/2026")[0] is False  # 6 Oct and 10 Jun are both older than 7 days
    assert date_decision(None, 0, cfg30, n16)[0] is None and date_decision(None, 0, {"date_preset": "All dates"}, n16)[0] is True


def test_date_first_gate():
    gate = make_gate({"date_preset": "Last 24 hours"})
    assert gate(utcnow() - timedelta(hours=5), 0.9, "") is True and gate(utcnow() - timedelta(days=3), 0.9, "") is False
    assert gate(None, 0.0, "") is None and raw_verdict({}, _raw("x", "u")) is True
    html_cards = ('<html lang="fr"><body><div><a href="https://x.com/jobs/1">AI 1</a><span>Publiée il y a 40 jours</span></div>'
                  '<div><a href="https://x.com/jobs/2">AI 2</a><span>Publiée hier</span></div>'
                  '<div><a href="https://x.com/jobs/3">AI 3</a><span>Date limite 30/11/2026</span></div></body></html>')
    cd = _card_dates(BeautifulSoup(html_cards, "html.parser"), "https://x.com/jobs", n16)
    assert cd["https://x.com/jobs/1"][0] == n16 - timedelta(days=40) and cd["https://x.com/jobs/2"][0] == n16 - timedelta(days=1)
    assert "https://x.com/jobs/3" not in cd  # a deadline is not a publication date


def test_the_dates_of_similar_offers_on_a_job_page_are_not_the_offers_date():
    # Choisir le service public: every offer page lists 'Offres similaires', each 'En ligne depuis le 10 novembre 2026'; the
    # offer's own date (JSON-LD and list card: 3 November) was replaced by theirs, which can move a new offer out of a
    # 24-hour range as well as bring an old one in
    from jobfinder.adapters import _parse_detail
    now = datetime(2026, 11, 11, 12)
    similar = "".join(f"<li>Offre {i} Employeur : Communes En ligne depuis le 10 novembre 2026</li>" for i in range(5))
    page = ('<html><script type="application/ld+json">{"@type":"JobPosting","title":"TRACFIN - Data scientist",'
            '"datePosted":"2026-11-03","description":"Missions : analyse de données."}</script><body><main>'
            f"<h1>TRACFIN - Data scientist</h1><h2>Offres similaires</h2><ul>{similar}</ul></main></body></html>")
    assert _parse_detail(page, "https://csp.gouv.fr/offre-emploi/tracfin", now)["date"] == datetime(2026, 11, 3)
    # one later date in the page, outside the offer's text, does not replace its structured date either
    page2 = page.replace(similar, "<li>Offre 1 En ligne depuis le 10 novembre 2026</li>")
    assert _parse_detail(page2, "https://csp.gouv.fr/offre-emploi/tracfin", now)["date"] == datetime(2026, 11, 3)


def test_pasted_addresses_are_read_one_per_line_without_quotes():
    # the box says 'One URL per line': plain lines were refused (only quoted addresses were read) and its button stayed off
    from jobfinder.web import extract_urls, pasted_urls
    text = "https://www.equans.com/join-us\n  https://jobs.stationf.co/companies/beamy,\n'https://x.fr/jobs'\nnot an address"
    assert pasted_urls(text) == ["https://x.fr/jobs", "https://www.equans.com/join-us", "https://jobs.stationf.co/companies/beamy"]
    assert extract_urls("<!-- https://old.fr/jobs -->") == []  # a website FILE keeps its rule: an address in a comment is not read


def test_old_saved_settings_get_robots_txt_off_once(monkeypatch):
    # older versions saved respect_robots=True in every config (a fixed value, not a choice): once off, then the user's choice
    from jobfinder.config import CONFIG_DEFAULT, upgrade_config
    from jobfinder.store import _merge
    saved = _merge(CONFIG_DEFAULT, {"date_preset": "Last 24 hours", "respect_robots": True})  # as the app loads it
    cfg, changed = upgrade_config(saved)
    assert changed and cfg["respect_robots"] is False
    chosen = {**cfg, "respect_robots": True}
    assert upgrade_config(_merge(CONFIG_DEFAULT, chosen)) == (_merge(CONFIG_DEFAULT, chosen), False)


def test_what_robots_txt_gives_is_used_even_when_its_rules_are_not():
    # rules off: no page is refused, but the pause the website asks for is kept (it costs time, never an offer), and a
    # rendered page's advertising / tracking requests are never loaded
    from jobfinder.web import Robots, _AD_HOSTS
    r = Robots("User-agent: *\nCrawl-delay: 10\nDisallow: /jobs\n\nUser-agent: Googlebot\nCrawl-delay: 1\n")
    assert r.delay == 5.0 and not r.allowed("https://x.fr/jobs/1")
    assert Robots("User-agent: *\nCrawl-delay: 600\n").delay == 5.0 and Robots("").delay == 0.0
    assert _AD_HOSTS.search("ad.doubleclick.net") and _AD_HOSTS.search("px.ads.linkedin.com") and _AD_HOSTS.search("api.hubapi.com")
    assert not _AD_HOSTS.search("careers.smartrecruiters.com") and not _AD_HOSTS.search("api.lever.co")


def test_a_page_or_server_that_does_not_answer_is_not_asked_again_and_again(monkeypatch):
    # 17 Nov 2026: Lever stopped answering and BlaBlaCar's reading opened the same 4 offer pages twice, 80 s each. A page that
    # did not answer is not asked again for a while, and a server that missed 3 pages in a row is left alone for a while.
    import requests
    from jobfinder.config import CONFIG_DEFAULT, run_config
    from jobfinder.web import Fetcher
    calls, notes = [], []

    class R:
        status_code, headers, text, encoding = 200, {"content-type": "text/html; charset=utf-8"}, "<p>ok</p>", "utf-8"

    def answer(method, url, **k):
        calls.append(url)
        if "down.example" in url:
            raise requests.Timeout("no answer")
        return R()
    f = Fetcher({**run_config(CONFIG_DEFAULT), "retries": 1, "timeout": 1, "respect_robots": False}, notes.append)
    monkeypatch.setattr(f, "_wait", lambda h, asked=0.0: None)
    monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
    monkeypatch.setattr("jobfinder.web.check_url", lambda u: (True, ""))
    monkeypatch.setattr("jobfinder.web.time.sleep", lambda s: None)
    monkeypatch.setattr(f.s, "request", answer)

    def fails(url):
        try:
            f.get(url)
        except ConnectionError as e:
            return str(e)
        return ""
    assert "source_unreachable" in fails("https://down.example/job/1") and len(calls) == 2  # tried twice (retries=1)
    assert "not asked again" in fails("https://down.example/job/1") and len(calls) == 2  # not asked a third time
    assert f.get("https://up.example/job/1").status_code == 200  # another server is asked normally
    fails("https://down.example/job/2"), fails("https://down.example/job/3")
    assert len(calls) == 7 and any("did not answer 3 times in a row" in n for n in notes)
    assert "times in a row" in fails("https://down.example/job/4") and len(calls) == 7  # the server is left alone
    assert f.get("https://up.example/job/2").status_code == 200
    # the pause is over: the server is asked again; a fresh session (the website's second try) asks at once
    monkeypatch.setattr("jobfinder.web.time.time", lambda: 10 ** 10)
    fails("https://down.example/job/4")
    assert len(calls) == 10
    g = Fetcher({**run_config(CONFIG_DEFAULT), "retries": 0, "timeout": 1, "respect_robots": False}, notes.append)
    assert g._gone("GET", "https://down.example/job/1") == ""


def test_a_server_that_asks_to_slow_down_is_given_its_pause_and_workday_is_one_server(monkeypatch):
    # 17 Nov 2026: Workday answered 'HTTP 429' on wd3, wd5 and wd103 alike after 7 minutes of one scan; the app retried after
    # 2 and 4 s and 9 websites were lost. Its clusters now share one pace, and a 429 pauses the server for every website.
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config
    assert web._server("ag.wd3.myworkdayjobs.com") == web._server("gevernova.wd5.myworkdayjobs.com") == "myworkdayjobs.com"
    assert web._server("careers.example.fr") == "careers.example.fr"
    now, slept, notes = [1000.0], [], []
    monkeypatch.setattr(web.time, "time", lambda: now[0])
    monkeypatch.setattr(web.time, "sleep", lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(web, "check_url", lambda u: (True, ""))
    monkeypatch.setattr(web, "_PACE", {})

    class R:
        def __init__(self, code, after=None):
            self.status_code, self.text, self.encoding = code, "<p>ok</p>", "utf-8"
            self.headers = {"content-type": "text/html; charset=utf-8", **({"Retry-After": after} if after else {})}
    answers = [R(429, "45"), R(200)]
    f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False}, notes.append)
    monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
    monkeypatch.setattr(f.s, "request", lambda m, u, **k: answers.pop(0))
    assert f.get("https://murex.wd3.myworkdayjobs.com/wday/cxs/murex/x/jobs").status_code == 200
    # the pause asked for (plus Workday's own spacing, 24 Nov 2026), then the retry
    assert slept == [45.0 + web.WORKDAY_DELAY] and any("HTTP 429" in n and "45 s" in n for n in notes)
    # the pause is the whole server's: another Workday website asked meanwhile waits for it too
    answers[:] = [R(429), R(200)]
    g = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False}, notes.append)
    monkeypatch.setattr(g, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
    monkeypatch.setattr(g.s, "request", lambda m, u, **k: answers.pop(0))
    g.get("https://ipsen.wd103.myworkdayjobs.com/wday/cxs/ipsen/y/jobs")
    assert slept[-1] == web._BUSY_WAIT + web.WORKDAY_DELAY  # no 'Retry-After': 30 s (and Workday's spacing)


def test_workday_is_asked_slowly_and_patiently(monkeypatch):
    """24 Nov 2026: 9 Workday websites lost to 'HTTP 429' in one scan. Its requests are now 2.5 s apart at least (all its
    clusters together), and a 'slow down' is waited out up to 5 times; any other website keeps the usual 2 retries."""
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config
    now, slept = [1000.0], []
    monkeypatch.setattr(web.time, "time", lambda: now[0])
    monkeypatch.setattr(web.time, "sleep", lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(web, "check_url", lambda u: (True, ""))
    monkeypatch.setattr(web, "_PACE", {})

    class R:
        def __init__(self, code):
            self.status_code, self.text, self.encoding = code, "<p>ok</p>", "utf-8"
            self.headers = {"content-type": "text/html; charset=utf-8", "Retry-After": "10"}

    def fetcher(answers):
        f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False})
        monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
        monkeypatch.setattr(f.s, "request", lambda m, u, **k: answers.pop(0))
        return f
    wd = fetcher([R(429)] * 4 + [R(200)])
    assert wd.get("https://valeo.wd3.myworkdayjobs.com/wday/cxs/valeo/x/jobs").status_code == 200  # the 5th answer
    other = fetcher([R(429)] * 4 + [R(200)])
    try:
        other.get("https://careers.example.fr/jobs")
        raise AssertionError("an ordinary website keeps 2 retries")
    except ConnectionError as e:
        assert "429" in str(e)
    slept.clear()
    two = fetcher([R(200), R(200)])
    two.get("https://a.wd3.myworkdayjobs.com/x")
    two.get("https://b.wd5.myworkdayjobs.com/y")
    assert slept and slept[-1] >= web.WORKDAY_DELAY - 0.01  # two Workday websites: one pace


def test_workday_refusing_every_request_for_ten_minutes_is_left_alone_then_asked_again(monkeypatch):
    """26 Nov 2026: Workday's anti-bot protection answered every request with a challenge (HTTP 429, 'cf-mitigated:
    challenge'). Waited out politely, never bypassed; after 10 minutes of refusals the remaining Workday websites stop at
    once with the reason (no 20-minute wait each), and Workday is asked again 10 minutes later (their second try)."""
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config
    from jobfinder.web import AccessError
    now, notes = [1000.0], []
    monkeypatch.setattr(web.time, "time", lambda: now[0])
    monkeypatch.setattr(web.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(web, "check_url", lambda u: (True, ""))
    monkeypatch.setattr(web, "_PACE", {})

    class R:
        def __init__(self, code):
            self.status_code, self.text, self.encoding = code, "<p>ok</p>", "utf-8"
            self.headers = {"content-type": "text/html; charset=utf-8", "cf-mitigated": "challenge"} if code == 429 else \
                {"content-type": "text/html; charset=utf-8"}

    asked = []

    def fetcher(answer):
        f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False}, notes.append)
        monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
        monkeypatch.setattr(f.s, "request", lambda m, u, **k: (asked.append(u), R(answer(u)))[1])
        return f
    refuse = fetcher(lambda u: 429)
    for site in ("a", "b", "c", "d", "e"):  # each website's list, refused: waited out 30-150 s a try
        try:
            refuse.get(f"https://{site}.wd3.myworkdayjobs.com/wday/cxs/{site}/x/jobs")
        except (AccessError, ConnectionError) as e:
            last = str(e)
        if "not asked again" in last:
            break
    assert "anti-bot protection" in last and "HTTP 429" in last and now[0] - 1000.0 < 1500  # given up after ~10 min
    assert any("anti-bot protection holds the app's requests" in n for n in notes)
    before = len(asked)
    try:  # the next Workday website: not asked at all
        refuse.get("https://f.wd5.myworkdayjobs.com/wday/cxs/f/x/jobs")
        raise AssertionError("Workday is left alone for a while")
    except AccessError as e:
        assert "not asked again" in str(e) and len(asked) == before
    assert fetcher(lambda u: 200).get("https://other.example.fr/jobs").status_code == 200  # other websites go on
    now[0] += web.WORKDAY_GIVE_UP + 1  # 10 minutes later (the second tries): asked again, and it answers
    assert fetcher(lambda u: 200).get("https://f.wd5.myworkdayjobs.com/wday/cxs/f/x/jobs").status_code == 200
    assert not web._given_up("f.wd5.myworkdayjobs.com") and web._REFUSED["myworkdayjobs.com"][0] == 0  # no refusal since


def test_a_secure_connection_cut_by_the_network_is_tried_again_and_a_bad_certificate_is_not(monkeypatch):
    # 17 Nov 2026: two websites with valid certificates failed in the same 2 seconds as 'invalid HTTPS certificate', at once
    import requests
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config

    class R:
        status_code, headers, text, encoding = 200, {"content-type": "text/html; charset=utf-8"}, "<p>ok</p>", "utf-8"
    monkeypatch.setattr(web, "check_url", lambda u: (True, ""))
    monkeypatch.setattr(web.time, "sleep", lambda s: None)

    def fetcher(answers):
        f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False})
        monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())

        def answer(m, u, **k):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        monkeypatch.setattr(f.s, "request", answer)
        return f
    cut = requests.exceptions.SSLError("EOF occurred in violation of protocol (_ssl.c:2427)")
    assert fetcher([cut, R()]).get("https://renault.example/jobs").status_code == 200  # tried again: it answers
    bad = requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired")
    answers = [bad, R()]
    try:
        fetcher(answers).get("https://expired.example/jobs")
        assert False, "a bad certificate was accepted"
    except ConnectionError as e:
        assert "expired HTTPS certificate" in str(e) and len(answers) == 1  # final at once: never tried again
    try:
        fetcher([cut, cut, cut]).get("https://flaky.example/jobs")
        assert False
    except ConnectionError as e:
        assert "secure connection failed (network)" in str(e)  # not blamed on the website's certificate


def test_a_moved_career_page_on_a_careers_sub_site_and_a_job_board_page_are_found():
    """26 Nov 2026: Quobly's '/careers' is gone, its home page links 'https://careers.quobly.io' (a sub-site, no path);
    Synchrone's career page shows no offer but links its HelloWork company page. Both are read now."""
    from jobfinder.crawler import company_board_page, suggest_page

    class F:
        def __init__(self, pages):
            self.pages = pages

        def get(self, u):
            return type("R", (), {"text": self.pages.get(u, "<html></html>")})()

        def robots_ok(self, u):
            return True
    f = F({"https://www.quobly.io/": '<a href="/careers">Careers</a> <a href="https://careers.quobly.io">Join us</a>',
           "https://careers.quobly.io": "<h1>Open positions</h1><a href='/jobs/1'>Engineer</a>"})
    assert suggest_page(f, "https://www.quobly.io/careers").rstrip("/") == "https://careers.quobly.io"
    g = F({"https://www.synchrone.fr/fr/carrieres/": '<a href="https://www.hellowork.com/fr-fr/entreprises/synchrone-100336.html">'
                                                     'Nos offres</a><a href="https://www.linkedin.com/company/synchrone-fr/jobs">in</a>'})
    assert company_board_page(g, "https://www.synchrone.fr/fr/carrieres/") == \
        "https://www.hellowork.com/fr-fr/entreprises/synchrone-100336.html"
    two = F({"https://x.fr/": '<a href="https://a.welcomekit.co">A</a><a href="https://b.welcomekit.co">B</a>'})
    assert company_board_page(two, "https://x.fr/") == ""  # two companies: not this one's own page


def test_the_computer_s_own_connection_down_is_waited_for_never_a_website_s_fault(monkeypatch):
    """27 Nov 2026: the user's mobile hotspot dropped for minutes during a test; every page asked then failed, and in a
    scan each server would have been left alone for 10 minutes. The scan now waits for the connection, then asks again."""
    import requests
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config
    state, calls, notes, checks = {"up": False}, [], [], []

    class R:
        status_code, headers, text, encoding = 200, {"content-type": "text/html; charset=utf-8"}, "<p>ok</p>", "utf-8"

    def answer(method, url, **k):
        calls.append(url)
        if not state["up"]:
            raise requests.ConnectionError("Failed to establish a new connection: Network is unreachable")
        return R()

    def online(fresh=30):
        checks.append(fresh)
        if len(checks) >= 3:  # back after a while
            state["up"] = True
        return state["up"]
    f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 1, "timeout": 1, "respect_robots": False}, notes.append)
    monkeypatch.setattr(f, "_wait", lambda h, asked=0.0: None)
    monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
    monkeypatch.setattr("jobfinder.web.check_url", lambda u: (True, ""))
    monkeypatch.setattr("jobfinder.web.time.sleep", lambda s: None)
    monkeypatch.setattr(web, "online", online)
    monkeypatch.setattr(f.s, "request", answer)
    assert f.get("https://lab.example/job/1").status_code == 200  # answered once the connection is back
    assert any("internet connection is down" in n for n in notes) and any("is back" in n for n in notes), notes
    assert not f.dead and not f.down and not f.strikes  # nothing counted against the website
    # online all along: a website that does not answer is the website's (as before)
    state["up"], checks[:] = False, []
    monkeypatch.setattr(web, "online", lambda fresh=30: True)
    try:
        f.get("https://lab.example/job/2")
    except ConnectionError as e:
        assert "source_unreachable" in str(e)
    else:
        raise AssertionError("no error")


def test_a_working_list_with_an_empty_heading_is_not_dead_and_an_offer_is_never_its_new_address():
    """Zama's Welcome Kit page (26 Nov 2026): an empty <h1>, one offer. It was read as a dead page, and the 'new career
    page' chosen was its own offer '/jobs/it-administrator_paris' ('update this website's address')."""
    from bs4 import BeautifulSoup
    from jobfinder.crawler import _error_page, suggest_page
    zama = ('<html><head><title>Zama is hiring! Find job and internship opportunities</title></head><body><h1></h1><h2>Zama</h2>'
            '<a href="/jobs/it-administrator_paris"><h3>IT Administrator</h3></a>'
            '<a href="/jobs/candidatures-spontanees">Candidature spontanée</a></body></html>')
    assert not _error_page(BeautifulSoup(zama, "html.parser"))
    assert _error_page(BeautifulSoup("<html><h1></h1><h1>Page introuvable</h1></html>", "html.parser"))

    class F:
        def get(self, u):
            return type("R", (), {"text": zama if u.rstrip("/") == "https://zama.welcomekit.co" else
                                  "<html><h1>IT Administrator</h1><p>Missions</p></html>"})()

        def robots_ok(self, u):
            return True
    assert suggest_page(F(), "https://zama.welcomekit.co/old-careers") == ""
    # a list under a list address still is one ('/careers/jobs', 'Open positions')
    lists = ('<a href="/careers/jobs">Nos offres</a>')

    class G(F):
        def get(self, u):
            return type("R", (), {"text": lists if u.rstrip("/") == "https://x.fr" else "<html><h1>Jobs</h1></html>"})()
    assert suggest_page(G(), "https://x.fr/old") == "https://x.fr/careers/jobs"


def test_the_career_page_is_found_on_a_home_page_that_moved_and_the_link_naming_the_offers_comes_first():
    """27 Nov 2026, ESN career pages: Astek's home 'astekgroup.fr' redirects to 'astek.net', its career link there (refused
    as another website); Margo's menu shows 'Carrières internationales' before 'Nos offres' (the first was taken);
    Ekimetrics links 'Rejoindre Ekimetrics' (not a known wording). A newsletter is never a career page."""
    from jobfinder.crawler import suggest_page

    class F:
        def __init__(self, pages, moved=None):
            self.pages, self.moved = pages, moved or {}

        def get(self, u):
            final = self.moved.get(u, u)
            return type("R", (), {"text": self.pages.get(final, "<html><h1>Page</h1><p>text</p></html>"), "url": final})()

        def robots_ok(self, u):
            return True
    astek = F({"https://astek.net/": '<a href="https://astek.net/career/">Career</a>'}, {"https://astekgroup.fr/": "https://astek.net/"})
    assert suggest_page(astek, "https://astekgroup.fr/carrieres") == "https://astek.net/career"
    margo = F({"https://www.margo.com/": '<a href="/international/">Carrières internationales</a><a href="/nous-rejoindre/">Nos '
                                         'offres</a>'})
    assert suggest_page(margo, "https://www.margo.com/old") == "https://www.margo.com/nous-rejoindre"
    eki = F({"https://www.ekimetrics.com/": '<a href="/fr/newsletter">Join our newsletter</a>'
                                           '<a href="/fr/join-ekimetrics">Rejoindre Ekimetrics</a>'})
    assert suggest_page(eki, "https://www.ekimetrics.com/old") == "https://www.ekimetrics.com/fr/join-ekimetrics"


def test_no_module_of_the_app_defines_the_same_name_twice():
    """27 Nov 2026: a new pattern named _OFFER_WORDS (the words of a link to the offers) replaced the crawler's own
    _OFFER_WORDS (the words of a job page) further down the same file; job pages were no longer recognised as offers.
    A name assigned twice at the top of a module is a mistake, unless the second assignment builds on the first."""
    import ast
    import glob
    import os
    root = os.path.join(os.path.dirname(__file__), "..", "jobfinder")
    twice = []
    for path in sorted(glob.glob(os.path.join(root, "*.py"))):
        seen = set()
        for node in ast.parse(open(path, encoding="utf-8").read()).body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                names, value = [node.name], None
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [n.id for t in targets for n in ([t] if isinstance(t, ast.Name) else getattr(t, "elts", []))
                         if isinstance(n, ast.Name)]
                value = node.value
            else:
                continue
            used = {n.id for n in ast.walk(value) if isinstance(n, ast.Name)} if value is not None else set()
            for name in names:
                if name in seen and name not in used:  # '_RULES = [... for k, rx in _RULES]' builds on the first: allowed
                    twice.append(f"{os.path.basename(path)}: {name}")
                seen.add(name)
    assert not twice, twice



def test_a_company_page_read_through_a_challenged_platform_falls_back_at_once(monkeypatch):
    """28 Nov 2026: Novartis's own page is read through Workday; Workday's anti-bot protection challenged the app (HTTP 429,
    'cf-mitigated: challenge') and its reading waited 16 min before its own search page gave its offers in 1 min. A company
    page (fail_fast) stops at the first challenge, and does not ask again for a while; an address ON the platform still
    waits its turn (nothing else to read), and a plain 'slow down' 429 is still waited out by everyone."""
    from jobfinder import web
    from jobfinder.config import CONFIG_DEFAULT, run_config
    from jobfinder.web import AccessError
    now, slept = [1000.0], []
    monkeypatch.setattr(web.time, "time", lambda: now[0])
    monkeypatch.setattr(web.time, "sleep", lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(web, "check_url", lambda u: (True, ""))
    monkeypatch.setattr(web, "_PACE", {})

    class R:
        def __init__(self, code, challenge=True):
            self.status_code, self.text, self.encoding = code, "<p>ok</p>", "utf-8"
            self.headers = {"content-type": "text/html; charset=utf-8"}
            if code == 429 and challenge:
                self.headers["cf-mitigated"] = "challenge"
    asked = []

    def fetcher(answers, fail_fast):
        f = web.Fetcher({**run_config(CONFIG_DEFAULT), "retries": 2, "delay": 0.0, "respect_robots": False})
        monkeypatch.setattr(f, "_robots", lambda u: type("Rb", (), {"delay": 0.0})())
        monkeypatch.setattr(f.s, "request", lambda m, u, **k: (asked.append(u), answers.pop(0))[1])
        f.fail_fast = fail_fast
        return f
    page = fetcher([R(429)], True)
    try:
        page.get("https://novartis.wd3.myworkdayjobs.com/wday/cxs/novartis/Novartis_Careers/jobs")
        raise AssertionError("a challenged company page falls back")
    except AccessError as e:
        assert "own page" in str(e)
    assert len(asked) == 1 and not [s for s in slept if s >= 10]  # one request, no wait
    again = fetcher([R(200)], True)  # another company page a moment later: not asked at all
    try:
        again.get("https://roche.wd3.myworkdayjobs.com/wday/cxs/roche/x/jobs")
        raise AssertionError("the platform was challenged a moment ago")
    except AccessError:
        assert len(asked) == 1
    own = fetcher([R(429), R(200)], False)  # an address ON the platform: waits its turn, then reads
    assert own.get("https://sanofi.wd3.myworkdayjobs.com/wday/cxs/sanofi/x/jobs").status_code == 200
    web._CHALLENGED.clear()
    busy = fetcher([R(429, challenge=False), R(200)], True)  # a plain 'slow down': waited out, even by a company page
    assert busy.get("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/x/jobs").status_code == 200
