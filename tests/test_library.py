import gzip
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from pubmedwatch import api, library
from pubmedwatch.rating import RatingJob, article_text, parse_answer, request_params

from test_downloads import put, store  # noqa: F401  (the shared article factory and storage fixture)

NOW = datetime.now().astimezone()


def downloaded(store, pmid, path):
    store.report_download(pmid, "ok", NOW, 30, path=path)


def answer(tier, **kw):
    data = {"tier": tier, "category": "Gyermekkori fertőzések" if tier < 4 else "Nem releváns", "title": f"T{tier}",
            "design": "RCT", "note_hu": "Megjegyzés.", "finding_hu": "Eredmény." if tier == 1 else "",
            "practice_hu": "Üzenet." if tier == 1 else "", "caveat_hu": "", "wrong_pdf": False}
    data.update(kw)
    return data


def message(data, stop="end_turn"):
    return NS(stop_reason=stop, content=[NS(type="thinking", thinking=""), NS(type="text", text=json.dumps(data))])


class FakeBatches:
    def __init__(self, answers):
        self.answers, self.created, self.status = answers, [], "in_progress"

    def create(self, requests):
        self.created.append(requests)
        return NS(id=f"batch-{len(self.created)}")

    def retrieve(self, batch_id):
        return NS(processing_status=self.status)

    def results(self, batch_id):
        for req in self.created[int(batch_id.split("-")[1]) - 1]:
            pmid = req["custom_id"]
            got = self.answers.get(pmid)
            if got is None:
                yield NS(custom_id=pmid, result=NS(type="errored"))
            else:
                yield NS(custom_id=pmid, result=NS(type="succeeded", message=got))


@pytest.fixture
def lib(cfg, store, tmp_path):
    cfg.api.pdf_dir = tmp_path / "pdfs"
    for pmid in ("1", "2", "3", "4"):
        put(store, pmid)
        rel = f"J/2026_vol-1/2026-{pmid}-title-{pmid}.pdf"
        (cfg.api.pdf_dir / "J" / "2026_vol-1").mkdir(parents=True, exist_ok=True)
        (cfg.api.pdf_dir / rel).write_bytes(b"%PDF-1.4 not really")
        downloaded(store, pmid, rel)
    return store


def test_import_keeps_existing_and_skips_bad_rows(lib):
    rows = [{"pmid": "1", "tier": 1, "category": "Neonatológia", "title": "A", "finding": "x", "batch": "2026.10"},
            {"pmid": "2", "tier": 9}, {"pmid": "abc", "tier": 2}]
    assert library.import_ratings(lib.db, rows) == 1
    assert library.import_ratings(lib.db, [{"pmid": "1", "tier": 4}]) == 0        # an existing rating wins
    assert library.unrated_pmids(lib.db) == ["2", "3", "4"]
    assert library.stats(lib.db)["tiers"]["1"] == 1


def test_rating_job_rates_quarantines_and_retries_failures(cfg, lib, monkeypatch):
    monkeypatch.setattr("pubmedwatch.pdfcheck.first_pages_text", lambda path: "PDF text")
    fake = FakeBatches({"1": message(answer(1)), "2": message(answer(3)), "3": message(answer(4))})  # 4: errored
    job = RatingJob(cfg, client=NS(messages=NS(batches=fake)), poll_seconds=0)
    assert job.run(wait_hours=0)["sent"] == "batch-1"
    assert library.unrated_pmids(lib.db) == []                                # in flight: not sent twice
    fake.status = "ended"
    job.run(wait_hours=0)                                                     # collects batch-1, sends 4 again
    rows = {r["pmid"]: r for r in library.listing(lib.db)}
    assert rows["1"]["tier"] == 1 and rows["1"]["finding"] == "Eredmény." and rows["2"]["finding"] == ""
    assert rows["3"]["tier"] == 4 and rows["3"]["why"].startswith("Karantén")
    q = cfg.api.pdf_dir / "_karanten" / "J" / "2026_vol-1" / "2026-3-title-3.pdf"
    assert q.exists() and (cfg.api.pdf_dir / "_karanten" / "karanten_lista.csv").exists()
    assert "4" not in rows and len(fake.created) == 2 and fake.created[1][0]["custom_id"] == "4"
    assert library.pdf_files(cfg.api.pdf_dir)["3"].startswith("_karanten/")


def test_parse_answer_refuses_refusals_and_bad_json():
    assert parse_answer(message(answer(2)))["tier"] == 2
    assert parse_answer(message(answer(2), stop="refusal")) is None
    assert parse_answer(message(answer(2), stop="max_tokens")) is None
    assert parse_answer(NS(stop_reason="end_turn", content=[NS(type="text", text="nem JSON")])) is None


def test_request_is_cached_structured_and_carries_the_record():
    article = {"pmid": "7", "title": "Short-course antibiotics", "journal": "Lancet", "pub_year": "2026",
               "pub_types": ["Randomized Controlled Trial"], "abstract": [{"label": "RESULTS", "text": "Fewer days."}]}
    text = article_text(article, "PDF start")
    assert "RESULTS: Fewer days." in text and "PDF start" in text and "Randomized" in text
    params = request_params("claude-opus-5-5", text)
    assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert params["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "thinking" not in params and "temperature" not in params


@pytest.fixture
def server(cfg, lib):
    cfg.api.port, cfg.rating.library_token = 0, "titok"
    library.import_ratings(lib.db, [{"pmid": "1", "tier": 1, "category": "Neonatológia", "title": "A"}])
    srv = api.make_server(cfg, host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def get(url, token=None):
    req = urllib.request.Request(url, headers={"X-Library-Token": token} if token else {})
    return urllib.request.urlopen(req)


def test_library_api_needs_its_token(server):
    with pytest.raises(urllib.error.HTTPError) as err:
        get(server + "/library")
    assert err.value.code == 401
    rows = json.load(get(server + "/library", "titok"))
    assert [r["pmid"] for r in rows] == ["1"] and rows[0]["journal"] == "Pediatr Infect Dis J"
    assert json.load(get(server + "/library/stats", "titok"))["total"] == 1
    pdf = get(server + "/library/pdf/1", "titok")
    assert pdf.headers["Content-Type"] == "application/pdf" and pdf.read().startswith(b"%PDF")
    with pytest.raises(urllib.error.HTTPError) as err:
        get(server + "/library/pdf/999", "titok")
    assert err.value.code == 404


def test_library_is_off_without_a_token(cfg, lib):
    cfg.api.port, cfg.rating.library_token = 0, ""
    srv = api.make_server(cfg, host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            get(f"http://127.0.0.1:{srv.server_address[1]}/library", "anything")
        assert err.value.code == 404
    finally:
        srv.shutdown()


def test_web_export_lists_pdfs_and_rewrites_only_changes(cfg, lib):
    library.import_ratings(lib.db, [{"pmid": "1", "tier": 1, "title": "A"}, {"pmid": "9", "tier": 2, "title": "B"}])
    assert library.export_web(lib.db, cfg.api.pdf_dir, cfg.data_dir)
    out = cfg.data_dir / library.EXPORT_DIR
    rows = {r["pmid"]: r for r in json.loads((out / "library.json").read_text(encoding="utf-8"))}
    assert rows["1"]["pdf"] is True and rows["9"]["pdf"] is False           # 9 has no PDF on disk
    assert (out / "pdfs.tsv").read_text(encoding="utf-8") == "1\tJ/2026_vol-1/2026-1-title-1.pdf\n"
    assert gzip.decompress((out / "library.json.gz").read_bytes()) == (out / "library.json").read_bytes()
    assert not library.export_web(lib.db, cfg.api.pdf_dir, cfg.data_dir)   # nothing changed
    library.quarantine(cfg.api.pdf_dir, "J/2026_vol-1/2026-1-title-1.pdf", {"pmid": "1"})
    assert library.export_web(lib.db, cfg.api.pdf_dir, cfg.data_dir)       # moved: new path
    assert (out / "pdfs.tsv").read_text(encoding="utf-8").startswith("1\t_karanten/J/")
