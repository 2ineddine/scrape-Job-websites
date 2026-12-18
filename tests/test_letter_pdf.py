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
