"""The reading list ("szakirodalom"): every downloaded article rated for a paediatrician and infectious-disease
specialist, with the PDFs it points to. The ratings live in the `ratings` table; rating.py fills it every day, and
the API serves it read-only (only with the library token) to the web view.

Tiers: 1 kiemelt (must read), 2 érdemes (worth reading), 3 periférikus (child health or infection, low practical
value), 4 karantén (neither, or not the article). A tier-4 PDF is moved to `_karanten/` in the PDF folder, keeping
its folder path, and listed in `_karanten/karanten_lista.csv`.
"""
from __future__ import annotations

import csv
import gzip
import json
import logging
import os
from datetime import datetime
from pathlib import Path

from .downloads import organize_file, scan_pdf_dir

log = logging.getLogger(__name__)

QUARANTINE_DIR = "_karanten"
QUARANTINE_LIST = "karanten_lista.csv"
TIERS = {1: "Kiemelt", 2: "Érdemes", 3: "Periférikus", 4: "Karantén"}
CATEGORIES = ["Neonatológia", "Gyermekkori fertőzések", "Szepszis és intenzív ellátás",
              "Antibiotikum-terápia és stewardship", "Antimikrobiális rezisztencia", "Vakcinológia",
              "Légúti vírusok (RSV, influenza, COVID-19, hMPV)", "HIV, hepatitis, STI",
              "Tuberkulózis és mikobaktériumok", "Gombafertőzések", "Trópusi és parazitás fertőzések",
              "Immunszupprimált/onkológiai betegek fertőzései", "Infekciókontroll és epidemiológia",
              "Sebészeti, csont- és protézisfertőzések", "Fogászati és szájüregi fertőzések",
              "Általános gyermekgyógyászat (nem fertőző)", "Gyermeksebészet, -ortopédia, -fogászat",
              "Gyermek- és serdülő-mentálhigiéné", "Egyéb", "Nem releváns"]
FIELDS = ("pmid", "tier", "category", "title", "journal", "design", "pages", "note", "finding", "practice", "caveat",
          "why", "batch", "rated_at", "rated_by")
SKIP_DIRS = ("_hibas/", "_keresre/", "_mellekletek/")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save_rating(db, rating: dict) -> None:
    row = {f: rating.get(f, "") for f in FIELDS}
    row["tier"] = int(row["tier"])
    row["pages"] = rating.get("pages") or None
    row["rated_at"] = row["rated_at"] or now_iso()
    db.execute(f"INSERT OR REPLACE INTO ratings ({', '.join(FIELDS)}) VALUES ({', '.join('?' * len(FIELDS))})",
               [row[f] for f in FIELDS])


def import_ratings(db, rows: list[dict]) -> int:
    """Takes ratings made earlier by hand (the report's DATA array). Ratings already in the table win."""
    have = {r[0] for r in db.execute("SELECT pmid FROM ratings")}
    added = 0
    for r in rows:
        pmid = str(r.get("pmid") or "").strip()
        if not pmid.isdigit() or pmid in have or int(r.get("tier") or 0) not in TIERS:
            continue
        save_rating(db, {**r, "pmid": pmid, "rated_by": r.get("rated_by") or "import"})
        have.add(pmid)
        added += 1
    db.commit()
    return added


def unrated_pmids(db) -> list[str]:
    """Downloaded articles (published version) that have no rating yet, oldest first."""
    return [r[0] for r in db.execute(
        "SELECT d.pmid FROM downloads d JOIN articles a ON a.pmid=d.pmid "
        "LEFT JOIN ratings r ON r.pmid=d.pmid LEFT JOIN rating_batches b ON b.status='sent' AND b.pmids LIKE "
        "'%\"' || d.pmid || '\"%' WHERE d.status='ok' AND d.version='vor' AND r.pmid IS NULL AND b.id IS NULL "
        "ORDER BY d.saved_at, d.pmid")]


def pdf_files(root: Path | str) -> dict[str, str]:
    """pmid -> relative path of its PDF (published version), preferring a copy outside the quarantine."""
    found: dict[str, str] = {}
    for pmid, version, rel, _size, _mod in scan_pdf_dir(root):
        if version != "vor" or rel.startswith(SKIP_DIRS):
            continue
        if pmid not in found or found[pmid].startswith(QUARANTINE_DIR + "/"):
            found[pmid] = rel
    return found


def quarantine(root: Path | str, rel: str, rating: dict) -> str:
    """Moves a tier-4 PDF into `_karanten/<same path>` and lists it. Returns the new path, or ''."""
    root = Path(root)
    if rel.startswith(QUARANTINE_DIR + "/"):
        return rel
    moved = organize_file(root, rel, f"{QUARANTINE_DIR}/{rel}")
    if moved:
        listing = root / QUARANTINE_DIR / QUARANTINE_LIST
        new = not listing.exists()
        with listing.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
            w = csv.writer(f, delimiter=";")
            if new:
                w.writerow(["PMID", "Folyóirat", "Cím", "Indok", "Eredeti hely (pubmed-pdf alatt)"])
            w.writerow([rating.get("pmid", ""), rating.get("journal", ""), rating.get("title", ""),
                        rating.get("note", ""), rel])
    return moved


def listing(db, tiers: set[int] | None = None) -> list[dict]:
    """The reading list for the web view, newest first, with PubMed data the rating does not carry."""
    rows = []
    sql = ("SELECT r.*, a.doi, a.pub_year, a.journal_abbrev, a.entrez_date FROM ratings r "
           "LEFT JOIN articles a ON a.pmid=r.pmid ORDER BY r.rated_at DESC, r.pmid DESC")
    for r in db.execute(sql):
        if tiers and r["tier"] not in tiers:
            continue
        item = {f: r[f] for f in FIELDS}
        item["journal"] = item["journal"] or (r["journal_abbrev"] or "")
        item.update(doi=r["doi"] or "", year=r["pub_year"] or "", entrez_date=r["entrez_date"] or "")
        rows.append(item)
    return rows


EXPORT_DIR = "web-export"  # in the data folder; the NAS sync task mirrors it to the web server (see README)


def _write_if_changed(path: Path, data: bytes) -> bool:
    if path.exists() and path.read_bytes() == data:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def export_web(db, pdf_root: Path | str, data_dir: Path | str) -> bool:
    """Writes the reading list for the web server's mirror: `library.json` (+ `.gz`) with a `pdf` flag per article,
    and `pdfs.tsv` (pmid, path under the PDF folder) from which the sync task links each PDF as `<pmid>.pdf`.
    Rewrites only what changed; returns True if anything did."""
    out = Path(data_dir) / EXPORT_DIR
    out.mkdir(parents=True, exist_ok=True)
    files = pdf_files(pdf_root)
    rows = listing(db)
    for r in rows:
        r["pdf"] = r["pmid"] in files
    tsv = "".join(f"{r['pmid']}\t{files[r['pmid']]}\n" for r in rows if r["pdf"]
                  if "\t" not in files[r["pmid"]] and "\n" not in files[r["pmid"]])
    body = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    changed = _write_if_changed(out / "pdfs.tsv", tsv.encode())
    if _write_if_changed(out / "library.json", body):
        _write_if_changed(out / "library.json.gz", gzip.compress(body, 9, mtime=0))
        changed = True
    return changed


def stats(db) -> dict:
    counts = {str(t): 0 for t in TIERS}
    for tier, n in db.execute("SELECT tier, COUNT(*) FROM ratings GROUP BY tier"):
        counts[str(tier)] = n
    last = db.execute("SELECT MAX(rated_at) FROM ratings WHERE rated_by<>'import'").fetchone()[0]
    pending = db.execute("SELECT COUNT(*) FROM rating_batches WHERE status='sent'").fetchone()[0]
    return {"tiers": counts, "total": sum(counts.values()), "last_rated_at": last or "", "batches_pending": pending}


def load_report_json(path: Path | str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data if isinstance(data, list) else data.get("rows", [])
