"""Tracked CVs (jobfinder/cvlib.py): the CV library is found on the disk, the CV is chosen from the offer's words, and
the built PDF's QR code and portfolio links carry a tag naming the company (the portfolio records ?ref= as 'link tag')."""
import re
import shutil
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jobfinder import cvlib, store

PRE = r"""\documentclass{article}
\usepackage{hyperref}
\usepackage{qrcode}
\providecommand{\cvspread}{1.0}\providecommand{\cvgap}{4pt}
\newcommand{\header}[3]{\noindent{\Large #1}\par #2\par\href{https://me.example.io}{\qrcode[height=1.5cm,nolink]{https://me.example.io}}}
\newcommand{\morelabel}{More on \href{https://me.example.io}{me.example.io}:}
\begin{document}
"""
BODIES = {
    "DATA_EN": r"\header{Data Scientist | Banking \& Credit Risk}{credit risk scoring, fraud, PD models, IFRS 9, Basel, SQL}{x}"
               "\n\\morelabel\\ scorecards, logistic regression, LightGBM, gradient boosting\n\\end{document}\n",
    "DATA_FR": r"\header{Data Scientist | Banque \& risque de crédit}{risque de crédit, scoring, fraude, IFRS 9, Bâle}{x}"
               "\n\\morelabel\\ grilles de score, régression logistique\n\\end{document}\n",
    "VISION_EN": r"\header{Computer Vision Engineer}{object detection, tracking, segmentation, YOLO, TensorRT, cameras}{x}"
                 "\n\\morelabel\\ OpenCV, LiDAR, point clouds\n\\end{document}\n",
}


def _library(root, design="CV-classic", bodies=BODIES):
    src = root / design / "source"
    src.mkdir(parents=True)
    (src / "preamble.tex").write_text(PRE, encoding="utf-8")
    for k, b in bodies.items():
        (src / f"body_{k}.tex").write_text(b, encoding="utf-8")
    (src / "build.sh").write_text("#!/bin/bash\n")
    return src


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    store.Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as s:
        yield s


def test_the_library_follows_the_disk(tmp_path):
    """A CV added or removed in a design's source folder is seen at the next read, with no setting."""
    src = _library(tmp_path)
    (tmp_path / "not-a-cv").mkdir()  # folders without source/preamble.tex are ignored
    ds = cvlib.designs(tmp_path)
    assert list(ds) == ["CV-classic"] and [v.key for v in ds["CV-classic"]] == ["DATA_EN", "DATA_FR", "VISION_EN"]
    (src / "body_ROBOTICS_FR.tex").write_text(BODIES["VISION_EN"])
    (src / "body_DATA_FR.tex").unlink()
    assert [v.key for v in cvlib.designs(tmp_path)["CV-classic"]] == ["DATA_EN", "ROBOTICS_FR", "VISION_EN"]
    _library(tmp_path, "CV-modern")
    assert list(cvlib.designs(tmp_path)) == ["CV-classic", "CV-modern"]
    assert cvlib.designs(tmp_path / "missing") == {}


def test_headline_and_portfolio_address_come_from_the_latex(tmp_path):
    src = _library(tmp_path)
    assert cvlib.headline(src / "body_DATA_EN.tex") == "Data Scientist | Banking & Credit Risk"
    assert cvlib.portfolio_url(src.parent) == "https://me.example.io"


def test_the_cv_is_chosen_from_the_offer_s_words_and_language(tmp_path):
    _library(tmp_path)
    vs = cvlib.designs(tmp_path)["CV-classic"]
    v, scores = cvlib.pick_variant(vs, "Data Scientist Risque de crédit", "Nous recherchons un profil pour le scoring et la "
                                   "modélisation du risque de crédit avec vous.")
    assert v.key == "DATA_FR" and scores["DATA"] > scores["VISION"]
    v, _ = cvlib.pick_variant(vs, "Perception engineer", "You will build object detection and tracking for our cameras.")
    assert v.key == "VISION_EN"
    v, _ = cvlib.pick_variant(vs, "Ingénieur vision", "Détection d'objets et suivi pour nos caméras, avec vous.")
    assert v.key == "VISION_EN"  # no French Vision CV: the English one rather than another role
    v, _ = cvlib.pick_variant(vs, "Engineer", "the and", hint="ZBRESUMEVISIONEN")  # the AI's best uploaded CV wins
    assert v.role == "VISION"


def test_tags_name_the_company_and_keep_the_characters_the_portfolio_keeps(session):
    tag = cvlib.new_tag(session, "Société Générale SA", "DATA")
    assert re.fullmatch(r"societe-generale-data-[0-9a-f]{4}", tag)
    long = cvlib.new_tag(session, "A very long company name with many words inside", "ROBOTICS")
    assert len(long) <= 40 and re.fullmatch(r"[a-z0-9-]+", long)  # tracking.ts: [^a-z0-9._-] dropped, 40 kept
    assert cvlib.tagged_url("https://me.example.io/", tag) == f"https://me.example.io/?ref={tag}"


def test_only_link_targets_get_the_tag():
    tex = (r"\href{https://me.example.io}{\qrcode{https://me.example.io/}} \href{https://me.example.io}{me.example.io}"
           r" \href{https://me.example.io/projects}{p}")
    out, n = cvlib.tagged_source(tex, "https://me.example.io", "https://me.example.io/?ref=t-1")
    assert n == 3 and out.count("?ref=t-1") == 3
    assert "{me.example.io}" in out and "{https://me.example.io/projects}" in out  # visible text, other pages: unchanged


@pytest.mark.skipif(not shutil.which("pdflatex") or not shutil.which("kpsewhich"), reason="needs TeX Live")
def test_a_tracked_cv_is_built_with_its_tagged_qr_code(tmp_path, session, monkeypatch):
    import subprocess
    if subprocess.run(["kpsewhich", "qrcode.sty"], capture_output=True).returncode:
        pytest.skip("qrcode.sty missing")
    monkeypatch.setattr(cvlib, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(cvlib, "FIT_FILE", tmp_path / "fit.json")
    _library(tmp_path / "lib")
    v = next(x for x in cvlib.designs(tmp_path / "lib")["CV-classic"] if x.key == "DATA_FR")
    rec = cvlib.make_tracked_cv(session, v, "BNP Paribas", "Data Scientist", "uid-1", "https://jobs.example/1",
                                {"first_name": "Zineddine", "last_name": "Bouhadjira"})
    assert rec.tag.startswith("bnp-paribas-data-") and rec.link == f"https://me.example.io/?ref={rec.tag}.pdf"
    assert rec.pdf_path.endswith("CV_Zineddine_Bouhadjira_Data_Scientist.pdf")  # the job title, not DATA_FR
    import pymupdf
    with pymupdf.open(rec.pdf_path) as d:
        assert d.page_count == 1
        assert {lk["uri"] for lk in d[0].get_links() if lk.get("uri")} == {rec.link}  # every click: '.pdf'
    assert cvlib.latest_for(session, "uid-1").id == rec.id
    assert '"CV-classic/DATA_FR"' in (tmp_path / "fit.json").read_text()  # the next build of this CV compiles once
    cvlib.delete_tracked(session, rec.id)
    assert cvlib.latest_for(session, "uid-1") is None and not (tmp_path / "lib" / "Tagged" / rec.tag).exists()


def test_a_design_without_a_qr_code_address_is_refused(tmp_path, session):
    src = _library(tmp_path)
    (src / "preamble.tex").write_text(PRE.replace(r"\qrcode[height=1.5cm,nolink]{https://me.example.io}", "QR"))
    v = cvlib.designs(tmp_path)["CV-classic"][0]
    with pytest.raises(RuntimeError, match="no QR code address"):
        cvlib.make_tracked_cv(session, v, "X", "", "", "", {})


# ----------------------------------------------------------------------------------------- adapting bullets to an offer
CV_PLAIN = r"\textit{LightGBM} \textit{XGBoost} scorecard credit risk Python SQL SHAP Basel"


@pytest.mark.parametrize("new, why", [
    (r"Credit-risk scorecard challenged by \textit{LightGBM} and \textit{XGBoost} on 46k applicants.", ""),
    (r"Credit-risk scorecard challenged by \textit{LightGBM} and \textit{XGBoost} on 47k applicants.", "numbers"),
    (r"Credit-risk scorecard challenged by \textit{CatBoost} and \textit{XGBoost} on 46k applicants.", "CatBoost"),
    (r"Credit-risk scorecard challenged by \href{x}{LightGBM} on 46k applicants, more text.", "LaTeX"),
    (r"Credit-risk scorecard {challenged by \textit{LightGBM} on 46k applicants.", "braces"),
    (r"Credit-risk scorecard challenged by \textit{LightGBM} & \textit{XGBoost} on 46k.", "'&'"),
    (r"Scorecard vs \textit{LightGBM}, 46k applicants, for the bank's credit risk and model validation teams, in production "
     r"with monitoring and documentation.", "longer"),
    # code review, 24 Dec 2026: a dropped '$' is a LaTeX error; a lower-case tool copied from the offer is invented
    (r"Points scorecard vs \textit{LightGBM}, \textit{XGBoost} and a blend on 46k held-out applicants ($.", "math"),
    (r"Points scorecard vs \textit{LightGBM}, \textit{XGBoost} and a blend on 46k held-out \(applicants\).", "math"),
    (r"Points scorecard challenged by \textit{LightGBM}, a pytorch net and a blend on 46k held-out applicants.", "pytorch"),
    (r"Points scorecard challenged by \textit{LightGBM}, \textit{XGBoost} and a blend on 46k held-out applicants ≥.",
     "character"),
])
def test_a_rewrite_keeps_the_facts(new, why):
    old = r"Points scorecard challenged by \textit{LightGBM}, \textit{XGBoost} and a blend on 46k held-out applicants."
    got = cvlib.safe_rewrite(old, new, CV_PLAIN + " " + old)
    assert (why in got) if why else got == ""


def test_the_body_is_adapted_only_where_the_ai_s_rewrite_is_safe():
    body = ("\\header{Data Scientist}\n{Data scientist for banking: credit risk and fraud.}\n{Portfolio}\n"
            "\\begin{bullets}\n  % CHECK: kept\n  \\item Points scorecard challenged by \\textit{LightGBM} on 46k applicants.\n"
            "  \\item Alert threshold optimised on amount saved minus review cost.\n\\end{bullets}\n")
    parts = cvlib.editable_parts(body)
    assert [t for _, _, t in parts] == ["Data scientist for banking: credit risk and fraud.",
                                       r"Points scorecard challenged by \textit{LightGBM} on 46k applicants.",
                                       "Alert threshold optimised on amount saved minus review cost."]
    seen = {}

    def ask(prompt, schema, system):
        seen["prompt"] = prompt
        return schema(parts=[{"id": 0, "text": "Banking data scientist: credit risk scoring and fraud."},
                             {"id": 1, "text": r"Credit-risk scorecard vs \textit{CatBoost} on 46k applicants."},  # invented
                             {"id": 9, "text": "out of range"}])
    new, changes = cvlib.tailor_body(body, body, "Credit Risk Analyst", "BNP Paribas", "Scoring, PD, IFRS 9", "EN", ask)
    assert "BNP Paribas" in seen["prompt"] and "[2] (max 60 characters) Alert threshold" in seen["prompt"]
    # each part with its visible length (24 Dec 2026: every rewrite of a live check came back longer, all refused)
    assert "[1] (max 58 characters) Points scorecard" in seen["prompt"]
    assert changes == [{"before": "Data scientist for banking: credit risk and fraud.",
                        "after": "Banking data scientist: credit risk scoring and fraud."}]
    assert "{Banking data scientist: credit risk scoring and fraud.}" in new and r"\textit{LightGBM}" in new and "% CHECK: kept" in new
    assert cvlib.tailor_body(body, body, "t", "e", "", "EN", ask) == (body, [])  # no offer text: nothing asked


def test_a_failed_adaptation_still_makes_the_cv(tmp_path, session, monkeypatch):
    monkeypatch.setattr(cvlib, "OUT_DIR", tmp_path / "out")
    _library(tmp_path / "lib")
    v = cvlib.designs(tmp_path / "lib")["CV-classic"][0]
    monkeypatch.setattr(cvlib, "build_pdf", lambda v, out, link, url, body=None, qr_link="": (out.write_bytes(b"%PDF"), out)[1])

    def broken(prompt, schema, system):
        raise RuntimeError("no consent")
    rec = cvlib.make_tracked_cv(session, v, "Orange", "AI Engineer", "u", "", {}, "LLM agents offer", broken)
    assert cvlib.adaptation(rec) == ([], "no consent")


def test_a_compile_error_in_the_adapted_version_falls_back_to_the_cv_s_own_wording(tmp_path, session, monkeypatch):
    monkeypatch.setattr(cvlib, "OUT_DIR", tmp_path / "out")
    _library(tmp_path / "lib")
    v = cvlib.designs(tmp_path / "lib")["CV-classic"][0]
    built = []

    def build(v, out, link, url, body=None, qr_link=""):
        built.append(body is not None)
        if body is not None:
            raise RuntimeError("LaTeX error: Missing $ inserted")
        out.write_bytes(b"%PDF")
        return out
    monkeypatch.setattr(cvlib, "build_pdf", build)
    monkeypatch.setattr(cvlib, "tailor_body", lambda *a: ("adapted", [{"before": "a", "after": "b"}]))
    rec = cvlib.make_tracked_cv(session, v, "Orange", "AI Engineer", "u", "", {}, "offer", lambda *a: None)
    changes, why = cvlib.adaptation(rec)
    assert built == [True, False] and changes == [] and "did not compile" in why


def test_one_tag_per_company_and_cv_whatever_the_order_of_the_picks(tmp_path, session, monkeypatch):
    """Measured in the app (24 Dec 2026): CV A, then CV B, then A again for one offer made a third tag; an adaptation
    that failed (the AI too slow) made a new tag at every retry. Now: A again = A's tag, and the offer's CV is A."""
    monkeypatch.setattr(cvlib, "OUT_DIR", tmp_path / "out")
    _library(tmp_path / "lib")
    vs = {v.key: v for v in cvlib.designs(tmp_path / "lib")["CV-classic"]}
    built = []

    def build(v, out, link, url, body=None, qr_link=""):
        built.append((v.key, body is not None))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.5")
        return out
    monkeypatch.setattr(cvlib, "build_pdf", build)
    a = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "Data Scientist", "u1")
    b = cvlib.make_tracked_cv(session, vs["VISION_EN"], "BNP Paribas", "Data Scientist", "u1")
    assert a.tag != b.tag and cvlib.latest_for(session, "u1").tag == b.tag
    a2 = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "Data Scientist", "u1")
    assert a2.id == a.id and a2.tag == a.tag and cvlib.latest_for(session, "u1").tag == a.tag
    assert len(built) == 2  # picked again: nothing compiled
    assert session.query(store.TrackedCV).count() == 2

    def slow(prompt, schema, system):
        raise TimeoutError("the AI did not answer within 100 s")
    r1 = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "Data Scientist", "u1", "", {}, "offer", slow)
    assert r1.tag == a.tag and cvlib.adaptation(r1) == ([], "the AI did not answer within 100 s")
    monkeypatch.setattr(cvlib, "tailor_body", lambda *a: ("adapted", [{"before": "x", "after": "y"}]))
    r2 = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "Data Scientist", "u1", "", {}, "offer", slow)
    assert r2.tag == a.tag and cvlib.adaptation(r2)[0] and built[-1] == ("DATA_EN", True)  # rebuilt, adapted, same tag
    n = len(built)
    assert cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP", "", "u1", "", {}, "offer", slow).tag == a.tag
    assert len(built) == n  # already adapted: reused as it is
    Path(r2.pdf_path).unlink()
    assert cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP", "", "u1").tag == a.tag  # PDF deleted: rebuilt, same tag
    assert session.query(store.TrackedCV).count() == 2
    other = cvlib.make_tracked_cv(session, vs["DATA_EN"], "Société Générale", "Data Scientist", "u2")
    assert other.tag != a.tag  # another offer: its own tag
    hand = [cvlib.make_tracked_cv(session, vs["DATA_EN"], "Airbus", "AI", "").tag for _ in range(2)]
    assert hand[0] != hand[1]  # the CVs page (no offer): each CV made there is a new one, as before


def test_only_real_bullets_are_editable():
    body = ("\\begin{bullets}\n"
            "  % TODO[ML-2]: \\item Deployed on Kubernetes.\n"  # a planned bullet, commented out
            "  \\item Scorecard on 46k applicants. % CHECK: the number\n"  # an inline comment
            "  \\item Alert threshold tuned. \\end{bullets}\n"  # the list closed on the same line
            "\\project{A}{B}{\n  \\item Built a scorecard.\n}\n\\job{C}{D}{x}\n")
    got = [t for _, _, t in cvlib.editable_parts(body)]
    assert got == ["Scorecard on 46k applicants.", "Alert threshold tuned.", "Built a scorecard."]


def test_offer_locks_outlive_the_page_s_reruns():
    assert cvlib.offer_lock("u1") is cvlib.offer_lock("u1") and cvlib.offer_lock("u1") is not cvlib.offer_lock("u2")


def test_a_cv_that_never_builds_is_not_warmed_again(tmp_path, monkeypatch):
    monkeypatch.setattr(cvlib, "FIT_FILE", tmp_path / "fit.json")
    _library(tmp_path / "lib")
    v = cvlib.designs(tmp_path / "lib")["CV-classic"][0]
    assert cvlib.needs_fit(v)
    cvlib._save_fit(f"{v.design}/{v.key}", {"sha": cvlib._sha(v), "error": "does not fit"})
    assert not cvlib.needs_fit(v)
    (v.body).write_text(BODIES["DATA_EN"] + "% changed\n")
    assert cvlib.needs_fit(v)  # its source changed: tried again


@pytest.mark.parametrize("fits_from", range(len(cvlib.SETTINGS) + 1))
@pytest.mark.parametrize("hint", [None, 0, 5, 7, 10])
def test_the_spacing_search_finds_build_sh_s_spacing_in_few_compiles(fits_from, hint):
    """Measured 24 Dec 2026: the first build of a CV tried the spacings one by one (7 compiles, ~18 s per CV, 7 min for
    the 24 CVs at launch). The search finds the same spacing (the most generous that fits) in ~2 compiles with its
    other language's spacing as the hint, at most 6 with a wrong hint, 4 without."""
    order = list(cvlib.SETTINGS)
    tried = []

    def one_page(sp):
        tried.append(sp)
        return order.index(sp) >= fits_from
    got = cvlib._search(order, one_page, order[hint] if hint is not None else None)
    assert got == (order[fits_from] if fits_from < len(order) else None)
    assert len(tried) == len(set(tried)) and len(tried) <= (6 if hint is not None else 4)
    if hint is not None and hint == fits_from and 0 < hint:
        assert len(tried) == 2  # the hint fits, its more generous neighbour does not: done


def test_the_hint_is_the_other_language_s_spacing_else_the_design_s_usual_one(tmp_path):
    _library(tmp_path)
    vs = {v.key: v for v in cvlib.designs(tmp_path)["CV-classic"]}
    fits = {"CV-classic/DATA_EN": {"sha": "x", "spacing": ["1.06", "6pt"]},
            "CV-classic/VISION_EN": {"sha": "y", "error": "does not fit"},
            "CV-other/VISION_EN": {"sha": "z", "spacing": ["1.20", "10pt"]}}
    assert cvlib._hint(fits, vs["DATA_FR"]) == ("1.06", "6pt")
    assert cvlib._hint(fits, vs["VISION_EN"]) == ("1.06", "6pt")  # the design's usual spacing, never another design's
    assert cvlib._hint({}, vs["DATA_FR"]) is None


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="needs TeX Live")
def test_a_build_never_leaves_half_a_pdf_and_keeps_the_spacing_it_found(tmp_path, monkeypatch):
    monkeypatch.setattr(cvlib, "FIT_FILE", tmp_path / "fit.json")
    _library(tmp_path / "lib")
    v = next(x for x in cvlib.designs(tmp_path / "lib")["CV-classic"] if x.key == "DATA_EN")
    calls = []
    real = cvlib._compile
    monkeypatch.setattr(cvlib, "_compile", lambda *a: calls.append(a[3]) or real(*a))
    out = cvlib.build_pdf(v, tmp_path / "out" / "cv.pdf")
    assert out.read_bytes()[:4] == b"%PDF" and not list((tmp_path / "out").glob("*.part"))
    assert len(calls) <= 4 and '"1.20"' in (tmp_path / "fit.json").read_text()  # a short CV: the most generous spacing
    calls.clear()
    cvlib.build_pdf(v, tmp_path / "out" / "cv2.pdf")
    assert calls == [cvlib.SETTINGS[0]]  # known: one compile


# ----------------------------------------------------------------------------------------- filling: only what is needed
class _Field:
    def __init__(self, got):
        self.got = got

    def set_input_files(self, f, timeout=0):
        self.got.append(f["name"])


class _Frame:
    def __init__(self):
        self.got = []

    def locator(self, sel):
        return _Field(self.got)


def test_a_letter_is_written_only_for_a_form_with_a_letter_field(tmp_path):
    from jobfinder import apply
    pdf = tmp_path / "l.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    calls = []

    def maker():
        calls.append(1)
        return str(pdf)
    fr = _Frame()
    cv_only = [(fr, {"files": [{"id": "1", "label": "CV / Resume"}]})]
    assert apply.attach_letter(cv_only, maker) == 0 and calls == []  # no letter field: nothing written
    with_letter = [(fr, {"files": [{"id": "1", "label": "CV"}, {"id": "2", "label": "Lettre de motivation"}]})]
    assert apply.attach_letter(with_letter, maker, name="Lettre_A_B.pdf") == 1 and calls == [1]
    assert fr.got == ["Lettre_A_B.pdf"]
    assert apply.attach_letter(with_letter, lambda: "") == 0  # the AI could not write it: the field is left to the user


class _Page:
    def __init__(self, sent, finish_at):
        self.t, self.sent, self.finish_at = 0, sent, finish_at

    def wait_for_timeout(self, ms):
        self.t += ms
        if self.t >= self.finish_at:
            self.sent.open.clear()


def test_the_cv_reading_wait_ends_once_the_website_has_answered():
    from jobfinder import apply
    sent = type("S", (), {})()
    sent.open, sent.posted = {"upload"}, 1
    assert apply._read_cv_wait(_Page(sent, 500), sent) == 1250  # answered by 0.5 s, then 1 s quiet: 2.75 s saved
    sent.open, sent.posted = set(), 0
    assert apply._read_cv_wait(_Page(sent, 0), sent) == 4000  # nothing sent yet (a late upload): the 4 s are kept


def test_an_analytics_beacon_never_ends_the_cv_reading_wait():
    from jobfinder import apply

    class Req:
        def __init__(self, url, kind="xhr", method="POST"):
            self.url, self.resource_type, self.method = url, kind, method
    sent = apply._Sent.__new__(apply._Sent)
    sent.urls, sent.open, sent.posted = [], set(), 0
    sent._sent(Req("https://www.google-analytics.com/g/collect?v=2"))
    sent._sent(Req("https://site.example/beacon", "ping"))
    assert sent.posted == 0
    sent._sent(Req("https://site.example/api/resume/parse"))
    assert sent.posted == 1


# ----------------------------------------------------------------------------------------- one AI call per offer
def test_an_offer_is_compared_with_one_cv_only(session, monkeypatch):
    """24 Dec 2026: the AI compares the offer with ONE CV (chosen from the words, in the offer's language), not with
    every uploaded CV: one call per offer. The card can compare another CV; the first result is kept."""
    from jobfinder import cv as cvm
    texts = {"ZBRESUMEDATAEN": "Data scientist banking credit risk scoring PD IFRS9 Basel SQL logistic regression",
             "ZBRESUMEDATAFR": "Data scientist banque risque de crédit scoring et validation des modèles pour la banque",
             "ZBRESUMEVISIONEN": "Computer vision engineer object detection YOLO tracking segmentation cameras TensorRT"}
    for n, t in texts.items():
        session.add(store.CVDocument(name=n, text=t, enabled=True, status="ok"))
    job = store.Job(uid="j1", title="Computer Vision Engineer - object detection", employer="Valeo",
                    description="We build YOLO object detection and tracking for cameras with the team.")
    session.add(job)
    session.commit()
    calls = []

    def fake(prompt, schema, cfg, s, keys, system=None):
        calls.append(re.search(r"CV \((\w+)\)", prompt).group(1))
        return schema(match_score=70, confidence=0.8)
    monkeypatch.setattr(cvm, "call_json", fake)
    monkeypatch.setattr(cvm, "require_cv_consent", lambda cfg: None)
    cvm.match_job(session, job, {}, {})
    assert calls == ["ZBRESUMEVISIONEN"] and job.best_cv == "ZBRESUMEVISIONEN"
    fr = store.Job(uid="j2", title="Data scientist risque de crédit", employer="BNP",
                   description="Vous rejoindrez la banque pour le scoring et la validation des modèles de risque.")
    assert cvm.pick_cv(session.query(store.CVDocument).all(), fr).name == "ZBRESUMEDATAFR"
    cvm.match_job(session, job, {}, {}, only="ZBRESUMEDATAEN")
    assert calls[-1] == "ZBRESUMEDATAEN" and set(job.match_json) == {"ZBRESUMEVISIONEN", "ZBRESUMEDATAEN"}


def test_the_portfolio_visit_log_says_which_company_opened_its_cv():
    """24 Dec 2026: the visit sheet (CSV) is matched to the tracked CVs by tag: visits, last day, where, contact."""
    csv_text = ("first seen,last seen,visit id,IP,city,region,country,network / company,referrer,landing page,"
                "language,theme,device,screen,timezone,time on site (s),max scroll %,sections viewed,projects opened,"
                "links clicked,updates,consent,link tag,visitor id,visit #,first visit,contact form sent\n"
                "2026-12-26 09:10,2026-12-26 09:14,s1,1.2.3.4,Paris,IDF,FR,Societe Generale,,/,fr,dark,desktop,,,"
                "240,90,,KYC agent,,,,societe-generale-data-c694,v1,1,yes,\n"
                "2026-12-27 18:00,2026-12-27 18:02,s2,1.2.3.4,Paris,IDF,FR,Societe Generale,,/,fr,dark,mobile,,,"
                "60,40,,,,,,Societe-Generale-DATA-c694,v1,2,no,yes\n"
                "2026-12-27 19:00,2026-12-27 19:01,s3,5.6.7.8,Lyon,,FR,Free,linkedin.com,/,fr,,,,,10,5,,,,,,,v2,1,yes,\n")
    v = cvlib.read_visits(csv_text.encode())
    assert list(v) == ["societe-generale-data-c694"]  # the LinkedIn visit without a tag is ignored
    got = v["societe-generale-data-c694"]
    assert got["visits"] == 2 and got["seconds"] == 300 and got["contact"] and got["first"] == "2026-12-26 09:10"
    assert got["last"] == "2026-12-27 18:02" and got["where"] == "Paris, Societe Generale"
    assert cvlib.opened_label(got) == "2× · 27 Dec · Paris, Societe Generale · contact ✓"
    assert cvlib.opened_label(None) == ""


def test_the_role_comes_from_the_cv_headlines_when_every_cv_shares_the_words(tmp_path):
    """Critic, 24 Dec 2026: 'Computer Vision Engineer' gave AUDIO_FR (every CV says 'computer vision'; the tie went to
    the first role, and a title alone read as French). The CV's headline now sets the roles apart."""
    common = "Python PyTorch computer vision deep learning Docker FastAPI ROS 2 audio data"
    heads = {"AUDIO_EN": "Audio & Speech AI Engineer", "AUDIO_FR": "Ingénieur IA Audio & Parole",
             "IA_EN": "AI Engineer | LLMs, Agents & MLOps", "IA_FR": "Ingénieur IA | LLM, agents & MLOps",
             "VISION_EN": "Computer Vision Engineer", "VISION_FR": "Ingénieur Vision par Ordinateur",
             "DATA_EN": "Data Scientist | Banking & Credit Risk", "DATA_FR": "Data Scientist | Banque & risque de crédit"}
    _library(tmp_path, bodies={k: "\\header{%s}{%s}{x}\n" % (h, common) for k, h in heads.items()})
    vs = cvlib.designs(tmp_path)["CV-classic"]
    pick = lambda t, d="": cvlib.pick_variant(vs, t, d)[0].key  # noqa: E731
    assert pick("Computer Vision Engineer") == "VISION_EN"
    assert pick("Ingénieur IA générative (H/F)") == "IA_FR"
    assert pick("Speech AI Engineer") == "AUDIO_EN"
    assert pick("Data Scientist") == "DATA_EN"
    assert pick("Ingénieur vision par ordinateur", "détection et suivi pour les caméras") == "VISION_FR"
    assert cvlib.offer_language("Computer Vision Engineer", "") == "EN"
    assert cvlib.offer_language("Ingénieur robotique (H/F)", "") == "FR"


def test_an_applied_scientist_offer_does_not_get_the_banking_data_scientist_cv(tmp_path):
    """Live check with the real free models, 24 Dec 2026: Mistral's 'Applied Scientist, EMEA' (pre-training and
    post-training of models) got 'Data Scientist | Banking & Credit Risk' on the single word 'Scientist', which only
    that headline has. A job noun qualified otherwise in the title no longer decides; 'Data Scientist' still does."""
    common = "Python PyTorch Docker FastAPI"
    cvs = {"AUDIO_EN": ("Audio & Speech AI Engineer", "speech recognition diarization"),
           "IA_EN": ("AI Engineer | LLMs, Agents & MLOps", "LLM pre-training post-training agents RAG"),
           "VISION_EN": ("Computer Vision Engineer", "object detection tracking"),
           "DATA_EN": ("Data Scientist | Banking & Credit Risk", "credit risk scoring Basel"),
           "ML_EN": ("Machine Learning Engineer | Deep Learning", "deep learning training pipelines")}
    _library(tmp_path, bodies={k: "\\header{%s}{%s %s}{x}\n" % (h, common, w) for k, (h, w) in cvs.items()})
    vs = cvlib.designs(tmp_path)["CV-classic"]
    pick = lambda t, d="": cvlib.pick_variant(vs, t, d, "EN")[0].key  # noqa: E731
    llm = "You will contribute to the pre-training and post-training of LLM models and build agents."
    assert pick("Applied Scientist, EMEA", llm) == "IA_EN" and pick("Research Scientist", llm) == "IA_EN"
    assert pick("Data Scientist", "credit risk scoring models") == "DATA_EN"
    assert pick("Senior Data Scientist", llm) == "DATA_EN"  # 'Data Scientist' named in full: that CV, whatever the text
    assert pick("Scientist") == "DATA_EN"  # the noun alone, with nothing else: still the CV that says it


def test_visit_dates_from_a_google_sheets_export_are_read_as_dates():
    """Critic, 24 Dec 2026: the sheet exports '24/12/2026 09:14:00'; compared as text, 02/01/2027 came before."""
    csv_text = ("first seen,last seen,city,network / company,link tag\n"
                "24/12/2026 09:10:00,24/12/2026 09:14:00,Paris,BNP,bnp-data-1a2b\n"
                "02/01/2027 18:00:00,02/01/2027 18:05:00,La Défense,BNP,bnp-data-1a2b\n")
    v = cvlib.read_visits(csv_text)["bnp-data-1a2b"]
    assert v["first"] == "2026-12-24 09:10" and v["last"] == "2027-01-02 18:05" and v["where"] == "La Défense, BNP"
    assert cvlib.opened_label(v).startswith("2× · 02 Jan")


def test_a_long_french_description_decides_the_language_over_the_title():
    desc = ("Vous rejoindrez notre équipe pour concevoir des solutions d'IA générative avec nos clients. " * 5)
    assert cvlib.offer_language("TECH LEAD IA GEN", desc, "en") == "FR"
    assert cvlib.offer_language("Tech Lead GenAI", "", "en") == "EN"  # a title alone: the AI's reading stands


def test_a_scan_of_the_qr_code_is_told_apart_from_a_click_in_the_pdf():
    """24 Dec 2026: the printed QR code says '<tag>.qr' (a phone scanned the CV), every link of the PDF '<tag>.pdf'."""
    tex = (r"\href{https://me.example.io}{\qrcode[height=1.7cm,nolink]{https://me.example.io}} "
           r"\href{https://me.example.io}{me.example.io}")
    out, n = cvlib.tagged_source(tex, "https://me.example.io", cvlib.tagged_url("https://me.example.io", "bnp-data-1a2b", "pdf"),
                                 cvlib.tagged_url("https://me.example.io", "bnp-data-1a2b", "qr"))
    assert n == 3 and out.count("?ref=bnp-data-1a2b.pdf") == 2
    assert r"\qrcode[height=1.7cm,nolink]{https://me.example.io/?ref=bnp-data-1a2b.qr}" in out
    longest = "a" * 22 + "-" + "b" * 8 + "-1a2b.qr"  # the longest tag new_tag makes, with its channel
    assert len(longest.replace(".qr", ".pdf")) <= 40  # what the portfolio keeps of ?ref=
    assert cvlib.split_tag("bnp-data-1a2b.qr") == ("bnp-data-1a2b", "scan")
    assert cvlib.split_tag("bnp-data-1a2b.pdf") == ("bnp-data-1a2b", "click")
    assert cvlib.split_tag("bnp-data-1a2b") == ("bnp-data-1a2b", "")  # CVs sent before the channels


def test_scans_and_clicks_are_counted_under_one_tag():
    csv_text = ("first seen,city,network / company,link tag\n"
                "2026-12-24 09:10:00,Paris,BNP,bnp-data-1a2b.qr\n"
                "2026-12-24 11:00:00,Paris,BNP,bnp-data-1a2b.pdf\n"
                "2026-12-25 10:00:00,Paris,BNP,bnp-data-1a2b.pdf\n")
    v = cvlib.read_visits(csv_text)
    assert list(v) == ["bnp-data-1a2b"] and (v["bnp-data-1a2b"]["scan"], v["bnp-data-1a2b"]["click"]) == (1, 2)
    assert cvlib.opened_label(v["bnp-data-1a2b"]).startswith("3× (1 scan + 2 clicks) · 25 Dec")


def test_the_cv_text_the_ai_reads_has_no_layout_words(tmp_path):
    """24 Dec 2026: the letter, the form message and the interview prep read 'Fovix 0.5em graytext ( https://fovix.fr
    fovix.fr )', 'bullets' and '( BoT-SORT )' from the CV's LaTeX."""
    body = ("\\header{AI Engineer}{Engineer.}{Portfolio}\n% CHECK: hidden\n"
            "\\job{Freelance AI Engineer}{Sept. 2026 -- Present}\n{Fovix\\hspace{0.5em}{\\normalfont\\small\\color{graytext}"
            "(\\href{https://fovix.fr}{fovix.fr}) road SaaS}}{Paris}\n\\begin{bullets}\n"
            "  \\item Deployed the detector (\\textit{BoT-SORT}) with \\textit{ONNX} + \\textit{Triton}.\n\\end{bullets}\n")
    _library(tmp_path, bodies={"IA_EN": body})
    v = cvlib.designs(tmp_path)["CV-classic"][0]
    t = cvlib.variant_text(v)
    assert "Fovix (fovix.fr) road SaaS" in t and "- Deployed the detector (BoT-SORT) with ONNX + Triton." in t
    assert not any(w in t for w in ("0.5em", "graytext", "bullets", "https://fovix.fr", "CHECK", "\\"))


def test_a_rewrite_that_only_drops_the_italics_is_no_adaptation():
    """Live check, 24 Dec 2026: 4 of the 6 'changes' made to a robotics CV only removed \\textit{} from its tool names
    (the CV lost its italics and the card listed them as adaptations)."""
    body = ("\\header{Robotics Engineer}\n{Robotics engineer: perception and control.}\n{Portfolio}\n\\begin{bullets}\n"
            "  \\item Navigation stack in \\textit{ROS~2}, line following with \\textit{OpenCV}, LiDAR obstacle avoidance.\n"
            "\\end{bullets}\n")
    ask = lambda prompt, schema, system: schema(parts=[  # noqa: E731
        {"id": 1, "text": "Navigation stack in ROS~2 , line following with OpenCV, LiDAR obstacle avoidance."},
        {"id": 0, "text": "Robotics engineer: control and perception."}])
    new, changes = cvlib.tailor_body(body, body, "Robotics Engineer", "Wandercraft", "ROS 2, control", "EN", ask)
    assert changes == [{"before": "Robotics engineer: perception and control.", "after": "Robotics engineer: control and perception."}]
    assert "\\textit{ROS~2}" in new and "\\textit{OpenCV}" in new


def test_a_profile_rewrite_that_claims_a_field_the_cv_never_names_is_refused():
    """Live check, 24 Dec 2026: for a 'middleware' offer, a robotics CV's profile 'perception, estimation d'état et
    commande sous ROS 2' became 'développement middleware robotique sous ROS 2' (no line of the CV says middleware).
    The offer's own word for what the CV shows is still accepted."""
    cv_tex = ("\\header{Ingénieur Robotique}{Ingénieur robotique : perception, estimation d'état et commande sous ROS 2 "
              "(C++, Python).}{x}\n\\item Calibration caméra et LiDAR ; scorecard de détection ; développement en C++.\n")
    old = "Ingénieur robotique : perception, estimation d'état et commande sous ROS 2 (C++, Python)."
    assert cvlib.safe_rewrite(old, "Ingénieur robotique : développement middleware robotique sous ROS 2 (C++, Python).",
                              cv_tex) == "'middleware' is not on the CV"
    assert cvlib.safe_rewrite(old, "Ingénieur robotique : commande, perception et estimation d'état sous ROS 2 (C++, Python).",
                              cv_tex) == ""


def test_the_forms_get_the_linkedin_address_of_the_cv_when_the_details_leave_it_empty(tmp_path):
    from jobfinder import cvlib
    src = tmp_path / "D" / "source"
    src.mkdir(parents=True)
    (src / "preamble.tex").write_text(r"\href{https://fr.linkedin.com/in/jane-doe}{linkedin.com/in/jane-doe}", encoding="utf-8")
    (src / "body_IA_EN.tex").write_text(r"\header{AI Engineer}{x}", encoding="utf-8")
    assert cvlib.linkedin_url(tmp_path) == "https://fr.linkedin.com/in/jane-doe"
    assert cvlib.linkedin_url(tmp_path / "none", ["Jane · linkedin.com/in/jane-d · Paris"]) == "https://www.linkedin.com/in/jane-d"
    assert cvlib.linkedin_url(tmp_path / "none", ["no link here"]) == ""


def test_a_custom_tag_keeps_the_user_s_words_and_the_characters_the_portfolio_keeps():
    """The user's request (25 Dec 2026): a tag of their own on the QR code and the links (a job fair, a post...)."""
    assert cvlib.clean_custom_tag("Forum VivaTech 2027 !") == "forum-vivatech-2027"
    assert cvlib.clean_custom_tag("France Travail") == "france-travail"  # no word dropped, unlike a company's slug
    assert cvlib.clean_custom_tag("salon.été") == "salon-ete"  # a '.' would read as a channel ('.qr', '.pdf')
    assert len(cvlib.clean_custom_tag("x" * 80)) == cvlib.TAG_MAX
    assert len(cvlib.tagged_url("https://me.example.io", "x" * cvlib.TAG_MAX, "pdf").split("ref=")[1]) <= 40
    assert cvlib.clean_custom_tag("!!!") == ""


def _fake_build(calls):
    def build(v, out, link="", url="", body=None, qr_link=""):
        calls.append((v.key, out.name, link, qr_link))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 fake")
        return out
    return build


def test_custom_tag_cvs_are_saved_in_the_cv_folder_and_listed_from_the_disk(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cvlib, "build_pdf", _fake_build(calls))
    lib = tmp_path / "lib"
    _library(lib)
    vs = {v.key: v for v in cvlib.designs(lib)["CV-classic"]}
    me = {"first_name": "Zineddine", "last_name": "Bouhadjira"}
    meta = cvlib.make_custom_cvs([vs["DATA_EN"], vs["DATA_FR"]], "Forum VivaTech", "job fair", me, lib)
    folder = lib / "Tagged" / "forum-vivatech"
    assert meta["tag"] == "forum-vivatech" and (folder / "tag.json").is_file()
    assert {c[2] for c in calls} == {"https://me.example.io/?ref=forum-vivatech.pdf"}  # a click in the PDF
    assert {c[3] for c in calls} == {"https://me.example.io/?ref=forum-vivatech.qr"}  # a scan of the QR code
    names = sorted(p.name for p in folder.glob("*.pdf"))  # both titles are 'Data Scientist': the language tells them apart
    assert names == ["CV_Zineddine_Bouhadjira_Data_Scientist.pdf", "CV_Zineddine_Bouhadjira_Data_Scientist_FR.pdf"]
    assert list(cvlib.designs(lib)) == ["CV-classic"]  # the Tagged folder is never taken for a design

    again = cvlib.make_custom_cvs([vs["DATA_EN"], vs["VISION_EN"]], "forum-vivatech", "", me, lib)  # added to the tag
    assert len(list(folder.glob("*.pdf"))) == 3 and again["made"] == ["VISION_EN"] and again["same"] == ["DATA_EN"]
    assert len(calls) == 3  # DATA_EN unchanged: the same file, nothing compiled
    cvlib.make_custom_cvs([vs["VISION_EN"]], "linkedin post", "", me, lib)
    (lib / "Tagged" / "by-hand").mkdir()
    (lib / "Tagged" / "by-hand" / "old.pdf").write_bytes(b"%PDF")  # a PDF put there by hand is listed too
    import os
    os.utime(lib / "Tagged" / "by-hand" / "old.pdf", (1_700_000_000, 1_700_000_000))  # from 2023: listed last
    listed = cvlib.custom_tags(lib)
    assert [t["tag"] for t in listed][::2] == ["linkedin-post", "by-hand"] and {t["tag"] for t in listed} == {
        "linkedin-post", "forum-vivatech", "by-hand"}
    fv = next(t for t in listed if t["tag"] == "forum-vivatech")
    assert fv["note"] == "job fair" and sorted(f["variant"] for f in fv["files"]) == ["DATA_EN", "DATA_FR", "VISION_EN"]
    assert next(t for t in listed if t["tag"] == "by-hand")["files"][0]["file"] == "old.pdf"

    (folder / "CV_Zineddine_Bouhadjira_Data_Scientist_FR.pdf").unlink()  # deleted by hand: no longer listed
    assert len(next(t for t in cvlib.custom_tags(lib) if t["tag"] == "forum-vivatech")["files"]) == 2
    cvlib.delete_custom("forum-vivatech", lib, "CV_Zineddine_Bouhadjira_Data_Scientist.pdf")
    assert [f["variant"] for f in next(t for t in cvlib.custom_tags(lib) if t["tag"] == "forum-vivatech")["files"]] \
        == ["VISION_EN"]
    cvlib.delete_custom("forum-vivatech", lib)
    assert not folder.exists() and "forum-vivatech" not in {t["tag"] for t in cvlib.custom_tags(lib)}


def test_a_custom_tag_is_refused_when_empty_or_already_an_offer_s_tag(tmp_path, monkeypatch):
    monkeypatch.setattr(cvlib, "build_pdf", _fake_build([]))
    lib = tmp_path / "lib"
    _library(lib)
    v = cvlib.designs(lib)["CV-classic"][0]
    with pytest.raises(ValueError):
        cvlib.make_custom_cvs([v], " !! ", "", {}, lib)
    with pytest.raises(ValueError):
        cvlib.make_custom_cvs([v], "bnp-paribas-data-1a2b", "", {}, lib, taken={"bnp-paribas-data-1a2b"})
    with pytest.raises(ValueError):
        cvlib.make_custom_cvs([], "fair", "", {}, lib)
    assert not (lib / "Tagged").exists() or not any((lib / "Tagged").iterdir())


def test_deleting_a_custom_tag_never_leaves_the_tagged_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(cvlib, "build_pdf", _fake_build([]))
    lib = tmp_path / "lib"
    _library(lib)
    cvlib.make_custom_cvs([cvlib.designs(lib)["CV-classic"][0]], "fair", "", {}, lib)
    cvlib.delete_custom("..", lib)
    cvlib.delete_custom("../CV-classic", lib)
    cvlib.delete_custom("fair", lib, "../../CV-classic/source/preamble.tex")
    cvlib.delete_custom("fair", lib, "tag.json")
    assert (lib / "CV-classic" / "source" / "preamble.tex").is_file() and (lib / "Tagged" / "fair" / "tag.json").is_file()
    assert len(cvlib.custom_tags(lib)) == 1


def test_a_custom_tag_cv_is_built_with_the_tag_on_every_link(tmp_path, monkeypatch):
    import subprocess
    if subprocess.run(["kpsewhich", "qrcode.sty"], capture_output=True).returncode:
        pytest.skip("qrcode.sty missing")
    monkeypatch.setattr(cvlib, "FIT_FILE", tmp_path / "fit.json")
    lib = tmp_path / "lib"
    _library(lib)
    v = next(x for x in cvlib.designs(lib)["CV-classic"] if x.key == "VISION_EN")
    cvlib.make_custom_cvs([v], "jobdating-paris", "", {"first_name": "Zineddine", "last_name": "Bouhadjira"}, lib)
    pdf = lib / "Tagged" / "jobdating-paris" / "CV_Zineddine_Bouhadjira_Computer_Vision_Engineer.pdf"
    import pymupdf
    with pymupdf.open(pdf) as d:
        assert d.page_count == 1
        assert {lk["uri"] for lk in d[0].get_links() if lk.get("uri")} == {"https://me.example.io/?ref=jobdating-paris.pdf"}


def test_every_version_of_a_tagged_cv_is_kept_and_the_newest_has_the_clean_name(tmp_path, monkeypatch):
    """The user's request (25 Dec 2026): every version of a tagged CV saved, each one seen and removed in the app."""
    calls = []
    monkeypatch.setattr(cvlib, "build_pdf", _fake_build(calls))
    lib = tmp_path / "lib"
    _library(lib)
    v = next(x for x in cvlib.designs(lib)["CV-classic"] if x.key == "VISION_EN")
    folder = lib / "Tagged" / "fair"
    cvlib.make_custom_cvs([v], "fair", "", {}, lib)
    v.body.write_text(v.body.read_text(encoding="utf-8").replace("OpenCV", "OpenCV, PyTorch"), encoding="utf-8")
    cvlib.make_custom_cvs([v], "fair", "", {}, lib)  # the CV was edited: a second version
    assert sorted(p.name for p in folder.glob("*.pdf")) == ["CV_Computer_Vision_Engineer.pdf",
                                                            "CV_Computer_Vision_Engineer_v1.pdf"]
    files = cvlib.custom_tags(lib)[0]["files"]
    assert [(f["version"], f["latest"]) for f in files] == [(2, True), (1, False)]  # newest first
    assert len(calls) == 2
    cvlib.make_custom_cvs([v], "fair", "", {}, lib)
    assert len(calls) == 2 and len(list(folder.glob("*.pdf"))) == 2  # unchanged: no third copy
    cvlib.delete_custom("fair", lib, "CV_Computer_Vision_Engineer.pdf")  # the newest removed: v1 takes its name back
    files = cvlib.custom_tags(lib)[0]["files"]
    assert [(f["file"], f["version"], f["latest"]) for f in files] == [("CV_Computer_Vision_Engineer.pdf", 1, True)]


def test_an_offer_s_cv_can_take_a_tag_the_user_types_and_keeps_its_versions(tmp_path, session, monkeypatch):
    calls = []
    monkeypatch.setattr(cvlib, "build_pdf", _fake_build(calls))
    lib = tmp_path / "lib"
    _library(lib)
    vs = {v.key: v for v in cvlib.designs(lib)["CV-classic"]}
    rec = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "Data Scientist", "u1", tag="BNP Forum")
    assert rec.tag == "bnp-forum" and rec.link == "https://me.example.io/?ref=bnp-forum.pdf"
    assert Path(rec.pdf_path) == lib / "Tagged" / "bnp-forum" / "CV_Data_Scientist.pdf"
    assert cvlib.custom_tags(lib)[0]["kind"] == "offer" and cvlib.custom_tags(lib)[0]["employer"] == "BNP Paribas"
    assert cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "", "u1", tag="bnp-forum").id == rec.id
    assert len(calls) == 1  # the same CV, the same tag: nothing compiled
    with pytest.raises(ValueError):  # another offer
        cvlib.make_tracked_cv(session, vs["DATA_EN"], "Société Générale", "", "u2", tag="bnp-forum")
    cvlib.make_custom_cvs([vs["VISION_EN"]], "vivatech", "", {}, lib)
    with pytest.raises(ValueError):  # the user's own tag of a job fair
        cvlib.make_tracked_cv(session, vs["DATA_EN"], "Airbus", "", "u3", tag="vivatech")
    with pytest.raises(ValueError):  # and the other way round
        cvlib.make_custom_cvs([vs["VISION_EN"]], "bnp-forum", "", {}, lib)
    vs["DATA_EN"].body.write_text(vs["DATA_EN"].body.read_text(encoding="utf-8") + "% edited\n", encoding="utf-8")
    again = cvlib.make_tracked_cv(session, vs["DATA_EN"], "BNP Paribas", "", "u1")  # the CV edited: a new version
    assert again.id == rec.id and again.tag == "bnp-forum" and len(calls) == 3 and calls[-1][0] == "DATA_EN"
    assert sorted(p.name for p in (lib / "Tagged" / "bnp-forum").glob("*.pdf")) == ["CV_Data_Scientist.pdf",
                                                                                    "CV_Data_Scientist_v1.pdf"]
    cvlib.delete_custom("bnp-forum", lib, "CV_Data_Scientist.pdf", session)  # its record follows the newest left
    assert Path(session.get(store.TrackedCV, rec.id).pdf_path).is_file()
    cvlib.delete_custom("bnp-forum", lib, s=session)
    assert session.query(store.TrackedCV).filter_by(tag="bnp-forum").count() == 0


def test_a_saved_cv_can_be_viewed_in_the_app(tmp_path):
    import pymupdf
    pdf = tmp_path / "cv.pdf"
    with pymupdf.open() as d:
        d.new_page().insert_text((72, 72), "Data Scientist")
        d.save(pdf)
    png = cvlib.page_png(pdf, 600)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and cvlib.page_png(pdf, 600) is png  # made once while the file is unchanged
