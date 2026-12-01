"""Automatic model switching: a misbehaving model is paused, parallel requests use the models in their rank order, and
the analysis runs several offers at a time (jobfinder/llm.py, jobfinder/analysis.py)."""
import threading
import time

from test_platforms import _ladder

BEST = ("gemini", "gemini-3.6-flash", "gemini")


def test_a_model_giving_unusable_answers_is_paused_after_three_in_a_row(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {("gemini", "gemini-3.6-flash", "g1"): "not json"})
    assert llm.call_json("u1", A, cfg, s, keys).ok  # two bad answers (one retry), then the second key
    assert llm.call_json("u2", A, cfg, s, keys).ok  # the third bad answer: paused, no retry
    assert llm._EXHAUSTED[BEST] > time.time() + 500
    calls.clear()
    assert llm.call_json("u3", A, cfg, s, keys).ok
    assert calls == [("gemini", "gemini-3.6-flash", "g2")]  # not asked any more: no wasted call
    # the activity log adds up the model's keys: 3 unusable answers on the first key, 3 good ones on the second
    assert [r[:4] for r in llm.health_report()][0] == ("gemini", "gemini-3.6-flash", 3, 3)


def test_additional_provider_keys_are_included_in_the_model_fallback_chain():
    from jobfinder import llm
    from jobfinder.store import ENV_KEYS

    cfg = {"auto_models": True, "model": {"provider": "ollama", "model": "llama3.1"}}
    slots = ("gemini#5", "groq#5", "nvidia#2", "openrouter#4", "cohere#4")
    keys = {slot: f"test-{slot}" for slot in slots}
    chain_slots = {slot for _, _, slot in llm.model_chain(cfg, keys)}
    assert set(slots) <= chain_slots
    assert {ENV_KEYS[slot] for slot in slots} == {
        "GEMINI_API_KEY_5", "GROQ_API_KEY_5", "NVIDIA_API_KEY_2", "OPENROUTER_API_KEY_4", "COHERE_API_KEY_4"
    }


def test_fallback_uses_the_fifth_key_after_the_first_four_are_exhausted(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    keys.update({"gemini#3": "g3", "gemini#4": "g4", "gemini#5": "g5"})
    for slot in ("gemini", "gemini#2", "gemini#3", "gemini#4"):
        llm._EXHAUSTED[("gemini", "gemini-3.6-flash", slot)] = time.time() + 3600
    assert llm.call_json("u", A, cfg, s, keys).ok
    assert calls[0] == ("gemini", "gemini-3.6-flash", "g5")


def test_a_good_answer_resets_the_count_of_unusable_ones(monkeypatch):
    answers = iter(["not json", '{"ok": true}', "not json", '{"ok": true}', "not json", '{"ok": true}'])
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    monkeypatch.setattr(llm, "chat", lambda *a, **k: (next(answers), 1, 1))
    for i in range(3):
        assert llm.call_json(f"u{i}", A, cfg, s, keys).ok  # one slip, then fixed by the retry: never 3 in a row
    assert BEST not in llm._EXHAUSTED


def test_a_model_that_is_slow_twice_in_a_row_is_paused(monkeypatch):
    llm, *_ = _ladder(monkeypatch, {})
    llm._went_well(BEST, 50)
    assert BEST not in llm._EXHAUSTED
    llm._went_well(BEST, 52)
    assert llm._EXHAUSTED[BEST] > time.time() + 500


def test_parallel_requests_go_to_the_next_model_in_rank_when_the_best_is_busy(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    inner = llm.chat

    def slow(*a, **k):
        time.sleep(0.3)
        return inner(*a, **k)

    monkeypatch.setattr(llm, "chat", slow)
    cfg = {**cfg, "ai_per_model": 1}
    threads = [threading.Thread(target=llm.call_json, args=(f"u{i}", A, cfg, s, keys)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # one request per model at once: the three best places of the ladder, in their order, all at the same time
    assert sorted(calls) == sorted([("gemini", "gemini-3.6-flash", "g1"), ("gemini", "gemini-3.6-flash", "g2"),
                                    ("gemini", "gemini-3.5-flash", "g1")])


def test_the_analysis_runs_several_offers_at_a_time(monkeypatch, tmp_path):
    from datetime import datetime
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from jobfinder import analysis, store
    from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config
    from jobfinder.scan import Progress
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    store.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(analysis, "SessionLocal", Session)
    text = ("Vous concevrez des modèles de vision par ordinateur pour la robotique, en Python et PyTorch. " * 12)
    with Session() as s:
        for i in range(8):
            s.add(store.Job(uid=f"j{i}", title=f"Ingénieur Vision {i}", url=f"https://a.fr/{i}", status="candidate",
                            description=text, pub_date=datetime.utcnow(), date_conf=0.95, date_source="json-ld",
                            location_original="Paris, France", location_verified=True, france_eligible=True))
        s.commit()
    live, peak, lock = [0], [0], threading.Lock()

    def fake(user, schema, cfg, s, keys=None, system=None):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.1)
        with lock:
            live[0] -= 1
        return schema(is_relevant=True, relevance_score=80, analysis_confidence=0.9, france_eligible=True,
                      location_evidence="Paris, France")

    monkeypatch.setattr(analysis, "call_json", fake)
    prog = Progress()
    analysis._pipeline(run_config(CONFIG_DEFAULT), PROFILE_DEFAULT, {}, prog, rend=None)
    with Session() as s:
        assert s.query(store.Job).filter(store.Job.relevance_score.isnot(None)).count() == 8
    assert prog.snap()[0]["ai_done"] == 8 and peak[0] > 1  # several offers at once


def _borderline_case(monkeypatch, scores, min_relevance=None):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from jobfinder import analysis, store
    from jobfinder.config import CONFIG_DEFAULT, PROFILE_DEFAULT, run_config
    seen = []

    def fake(user, schema, cfg, s, keys=None, system=None):
        seen.append("SECOND READING" in user)
        return schema(is_relevant=scores[len(seen) - 1] >= 60, relevance_score=scores[len(seen) - 1], analysis_confidence=0.9,
                      france_eligible=True, location_evidence="Paris, France")
    monkeypatch.setattr(analysis, "call_json", fake)
    engine = create_engine("sqlite://")
    store.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as s:
        text = "Vous développerez des outils de supervision réseau pour nos clients, en Java et en Python. " * 12
        j = store.Job(uid="b1", title="Ingénieur logiciel", url="https://a.fr/1", status="candidate", description=text,
                      location_original="Paris, France", location_verified=True, france_eligible=True)
        s.add(j); s.commit()
        cfg = run_config({**CONFIG_DEFAULT, **({"min_relevance": min_relevance} if min_relevance is not None else {})})
        analysis._analyze_deep(s, j, PROFILE_DEFAULT, cfg, {}, None, None, lambda m: None)
        return j.status, j.review_flags or "", seen


def test_a_borderline_exclusion_read_relevant_the_second_time_goes_to_check(monkeypatch):
    status, flags, seen = _borderline_case(monkeypatch, [40, 85])
    assert seen == [False, True] and status == "review" and "AI_readings_disagree" in flags


def test_a_borderline_exclusion_confirmed_by_the_second_reading_stays_excluded(monkeypatch):
    status, _, seen = _borderline_case(monkeypatch, [40, 30])
    assert len(seen) == 2 and status == "excluded"


def test_with_a_low_minimum_relevance_a_fair_score_turned_down_is_read_again(monkeypatch):
    """Minimum relevance 5 (the client's setting): the AI's 'not relevant' decides, and an offer turned down at 35 was
    never read again (a post-doc in state estimation, read relevant at 60 by another model)."""
    status, flags, seen = _borderline_case(monkeypatch, [35, 85], min_relevance=5)
    assert seen == [False, True] and status == "review" and "AI_readings_disagree" in flags


def test_a_clear_exclusion_is_not_read_twice(monkeypatch):
    status, _, seen = _borderline_case(monkeypatch, [10])
    assert seen == [False] and status == "excluded"


def test_job_pages_of_a_website_that_does_not_answer_are_not_opened_again(monkeypatch):
    """candidat.francetravail.fr timed out for 125 offers in a row (~100 s each, plus the browser): after two failures the
    website's pages are skipped and the offers analysed with their text."""
    from jobfinder import browser, store
    monkeypatch.setattr(browser, "_DOWN", {})
    calls = []

    class F:
        def get(self, url, **k):
            calls.append(url)
            raise ConnectionError("source_unreachable: ConnectTimeout")

        def note(self, m):
            calls.append("note")

    class R:  # the browser must not be tried for an unreachable server
        def get(self, url):
            raise AssertionError("browser opened")

    class S:
        def commit(self):
            pass

    for i in range(5):
        j = store.Job(uid=f"d{i}", title="Ingénieur", url=f"https://candidat.francetravail.fr/offres/{i}", description="x")
        assert browser.deepen_job(S(), j, {"nav_mode": "auto"}, F(), R()) is False
    assert [c for c in calls if c != "note"] == [f"https://candidat.francetravail.fr/offres/{i}" for i in range(2)]
    assert browser.host_down("candidat.francetravail.fr")


# ---------------------------------------------------------------- quality levels, short limits, requests at once
def _out(llm, cfg, keys, lvl, secs):
    for st in llm.model_chain(cfg, keys):
        if llm.level(st) == lvl:
            llm._EXHAUSTED[st] = time.time() + secs


def test_the_levels_hold_the_ladder_in_its_order():
    from jobfinder import llm
    assert llm.LADDER[0] == ("gemini", "gemini-3.6-flash") and llm.LADDER[-1] == ("xai", "grok-4.3")
    assert [llm.level((p, m, p)) for p, m in llm.LADDER] == sorted(llm.level((p, m, p)) for p, m in llm.LADDER)
    assert llm.level(("ollama", "llama3.1", "ollama")) == len(llm.LEVELS) + 1  # the model chosen in Settings: last


def test_a_better_model_back_in_a_moment_is_waited_for_not_replaced_by_a_weaker_one(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    _out(llm, cfg, keys, 1, 1.0)  # every best model at its per-minute limit for one second
    t = time.time()
    assert llm.call_json("u", A, cfg, s, keys).ok
    assert calls == [("gemini", "gemini-3.6-flash", "g1")] and time.time() - t >= 0.9


def test_the_next_level_takes_over_when_the_better_one_is_out_for_long(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    _out(llm, cfg, keys, 1, 3600)  # daily quotas
    t = time.time()
    assert llm.call_json("u", A, cfg, s, keys).ok
    assert calls == [("gemini", "gemini-2.5-flash", "g1")] and time.time() - t < 0.5


def test_a_per_minute_limit_sends_the_offer_to_the_same_level_and_the_model_comes_back_after_it(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    refused = []

    def chat(prov, model, system, user, cfg, keys=None):
        calls.append((prov, model, keys[prov]))
        if (prov, model, keys[prov]) == BEST[:2] + ("g1",) and not refused:
            refused.append(1)
            e = llm.QuotaExhausted("429 per minute")
            e.wait = 0.5
            raise e
        return '{"ok": true}', 1, 1

    monkeypatch.setattr(llm, "chat", chat)
    assert llm.call_json("u1", A, cfg, s, keys).ok
    assert calls == [("gemini", "gemini-3.6-flash", "g1"), ("gemini", "gemini-3.6-flash", "g2")]
    assert llm._HEALTH[("gemini", "gemini-3.6-flash", "gemini")]["cap"] == 1.0  # refused: fewer requests at once
    time.sleep(0.6)
    calls.clear()
    assert llm.call_json("u2", A, cfg, s, keys).ok
    assert calls == [("gemini", "gemini-3.6-flash", "g1")]  # its limit has passed: the best model again


def test_a_model_learns_how_many_requests_it_accepts_at_once():
    from jobfinder import llm
    step, cfg = ("groq", "openai/gpt-oss-120b", "groq#9"), {"ai_per_model": 1, "ai_per_model_max": 3}
    llm._HEALTH.pop(step, None)
    assert llm._take(step, cfg) and not llm._take(step, cfg)  # starts at one at a time
    for _ in range(4):
        llm._went_well(step, 3.0)
    assert llm._HEALTH[step]["cap"] == 3.0  # good answers, no slower: up to the maximum
    assert llm._take(step, cfg) and llm._take(step, cfg) and not llm._take(step, cfg)
    llm._rate_limited(step)
    assert int(llm._HEALTH[step]["cap"]) == 1  # a rate-limit refusal: half as many
    llm._went_well(step, 3.0)
    assert int(llm._HEALTH[step]["cap"]) == 1  # and no new increase for a while
    llm._HEALTH.pop(step, None)


def test_a_model_that_answers_much_slower_with_more_requests_gets_fewer():
    """A provider that queues requests (NVIDIA): 6 at once, 31 s each, where it answered in 8 s alone."""
    from jobfinder import llm
    step, cfg = ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia#9"), {"ai_per_model": 2, "ai_per_model_max": 6}
    llm._HEALTH.pop(step, None)
    llm._take(step, cfg)
    for _ in range(8):
        llm._went_well(step, 8.0)
    high = llm._HEALTH[step]["cap"]
    assert high > 3
    for _ in range(3):
        llm._went_well(step, 31.0)
    assert llm._HEALTH[step]["cap"] < high - 0.5
    llm._HEALTH.pop(step, None)


def test_a_reading_by_a_better_model_never_waits_nor_uses_a_small_model(monkeypatch):
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})
    _out(llm, cfg, keys, 1, 3600)
    _out(llm, cfg, keys, 2, 30)
    t = time.time()
    try:
        llm.call_json("u", A, {**cfg, "_max_level": 2, "_no_wait": True}, s, keys)
        raise AssertionError("answered")
    except llm.QuotaExhausted:
        pass
    assert calls == [] and time.time() - t < 0.5


def test_a_model_whose_service_cannot_be_reached_is_not_asked_again_under_the_other_keys(monkeypatch):
    """19 Nov 2026: Gemini's service timed out, and the same model was asked again with each of the user's other Gemini
    keys, 60 s each, while the user waited at the application window. An unreachable service is so for every key."""
    llm, A, s, cfg, keys, calls = _ladder(monkeypatch, {})

    def chat(prov, model, system, user, cfg, keys=None):
        calls.append((prov, model, keys[prov]))
        if (prov, model) == BEST[:2]:
            raise llm.AIError("Provider unreachable (ReadTimeout). Is the service running / reachable?")
        return '{"ok": true}', 1, 1

    monkeypatch.setattr(llm, "chat", chat)
    assert llm.call_json("u1", A, cfg, s, keys).ok
    assert [c for c in calls if c[:2] == BEST[:2]] == [("gemini", "gemini-3.6-flash", "g1")]  # once, not once per key
    assert calls[-1][:2] == ("gemini", "gemini-3.5-flash")  # the next model of the ladder answered


def test_paid_models_first_with_the_free_tiers_as_backup_and_free_tiers_by_default(monkeypatch):
    """The user's request (1 Dec 2026): a user paying for an API puts their paid models first ('My paid models first'),
    the free tiers' ladder staying as the backup; the default stays the free tiers' ladder with automatic switching, a
    billed model last. A paid model put first is read as the best level (its readings are not read again)."""
    from jobfinder import llm
    monkeypatch.setattr(llm, "_gone", lambda: {})
    keys = {"gemini": "g1", "groq": "q1", "anthropic": "a1", "xai": "x1"}
    base = {"auto_models": True, "model": {"provider": "ollama", "model": "llama3.1"}}
    free = llm.model_chain(base, keys)
    assert free[0] == ("gemini", "gemini-3.6-flash", "gemini") and ("xai", "grok-4.3", "xai") in free
    assert not any(p == "anthropic" for p, _, _ in free)  # a paid key alone changes nothing in the default mode
    assert free.index(("xai", "grok-4.3", "xai")) > free.index(("groq", "openai/gpt-oss-120b", "groq"))  # billed: last
    paid = llm.model_chain({**base, "ai_mode": "paid_first",
                            "paid_models": [["anthropic", "claude-sonnet-5-5"], ["xai", "grok-4.3"], ["openai", "gpt-x"]]}, keys)
    assert paid[:2] == [("anthropic", "claude-sonnet-5-5", "anthropic"), ("xai", "grok-4.3", "xai")]  # (no OpenAI key: skipped)
    assert paid[2] == ("gemini", "gemini-3.6-flash", "gemini") and paid.count(("xai", "grok-4.3", "xai")) == 1
    assert llm.level(("anthropic", "claude-sonnet-5-5", "anthropic")) == 1 < llm.WEAK_LEVEL
    # the cap on billed calls per scan protects the free mode's xAI backup, never the user's own paid models
    monkeypatch.setitem(llm.USAGE, "billed", 10 ** 6)
    assert not llm._billed_out(("xai", "grok-4.3", "xai"), {"max_billed_calls": 100})  # put first: the user's to spend
    llm.model_chain(base, keys)
    assert llm._billed_out(("xai", "grok-4.3", "xai"), {"max_billed_calls": 100})  # the free mode's backup: capped
    llm.model_chain(base, keys)  # back to the free mode: no model is put first any more
    assert llm.level(("anthropic", "claude-sonnet-5-5", "anthropic")) > llm.WEAK_LEVEL
    assert llm.model_chain({**base, "auto_models": False, "ai_mode": "paid_first"}, keys) == [("ollama", "llama3.1", "ollama")]
