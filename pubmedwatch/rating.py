"""Daily rating of the downloaded articles with Claude (Message Batches API, half price, results within hours).

Each article not yet in the `ratings` table is sent once with its PubMed record and the start of its PDF; Claude
answers in a fixed JSON shape (tier, category, Hungarian notes; a short Hungarian summary for must-reads). A batch
is remembered in `rating_batches`, so a restart picks up the results instead of paying twice. Tier 4 (neither child
health nor infection, or not the article) is moved to `_karanten/`.

Needs ANTHROPIC_API_KEY in the environment; without it the job does nothing.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from .config import Config
from .library import CATEGORIES, now_iso, pdf_files, quarantine, save_rating, unrated_pmids
from .storage import Storage

log = logging.getLogger(__name__)

PDF_CHARS = 2500
ABSTRACT_CHARS = 6000

SYSTEM = """You rate newly published medical articles for one reader: a Hungarian physician who is both a \
paediatrician and an infectious-diseases specialist (gyermekgyógyász és infektológus). You get the PubMed record of \
one article and the start of the PDF that was downloaded for it.

Judge by TOPIC, not by journal: an orthopaedic, dental or surgical journal article can still be about children or \
about an infection.

Tiers:
- 1 Kiemelt (must read): high practice relevance for paediatric or infectious-disease clinical work: guidelines and \
consensus statements, RCTs, meta-analyses, large cohorts or important reviews that could change diagnosis, treatment, \
prevention or vaccination decisions. Adult infectious-disease guidelines and meta-analyses count too. About 8% of \
articles.
- 2 Érdemes (worth reading): relevant to paediatrics or infectious diseases but smaller, regional, mechanistic or of \
secondary practical value; also solid evidence on surgical or dental infections (periprosthetic joint infection, \
osteomyelitis, surgical-site-infection prophylaxis). About 19%.
- 3 Periférikus: the topic is an infection (any specialty, including implementation, HIV services, mechanistic sepsis \
research, zoonoses) or child health (any specialty: paediatric surgery, orthopaedics, dentistry, ENT, child and \
adolescent mental health, development, nutrition; perinatal topics with newborn outcomes) but of low practical value \
(surveys, programme evaluations in low-income settings, protocols without results, narrow laboratory science, \
education or policy). About 68%.
- 4 Karantén: NEITHER infection NOR child health: adult non-infectious medicine or surgery, maternal-only obstetrics, \
adult psychology, pedagogy, physical-education teaching or sports performance, research methodology, veterinary \
topics without human-infection relevance, plant or material science. Also tier 4 when the PDF is not the article: a \
retraction notice, erratum, plain-language summary, supplement, data sharing statement, drug label, or a different \
paper than the PubMed title (then set wrong_pdf to true). About 5%.

Fields:
- category: the single best fitting category; "Nem releváns" only for tier 4.
- title: the article's English title (a short form is fine).
- design: the study design in Hungarian (e.g. RCT, metaanalízis, kohorsz, guideline, review, esetsorozat, \
alapkutatás, protokoll).
- note_hu: tiers 1-3: one or two Hungarian sentences with the key finding and why it matters for this reader; \
tier 4: a few Hungarian words on why it was quarantined.
- finding_hu, practice_hu, caveat_hu: only for tier 1, otherwise empty strings. finding_hu: two or three Hungarian \
sentences with the question, design and size, and the main quantitative result (effect sizes, %, CI) or the key \
recommendations. practice_hu: one Hungarian sentence, the take-home message for daily practice, saying so when the \
evidence is weak or setting-specific. caveat_hu: at most 15 words, e.g. "csak felnőtt adatok", "preprint", \
"absztrakt hiányos". Never invent numbers that are not in the text.
Use standard Hungarian medical terminology and keep established abbreviations (RSV, PCV, IDSA, CRP, PCT)."""

SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"type": "integer", "enum": [1, 2, 3, 4]},
        "category": {"type": "string", "enum": CATEGORIES},
        "title": {"type": "string"},
        "design": {"type": "string"},
        "note_hu": {"type": "string"},
        "finding_hu": {"type": "string"},
        "practice_hu": {"type": "string"},
        "caveat_hu": {"type": "string"},
        "wrong_pdf": {"type": "boolean"},
    },
    "required": ["tier", "category", "title", "design", "note_hu", "finding_hu", "practice_hu", "caveat_hu",
                 "wrong_pdf"],
    "additionalProperties": False,
}


def article_text(article: dict, pdf_text: str | None) -> str:
    abstract = "\n".join(f"{p.get('label') + ': ' if p.get('label') else ''}{p.get('text', '')}"
                         for p in (article.get("abstract") or []) if isinstance(p, dict))
    parts = [f"PMID: {article.get('pmid', '')}", f"Title: {article.get('title', '')}",
             f"Journal: {article.get('journal') or article.get('journal_abbrev') or ''} ({article.get('pub_year', '')})",
             f"Publication types: {', '.join(article.get('pub_types') or [])}",
             f"Abstract:\n{abstract[:ABSTRACT_CHARS] or '(none in PubMed)'}",
             f"Start of the downloaded PDF:\n{(pdf_text or '(not readable)')[:PDF_CHARS]}"]
    return "\n\n".join(parts)


def request_params(model: str, text: str) -> dict:
    return {
        "model": model,
        "max_tokens": 8000,
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        "messages": [{"role": "user", "content": text}],
    }


def parse_answer(message) -> dict | None:
    """The rating from a finished message, or None (refusal, cut off, or not the agreed JSON)."""
    if getattr(message, "stop_reason", None) not in ("end_turn", "stop_sequence"):
        return None
    text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("tier") not in (1, 2, 3, 4):
        return None
    return data


def period_label(day: datetime) -> str:
    return day.strftime("%Y.%m")


def make_client():
    import anthropic
    return anthropic.Anthropic()


class RatingJob:
    """Sends the unrated articles in one batch, waits for it, and stores the answers."""

    def __init__(self, cfg: Config, client=None, now: datetime | None = None, poll_seconds: int = 60):
        self.cfg, self.client, self.now = cfg, client, now
        self.poll = poll_seconds

    def run(self, wait_hours: float | None = None) -> dict:
        if not os.environ.get("ANTHROPIC_API_KEY") and self.client is None:
            log.info("értékelés kihagyva: nincs ANTHROPIC_API_KEY")
            return {"skipped": "no key"}
        self.client = self.client or make_client()
        storage = Storage(self.cfg.data_dir)
        try:
            done = self.collect(storage)
            sent = self.send(storage)
            deadline = time.monotonic() + 3600 * (self.cfg.rating.wait_hours if wait_hours is None else wait_hours)
            while sent and time.monotonic() < deadline:
                if self.collect(storage, only=sent):
                    done += 1
                    break
                time.sleep(self.poll)
            return {"collected_batches": done, "sent": sent}
        finally:
            storage.close()

    def send(self, storage: Storage) -> str:
        pmids = unrated_pmids(storage.db)[: self.cfg.rating.max_per_run]
        if not pmids:
            return ""
        from .pdfcheck import first_pages_text
        root = Path(self.cfg.api.pdf_dir) if self.cfg.api.pdf_dir else None
        files = pdf_files(root) if root and root.is_dir() else {}
        requests = []
        for pmid in pmids:
            article = storage.article(pmid) or {"pmid": pmid}
            pdf = first_pages_text(root / files[pmid]) if pmid in files else None
            requests.append({"custom_id": pmid, "params": request_params(self.cfg.rating.model, article_text(article, pdf))})
        batch = self.client.messages.batches.create(requests=requests)
        storage.db.execute("INSERT INTO rating_batches (id, created_at, pmids) VALUES (?, ?, ?)",
                           (batch.id, now_iso(), json.dumps(pmids)))
        storage.commit()
        log.info("értékelésre elküldve: %d cikk (batch %s)", len(pmids), batch.id)
        return batch.id

    def collect(self, storage: Storage, only: str = "") -> int:
        """Reads every finished batch; returns how many were finished now."""
        rows = storage.db.execute("SELECT id FROM rating_batches WHERE status='sent'" + (" AND id=?" if only else ""),
                                  (only,) if only else ()).fetchall()
        finished = 0
        for row in rows:
            batch = self.client.messages.batches.retrieve(row["id"])
            if batch.processing_status != "ended":
                continue
            self.store_results(storage, row["id"])
            storage.db.execute("UPDATE rating_batches SET status='done' WHERE id=?", (row["id"],))
            storage.commit()
            finished += 1
        return finished

    def store_results(self, storage: Storage, batch_id: str) -> None:
        root = Path(self.cfg.api.pdf_dir) if self.cfg.api.pdf_dir else None
        files = pdf_files(root) if root and root.is_dir() else {}
        label = period_label(self.now or datetime.now())
        saved = moved = skipped = 0
        for result in self.client.messages.batches.results(batch_id):
            pmid = result.custom_id
            if result.result.type != "succeeded":
                skipped += 1  # errored / expired / canceled: stays unrated, sent again next time
                continue
            answer = parse_answer(result.result.message)
            if answer is None:
                skipped += 1
                continue
            article = storage.article(pmid) or {}
            tier = int(answer["tier"])
            rating = {"pmid": pmid, "tier": tier, "category": answer["category"],
                      "title": answer["title"] or article.get("title", ""),
                      "journal": article.get("journal_abbrev") or article.get("journal") or "",
                      "design": answer["design"], "note": answer["note_hu"], "batch": label,
                      "rated_by": self.cfg.rating.model}
            if tier == 1:
                rating.update(finding=answer["finding_hu"], practice=answer["practice_hu"], caveat=answer["caveat_hu"])
            if tier == 4:
                rating["why"] = ("Karantén (nem a cikk PDF-je): " if answer.get("wrong_pdf") else "Karantén: ") \
                    + answer["note_hu"]
                if root is not None and pmid in files and quarantine(root, files[pmid], rating):
                    moved += 1
            save_rating(storage.db, rating)
            saved += 1
        storage.commit()
        log.info("értékelés kész (batch %s): %d cikk, ebből %d karanténba; %d újra sorra kerül", batch_id, saved,
                 moved, skipped)


def run_rating(cfg: Config, wait_hours: float | None = None) -> dict:
    return RatingJob(cfg).run(wait_hours)
