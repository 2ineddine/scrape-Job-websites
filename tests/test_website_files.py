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
