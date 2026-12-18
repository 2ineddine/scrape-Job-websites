"""Offline tests of the platform adapters and detection, on answers shaped like the real ones (no network)."""
import json
from datetime import datetime, timedelta

import pytest
from bs4 import BeautifulSoup

from jobfinder.adapters import (ScanState, _workday_arg, crawl_feed, crawl_icims, crawl_successfactors, crawl_wordpress,
                                crawl_workday, detect_from_page, detect_from_url, embedded_jobs, feed_items, make_gate)
from jobfinder.config import PROFILE_DEFAULT, run_config


class R:
    def __init__(self, url, text="", js=None, headers=None):
        self.url, self.text, self._js, self.headers, self.status_code = url, text, js, headers or {}, 200

    def json(self):
        return self._js if self._js is not None else json.loads(self.text)


class FakeFetcher:
    """Answers by URL substring; records what was requested."""

    def __init__(self, routes):
        self.routes, self.calls, self.notes = routes, [], []

    def _find(self, url):
        self.calls.append(url)
        for k, v in self.routes.items():
            if k in url:
                return v(url) if callable(v) else v
        raise ConnectionError(f"HTTP 404 {url}")

    def get(self, url, **kw):
        v = self._find(url)
        return R(url, js=v) if not isinstance(v, str) else R(url, v)

    def post_json(self, url, payload):
        v = self._find(url + "#" + json.dumps(payload, sort_keys=True))
        return R(url, js=v)

    def note(self, m):
        self.notes.append(m)


def CFG(**k):
    c = run_config({"date_preset": "Last 30 days", "site_filter_location": "France", "delay": 0, **k})
    c["_gate"], c["_profile"] = make_gate(c), PROFILE_DEFAULT
    return c


TODAY = datetime.utcnow().strftime("%Y-%m-%d")
OLD = (datetime.utcnow() - timedelta(days=90)).strftime("%Y-%m-%d")


def test_detect_from_url():
    assert detect_from_url("https://valeo.wd3.myworkdayjobs.com/en-EN/valeo_jobs")[0] == "workday"
    a = _workday_arg("https://onepoint.wd3.myworkdayjobs.com/fr-FR/OnepointFR?locationCountry=x")
    assert (a["tenant"], a["site"], a["prefix"]) == ("onepoint", "OnepointFR", "/fr-FR/OnepointFR")
    # 'en-EN' is no locale Workday serves: an offer link keeping it opens the job search, not the offer (Valeo, 19 Nov)
    assert _workday_arg("https://valeo.wd3.myworkdayjobs.com/en-EN/valeo_jobs")["prefix"] == "/valeo_jobs"
    from jobfinder.adapters import _abs_url
    assert _abs_url("/job/Angers/Supervisor_R1", "https://valeo.wd3.myworkdayjobs.com/en-EN/valeo_jobs") == \
        "https://valeo.wd3.myworkdayjobs.com/valeo_jobs/job/Angers/Supervisor_R1"
    assert _abs_url("/job/Lyon/X_R2", "https://sanofi.wd3.myworkdayjobs.com/fr-FR/SanofiCareers") == \
        "https://sanofi.wd3.myworkdayjobs.com/fr-FR/SanofiCareers/job/Lyon/X_R2"
    assert detect_from_url("https://careers.smartrecruiters.com/NEXTON") == ("smartrecruiters", "NEXTON")
    assert detect_from_url("https://faac-group.breezy.hr/?&country=France#positions") == ("breezy", "https://faac-group.breezy.hr")
    assert detect_from_url("https://expleo-jobs-fr-fr.icims.com/jobs/search?hashed=1")[0] == "icims"
    assert detect_from_url("https://www.example.com/careers") is None


def test_detect_from_page():
    f = FakeFetcher({})
    assert detect_from_page(f, "https://jobs.blablacar.com/vacancies",
                            '<a href="https://jobs.lever.co/blablacar/123">x</a>') == ("lever", "blablacar")
    assert detect_from_page(f, "https://careers.scalian.com/jobs",
                            '<a href="https://jobs.smartrecruiters.com/ni/Scalian/abc-candidature">x</a>') == ("smartrecruiters", "Scalian")
    assert detect_from_page(f, "https://jobs.smile.eu/jobs",
                            '<link rel="alternate" type="application/rss+xml" title="Jobs" href="/jobs.rss">teamtailor') == \
        ("teamtailor", ("https://jobs.smile.eu/jobs.rss", "teamtailor"))
    assert detect_from_page(f, "https://careers.lkqeurope.com/France/go/x/1/", "<script>jobs2web</script>")[0] == "successfactors"
    wp = FakeFetcher({"wp/v2/types": {"post": {"rest_base": "posts"}, "offre-emploi": {"name": "Offres", "rest_base": "offre-emploi"}}})
    assert detect_from_page(wp, "https://www.smartpoint.fr/carrieres/",
                            '<link rel="https://api.w.org/" href="https://www.smartpoint.fr/wp-json/">') == \
        ("wordpress", ("https://www.smartpoint.fr/wp-json/", ["offre-emploi"]))
    # U-Space (27 Nov 2026): WordPress without the link to its data's address: the standard one, asked once
    wp2 = FakeFetcher({"u-space.fr/wp-json/wp/v2/types": {"page": {"rest_base": "pages"}, "job-offer": {"name": "Job offers",
                                                                                                         "rest_base": "job-offer"}}})
    theme = '<link rel="stylesheet" href="https://www.u-space.fr/wp-content/themes/us/style.css"><a href="/job-offer/x/">x</a>'
    assert detect_from_page(wp2, "https://www.u-space.fr/carrieres", theme) == ("wordpress", ("https://www.u-space.fr/wp-json/",
                                                                                              ["job-offer"]))
    calls = FakeFetcher({"u-space.fr/wp-json/wp/v2/types": {"page": {"rest_base": "pages"}}})
    assert detect_from_page(calls, "https://www.u-space.fr/carrieres", theme) == ("wordpress", ("https://www.u-space.fr/wp-json/",
                                                                                                ["job-offer"]))
    assert calls.calls == []  # its types, asked a moment ago, are not asked again (~30 Station F pages, one website)
    from jobfinder import adapters
    adapters._WP_TYPES.clear()
    assert detect_from_page(FakeFetcher({}), "https://www.u-space.fr/carrieres", theme) is None  # (no data address: as before)
    assert adapters._WP_TYPES == {}  # (a failed request is never kept)
    # Bioptimus (27 Nov 2026): the board's name only in a script variable, the address built from it ('/boards/" + ghSlug')
    bio = ('<script>\nconst ghSlug = "bioptimus8"; \n</script><script>fetch(\n "https://boards-api.greenhouse.io/v1/boards/" +'
           '\n ghSlug + "/departments/"\n)</script>')
    assert detect_from_page(f, "https://www.bioptimus.com/careers", bio) == ("greenhouse", "bioptimus8")
    assert detect_from_page(f, "https://x.com/careers", bio.replace('" +\n ghSlug + "', "${ghSlug}").replace('"https', "`https")
                            .replace('departments/"', "departments/`")) == ("greenhouse", "bioptimus8")
    assert detect_from_page(f, "https://x.com/careers", bio.replace("const ghSlug", "const other")) is None  # (unknown name)


def test_workday_list_detail_and_france_facet():
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationCountry", "values": [{"descriptor": "France", "id": "FRID"}, {"descriptor": "India", "id": "IN"}]}]}]
    posts = [{"title": "Machine Learning Engineer", "externalPath": "/job/Paris/MLE_R1", "locationsText": "Paris",
              "postedOn": "Posted 30+ Days Ago", "bulletFields": ["R1"]},
             {"title": "Division Marketing Manager", "externalPath": "/job/Paris/MKT_R2", "locationsText": "Paris",
              "postedOn": "Posted Today", "bulletFields": ["R2"]}]
    f = FakeFetcher({
        '"limit": 1': {"total": 2, "jobPostings": posts[:1], "facets": facets},
        '"offset": 0': {"total": 2, "jobPostings": posts},
        "/job/Paris/MLE_R1": {"jobPostingInfo": {"startDate": TODAY, "jobDescription": "<p>Deep learning for vision</p>",
                                                 "location": "Paris", "country": {"descriptor": "France"}, "jobReqId": "R1"}},
    })
    pages = list(crawl_workday(f, _workday_arg("https://t.wd3.myworkdayjobs.com/fr-FR/Site"), CFG(), set(), ScanState()))
    jobs = pages[0].jobs
    assert any('"locationCountry": ["FRID"]' in c for c in f.calls)  # the site's own France filter is used
    mle = jobs[0]
    assert mle["url"] == "https://t.wd3.myworkdayjobs.com/fr-FR/Site/job/Paris/MLE_R1"
    assert mle["date"].strftime("%Y-%m-%d") == TODAY and "startDate" in mle["date_source"]  # exact, not '30+ days'
    assert mle["country_hint"] == "France" and "Deep learning" in mle["description"]
    assert not any("MKT_R2" in c for c in f.calls)  # irrelevant title: its job page is never opened


def test_feed_teamtailor_and_talentsoft():
    rss = f"""<?xml version="1.0"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>
      <item><title>Ingénieur Vision par ordinateur H/F</title><description>&lt;p&gt;{'Texte ' * 100}&lt;/p&gt;</description>
      <pubDate>Mon, 26 Oct 2026 11:27:20 +0100</pubDate><link>https://jobs.x.fr/jobs/1-vision</link><remoteStatus>hybrid</remoteStatus>
      <tt:locations><tt:location><tt:city>Lyon</tt:city><tt:country>France</tt:country></tt:location></tt:locations>
      <tt:department>R&amp;D</tt:department></item></channel></rss>"""
    assert feed_items(rss)[0]["city"] == ["Lyon"]
    job = list(crawl_feed(FakeFetcher({"jobs.rss": rss}), ("https://jobs.x.fr/jobs.rss", "teamtailor"), CFG(), set(), ScanState()))[0].jobs[0]
    assert (job["location"], job["country_hint"], job["department"]) == ("Lyon, France", "France", "R&D")
    assert job["date"] == datetime(2026, 10, 26, 11, 27, 20) or job["date"].date() == datetime(2026, 10, 26).date()
    ts = """<rss version="2.0"><channel><item><link>https://r.fr/Pages/Offre/detailoffre.aspx?idOffre=460</link>
      <category>CDI</category><category>Rueil Malmaison</category><title>2026-460 - Ingénieur ACV H/F</title>
      <description>Type de contrat : CDI</description><pubDate>Wed, 28 Oct 2026 11:39:53 Z</pubDate></item></channel></rss>"""
    f = FakeFetcher({"offerRss": ts, "detailoffre": "<html><h1>x</h1><main>Localisation : Rueil-Malmaison (92)</main></html>"})
    j = list(crawl_feed(f, ("https://r.fr/handlers/offerRss.ashx?LCID=1036", "talentsoft"), CFG(date_preset="All dates"), set(), ScanState()))[0].jobs[0]
    assert j["employment_type"] == "CDI" and j["location"] == "Rueil Malmaison" and j["date"].day == 28


def test_successfactors_table():
    row = lambda i, d: (f'<tr class="data-row"><td><a class="jobTitle-link" href="/job/Paris-Data-Scientist/{i}/">Data Scientist {i}</a>'
                        f'<span class="jobLocation">Paris, FR</span><span class="jobDate">{d}</span></td></tr>')
    html = f'<html lang="fr-FR"><table>{row(1, "29 Oct 2026")}{row(2, "29 Oct 2026")}</table><span class="paginationLabel">Résultats 1 – 2 sur 2</span></html>'
    f = FakeFetcher({"sortColumn=referencedate": html, "/job/": "<html><main>Deep learning</main></html>"})
    pg = list(crawl_successfactors(f, "https://careers.x.com/France/go/Welcome/9357555/", CFG(date_preset="All dates"), set(), ScanState()))
    assert len(pg) == 1 and [j["location"] for j in pg[0].jobs] == ["Paris, FR"] * 2
    assert f.calls[0].startswith("https://careers.x.com/France/go/Welcome/9357555/?") and "sortDirection=desc" in f.calls[0]
    assert pg[0].jobs[0]["date"] == datetime(2026, 10, 29)



def test_successfactors_unify_sites_are_read_from_their_own_search():
    """Worldline (26 Nov 2026): SAP SuccessFactors' newer career site has no job table, a script fills the list from
    POST /services/recruiting/v1/jobs (10 a page); sorted by date, 'France' in its location search, '11/24/26' month first."""
    page = '<html><script src="/platform/js/j2w/min/j2w.searchResultsUnify.min.js"></script><div id="searchResults"></div></html>'

    def job(i, d, where="France-Lyon "):
        return {"response": {"id": str(300000 + i), "unifiedStandardTitle": f"Data Scientist {i}", "unifiedUrlTitle": f"Data-Scientist-{i}",
                             "unifiedStandardStart": d, "jobLocationShort": [where], "supportedLocales": ["en_US"],
                             "jobContract": ["Permanent"]}}

    def search(url):
        body = json.loads(url.split("#", 1)[1])
        assert body["sortBy"] == "date"
        if body["location"] != "France":
            return {"totalJobs": 193, "jobSearchResult": [job(99, "11/25/26", "Italy-Milan ")]}
        return {"totalJobs": 12, "jobSearchResult": [job(i, "11/24/26") for i in range(10)] if body["pageNumber"] == 0
                else [job(i, "10/5/26") for i in (10, 11)]}

    f = FakeFetcher({"/search/": page, "/services/recruiting/v1/jobs": search, "/job/": "<html><main>Deep learning</main></html>"})
    pg = list(crawl_successfactors(f, "https://jobs.example.com/", CFG(date_preset="All dates"), set(), ScanState()))
    assert [len(p.jobs) for p in pg] == [10, 2] and pg[0].total == 2
    j = pg[0].jobs[0]
    assert j["url"] == "https://jobs.example.com/job/Data-Scientist-0/300000-en_US/" and j["title"] == "Data Scientist 0"
    assert j["location"] == "France-Lyon" and j["date"] == datetime(2026, 11, 24) and pg[1].jobs[0]["date"] == datetime(2026, 10, 5)
    assert any("location search 'France'" in n for n in f.notes)
    # Greiner (26 Nov 2026): its results name no language; '/job/…/1378473255-en_US/' opens 'You can't view this job
    # because it's not available at this time'. The website's own link: its brand's path, no language
    g = {"response": {"id": "1378473255", "urlTitle": "Pittston%2C-PA-Director-of-Commercial-Operations-PA-18640",
                      "unifiedStandardTitle": "Director of Commercial Operations", "brandUrl": "GPI", "jobLocationShort": ["Pittston, PA, US"]}}
    f = FakeFetcher({"/search/": page, "/services/recruiting/v1/jobs": lambda u: {"totalJobs": 1, "jobSearchResult": [g]},
                     "/job/": "<html><main>Commercial operations</main></html>"})
    pg = list(crawl_successfactors(f, "https://jobs.greiner.com/search?locale=en_US", CFG(date_preset="All dates"), set(), ScanState()))
    assert pg[0].jobs[0]["url"] == "https://jobs.greiner.com/GPI/job/Pittston%2C-PA-Director-of-Commercial-Operations-PA-18640/1378473255/"


def test_icims_rows():
    html = """<div class="iCIMS_JobsTable"><div class="row">
      <div class="col-xs-6 header right">Date de publication il y a 6 jours (10/06/2026 10:17 AM)</div>
      <div class="col-xs-12 title"><a href="https://x.icims.com/jobs/57287/ingenieur/job?in_iframe=1"><h3>Ingénieur traitement du signal H/F</h3></a></div>
      <div class="col-xs-12 description">Signal processing</div>
      <div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Job Locations</dt><dd class="iCIMS_JobHeaderData">FR-33-Merignac</dd></div>
      <div class="iCIMS_JobHeaderTag"><dt class="iCIMS_JobHeaderField">Type d’emploi</dt><dd class="iCIMS_JobHeaderData">CDI</dd></div>
      </div></div>"""
    f = FakeFetcher({"pr=0": html, "pr=1": "<div></div>", "/jobs/57287": "<html><main>full text</main></html>"})
    pages = list(crawl_icims(f, "https://x.icims.com/jobs/search?hashed=1&searchLocation=FR", CFG(date_preset="All dates"), set(), ScanState()))
    j = pages[0].jobs[0]
    assert j["url"] == "https://x.icims.com/jobs/57287/ingenieur/job" and j["location"] == "FR-33-Merignac"
    assert j["date"] == datetime(2026, 10, 6) and j["employment_type"] == "CDI"  # month first: 6 October, not 10 June
    assert "searchLocation=FR" in f.calls[0] and "hashed" not in f.calls[0]


def test_wordpress_rest():
    items = [{"id": 1, "date_gmt": f"{TODAY}T08:00:00", "link": "https://w.fr/offre/ai/", "title": {"rendered": "AI Engineer LLM &#038; ML (H/F)"},
              "content": {"rendered": "<p>" + "LLM " * 150 + "Localisation : Paris</p>"}, "excerpt": {"rendered": ""}},
             {"id": 2, "date_gmt": f"{OLD}T08:00:00", "link": "https://w.fr/offre/old/", "title": {"rendered": "Old"},
              "content": {"rendered": ""}, "excerpt": {"rendered": ""}}]
    f = FakeFetcher({"wp/v2/offre": lambda u: items})
    f.get = lambda url, **kw: (f.calls.append(url), R(url, js=items, headers={"X-WP-TotalPages": "1"}))[1]
    jobs = list(crawl_wordpress(f, ("https://w.fr/wp-json/", ["offre"]), CFG(), set(), ScanState()))[0].jobs
    assert jobs[0]["title"] == "AI Engineer LLM & ML (H/F)" and jobs[0]["location"] == "Paris"
    assert jobs[0]["date"].strftime("%Y-%m-%d") == TODAY and jobs[1]["date"].strftime("%Y-%m-%d") == OLD
    assert len(f.calls) == 1  # the old offer is not opened (DATE FIRST)
    # 3 pages of offers, newest first, the first ending before the range: finished there, and said (never 'fewer offers
    # than usual': Medianesysteme, 170 offers, 50 read)
    g = FakeFetcher({})
    g.get = lambda url, **kw: (g.calls.append(url), R(url, js=items, headers={"X-WP-TotalPages": "3"}))[1]
    st = ScanState()
    list(crawl_wordpress(g, ("https://w.fr/wp-json/", ["offre"]), CFG(), set(), st))
    assert st.stopped_by_date and len(g.calls) == 1, g.calls
    # U-Space (27 Nov 2026): no text, the place only in the offer's terms ('location-toulouse-aerospace-b612'): taken there
    items[:] = [{"id": 3, "date_gmt": f"{TODAY}T08:00:00", "link": "https://w.fr/job-offer/lead/", "title": {"rendered": "Tech Lead"},
                 "class_list": ["post-3", "job-offer", "type-job-offer", "contract-cdi", "location-toulouse-aerospace-b612"]}]
    f.calls.clear()
    jobs = list(crawl_wordpress(f, ("https://w.fr/wp-json/", ["offre"]), CFG(), set(), ScanState()))[0].jobs
    assert jobs[0]["location"] == "Toulouse Aerospace B612", jobs[0]["location"]
    assert "class_list" in f.calls[0]


def test_embedded_next_data():
    data = {"props": {"pageProps": {"jobs": [{"title": "Research Engineer", "slug": "/careers/jobs/research-engineer-123",
                                              "city": "Paris", "publishedAt": "2026-10-20"}]}}}
    soup = BeautifulSoup(f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>', "html.parser")
    j = embedded_jobs(soup, "https://eviden.com/fr/carrieres")
    assert len(j) == 1 and j[0]["url"] == "https://eviden.com/careers/jobs/research-engineer-123" and j[0]["date"].day == 20


def test_ai_page_reader_keeps_only_what_is_on_the_page(monkeypatch):
    from jobfinder import pagereader
    page = ("<html><head><title>Stages 2026</title></head><body><main><h1>Propositions de stages</h1>"
            "<h3>Stage M2 : Apprentissage profond pour la segmentation d'images médicales</h3>"
            "<p>Publié le 20/10/2026. Lieu : Paris. Encadrant : X.</p>"
            "<h3>Internship: robust speech recognition</h3><p>Posted: 2026-10-01</p>"
            "<a href='/files/stage-asr.pdf'>Sujet (PDF)</a></main></body></html>")
    answer = pagereader.PageOffers(offers=[
        pagereader.PageOffer(title="Stage M2 : Apprentissage profond pour la segmentation d'images médicales",
                             date_text="20/10/2026", location="Paris", contract="stage"),
        pagereader.PageOffer(title="Internship: robust speech recognition", link=0, date_text="2026-10-01"),
        pagereader.PageOffer(title="Invented offer about quantum gravity", date_text="2026-10-25")])
    monkeypatch.setattr(pagereader, "call_json", lambda *a, **k: answer)
    f = FakeFetcher({"/files/stage-asr.pdf": "not a pdf", "lab.fr/stages": page})
    f.get = (lambda g: lambda url, **kw: (lambda r: (setattr(r, "content", r.text.encode()), r)[1])(g(url)))(f.get)
    cfg = CFG(date_preset="All dates", _keys={}, _profile={**PROFILE_DEFAULT, "offer_types": ["internship"]})
    jobs = list(pagereader.read_page(f, "https://lab.fr/stages", cfg, set(), ScanState()))[0].jobs
    assert [j["title"][:20] for j in jobs] == ["Stage M2 : Apprentis", "Internship: robust s"]  # the invented one is dropped
    assert jobs[0]["date"] == datetime(2026, 10, 20) and "jboffer=" in jobs[0]["url"] and jobs[0]["location"] == "Paris"
    assert jobs[1]["url"] == "https://lab.fr/files/stage-asr.pdf" and jobs[1]["date"] == datetime(2026, 10, 1)


def test_shared_template_date_is_not_trusted():
    from jobfinder.adapters import _raw, distrust_shared_dates
    d = datetime(2022, 2, 10)
    jobs = [_raw(t, f"https://x.com/jobs/{i}", date=d, date_conf=0.8, date_source="html meta article:published_time")
            for i, t in enumerate(["Data Scientist", "Lead Data Engineer", "Expert Data Scientist"])]
    assert all(j["date_conf"] < 0.5 for j in distrust_shared_dates(jobs))  # -> 'unknown', checked later
    api = [_raw(t, f"https://x.com/jobs/{i}", date=d, date_conf=0.9, date_source="workday posting startDate")
           for i, t in enumerate(["A role", "B role", "C role"])]
    assert all(j["date_conf"] == 0.9 for j in distrust_shared_dates(api))  # the same day from an API is real


def test_a_full_teamtailor_feed_is_completed_from_the_career_pages():
    # jobs.rss holds the 100 newest offers (BearingPoint: 140 on its pages): when its oldest one is still inside the range,
    # the rest is read on the career site's 'show more' pages (Turbo streams: the cards inside <template> tags)
    item = lambda i: (f"<item><title>Ingénieur IA {i} H/F</title><description>{'Texte ' * 100}</description>"
                      f"<pubDate>{TODAY}</pubDate><link>https://jobs.x.fr/jobs/{1000 - i}-ingenieur-ia-{i}</link>"
                      "<tt:locations><tt:location><tt:city>Paris</tt:city><tt:country>France</tt:country></tt:location>"
                      "</tt:locations></item>")
    rss = ('<?xml version="1.0"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>'
           + "".join(item(i) for i in range(100)) + "</channel></rss>")
    more = ('<turbo-stream action="append" target="jobs_list_container"><template><li><a href="https://jobs.x.fr/jobs/5-'
            'ingenieur-vision-h-f">Ingénieur Vision (H/F)</a><div><span>R&amp;D</span><span>Lyon</span></div></li></template></turbo-stream>')
    f = FakeFetcher({"jobs.rss": rss, "show_more?page=6": more, "show_more?page=7": "", "/jobs/5-": "<html><body>x</body></html>"})
    jobs = [j for pg in crawl_feed(f, ("https://jobs.x.fr/jobs.rss", "teamtailor"), CFG(), set(), ScanState()) for j in pg.jobs]
    assert len(jobs) == 101 and jobs[-1]["title"] == "Ingénieur Vision (H/F)" and jobs[-1]["location"] == "Lyon"
    # the feed's oldest offer is already outside the range: nothing it left out can be inside it
    old = rss.replace(f"<pubDate>{TODAY}</pubDate>", f"<pubDate>{OLD}</pubDate>")
    f = FakeFetcher({"jobs.rss": old})
    assert sum(len(pg.jobs) for pg in crawl_feed(f, ("https://jobs.x.fr/jobs.rss", "teamtailor"), CFG(), set(), ScanState())) == 100
    assert not any("show_more" in u for u in f.calls)


def test_a_lever_board_gives_each_offer_s_sections_and_the_company_s_name_and_its_european_boards_are_read():
    """10 Dec 2026, jobs.lever.co/safran-ai: Lever's 'lists' (the tasks, the profile wanted: 5,500 characters) were not read,
    and the company was its board's id ('safran-ai'); boards on Lever's European servers were not recognised."""
    from jobfinder.adapters import ScanState, crawl_lever, detect_from_url
    assert detect_from_url("https://jobs.lever.co/safran-ai") == ("lever", "safran-ai")
    assert detect_from_url("https://jobs.eu.lever.co/acme/123") == ("lever", "eu:acme")
    offer = {"id": "3ff52c39", "text": "Stage - Data Scientist (H/F)", "hostedUrl": "https://jobs.lever.co/safran-ai/3ff52c39",
             "applyUrl": "https://jobs.lever.co/safran-ai/3ff52c39/apply", "createdAt": 1762300800000,
             "categories": {"location": "Paris", "allLocations": ["Paris", "Rennes"], "commitment": "Stage", "team": "R&D"},
             "descriptionPlain": "Safran.AI développe des IA pour la défense.",
             "lists": [{"text": "Vos missions", "content": "<li>Entraîner des modèles PyTorch</li><li>Les déployer</li>"},
                       {"text": "Votre profil", "content": "<li>Master en IA</li>"}],
             "additionalPlain": "Votre parcours de recrutement : 3 entretiens."}
    asked = []

    class F:
        def get(self, url):
            asked.append(url)
            return type("R", (), {"url": url, "json": lambda self: [offer]})()

        def note(self, *a):
            pass
    for board in ("safran-ai", "eu:acme"):
        jobs = [j for pg in crawl_lever(F(), board, {"max_pages": 3}, set(), ScanState()) for j in pg.jobs]
    assert asked[0].startswith("https://api.lever.co/v0/postings/safran-ai?") and asked[1].startswith("https://api.eu.lever.co/v0/postings/acme?")
    d = jobs[0]["description"]
    assert d.index("Safran.AI développe") < d.index("Vos missions") < d.index("Entraîner des modèles PyTorch") \
        < d.index("Votre profil") < d.index("Master en IA") < d.index("Votre parcours de recrutement")
    assert jobs[0]["employer"] == "" and jobs[0]["location"] == "Paris ; Rennes"  # the company: the source's name


def test_accenture_s_offers_are_read_from_its_own_search_service_all_pages_newest_first():
    """11 Dec 2026: Accenture's page was taken for Workday (its only Workday link: the candidates' sign-in page) and Workday
    refuses the app; its page asks Accenture's own search service, which answers: 166 offers in France, 100 a request."""
    from jobfinder.adapters import ScanState, crawl_accenture, detect_from_url
    assert detect_from_url("https://www.accenture.com/fr-fr/careers/jobsearch") == ("accenture", "fr-fr")
    assert detect_from_url("https://www.accenture.com/fr-fr/about/company-index") is None
    asked = []

    def doc(i):
        return {"title": f"Ingénieur IA {i}", "jobDetailUrl": f"https://www.accenture.com/{{0}}/careers/jobdetails?id=R{i}_fr-fr",
                "location": ["Paris"], "country": "France", "updateDate": "2026-12-10T02:48:06.862-08:00",
                "jobDescriptionClean": "Concevoir des modèles.", "qualificationClean": "Master en IA.", "requisitionId": f"R{i}"}

    class F:
        def request(self, method, url, files=None, headers=None):
            form = {k: v[1] for k, v in files.items()}
            asked.append((method, url, form["startIndex"], form["jobCountry"], form["countrySite"]))
            start = int(form["startIndex"])
            docs = [doc(i) for i in range(start, min(start + 100, 150))]
            return type("R", (), {"json": lambda self: {"data": docs, "totalHits": {"total": 150}}})()
    jobs = [j for pg in crawl_accenture(F(), "fr-fr", {"max_pages": 10}, set(), ScanState()) for j in pg.jobs]
    assert [a[2] for a in asked] == ["0", "100"] and asked[0][:2] == ("POST", "https://www.accenture.com/api/accenture/elastic/findjobs")
    assert asked[0][3:] == ("France", "fr-fr") and len(jobs) == 150
    assert jobs[0]["url"] == "https://www.accenture.com/fr-fr/careers/jobdetails?id=R0_fr-fr" and jobs[0]["employer"] == "Accenture"
    assert jobs[0]["description"] == "Concevoir des modèles. Master en IA." and jobs[0]["date"] is not None


def test_eightfold_s_newer_career_sites_are_read_with_their_dates_and_descriptions():
    """11 Dec 2026, NVIDIA: Workday refuses the app, its own site jobs.nvidia.com (Eightfold's newer 'pcsx' service)
    answers: 19 offers in France, each with its posting date ('postedTs') and its description (position_details)."""
    from urllib.parse import parse_qs, urlparse
    from jobfinder.adapters import ScanState, _pcsx_arg, crawl_eightfold_pcsx
    page = '<html><script>const viewHTMLNamespace = "pcsx_view";</script><link href="https://eightfold.ai/x.css"></html>'
    assert _pcsx_arg("https://jobs.nvidia.com/careers", page) == "https://jobs.nvidia.com|nvidia.com"
    assert _pcsx_arg("https://jobs.acme.com/careers", "<html>eightfold</html>") is None
    asked = []

    class F:
        def get(self, url):
            asked.append(url)
            q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
            if "/position_details" in url:
                body = {"data": {"jobDescription": f"<p>Train LLMs {q['position_id']}</p>"}}
            else:
                start = int(q["start"])
                body = {"data": {"count": 12, "positions": [
                    {"id": 900 + i, "name": f"Senior Deep Learning Engineer {i}", "locations": ["France, Courbevoie"],
                     "postedTs": 1796947200, "positionUrl": f"/careers/job/{900 + i}", "department": "AI"}
                    for i in range(start, min(start + 10, 12))]}}
            return type("R", (), {"url": url, "json": lambda self: body})()

        def note(self, *a):
            pass
    cfg = {"max_pages": 5, "max_details_per_source": 50, "_profile": {"keywords": ["deep learning"]}}
    jobs = [j for pg in crawl_eightfold_pcsx(F(), "https://jobs.nvidia.com|nvidia.com", cfg, set(), ScanState()) for j in pg.jobs]
    searches = [parse_qs(urlparse(u).query) for u in asked if "/search" in u]
    assert [s["start"] for s in searches] == [["0"], ["10"]] and searches[0]["domain"] == ["nvidia.com"]
    assert searches[0]["sort_by"] == ["timestamp"] and len(jobs) == 12
    assert jobs[0]["url"] == "https://jobs.nvidia.com/careers/job/900" and jobs[0]["date"] is not None
    assert jobs[0]["description"] == "Train LLMs 900"


def test_a_blocked_platform_address_is_read_on_the_company_s_own_career_site(monkeypatch):
    """11 Dec 2026: NVIDIA's, DXC's and Kyndryl's Workday boards refuse the app; their own career sites answer it. The
    address is read there FIRST (OWN_SITES), Workday never asked (16 Dec: Renault's Workday read first spent Workday's
    patience, 13 other Workday websites refused); offers left out by their title still mean the site was read."""
    from jobfinder import crawler
    from jobfinder.adapters import Page, ScanState, _raw
    from jobfinder.web import AccessError
    monkeypatch.setitem(crawler.OWN_SITES, "acme.wd3.myworkdayjobs.com", "https://jobs.acme.com/careers")
    read = []

    def fake(f, url, cfg, known, st):
        read.append(url)
        if "myworkdayjobs" in url:
            raise AccessError("access_restricted: HTTP 429 - Workday's anti-bot protection refused every request")
        st.platform = "pcsx"
        yield Page("p1", url, [_raw("Senior Deep Learning Engineer", "https://jobs.acme.com/careers/job/1")], ordered=False)
    monkeypatch.setattr(crawler, "_crawl_source", fake)

    class N:
        notes = []

        def note(self, m):
            self.notes.append(m)
    st = ScanState()
    jobs = [j for pg in crawler.crawl_source(N(), "https://acme.wd3.myworkdayjobs.com/External", {"jobspy": False}, set(), st)
            for j in pg.jobs]
    assert read == ["https://jobs.acme.com/careers"] and len(jobs) == 1
    assert st.platform == "pcsx (read at jobs.acme.com instead of this address)"
    # its offers all left out by their title: read all the same, not 'blocked'
    def left_out(f, url, cfg, known, st):
        if "myworkdayjobs" in url:
            raise AccessError("access_restricted: HTTP 429")
        st.skipped = 2
        return iter(())
    monkeypatch.setattr(crawler, "_crawl_source", left_out)
    assert list(crawler.crawl_source(N(), "https://acme.wd3.myworkdayjobs.com/External", {"jobspy": False}, set(), ScanState())) == []
    # its own site gives nothing at all: the address itself is read (here refused: blocked, with Workday's reason)
    read.clear()

    def empty_own(f, url, cfg, known, st):
        read.append(url)
        if "myworkdayjobs" in url:
            raise AccessError("access_restricted: HTTP 429")
        return iter(())
    monkeypatch.setattr(crawler, "_crawl_source", empty_own)
    with pytest.raises(AccessError):
        list(crawler.crawl_source(N(), "https://acme.wd3.myworkdayjobs.com/External", {"jobspy": False}, set(), ScanState()))
    assert read == ["https://jobs.acme.com/careers", "https://acme.wd3.myworkdayjobs.com/External"]
    # a site that is not in the table: still blocked
    with pytest.raises(AccessError):
        list(crawler.crawl_source(N(), "https://other.wd3.myworkdayjobs.com/External", {"jobspy": False}, set(), ScanState()))


def test_renault_s_offers_are_read_from_its_own_site_s_service_for_france():
    """11 Dec 2026: Renault's Workday board refuses the app; renaultgroup.com mirrors its offers through its own service
    (GetWorkdayJobsList, the page's own query): 290 offers in France, 100 a request, each with its date and city."""
    from jobfinder.adapters import ScanState, crawl_renault, detect_from_url
    assert detect_from_url("https://www.renaultgroup.com/carrieres-renault/nos-offres-monde/") == ("renault", "fr")
    asked = []

    class F:
        def post_json(self, url, q):
            asked.append((url, q["variables"]["country"], q["variables"]["page"], q["variables"]["limit"]))
            page = q["variables"]["page"]
            nodes = [{"id": f"j{page}{i}", "start_date": "2026-12-10", "title": f"Ingénieur IA {page}-{i}", "country": "France",
                      "city": "Guyancourt", "contract_type": "Salarié - CDI",
                      "job_posting_url": f"https://alliancewd.wd3.myworkdayjobs.com/renault-group-careers/job/Guyancourt/IA_{page}{i}"}
                     for i in range(3)]
            body = {"workdayJobs": {"nodes": nodes, "workdayJobPagination": {"total": 6, "totalPage": 2,
                                                                              "nextPage": 2 if page == 1 else None}}}
            return type("R", (), {"json": lambda self: body})()
    jobs = [j for pg in crawl_renault(F(), "fr", {"max_pages": 10, "site_filter_location": "France"}, set(), ScanState())
            for j in pg.jobs]
    assert asked == [("https://www.renaultgroup.com/api/fetch/", ["France"], 1, 100),
                     ("https://www.renaultgroup.com/api/fetch/", ["France"], 2, 100)]
    assert len(jobs) == 6 and jobs[0]["location"] == "Guyancourt, France" and jobs[0]["date"] is not None
    assert jobs[0]["employer"] == "Renault Group"


def test_an_eightfold_site_moved_to_eightfold_s_newer_service_is_read_there_for_the_company_its_page_names():
    """18 Dec 2026, STMicroelectronics: stmicroelectronics.eightfold.ai's old service answers 403 (reported 'Blocked'); its
    page uses the newer 'pcsx' service and names the company 'stmicroelectronics.com' (239 offers in France)."""
    from urllib.parse import parse_qs, urlparse
    from jobfinder.adapters import ScanState, _pcsx_arg, crawl_eightfold
    page = ('<html><link href="https://static.vscdn.net/eightfold.css"><div id="pcsx"></div>'
            '<code id="pcsx-data" style="display:none;" data-nosnippet>{&#34;domain&#34;: &#34;stmicroelectronics.com&#34;, '
            '&#34;configs&#34;: {}}</code></html>')  # (its quotes written as entities, as the real page does)
    assert _pcsx_arg("https://stmicroelectronics.eightfold.ai/careers", page) == \
        "https://stmicroelectronics.eightfold.ai|stmicroelectronics.com"
    f = FakeFetcher({"/api/pcsx/position_details": {"data": {"jobDescription": "<p>Vision par ordinateur</p>"}},
                     "/api/pcsx/search": {"data": {"count": 1, "positions": [
                         {"id": 5, "name": "CDI - Ingénieur vision par ordinateur F/H", "locations": ["Crolles, France"],
                          "postedTs": 1797532248, "positionUrl": "/careers/job/5"}]}},
                     "/careers": page})
    jobs = [j for pg in crawl_eightfold(f, "https://stmicroelectronics.eightfold.ai", CFG(), set(), ScanState()) for j in pg.jobs]
    search = parse_qs(urlparse(next(u for u in f.calls if "/api/pcsx/search" in u)).query)
    assert search["domain"] == ["stmicroelectronics.com"] and not any("/api/apply/v2" in u for u in f.calls)
    assert [j["url"] for j in jobs] == ["https://stmicroelectronics.eightfold.ai/careers/job/5"]
    assert jobs[0]["description"] == "Vision par ordinateur" and jobs[0]["date"] is not None


def test_oracle_recruiting_cloud_offers_are_read_in_france_newest_first_with_their_descriptions():
    """18 Dec 2026, Expleo: its iCIMS site answers 504; careers.expleo.com links its Oracle Recruiting Cloud site, whose
    service gives 435 offers in France (its own 'France' place), newest first, the description in the details."""
    from jobfinder.adapters import ScanState, crawl_oracle, detect_from_page, detect_from_url
    site = "https://iacfgs.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/fr/sites/Expleo/jobs"
    assert detect_from_url(site) == ("oracle", "https://iacfgs.fa.ocs.oraclecloud.com|Expleo|fr")
    page = f'<html><script>var jobsUrl = "{site}";</script><a href="/fr/nous-rejoindre/">Rejoindre</a></html>'
    assert detect_from_page(None, "https://careers.expleo.com/fr/", page) == ("oracle", "https://iacfgs.fa.ocs.oraclecloud.com|Expleo|fr")
    recent = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    def reqs(url):
        if url.endswith("limit=1"):
            return {"items": [{"locationsFacet": [{"Id": 11, "Name": "Toulouse, France"}, {"Id": 7, "Name": "France"}]}]}
        offset = int(url.rsplit("offset=", 1)[1])
        return {"items": [{"TotalJobsCount": 201, "requisitionList": [
            {"Id": str(1000 + i), "Title": f"Ingénieur data H/F {i}", "PostedDate": recent, "PrimaryLocation": "Toulouse, France",
             "PrimaryLocationCountry": "FR", "secondaryLocations": [{"Name": "Paris, France"}], "WorkplaceTypeCode": "ORA_ON_SITE"}
            for i in range(offset, min(offset + 200, 201))]}]}
    f = FakeFetcher({"recruitingCEJobRequisitionDetails": {"items": [{"ExternalDescriptionStr": "<p>Pipelines de données</p>",
                                                                       "ExternalQualificationsStr": "<p>Python</p>"}]},
                     "recruitingCEJobRequisitions": reqs,
                     "/sites/Expleo/jobs": "<html><script>siteNumber: 'CX_1001'</script></html>"})
    cfg = {**CFG(), "site_filter_location": "France", "max_details_per_source": 3}
    jobs = [j for pg in crawl_oracle(f, "https://iacfgs.fa.ocs.oraclecloud.com|Expleo|fr", cfg, set(), ScanState()) for j in pg.jobs]
    lists = [u for u in f.calls if "recruitingCEJobRequisitions?" in u and "limit=200" in u]
    assert len(jobs) == 201 and len(lists) == 2 and all("siteNumber=CX_1001" in u and "selectedLocationsFacet=7" in u for u in lists)
    assert "sortBy=POSTING_DATES_DESC" in lists[0] and lists[1].endswith("offset=200")
    assert jobs[0]["url"] == "https://iacfgs.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/fr/sites/Expleo/job/1000"
    assert jobs[0]["location"] == "Toulouse, France ; Paris, France" and jobs[0]["date"] is not None
    assert "Pipelines de données" in jobs[0]["description"] and "Python" in jobs[0]["description"]
    assert sum(1 for u in f.calls if "Details" in u) == 3  # the job-page budget
