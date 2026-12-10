"""The website files read by themselves (the user's request, 10 Dec 2026): every websites*.html next to app.py, in their
number's order, and the files added from the app (kept, read again at each launch); pasted URLs kept the same way."""
from jobfinder import website_files as wf


def _page(*urls):
    return "<html><body>" + "".join(f'<a href="{u}">{u}</a>' for u in urls) + "</body></html>"


def test_the_website_files_are_found_in_their_number_s_order_and_added_files_are_kept(tmp_path):
    root, extra = tmp_path / "app", tmp_path / "app" / "data" / "website_files"
    root.mkdir()
    for name, url in (("websites.html", "https://a.fr/jobs"), ("websites2.html", "https://b.fr/jobs"),
                      ("websites10.html", "https://c.fr/jobs"), ("notes.html", "https://x.fr")):
        (root / name).write_text(_page(url), encoding="utf-8")
    assert [p.name for p in wf.website_files(root, extra)] == ["websites.html", "websites2.html", "websites10.html"]
    sig = wf.signature(wf.website_files(root, extra))
    added = wf.add_file("Mes sites (2).html", _page("https://d.fr/careers", "https://a.fr/jobs").encode(), extra)
    again = wf.add_file("Mes sites (2).html", _page("https://e.fr/careers").encode(), extra)
    assert added.name == "Mes_sites_2_.html" and again.name == "Mes_sites_2_-2.html"  # never overwritten
    files = wf.website_files(root, extra)
    assert [p.name for p in files][:3] == ["websites.html", "websites2.html", "websites10.html"]  # the project's first
    assert {p.name for p in files[3:]} == {"Mes_sites_2_.html", "Mes_sites_2_-2.html"} and wf.signature(files) != sig
    urls, origins, skipped = wf.read(files)
    assert len(urls) == 5 and sorted(origins["https://a.fr/jobs"]) == ["Mes_sites_2_.html", "websites.html"] and not skipped
    p = wf.add_pasted(["https://f.fr/jobs"], extra)
    wf.add_pasted(["https://g.fr/jobs", "https://f.fr/jobs"], extra)
    assert wf.read([p])[0] == ["https://f.fr/jobs", "https://g.fr/jobs"]  # pasted ones kept, each once
    assert wf.remove_file("Mes_sites_2_-2.html", extra) and not wf.remove_file("websites.html", extra)
    assert (root / "websites.html").exists()  # the project's own files are never removed from the app
    (extra / "big.html").write_bytes(b"x" * (wf.MAX_BYTES + 1))
    assert "big.html" in wf.read(wf.website_files(root, extra))[2]


def test_a_website_added_to_a_file_is_added_with_the_results_kept_and_only_a_removal_asks_for_a_reload(tmp_path, monkeypatch):
    """10 Dec 2026 (Safran.AI's Lever board added to websites10.html): a changed file used to ask for a reload that clears
    every result; its new websites are now added by themselves, the results kept."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from jobfinder import store
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setattr(wf, "website_files", lambda *a: sorted(root.glob("websites*.html")))  # never the project's files
    (root / "websites.html").write_text(_page("https://a.fr/jobs", "https://b.fr/jobs"), encoding="utf-8")
    eng = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    store.Base.metadata.create_all(eng)
    monkeypatch.setattr(store, "load_new_sources", lambda s, urls, origins=None: store.add_sources(s, urls, origins))
    with sessionmaker(bind=eng, expire_on_commit=False)() as s:
        assert wf.sync(s)["loaded"] == 2  # nothing loaded yet: the files are read
        src = s.query(store.Source).first()
        s.add(store.Job(uid="a", source_id=src.id, title="ML Engineer", employer="A", status="relevant", url="https://a.fr/1"))
        s.commit()
        assert wf.sync(s) == {"loaded": None, "added": 0, "changed": False, "skipped": []}  # nothing changed
        (root / "websites.html").write_text(_page("https://a.fr/jobs", "https://b.fr/jobs", "https://jobs.lever.co/safran-ai"),
                                            encoding="utf-8")
        done = wf.sync(s)
        assert done["added"] == 1 and not done["changed"] and s.query(store.Job).count() == 1  # the results kept
        assert s.query(store.Source).filter_by(url="https://jobs.lever.co/safran-ai").one().label == "Safran.AI"
        assert wf.sync(s)["added"] == 0  # once
        (root / "websites.html").write_text(_page("https://a.fr/jobs", "https://jobs.lever.co/safran-ai"), encoding="utf-8")
        assert wf.sync(s)["changed"] and wf.sync(s)["changed"]  # a website taken out: the reload is offered (and stays)
        s.add(store.Source(url="https://www.hellowork.com/fr-fr/emploi/recherche.html", label="Hellowork (your keywords)",
                           origin="Hellowork search with your keywords", platform="", last_error=""))
        s.commit()
        assert len(wf._taken_out(s, store.Source, ["https://a.fr/jobs", "https://jobs.lever.co/safran-ai"],
                                 wf.website_files())) == 1  # the built-in searches are never counted as taken out
