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
