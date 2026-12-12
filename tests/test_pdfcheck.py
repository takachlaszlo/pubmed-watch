import json
from datetime import datetime, timedelta

import pytest

from pubmedwatch import api, runner
from pubmedwatch.downloads import WRONG_DIR, scan_pdf_dir
from pubmedwatch.pdfcheck import check_pdf, mismatch, title_words

from test_downloads import put, store  # noqa: F401  (the shared article factory and storage fixture)

TITLE = "Maternal Vaccination vs Nirsevimab Use and Respiratory Syncytial Virus Infection Among Full-Term Infants"
ARTICLE_TEXT = ("Original Investigation | Infectious Diseases\nMaternal Vaccination vs Nirsevimab Use and Respiratory "
                "Syncytial Virus Infection Among Full-Term Infants\nKey Points Question Is maternal vaccination "
                "associated with ... " + "Results were consistent across sensitivity analyses. " * 10)
DATA_SHARING = ("Data Sharing Statement\nJacobson. " + TITLE + ". JAMA Netw Open. Data available: Yes. "
                "Data types: Deidentified participant data. " * 5)
OTHER_PAPER = ("Iles d Imesli, 9, pp. 191-198. Dictionnaire numérique de la terminologie de spécialité. "
               "Laboratoire d'Aménagement linguistique, université de Tizi-Ouzou. " * 6)


def test_title_words_ignore_short_and_common_words():
    assert title_words("Short-course antibiotics for children with pneumonia: a meta-analysis") == [
        "short", "course", "antibiotics", "pneumonia"]


@pytest.mark.parametrize("text,bad", [
    (ARTICLE_TEXT, False),
    (DATA_SHARING, True),            # the supplement cached under the article's name (seen with OpenAlex)
    (OTHER_PAPER, True),             # a different paper sharing an id on another journal's site
    (None, False),                   # unreadable: accepted
    ("tiny", False),                 # too little text to judge: accepted
])
def test_mismatch(text, bad):
    assert bool(mismatch(text, TITLE)) is bad


def test_supplement_after_a_licence_line_and_drug_labels_are_caught():
    jama_supplement = ("© 2026 Hanenberg L et al. JAMA Network Open. This is an open access article distributed under "
                       "the terms of the CC-BY-NC-ND License. Supplemental Online Content Hanenberg L. " + TITLE +
                       ". eMethods. eTable 1. This supplemental material has been provided by the authors. " * 3)
    label = ("HIGHLIGHTS OF PRESCRIBING INFORMATION These highlights do not include all the information needed to use "
             "VAGIFEM safely. Vagifem (estradiol vaginal inserts) urinary tract infection prevention. " * 3)
    assert mismatch(jama_supplement, TITLE)
    assert mismatch(label, "Vaginal Estrogen for Urinary Tract Infection Prevention: A Narrative Review of Evidence")
    article_with_sidebar = ARTICLE_TEXT.replace("Key Points", "+ Supplemental content Key Points")
    assert mismatch(article_with_sidebar, TITLE) == ""          # a JAMA article's own sidebar label is fine


def test_translated_and_short_titles_are_not_judged():
    assert mismatch(OTHER_PAPER, "[Antibiotic prophylaxis in dentistry: an update]") == ""
    assert mismatch(OTHER_PAPER, "Pertussis in infants") == ""


def test_hyphenated_and_accented_words_still_match():
    text = "Ne-\nonatal sepsis and antibiótico exposure in Hungary: a national registry " * 8
    assert mismatch(text, "Early-onset neonatal sepsis and neonatal antibiotic exposure in Hungary") == ""


def pdf_with_text(text: str) -> bytes:
    """A minimal one-page PDF whose text pypdf can extract."""
    lines = [text[i:i + 80] for i in range(0, len(text), 80)][:40]
    ops = "BT /F1 9 Tf 40 800 Td 11 TL " + " ".join(
        "(" + ln.replace("\\", "").replace("(", "").replace(")", "") + ") '" for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_check_pdf_reads_a_real_file(tmp_path):
    pytest.importorskip("pypdf")
    good, bad = tmp_path / "good.pdf", tmp_path / "bad.pdf"
    good.write_bytes(pdf_with_text(ARTICLE_TEXT))
    bad.write_bytes(pdf_with_text(DATA_SHARING))
    assert check_pdf(good, TITLE) == ""
    assert "melléklet" in check_pdf(bad, TITLE)
    assert check_pdf(tmp_path / "missing.pdf", TITLE) == ""      # unreadable: accepted, never an error


@pytest.fixture
def checked(cfg, store, tmp_path):
    pytest.importorskip("pypdf")
    cfg.api.pdf_dir = tmp_path / "pdfs"
    (cfg.api.pdf_dir / "_inbox").mkdir(parents=True)
    recent = datetime.now().astimezone() - timedelta(hours=1)
    put(store, "1", updated=recent)
    store.db.execute("UPDATE articles SET title=? WHERE pmid='1'", (TITLE,))
    store.commit()
    return store


def test_report_sets_a_wrong_file_aside_and_offers_the_article_again(cfg, checked):
    inbox = cfg.api.pdf_dir / "_inbox"
    (inbox / "2026-1-title-1.pdf").write_bytes(pdf_with_text(DATA_SHARING))
    row = json.loads(api.handle_post(cfg, checked, "/downloads/report",
                                     {"pmid": "1", "status": "ok", "path": "_inbox/2026-1-title-1.pdf"})[2])
    assert row["status"] == "failed" and row["last_error"].startswith("nem a cikk PDF-je")
    assert not (inbox / "2026-1-title-1.pdf").exists() and inbox.is_dir()       # the inbox itself stays
    aside = list((cfg.api.pdf_dir / WRONG_DIR).glob("1_vor_*.pdf"))
    assert len(aside) == 1 and (cfg.api.pdf_dir / WRONG_DIR / "OLVASS_EL.txt").exists()
    assert scan_pdf_dir(cfg.api.pdf_dir) == []                   # the set-aside file does not count as downloaded


def test_report_keeps_the_real_article(cfg, checked):
    (cfg.api.pdf_dir / "_inbox" / "2026-1-title-1.pdf").write_bytes(pdf_with_text(ARTICLE_TEXT))
    row = json.loads(api.handle_post(cfg, checked, "/downloads/report",
                                     {"pmid": "1", "status": "ok", "path": "_inbox/2026-1-title-1.pdf"})[2])
    assert row["status"] == "ok" and not (cfg.api.pdf_dir / WRONG_DIR).exists()


def test_one_off_recheck_finds_wrong_files_anywhere(cfg, checked):
    (cfg.api.pdf_dir / "_karanten" / "J").mkdir(parents=True)  # a folder the user filed it into by hand
    (cfg.api.pdf_dir / "_karanten" / "J" / "2026-1-title-1.pdf").write_bytes(pdf_with_text(OTHER_PAPER))
    checked.reconcile_downloads(scan_pdf_dir(cfg.api.pdf_dir), datetime.now().astimezone())
    assert checked.counts()["downloads_ok"] == 1
    assert runner.recheck_downloaded_pdfs(cfg) == 1
    assert scan_pdf_dir(cfg.api.pdf_dir) == []
    row = [d for d in checked.downloads(limit=10) if d["pmid"] == "1"][0]
    assert row["status"] == "failed" and "nem a cikk" in row["last_error"]
    assert runner.recheck_downloaded_pdfs(cfg) == 0              # nothing left to set aside
