"""GET /fetch/<pmid>: the PDF of any PubMed article, looked up on the spot (nothing is stored)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from pubmedwatch import api
from pubmedwatch.ondemand import find_pdf

from conftest import FakeHttp

NO_EPMC = {"resultList": {"result": []}}
PEDS, PEDS_DOI = "42803594", "10.1542/peds.2026-078568"  # no PMCID
PMC, PMC_ID = "42814651", "PMC13626073"
ELS, ELS_DOI = "42816283", "10.1016/j.bulcan.2026.08.007"


class StreamHttp(FakeHttp):
    def __init__(self, *args, body=b"%PDF-1.7 hello", **kwargs):
        super().__init__(*args, **kwargs)
        self.body, self.streamed = body, []

    def stream(self, url, headers=None, params=None, attempts=None):
        self.streamed.append((url, headers or {}))
        body = self.body

        class Resp:
            def iter_content(self, size):
                return iter([body[:5], body[5:]])

            def close(self):
                pass
        return Resp()


def serve(cfg, http):
    cfg.api.port = 0
    server = api.make_server(cfg, host="127.0.0.1", http=http)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_sources_are_asked_in_order_and_the_first_pdf_wins(cfg):
    http = FakeHttp(cfg, europepmc=NO_EPMC, s3_pmcids=(PMC_ID,))
    article, links, tried = find_pdf(cfg, http, PMC)
    assert article["pmid"] == PMC and links.pdf_source == "pmc-s3" and links.url_pdf.endswith(f"{PMC_ID}.1.pdf")
    assert tried == [{"source": "pmc-s3", "result": "PDF"}]  # nothing else was asked


def test_missing_keys_are_skipped_and_reported(cfg):
    article, links, tried = find_pdf(cfg, FakeHttp(cfg, europepmc=NO_EPMC), PEDS)
    assert article["doi"] == PEDS_DOI and links is None
    assert [t["source"] for t in tried] == ["pmc-s3", "unpaywall", "elsevier", "wiley", "core", "openalex"]
    assert tried[0]["result"] == "nincs PMCID" and tried[1]["result"] == "nincs beállítva"


def test_unknown_pmid(cfg):
    assert find_pdf(cfg, FakeHttp(cfg, europepmc=NO_EPMC), "1") == (None, None, [])


def test_fetch_streams_a_direct_source_without_touching_the_database(cfg):
    cfg.sources.unpaywall_email = "kapcsolat@example.org"
    answer = {PEDS_DOI: {"is_oa": True, "oa_status": "green",
                         "best_oa_location": {"url_for_pdf": "https://repo.example/a.pdf", "version": "acceptedVersion"}}}
    http = StreamHttp(cfg, europepmc=NO_EPMC, unpaywall=answer, pdf_hosts=("repo.example",))
    server, base = serve(cfg, http)
    try:
        with urllib.request.urlopen(f"{base}/fetch/{PEDS}?info=1") as resp:
            info = json.loads(resp.read())
        assert info["source"] == "unpaywall" and info["doi"] == PEDS_DOI and info["filename"].endswith(".pdf")
        assert http.streamed == []  # info only: nothing downloaded
        with urllib.request.urlopen(f"{base}/fetch/{PEDS}") as resp:
            assert resp.headers["Content-Type"] == "application/pdf" and resp.headers["X-PDF-Source"] == "unpaywall"
            assert resp.read() == b"%PDF-1.7 hello"
        assert http.streamed == [("https://repo.example/a.pdf", {})]
        with urllib.request.urlopen(f"{base}/articles/{PEDS}") as resp:  # the watcher's database stays as it was
            pytest.fail("a cikk bekerült az adatbázisba")
    except urllib.error.HTTPError as err:
        assert err.code == 404 and err.url.endswith(f"/articles/{PEDS}")
    finally:
        server.shutdown()


def test_fetch_goes_through_the_key_for_a_publisher_source(cfg):
    cfg.sources.elsevier_api_key = "SECRETKEY"
    http = StreamHttp(cfg, europepmc=NO_EPMC, elsevier_entitled=(ELS_DOI,))
    server, base = serve(cfg, http)
    try:
        with urllib.request.urlopen(f"{base}/fetch/{ELS}") as resp:
            assert resp.headers["X-PDF-Source"] == "elsevier" and resp.read().startswith(b"%PDF")
        url, headers = http.streamed[0]
        assert url.startswith("https://api.elsevier.com/content/article/doi/") and headers["X-ELS-APIKey"] == "SECRETKEY"
    finally:
        server.shutdown()


def test_fetch_says_what_was_tried_when_nothing_gives_a_pdf(cfg):
    server, base = serve(cfg, StreamHttp(cfg, europepmc=NO_EPMC))
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/fetch/{PEDS}")
        body = json.loads(err.value.read())
        assert err.value.code == 404 and body["doi"] == PEDS_DOI and len(body["tried"]) == 6 and body["error"]
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/fetch/1")
        assert err.value.code == 404
    finally:
        server.shutdown()


def test_fetched_pdfs_are_kept_apart_from_the_daily_downloads(cfg, tmp_path):
    from pubmedwatch.downloads import scan_pdf_dir
    cfg.api.pdf_dir = tmp_path / "pdfs"
    cfg.api.pdf_dir.mkdir()
    cfg.sources.elsevier_api_key = "K"
    http = StreamHttp(cfg, europepmc=NO_EPMC, elsevier_entitled=(ELS_DOI,))
    server, base = serve(cfg, http)
    try:
        for _ in range(2):  # the second request finds the copy and leaves it alone
            with urllib.request.urlopen(f"{base}/fetch/{ELS}") as resp:
                saved = resp.headers["X-Saved-As"]
                assert resp.read() == b"%PDF-1.7 hello"
    finally:
        server.shutdown()
    files = [p.relative_to(cfg.api.pdf_dir).as_posix() for p in cfg.api.pdf_dir.rglob("*") if p.is_file()]
    assert len(files) == 1 and files[0].startswith(f"_keresre/PMID{ELS}-") and files[0].endswith(".pdf")
    assert saved is None  # only the first answer announced a new file
    assert (cfg.api.pdf_dir / files[0]).read_bytes() == b"%PDF-1.7 hello"
    assert scan_pdf_dir(cfg.api.pdf_dir) == []  # the daily ledger does not take it for one of its own
