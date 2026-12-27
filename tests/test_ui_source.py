"""Two flaws found by driving the app in a browser (19 Nov 2026), kept from coming back."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_icons_keep_their_font():
    """The app's typeface rule covers every element; icon elements are the exception. An alert's icon
    (st.warning(..., icon=':material/...:')) is a 'stAlertDynamicIcon' element: without the exception its name is printed
    as text ('assignment_turned_in') over the message."""
    css = (ROOT / "assets" / "navy.css").read_text(encoding="utf-8")
    rule = re.search(r"([^{}]*)\{\s*(?:/\*.*?\*/\s*)?font-family:\s*\"Material Symbols Rounded\"", css, re.S)
    assert rule and "DynamicIcon" in rule.group(1) and "stIconMaterial" in rule.group(1)


def test_the_email_code_box_shows_as_soon_as_the_window_asks():
    """The application window works in its own thread; only the part refreshed every 2 s (_apply_status, a fragment)
    sees it ask for the email code: the box to type it must be drawn there, not in the part drawn once at the click."""
    tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
    fns = {n.name: ast.get_source_segment((ROOT / "app.py").read_text(encoding="utf-8"), n)
           for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "Code received by email" in fns["_apply_status"] and "Send the code" in fns["_apply_status"]
    assert "Code received by email" not in fns["_apply_controls"]
    assert "st.fragment(run_every=2)(_apply_status)" in fns["_apply_controls"]


def test_a_password_the_website_emailed_can_be_typed_in_the_app():
    """MAIF, Arkéa (19 Nov 2026): the website made the password and emailed it. The box to type it is in the part that
    follows the window, and the password is kept with the account."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_apply_status")
    assert "Password from the email" in fn and "set_account" in fn and "wrong_password" in fn
    assert "Link from the email" in fn and "open_link" in fn  # or the email's link, opened in the app's window


def test_the_window_gets_the_offer_s_title_letter_and_the_user_s_answers():
    """20 Nov 2026 (the user's request: only the CV and the submit button are left): the window gets the offer's title
    ('Poste recherché'), its cover letter PDF (a letter file field), and Settings ask the answers many forms require."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert '"position"' in fns["_apply_job"] and '"letter_path": _letter_for_form(uid)' in fns["_apply_job"]
    # 24 Dec 2026: the letter made already, else written only when a form shows a letter field (apply.attach_letter)
    assert "_apply_letter_pdf(uid)" in fns["_letter_for_form"] and "tried[\"r\"] = _make_letter_pdf(uid)" in fns["_letter_for_form"]  # tried once per fill
    for key in ("salary_expectation", "availability", "english_level", "current_position"):
        assert f'ap["{key}"]' in src, key


def test_each_offer_row_has_a_read_link_and_a_fill_link():
    """The user's request (22 Nov 2026): on each position, one button to read the offer on its website, one to open its
    application in the app's window with everything filled. The 'fill' link is the app's own page for the offer
    (/results?fill=<uid>): its card shows and the application opens and fills once, a rerun never opens it again."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert 'f"/results?fill={j.uid}"' in fns["_rows"]
    assert '"Description", display_text="read"' in fns["page_results"] and '"Apply", display_text="fill"' in fns["page_results"]
    assert 'st.query_params.get("fill")' in fns["page_results"] and "autostart=True" in fns["page_results"]
    assert "autofilled_" in fns["_apply_controls"] and "_start_fill(s, j, target)" in fns["_apply_controls"]


def test_an_offer_the_window_found_closed_is_marked_in_the_results():
    """26 Nov 2026: 'fill' on an offer that closed (its page says so, or its address leads to the home page) is said once,
    kept on the offer: the Results table names it '(closed)', lists it last and gives it no 'fill' link any more."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert '"gone"' in fns["_apply_status"] and "_mark_closed(uid, msg)" in fns["_apply_status"]
    assert '"closed": datetime.now()' in fns["_mark_closed"] and "**(j.extra or {})" in fns["_mark_closed"]
    assert 'f"(closed) {j.title}"' in fns["_rows"] and "None if closed" in fns["_rows"]
    assert '"closed", "match"' in fns["page_results"] and '"closed"])' in fns["page_results"]


def test_the_app_s_browser_shows_the_app_at_the_address_in_use_and_firefox_is_told_where_the_application_opens():
    """26 Nov 2026 (the user's request: the application in the same browser as the app): the app's browser opens the app
    at the address the user's page has (a port other than 8501 too); a page shown in Firefox says how to have both in one
    browser (`python -m jobfinder.launch`): the window can only drive Chromium."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert 'st.context.headers.get("Host")' in fns["_start_fill"] and "apply_form.APP_URL = " in fns["_start_fill"]
    assert fns["_start_fill"].index("APP_URL") < fns["_start_fill"].index("WINDOW.open")
    assert '"Chrome/" not in ua' in fns["_other_browser"]
    assert "_other_browser()" in fns["_apply_controls"] and "python -m jobfinder.launch" in fns["_apply_controls"]


def test_an_offer_can_be_ticked_as_applied_and_the_applications_have_their_page():
    """The user's request (27 Nov 2026): 'I applied to this offer' on each offer's card, an 'applied' column and view in
    the results, and an Applications page (status, note, date, add one made elsewhere, export)."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "_applied_check(s, j, link)" in fns["job_detail"] and "set_applied(s, j, done" in fns["_applied_check"]
    assert '"I applied to this offer"' in fns["_applied_check"]
    assert "applied_offers(s)" in fns["_rows"] and '"Applied": "applied"' in fns["page_results"]
    assert "CheckboxColumn(" in fns["page_results"] and "SelectboxColumn(options=APPLICATION_STATES" in fns["page_applications"]
    assert "add_application(s, title" in fns["page_applications"] and '"applications.csv"' in fns["page_applications"]
    assert 'st.Page(page_applications, title="Applications"' in src


def test_an_offer_asked_while_another_fills_is_queued_and_the_page_is_never_blocked():
    """The user's request (28 Nov 2026): 'Open and fill' on an offer, then the next offer chosen at once: the click
    returns at once (the short message is written in the window's background pool, which no rerun of the page stops),
    the offers fill one after the other, and a list on the Results page shows them all, each card one click away."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    # 24 Dec 2026: the background step makes the offer's CV and its short message at the same time (_prepare_application);
    # the click builds nothing (_apply_job only looks the CV up)
    assert "prepare=lambda: _prepare_application(uid)" in fns["_start_fill"]
    assert "_make_tracked, uid" in fns["_prepare_application"] and "_prepare_letter, uid" in fns["_prepare_application"]
    assert "make_tracked_cv" not in fns["_apply_cv"] and "make_tracked_cv" not in fns["_apply_job"]
    assert "_apply_letter(" not in fns["_start_fill"] and "st.spinner" not in fns["_start_fill"]
    assert "_apply_letter(s, j)" in fns["_prepare_letter"] and "SessionLocal()" in fns["_prepare_letter"]
    assert "apply_letter_{" not in src  # the message is kept by the window, never in one page's session
    assert "(_fill_queue)()" in fns["page_results"] and '"card_uid"' in fns["page_results"]
    assert "WINDOW.cancel(uid)" in fns["_fill_queue"] and "WINDOW.forget(" in fns["_fill_queue"]
    assert "open_anyway()" in fns["_fill_queue"]
    assert 'disabled=stt.get("state") == "queued"' in fns["_apply_controls"]



def test_settings_have_the_ai_modes_and_an_api_keys_section():
    """The user's request (1 Dec 2026): a section where a user adds and saves API keys (a paid one too); the free tiers with
    automatic switching stay the default, 'My paid models first' puts a paying user's models before them."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert '"paid_first"' in fns["settings_ai"] and 'c["paid_models"]' in fns["settings_ai"] and "settings_keys()" in fns["settings_ai"]
    assert "save_key(name, key)" in fns["settings_keys"] and "delete_key(name)" in fns["settings_keys"]
    assert "llm.list_models(prov, c, {prov: k})" in fns["settings_keys"]  # each key tested on its own
    assert 'type="password"' in fns["settings_keys"]
    from jobfinder.config import CONFIG_DEFAULT
    assert CONFIG_DEFAULT["ai_mode"] == "free" and CONFIG_DEFAULT["auto_models"] and CONFIG_DEFAULT["paid_models"] == []


def test_the_screens_stay_minimal():
    """The user's request (24 Dec 2026): a minimalist, precise app; a page is its title and its controls. No page
    subtitle; a tooltip or a fixed caption says what it must in 8 words at most (the explanations are in
    docs/HOW-IT-WORKS.md, 'Screen reference')."""
    import re
    src = (ROOT / "app.py").read_text(encoding="utf-8")

    def texts(node):  # the fixed words of a string, an f-string ('x' per value) or a choice between strings
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.JoinedStr):
            return ["".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)]
        if isinstance(node, ast.IfExp):
            return texts(node.body) + texts(node.orelse)
        if isinstance(node, ast.BoolOp):
            return [x for v in node.values for x in texts(v)]
        return []

    def words(s):  # an icon (:material/...:) and `code` are not words
        return re.findall(r"[^\W\d_][\w'’.-]*", re.sub(r":material/\w+:|`[^`]*`", "", s))

    long = []
    for n in ast.walk(ast.parse(src)):
        if not isinstance(n, ast.Call):
            continue
        name = getattr(n.func, "attr", getattr(n.func, "id", ""))
        if name == "shell":  # the title only
            assert len(n.args) == 1 and not n.keywords, ast.get_source_segment(src, n)
        for k in n.keywords:
            if k.arg == "help":
                long += [x for x in texts(k.value) if len(words(x)) > 8]
        if name == "caption" and n.args:
            long += [x for x in texts(n.args[0]) if len(words(x)) > 8]
    assert not long, long


def test_the_statistics_page_compares_two_stored_runs_and_deletes_them():
    """24 Dec 2026 (the user's request): every computation is stored; the page compares two runs (the latest and the
    previous one of its kind by default) with cards, insights computed without AI, skills, role families, new companies
    and websites; the history deletes the selected runs, or all of them after a confirmation."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    want = ("page_stats", "_stats_pickers", "_stats_history")
    fns = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name in want}
    page, pick, hist = (fns[k] for k in want)
    assert "market.runs(s)" in page and "market.insights(a, b, consecutive)" in page and "market.metrics(" in page
    assert "market.family_trend(same)" in page and "market.new_companies(" in page and "market.stopped_sites(" in page
    assert "market.default_pair(hist)" in pick and '"From"' in pick and '"To"' in pick and 'kind="manual"' in src
    assert 'selection_mode="multi-row"' in hist and "market.delete_runs(s, chosen)" in hist
    assert 'popover("Delete all"' in hist and "market.delete_all_runs(s)" in hist
    assert "stats_hist_n=n + 1" in hist  # a new table after a deletion: no selection left on other rows
    assert "help=" not in page + pick + hist  # titles and numbers, no explanations


def test_the_cvs_page_makes_and_lists_cvs_with_a_custom_tag():
    """The user's requests (25 Dec 2026): a tag of their own on the QR code and links (custom tag card; the New CV
    form removed at the user's request), the PDFs saved in a sub-folder of the CV folder, every version kept, each one viewed, downloaded or deleted
    in a list read from the disk; nothing changed on the other pages."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    page = fns["page_cvs"]
    assert "_custom_tag_card(s, ds, new[\"design\"], new[\"library\"], saved)" in page and "_tagged_list(s, saved" in page
    assert "saved = cvlib.custom_tags(new[\"library\"])" in page
    assert "make_tracked_cv" not in page and "New CV" not in page  # the New CV form is gone (user, 25 Dec 2026)
    assert "cvlib.make_custom_cvs(" in fns["_custom_tag_card"] and "TrackedCV.tag" in fns["_custom_tag_card"]
    for call in ("cvlib.delete_custom(", "cvlib.opened_label(", "download_button(", "cvlib.page_png(", "read_visits("):
        assert call in fns["_tagged_list"], call
    assert "tag=" not in fns["_make_tracked"] and "Tag" not in fns["_tracked_cv"]  # the offer's card is as it was


def test_the_applications_page_makes_cvs_with_a_tracking_id_and_fills_with_them():
    """The user's request (25 Dec 2026): on the Applications page, any CV made for one job offer with a unique ID
    ('company-a1b2c3') in its portfolio link and QR code, saved with the company and the job title in a CSV file at
    Generate; a visit's ID found back; the application filled with that CV attached. No accessory parts."""
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.FunctionDef)}
    page = fns["page_applications"]
    assert "_tracked_new_card(s, ds, design, lib)" in page and "_tracked_list_card(s, track_rows, lib)" in page
    new = fns["_tracked_new_card"]
    for call in ("jobtrack.new_tag(company, taken)", "cvlib.make_tracked_cv(", "jobtrack.job_key(tag)",
                 "tag=tag, root=jobtrack.folder(lib))", "jobtrack.write(lib,", "jobtrack.links(", "for d in sorted(ds",
                 '"Generate and fill"', "_start_fill(s, SimpleNamespace(uid=jobtrack.job_key(rec.tag)), web_link(url))",
                 'st.session_state.pop("tk_clear", False)'):
        assert call in new, call
    # the fill starts after the CV and its row are saved (the window attaches that CV)
    assert new.index("jobtrack.write(lib,") < new.index("_start_fill(")
    for gone in ("toggle(", "text_area(", "popover(", "_cv_ai(", "auto"):  # the user: nothing but what was asked
        assert gone not in new, gone
    lst = fns["_tracked_list_card"]
    for call in ("jobtrack.search(rows, q)", "download_button(", "_start_fill(s, SimpleNamespace(uid=key), target)",
                 "WINDOW.resume(key,", "(_apply_status)(key)"):
        assert call in lst, call
    assert "jobtrack.clear_cvs(lib)" in lst and "jobtrack.cvs_in(lib)" in lst  # 'Delete CVs': the folder emptied
    for gone in ("toggle(", "Application(", "delete_custom("):
        assert gone not in lst, gone
    # the offer of an ID is not among the results: the window still has its title, company and CV
    assert "_tracked_offer(s, uid)" in fns["_apply_job"] and "_tracked_offer(s, uid)" in fns["_prepare_letter"]
    assert "jobtrack.is_typed_key(uid)" in fns["_apply_cv"]
