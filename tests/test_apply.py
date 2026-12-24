"""'Open and fill the application': which field asks for what, what goes in it, and a real form filled in a browser. The
window never submits, never touches a file, a password or a consent box, and never replaces a value already there."""
import json

import pytest

from jobfinder.apply import (MAX_LINES, clamp_lines, field_kind, fill_page, form_message, form_values, has_form, pick_option,
                             split_name)

@pytest.fixture(autouse=True)
def _website_memory_in_tmp(tmp_path, monkeypatch):
    """Claude's answers and what the app learns on each website go to a temporary folder, never the user's data/."""
    from jobfinder import claude_forms
    monkeypatch.setattr(claude_forms, "FORMS_DIR", tmp_path / "forms")
    monkeypatch.setattr(claude_forms, "SHIPPED_DIR", tmp_path / "shipped")  # never the repository's own files


AP = {"civility": "M.", "first_name": "Jean", "last_name": "Dupont", "email": "jean.dupont@example.org", "phone": "0612345678",
      "address": "12 rue des Lilas\n75011 Paris", "country": "France", "linkedin": "https://linkedin.com/in/jd",
      "website": "https://github.com/jd", "degree": "Master", "school": "Sorbonne Université", "grad_year": "2024",
      "field_of_study": "Machine learning", "work_authorization": "yes", "nationality": "Française",
      "how_heard": "Site carrière de l'entreprise", "name": "Jean Dupont"}


def F(label="", **kw):
    return {"tag": "input", "type": "text", "label": label, **kw}


def test_fields_are_recognised_in_french_and_english():
    assert field_kind(F("Prénom *")) == "first_name" and field_kind(F("First name")) == "first_name"
    assert field_kind(F("Nom *")) == "last_name" and field_kind(F("Last Name")) == "last_name"
    assert field_kind(F("", name="lastName")) == "last_name" and field_kind(F("", autocomplete="given-name")) == "first_name"
    assert field_kind(F("Adresse e-mail")) == "email" and field_kind(F("Adresse")) == "address"
    assert field_kind(F("Téléphone portable")) == "phone" and field_kind(F("Code postal")) == "postal_code"
    assert field_kind(F("Ville")) == "city" and field_kind(F("Pays de résidence")) == "country"
    assert field_kind(F("Profil LinkedIn")) == "linkedin" and field_kind(F("GitHub / Portfolio")) == "website"
    assert field_kind(F("Diplôme le plus élevé")) == "degree" and field_kind(F("École / Université")) == "school"
    assert field_kind(F("Année d'obtention du diplôme")) == "grad_year"
    assert field_kind(F("Comment avez-vous connu notre entreprise ?")) == "how_heard"  # a question may name the company
    assert field_kind({"tag": "textarea", "type": "textarea", "label": "Lettre de motivation"}) == "cover_letter"
    assert field_kind({"tag": "textarea", "type": "textarea", "label": "Commentaires"}) is None  # a free box: left alone
    # someone else's details or a company's are never the user's
    # the user's own current company is theirs to give (Settings, 27 Nov 2026); someone else's referent never
    assert field_kind(F("Nom de l'entreprise actuelle")) == "current_company" and field_kind(F("Nom du référent")) is None
    assert field_kind(F("Nom d'utilisateur")) is None and field_kind(F("Indicatif pays")) == "phone_code"  # +33 (20 Nov 2026)


def test_yes_no_questions_and_lists_take_the_right_answer():
    q = {"tag": "input", "type": "radio", "label": "Oui", "group": "Êtes-vous autorisé(e) à travailler en France ? Oui Non"}
    assert field_kind(q) == "work_authorization"
    assert field_kind({**q, "group": "Aurez-vous besoin d'un parrainage de visa ?"}) == "sponsorship"
    assert pick_option(["Choisir", "Oui", "Non"], "work_authorization", "yes") == 1
    assert pick_option(["Choisir", "Oui", "Non"], "sponsorship", "no") == 2
    assert pick_option(["--", "Madame", "Monsieur"], "civility", "M.") == 2 and pick_option(["Mme", "M."], "civility", "Mme") == 0
    assert pick_option(["Select", "LinkedIn", "Site carrière de l'entreprise", "Autre"], "how_heard", "Site carrière") == 2
    assert pick_option(["--", "Company website", "Indeed"], "how_heard", "Site carrière de l'entreprise") == 1
    # Artefact on Greenhouse (18 Dec 2026): the company's name before 'Website'; a list without it: its 'Others'
    art = ["", "Artefact's Website", "LinkedIn", "Campus events", "Welcome to The Jungle", "Job Teaser", "Friends", "Others"]
    assert pick_option(art, "how_heard", "Site carrière de l'entreprise") == 1
    assert pick_option(["", "LinkedIn", "Indeed", "Others"], "how_heard", "Site carrière de l'entreprise") == 3
    assert pick_option(["", "LinkedIn", "Indeed's website", "Other"], "how_heard", "Site carrière de l'entreprise") == 3
    assert pick_option(["--", "France", "Belgique"], "country", "France") == 1
    assert pick_option(["--", "Master 1", "Master 2"], "degree", "Master") is None  # ambiguous: left to the user


def test_the_details():
    v = form_values(AP)
    assert (v["first_name"], v["last_name"], v["full_name"]) == ("Jean", "Dupont", "Jean Dupont")
    assert (v["address"], v["postal_code"], v["city"]) == ("12 rue des Lilas", "75011", "Paris")
    assert (v["work_authorization"], v["sponsorship"]) == ("yes", "no")
    assert form_values({"name": "Marie-Anne de La Tour"})["last_name"] == "de La Tour" and split_name("") == ("", "")
    assert form_values({**AP, "work_authorization": ""})["work_authorization"] == ""  # not said: left to the user


FORM = """<html><body><form>
<label for=c>Civilité</label><select id=c><option>Choisir</option><option>Mme</option><option>M.</option></select>
<label for=fn>Prénom *</label><input id=fn>
<label for=ln>Nom *</label><input id=ln>
<label>Adresse e-mail <input type=email name=email></label>
<input name=phone placeholder="Téléphone">
<label for=pw>Mot de passe</label><input id=pw type=password>
<label for=cv>CV</label><input id=cv type=file>
<label for=city>Ville</label><input id=city value="Lyon">
<fieldset><legend>Êtes-vous autorisé(e) à travailler en France ?</legend>
  <label><input type=radio name=auth value=1>Oui</label><label><input type=radio name=auth value=0>Non</label></fieldset>
<label for=src>Comment avez-vous connu cette offre ?</label>
<select id=src><option>--</option><option>LinkedIn</option><option>Site carrière de l'entreprise</option></select>
<label for=lm>Lettre de motivation</label><textarea id=lm></textarea>
<label><input type=checkbox id=rgpd> J'accepte les conditions</label>
<button type=submit>Envoyer</button></form></body></html>"""


def test_a_real_form_is_filled_but_never_submitted():
    pw_api = pytest.importorskip("playwright.sync_api")
    with pw_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as e:  # no browser installed on this machine
            pytest.skip(str(e))
        page = br.new_page()
        page.set_content(FORM)
        assert has_form(page)
        done = fill_page(page, form_values(AP), "Madame, Monsieur,\n\nMa lettre.")
        get = lambda sel: page.eval_on_selector(sel, "e => e.value")  # noqa: E731
        assert (get("#fn"), get("#ln"), get("[name=email]"), get("[name=phone]")) == ("Jean", "Dupont", AP["email"], AP["phone"])
        assert page.eval_on_selector("#c", "e => e.options[e.selectedIndex].text") == "M."
        assert page.eval_on_selector("#src", "e => e.options[e.selectedIndex].text") == "Site carrière de l'entreprise"
        assert page.is_checked("input[name=auth][value='1']") and get("#lm").startswith("Madame, Monsieur,")
        assert get("#city") == "Lyon"  # already filled: never replaced
        assert get("#pw") == "" and not page.is_checked("#rgpd")  # no password, no consent ticked
        assert page.eval_on_selector("#cv", "e => e.files.length") == 0  # the CV is the user's to attach
        assert "cover_letter" in done and "work_authorization" in done
        br.close()


def test_the_message_pasted_in_the_form_is_five_lines_at_most():
    """The user's rule: the cover-letter text pasted into a form is 5 lines at most (greeting, 3 sentences, signature),
    whatever the AI writes; each line stays readable."""
    t = form_message(AP, ["Votre poste d'ingénieur IA correspond à mon parcours en vision par ordinateur.",
                          "J'ai conçu des modèles de détection en PyTorch pendant deux ans.",
                          "Je suis disponible pour un entretien dès cette semaine."])
    lines = t.splitlines()
    assert len(lines) == 5 and lines[0] == "Madame, Monsieur," and lines[-1] == "Cordialement, Jean Dupont"
    long = form_message(AP, ["mot " * 200, "deux", "trois", "quatre", "cinq"])  # the AI wrote too much: still 5 lines
    assert len(long.splitlines()) == MAX_LINES and all(len(x) <= 220 for x in long.splitlines())
    assert long.splitlines()[1].endswith("…")
    assert len(clamp_lines("a\nb\n\nc\nd\ne\nf\ng").splitlines()) == MAX_LINES



# --------------------------------------------------------------------------- accounts
def test_each_website_gets_its_own_strong_password_kept_on_this_computer_only(tmp_path):
    import os
    import stat
    from jobfinder.apply import account, load_accounts, new_password, set_account, site_of
    pw = {new_password() for _ in range(200)}
    assert len(pw) == 200  # never the same twice
    for p in pw:
        assert len(p) == 16 and any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p)
        assert sum(c in "!#%*-_@" for c in p) >= 2 and sum(c.isdigit() for c in p) >= 2  # Sorbonne Université's rule
    path = tmp_path / "accounts.json"
    assert account("sanofi.wd3.myworkdayjobs.com", "me@example.org", path=path) is None  # none yet, none made
    a = account("sanofi.wd3.myworkdayjobs.com", "me@example.org", create=True, path=path)
    b = account("careers.ey.com", "me@example.org", create=True, path=path)
    assert a["password"] != b["password"] and a["state"] == "creating"
    assert account("sanofi.wd3.myworkdayjobs.com", "other@example.org", create=True, path=path) == a  # reused, never remade
    set_account("sanofi.wd3.myworkdayjobs.com", path, state="created")
    assert load_accounts(path)["sanofi.wd3.myworkdayjobs.com"]["state"] == "created"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600  # this computer's user only
    assert site_of("https://www.Talan.com/jobs/1") == "talan.com"
    from jobfinder.apply import account_site
    # many companies share SuccessFactors' hosts, each with its own accounts
    assert account_site("https://career5.successfactors.eu/career?company=Atos&career_job_req_id=1") == \
        "career5.successfactors.eu/atos" != account_site("https://career5.successfactors.eu/careers?company=allianz")
    assert account_site("https://sanofi.wd3.myworkdayjobs.com/fr-FR/SanofiCareers/login") == "sanofi.wd3.myworkdayjobs.com"


def test_an_institution_s_other_websites_never_use_its_account(tmp_path):
    """27 Nov 2026: GdR IASIS ('gdr-iasis.cnrs.fr', a research group's website) linked its members' intranet; the app took
    the CNRS jobs account ('emploi.cnrs.fr', same domain) for it, was refused, marked that account 'wrong password' and
    opened the intranet's 'forgotten password'. One domain shares an account only between its own sign-in and career
    addresses; the name of the domain itself is never the word two addresses share."""
    from jobfinder.apply import _account_key, account, load_accounts, set_account
    d = {"emploi.cnrs.fr": {}, "ibm.com": {}, "jobs.inria.fr": {}, "talentsoft.akka-technologies.com": {},
         "jobs.sorbonne-universite.fr": {}}
    for lab in ("gdr-iasis.cnrs.fr", "liris.cnrs.fr", "team-scool.inria.fr", "isir.sorbonne-universite.fr"):
        assert _account_key(lab, d) is None, lab
    assert _account_key("cnrs.fr", d) == "emploi.cnrs.fr" and _account_key("recrutement.inria.fr", d) == "jobs.inria.fr"
    assert _account_key("login.ibm.com", d) == "ibm.com" and _account_key("careers.ibm.com", d) == "ibm.com"
    assert _account_key("3ds.com", {"talentacquisition.3ds.com": {}}) == "talentacquisition.3ds.com"  # (its career address)
    assert _account_key("akka-cand.talent-soft.com", d) == "talentsoft.akka-technologies.com"  # (two domains: their words)
    path = tmp_path / "accounts.json"
    account("emploi.cnrs.fr", "me@example.org", create=True, path=path)
    set_account("emploi.cnrs.fr", path, state="created")
    assert account("gdr-iasis.cnrs.fr", "me@example.org", path=path) is None
    set_account("gdr-iasis.cnrs.fr", path, state="wrong_password")  # (a refusal there)
    assert load_accounts(path)["emploi.cnrs.fr"]["state"] == "created"  # the CNRS account untouched
    # and its 'Accès à l'intranet GdR IASIS' is never pressed as the offer's 'apply' (an AI reading chose it)
    from jobfinder.apply import _NOT_APPLY
    for t in ("Accès à l'intranet GdR IASIS", "Espace membres", "Members area", "Extranet"):
        assert _NOT_APPLY.search(t), t
    for t in ("Postuler à cette offre", "Apply for this job", "Je postule", "Candidater"):
        assert not _NOT_APPLY.search(t), t


# --------------------------------------------------------------------------- what kind of page
def _f(label, type_="text", **kw):
    return {"tag": "input", "type": type_, "label": label, "name": "", "elid": "", "placeholder": "", "aria": "", "near": "",
            "value": "", "checked": False, **kw}


def _b(text, tag="button", type_="submit"):
    return {"id": "x", "tag": tag, "text": text, "type": type_}


def test_the_kind_of_page_is_recognised():
    from jobfinder.apply import code_fields, page_kind
    sign_in = {"fields": [_f("Adresse e-mail"), _f("Mot de passe", "password")],
               "buttons": [_b("Se connecter"), _b("Créer un compte", "a", "")], "captcha": False, "title": ""}
    assert page_kind(sign_in) == "sign_in"  # a 'create an account' LINK does not make it a sign-up page
    sign_up = {"fields": [_f("Prénom"), _f("Nom"), _f("E-mail"), _f("Mot de passe", "password"),
                          _f("Confirmez le mot de passe", "password")], "buttons": [_b("Créer mon compte")], "captcha": False,
               "title": ""}
    assert page_kind(sign_up) == "sign_up"
    code = {"fields": [_f("Code de vérification")], "buttons": [_b("Valider")], "captcha": False, "title": ""}
    assert page_kind(code) == "email_code"
    form = {"fields": [_f("Prénom"), _f("Nom"), _f("E-mail"), _f("Code postal")], "buttons": [_b("Envoyer")], "captcha": False,
            "title": ""}
    assert page_kind(form) == "application_form" and not code_fields(form["fields"])  # a postal code is no email code
    # one password field among many details: an application form (its password stays the user's), not a sign-in
    assert page_kind({**form, "fields": form["fields"] + [_f("Mot de passe", "password")]}) == "application_form"
    offer = {"fields": [], "buttons": [_b("Postuler", "a", "")], "captcha": False, "title": ""}
    assert page_kind(offer) == "offer_page"
    assert page_kind({"fields": [_f("Rechercher")], "buttons": [_b("OK")], "captcha": False, "title": ""}) == "other"


# --------------------------------------------------------------------------- a small website, end to end
LOGIN = """<html><body><h1>Espace candidat</h1><form action="form.html" method="get">
<label for=e>Adresse e-mail</label><input id=e name=email type=email>
<label for=p>Mot de passe</label><input id=p name=pw type=password>
<button type=submit>Se connecter</button></form>
<a href="signup.html">Créer un compte</a></body></html>"""
SIGNUP = """<html><body><h1>Créer votre compte</h1><form action="code.html" method="get">
<label for=fn>Prénom</label><input id=fn name=fn><label for=ln>Nom</label><input id=ln name=ln>
<label for=em>E-mail</label><input id=em name=em type=email>
<label for=p1>Mot de passe</label><input id=p1 name=p1 type=password>
<label for=p2>Confirmez le mot de passe</label><input id=p2 name=p2 type=password>
<label><input type=checkbox id=t name=t required> J'accepte les conditions générales d'utilisation</label>
<label><input type=checkbox id=nl name=nl> Recevoir la newsletter et les offres partenaires</label>
CAPTCHA<button type=submit>Créer mon compte</button></form></body></html>"""
CODE = """<html><body><h1>Vérifiez votre e-mail</h1><form action="form.html" method="get">
<label for=c>Code de vérification</label><input id=c name=c><button type=submit>Valider</button></form></body></html>"""
OFFER = '<html><body><h1>Ingénieur IA</h1><p>Missions...</p><a href="login.html">Postuler</a></body></html>'


REFUSING_LOGIN = """<html><body><h1>Espace candidat</h1><div class=error id=err></div><form onsubmit="document.getElementById(
'err').innerText = 'Identifiant ou mot de passe incorrect'; return false;"><label for=e>Adresse e-mail</label><input id=e name=email
type=email><label for=p>Mot de passe</label><input id=p name=pw type=password><button type=submit>Se connecter</button></form>
<a href="signup.html">Créer un compte</a></body></html>"""


def test_a_button_the_rules_refuse_is_never_pressed_even_when_an_ai_reading_chooses_it(tmp_path, window, monkeypatch):
    """Coexya (26 Nov 2026): the CV read, its form not shown yet, an AI reading of the offer page chose 'Créer une alerte'
    as the way to apply, and the app pressed it. An AI's (or a remembered) choice now passes the rules' 'never an
    application' list too: a job alert, a share, LinkedIn, a spontaneous application."""
    import json
    from jobfinder import claude_forms as cf
    (tmp_path / "offer.html").write_text('<html><body><h1>Développeur SIG</h1><p>Nos missions…</p>'
                                         '<button onclick="location.href=\'alert.html\'">Créer une alerte</button></body></html>',
                                         encoding="utf-8")
    (tmp_path / "alert.html").write_text("<html><body><h1>Alerte créée</h1></body></html>", encoding="utf-8")

    class Block:
        type = "text"

        def __init__(self, t):
            self.text = t

    class Client:
        def __init__(self, api_key):
            self.beta = self
            self.messages = self

        def create(self, **kw):
            text = kw["messages"][0]["content"]
            key = next(line.split("key=")[1].split(" text=")[0].strip("'\"") for line in text.splitlines()
                       if "Créer une alerte" in line)
            r = type("R", (), {})()
            r.stop_reason, r.content = "end_turn", [Block(json.dumps({"page_kind": "offer_page", "fields": [],
                                                                       "button": key, "button_role": "apply"}))]
            return r
    monkeypatch.setattr(cf.anthropic, "Anthropic", Client)
    window.open("a1", (tmp_path / "offer.html").as_uri(), _job(ai_key="sk-ant-test"))
    st = _wait(window, "a1")
    assert not any("alerte" in x.lower() for x in st["steps"]) and "alert.html" not in (st.get("final") or ""), st
    assert st["state"] == "no_form", st  # nothing pressed: never 'the app pressed Apply and the application did not open'


def _site(tmp_path, captcha=False, stuck=False):
    (tmp_path / "offer.html").write_text(OFFER, encoding="utf-8")
    login = LOGIN.replace("type=submit>Se connecter", "type=button>Se connecter") if stuck else LOGIN
    (tmp_path / "login.html").write_text(login, encoding="utf-8")
    (tmp_path / "signup.html").write_text(SIGNUP.replace(
        # a widget on screen, as reCAPTCHA draws it (304 x 78)
        "CAPTCHA", '<div class="g-recaptcha" data-sitekey="x" style="width:304px;height:78px"></div>' if captcha else ""),
        encoding="utf-8")
    (tmp_path / "code.html").write_text(CODE, encoding="utf-8")
    (tmp_path / "form.html").write_text(FORM, encoding="utf-8")
    return (tmp_path / "offer.html").as_uri()


def _wait(w, uid, busy=("queued", "opening", "working"), timeout=60):
    import time
    end = time.time() + timeout
    while time.time() < end and w.status.get(uid, {}).get("state") in busy:
        time.sleep(0.2)
    st = w.status[uid]
    if st["state"] == "error" and "Executable doesn't exist" in st["message"]:
        pytest.skip("no browser installed")
    return st


def _job(**kw):
    return {"values": form_values(AP), "letter": "Madame, Monsieur,\nMa lettre.", "email": AP["email"], "allow_terms": False,
            "ai_key": "", "code": "", **kw}


@pytest.fixture
def window(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from jobfinder.apply import ApplyWindow
    w = ApplyWindow(tmp_path / "profile", headless=True, accounts_path=tmp_path / "accounts.json")
    yield w
    w.close()  # its browser closed: the next tests never pile up browsers


def test_an_account_is_created_once_then_used_for_the_next_applications(tmp_path, window):
    """Offer -> 'Postuler' -> sign-in page (no account yet) -> 'Créer un compte' -> account form filled with a password
    made for this website (terms ticked: allowed; newsletter never) -> email code given by the user -> application form
    filled. The next application on the same website signs in with that account."""
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    window.open("o1", url, _job(allow_terms=True))
    st = _wait(window, "o1")
    assert st["state"] == "needs_code", st
    acct = next(iter(load_accounts(tmp_path / "accounts.json").values()))
    assert acct["email"] == AP["email"] and acct["state"] == "waiting_code" and len(acct["password"]) == 16
    assert any("creating the account" in x for x in st["steps"])
    window.resume("o1", _job(allow_terms=True, code="123456"))
    st = _wait(window, "o1")
    assert st["state"] == "filled" and {"first_name", "email", "cover_letter"} <= set(st["filled"]), st
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "created"
    # the next offer on the same website: signed in with the account, never a second one
    window.open("o2", url, _job(allow_terms=True))
    st = _wait(window, "o2")
    assert st["state"] == "filled", st
    assert any("signing in with the account" in x for x in st["steps"])
    assert len(load_accounts(tmp_path / "accounts.json")) == 1


def test_terms_and_captchas_are_left_to_the_user(tmp_path, window):
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    window.open("t1", url, _job(allow_terms=False))  # the user did not allow the app to accept terms
    st = _wait(window, "t1")
    assert st["state"] == "needs_user" and "terms" in st["message"], st
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "creating"  # not created yet

    cap = tmp_path / "cap"
    cap.mkdir()
    url2 = _site(cap, captcha=True)
    window.open("t2", url2, _job(allow_terms=True))
    st = _wait(window, "t2")
    assert st["state"] == "needs_user" and "captcha" in st["message"], st  # the app never solves a captcha


def test_a_page_that_does_not_move_on_stops_instead_of_looping(tmp_path, window):
    from jobfinder.apply import account, set_account, site_of
    url = _site(tmp_path, stuck=True)  # its sign-in button sends nothing
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")  # an account exists on it
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("s1", url, _job())
    st = _wait(window, "s1")
    assert st["state"] == "needs_user" and "does not move on" in st["message"], st


def test_a_dry_run_never_signs_in_nor_creates_an_account(tmp_path, window):
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    window.open("d1", url, _job(dry_run=True))
    st = _wait(window, "d1")
    assert st["state"] == "dry_run" and st["wall"] == "sign_in", st
    assert load_accounts(tmp_path / "accounts.json") == {}


# --------------------------------------------------------------------------- Claude reads the pages the rules do not know
def test_claude_gets_the_page_structure_only_and_reads_each_page_once(tmp_path, monkeypatch):
    import json
    from jobfinder import claude_forms as cf
    monkeypatch.setattr(cf, "FORMS_DIR", tmp_path / "forms")
    fields = [_f("Votre petit nom", value="Jean", name="nick", elid="nick"), _f("Mot de passe", "password", value="•")]
    buttons = [_b("Étape suivante")]
    text = cf.describe("Candidature", fields, buttons)
    assert "Jean" not in text and "Votre petit nom" in text and "Étape suivante" in text  # structure, never a value
    assert cf.plan_page("", "x.fr", "u", "t", fields, buttons) == (None, "no Anthropic key")
    calls = []

    class Block:
        type = "text"

        def __init__(self, t):
            self.text = t

    class Resp:
        stop_reason = "end_turn"

        def __init__(self, t):
            self.content = [Block(t)]

    answer = {"page_kind": "application_form", "button": cf.button_key(buttons[0]), "button_role": "continue",
              "fields": [{"key": cf.field_key(fields[0]), "role": "first_name"}, {"key": "invented", "role": "email"}]}

    class Client:
        def __init__(self, api_key):
            self.beta = self
            self.messages = self

        def create(self, **kw):
            calls.append(kw)
            return Resp(json.dumps(answer))
    monkeypatch.setattr(cf.anthropic, "Anthropic", Client)
    plan, how = cf.plan_page("sk-ant-test", "x.fr", "https://x.fr/apply", "Candidature", fields, buttons)
    assert how == "Claude" and plan.page_kind == "application_form"
    assert [(x.key, x.role) for x in plan.fields] == [(cf.field_key(fields[0]), "first_name")]  # an invented key: dropped
    kw = calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
    assert kw["output_config"]["format"]["type"] == "json_schema" and "Jean" not in json.dumps(kw)
    plan2, how2 = cf.plan_page("sk-ant-test", "x.fr", "https://x.fr/apply", "Candidature", fields, buttons)
    assert how2 == "saved" and len(calls) == 1  # the same page later: the saved answer, no second call
    assert (tmp_path / "forms" / "x.fr.json").exists()

    class Refusing(Client):
        def create(self, **kw):
            r = Resp("")
            r.stop_reason = "refusal"
            return r
    monkeypatch.setattr(cf.anthropic, "Anthropic", Refusing)
    assert cf.plan_page("sk-ant-test", "y.fr", "u", "t", fields, buttons) == (None, "declined")


def test_a_field_only_claude_recognised_is_filled_with_the_right_detail(tmp_path):
    pw_api = pytest.importorskip("playwright.sync_api")
    from jobfinder import claude_forms as cf
    from jobfinder.apply import fill_page
    page_html = ('<html><body><label for=n>Votre petit nom</label><input id=n name=nick>'
                 '<label for=e>E-mail</label><input id=e type=email></body></html>')
    with pw_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as e:
            pytest.skip(str(e))
        page = br.new_page()
        page.set_content(page_html)
        key = cf.field_key({"tag": "input", "type": "input", "name": "nick", "elid": "n", "label": "Votre petit nom"})
        done = []
        for fr in page.frames:
            from jobfinder.apply import fill_frame
            done += fill_frame(fr, form_values(AP), "", None, {key: "first_name"})
        assert page.eval_on_selector("#n", "e => e.value") == "Jean" and "first_name" in done
        assert fill_page is not None
        br.close()



def test_each_website_s_specifics_are_saved_and_used_at_the_next_visit(tmp_path, window, monkeypatch):
    """An offer page whose 'apply' button says 'Je veux ce poste' (no rule knows it): Claude reads it once; the app saves
    the button that worked, the route and the details of the fields Claude named. At the next visit Claude is not asked
    again: the saved button is pressed. No password is ever saved there."""
    import json
    from jobfinder import claude_forms as cf
    (tmp_path / "offer.html").write_text('<html><body><h1>Ingénieur IA</h1><button onclick="location.href=\'form.html\'">'
                                         'Je veux ce poste</button></body></html>', encoding="utf-8")
    (tmp_path / "form.html").write_text(FORM, encoding="utf-8")
    url = (tmp_path / "offer.html").as_uri()
    calls = []

    class Block:
        type = "text"

        def __init__(self, t):
            self.text = t

    class Client:
        def __init__(self, api_key):
            self.beta = self
            self.messages = self

        def create(self, **kw):
            calls.append(kw)
            text = kw["messages"][0]["content"]
            key = next(line.split("key=")[1].split(" text=")[0].strip("'\"") for line in text.splitlines()
                       if "Je veux ce poste" in line)
            r = type("R", (), {})()
            r.stop_reason, r.content = "end_turn", [Block(json.dumps({"page_kind": "offer_page", "fields": [],
                                                                       "button": key, "button_role": "apply"}))]
            return r
    monkeypatch.setattr(cf.anthropic, "Anthropic", Client)
    window.open("m1", url, _job(ai_key="sk-ant-test"))
    st = _wait(window, "m1")
    assert st["state"] == "filled" and len(calls) == 1, st
    from jobfinder.apply import site_of
    memory = cf.learned(site_of(url))
    # the 'apply' buttons pressed in turn on this website (one here), the route, never a password
    assert memory["buttons"]["apply"] == ["Je veux ce poste"] and memory["route"] == ["offer_page", "application_form"]
    assert "password" not in memory.get("fields", {}).values() and memory["visits"] == 1

    class Down(Client):
        def create(self, **kw):
            raise AssertionError("Claude must not be asked again")
    monkeypatch.setattr(cf.anthropic, "Anthropic", Down)
    window.open("m2", url, _job(ai_key="sk-ant-test"))
    st = _wait(window, "m2")
    assert st["state"] == "filled" and st.get("route") == "offer_page → application_form", st


# --------------------------------------------------------------------------- the 'apply' button, and pages of real websites
def test_the_apply_button_is_the_surest_one_and_never_the_one_that_sends_a_form():
    from jobfinder.apply import apply_rank
    rank = lambda text, **kw: apply_rank({"tag": "button", "text": text, "type": "", **kw})  # noqa: E731
    assert rank("Apply Manually") == 0 and rank("Postuler manuellement") == 0  # Workday's choice, before anything else
    assert rank("Postuler") == rank("JE POSTULE") == rank("Postuler à l'offre") == rank("Apply for this job") == 1
    assert rank("send Postuler") == 2  # an icon's name before the word
    assert rank("Façonne ta place !", tag="a", href="/jobs/1-ia/applications/new") == 3  # the link says where it goes
    assert rank("I'm interested") == 4  # a talent community on some websites: last
    for text in ("Submit application", "Envoyer ma candidature", "Apply with LinkedIn", "Comment postuler", "Search & Apply",
                 "Apply now Help", "Candidature spontanée", "Apply Now Médecin du travail - CDI", "Créer une alerte"):
        assert rank(text) is None, text
    # the button that sends an application form is never pressed, whatever it says
    assert rank("Postuler", submits=True, formFields=3) is None and rank("Postuler", submits=True, formFile=True) is None
    assert rank("Postuler", submits=True, formFields=0) == 1  # a form of its own (no fields): it only opens the next page
    assert rank("S'inscrire et postuler à cette offre", tag="a") == 1  # Chronopost
    # LURPA (a lab page, 26 Nov 2026): its only way to apply; found by an AI reading on 22 Nov, not on 26 Nov
    assert rank("PROPOSER SA CANDIDATURE OU DEMANDER DES RENSEIGNEMENTS", tag="a", href="/fr/contacter") == 1
    assert rank("Proposer une candidature spontanée", tag="a") is None
    # the platform's own mark in the code, whatever the words (Teamtailor: 'Join your next adventure', 'Façonne ta place !')
    assert rank("Join your next adventure", hint="click->careersite--jobs--form-overlay#showFormOverlay ") == 2
    assert rank("Partager la page", hint="click->common--dropdown#toggle trigger-dropdown-2") is None
    assert rank("Jetzt bewerben »") == 1 and rank("Postuler par mail", tag="a", href="mailto:rh@x.fr") is None
    assert rank("Skip to main content", tag="a", href="") is None  # a link within the page ('/apply/…#main') is no step


def test_answers_written_in_words_and_questions_the_app_knows_since_27_nov():
    """26 Nov 2026 fill check, required fields left empty: 'Right away', 'I have a permit to work in France', 'bac +4/5'
    (a Master), 'Phone Device Type' (Workday: Mobile), 'Where did you hear about…', 'À partir de quelle date êtes-vous
    disponible ?', 'Legal Name', 'Highest Diploma/qualification'; 'Which country are you based in?' is no yes/no question."""
    from jobfinder.apply import pick_option
    v = form_values({**AP, "availability": "immediately", "work_authorization": "yes", "degree": "Master"})
    pick = lambda opts, kind: (lambda i: opts[i - 1] if i else None)(pick_option([""] + opts, kind, v.get(kind, "")))  # noqa: E731
    assert pick(["Right away", "In less than 3 months", "In more than 3 months"], "availability") == "Right away"
    assert pick(["I have an EEUU nationality", "I have a permit to work in France", "I would need to request authorization"],
                "work_authorization") == "I have a permit to work in France"
    assert pick(["I do not have a permit to work in France", "I would need a work permit"], "work_authorization") is None
    assert pick(["< bac", "bac", "bac +2/3", "bac +4/5", "autres"], "degree") == "bac +4/5"
    assert pick(["Landline", "Mobile"], "phone_type") == "Mobile"
    assert pick(["1 mois", "Aucun", "3 mois"], "availability") == "Aucun"  # a notice period: none, available now
    # 'Comment avez-vous connu WeScale ?' (27 Nov 2026) without the company's website in its list: its 'Autre', never a guess
    assert pick(["LinkedIn", "Welcome to the Jungle", "Cooptation", "Autre"], "how_heard") == "Autre"
    assert pick(["LinkedIn", "Le site WeScale", "Autre"], "how_heard") == "Le site WeScale"
    assert pick(["LinkedIn", "Indeed"], "how_heard") is None
    kinds = {"Where did you hear about Pennylane?": "how_heard", "À partir de quelle date êtes-vous disponible ?": "availability",
             "Quand serais-tu disponible pour commencer ?": "availability", "Legal Name": "full_name",
             "Highest Diploma/qualification": "degree", "Which country are you currently based in?": "country",
             "Where are you currently located?": "city", "Phone Device Type*": "phone_type", "Phone number*": "phone",
             "Are you based in Paris?": "relocation", "In what cities are you available to work?*": "city",
             "When is your graduate date?": "grad_year", "Quelles sont vos attentes salariales ?": "salary"}
    for label, kind in kinds.items():
        assert field_kind(F(label)) == kind, (label, field_kind(F(label)))
    # 'Quelles sont vos motivations pour rejoindre Pennylane ?' (27 Nov 2026): the letter, in its text box
    assert field_kind({"tag": "textarea", "label": "Quelles sont vos motivations pour rejoindre Pennylane ?"}) == "cover_letter"
    # a Yes / No question naming an employer is still the user's question (Lever, 360learning): never 'someone else's field'
    lever = "Will you now or in the future require employer sponsorship or immigration support to work in this country? ✱ Yes No"
    assert field_kind({"tag": "input", "type": "radio", "label": "Yes", "name": "cards[a][field1]", "group": lever}) == "sponsorship"


BANK = {**AP, "french_level": "native", "nationality": "Française", "onsite": "yes", "eeo": "decline", "full_time": "yes",
        "years_experience": "1", "english_level": "C2"}


def test_the_questions_forms_ask_again_and_again_are_read_and_answered_from_settings():
    """27 Nov 2026: the custom questions of 319 offers' forms (Greenhouse, Lever, Ashby, Workable) were collected; the
    recurring ones the app did not know get the user's answers from Settings. Never an arbitration agreement nor a
    question about using AI; years of experience only in general; an office in another city left to the user."""
    from jobfinder.apply import _office_elsewhere, pick_option
    kinds = {"What is your French level?": "french", "Do you speak French fluently ?": "french",
             "Are you a national of a Member State of the European Union, the European Economic Area, or Switzerland?": "eu_national",
             "Combien d'années d'expérience professionnelle as-tu dans un poste similaire ?": "years_experience",
             "How many years of experience do you have?": "years_experience", "Are you seeking a full-time role?": "full_time",
             "We are in office 5 days a week. Does this work for you?": "onsite", "Current company": "current_company",
             "Have you ever interviewed at Anthropic before?": "applied_before", "VeteranStatus": "eeo", "Race": "eeo",
             "Have you or a Close Family Member been a Public Official in the last 5 years?": "public_official",
             "Do you require any reasonable accommodations or adjustments for the interview process?": "accommodation",
             "Please read the arbitration agreement below": "never",
             "Have you answered all required questions yourself, without using AI-generated responses?": "never",
             "Please can you tell us how you found us?": "how_heard",
             "When is the earliest you would want to start working with us?": "availability",
             "Do you currently hold a valid work permit for France?": "work_authorization",
             "Do you have any of the below qualifications?": "degree"}
    for label, kind in kinds.items():
        assert field_kind(F(label)) == kind, (label, field_kind(F(label)))
    for label in ("How many years of experience do you have with C#?", "How many years of relevant HR experience do you have?",
                  "Are you a French citizen?"):
        assert field_kind(F(label)) not in ("years_experience", "french"), label
    v = form_values(BANK)
    pick = lambda opts, kind: (lambda i: opts[i - 1] if i else None)(pick_option([""] + opts, kind, v.get(kind, "")))  # noqa: E731
    assert pick(["A1 (Beginner)", "B2", "C1 (Advanced)", "C2 (Native)"], "french") == "C2 (Native)"
    assert pick(["Yes", "No"], "french") == "Yes"
    assert pick(["Native", "Fluent", "Intermediate"], "english") == "Fluent"  # a C2 never claims 'Native'
    assert pick(["Yes - Oui", "No - Non"], "eu_national") == "Yes - Oui"
    assert pick(["0-2", "3-5", "6-10", "10+"], "years_experience") == "0-2"
    assert pick(["Moins de 2 ans", "2 à 5 ans", "Plus de 5 ans"], "years_experience") == "Moins de 2 ans"
    assert pick(["I identify as one or more of the classifications of a protected veteran", "I am not a protected veteran",
                 "I don't wish to answer"], "eeo") == "I don't wish to answer"
    assert pick(["I'm looking for a 100% remote position", "I'm looking for an onsite role with 2 days remote"], "onsite") == \
        "I'm looking for an onsite role with 2 days remote"
    assert pick(["Allemande", "Française", "Italienne"], "nationality") == "Française"
    # 'Q 3/3 : Quel type de contrat recherchez vous ?' (Parrot): a permanent job for a user looking for one
    assert field_kind(F("Q 3/3 : Quel type de contrat recherchez vous ?")) == "contract_type"
    assert pick(["Stage", "CDD", "CDI", "Alternance"], "contract_type") == "CDI"
    assert pick(["Internship", "Fixed-term", "Permanent full-time"], "contract_type") == "Permanent full-time"
    assert _office_elsewhere("Are you able to commute into our NYC office a minimum of 2 days per week?", "Paris")
    assert _office_elsewhere("Are you willing to work on-site from our office at São Paulo?", "Paris")
    assert not _office_elsewhere("Are you able to come in Paris or Bordeaux offices 4 days per week?", "Paris")
    assert not _office_elsewhere("We are in office 5 days a week. Does this work for you?", "Paris")
    assert not _office_elsewhere("This role is based in our Paris or our Lisbon office. Are you able to work from one?", "Paris")
    assert field_kind({"type": "radio", "tag": "input", "label": "Mr.", "group": "Civility *", "name": "civ"}) == "civility"
    assert v["applied_before"] == v["public_official"] == v["accommodation"] == ""  # not said: the user's
    assert form_values(AP)["french"] == form_values(AP)["eeo"] == ""  # a new user: nothing said for them


def test_recurring_questions_are_filled_in_a_form_as_whole_groups(tmp_path):
    """Radios and boxes read as a group (a level list from C2 down to A1 once ended on the lowest level read one radio at a
    time); an office in another city and the AI and arbitration questions left to the user."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    radios = lambda name, q, opts: f"<fieldset><legend>{q}</legend>" + "".join(  # noqa: E731
        f'<label><input type=radio name={name} value="{o}" required> {o}</label>' for o in opts) + "</fieldset>"
    (tmp_path / "offer.html").write_text(f"""<html><head><meta charset="utf-8"></head><body><h1>Apply</h1>
<form onsubmit="return false;"><label for=fn>First name*</label><input id=fn required>
<label for=em>Email*</label><input id=em type=email required>
{radios("fr", "What is your French level? *", ["C2 (Native)", "C1 (Advanced)", "B2 (Upper intermediate)", "A1 (Beginner)"])}
{radios("eu", "Are you a national of a Member State of the European Union? *", ["Yes", "No"])}
{radios("off", "We are in office 4 days a week. Does this work for you? *", ["Yes", "No"])}
{radios("nyc", "Are you able to commute into our NYC office 3 days per week? *", ["Yes", "No"])}
{radios("ai", "Have you answered all required questions yourself, without using AI-generated responses? *", ["Yes", "No"])}
<fieldset><legend>Combien d'années d'expérience professionnelle as-tu dans un poste similaire ? *</legend>
<label><input type=checkbox name=xp value=a> 0-2</label><label><input type=checkbox name=xp value=b> 3-5</label>
<label><input type=checkbox name=xp value=c> 5+</label></fieldset>
<label for=vet>Veteran Status</label><select id=vet><option value="">Select...</option><option>I am a protected veteran</option>
<option>I am not a protected veteran</option><option>I don't wish to answer</option></select>
<label for=ft>Are you seeking a full-time role? *</label><input id=ft required>
<button type=submit>Submit application</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(values=form_values(BANK)), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("""() => { const c = n => [...document.querySelectorAll(`input[name=${n}]:checked`)].map(x => x.value);
          return {fr: c('fr'), eu: c('eu'), off: c('off'), nyc: c('nyc'), ai: c('ai'), xp: c('xp'),
                  vet: document.getElementById('vet').value, ft: document.getElementById('ft').value}; }""")
        br.close()
    assert got == {"fr": ["C2 (Native)"], "eu": ["Yes"], "off": ["Yes"], "nyc": [], "ai": [], "xp": ["a"],
                   "vet": "I don't wish to answer", "ft": "Yes"}, (got, st)
    assert {"french", "eu_national", "onsite", "years_experience", "eeo", "full_time"} <= set(st["filled"]), st


def test_open_questions_get_an_ai_draft_from_the_cv_for_the_user_to_check(tmp_path):
    """27 Nov 2026: 'What are you looking for in a role?', 'What is something you are proud of?' (required, on many
    forms) were left empty. They get an AI draft from the CV and the letter, named in the result for the user to read
    and correct; a question the CV does not answer stays empty; a website asking for answers written without AI gets none."""
    from playwright.sync_api import sync_playwright
    from jobfinder import claude_forms as cf
    from jobfinder.apply import drive
    asked = []

    def ai_draft(questions, ctx):
        asked.append((questions, ctx))
        return ["I am looking for an applied machine learning role, as in my internship at Orange." if "looking" in q else ""
                for q in questions]
    form = lambda note: f"""<html><head><meta charset="utf-8"></head><body><h1>Apply</h1><p>{note}</p>
<form onsubmit="return false;"><label for=fn>First name*</label><input id=fn required>
<label for=em>Email*</label><input id=em type=email required>
<label for=q1>What are you looking for in a role? *</label><textarea id=q1 required></textarea>
<label for=q2>What is your favorite movie quote? *</label><input id=q2 required>
<label for=q3>Additional information</label><textarea id=q3></textarea>
<button type=submit>Submit application</button></form></body></html>"""
    (tmp_path / "a.html").write_text(form("We are glad you apply."), encoding="utf-8")
    (tmp_path / "b.html").write_text(form("Please answer the questions yourself, without using AI."), encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        out = {}
        for name in ("a", "b"):
            page = br.new_page()
            page.goto((tmp_path / f"{name}.html").as_uri())
            page, st = drive(page, _job(ai_draft=ai_draft, values={**form_values(AP), "position": "ML Engineer"}),
                             accounts_path=tmp_path / "accounts.json")
            out[name] = ([page.input_value(f"#q{i}") for i in (1, 2, 3)], st)
        br.close()
    (a1, a2, a3), st = out["a"]
    assert a1.startswith("I am looking for") and a2 == "" and a3 == "", out["a"]
    assert "ai_draft" in st["filled"] and "AI draft" in st["message"] and "What are you looking for" in st["message"], st
    assert len(asked) == 1 and asked[0][0] == ["What are you looking for in a role?", "What is your favorite movie quote?"] \
        and asked[0][1]["title"] == "ML Engineer", asked  # the optional box never drafted
    assert out["b"][0] == ["", "", ""] and len(asked) == 1  # 'without using AI': no draft, the model never asked
    # the drafter: the CV and the letter in the prompt, an answer per question, '' when the model gives none
    seen = []
    draft = cf.drafter(lambda prompt, schema, system: seen.append(prompt) or schema.model_validate(
        {"answers": [{"n": 1, "text": "Applied ML."}]}), "CV: Master, Sorbonne Université")
    assert draft(["Q one?", "Q two?"], {"title": "T", "letter": "L"}) == ["Applied ML.", ""]
    assert "Sorbonne" in seen[0] and "Q two?" in seen[0] and "never invent" in cf.DRAFT_SYSTEM
    assert cf.drafter(lambda *a: 1 / 0, "")(["Q?"], {}) == [""]  # no CV text: nothing asked


def test_the_details_are_typed_again_when_the_website_rebuilds_its_form_after_reading_the_cv(tmp_path, window):
    """BPCE, Thales (26 Nov 2026): the CV given first, the website reads it, locks the form meanwhile and shows it again
    empty: the app reported 'CV attached' and left the name, email and phone empty. They are typed again once it is quiet."""
    cv = tmp_path / "2bae9305354979c511eb9168.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    fields = ('<label for=fn>Prénom (Obligatoire)</label><input id=fn required><label for=ln>Nom (Obligatoire)</label>'
              '<input id=ln required><label for=em>Adresse e-mail (Obligatoire)</label><input id=em required>')
    url = _pages(tmp_path, offer=f"""<html><body><h1>Chargé de clientèle</h1><form onsubmit="location.href='sent.html'; return false;">
<label for=cv>CV *</label><input id=cv type=file required onchange="reading()"><div id=box>{fields}</div>
<label><input type=checkbox id=ok required> J'accepte la politique de confidentialité *</label>
<button type=submit>Envoyer</button></form><script>
function reading() {{  // the CV read by the website: its form locked, then shown again, empty
  document.querySelectorAll('#box input').forEach(i => i.disabled = true);
  setTimeout(() => {{ document.getElementById('box').innerHTML = `{fields}` +  // a field more once the CV is read
    '<label for=ph>Téléphone</label><input id=ph>'; }}, 3500);
}}</script></body></html>""")
    window.open("rf1", url, _job(cv_path=str(cv), allow_terms=True))
    st = _wait(window, "rf1")
    assert st["state"] == "filled" and {"first_name", "last_name", "email"} <= set(st["filled"]), st
    # the steps after it act on the page as it is now (Datadog, 27 Nov 2026: the consent missed, the old marks led elsewhere)
    assert "consent" in st["filled"], st


def test_an_offer_applied_to_by_email_says_where_to_write():
    from jobfinder.apply import by_email, email_draft
    from urllib.parse import parse_qs, unquote, urlparse
    # the email ready in the user's mail program (27 Nov 2026: 10 offers applied to by email): address, subject, the letter
    d = email_draft("recrutement@lab.fr", "Stage  Deep Learning (H/F)", "Madame, Monsieur,\nJe vous écris & candidate.")
    u = urlparse(d["url"])
    assert u.scheme == "mailto" and unquote(u.path) == "recrutement@lab.fr"
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert q == {"subject": "Candidature : Stage Deep Learning (H/F)", "body": "Madame, Monsieur,\nJe vous écris & candidate."}
    assert email_draft("jobs@x.com", "ML Engineer", "Dear Hiring Manager,\nI am writing…")["subject"] == "Application: ML Engineer"
    from jobfinder.apply import _open_failed  # (the user's own connection down: said so, never 'the website is gone')
    assert "not connected to the internet" in _open_failed("Page.goto: net::ERR_INTERNET_DISCONNECTED at https://x.fr")
    assert "cannot be reached" in _open_failed("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://x.fr")
    # an offer published as a PDF (a lab's internship, 27 Nov 2026): the address it asks to apply to, read in the document
    import pymupdf
    from jobfinder.apply import document_contact
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 72), "Stage M2 : apprentissage profond pour l'imagerie. Données traitées : dpo@lab.fr.\n"
                                         "Candidature : envoyer CV et lettre de motivation à marie.curie@lab.fr avant le 15 janvier.")
    pdf = doc.tobytes()
    assert document_contact("https://lab.fr/stage.pdf", get=lambda u: pdf) == "marie.curie@lab.fr"
    assert document_contact("https://lab.fr/x.pdf", get=lambda u: b"<html>not a pdf</html>") == ""
    assert document_contact("https://lab.fr/x.pdf", get=lambda u: 1 / 0) == ""  # (unreachable: nothing said)
    scan = {"buttons": [{"tag": "a", "text": "Postuler par mail", "href": "mailto:recrutement@x.fr?subject=Offre 12"},
                        {"tag": "a", "text": "Contact", "href": "mailto:dpo@x.fr"}]}
    assert by_email([(None, scan)]) == "recrutement@x.fr"
    assert by_email([(None, {"buttons": [{"tag": "a", "text": "Écrivez-nous", "href": "mailto:info@x.fr"}]})]) == ""
    # an address written in the offer's text, beside 'Contacts' (a doctoral offer, lib.upmc.fr): taken; a support one never
    text = {"buttons": [], "mails": [{"addr": "support@o2switch.fr", "before": "contact the support"},
                                     {"addr": "olivier.couture@sorbonne-universite.fr", "before": "Rémunération 1750 euros Contacts "}]}
    assert by_email([(None, text)]) == "olivier.couture@sorbonne-universite.fr"
    assert by_email([(None, {"buttons": [], "mails": [{"addr": "a@b.fr", "before": "Le laboratoire étudie les galaxies."}]})]) == ""


def test_the_words_beside_a_field_and_its_type_when_its_label_says_nothing():
    assert field_kind(F("", placeholder="John Doe", near="Full name *")) == "full_name"
    assert field_kind(F("", placeholder="john@mail.com", type="email")) == "email"
    assert field_kind(F("", placeholder="+33 6 00 00 00 00", type="tel")) == "phone"
    assert field_kind(F("", near="Prénom Nom")) is None  # the words of a row naming two fields: never guessed
    assert field_kind(F("Nom et prénom")) == "full_name" and field_kind(F("Adresse postale")) == "address"
    assert field_kind(F("Nom de l'entreprise", near="Prénom")) is None  # a company's field: never the user's


def _pages(tmp_path, **pages):
    for name, text in pages.items():
        (tmp_path / f"{name}.html").write_text(text, encoding="utf-8")
    (tmp_path / "form.html").write_text(FORM, encoding="utf-8")
    return (tmp_path / "offer.html").as_uri()


BANNER = """<div id=cmp style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:10"><div style="background:#fff;
margin:200px auto;width:420px;padding:20px">Ce site utilise des cookies.
<button onclick="location.href='accepted.html'">Tout accepter</button>
<button onclick="document.getElementById('cmp').remove()">Tout refuser</button></div></div>"""


def test_a_cookie_banner_is_refused_then_the_application_opens(tmp_path, window):
    url = _pages(tmp_path, offer=f'<html><body><h1>Ingénieur IA</h1><a href="form.html">Postuler</a>{BANNER}</body></html>')
    window.open("c1", url, _job())
    st = _wait(window, "c1")
    assert st["state"] == "filled", st  # never 'accepted.html': the banner's 'accept' is never pressed
    assert any("cookie" in x for x in st["steps"])


def test_the_scan_refuses_a_cookie_banner_covering_a_list_s_next_page_control(tmp_path, monkeypatch):
    """Groupama, 26 Nov 2026: 596 offers, 10 a page, turned by a script's 'Suivant →' at the bottom of the list. Its cookie
    banner ('Tout refuser' / 'Autoriser tous les cookies') covered that control, and the scan's browser only looked for an
    'Accepter' button: every click timed out, 10 offers were read. The scan now refuses the optional cookies, as the
    application window does, and turns the pages."""
    from bs4 import BeautifulSoup
    from jobfinder import crawler
    (tmp_path / "list.html").write_text("""<html><head><meta charset="utf-8"></head><body style="margin:0"><h1>Nos offres</h1>
    <ul id=list></ul>
    <div style="height:900px"></div><a id=nx role=button rel=next aria-label="Page suivante">Suivant →</a>
    <div id=cmp style="position:fixed;left:0;right:0;bottom:0;height:65%;background:#fff;z-index:10">Cookies
    <button onclick="location.href='accepted.html'">Autoriser tous les cookies</button>
    <button onclick="document.getElementById('cmp').remove()">Tout refuser</button></div>
    <script>let p = 0;
    function show() { document.getElementById('list').innerHTML = [...Array(10).keys()].map(i =>
        `<li><a href="details-offre?jobid=${p * 10 + i}">Ingénieur IA ${p * 10 + i} H/F</a></li>`).join('');
      if (p == 2) document.getElementById('nx').remove(); }
    show(); document.getElementById('nx').onclick = () => { p += 1; show(); };</script></body></html>""", encoding="utf-8")
    (tmp_path / "accepted.html").write_text("<html><body>cookies accepted</body></html>", encoding="utf-8")
    import functools
    import http.server
    import threading

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(crawler, "check_url", lambda u: (True, ""))  # a page on this computer (the scan reads public ones)
    monkeypatch.setattr(crawler, "browser_guard", lambda f: (lambda route: route.continue_()))
    f = type("F", (), {"robots_ok": lambda self, u: True, "note": lambda self, m: None})()
    url = f"http://127.0.0.1:{srv.server_address[1]}/list.html"
    try:
        html, _ = crawler.render_js(f, url, {"timeout": 20, "_more_clicks": 80})
    finally:
        srv.shutdown()
    assert html and "cookies accepted" not in html  # never the banner's 'accept'
    links = crawler._job_links(BeautifulSoup(html, "html.parser"), url, set())
    assert len(links) == 30, links  # the three pages


def test_an_offer_in_a_frame_still_loading_is_waited_for(tmp_path):
    """Carrefour (iCIMS, 27 Nov 2026): the offer and its 'Postuler à cette offre' are in a frame whose document was still
    loading (a slow script in its head) when the app read the page: only the footer's links, the page taken for 'nothing
    to do' and an AI reading of it saved for the next offers. A large frame still loading is now waited for."""
    import functools
    import http.server
    import threading
    import time as _time
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import scan_page, settle
    (tmp_path / "offer.html").write_text('<html><head><meta charset="utf-8"></head><body><a href="/legal">Mentions légales</a>'
                                         '<iframe src="/frame.html" width=900 height=500></iframe></body></html>', encoding="utf-8")
    (tmp_path / "frame.html").write_text('<html><head><meta charset="utf-8"><script src="/slow.js"></script></head><body>'
                                         '<h1>Employé commercial</h1><a href="/apply">Postuler à cette offre</a></body></html>',
                                         encoding="utf-8")

    class Slow(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/slow.js":
                _time.sleep(4)  # the frame's document waits for it: no body meanwhile
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.end_headers()
                self.wfile.write(b"window.x = 1;")
                return
            super().do_GET()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Slow, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            page = br.new_page()
            page.goto(f"http://127.0.0.1:{srv.server_address[1]}/offer.html", wait_until="domcontentloaded")
            settle(page, idle=1000, frames=0)  # (as before: read while the frame is still loading)
            before = [b["text"] for _, sc in scan_page(page) for b in sc["buttons"]]
            settle(page, idle=1000)
            texts = [b["text"] for _, sc in scan_page(page) for b in sc["buttons"]]
            br.close()
    finally:
        srv.shutdown()
    assert "Postuler à cette offre" not in before and "Postuler à cette offre" in texts, (before, texts)


def test_a_cv_read_by_the_website_before_its_next_step_is_waited_for(tmp_path):
    """Institut du Cerveau (18 Dec 2026): its first step takes only the CV, uploads it and reads it (about 5 s), then draws
    the details step. The app read the page at 4 s and stopped ('does not move on by itself'). Its upload's answer is now
    awaited; the details are filled; its consent box, required only in its words '(case obligatoire)', is ticked when
    allowed; its CV-database list ('… tel que cela est présenté') is no phone number; the CV is said given."""
    import functools
    import http.server
    import threading
    import time as _time
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    step2 = ('<label for=fn>Prénom</label><input id=fn name=firstName><label for=ln>Nom</label><input id=ln name=lastName>'
             '<label for=em>Email</label><input id=em name=email><label for=ph>Téléphone</label><input id=ph name=phone>'
             '<p>Je consens à la conservation de ma candidature dans la CVthèque pendant deux ans et tel que cela est présenté '
             'dans ladite notice</p><select name=consentement2 id=c2><option>Non</option><option>Oui</option></select>'
             '<div><label class=checkbox><input type=checkbox name=consentement id=rg><span></span></label><p for=consentement>'
             'J’ai pris connaissance de la notice d’information relative au traitement des données personnelles des candidats '
             'à l’embauche présente en bas de page du site internet (case obligatoire)</p></div><button type=button>Suivant</button>')
    (tmp_path / "apply.html").write_text(f"""<html><head><meta charset="utf-8"></head><body><h1>Postuler au poste de :
Ingénieur de recherche (H/F)</h1><div id=wiz><p>Upload CV</p><div id=zone><input type=file name="files[]" id=up
accept=".pdf,.doc,.docx,.rtf"><p>Téléchargez votre CV (pdf,doc,docx,rtf)</p></div></div><script>
document.getElementById('up').addEventListener('change', () => fetch('/upload', {{method: 'POST', body: 'cv'}})
  .then(() => {{ document.getElementById('wiz').innerHTML = `{step2}`; }}));
</script></body></html>""", encoding="utf-8")

    class Reader(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            _time.sleep(6)  # the website reading the CV
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Reader, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            page = br.new_page()
            page.goto(f"http://127.0.0.1:{srv.server_address[1]}/apply.html")
            page, st = drive(page, _job(cv_path=str(cv), allow_terms=True), accounts_path=tmp_path / "accounts.json")
            got = page.evaluate("""() => [(document.getElementById('fn') || {}).value, (document.getElementById('rg') || {}).checked,
                                          (document.getElementById('c2') || {}).selectedIndex]""")
            br.close()
    finally:
        srv.shutdown()
    assert got == [AP["first_name"], True, 0], (st, got)
    assert st["state"] == "filled" and "attach your CV" not in st["message"], st


def test_a_form_whose_fields_the_app_does_not_know_is_never_sent(tmp_path, window):
    url = _pages(tmp_path, offer="""<html><body><h1>Data Scientist</h1>
<form onsubmit="location.href='sent.html'; return false;"><label for=a>Votre identité</label><input id=a>
<label for=b>Où vous joindre</label><input id=b><button type=submit>Postuler</button></form></body></html>""")
    window.open("n1", url, _job())
    st = _wait(window, "n1")
    assert st["state"] == "no_form", st
    assert "sent.html" not in window.pages.get("n1", type("P", (), {"url": ""})).url


def test_a_menu_behind_the_apply_button_and_workday_s_apply_manually(tmp_path, window):
    url = _pages(tmp_path, offer="""<html><body><h1>Ingénieur</h1><button onclick="var m=document.getElementById('m');
m.style.display = m.style.display=='block' ? 'none' : 'block'">Apply now</button>
<div id=m style="display:none"><a href="wd.html">Apply Now</a></div></body></html>""",
                 wd="""<html><body><h1>Senior Engineer</h1><a href="#" onclick="document.getElementById('mo').style.display='block';
return false;">Apply</a><div id=mo style="display:none"><a href="resume.html">Autofill with Resume</a>
<a href="form.html">Apply Manually</a></div></body></html>""")
    window.open("w1", url, _job())
    st = _wait(window, "w1")
    assert st["state"] == "filled", st  # the menu's link, then 'Apply Manually': never the same button pressed in a loop
    assert st["steps"][:4] == ["'Apply now'", "'Apply Now'", "'Apply'", "'Apply Manually'"], st["steps"]


def test_a_page_built_by_its_scripts_and_an_apply_button_in_a_frame(tmp_path, window):
    url = _pages(tmp_path, offer="""<html><body><h1>Offer</h1><div id=app></div><script>setTimeout(function () {
document.getElementById('app').innerHTML = '<iframe src="inner.html" style="width:600px;height:200px"></iframe>'; }, 2500)
</script></body></html>""", inner='<html><body><a href="form.html" target="_top">Postuler maintenant</a></body></html>')
    window.open("f1", url, _job())
    st = _wait(window, "f1")
    assert st["state"] == "filled", st


def test_cv_first_websites_and_gone_offers_are_said_plainly(tmp_path, window):
    url = _pages(tmp_path, offer="""<html><body><h1>Postuler en 1 clic</h1><button>POSTULER</button>
<label>Déposer votre CV <input type=file></label></body></html>""")
    window.open("v1", url, _job())
    st = _wait(window, "v1")
    assert st["state"] == "needs_user" and "CV" in st["message"], st
    gone = tmp_path / "gone"
    gone.mkdir()
    url = _pages(gone, offer="""<html><head><title>Page introuvable</title></head><body><h1>Désolé, cette page n'existe pas</h1>
<a href="index.html">Accueil</a></body></html>""")
    window.open("g1", url, _job())
    st = _wait(window, "g1")
    assert st["state"] == "gone", st
    # said in the page's text only (SuccessFactors, Greiner on 26 Nov 2026): the offer is closed, not 'no form found'
    closed = tmp_path / "closed"
    closed.mkdir()
    url = _pages(closed, offer="""<html><head><title>Job Details | Greiner</title></head><body><a href="/search">Explore all
Jobs</a> <a href="/search/?jobAlerts=true">Create Job Alert</a> <button>Search Jobs</button><div class="jobDisplay"><p>You can't view
this job because it's not available at this time.</p></div><a href="/imprint">Imprint</a></body></html>""")
    window.open("g2", url, _job())
    st = _wait(window, "g2")
    assert st["state"] == "gone", st


def test_a_cv_the_website_could_not_read_is_said_plainly(tmp_path, window):
    """Coexya / cvcatcher (26 Nov 2026): the CV given, the website's CV reader answers 'Nous n'avons pas pu traiter votre CV',
    only 'Réessayer' left. The app said 'the application did not open'; it now says the website could not read the CV."""
    cv = tmp_path / "2bae9305354979c511eb9168.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    page = """<html><body><h1>Développeur SIG</h1>APPLY<h2>Postuler en un clic</h2>
<div id=box><label>Charger mon CV <input id=cv type=file onchange="document.getElementById('box').innerHTML =
'<h3>Analyse CV</h3><p>Nous n\\'avons pas pu traiter votre CV. Merci de réessayer avec un autre fichier.</p>' +
'<button onclick=location.reload()>Réessayer</button>'"></label></div></body></html>"""
    # with the offer's own 'Postulez' (it only scrolls to the CV field, as on Coexya), and with the CV field alone
    for uid, apply in (("r1", "<button onclick=\"document.getElementById('cv').scrollIntoView()\">Postulez à cette offre dès "
                                "maintenant !</button>"), ("r2", "")):
        url = _pages(tmp_path / uid if (tmp_path / uid).mkdir() is None else tmp_path, offer=page.replace("APPLY", apply))
        window.open(uid, url, _job(cv_path=str(cv)))
        st = _wait(window, uid)
        assert st["state"] == "needs_user" and "could not read the CV" in st["message"], st
        assert "pas pu traiter votre CV" in st["message"] and "CV attached" in st["steps"], st


def test_an_application_form_that_also_makes_the_account_is_filled_never_sent(tmp_path):
    pw_api = pytest.importorskip("playwright.sync_api")
    from jobfinder.apply import drive, load_accounts
    url = _pages(tmp_path, offer="""<html><body><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln>
<label for=em>E-mail</label><input id=em type=email>
<label for=p1>Mot de passe</label><input id=p1 type=password>
<label for=p2>Confirmation du mot de passe</label><input id=p2 type=password>
<label for=cv>CV</label><input id=cv type=file><button type=submit>Postuler</button></form></body></html>""")
    with pw_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as e:
            pytest.skip(str(e))
        page = br.new_page()
        page.goto(url)
        page, st = drive(page, _job(email="accounts@example.org"), accounts_path=tmp_path / "accounts.json")
        assert st["state"] == "filled" and "account" in st["message"], st
        acct = next(iter(load_accounts(tmp_path / "accounts.json").values()))
        assert page.eval_on_selector("#p1", "e => e.value") == acct["password"] == page.eval_on_selector("#p2", "e => e.value")
        assert page.eval_on_selector("#em", "e => e.value") == "accounts@example.org" == acct["email"]
        assert acct["state"] == "creating" and "sent.html" not in page.url  # made when the USER sends the form
        br.close()


def test_a_website_that_confirms_the_account_by_a_link(tmp_path, window):
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    (tmp_path / "signup.html").write_text(SIGNUP.replace('action="code.html"', 'action="sent.html"').replace("CAPTCHA", ""),
                                          encoding="utf-8")
    (tmp_path / "sent.html").write_text("<html><body><h1>Vérifiez votre e-mail</h1><p>Un lien d'activation vous a été "
                                        "envoyé.</p></body></html>", encoding="utf-8")
    window.open("l1", url, _job(allow_terms=True))
    st = _wait(window, "l1")
    assert st["state"] == "needs_link", st
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "waiting_link"


# --------------------------------------------------------------------------- what the app knows of each website
def test_the_website_specifics_shipped_with_the_app_and_this_computer_s_own():
    import json
    import shutil
    from jobfinder import claude_forms as cf
    cf.learn("x.fr", buttons={"apply": "Je veux ce poste"}, route=["offer_page", "application_form"], result="filled")
    cf.save_plan("x.fr", "sig1", cf.PagePlan(page_kind="offer_page", fields=[], button="button|Go", button_role="apply"),
                 "https://x.fr/job/1?session=abc")
    assert cf.export_specifics() == 1
    shipped = json.loads((cf.SHIPPED_DIR / "x.fr.json").read_text(encoding="utf-8"))
    assert "session=abc" not in json.dumps(shipped) and not {"last", "visits"} & set(shipped["_learned"])
    shutil.rmtree(cf.FORMS_DIR)  # a new computer: nothing learned there yet
    assert cf.learned("x.fr")["buttons"]["apply"] == "Je veux ce poste" and cf.cached_plan("x.fr", "sig1").button == "button|Go"
    cf.learn("x.fr", buttons={"apply": "Postuler"})  # this computer's own visits are the latest word
    assert cf.learned("x.fr")["buttons"]["apply"] == "Postuler"
    assert cf.learned("x.fr")["route"] == ["offer_page", "application_form"]


def test_the_free_models_read_a_page_when_there_is_no_anthropic_key():
    from jobfinder import claude_forms as cf
    fields, buttons, asked = [_f("Votre petit nom", name="nick", elid="nick")], [_b("Étape suivante")], []

    def free(prompt, schema, system):
        asked.append(prompt)
        return schema.model_validate({"page_kind": "application_form", "button": cf.button_key(buttons[0]),
                                      "button_role": "continue", "fields": [{"key": cf.field_key(fields[0]), "role": "first_name"},
                                                                            {"key": "invented", "role": "email"}]})
    plan, how = cf.plan_page("", "z.fr", "u", "t", fields, buttons, free=free)
    assert how == "free AI" and [(x.key, x.role) for x in plan.fields] == [(cf.field_key(fields[0]), "first_name")]
    assert "Votre petit nom" in asked[0] and "page_kind" in asked[0]
    assert cf.plan_page("", "z.fr", "u", "t", fields, buttons, free=free)[1] == "saved" and len(asked) == 1
    # a reading that led nowhere is forgotten: the page is read again at the next visit, then kept again (Crédit Mutuel,
    # 27 Nov 2026: one free model's 'offer page' for its application form, trusted for each next offer)
    cf.forget_plan("z.fr", cf.signature(fields, buttons))
    assert cf.cached_plan("z.fr", cf.signature(fields, buttons)) is None
    assert cf.plan_page("", "z.fr", "u", "t", fields, buttons, free=free)[1] == "free AI" and len(asked) == 2
    assert cf.plan_page("", "z.fr", "u", "t", fields, buttons, free=free)[1] == "saved" and len(asked) == 2

    def broken(prompt, schema, system):
        raise RuntimeError("no model has a key")
    assert cf.plan_page("", "w.fr", "u", "t", fields, buttons, free=broken) == (None, "free AI unavailable")
    # the free models read the fields and buttons numbered ('f1', 'b1'): their answer stays short (18 Dec 2026: 80 whole
    # keys copied back ran past 1500 tokens, cut mid-JSON for every model); mapped back to the page's own keys
    many = [_f(f"Question {i}", name=f"question_{39098790000 + i}", elid=f"question_{39098790000 + i}") for i in range(60)]

    def numbered(prompt, schema, system):
        asked.append(prompt)
        return schema.model_validate({"page_kind": "application_form", "button": "b1", "button_role": "continue",
                                      "fields": [{"key": "f2", "role": "email"}, {"key": "f99", "role": "phone"}]})
    plan, how = cf.plan_page("", "v.fr", "u", "t", many, buttons, free=numbered)
    assert "key='f60'" in asked[-1] and cf.field_key(many[0]) not in asked[-1]
    assert [(x.key, x.role) for x in plan.fields] == [(cf.field_key(many[1]), "email")] and plan.button == cf.button_key(buttons[0])


def test_workday_s_sign_in_choice_and_sign_ins_that_ask_the_email_first(tmp_path, window):
    """After 'Apply Manually' Workday offers Apple, Google or email: the email way (never another website's account).
    iCIMS, Oracle and IBM ask the email alone first: the account email, then 'Next'."""
    from jobfinder.apply import email_first
    url = _pages(tmp_path, offer="""<html><body><h1>Engineer</h1><a href="choice.html">Apply</a></body></html>""",
                 choice="""<html><body><h1>Sign In</h1><a href="google.html">Sign in with Google</a>
<a href="apple.html">Sign in with Apple</a><a href="email.html">Sign in with email</a></body></html>""",
                 email="""<html><head><title>Candidate login</title></head><body><form action="login.html">
<label for=e>Email address</label><input id=e name=e type=email><button type=submit>Next</button></form></body></html>""")
    (tmp_path / "login.html").write_text(LOGIN, encoding="utf-8")
    window.open("e1", url, _job(dry_run=True))
    st = _wait(window, "e1")
    assert st["state"] == "dry_run" and st["wall"] == "sign_in", st
    assert "'Sign in with email'" in st["steps"] and not any("Google" in x or "Apple" in x for x in st["steps"])
    window.open("e2", (tmp_path / "email.html").as_uri(), _job())
    st = _wait(window, "e2")
    assert any("account email given" in x for x in st["steps"]), st  # then the password page: an account is needed
    # a newsletter box is no sign-in page
    news = {"fields": [_f("Votre e-mail", "email")], "buttons": [_b("OK")], "title": "Nos offres d'emploi", "heading": "Data"}
    assert email_first(news, "https://x.fr/carrieres/offre-12") is None
    assert email_first({**news, "title": "Connexion"}, "https://x.fr/candidat") is not None


def test_making_the_accounts_once_stops_signed_in_and_fills_no_offer(tmp_path, window):
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    window.open("o1", url, _job(allow_terms=True, accounts_only=True))
    st = _wait(window, "o1")
    assert st["state"] == "needs_code", st
    window.resume("o1", _job(allow_terms=True, accounts_only=True, code="123456"))
    st = _wait(window, "o1")
    assert st["state"] == "account_ready" and not st.get("filled"), st  # an offer the user did not choose: left empty
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "created"


def test_a_website_that_turns_the_window_away_is_said_plainly(tmp_path, window):
    url = _pages(tmp_path, offer="<html><head><title>403 Forbidden</title></head><body>403 Forbidden</body></html>")
    window.open("b1", url, _job())
    st = _wait(window, "b1")
    assert st["state"] == "blocked", st  # never 'no form found': the user opens the offer in their own browser


def test_a_field_hidden_since_the_last_reading_never_takes_another_field_s_place():
    """Hublo (19 Nov 2026): a field marked at one reading and skipped at the next (read-only now) kept its mark; a new
    field got the same number, and the first name was never filled (two elements for one mark)."""
    pw_api = pytest.importorskip("playwright.sync_api")
    from jobfinder.apply import fill_frame, scan_page
    with pw_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as e:
            pytest.skip(str(e))
        page = br.new_page()
        page.set_content('<label for=a>E-mail</label><input id=a type=email>')
        scan_page(page)
        page.evaluate("""() => { document.getElementById('a').readOnly = true;
            document.body.insertAdjacentHTML('afterbegin', '<label for=b>Prénom</label><input id=b>'); }""")
        fr, sc = scan_page(page)[0]
        assert fill_frame(fr, form_values(AP), "", sc) == ["first_name"]
        assert page.eval_on_selector("#b", "e => e.value") == "Jean" and page.eval_on_selector("#a", "e => e.value") == ""
        br.close()


def test_an_account_form_sent_by_enregistrer_and_a_form_left_unsent_is_redone(tmp_path, window):
    """SNCF (19 Nov 2026): the account form's button says 'Enregistrer' (an input of type button). And an account whose
    form was filled but never sent is no account: the next visit tries its sign-in once (the user may have made it by hand,
    26 Nov 2026), and refused, opens 'create an account' again (same password)."""
    from jobfinder.apply import account, load_accounts, site_of
    url = _site(tmp_path)
    (tmp_path / "signup.html").write_text(
        SIGNUP.replace("CAPTCHA", "").replace('<button type=submit>Créer mon compte</button>',
                                              '<input type=button value="Enregistrer" onclick="this.form.submit()">'),
        encoding="utf-8")
    (tmp_path / "login.html").write_text(REFUSING_LOGIN, encoding="utf-8")  # no account there: the password is refused
    first = account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")  # filled earlier, never sent
    window.open("r1", url, _job(allow_terms=True))
    st = _wait(window, "r1")
    # 26 Nov 2026: a sign-in is tried first (the user may have made the account by hand); refused, the form is redone
    assert any("making it" in x for x in st["steps"]), st["steps"]
    assert st["state"] == "needs_code", st  # 'Enregistrer' pressed: the website asks the code
    assert any("opening 'create an account'" in x for x in st["steps"]) and any("creating the account" in x for x in st["steps"])
    acct = load_accounts(tmp_path / "accounts.json")[site_of(url)]
    assert acct["password"] == first["password"] and acct["state"] == "waiting_code"


def test_after_the_account_form_a_page_saying_nothing_known_waits_for_the_email(tmp_path, window):
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    (tmp_path / "signup.html").write_text(SIGNUP.replace('action="code.html"', 'action="thanks.html"').replace("CAPTCHA", ""),
                                          encoding="utf-8")
    (tmp_path / "thanks.html").write_text("<html><body><h1>Bienvenue !</h1><p>Merci.</p></body></html>", encoding="utf-8")
    window.open("k1", url, _job(allow_terms=True))
    st = _wait(window, "k1")
    assert st["state"] == "needs_link" and "account form is sent" in st["message"], st  # never 'no form found'
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "sent"


def test_successfactors_account_form_its_privacy_statement_and_its_postuler_button(tmp_path, window):
    """SAP SuccessFactors' account page: the privacy statement is read and accepted through a link (a window with
    'Accepter'); its only button, 'Postuler', sends an application (19 Nov 2026: the website then asked the CV): never
    pressed."""
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    (tmp_path / "login.html").write_text(REFUSING_LOGIN, encoding="utf-8")  # no account there yet: a sign-in is refused
    (tmp_path / "signup.html").write_text("""<html><body><h1>Créer un compte</h1><form action="code.html" method="get"
onsubmit="if (!window.ok) { document.title = 'REFUSED'; return false; }">
<label for=u>E-mail : *</label><input id=u name=username><label for=u2>Resaisissez l'adresse e-mail : *</label><input id=u2>
<label for=p1>Choisir un mot de passe : *</label><input id=p1 type=password>
<label for=p2>Confirmer le mot de passe : *</label><input id=p2 type=password>
<label for=fn>Prénom : *</label><input id=fn><label for=ln>Nom : *</label><input id=ln>
<label for=r>Si vous êtes référé par un employé, son e-mail</label><input id=r name=r>
<a href="#" onclick="document.getElementById('d').style.display='block'; return false;">Lire et accepter la déclaration de confidentialité</a>
<div id=d style="display:none"><p>Déclaration…</p><button type=button onclick="window.ok = true; this.parentNode.style.display='none'">Accepter</button></div>
<button type=submit>Postuler</button></form></body></html>""", encoding="utf-8")
    window.open("sf1", url, _job(allow_terms=True))
    st = _wait(window, "sf1")
    # privacy accepted; 'Postuler' sends an application on SuccessFactors (its CV is asked there): NEVER pressed, the
    # account comes with the first application the user sends
    assert st["state"] == "filled" and "makes your account then" in st["message"], st
    assert any("privacy statement" in x for x in st["steps"]) and not any("creating the account" in x for x in st["steps"])
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "creating"
    window.open("sf2", url, _job(allow_terms=True, accounts_only=True))
    assert _wait(window, "sf2")["state"] == "account_at_first_application"


def test_an_account_form_asking_a_security_question(tmp_path, window):
    """CNRS: the account form asks a security question and its answer (free text): a fixed question, an answer made for
    the website, kept with the password. 'Prénom' whose technical name holds 'Nom' is the first name."""
    from jobfinder.apply import SECURITY_QUESTION, load_accounts
    url = _site(tmp_path)
    (tmp_path / "signup.html").write_text("""<html><body><h1>Créer un compte</h1><form action="code.html" method="get"
onsubmit="if (!this.q.value || !this.a.value || this.fn.value != 'Jean') { document.title = 'REFUSED'; return false; }">
<label for=fn>Prénom</label><input id=fn name=txtPrenomNom><label for=ln>Nom</label><input id=ln name=txtNom>
<label for=em>Adresse e-mail</label><input id=em name=em>
<label for=p1>Mot de passe</label><input id=p1 type=password><label for=p2>Confirmation du mot de passe</label><input id=p2 type=password>
<label for=q>Question de sécurité</label><input id=q name=q><label for=a>Réponse à la question</label><input id=a name=a>
<label><input type=checkbox name=t required> J'ai lu et j'accepte les CGU</label>
<button type=submit>Créer un compte</button></form></body></html>""", encoding="utf-8")
    window.open("q1", url, _job(allow_terms=True))
    st = _wait(window, "q1")
    assert st["state"] == "needs_code", st
    acct = next(iter(load_accounts(tmp_path / "accounts.json").values()))
    assert acct["security_question"] == SECURITY_QUESTION and len(acct["security_answer"]) == 12


def test_a_required_notice_box_and_a_page_saying_an_email_was_sent(tmp_path, window):
    """Inria: the box to tick is 'Merci de prendre connaissance des mentions d'information... puis de cocher la case
    suivante*' (required, worded unlike usual terms). MAIF: after 'Je me crée un espace candidat' the same page says 'Un
    email vous a été envoyé concernant la création de votre compte': the step is done, never pressed again."""
    from jobfinder.apply import load_accounts
    url = _site(tmp_path)
    (tmp_path / "signup.html").write_text("""<html><body><h1>Créer un compte</h1>
<div id=msg></div><form onsubmit="if (!document.getElementById('c').checked) { return false; }
document.getElementById('msg').innerText = 'Un email vous a été envoyé concernant la création de votre compte.';
window.n = (window.n || 0) + 1; document.title = 'sent ' + window.n; return false;">
<label for=ln>Nom*</label><input id=ln><label for=fn>Prénom*</label><input id=fn><label for=em>Courriel*</label><input id=em>
<label for=p1>Mot de passe*</label><input id=p1 type=password><label for=p2>Confirmez*</label><input id=p2 type=password>
<label for=c>Merci de prendre connaissance des mentions d'information ci-dessous puis de cocher la case suivante*</label>
<input type=checkbox id=c><label><input type=checkbox id=nl> Recevoir nos offres</label>
<input type=submit value="Je me crée un espace candidat"></form></body></html>""", encoding="utf-8")
    window.open("i1", url, _job(allow_terms=True))
    st = _wait(window, "i1")
    assert st["state"] == "needs_link", st
    assert next(iter(load_accounts(tmp_path / "accounts.json").values()))["state"] == "waiting_link"


def test_a_page_saying_the_account_is_active(tmp_path, window):
    """CNRS, after its activation link: 'Votre inscription est terminée. Votre compte est actif.' The account is ready
    (a free model had read this page as one asking for a code: a page without any field never is)."""
    from jobfinder.apply import account, load_accounts, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Vérification de l'adresse de courriel de votre compte</h1>
<h2>Votre inscription est terminée</h2><p>Votre compte est actif.</p><a href="infos.html">Vos informations</a></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    window.open("ok1", url, _job())
    st = _wait(window, "ok1")
    assert st["state"] == "account_ready" and "is active" in st["message"], st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "created"


def test_an_offer_page_with_a_sign_in_form_in_its_header(tmp_path, window):
    """Talentsoft: the offer page shows a sign-in form at its top and its own 'Postuler'. Signed in from the header, the
    website shows 'Mon espace' and the offer is lost: the offer's 'Postuler' comes first, and a sign-in that leads
    elsewhere comes back to the offer."""
    from jobfinder.apply import account, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><form action="espace.html"><label for=e>Identifiant (email)</label>
<input id=e name=e><label for=p>Mot de passe</label><input id=p name=p type=password><input type=submit value="Se connecter">
</form><h1>Ingénieur IA</h1><a href="login.html">Postuler</a></body></html>""",
                 espace="<html><body><h1>Mon espace</h1><a href='logout.html'>Déconnecter</a></body></html>")
    (tmp_path / "login.html").write_text(LOGIN, encoding="utf-8")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("h1", url, _job())
    st = _wait(window, "h1")
    assert st["state"] == "filled", st
    assert st["steps"][0] == "'Postuler'" and any("signing in" in x for x in st["steps"]), st["steps"]


def test_the_cv_chosen_for_the_offer_goes_into_the_cv_field_only(tmp_path, window):
    """The user's request (19 Nov 2026): a CV field the website requires takes the CV chosen for the offer, named
    'CV_<first>_<last>.pdf'; never the letter field; the form is never sent."""
    cv = tmp_path / "2bae9305354979c511eb9168.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    url = _pages(tmp_path, offer="""<html><body><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln><label for=em>E-mail</label><input id=em>
<label for=cv>CV *</label><input id=cv type=file required onchange="document.title = 'cv:' + this.files[0].name">
<label for=lm>Lettre de motivation (fichier)</label><input id=lm type=file onchange="document.title += ' letter!'">
<button type=submit>Envoyer</button></form></body></html>""")
    window.open("cv1", url, _job(cv_path=str(cv)))
    st = _wait(window, "cv1")
    assert st["state"] == "filled" and "cv" in st["filled"] and "CV attached" in st["steps"], st
    window.open("cv2", url, _job(cv_path=str(cv), dry_run=True))  # a dry run never sends the user's real file anywhere
    st2 = _wait(window, "cv2")
    assert "cv" not in st2.get("filled", []), st2


def test_the_cv_file_name_the_recruiter_sees():
    from jobfinder.apply import cv_filename
    assert cv_filename(form_values(AP)) == "CV_Jean_Dupont.pdf" and cv_filename({}) == "CV.pdf"
    assert cv_filename(form_values({"first_name": "Zineddine", "last_name": "Bouhadjira"})) == "CV_Zineddine_Bouhadjira.pdf"


def test_the_offer_s_tracked_cv_keeps_its_headline_name_in_the_form(tmp_path):
    """24 Dec 2026: the tracked CV 'CV_Zineddine_Bouhadjira_Ingenieur_Vision_par_Ordinateur.pdf' reached the form as
    'CV_Zineddine_Bouhadjira.pdf'; an uploaded CV (stored under its fingerprint) still gets the clean name."""
    from jobfinder.apply import attach_cv, cv_filename
    got = []

    class Field:
        def set_input_files(self, f, timeout=0):
            got.append(f["name"])

    class Frame:
        def locator(self, sel):
            return Field()
    scans = [(Frame(), {"files": [{"id": "1", "label": "CV (PDF) *"}]})]
    tracked = tmp_path / "CV_Zineddine_Bouhadjira_Ingenieur_Vision_par_Ordinateur.pdf"
    stored = tmp_path / "3f9a1c.pdf"
    for p in (tracked, stored):
        p.write_bytes(b"%PDF-1.4")
    me = cv_filename(form_values({"first_name": "Zineddine", "last_name": "Bouhadjira"}))
    assert attach_cv(scans, str(tracked), name=me) == 1 and attach_cv(scans, str(stored), name=me) == 1
    assert got == [tracked.name, "CV_Zineddine_Bouhadjira.pdf"]


def test_a_password_the_website_refuses_is_said_and_can_be_replaced(tmp_path, window):
    from jobfinder.apply import account, load_accounts, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Connexion</h1><div class=error>Le login et le mot de passe n'ont pas été
reconnus. Impossible de se connecter</div><form onsubmit="return false;"><label for=e>Identifiant (email)</label><input id=e>
<label for=p>Mot de passe</label><input id=p type=password><input type=submit value="Se connecter"></form></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("wp1", url, _job())
    st = _wait(window, "wp1")
    assert st["state"] == "wrong_password" and "box below" in st["message"], st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "wrong_password"


def test_a_refused_password_asks_the_website_for_a_new_one(tmp_path, window):
    """Arkéa (20 Nov 2026): the website made its own password; the app's is refused. Its 'Mot de passe perdu' is opened
    once, the account email typed in its form and sent: the website emails a link (pasted in the app, it sets the app's
    password). The header's sign-in form on the same page is never used for it."""
    from jobfinder.apply import account, load_accounts, set_account, site_of
    login = """<form onsubmit="return false;"><label for=hl>Login</label><input id=hl><label for=hp>Password</label>
<input id=hp type=password><input type=submit value="Se connecter"></form>"""
    url = _pages(tmp_path, offer=f"""<html><body><h1>Connexion</h1><div class=error>Le login et le mot de passe n'ont pas été
reconnus. Impossible de se connecter</div>{login}<a href="lost.html">Mot de passe perdu</a></body></html>""",
                 lost=f"""<html><body>{login}<h1>Mot de passe perdu</h1><form onsubmit="location.href='asked.html?' +
encodeURIComponent(document.getElementById('i').value); return false;"><label for=i>Identifiant (email)</label><input id=i>
<input type=submit value="Recevoir mon mot de passe"></form></body></html>""",
                 asked="<html><body><h1>Un email vous a été envoyé</h1></body></html>")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("lp1", url, _job())
    st = _wait(window, "lp1")
    assert st["state"] == "needs_link" and "Link from the email" in st["message"], st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "waiting_link"
    assert window.pages["lp1"].url.endswith("asked.html?" + AP["email"].replace("@", "%40")), window.pages["lp1"].url
    window.open("lp2", url, _job(dry_run=True))  # a dry run never asks a real website for anything
    assert _wait(window, "lp2")["state"] != "needs_link"


def test_a_reset_page_sets_the_new_password_only(tmp_path, window):
    """Arkéa (20 Nov 2026): the emailed link opens a page setting a new password, under the website's header sign-in
    (Identifiant + Mot de passe + 'Se connecter'). Only 'Nouveau' and 'Confirmer' take the app's password, and the
    page's own button is pressed, never the header's sign-in."""
    from jobfinder.apply import account, load_accounts, set_account, site_of
    url = _pages(tmp_path, offer="""<html><head><title>Réinitialisation du mot de passe</title></head><body>
<form onsubmit="return false;"><label for=hl>Identifiant (email)</label><input id=hl><label for=hp>Mot de passe</label>
<input id=hp type=password><input type=submit value="Se connecter" onclick="location.href='header.html'"></form>
<h1>Modifier mon mot de passe</h1><form onsubmit="location.href = 'done.html?' + (document.getElementById('n').value ===
document.getElementById('c').value) + (document.getElementById('hp').value === '') + (document.getElementById('hl').value === '');
return false;"><label for=n>Nouveau mot de passe</label><input id=n type=password><label for=c>Confirmer le mot de passe</label>
<input id=c type=password><input type=submit value="Enregistrer mon nouveau mot de passe"></form>
<a href="signup.html">Je me crée un espace candidat</a></body></html>""",
                 done="<html><body><h1>Votre mot de passe a bien été modifié</h1></body></html>")
    acct = account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="wrong_password")
    from jobfinder import claude_forms  # Sorbonne: its 'create an account' button, remembered, is also on that page
    claude_forms.learn(site_of(url), buttons={"create_account": "Je me crée un espace candidat"})
    window.open("rs1", url, _job())
    st = _wait(window, "rs1")
    assert window.pages["rs1"].url.endswith("done.html?truetruetrue"), (window.pages["rs1"].url, st)
    assert st["state"] == "account_ready" and load_accounts(tmp_path / "accounts.json")[site_of(url)]["password"] == acct["password"]


def test_the_terms_shown_after_the_account_form_are_accepted(tmp_path, window):
    """SNCF (20 Nov 2026): 'Enregistrer' on the account form, then the website's CGU with 'J'accepte': the account exists
    only once accepted. The user allowed terms for their accounts; their data-protection mailbox in the text is never
    taken for 'apply by email'."""
    from jobfinder.apply import load_accounts, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Créer votre compte</h1><form onsubmit="location.href='cgu.html'; return false;">
<label for=n>NOM*</label><input id=n required><label for=p>Prénom*</label><input id=p required><label for=e>Email*</label>
<input id=e type=email required><label for=e2>Ressaisir l'email*</label><input id=e2 type=email required>
<label for=w>Mot de passe**</label><input id=w type=password required><label for=w2>Ressaisir le mot de passe**</label>
<input id=w2 type=password required><input type=button value=Retour><input type=submit value=Enregistrer></form></body></html>""",
                 cgu="""<html><body><p>En sélectionnant « J'accepte », vous confirmez avoir lu et acceptez l'ensemble des CGU du site.
Contact : donneespersonnellesrecrutement@sncf.fr</p><button onclick="location.href='made.html'">J'accepte</button></body></html>""",
                 made="<html><body><h1>Votre compte a été créé</h1></body></html>")
    window.open("cg1", url, _job(allow_terms=True))
    st = _wait(window, "cg1")
    assert st["state"] == "account_ready", st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "created"


def test_an_account_whose_email_is_not_validated_asks_the_email_again_once(tmp_path, window):
    """Amundi (20 Nov 2026): signed in, the website says the email address is not validated yet and its email never came.
    Its 'Envoyer le mail à nouveau' is pressed once and the app waits for the link (never signs in again and again)."""
    from jobfinder.apply import account, load_accounts, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Connexion</h1><form onsubmit="location.href='unvalidated.html'; return false;">
<label for=e>Identifiant</label><input id=e><label for=p>Mot de passe</label><input id=p type=password>
<input type=submit value="Se connecter"></form></body></html>""",
                 unvalidated="""<html><body><form onsubmit="return false;"><label for=e>Identifiant</label><input id=e>
<label for=p>Mot de passe</label><input id=p type=password><input type=submit value="Se connecter"></form>
<p>Votre adresse e-mail n'a pas encore été validée. Veuillez cliquer sur le lien contenu dans l'e-mail que nous vous avons envoyé.</p>
<button onclick="document.title = 'sent ' + (+document.title.split(' ')[1] + 1 || 1)">Envoyer le mail à nouveau</button></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="sent")
    window.open("rv1", url, _job())
    st = _wait(window, "rv1")
    assert st["state"] == "needs_link" and "email asked again" in " ".join(st["steps"]), st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "waiting_link"


def test_a_password_refused_inside_a_frame_is_seen(tmp_path, window):
    """SNCF (20 Nov 2026): 'Postuler' opens a pop-up whose sign-in is a frame of another website; the refusal is said
    there. It was not seen: the app pressed 'Postuler' again and said the application did not open."""
    from jobfinder.apply import account, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Technicien</h1><button onclick="document.getElementById('pop').innerHTML =
'<iframe src=login3.html style=width:600px;height:400px></iframe>'">Postuler</button><div id=pop></div></body></html>""",
                 login3="""<html><body><h2>Connexion</h2><div id=err></div><form onsubmit="document.getElementById('err').innerText =
'Votre email ou votre mot de passe n\u2019est pas valide. Veuillez recommencer.'; return false;"><label for=e>Email*</label>
<input id=e type=email><label for=p>Mot de passe*</label><input id=p type=password><a href=lost3.html>Mot de passe oublié ?</a>
<button type=submit>S'identifier</button></form></body></html>""",
                 lost3="""<html><body><h2>Mot de passe oublié</h2><form onsubmit="document.body.innerHTML = '<h2>Email envoyé</h2>';
return false;"><label for=m>Email</label><input id=m type=email><button type=submit>Envoyer</button></form></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("fr1", url, _job())
    st = _wait(window, "fr1")
    assert st["state"] == "needs_link", "\n".join(st.get("steps", []))


def test_after_signing_in_the_offer_s_postuler_is_pressed_again(tmp_path, window):
    """CNRS (19 Nov 2026): 'Postuler' -> sign-in -> back to the offer; its 'Postuler' had been pressed before the sign-in
    and was never pressed again. Signed in, it leads to the form."""
    from jobfinder.apply import account, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Ingénieur d'études</h1><a href="#" onclick="location.href =
(sessionStorage.getItem('in') ? 'form.html' : 'login2.html'); return false;">Postuler</a></body></html>""",
                 login2="""<html><body><h1>Connexion</h1><form onsubmit="sessionStorage.setItem('in', '1'); location.href='offer.html';
return false;"><label for=e>Adresse e-mail</label><input id=e type=email><label for=p>Mot de passe</label>
<input id=p type=password><button type=submit>Se connecter</button></form></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("rp1", url, _job())
    st = _wait(window, "rp1")
    assert st["state"] == "filled", st
    assert [x for x in st["steps"] if x == "'Postuler'"] == ["'Postuler'", "'Postuler'"], st["steps"]


def test_signed_in_with_the_user_s_account_an_ai_reading_of_an_account_form_is_not_believed(tmp_path, window, monkeypatch):
    """IBM (26 Nov 2026): signed in with the user's account, 'Apply now' again: the next page (an identity check) was read by
    an AI as an account form, and the app said 'click the website's button that creates the account'. Signed in with an
    account the user has, the rules seeing no account form there: the page is the user's to finish, nothing filled."""
    import json
    from jobfinder import claude_forms as cf
    from jobfinder.apply import account, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Data Scientist</h1><a href="#" onclick="location.href =
(sessionStorage.getItem('in') ? 'verify.html' : 'login2.html'); return false;">Apply now</a></body></html>""",
                 login2="""<html><body><h1>Sign in</h1><form onsubmit="sessionStorage.setItem('in', '1'); location.href='offer.html';
return false;"><label for=e>Email</label><input id=e type=email><label for=p>Password</label>
<input id=p type=password><button type=submit>Sign in</button></form></body></html>""",
                 verify="""<html><body><h1>Verify it's you</h1><p>We will send a code to the email address of your IBMid.</p>
<label for=m>Email</label><input id=m type=email value=""><button onclick="location.href='created.html'">Continue</button>
</body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")

    class Block:
        type = "text"

        def __init__(self, t):
            self.text = t

    class Client:
        def __init__(self, api_key):
            self.beta = self
            self.messages = self

        def create(self, **kw):
            text = kw["messages"][0]["content"]
            key = next((line.split("key=")[1].split(" text=")[0].strip("'\"") for line in text.splitlines()
                        if "Continue" in line and "key=" in line), "")
            r = type("R", (), {})()
            r.stop_reason, r.content = "end_turn", [Block(json.dumps({"page_kind": "sign_up", "fields": [], "button": key,
                                                                       "button_role": "create_account"}))]
            return r
    monkeypatch.setattr(cf.anthropic, "Anthropic", Client)
    window.open("ib1", url, _job(ai_key="sk-ant-test"))
    st = _wait(window, "ib1")
    assert st["state"] == "needs_user" and st["message"].startswith("Signed in with your account"), st
    assert "Verify it's you" in st["message"] and not st.get("filled"), st
    assert not any(x.startswith("creating the account") for x in st["steps"]), st["steps"]


def test_a_link_from_the_email_sets_the_account_s_password_in_the_window(tmp_path, window):
    """MAIF / Arkéa (19 Nov 2026): the website made its own password and emailed a link to set one. The user pastes the
    link in the app: the window opens it, types the password the app made for the website, and the account is ready."""
    from jobfinder.apply import account, load_accounts, set_account, site_of
    (tmp_path / "offer.html").write_text("<html><body><h1>Offre</h1></body></html>", encoding="utf-8")
    (tmp_path / "reset.html").write_text("""<html><head><title>Réinitialisation du mot de passe</title></head><body>
<h1>Modifier mon mot de passe</h1><form action="done.html"><label for=a>Nouveau mot de passe *</label><input id=a name=a type=password>
<label for=b>Confirmer le mot de passe *</label><input id=b name=b type=password>
<input type=submit value="Enregistrer mon nouveau mot de passe"></form></body></html>""", encoding="utf-8")
    (tmp_path / "done.html").write_text("<html><body><h1>Votre mot de passe a bien été modifié.</h1></body></html>",
                                        encoding="utf-8")
    url = (tmp_path / "offer.html").as_uri()
    acct = account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="waiting_link")
    window.open("lk0", url, _job())
    _wait(window, "lk0")
    window.open_link("lk0", (tmp_path / "reset.html").as_uri(), _job())
    st = _wait(window, "lk0", busy=("opening", "working"))
    assert st["state"] == "account_ready", st
    a = load_accounts(tmp_path / "accounts.json")[site_of(url)]
    assert a["state"] == "created" and a["password"] == acct["password"]


def test_a_link_whose_click_opens_nothing_is_followed_and_a_menu_join_us_never_pressed(tmp_path, window):
    """Hardis (19 Nov 2026): 'Postuler à l'offre' opens Cornerstone in a new tab the browser held back; the app then pressed
    the menu's 'Join us'. Now the link's address is opened, and a 'Join us' in the website's menu is never an apply button."""
    from jobfinder.apply import apply_rank
    url = _pages(tmp_path, offer="""<html><body><header><nav><button>Join us</button></nav></header><h1>Technicien</h1>
<a href="form.html" target="_blank" onclick="return false;">Postuler à l'offre</a></body></html>""")
    window.open("hd1", url, _job())
    st = _wait(window, "hd1")
    assert st["state"] == "filled" and "'Join us'" not in st["steps"], st
    assert apply_rank({"tag": "button", "text": "Join us", "nav": True}) is None
    assert apply_rank({"tag": "button", "text": "Rejoins-nous !", "nav": False}) == 4


def test_a_403_page_with_a_return_address_means_sign_in_first(tmp_path, window):
    """CNRS (19 Nov 2026): 'Postuler' without being signed in shows /Erreur/Erreur403.aspx?ReturnUrl=...: not a block,
    a sign-in to make."""
    url = _pages(tmp_path, offer="<html><body><h1>Ingénieur</h1><a href='err.html?ReturnUrl=/Candidater'>Postuler</a></body></html>",
                 err="""<html><head><title>Erreur 403</title></head><body><h1>Accès refusé</h1>
<a href="login.html">Se connecter</a></body></html>""")
    (tmp_path / "login.html").write_text(LOGIN, encoding="utf-8")
    window.open("r403", url, _job(dry_run=True))
    st = _wait(window, "r403")
    assert st["state"] == "dry_run" and st["wall"] == "sign_in", st


def test_a_postuler_that_opens_a_menu_is_no_dead_link(tmp_path, window):
    """Alstom (19 Nov 2026): 'Postuler »' links to the home page but opens a menu; the app went to the home page. A link is
    followed by its address only when its click changed nothing on the page."""
    (tmp_path / "home.html").write_text("<html><body><h1>Home</h1></body></html>", encoding="utf-8")
    url = _pages(tmp_path, offer="""<html><body><h1>Ingénieur</h1><a href="home.html" onclick="document.getElementById('m')
.style.display='block'; return false;">Postuler »</a><div id=m style="display:none"><a href="form.html">Apply Now</a></div></body></html>""")
    window.open("al1", url, _job())
    st = _wait(window, "al1")
    assert st["state"] == "filled", st


def test_a_job_title_is_never_the_civility():
    """Siemens (20 Nov 2026): 'Current / Last position title' and 'Job Title' were taken for the civility (M./Mme)."""
    assert field_kind(F("Current / Last position title *")) == "current_position" and field_kind(F("Job Title")) is None
    assert field_kind(F("Titre du poste")) is None
    assert field_kind(F("Title")) == "civility" and field_kind(F("Civilité")) == "civility"


def test_create_an_account_by_typing_the_details_not_with_a_cv(tmp_path, window):
    """Siemens (20 Nov 2026): 'Already registered?' beside 'Create an account using any of the following options: Upload
    file | Self-complete'. Without an account, 'Self-complete' (never the CV upload) opens the account form."""
    url = _pages(tmp_path, offer="""<html><body><h2>Already registered?</h2><form onsubmit="return false;"><label for=e>Email</label>
<input id=e type=email><label for=p>Password</label><input id=p type=password><button type=submit>Login</button></form>
<h2>Create an account using any of the following options:</h2><a href="upload.html">Upload file</a>
<a href="register.html">Self-complete</a></body></html>""",
                 register="""<html><body><form onsubmit="return false;"><label for=f>First Name *</label><input id=f>
<label for=l>Last Name *</label><input id=l><label for=m>Email *</label><input id=m type=email>
<label for=w>Password *</label><input id=w type=password><label for=w2>Confirm password *</label><input id=w2 type=password>
<button type=submit>Continue</button></form></body></html>""")
    window.open("sc1", url, _job(accounts_only=True))
    st = _wait(window, "sc1")
    assert window.pages["sc1"].url.endswith("register.html"), st
    assert "no account on this website yet: opening 'create an account'" in st["steps"], st


def test_a_privacy_statement_before_the_account_form_is_accepted_when_allowed(tmp_path, window):
    """3DS (Taleo, 20 Nov 2026): 'New User' shows the applicants' privacy statement with 'I Accept' / 'I Decline' before
    the account form. Accepted when the user allowed terms; never in a dry run, never 'I Decline'."""
    url = _pages(tmp_path, offer="""<html><body><h2>Privacy statement</h2><p>Please read our privacy policy for applicants: your
personal data is processed for recruitment.</p><input type=button value="I Accept" onclick="location.href='register.html'">
<input type=button value="I Decline" onclick="location.href='declined.html'"></body></html>""",
                 register="""<html><body><h2>Create an account</h2><form onsubmit="return false;"><label for=u>User Name</label>
<input id=u><label for=p>Password</label><input id=p type=password><label for=p2>Re-enter Password</label>
<input id=p2 type=password><label for=e>Email Address</label><input id=e type=email><button type=submit>Register</button>
</form></body></html>""")
    window.open("ps1", url, _job(dry_run=True))
    assert _wait(window, "ps1")["state"] != "dry_run" or not window.pages["ps1"].url.endswith("register.html")
    window.open("ps2", url, _job(dry_run=True, allow_terms=True))
    st = _wait(window, "ps2")
    assert not window.pages["ps2"].url.endswith("register.html"), st  # a dry run accepts nothing
    window.open("ps3", url, _job(allow_terms=True, accounts_only=True))
    st = _wait(window, "ps3")
    assert "the website's terms accepted (you allowed it for your accounts)" in st["steps"], st
    assert "declined" not in window.pages["ps3"].url, st


def test_the_user_s_own_email_is_never_an_offer_s_mailbox():
    """Mitsubishi Electric (20 Nov 2026): signed in, the page shows the account's email beside 'Contact': the app said
    'apply by email: write to <the user's own address>'."""
    from jobfinder.apply import by_email
    scans = [(None, {"buttons": [], "mails": [{"addr": "me@acme.org", "before": "Envoyez votre CV et votre lettre de candidature à"}]})]
    assert by_email(scans) == "me@acme.org" and by_email(scans, ("me@acme.org",)) == ""
    scans[0][1]["buttons"] = [{"text": "Postuler par mail", "href": "mailto:ME@acme.org"}]
    assert by_email(scans, ("me@acme.org",)) == ""


def test_the_questions_many_forms_ask_are_answered_from_the_settings():
    """BlaBlaCar on Lever, 20 Nov 2026: 'What are your salary expectations?', 'Are you based in Paris or ready to
    relocate?', 'Are you fluent in English?' were left empty. The user's answers (Settings) fill them; a question about the
    current salary, travel or another city is never answered for them."""
    from jobfinder.apply import pick_option
    v = form_values({**AP, "salary_expectation": "38000", "availability": "immediately", "english_level": "C2"})
    assert v["salary"] == "38000" and v["availability"] == "Immédiatement" and v["english"] == "Bilingue (C2)"
    assert field_kind(F("What are your salary expectations for this role? (gross annual, EUR)")) == "salary"
    assert field_kind(F("Prétentions salariales")) == "salary" and field_kind(F("Disponibilité")) == "availability"
    assert field_kind(F("Are you fluent in English?")) == "english" and field_kind(F("Niveau d'anglais")) == "english"
    assert field_kind(F("Are you based in Paris or ready to relocate?")) == "relocation"
    assert pick_option(["", "Yes", "No"], "english", v["english"]) == 1
    assert pick_option(["Sélectionner", "Débutant", "Intermédiaire", "Courant", "Bilingue"], "english", v["english"]) == 4
    assert pick_option(["--", "Dans 3 mois", "Immédiate"], "availability", v["availability"]) == 2
    assert pick_option(["--", "30-35 k€", "35-40 k€", "40-45 k€"], "salary", "38000") == 2
    assert pick_option(["", "Oui", "Non"], "relocation", "yes") == 1


def test_an_application_form_s_questions_and_consent_are_filled_when_allowed(tmp_path):
    """The user's request (20 Nov 2026): pressing 'Open and fill' leaves only the CV and the submit button. The required
    consent box is ticked when allowed; a newsletter box never; the current salary and another city never answered.
    (Lever-like markup: each question and its answers in one block.)"""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Candidature</h1><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>Prénom</label><input id=fn required><label for=ln>Nom</label><input id=ln required>
<label for=em>E-mail</label><input id=em type=email required>
<label for=sa>What are your salary expectations for this role? *</label><input id=sa required>
<label for=cur>Salaire actuel</label><input id=cur>
<label for=sf>Quelles sont vos prétentions salariales ? *</label><input id=sf required>
<div class=q><div>Are you based in Paris or ready to relocate? *</div><ul><li><label><input type=radio name=reloc value=y required>Yes</label></li>
<li><label><input type=radio name=reloc value=n>No</label></li></ul></div>
<div class=q><div>Are you willing to relocate to Lyon?</div><ul><li><label><input type=radio name=lyon value=y>Yes</label></li>
<li><label><input type=radio name=lyon value=n>No</label></li></ul></div>
<label for=en>Are you fluent in English?</label><select id=en><option></option><option>Yes</option><option>No</option></select>
<label for=av>Disponibilité</label><input id=av>
<label for=cv>CV *</label><input id=cv type=file>
<label><input type=checkbox id=gdpr required> J'accepte la politique de confidentialité et le traitement de mes données *</label>
<label><input type=checkbox id=nl> Je souhaite recevoir la newsletter</label>
<button type=submit>Envoyer</button></form></body></html>""", encoding="utf-8")
    ap = {**AP, "salary_expectation": "38000", "availability": "immediately", "english_level": "C2", "city": "Paris"}
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(values=form_values(ap), allow_terms=True), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("""() => { const g = id => document.getElementById(id); return {sa: g('sa').value, sf: g('sf').value, cur: g('cur').value,
            reloc: (document.querySelector('[name=reloc]:checked') || {}).value || null,
            lyon: (document.querySelector('[name=lyon]:checked') || {}).value || null, en: g('en').value, av: g('av').value,
            gdpr: g('gdpr').checked, nl: g('nl').checked, url: location.href}; }""")
        br.close()
    assert st["state"] == "filled", st
    # an English question gets the amount written in English (27 Nov 2026), a French one '38 000 € brut annuel'
    assert got["sa"] == "38,000 EUR gross per year" and got["cur"] == "" and got["reloc"] == "y" and got["lyon"] is None, got
    assert got["sf"] == "38 000 € brut annuel", got
    assert got["en"] == "Yes" and got["av"] == "Immédiatement" and got["gdpr"] and not got["nl"], got
    assert "sent.html" not in got["url"]  # never sent


def test_the_position_the_message_and_answer_radios_are_understood():
    """Aubay, Novencia, Neurones (20 Nov 2026): 'Poste recherché *' takes the offer's title, 'Votre message' the letter, and
    radios that hold the answer itself ('M', 'Immédiate') are chosen like a list's options."""
    from jobfinder.apply import pick_option
    assert field_kind(F("Poste recherché *")) == "position" and field_kind(F("Intitulé du poste")) == "position"
    assert field_kind({**F("Votre message"), "tag": "textarea", "type": "textarea"}) == "cover_letter"
    assert field_kind(F("Nom de l'entreprise")) is None  # still never the user's
    assert pick_option(["", "M"], "civility", "M.") == 1 and pick_option(["", "Mme"], "civility", "M.") is None
    assert pick_option(["", "immédiate"], "availability", "Immédiatement") == 1
    assert pick_option(["", "< 3 mois"], "availability", "Immédiatement") is None


def test_an_offer_inside_a_page_wide_form_opens_its_application_never_one_click(tmp_path, window):
    """Mitsubishi Electric (Talentsoft, ASP.NET, 20 Nov 2026): ONE form holds the whole page (header sign-in, search, the
    offer). Its 'Je postule à cette offre' opens the application form; 'Postuler en un clic' would send the stored profile at
    once: never pressed. On the application page itself (the user's details in the same page-wide form), its submit sends:
    never pressed either."""
    head = """<input type=hidden name=__VIEWSTATE value=x><label for=lg>Identifiant</label><input id=lg>
<label for=pw>Mot de passe</label><input id=pw type=password><input type=submit value="Se connecter"
onclick="this.form.action='login.html'"><label for=kw>Mots clés</label><input id=kw>"""
    url = _pages(tmp_path, offer=f"""<html><body><form method=get action=offer.html>{head}<h1>Ingénieur data</h1><p>Description</p>
<input type=submit value="Je postule à cette offre" onclick="this.form.action='apply.html'">
<input type=submit value="Postuler en un clic" onclick="this.form.action='sent.html'"></form></body></html>""",
                 apply=f"""<html><body><form method=get action=sent.html>{head}<h1>Ma candidature</h1><label for=fn>Prénom</label>
<input id=fn><label for=ln>Nom</label><input id=ln><label for=em>E-mail</label><input id=em type=email>
<input type=submit value="Je postule"></form></body></html>""")
    window.open("wp1", url, _job())
    st = _wait(window, "wp1")
    assert st["state"] == "filled" and "apply.html" in window.pages["wp1"].url, (st, window.pages["wp1"].url)
    assert "Postuler en un clic" not in " ".join(st["steps"])


def test_chronopost_s_phone_civility_and_language_lists_are_understood():
    """Chronopost (20 Nov 2026): 'Téléphone portable de préférence' was taken for a referee's field (préférence), the
    civility radios 'Madame*' 'Monsieur*' (named id_civilite) said nothing, the language and level lists stayed empty."""
    from jobfinder.apply import pick_option
    assert field_kind(F("Téléphone*", placeholder="Téléphone portable de préférence", name="tel_portable")) == "phone"
    assert field_kind({**F(""), "type": "radio", "label": "Monsieur*", "group": "", "name": "id_civilite"}) == "civility"
    assert field_kind(F("Nom du référent")) is None and field_kind(F("Référence de l'offre")) is None
    assert field_kind({**F("Langue 1 et niveau", name="id_langue_1"), "tag": "select"}) == "language"
    v = form_values({**AP, "english_level": "C2"})["language"]
    assert pick_option(["", "Allemand", "Anglais", "Arabe"], "language", v) == 2
    assert pick_option(["niveau", "Bilingue", "Courant", "Opérationnel"], "language", v) == 1


def test_a_remembered_button_is_the_form_s_own_when_two_share_its_text():
    """Inria (20 Nov 2026): the header's 'Se connecter' link and the sign-in form's 'Se connecter' button; the remembered
    'Se connecter' found the header link first, which only reloads the page."""
    from jobfinder.apply import _saved_button
    scan = {"buttons": [{"tag": "a", "text": "Se connecter", "href": "", "submits": False},
                        {"tag": "input", "text": "Se connecter", "href": "", "submits": True}]}
    assert _saved_button(scan, {"buttons": {"sign_in": "Se connecter"}}, "sign_in")["tag"] == "input"


def test_a_gender_list_is_the_civility_but_never_a_contract_type():
    """SNCF (20 Nov 2026): the civility list is named 'Genre' (label in another cell) with 'Madame' / 'Monsieur'."""
    from jobfinder.apply import pick_option
    assert field_kind({**F("", name="NoGenre", elid="Genre"), "tag": "select"}) == "civility"
    assert field_kind(F("Genre de contrat")) is None and field_kind(F("Gender")) == "civility"
    assert pick_option(["", "Madame", "Monsieur", "Ne se prononce pas"], "civility", "M.") == 2
    assert pick_option(["", "Femme", "Homme"], "civility", "M.") == 2
    assert pick_option(["", "Monsieur*"], "civility", "M.") == 1 and pick_option(["", "Madame*"], "civility", "M.") is None  # Chronopost


def test_signed_in_the_application_the_offer_opens_is_kept_and_its_sections_opened(tmp_path, window):
    """CNRS and SNCF (20 Nov 2026). CNRS: once signed in, 'Postuler' opens the application page; the app went 'back to the
    offer' as after a sign-in that lands on the account's dashboard. SNCF: once signed in, the application shows in a frame
    over the offer, in sections ('Ouvrir Vos informations d'identité'): the app pressed 'Postuler' behind it again."""
    from jobfinder.apply import account, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Technicien</h1><button onclick="document.getElementById('pop').innerHTML =
(sessionStorage.getItem('in') ? '<iframe src=sections.html style=width:700px;height:500px></iframe>' :
'<iframe src=login4.html style=width:600px;height:400px></iframe>')">Postuler</button><div id=pop></div></body></html>""",
                 login4="""<html><body><h2>Connexion</h2><form onsubmit="sessionStorage.setItem('in', '1');
location.href='sections.html'; return false;"><label for=e>Email*</label><input id=e type=email><label for=p>Mot de passe*</label>
<input id=p type=password><button type=submit>S'identifier</button></form></body></html>""",
                 sections="""<html><body><h2>Vous candidatez à l'offre suivante</h2><table><tr><td><a href="identity.html"
title="Ouvrir Vos informations d'identité"><img alt="" style="display:inline-block;width:20px;height:20px"></a></td><td><b>Vos informations d'identité</b></td><td>INCOMPLET</td></tr>
<tr><td><a href="cv.html" title="Ouvrir Votre CV"><img alt="" style="display:inline-block;width:20px;height:20px"></a></td><td>Votre CV</td><td>INCOMPLET</td></tr></table></body></html>""",
                 identity="""<html><body><h2>Vous candidatez à l'offre suivante</h2><form onsubmit="return false;">
<label for=n>Nom (*)</label><input id=n><label for=pr>Prénom (*)</label><input id=pr><label for=t>Téléphone (*)</label><input id=t>
<button type=submit>Enregistrer</button></form></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created")
    window.open("sx1", url, _job())
    st = _wait(window, "sx1")
    assert st["state"] == "filled" and "phone" in st["filled"], st["steps"]
    assert "opening the application's section 'Ouvrir Vos informations d'identité'" in st["steps"], st["steps"]


def test_current_position_location_and_phone_code_are_filled():
    """20 Nov 2026 test on every website: 'Current position *' (26 forms), 'Location (City)*', 'Current Location' and the
    phone's country code were left empty. A company's own location and name stay empty."""
    from jobfinder.apply import pick_option
    v = form_values({**AP, "current_position": "Machine Learning Engineer", "country": "France"})
    assert v["current_position"] == "Machine Learning Engineer" and v["phone_code"] == "+33"
    assert field_kind(F("Current position *")) == "current_position" and field_kind(F("Poste actuel *")) == "current_position"
    assert field_kind(F("Location (City)*")) == "city" and field_kind(F("Current Location")) == "city"
    assert field_kind(F("Company location")) is None and field_kind(F("Nom de l'entreprise actuelle")) == "current_company"
    assert field_kind(F("Indicatif du pays/territoire*")) == "phone_code"
    assert pick_option(["", "Allemagne (+49)", "France (+33)", "Guyane française (+594)"], "phone_code", "+33") == 2


def test_combobox_lists_are_chosen_from_their_own_options(tmp_path):
    """Greenhouse (Artefact, 20 Nov 2026): 'Country' and the consents 'Personal Data*' / 'Resume Data*' are comboboxes: a
    list opens on a click. The app typed text, which they do not keep, and its options were read from another list of
    the page (the phone's hidden list of countries). Now: the opened list's option; a consent only when allowed."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    combo = lambda cid, label, opts: f"""<div class=select__container><label id={cid}-l for={cid}>{label}</label>
<input id={cid} role=combobox aria-labelledby={cid}-l aria-controls={cid}-lb required onclick="document.getElementById('{cid}-lb').style.display='block'">
<span class=select__single-value id={cid}-v></span><ul id={cid}-lb role=listbox style="display:none">""" + "".join(
        f"""<li role=option onclick="document.getElementById('{cid}-v').textContent=this.textContent;this.parentNode.style.display='none'">{o}</li>"""
        for o in opts) + "</ul></div>"
    (tmp_path / "offer.html").write_text(f"""<html><body><h1>Apply</h1><form onsubmit="return false;">
<ul role=listbox style="display:none"><li role=option>Afghanistan+93</li><li role=option>France+33</li></ul>
<label for=fn>First Name</label><input id=fn required><label for=ln>Last Name</label><input id=ln required>
<label for=em>Email</label><input id=em type=email required>
{combo("country", "Country*", ["Belgium", "France", "Germany"])}
{combo("q1", "Personal Data*", ["I accept and agree to the privacy policy.", "I do not agree"])}
{combo("q2", "Are you looking for a 6-month internship?*", ["Yes", "No"])}
{combo("q3", "GDPR Notice*", ["Acknowledge"])}
{combo("q4", "I certify that the information provided in this application is true and complete.*", ["No", "Yes, I certify"])}
{combo("q5", "I consent to receive job alerts and marketing communications*", ["Yes", "No"])}
{combo("q6", "In what cities are you available to work?*", ["New York", "Paris", "Singapore"])}
{combo("q7", "Review Valtech Recruitment Privacy Policy*", ["Valtech Recruitment Notice"])}
<label for=cv>Resume/CV*</label><input id=cv type=file><button type=submit>Submit application</button></form></body></html>""",
                                          encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        out = {}
        for allow in (False, True):
            page = br.new_page()
            page.goto((tmp_path / "offer.html").as_uri())
            page, st = drive(page, _job(allow_terms=allow), accounts_path=tmp_path / "accounts.json")
            out[allow] = [page.inner_text(f"#{c}-v") for c in ("country", "q1", "q2", "q3", "q4", "q5", "q6", "q7")]
        br.close()
    # 27 Nov 2026 (Greenhouse, Datadog): an acknowledgement ('GDPR Notice': 'Acknowledge') and an attestation ('I certify…')
    # are consents too; a marketing list never; 'In what cities are you available to work?': the user's city; a privacy
    # list with one answer (Valtech: 'Valtech Recruitment Notice'): that one
    assert out[False] == ["France", "", "", "", "", "", "Paris", ""], out
    assert out[True] == ["France", "I accept and agree to the privacy policy.", "", "Acknowledge", "Yes, I certify", "", "Paris",
                         "Valtech Recruitment Notice"], out
    from jobfinder.apply import _consent_choice
    assert _consent_choice(["No"]) is None and _consent_choice(["I do not agree"]) is None and _consent_choice(["Yes", "No"]) == 1


def test_a_consent_list_after_a_form_rebuilt_by_the_cv_reading_is_still_answered(tmp_path):
    """Datadog (27 Nov 2026): the CV read by the website, its form rebuilt with one field more; the app typed the details
    again, then answered the consent lists with the marks of its reading before - they led elsewhere: the consent 'I
    understand my application will be processed in accordance with Datadog's Candidate Privacy Policy' left empty. The fix
    (the page read again after typing the details again) was checked on Datadog's live form; this page, simpler than
    Greenhouse's lists, keeps the case answered."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    fields = ('<label for=fn>First Name*</label><input id=fn required><label for=ln>Last Name*</label><input id=ln required>'
              '<label for=em>Email*</label><input id=em type=email required>')
    (tmp_path / "offer.html").write_text(f"""<html><body><h1>Apply</h1><form onsubmit="return false;">
<label for=cv>Resume/CV*</label><input id=cv type=file required onchange="reading()"><div id=box>{fields}</div>
<div class=select__container><label id=q-l for=q>I understand my application will be processed in accordance with the
Candidate Privacy Policy.*</label><input id=q role=combobox aria-labelledby=q-l aria-controls=q-lb required
onclick="document.getElementById('q-lb').style.display='block'"><span class=select__single-value id=q-v></span>
<ul id=q-lb role=listbox style="display:none"><li role=option onclick="document.getElementById('q-v').textContent=this.textContent;
this.parentNode.style.display='none'">Yes</li><li role=option onclick="document.getElementById('q-v').textContent=this.textContent;
this.parentNode.style.display='none'">No</li></ul></div><button type=submit>Submit application</button></form><script>
function reading() {{
  document.querySelectorAll('#box input').forEach(i => i.disabled = true);
  setTimeout(() => {{ document.getElementById('box').innerHTML = `{fields}` + '<label for=ph>Phone</label><input id=ph>'; }}, 3000);
}}</script></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(cv_path=str(cv), allow_terms=True), accounts_path=tmp_path / "accounts.json")
        chosen, first = page.inner_text("#q-v"), page.input_value("#fn")
        br.close()
    assert first == AP["first_name"] and chosen == "Yes", (first, chosen, st)


_QUESTIONS_PAGE = """<html><body><h1>Candidature</h1><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>Prénom *</label><input id=fn required><label for=em>E-mail *</label><input id=em type=email required>
<fieldset><legend>QNUM What is your German level? *</legend>
<label><input type=radio name=fr value=b2 required> B2 (Upper intermediate)</label>
<label><input type=radio name=fr value=c2 required> C2 (Native)</label></fieldset>
<label for=xp>QNUM Combien d'années d'expérience avez-vous en Java ? *</label><input id=xp required>
<label for=pv>Quelle est votre mobilité géographique ? *</label><select id=pv required><option value="">Sélectionner</option>
<option>Paris</option><option>Île-de-France</option><option>France entière</option></select>
<label for=why>Pourquoi nous rejoindre ? *</label><textarea id=why required></textarea>
<label><input type=checkbox id=ok required> J'accepte la politique de confidentialité *</label>
<button type=submit>Envoyer</button></form></body></html>"""


def test_the_user_s_answers_to_unknown_questions_are_remembered_and_filled_on_the_next_website(tmp_path, monkeypatch):
    """27 Nov 2026: questions no rule knows ('What is your German level?', 'Combien d'années d'expérience en Java ?', 'Quel est votre
    préavis ?') were left to the user on every website. Their answers, given once, are kept on this computer and filled on
    the next website asking the same (another numbering, a '*'), never a consent, never a long text."""
    from playwright.sync_api import sync_playwright
    from jobfinder import apply as ap
    store = tmp_path / "answers.json"
    monkeypatch.setattr(ap, "ANSWERS_FILE", store)
    (tmp_path / "a.html").write_text(_QUESTIONS_PAGE.replace("QNUM", "Q 1/3 :"), encoding="utf-8")
    (tmp_path / "b.html").write_text(_QUESTIONS_PAGE.replace("QNUM", "Q 2/4 :"), encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "a.html").as_uri())
        # the user answers on the first website (and writes a motivation, ticks the consent)
        page.check("input[name=fr][value=c2]")
        page.fill("#xp", "3 ans")
        page.select_option("#pv", label="Île-de-France")
        page.fill("#why", "Parce que " + "votre équipe fait de la recherche appliquée. " * 5)
        page.check("#ok")
        assert ap.remember_answers(page, "a.fr") == 3
        kept = json.loads(store.read_text(encoding="utf-8"))
        assert sorted(v["answer"] for v in kept.values()) == ["3 ans", "C2 (Native)", "Île-de-France"], kept
        assert not any("confidentialit" in k or "rejoindre" in k for k in kept), kept  # never a consent, a long text
        # the next website asks the same questions: filled with the user's answers, the rest left to the user
        page.goto((tmp_path / "b.html").as_uri())
        page, st = ap.drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("""() => ({fr: (document.querySelector('input[name=fr]:checked') || {}).value, xp: xp.value,
                                       pv: pv.options[pv.selectedIndex].text, why: why.value, ok: ok.checked})""")
        br.close()
    assert "remembered" in st["filled"], st
    assert got == {"fr": "c2", "xp": "3 ans", "pv": "Île-de-France", "why": "", "ok": False}, got


def test_the_result_names_the_required_questions_still_empty(tmp_path, window, monkeypatch):
    """27 Nov 2026: 'filled' said nothing of the required questions left empty. The result names them now; Teamtailor's
    hidden 'Email address without domain' (a trap for robots) is never one of them."""
    from jobfinder import apply as ap
    monkeypatch.setattr(ap, "ANSWERS_FILE", tmp_path / "answers.json")
    url = _pages(tmp_path, offer=_QUESTIONS_PAGE.replace("QNUM", "").replace(
        "<button type=submit>", "<label for=hp>Email address without domain</label><input id=hp required><button type=submit>"))
    window.open("sl1", url, _job())
    st = _wait(window, "sl1")
    assert st["state"] == "filled" and "Still to answer (5)" in st["message"], st
    assert "What is your German level?" in st["left"] and "Pourquoi nous rejoindre ?" in st["left"], st
    assert not any("without domain" in x for x in st["left"]), st


def test_continue_keeps_the_answers_the_user_gave_in_the_window(tmp_path, window, monkeypatch):
    """'Continue' after the user answered in the window: their answers to the questions no rule knows are kept."""
    from jobfinder import apply as ap
    store = tmp_path / "answers.json"
    monkeypatch.setattr(ap, "ANSWERS_FILE", store)
    # the user's typing, played by the page itself once the app is done
    page = _QUESTIONS_PAGE.replace("QNUM", "").replace("</form>", """</form><script>setTimeout(() => {
      document.getElementById('xp').value = '5 ans'; }, 2500)</script>""")
    url = _pages(tmp_path, offer=page)
    window.open("ct1", url, _job())
    _wait(window, "ct1")
    import time
    time.sleep(3)
    window.resume("ct1", _job())
    st = _wait(window, "ct1")
    assert any("remembered for the next websites" in x for x in st["steps"]), st
    kept = json.loads(store.read_text(encoding="utf-8"))
    assert [v["answer"] for v in kept.values()] == ["5 ans"], kept


def test_the_offer_s_letter_pdf_goes_into_the_letter_field_and_the_cv_into_the_cv_field(tmp_path, window):
    """CNRS (20 Nov 2026): 'Votre CV *' and 'Votre Lettre de Motivation *' are both files. The CV chosen for the offer and
    the offer's cover letter (its PDF, written in the app) go each into its own field; never sent."""
    cv, letter = tmp_path / "cv.pdf", tmp_path / "letter.pdf"
    cv.write_bytes(b"%PDF-1.4 cv")
    letter.write_bytes(b"%PDF-1.4 letter")
    url = _pages(tmp_path, offer="""<html><body><h1>Formulaire de candidature</h1><form onsubmit="location.href='sent.html'; return false;">
<label for=cv>Ajouter un CV depuis mon ordinateur</label><input id=cv type=file onchange="document.title += ' cv:' + this.files[0].name">
<label for=lm>Ajouter une lettre de motivation depuis mon ordinateur</label>
<input id=lm type=file onchange="document.title += ' lm:' + this.files[0].name"><button type=submit>Envoyer</button></form></body></html>""")
    window.open("lt1", url, _job(cv_path=str(cv), letter_path=str(letter)))
    st = _wait(window, "lt1")
    assert st["state"] == "filled" and set(st["filled"]) >= {"cv", "letter"}, st
    assert "CV attached" in st["steps"] and "cover letter attached" in st["steps"], st["steps"]


def test_greenhouse_questions_algolia():
    """Algolia on Greenhouse (20 Nov 2026): 'What is your preferred first name?' ('preferred' held 'referred': a referee's
    field), 'How did you initially hear about this job?', sponsorship asked in a text box, a required 'Acknowledged'."""
    from jobfinder.apply import _CONSENT, _kinds_said
    assert field_kind(F("What is your preferred first name?*")) == "first_name" and field_kind(F("Referred by")) is None
    assert field_kind(F("How did you initially hear about this job?*")) == "how_heard"
    assert _kinds_said("will you now, or in the future, require sponsorship for employment visa status?", "textarea") == ["sponsorship"]
    assert _kinds_said("tell us about your last project", "textarea") == []
    assert _CONSENT.search("Guidelines for using AI in our interviewing process * Acknowledged")


def test_a_hidden_consent_box_marked_required_by_aria_is_ticked_when_allowed(tmp_path):
    """Orange (Phenom, 20 Nov 2026): '* J'accepte de transmettre mes données de candidature...', the star first, required
    by aria-required, the box itself hidden under a styled one."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Vous postulez</h1><form onsubmit="return false;">
<label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln><label for=em>E-mail</label><input id=em type=email>
<span style="position:relative"><input type=checkbox id=dp aria-required=true aria-labelledby=dp-l
style="position:absolute;opacity:0;width:0;height:0"><span id=dp-l>* J’accepte de transmettre mes données de candidature aux
équipes de recrutement.</span></span><label><input type=checkbox id=nl> Recevoir les offres par e-mail</label>
<label for=cv>CV</label><input id=cv type=file><button type=submit>Postuler</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(allow_terms=True), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("() => [document.getElementById('dp').checked, document.getElementById('nl').checked]")
        br.close()
    assert st["state"] == "filled" and got == [True, False], (st, got)


def test_a_menu_apply_link_back_to_the_job_list_is_never_pressed(tmp_path, window):
    """Michelin (20 Nov 2026): the menu's 'Apply' links to the job list above the offer (/jobs, the offer being
    /jobs/analyst); the offer's own 'Apply' goes to its application. The app pressed the menu's first, in a loop."""
    (tmp_path / "jobs").mkdir()
    (tmp_path / "jobs" / "analyst.html").write_text("""<html><body><nav><a href="../jobs">Apply</a></nav><h1>Analyst</h1>
<p>Description</p><a href="../form.html">Apply</a></body></html>""", encoding="utf-8")
    (tmp_path / "jobs.html").write_text("<html><body><h1>All jobs</h1></body></html>", encoding="utf-8")
    _pages(tmp_path)
    window.open("up1", (tmp_path / "jobs" / "analyst.html").as_uri(), _job())
    st = _wait(window, "up1")
    assert st["state"] == "filled" and window.pages["up1"].url.endswith("form.html"), (st, window.pages["up1"].url)


def test_a_place_search_gets_its_suggestion_chosen(tmp_path):
    """Lever (20 Nov 2026, 6 companies): 'Current location' is a search that suggests places on a key typed; without one
    chosen the field counts as empty. The city typed, then its suggestion clicked."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Apply</h1><form onsubmit="return false;">
<label for=fn>Full name</label><input id=fn required><label for=em>Email</label><input id=em type=email required>
<label for=loc>Current location ✱</label><input id=loc name=location required onkeyup="document.querySelector('.dropdown-results').innerHTML =
this.value.length > 2 ? '<div>Paris, TX, USA</div><div>Paris, Île-de-France, FRA</div>'.replace('<div>Paris, TX', '<div>Lyon') : ''">
<input type=hidden id=chosen><div class=dropdown-results onclick="document.getElementById('chosen').value = event.target.textContent"></div>
<label for=cv>Resume</label><input id=cv type=file><button type=submit>Submit application</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(values={**form_values(AP), "city": "Paris"}), accounts_path=tmp_path / "accounts.json")
        chosen = page.input_value("#chosen")
        br.close()
    assert st["state"] == "filled" and chosen == "Paris, Île-de-France, FRA", (st, chosen)


def test_workable_headline_and_a_start_date_typed_into_a_masked_field(tmp_path):
    """Workable (fifty-five, 20 Nov 2026): '* Headline' is the current position; '* When will you be available to start
    the role ?' asks a date (MM/DD/YYYY) in a masked field that drops text set at once: available now, today's date, typed
    key by key."""
    import datetime
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    assert field_kind(F("* Headline", name="headline")) == "current_position"
    (tmp_path / "offer.html").write_text("""<html><body><h1>Apply</h1><form onsubmit="return false;">
<label for=fn>First name</label><input id=fn required><label for=em>Email</label><input id=em type=email required>
<label for=hl>* Headline</label><input id=hl name=headline required>
<label for=st>* When will you be available to start the role ?</label><input id=st placeholder="MM/DD/YYYY" required
oninput="if (!this.dataset.k) this.value = ''" onkeydown="this.dataset.k = 1">
<label for=cv>Resume</label><input id=cv type=file><button type=submit>Submit application</button></form></body></html>""", encoding="utf-8")
    ap = {**AP, "current_position": "Machine Learning Engineer", "availability": "immediately"}
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(values=form_values(ap)), accounts_path=tmp_path / "accounts.json")
        got = [page.input_value("#hl"), page.input_value("#st")]
        br.close()
    assert got == ["Machine Learning Engineer", datetime.date.today().strftime("%m/%d/%Y")], (st, got)


def test_a_consent_asked_with_radios_and_a_your_mail_field(tmp_path):
    """STMicroelectronics (20 Nov 2026): the consent is two radios 'Oui, je consens' / 'Non'; Ingeniance: the email field is
    named 'your-mail' only. When allowed, 'Oui, je consens'; never a newsletter's 'Oui'."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    assert field_kind(F("", name="your-mail")) == "email" and field_kind(F("Mailing list")) is None
    (tmp_path / "offer.html").write_text("""<html><body><h1>Candidature</h1><form onsubmit="return false;">
<label for=fn>Prénom</label><input id=fn required><label for=ln>Nom</label><input id=ln required>
<input name=your-mail id=ym required>
<fieldset><legend>Consentement au traitement de vos données personnelles *</legend>
<label><input type=radio name=c value=y>Oui, je consens</label><label><input type=radio name=c value=n>Non</label></fieldset>
<fieldset><legend>Recevoir notre newsletter</legend>
<label><input type=radio name=nl value=y>Oui</label><label><input type=radio name=nl value=n>Non</label></fieldset>
<label for=cv>CV</label><input id=cv type=file><button type=submit>Envoyer</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(allow_terms=True), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("""() => [document.getElementById('ym').value, (document.querySelector('[name=c]:checked') || {}).value || null,
                                      (document.querySelector('[name=nl]:checked') || {}).value || null]""")
        br.close()
    assert got == [AP["email"], "y", None], (st, got)


def test_eightfold_readonly_radios_its_group_label_and_a_privacy_window_over_the_form(tmp_path):
    """STMicroelectronics on Eightfold (18 Dec 2026): every radio is marked readonly (still clickable: HTML ignores it on a
    radio), its group names a missing element and is named by a label for its id; once the CV is read, a privacy window
    ('Annuler' / 'Je suis d'accord') covers the form. Allowed: the window agreed, the background-check consent 'Oui, je
    consens' ticked (never read as a French-level question), the city filled; 'do you know people at ST?' left to the user."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    radio = lambda g, v, t: (f'<div><input type=radio readonly aria-required=true name={g} id="{g}-{v}" value="{v}">'  # noqa: E731
                             f'<label for="{g}-{v}" aria-hidden=true><span>{t}</span></label></div>')
    group = lambda g, q, a, b: (f'<label id={g}_label for={g}><span>{q}</span></label><div role=radiogroup id={g} '  # noqa: E731
                                f'aria-labelledby={g}_legend>{radio(g, a[0], a[1])}{radio(g, b[0], b[1])}</div>')
    (tmp_path / "offer.html").write_text(f"""<html><body><h1>Candidater</h1><form onsubmit="return false;">
<label for=cv>CV</label><input id=cv type=file onchange="setTimeout(() => document.getElementById('dlg').style.display='flex', 300)">
<label for=fn>Prénom</label><input id=fn aria-required=true><label for=ln>Nom de famille</label><input id=ln aria-required=true>
<label for=em>Adresse éléctronique</label><input id=em aria-required=true><label for=ci>Ville</label><input id=ci>
{group("know", "Avez-vous des connaissances travaillant chez ST ?", ("Yes", "Oui"), ("No", "Non"))}
{group("bgc", "Acceptez-vous une vérification obligatoire de vos antécédents auprès du gouvernement français ?",
       ("Yes, I consent", "Oui, je consens"), ("No", "Non"))}
<button type=submit>Envoyer</button></form>
<div id=dlg role=dialog aria-modal=true style="display:none;position:fixed;inset:0;background:#fff;z-index:9;align-items:center">
<h2>Accord de confidentialité des données</h2><p>Comme vous avez déjà accepté notre politique de confidentialité, veuillez
cliquer sur « Accepter » pour continuer.</p><button type=button aria-label=Close onclick="dlg.style.display='none'">×</button>
<button type=button onclick="dlg.style.display='none'">Annuler</button>
<button type=button onclick="window.agreed = true; dlg.style.display='none'">Je suis d'accord</button></div></body></html>""",
                                         encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(cv_path=str(cv), allow_terms=True, values={**form_values(AP), "city": "Paris"}),
                         accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("""() => [!!window.agreed, (document.querySelector('[name=bgc]:checked') || {}).value || null,
                                      (document.querySelector('[name=know]:checked') || {}).value || null,
                                      document.getElementById('ci').value]""")
        br.close()
    assert got == [True, "Yes, I consent", None, "Paris"], (st, got)


def test_an_address_region_comes_from_the_postal_code():
    """STMicroelectronics' required 'État' (18 Dec 2026), a US form's 'State*': the region of the user's French postal code;
    never a wished region, a marital status ('État civil') nor an address abroad."""
    from jobfinder.apply import pick_option, region_of
    assert [region_of(p) for p in ("75011", "92100", "69003", "20090", "97400", "")] == \
        ["Île-de-France", "Île-de-France", "Auvergne-Rhône-Alpes", "Corse", "La Réunion", ""]
    assert region_of("1000", "Belgique") == "" and region_of("75011", "Belgique") == ""
    assert form_values({**AP, "address": "1 rue de la Paix\n75002 Paris"})["region"] == "Île-de-France"
    for label in ("État", "State*", "State/Province", "Région"):
        assert field_kind(F(label)) == "region", label
    for label in ("Région souhaitée", "État civil", "Régions de mobilité"):
        assert field_kind(F(label)) != "region", label
    assert pick_option(["", "Ain", "Ile de France", "Paris"], "region", "Île-de-France") == 2
    # a 'state' list of the departments (Thales on Phenom): the department, never a region's name on it
    from jobfinder.apply import department_of
    assert [department_of(p) for p in ("75011", "92100", "07000", "20090", "20200", "97400", "90000")] == \
        ["Paris", "Hauts-de-Seine", "Ardèche", "Corse-du-Sud", "Haute-Corse", "La Réunion", "Territoire de Belfort"]
    assert department_of("75011", "Belgique") == "" and form_values(AP)["department"] == "Paris"
    depts = ["Please Select", "Ain", "Ardeche", "Haute-Loire", "Loire", "Paris"]
    assert pick_option(depts, "region", "Île-de-France") is None and pick_option(depts, "region", "Paris") == 5
    assert pick_option(depts, "region", "Ardèche") == 2 and pick_option(depts, "region", "Loire") == 4
    assert field_kind(F("Je consens à la conservation de ma candidature … et tel que cela est présenté")) != "phone"
    assert field_kind(F("Tél.")) == "phone" and field_kind(F("N° de tel")) == "phone"


def test_a_state_list_of_the_departments_takes_the_user_s_department(tmp_path):
    """Thales (Phenom, 18 Dec 2026): its required 'state*' lists the departments; Paris is chosen for a Paris address."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import fill_frame
    opts = "".join(f"<option>{o}</option>" for o in ("Please Select", "Ain", "Aisne", "Haute-Loire", "Paris", "Yvelines"))
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content(f"<form><label for=st>state*</label><select id=st required>{opts}</select></form>")
        done = fill_frame(page, form_values(AP), "")
        got = page.evaluate("document.getElementById('st').value")
        br.close()
    assert "region" in done and got == "Paris", (done, got)


def test_a_level_asked_with_radios_placed_off_screen_is_ticked(tmp_path):
    """Greenly (Welcome Kit's new pages, 18 Dec 2026): 'Please confirm your level of English.* Required' with styled radios
    whose inputs sit off screen; Playwright's click refused them ('Element is outside of the viewport') and the level was
    left. The radio is ticked by the page's own click then."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import fill_frame
    radios = "".join(f'<label class=opt><input type=radio name=lvl value={i} style="position:absolute;left:-9999px">{t}</label>'
                      for i, t in enumerate(("A2 - beginner", "B1 - lower intermediate", "B2 - intermediate", "C1 - advanced",
                                             "C2 - native equivalent"), 1))
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content(f"<form><fieldset><legend>Please confirm your level of English.* Required</legend>{radios}"
                         "</fieldset></form>")
        done = fill_frame(page, form_values({**AP, "english_level": "C2"}), "")
        got = page.evaluate("() => (document.querySelector('[name=lvl]:checked') || {}).value || null")
        br.close()
    assert "english" in done and got == "5", (done, got)


def test_a_visa_question_whose_options_speak_of_relocating_is_the_visa_question():
    """Qonto (Ashby, 18 Dec 2026): each option's question read with all the options ('…would like to relocate') was taken
    for a relocation question and nothing was ticked. The visa question: 'No - … a European nationality' for the user."""
    from jobfinder.apply import _group_choice
    q = "Do you need a visa sponsorship to work in one of our locations?"
    opts = ["Yes - I need a visa and I would like to relocate",
            "Yes - I need a visa but I have already relocated to one of your locations",
            "No - I already have a visa or a European nationality"]
    fields = [{"tag": "input", "type": "radio", "label": o, "group": f"{q} {' '.join(opts)}", "name": "visa", "id": f"r{i}",
               "value": "", "checked": False, "aria": "", "placeholder": "", "elid": "", "near": ""} for i, o in enumerate(opts)]
    assert [field_kind(f) for f in fields] == ["sponsorship"] * 3
    value = form_values(AP)["sponsorship"]
    assert [_group_choice(f, fields, "sponsorship", value) for f in fields] == [False, False, True], value
    for label in ("Are you willing to relocate?", "Êtes-vous prêt à déménager ?"):
        assert field_kind(F(label)) == "relocation", label


def test_a_question_asking_to_work_without_a_sponsorship_is_the_right_to_work():
    """Akeneo (Teamtailor, 18 Dec 2026): 'authorized to work … without requiring visa sponsorship' was read as the
    sponsorship question and answered 'No': the website locked its form (a screening failed). The right to work: 'Yes'."""
    from jobfinder.apply import _group_choice
    for q in ("Are you currently authorized to work in this job location without requiring visa sponsorship now or at any "
              "point in the future?* Required", "Are you legally authorized to work in France without sponsorship?",
              "Can you work in France without a visa?", "Êtes-vous autorisé(e) à travailler en France sans visa ?"):
        fields = [{"tag": "input", "type": "radio", "label": o, "group": q, "name": "q0", "id": f"r{i}", "value": "",
                   "checked": False, "aria": "", "placeholder": "", "elid": "", "near": ""} for i, o in enumerate(("Yes", "No"))]
        assert [field_kind(f) for f in fields] == ["work_authorization"] * 2, q
        value = form_values({**AP, "work_authorization": "yes"})["work_authorization"]
        assert [_group_choice(f, fields, "work_authorization", value) for f in fields] == [True, False], q
    for q in ("Will you now or in the future require sponsorship for employment visa status?", "Do you require visa sponsorship?",
              "Will you require sponsorship? If you can work without sponsorship, answer No"):
        assert field_kind({"tag": "input", "type": "radio", "label": "Yes", "group": q, "name": "q", "elid": ""}) == \
            "sponsorship", q
    # and 'spell out your name phonetically' is no phone number
    assert field_kind(F("If you'd like to, please spell out your name phonetically")) is None
    assert field_kind(F("Phone number")) == field_kind(F("Téléphone portable")) == "phone"


def test_a_list_of_legal_situations_takes_the_user_s_citizenship(tmp_path):
    """Vestiaire Collective (Lever, 18 Dec 2026): 'Which of the following best describes your current situation?' -
    'EU Citizen' / 'Permanent Resident/Work Permit Holder' / 'Require Sponsorship' was left. The user is French (the
    settings' nationality): the citizen's option, a French citizen's first; never for another nationality, never 'Non-EU',
    never a list that is no list of legal situations."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import _citizen_option, fill_frame
    fr = form_values({**AP, "nationality": "Française"})
    status = ["Select...", "EU Citizen", "Permanent Resident/Work Permit Holder", "Require Sponsorship"]
    assert _citizen_option(status, fr) == 1
    assert _citizen_option(["Choisir", "Citoyen européen", "Citoyen français", "Titre de séjour"], fr) == 2
    assert _citizen_option(["Select", "Non-EU citizen", "EU citizen"], fr) == 2
    assert _citizen_option(status, form_values({**AP, "nationality": "Marocaine"})) is None
    assert _citizen_option(status, form_values({**AP, "nationality": ""})) is None
    assert _citizen_option(["Select", "EU citizen", "Other"], fr) is None  # no permit / visa beside it
    q = "Which of the following best describes your current situation ?"
    sel = "".join(f"<option>{o}</option>" for o in status)
    radios = "".join(f'<label><input type=radio name=sit value={i}>{o}</label>' for i, o in enumerate(status[1:], 1))
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content(f"<form><label for=s>{q}</label><select id=s name=s>{sel}</select>"
                         f"<fieldset><legend>{q}</legend>{radios}</fieldset></form>")
        done = fill_frame(page, fr, "")
        got = page.evaluate("() => [document.querySelector('#s').value, (document.querySelector('[name=sit]:checked') || {}).value]")
        page.set_content(f"<form><label for=s>{q}</label><select id=s name=s>{sel}</select></form>")
        other = fill_frame(page, form_values({**AP, "nationality": "Marocaine"}), "")
        left = page.evaluate("() => document.querySelector('#s').value")
        br.close()
    assert done.count("eu_national") == 2 and got == ["EU Citizen", "1"], (done, got)
    assert "eu_national" not in other and left == "Select...", (other, left)


def test_the_current_or_last_company_is_the_current_employer_setting():
    """Alan (Ashby, 18 Dec 2026): 'Current or last company'; filled from the settings' current company, else left."""
    for label in ("Current company", "Current or last company", "Most recent employer", "Entreprise actuelle", "Dernier employeur"):
        assert field_kind(F(label)) == "current_company", label
    for label in ("Have you worked for this company before?", "Will you now or in the future require employer sponsorship?"):
        assert field_kind(F(label)) != "current_company", label
    assert form_values({**AP, "current_employer": "Exemple SA"})["current_company"] == "Exemple SA"
    assert form_values(AP)["current_company"] == ""


def test_a_privacy_window_is_agreed_only_when_it_is_about_the_user_s_data(tmp_path):
    """The window's 'I agree' is pressed for a privacy agreement only: never a cookie banner (refused elsewhere), a
    newsletter, an arbitration, a window holding a form, nor a button that sends the application."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import _agree_privacy_window
    win = lambda text, button, extra="": (f'<div role=dialog aria-modal=true><p>{text}</p>{extra}'  # noqa: E731
                                          f'<button onclick="window.pressed = true">{button}</button></div>')
    cases = [(win("Accord de confidentialité des données : veuillez accepter.", "Je suis d'accord"), True),
             (win("Data privacy agreement: we process your personal data to review your application.", "I agree"), True),
             (win("Nous utilisons des cookies. Politique de confidentialité.", "Accepter"), False),
             (win("Privacy: receive our newsletter and partner offers?", "I agree"), False),
             (win("Privacy notice and arbitration agreement.", "I agree"), False),
             (win("Données personnelles : votre e-mail", "Accepter", "<input type=email>"), False),
             (win("Données personnelles : relisez votre candidature.", "Envoyer ma candidature"), False),
             # one button only: the agreement when the words say clicking agrees (ST's own notice), never a refusal
             (win("ST Recruiting Privacy Terms. By engaging with us (clicking one of the Call-To-Action buttons) you are subject "
                  "to the Privacy Terms.", "Find Your Next Adventure",
                  '<a href="https://example.com/privacy.html" target=_blank>ST Recruiting Privacy Terms</a>'), True),
             (win("Politique de confidentialité : en cliquant, vous acceptez.", "Annuler"), False),
             (win("Our privacy policy describes how we handle your data.", "Find out more"), False),
             # a window that SENDS the application, whatever its words agree to: never pressed
             (win("En cliquant sur Postuler, vous acceptez notre politique de confidentialité.", "Postuler"), False),
             (win("By clicking the button you agree to our privacy policy.", "Submit"), False),
             (win("Données personnelles : en cliquant, vous acceptez leur traitement.", "Confirmer"), False)]
    got = []
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        for html, _ in cases:
            page.set_content(f"<html><body><h1>Postuler</h1>{html}</body></html>")
            got.append(_agree_privacy_window(page) and page.evaluate("() => !!window.pressed"))
        br.close()
    assert got == [want for _, want in cases], got


def test_employee_of_the_company_and_located_in_the_user_s_country():
    """Dataiku, Bouygues on Greenhouse / Phenom (20 Nov 2026): 'Are you currently an employee at Dataiku?', 'Are you a
    candidate from the Bouygues group?' -> No (no employer in the settings); 'Are you currently located in France, United
    Kingdom...?' -> Yes only because it names the user's country."""
    from jobfinder.apply import pick_option
    v = form_values({**AP, "city": "Paris", "country": "France"})
    assert v["employee"] == "no" and form_values({**AP, "current_employer": "Acme"})["employee"] == ""
    assert field_kind(F("Are you currently an employee at Dataiku?*")) == "employee"
    assert field_kind(F("Are you a candidate from the Bouygues group ?*")) == "employee"
    assert field_kind(F("Employee ID")) is None and field_kind(F("Nom de l'employeur actuel")) == "current_company"
    assert form_values(AP)["current_company"] == ""  # (filled only with the company the user gave)
    assert field_kind(F("Are you currently located in France, United Kingdom, Germany?*")) == "relocation"
    assert pick_option(["", "Yes", "No"], "employee", "no") == 2


def test_a_cv_step_is_passed_then_the_application_is_filled(tmp_path, window):
    """Mitsubishi Electric (Talentsoft, 20 Nov 2026): the application starts with 'Enregistrer mon CV' ('Votre CV :', 'Nom
    de la pièce jointe', 'Ajouter', 'Continuer'). The CV attached, 'Ajouter' then 'Continuer' are pressed, and the next step
    is filled. 'Nom de la pièce jointe' is no last name; the final 'Postuler' is never pressed."""
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 cv")
    assert field_kind(F("Nom de la pièce jointe :")) is None
    url = _pages(tmp_path, offer="""<html><body><h1>Enregistrer mon CV</h1><form onsubmit="return false;">
<label for=cv>Votre CV :</label><input id=cv type=file><label for=pj>Nom de la pièce jointe :</label><input id=pj>
<input type=submit value=Ajouter onclick="document.title = 'added'"><input type=submit value=Annuler>
<input type=submit value=Continuer onclick="if (document.title === 'added') location.href = 'step2.html'"></form></body></html>""",
                 step2="""<html><body><h1>Ma candidature</h1><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln>
<label for=t>Téléphone</label><input id=t><label for=v>Ville</label><input id=v>
<input type=submit value=Postuler></form></body></html>""")
    window.open("cs1", url, _job(cv_path=str(cv)))
    st = _wait(window, "cs1")
    assert st["state"] == "filled" and "phone" in st["filled"], (st, st.get("steps"))
    assert "CV step: 'Ajouter'" in st["steps"] and "CV step: 'Continuer'" in st["steps"], st["steps"]
    assert window.pages["cs1"].url.endswith("step2.html")


def test_a_cv_step_read_as_the_application_by_a_free_model_is_still_passed(tmp_path):
    """Dassault Aviation (Talentsoft, 18 Dec 2026, signed in): a free model read the CV step ('Votre CV', 'Niveau d'études',
    'Ajouter', 'Continuer') as the application form; the app attached the CV, chose the degree and stopped, 'Ajouter'
    never pressed. A CV step is passed whatever a reading said; the final 'Postuler' is never pressed."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    from jobfinder.claude_forms import PagePlan
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 cv")
    (tmp_path / "offer.html").write_text("""<html><body><h1>Ma candidature</h1><form onsubmit="return false;">
<label for=cv>Votre CV :</label><input id=cv type=file><label for=pj>Nom de la pièce jointe :</label><input id=pj>
<label for=dg>Niveau d'études</label><select id=dg><option>Choisir</option><option>Bac+3</option><option>Bac+5</option></select>
<input type=submit value=Ajouter onclick="document.title = 'added'"><input type=submit value=Annuler>
<input type=submit value=Continuer onclick="if (document.title === 'added') location.href = 'step2.html'"></form></body></html>""",
                                         encoding="utf-8")
    (tmp_path / "step2.html").write_text("""<html><body><h1>Ma candidature</h1><form onsubmit="location.href='sent.html';
return false;"><label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln>
<label for=t>Téléphone</label><input id=t><input type=submit value=Postuler></form></body></html>""", encoding="utf-8")

    def free(prompt, schema, system):  # a free model reading the CV step as the application form
        return PagePlan(page_kind="application_form")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(cv_path=str(cv), ai_free=free), accounts_path=tmp_path / "accounts.json")
        where = page.url.rsplit("/", 1)[-1]
        # 'Ajouter' reloads the CV step with its degree list empty again (Dassault Aviation, Mitsubishi Electric, Lynred, 18
        # Dec 2026): the list chosen there, then 'Continuer', never a stop on that page
        (tmp_path / "reload.html").write_text((tmp_path / "offer.html").read_text(encoding="utf-8").replace(
            "document.title = 'added'", "location.href = 'added.html'"), encoding="utf-8")
        (tmp_path / "added.html").write_text((tmp_path / "offer.html").read_text(encoding="utf-8").replace(
            "if (document.title === 'added') ", "").replace("<h1>Ma candidature</h1>", "<h1>Ma candidature</h1><p>cv.pdf</p>"),
            encoding="utf-8")
        page.goto((tmp_path / "reload.html").as_uri())
        page, st2 = drive(page, _job(cv_path=str(cv), ai_free=free), accounts_path=tmp_path / "accounts.json")
        where2 = page.url.rsplit("/", 1)[-1]
        br.close()
    assert where == "step2.html" and st["state"] == "filled" and "phone" in st["filled"], (st, where)
    assert where2 == "step2.html" and st2["state"] == "filled" and "phone" in st2["filled"], (st2, where2)


def test_a_known_email_without_a_password_in_the_app_gets_a_reset(tmp_path, window):
    """iCIMS (Expleo, Soitec, 20 Nov 2026): after the email, 'Saisissez votre mot de passe' - the website knows the email
    (iCIMS shares the candidate's login), the app holds no password and there is no 'create an account' link. Its
    'Réinitialiser votre mot de passe' asks the website for a link that sets the app's password."""
    from jobfinder.apply import load_accounts, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Saisissez votre mot de passe</h1><form onsubmit="return false;">
<label for=e>E-mail</label><input id=e type=email value="jean.dupont@example.org"><label for=p>Mot de passe*</label>
<input id=p type=password><a href="lost.html">Réinitialiser votre mot de passe</a><button type=submit>Se connecter</button>
</form></body></html>""", lost="""<html><body><h1>Réinitialiser votre mot de passe</h1><form onsubmit="location.href='asked.html';
return false;"><label for=m>E-mail</label><input id=m type=email><button type=submit>Envoyer</button></form></body></html>""",
                 asked="<html><body><h1>Un e-mail vous a été envoyé</h1></body></html>")
    window.open("rk1", url, _job())
    st = _wait(window, "rk1")
    assert st["state"] == "needs_link" and window.pages["rk1"].url.endswith("asked.html"), st
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "waiting_link"


def test_an_apply_link_without_text_is_known_by_its_address():
    """Lever (Raidium, Scality, 20 Nov 2026): the offer's 'Apply for this job' link shows no text in the page read; its
    address ends with /apply. A text-less link elsewhere stays unread."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import apply_rank, scan_page
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content("""<html><body><h1>Marketing Associate Intern</h1>
<a href="https://jobs.lever.co/raidium/fc5a93b6/apply" style="display:inline-block;width:160px;height:40px"><svg width=10 height=10></svg></a>
<a href="https://jobs.lever.co/raidium" style="display:inline-block;width:40px;height:40px"><svg width=10 height=10></svg></a></body></html>""")
        buttons = [b for _, sc in scan_page(page) for b in sc["buttons"]]
        br.close()
    assert [b["text"] for b in buttons] == ["Apply"] and apply_rank(buttons[0]) is not None, buttons


def test_a_rate_limit_page_is_said_blocked():
    """Orosound (20 Nov 2026): 'HTTP 429 Ralentissez - Cette requête a été bloquée... (Rate-limit)' was 'no form found'."""
    from jobfinder.apply import _BLOCKED
    assert _BLOCKED.search("HTTP 429 Ralentissez Cette requête a été bloquée par une sécurité activée sur l'hébergement")
    assert _BLOCKED.search("429 Too Many Requests") and not _BLOCKED.search("Nous recrutons 429 ingénieurs")


def test_a_text_captcha_is_the_user_s(tmp_path, window):
    """SFR (20 Nov 2026): its account form ends with 'Merci de recopier le texte ci-dessus' (a captcha as an image of letters):
    the app pressed 'Valider l'inscription' for nothing. It is the user's, like any captcha."""
    url = _pages(tmp_path, offer="""<html><body><h1>Créer mon espace candidat</h1><form onsubmit="location.href='made.html'; return false;">
<label for=e>Saisissez votre email :</label><input id=e type=email><label for=p>Saisissez votre mot de passe :</label>
<input id=p type=password><label for=p2>Confirmer le mot de passe* :</label><input id=p2 type=password>
<label for=n>Nom* :</label><input id=n><label for=fn>Prénom* :</label><input id=fn>
<img alt="" style="width:120px;height:40px;display:block"><input name="captcha[input]" placeholder="Merci de recopier le texte ci-dessus.">
<button type=submit>Valider l'inscription</button></form></body></html>""")
    window.open("tc1", url, _job(accounts_only=True, allow_terms=True))
    st = _wait(window, "tc1")
    assert st["state"] == "needs_user" and "captcha" in st["message"] and not window.pages["tc1"].url.endswith("made.html"), st


def test_a_button_that_sends_the_application_is_never_clicked_whoever_chose_it(tmp_path):
    """CNRS (20 Nov 2026): an AI reading took the application page for an offer and named its 'Envoyer ma candidature'; the
    app pressed it (the website refused: its files were empty). The click itself now refuses such a button, and an AI's or a
    remembered choice passes the same rules as the app's own."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import _click, _FINAL_SEND, apply_rank, scan_page
    for t in ("Envoyer ma candidature", "Submit application", "Valider ma candidature", "Finaliser votre candidature"):
        assert _FINAL_SEND.search(t), t
    for t in ("Postuler", "Je postule à cette offre", "Apply now", "Commencer ma candidature", "Continuer", "Créer mon compte"):
        assert not _FINAL_SEND.search(t), t
    (tmp_path / "form.html").write_text("""<html><body><form onsubmit="location.href='sent.html'; return false;">
<label for=cv>Votre CV *</label><input id=cv type=file><button type=button onclick="location.href='sent.html'">Envoyer ma candidature</button>
</form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "form.html").as_uri())
        b = next(x for _, sc in scan_page(page) for x in sc["buttons"] if "Envoyer" in x["text"])
        page = _click(page.main_frame, b, page)
        page.wait_for_timeout(500)
        url = page.url
        br.close()
    assert url.endswith("form.html"), url
    assert apply_rank(b) is None or _FINAL_SEND.search(b["text"])


def test_a_page_holding_the_user_s_details_never_gets_an_apply_button_pressed(tmp_path):
    """Safety (20 Nov 2026): a page whose fields already hold the user's details is an application form whatever a reading
    says; its 'Postuler' (a plain button sending it by script) is never pressed."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Offre</h1><label for=fn>Prénom</label><input id=fn value="Jean">
<label for=ln>Nom</label><input id=ln value="Dupont"><label for=em>E-mail</label><input id=em value="jean.dupont@example.org">
<button type=button onclick="location.href='sent.html'">Postuler</button></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        url = page.url
        br.close()
    assert "sent.html" not in url and st["state"] in ("filled", "nothing"), (st, url)


def test_a_short_consent_label_is_read_with_its_heading(tmp_path):
    """SII (20 Nov 2026): a required box labelled 'Validation' under the heading 'Consentement et validation'."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Candidature</h1><form onsubmit="return false;">
<label for=fn>Prénom</label><input id=fn><label for=ln>Nom</label><input id=ln><label for=em>E-mail</label><input id=em type=email>
<fieldset><legend>Consentement et validation</legend><label><input type=checkbox id=v required> Validation</label></fieldset>
<fieldset><legend>Newsletter</legend><label><input type=checkbox id=n> Oui</label></fieldset>
<label for=cv>CV</label><input id=cv type=file><button type=submit>Envoyer</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(allow_terms=True), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("() => [document.getElementById('v').checked, document.getElementById('n').checked]")
        br.close()
    assert got == [True, False], (st, got)


def test_a_box_agreeing_that_the_data_is_processed_for_the_application_is_ticked(tmp_path):
    """Welcome Kit (Craft AI, Station F, 18 Dec 2026): 'J'accepte que mes données soient traitées par Craft AI pour le compte
    du recruteur dans le cadre de ma candidature', a styled box (0 x 0) not marked required: ticked when the user allowed
    the terms; never a box giving the data to partners or keeping it for other offers."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Candidature</h1><form onsubmit="return false;">
<label for=fn>Prénom *</label><input id=fn required><label for=ln>Nom *</label><input id=ln required>
<label for=em>Email *</label><input id=em type=email required><label for=cv>Resume/CV *</label><input id=cv type=file>
<input type=checkbox id=c style="width:0;height:0;margin:0;border:0"><label for=c>J'accepte que mes données soient traitées
par Craft AI pour le compte du recruteur dans le cadre de ma candidature</label>
<input type=checkbox id=p><label for=p>J'accepte que mes données soient traitées par nos partenaires</label>
<input type=checkbox id=k><label for=k>J'accepte que mes données soient conservées pour d'autres offres</label>
<button type=submit>Postuler</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(allow_terms=True), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("() => ['c', 'p', 'k'].map(i => document.getElementById(i).checked)")
        page.goto((tmp_path / "offer.html").as_uri())
        page, st2 = drive(page, _job(allow_terms=False), accounts_path=tmp_path / "accounts.json")
        kept = page.evaluate("() => document.getElementById('c').checked")
        br.close()
    assert got == [True, False, False] and "consent" in st["filled"], (st, got)
    assert not kept, st2


def test_an_offer_applied_for_on_linkedin_is_named_never_pressed(tmp_path):
    """DATAIA (18 Dec 2026): 'Postuler à l'offre' scrolls to 'Contact: Postuler via LinkedIn' (linkedin.com/jobs/view/…);
    the page's only box is the newsletter's. The app never goes to LinkedIn: it says where to apply."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h2>Chargé(e) de formation continue IA (F/H)</h2>
<p data-ancrid="postuler" onclick="document.getElementById('contact').scrollIntoView()">Postuler à l'offre</p>
<p>Type de contrat CDD. L'Institut recrute un(e) chargé(e) de formation continue en intelligence artificielle.</p>
<div id=contact>Contact <a href="https://www.linkedin.com/jobs/view/4495743351/"><strong>Postuler via LinkedIn</strong></a></div>
<p>Partager <a href="https://www.linkedin.com/shareArticle?mini=true&url=x">lk</a></p>
<form onsubmit="return false;"><p>Restez informés ! Inscrivez-vous à notre newsletter</p>
<label for=nl>Adresse e-mail</label><input id=nl type=email><button>Envoyer</button></form></body></html>""",
                                         encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        where = page.url
        br.close()
    assert st["state"] == "no_form" and "LinkedIn" in st["message"] and "linkedin.com/jobs/view/4495743351" in st["message"], st
    assert where.startswith("file:"), where


def test_a_partner_job_board_in_the_apply_menu_is_named(tmp_path):
    """France Travail (18 Dec 2026): 'Postuler à l'offre' opens a menu 'Choisissez le partenaire : APEC', its link to the
    offer on apec.fr (where the user has their own account): never followed, named to the user."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>Data Scientist (F/H) - OCR Factory</h1><p>Missions…</p>
<div class=dropdown><a id=apply href="#" onclick="document.getElementById('menu').style.display='block'; return false;"
role=button>Postuler à l'offre Data Scientist (F/H)</a>
<div id=menu style="display:none"><p>Choisissez le partenaire :</p>
<a href="https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/179996965W">APEC</a></div></div>
</body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        where = page.url
        br.close()
    assert "Apec" in st["message"] and "apec.fr/candidat" in st["message"], st
    assert where.startswith("file:"), where
    # the board's own page: its own 'Postuler' link is not 'elsewhere'
    from jobfinder.apply import apply_elsewhere

    class Page:
        url = "https://candidat.francetravail.fr/offres/recherche/detail/9811794"

        class F:
            @staticmethod
            def evaluate(js):
                return [["https://candidat.francetravail.fr/offres/recherche/detail.postuler?t=1", "Postuler à l'offre", "x"],
                        ["https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/1W", "APEC",
                         "Choisissez le partenaire : APEC"]]
        frames = [F]
    assert apply_elsewhere(Page) == ("Apec", "https://www.apec.fr/candidat/recherche-emploi.html/emploi/detail-offre/1W")


def test_a_page_leaving_for_the_recruiter_s_website_is_passed(tmp_path):
    """stage.fr (18 Dec 2026): 'Postuler' opens 'Tu vas quitter stage.fr pour postuler sur le site du recruteur ou de son
    partenaire.' [Continuer] [Revenir à l'offre], no field: its 'Continuer' pressed, the recruiter's form filled."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive
    (tmp_path / "offer.html").write_text("""<html><body><h1>IA Embarquée - LLM de décision H/F</h1><p>Stage de 6 mois.</p>
<a href="leave.html">Postuler</a></body></html>""", encoding="utf-8")
    (tmp_path / "leave.html").write_text("""<html><head><title>Continue ta candidature | Stage.fr</title></head><body>
<nav><a href="offer.html">Offres</a> <a href="offer.html">Se connecter</a></nav><h1>Continue ta candidature</h1>
<p>IA Embarquée - LLM de décision H/F</p><p>Tu vas quitter stage.fr pour postuler sur le site du recruteur ou de son partenaire.</p>
<form onsubmit="location.href='form.html'; return false;"><input type=hidden name=p value=x><button>Continuer</button></form>
<a href="offer.html">Revenir à l'offre</a></body></html>""", encoding="utf-8")
    (tmp_path / "form.html").write_text("""<html><body><h1>Candidature</h1><form onsubmit="return false;">
<label for=fn>Prénom *</label><input id=fn required><label for=ln>Nom *</label><input id=ln required>
<label for=em>Email *</label><input id=em type=email required><button type=submit>Envoyer ma candidature</button></form>
</body></html>""", encoding="utf-8")
    # its server answering the same page: pressed once, then the user's
    (tmp_path / "offer2.html").write_text((tmp_path / "offer.html").read_text(encoding="utf-8").replace("leave.html", "stuck.html"),
                                          encoding="utf-8")
    (tmp_path / "stuck.html").write_text((tmp_path / "leave.html").read_text(encoding="utf-8").replace(
        "location.href='form.html'; return false;", "location.reload(); return false;"), encoding="utf-8")
    # never on a page with a field, nor on one not saying it leaves
    (tmp_path / "stay.html").write_text("""<html><body><h1>Continue ta candidature</h1><p>Encore une étape.</p>
<form onsubmit="location.href='form.html'; return false;"><button>Continuer</button></form></body></html>""", encoding="utf-8")
    from jobfinder.apply import _leave_step
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        got = (page.url.rsplit("/", 1)[-1], page.evaluate("() => document.getElementById('fn') && document.getElementById('fn').value"))
        page.goto((tmp_path / "offer2.html").as_uri())
        page, stuck = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        from jobfinder.apply import _still_scan
        page.goto((tmp_path / "stay.html").as_uri())
        stay = _leave_step(_still_scan(page))
        br.close()
    assert st["state"] == "filled" and got == ("form.html", AP["first_name"]), (st, got)
    assert stuck["state"] == "needs_user" and "'Continuer'" in stuck["message"], stuck
    assert stay is None


def test_a_closed_offer_never_leads_to_another_offer(tmp_path):
    """Fabriq on Homerun (18 Dec 2026): 'APPLY NOW' opened 'Oops - This job post is no longer online. Go to career site'; a
    free AI read it as an offer page, the app pressed 'Go to career site', then another offer ('Head of Professional
    Services Temps plein') and filled ITS form. A closed offer is said closed; never a link to the list or another offer."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive, _NOT_APPLY, _other_offer
    (tmp_path / "offer.html").write_text("""<html><body><h1>Senior Full Stack Engineer (focus front)</h1><p>Paris, CDI.</p>
<a href="closed.html">APPLY NOW</a> <a href="list.html">See Other Fabriq Job Listings</a></body></html>""", encoding="utf-8")
    (tmp_path / "closed.html").write_text("""<html><head><title>fabriq</title></head><body><h1>Oops</h1>
<p>This job post is no longer online. While you're here, visit our career site.</p><a href="list.html">Go to career site</a>
</body></html>""", encoding="utf-8")
    (tmp_path / "list.html").write_text("""<html><body><h1>Jobs at fabriq</h1>
<a href="other.html">Head of Professional Services Temps plein</a></body></html>""", encoding="utf-8")
    (tmp_path / "other.html").write_text("""<html><body><h1>Head of Professional Services</h1><form onsubmit="return false;">
<label for=fn>First name *</label><input id=fn required><label for=em>Email *</label><input id=em type=email required>
<button type=submit>Submit application</button></form></body></html>""", encoding="utf-8")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(), accounts_path=tmp_path / "accounts.json")
        where = page.url.rsplit("/", 1)[-1]
        br.close()
    assert st["state"] == "gone" and where == "closed.html", (st, where)
    for t in ("Go to career site", "Site carrière", "Voir toutes les offres", "See all jobs", "See Other Fabriq Job Listings"):
        assert _NOT_APPLY.search(t), t
    for t in ("Postuler", "Apply for this job", "Postuler sur le site carrière", "Apply on our career site", "Je suis intéressé",
              "Voir l'offre et postuler", "Rejoins-nous !"):
        assert not _NOT_APPLY.search(t), t
    assert _other_offer({"tag": "a", "text": "Head of Professional Services Temps plein"})
    assert _other_offer({"tag": "a", "text": "Data Scientist (H/F)"})
    assert not _other_offer({"tag": "a", "text": "Postuler au stage"}) and not _other_offer({"tag": "a", "text": "Apply now"})


def test_send_an_application_as_a_link_within_the_page_opens_its_hidden_form(tmp_path):
    """U-Space in English (18 Dec 2026): 'Send an application' is <a href="#open_form">, its form (names, email, CV) hidden
    (visibility: hidden) until then; the app never pressed it (those words may send), attached the CV into the hidden form
    and stopped. A link to a place of the same page opens the form: pressed, the form filled (never sent). The same words
    on a button, or on a link to another address, are still never pressed."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import drive, apply_rank
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    (tmp_path / "offer.html").write_text("""<html><body><h1>International Sales Director (F/M)</h1><p>Missions…</p>
<a href="#open_form" onclick="document.getElementById('box').style.visibility='visible'">Send an application</a>
<div id=box style="visibility:hidden"><form onsubmit="window.sent = true; return false;">
<label for=fn>First name *</label><input id=fn name="names[first_name]" aria-required=true>
<label for=ln>Last name *</label><input id=ln name="names[last_name]" aria-required=true>
<label for=em>Email *</label><input id=em name=email type=email aria-required=true>
<label for=doc>Documents (Resume is mandatory)</label><input id=doc type=file>
<button type=submit>Send</button></form></div></body></html>""", encoding="utf-8")
    from jobfinder.claude_forms import PagePlan

    def free(prompt, schema, system):  # a free model reading every page as an offer page
        return PagePlan(page_kind="offer_page")
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.goto((tmp_path / "offer.html").as_uri())
        page, st = drive(page, _job(cv_path=str(cv), dry_cv=True, ai_free=free), accounts_path=tmp_path / "accounts.json")
        got = page.evaluate("() => [...['fn', 'ln', 'em'].map(i => document.getElementById(i).value), !!window.sent]")
        br.close()
    assert st["state"] == "filled" and got == [AP["first_name"], AP["last_name"], AP["email"], False], (st, got)
    assert apply_rank({"tag": "a", "text": "Send an application", "href": "", "frag": True}) == 1
    assert apply_rank({"tag": "button", "text": "Send an application", "href": ""}) is None
    assert apply_rank({"tag": "a", "text": "Send an application", "href": "example.com/apply"}) is None
    assert apply_rank({"tag": "a", "text": "Send an application", "href": "", "frag": True, "submits": True}) is None
    assert apply_rank({"tag": "a", "text": "Envoyer ma candidature", "href": "", "frag": False}) is None


def test_an_application_that_starts_by_verifying_the_email_asks_its_code(tmp_path, window):
    """Roche (Phenom, 22 Nov 2026): 'To begin your application, you must first verify your email address' - Email and
    'Get OTP'. The email typed, 'Get OTP' pressed, the code asked to the user; a dry run stops before (nothing sent)."""
    url = _pages(tmp_path, offer="""<html><body><h2>You are applying for - Software Engineer</h2><p>To begin your application,
you must first verify your email address.</p><label for=e>Email</label><input id=e type=email>
<button onclick="location.href='otp.html'">Get OTP</button><button>Next</button>
<input type=file style="display:none"></body></html>""", otp="""<html><body><p>Enter the code sent to your email</p>
<label for=c>Verification code</label><input id=c><button>Verify</button></body></html>""")
    window.open("ot1", url, _job())
    st = _wait(window, "ot1")
    assert st["state"] == "needs_code" and window.pages["ot1"].url.endswith("otp.html"), st
    window.open("ot2", url, _job(dry_run=True))
    st2 = _wait(window, "ot2")
    assert st2["state"] == "dry_run" and not window.pages["ot2"].url.endswith("otp.html"), st2


def test_fields_inside_web_components_are_read_and_filled(tmp_path):
    """ADP (Stellantis, 22 Nov 2026): the sign-in form is drawn inside web components (open shadow roots); the page read saw
    no field and no button."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import fill_frame, scan_page
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content("""<html><body><h1>Welcome</h1><x-form></x-form><script>
customElements.define('x-form', class extends HTMLElement { constructor() { super(); const r = this.attachShadow({mode: 'open'});
r.innerHTML = '<label for=fn>First name</label><input id=fn><label for=em>Email Address</label><input id=em type=email>' +
              '<button>Continue</button>'; } });</script></body></html>""")
        scans = scan_page(page)
        fields = [f for _, sc in scans for f in sc["fields"]]
        buttons = [b["text"] for _, sc in scans for b in sc["buttons"]]
        done = fill_frame(page.main_frame, form_values(AP), "", scans[0][1])
        got = page.evaluate("() => document.querySelector('x-form').shadowRoot.getElementById('fn').value")
        br.close()
    assert [field_kind(f) for f in fields] == ["first_name", "email"] and buttons == ["Continue"], (fields, buttons)
    assert "first_name" in done and got == AP["first_name"], (done, got)


def test_a_checkbox_drawn_by_a_web_component_is_ticked_when_allowed(tmp_path):
    """ADP (Stellantis, 22 Nov 2026): 'I've read and accept the Employer Privacy Policy' is an 'sdf-checkbox' element that
    only says role=checkbox: unseen, never ticked."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import fill_account, scan_page
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content("""<html><body><x-box role=checkbox aria-checked=false tabindex=0 style="display:inline-block;width:200px;height:20px"
onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked') === 'true' ? 'false' : 'true')">I've read and accept
the Employer Privacy Policy</x-box></body></html>""")
        sc = scan_page(page)[0][1]
        boxes = [f for f in sc["fields"] if f["type"] == "checkbox"]
        r = fill_account(page.main_frame, {"fields": boxes}, {"email": "", "password": ""}, True)
        got = page.get_attribute("x-box", "aria-checked")
        br.close()
    assert len(boxes) == 1 and "terms" in r["done"] and got == "true", (boxes, r, got)


PHONE_PICKER = """<html><body><x-phone></x-phone><script>
customElements.define('x-select', class extends HTMLElement { constructor() { super(); const r = this.attachShadow({mode: 'open'});
  r.innerHTML = '<div class=combo><div role=button class="trigger-button" id=t style="display:inline-block;width:40px;height:20px">US</div>' +
    '<div id=pane style="display:none"><div role=option>United States +1</div><div role=option>France +33</div></div></div>';
  r.getElementById('t').onclick = () => { r.getElementById('pane').style.display = 'block'; };
  for (const o of r.querySelectorAll('[role=option]')) o.onclick = () => { r.getElementById('t').textContent = o.textContent.includes('France') ? 'FR' : 'US'; r.getElementById('pane').style.display = 'none'; };
} });
customElements.define('x-phone', class extends HTMLElement { constructor() { super(); const r = this.attachShadow({mode: 'open'});
  r.innerHTML = '<div class="sdf-input-container"><x-select></x-select><label for=ph>Phone Number</label><input id=ph type=tel></div>'; } });
</script></body></html>"""


def test_the_phone_s_country_is_set_to_france(tmp_path):
    """The user lives in France (22 Nov 2026). ADP (Stellantis): the phone field has a country picker saying 'US', drawn by a
    component inside another one; the number was typed under 'US'. A plain list beside the phone gets 'France (+33)'."""
    from playwright.sync_api import sync_playwright
    from jobfinder.apply import fill_frame, scan_page
    vals = form_values({**AP, "phone": "06 00 00 00 00", "country": "France"})
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        page = br.new_page()
        page.set_content(PHONE_PICKER)
        done = fill_frame(page.main_frame, vals, "", scan_page(page)[0][1])
        trig = page.evaluate("() => document.querySelector('x-phone').shadowRoot.querySelector('x-select').shadowRoot"
                             ".getElementById('t').textContent")
        page.set_content("""<html><body><div><select id=cc><option>États-Unis (+1)</option><option>France (+33)</option></select>
<label for=ph>Téléphone</label><input id=ph type=tel></div></body></html>""")
        fill_frame(page.main_frame, vals, "", scan_page(page)[0][1])
        cc = page.evaluate("() => document.getElementById('cc').value")
        br.close()
    assert "phone" in done and trig == "FR", (done, trig)
    assert cc == "France (+33)", cc


def test_the_same_company_s_account_is_found_under_its_other_address(tmp_path):
    """The user's report (26 Nov 2026): 'sometimes it creates a new account instead of signing in'. Akkodis' offers lead
    to 'akka-cand.talent-soft.com', its account was made on 'talentsoft.akka-technologies.com'; Dassault, Arkéa the same.
    Workday and SuccessFactors keep one account per company tenant."""
    from jobfinder.apply import account
    path = tmp_path / "accounts.json"
    for site in ("talentsoft.akka-technologies.com", "dassault-aviation-cand.talent-soft.com", "recrutement.arkea.com",
                 "login.ibm.com", "sanofi.wd3.myworkdayjobs.com", "career5.successfactors.eu/atos"):
        account(site, "me@example.org", create=True, path=path)
    find = lambda h: (account(h, "me@example.org", path=path) or {}).get("password")
    assert find("akka-cand.talent-soft.com") == find("talentsoft.akka-technologies.com")
    assert find("carriere.dassault-aviation.com") == find("dassault-aviation-cand.talent-soft.com")
    assert find("cmarkea-recrute.talent-soft.com") == find("recrutement.arkea.com")
    assert find("careers.ibm.com") == find("login.ibm.com")
    assert find("nvidia.wd5.myworkdayjobs.com") is None and find("career5.successfactors.eu/alstom") is None
    assert find("jobs.lever.co") is None and find("orange.jobs") is None


def test_an_account_never_made_by_the_app_is_signed_in_first_then_made(tmp_path, window):
    """Workday (26 Nov 2026): the app asks the user to press 'Create Account' with its password; the account stays
    'creating' in the app. At the next visit the app signs in first; only a refused sign-in leads to the account form."""
    from jobfinder.apply import account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Sign In</h1><div id=err></div><form onsubmit="document.getElementById('err')
.innerText = 'Wrong email or password'; return false;"><label for=e>Email Address</label><input id=e type=email><label for=p>
Password</label><input id=p type=password><button type=submit>Sign In</button></form><a href="new.html">Create Account</a>
</body></html>""", new="""<html><body><h1>Create Account</h1><form onsubmit="return false;"><label for=e>Email Address</label>
<input id=e type=email><label for=p>Password</label><input id=p type=password><label for=p2>Verify New Password</label>
<input id=p2 type=password><button type=submit>Create Account</button></form></body></html>""")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")  # 'creating'
    window.open("ct1", url, _job(dry_run=False))
    st = _wait(window, "ct1")
    steps = " | ".join(st["steps"])
    assert "signing in" in steps and "making it" in steps and "create an account" in steps, steps


def test_an_email_already_used_leads_to_the_sign_in_never_a_second_account(tmp_path, window):
    """After the account form, 'Un compte existe déjà avec cette adresse e-mail': the app signs in instead."""
    from jobfinder.apply import load_accounts, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Créer mon compte</h1><form onsubmit="location.href='exists.html'; return false;">
<label for=e>E-mail</label><input id=e type=email><label for=p>Mot de passe</label><input id=p type=password>
<label for=p2>Confirmer le mot de passe</label><input id=p2 type=password><button type=submit>Créer mon compte</button></form>
</body></html>""", exists="""<html><body><p class=error>Un compte existe déjà avec cette adresse e-mail.</p>
<a href="login.html">Se connecter</a></body></html>""", login="""<html><body><h1>Connexion</h1><form onsubmit="location.href=
'form.html'; return false;"><label for=e>E-mail</label><input id=e type=email><label for=p>Mot de passe</label>
<input id=p type=password><button type=submit>Se connecter</button></form></body></html>""")
    window.open("ex1", url, _job())
    st = _wait(window, "ex1")
    assert "the website says an account exists for this email: signing in instead" in st["steps"], st["steps"]
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] in ("exists", "created"), st


def test_an_offer_whose_address_now_leads_to_the_home_page_is_said_closed(tmp_path, window):
    # Talentsoft (26 Nov 2026): a closed offer's address redirects to accueil.aspx; never a sign-in there
    import functools
    import http.server
    import threading
    (tmp_path / "offre").mkdir()
    (tmp_path / "fr").mkdir()
    (tmp_path / "offre" / "123.html").write_text("<html><body><script>location.replace('/fr/')</script></body></html>",
                                                 encoding="utf-8")
    (tmp_path / "fr" / "index.html").write_text("""<html><body><h1>Bienvenue</h1><a href="/login.html">Se connecter</a>
<a href="/offre/123.html">Nos offres</a></body></html>""", encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        window.open("h1", f"http://127.0.0.1:{srv.server_port}/offre/123.html", _job())
        st = _wait(window, "h1")
        assert st["state"] == "gone" and "home page" in st["message"], st
    finally:
        srv.shutdown()


def test_an_offer_page_answering_not_found_with_a_dead_apply_button_is_said_closed(tmp_path, window):
    """Eleven Labs on Welcome Kit (27 Nov 2026): the closed offer's page answers HTTP 404 but is still drawn, its 'POSTULER'
    doing nothing; the app said 'the application did not open'. A page answering 'not found' where nothing opens: closed."""
    import http.server
    import threading
    page = ('<html><body><h1>Product Builder - Prototypage IA F/H/X</h1><p>Missions…</p>'
            '<a href="#" class="btn-job-apply">POSTULER</a></body></html>').encode()

    class Gone(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gone)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        window.open("g404", f"http://127.0.0.1:{srv.server_port}/jobs/product-builder", _job())
        st = _wait(window, "g404")
        assert st["state"] == "gone" and "HTTP 404" in st["message"], st
    finally:
        srv.shutdown()


def test_an_offer_page_answering_a_server_error_is_said_down_not_formless(tmp_path, window):
    """Positive Thinking's iCIMS (18 Dec 2026): every page answered '504 Gateway Timeout'; the app said 'no application form
    found'. The website failing is said so: try again later."""
    import http.server
    import threading
    page = b"<html><head><title>ERROR: The request could not be satisfied</title></head><body><h1>504 Gateway Timeout</h1></body></html>"

    class Down(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(504)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Down)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        window.open("g504", f"http://127.0.0.1:{srv.server_port}/jobs/1093/consultant", _job())
        st = _wait(window, "g504")
        assert st["state"] == "no_form" and "HTTP 504" in st["message"] and "again later" in st["message"], st
    finally:
        srv.shutdown()


def test_the_application_opens_in_the_app_s_own_browser_beside_the_app(tmp_path, monkeypatch):
    """26 Nov 2026: 'fill' opens the offer in the browser that shows the app (its control port, on this computer only), in
    a window of its own beside the app's (28 Nov); the window only ever disconnects from it, never closes it."""
    pytest.importorskip("playwright.sync_api")
    import socket
    from playwright.sync_api import sync_playwright
    from jobfinder import apply as A
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    monkeypatch.setattr(A, "CDP_PORT", port)
    (tmp_path / "app.html").write_text("<html><head><title>Job Finder</title></head><body>app</body></html>", encoding="utf-8")
    monkeypatch.setattr(A, "APP_URL", (tmp_path / "app.html").as_uri())
    offer = _site(tmp_path)
    with sync_playwright() as pw:
        exe = pw.chromium.executable_path
    w = A.ApplyWindow(tmp_path / "browser", headless=False, accounts_path=tmp_path / "accounts.json")
    w.browser_args = ("--headless=new",)
    try:
        w.open("s1", offer, _job(dry_run=True))
        st = _wait(w, "s1")
        assert st["state"] != "error", st
        assert A._cdp_up()  # started by the window, with the app's page
        with sync_playwright() as pw:
            b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            urls = [p.url for c in b.contexts for p in c.pages]
            assert len(b.contexts) == 1 and any(u.endswith("app.html") for u in urls) and \
                any(u.endswith(("offer.html", "login.html", "signup.html", "form.html")) for u in urls), urls
            # 28 Nov 2026: the offer in a window of its own (a tab opened behind the app's is never drawn: its clicks wait)
            cdp = b.new_browser_cdp_session()
            win = {t["url"].rsplit("/", 1)[-1]: cdp.send("Browser.getWindowForTarget", {"targetId": t["targetId"]})["windowId"]
                   for t in cdp.send("Target.getTargets")["targetInfos"] if t["type"] == "page"}
            offer_win = next(v for k, v in win.items() if k in ("offer.html", "login.html", "signup.html", "form.html"))
            assert offer_win != win["app.html"], win
            b.close()  # disconnects only
        assert A._cdp_up()
    finally:
        w.close()  # disconnects only: the browser is still there
        if A._cdp_up():
            with sync_playwright() as pw:
                b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                b.new_browser_cdp_session().send("Browser.close")
    assert exe


def test_a_two_step_verification_setup_is_left_to_the_user_and_said(tmp_path, window):
    """IBM (26 Nov 2026), after a correct sign-in: 'Inscription à l'authentification multifacteur', choose a verification
    method. A security choice on the user's own account: never made by the app, said plainly (never 'no form')."""
    url = _pages(tmp_path, offer="""<html><head><title>IBM</title></head><body><h1>Inscription à l'authentification
multifacteur</h1><p>Choisissez une méthode de vérification pour l'authentification multifacteur.</p>
<a href="app.html">Application IBM Security Verify</a><a href="mail.html">E-mail : code d'accès envoyé à votre adresse</a>
</body></html>""")
    window.open("m1", url, _job())
    st = _wait(window, "m1")
    assert st["state"] == "needs_user" and "two-step verification" in st["message"] and "never" in st["message"], st
    assert window.pages["m1"].url.endswith("offer.html")  # no method chosen


def test_an_application_form_keeping_the_cv_of_the_account_and_asking_the_letter_is_no_cv_start(tmp_path, window):
    """SFR (26 Nov 2026), signed in: 'Joindre le CV actuel de mon espace personnel' chosen, 'Lettre de motivation*' the
    only file field. An application form waiting for the letter (attached when the offer has one), never 'starts with
    your CV'."""
    form = """<html><body><h1>Postuler à l'offre</h1><h2>Vos informations</h2><p>Nom : B</p>
<form action="sent.html"><h2>Documents</h2>
<label><input type=radio name=cv value=old checked> Joindre le CV actuel de mon espace personnel</label>
<label><input type=radio name=cv value=new> Joindre un nouveau CV</label>
<label for=lm>Lettre de motivation* :</label><input id=lm name=lm type=file required>
<button type=button>Annuler</button><button type=submit>Valider</button></form></body></html>"""
    url = _pages(tmp_path, offer=form)
    window.open("l1", url, _job())
    st = _wait(window, "l1")
    assert st["state"] == "nothing" and "CV kept in your space" in st["message"] and "cover letter" in st["message"], st
    letter = tmp_path / "Lettre.pdf"
    letter.write_bytes(b"%PDF-1.4 letter")
    two = tmp_path / "two"
    two.mkdir()
    window.open("l2", _pages(two, offer=form), _job(letter_path=str(letter)))
    st = _wait(window, "l2")
    assert st["state"] == "filled" and "letter" in st["filled"], st
    assert window.pages["l2"].url.endswith("offer.html")  # never 'Valider'


def test_a_sign_up_page_saying_deja_inscrit_connectez_vous_signs_in_with_the_account(tmp_path, window):
    """Parrot (talentview, 26 Nov 2026): the apply page opens on 'Inscription', with 'Déjà inscrit ? Connectez-vous' under
    it. The account exists (made by the user): its sign-in, never the sign-up form."""
    from jobfinder.apply import account, set_account, site_of
    url = _site(tmp_path)
    (tmp_path / "offer.html").write_text('<html><body><h1>Technical Writer</h1><a href="signup2.html">Commencer à postuler</a>'
                                         '</body></html>', encoding="utf-8")
    (tmp_path / "signup2.html").write_text("""<html><body><h1>Inscription</h1><form action="code.html">
<label for=fn>Prénom *</label><input id=fn><label for=ln>Nom *</label><input id=ln><label for=em>Email *</label>
<input id=em type=email><label for=pw>Créez votre mot de passe *</label><input id=pw type=password>
<button type=submit>Inscription</button></form><p>Déjà inscrit ? <button type=button onclick="location.href='login.html'">
Connectez-vous</button></p></body></html>""", encoding="utf-8")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created", password_from="made by the user on the website")
    window.open("pa1", url, _job())
    st = _wait(window, "pa1")
    assert st["state"] == "filled" and any("signing in" in x for x in st["steps"]), st
    assert not any("creating the account" in x for x in st["steps"])


def test_a_password_the_user_gave_is_never_reset_behind_their_back(tmp_path, window):
    """Amundi (26 Nov 2026): the password the user gave for an account made by hand was refused; the app then asked the
    website for a new one by itself (an email in the user's mailbox). For a password the user gave: said, never reset."""
    from jobfinder.apply import account, load_accounts, set_account, site_of
    url = _pages(tmp_path, offer="""<html><body><h1>Connexion</h1><div class=error>Identifiant ou mot de passe incorrect</div>
<form onsubmit="return false;"><label for=e>Identifiant (email)</label><input id=e><label for=p>Mot de passe</label>
<input id=p type=password><input type=submit value="Se connecter"></form><a href="lost.html">Mot de passe perdu ?</a>
</body></html>""", lost="<html><body><h1>Mot de passe perdu</h1><label for=e>Email</label><input id=e></body></html>")
    account(site_of(url), AP["email"], create=True, path=tmp_path / "accounts.json")
    set_account(site_of(url), tmp_path / "accounts.json", state="created", password_from="made by the user on the website")
    window.open("up1", url, _job())
    st = _wait(window, "up1")
    assert st["state"] == "wrong_password" and "password you gave" in st["message"], st
    assert not any("forgotten password" in x for x in st["steps"]) and window.pages["up1"].url.endswith("offer.html")
    assert load_accounts(tmp_path / "accounts.json")[site_of(url)]["state"] == "wrong_password"



def test_recaptcha_s_invisible_badge_is_no_captcha_to_solve(tmp_path, window):
    """Parrot (26 Nov 2026), signed in: step 1 of its application ('Découvrez l'entreprise en images', 'Suivant') was read
    as 'solve the captcha' because of reCAPTCHA's invisible badge in the corner. Only a widget on screen is one."""
    badge = ('<div class="grecaptcha-badge" style="width:256px;height:60px;position:fixed;bottom:14px;right:0">'
             '<iframe src="about:blank?k=x&size=invisible" width="256" height="60"></iframe></div>'
             '<button class="g-recaptcha" data-sitekey="x" style="width:120px;height:40px">Envoyer</button>')
    url = _pages(tmp_path, offer=f"""<html><body><h1>Ingénieur IA</h1><a href="form.html">Postuler</a>{badge}</body></html>""")
    window.open("rb1", url, _job())
    st = _wait(window, "rb1")
    assert st["state"] == "filled", st  # never 'solve the captcha'


def test_an_application_step_without_any_field_goes_on_to_the_questions(tmp_path, window):
    """Parrot (26 Nov 2026), signed in: step 1 of 3 shows the company (a video, 'Suivant'), the questions come after. A
    step without any field: its 'Suivant' pressed (never 'Postuler' / 'Envoyer'); a list's 'Suivant' link never."""
    url = _pages(tmp_path, offer="""<html><body><h1>Technical Writer</h1><a href="step1.html">Commencer à postuler</a>
<a href="offer.html?page=2">Suivant</a></body></html>""",
                 step1="""<html><body><h1>Découvrez l'entreprise en images</h1><div style="width:500px;height:300px">vidéo</div>
<button type=button onclick="location.href='form.html'">Suivant</button></body></html>""")
    window.open("st1", url, _job())
    st = _wait(window, "st1")
    assert st["state"] == "filled" and any("a step without any field" in x for x in st["steps"]), st


_CHOICE_JS = """<script>function pick(b){ b.parentNode.querySelectorAll('button svg').forEach(s => s.setAttribute('data-icon', 'circle'));
b.querySelector('svg').setAttribute('data-icon', 'circle-dot'); window.answered = b.innerText; }</script>"""


def _choice(text):
    return (f'<button type=button onclick="pick(this)"><svg data-icon="circle" width="20" height="20"></svg>'
            f'<span>{text}</span></button>')


def test_questions_drawn_as_buttons_are_answered_and_the_steps_go_on(tmp_path, window):
    """Parrot (talentview, 26 Nov 2026): one question a screen, its answers drawn as buttons with a circle icon (no radio
    input); 'Suivant' refused until it is answered. Answered with the user's own answer, then the next step; a question
    the app has no answer for is shown to the user, never guessed."""
    q1 = f"""<html><body>{_CHOICE_JS}<h1>Questionnaire</h1><p>Q 1/2 : A partir de quand êtes vous disponible pour commencer cet
emploi ? / When would you be available to start this job ? *</p><div>{_choice('Immédiatement / Immediately')}
{_choice('de 1 à 3 mois / 1 to 3 months')}{_choice('plus de 4 mois / in more than 4 months')}</div>
<button type=button onclick="if (window.answered) location.href='qs.html'; else document.title='REFUSED'">Suivant</button>
<button type=button><svg data-icon="circle-question" width="20" height="20"></svg>Centre d'aide</button></body></html>"""
    q2 = f"""<html><body>{_CHOICE_JS}<h1>Questionnaire</h1><p>Q 2/2 : Avez-vous déjà piloté un drone ? *</p><div>
{_choice('Souvent')}{_choice('Parfois')}{_choice('Jamais')}</div>
<button type=button onclick="if (window.answered) location.href='form.html'">Suivant</button></body></html>"""
    qs = """<html><body><h1>Questionnaire</h1><p>Q 2/3 : Quelles sont vos prétentions salariales ? / What are your salary
expectations ? *</p><div><input id=s placeholder="Rédigez votre réponse..." required></div>
<p>(Entrez uniquement la valeur en chiffres, sans unité ou caractère spécial)</p><button type=button>Précédent</button>
<button type=button onclick="if (/^[0-9]+$/.test(document.getElementById('s').value)) location.href='q2.html'">Suivant</button>
</body></html>"""
    url = _pages(tmp_path, offer='<html><body><h1>Technical Writer</h1><a href="q1.html">Commencer à postuler</a></body></html>',
                 q1=q1, qs=qs, q2=q2)
    job = _job()
    job["values"].update(availability="Immédiatement", salary="38000")  # the user's answers in Settings
    window.open("qb1", url, job)
    st = _wait(window, "qb1")
    assert any("answered" in x and "Immédiatement" in x for x in st["steps"]), st
    assert any("step answered (salary)" in x for x in st["steps"]), st
    assert st["state"] == "needs_user" and "piloté un drone" in st["message"], st  # never guessed
    assert window.pages["qb1"].url.endswith("q2.html")


def test_a_question_step_an_ai_reads_as_an_offer_page_is_answered_and_the_application_goes_on(tmp_path, window, monkeypatch):
    """Parrot (26 Nov 2026), signed in: 'Q 1/3 : A partir de quand êtes vous disponible ?' read by a free model as an offer
    page with no button to press: the app said 'the application did not open'. Without the reading it answers the question
    and goes on; it does so now with it too."""
    import json
    from jobfinder import claude_forms as cf
    q1 = f"""<html><body>{_CHOICE_JS}<h1>Questionnaire</h1><p>Q 1/3 : A partir de quand êtes vous disponible pour commencer cet
emploi ? / When would you be available to start this job ? *</p><div>{_choice('Immédiatement / Immediately')}
{_choice('de 1 à 3 mois / 1 to 3 months')}</div>
<button type=button onclick="if (window.answered) location.href='qs.html'">Suivant</button></body></html>"""
    # the next question asked as a field, read by the same model as an application form: answered by the steps' handling
    qs = """<html><body><h1>Questionnaire</h1><p>Q 2/3 : Quelles sont vos prétentions salariales ? / What are your salary
expectations ? *</p><div><input id=s placeholder="Rédigez votre réponse..." required></div>
<p>(Entrez uniquement la valeur en chiffres, sans unité ou caractère spécial)</p><button type=button>Précédent</button>
<button type=button onclick="if (/^[0-9]+$/.test(document.getElementById('s').value)) location.href='form.html'">Suivant</button>
</body></html>"""
    url = _pages(tmp_path, offer='<html><body><h1>Ingénieur drones</h1><a href="q1.html">Commencer à postuler</a></body></html>',
                 q1=q1, qs=qs)

    class Block:
        type = "text"

        def __init__(self, t):
            self.text = t

    class Client:
        def __init__(self, api_key):
            self.beta = self
            self.messages = self

        def create(self, **kw):
            kind = "application_form" if "Rédigez" in kw["messages"][0]["content"] else "offer_page"
            r = type("R", (), {})()
            r.stop_reason, r.content = "end_turn", [Block(json.dumps({"page_kind": kind, "fields": [], "button": "",
                                                                       "button_role": ""}))]
            return r
    monkeypatch.setattr(cf.anthropic, "Anthropic", Client)
    job = _job(ai_key="sk-ant-test")
    job["values"].update(availability="Immédiatement", salary="38000")
    window.open("qa1", url, job)
    st = _wait(window, "qa1")
    assert any("page read by" in x and "offer_page" in x for x in st["steps"]), st  # the readings happened
    assert any("page read by" in x and "application_form" in x for x in st["steps"]), st
    assert any(x.startswith("answered 'Q 1/3") for x in st["steps"]), st
    assert any("step answered (salary)" in x for x in st["steps"]) and st["state"] == "filled", (st["state"], st["steps"])


def test_an_image_code_robot_check_is_said_before_any_ai_reading(tmp_path, window, monkeypatch):
    """ARCEP (26 Nov 2026): 'Postuler à cette offre' opens a robot check ('What code is in the image?', one field, 'submit').
    A free model read it as an application form; the app said 'no empty field the app knows'. The check is said first now,
    without asking any model, and never passed by the app."""
    from jobfinder import claude_forms as cf
    url = _pages(tmp_path, offer='<html><body><h1>Data engineer</h1><a href="check.html">Postuler à cette offre</a></body></html>',
                 check="""<html><head><title></title></head><body>This question is for testing whether you are a human visitor
and to prevent automated spam submission.<br><img alt="" width="300" height="70"><br>What code is in the image? <input name=ans>
<input type=submit value=submit><br>Your support ID is: 6852908806389978711 .</body></html>""")
    asked = []
    monkeypatch.setattr(cf, "plan_page", lambda *a, **k: asked.append(1) or (None, "test"))
    window.open("rc1", url, _job(ai_key="sk-ant-test"))
    st = _wait(window, "rc1")
    assert st["state"] == "needs_user" and "robot check" in st["message"] and not asked, st


def test_lever_questions_above_their_lists_and_answers_asked_with_boxes(tmp_path, window):
    """Lever (Theodo, 360learning; 26 Nov 2026: 53 required fields left empty on 11 Lever websites): a list's question in
    the block above it ('En quelle année vas-tu recevoir ton diplôme ?', 'Dans quelle école as-tu étudié ?'), 'Comment as-tu
    entendu parler de Theodo ?' asked with boxes (one says 'Réseaux sociaux (Linkedin…)': never the user's LinkedIn), and
    '…require employer sponsorship?' (an employer named: still the user's question). Never sent."""
    q = lambda label, field: (f'<li class="application-question custom-question"><div class="application-label"><div class="text">'  # noqa: E731
                              f'{label}<span class="required">✱</span></div></div><div class="application-field">{field}</div></li>')
    years = "<select name='cards[a][field0]' required><option value=''>Select...</option>" + \
        "".join(f"<option>{y}</option>" for y in range(2040, 2000, -1)) + "</select>"
    schools = "<select name='cards[b][field0]' required><option value=''>Select...</option><option>Autre école</option>" + \
        "<option>AgroParisTech</option><option>Centrale Lyon</option></select>"
    boxes = "<ul>" + "".join(f"<li><label><input type=checkbox name='cards[c][field0]' value='{o}'><span>{o}</span></label></li>"
                             for o in ("Réseaux sociaux (Linkedin, Twitter etc)", "Forums étudiants", "Jobteaser",
                                       "Le site Theodo", "Autre")) + "</ul>"
    radios = lambda n: "<ul>" + "".join(f"<li><label><input type=radio name='cards[d][{n}]' value='{o}' required><span>{o}</span>"  # noqa: E731
                                         f"</label></li>" for o in ("Yes", "No")) + "</ul>"
    url = _pages(tmp_path, offer=f"""<html><body><form onsubmit="location.href='sent.html'; return false;"><ul>
<li class="application-question"><div class="application-label"><div class="text">Full name<span>✱</span></div></div>
<div class="application-field"><input type=text name=name required></div></li>
<li class="application-question"><div class="application-label"><div class="text">Email<span>✱</span></div></div>
<div class="application-field"><input type=email name=email required></div></li>
{q("En quelle année as-tu/vas-tu recevoir ton diplôme ?", years)}{q("Dans quelle école as-tu étudié ?", schools)}
{q("Comment as-tu entendu parler de Theodo ?", boxes)}
{q("Will you now or in the future require employer sponsorship or immigration support to work in this country?", radios("field1"))}
{q("What is your level of English (written and spoken)?", "<textarea name='cards[e][field0]' required></textarea>")}
{q("What are your salary expectations for this role? Please provide a gross annual range in Euros (EUR)",
   "<textarea name='cards[e][field1]' required></textarea>")}
{q("Are you based in Paris or ready to relocate?", "<textarea name='cards[e][field2]' required></textarea>")}
{q("What location would you prefer to be based at?", "<ul>" + "".join(f"<li><label><input type=radio name='cards[f][field0]' "
   f"value='{c}' required><span>{c}</span></label></li>" for c in ("Toulouse", "Paris", "Lyon")) + "</ul>")}
</ul><button type=submit>Submit application</button></form></body></html>""")
    # BlaBlaCar, Scaleway (27 Nov 2026): the English level, the salary and 'based in Paris?' asked in text boxes, the preferred
    # place among buttons
    job = _job()
    job["values"].update(english="Bilingue (C2)", salary="38000", city="Paris", relocation="yes")
    window.open("lv1", url, job)
    st = _wait(window, "lv1")
    assert st["state"] == "filled", st
    assert {"full_name", "email", "grad_year", "school", "how_heard", "sponsorship"} <= set(st["filled"]), st
    assert {"english", "salary", "relocation", "city"} <= set(st["filled"]), st
    assert "linkedin" not in st["filled"], st  # 'Réseaux sociaux (Linkedin…)' is an answer, not the user's LinkedIn


def test_workable_questions_named_by_reference_and_short_facts_asked_in_text_boxes(tmp_path, window):
    """Workable (Hugging Face, Exotec…; 26 Nov 2026: 45 required fields left empty on 6 websites): a Yes / No group whose
    question is named by reference ('aria-labelledby'; its own text only 'YES NO'), '* Linkedin' and '* Github profile' asked
    in text boxes, and a question about 'open-source' work that is no 'how did you hear about us?'. Never sent."""
    radios = lambda n, q: (f'<span id="{n}_label">{q}</span><fieldset role="radiogroup" aria-labelledby="{n}_label">'  # noqa: E731
                           + "".join(f'<div role="radio"><label><input type="radio" name="{n}" value="{v}" aria-required="true">'
                                     f'<span>{t}</span></label></div>' for v, t in (("true", "YES"), ("false", "NO"))) + "</fieldset>")
    url = _pages(tmp_path, offer=f"""<html><body><form onsubmit="location.href='sent.html'; return false;">
<label for=fn>* First name</label><input id=fn required><label for=ln>* Last name</label><input id=ln required>
<label for=em>* Email</label><input id=em type=email required>
<label for=gh>* Github profile</label><textarea id=gh name=CA_47143 required></textarea>
<label for=li>* Linkedin</label><textarea id=li name=CA_47383 required></textarea>
{radios("CA_10628", "Are you eligible to work in the country you are applying?")}
{radios("QA_1", "Do you have a public track record of open-source contributions, such as merged pull requests?")}
<button type=submit>Submit application</button></form></body></html>""")
    window.open("wk1", url, _job())
    st = _wait(window, "wk1")
    assert st["state"] == "filled" and {"website", "linkedin", "work_authorization"} <= set(st["filled"]), st
    assert "how_heard" not in st["filled"], st


def test_a_civility_question_inside_a_frame_around_the_whole_form_and_an_availability_list(tmp_path, window):
    """WeRecruit (NAVER LABS Europe, Alcatel Submarine Networks; 26 Nov 2026): one <fieldset> around the whole form, so the
    Mrs. / Mr. / Mx question was read as 'Title * Mrs. Mr. Mx Last name * E-mail *…' (the email), and 'Availability *' was
    not known: both left empty. Never sent."""
    url = _pages(tmp_path, offer="""<html><body><form onsubmit="location.href='sent.html'; return false;"><fieldset>
<div class="form-group"><label for="civility"><span>Title <span class="required">*</span></span></label><div>
<div><input id="c1" type="radio" name="civility" value="1" required><label for="c1">Mrs.</label></div>
<div><input id="c2" type="radio" name="civility" value="2" required><label for="c2">Mr.</label></div>
<div><input id="c3" type="radio" name="civility" value="3" required><label for="c3">Mx</label></div></div></div>
<div class="form-group"><label for="ln">Last name *</label><input id="ln" required></div>
<div class="form-group"><label for="fn">First name *</label><input id="fn" required></div>
<div class="form-group"><label for="em">E-mail *</label><input id="em" type="email" required></div>
<div class="form-group"><span>Availability *</span><div><select name="availability" required><option value="">Select</option>
<option>Immediately</option><option>1 month</option><option>3 months</option></select></div></div>
</fieldset><button type=submit>Send</button></form></body></html>""")
    window.open("wr1", url, _job(values=form_values({**AP, "availability": "immediately"})))
    st = _wait(window, "wr1")
    assert st["state"] == "filled" and {"civility", "availability", "email", "first_name", "last_name"} <= set(st["filled"]), st


def test_a_step_with_hidden_inputs_is_never_taken_for_a_step_without_field(tmp_path, window):
    """A question whose radio inputs are hidden under drawings is still a question: its 'Suivant' is never pressed."""
    url = _pages(tmp_path, offer="""<html><body><h1>Questionnaire</h1><p>Votre niveau en Rust ?</p>
<label><input type=radio name=r style="opacity:0;position:absolute;width:1px;height:1px"><span>Débutant</span></label>
<label><input type=radio name=r style="opacity:0;position:absolute;width:1px;height:1px"><span>Expert</span></label>
<button type=button onclick="location.href='form.html'">Suivant</button></body></html>""")
    window.open("hi1", url, _job())
    st = _wait(window, "hi1")
    assert window.pages["hi1"].url.endswith("offer.html") and not any("without any field" in x for x in st["steps"]), st


QFORM = """<html><head><title>Candidature</title></head><body><h1>Postuler</h1><form>
<label for=fn>Prénom *</label><input id=fn>
<label for=ln>Nom *</label><input id=ln>
<label>Adresse e-mail <input type=email name=email></label>
<label for=lm>Lettre de motivation</label><textarea id=lm></textarea>
<button type=submit>Envoyer</button></form></body></html>"""


def test_the_window_s_queue_puts_the_user_s_actions_first_and_waits_for_memory(tmp_path, monkeypatch):
    """The user's request (28 Nov 2026): 'Open and fill' on an offer, then on the next ones while the first fills. The
    queue alone (no browser): the offers in the order asked, never twice; the user's own actions (Continue) before the
    offers still waiting; a waiting offer taken out, a finished one cleared; a new offer waits while the computer is short
    of memory and other applications' tabs are open, until the user says to go on."""
    import threading
    from concurrent.futures import Future
    from jobfinder import apply as A
    w = A.ApplyWindow(tmp_path / "p", headless=True, accounts_path=tmp_path / "acc.json")
    monkeypatch.setattr(w, "_start", lambda: None)  # no worker: the queue alone
    assert w.open("o1", "https://a.example/1", _job()) and w.open("o2", "https://b.example/2", _job())
    assert not w.open("o1", "https://a.example/1", _job())  # asked twice: once in the queue
    assert [u for u, _ in w.listing()] == ["o1", "o2"]
    assert w.status["o2"]["state"] == "queued" and "1 application before it" in w.status["o2"]["message"], w.status
    w._set("o0", state="needs_user")  # an offer opened before: its Continue goes before the offers waiting
    w.resume("o0", _job())
    w.resume("o2", _job())  # not opened yet: nothing to go on from
    assert w._next()[:2] == ("resume", "o0") and w.status["o2"]["state"] == "queued"
    assert "2 applications before it" in w.status["o2"]["message"], w.status["o2"]
    w.current = None  # what the worker does once an item is done
    assert w.cancel("o2") and "o2" not in w.status and not w.cancel("o2")
    assert w._next()[:2] == ("open", "o1")
    assert not w.forget("o1")  # being filled
    w.current = None
    assert w.forget("o1") and "o1" not in w.status
    # the message written in the background failed (no AI credit): the offer is filled without one, and it is said
    f = Future()
    f.set_exception(RuntimeError("quota reached"))
    assert w._letter("o9", _job(letter=""), f)["letter"] == "" and "quota reached" in w.status["o9"]["letter_note"]
    # short of memory: the next offer waits while other applications' tabs are open, until the user says to go on
    monkeypatch.setattr(A, "free_memory_mb", lambda: 120)
    monkeypatch.setattr(w, "_tabs_open", lambda: 2)
    w.open("o3", "https://c.example/3", _job())
    got = []
    t = threading.Thread(target=lambda: got.append(w._next()), daemon=True)
    t.start()
    t.join(1.0)
    assert t.is_alive() and w.short_of_memory == 120 and "120 MB free" in w.status["o3"]["message"], w.status["o3"]
    w.open_anyway()
    t.join(5)
    assert got and got[0][:2] == ("open", "o3") and w.short_of_memory is None


def test_offers_asked_while_another_fills_are_filled_in_order_each_message_written_meanwhile(tmp_path, window):
    """The user's request (28 Nov 2026): the second offer asked while the first one still fills is never lost: filled
    right after it. Each one's short message is written by the AI in the background (2 at a time) while the offer before
    it fills, and pasted in its own form; the first one's page loads while its own message is written."""
    import threading
    import time
    urls = {}
    for n in ("a", "b"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "offer.html").write_text(QFORM, encoding="utf-8")
        urls[n] = (tmp_path / n / "offer.html").as_uri()
    started, gate = {}, threading.Event()

    def prep(name, wait=False):
        def run():
            started[name] = time.time()
            if wait:
                gate.wait(30)
            return {"letter": f"Madame, Monsieur,\nMessage pour l'offre {name}.", "letter_note": "written for the test"}
        return run
    assert window.open("a", urls["a"], _job(letter=""), prepare=prep("a", wait=True))
    assert window.open("b", urls["b"], _job(letter=""), prepare=prep("b"))
    assert not window.open("b", urls["b"], _job(letter=""), prepare=prep("b"))
    assert window.status["b"]["state"] == "queued" and "1 application before it" in window.status["b"]["message"]
    end = time.time() + 40
    while time.time() < end and "writing its short message" not in window.status["a"].get("message", ""):
        time.sleep(0.1)
    assert "writing its short message" in window.status["a"]["message"], window.status["a"]  # its page open already
    assert "b" in started and window.status["b"]["state"] == "queued"  # b's message written while a is not done
    assert "its message is ready" in window.status["b"]["message"], window.status["b"]
    gate.set()
    st_a, st_b = _wait(window, "a"), _wait(window, "b")
    assert st_a["state"] == "filled" and "cover_letter" in st_a["filled"], st_a
    assert st_b["state"] == "filled" and "cover_letter" in st_b["filled"], st_b
    assert [u for k, u in window.done if k == "open"] == ["a", "b"]
    # both asked with no message: the cover letter box was filled with the one written in the background
    assert st_a["letter"].endswith("l'offre a.") and st_b["letter"].endswith("l'offre b.")
    assert st_b["letter_note"] == "written for the test"


def test_worked_here_before_start_able_in_person_and_a_message_subject_are_answered():
    """28 Nov 2026, from the 27 Nov fill check's questions left empty: 'Have you ever worked at MongoDB before?' is 'no'
    only when the user's CV never names that company (or the offer's employer for 'worked for us?'), the user's to answer
    otherwise; 'Are you able to start your internship in January?' is yes for someone available now; 'Are you open to
    working in-person in one of our offices?' takes the on-site answer; a form's 'Objet' gets 'Candidature : <offer>'."""
    from jobfinder.apply import _fold, _subject, _worked_before, field_kind, form_values, pick_option
    cv = "Machine Learning Engineer intern, Exemple SA (2024-2025). Data science intern, Thales (2023). Sanofi (2022)."
    v = {"_cv_text": cv, "_employer": "MongoDB", "position": "ML Engineer"}
    ask = lambda q, tag="select": field_kind({"tag": tag, "type": "", "label": q, "aria": "", "placeholder": "", "name": "",
                                              "elid": "", "near": "", "group": ""})
    for q, want in (("Have you ever worked at MongoDB before? *", "no"),
                    ("Have you ever worked for Thales or any of its subsidiaries?", ""),  # in the CV: the user's
                    ("Avez-vous déjà travaillé chez Datadog ?", "no"),
                    ("Have you worked for us before?", "no"),  # the offer's employer, not in the CV
                    ("Have you ever worked at a startup before?", ""),  # no company asked about
                    ("Avez-vous déjà travaillé à la Société Générale ?", "no"),
                    ("Are you a former employee of Sanofi?", "")):  # in the CV
        assert ask(q) == "worked_before" and _worked_before(_fold(q), v) == want, q
    assert _worked_before(_fold("Have you ever worked at MongoDB before?"), {"_employer": "MongoDB"}) == ""  # no CV known
    assert pick_option(["Select...", "Yes", "No"], "worked_before", "no") == 2
    vals = form_values({"first_name": "A", "availability": "immediately", "onsite": "yes"})
    q = "Are you able to start your internship in January, 2027?"
    assert ask(q) == "availability" and pick_option(["Select...", "Yes", "No"], "availability", vals["availability"]) == 1
    assert pick_option(["Select...", "Yes", "No"], "availability", "Sous 3 mois") is None  # not available now: the user's
    q = "Are you open to working in-person in one of our offices 25% of the time?"
    assert ask(q) == "onsite" and pick_option(["Select...", "Yes", "No"], "onsite", "yes") == 1
    assert ask("Objet (obligatoire)", "input") == "subject" and _subject(_fold("Objet (obligatoire)"), v) == "Candidature : ML Engineer"
    assert ask("Subject*", "input") == "subject" and _subject(_fold("Subject*"), v) == "Application: ML Engineer"
    assert ask("Subject of your thesis", "input") != "subject"


def test_a_lever_custom_question_is_read_from_its_block_label(tmp_path, window):
    """28 Nov 2026 (27 Nov fill check: 'cards[…][field0]' left empty on 8 Lever forms): a Lever custom question is no
    <label> but its block's '.application-label' ('En quelle année as-tu/vas-tu recevoir ton diplôme ?' above a list of
    years, too long beside its 50 options to be read as the words near it): the list takes the graduation year."""
    years = "".join(f"<option value='{y}'>{y}</option>" for y in range(2040, 1984, -1))
    url = _pages(tmp_path, offer=f"""<html><body><h1>Postuler</h1><form>
<ul><li class="application-question"><div class="application-label"><div class="text">Nom complet<span class="required">✱</span></div></div>
<div class="application-field"><input name="name" type="text" required></div></li>
<li class="application-question"><div class="application-label"><div class="text">E-mail<span class="required">✱</span></div></div>
<div class="application-field"><input name="email" type="email" required></div></li>
<li class="application-question custom-question"><div><div class="application-label full-width dropdown"><div class="text">En quelle
année as-tu/vas-tu recevoir ton diplôme ?<span class="required">✱</span></div></div><div class="application-field full-width
required-field"><div class="application-dropdown"><select name="cards[8134f2ed][field0]" required><option value="">Année</option>
{years}</select></div></div></div></li></ul><button type=submit>Envoyer la candidature</button></form></body></html>""")
    window.open("lv1", url, _job())
    st = _wait(window, "lv1")
    assert st["state"] == "filled" and "grad_year" in st["filled"] and "full_name" in st["filled"], st


def test_a_one_answer_question_drawn_as_boxes_gets_the_box_of_the_user_s_answer(tmp_path, window):
    """28 Nov 2026 (Lemonway on Recruitee, 27 Nov: every option left): 'When would you be available to join us?' and an
    English level asked with boxes get the one box saying the user's answer; the right to work asked that way stays the
    user's ('I have a permit to work in France (titre de séjour)' is no French citizen's answer)."""
    def boxes(name, q, opts):
        return (f"<fieldset><legend>{q} *</legend>" + "".join(
            f"<label><input type=checkbox name='{name}' value='{k}'> {o}</label>" for k, o in enumerate(opts)) + "</fieldset>")
    url = _pages(tmp_path, offer="""<html><body><h1>Postuler</h1><form>
<label for=fn>Prénom *</label><input id=fn required><label for=ln>Nom *</label><input id=ln required>
<label for=em>Email *</label><input id=em type=email required>""" +
        boxes("q1", "When would you be available to join us ?", ["Right away", "In less than 3 months",
                                                                 "I have a 3 month notice period", "In more than 3 months"]) +
        boxes("q2", "What is your English level?", ["C2 - native equivalent", "C1 - expert", "B2 - advanced", "B1 - intermediate"]) +
        boxes("q3", "Legal authorisation to work", ["I have an EEUU nationality", "I have a permit to work in France (titre de séjour)",
                                                    "I would need to request authorisation to work in France"]) +
        "<button type=submit>Envoyer</button></form></body></html>")
    window.open("bx1", url, _job(values=form_values({**AP, "availability": "immediately", "english_level": "C2"})))
    st = _wait(window, "bx1")
    assert st["state"] == "filled" and {"availability", "english"} <= set(st["filled"]), st
    assert "work_authorization" not in st["filled"], st


def test_a_right_to_work_asked_for_another_country_is_left_to_the_user():
    """28 Nov 2026 (Aircall on Greenhouse): 'Do you currently have the right to work in the UK?' got 'Yes' from the user's
    right to work in France. A right to work or a visa asked for another country is the user's to answer; an EU country is
    the same as France for an EU national; 'to work with us' names no country."""
    from jobfinder.apply import _fold, _other_country
    eu, other = {"eu_national": "yes"}, {}
    for q in ("Do you currently have the right to work in the UK?*", "Are you legally authorized to work in the United States?",
              "Do you need a visa to work in the US?", "Do you have a valid work permit for Switzerland?"):
        assert _other_country(_fold(q), eu), q
    for q in ("Do you have the right to work in France?", "Êtes-vous autorisé(e) à travailler en France ?",
              "Will you require visa sponsorship?", "Are you eligible to work with us?"):
        assert not _other_country(_fold(q), eu), q
    assert not _other_country(_fold("Are you authorised to work in Germany?"), eu)
    assert _other_country(_fold("Are you authorised to work in Germany?"), other)


def test_a_question_drawn_after_the_form_looked_ready_is_answered_once_quiet(tmp_path):
    """28 Nov 2026 (Neurones: its degree list left empty twice while two applications were filled at once on a slow
    connection, filled every time alone): once the page is quiet, a REQUIRED question the app has an answer for and finds
    empty is answered; an answer already there is kept; a question not required is left to the main fill."""
    pw_api = pytest.importorskip("playwright.sync_api")
    from jobfinder import apply as A
    (tmp_path / "f.html").write_text("""<html><head><meta charset="utf-8"></head><body><form>
<label for=fn>Prénom *</label><input id=fn required value="Jean">
<fieldset><legend>Niveau d'études *</legend>""" + "".join(
        f"<label><input type=radio name=lvl value={k} required> {t}</label>"
        for k, t in enumerate(["&lt; bac", "bac", "bac +2/3", "bac +4/5", "autres"])) + """</fieldset>
<label for=c>Pays *</label><select id=c required><option value="">Choisir</option><option>Belgique</option><option>France</option></select>
<label for=em>Email</label><input id=em type=email></form></body></html>""", encoding="utf-8")
    with pw_api.sync_playwright() as pw:
        br = pw.chromium.launch()
        try:
            page = br.new_page()
            page.goto((tmp_path / "f.html").as_uri())
            done, scans = A._late(page, A.form_values(AP), "", {})
            assert {"degree", "country"} <= set(done), done
            assert page.locator("input[name=lvl][value='3']").is_checked()  # 'bac +4/5' for a Master
            assert page.locator("#c").input_value() == "France"
            assert page.locator("#fn").input_value() == "Jean" and page.locator("#em").input_value() == ""
            assert scans  # the page as it is now, for the steps after
        finally:
            br.close()


def test_a_start_date_picker_saying_nothing_of_its_format_gets_today_as_an_iso_date(tmp_path):
    """1 Dec 2026 (Ashby, Voodoo / OpenAI: 'Potential Start Date', placeholder 'Pick date...', left empty: it refuses
    28/11/2026 and keeps 2026-11-28): someone available now gets today's date, written YYYY-MM-DD."""
    pw_api = pytest.importorskip("playwright.sync_api")
    from datetime import date
    (tmp_path / "f.html").write_text("""<html><body><form><div><div>Potential Start Date *</div><div>When would you be
available for this new job ?</div><div><div><input id=d type=text placeholder="Pick date..." required></div></div></div>
</form></body></html>""", encoding="utf-8")  # (its question beside it, no <label>, longer than a name: Ashby's)
    with pw_api.sync_playwright() as pw:
        br = pw.chromium.launch()
        try:
            page = br.new_page()
            page.goto((tmp_path / "f.html").as_uri())
            done = fill_page(page, form_values({**AP, "availability": "immediately"}), "")
            assert "availability" in done and page.locator("#d").input_value() == date.today().isoformat()
        finally:
            br.close()


def test_a_website_s_ai_policy_is_agreed_to_never_an_arbitration_nor_a_without_ai_statement(tmp_path):
    """The user's choice (1 Dec 2026): a required 'AI Policy for Application' (Anthropic on Greenhouse) is agreed to when the
    user allows the terms, like a privacy policy; an arbitration agreement never; nor a statement that the answers were
    written without AI (the app's short message is written by AI)."""
    pw_api = pytest.importorskip("playwright.sync_api")
    from jobfinder import apply as A
    (tmp_path / "f.html").write_text("""<html><head><meta charset="utf-8"></head><body><h1>Apply</h1><form>
<label for=fn>First Name *</label><input id=fn required><label for=ln>Last Name *</label><input id=ln required>
<label for=em>Email *</label><input id=em type=email required>
<label for=ai>AI Policy for Application *</label><select id=ai required><option value="">Select...</option><option>Yes</option><option>No</option></select>
<fieldset><legend>Our AI policy: I have read it *</legend><label><input type=radio name=aip value=y required> Yes</label>
<label><input type=radio name=aip value=n> No</label></fieldset>
<label for=ar>Agreement to Arbitrate *</label><select id=ar required><option value="">Select...</option><option>Yes</option><option>No</option></select>
<label for=wo>Have you answered all required questions yourself, without using AI-generated responses? *</label>
<select id=wo required><option value="">Select...</option><option>Yes</option><option>No</option></select>
<button type=submit>Submit application</button></form></body></html>""", encoding="utf-8")
    with pw_api.sync_playwright() as pw:
        br = pw.chromium.launch()
        try:
            page = br.new_page()
            page.goto((tmp_path / "f.html").as_uri())
            page, st = A.drive(page, _job(allow_terms=True), lambda m: None, accounts_path=tmp_path / "a.json")
            assert st["state"] == "filled", st
            assert page.locator("#ai").input_value() == "Yes" and page.locator("input[name=aip][value=y]").is_checked()
            assert page.locator("#ar").input_value() == "" and page.locator("#wo").input_value() == ""
        finally:
            br.close()
