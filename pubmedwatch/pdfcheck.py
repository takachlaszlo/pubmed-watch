"""Is this PDF really the article? A cheap look at the text of the first pages, after the download.

Some sources hand out the wrong file under the article's name: a cached copy of a supplement ("Data Sharing
Statement", "Supplemental Online Content"), or a different paper that happens to share an id on another journal's
site. The check reads the first pages and compares them with the article title. When the text cannot be read
(a scanned PDF, an unknown encoding, no PDF library), the file is accepted: the check only rejects what it can see
is wrong."""
from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.ERROR)  # it warns about every harmless quirk of real-world PDFs

PAGES = 3
MIN_TEXT = 200  # fewer readable characters than this: cannot judge, accept
MIN_TITLE_WORDS = 4  # titles with fewer significant words are not checked
MIN_SHARE = 0.34  # at least this share of the title's significant words must appear in the first pages
SUPPLEMENT_STARTS = ("data sharing statement", "supplemental online content", "supplementary online content",
                     "supplementary material", "supplementary materials", "supplementary appendix",
                     "supplementary information", "supplemental material", "supplemental digital content",
                     "online supplement", "online-only supplement", "appendix s1", "supporting information")
# phrases that only a supplement or a drug label carries near its start, even after a licence notice (JAMA puts the
# copyright line before "Supplemental Online Content"); an article's own first page says "Supplemental content"
NON_ARTICLE_NEAR_START = ("supplemental online content", "this supplemental material has been provided by the authors",
                          "highlights of prescribing information", "full prescribing information contents",
                          "summary of product characteristics", "package leaflet information for the user")
NEAR_START = 1200
STOPWORDS = set("""a an and are as at be between by for from has have in into is it its of on or that the their this
to versus vs was were with without among after before during under over than using use based study trial review
systematic meta analysis analyses scoping umbrella narrative clinical patients patient children child pediatric
paediatric adult adults care treatment management outcomes outcome risk factors effect effects association
associated evidence guideline guidelines recommendations consensus update""".split())


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"-\s*\n\s*", "", text)  # words hyphenated at a line end
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def title_words(title: str) -> list[str]:
    seen: list[str] = []
    for word in _fold(title).split():
        if len(word) >= 4 and word not in STOPWORDS and not word.isdigit() and word not in seen:
            seen.append(word)
    return seen


def first_pages_text(path: Path | str, pages: int = PAGES) -> str | None:
    """The text of the first pages, or None when it cannot be read."""
    try:
        from pypdf import PdfReader
    except ImportError:  # the check is optional: without the library every PDF is accepted
        return None
    try:
        reader = PdfReader(str(path))
        parts = []
        for page in reader.pages[:pages]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:  # one unreadable page must not decide
                continue
        return "\n".join(parts)
    except Exception as exc:
        log.info("a PDF szövege nem olvasható (%s): %s", path, exc)
        return None


def mismatch(text: str | None, title: str) -> str:
    """'' when the text may well be the article; otherwise a short Hungarian reason."""
    if text is None:
        return ""
    folded = _fold(text)
    if len(folded) < MIN_TEXT:
        return ""
    head = folded[:200]
    for start in SUPPLEMENT_STARTS:
        if head.startswith(start) or head[:80].find(start) != -1:
            return f"melléklet a cikk helyett ({start})"
    near = folded[:NEAR_START]
    for phrase in NON_ARTICLE_NEAR_START:
        if phrase in near:
            return f"nem a cikk, hanem melléklet vagy gyógyszer-leírás ({phrase})"
    title = (title or "").strip()
    if title.startswith("["):  # PubMed's English translation of a non-English title: the PDF need not contain it
        return ""
    words = title_words(title)
    if len(words) < MIN_TITLE_WORDS:
        return ""
    present = set(folded.split())
    joined = folded.replace(" ", "")
    found = sum(1 for w in words if w in present or w in joined)
    if found / len(words) < MIN_SHARE:
        return f"a PDF szövege nem a cikké (a cím szavaiból {found}/{len(words)} szerepel)"
    return ""


def check_pdf(path: Path | str, title: str) -> str:
    """'' if the PDF may be kept as the article's, else the reason it is not the article."""
    return mismatch(first_pages_text(path), title)
