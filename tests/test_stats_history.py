"""The statistics history (the user's request, 24 Dec 2026): every time statistics are computed they are stored (the end of
every scan, every market computation), two stored runs are compared with deterministic insights (no AI call), and the
user can delete one, several or all of them."""
import ast
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import market, store

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 24, 12)


@pytest.fixture
def s():
    engine = create_engine("sqlite://")
    store.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        yield session


def fact(title, company, skills=(), gaps=(), match=75, website="e.com", relevant=True):
    return {"title": title, "company": company, "city": "Paris", "website": website, "relevant": relevant, "score": 85,
            "match": match, "skills": list(skills), "gaps": list(gaps), "contract_type": "CDI", "model": "gemini / flash"}


def run(facts, when, kind="scan", **extra):
    return SimpleNamespace(id=id(facts), kind=kind, created=when, data={**market.figures(facts), **extra})


def two_scans():
    """10 Dec: 10 relevant offers (2 robotics); 24 Dec: 12 (4 robotics), PyTorch and the Kubernetes gap rising, d.com
    giving no offer any more, a.com / b.com / c.com giving none twice."""
    a = ([fact("Robotics Engineer", f"R{i}", ["Python"] + ["PyTorch"] * (i < 3), ["Kubernetes"] * (i < 2), website="d.com")
          for i in range(2)]
         + [fact("Computer Vision Engineer", f"C{i}", ["Python"] + ["PyTorch"] * (i < 1), website="d.com") for i in range(3)]
         + [fact("Computer Vision Engineer", "C3", ["Python"])]
         + [fact("Machine Learning Engineer", f"M{i}", ["Python"]) for i in range(4)])
    for f, m in zip(a, [75] * 9 + [15]):  # average 69, 90 % at 70 or more
        f["match"] = m
    b = ([fact("Ingénieur robotique ROS2", f"R{i}", ["Python", "PyTorch"], ["Kubernetes"]) for i in range(4)]
         + [fact("Computer Vision Engineer", f"C{i}", ["Python"] + ["PyTorch"] * (i < 2)) for i in range(4)]
         + [fact("Machine Learning Engineer", f"M{i}", ["Python"]) for i in range(4)])
    for f, m in zip(b, [80] * 11 + [20]):  # average 75, 92 % at 70 or more
        f["match"] = m
    sites = lambda zero: {"sites": {"total": 5, "read": 5, "with_offers": 5 - len(zero), "zero": len(zero), "errors": 0},
                          "zero_sites": zero, "error_sites": []}
    return (run(a, datetime(2026, 12, 10, 9), duration_s=1200, **sites(["a.com", "b.com", "c.com"])),
            run(b, datetime(2026, 12, 24, 9), duration_s=1300, **sites(["a.com", "b.com", "c.com", "d.com"])))


def test_role_families_from_the_title_and_contracts_as_stated():
    assert market.family("Ingénieur robotique ROS2") == "Robotics"
    assert market.family("Robotics Perception Engineer") == "Robotics"  # robotics first, perception is vision too
    assert market.family("Ingénieur IA – Vision embarquée") == "Computer vision"
    assert market.family("Research Engineer, Audio ML") == "Audio & speech"
    assert market.family("LLM Agents Engineer") == "LLM & AI agents"
    assert market.family("Data Scientist – Risque de crédit") == "Data science & risk"
    assert market.family("Machine Learning Engineer") == "Machine learning"
    assert market.family("Data Engineer") == "Other" and market.family("Agent de maîtrise") == "Other"
    assert market.contract_type("", "Ingénieur IA (CDI)") == "CDI"
    assert market.contract_type("Fixed-term", "ML Engineer") == "CDD"
    assert market.contract_type("", "ML Engineer", "Poste en CDD de 12 mois, puis CDI") == "CDD"  # the first one named
    assert market.contract_type("", "ML Engineer", "", "internship") == "Internship"
    assert market.contract_type("", "ML Engineer", "Rejoignez-nous") == "Not stated"


def test_a_scan_stores_its_own_figures_at_its_end(s):
    a = store.Source(url="https://a.com/jobs", label="A", status="completed")
    b = store.Source(url="https://www.b.com/careers", label="", status="completed")  # read, no offer
    c = store.Source(url="https://c.com", label="C", status="failed", last_error="HTTP 503")
    s.add_all([a, b, c])
    s.add(store.CVDocument(name="cv.pdf", text="Python, PyTorch, OpenCV", status="ok", enabled=True))
    s.commit()
    job = lambda uid, title, status, score=None, match=None, skills=(), desc="": store.Job(
        uid=uid, source_id=a.id, title=title, employer="Acme" if uid != "j2" else "Valeo", city="Paris", status=status,
        relevance_score=score, match_score=match, description=desc, relevance_json={"skills": list(skills)} if score else None,
        best_cv="cv.pdf", extra={"ai_model": "groq / llama"} if score else {})
    s.add_all([job("j1", "Ingénieur robotique ROS2 (CDI)", "relevant", 85, 78, ["ROS 2", "C++", "Python"],
                   "Vous développerez en ROS 2, C++ et Python."),
               job("j2", "Computer Vision Engineer", "relevant", 80, 64, ["PyTorch", "OpenCV"], "PyTorch, OpenCV. CDD de 12 mois."),
               job("j3", "Sales manager", "excluded", 10),
               job("j4", "ML Engineer", "out_of_range", 90),  # outside the date range: never counted
               job("j5", "ML Engineer", "candidate")])
    s.commit()
    t0 = datetime(2026, 12, 24, 10)
    row = market.record_scan(s, {"started": t0, "finished": t0 + timedelta(minutes=20), "pages": 50}, {"calls": 12}, now=NOW)
    d = row.data
    assert row.kind == "scan" and row.created == NOW and s.query(store.StatsRun).count() == 1
    assert (d["offers"], d["analysed"], d["relevant"]) == (4, 3, 2)
    assert d["status"] == {"relevant": 2, "excluded": 1, "candidate": 1}
    assert d["families"] == [["Robotics", 1, 1], ["Computer vision", 1, 1], ["Machine learning", 1, 0], ["Other", 1, 0]]
    assert d["contract_types"] == [["CDD", 1], ["CDI", 1]]
    assert d["skill_gaps"] == [["C++", 1], ["ROS 2", 1]]  # the skills the CV does not mention
    assert d["match"] == {"n": 2, "avg": 71.0, "median": 71.0, "ge70": 50}
    assert d["sites"] == {"total": 3, "read": 2, "with_offers": 1, "zero": 1, "errors": 1}
    assert d["zero_sites"] == ["b.com"] and d["error_sites"] == ["C"] and d["websites"] == [["A", 4, 2]]
    assert d["duration_s"] == 1200 and d["ai_calls"] == 12 and d["models"] == [["groq / llama", 3]]
    assert {x[0] for x in d["top_companies"]} == {"Acme", "Valeo"}


def test_a_scan_that_read_nothing_stores_nothing(s):
    assert market.record_scan(s, {}, {}) is None and s.query(store.StatsRun).count() == 0


def test_the_app_stores_every_scan_s_figures_when_it_ends():
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    fns = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body
           if isinstance(n, ast.FunctionDef) and n.name in ("start_scan", "_scan_and_record")}
    assert "target=_scan_and_record" in fns["start_scan"]
    body = fns["_scan_and_record"]
    assert body.index("run_scan(") < body.index("market.record_scan(s, prog.snap()[0], dict(llm.USAGE))")


def test_every_market_computation_is_stored(s):
    assert market.compute_snapshot(s, NOW) is None  # no analysed offer: nothing stored
    s.add(store.MarketOffer(uid="m1", seen=NOW - timedelta(days=1), title="Robotics Engineer", company="Wandercraft",
                            relevant=True, score=90, match=80, data={"skills": ["ROS"], "website": "Wandercraft"}))
    s.commit()
    assert market.compute_snapshot(s, NOW).kind == "market"
    assert market.compute_snapshot(s, NOW + timedelta(hours=1), kind="manual").kind == "manual"
    assert market.run_if_due(s, NOW + timedelta(days=2), force=True) is not None  # asked by a scan
    assert market.run_if_due(s, NOW + timedelta(days=3)) is None  # the 15-day schedule waits
    rows = market.runs(s)
    assert [r.kind for r in rows] == ["market", "manual", "market"]
    assert rows[0].data["families"] == [["Robotics", 1, 1]] and rows[0].data["v"] == 2
    assert not market.due(s, NOW + timedelta(days=16)) and market.due(s, NOW + timedelta(days=17, hours=1))
    assert [r.kind for r in market.snapshots(s, 5)] == ["market", "manual", "market"]


def test_snapshots_stored_before_the_history_are_moved_into_it_and_still_shown(s):
    legacy = {"days": 15, "analysed": 8, "relevant": 5, "base": "relevant", "companies": 3, "avg_match": 71.0,
              "top_companies": [["Valeo", 2], ["Thales", 2], ["Safran", 1]], "top_skills": [["Python", 5], ["PyTorch", 4]],
              "skill_gaps": [["ROS", 3]], "cities": [["Paris", 3]], "websites": [["Valeo careers", 3]]}
    s.add(store.MarketStats(created=NOW - timedelta(days=20), period_start=NOW - timedelta(days=35),
                            period_end=NOW - timedelta(days=20), data=legacy))
    s.commit()
    assert market.due(s, NOW - timedelta(days=10)) is False  # read before being moved
    rows = market.runs(s)
    assert len(rows) == 1 and rows[0].kind == "market" and s.query(store.MarketStats).count() == 0
    assert market.runs(s)[0].id == rows[0].id  # moved once
    v = market.view(rows[0].data)
    assert (v["offers"], v["base_n"], v["match"]["avg"]) == (8, 5, 71.0)
    assert v["websites"] == [["Valeo careers", 3, None]] and v["families"] == []
    new = run([fact("Computer Vision Engineer", "Valeo", ["Python", "PyTorch"], ["ROS"])] * 5, NOW, kind="market")
    cards = {m["label"]: m for m in market.metrics(rows[0].data, new.data, "market")}
    assert cards["Relevant"]["delta"] == 0 and cards["Average CV match"]["delta"] == 4.0
    assert cards["New companies"]["value"] is None  # the old snapshot kept only its top 15 companies
    assert market.new_companies(rows[0].data, new.data) is None
    assert "PyTorch asked in 100% of relevant offers (+20 pts)" in market.insights(rows[0], new)
    assert market.family_trend([rows[0], new]) == [[NOW, "Computer vision", 5]]  # no families before the history


def test_two_runs_compared():
    a, b = two_scans()
    cards = {m["label"]: (m["value"], m["delta"]) for m in market.metrics(a.data, b.data, "scan")}
    assert cards["Offers"] == (12, 2) and cards["Relevant"] == (12, 2) and cards["Average CV match"] == (75.0, 6.0)
    assert cards["Match ≥ 70"] == (92, 2) and cards["Companies"] == (12, 2)
    assert cards["Websites with 0 offers"] == (4, 1) and cards["Duration"] == (1300, 100) and cards["AI calls"] == (None, None)
    assert [m["label"] for m in market.metrics(None, b.data, "scan")][:2] == ["Offers", "Relevant"]
    assert all(m["delta"] is None for m in market.metrics(None, b.data, "scan"))
    assert market.shift(a.data, b.data) == ([["PyTorch", 50, 20]], [])
    assert market.shift(a.data, b.data, "skill_gaps") == ([["Kubernetes", 33, 13]], [])
    assert market.new_companies(a.data, b.data) == ["R2", "R3"]
    assert market.stopped_sites(a.data, b.data) == ["d.com"]
    assert market.zero_both(a.data, b.data) == ["a.com", "b.com", "c.com"]
    assert market.family_counts(b.data) == {"Robotics": 4, "Computer vision": 4, "Machine learning": 4}
    assert market.family_trend([b, a])[:3] == [[a.created, "Robotics", 2], [a.created, "Computer vision", 4],
                                                [a.created, "Machine learning", 4]]


def test_insights_are_short_ranked_and_only_from_the_stored_figures():
    a, b = two_scans()
    want = ["Robotics offers ×2 since 10 Dec", "Average CV match 75 (+6)", "PyTorch asked in 50% of relevant offers (+20 pts)",
            "Kubernetes missing from your CV, asked in 33% (+13 pts)", "1 website stopped giving offers: d.com",
            "2 new companies hiring: R2, R3", "3 websites gave 0 offers twice in a row"]
    assert market.insights(a, b, n=7) == want
    assert market.insights(a, b) == want[:5] and market.insights(a, b) == market.insights(a, b)  # deterministic
    assert market.insights(a, b, consecutive=False, n=7)[-1] == "3 websites gave 0 offers in both runs"
    assert market.insights(None, b) == ["Kubernetes missing from your CV, asked in 33%",
                                        "Computer vision: 4 of 12 relevant offers (33%)",
                                        "Python asked in 100% of relevant offers", "Average CV match 75",
                                        "4 websites gave 0 offers"]
    # a family that appears, one that halves, the relevant offers, a slower scan
    c = run([fact("Audio ML Engineer", f"A{i}") for i in range(3)] + [fact("Machine Learning Engineer", "M0")],
            datetime(2026, 12, 30, 9), duration_s=2400, **{k: b.data[k] for k in ("sites", "zero_sites", "error_sites")})
    out = market.insights(b, c, n=10)
    assert "3 Audio & speech offers, none on 24 Dec" in out and "Computer vision offers 0 (−4) since 24 Dec" in out
    assert "Relevant offers 4 (−8, −67%)" in out and "Scan took 40 min (+18 min)" in out
    assert all(len(x) <= 90 for x in out)


def test_deleting_runs_deletes_only_statistics(s):
    for k, kind in enumerate(("scan", "market", "manual")):
        s.add(store.StatsRun(kind=kind, created=NOW + timedelta(hours=k), data={"v": 2, "offers": k}))
    s.add_all([store.Application(title="ML Engineer", employer="Thales"), store.TrackedCV(tag="thales-ml-k3f9"),
               store.Job(uid="j1", title="ML Engineer"), store.MarketOffer(uid="m1", seen=NOW)])
    s.commit()
    first = market.runs(s)[-1]
    assert market.delete_runs(s, [first.id]) == 1
    assert [r.kind for r in market.runs(s)] == ["manual", "market"]  # gone from comparisons and trends
    assert market.default_pair(market.runs(s))[1].kind == "manual"
    assert market.delete_runs(s, []) == 0
    s.add(store.MarketStats(created=NOW, data={}))
    s.commit()
    assert market.delete_all_runs(s) == 3 and market.runs(s) == []
    assert market.default_pair([]) == (None, None)
    for model in (store.Application, store.TrackedCV, store.Job, store.MarketOffer):
        assert s.query(model).count() == 1, model


def test_the_default_comparison_is_the_latest_run_and_the_previous_one_of_its_kind():
    rows = [SimpleNamespace(id=i, kind=k) for i, k in enumerate(["manual", "scan", "scan", "market"])]
    a, b = market.default_pair(rows)
    assert (a.id, b.id) == (3, 0)  # 'manual' and '15 days' are both market snapshots
    a, b = market.default_pair(rows[1:])
    assert (a.id, b.id) == (2, 1)


def test_a_stored_run_stays_small(s):
    srcs = [store.Source(url=f"https://careers-{i}.some-long-company-name.example.com/jobs", label=f"Website number {i:04d}",
                         status="completed") for i in range(1500)]
    s.add_all(srcs)
    s.commit()
    s.add_all([store.Job(uid=f"u{i}", source_id=srcs[i % 300].id, title=f"Machine Learning Engineer {i}",
                         employer=f"Company {i:05d}", city=f"City {i % 400}", status="relevant", relevance_score=80,
                         match_score=70, description=f"skill{i} skill{i + 1} " * 3,
                         relevance_json={"skills": [f"skill{i}", f"skill{i + 1}"]}) for i in range(3000)])
    s.commit()
    row = market.record_scan(s, {}, {}, now=NOW)
    assert len(json.dumps(row.data)) <= market.MAX_JSON
    assert row.data["offers"] == 3000 and row.data["sites"]["zero"] == 1200 and len(row.data["top_skills"]) <= 40
    assert len(row.data["company_names"]) <= 300 and len(row.data["zero_sites"]) <= 300
