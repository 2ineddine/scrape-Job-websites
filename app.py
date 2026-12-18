"""app.py - Job Finder (dark navy look, Telegraf type only).   Run:  streamlit run app.py
Flow: 1. career websites  ->  2. your CV  ->  3. analysis  ->  results."""
import atexit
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
from jobfinder import llm
from jobfinder import market
from jobfinder.analysis import analyze_pipeline
from jobfinder.classify import OFFER_TYPES
from jobfinder.config import (APPLICANT_DEFAULT, CONFIG_DEFAULT, PRESET_DAYS, PROFILE_DEFAULT, run_config, upgrade_config,
                             upgrade_profile)
from jobfinder.scan import PROBLEM_ORDER, Progress, run_scan, site_problem
from jobfinder.store import (ENV_KEYS, CoverLetter, CVDocument, Job, SessionLocal, Source, ensure_gitignore, file_coverage,
                             get_setting, init_db, keep_recent_offers, keyword_sources, load_keys, save_key, delete_key,
                             scan_ended, scan_running_elsewhere, set_setting, wipe_session_data, recent_count,
                             forget_recent_offers, restart_session, unfinished_scan, Application, APPLICATION_STATES,
                             add_application, applied_offers, set_applied)
from jobfinder.web import offer_link, pasted_urls

ASSETS = Path(__file__).parent / "assets"
st.set_page_config(page_title="Job Finder", page_icon=str(ASSETS / "icon.svg"), layout="wide")
init_db()
ensure_gitignore()
st.html(f"<style>{(ASSETS / 'navy.css').read_text(encoding='utf-8')}</style>")


@st.cache_resource
def _launch():
    """Runs once per launch: websites and offers from a previous run are deleted (fresh start), unless the last scan did
    not finish: its websites and results stay, and the Search page offers to resume it or to start again."""
    p = Progress()
    with SessionLocal() as s:
        left = unfinished_scan(s)
    if not left:
        wipe_session_data()  # the analysed offers are first copied into the market history
    with SessionLocal() as s:
        market.run_if_due(s)  # the statistics, every 15 days

    def on_exit():  # the app is turned off
        if p.snap()[0]["running"]:  # during a scan: it stays to be resumed, with every offer read so far
            with SessionLocal() as s:
                keep_recent_offers(s)
                scan_ended(s, "the app was closed during the scan")
            return
        with SessionLocal() as s:
            if unfinished_scan(s):
                return
        wipe_session_data()

    atexit.register(on_exit)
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
def shell(title, subtitle="", eyebrow="Job Finder", wide=False):
    """The page's navy header: its title, one line about it, and the live counters. wide: the page uses the screen's width."""
    n, d = counts(), prog.snap()[0]
    stats = [(n["sites"], "websites"), (n["cvs"], "CVs"), (n["relevant"], "relevant offers"), (n["review"], "to check")]
    state = ("live", "Analysis running") if d["running"] else ("", "Idle")
    st.html(f'<div class="jf-hero{" jf-wide" if wide else ""}"><div class="jf-top"><span class="jf-eyebrow">{html.escape(eyebrow)}</span>'
            f'<span class="jf-state {state[0]}">{state[1]}</span></div><h1>{html.escape(title)}</h1>'
            f'<p class="jf-lead">{html.escape(subtitle)}</p><div class="jf-stats">'
            + "".join(f'<div class="jf-stat"><b>{v:,}</b><span>{k}</span></div>' for v, k in stats) + "</div></div>")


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
                st.toast(f"{done['added']} new website{'s' * (done['added'] > 1)} from your files added — your results "
                         "are kept", icon=":material/add_link:")
                st.rerun()
            if done["loaded"] is not None:
                for name in done["skipped"]:
                    st.toast(f"{name} is over 2 MB: skipped", icon=":material/warning:")
                prog.reset()
                st.rerun()
        files = wf.website_files()
        sizes = wf.counts(files)
        st.html(chips([(f"{f.name} · {sizes.get(f.name, 0)}", "navy" if f.parent == wf.EXTRA_DIR else "") for f in files])
                if files else '<div class="jf-empty">No website file yet: add one below (websites*.html next to app.py '
                              'are read by themselves).</div>')
        if done.get("changed"):
            r1, r2 = st.columns([3, 1], vertical_alignment="center")
            r1.info("Websites were taken out of your files since they were loaded (new ones are added by themselves). "
                    "Reloading the files takes them out too, and clears the current results.", icon=":material/update:")
            if r2.button("Reload the websites", width="stretch", key="reload_sites"):
                with SessionLocal() as s:
                    wf.sync(s, force=True)
                prog.reset()
                st.rerun()
        up = st.file_uploader("Add another HTML file with career pages — read, never executed; kept and read again at each "
                              "launch", type=["html", "htm"], accept_multiple_files=True, disabled=running, key="add_sites")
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
        extra = [f for f in files if f.parent == wf.EXTRA_DIR]
        if extra:
            with st.expander(f"Files you added ({len(extra)})"):
                for f in extra:
                    a1, a2 = st.columns([5, 1], vertical_alignment="center")
                    a1.caption(f"{f.name} — {sizes.get(f.name, 0)} websites")
                    if a2.button("Remove", key=f"rmsite_{f.name}", disabled=running, width="stretch"):
                        wf.remove_file(f.name)
                        st.toast(f"{f.name} removed: its websites go at the next reload", icon=":material/delete:")
                        st.rerun()
        with st.expander("…or paste URLs"):
            pasted = st.text_area("One URL per line", height=90, label_visibility="collapsed")
            if st.button("Add these URLs", disabled=running or not pasted_urls(pasted)):
                with SessionLocal() as s:
                    n_new = wf.add_now(s, [wf.add_pasted(pasted_urls(pasted))])
                st.toast(f"{n_new} website(s) added", icon=":material/add:")
                st.rerun()
        if n["sites"]:
            with SessionLocal() as s:
                srcs = s.query(Source).all()
            st.caption(f"**{len(srcs)} websites** ready, from the files above. Search words, page numbers and "
                       "tracking codes from a past search are removed from company URLs, so every website is read whole "
                       "and filtered the same way; country filters and job-board searches are kept.")
            worse = [x for x in srcs if x.health and not x.health.endswith("read again now")]
            if worse:  # the health report: websites that worked at the previous scan and do not any more
                st.warning(f"**{len(worse)} website(s) changed since the previous scan**: "
                           + "; ".join(f"{x.label}: {x.health}" for x in worse[:5]) + (" …" if len(worse) > 5 else ""),
                           icon=":material/monitor_heart:")
            with st.expander("Websites and how each one was read"):
                st.dataframe(pd.DataFrame([dict(website=x.label, file=(x.origin or "").replace("\n", ", "), host=urlparse(x.url).hostname, read_by=x.platform or "—",
                                                status=READ_OUTCOME.get(x.outcome, x.status), offers=x.jobs_found,
                                                on_lists=x.listed, since_last_scan=x.health, note=x.last_error, url=x.url)
                                           for x in srcs]),
                             width="stretch", hide_index=True, height=min(38 + 35 * len(srcs), 420),
                             column_config={"url": st.column_config.LinkColumn("url", display_text="open")})


READ_OUTCOME = {"offers_found": "offers found", "nothing_in_range": "read: nothing in the date range",
                "no_offers_detected": "no offers detected", "partial": "possibly incomplete",
                "no_openings": "read: the website says it has no offers now"}


def step_cv(running, n):
    with st.container(border=True, key="card_cv"):
        step(2, "Your CV", n["cvs"] > 0)
        up = st.file_uploader("PDF CV(s) — compared with every relevant offer", type=["pdf"], accept_multiple_files=True,
                              key="cvup", disabled=running)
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
                              ("needs OCR (scanned PDF)" if cv.status == "needs_ocr" else "", "red")]))
                if b.button("Remove", key=f"rm{cv.id}", disabled=running):
                    cvm.delete_cv(s, cv.id)
                    st.rerun()
        hosted = sorted({x[0] for x in llm.model_chain(c, KEYS) if x[0] in llm.PAID}) if c["auto_models"] else []
        if hosted:  # the models switch automatically: the consent names every provider that could receive the CV
            ok = st.checkbox(f"Allow sending my CV text to these hosted providers: {', '.join(hosted)}",
                             set(hosted) <= set(c["cv_consent_providers"]),
                             help="Free plans may keep or use what they receive: check each provider's terms.")
            c["cv_consent_providers"] = hosted if ok else []
        elif c["model"]["provider"] in llm.PAID:
            c["send_cv_remote_ok"] = st.checkbox(f"Allow sending my CV text to {c['model']['provider']} (hosted model)",
                                                 c["send_cv_remote_ok"])
        with st.expander("Your details (cover letters and application forms)"):
            st.caption("Used to write your cover letters and to fill application forms ('Open and fill the application' on an "
                       "offer). Kept only on this computer. No password is ever asked or stored: you sign in on each website "
                       "yourself, once, in the application window.")
            if not (ap["first_name"] or ap["last_name"]) and ap["name"]:
                ap["first_name"], ap["last_name"] = apply_form.split_name(ap["name"])
            civ = ["", "M.", "Mme"]
            x, y, z = st.columns([1, 2, 2])
            ap["civility"] = x.selectbox("Civility", civ, civ.index(ap["civility"]) if ap["civility"] in civ else 0)
            ap["first_name"], ap["last_name"] = y.text_input("First name", ap["first_name"]), z.text_input("Last name", ap["last_name"])
            ap["name"] = f"{ap['first_name']} {ap['last_name']}".strip()
            x, y = st.columns(2)
            ap["email"], ap["phone"] = x.text_input("Email", ap["email"]), y.text_input("Phone", ap["phone"])
            ap["address"] = st.text_area("Address (as on your letters)", ap["address"], height=68)
            x, y, z = st.columns(3)
            ap["postal_code"] = x.text_input("Postal code", ap["postal_code"], help="Empty: taken from the address")
            ap["city"] = y.text_input("City", ap["city"], help="Empty: taken from the address")
            ap["country"] = z.text_input("Country", ap["country"])
            x, y = st.columns(2)
            ap["linkedin"], ap["website"] = x.text_input("LinkedIn URL", ap["linkedin"]), y.text_input("Website / GitHub", ap["website"])
            st.markdown("**Education**")
            x, y = st.columns(2)
            ap["degree"], ap["school"] = x.text_input("Highest degree", ap["degree"], placeholder="Master / Bac+5"), \
                y.text_input("School / university", ap["school"])
            ap["field_of_study"], ap["grad_year"] = x.text_input("Field of study", ap["field_of_study"]), \
                y.text_input("Graduation year", ap["grad_year"])
            st.markdown("**Right to work and other questions**")
            auth = {"": "Not said (left to me)", "yes": "Yes, I can work in France", "visa": "No, I need a visa sponsorship"}
            x, y = st.columns(2)
            ap["work_authorization"] = x.selectbox("Right to work in France", list(auth), list(auth).index(ap["work_authorization"])
                                                   if ap["work_authorization"] in auth else 0, format_func=auth.get)
            ap["nationality"] = y.text_input("Nationality", ap["nationality"])
            ap["how_heard"] = st.text_input("How did you hear about the offer?", ap["how_heard"])
            x, y, z = st.columns(3)
            ap["salary_expectation"] = x.text_input("Salary expectation (gross / year, €)", ap.get("salary_expectation", ""),
                                                    placeholder="38000", help="Empty: left to you on each form")
            avail = {"": "Not said (left to me)", "immediately": "Immediately", "1 month": "Within 1 month",
                     "3 months": "Within 3 months"}
            ap["availability"] = y.selectbox("Available to start", list(avail), list(avail).index(ap.get("availability", ""))
                                             if ap.get("availability", "") in avail else 0, format_func=avail.get)
            lvl = {"": "Not said (left to me)", "B2": "Professional (B2)", "C1": "Fluent (C1)", "C2": "Bilingual (C2)"}
            ap["english_level"] = z.selectbox("English level", list(lvl), list(lvl).index(ap.get("english_level", ""))
                                              if ap.get("english_level", "") in lvl else 0, format_func=lvl.get)
            ap["current_position"] = st.text_input("Current or last position (job title)", ap.get("current_position", ""),
                                                   placeholder="Machine Learning Engineer", help="Empty: left to you")
            st.markdown("**Questions forms ask again and again**")
            st.caption("Each answer is filled wherever a form asks it ('What is your French level?', 'We are in the office 4 "
                       "days a week: does this work for you?', 'Have you applied here before?'). 'Not said' leaves the "
                       "question to you. Never: an arbitration agreement, or a question about using AI to apply.")
            unsaid = "Not said (left to me)"
            fr = {"": unsaid, "native": "Native", "C2": "Bilingual (C2)", "C1": "Fluent (C1)", "B2": "Professional (B2)"}
            yn = {"": unsaid, "yes": "Yes", "no": "No"}
            no_ = {"": unsaid, "no": "No"}
            pick = lambda col, label, opts, key, help=None: col.selectbox(  # noqa: E731
                label, list(opts), list(opts).index(ap.get(key, "")) if ap.get(key, "") in opts else 0, format_func=opts.get,
                key=f"ap_{key}", help=help)
            x, y, z = st.columns(3)
            ap["french_level"] = pick(x, "French level", fr, "french_level")
            ap["onsite"] = pick(y, "On-site / hybrid work in my city", {"": unsaid, "yes": "Yes, fine"}, "onsite",
                                "An office in another city is always left to you")
            ap["full_time"] = pick(z, "Looking for a full-time role", yn, "full_time")
            x, y, z = st.columns(3)
            ap["years_experience"] = x.text_input("Years of professional experience", ap.get("years_experience", ""),
                                                  placeholder="1", help="Asked in general only; with one skill ('with C#'), "
                                                  "left to you")
            ap["current_employer"] = y.text_input("Current company", ap.get("current_employer", ""), help="Empty: left to you")
            ap["eeo"] = pick(z, "Voluntary diversity questions", {"": unsaid, "decline": "I don't wish to answer"}, "eeo",
                             "Gender identity, race, veteran or disability questions on US-style forms")
            ap["ai_drafts"] = st.checkbox(
                "Draft the open questions with AI from my CV ('What are you looking for in a role?'), for me to read and "
                "correct", bool(ap.get("ai_drafts", True)), help="Only with the AI models allowed to receive your CV (step 2). "
                "Never on a website asking for answers written without AI; a question your CV does not answer stays empty.")
            x, y, z = st.columns(3)
            ap["applied_before"] = pick(x, "Applied or interviewed there before", no_, "applied_before")
            ap["public_official"] = pick(y, "Public official (or close family)", no_, "public_official")
            ap["accommodation"] = pick(z, "Need adjustments for interviews", no_, "accommodation")
            st.markdown("**Accounts on the websites**")
            st.caption("When a website asks you to sign in, the app signs in with the account it created there, or creates "
                       "one: this email, and a strong password made for that website alone, kept only on this computer "
                       "(data/accounts.json). Captchas and the codes sent by email stay yours.")
            ap["account_email"] = st.text_input("Email for website accounts", ap["account_email"], placeholder=ap["email"],
                                                help="Empty: the email above")
            ap["accept_terms"] = st.checkbox(
                "Let the app accept each website's terms of use (account forms) and tick the required consent box of "
                "application forms", bool(ap["accept_terms"]),
                help="Off: the app leaves every terms or consent box to you. A newsletter, job-alert or partner-offers box "
                     "is never ticked, and no form is ever sent.")
            accounts = apply_form.load_accounts()
            if accounts:
                show = st.toggle("Show the passwords", False, key="show_passwords")
                st.dataframe(pd.DataFrame([{"website": k, "email": v.get("email", ""),
                                            "password": v.get("password", "") if show else "••••••••",
                                            "state": ACCOUNT_STATES.get(v.get("state"), v.get("state")),
                                            "since": (v.get("created") or "")[:16].replace("T", " ")}
                                           for k, v in sorted(accounts.items())]), hide_index=True, width="stretch")
            st.markdown("**Your answers remembered from websites**")
            st.caption("When you answer in the window a question the app does not know ('What is your French level?', "
                       "'Combien d'années d'expérience ?') and click Continue, your answer is kept on this computer only "
                       "(data/answers.json) and filled the next time a website asks the same. Never a password, a consent, "
                       "a code or a long text. Correct an answer, or untick the ones to forget, then save.")
            remembered = apply_form.load_answers()
            if remembered:
                keys = list(remembered)
                edited = st.data_editor(pd.DataFrame([{"keep": True, "question": remembered[k].get("question", k),
                                                       "answer": ", ".join(remembered[k]["answer"]) if isinstance(
                                                           remembered[k].get("answer"), list) else remembered[k].get("answer", ""),
                                                       "website": remembered[k].get("site", ""), "when": remembered[k].get("when", "")}
                                                      for k in keys]),
                                        hide_index=True, width="stretch", key="answers_editor",
                                        disabled=["question", "website", "when"])
                if st.button("Save my answers", key="save_answers", icon=":material/save:"):
                    kept = {}
                    for k, row in zip(keys, edited.to_dict("records")):
                        if row["keep"]:
                            old = remembered[k]
                            ans = row["answer"] if not isinstance(old.get("answer"), list) else \
                                [x.strip() for x in str(row["answer"]).split(",") if x.strip()]
                            kept[k] = {**old, "answer": ans}
                    apply_form.save_answers(kept)
                    st.toast(f"{len(kept)} answer(s) kept")
            else:
                st.caption("None yet.")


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
            if pb:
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
    with st.expander(title, expanded=not running):
        st.html('<div class="jf-probs">' + "".join(groups) + "</div>")
        if not running:
            st.download_button("Download this list (CSV)", df.to_csv(index=False).encode("utf-8"), "websites_not_working.csv",
                               "text/csv", icon=":material/download:")


def _monitor():
    d, log = prog.snap()
    if d["running"]:
        st.session_state["was_running"] = True
    elif st.session_state.pop("was_running", False):
        st.rerun()  # the analysis just finished: refresh counts
    if not (d["running"] or d["finished"]):
        return
    st.progress(min(d["sources_done"] / (d["sources_total"] or 1), 1.0),
                text=f"{d['task'].capitalize()} — websites {d['sources_done']} / {d['sources_total']}")
    coverage_bars(d["running"])
    problems_panel(d["running"])
    if d["ai_total"]:
        more = " — more arrive as the websites are read" if d["running"] and d["task"] == "crawling" else ""
        st.progress(min(d["ai_done"] / d["ai_total"], 1.0), text=f"AI reading offers {d['ai_done']} / {d['ai_total']}{more}")
        if llm.USAGE["model"]:
            st.caption(f"Model in use: {llm.USAGE['model']}")
    m = st.columns(4)
    m[0].metric("Offers in the date range", d["jobs"])
    m[1].metric("Too old (hidden)", d["date_x"])
    m[2].metric("Not France / not wanted", d["loc_x"] + d["title_x"])
    m[3].metric("Relevant", d["relevant"])
    if d["ai_msg"]:
        st.warning(d["ai_msg"])
    if d["type_x"] and not d["running"]:
        st.warning(f"{d['type_x']} {'offer was' if d['type_x'] == 1 else 'offers were'} set aside only because of their type (internship, PhD, apprenticeship...). "
                   "If you want them too, select these types in 'I am looking for' and analyse again.")
    if not d["running"] and d["finished"]:
        st.page_link(RESULTS, label="See the results", icon=":material/arrow_forward:")
    with st.expander("Activity log"):
        st.code("\n".join(log[-60:]) or "—", language=None)


def step_analysis(running, n):
    with st.container(border=True, key="card_analysis"):
        step(3, "Analysis", bool(prog.snap()[0]["finished"]))
        cur = p.get("offer_types") or ["job"]
        p["offer_types"] = st.pills("I am looking for", list(OFFER_TYPES), selection_mode="multi", default=cur,
                                    format_func=OFFER_TYPES.get, key="types") or cur
        pre = c["date_preset"] if c["date_preset"] in PRESETS else "Last 30 days"
        c["date_preset"] = st.segmented_control("Published within", PRESETS, default=pre, key="preset") or pre
        c["respect_robots"] = st.toggle(
            "Respect robots.txt", value=bool(c.get("respect_robots", False)), disabled=running,
            help="Off (default): no robots.txt rule is applied, only its list of sitemaps is used to find every offer "
                 "(Hellowork's search and its next pages are read, SmartRecruiters' data feed, every offer page). On: the "
                 "app reads only the pages each website's robots.txt allows. Either way the app keeps its own name, reads "
                 "one page per second per website and never gets around an anti-bot page, a login or a captcha.")
        if not c["respect_robots"]:
            st.caption("robots.txt rules are not applied in this scan (the websites' anti-bot protections still are).")
        c["hellowork_keywords"] = st.checkbox(
            "Also search Hellowork with my keywords", value=bool(c.get("hellowork_keywords", True)), disabled=running,
            help="Reads Hellowork's open page of each keyword of the search profile (its 20 newest offers in France: Hellowork "
                 "does not let robots read its search or its next pages). The offers go through the same filters, the "
                 "date range first. Company pages on Hellowork are read when their address is in a website file.")
        b1, b2 = st.columns(2)
        c["jobspy"] = b1.checkbox(
            "Also search LinkedIn and Indeed with my keywords", value=bool(c.get("jobspy", True)), disabled=running,
            help="JobSpy (open source, no account): Indeed for every keyword of the profile (50 offers each) in the date "
                 "range, and LinkedIn's public search when your account does not read LinkedIn. Plain requests at a calm "
                 "pace, no proxy; a site that refuses is left until the next scan.")
        c["linkedin_account"] = b2.checkbox(
            "Also read LinkedIn with my account", value=bool(c.get("linkedin_account", True)), disabled=running,
            help="LinkedIn's job search in the app's own browser, where you signed in to LinkedIn yourself (the app "
                 "never types or keeps your LinkedIn password): the last 24 hours, every keyword of the profile, every "
                 "page while it holds wanted titles; only the wanted results are clicked (one every 3 s), in a minimized "
                 "window; a result read before is not clicked again.")
        if c["jobspy"] or c["linkedin_account"]:
            places = ["France", "Île-de-France", "Paris"]
            c["boards_location"] = st.selectbox("LinkedIn and Indeed: where", places,
                                                places.index(c.get("boards_location", "France"))
                                                if c.get("boards_location", "France") in places else 0, disabled=running)
            st.caption("LinkedIn's and Indeed's terms forbid automated reading: your choice and your responsibility. The "
                       "app reads little and slowly, stops at the first refusal, security check or captcha, and never "
                       "gets around one (no disguised browser, no proxy, no other account).")
        if c["linkedin_account"]:
            if st.button("Sign in to LinkedIn in the app's browser", icon=":material/login:", disabled=running,
                         help="Opens LinkedIn's sign-in page in the app's own browser: sign in there yourself, once"):
                try:
                    from jobfinder.boards import open_linkedin_signin
                    if open_linkedin_signin():
                        st.success("LinkedIn's sign-in page is open in the app's browser: sign in there, then start the "
                                   "scan.")
                    else:
                        st.error("The app's browser did not start: try again in a moment.")
                except Exception as e:
                    st.error(f"The app's browser could not open LinkedIn: {str(e)[:150]}")
        m = c["model"]
        first = llm.model_chain(c, KEYS)[0]
        st.caption((f"AI models: starts with **{first[0]} / {first[1]}** and switches when a limit is reached — see Settings. "
                    if c["auto_models"] else f"AI model **{m['provider']} / {m['model']}** — change it in Settings. ")
                   + ("" if n["cvs"] else "No CV yet: offers are ranked, but not compared with a CV."))
        with SessionLocal() as s:
            due = market.due(s)
        c["stats_with_scan"] = st.checkbox(
            "Update the statistics at the end of this scan", value=bool(c.get("stats_with_scan")), disabled=running,
            help="Computes the Statistics page from the offers analysed in the last 15 days as soon as this scan's AI analysis "
                 "ends. Unticked, the statistics are updated every 15 days" + (" (due now)." if due else "."))
        with SessionLocal() as s:
            kept = recent_count(s)
        k1, k2 = st.columns([4, 1], vertical_alignment="center")
        k1.caption(f"**{kept:,}** offers read in the last 24 h are kept: the next scan does not open their pages again, and the "
                   "AI does not analyse them again (same search profile and CVs)." if kept else
                   "No offer kept from the last 24 h: the next scan reads and analyses every offer.")
        if k2.button("Delete them", disabled=running or not kept, icon=":material/delete:", width="stretch",
                     help="Deletes the kept offers and the current results: the next scan reads every page and the AI "
                          "analyses every offer again. The websites, settings, CVs and statistics stay."):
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
        x, y, _ = st.columns([1, 1, 3])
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
            keyword_sources(s, c)  # Hellowork searched with the profile's keywords (when ticked)
            ids = [r.id for r in s.query(Source).all()]
        cfg, prof = c, p
    cfg, prof, keys = json.loads(json.dumps(cfg)), json.loads(json.dumps(prof)), dict(KEYS)
    cfg["_keys"] = keys  # in memory only (never saved): lets the AI read pages and offers
    threading.Thread(target=run_scan, args=(ids, cfg, prof, prog, lambda pr, feed: analyze_pipeline(cfg, prof, keys, pr, feed)),
                     kwargs={"resume": resume}, daemon=True).start()
    st.rerun()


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
        st.markdown(f"**The last scan did not finish** — {html.escape(left.get('why') or 'stopped')}.")
        st.caption(f"Started {started:%d %b %Y at %H:%M}, range “{left.get('cfg', {}).get('date_preset', '')}”: "
                   f"{left['done']:,} of {total:,} websites read" + (f", {left['pending']:,} offers waiting for the AI analysis"
                                                                     if left["pending"] else "") + ". "
                   "**Resume** reads only the websites not read yet and analyses only the offers not analysed yet, with that "
                   "scan's date range and search profile, and today's AI keys and models (add credits or a key in Settings "
                   "first if they ran out). **Start again** reads every website from the first one; the offers read in the "
                   "last 24 hours are not opened or analysed again.")
        at = left.get("resume_at")
        if at:  # every AI quota was out: it resumes by itself when the first one frees up (this page open)
            when = datetime.fromtimestamp(at)
            st.info(f"The AI's free quota frees up at **{when:%H:%M}**{'' if when.date() == datetime.now().date() else f' on {when:%d %b}'}: "
                    "the scan **resumes by itself** then, as long as the app stays open (or click Resume now after adding "
                    "credits or a key in Settings).", icon=":material/schedule:")
            st.fragment(run_every=60)(_auto_resume)(left)
        a, b, _ = st.columns([1, 1, 3])
        if a.button("Resume", type="primary", icon=":material/play_arrow:", width="stretch", key="resume_scan"):
            start_scan(resume=left)
        if b.button("Start again", icon=":material/restart_alt:", width="stretch", key="restart_scan"):
            with SessionLocal() as s:
                restart_session(s)
            start_scan()


def page_search():
    shell("Find research & engineering offers in France",
          "Load the career websites, add your CV, then let the app read every offer, date it, place it and rank it.",
          "Search · 3 steps")
    elsewhere = scan_running_elsewhere()
    if elsewhere:  # a scan started outside this app (script, other window): its data is kept and nothing can change
        st.warning("A scan is running in another process: its websites and offers are kept. Loading websites and "
                   "starting a scan are locked until it ends — reload this page then.", icon=":material/lock:")
    running, n = prog.snap()[0]["running"] or elsewhere, counts()
    step_websites(running, n)
    step_cv(running, n)
    step_analysis(running, n)


# =================================================================== page 2: results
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
                            status=j.status, closed=closed))
    return pd.DataFrame(out)


def page_results():
    shell("Results", "Every offer found, with its exact link, its publication date and why it was kept.", "Offers", wide=True)
    df = _rows()
    fill = st.query_params.get("fill")
    queue_box = st.container()  # the applications asked, filled one after the other (_fill_queue, drawn at the end)
    top = st.container()  # the row's 'fill' link: that offer's card, its application opened and filled at once
    if df.empty:
        st.html('<div class="jf-empty"><div class="jf-big">No offers yet</div>Follow the three steps on the Search page.</div>')
        return
    views = {"Relevant": ["relevant"], "To check": ["review"], "Not analysed": ["candidate"], "Excluded": ["excluded"], "All": None,
             "Applied": "applied"}
    label = lambda k: f"{k} ({len(df) if views[k] is None else int(df.applied.sum()) if views[k] == 'applied' else int(df.status.isin(views[k]).sum())})"
    a, b = st.columns([3, 2])
    view = a.segmented_control("Show", list(views), default="Relevant", format_func=label, key="view") or "Relevant"
    q = b.text_input("Filter", placeholder="title, company, topic…")
    v = df if views[view] is None else df[df.applied] if views[view] == "applied" else df[df.status.isin(views[view])]
    if q:
        v = v[(v.title + " " + v.company.fillna("") + " " + v.topics + " " + v.type).str.lower().str.contains(q.lower(), regex=False)]
    v = v.sort_values(["closed", "match", "relevance", "published"], ascending=[True, False, False, False], na_position="last")
    v = v.assign(published=v.published.where(v.published != "", "not stated"))
    # up to 20 rows on screen at once; the table scrolls beyond
    sel = st.dataframe(v.drop(columns=["uid", "status", "closed"]), width="stretch", hide_index=True, height=38 + 35 * min(max(len(v), 1), 20),
                       on_select="rerun", selection_mode="single-row", key="grid",
                       column_config={"title": st.column_config.TextColumn(width="large"),  # the others fit their text
                                      "published": st.column_config.TextColumn(
                                          help="'not stated': the website gives no publication date (see 'online since')"),
                                      "online_since": st.column_config.TextColumn(
                                          "online since", help="The first day the app saw the offer, in this or an earlier scan: "
                                                               "an offer without a date was published that day or before"),
                                      "type": st.column_config.TextColumn("contract", help="'not stated': the offer does not say it"),
                                      "relevance": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d"),
                                      "match": st.column_config.ProgressColumn("CV match", min_value=0, max_value=100, format="%d"),
                                      "link": st.column_config.LinkColumn(
                                          "description", display_text="read", help="The offer on its website: read it"),
                                      "fill": st.column_config.LinkColumn(
                                          "apply", display_text="fill", help="Opens the application in the app's window, "
                                          "signed in (or your account made), everything filled and your CV attached: you check "
                                          "and submit"),
                                      "applied": st.column_config.CheckboxColumn(
                                          "applied", help="You applied to it: tick 'I applied to this offer' on its card "
                                          "(all your applications: the Applications page)")})
    st.download_button("Export CSV", v.drop(columns=["uid", "fill"]).to_csv(index=False), "offers.csv", icon=":material/download:")
    rows = sel.selection.rows if sel and sel.selection else []
    pick = v.iloc[rows[0]].uid if rows else None
    if pick != st.session_state.get("grid_pick"):  # a row chosen in the table: its card, no longer one from the list
        st.session_state["grid_pick"] = pick
        st.session_state.pop("card_uid", None)
    shown = st.session_state.get("card_uid")
    if shown and shown in set(df.uid):  # 'Show' in the list of the applications
        with top:
            job_detail(shown)
            st.divider()
        st.caption("Above: the offer shown from the list of your applications. Select a row to open another offer.")
    elif rows:
        if fill:
            del st.query_params["fill"]  # a row chosen in the table replaces the offer of the link
        job_detail(pick)
    elif fill and fill in set(df.uid):
        with top:
            job_detail(fill, autostart=True)
            st.divider()
    else:
        st.caption("Select a row to open the offer, or use its 'fill' link.")
    with queue_box:  # drawn last, so an offer just asked on its card is in it; refreshed every 2 s while there are some
        st.fragment(run_every=2 if apply_form.WINDOW.status else None)(_fill_queue)()


QUEUE_STATES = {"queued": ("waiting", "yellow"), "opening": ("filling…", "blue"), "working": ("filling…", "blue"),
                "filled": ("filled: check and submit", "green"), "nothing": ("open: nothing to fill", ""),
                "no_form": ("no form found", "yellow"), "needs_user": ("needs you", "red"),
                "needs_code": ("email code needed", "red"), "needs_link": ("email link needed", "red"),
                "wrong_password": ("password refused", "red"), "blocked": ("blocked: your turn", "red"),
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
        h1.html(f'<div class="jf-section">Your applications in the window · {len(busy)} waiting or filling · {ready} '
                'for you to check</div>')
        if len(items) > len(busy) and h2.button("Clear the finished", key="q_clear", width="stretch",
                                                help="Takes the finished ones off this list; their windows stay open"):
            for u, _ in items:
                apply_form.WINDOW.forget(u)  # never one waiting or being filled
            st.rerun()
        low = apply_form.WINDOW.short_of_memory
        if low is not None and busy:
            m1, m2 = st.columns([4, 1], vertical_alignment="center")
            m1.warning(f"The next offer waits: the computer has {low} MB of memory free and each application keeps its window "
                       "open. Submit or close the windows you finished: it opens by itself then.", icon=":material/memory:")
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
            if c1.button("Show", key=f"q_show_{uid}", width="stretch", help="Its card: what was filled, Continue, the code"):
                st.session_state["card_uid"] = uid
                st.rerun()
            if x.get("state") == "queued":
                if c2.button("Remove", key=f"q_rm_{uid}", width="stretch", help="Out of the queue: it is not opened"):
                    apply_form.WINDOW.cancel(uid)
                    st.rerun()
            elif uid not in busy and c2.button("Clear", key=f"q_cl_{uid}", width="stretch",
                                              help="Off this list; its window stays open"):
                apply_form.WINDOW.forget(uid)
                st.rerun()


def _applied_check(s, j, link):
    """'I applied to this offer': ticked, the offer's title, company, place and link are kept in the user's applications
    (the Applications page), even after a new session clears the offers."""
    row = s.query(Application).filter(Application.job_uid == j.uid).first()
    done = st.checkbox("I applied to this offer", value=row is not None, key=f"applied_{j.uid}",
                       help="Kept in your applications (Applications page) with today's date; untick to remove it")
    if done != (row is not None):
        set_applied(s, j, done, link or "")
        st.toast("Added to your applications" if done else "Removed from your applications", icon=":material/checklist:")
        st.rerun()
    if row is not None:
        st.caption(f"Applied on {row.applied_on.replace(tzinfo=timezone.utc).astimezone():%d %b %Y} · status: {row.status} "
                   "(Applications page)")


def job_detail(uid, autostart=False):
    with SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first()
        ti, r = (j.extra or {}).get("title_info") or {}, j.relevance_json or {}
        label, cls = STATUS.get(j.status, (j.status, ""))
        with st.container(border=True, key="card_offer"):
            st.subheader(j.title, anchor=False)
            kind = r.get("contract_kind") if r.get("contract_kind") not in (None, "unknown") else ti.get("training")
            st.html(chips([(j.employer, "navy"), (label, cls), (OFFER_TYPES.get(kind or "", ""), "blue"),
                           ("" if kind else "contract not stated", ""), ("" if j.pub_date else "no publication date", "yellow"),
                           ("research subject" if ti.get("kind") == "research_topic" else "", "blue"),
                           ({"fr": "français", "en": "English"}.get(ti.get("lang"), ""), "")]
                          + [(t, "") for t in (r.get("research_topics") or ti.get("topics") or [])[:6]]))
            l1, l2, _ = st.columns([1, 1, 3])
            link = web_link(offer_link(j.url, j.title, j.apply_url))
            if link:
                l1.link_button("Open the offer", link, icon=":material/open_in_new:", width="stretch", type="primary")
            if web_link(j.apply_url) and j.apply_url not in (j.url, link) and "jboffer=" not in j.apply_url:
                l2.link_button("Apply page", j.apply_url, icon=":material/send:", width="stretch")
            _apply_controls(s, j, link, autostart)
            _applied_check(s, j, link)
            a, b = st.columns(2)
            seen = (j.extra or {}).get("first_seen")
            when = (f"{j.pub_date:%d %b %Y}" if j.pub_date else "not stated by the website" +
                    (f" — online since at least {online_for(seen)}: published that day or before" if seen else ""))
            a.html(f'<div class="jf-kv"><b>Published</b> {when}</div>')
            if j.date_source or j.pub_date_text:
                a.caption(f"{j.date_source or '—'}" + (f" · “{j.pub_date_text[:80]}”" if j.pub_date_text else ""))
            b.html(f'<div class="jf-kv"><b>Location</b> {html.escape(j.location_original or "unknown")}</div>')
            b.caption(j.location_evidence or "")
            if r:
                st.markdown(f"**Relevance {r.get('relevance_score', 0):.0f}/100** · {r.get('reasoning_summary', '')}")
                ex = j.extra or {}
                if ex.get("ai_model"):
                    st.caption(f"Read by {ex['ai_model']}" + (f" · first read by {ex['first_reading']}, then by a better model"
                                                             if ex.get("first_reading") else ""))
            if j.status == "review":
                flags = [f.replace("_", " ") for f in (j.review_flags or "").split(",") if f and f != "publication_date_unknown"]
                st.info("To check: " + " · ".join(flags) if flags else "To check.")
                if st.button("Keep this offer"):
                    j.status, j.review_flags = ("relevant" if j.relevance_score is not None else "candidate"), ""
                    s.commit()
                    st.rerun()
            elif j.status == "excluded":
                st.caption(f"Excluded: {j.reason}")
        with st.expander("Description"):
            st.write(j.description or "(none)")
        _cv_and_letter(s, j)


ACCOUNT_STATES = {"created": "created", "sent": "sent to the website", "waiting_code": "waiting for the email code",
                  "waiting_link": "waiting for you to click the link in the confirmation email",
                  "creating": "form filled, not sent yet", "wrong_password": "the website refuses this password"}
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


def _apply_letter(s, j):
    """The text pasted into the form's cover-letter box: a short message of 5 lines at most (greeting, 3 sentences at most,
    signature), written once for the offer with the AI and kept. The full letter (LaTeX / PDF, below) is the file the user
    attaches. -> (text, where it comes from)"""
    saved = apply_form.message_path(j.uid)
    if saved.exists():
        return apply_form.clamp_lines(saved.read_text(encoding="utf-8")), "the short message written for this offer"
    cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
    if not cvs:
        return "", "no CV uploaded, so no message was written"
    cv = next((x for x in cvs if x.name == j.best_cv), cvs[0])
    try:
        msg = cvm.generate_form_message(s, j, cv, run_config(c), KEYS)
    except llm.AIError as e:
        return "", f"no message written: {str(e)[:150]}"
    text = apply_form.form_message(ap, msg.lines)
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(text, encoding="utf-8")
    return text, f"short message written for this offer ({apply_form.MAX_LINES} lines at most)"


def _free_page_reader():
    """A page the rules do not understand, without an Anthropic key: read once by the free models of the user's other
    keys (structure only), from the application window's thread with its own database session (the AI cache)."""
    cfg, keys = {**run_config(c), "_timeout": 25, "_no_wait": True}, dict(KEYS)  # the user waits at the window

    def ask(prompt, schema, system):
        with SessionLocal() as s2:
            return llm.call_json(prompt, schema, cfg, s2, keys, system=system)
    return ask


def _apply_cv(uid) -> str:
    """The CV the form's CV field takes: the one that matches the offer best, else the first CV uploaded."""
    with SessionLocal() as s:
        j = s.query(Job).filter_by(uid=uid).first()
        cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok" and x.path]
        cv = next((x for x in cvs if j is not None and x.name == j.best_cv), cvs[0] if cvs else None)
        return str(cv.path) if cv and Path(cv.path).exists() else ""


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
        j = s.query(Job).filter_by(uid=uid).first()
        text, note = _apply_letter(s, j) if j is not None else ("", "the offer is gone from the results")
    return {"letter": text, "letter_note": note}


def _apply_job(uid, code=""):
    """What the application window needs: the details, the message, the CV, the account email, the user's choices, the
    keys."""
    text = _letter(uid)[0]
    with SessionLocal() as s:
        j = s.query(Job).filter(Job.uid == uid).first()
        title, employer = (j.title or "", j.employer or "") if j is not None else ("", "")
        cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
        cv = next((x for x in cvs if j is not None and x.name == j.best_cv), cvs[0] if cvs else None)
        cv_text = (cv.text or "")[:30000] if cv else ""
    values = {**apply_form.form_values(ap), "position": re.sub(r"\s+", " ", title).strip()[:120],  # 'Poste recherché'
              # 'Have you ever worked at <company> before?': 'no' only when the CV never names it (kept on this computer)
              "_cv_text": cv_text, "_employer": employer}
    return {"values": values, "letter": text, "email": ap["account_email"] or ap["email"],
            "allow_terms": bool(ap["accept_terms"]), "ai_key": KEYS.get("anthropic", ""), "ai_free": _free_page_reader(),
            "cv_path": _apply_cv(uid), "letter_path": _apply_letter_pdf(uid), "code": code, "ai_draft": _ai_drafter(uid)}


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
                              placeholder="Password from the website's email (if it sent one)")
        if c2.button("Use this password", key=f"up{uid}", icon=":material/key:", width="stretch") and given.strip():
            apply_form.set_account(stt["site"], None, password=given.strip(), state="created",
                                   password_from="the website's email")
            apply_form.WINDOW.resume(uid, _apply_job(uid))
        l1, l2 = st.columns([2, 1])  # or the email's link (activate the account, set its password): opened in the window
        link = l1.text_input("Link from the email", key=f"ln{uid}", label_visibility="collapsed",
                             placeholder="…or paste the link from the website's email")
        if l2.button("Open it in the window", key=f"ol{uid}", icon=":material/link:", width="stretch") and link.strip():
            if link.strip().lower().startswith("https://"):
                apply_form.WINDOW.open_link(uid, link.strip(), _apply_job(uid))
            else:
                st.warning("Paste the whole link, starting with https://")
    if stt.get("state") == "by_email" and stt.get("mail"):  # the email ready in the user's mail program, files beside it
        with SessionLocal() as s:
            title = s.query(Job.title).filter(Job.uid == uid).scalar() or ""
        mail = apply_form.email_draft(stt["mail"], title, _letter(uid)[0])
        c1, c2, c3 = st.columns(3)
        c1.link_button("Write the email", mail["url"], icon=":material/mail:", width="stretch",
                       help=f"To {stt['mail']}, subject '{mail['subject']}', your letter as its text")
        for col, path, label in ((c2, _apply_cv(uid), "CV to attach"), (c3, _apply_letter_pdf(uid), "Letter to attach")):
            if path:
                col.download_button(label, Path(path).read_bytes(), file_name=Path(path).name, key=f"att{label[:3]}{uid}",
                                    icon=":material/attach_file:", width="stretch")
        st.caption("Attach your CV (and the letter PDF) in your mail program, then send: the app never sends it.")
    acct = apply_form.load_accounts().get(stt.get("site", ""))
    if acct:
        st.caption(f"Account on {stt['site']}: {acct.get('email', '')} · "
                   + ACCOUNT_STATES.get(acct.get("state"), acct.get("state", "")) + " (password: Search, step 2)")
    if stt.get("steps"):
        st.caption("Steps: " + " → ".join(stt["steps"]))
    text, note = _letter(uid)
    if note:
        with st.expander(f"Cover letter pasted in the form: {note}" if text else f"Cover letter: {note}"):
            if text:
                st.code(text, language=None, wrap_lines=True)


def _start_fill(s, j, target):
    """The offer's application opened in the app's window and filled (the button, or the 'fill' link of its row)."""
    if not (ap["first_name"] and ap["last_name"] and ap["email"]):
        st.warning("Add your first name, last name and email first: Search page, step 2, 'Your details'.")
        return
    if not os.environ.get("JOBFINDER_APP_URL"):  # started without jobfinder.launch: the app's address as this page has it
        try:
            host = st.context.headers.get("Host") or ""
            if re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\]):\d+", host):
                apply_form.APP_URL = f"http://{host}"
        except Exception:
            pass
    uid = j.uid  # the message is written in the window's queue (a rerun of this page, another offer chosen, never stops it)
    if not apply_form.WINDOW.open(uid, target, _apply_job(uid), prepare=lambda: _prepare_letter(uid)):
        st.toast("This offer is already in the queue of the application window", icon=":material/hourglass_top:")
    elif sum(x.get("state") in apply_form.BUSY_STATES for _, x in apply_form.WINDOW.listing()) > 1:
        st.toast("Added to the queue: it fills after the ones before it. You can open the next offer now.",
                 icon=":material/queue:")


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
        st.caption(f"The application window found this offer closed on {closed}: "
                   f"{(j.extra or {}).get('closed_why') or 'its page is gone.'}")
    x1, x2, x3 = st.columns([2, 1.2, 1.8])
    if x1.button("Open and fill the application", key=f"ap{j.uid}", icon=":material/assignment_turned_in:", width="stretch",
                 disabled=not ok, help=why or ("Opens the application in a browser window of the app on this computer, signs "
                                               "in (or creates your account) when the website asks, and fills in your "
                                               "details and a short message for this offer. You attach your CV and letter "
                                               "and submit yourself.")):
        _start_fill(s, j, target)
    elif autostart and ok and not st.session_state.get(f"autofilled_{j.uid}"):
        st.session_state[f"autofilled_{j.uid}"] = True  # once: a rerun of the page never opens it again
        if not apply_form.WINDOW.status.get(j.uid):
            _start_fill(s, j, target)
    stt = apply_form.WINDOW.status.get(j.uid)
    if stt and _other_browser() and not apply_form._HIDDEN:
        st.caption("The application opens in the app's own browser (Chromium), not in this one. To have the app and its "
                   "applications in the same browser, start it with `python -m jobfinder.launch`.")
    if stt:
        if x2.button("Continue", key=f"af{j.uid}", icon=":material/play_arrow:", width="stretch",
                     disabled=stt.get("state") == "queued",
                     help="After you acted in the window: signed in, solved a captcha, ticked a box, opened the next step"):
            apply_form.WINDOW.resume(j.uid, _apply_job(j.uid))
        st.fragment(run_every=2)(_apply_status)(j.uid)


def _cv_and_letter(s, j):
    cvs = [x for x in s.query(CVDocument).filter_by(enabled=True).all() if x.status == "ok"]
    if not cvs:
        return
    with st.container(border=True, key="card_letter"):
        st.html('<div class="jf-section">CV match & cover letter</div>')
        if j.match_json:
            st.dataframe(pd.DataFrame([{"cv": k, "score": x["match_score"], "advice": x["recommendation"],
                                        "missing": ", ".join(x["missing_requirements"]), "not shown in CV": ", ".join(x["not_evidenced"])}
                                       for k, x in j.match_json.items()]), width="stretch", hide_index=True)
        names = [x.name for x in cvs]
        x1, x2, x3 = st.columns([1, 1, 2])
        if not j.match_json and x1.button("Compare with my CV", icon=":material/compare_arrows:", width="stretch"):
            try:
                cvm.match_job(s, j, run_config(CFG), KEYS)
                st.rerun()
            except llm.AIError as e:
                st.error(str(e))
        cvn = x3.selectbox("CV for the letter", names, names.index(j.best_cv) if j.best_cv in names else 0, label_visibility="collapsed")
        if x2.button("Write cover letter", icon=":material/edit_note:", width="stretch"):
            if not APPLICANT["name"]:
                st.error("Add your name in step 2 (Your details) first.")
            else:
                try:
                    cv = next(x for x in cvs if x.name == cvn)
                    letter = cvm.generate_letter_content(s, j, cv, run_config(CFG), KEYS)
                    cvm.save_letter(s, j, cvn, cvm.build_tex(APPLICANT, j, letter), letter=letter,
                                    html_source=cvm.build_html(APPLICANT, j, letter))
                    st.rerun()
                except llm.AIError as e:
                    st.error(str(e))
        for cl in s.query(CoverLetter).filter_by(job_uid=j.uid).order_by(CoverLetter.version.desc()).all()[:1]:
            if not Path(cl.tex_path).exists():
                continue  # the letter file was deleted from the disk
            pdf = cvm.ensure_pdf(s, cl)
            name = f"Lettre_{APPLICANT.get('first_name', '')}_{APPLICANT.get('last_name', '')}.pdf".replace(" ", "_")
            if pdf:
                c1, c2 = st.columns([1, 3])
                c1.download_button("Download PDF", pdf.read_bytes(), name, icon=":material/picture_as_pdf:", type="primary",
                                   key=f"dl{cl.id}", width="stretch")
                c2.caption(f"Letter v{cl.version} · attached by 'fill' when a form has a letter file field")
                st.pdf(str(pdf), height=560, key=f"pdf{cl.id}")
            else:
                st.warning("The PDF could not be made: " + (cl.note or "")[:300])
            letter = cvm.letter_text(cl)
            if letter:  # edited as text, the PDF made again
                with st.expander("Edit the letter"):
                    subject = st.text_input("Subject", letter.subject, key=f"sj{cl.id}")
                    salutation = st.text_input("Greeting", letter.salutation, key=f"sl{cl.id}")
                    body = st.text_area("Letter (one paragraph per block, a blank line between them)",
                                        "\n\n".join(letter.paragraphs), height=300, key=f"bd{cl.id}")
                    if st.button("Save and make the PDF", key=f"sv{cl.id}", icon=":material/save:"):
                        paras = [x.strip() for x in body.split("\n\n") if x.strip()][:6]
                        if len(paras) < 2:
                            st.error("Keep at least two paragraphs (separated by a blank line).")
                        else:
                            new = cvm.Letter(subject=subject, salutation=salutation, paragraphs=paras)
                            cvm.save_letter(s, j, cl.cv_name, cvm.build_tex(APPLICANT, j, new), "edited", letter=new,
                                            html_source=cvm.build_html(APPLICANT, j, new))
                            st.rerun()
            with st.expander("Advanced: LaTeX source"):
                txt = st.text_area(f"Letter v{cl.version} (LaTeX)", Path(cl.tex_path).read_text(encoding="utf-8"), height=260,
                                   key=f"tx{cl.id}")
                d1, d2 = st.columns(2)
                if d1.button("Save as new version", key=f"svt{cl.id}", icon=":material/save:"):
                    cvm.save_letter(s, j, cl.cv_name, txt, "edited")
                    st.rerun()
                d2.download_button("Download .tex", txt, f"{j.uid}.tex", key=f"dt{cl.id}")


# =================================================================== page 3: settings (AI model + search profile)
AI_MODES = {"free": "Free tiers, switching automatically", "paid_first": "My paid models first, free tiers as backup",
            "single": "One model only"}
# every key the app can use: (name, plan, where to get it)
KEY_INFO = {"gemini": ("Google Gemini", "free tier", "https://aistudio.google.com/apikey"),
            "groq": ("Groq", "free tier", "https://console.groq.com/keys"),
            "nvidia": ("NVIDIA NIM", "free developer access", "https://build.nvidia.com"),
            "openrouter": ("OpenRouter", "free ':free' models; others billed with credits", "https://openrouter.ai/keys"),
            "cohere": ("Cohere", "free trial (1,000 calls a month)", "https://dashboard.cohere.com/api-keys"),
            "anthropic": ("Anthropic (Claude)", "paid", "https://console.anthropic.com/settings/keys"),
            "openai": ("OpenAI", "paid", "https://platform.openai.com/api-keys"),
            "xai": ("xAI (Grok)", "paid", "https://console.x.ai"),
            "jobspipe": ("JobsPipe — job data, not AI", "paid", "https://jobspipe.dev")}
SLOT_NAME = {"": "key", "#2": "second key", "#3": "third key", "#4": "fourth key", "#5": "fifth key"}


def _slots(prov):
    return [prov] + [f"{prov}#{n}" for n in range(2, 6) if f"{prov}#{n}" in ENV_KEYS]


def settings_ai():
    """How the app uses AI (the user's choice, 1 Dec 2026): the free tiers' ladder with automatic switching (the default),
    the user's paid models first with the free tiers as backup, or one model; then the API keys."""
    cur = c.get("ai_mode", "free") if c["auto_models"] else "single"
    mode = st.radio("How the app uses AI", list(AI_MODES), list(AI_MODES).index(cur) if cur in AI_MODES else 0,
                    format_func=AI_MODES.get, horizontal=True, key="ai_mode_choice")
    c["auto_models"], c["ai_mode"] = mode != "single", ("paid_first" if mode == "paid_first" else "free")
    st.caption({"free": "The best free model first; when its limit is reached, the next one takes over, and the better one "
                        "comes back once its limit has passed. A billed model (xAI) only when every free quota is out.",
                "paid_first": "The paid models below first, in their order (no free quota to wait for); the free tiers take over "
                              "when a paid key is refused or out of credits.",
                "single": "Only the model chosen below; when it is out, the analysis waits or stops."}[mode])
    if mode == "paid_first":
        mine = [list(x) for x in (c.get("paid_models") or [])]
        if not mine:
            st.info("Add your paid models below: choose the provider, load its models, pick one, then 'Use it first'.",
                    icon=":material/info:")
        for i, (prov_, model_) in enumerate(mine):
            r1, r2 = st.columns([5, 1], vertical_alignment="center")
            ok = bool(KEYS.get(prov_) or os.environ.get(ENV_KEYS.get(prov_, ""), ""))
            r1.html(chips([(f"{i + 1}. {KEY_INFO.get(prov_, (prov_,))[0]} / {model_}", "navy"),
                           ("" if ok else "no key saved: skipped", "red")]))
            if r2.button("Remove", key=f"pm_rm{i}", width="stretch"):
                c["paid_models"] = [x for k, x in enumerate(mine) if k != i]
                st.rerun()
    if c["auto_models"]:
        nth = {"#2": " (second key)", "#3": " (third key)", "#4": " (fourth key)", "#5": " (fifth key)"}
        order = [f"{i}. {p_} / {m}" + nth.get(k[len(p_):], "") for i, (p_, m, k) in enumerate(llm.model_chain(c, KEYS), 1)]
        st.caption("Order of use: " + " → ".join(order))
    provs = list(c["providers"])
    models = st.session_state.setdefault("models", {})
    a, b = st.columns([1, 2], vertical_alignment="bottom")
    prov = a.selectbox("Provider", provs, index=provs.index(CFG["model"]["provider"]) if CFG["model"]["provider"] in provs else 0,
                       format_func=lambda x: {"ollama": "ollama (local, free)", "openrouter": "Open Router", "xai": "xAI (Grok)", "cohere": "Cohere", "nvidia": "NVIDIA NIM"}.get(x, x))
    if b.button("Load the models", icon=":material/sync:"):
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
        st.caption("Tested: checked on this app's tasks (offer analysis, publication date, lab pages, browser).")
        if mode == "paid_first":
            if st.button("Use it first", icon=":material/vertical_align_top:",
                         disabled=[prov, pick] in [list(x) for x in (c.get("paid_models") or [])]):
                c["paid_models"] = [list(x) for x in (c.get("paid_models") or [])] + [[prov, pick]]
                st.rerun()
        else:
            c["model"] = {"provider": prov, "model": pick}
    if mode != "paid_first":
        st.caption(f"{'Last resort' if mode == 'free' else 'In use'}: **{c['model']['provider']} / {c['model']['model']}**")
    settings_keys()


def settings_keys():
    """The API keys, kept in api_keys.txt on this computer only: added, replaced, tested, deleted. A second key of a free
    tier gives its models a quota of their own."""
    st.html('<div class="jf-section">API keys</div>')
    st.caption("Kept in `api_keys.txt` on this computer only (never shared, never in the project's history); each key is "
               "sent only to its own provider. A second, third… key of a free tier gives the same models their own quota.")
    saved = load_keys()  # the file as it is now (a key just saved or deleted)
    for prov, (name, plan, url) in KEY_INFO.items():
        have = [(slot, saved.get(slot) or os.environ.get(ENV_KEYS[slot], "")) for slot in _slots(prov)]
        have = [(slot, k) for slot, k in have if k]
        r1, r2 = st.columns([5, 2], vertical_alignment="center")
        r1.html(chips([(name, "navy"), (plan, "green" if "free" in plan else "yellow")] +
                      [(f"{SLOT_NAME[slot[len(prov):]]} {llm.mask(k)}", "") for slot, k in have] +
                      ([("no key", "")] if not have else [])))
        if have and prov != "jobspipe" and r2.button("Test", key=f"kt_{prov}", width="stretch", icon=":material/bolt:",
                                                     help="Asks the provider for its models with each key"):
            for slot, k in have:
                ok, ms_, msg = llm.list_models(prov, c, {prov: k})
                (st.success if ok else st.error)(f"{name}, {SLOT_NAME[slot[len(prov):]]}: {msg}")
    with st.form("add_key", clear_on_submit=True, border=False):
        f1, f2, f3 = st.columns([2, 1, 3], vertical_alignment="bottom")
        prov = f1.selectbox("Provider", list(KEY_INFO), format_func=lambda x: KEY_INFO[x][0], key="key_prov")
        slot = f2.selectbox("Which key", ["", "#2", "#3", "#4", "#5"], format_func=SLOT_NAME.get, key="key_slot")
        key = f3.text_input("API key", type="password", placeholder="paste the key", key="key_value")
        s1, s2 = st.columns([1, 1])
        save, drop = s1.form_submit_button("Save the key", icon=":material/save:"), \
            s2.form_submit_button("Delete this key", icon=":material/delete:")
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
    p["description"] = st.text_area("My research interests (every offer is compared with this)", p["description"])
    a, b = st.columns(2)
    p["keywords"] = [x.strip() for x in a.text_area("Wanted topics / titles — English or French, one per line",
                                                    "\n".join(p["keywords"]), height=280).splitlines() if x.strip()]
    a.caption("A topic also finds its translation: *computer vision* matches *vision par ordinateur*.")
    p["exclude_titles"] = [x.strip() for x in b.text_area("Words that exclude an offer", "\n".join(p["exclude_titles"]),
                                                          height=200).splitlines() if x.strip()]
    c["min_relevance"] = b.slider("Minimum relevance", 0, 100, int(c["min_relevance"]))


def page_settings():
    shell("Settings", "How the app uses AI, your API keys and your search profile. Every change is saved automatically.",
          "Preferences")
    t1, t2 = st.tabs(["AI & API keys", "Search profile"])
    with t1, st.container(border=True, key="card_ai"):
        settings_ai()
    with t2, st.container(border=True, key="card_profile"):
        settings_profile()


# =================================================================== page: market statistics (every 15 days)
NAVY, INK, INK_DIM, GRID = "#4A78C8", "#C9D3E3", "#8C9BB4", "#1F2E4A"  # chart colours on the dark cards
LABELS = {"job": "Job (CDI / CDD)", "internship": "Internship", "apprenticeship": "Apprenticeship", "phd_postdoc": "PhD / post-doc",
          "phd": "PhD", "master": "Master", "engineer": "Engineering degree", "bachelor": "Bachelor", "none": "None stated",
          "intern": "Intern", "junior": "Junior", "mid": "Mid-level", "senior": "Senior", "lead": "Lead / principal",
          "onsite": "On site", "hybrid": "Hybrid", "remote": "Remote", "unknown": "Not stated"}


def hbar(rows, label, value="offers", prev=None):
    """Ranked counts: one series, one colour, sorted, value written at the bar's end, tooltip on hover."""
    df = pd.DataFrame([[LABELS.get(str(k), k), v] for k, v in rows], columns=[label, value])
    if df.empty:
        st.caption("No data in this period yet.")
        return
    tip = [alt.Tooltip(f"{label}:N"), alt.Tooltip(f"{value}:Q")]
    if prev is not None:
        df["previous period"] = [dict(prev).get(k, 0) for k, _ in rows]
        tip.append(alt.Tooltip("previous period:Q"))
    base = alt.Chart(df).encode(
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(ticks=False, domain=False, labelLimit=260, labelColor=INK,
                                                                    labelOverlap=False, labelPadding=6)),
        x=alt.X(f"{value}:Q", title=None, axis=alt.Axis(grid=False, labels=False, ticks=False, domain=False)))
    bars = base.mark_bar(color=NAVY, cornerRadiusEnd=4, height=14).encode(tooltip=tip)
    text = base.mark_text(align="left", dx=5, color=INK_DIM, fontSize=12).encode(text=f"{value}:Q")
    st.altair_chart((bars + text).properties(height=28 * len(df) + 8, background="transparent").configure_view(stroke=None)
                    .configure(font=FONT),
                    width="stretch")


def page_stats():
    shell("Statistics", "The job market of your field: computed every 15 days from the offers the AI analysed.", "Market")
    with SessionLocal() as s:
        snaps = market.snapshots(s, 2)
        kept = s.query(market.MarketOffer).count()
        due_now = market.due(s)
    cur = snaps[0] if snaps else None
    prev = snaps[1].data if len(snaps) > 1 else None
    with st.container(border=True, key="card_stats_head"):
        a, b = st.columns([3, 1], vertical_alignment="center")
        if cur:
            nxt = cur.created + market.timedelta(days=market.PERIOD_DAYS)
            a.markdown(f"**Period:** {cur.period_start:%d %b} – {cur.period_end:%d %b %Y} · next computation on "
                       f"**{nxt:%d %b}** · {kept:,} analysed offers kept in the history (6 months)")
        else:
            a.markdown(f"No statistics yet: they are computed from the offers the AI analyses (history: {kept:,} offers). "
                       "Run a scan with AI analysis first.")
        if b.button("Compute now", disabled=not kept, help="Statistics of the last 15 days, from the offers kept in the history"):
            with SessionLocal() as s:
                market.archive_offers(s)
                market.compute_snapshot(s)
            st.rerun()
        if due_now and cur:
            st.caption("15 days have passed: the next scan with AI analysis computes a new snapshot.")
    if not cur:
        return
    d = cur.data
    pv = (lambda k: prev.get(k)) if prev else (lambda k: None)
    share = lambda rows, key: round(100 * dict(rows).get(key, 0) / max(1, sum(v for _, v in rows)))
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Relevant offers" if d["base"] == "relevant" else "Analysed offers", d["relevant"] or d["analysed"],
              delta=(d["relevant"] - pv("relevant")) if prev else None)
    m2.metric("Companies hiring", d["companies"], delta=(d["companies"] - pv("companies")) if prev else None)
    m3.metric("Remote or hybrid", f"{share(d['remote'], 'remote') + share(d['remote'], 'hybrid')} %")
    m4.metric("Average CV match", f"{d['avg_match']:.0f} / 100" if d.get("avg_match") is not None else "—",
              help="Shown once CVs are compared with relevant offers")
    if d["base"] != "relevant":
        st.info("No offer was judged relevant in this period: the figures cover every offer the AI analysed.")
    c1, c2 = st.columns(2)
    with c1, st.container(border=True, key="card_stats_skills"):
        st.markdown("**Most requested skills**")
        st.caption("Number of offers asking for each skill, tool or method: what to put first on the CV.")
        hbar(d["top_skills"], "skill", prev=pv("top_skills"))
    with c2, st.container(border=True, key="card_stats_gaps"):
        st.markdown("**Skills missing from the CV**")
        st.caption("Requirements of the offers that the CV does not show: what to learn or to make visible.")
        hbar(d["skill_gaps"], "requirement", prev=pv("skill_gaps"))
    c3, c4 = st.columns(2)
    with c3, st.container(border=True, key="card_stats_companies"):
        st.markdown("**Companies hiring the most**")
        hbar(d["top_companies"], "company", prev=pv("top_companies"))
    with c4, st.container(border=True, key="card_stats_cities"):
        st.markdown("**Cities**")
        hbar(d["cities"], "city", prev=pv("cities"))
    with st.container(border=True, key="card_stats_weeks"):
        st.markdown("**Offers per week**")
        wk = pd.DataFrame(d["weeks"], columns=["week", "offers"])
        if len(wk):
            st.altair_chart(alt.Chart(wk).mark_bar(color=NAVY, cornerRadiusEnd=4, size=26)
                            .encode(x=alt.X("week:N", title=None, axis=alt.Axis(labelAngle=0, ticks=False, domain=False)),
                                    y=alt.Y("offers:Q", title=None, axis=alt.Axis(grid=True, gridColor=GRID, domain=False, ticks=False, format="d", tickMinStep=1)),
                                    tooltip=["week", "offers"]).properties(height=180, background="transparent")
                            .configure_view(stroke=None).configure(font=FONT), width="stretch")
    st.markdown('<div class="jf-section">Profile of the offers</div>', unsafe_allow_html=True)
    p1, p2, p3 = st.columns(3)
    for col, key, title in ((p1, "contracts", "Contract"), (p2, "degree", "Degree required"), (p3, "seniority", "Seniority")):
        with col, st.container(border=True, key=f"card_stats_{key}"):
            st.markdown(f"**{title}**")
            hbar(d[key], title.lower())
    p4, p5 = st.columns(2)
    with p4, st.container(border=True, key="card_stats_languages"):
        st.markdown("**Languages required**")
        hbar(d["languages"], "language")
    with p5, st.container(border=True, key="card_stats_remote"):
        st.markdown("**Remote work**")
        hbar(d["remote"], "remote work")
    t1, t2 = st.tabs(["Best CV matches", "Salaries stated"])
    with t1:
        if d["best_titles"]:
            st.dataframe(pd.DataFrame(d["best_titles"], columns=["offer", "company", "CV match"]), hide_index=True, width="stretch")
        else:
            st.caption("Upload a CV: the offers it matches best are listed here.")
    with t2:
        if d["salaries"]:
            st.dataframe(pd.DataFrame(d["salaries"], columns=["offer", "company", "salary as written"]), hide_index=True, width="stretch")
        else:
            st.caption("No offer of this period states a salary.")
    with st.expander("Websites giving the most offers of your field"):
        hbar(d["websites"], "website")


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
    if f"{slot}|{model}" in gone:
        st.progress(0.0, text=f"{model} — no longer offered on this key: skipped for a week")
    elif e.get("error") and e.get("error_at", 0) > e.get("last_ok", 0) and now - e.get("error_at", 0) < 86400:
        st.progress(0.0, text=f"{model} — refused by the provider: {e['error'][:90]}")
    elif until > now:
        st.progress(0.0, text=f"{model} — limit reached, back at {datetime.fromtimestamp(until):%H:%M} ({calls} call{'s' if calls != 1 else ''} today)")
    elif e.get("limit") and e.get("day") == today:
        st.progress(_share(e["remaining"], e["limit"]),
                    text=f"{model} — {e['remaining']:,} of {e['limit']:,} requests left today (reported by {PROVIDER_NAME[prov]})")
    elif e.get("learned"):
        left = max(0, e["learned"] - calls)
        st.progress(_share(left, e["learned"]), text=f"{model} — about {left} of ~{e['learned']} calls left today "
                                                     "(limit reached on an earlier day)")
    else:
        st.progress(1.0, text=f"{model} — available · {calls} call{'s' if calls != 1 else ''} today (no remaining count published)")


def page_applications():
    shell("Applications", "The offers you applied to, kept on this computer: their status, your notes, the date.",
          "Applications", wide=True)
    with SessionLocal() as s:
        rows = s.query(Application).order_by(Application.applied_on.desc()).all()
        local = lambda d: d.replace(tzinfo=timezone.utc).astimezone().date() if d else None  # noqa: E731
        df = pd.DataFrame([{"id": a.id, "applied_on": local(a.applied_on), "title": a.title, "company": a.employer,
                            "location": a.location, "status": a.status or "applied", "note": a.note or "",
                            "link": web_link(a.url) or None, "remove": False} for a in rows],
                          columns=["id", "applied_on", "title", "company", "location", "status", "note", "link", "remove"])
        if not df.empty:
            counts = df.status.value_counts()
            cols = st.columns(len(APPLICATION_STATES) + 1)
            cols[0].metric("Applications", len(df))
            for col, k in zip(cols[1:], APPLICATION_STATES):
                col.metric(k.capitalize(), int(counts.get(k, 0)))
            edited = st.data_editor(
                df, hide_index=True, width="stretch", key="applications", disabled=["link"],
                column_order=["applied_on", "title", "company", "location", "status", "note", "link", "remove"],
                column_config={"applied_on": st.column_config.DateColumn("applied on", format="DD MMM YYYY"),
                               "title": st.column_config.TextColumn(width="large"),
                               "status": st.column_config.SelectboxColumn(options=APPLICATION_STATES, required=True),
                               "note": st.column_config.TextColumn(width="medium", help="An interview date, a contact…"),
                               "link": st.column_config.LinkColumn("offer", display_text="open"),
                               "remove": st.column_config.CheckboxColumn(help="Tick, then save: removed from the list")})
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
                              icon=":material/download:", width="stretch")
        else:
            st.html('<div class="jf-empty"><div class="jf-big">No application yet</div>Tick “I applied to this offer” on an '
                    "offer's card (Results), or add one made elsewhere below.</div>")
        with st.expander("Add an application made elsewhere (a job board, an email…)", expanded=df.empty):
            with st.form("add_application", clear_on_submit=True):
                x, y = st.columns(2)
                title, company = x.text_input("Job title *"), y.text_input("Company")
                x, y, z = st.columns([2, 1, 1])
                url, place, when = x.text_input("Link to the offer"), y.text_input("Location"), z.date_input("Applied on")
                note = st.text_input("Note")
                if st.form_submit_button("Add it", icon=":material/add:"):
                    if title.strip():
                        add_application(s, title, company, url, place, datetime.combine(when, datetime.min.time()), note)
                        st.toast("Added to your applications", icon=":material/checklist:")
                        st.rerun()
                    else:
                        st.warning("Give the job title.")


def page_quota():
    shell("AI quota", "What each API key has left: as the provider reports it, or as the app counts its calls.", "Settings")
    st.caption("Gemini quotas reset around 09:00 (midnight Pacific time); Groq frees requests gradually over the day; "
               "Cohere's trial limit is monthly; NVIDIA limits requests per minute. Models are used in this order, best first.")
    rec, now, gone, keys = llm.quota_record(), time.time(), llm._gone(), load_keys()
    today = time.strftime("%Y-%m-%d")
    for slot in QUOTA_SLOTS:
        prov = slot.split("#")[0]
        key = keys.get(slot) or (os.environ.get(ENV_KEYS.get(slot, ""), "") if slot in ENV_KEYS else "")
        if not key:
            continue
        with st.container(border=True, key=f"card_quota_{slot.replace('#', '_')}"):
            nth = {"#2": " — second key", "#3": " — third key", "#4": " — fourth key", "#5": " — fifth key"}.get(slot[len(prov):], "")
            st.markdown(f"**{PROVIDER_NAME[prov]}**{nth} · `{llm.mask(key)}`")
            entries = {k.split("|", 1)[1]: v for k, v in rec.items() if k.startswith(slot + "|")}
            if prov == "cohere":
                used = sum(v.get("month_calls", 0) for v in entries.values() if v.get("month") == today[:7])
                st.progress(_share(COHERE_MONTH - used, COHERE_MONTH),
                            text=f"Key — about {max(0, COHERE_MONTH - used):,} of {COHERE_MONTH:,} trial calls left this month")
            if prov == "openrouter":
                info = _openrouter_info(key)
                cap = 50 if info.get("is_free_tier", True) else 1000  # free models: 50 a day, 1,000 after $10 of credits
                used = sum(v.get("calls", 0) for v in entries.values() if v.get("day") == today)
                st.progress(_share(cap - used, cap), text=f"Key — about {max(0, cap - used)} of {cap} free-model requests left today"
                            + ("" if info else " (OpenRouter's account figures could not be read)"))
            for p_, model in llm.LADDER:
                if p_ == prov:
                    _model_bar(prov, model, slot, rec, now, gone)
    jp_key = keys.get("jobspipe") or os.environ.get("JOBSPIPE_API_KEY", "")
    if jp_key:
        with SessionLocal() as s:
            jp = get_setting(s, "jobspipe_credits", {})
        with st.container(border=True, key="card_quota_jobspipe"):
            st.markdown(f"**JobsPipe** (job data, not AI) · `{llm.mask(jp_key)}`")
            if jp.get("allowance"):
                st.progress(_share(jp["remaining"], jp["allowance"]),
                            text=f"{jp['remaining']:,} of {jp['allowance']:,} credits left "
                                 f"(at the last scan, {datetime.fromtimestamp(jp['at']):%d %b %H:%M})")
            else:
                st.progress(1.0, text="Credits are shown after the first scan that reads JobsPipe")


# =================================================================== navigation
RESULTS = st.Page(page_results, title="Results", icon=":material/work:", url_path="results")
brand()
st.navigation([st.Page(page_search, title="Search", icon=":material/travel_explore:", default=True), RESULTS,
               st.Page(page_applications, title="Applications", icon=":material/checklist:", url_path="applications"),
               st.Page(page_stats, title="Statistics", icon=":material/insights:", url_path="statistics"),
               st.Page(page_quota, title="AI quota", icon=":material/speed:", url_path="quota"),
               st.Page(page_settings, title="Settings", icon=":material/settings:", url_path="settings")], position="top").run()
for _n, _new, _old in (("config", c, CFG), ("profile", p, PROFILE), ("applicant", ap, APPLICANT)):
    autosave(_n, _new, _old)
