"""Tracking IDs for job offers (jobfinder/jobtrack.py): 'company-a1b2c3', the CSV record, finding an ID back."""
import re

from jobfinder import jobtrack
from jobfinder.cvlib import TAG_MAX


def test_new_tag_is_the_company_then_six_characters():
    tag = jobtrack.new_tag("Société Générale")
    assert re.fullmatch(r"societe-generale-[0-9a-f]{6}", tag)
    long = jobtrack.new_tag("Compagnie Industrielle et Financière des Ingénieurs Européens")
    assert len(long) <= TAG_MAX and re.fullmatch(r"[a-z0-9-]+-[0-9a-f]{6}", long) and "--" not in long
    assert re.fullmatch(r"company-[0-9a-f]{6}", jobtrack.new_tag("  !!! "))


def test_new_tag_never_reuses_a_taken_id(monkeypatch):
    hexes = iter(["aaaaaa", "aaaaaa", "bbbbbb"])
    monkeypatch.setattr(jobtrack.secrets, "token_hex", lambda n: next(hexes))
    assert jobtrack.new_tag("Thales", {"thales-aaaaaa"}) == "thales-bbbbbb"


def test_job_key():
    assert jobtrack.job_key("thales-a1b2c3") == "trk-thales-a1b2c3"
    assert jobtrack.is_typed_key("trk-thales-a1b2c3") and not jobtrack.is_typed_key("a1b2c3d4") \
        and not jobtrack.is_typed_key("")


def test_links_are_the_cv_s_own():
    got = jobtrack.links("https://me.github.io/", "thales-a1b2c3")
    assert got == {"link": "https://me.github.io/?ref=thales-a1b2c3.pdf",
                   "qr_link": "https://me.github.io/?ref=thales-a1b2c3.qr"}


def _row(tag, generated, **kw):
    return {"generated": generated, "tag": tag, "company": kw.get("company", "Thales"),
            "title": kw.get("title", "Data Scientist"), "offer_url": kw.get("offer_url", "")}


def test_the_csv_round_trip_keeps_accents_and_order(tmp_path):
    assert jobtrack.read(tmp_path) == []
    rows = [_row("thales-111111", "2026-12-24T10:00:00+01:00"),
            _row("societe-generale-222222", "2026-12-25T09:00:00+01:00", company="Société Générale",
                 title="Ingénieur IA, Paris")]
    jobtrack.write(tmp_path, rows)
    raw = jobtrack.csv_path(tmp_path).read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel reads the accents right
    assert raw.decode("utf-8-sig").splitlines()[0].startswith("Generated,Tracking ID,Company,Job title")
    back = jobtrack.read(tmp_path)
    assert [r["tag"] for r in back] == ["societe-generale-222222", "thales-111111"]  # newest first
    assert back[0]["company"] == "Société Générale" and back[0]["title"] == "Ingénieur IA, Paris"


def test_read_finds_columns_by_their_header(tmp_path):
    p = jobtrack.csv_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("Company,My notes,Tracking ID,Generated\nThales,call back,thales-a1b2c3,2026-12-25\n,, ,\n",
                 encoding="utf-8")
    (r,) = jobtrack.read(tmp_path)
    assert (r["company"], r["tag"], r["generated"], r["title"]) == ("Thales", "thales-a1b2c3", "2026-12-25", "")


def test_tag_in_reads_a_pasted_visit():
    assert jobtrack.tag_in("thales-a1b2c3") == "thales-a1b2c3"
    assert jobtrack.tag_in("thales-a1b2c3.qr") == "thales-a1b2c3"
    assert jobtrack.tag_in("  https://me.github.io/?ref=thales-a1b2c3.pdf#top ") == "thales-a1b2c3"
    assert jobtrack.tag_in("me.github.io/?utm=x&ref=Thales-A1B2C3") == "thales-a1b2c3"
    assert jobtrack.tag_in("") == ""


def test_search_by_id_or_words():
    rows = [_row("thales-111111", "1"), _row("societe-generale-222222", "2", company="Société Générale",
                                              title="Ingénieur IA")]
    assert jobtrack.search(rows, "") == rows
    assert [r["tag"] for r in jobtrack.search(rows, "https://x.io/?ref=thales-111111.qr")] == ["thales-111111"]
    assert [r["tag"] for r in jobtrack.search(rows, "generale ingenieur")] == ["societe-generale-222222"]
    assert [r["tag"] for r in jobtrack.search(rows, "data")] == ["thales-111111"]
    assert jobtrack.search(rows, "nasa") == []


def test_the_cvs_have_their_own_folder_and_the_csv_stays_outside(tmp_path):
    assert jobtrack.folder(tmp_path) == tmp_path / "Applications"
    assert jobtrack.csv_path(tmp_path) == tmp_path / "job-tracking.csv"  # emptying the folder keeps the tracking


def test_clear_cvs_empties_only_the_folder(tmp_path):
    assert jobtrack.clear_cvs(tmp_path) == 0 and jobtrack.cvs_in(tmp_path) == (0, 0)  # no folder yet
    for tag in ("thales-111111", "orange-222222"):
        d = jobtrack.folder(tmp_path) / tag
        d.mkdir(parents=True)
        (d / "CV_Test_User.pdf").write_bytes(b"%PDF" + b"x" * 96)
        (d / "tag.json").write_text("{}")
    jobtrack.write(tmp_path, [_row("thales-111111", "1"), _row("orange-222222", "2")])
    mine = tmp_path / "CV-2026-12" / "source"
    mine.mkdir(parents=True)
    (mine / "preamble.tex").write_text("keep me")
    assert jobtrack.cvs_in(tmp_path) == (2, 200)
    assert jobtrack.clear_cvs(tmp_path) == 2
    assert jobtrack.folder(tmp_path).is_dir() and not any(jobtrack.folder(tmp_path).iterdir())
    assert [r["tag"] for r in jobtrack.read(tmp_path)] == ["orange-222222", "thales-111111"]  # the tracking stays
    assert (mine / "preamble.tex").read_text() == "keep me"
