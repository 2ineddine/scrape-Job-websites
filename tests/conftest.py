"""Tests never read or write the real list of AI models skipped for a week (data/jobs.db)."""
import pytest


@pytest.fixture(autouse=True)
def _no_gone_models(monkeypatch):
    from jobfinder import llm
    gone = {}
    monkeypatch.setattr(llm, "_gone", lambda: dict(gone))
    monkeypatch.setattr(llm, "mark_gone", lambda step, why: gone.update({f"{step[2]}|{step[1]}": 1e12}))
    monkeypatch.setattr(llm, "note_quota", lambda *a, **k: None)  # never the real quota record
    from jobfinder import adapters
    monkeypatch.setattr(adapters, "save_jobspipe_credits", lambda meta: None)
    from jobfinder import web
    monkeypatch.setattr(web, "_REFUSED", {})  # Workday's refusals of one test never count in the next
    monkeypatch.setattr(web, "_CHALLENGED", {})  # nor its anti-bot challenges
    # the computer counts as online (a test never opens a connection to check it, nor waits for one)
    monkeypatch.setattr(web, "online", lambda fresh=30: True)
    from jobfinder import apply
    monkeypatch.setattr(apply, "free_memory_mb", lambda: None)  # the application window never waits for memory in tests
    from jobfinder import boards

    def _no_app_browser(pw):  # 11 Dec 2026: a test reached LinkedIn's company search and opened the user's own browser
        raise RuntimeError("tests never open the app's browser (the user's LinkedIn account)")
    monkeypatch.setattr(boards, "_browser_page", _no_app_browser)

    def _no_indeed(site, term, cfg, n):  # a blocked website's search on Indeed: never a real request in tests
        return type("NoScraper", (), {"error": "", "warnings": []})(), []
    monkeypatch.setattr(boards, "_jobspy", _no_indeed)
