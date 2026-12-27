"""The app stopped (Ctrl+C): every process it started stops at once, and an unfinished scan is resumed at the next launch
(the user's request, 26 Dec 2026)."""
import ast
import os
import signal
import subprocess
import sys
import textwrap
import time
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import apply, shutdown, store

ROOT = Path(__file__).resolve().parent.parent
linux = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")


def _alive(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat[stat.rindex(")") + 2] != "Z"
    except OSError:
        return False


@linux
def test_the_stop_runs_before_python_waits_for_the_thread_pools_and_ends_the_child_processes(tmp_path):
    """Measured 26 Dec 2026: after Ctrl+C, Python's exit ran every task still queued in the scan's thread pools (websites
    read, offers sent to the AI) before the app's own exit code. The stop now runs first, then the process ends."""
    done, child = tmp_path / "stopped.txt", tmp_path / "child.pid"
    script = textwrap.dedent(f"""
        import subprocess, sys, time
        from concurrent.futures import ThreadPoolExecutor
        sys.path.insert(0, {str(ROOT)!r})
        from jobfinder import shutdown
        p = subprocess.Popen(["sleep", "60"])
        open({str(child)!r}, "w").write(str(p.pid))
        shutdown.install(lambda: open({str(done)!r}, "w").write("stopped"))
        ex = ThreadPoolExecutor(max_workers=2)
        for _ in range(8):
            ex.submit(time.sleep, 5)  # 20 s of queued work: the old exit waited for all of it
    """)
    t0 = time.time()
    subprocess.run([sys.executable, "-c", script], timeout=60, check=True)
    assert time.time() - t0 < 6
    assert done.read_text() == "stopped"
    time.sleep(0.3)
    assert not _alive(int(child.read_text()))


@linux
def test_descendants_and_end_processes_reach_grandchildren_and_kill_what_ignores_sigterm():
    script = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    p = subprocess.Popen(["sh", "-c", f"{sys.executable} -c '{script}' & wait"])
    try:
        for _ in range(50):
            kids = shutdown.descendants(p.pid)
            if kids:
                break
            time.sleep(0.1)
        assert kids
        shutdown.end_processes([p.pid, *kids], grace=0.5)
        time.sleep(0.2)
        assert not any(_alive(k) for k in kids)
    finally:
        p.kill()
        p.wait()


@linux
def test_stop_app_browser_closes_only_the_browser_the_app_started(tmp_path):
    profile, port = tmp_path / "profile", 9555
    profile.mkdir()
    fake = [sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={profile}", f"--remote-debugging-port={port}"]
    browser = subprocess.Popen(fake, start_new_session=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        (profile / apply.APP_BROWSER_PID).write_text(f"{other.pid} {port}")  # a process id now used by another program
        assert apply.stop_app_browser(profile, grace=1) is False and other.poll() is None
        (profile / apply.APP_BROWSER_PID).write_text(f"{browser.pid} {port}")
        assert apply.stop_app_browser(profile, grace=1) is True
        browser.wait(5)
        assert not (profile / apply.APP_BROWSER_PID).exists()
        assert apply.stop_app_browser(profile) is False  # nothing left to close
    finally:
        for p in (browser, other):
            p.kill()
            p.wait()


@pytest.fixture
def db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"check_same_thread": False})
    store.Base.metadata.create_all(engine)
    monkeypatch.setattr(store, "scan_owner", lambda: None)  # the scan's process is gone
    return sessionmaker(bind=engine)


def _setup(s, cv=True):
    src = store.Source(url="https://a.fr/jobs", label="A", status="completed", last_scan=datetime.utcnow())
    s.add(src)
    s.flush()
    if cv:
        s.add(store.CVDocument(name="CV", sha256="x", text="Python", status="ok", enabled=True))
    for i, (score, match) in enumerate([(85, 80), (85, None), (90, None), (30, None)]):
        s.add(store.Job(uid=f"j{i}", title="Data Scientist", url=f"https://a.fr/{i}", source_id=src.id,
                        status="relevant" if score >= 60 else "excluded", relevance_score=score, match_score=match))
    s.commit()
    return src.id


def test_the_app_stopped_during_the_cv_matching_is_resumed(db):
    """Every website read and every offer analysed, two relevant offers not matched with the CV yet: the analysis did
    not finish, the next launch offers to resume it (it used to wipe these results)."""
    with db() as s:
        sid = _setup(s)
        store.scan_started(s, [sid], {}, {})
        s.query(store.Source).update({store.Source.last_scan: datetime.utcnow()})
        s.commit()
        store.scan_ended(s, "the app was closed during the scan")
        left = store.unfinished_scan(s)
        assert left and left["todo"] == [] and left["pending"] == 2


def test_without_a_cv_unmatched_offers_leave_nothing_to_resume(db):
    with db() as s:
        sid = _setup(s, cv=False)
        store.scan_started(s, [sid], {}, {})
        s.query(store.Source).update({store.Source.last_scan: datetime.utcnow()})
        s.commit()
        store.scan_ended(s, "the app was closed during the scan")
        assert store.unfinished_scan(s) is None


def test_the_scan_s_last_step_never_overwrites_the_app_s_stop(db):
    """The app stopped records the scan as interrupted; the scan's own last step, reached afterwards, does not turn it into
    'finished' (only a running scan is ended)."""
    with db() as s:
        store.scan_started(s, [1], {}, {})
        store.scan_ended(s, "the app was closed during the scan")
        store.scan_ended(s, "")
        rec = store.scan_record(s)
        assert rec["state"] == "interrupted" and rec["why"] == "the app was closed during the scan"


def test_the_app_installs_the_stop_at_launch_and_keeps_everything():
    """26 Dec 2026: closed and opened again, the app shows what it showed (nothing wiped at the stop nor at launch); the
    last results are discarded only when a new scan starts."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    fns = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
    launch = fns["_launch"]
    assert "shutdown.install(on_stop)" in launch and "atexit" not in src
    for call in ("llm.STOPPING.set()", "p.cancel.set()", 'scan_ended(s, "the app was closed during the scan")',
                 "keep_recent_offers(s)", "unlock_scan()", "_save_progress(p, stopped=running)",
                 "apply_form.stop_app_browser()", "_restore_progress(p)", "unfinished_scan(s)"):
        assert call in launch, call
    assert "wipe_session_data" not in launch  # neither at the stop nor at launch
    assert launch.index("llm.STOPPING.set()") < launch.index("p.cancel.set()") < launch.index("scan_ended(")
    assert "start_fresh(s)" in fns["start_scan"] and "_save_progress(prog)" in fns["_scan_and_record"]
    launcher = (ROOT / "jobfinder" / "launch.py").read_text(encoding="utf-8")
    assert "\"SIGHUP\"" in launcher and "signal.SIGTERM" in launcher and "stop_app_browser()" in launcher \
        and "app.wait(30)" in launcher


def test_the_scan_panel_is_saved_and_shown_again_as_it_was():
    from jobfinder.scan import Progress
    p = Progress()
    p.set(running=False, task="done", started=datetime(2026, 12, 26, 9, 0), finished=datetime(2026, 12, 26, 9, 40),
          sources_done=12, sources_total=12, jobs=340, relevant=41, ai_done=120, ai_total=120)
    p.say("12 websites read")
    import json
    saved = json.loads(json.dumps(p.saved()))  # through the database's JSON
    q = Progress()
    q.restore(saved)
    d, log = q.snap()
    assert d["finished"] == datetime(2026, 12, 26, 9, 40) and d["task"] == "done" and d["relevant"] == 41
    assert d["running"] is False and log[-1].endswith("12 websites read")


def test_a_panel_saved_while_its_scan_ran_comes_back_stopped():
    from jobfinder.scan import Progress
    p = Progress()
    p.set(running=True, task="AI analysis", started=datetime(2026, 12, 26, 9, 0), ai_done=8, ai_total=40)
    q = Progress()
    q.restore(p.saved())  # saved every 15 s; the computer turned off
    d = q.snap()[0]
    assert d["running"] is False and d["task"] == "stopped" and d["finished"] == datetime(2026, 12, 26, 9, 0)
    r = Progress()
    r.restore(p.saved(stopped=True))  # the app's own stop
    assert r.snap()[0]["task"] == "stopped" and r.snap()[0]["finished"] is not None


def test_a_new_scan_discards_the_last_results_and_keeps_the_websites(db, monkeypatch):
    monkeypatch.setattr(store, "keep_recent_offers", lambda s: 0)
    import jobfinder.market as market
    monkeypatch.setattr(market, "archive_offers", lambda s: None)
    with db() as s:
        sid = _setup(s)
        store.scan_started(s, [sid], {}, {})
        s.add(store.AICache(key="k1", value="{}", kind="JobAnalysis"))
        s.commit()
        store.start_fresh(s)
        assert s.query(store.Job).count() == 0 and s.query(store.Source).count() == 1
        assert store.scan_record(s) == {} and s.query(store.AICache).count() == 0


def test_no_ai_request_is_sent_once_the_app_is_stopping(monkeypatch):
    from jobfinder import llm
    sent = []
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(llm, "STOPPING", __import__("threading").Event())
    llm.STOPPING.set()
    with pytest.raises(llm.AIError, match="stopping"):
        llm._post("http://127.0.0.1:9/api/chat", {}, {})
    assert sent == []
