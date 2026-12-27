"""app.py - Job Finder (dark navy look, Telegraf type only).   Run:  streamlit run app.py
Flow: 1. career websites  ->  2. your CV  ->  3. analysis  ->  results."""
import hashlib
import html
import json
import os
import re
import threading
from collections import Counter
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import altair as alt
import pandas as pd
import streamlit as st

from jobfinder import apply as apply_form
from jobfinder import cv as cvm
from jobfinder import cvlib
from jobfinder import followup
from jobfinder import jobtrack
from jobfinder import llm
from jobfinder import market
from jobfinder import shutdown
from jobfinder.analysis import analyze_pipeline
from jobfinder.classify import OFFER_TYPES
from jobfinder.config import (LOG, APPLICANT_DEFAULT, CONFIG_DEFAULT, PRESET_DAYS, PROFILE_DEFAULT, run_config, upgrade_config,
                             upgrade_profile)
from jobfinder.scan import PROBLEM_ORDER, Progress, run_scan, site_problem
from jobfinder.store import (ENV_KEYS, CoverLetter, CVDocument, Job, SessionLocal, Source, ensure_gitignore, file_coverage,
                             get_setting, init_db, keep_recent_offers, keyword_sources, load_keys, save_key, delete_key,
                             scan_ended, scan_running_elsewhere, set_setting, recent_count,
                             forget_recent_offers, restart_session, start_fresh, scan_record, unfinished_scan, unlock_scan, Application, APPLICATION_STATES,
                             add_application, applied_offers, set_applied, TrackedCV, company_from_url)
from jobfinder.trim import essential_text
from jobfinder.web import offer_link, pasted_urls

ASSETS = Path(__file__).parent / "assets"
st.set_page_config(page_title="Job Finder", page_icon=str(ASSETS / "icon.svg"), layout="wide")
init_db()
ensure_gitignore()
st.html(f"<style>{(ASSETS / 'navy.css').read_text(encoding='utf-8')}</style>")


def _save_progress(p, stopped=False):
    """The Search page's scan panel (its figures and activity log) saved with the scan it belongs to: the next launch shows
    it as it was (the user's request, 26 Dec 2026: closed and opened again, the app shows what it showed)."""
    with SessionLocal() as s:
        set_setting(s, "last_progress", {**p.saved(stopped), "scan": scan_record(s).get("started", "")})


def _restore_progress(p):
    """The last scan's panel back, when it belongs to the scan the database still holds (not after new websites)."""
    with SessionLocal() as s:
        saved, rec = get_setting(s, "last_progress", {}) or {}, scan_record(s)
    if saved.get("d") and rec.get("started") and saved.get("scan") == rec["started"]:
        p.restore(saved)


@st.cache_resource
def _launch():
    """Runs once per launch. Everything is kept from the last time (the user's request, 26 Dec 2026): the websites, the
    results and the scan panel as they were; a scan that did not finish is offered to resume (Search page). The last
    results are discarded only when a new scan starts (start_scan)."""
    p = Progress()
    with SessionLocal() as s:
        unfinished_scan(s)  # a scan cut without a stop (the computer turned off) is recorded as interrupted
        market.run_if_due(s)  # the statistics, every 15 days
        lib = (get_setting(s, "tracked_cv", {}) or {}).get("library") or None
    _restore_progress(p)
    cvlib.warm(lib)  # each CV's one-page spacing, in the background: every CV is then made in one compile

    def keep_saving():  # during a scan, its panel saved every 15 s: shown again even after a cut without a stop
        while True:
            time.sleep(15)
            if p.snap()[0]["running"]:
                try:
                    _save_progress(p)
                except Exception as e:  # noqa: BLE001 - saved at the next turn
                    LOG.warning("scan panel not saved: %s", e)
    threading.Thread(target=keep_saving, daemon=True, name="progress-saver").start()

    def on_stop():  # the app is turned off (Ctrl+C, kill): jobfinder/shutdown.py then ends every process it started
        llm.STOPPING.set()  # no AI request is sent any more
        p.cancel.set()  # every reading and every AI call in progress ends at its next step
        running = p.snap()[0]["running"]
        if running:  # during a scan: it stays to be resumed, with every offer read and analysed so far
            with SessionLocal() as s:
                keep_recent_offers(s)
                scan_ended(s, "the app was closed during the scan")
            unlock_scan()
        _save_progress(p, stopped=running)  # the scan panel, shown as it is at the next launch
        apply_form.stop_app_browser()  # the app's own browser (its tabs of applications) closes with it

    shutdown.install(on_stop)
    return p


prog = _launch()
with SessionLocal() as _s:
    CFG, PROFILE, APPLICANT = (get_setting(_s, "config", CONFIG_DEFAULT), get_setting(_s, "profile", PROFILE_DEFAULT),
                               get_setting(_s, "applicant", APPLICANT_DEFAULT))
    # providers added to the app since these settings were saved (NVIDIA): known without re-saving the settings
    CFG = {**CFG, "providers": {**CONFIG_DEFAULT["providers"], **(CFG.get("providers") or {})}}
    PROFILE, _upgraded = upgrade_profile(PROFILE)  # keywords added to the defaults since this profile was saved
    if _upgraded:
        set_setting(_s, "profile", PROFILE)
    CFG, _upgraded = upgrade_config(CFG)  # robots.txt: a setting now (saved once, then the user's choice is kept)
    if _upgraded:
        set_setting(_s, "config", CFG)
c, p, ap = (json.loads(json.dumps(x)) for x in (CFG, PROFILE, APPLICANT))  # working copies, auto-saved at the end
KEYS = load_keys()
PRESETS = list(PRESET_DAYS) + ["All dates"]
FONT = "PP Telegraf"  # the only typeface of the app (static/fonts), also in the charts
STATUS = {"relevant": ("Relevant", "green"), "review": ("To check", "yellow"), "candidate": ("Not analysed", ""),
          "excluded": ("Excluded", "red")}


# =================================================================== shell: navy top bar and page header
def shell(title, subtitle="", eyebrow="Job Finder", wide=True):
    """The page's header: its title and one short line (its full text on hover); a small 'Analysing' badge only while an
    analysis runs. eyebrow: kept for the callers, not shown (the top bar already names the page). wide: kept for the
    callers; every page has the same width, so the title never moves when the page changes."""
    wide = True
    live = '<span class="jf-state">Analysing</span>' if prog.snap()[0]["running"] else ""
    sub = html.escape(subtitle)
    lead = f'<p class="jf-lead">{sub}</p>' if sub else ""
    st.html(f'<div class="jf-hero{" jf-wide" if wide else ""}"><div class="jf-top"><h1>{html.escape(title)}</h1>{live}</div>'
            f'{lead}</div>')


def _has_ai() -> bool:
    """An AI key saved (Settings) or set in the environment."""
    local = (c.get("model") or {}).get("provider") == "ollama" and not c.get("auto_models")
    return local or any(KEYS.values()) or any(os.environ.get(e, "") for e in ENV_KEYS.values())


def counts():
    with SessionLocal() as s:
        return dict(sites=s.query(Source).count(), cvs=s.query(CVDocument).filter_by(enabled=True).count(),
                    relevant=s.query(Job).filter(Job.status == "relevant").count(),
                    review=s.query(Job).filter(Job.status == "review").count())


def brand():
    st.logo(str(ASSETS / "logo.svg"), size="large")  # the whole logo in the navy top bar


def chips(items):  # texts come from websites and CV file names: always escaped
    return '<div class="jf-chips">' + "".join(f'<span class="jf-chip {cls}">{html.escape(str(txt))}</span>'
                                              for txt, cls in items if txt) + "</div>"


def section(title):
    """A card's small title (one style everywhere)."""
    st.html(f'<div class="jf-section">{html.escape(title)}</div>')


def web_link(u):
    """Only http(s) links are offered as buttons (a scraped 'javascript:' URL is never clickable)."""
    return u if str(u or "").lower().startswith(("http://", "https://")) else None


def step(n, title, done):
    st.html(f'<div class="jf-step"><span class="jf-stepnum {"done" if done else ""}">{n}</span>{title}</div>')


def autosave(name, new, old):
    snap = json.dumps(new, sort_keys=True, default=str)
    if snap != json.dumps(old, sort_keys=True, default=str) and snap != st.session_state.get("_saved_" + name):
        with SessionLocal() as s:
            set_setting(s, name, new)
        st.session_state["_saved_" + name] = snap
        st.rerun()


def _sig(files):
    return hashlib.sha1("|".join(f"{f.name}:{f.size}" for f in files).encode()).hexdigest()


# =================================================================== page 1: the three steps
def step_websites(running, n):
    with st.container(border=True, key="card_websites"):
        step(1, "Career websites", n["sites"] > 0)
        from jobfinder import website_files as wf
        done = {"loaded": None, "added": 0, "changed": False, "skipped": []}
        if not running:  # the website files read by themselves: at launch, and when one changed before any result
            try:
                with SessionLocal() as s:
                    done = wf.sync(s)
            except RuntimeError as e:
                done = {"loaded": None, "added": 0, "changed": False, "skipped": []}
                st.caption(str(e))
            if done.get("added"):  # a website added to a file: read at the next scan, the results kept
                st.toast(f"{done['added']} website{'s' * (done['added'] > 1)} added", icon=":material/add_link:")
                st.rerun()
            if done["loaded"] is not None:
                for name in done["skipped"]:
                    st.toast(f"{name} is over 2 MB: skipped", icon=":material/warning:")
                prog.reset()
                st.rerun()
        files = wf.website_files()
        sizes = wf.counts(files)
        st.html(chips([(f"{f.name} · {sizes.get(f.name, 0)}", "navy" if f.parent == wf.EXTRA_DIR else "") for f in files])
                if files else '<div class="jf-empty">No website file yet</div>')
        if done.get("changed"):
            r1, r2 = st.columns([3, 1], vertical_alignment="center")
            r1.info("Files changed: reloading clears the results.", icon=":material/update:")
            if r2.button("Reload", width="stretch", key="reload_sites"):
                with SessionLocal() as s:
                    wf.sync(s, force=True)
                prog.reset()
                st.rerun()
        extra = [f for f in files if f.parent == wf.EXTRA_DIR]
        # adding websites: open at once while there is none, folded away afterwards
        add_box = st.expander("Add or remove websites") if n["sites"] else st.container()
        up = add_box.file_uploader("Website files (HTML)", type=["html", "htm"], accept_multiple_files=True,
                                   disabled=running, key="add_sites")
        if up and _sig(up) != st.session_state.get("sites_sig"):
            st.session_state["sites_sig"] = _sig(up)
            added = [wf.add_file(f.name, f.getvalue()) for f in up if f.size <= wf.MAX_BYTES]
            for f in up:
                if f.size > wf.MAX_BYTES:
                    st.toast(f"{f.name} is over 2 MB: skipped", icon=":material/warning:")
            with SessionLocal() as s:
                n_new = wf.add_now(s, added)
            st.toast(f"{n_new} website(s) added", icon=":material/add:")
            st.rerun()
        with add_box:
            for f in extra:  # the files added here, each one removable
                a1, a2 = st.columns([5, 1], vertical_alignment="center")
                a1.caption(f"{f.name} — {sizes.get(f.name, 0)} websites")
                if a2.button("Remove", key=f"rmsite_{f.name}", disabled=running, width="stretch"):
                    wf.remove_file(f.name)
                    st.toast(f"{f.name} removed", icon=":material/delete:")
                    st.rerun()
            pasted = st.text_area("Paste URLs", height=90, placeholder="One URL per line")
            if st.button("Add URLs", disabled=running or not pasted_urls(pasted)):
                with SessionLocal() as s:
                    n_new = wf.add_now(s, [wf.add_pasted(pasted_urls(pasted))])
                st.toast(f"{n_new} website(s) added", icon=":material/add:")
                st.rerun()
        if n["sites"]:
            with SessionLocal() as s:
                srcs = s.query(Source).all()
            worse = [x for x in srcs if x.health and not x.health.endswith("read again now")]
            if worse:  # the health report: websites that worked at the previous scan and do not any more
                st.warning(f"**{len(worse)} changed since the last scan**: "
                           + "; ".join(f"{x.label}: {x.health}" for x in worse[:5]) + (" …" if len(worse) > 5 else ""),
                           icon=":material/monitor_heart:")
            with st.expander(f"{len(srcs)} websites"):
                st.dataframe(pd.DataFrame([dict(website=x.label, file=(x.origin or "").replace("\n", ", "), host=urlparse(x.url).hostname, read_by=x.platform or "—",
                                                status=READ_OUTCOME.get(x.outcome, x.status), offers=x.jobs_found,
                                                on_lists=x.listed, since_last_scan=x.health, note=x.last_error, url=x.url)
                                           for x in srcs]),
                             width="stretch", hide_index=True, height=min(38 + 35 * len(srcs), 420),
                             column_config={"website": "Website", "file": "File", "host": "Host", "read_by": "Read by",
                                            "status": "Status", "offers": "Offers", "on_lists": "Listed",
                                            "since_last_scan": "Since last scan", "note": "Note",
                                            "url": st.column_config.LinkColumn("URL", display_text="open")})


READ_OUTCOME = {"offers_found": "offers found", "nothing_in_range": "nothing in range",
                "no_offers_detected": "no offers detected", "partial": "maybe incomplete", "no_openings": "no offers now"}


def step_cv(running, n):
    with st.container(border=True, key="card_cv"):
        step(2, "Your CV", n["cvs"] > 0)
        up = st.file_uploader("PDF CVs", type=["pdf"], accept_multiple_files=True, key="cvup", disabled=running)
        if up and _sig(up) != st.session_state.get("cv_sig"):
            with SessionLocal() as s:
                for f in up:
                    try:
                        cvm.add_cv(s, f.name, f.getvalue())
                    except ValueError as e:
                        st.error(f"{f.name}: {e}")
            st.session_state["cv_sig"] = _sig(up)
            st.rerun()
        with SessionLocal() as s:
            for cv in s.query(CVDocument).all():
                a, b = st.columns([6, 1], vertical_alignment="center")
                a.html(chips([(cv.name, "navy"), (cv.language, ""),
                              ("scanned PDF: no text" if cv.status == "needs_ocr" else "", "red")]))
                if b.button("Remove", key=f"rm{cv.id}", disabled=running, width="stretch"):
                    cvm.delete_cv(s, cv.id)
                    st.rerun()
        hosted = sorted({x[0] for x in llm.model_chain(c, KEYS) if x[0] in llm.PAID}) if c["auto_models"] else []
        if hosted:  # the models switch automatically: the consent names every provider that could receive the CV
            ok = st.checkbox(f"Send my CV text to {', '.join(_provider(h) for h in hosted)}",
                             set(hosted) <= set(c["cv_consent_providers"]),
                             help="Free plans may keep what they receive")
            c["cv_consent_providers"] = hosted if ok else []
        elif c["model"]["provider"] in llm.PAID:
            c["send_cv_remote_ok"] = st.checkbox(f"Send my CV text to {_provider(c['model']['provider'])}",
                                                 c["send_cv_remote_ok"])
        missing = not (ap["first_name"] or ap["name"]) or not ap["email"]
        with st.expander("Your details · add your name and email" if missing else "Your details"):
            if not (ap["first_name"] or ap["last_name"]) and ap["name"]:
                ap["first_name"], ap["last_name"] = apply_form.split_name(ap["name"])
            civ = ["", "M.", "Mme"]
            x, y, z = st.columns([1, 2, 2])
            ap["civility"] = x.selectbox("Civility", civ, civ.index(ap["civility"]) if ap["civility"] in civ else 0)
            ap["first_name"], ap["last_name"] = y.text_input("First name", ap["first_name"]), z.text_input("Last name", ap["last_name"])
            ap["name"] = f"{ap['first_name']} {ap['last_name']}".strip()
            x, y = st.columns(2)
            ap["email"], ap["phone"] = x.text_input("Email", ap["email"]), y.text_input("Phone", ap["phone"])
            ap["address"] = st.text_area("Address", ap["address"], height=68)
            x, y, z = st.columns(3)
            ap["postal_code"] = x.text_input("Postal code", ap["postal_code"])
            ap["city"] = y.text_input("City", ap["city"])
            ap["country"] = z.text_input("Country", ap["country"])
            x, y = st.columns(2)
            # empty: the forms get the one of the CV, shown here
            ap["linkedin"] = x.text_input("LinkedIn URL", ap["linkedin"], placeholder=_cv_linkedin())
            ap["website"] = y.text_input("Website", ap["website"])
            section("Education")
            x, y = st.columns(2)
            ap["degree"], ap["school"] = x.text_input("Highest degree", ap["degree"], placeholder="Master / Bac+5"), \
                y.text_input("School / university", ap["school"])
            ap["field_of_study"], ap["grad_year"] = x.text_input("Field of study", ap["field_of_study"]), \
                y.text_input("Graduation year", ap["grad_year"])
            section("Work")
            auth = {"": "Leave to me", "yes": "Yes", "visa": "No, I need a visa"}
            x, y = st.columns(2)
            ap["work_authorization"] = x.selectbox("Right to work in France", list(auth), list(auth).index(ap["work_authorization"])
                                                   if ap["work_authorization"] in auth else 0, format_func=auth.get)
            ap["nationality"] = y.text_input("Nationality", ap["nationality"])
            ap["how_heard"] = st.text_input("How did you hear about the offer?", ap["how_heard"])
            x, y, z = st.columns(3)
            ap["salary_expectation"] = x.text_input("Salary (gross €/year)", ap.get("salary_expectation", ""),
                                                    placeholder="38000")
            avail = {"": "Leave to me", "immediately": "Immediately", "1 month": "Within 1 month",
                     "3 months": "Within 3 months"}
            ap["availability"] = y.selectbox("Available to start", list(avail), list(avail).index(ap.get("availability", ""))
                                             if ap.get("availability", "") in avail else 0, format_func=avail.get)
            lvl = {"": "Leave to me", "B2": "Professional (B2)", "C1": "Fluent (C1)", "C2": "Bilingual (C2)"}
            ap["english_level"] = z.selectbox("English level", list(lvl), list(lvl).index(ap.get("english_level", ""))
                                              if ap.get("english_level", "") in lvl else 0, format_func=lvl.get)
            ap["current_position"] = st.text_input("Current or last job title", ap.get("current_position", ""),
                                                   placeholder="Machine Learning Engineer")
            section("Form answers")
            unsaid = "Leave to me"
            fr = {"": unsaid, "native": "Native", "C2": "Bilingual (C2)", "C1": "Fluent (C1)", "B2": "Professional (B2)"}
            yn = {"": unsaid, "yes": "Yes", "no": "No"}
            no_ = {"": unsaid, "no": "No"}
            pick = lambda col, label, opts, key, help=None: col.selectbox(  # noqa: E731
                label, list(opts), list(opts).index(ap.get(key, "")) if ap.get(key, "") in opts else 0, format_func=opts.get,
                key=f"ap_{key}", help=help)
            x, y, z = st.columns(3)
            ap["french_level"] = pick(x, "French level", fr, "french_level")
            ap["onsite"] = pick(y, "On-site or hybrid in my city", {"": unsaid, "yes": "Yes"}, "onsite")
            ap["full_time"] = pick(z, "Looking for a full-time role", yn, "full_time")
            x, y, z = st.columns(3)
            ap["years_experience"] = x.text_input("Years of experience", ap.get("years_experience", ""), placeholder="1")
            ap["current_employer"] = y.text_input("Current company", ap.get("current_employer", ""))
            ap["eeo"] = pick(z, "Diversity questions", {"": unsaid, "decline": "I don't wish to answer"}, "eeo",
                             "Gender, race, veteran, disability (US forms)")
            ap["ai_drafts"] = st.checkbox("Draft open questions with AI", bool(ap.get("ai_drafts", True)),
                                          help="From your CV; you review each draft")
            x, y, z = st.columns(3)
            ap["applied_before"] = pick(x, "Applied or interviewed there before", no_, "applied_before")
            ap["public_official"] = pick(y, "Public official (or close family)", no_, "public_official")
            ap["accommodation"] = pick(z, "Need adjustments for interviews", no_, "accommodation")
            section("Website accounts")
            ap["account_email"] = st.text_input("Account email", ap["account_email"], placeholder=ap["email"])
            ap["accept_terms"] = st.checkbox("Accept site terms and required consent boxes", bool(ap["accept_terms"]),
                                             help="Never newsletters, alerts or partner offers")
            accounts = apply_form.load_accounts()
            if accounts:
                show = st.toggle("Show passwords", False, key="show_passwords")
                st.dataframe(pd.DataFrame([{"website": k, "email": v.get("email", ""),
                                            "password": v.get("password", "") if show else "••••••••",
                                            "state": ACCOUNT_STATES.get(v.get("state"), v.get("state")),
                                            "since": (v.get("created") or "")[:16].replace("T", " ")}
                                           for k, v in sorted(accounts.items())]), hide_index=True, width="stretch",
                             column_config={"website": "Website", "email": "Email", "password": "Password", "state": "State",
                                            "since": "Since"})
            remembered = apply_form.load_answers()
            if remembered:
                section("Saved answers")
                keys = list(remembered)
                edited = st.data_editor(pd.DataFrame([{"keep": True, "question": remembered[k].get("question", k),
                                                       "answer": ", ".join(remembered[k]["answer"]) if isinstance(
                                                           remembered[k].get("answer"), list) else remembered[k].get("answer", ""),
                                                       "website": remembered[k].get("site", ""), "when": remembered[k].get("when", "")}
                                                      for k in keys]),
                                        hide_index=True, width="stretch", key="answers_editor",
                                        disabled=["question", "website", "when"],
                                        column_config={"keep": "Keep", "question": "Question", "answer": "Answer",
                                                       "website": "Website", "when": "When"})
                if st.button("Save answers", key="save_answers", icon=":material/save:"):
                    kept = {}
                    for k, row in zip(keys, edited.to_dict("records")):
                        if row["keep"]:
                            old = remembered[k]
                            ans = row["answer"] if not isinstance(old.get("answer"), list) else \
                                [x.strip() for x in str(row["answer"]).split(",") if x.strip()]
                            kept[k] = {**old, "answer": ans}
                    apply_form.save_answers(kept)
                    st.toast(f"{len(kept)} answers saved")


COVERAGE = (("read", "read", "green"), ("partial", "partly read", "amber"), ("failed", "blocked or failed", "red"),
            ("waiting", "not searched yet", "grey"))


def coverage_bars(running):
    """One bar per input file: how many of its websites were searched, and how each one ended."""
    with SessionLocal() as s:
        rows = file_coverage(s)
    if not rows:
        return
    out = []
    for r in rows:
        done, tot = r["total"] - r["waiting"], r["total"] or 1
        segs = "".join(f'<span class="jf-cov-seg {cls}" style="width:{100 * r[k] / tot:.2f}%" title="{r[k]} {lab}"></span>'
                       for k, lab, cls in COVERAGE if r[k])
        if not r["waiting"]:
            head = f"All {r['total']} websites searched"
        else:
            head = f"{done} / {r['total']} websites searched" + ("" if running else f" — {r['waiting']} not reached")
        legend = " · ".join(f'<span class="jf-cov-key {cls}"></span>{r[k]} {lab if k != "waiting" or running else "not reached"}'
                            for k, lab, cls in COVERAGE if r[k])
        out.append(f'<div class="jf-cov"><div class="jf-cov-head"><b>{html.escape(r["file"])}</b><span>{head}</span></div>'
                   f'<div class="jf-cov-bar" role="img" aria-label="{html.escape(r["file"])}: {head}">{segs}</div>'
                   f'<div class="jf-cov-legend">{legend}</div></div>')
    st.html('<div class="jf-covs">' + "".join(out) + "</div>")


def problems_panel(running):
    """Every website that did not work at this scan (blocked, not reachable, page gone, partly read, no offer found...),
    with the reason and what to do. Updated while the scan runs."""
    with SessionLocal() as s:
        rows = []
        for x in s.query(Source).all():
            pb = site_problem(x, scan_finished=not running, respect_robots=bool(c.get("respect_robots", False)))
            if pb and pb[0] != "Not reached":  # (left to read, not a problem: the Resume box above counts them)
                rows.append(dict(problem=pb[0], website=x.label or x.url, why=pb[1], what_to_do=pb[2],
                                 file=(x.origin or "").replace("\n", ", "), address=x.url))
    if not rows:
        return
    rows.sort(key=lambda r: (PROBLEM_ORDER.index(r["problem"]), r["website"].lower()))
    by = Counter(r["problem"] for r in rows)
    title = (f"{len(rows)} website{'s' if len(rows) > 1 else ''} did not work{' so far' if running else ''}: "
             + ", ".join(f"{by[k]} {k.lower()}" for k in PROBLEM_ORDER if by[k]))
    esc = html.escape
    groups = []
    for k in PROBLEM_ORDER:
        items = [r for r in rows if r["problem"] == k]
        if not items:
            continue
        dot = "red" if k in PROBLEM_ORDER[:5] else "grey" if k == "Not reached" else "amber"
        lis = "".join(f'<li><a href="{esc(r["address"], quote=True)}" target="_blank" rel="noopener noreferrer">{esc(r["website"])}</a>'
                      + (f' <span class="jf-prob-file">· {esc(r["file"])}</span>' if r["file"] else "")
                      + f'<div class="jf-prob-why">{esc(r["why"])}</div><div class="jf-prob-do">→ {esc(r["what_to_do"])}</div></li>'
                      for r in items)
        groups.append(f'<div><div class="jf-prob-head"><span class="jf-cov-key {dot}"></span>{esc(k)} <span>{len(items)}</span></div>'
                      f'<ul class="jf-prob-list">{lis}</ul></div>')
    df = pd.DataFrame(rows)
    with st.expander(title, expanded=not running and len(rows) <= 8):  # a long list stays one line until opened
        st.html('<div class="jf-probs">' + "".join(groups) + "</div>")
        if not running:
            st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8"), "websites_not_working.csv",
                               "text/csv", icon=":material/download:")


def _monitor():
    d, log = prog.snap()
    if d["running"]:
        st.session_state["was_running"] = True
    elif st.session_state.pop("was_running", False):
        st.rerun()  # the analysis just finished: refresh counts
    if not (d["running"] or d["finished"]):
        return
    if d["task"] != "stopped":  # stopped: the box above says how many websites are read and what is left
        st.progress(min(d["sources_done"] / (d["sources_total"] or 1), 1.0),
                    text=f"{d['task'].capitalize()} — websites {d['sources_done']} / {d['sources_total']}")
    coverage_bars(d["running"])
    problems_panel(d["running"])
    if d["ai_total"]:
        st.progress(min(d["ai_done"] / d["ai_total"], 1.0), text=f"AI analysis {d['ai_done']} / {d['ai_total']}")
    m = st.columns(4)
    m[0].metric("In date range", d["jobs"])
    m[1].metric("Too old", d["date_x"])
    m[2].metric("Filtered out", d["loc_x"] + d["title_x"])
    m[3].metric("Relevant", d["relevant"])
    if d["ai_msg"]:
        st.warning(d["ai_msg"])
    if d["type_x"] and not d["running"]:
        st.warning(f"{d['type_x']} {'offer' if d['type_x'] == 1 else 'offers'} hidden by type (internship, PhD…)")
    if not d["running"] and d["finished"]:
        st.page_link(RESULTS, label="See the results", icon=":material/arrow_forward:")
    with st.expander("Activity log"):
        st.code("\n".join(log[-60:]) or "—", language=None)


def step_analysis(running, n):
    with st.container(border=True, key="card_analysis"):
        step(3, "Analysis", bool(prog.snap()[0]["finished"]))
        cur = p.get("offer_types") or ["job"]
        p["offer_types"] = st.pills("Looking for", list(OFFER_TYPES), selection_mode="multi", default=cur,
                                    format_func=OFFER_TYPES.get, key="types") or cur
        pre = c["date_preset"] if c["date_preset"] in PRESETS else "Last 30 days"
        c["date_preset"] = st.segmented_control("Published within", PRESETS, default=pre, key="preset") or pre
        with st.expander("Sources & options"):  # a fixed label: the expander stays open while its boxes are ticked
            c["respect_robots"] = st.toggle(
                "Respect robots.txt", value=bool(c.get("respect_robots", False)), disabled=running,
                help="On: read only pages each site allows")
            c["hellowork_keywords"] = st.checkbox(
                "Search Hellowork", value=bool(c.get("hellowork_keywords", True)), disabled=running)
            b1, b2 = st.columns(2)
            c["jobspy"] = b1.checkbox(
                "Search LinkedIn and Indeed", value=bool(c.get("jobspy", True)), disabled=running)
            c["linkedin_account"] = b2.checkbox(
                "Read LinkedIn with my account", value=bool(c.get("linkedin_account", True)), disabled=running,
                help="Your LinkedIn session, in the app's browser")
            if c["jobspy"] or c["linkedin_account"]:
                places = ["France", "Île-de-France", "Paris"]
                l1, l2 = st.columns(2, vertical_alignment="bottom")
                c["boards_location"] = l1.selectbox("Location (LinkedIn, Indeed)", places,
                                                    places.index(c.get("boards_location", "France"))
                                                    if c.get("boards_location", "France") in places else 0, disabled=running)
                if c["linkedin_account"] and l2.button(
                        "Sign in to LinkedIn", icon=":material/login:", disabled=running, width="stretch"):
                    try:
                        from jobfinder.boards import open_linkedin_signin
                        if open_linkedin_signin():
                            st.success("LinkedIn is open in the app's browser.")
                        else:
                            st.error("The app's browser did not start: try again.")
                    except Exception as e:
                        st.error(f"The app's browser could not open LinkedIn: {str(e)[:150]}")
                st.caption("LinkedIn and Indeed terms forbid automated reading.")
            c["stats_with_scan"] = st.checkbox(
                "Update statistics after this scan", value=bool(c.get("stats_with_scan")), disabled=running)
            with SessionLocal() as s:
                kept = recent_count(s)
            confirm = False
            if kept:
                k1, k2 = st.columns([3, 1], vertical_alignment="center")
                k1.caption(f"{kept:,} recent offers kept (24 h)")
                with k2.popover("Delete them", icon=":material/delete:", disabled=running, width="stretch"):
                    st.caption("Also clears the current results.")
                    confirm = st.button("Delete", type="primary", icon=":material/delete:", key="kept_delete")
            if confirm:
                try:
                    st.session_state["kept_msg"] = f"{forget_recent_offers():,} kept offers deleted, and the current results"
                except RuntimeError as e:
                    st.session_state["kept_msg"] = str(e)
                st.rerun()
        if st.session_state.get("kept_msg"):
            st.toast(st.session_state.pop("kept_msg"))
        with SessionLocal() as s:
            left = None if running else unfinished_scan(s)
        if left:
            unfinished_box(left)
        x, y, z = st.columns([1, 1, 3], vertical_alignment="center")
        # the scan's state in two chips beside the buttons: the AI, and whether offers can be compared with a CV
        with z.container(key="scan_state"):
            st.html(chips([("AI ready", "green") if _has_ai() else ("No AI key", "red"),
                           ("" if n["cvs"] else "No CV", "yellow")]))
        if not left and x.button("Start", type="primary", disabled=running or not n["sites"], icon=":material/play_arrow:",
                                 width="stretch"):
            start_scan()
        if y.button("Stop", disabled=not running, icon=":material/stop:", width="stretch"):
            prog.cancel.set()
        st.fragment(run_every=2 if running else None)(_monitor)()


def start_scan(resume=None):
    """A new scan of every website with today's settings, or the resumed one: its websites still to read, with its own
    search settings and profile, and today's AI settings and keys (credits added in between are used)."""
    if resume:
        ids, cfg, prof = resume["todo"], {**c, **resume.get("cfg", {})}, resume.get("profile") or p
    else:
        with SessionLocal() as s:
            if s.query(Job).count():  # the last scan's results, kept until now (app closed and opened again): discarded
                start_fresh(s)  # (its offers of the last 24 h are reused: not opened nor analysed again)
            keyword_sources(s, c)  # Hellowork searched with the profile's keywords (when ticked)
            ids = [r.id for r in s.query(Source).all()]
        cfg, prof = c, p
    cfg, prof, keys = json.loads(json.dumps(cfg)), json.loads(json.dumps(prof)), dict(KEYS)
    cfg["_keys"] = keys  # in memory only (never saved): lets the AI read pages and offers
    threading.Thread(target=_scan_and_record, args=(ids, cfg, prof, keys, resume), daemon=True).start()
    st.rerun()


def _scan_and_record(ids, cfg, prof, keys, resume=None):
    """The scan, then its own figures stored in the statistics history (every scan, finished or not)."""
    run_scan(ids, cfg, prof, prog, lambda pr, feed: analyze_pipeline(cfg, prof, keys, pr, feed), resume=resume)
    if llm.STOPPING.is_set():  # the app is stopping: its own stop records the scan
        return
    with SessionLocal() as s:
        market.record_scan(s, prog.snap()[0], dict(llm.USAGE))
    _save_progress(prog)  # the scan panel as it ends: shown again at the next launch


def _auto_resume(left):
    """Checked every minute while the Search page is open: the AI's quota has freed up, the scan resumes by itself."""
    if left.get("resume_at") and time.time() >= left["resume_at"] and not prog.snap()[0]["running"]:
        with SessionLocal() as s:
            still = unfinished_scan(s)
        if still and still.get("started") == left.get("started"):
            st.toast("The AI's quota is free again: the scan resumes", icon=":material/play_arrow:")
            start_scan(resume=still)


def unfinished_box(left):
    """The last scan did not finish (Stop, time limit, AI credits, app closed): resume it, or start again."""
    started = datetime.fromisoformat(left["started"]).replace(tzinfo=timezone.utc).astimezone()  # saved in UTC: local time
    total = len(left.get("source_ids") or [])
    with st.container(border=True, key="card_resume"):
        st.markdown(f"**Last scan unfinished** — {html.escape(left.get('why') or 'stopped')}")
        st.caption(f"Started {started:%d %b, %H:%M} · {left['done']:,} / {total:,} websites"
                   + (f" · {left['pending']:,} offers to analyse" if left["pending"] else ""))
        at = left.get("resume_at")
        if at:  # every AI quota was out: it resumes by itself when the first one frees up (this page open)
            when = datetime.fromtimestamp(at)
            st.info(f"Resumes by itself at **{when:%H:%M}**{'' if when.date() == datetime.now().date() else f' on {when:%d %b}'}",
                    icon=":material/schedule:")
            st.fragment(run_every=60)(_auto_resume)(left)
        a, b, _ = st.columns([1, 1, 3])
        if a.button("Resume", type="primary", icon=":material/play_arrow:", width="stretch", key="resume_scan"):
            start_scan(resume=left)
        if b.button("Start again", icon=":material/restart_alt:", width="stretch", key="restart_scan"):
            with SessionLocal() as s:
                restart_session(s)
            start_scan()


def page_search():
    shell("Search")
    _followup_link("fu_search")
    elsewhere = scan_running_elsewhere()
    if elsewhere:  # a scan started outside this app (script, other window): its data is kept and nothing can change
        st.warning("Another scan is running: wait for it to end.", icon=":material/lock:")
    running, n = prog.snap()[0]["running"] or elsewhere, counts()
    step_websites(running, n)
    step_cv(running, n)
    step_analysis(running, n)


# =================================================================== page 2: results
# why an offer is in 'To check', in the user's words (analysis.py's flags)
FLAG_TEXT = {"senior_role": "senior or lead role: check the experience asked",
             "description_too_short": "very short description: read the offer itself",
             "AI_says_not_relevant_but_the_title_matches_your_profile": "the AI scored it low, but its title matches your profile",
             "AI_says_non_technical_role_but_the_title_matches_your_profile":
                 "the AI saw a non-technical role, but its title matches your profile",
             "relevance_needs_review": "the AI was unsure",
             "AI_readings_disagree": "two AI readings disagree",
             "publication_date_conflict": "two different publication dates",
             "location_conflict": "two different locations",
             "location_unverified": "location not confirmed in France"}
CONTRACT_LABEL = {"cdi": "CDI", "cdd": "CDD", "vie": "VIE", "phd": "PhD", "postdoc": "Post-doc", "interim": "Interim",
                  "freelance": "Freelance", "alternance": "Apprenticeship", "internship": "Internship"}


def online_for(since):
    """'2026-10-12' -> '2026-10-12 (30 days)': how long the app has seen the offer online."""
    try:
        n = (datetime.now().date() - datetime.strptime(since, "%Y-%m-%d").date()).days
    except (TypeError, ValueError):
        return ""
    return f"{since} ({'today' if n <= 0 else '1 day' if n == 1 else f'{n} days'})"


def _rows():
    with SessionLocal() as s:
        out, applied = [], applied_offers(s)  # the offers the user applied to (their own record, kept between sessions)
        for j in s.query(Job).filter(Job.status != "out_of_range").all():
            ti = (j.extra or {}).get("title_info") or {}
            closed = bool((j.extra or {}).get("closed"))  # its application window found the offer closed
            r = j.relevance_json or {}
            kind = r.get("contract_kind") if r.get("contract_kind") not in (None, "unknown") else (ti.get("training") or ti.get("contract") or "")
            out.append(dict(uid=j.uid, title=f"(closed) {j.title}" if closed else j.title, company=j.employer,
                            location=j.location_original or "",
                            # ISO text: sorts by date ('not stated' is written in after sorting)
                            published=f"{j.pub_date:%Y-%m-%d}" if j.pub_date else "",
                            online_since=online_for((j.extra or {}).get("first_seen")),
                            type=CONTRACT_LABEL.get(kind) or OFFER_TYPES.get(kind, kind).split(" (")[0] if kind else "not stated",
                            topics=", ".join(r.get("research_topics") or ti.get("topics", [])),
                            relevance=j.relevance_score, match=j.match_score, link=web_link(offer_link(j.url, j.title, j.apply_url)),
                            # the app's own page for the offer, which opens and fills its application at once
                            fill=None if closed else f"/results?fill={j.uid}",
                            applied=bool(applied.get(j.uid) or applied.get((j.url or "").rstrip("/"))),
                            why=_why(j), status=j.status, closed=closed))
    return pd.DataFrame(out)


def _why(j) -> str:
    """Why an offer is to check, or excluded, in a few words (the 'To check' and 'Excluded' views)."""
    if j.status == "review":
        return "; ".join(FLAG_TEXT.get(f, f.replace("_", " ")) for f in (j.review_flags or "").split(",")
                         if f and f != "publication_date_unknown") or "to check"
    return (j.reason or "")[:160] if j.status == "excluded" else ""


def page_results():
    shell("Results")
    _followup_link("fu_results")
    df = _rows()
    fill = st.query_params.get("fill")
    queue_box = st.container()  # the applications asked, filled one after the other (_fill_queue, drawn at the end)
    top = st.container()  # the row's 'fill' link: that offer's card, its application opened and filled at once
    if df.empty:
        st.html('<div class="jf-empty"><div class="jf-big">No offers yet</div></div>')
        st.page_link(st.Page(page_search, title="Search", default=True), label="Go to Search", icon=":material/travel_explore:")
        return
    views = {"Relevant": ["relevant"], "To check": ["review"], "Not analysed": ["candidate"], "Excluded": ["excluded"], "All": None,
             "Applied": "applied"}
    label = lambda k: f"{k} ({len(df) if views[k] is None else int(df.applied.sum()) if views[k] == 'applied' else int(df.status.isin(views[k]).sum())})"
    a, b, e = st.columns([3, 1.6, 0.6], vertical_alignment="center")
    view = a.segmented_control("Show", list(views), default="Relevant", format_func=label, key="view",
                               label_visibility="collapsed") or "Relevant"
    q = b.text_input("Filter", placeholder="Filter", label_visibility="collapsed",
                     icon=":material/search:")
    v = df if views[view] is None else df[df.applied] if views[view] == "applied" else df[df.status.isin(views[view])]
    if view == "Relevant" and not q:
        _best_strip(df)
    if q:
        v = v[(v.title + " " + v.company.fillna("") + " " + v.topics + " " + v.type).str.lower().str.contains(q.lower(), regex=False)]
    v = v.sort_values(["closed", "match", "relevance", "published"], ascending=[True, False, False, False], na_position="last")
    v = v.assign(published=v.published.where(v.published != "", "not stated"))
    # up to 20 rows on screen at once; the table scrolls beyond
    sel = st.dataframe(v.drop(columns=["uid", "status", "closed"]), width="stretch", hide_index=True, height=38 + 35 * min(max(len(v), 1), 20),
                       on_select="rerun", selection_mode="single-row", key="grid",
                       # the actions (read, fill, applied) within the screen's width; dates and topics after them
                       column_order=["title"] + (["why"] if view in ("To check", "Excluded") else [])
                       + ["company", "location", "published", "type", "relevance", "match", "link", "fill", "applied",
                          "online_since", "topics"],
                       column_config={"title": st.column_config.TextColumn(  # the others fit their text
                                          "Title", width="medium" if view in ("To check", "Excluded") else "large"),
                                      "why": st.column_config.TextColumn("Why", width="medium"),
                                      "company": "Company", "location": "Location", "published": "Published", "topics": "Topics",
                                      "online_since": st.column_config.TextColumn("Online since",
                                                                                  help="First day the app saw it"),
                                      "type": st.column_config.TextColumn("Contract"),
                                      "relevance": st.column_config.ProgressColumn("Relevance", min_value=0, max_value=100,
                                                                                   format="%d"),
                                      "match": st.column_config.ProgressColumn("CV match", min_value=0, max_value=100, format="%d"),
                                      "link": st.column_config.LinkColumn("Description", display_text="read"),
                                      "fill": st.column_config.LinkColumn(
                                          "Apply", display_text="fill", help="Opens the application, filled; you submit"),
                                      "applied": st.column_config.CheckboxColumn("Applied")})
    e.download_button("CSV", v.drop(columns=["uid", "fill"]).to_csv(index=False), "offers.csv", icon=":material/download:",
                      width="stretch")
    if v.empty:
        st.caption("No matching offer")
    rows = sel.selection.rows if sel and sel.selection else []
    rows = [r for r in rows if r < len(v)]  # a row chosen before the list got shorter (a filter, 'Keep this offer')
    pick = v.iloc[rows[0]].uid if rows else None
    if pick != st.session_state.get("grid_pick"):  # a row chosen in the table: its card, no longer one from the list
        st.session_state["grid_pick"] = pick
        st.session_state.pop("card_uid", None)
    shown = st.session_state.get("card_uid")
    if shown and shown in set(df.uid):  # 'Show' in the list of the applications
        with top:
            job_detail(shown)
            st.divider()
    elif rows:
        if fill:
            del st.query_params["fill"]  # a row chosen in the table replaces the offer of the link
        job_detail(pick)
    elif fill and fill in set(df.uid):
        with top:
            job_detail(fill, autostart=True)
            st.divider()
    with queue_box:  # drawn last, so an offer just asked on its card is in it; refreshed every 2 s while there are some
        st.fragment(run_every=2 if apply_form.WINDOW.status else None)(_fill_queue)()


def _best_strip(df):
    """'Today's best': the 3 offers to apply to first (relevance + CV match + freshness, not applied, not closed), one
    click to open each card. No AI."""
    best = followup.best_today(df.to_dict("records"), 3)
    if not best:
        return
    cols = st.columns([0.8] + [2] * len(best) + [0.01] * (3 - len(best)), vertical_alignment="center")
    cols[0].html('<div class="jf-best">Today’s best</div>')
    for col, r in zip(cols[1:], best):
        name = f"{r['company'] or ''} · {r['title'] or ''}".strip(" ·")
        if col.button(name[:44] + ("…" if len(name) > 44 else ""), key=f"best_{r['uid']}", icon=":material/bolt:",
                      width="stretch", help=r["title"]):
            st.session_state["card_uid"] = r["uid"]
            st.rerun()


QUEUE_STATES = {"queued": ("waiting", "yellow"), "opening": ("filling…", "blue"), "working": ("filling…", "blue"),
                "filled": ("filled: check, submit", "green"), "nothing": ("nothing to fill", ""),
                "no_form": ("no form found", "yellow"), "needs_user": ("needs you", "red"),
                "needs_code": ("email code needed", "red"), "needs_link": ("email link needed", "red"),
                "wrong_password": ("password refused", "red"), "blocked": ("blocked", "red"),
                "gone": ("offer closed", ""), "by_email": ("apply by email", "blue"), "error": ("error", "red")}


def _fill_queue():
    """The applications asked in this run of the app, in the order asked (the user's request, 28 Nov 2026: ask the next
    offer while the first one fills, to go quickly). Each one's state and its card one click away; a waiting one can be
    taken out of the queue, a finished one cleared from the list (its window stays open)."""
    items = apply_form.WINDOW.listing()
    if not items:
        return
    with SessionLocal() as s:
        names = {u: (t, e) for u, t, e in s.query(Job.uid, Job.title, Job.employer).filter(Job.uid.in_([u for u, _ in items]))}
    busy = [u for u, x in items if x.get("state") in apply_form.BUSY_STATES]
    ready = sum(x.get("state") not in apply_form.BUSY_STATES and x.get("state") not in ("gone", "error") for _, x in items)
    with st.container(border=True, key="fill_queue"):
        h1, h2 = st.columns([4, 1], vertical_alignment="center")
        h1.html(f'<div class="jf-section">Application window · {len(busy)} in progress · {ready} to check</div>')
        if len(items) > len(busy) and h2.button("Clear finished", key="q_clear", width="stretch"):
            for u, _ in items:
                apply_form.WINDOW.forget(u)  # never one waiting or being filled
            st.rerun()
        low = apply_form.WINDOW.short_of_memory
        if low is not None and busy:
            m1, m2 = st.columns([4, 1], vertical_alignment="center")
            m1.warning(f"Low memory ({low} MB free): close finished windows.", icon=":material/memory:")
            if m2.button("Open it anyway", key="q_anyway", width="stretch"):
                apply_form.WINDOW.open_anyway()
        box = st.container(height=330 if len(items) > 5 else "content", border=False)  # more than 5: it scrolls
        for n, (uid, x) in enumerate(items, 1):
            title, employer = names.get(uid, ("(offer no longer in the results)", ""))
            label, cls = QUEUE_STATES.get(x.get("state"), (x.get("state", ""), ""))
            a, b, c1, c2 = box.columns([5, 2, 1, 1], vertical_alignment="center")
            a.html(f'<div class="jf-kv"><b>{n}. {html.escape(title or "")[:90]}</b> {html.escape(employer or "")[:40]}</div>')
            a.caption((x.get("message") or "")[:170])
            b.html(chips([(label, cls)]))
            if c1.button("Show", key=f"q_show_{uid}", width="stretch"):
                st.session_state["card_uid"] = uid
                st.rerun()
            if x.get("state") == "queued":
                if c2.button("Remove", key=f"q_rm_{uid}", width="stretch"):
                    apply_form.WINDOW.cancel(uid)
                    st.rerun()
            elif uid not in busy and c2.button("Clear", key=f"q_cl_{uid}", width="stretch"):
                apply_form.WINDOW.forget(uid)
                st.rerun()


def _applied_check(s, j, link):
    """'I applied to this offer': ticked, the offer's title, company, place and link are kept in the user's applications
    (the Applications page), even after a new session clears the offers."""
    row = s.query(Application).filter(Application.job_uid == j.uid).first()
    done = st.checkbox("I applied to this offer", value=row is not None, key=f"applied_{j.uid}")
    if done != (row is not None):
        set_applied(s, j, done, link or "")
        st.toast("Added to your applications" if done else "Removed from your applications", icon=":material/checklist:")
        st.rerun()
    if row is not None:
        st.caption(f"Applied {row.applied_on.replace(tzinfo=timezone.utc).astimezone():%d %b %Y} · {row.status}")
    elif before := followup.applied_here(s.query(Application).all(), j.employer or "", j.uid):
        st.caption(":material/history: Applied here before: " + "; ".join(
            f"{a.title} · {a.applied_on.replace(tzinfo=timezone.utc).astimezone():%d %b} · {a.status}" for a in before[:3]))


def job_detail(uid, autostart=False):
    with SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first()
        ti, r = (j.extra or {}).get("title_info") or {}, j.relevance_json or {}
        label, cls = STATUS.get(j.status, (j.status, ""))
        link = web_link(offer_link(j.url, j.title, j.apply_url))
        seen = (j.extra or {}).get("first_seen")
        kind = r.get("contract_kind") if r.get("contract_kind") not in (None, "unknown") else (
            ti.get("contract") if ti.get("contract") not in (None, "", "unknown") else ti.get("training"))
        score = r.get("relevance_score", j.relevance_score) if r else j.relevance_score
        with st.container(border=True, key="card_offer"):
            st.subheader(j.title, anchor=False)
            # one glance: company, place, date, relevance, status, contract
            when = f"{j.pub_date:%d %b %Y}" if j.pub_date else (f"no date · online since {seen}" if seen else "no date")
            st.html(chips([(j.employer, "navy"), (j.location_original or "place unknown", ""),
                           (when, "" if j.pub_date else "yellow"),
                           (f"relevance {score:.0f}" if score is not None else "", "blue"),
                           ("" if j.status == "relevant" else label, cls),  # 'Relevant' is the view it is listed in
                           # the contract itself (CDI, CDD); a plain 'job' with no contract stated says nothing
                           (CONTRACT_LABEL.get(kind or "") or ("" if kind == "job" else OFFER_TYPES.get(kind or "", "")), ""),
                           ("research subject" if ti.get("kind") == "research_topic" else "", "blue")]))
            if r.get("reasoning_summary"):
                st.caption(r["reasoning_summary"])
            _apply_controls(s, j, link, autostart)
            _applied_check(s, j, link)
            if j.status == "review":
                flags = [FLAG_TEXT.get(f, f.replace("_", " ")) for f in (j.review_flags or "").split(",")
                         if f and f != "publication_date_unknown"]
                k1, k2 = st.columns([4, 1], vertical_alignment="center")
                k1.info("To check: " + " · ".join(flags) if flags else "To check.", icon=":material/flag:")
                if k2.button("Keep this offer", icon=":material/check:", width="stretch"):
                    j.status, j.review_flags = ("relevant" if j.relevance_score is not None else "candidate"), ""
                    s.commit()
                    st.rerun()
            elif j.status == "excluded":
                st.caption(f"Excluded: {j.reason}")
        with st.expander("Description & details"):
            topics = r.get("research_topics") or ti.get("topics") or []
            st.html(chips([({"fr": "français", "en": "English"}.get(ti.get("lang"), ""), "")] + [(t, "") for t in topics[:6]]))
            facts = [f"**Published** {f'{j.pub_date:%d %b %Y}' if j.pub_date else 'not stated'}"
                     + (f" · online since {online_for(seen)}" if seen and not (j.pub_date and seen == f"{j.pub_date:%Y-%m-%d}") else "")
                     + (f" · {j.date_source}" if j.date_source else "")
                     + (f" · “{j.pub_date_text[:80]}”" if j.pub_date_text else ""),
                     f"**Location** {j.location_original or 'unknown'}" + (f" · {j.location_evidence}" if j.location_evidence else "")]
            st.caption("  \n".join(facts))
            st.write(j.description or "(none)")
        _tracked_cv(s, j)
        _interview_prep(s, j)
        _cv_and_letter(s, j)


ACCOUNT_STATES = {"created": "created", "sent": "sent", "waiting_code": "waiting for the email code",
                  "waiting_link": "waiting for the email link", "creating": "not sent yet",
                  "wrong_password": "password refused"}
FIELD_NAMES = {"first_name": "first name", "last_name": "last name", "full_name": "full name", "email": "email",
               "phone": "phone", "address": "address", "postal_code": "postal code", "city": "city", "country": "country",
               "linkedin": "LinkedIn", "website": "website", "civility": "civility", "nationality": "nationality",
               "degree": "degree", "school": "school", "grad_year": "graduation year", "field_of_study": "field of study",
               "work_authorization": "right to work", "sponsorship": "visa sponsorship", "how_heard": "how you heard",
               "cover_letter": "cover letter", "cv": "CV (attached)", "remembered": "your answers from other websites",
               "salary": "salary expectation", "availability": "availability", "english": "English level",
               "phone_type": "phone type", "relocation": "based in / relocation", "consent": "consent (you allowed it)",
               "french": "French level", "eu_national": "EU national", "years_experience": "years of experience",
               "full_time": "full-time role", "onsite": "on-site / hybrid work", "current_company": "current company",
               "applied_before": "applied before", "public_official": "public official", "accommodation": "interview adjustments",
               "eeo": "diversity questions (not answered)", "ai_draft": "answers drafted by AI (check them)",
               "contract_type": "contract type", "worked_before": "worked there before (from your CV)",
               "subject": "message subject"}


def _cv_linkedin() -> str:
    """The LinkedIn address the user's CVs give (the library, else an uploaded CV)."""
    with SessionLocal() as s:
        texts = [d.text for d in s.query(CVDocument).filter_by(enabled=True)]
    return cvlib.linkedin_url(_track_cfg()["library"] or None, texts)


def _apply_letter(s, j):
    """The text pasted into the form's cover-letter box: a short message of 5 lines at most (greeting, 3 sentences at most,
    signature), written once for the offer with the AI and kept. The full letter (LaTeX / PDF, below) is the file the user
    attaches. -> (text, where it comes from)"""
    saved = apply_form.message_path(j.uid)
    if saved.exists():
        return apply_form.clamp_lines(saved.read_text(encoding="utf-8")), "saved"
    cv = _letter_cv(s, j)
    if cv is None:
        return "", "no CV"
    try:
        msg = cvm.generate_form_message(s, j, cv, run_config(c), KEYS)
    except llm.AIError as e:
        return "", f"not written: {str(e)[:150]}"
    text = apply_form.form_message(ap, msg.lines)
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(text, encoding="utf-8")
    return text, "written"


def _free_page_reader():
    """A page the rules do not understand, without an Anthropic key: read once by the free models of the user's other
    keys (structure only), from the application window's thread with its own database session (the AI cache)."""
    cfg, keys = {**run_config(c), "_timeout": 25, "_no_wait": True}, dict(KEYS)  # the user waits at the window

    def ask(prompt, schema, system):
        with SessionLocal() as s2:
            return llm.call_json(prompt, schema, cfg, s2, keys, system=system)
    return ask


def _tracked_offer(s, uid):
    """An offer typed on the Applications page (a tracking ID, not among the results), as the application window needs
    it: its title, company and link, from the CV made for it. None without one."""
    from types import SimpleNamespace
    rec = cvlib.latest_for(s, uid)
    if rec is None:
        return None
    return SimpleNamespace(uid=uid, title=rec.title or "", employer=rec.employer or "", url=rec.offer_url or "",
                           apply_url="", description="", location_original="", best_cv="", match_json={}, extra={})


def _apply_cv(uid) -> str:
    """The CV the form's CV field takes, found at once (nothing is built here: the click must answer at once): the
    offer's tracked CV, else the uploaded CV that matches the offer best, else the first CV uploaded. The tracked CV
    itself is made in the background while the offer's page opens (_prepare_application). A CV made for the offer on
    the Applications page (a tracking ID) is always the one attached."""
    with SessionLocal() as s:
        rec = cvlib.latest_for(s, uid) if _track_cfg()["fill"] or jobtrack.is_typed_key(uid) else None
        if rec:
            return rec.pdf_path
        j = s.query(Job).filter_by(uid=uid).first()
        cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok" and x.path]
        cv = next((x for x in cvs if j is not None and x.name == j.best_cv), cvs[0] if cvs else None)
        return str(cv.path) if cv and Path(cv.path).exists() else ""


def _offer_variant(s, j, tc):
    """(the library CV for the offer, its tracked CV or None): the tracked CV's own CV when it has one, else the CV the
    offer's words choose. (None, None) without a library."""
    ds, design = _library(tc)
    rec = cvlib.latest_for(s, j.uid)
    if rec is not None:
        return next((v for v in ds.get(rec.design, []) if v.key == rec.variant), None), rec
    return (_auto_variant(j, ds[design])[0] if ds else None), None


def _make_tracked(uid, tc=None, v=None, why=None) -> str:
    """The offer's tracked CV (adapted to the offer when allowed), its own database session (a background thread): the
    one already made, else made now; v (a CV chosen on the card): the offer's record of that same CV when there is one
    (one tag per company and CV: cvlib.make_tracked_cv reuse), else a new one. -> its PDF, '' when it cannot be made
    (the uploaded CV is attached instead; why['cv']: the reason, for the screen). Raises nothing."""
    tc = tc or _track_cfg()
    if v is None and not tc["fill"]:
        return ""
    with cvlib.offer_lock(uid), SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first()
        if j is None:
            return ""
        if v is None:
            v, rec = _offer_variant(s, j, tc)
            if rec is not None:
                return rec.pdf_path
            if v is None:
                return ""
        try:
            return cvlib.make_tracked_cv(s, v, _employer(j), j.title or "", j.uid, offer_link(j.url, j.title, j.apply_url)
                                         or "", APPLICANT, _offer_text(j), _cv_ai(tc)).pdf_path
        except Exception as e:  # noqa: BLE001
            s.rollback()
            LOG.warning("tracked CV not made for %s: %s", uid, e)
            if why is not None:
                why["cv"] = _short_err(e)
            return ""


def _within(seconds, fn, *args):
    """fn(*args), or TimeoutError after 'seconds' (fn goes on alone in the background): an AI provider that retries for
    minutes never holds the application window."""
    box = {}

    def run():
        try:
            box["v"] = fn(*args)
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
    th = threading.Thread(target=run, daemon=True, name="ai-call")
    th.start()
    th.join(seconds)
    if th.is_alive():
        raise TimeoutError(f"the AI did not answer within {seconds} s")
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _letter_cv(s, j, v=None):
    """The CV the letter and the message are written from: the one sent with them (v, the offer's tracked CV, or the CV
    its words choose), else the uploaded CV that matches best. -> an object with .name and .text, or None."""
    from types import SimpleNamespace
    if v is None:
        v, _ = _offer_variant(s, j, _track_cfg())
    if v is not None:  # named after the uploaded CV the offer was matched with: its verified evidence is used
        same = re.sub(r"[^A-Z]", "", (j.best_cv or "").upper()).endswith(v.role.upper() + v.lang.upper())
        name = j.best_cv if same and j.best_cv in (j.match_json or {}) else v.key
        return SimpleNamespace(name=name, text=cvlib.variant_text(v))
    cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
    return next((x for x in cvs if x.name == j.best_cv), cvs[0] if cvs else None)


def _make_letter_pdf(uid, v=None, fresh=False) -> str:
    """The offer's cover letter as a PDF, written (AI) and compiled now, only when it is needed: a form with a letter
    field, or the card's button (fresh: a new version, from the CV v chosen there). Else the latest letter is reused.
    -> its PDF or ''."""
    with cvlib.offer_lock(uid + "#letter"):
        got = "" if fresh else _apply_letter_pdf(uid)
        if got:
            return got
        if not APPLICANT.get("name"):
            raise RuntimeError("add your name first (Search › Your details)")
        slow = (c.get("model") or {}).get("provider") == "ollama" and not c.get("auto_models")  # one local model
        cfg, keys = {**run_config(c), "_timeout": 140 if slow else 60}, dict(KEYS)

        def write():  # its own session: on a timeout it ends alone in the background (the next call reuses its letter)
            with SessionLocal() as s:
                j = s.query(Job).filter_by(uid=uid).first()
                cv = _letter_cv(s, j, v) if j is not None else None
                if cv is None:
                    return ""
                letter = cvm.generate_letter_content(s, j, cv, cfg, keys)
                cl = cvm.save_letter(s, j, cv.name, cvm.build_tex(APPLICANT, j, letter), letter=letter,
                                     html_source=cvm.build_html(APPLICANT, j, letter))
                return cl.pdf_path or ""
        return _within(150, write)


def _ai_drafter(uid):
    """The open questions of a form ('What are you looking for in a role?'), drafted from the offer's CV by the user's AI
    models, only when the user lets the CV reach them (the consent of step 2) and keeps drafts on (Settings)."""
    if not ap.get("ai_drafts", True):
        return None
    cfg, keys = {**run_config(c), "_timeout": 40, "_no_wait": True}, dict(KEYS)
    with SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first()
        cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
        cv = next((x for x in cvs if j is not None and x.name == j.best_cv), cvs[0] if cvs else None)
        text = (cv.text or "") if cv else ""

    def ask(prompt, schema, system):
        llm.require_cv_consent(cfg)  # the CV text goes in the prompt: never to a provider the user did not allow
        with SessionLocal() as s2:
            return llm.call_json(prompt, schema, cfg, s2, keys, system=system)
    return apply_form.claude_forms.drafter(ask, text) if text.strip() else None


def _apply_letter_pdf(uid) -> str:
    """The offer's latest cover letter as a PDF (written and compiled on its card), for a form's letter file field."""
    with SessionLocal() as s:
        for cl in s.query(CoverLetter).filter_by(job_uid=uid).order_by(CoverLetter.version.desc()).all():
            if cl.pdf_path and Path(cl.pdf_path).exists():
                return str(cl.pdf_path)
    return ""


def _letter(uid):
    """(text, where it comes from) of the short message pasted in the offer's form: written in the background once its
    fill is asked, kept by the application window with the offer's status (read from any page, any rerun)."""
    stt = apply_form.WINDOW.status.get(uid) or {}
    return stt.get("letter", ""), stt.get("letter_note", "")


def _prepare_letter(uid):
    """The offer's short message written (the AI) in the window's background pool, while the offers asked before it
    fill: the user can go on to the next offer at once (a page rerun never stops it)."""
    with SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first() or _tracked_offer(s, uid)  # a tracking ID's offer: from its CV
        text, note = _apply_letter(s, j) if j is not None else ("", "offer gone")
    return {"letter": text, "letter_note": note}


def _prepare_application(uid):
    """Started in the window's background pool at the click, while the offers before it fill and its page opens: the
    CV made for the offer and its short message, at the same time. (The cover letter waits until a form asks for one.)"""
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as Late
    ex = ThreadPoolExecutor(2, thread_name_prefix="prepare")
    cv = ex.submit(_make_tracked, uid)
    msg = ex.submit(_prepare_letter, uid)
    ex.shutdown(wait=False)  # a late CV goes on alone: the next fill or resume finds it (cvlib.latest_for)
    out = msg.result()
    try:
        out["cv_path"] = cv.result(timeout=150)
    except Late:
        LOG.info("tracked CV for %s not ready in time: the form gets the uploaded CV", uid)
        out["cv_path"] = ""
    return out


def _apply_job(uid, code=""):
    """What the application window needs: the details, the message, the CV, the account email, the user's choices, the
    keys."""
    text = _letter(uid)[0]
    with SessionLocal() as s:
        j = s.query(Job).filter(Job.uid == uid).first() or _tracked_offer(s, uid)  # a tracking ID's offer too
        title, employer = (j.title or "", j.employer or "") if j is not None else ("", "")
        cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
        cv = next((x for x in cvs if j is not None and x.name == j.best_cv), cvs[0] if cvs else None)
        cv_text = (cv.text or "")[:30000] if cv else ""
    values = {**apply_form.form_values({**ap, "linkedin": ap.get("linkedin") or _cv_linkedin()}), "position": re.sub(r"\s+", " ", title).strip()[:120],  # 'Poste recherché'
              # 'Have you ever worked at <company> before?': 'no' only when the CV never names it (kept on this computer)
              "_cv_text": cv_text, "_employer": employer}
    return {"values": values, "letter": text, "email": ap["account_email"] or ap["email"],
            "allow_terms": bool(ap["accept_terms"]), "ai_key": KEYS.get("anthropic", ""), "ai_free": _free_page_reader(),
            "cv_path": _apply_cv(uid), "letter_path": _letter_for_form(uid), "code": code, "ai_draft": _ai_drafter(uid)}


def _letter_for_form(uid):
    """The letter the form's letter field takes: the one already made, else a function that writes it the moment a form
    shows a letter field (never for a form without one), when the CVs page allows it."""
    got = _apply_letter_pdf(uid)
    if got or not _track_cfg()["letter"]:
        return got
    tried = {}

    def make():  # tried once per fill: a form scanned again never calls the AI again
        if "r" not in tried:
            try:
                tried["r"] = _make_letter_pdf(uid)
            except Exception as e:  # noqa: BLE001
                tried["r"], tried["e"] = "", e
        if "e" in tried:
            raise tried["e"]
        return tried["r"]
    return make


def _mark_closed(uid, why):
    """The application window found the offer closed (its page says so, or its address now leads to the website's home
    page): kept on the offer, so the Results table says it and offers no 'fill' link any more."""
    with SessionLocal() as s:
        j = s.query(Job).filter(Job.uid == uid).first()
        if j is not None and not (j.extra or {}).get("closed"):
            j.extra = {**(j.extra or {}), "closed": datetime.now().strftime("%Y-%m-%d"), "closed_why": (why or "")[:300]}
            s.commit()


def _apply_status(uid):
    stt = apply_form.WINDOW.status.get(uid)
    if not stt:
        return
    msg = stt.get("message", "")
    if stt.get("state") == "gone":
        _mark_closed(uid, msg)
    show = {"filled": st.success, "nothing": st.info, "no_form": st.warning, "needs_user": st.warning,
            "needs_code": st.warning, "needs_link": st.warning, "wrong_password": st.warning, "blocked": st.warning, "gone": st.warning, "by_email": st.info,
            "error": st.error}.get(stt.get("state"), st.info)
    show(msg + (" Filled: " + ", ".join(FIELD_NAMES.get(k, k) for k in stt.get("filled", [])) + "." if stt.get("filled") else ""),
         icon=":material/assignment_turned_in:")
    if stt.get("state") == "needs_code":  # here, in the part that follows the window: the box shows as soon as it is asked
        c1, c2 = st.columns([2, 1])
        code = c1.text_input("Code from the email", key=f"code{uid}", label_visibility="collapsed",
                             placeholder="Code received by email")
        if c2.button("Send the code", key=f"sc{uid}", icon=":material/send:", width="stretch") and code.strip():
            apply_form.WINDOW.resume(uid, _apply_job(uid, code.strip()))
    if stt.get("state") in ("needs_link", "wrong_password") and stt.get("site"):
        # some websites email a password they made (Talentsoft, MAIF): kept with the account, then the app signs in
        c1, c2 = st.columns([2, 1])
        given = c1.text_input("Password from the email", key=f"pw{uid}", type="password", label_visibility="collapsed",
                              placeholder="Password from the email")
        if c2.button("Use this password", key=f"up{uid}", icon=":material/key:", width="stretch") and given.strip():
            apply_form.set_account(stt["site"], None, password=given.strip(), state="created",
                                   password_from="the website's email")
            apply_form.WINDOW.resume(uid, _apply_job(uid))
        l1, l2 = st.columns([2, 1])  # or the email's link (activate the account, set its password): opened in the window
        link = l1.text_input("Link from the email", key=f"ln{uid}", label_visibility="collapsed",
                             placeholder="Or the link from the email")
        if l2.button("Open the link", key=f"ol{uid}", icon=":material/link:", width="stretch") and link.strip():
            if link.strip().lower().startswith("https://"):
                apply_form.WINDOW.open_link(uid, link.strip(), _apply_job(uid))
            else:
                st.warning("Paste the whole link, starting with https://")
    if stt.get("state") == "by_email" and stt.get("mail"):  # the email ready in the user's mail program, files beside it
        with SessionLocal() as s:
            title = s.query(Job.title).filter(Job.uid == uid).scalar() or getattr(_tracked_offer(s, uid), "title", "")
        mail = apply_form.email_draft(stt["mail"], title, _letter(uid)[0])
        c1, c2, c3 = st.columns(3)
        c1.link_button("Write the email", mail["url"], icon=":material/mail:", width="stretch", help=f"To {stt['mail']}")
        for col, path, label in ((c2, _apply_cv(uid), "CV to attach"), (c3, _apply_letter_pdf(uid), "Letter to attach")):
            if path:
                col.download_button(label, Path(path).read_bytes(), file_name=Path(path).name, key=f"att{label[:3]}{uid}",
                                    icon=":material/attach_file:", width="stretch")
        st.caption("Attach both files, then send.")
    acct = apply_form.load_accounts().get(stt.get("site", ""))
    if acct:
        st.caption(f"Account: {acct.get('email', '')} · " + ACCOUNT_STATES.get(acct.get("state"), acct.get("state", "")))
    text, note = _letter(uid)
    if note:
        with st.expander("Message in the form" if text else f"Message: {note}"):
            if text:
                st.code(text, language=None, wrap_lines=True)


def _start_fill(s, j, target):
    """The offer's application opened in the app's window and filled (the button, or the 'fill' link of its row)."""
    if not (ap["first_name"] and ap["last_name"] and ap["email"]):
        st.warning("Add your name and email first (Search › Your details).")
        return
    if not os.environ.get("JOBFINDER_APP_URL"):  # started without jobfinder.launch: the app's address as this page has it
        try:
            host = st.context.headers.get("Host") or ""
            if re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\]):\d+", host):
                apply_form.APP_URL = f"http://{host}"
        except Exception:
            pass
    uid = j.uid  # the message is written in the window's queue (a rerun of this page, another offer chosen, never stops it)
    if not apply_form.WINDOW.open(uid, target, _apply_job(uid), prepare=lambda: _prepare_application(uid)):
        st.toast("Already in the queue", icon=":material/hourglass_top:")
    elif sum(x.get("state") in apply_form.BUSY_STATES for _, x in apply_form.WINDOW.listing()) > 1:
        st.toast("Added to the queue", icon=":material/queue:")


def _other_browser() -> bool:
    """The app is shown in a browser the application window cannot use (Firefox, Safari): the applications open in the
    app's own browser (Chromium) instead, which `python -m jobfinder.launch` also shows the app in."""
    try:
        ua = st.context.headers.get("User-Agent") or ""
    except Exception:
        return False
    return bool(ua) and "Chrome/" not in ua and "Chromium/" not in ua


def _apply_controls(s, j, link, autostart=False):
    """'Open and fill the application': the offer opened in the app's own browser window on this computer, signed in (or
    an account created) when the website asks, its form filled with the user's details and a short message for the
    offer. The user attaches the CV and the letter and submits."""
    target = j.apply_url if web_link(j.apply_url) and "jboffer=" not in j.apply_url else link
    if not target:
        return
    ok, why = apply_form.can_open_window()
    closed = (j.extra or {}).get("closed")
    if closed:
        st.warning(f"Closed on {closed}: {(j.extra or {}).get('closed_why') or 'its page is gone.'}", icon=":material/block:")
    # one row, same height: the primary action first, then the links, then Continue once the window works on it
    apply_page = web_link(j.apply_url) and j.apply_url not in (j.url, link) and "jboffer=" not in j.apply_url
    known = bool(ap["first_name"] and ap["last_name"] and ap["email"])  # the form needs them: greyed out until then
    row = st.container(horizontal=True, gap="small", vertical_alignment="center")  # wraps on a phone, no empty slot
    files_ready = cvlib.latest_for(s, j.uid) is not None or not _library()[0]  # the next step: make files, then fill
    if row.button("Open and fill", key=f"ap{j.uid}", icon=":material/assignment_turned_in:", width="stretch",
                  type="primary" if files_ready and known and not closed else "secondary", disabled=not ok or not known,
                  help=why or ("Fills the form; you check and submit" if known else "Add your name and email (Search › Your details)")):
        _start_fill(s, j, target)
    elif autostart and ok and not st.session_state.get(f"autofilled_{j.uid}"):
        st.session_state[f"autofilled_{j.uid}"] = True  # once: a rerun of the page never opens it again
        if not apply_form.WINDOW.status.get(j.uid):
            _start_fill(s, j, target)
    if link:
        row.link_button("Open the offer", link, icon=":material/open_in_new:", width="stretch")
    if apply_page:
        row.link_button("Apply page", j.apply_url, icon=":material/send:", width="stretch")
    stt = apply_form.WINDOW.status.get(j.uid)
    if stt and _other_browser() and not apply_form._HIDDEN:
        st.caption("Opened in the app's browser · `python -m jobfinder.launch` shows both")
    if stt:
        if row.button("Continue", key=f"af{j.uid}", icon=":material/play_arrow:", width="stretch",
                      disabled=stt.get("state") == "queued",
                      help="After you act in the window"):
            apply_form.WINDOW.resume(j.uid, _apply_job(j.uid))
        st.fragment(run_every=2)(_apply_status)(j.uid)


def _cv_and_letter(s, j):
    cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
    letters = s.query(CoverLetter).filter_by(job_uid=j.uid).count()
    # a CV to choose only when there is a choice: several uploaded CVs, or no LaTeX CV (the letter is written from it);
    # with the LaTeX CVs and one uploaded CV, 'Application files' is the one CV picker of the card
    pick = bool(cvs) and (len(cvs) > 1 or not _library()[0])
    if not pick and not j.match_json and not letters:
        return
    with st.container(border=True, key="card_letter"):
        st.html('<div class="jf-section">Match & letter</div>')
        if cvs and j.match_json and not pick:
            st.dataframe(pd.DataFrame([{"cv": k, "score": x["match_score"], "advice": x["recommendation"],
                                        "missing": ", ".join(x["missing_requirements"]), "not shown in CV": ", ".join(x["not_evidenced"])}
                                       for k, x in j.match_json.items()]), width="stretch", hide_index=True,
                         column_config={"cv": "CV", "advice": "Advice", "missing": "Missing", "not shown in CV": "Not shown in CV",
                                        "score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100,
                                                                                 format="%d")})
        if pick:
            if j.match_json:
                st.dataframe(pd.DataFrame([{"cv": k, "score": x["match_score"], "advice": x["recommendation"],
                                            "missing": ", ".join(x["missing_requirements"]), "not shown in CV": ", ".join(x["not_evidenced"])}
                                           for k, x in j.match_json.items()]), width="stretch", hide_index=True,
                             column_config={"cv": "CV", "advice": "Advice", "missing": "Missing", "not shown in CV": "Not shown in CV",
                                            "score": st.column_config.ProgressColumn("Score", min_value=0, max_value=100,
                                                                                     format="%d")})
            names = [x.name for x in cvs]
            x3, x1, x2 = st.columns([2, 1, 1], vertical_alignment="center")  # the CV, then its two actions
            guess = j.best_cv if j.best_cv in names else cvm.pick_cv(cvs, j).name  # chosen without the AI
            cvn = x3.selectbox("CV", names, names.index(guess), key=f"cvn{j.uid}", label_visibility="collapsed",
                               format_func=lambda n: n + ("  ★" if n == guess else ""))
            done = cvn in (j.match_json or {})
            if x1.button("Compared" if done else "Compare", icon=":material/compare_arrows:", width="stretch", disabled=done,
                         key=f"cmp{j.uid}"):
                try:
                    cvm.match_job(s, j, run_config(c), KEYS, only=cvn)
                    st.rerun()
                except llm.AIError as e:
                    st.error(f"Not compared: {_short_err(e)}.", icon=":material/error:")
            if not _library()[0] and x2.button("Write cover letter", icon=":material/edit_note:", width="stretch",
                                               key=f"wcl{j.uid}"):
                if not APPLICANT["name"]:
                    st.error("Add your name first (Search › Your details).")
                else:
                    try:
                        cv = next(x for x in cvs if x.name == cvn)
                        with cvlib.offer_lock(j.uid + "#letter"):  # never at the same time as the window's letter
                            letter = cvm.generate_letter_content(s, j, cv, run_config(CFG), KEYS)
                            cvm.save_letter(s, j, cvn, cvm.build_tex(APPLICANT, j, letter), letter=letter,
                                            html_source=cvm.build_html(APPLICANT, j, letter))
                        st.rerun()
                    except llm.AIError as e:
                        st.error(f"Letter not written: {_short_err(e)}.", icon=":material/error:")
        for cl in s.query(CoverLetter).filter_by(job_uid=j.uid).order_by(CoverLetter.version.desc()).all()[:1]:
            if not Path(cl.tex_path).exists():
                continue  # the letter file was deleted from the disk
            pdf = cvm.ensure_pdf(s, cl)
            letter = cvm.letter_text(cl)
            name = _letter_file(letter)
            if not pdf:
                st.warning("The PDF could not be made: " + (cl.note or "")[:300])
            # one quiet block for the letter: preview, edit, LaTeX (the PDF is attached by 'Open and fill')
            with st.expander(f"Cover letter v{cl.version}"):
                t_view, t_edit, t_tex = st.tabs(["Preview", "Edit", "LaTeX"])
                with t_view:
                    if pdf:
                        st.download_button("Download PDF", pdf.read_bytes(), name, icon=":material/picture_as_pdf:",
                                           key=f"dl{cl.id}")
                        try:
                            st.pdf(str(pdf), height=560, key=f"pdf{cl.id}")
                        except Exception:  # noqa: BLE001 - streamlit[pdf] not installed: the letter's text instead
                            if letter:
                                st.markdown("\n\n".join([f"**{letter.subject}**", letter.salutation, *letter.paragraphs])
                                            .replace("$", "\\$"))
                with t_edit:
                    if letter:  # edited as text, the PDF made again
                        subject = st.text_input("Subject", letter.subject, key=f"sj{cl.id}")
                        salutation = st.text_input("Greeting", letter.salutation, key=f"sl{cl.id}")
                        body = st.text_area("Letter", "\n\n".join(letter.paragraphs), height=300, key=f"bd{cl.id}",
                                            help="Blank line between paragraphs")
                        if st.button("Save and update PDF", key=f"sv{cl.id}", icon=":material/save:"):
                            paras = [x.strip() for x in body.split("\n\n") if x.strip()][:6]
                            if len(paras) < 2:
                                st.error("Keep at least two paragraphs (separated by a blank line).")
                            else:
                                new = cvm.Letter(subject=subject, salutation=salutation, paragraphs=paras)
                                cvm.save_letter(s, j, cl.cv_name, cvm.build_tex(APPLICANT, j, new), "edited", letter=new,
                                                html_source=cvm.build_html(APPLICANT, j, new))
                                st.rerun()
                    else:
                        st.caption("Edit it in the LaTeX tab.")
                with t_tex:
                    txt = st.text_area(f"Letter v{cl.version} (LaTeX)", Path(cl.tex_path).read_text(encoding="utf-8"),
                                       height=260, key=f"tx{cl.id}", label_visibility="collapsed")
                    d1, d2, _ = st.columns([1, 1, 1])
                    if d1.button("Save as new version", key=f"svt{cl.id}", icon=":material/save:", width="stretch"):
                        cvm.save_letter(s, j, cl.cv_name, txt, "edited")
                        st.rerun()
                    d2.download_button("Download .tex", txt, f"{j.uid}.tex", key=f"dt{cl.id}", icon=":material/download:",
                                       width="stretch")


# =================================================================== tracked CVs (jobfinder/cvlib.py)
TRACK_DEFAULT = {"library": "", "design": "", "fill": True, "adapt": True, "letter": True}


def _track_cfg() -> dict:
    with SessionLocal() as s:
        return {**TRACK_DEFAULT, **(get_setting(s, "tracked_cv", TRACK_DEFAULT) or {})}


def _library(tc=None):
    """({design: CVs}, the design to use): the library is read from the disk every time, so a CV added to or removed
    from its folders appears or disappears without any setting."""
    tc = tc or _track_cfg()
    ds = cvlib.designs(tc["library"] or None)
    return ds, (tc["design"] if tc["design"] in ds else next(iter(ds), ""))


def _cv_ai(tc=None):
    """The AI that adapts a CV's profile and bullets to an offer (cvlib.tailor_body), or None when the CVs page turned
    it off. The CV text reaches only the providers the user allowed (the consent of step 2)."""
    if not (tc or _track_cfg())["adapt"]:
        return None
    cfg, keys = {**run_config(c), "_timeout": 90, "_no_wait": True}, dict(KEYS)

    def call(prompt, schema, system):
        with SessionLocal() as s2:
            return llm.call_json(prompt, schema, cfg, s2, keys, system=system)

    def ask(prompt, schema, system):
        llm.require_cv_consent(cfg)
        return _within(100, call, prompt, schema, system)
    return ask


def _offer_text(j) -> str:
    return essential_text(j.description or "", 4000, j.employer or "", j.location_original or "")


def _adapted_box(rec):
    changes, why = cvlib.adaptation(rec)
    if changes:
        with st.expander(f"{len(changes)} line{'s' if len(changes) != 1 else ''} adapted"):
            for ch in changes:
                st.markdown(f"~~{ch['before']}~~  \n**→** {ch['after']}")
    elif why:
        st.caption(f"Not adapted: {_short_err(why)}.")


def _employer(j) -> str:
    return (j.employer or "").strip() or company_from_url(j.url or "") or "company"


def _auto_variant(j, variants):
    ti = (j.extra or {}).get("title_info") or {}
    lang = cvlib.offer_language(j.title or "", j.description or "", ti.get("lang", ""))
    return cvlib.pick_variant(variants, j.title or "", j.description or "", lang)  # the offer's words decide


def _letter_file(letter) -> str:
    """'Letter_First_Last.pdf' for an English letter, 'Lettre_First_Last.pdf' otherwise."""
    word = "Letter" if letter and cvm.letter_language(letter) == "EN" else "Lettre"
    return f"{word}_{APPLICANT.get('first_name', '')}_{APPLICANT.get('last_name', '')}.pdf".replace(" ", "_")


def _tracked_download(rec, key):
    p = Path(rec.pdf_path or "")
    if p.is_file():
        st.download_button(p.name, p.read_bytes(), p.name, icon=":material/download:",  # secondary: next to the primary
                           key=key, width="stretch")
    else:
        st.caption("PDF missing")


def _short_err(e) -> str:
    """One short line for the screen; the full text is in the log."""
    m = str(e)
    if "API key" in m:
        return "no AI key (Settings › API keys)"
    if "consent" in m.lower():
        return "CV sharing is off (Search › Your CV)"
    return (m.splitlines() or ["unknown error"])[0][:120].rstrip(".")


def _tracked_cv(s, j):
    """The offer's application files: the CV made for it (QR code tagged with the company) and its cover letter, made
    at the same time. 'Fill' attaches them."""
    ds, design = _library()
    with st.container(border=True, key="card_tracked"):
        st.html('<div class="jf-section">Application files</div>')
        if not ds:
            e1, e2 = st.columns([3, 1], vertical_alignment="center")
            e1.caption("No CV found")
            e2.page_link(st.Page(page_cvs, title="CVs", url_path="cvs"), label="Set the CV folder", icon=":material/folder_open:")
            return
        names = list(ds)
        x1, x2 = st.columns([1, 2.4], vertical_alignment="bottom")
        design = x1.selectbox("Design", names, names.index(design), key=f"tdz{j.uid}")
        vs = ds[design]
        auto, _ = _auto_variant(j, vs)
        keys = [v.key for v in vs]
        k = x2.selectbox("CV", keys, keys.index(auto.key), key=f"tvr{j.uid}_{design}", help="★ suggested for this offer",
                         format_func=lambda k: next(v.label for v in vs if v.key == k) + ("  ★" if k == auto.key else ""))
        v = next(x for x in vs if x.key == k)
        y1, y2, y3 = st.columns([1, 1, 1.4], vertical_alignment="center")
        made = cvlib.latest_for(s, j.uid) is not None  # once made, 'Open and fill' becomes the primary action
        both = y1.button("CV + letter", icon=":material/bolt:", width="stretch", type="secondary" if made else "primary",
                         key=f"tml{j.uid}")
        one = y2.button("CV", icon=":material/qr_code_2:", width="stretch", key=f"tmk{j.uid}")
        ai = _has_ai()
        adapt = y3.toggle("Adapt to the offer (AI)", _track_cfg()["adapt"] and ai, key=f"tad{j.uid}", disabled=not ai,
                          help="Same facts; every change is shown" if ai else "Add an AI key in Settings › API keys")
        if one or both:
            from concurrent.futures import ThreadPoolExecutor
            tc = {**_track_cfg(), "adapt": adapt}
            err, why = "", {}
            with st.spinner("Making the CV and letter…" if both else "Making the CV…"), ThreadPoolExecutor(2) as ex:
                f_cv = ex.submit(_make_tracked, j.uid, tc, v, why)
                f_le = ex.submit(_make_letter_pdf, j.uid, v, True) if both else None
                cv_ok = bool(f_cv.result())
                if f_le is not None:
                    try:
                        f_le.result()
                    except Exception as e:  # noqa: BLE001
                        err = _short_err(e)
            if not cv_ok:
                st.warning(f"CV not made: {why.get('cv', 'see the activity log')}.", icon=":material/error:")
            if err:
                st.session_state[f"tle{j.uid}"] = err
            else:
                st.session_state.pop(f"tle{j.uid}", None)
            if cv_ok:
                st.rerun()
        if st.session_state.get(f"tle{j.uid}"):
            st.caption(f":material/error: Letter not written: {st.session_state[f'tle{j.uid}']}.")
        rec = cvlib.latest_for(s, j.uid)
        letter = Path(_apply_letter_pdf(j.uid) or "")
        if rec or letter.is_file():  # the files ready to send: CV and letter side by side
            a, b, c3 = st.columns([1, 1, 1.4], vertical_alignment="center")
            if rec:
                with a:
                    _tracked_download(rec, f"tdl{rec.id}")
                seen = _visits(s).get(rec.tag)
                (c3 if letter.is_file() else b).html(chips(
                    ([(f"Portfolio opened {seen['visits']}×", "green")] if seen else [])
                    + [(rec.tag, "navy")]))
            if letter.is_file():
                cl = s.query(CoverLetter).filter_by(job_uid=j.uid).order_by(CoverLetter.version.desc()).first()
                name = _letter_file(cvm.letter_text(cl) if cl else None)
                b.download_button(name, letter.read_bytes(), name, icon=":material/description:", width="stretch",
                                  key=f"tlt{j.uid}")
            if rec:
                _adapted_box(rec)


def _visits(s) -> dict:
    """{tag: visits} of the portfolio's visit log imported on the CVs page ('Visits')."""
    return (get_setting(s, "portfolio_visits", {}) or {}).get("tags", {}) or {}


# =================================================================== follow-up radar (jobfinder/followup.py, no AI)
def _followup_cfg(s) -> dict:
    """{'days': no answer after this many days, 'done': {application id: ISO day of the last follow-up}}"""
    return {"days": followup.DEFAULT_DAYS, "done": {}, **(get_setting(s, "followup", {}) or {})}


def _radar(s) -> list[dict]:
    cfg = _followup_cfg(s)
    return followup.radar(s.query(Application).all(), s.query(TrackedCV).all(), _visits(s), int(cfg["days"]), cfg["done"])


def _prep_view(saved):
    st.caption(f"From {saved.get('cv', 'your CV')} · {saved.get('day', '')}")
    st.markdown(followup.prep_markdown(saved.get("items") or []))


def _interview_prep(s, j):
    """Interview prep on demand: the likely questions, each answered with lines copied from the CV sent with the offer
    (a quote that is not CV text is dropped). One AI call, on click only; kept per offer (also shown on Applications)."""
    preps = get_setting(s, "interview_prep", {}) or {}
    with st.expander("Interview prep"):
        if j.uid in preps:
            _prep_view(preps[j.uid])
            return
        cv = _letter_cv(s, j)
        ai = _has_ai()
        if st.button("Prepare", key=f"prep{j.uid}", icon=":material/school:", disabled=not (ai and cv is not None),
                     help="Likely questions, answered from your CV" if ai and cv is not None
                     else "Add an AI key in Settings › API keys" if not ai else "No CV found (CVs page)"):
            ti = (j.extra or {}).get("title_info") or {}
            lang = cvlib.offer_language(j.title or "", j.description or "", ti.get("lang", ""))
            try:
                with st.spinner("Preparing…"):
                    items = followup.interview_prep(j.title or "", _employer(j), _offer_text(j), cv.text or "", lang,
                                                    _cv_ai({"adapt": True}))
            except Exception as e:  # noqa: BLE001 - AIError, no consent, a timeout: said in one line
                st.caption(f":material/error: Not prepared: {_short_err(e)}.")
                return
            keep = dict(list(preps.items())[-49:])  # the 50 latest offers
            keep[j.uid] = {"items": items, "cv": cv.name, "day": f"{datetime.now():%d %b %Y}", "title": j.title or "",
                           "employer": _employer(j)}
            set_setting(s, "interview_prep", keep)
            st.rerun()


def _followup_link(key):
    """One chip on Search and Results: the follow-ups due today, one click to them (nothing when none is due)."""
    with SessionLocal() as s:
        due = _radar(s)
    if due:
        with st.container(key=key):
            _go(f"{len(due)} follow-up{'s' if len(due) > 1 else ''} due", page_applications, ":material/forward_to_inbox:",
                url_path="applications")


def _followup_panel(s):
    """Applications page: who to follow up today (the company opened the portfolio, or no answer for N days), each with
    its email ready in the mail program and 'Done' (noted on the application, hidden for N days)."""
    cfg, due = _followup_cfg(s), _radar(s)
    if not due:
        return
    with st.container(border=True, key="card_followup"):
        h1, h2 = st.columns([4, 1], vertical_alignment="center")
        h1.html(f'<div class="jf-section">Follow up today · {len(due)}</div>')
        with h2.popover(f"After {cfg['days']} days", icon=":material/tune:", width="stretch"):
            days = st.number_input("Days without an answer", 3, 30, int(cfg["days"]), key="fu_days")
            if int(days) != int(cfg["days"]):
                set_setting(s, "followup", {**cfg, "days": int(days)})
                st.rerun()
        for r in due:
            a, b, c1, c2 = st.container(key=f"fu_row_{r['id']}").columns([4, 2, 1, 1], vertical_alignment="center")
            a.html(f'<div class="jf-kv"><b>{html.escape(r["employer"] or "—")}</b> {html.escape(r["title"])[:80]}</div>')
            b.html(chips([(followup.reason_label(r), "green" if r["reason"] == "opened" else "yellow")]))
            mail = followup.followup_email(r["title"], r["employer"], r["applied_on"], APPLICANT, r["reason"] == "opened")
            c1.link_button("Email", mail["url"], icon=":material/mail:", width="stretch")
            if c2.button("Done", key=f"fu_done_{r['id']}", icon=":material/check:", width="stretch"):
                today = datetime.now().date()
                row = s.get(Application, r["id"])
                if row is not None:
                    row.note = " · ".join(x for x in ((row.note or "").strip(), f"followed up {today:%d %b}") if x)
                set_setting(s, "followup", {**cfg, "done": {**cfg["done"], str(r["id"]): today.isoformat()}})
                st.rerun()


def _go(label, fn, icon, url_path=None, key=None):
    """An empty state's next step: a button that opens another page of the app."""
    # a link, not a button + switch_page: the address bar follows (a reload stays on the page opened)
    st.page_link(st.Page(fn, url_path=url_path) if url_path else st.Page(fn), label=label, icon=icon)


def _cv_short(v) -> str:
    """'DATA · EN — Data Scientist': the CV and its own title, short enough for a chip."""
    return f"{v.role} · {v.lang} — {cvlib.headline(v.body).split('|')[0].strip()}"


def _iso_local(text):
    try:
        return datetime.fromisoformat(text).astimezone()
    except (TypeError, ValueError):
        return None


def _custom_tag_card(s, ds, design, lib, saved):
    """CVs page, 'Custom tag': CVs whose QR code and portfolio links carry a tag the user chooses (a job fair, a post, a
    recruiter met in person), saved in the CV folder (<library>/Tagged/<tag>/) and listed under 'Saved' (25 Dec 2026)."""
    with st.container(border=True, key="card_custom_tag"):
        section("Custom tag")
        names = list(ds)
        a, b, c = st.columns([1.2, 1.2, 1], vertical_alignment="top")
        raw = a.text_input("Tag *", key="ct_tag", max_chars=60, placeholder="forum-vivatech")
        note = b.text_input("Note", key="ct_note", max_chars=200, placeholder="Optional")
        d = c.selectbox("Design", names, names.index(design) if design in names else 0, key="ct_design")
        vs = ds[d]
        x, y = st.columns([3, 1], vertical_alignment="bottom")
        picks = x.multiselect("CVs", [v.key for v in vs], key=f"ct_cvs_{d}", placeholder="One or more",
                              format_func=lambda k: _cv_short(next(v for v in vs if v.key == k)))
        tag = cvlib.clean_custom_tag(raw)
        taken = {t for (t,) in s.query(TrackedCV.tag).all()} | {t["tag"] for t in saved if t["kind"] == "offer"}
        go = y.button("Make", icon=":material/qr_code_2:", type="primary", width="stretch", key="ct_make",
                      disabled=not (tag and picks) or tag in taken)
        if tag:  # what the QR code will open, before anything is made
            site = re.sub(r"^https?://", "", cvlib.portfolio_url(vs[0].source.parent) or "portfolio")
            st.caption(f":material/error: {tag} is an offer's tag" if tag in taken else
                       f":material/link: {site}/?ref={tag}" + (" · existing tag" if tag in {t['tag'] for t in saved} else ""))
        if go:
            chosen = [v for v in vs if v.key in picks]
            with st.spinner(f"Making {len(chosen)} CV{'s' if len(chosen) > 1 else ''}…"):
                try:
                    out = cvlib.make_custom_cvs(chosen, tag, note, APPLICANT, lib, taken)
                except (ValueError, RuntimeError, OSError) as e:
                    st.error(_short_err(e))
                else:
                    st.session_state["tl_pick"] = tag  # the list below opens on it
                    st.toast(f"Saved in {cvlib.TAGGED}/{tag}" if out["made"] else "Unchanged: already saved",
                             icon=":material/check:")
                    st.rerun()


def _version_label(f, design=False) -> str:
    """'DATA · EN — Data Scientist · v2 latest · 25 Dec 15:14' (+ its design when the tag mixes designs; a PDF put there
    by hand: its name)."""
    if not f.get("variant"):
        return f["file"]
    when = _iso_local(f.get("made"))
    return " · ".join(x for x in (f"{f['variant'].replace('_', ' · ')} — {f.get('title', '')}",
                                  f"v{f.get('version') or 1}" + (" latest" if f.get("latest") else ""),
                                  f"{when:%d %b %H:%M}" if when else "", f.get("design", "") if design else "") if x)


def _tagged_list(s, saved, lib, portfolio):
    """CVs page, 'Saved': every tagged CV of <library>/Tagged/ (an offer's tag or the user's own), the latest first,
    with its versions (each one viewed, downloaded or deleted) and the portfolio visits of its tag (25 Dec 2026)."""
    visits = _visits(s)
    opened = sum(1 for t in saved if t["tag"] in visits)
    h1, h2 = st.columns([4, 1], vertical_alignment="center")
    h1.html(f'<div class="jf-section">Saved · {len(saved)}' + (f' · {opened} opened' if opened else '') + '</div>')
    with h2.popover("Visits", icon=":material/visibility:", width="stretch"):
        got = st.file_uploader("Visit sheet (CSV)", type="csv", key="visits_csv")
        if got is not None and st.session_state.get("visits_done") != got.file_id:
            tags = cvlib.read_visits(got.getvalue())
            set_setting(s, "portfolio_visits", {"tags": tags, "imported": datetime.now().isoformat(timespec="minutes")})
            st.session_state["visits_done"] = got.file_id
            st.rerun()
        imp = (get_setting(s, "portfolio_visits", {}) or {}).get("imported", "")
        if imp:
            st.caption(f"Last import: {imp.replace('T', ' ')}")
    if not saved:
        st.caption("None yet")
        return
    table = pd.DataFrame([{"made": _iso_local(t["updated"]), "tag": t["tag"], "for": t["employer"] or t["note"],
                           "job": t["title"], "cvs": ", ".join(sorted({f["variant"].replace("_", " ") or "PDF"
                                                                      for f in t["files"]})),
                           "versions": len(t["files"]), "opened": cvlib.opened_label(visits.get(t["tag"])),
                           "offer": web_link(t["offer_url"]) or None} for t in saved])
    table = table.drop(columns=[c for c, empty in (("offer", table.offer.isna().all()), ("job", (table.job == "").all()))
                                if empty])  # no empty column
    st.dataframe(table, hide_index=True, width="stretch", height=min(360, 38 + 35 * len(saved)),
                 column_config={"made": st.column_config.DatetimeColumn("Made", format="DD MMM, HH:mm"),
                                "tag": st.column_config.TextColumn("Tag"),
                                "for": st.column_config.TextColumn("Company / note", width="medium"),
                                "job": st.column_config.TextColumn("Job", width="medium"),
                                "cvs": st.column_config.TextColumn("CVs"),
                                "versions": st.column_config.NumberColumn("Versions", width="small"),
                                "opened": st.column_config.TextColumn("Portfolio opened", width="medium"),
                                "offer": st.column_config.LinkColumn("Offer", display_text="open")})
    tags = [t["tag"] for t in saved]
    if st.session_state.get("tl_pick") not in tags:  # deleted, or nothing picked yet: the latest
        st.session_state["tl_pick"] = tags[0]
    p1, p2, p3, p4, p5, p6 = st.columns([1.5, 2.7, 1.6, 0.8, 0.8, 0.9], vertical_alignment="bottom")
    pick = p1.selectbox("Tag", tags, key="tl_pick", label_visibility="collapsed")
    t = saved[tags.index(pick)]
    files = t["files"]
    if st.session_state.get(f"tl_v_{pick}", 0) >= len(files):
        st.session_state[f"tl_v_{pick}"] = 0
    i = p2.selectbox("Version", range(len(files)), key=f"tl_v_{pick}", label_visibility="collapsed",
                     format_func=lambda n: _version_label(files[n], len({x.get("design") for x in files}) > 1))
    f = files[i]
    p = Path(f["path"])
    if p.is_file():  # downloaded under the CV's clean name (the file to send), whichever version it is
        p3.download_button(f.get("name") or p.name, p.read_bytes(), f.get("name") or p.name, icon=":material/download:",
                           width="stretch", key=f"tl_dl_{pick}_{f['file']}")
    view = p4.toggle("View", key="tl_view")
    with p5.popover("Link", icon=":material/link:", width="stretch"):
        st.code(cvlib.tagged_url(t["portfolio"] or portfolio, t["tag"]), language=None)
        st.caption("For an email or a post")
    with p6.popover("Delete", icon=":material/delete:", width="stretch"):
        if len(files) > 1 and st.button("This version", key=f"tl_del1_{pick}_{f['file']}", icon=":material/delete:",
                                        width="stretch"):
            cvlib.delete_custom(t["tag"], lib, f["file"], s)
            st.rerun()
        if st.button(f"Whole tag ({len(files)} PDF{'s' if len(files) > 1 else ''})", key=f"tl_delt_{pick}",
                     type="primary", icon=":material/delete:", width="stretch"):
            cvlib.delete_custom(t["tag"], lib, s=s)
            st.rerun()
    st.caption(f":material/folder: {Path(t['folder'])}")
    if view and p.is_file():
        st.image(cvlib.page_png(p, 900), width=620)


def page_cvs():
    shell("CVs")
    tc = _track_cfg()
    new = dict(tc)
    top = st.container()  # "No CV found", above the library options
    custom_box = st.container()  # then the custom-tag card, filled once the library is read
    with SessionLocal() as s:
        list_box = st.container(border=True, key="card_tracked_list")
        lib_ok = bool(cvlib.designs(tc["library"] or str(cvlib.DEFAULT_LIBRARY)))
        with st.expander("Library & options", expanded=not lib_ok):
            new["library"] = st.text_input("CV folder", tc["library"] or str(cvlib.DEFAULT_LIBRARY))
            ds = cvlib.designs(new["library"])
            if not ds:
                st.warning("No CV found in this folder.")
            else:
                names = list(ds)
                cur = tc["design"] if tc["design"] in ds else names[0]
                x, y = st.columns([1, 2], vertical_alignment="bottom")
                new["design"] = x.selectbox("Design", names, names.index(cur))
                y.html(chips([(f"{d} · {len(vs)}", "navy") for d, vs in ds.items()]))
                cvlib.warm(new["library"])  # new or changed CVs prepared in the background
            x, y, z = st.columns(3)
            new["adapt"] = x.toggle("Adapt to each offer (AI)", tc["adapt"], help="Same facts; every change is shown")
            new["fill"] = y.toggle("Attach the CV when filling", tc["fill"])
            new["letter"] = z.toggle("Letter when a form asks", tc["letter"])
        if not ds:
            top.html('<div class="jf-empty"><div class="jf-big">No CV found</div>Set the folder in Library &amp; options</div>')
        else:
            saved = cvlib.custom_tags(new["library"])
            with custom_box:
                _custom_tag_card(s, ds, new["design"], new["library"], saved)
            with list_box:
                _tagged_list(s, saved, new["library"], cvlib.portfolio_url(ds[new["design"]][0].source.parent))
    if new.get("library") == str(cvlib.DEFAULT_LIBRARY):
        new["library"] = ""
    autosave("tracked_cv", new, tc)

# =================================================================== page 3: settings (AI model + search profile)
AI_MODES = {"free": "Free · auto-switch", "paid_first": "Paid first", "single": "One model"}
# every key the app can use: (name, plan, where to get it)
KEY_INFO = {"gemini": ("Google Gemini", "free tier", "https://aistudio.google.com/apikey"),
            "groq": ("Groq", "free tier", "https://console.groq.com/keys"),
            "nvidia": ("NVIDIA NIM", "free tier", "https://build.nvidia.com"),
            "openrouter": ("OpenRouter", "free models", "https://openrouter.ai/keys"),
            "cohere": ("Cohere", "free trial", "https://dashboard.cohere.com/api-keys"),
            "anthropic": ("Anthropic (Claude)", "paid", "https://console.anthropic.com/settings/keys"),
            "openai": ("OpenAI", "paid", "https://platform.openai.com/api-keys"),
            "xai": ("xAI (Grok)", "paid", "https://console.x.ai"),
            "jobspipe": ("JobsPipe (job data)", "paid", "https://jobspipe.dev")}
SLOT_NAME = {"": "key", "#2": "second key", "#3": "third key", "#4": "fourth key", "#5": "fifth key"}


def _provider(prov) -> str:
    """'gemini' -> 'Google Gemini' (the name people know)."""
    return "Ollama (local)" if prov == "ollama" else KEY_INFO.get(prov, (prov,))[0]


def _slots(prov):
    return [prov] + [f"{prov}#{n}" for n in range(2, 6) if f"{prov}#{n}" in ENV_KEYS]


def settings_ai(keys_box=None):
    """How the app uses AI (the user's choice, 1 Dec 2026): the free tiers' ladder with automatic switching (the default),
    the user's paid models first with the free tiers as backup, or one model; then the API keys (in keys_box)."""
    cur = c.get("ai_mode", "free") if c["auto_models"] else "single"
    mode = st.radio("AI mode", list(AI_MODES), list(AI_MODES).index(cur) if cur in AI_MODES else 0,
                    format_func=AI_MODES.get, horizontal=True, key="ai_mode_choice",
                    help="Free first; xAI (billed) only as last resort")
    c["auto_models"], c["ai_mode"] = mode != "single", ("paid_first" if mode == "paid_first" else "free")
    if mode == "paid_first":
        mine = [list(x) for x in (c.get("paid_models") or [])]
        if not mine:
            st.caption("No paid model yet")
        for i, (prov_, model_) in enumerate(mine):
            r1, r2 = st.columns([5, 1], vertical_alignment="center")
            ok = bool(KEYS.get(prov_) or os.environ.get(ENV_KEYS.get(prov_, ""), ""))
            r1.html(chips([(f"{i + 1}. {KEY_INFO.get(prov_, (prov_,))[0]} / {model_}", "navy"),
                           ("" if ok else "no key", "red")]))
            if r2.button("Remove", key=f"pm_rm{i}", width="stretch", type="tertiary", icon=":material/close:"):
                c["paid_models"] = [x for k, x in enumerate(mine) if k != i]
                st.rerun()
    section("Model")
    provs = list(c["providers"])
    models = st.session_state.setdefault("models", {})
    a, b = st.columns([2, 1], vertical_alignment="bottom")
    prov = a.selectbox("Provider", provs, index=provs.index(CFG["model"]["provider"]) if CFG["model"]["provider"] in provs else 0,
                       format_func=_provider)
    if b.button("Load models", icon=":material/sync:", width="stretch"):
        with st.spinner("Contacting the provider…"):
            ok, ms_, msg = llm.list_models(prov, c, KEYS)
        (st.success if ok else st.error)(msg)
        if ok:
            models[prov] = ms_
    if models.get(prov):
        ms = models[prov]
        cur_m = CFG["model"]["model"] if CFG["model"]["provider"] == prov and CFG["model"]["model"] in ms else ms[0]
        ok = llm.VERIFIED.get(prov, [])
        pick = st.selectbox("Model", ms, ms.index(cur_m), format_func=lambda m: f"{m}  (tested)" if m in ok else m)
        if mode == "paid_first":
            if st.button("Use it first", icon=":material/vertical_align_top:",
                         disabled=[prov, pick] in [list(x) for x in (c.get("paid_models") or [])]):
                c["paid_models"] = [list(x) for x in (c.get("paid_models") or [])] + [[prov, pick]]
                st.rerun()
        else:
            c["model"] = {"provider": prov, "model": pick}
    if mode != "paid_first":
        st.caption(f"{'Fallback' if mode == 'free' else 'In use'}: **{c['model']['provider']} / {c['model']['model']}**")
    if c["auto_models"]:
        nth = {"#2": " (second key)", "#3": " (third key)", "#4": " (fourth key)", "#5": " (fifth key)"}
        order = [f"{i}. {p_} / {m}" + nth.get(k[len(p_):], "") for i, (p_, m, k) in enumerate(llm.model_chain(c, KEYS), 1)]
        with st.expander("Order of use"):
            st.markdown("  \n".join(order) or "No model: add an API key.")
    with keys_box or st.container():
        settings_keys()


def settings_keys():
    """The API keys, kept in api_keys.txt on this computer only: added, replaced, tested, deleted. A second key of a free
    tier gives its models a quota of their own."""
    st.caption("Stored on this computer only.")
    saved = load_keys()  # the file as it is now (a key just saved or deleted)
    for prov, (name, plan, url) in KEY_INFO.items():
        have = [(slot, saved.get(slot) or os.environ.get(ENV_KEYS[slot], "")) for slot in _slots(prov)]
        have = [(slot, k) for slot, k in have if k]
        if not have:  # providers without a key: only in the list below
            continue
        r1, r2 = st.columns([5, 1], vertical_alignment="center")
        r1.html(chips([(name, "navy"), (plan, "green" if "free" in plan else "yellow")] +
                      [(f"{SLOT_NAME[slot[len(prov):]]} {llm.mask(k)}", "") for slot, k in have]))
        if prov != "jobspipe" and r2.button("Test", key=f"kt_{prov}", width="stretch", icon=":material/bolt:",
                                                     type="tertiary"):
            for slot, k in have:
                ok, ms_, msg = llm.list_models(prov, c, {prov: k})
                (st.success if ok else st.error)(f"{name}, {SLOT_NAME[slot[len(prov):]]}: {msg}")
    with st.form("add_key", clear_on_submit=True, border=False):
        f1, f2, f3 = st.columns([3, 1, 3], vertical_alignment="bottom")
        prov = f1.selectbox("Provider", list(KEY_INFO), format_func=lambda x: f"{KEY_INFO[x][0]} · {KEY_INFO[x][1]}", key="key_prov",
                            help="Get a key: " + " · ".join(f"[{n}]({u})" for n, _, u in KEY_INFO.values()))
        slot = f2.selectbox("Which key", ["", "#2", "#3", "#4", "#5"], key="key_slot",
                            format_func={"": "First", "#2": "Second", "#3": "Third", "#4": "Fourth", "#5": "Fifth"}.get)
        key = f3.text_input("API key", type="password", placeholder="Paste the key", key="key_value")
        s1, s2, _ = st.columns([1, 1, 2])
        save, drop = s1.form_submit_button("Save key", icon=":material/save:", type="primary", width="stretch"), \
            s2.form_submit_button("Delete key", icon=":material/delete:", type="tertiary", width="stretch")
    name = prov + slot
    if save:
        if name not in ENV_KEYS:
            st.error(f"{KEY_INFO[prov][0]} takes no {SLOT_NAME[slot]}.")
        elif not key.strip():
            st.error("Paste the key first.")
        else:
            try:
                save_key(name, key)
                st.toast(f"{KEY_INFO[prov][0]}: {SLOT_NAME[slot]} saved", icon=":material/key:")
                st.rerun()
            except ValueError as e:
                st.error(str(e))
    if drop:
        if name in load_keys():
            delete_key(name)
            st.toast(f"{KEY_INFO[prov][0]}: {SLOT_NAME[slot]} deleted", icon=":material/delete:")
            st.rerun()
        else:
            st.warning(f"No {SLOT_NAME[slot]} saved for {KEY_INFO[prov][0]}"
                       + (" (it comes from an environment variable)" if os.environ.get(ENV_KEYS.get(name, ""), "") else "."))


def settings_profile():
    p["description"] = st.text_area("Research interests", p["description"])
    a, b = st.columns(2)
    p["keywords"] = [x.strip() for x in a.text_area("Wanted topics / titles", "\n".join(p["keywords"]), height=280,
                                                    help="One per line, English or French")
                     .splitlines() if x.strip()]
    p["exclude_titles"] = [x.strip() for x in b.text_area("Excluded title words", "\n".join(p["exclude_titles"]), height=200,
                                                          help="One per line").splitlines() if x.strip()]
    c["min_relevance"] = b.slider("Minimum relevance", 0, 100, int(c["min_relevance"]))


# the top bar's 'Settings' menu shown as the current place while Settings or AI quota is open (like the other pages)
SETTINGS_MENU_ON = ('<style>[data-testid="stTopNavSection"] { background: rgba(255, 255, 255, .07) !important; }'
                    '[data-testid="stTopNavSection"] * { color: #FFFFFF !important; }</style>')


def page_settings():
    shell("Settings")
    st.html(SETTINGS_MENU_ON)
    t1, t2, t3 = st.tabs(["AI", "API keys", "Search profile"])
    keys_box = t2.container(border=True, key="card_keys")
    with t1, st.container(border=True, key="card_ai"):
        settings_ai(keys_box)
    with t3, st.container(border=True, key="card_profile"):
        settings_profile()


# =================================================================== page: statistics (every run stored, two compared)
NAVY, INK, INK_DIM, GRID = "#4A78C8", "#C9D3E3", "#8C9BB4", "#1F2E4A"  # chart colours on the dark cards
UP, DOWN = "#338ced", "#eb6263"  # a share that rose / fell (diverging pair, checked for colour blindness on the cards)
# one colour per role family, always the same (validated categorical order on the dark cards); 'Other' stays grey
FAMILY_COLOR = dict(zip(market.FAMILY_NAMES, ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", INK_DIM)))
LABELS = {"job": "Job (CDI / CDD)", "internship": "Internship", "apprenticeship": "Apprenticeship", "phd_postdoc": "PhD / post-doc",
          "phd": "PhD", "master": "Master", "engineer": "Engineering degree", "bachelor": "Bachelor", "none": "None stated",
          "intern": "Intern", "junior": "Junior", "mid": "Mid-level", "senior": "Senior", "lead": "Lead / principal",
          "onsite": "On site", "hybrid": "Hybrid", "remote": "Remote", "unknown": "Not stated"}


def _altair(chart, height):
    st.altair_chart(chart.properties(height=height, background="transparent").configure_view(stroke=None)
                    .configure(font=FONT).configure_legend(labelColor=INK, labelFontSize=12, symbolSize=80),
                    width="stretch")


def hbar(rows, label, value="offers", prev=None, suffix="", limit=15):
    """Ranked values: one series, one colour, sorted, value written at the bar's end, the previous run's on hover."""
    names = {**CONTRACT_LABEL, **LABELS}
    rows = [list(r)[:2] for r in rows][:limit]
    df = pd.DataFrame([[names.get(str(k), k), v] for k, v in rows], columns=[label, value])
    if df.empty:
        st.caption("No data yet")
        return
    df["text"] = [f"{v:g}{suffix}" for v in df[value]]
    tip = [alt.Tooltip(f"{label}:N"), alt.Tooltip(f"{value}:Q")]
    if prev is not None:
        before = {str(k): v for k, v in (list(r)[:2] for r in prev)}
        df["previous run"] = [before.get(str(k), 0) for k, _ in rows]
        tip.append(alt.Tooltip("previous run:Q"))
    base = alt.Chart(df).encode(
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(ticks=False, domain=False, labelLimit=260, labelColor=INK,
                                                                    labelOverlap=False, labelPadding=6)),
        x=alt.X(f"{value}:Q", title=None, axis=alt.Axis(grid=False, labels=False, ticks=False, domain=False)))
    bars = base.mark_bar(color=NAVY, cornerRadiusEnd=4, height=14).encode(tooltip=tip)
    text = base.mark_text(align="left", dx=5, color=INK_DIM, fontSize=12).encode(text="text:N")
    _altair(bars + text, 28 * len(df) + 8)


def _shift_chart(rows):
    """Skills whose share rose (blue, right) or fell (red, left), in points, largest change first."""
    df = pd.DataFrame(rows, columns=["skill", "share now", "change"])
    df["text"] = [market._signed(x, " pts") for x in df["change"]]
    df["way"] = ["up" if x > 0 else "down" for x in df["change"]]
    tip = [alt.Tooltip("skill:N"), alt.Tooltip("share now:Q", format="d", title="share now (%)"),
           alt.Tooltip("change:Q", format="+d", title="change (pts)")]
    order = list(df.sort_values(["change", "skill"], ascending=[False, True])["skill"])
    lo, hi = int(df["change"].min()), int(df["change"].max())
    base = alt.Chart(df).encode(
        y=alt.Y("skill:N", sort=order, title=None,
                axis=alt.Axis(ticks=False, domain=False, labelLimit=200, labelColor=INK, labelPadding=6)),
        x=alt.X("change:Q", title=None, axis=alt.Axis(grid=False, labels=False, ticks=False, domain=False),
                scale=alt.Scale(domain=[min(0, lo) * 1.05, max(hi * 1.4, -lo * 0.5, 1)])))
    bars = base.mark_bar(cornerRadiusEnd=4, height=14).encode(
        color=alt.Color("way:N", scale=alt.Scale(domain=["up", "down"], range=[UP, DOWN]), legend=None), tooltip=tip)
    right = base.transform_filter("datum.change > 0").mark_text(align="left", dx=5, color=INK_DIM, fontSize=12)
    # a fall's value just right of zero: never over the skill's name on a narrow screen
    left = base.transform_filter("datum.change < 0").mark_text(align="left", dx=5, color=INK_DIM, fontSize=12).encode(x=alt.datum(0))
    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color=GRID).encode(x="x:Q")
    _altair(zero + bars + right.encode(text="text:N") + left.encode(text="text:N"), 28 * len(df) + 8)


def _family_chart(trend):
    """Offers per role family over the runs: one line per family, its colour fixed."""
    tf = pd.DataFrame([[_local(t).replace(tzinfo=None), f, n] for t, f, n in trend], columns=["run", "family", "offers"])
    fams = [f for f in market.FAMILY_NAMES if f in set(tf["family"])]
    # the legend in the page (it wraps on a phone; a chart's legend is cut), the plot keeps the whole height
    st.html('<div style="display:flex;flex-wrap:wrap;gap:6px 18px;margin:2px 0 6px">' + "".join(
        f'<span style="display:inline-flex;align-items:center;gap:7px;color:var(--ink);font-size:13px">'
        f'<span style="width:10px;height:10px;border-radius:50%;background:{FAMILY_COLOR[f]}"></span>{html.escape(f)}</span>'
        for f in fams) + "</div>")
    color = alt.Color("family:N", scale=alt.Scale(domain=fams, range=[FAMILY_COLOR[f] for f in fams]), sort=fams, legend=None)
    runs = sorted(set(tf["run"]))
    chart = alt.Chart(tf).mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=64, filled=True)).encode(
        x=alt.X("run:T", title=None, axis=alt.Axis(format="%d %b", labelColor=INK_DIM, grid=False, domain=False, ticks=False,
                                                   labelAngle=0, values=[t.isoformat() for t in runs], labelOverlap="greedy",
                                                   labelPadding=8)),
        y=alt.Y("offers:Q", title=None, axis=alt.Axis(grid=True, gridColor=GRID, domain=False, ticks=False, format="d",
                                                      tickMinStep=1, tickCount=5, labelColor=INK_DIM)),
        color=color, tooltip=[alt.Tooltip("run:T", format="%d %b %H:%M"), "family:N", "offers:Q"])
    _altair(chart, 220)


def _local(dt):
    """A stored time (UTC) in the computer's time zone."""
    return dt.replace(tzinfo=timezone.utc).astimezone() if dt else None


def _run_name(r):
    return f"{_local(r.created):%d %b %H:%M} · {market.KIND_NAME.get(r.kind, r.kind)}" + (f" · {r.label}" if r.kind == "scan" and r.label else "")


def _card_value(m):
    v = m["value"]
    if v is None:
        return "—"
    return market.duration(v) if m["unit"] == "s" else f"{v:,.0f}{' %' if m['unit'] == '%' else ''}"


def _card_delta(m):
    d = m["delta"]
    if m["unit"] == "s" and d:
        d = round(d / 60)
        return f"{d:+d} min" if d else None
    return f"{d:+,.0f}{' pts' if m['unit'] == '%' else ''}" if d and round(d) else None  # no '0' pill


def _chips_or_none(items):
    if items:
        st.html(chips(items))
    else:
        st.caption("None")


def _compute_stats():
    with SessionLocal() as s:
        market.archive_offers(s)
        snap = market.compute_snapshot(s, kind="manual")
    st.session_state["stats_msg"] = "Statistics computed" if snap else "No offer analysed in 15 days"
    st.rerun()


def _stats_pickers(hist, kept):
    """The two runs compared (default: the latest and the previous one of its kind), and 'Compute now'."""
    ids, byid = [r.id for r in hist], {r.id: r for r in hist}
    a0, b0 = market.default_pair(hist)
    ss = st.session_state
    if ss.get("stats_latest") != ids[0] or ss.get("stats_b") not in byid or ss.get("stats_a") not in [0, *ids]:
        ss.update(stats_latest=ids[0], stats_b=b0.id, stats_a=a0.id if a0 else 0)  # a new run, or one deleted
    def to_changed():  # another run chosen: compared with the previous one of its kind
        b = byid[ss["stats_b"]]
        a, _ = market.default_pair([b, *(r for r in hist if r.id != b.id and r.created <= b.created)])
        ss["stats_a"] = a.id if a else 0
    x, y, z = st.columns([2, 2, 1], vertical_alignment="bottom")
    a_id = x.selectbox("From", [0, *ids], format_func=lambda i: _run_name(byid[i]) if i else "—", key="stats_a")
    b_id = y.selectbox("To", ids, format_func=lambda i: _run_name(byid[i]), key="stats_b", on_change=to_changed)
    if z.button("Compute now", icon=":material/refresh:", disabled=not kept, width="stretch", key="stats_compute"):
        _compute_stats()
    b = byid[b_id]
    return (byid[a_id] if a_id and a_id != b_id else None), b


def _stats_history(hist):
    """Every stored run; the selected ones, or all, deleted."""
    rows = []
    for r in hist:
        v = market.view(r.data)
        rows.append({"Date": f"{_local(r.created):%d %b %Y %H:%M}",
                     "Kind": market.KIND_NAME.get(r.kind, r.kind) + (f" · {r.label}" if r.kind == "scan" and r.label else ""),
                     "Offers": v["offers"], "Relevant": v["relevant"],
                     "Avg match": "—" if v["match"].get("avg") is None else f"{v['match']['avg']:.0f}",
                     "Duration": market.duration(v.get("duration_s")) if r.kind == "scan" else ""})
    n = st.session_state.get("stats_hist_n", 0)  # a new table after each deletion: no selection left pointing at other rows
    ev = st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", on_select="rerun", selection_mode="multi-row",
                      key=f"stats_hist_{n}", height=38 + 35 * min(len(rows), 8),
                      column_config={"Avg match": st.column_config.TextColumn("Avg match", alignment="right")})
    chosen = [hist[i].id for i in ev.selection.rows if i < len(hist)]
    d1, d2, _ = st.columns([1, 1, 3])
    gone = 0
    if d1.button(f"Delete {len(chosen)}" if chosen else "Delete", icon=":material/delete:", disabled=not chosen,
                 width="stretch", key="stats_delete"):
        with SessionLocal() as s:
            gone = market.delete_runs(s, chosen)
    with d2.popover("Delete all", icon=":material/delete_sweep:", width="stretch"):
        if st.button(f"Delete {len(hist)} runs", type="primary", icon=":material/delete:", key="stats_delete_all"):
            with SessionLocal() as s:
                gone = market.delete_all_runs(s)
    if gone:
        st.session_state.update(stats_hist_n=n + 1, stats_msg=f"{gone} deleted")
        st.rerun()


def page_stats():
    shell("Statistics")
    if st.session_state.get("stats_msg"):
        st.toast(st.session_state.pop("stats_msg"))
    with SessionLocal() as s:
        hist = market.runs(s)
        kept = s.query(market.MarketOffer).count()
    if not hist:
        st.html('<div class="jf-empty"><div class="jf-big">No statistics yet</div></div>')
        a, b, _ = st.columns([1, 1, 3])
        with a:
            _go("Run a scan", page_search, ":material/travel_explore:", key="go_stats_scan")
        if kept and b.button("Compute now", icon=":material/refresh:", key="stats_compute_empty"):
            _compute_stats()
        return
    a, b = _stats_pickers(hist, kept)
    A, B = (market.view(a.data) if a else None), market.view(b.data)
    same = [r for r in hist if market.group(r.kind) == market.group(b.kind)]
    i = next((k for k, r in enumerate(same) if r.id == b.id), -1)
    consecutive = a is not None and 0 <= i < len(same) - 1 and same[i + 1].id == a.id
    cards = market.metrics(a.data if a else None, b.data, b.kind)
    for row in (cards[:4], cards[4:]):
        for col, m in zip(st.columns(4), row):
            col.metric(m["label"], _card_value(m), delta=_card_delta(m),
                       delta_color={"up": "normal", "down": "inverse"}.get(m["better"], "off"))
    lines = market.insights(a, b, consecutive)
    if lines:
        with st.container(border=True, key="card_stats_insights"):
            section("Insights")
            st.html("".join(
                f'<div style="display:flex;gap:14px;align-items:baseline;padding:9px 0;'
                f'{"border-top:1px solid var(--line);" if k else ""}"><span style="color:var(--accent-soft);'
                f'font-variant-numeric:tabular-nums;min-width:12px">{k + 1}</span><span style="color:var(--ink);font-size:15px">'
                f'{html.escape(t)}</span></div>' for k, t in enumerate(lines)))
    share = lambda d, rows: [[k, round(100 * v / d["base_n"])] for k, v in rows] if d["base_n"] else []
    c1, c2 = st.columns(2)
    with c1, st.container(border=True, key="card_stats_skills"):
        rising, falling = market.shift(a.data, b.data) if a else ([], [])
        if rising or falling:
            section("Skills: change in share")
            _shift_chart(rising + falling)
        else:
            section("Most requested skills")
            hbar(share(B, B["top_skills"]), "skill", "share", suffix=" %", limit=12)
    with c2, st.container(border=True, key="card_stats_gaps"):
        section("Missing from your CV")
        hbar(share(B, B["skill_gaps"]), "skill", "share", prev=share(A, A["skill_gaps"]) if A else None, suffix=" %", limit=12)
    trend = market.family_trend(same)
    with st.container(border=True, key="card_stats_families"):
        section("Role families")
        if len({t for t, _, _ in trend}) >= 2:
            _family_chart(trend)
        else:
            hbar(sorted(market.family_counts(b.data).items(), key=lambda kv: -kv[1]), "family")
    c3, c4 = st.columns(2)
    new = market.new_companies(a.data, b.data) if a else None
    with c3, st.container(border=True, key="card_stats_companies"):
        if new is not None:
            section(f"New companies · {len(new)}")
            _chips_or_none([(x, "navy") for x in new[:24]])
        else:
            section("Top companies")
            hbar(B["top_companies"], "company", limit=10)
    with c4, st.container(border=True, key="card_stats_sites"):
        if B["sites"] and a is not None:
            stop = market.stopped_sites(a.data, b.data)
            section(f"Websites that stopped · {len(stop)}")
            _chips_or_none([(x, "red") for x in stop[:24]])
        elif B["sites"]:
            dead = sorted(set(B["zero_sites"]) | set(B["error_sites"]))
            section(f"Websites with 0 offers · {len(dead)}")
            _chips_or_none([(x, "") for x in dead[:24]])
        else:
            section("Top websites")
            hbar([[w, n] for w, n, _ in B["websites"]], "website", limit=10)
    with st.container(border=True, key="card_stats_detail"):
        prev = (lambda k: A[k]) if A else (lambda k: None)
        tabs = {"Companies": lambda: hbar(B["top_companies"], "company", prev=prev("top_companies")),
                "Cities": lambda: hbar(B["cities"], "city", prev=prev("cities")),
                "Contracts": lambda: hbar(B["contract_types"] or B.get("contracts") or [], "contract",
                                          prev=prev("contract_types")),
                "Websites": lambda: hbar([[w, n] for w, n, _ in B["websites"]], "website",
                                         prev=[[w, n] for w, n, _ in A["websites"]] if A else None),
                "Relevant per website": lambda: hbar(sorted(([w, r] for w, _, r in B["websites"] if r),
                                                            key=lambda x: -x[1]), "website")}
        if B["models"]:
            tabs["AI models"] = lambda: hbar(B["models"], "model")
        for tab, draw in zip(st.tabs(list(tabs)), tabs.values()):
            with tab:
                draw()
    with st.container(border=True, key="card_stats_history"):
        section(f"History · {len(hist)}")
        _stats_history(hist)


# =================================================================== page 4: what each AI key has left
QUOTA_SLOTS = ("gemini", "gemini#2", "gemini#3", "gemini#4", "gemini#5", "groq", "groq#2", "groq#3", "groq#4", "groq#5", "nvidia", "nvidia#2", "openrouter", "openrouter#2", "openrouter#3", "openrouter#4", "cohere", "cohere#2", "cohere#3", "cohere#4", "xai")
PROVIDER_NAME = {"gemini": "Gemini", "groq": "Groq", "nvidia": "NVIDIA NIM", "openrouter": "OpenRouter", "cohere": "Cohere",
                 "xai": "xAI (billed)"}
COHERE_MONTH = 1000  # Cohere trial keys: 1,000 calls a month


@st.cache_data(ttl=300, show_spinner=False)
def _openrouter_info(key):
    return llm.openrouter_key_info(key)


def _share(left, total):
    return max(0.0, min(1.0, left / total)) if total else 0.0


def _model_bar(prov, model, slot, rec, now, gone):
    """One model on one key: what the provider reported, or what the app counted."""
    e, today = rec.get(f"{slot}|{model}", {}), time.strftime("%Y-%m-%d")
    calls = e.get("calls", 0) if e.get("day") == today else 0
    until = max(e.get("until", 0), llm._EXHAUSTED.get((prov, model, slot), 0))
    n = f"{calls} call{'s' if calls != 1 else ''} today"
    if f"{slot}|{model}" in gone:
        st.progress(0.0, text=f"{model} · not on this key")
    elif e.get("error") and e.get("error_at", 0) > e.get("last_ok", 0) and now - e.get("error_at", 0) < 86400:
        st.progress(0.0, text=f"{model} · refused: {e['error'][:90]}")
    elif until > now:
        st.progress(0.0, text=f"{model} · limit reached, back at {datetime.fromtimestamp(until):%H:%M} · {n}")
    elif e.get("limit") and e.get("day") == today:
        st.progress(_share(e["remaining"], e["limit"]),
                    text=f"{model} · {e['remaining']:,} / {e['limit']:,} left today")
    elif e.get("learned"):
        left = max(0, e["learned"] - calls)
        st.progress(_share(left, e["learned"]), text=f"{model} · about {left} / ~{e['learned']} left today")
    else:
        st.progress(1.0, text=f"{model} · available · {n}")


APP_STATE_CHIP = {"applied": "navy", "interview": "yellow", "offer": "green", "rejected": "red", "withdrawn": ""}


# =================================================================== tracking IDs (Applications page, jobfinder/jobtrack.py)
# The user's requests (25-26 Dec 2026): any CV made for one job offer with a unique tracking ID ('company-a1b2c3') in its
# portfolio link and QR code, saved with the company and the job title in a CSV file at Generate; a visit's ID found
# back; the application filled with that CV attached; many applications sent quickly; the CVs kept in a folder of their
# own (<CV folder>/Applications) that one click empties, the CSV keeping the tracking. Nothing else.
def _tracked_new_card(s, ds, design, lib):
    """'New tracked CV': the company, the job title, the offer link and any CV of the library, then Generate (a new ID,
    the CV made with it, its row added to the CSV) or Generate and fill (the same, then its application opened in the
    window with that CV attached). The fields are emptied for the next offer; the fills queue up in the window."""
    if st.session_state.pop("tk_clear", False):  # the offer before was made: the next one typed at once
        for k in ("tk_company", "tk_title", "tk_url"):
            st.session_state[k] = ""
    with st.container(border=True, key="card_track_new"):
        section("New tracked CV")
        a, b, c3 = st.columns(3)
        company = a.text_input("Company *", key="tk_company", max_chars=200)
        title = b.text_input("Job title *", key="tk_title", max_chars=300)
        url = c3.text_input("Offer link", key="tk_url", max_chars=1000, placeholder="https://…")
        cvs = {f"{v.design}/{v.key}": v for d in sorted(ds, key=lambda d: d != design) for v in ds[d]}  # every CV
        x, y, z = st.columns([2.4, 0.8, 1.1], vertical_alignment="bottom")
        pick = x.selectbox("CV", list(cvs), key="tk_cv", format_func=lambda k: f"{_cv_short(cvs[k])} · {cvs[k].design}")
        ready = bool(company.strip() and title.strip())
        (ok, why), known = apply_form.can_open_window(), bool(ap["first_name"] and ap["last_name"] and ap["email"])
        make = y.button("Generate", icon=":material/qr_code_2:", width="stretch", key="tk_go", disabled=not ready)
        fill = z.button("Generate and fill", icon=":material/assignment_turned_in:", type="primary", width="stretch",
                        key="tk_go_fill", disabled=not (ready and web_link(url) and ok and known),
                        help=why or (None if known else "Add your name and email (Search › Your details)")
                        if web_link(url) else "Needs the offer link")
        if not (make or fill):
            return
        v, rows = cvs[pick], jobtrack.read(lib)
        taken = ({t for (t,) in s.query(TrackedCV.tag).all()} | {r["tag"] for r in rows}
                 | {p.name for p in cvlib.tagged_dir(lib).glob("*")} | {p.name for p in jobtrack.folder(lib).glob("*")})
        tag = jobtrack.new_tag(company, taken)  # a new ID at every Generate
        with st.spinner("Making the CV…"):
            try:
                rec = cvlib.make_tracked_cv(s, v, company.strip(), title.strip(), jobtrack.job_key(tag), url.strip(),
                                            APPLICANT, tag=tag, root=jobtrack.folder(lib))
            except (ValueError, RuntimeError, OSError) as e:
                s.rollback()
                st.error(_short_err(e))
                return
            # written before any other Streamlit call: a click elsewhere during the build stops the run at the next one
            jobtrack.write(lib, [{"generated": datetime.now().astimezone().isoformat(timespec="seconds"), "tag": rec.tag,
                                  "company": company.strip(), "title": title.strip(), "offer_url": url.strip(),
                                  "cv": f"{_cv_short(v)} · {v.design}", "cv_file": rec.pdf_path,
                                  **jobtrack.links(cvlib.portfolio_url(v.source.parent), rec.tag)}, *rows])
        if fill:
            from types import SimpleNamespace
            _start_fill(s, SimpleNamespace(uid=jobtrack.job_key(rec.tag)), web_link(url))
        st.session_state.update(tk_pick=rec.tag, tk_clear=True)  # the list below opens on it
        st.session_state.pop("tk_find", None)
        st.toast(f"{rec.tag} saved" + (" · filling" if fill else ""), icon=":material/check:")
        st.rerun()


def _tracked_list_card(s, rows, lib):
    """'Tracking IDs': the IDs made, the latest first; a visit's ID (or its whole link) pasted in Find gives its job.
    The ID chosen: its CV downloaded, or its application opened and filled with that CV attached. 'Delete CVs' empties
    the CVs' folder; the IDs stay in the CSV (and here), so a visit still gives its job."""
    with st.container(border=True, key="card_track_list"):
        n, size = jobtrack.cvs_in(lib)
        h1, h2 = st.columns([4, 1], vertical_alignment="center")
        h1.html(f'<div class="jf-section">Tracking IDs · {len(rows)}</div>')
        with h2.popover("Delete CVs", icon=":material/delete:", width="stretch", disabled=not n):
            st.caption(f"{n} PDF{'s' if n != 1 else ''} · {size / 1e6:.1f} MB · the tracking stays")
            if st.button("Delete them", key="tk_clear_all", type="primary", icon=":material/delete:", width="stretch"):
                gone = jobtrack.clear_cvs(lib)
                s.query(TrackedCV).filter(TrackedCV.job_uid.like(jobtrack.KEY_PREFIX + "%")).delete(
                    synchronize_session=False)
                s.commit()
                st.toast(f"{gone} PDF{'s' if gone != 1 else ''} deleted", icon=":material/delete:")
                st.rerun()
        q = st.text_input("Find", key="tk_find", placeholder="Paste an ID or a visit's link", icon=":material/search:",
                          label_visibility="collapsed")
        shown = jobtrack.search(rows, q)
        if not shown:
            st.caption("No ID found")
            return
        st.dataframe(pd.DataFrame([{"generated": _iso_local(r["generated"]), "tag": r["tag"], "company": r["company"],
                                    "job": r["title"], "cv": r["cv"].split(" — ")[0]} for r in shown]),
                     hide_index=True, width="stretch", height=min(320, 38 + 35 * len(shown)),
                     column_config={"generated": st.column_config.DatetimeColumn("Generated", format="DD MMM, HH:mm"),
                                    "tag": st.column_config.TextColumn("Tracking ID"),
                                    "company": st.column_config.TextColumn("Company"),
                                    "job": st.column_config.TextColumn("Job title", width="medium"),
                                    "cv": st.column_config.TextColumn("CV")})
        tags = [r["tag"] for r in shown]
        if st.session_state.get("tk_pick") not in tags:
            st.session_state["tk_pick"] = tags[0]
        p1, p2, p3 = st.columns([1.4, 1.6, 1], vertical_alignment="center")
        pick = p1.selectbox("Tracking ID", tags, key="tk_pick", label_visibility="collapsed")
        r = shown[tags.index(pick)]
        key, pdf = jobtrack.job_key(pick), Path(r["cv_file"] or "")
        if pdf.is_file():
            p2.download_button(pdf.name, pdf.read_bytes(), pdf.name, icon=":material/download:", width="stretch",
                               key=f"tk_dl_{pick}")
        else:
            p2.caption("CV deleted")
        target, (ok, why) = web_link(r["offer_url"]) or "", apply_form.can_open_window()
        if p3.button("Open and fill", key=f"tk_fill_{pick}", icon=":material/assignment_turned_in:", width="stretch",
                     disabled=not (ok and target and pdf.is_file()), help=why or (None if target else "No offer link")):
            from types import SimpleNamespace
            _start_fill(s, SimpleNamespace(uid=key), target)
        st.caption(f":material/folder: CVs: {jobtrack.folder(lib)}  ·  tracking: {jobtrack.csv_path(lib)}")
        stt = apply_form.WINDOW.status.get(key)
        if stt:  # the window's state, as on the Results page
            if st.button("Continue", key=f"tk_cont_{pick}", icon=":material/play_arrow:", disabled=stt.get("state") == "queued",
                         help="After you act in the window"):
                apply_form.WINDOW.resume(key, _apply_job(key))
            st.fragment(run_every=2)(_apply_status)(key)


def page_applications():
    shell("Applications")
    with SessionLocal() as s:
        rows = s.query(Application).order_by(Application.applied_on.desc()).all()
        local = lambda d: d.replace(tzinfo=timezone.utc).astimezone().date() if d else None  # noqa: E731
        tracked, visits = s.query(TrackedCV).all(), _visits(s)  # the CV sent with each one, and who opened it
        df = pd.DataFrame([{"id": a.id, "applied_on": local(a.applied_on), "title": a.title, "company": a.employer,
                            "location": a.location, "status": a.status or "applied", "note": a.note or "",
                            "opened": cvlib.opened_label(followup.merged_visits(followup.linked_tags(a, tracked), visits)),
                            "link": web_link(a.url) or None, "remove": False} for a in rows],
                          columns=["id", "applied_on", "title", "company", "location", "status", "note", "opened", "link",
                                   "remove"])
        _followup_panel(s)
        tc = _track_cfg()  # any CV with its own tracking ID for one job offer (25 Dec 2026)
        lib, (ds, design) = tc["library"] or None, _library(tc)
        if ds:
            _tracked_new_card(s, ds, design, lib)
        track_rows = jobtrack.read(lib)
        if track_rows:
            _tracked_list_card(s, track_rows, lib)
        if not df.empty:
            counts = df.status.value_counts()
            st.html(chips([(f"{len(df)} application{'s' if len(df) != 1 else ''}", "navy")]
                          + [(f"{int(counts[k])} {k}", APP_STATE_CHIP.get(k, "")) for k in APPLICATION_STATES
                             if counts.get(k, 0) and k != "applied"]))
            edited = st.data_editor(
                df, hide_index=True, width="stretch", key="applications", disabled=["link", "opened"],
                column_order=["applied_on", "title", "company", "location", "status", "note"]
                + (["opened"] if df.opened.astype(bool).any() else []) + ["link", "remove"],  # shown once a CV was opened
                column_config={"applied_on": st.column_config.DateColumn("Applied", format="DD MMM YYYY"),
                               "title": st.column_config.TextColumn("Job", width="medium"),
                               "company": st.column_config.TextColumn("Company"),
                               "location": st.column_config.TextColumn("Location"),
                               "status": st.column_config.SelectboxColumn(options=APPLICATION_STATES, required=True, label="Status"),
                               "note": st.column_config.TextColumn("Note"),
                               "opened": st.column_config.TextColumn("Portfolio opened"),
                               "link": st.column_config.LinkColumn("Offer", display_text="open"),
                               "remove": st.column_config.CheckboxColumn("Remove", help="Tick, then Save changes", width=80)})
            a, b, _ = st.columns([1, 1, 3])
            if a.button("Save changes", type="primary", icon=":material/save:", width="stretch"):
                for r in edited.itertuples():
                    row = s.get(Application, int(r.id))
                    if row is None:
                        continue
                    if r.remove:
                        s.delete(row)
                        continue
                    row.title, row.employer, row.location = str(r.title or ""), str(r.company or ""), str(r.location or "")
                    row.status, row.note = r.status or "applied", str(r.note or "")
                    if r.applied_on is not None and not pd.isna(r.applied_on):
                        row.applied_on = datetime.combine(pd.Timestamp(r.applied_on).date(), datetime.min.time())
                s.commit()
                st.toast("Applications saved", icon=":material/save:")
                st.rerun()
            b.download_button("Export CSV", df.drop(columns=["id", "remove"]).to_csv(index=False), "applications.csv",
                              icon=":material/download:", width="stretch", type="tertiary")
        else:
            st.html('<div class="jf-empty"><div class="jf-big">No application yet</div></div>')
            _go("Open the results", page_results, ":material/work:", url_path="results", key="go_apps_results")
        preps = get_setting(s, "interview_prep", {}) or {}
        for a in rows:  # an interview coming: its prep, made on the offer's card, one click away
            if a.status == "interview" and a.job_uid in preps:
                with st.expander(f"Interview prep · {a.employer or a.title}"):
                    _prep_view(preps[a.job_uid])
        with st.expander("Add an application", expanded=df.empty):
            with st.form("add_application", clear_on_submit=True, border=False):
                x, y = st.columns(2)
                title, company = x.text_input("Job title *"), y.text_input("Company")
                x, y, z = st.columns([2, 1, 1])
                url, place, when = x.text_input("Offer link"), y.text_input("Location"), z.date_input("Applied on")
                note = st.text_input("Note")
                if st.form_submit_button("Add", icon=":material/add:", type="primary"):
                    if title.strip():
                        add_application(s, title, company, url, place, datetime.combine(when, datetime.min.time()), note)
                        st.toast("Added to your applications", icon=":material/checklist:")
                        st.rerun()
                    else:
                        st.warning("Job title required.")


def page_quota():
    shell("AI quota")
    st.html(SETTINGS_MENU_ON)
    rec, now, gone, keys = llm.quota_record(), time.time(), llm._gone(), load_keys()
    today = time.strftime("%Y-%m-%d")
    shown = 0
    for slot in QUOTA_SLOTS:
        prov = slot.split("#")[0]
        key = keys.get(slot) or (os.environ.get(ENV_KEYS.get(slot, ""), "") if slot in ENV_KEYS else "")
        if not key:
            continue
        shown += 1
        with st.container(border=True, key=f"card_quota_{slot.replace('#', '_')}"):
            nth = {"#2": " · second key", "#3": " · third key", "#4": " · fourth key", "#5": " · fifth key"}.get(slot[len(prov):], "")
            st.markdown(f"**{PROVIDER_NAME[prov]}**{nth} · `{llm.mask(key)}`")
            entries = {k.split("|", 1)[1]: v for k, v in rec.items() if k.startswith(slot + "|")}
            if prov == "cohere":
                used = sum(v.get("month_calls", 0) for v in entries.values() if v.get("month") == today[:7])
                st.progress(_share(COHERE_MONTH - used, COHERE_MONTH),
                            text=f"About {max(0, COHERE_MONTH - used):,} / {COHERE_MONTH:,} calls left this month")
            if prov == "openrouter":
                info = _openrouter_info(key)
                cap = 50 if info.get("is_free_tier", True) else 1000  # free models: 50 a day, 1,000 after $10 of credits
                used = sum(v.get("calls", 0) for v in entries.values() if v.get("day") == today)
                st.progress(_share(cap - used, cap), text=f"About {max(0, cap - used)} / {cap} free requests left today")
            for p_, model in llm.LADDER:
                if p_ == prov:
                    _model_bar(prov, model, slot, rec, now, gone)
    jp_key = keys.get("jobspipe") or os.environ.get("JOBSPIPE_API_KEY", "")
    if jp_key:
        shown += 1
        with SessionLocal() as s:
            jp = get_setting(s, "jobspipe_credits", {})
        with st.container(border=True, key="card_quota_jobspipe"):
            st.markdown(f"**JobsPipe** · `{llm.mask(jp_key)}`")
            if jp.get("allowance"):
                st.progress(_share(jp["remaining"], jp["allowance"]),
                            text=f"{jp['remaining']:,} / {jp['allowance']:,} credits left "
                                 f"(last scan, {datetime.fromtimestamp(jp['at']):%d %b %H:%M})")
            else:
                st.progress(1.0, text="No data yet")
    if not shown:
        st.html('<div class="jf-empty"><div class="jf-big">No API key yet</div></div>')
        _go("Add a key", page_settings, ":material/key:", url_path="settings", key="go_quota_keys")


# =================================================================== navigation
RESULTS = st.Page(page_results, title="Results", icon=":material/work:", url_path="results")
brand()
# five daily pages, then Settings: a menu with the settings and the AI quota (url paths unchanged: old links still work)
st.navigation({"": [st.Page(page_search, title="Search", icon=":material/travel_explore:", default=True), RESULTS,
                    st.Page(page_applications, title="Applications", icon=":material/checklist:", url_path="applications"),
                    st.Page(page_cvs, title="CVs", icon=":material/qr_code_2:", url_path="cvs"),
                    st.Page(page_stats, title="Statistics", icon=":material/insights:", url_path="statistics")],
               "Settings": [st.Page(page_settings, title="Settings", icon=":material/settings:", url_path="settings"),
                            st.Page(page_quota, title="AI quota", icon=":material/speed:", url_path="quota")]},
              position="top").run()
for _n, _new, _old in (("config", c, CFG), ("profile", p, PROFILE), ("applicant", ap, APPLICANT)):
    autosave(_n, _new, _old)
