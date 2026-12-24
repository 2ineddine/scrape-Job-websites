"""What to do next (jobfinder/followup.py): the follow-up radar (portfolio opened by the company, or no answer after N
days), its ready email, today's best offers, and the interview prep whose quotes must be CV text."""
from datetime import date, datetime, timedelta
from urllib.parse import unquote

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import cvlib, followup, store
from jobfinder.store import Application, TrackedCV

TODAY = date(2026, 12, 24)


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    store.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as s:
        yield s


def _app(s, uid, employer, days_ago, status="applied", title="Data Scientist"):
    a = Application(job_uid=uid, title=title, employer=employer, url="https://jobs.example/" + (uid or employer),
                    applied_on=datetime.combine(TODAY - timedelta(days=days_ago), datetime.min.time()), status=status)
    s.add(a)
    s.commit()
    return a


def _tcv(s, tag, uid, employer):
    s.add(TrackedCV(tag=tag, job_uid=uid, employer=employer))
    s.commit()


def test_company_names_match_without_case_accents_or_legal_form():
    assert followup.same_company("Société Générale", "SOCIETE GENERALE SA")
    assert followup.same_company("Thales", "Thales Group")
    assert not followup.same_company("Thales", "Thales Alenia Space") and not followup.same_company("", "")


def test_an_application_is_linked_to_the_cv_sent_for_its_offer_else_for_its_company(session):
    _tcv(session, "thales-ml-aaaa", "j3", "Thales")
    _tcv(session, "thales-data-bbbb", "", "Thales")  # made on the CVs page for another Thales offer
    _tcv(session, "airbus-vision-cccc", "", "Airbus")
    tracked = session.query(TrackedCV).all()
    assert followup.linked_tags(_app(session, "j3", "Thales", 2), tracked) == ["thales-ml-aaaa"]
    assert followup.linked_tags(_app(session, "", "AIRBUS", 2), tracked) == ["airbus-vision-cccc"]
    assert followup.linked_tags(_app(session, "", "Valeo", 2), tracked) == []


def test_the_radar_shows_the_portfolio_opened_first_then_the_quiet_ones(session):
    _tcv(session, "thales-ml-aaaa", "j3", "Thales")
    visits = {"thales-ml-aaaa": {"visits": 2, "first": "2026-12-22T10:00", "last": "2026-12-23T15:10", "where": "Palaiseau"}}
    opened = _app(session, "j3", "Thales", 3)  # recent, but they looked
    quiet = _app(session, "j2", "Société Générale", 10)
    valeo = _app(session, "j4", "Valeo", 3)  # too recent, not opened: nothing to do
    _app(session, "", "Orange", 20, status="interview")  # past 'applied': nothing to chase
    rows = followup.radar(session.query(Application).all(), session.query(TrackedCV).all(), visits, 7, {}, TODAY)
    assert [(r["id"], r["reason"]) for r in rows] == [(opened.id, "opened"), (quiet.id, "quiet")]
    assert followup.reason_label(rows[0]) == "Portfolio opened 2×" and followup.reason_label(rows[1]) == "10 days, no answer"
    # followed up: gone until N more days pass, or until the company opens the portfolio again
    done = {str(opened.id): "2026-12-24", str(quiet.id): "2026-12-20"}
    assert followup.radar(session.query(Application).all(), session.query(TrackedCV).all(), visits, 7, done, TODAY) == []
    later = TODAY + timedelta(days=7)
    assert [r["id"] for r in followup.radar(session.query(Application).all(), session.query(TrackedCV).all(), visits, 7,
                                            done, later)] == [quiet.id, opened.id, valeo.id]  # all quiet now, the oldest first
    visits["thales-ml-aaaa"]["last"] = "2026-12-26T09:00"  # opened again after the follow-up
    assert followup.radar(session.query(Application).all(), session.query(TrackedCV).all(), visits, 7, done,
                          TODAY + timedelta(days=2))[0]["reason"] == "opened"


def test_the_follow_up_email_says_only_what_the_app_knows():
    fr = followup.followup_email("Data Scientist – Risque de crédit (H/F)", "Société Générale", date(2026, 12, 14),
                                 {"first_name": "Zineddine", "last_name": "B", "civility": "M."})
    assert fr["subject"] == "Suivi de ma candidature – Data Scientist – Risque de crédit (H/F)"
    assert "le 14/12/2026" in fr["body"] and "chez Société Générale" in fr["body"] and fr["body"].endswith("Zineddine B")
    assert "ravi d'échanger" in fr["body"] and fr["url"].startswith("mailto:?subject=")
    assert unquote(fr["url"].split("&body=")[1]) == fr["body"]
    en = followup.followup_email("Machine Learning Engineer", "Thales", date(2026, 12, 21), {"name": "Z B"}, opened=True,
                                 to="hr@thales.example")
    assert en["subject"].startswith("Following up on my application") and "on 21 December 2026" in en["body"]
    assert en["url"].startswith("mailto:hr@thales.example?") and "portfolio" not in en["body"].lower()
    assert "(e)" in followup.followup_email("Ingénieur IA", "", None)["body"]  # civility not given: both forms


def test_today_s_best_are_fresh_strong_offers_not_applied_to():
    rows = [dict(uid="a", status="relevant", relevance=90, match=None, published="2026-12-24", applied=False, closed=False),
            dict(uid="b", status="relevant", relevance=95, match=90, published="2026-12-01", applied=False, closed=False),
            dict(uid="c", status="relevant", relevance=99, match=99, published="2026-12-24", applied=True, closed=False),
            dict(uid="d", status="relevant", relevance=99, match=99, published="", online_since="2026-12-23 (1 day)",
                 applied=False, closed=True),
            dict(uid="e", status="review", relevance=99, match=99, published="2026-12-24", applied=False, closed=False),
            dict(uid="f", status="relevant", relevance=60, match=50, published="", online_since="", applied=False,
                 closed=False)]
    best = followup.best_today(rows, 3, TODAY)
    assert [r["uid"] for r in best] == ["a", "b", "f"]  # a fresh 90 beats an old 95; applied, closed, to-check left out
    assert best[0]["score"] == followup.best_score(90, None, 0) == 0.45 * 90 + 0.35 * 90 + 20


def test_the_interview_prep_keeps_only_quotes_that_are_cv_text():
    cv = "Data Scientist\n- Trained YOLOv8 detectors on 12,000 images (mAP 0.81)\n- Deployed a FastAPI service on Docker"
    answer = {"questions": [
        {"q": "Tell us about object detection.", "quotes": ["trained  YOLOv8 detectors on 12,000 images",
                                                             "Led a team of 10 engineers"], "tip": "Start with the metric."},
        {"q": "Kubernetes experience?", "quotes": ["Kubernetes in production"], "tip": "Say it is a gap."},
        {"q": "", "quotes": [], "tip": ""}]}
    items = followup.checked_prep(answer, cv)
    assert items == [{"q": "Tell us about object detection.", "quotes": ["trained  YOLOv8 detectors on 12,000 images"],
                      "tip": "Start with the metric."},
                     {"q": "Kubernetes experience?", "quotes": [], "tip": "Say it is a gap."}]
    md = followup.prep_markdown(items)
    assert "(not in your CV)" in md and "Led a team" not in md and "\n\n*Start with the metric.*" in md
    assert "COPIED WORD FOR WORD" in followup.prep_prompt("ML Engineer", "Thales", "offer", cv, "EN")
    calls = []

    def ask(prompt, schema, system):  # one AI call, answered through the schema llm.call_json validates with
        calls.append(prompt)
        return schema.model_validate(answer | {"questions": answer["questions"][:2]})
    assert followup.interview_prep("ML Engineer", "Thales", "offer", cv, "FR", ask) == items and len(calls) == 1
    assert "in French" in calls[0]


def test_a_cv_made_gets_its_own_tag_and_fill_takes_the_latest(tmp_path, session, monkeypatch):
    """One tag per company and CV (cvlib.make_tracked_cv since 24 Dec 2026): the same CV asked again for an offer gives
    back its record and tag, another CV gets its own tag; 'Open and fill' attaches the offer's CV made or picked last,
    which the follow-up radar links to the application."""
    monkeypatch.setattr(cvlib, "OUT_DIR", tmp_path / "out")

    def fake_build(v, out, link="", url="", body=None, qr_link=""):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF")
        return out
    monkeypatch.setattr(cvlib, "build_pdf", fake_build)
    src = tmp_path / "lib" / "CV-classic" / "source"
    src.mkdir(parents=True)
    (src / "preamble.tex").write_text(r"\qrcode{https://me.example.io}")
    (src / "body_DATA_EN.tex").write_text(r"\header{Data Scientist}{x}{y}")
    (src / "body_IA_EN.tex").write_text(r"\header{AI Engineer}{x}{y}")
    v, other = cvlib.designs(tmp_path / "lib")["CV-classic"]
    first = cvlib.make_tracked_cv(session, v, "Thales", "ML Engineer", "j3")
    again = cvlib.make_tracked_cv(session, v, "Thales", "ML Engineer", "j3")  # the same CV: its record and tag
    assert again.id == first.id and again.tag == first.tag
    new = cvlib.make_tracked_cv(session, v, "Thales", "ML Engineer", "j3", reuse=False)  # a new tag asked for
    assert new.tag != first.tag and cvlib.latest_for(session, "j3").id == new.id
    second = cvlib.make_tracked_cv(session, other, "Thales", "ML Engineer", "j3")  # another CV: its own tag
    assert second.tag not in (first.tag, new.tag) and cvlib.latest_for(session, "j3").id == second.id


def test_the_offer_card_names_the_earlier_applications_at_the_same_company():
    from datetime import datetime
    from types import SimpleNamespace as A
    from jobfinder.followup import applied_here, company_key
    assert company_key("mistral.ai") == company_key("Mistral AI") == company_key("MISTRAL AI SAS") == "mistral"
    assert company_key("Société Générale") == company_key("SOCIETE GENERALE SA")
    assert company_key("") == "" and company_key("Thales") != company_key("Safran")
    apps = [A(employer="Mistral AI", job_uid="a", title="Applied Scientist", applied_on=datetime(2026, 12, 10)),
            A(employer="Thales", job_uid="b", title="ML Engineer", applied_on=datetime(2026, 12, 12)),
            A(employer="mistral.ai", job_uid="c", title="Research Engineer", applied_on=datetime(2026, 12, 20))]
    assert [a.title for a in applied_here(apps, "Mistral AI", "x")] == ["Research Engineer", "Applied Scientist"]
    assert [a.title for a in applied_here(apps, "mistral.ai", "c")] == ["Applied Scientist"]  # not the offer itself
    assert applied_here(apps, "", "x") == []
