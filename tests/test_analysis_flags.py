"""Deterministic doubts after the AI's verdict (24 Dec 2026, live test with the free models): a senior role scored 85-95 for
a 2026 graduate, an offer with an empty description scored 90. Both go to 'To check' with the reason, never dropped."""
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import analysis, store
from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config


def _run(monkeypatch, title, description, profile=None):
    engine = create_engine("sqlite://")
    store.Base.metadata.create_all(engine)
    yes = analysis.JobAnalysis(contract_kind="job", role_type="data", is_relevant=True, relevance_score=92,
                               analysis_confidence=0.9, france_eligible=True)
    monkeypatch.setattr(analysis, "call_json", lambda *a, **k: yes.model_copy())
    with sessionmaker(bind=engine)() as s:
        job = store.Job(uid="1", title=title, url="https://a.fr/1", description=description, pub_date=datetime.utcnow(),
                        date_conf=0.9, location_verified=True, france_eligible=True, extra={})
        s.add(job)
        s.commit()
        analysis.analyze_job(s, job, {**PROFILE_DEFAULT, **(profile or {})}, run_config({**CONFIG_DEFAULT, "date_preset": "Last 7 days"}))
        return job.status, job.review_flags or ""


FULL = "Vous concevrez des modèles de vision par ordinateur et les déploierez en production avec PyTorch et Docker. " * 4


def test_a_senior_role_goes_to_check_with_its_reason(monkeypatch):
    status, flags = _run(monkeypatch, "Senior Machine Learning Engineer", FULL)
    assert status == "review" and "senior_role" in flags
    assert _run(monkeypatch, "Machine Learning Engineer", FULL) == ("relevant", "")
    assert _run(monkeypatch, "Leading AI startup - ML Engineer", FULL)[0] == "relevant"  # 'leading' is not 'lead'
    # the user said they look for senior roles: no doubt raised
    assert _run(monkeypatch, "Lead Data Scientist", FULL, {"seniority_note": "senior and lead roles too"})[0] == "relevant"


def test_an_offer_with_almost_no_description_goes_to_check(monkeypatch):
    status, flags = _run(monkeypatch, "Data Scientist (H/F)", "CDI à Paris.")
    assert status == "review" and "description_too_short" in flags


def test_a_to_check_offer_for_seniority_or_a_short_text_is_still_matched_with_the_cv():
    from jobfinder.analysis import _to_match
    assert _to_match("relevant", "")
    assert _to_match("review", "senior_role")
    assert _to_match("review", "description_too_short,publication_date_unknown")
    assert not _to_match("review", "AI_says_not_relevant_but_the_title_matches_your_profile")
    assert not _to_match("review", "senior_role,relevance_needs_review")
    assert not _to_match("excluded", "")
