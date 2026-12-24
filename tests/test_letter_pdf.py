"""The cover letter as a PDF (the user's request, 26 Nov 2026: 'the PDF of the cover letter, not the LaTeX code')."""
import shutil
from datetime import datetime
from types import SimpleNamespace

import pytest

from jobfinder import cv


def test_french_typography_spaces_never_stop_latex():
    """The AI writes French with a narrow no-break space before ':' '!' '?' (U+202F): pdflatex stopped on it, no PDF was
    ever made."""
    out = cv.tex("Objet\u202f: candidature\u00a0! Salaire 38\u202f000\u00a0\u20ac")
    assert "\u202f" not in out and "\u00a0" not in out and r"\texteuro{}" in out and "~" in out


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="no LaTeX on this computer")
def test_a_letter_written_by_the_ai_becomes_a_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(cv, "DATA_DIR", tmp_path)
    (tmp_path / "letters").mkdir()
    job = SimpleNamespace(uid="u1", employer="Acme\u202fSAS", city="Paris", platform_job_id="R-1\u202f2", title="Ingénieur IA")
    letter = cv.Letter(subject="Candidature\u202f: ingénieur IA", salutation="Madame, Monsieur,",
                       paragraphs=["Votre offre m\u2019intéresse\u202f!", "Disponible dès maintenant\u00a0; à bientôt\u2026"])
    src = cv.build_tex({"name": "Jean Dupont", "email": "jean@example.org", "address": "1 rue X\n75011 Paris"}, job, letter,
                       datetime(2026, 11, 26))
    saved = []

    class S:
        def query(self, *_):
            return SimpleNamespace(filter_by=lambda **k: SimpleNamespace(count=lambda: 0))

        def add(self, x):
            saved.append(x)

        def commit(self):
            pass
    cl = cv.save_letter(S(), job, "cv", src, letter=letter)
    assert cl.pdf_path and open(cl.pdf_path, "rb").read(4) == b"%PDF", cl.note
    assert cv.letter_text(cl).paragraphs == letter.paragraphs  # kept as text: edited as text, never as LaTeX


def test_the_letter_is_dated_from_the_applicant_s_town_never_the_employer_s_street():
    """The Parrot letter (24 Nov 2026) said '174 Quai de Jemmapes, le 24 novembre 2026': the offer's 'city' was a street."""
    job = SimpleNamespace(uid="u2", employer="Parrot Drones", city="174 Quai de Jemmapes", platform_job_id="", title="CV")
    letter = cv.Letter(subject="Candidature", salutation="Madame, Monsieur,", paragraphs=["Texte.", "Suite."])
    src = cv.build_tex({"name": "Jean Dupont", "address": "5b Rue Moufle\n75011 Paris"}, job, letter, datetime(2026, 11, 26))
    assert "Paris, le 26 novembre 2026" in src and "Jemmapes, le" not in src
    assert cv.writer_city({"address": "5b Rue Moufle, 75011 Paris"}) == "Paris"
    assert cv.writer_city({"address": "1 av. X\n92060 Paris La Défense Cedex"}) == "Paris La Défense"
    assert cv.writer_city({"address": ""}) == ""


def test_any_offer_s_or_ai_s_characters_become_text_pdflatex_sets_and_never_a_latex_command():
    """18 Dec 2026, every recent offer's fields compiled: an offer's '\\x96' (Windows-1252 read as Latin-1), an accent
    written apart from its letter (U+0301), the AI's '⇒' stopped pdflatex (xelatex, which many installations lack, was
    needed). A full-width '＼' becomes a backslash only as escaped text."""
    assert cv.tex("2019\x962023") == "2019–2023"
    assert cv.tex("Caf" + "é") == "Café"
    assert cv.tex("A ⇒ B ≥ C") == r"A $\Rightarrow$ B $\geq$ C"
    assert cv.tex("x​y⁠z﻿") == "xyz"  # the invisible ones: gone, never kept
    assert cv.tex("H₂O ﬁn") == "H2O fin"
    assert cv.tex("＼input｛x｝") == r"\textbackslash{}input\{x\}"


def test_a_model_s_letter_in_another_shape_is_made_the_letter_the_template_expects():
    """A model's answer: one block, seven paragraphs, the greeting and the closing written again, markdown, no subject. Once
    thrown away (and the model asked again); now made into the letter the template writes around."""
    L = cv.AILetter.model_validate({"subject": "**Objet : Candidature**", "salutation": None, "paragraphs": [
        "Madame, Monsieur,", "**Premier** paragraphe.", "- Deuxième paragraphe.", "Veuillez agréer, Madame, Monsieur, mes salutations.",
        "Jean Dupont"]})
    assert L.subject == "Candidature" and L.salutation == "Madame, Monsieur," and L.paragraphs == ["Premier paragraphe.",
                                                                                                    "Deuxième paragraphe."]
    one = cv.AILetter.model_validate({"subject": "S", "paragraphs": "Je postule. J'ai trois ans d'expérience. Je suis disponible."})
    assert len(one.paragraphs) == 2 and " ".join(one.paragraphs) == "Je postule. J'ai trois ans d'expérience. Je suis disponible."
    many = cv.AILetter.model_validate({"subject": "S", "paragraphs": [f"P{i}." for i in range(8)]})
    assert len(many.paragraphs) == 6 and many.paragraphs[-1] == "P5. P6. P7."
    assert cv.AILetter.model_validate({"subject": "S", "paragraphs": "Un.\n\nDeux.\n\n[Votre nom]"}).paragraphs == ["Un.", "Deux."]
    # a first sentence that merely starts like a greeting is the letter's text
    assert cv.AILetter.model_validate({"subject": "S", "paragraphs": ["Bonjour je postule chez vous car j'aime l'IA",
                                                                      "Deux."]}).paragraphs[0].startswith("Bonjour je postule")
    # the letter of a model without a subject: the offer's
    calls = []
    monkey = cv.call_json
    try:
        cv.call_json = lambda user, schema, cfg, s, keys=None: calls.append(schema) or schema.model_validate(
            {"paragraphs": ["Un.", "Deux."]})
        cv.require_cv_consent, rc = (lambda cfg: None), cv.require_cv_consent
        job = SimpleNamespace(match_json={}, title="Data Scientist", employer="Acme", location_original="Paris", description="")
        got = cv.generate_letter_content(None, job, SimpleNamespace(name="cv", text="CV"), {})
        assert got.subject == "Candidature au poste de Data Scientist" and type(got) is cv.Letter
    finally:
        cv.call_json, cv.require_cv_consent = monkey, rc


def test_the_form_message_never_says_the_greeting_or_the_closing_twice():
    m = cv.ShortMessage.model_validate({"lines": "Madame, Monsieur,\n**Votre offre** m'intéresse.\nJe suis disponible.\n"
                                                 "Cordialement,\n[Votre nom]"})
    assert m.lines == ["Votre offre m'intéresse.", "Je suis disponible."]


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="no LaTeX on this computer")
def test_compiler_output_with_half_a_character_never_stops_the_letter(tmp_path, monkeypatch):
    """pdflatex prints the start of a character it refuses (half of its UTF-8 bytes): reading its output raised an error
    instead of trying the next way."""
    real = shutil.which
    monkeypatch.setattr(cv.shutil, "which", lambda n: None if n in ("xelatex", "latexmk") else real(n))
    p = tmp_path / "l.tex"
    p.write_text("\\documentclass{article}\\usepackage[utf8]{inputenc}\\begin{document}王小明\\end{document}", encoding="utf-8")
    pdf, msg = cv.compile_tex(p)
    assert pdf is None and msg.startswith("latex_compilation_failed")


def _chromium_ok():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_ok(), reason="no Playwright browser on this computer")
def test_a_letter_becomes_a_pdf_for_everyone_without_latex_and_with_any_name(tmp_path, monkeypatch):
    """18 Dec 2026: no LaTeX (the Docker image, most Windows computers) gave no PDF at all; a Chinese or Arabic name was
    left out of xelatex's PDF without a word. The browser the app already has prints the letter's page: every name kept."""
    import pymupdf as fitz
    monkeypatch.setattr(cv, "DATA_DIR", tmp_path)
    (tmp_path / "letters").mkdir()
    job = SimpleNamespace(uid="u9", employer="Acme <b>&</b>", city="Paris", platform_job_id="R-1", title="Ingénieur IA")
    letter = cv.Letter(subject="Candidature", salutation="Madame, Monsieur,", paragraphs=["Un <script>x</script>.", "Deux."])
    me = {"name": "王小明 · محمد", "email": "w@example.org", "address": "1 rue X\n75011 Paris"}

    class S:
        def query(self, *_):
            return SimpleNamespace(filter_by=lambda **k: SimpleNamespace(count=lambda: 0))

        def add(self, x):
            pass

        def commit(self):
            pass
    page = cv.build_html(me, job, letter, datetime(2026, 12, 18))
    assert "<script>" not in page and "&lt;script&gt;" in page and "Acme &lt;b&gt;&amp;&lt;/b&gt;" in page
    for no_latex in (True, False):
        if no_latex:
            monkeypatch.setattr(cv.shutil, "which", lambda n: None)
        else:
            monkeypatch.undo()
            monkeypatch.setattr(cv, "DATA_DIR", tmp_path)
            if not shutil.which("xelatex"):
                continue
        cl = cv.save_letter(S(), job, "cv", cv.build_tex(me, job, letter, datetime(2026, 12, 18)), letter=letter,
                            html_source=page)
        assert cl.pdf_path, cl.note
        text = fitz.open(cl.pdf_path)[0].get_text()
        assert "王小明" in text and "محمد" in text and "Paris, le 18 décembre 2026" in text, (no_latex, text[:200])
        for f in tmp_path.joinpath("letters").iterdir():
            f.unlink()


def test_an_english_offer_gets_an_english_letter_and_message():
    """Measured 24 Dec 2026: an English offer got the English CV but a French letter ('Écris une lettre ... en français',
    'Objet :', 'le 24 décembre', 'Veuillez agréer'). The letter and the form's message follow the CV sent with them."""
    from jobfinder.apply import form_message
    prompts = []
    monkey, rc = cv.call_json, cv.require_cv_consent
    try:
        cv.call_json = lambda user, schema, cfg, s, keys=None: prompts.append(user) or schema.model_validate(
            {"subject": "Application – Data Scientist", "salutation": "Madame, Monsieur,",
             "paragraphs": ["I am applying for the Data Scientist role in your credit risk team.",
                            "At Orange I trained and evaluated deep learning models; I can start now."]})
        cv.require_cv_consent = lambda cfg: None
        job = SimpleNamespace(match_json={}, title="Data Scientist", employer="BNP Paribas", location_original="Paris",
                              description="We are hiring", uid="u1", city="Paris", platform_job_id="R-7")
        got = cv.generate_letter_content(None, job, SimpleNamespace(name="DATA_EN", text="CV"), {})
        assert prompts[-1].startswith("Write a cover letter in professional English") and got.salutation == "Dear Hiring Manager,"
        fr = cv.generate_letter_content(None, job, SimpleNamespace(name="ZBRESUMEDATAFR", text="CV"), {})
        assert prompts[-1].startswith("Écris une lettre") and fr.salutation == "Madame, Monsieur,"
    finally:
        cv.call_json, cv.require_cv_consent = monkey, rc
    me = {"name": "Jean Dupont", "city": "Paris",
          "signoff": "Veuillez agréer, Madame, Monsieur, l'expression de mes salutations distinguées."}
    en = cv.build_tex(me, job, cv.Letter(subject="Application", salutation="Madame, Monsieur,", paragraphs=got.paragraphs),
                      datetime(2026, 12, 24))
    assert "[english]{babel}" in en and "Subject: Application (ref. R-7)" in en and "Paris, 24 December 2026" in en
    assert "Dear Hiring Manager," in en and "Yours sincerely," in en and "Hiring Team" in en
    assert "Veuillez" not in en and "Objet" not in en and "décembre" not in en
    page = cv.build_html(me, job, got, datetime(2026, 12, 24))
    assert 'lang="en"' in page and "Subject: Application" in page and "Yours sincerely," in page
    french = cv.build_tex(me, job, cv.Letter(subject="Candidature", paragraphs=["Votre offre m'intéresse pour la data.",
                                                                                 "Je suis disponible dès maintenant."]),
                          datetime(2026, 12, 24))
    assert "[french]{babel}" in french and "Objet : Candidature (réf. R-7)" in french and "le 24 décembre 2026" in french
    assert "Veuillez agréer" in french
    mine = cv.build_tex({**me, "signoff": "Best regards,"}, job, got, datetime(2026, 12, 24))
    assert "Best regards," in mine  # the user's own English closing is kept
    msg = form_message({"name": "Jean Dupont"}, ["Your credit risk role matches my scoring work at Orange.",
                                                 "I am available for an interview this week."])
    assert msg.splitlines()[0] == "Dear Hiring Manager," and msg.splitlines()[-1] == "Kind regards, Jean Dupont"


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="no LaTeX on this computer")
def test_a_double_click_never_makes_two_identical_letter_versions(tmp_path, monkeypatch):
    """24 Dec 2026, a double click on 'CV + letter': the second letter came from the AI's cache, identical, and was
    saved as version 2. Now the same letter gives back the latest version; a changed one is a new version."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from jobfinder import store
    monkeypatch.setattr(cv, "DATA_DIR", tmp_path)
    (tmp_path / "letters").mkdir()
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    store.Base.metadata.create_all(engine)
    job = SimpleNamespace(uid="u1", employer="Acme", city="Paris", platform_job_id="", title="Ingénieur IA")
    letter = cv.Letter(subject="Candidature", paragraphs=["Votre offre m'intéresse.", "Je suis disponible."])
    src = cv.build_tex({"name": "Jean Dupont"}, job, letter, datetime(2026, 12, 24))
    with sessionmaker(bind=engine)() as s:
        a = cv.save_letter(s, job, "DATA_FR", src, letter=letter)
        b = cv.save_letter(s, job, "DATA_FR", src, letter=letter)
        assert a.pdf_path and b.id == a.id and s.query(store.CoverLetter).count() == 1
        c = cv.save_letter(s, job, "DATA_FR", src.replace("disponible", "disponible tout de suite"), "edited")
        assert c.version == 2 and s.query(store.CoverLetter).count() == 2


CV_TEXT = ("Ingénieur IA | LLM, agents & MLOps\nIngénieur IA freelance (Master Systèmes Intelligents, Sorbonne, 2026)\n"
           "Fovix (fovix.fr) Paris\n- Entraînement, distillation et déploiement du détecteur YOLO26n (2,4 M de paramètres) "
           "avec suivi BoT-SORT.\nOrange CDD août–sept. 2026 stage févr.–juil. 2026 Rennes\n- Export ONNX (FP16), Triton "
           "Inference Server derrière une API FastAPI.\n- LangGraph applique 17 contrôles : 97,5 % de champs exacts.\n"
           "Compétences : Python, PyTorch, Docker, Kubernetes, Azure, Prometheus, Grafana")


def test_what_the_cv_does_not_say_is_found_in_a_letter():
    """Live check with the user's free models, 24 Dec 2026: 'mes compétences en Azure (services IA, Data Lake)' copied
    from the offer, 'several years of hands-on experience' for a 2026 graduate. Also checked: an employer, a number, a
    freelance title the CV never gives. What the CV (or the offer, for names and numbers) says is never doubted."""
    offer = "Groupe SIG France Ingénieur IA - MLOps Azure Data Lake, 200 collaborateurs"
    bad = ["Mes compétences en Azure (services IA, Data Lake) et Snowflake me préparent à ce poste.",
           "With several years of experience as a freelance data scientist, I reached 97.9 % accuracy at Capgemini."]
    got = cv.unsupported_claims(bad, CV_TEXT, offer)
    assert set(got) == {"data lake", "snowflake", "several years", "freelance data scientist", "97.9", "Capgemini"}
    good = ["Ingénieur IA freelance chez Fovix, j'ai distillé YOLO26n (2.4 M de paramètres) et exporté le modèle en ONNX.",
            "At Orange, a Triton Inference Server behind FastAPI; Docker, Kubernetes, Azure, Prometheus and Grafana; 97,5 %.",
            "Votre groupe Groupe SIG France et ses 200 collaborateurs m'intéressent : rejoindre Groupe SIG France en 2026."]
    assert cv.unsupported_claims(good, CV_TEXT, offer) == []


def test_a_letter_that_invents_is_written_again_once_then_what_remains_is_taken_out(monkeypatch):
    prompts, answers = [], [
        {"subject": "Candidature", "paragraphs": ["Ingénieur IA freelance chez Fovix, j'ai déployé YOLO26n.",
                                                  "Mes compétences en Data Lake et Snowflake vous seront utiles.",
                                                  "Je suis disponible pour un entretien."]},
        {"subject": "Candidature", "paragraphs": ["Ingénieur IA freelance chez Fovix, j'ai déployé YOLO26n.",
                                                  "J'ai aussi travaillé sur Snowflake. J'ai exporté un modèle en ONNX.",
                                                  "Je suis disponible pour un entretien."]}]
    monkeypatch.setattr(cv, "call_json", lambda user, schema, cfg, s, keys=None: prompts.append(user) or
                        schema.model_validate(answers[len(prompts) - 1]))
    monkeypatch.setattr(cv, "require_cv_consent", lambda cfg: None)
    job = SimpleNamespace(match_json={}, title="Ingénieur IA - MLOps", employer="Groupe SIG France", location_original="Paris",
                          description="Azure, MLOps", uid="u1")
    got = cv.generate_letter_content(None, job, SimpleNamespace(name="IA_FR", text=CV_TEXT), {})
    assert len(prompts) == 2 and "ne contient pas : data lake; snowflake" in prompts[1]
    assert got.paragraphs == ["Ingénieur IA freelance chez Fovix, j'ai déployé YOLO26n.", "J'ai exporté un modèle en ONNX.",
                              "Je suis disponible pour un entretien."]  # still there after the second writing: taken out
    assert "n'annonce jamais d'années d'expérience" in prompts[0]  # the rules are in the first request already
    prompts.clear()
    answers[:] = [{"subject": "Candidature", "paragraphs": ["Ingénieur IA freelance chez Fovix.", "Disponible dès maintenant."]}]
    cv.generate_letter_content(None, job, SimpleNamespace(name="IA_FR", text=CV_TEXT), {})
    assert len(prompts) == 1  # nothing to doubt: one request, as before


def test_a_year_next_to_another_number_in_the_cv_is_still_found():
    """Live check, 24 Dec 2026: 'Univ. Lyon 1 2021 – 2024' was read as the number '1 2021', so the letter's '2021' was
    doubted and the letter written a second time for nothing."""
    cv_text = "Licence EEA (Bac+3) Univ. Lyon 1 2021 – 2024\nMaster Sorbonne 2024 – 2026; 700 000 paramètres"
    assert cv.unsupported_claims(["Depuis ma licence en 2021 à Lyon, puis mon master (2024-2026) : 700 000 paramètres."],
                                 cv_text) == []


def test_the_form_message_drops_a_sentence_the_cv_does_not_support(monkeypatch):
    """24 Dec 2026 (live test): the short message pasted into a form tied a tool to a job the CV does not tie it to."""
    from jobfinder import cv as cvm
    from jobfinder.store import CVDocument, Job
    cv = CVDocument(name="IA_EN", text="Freelance AI Engineer, Fovix: trained and deployed a YOLO detector; FastAPI API. "
                                        "Orange internship: GAN for speech separation, PyTorch, Docker.", language="en")
    job = Job(uid="j", title="Computer Vision Engineer", employer="Valeo", description="Computer vision, PyTorch, CDI Paris.",
              match_json={})
    lines = ["I trained and deployed a YOLO detector at Fovix, close to your computer vision needs.",
             "I also built Kubernetes clusters with Terraform for 5 years.",
             "I am available for an interview at your convenience."]
    monkeypatch.setattr(cvm, "require_cv_consent", lambda cfg: None)
    monkeypatch.setattr(cvm, "call_json", lambda *a, **k: cvm.ShortMessage(lines=lines))
    got = cvm.generate_form_message(None, job, cv, {}, {})
    assert got.lines == [lines[0], lines[2]]
    monkeypatch.setattr(cvm, "call_json", lambda *a, **k: cvm.ShortMessage(lines=[lines[1]]))
    import pytest
    with pytest.raises(cvm.AIError):
        cvm.generate_form_message(None, job, cv, {}, {})
