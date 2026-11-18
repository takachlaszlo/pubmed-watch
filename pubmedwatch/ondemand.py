"""On-demand lookup: where a script may fetch the PDF of ANY PubMed article, watched or not.

Used by `GET /fetch/<pmid>`. Nothing is stored: the article is read from PubMed and the same sources as the daily
link search are asked in the same order (PMC S3, Unpaywall, Elsevier TDM, Wiley TDM, CORE, the OpenAlex cache),
stopping at the first one that really hands out a PDF. Sources without a key are skipped, a refusal is an answer
and is never worked around.
"""
from __future__ import annotations

import logging
from dataclasses import asdict

from .config import Config
from .http import HttpClient, redact
from .openaccess import (AUTO_DOWNLOAD_SOURCES, ELSEVIER_PREFIXES, WILEY_PREFIXES, OaLinks, core_links,
                         elsevier_links, europepmc_links, openalex_links, pmc_s3_links, unpaywall_links,
                         wiley_links)
from .pubmed import PubMed

log = logging.getLogger(__name__)


def find_pdf(cfg: Config, http: HttpClient, pmid: str) -> tuple[dict | None, OaLinks | None, list[dict]]:
    """(article, links, tried). `article` is None if PubMed does not know the PMID; `links` is None if no source
    gives a PDF to a script; `tried` says what each source answered, in the order they were asked."""
    src = cfg.sources
    found = PubMed(http, src.ncbi_api_key, src.ncbi_email).fetch([pmid])
    if not found:
        return None, None, []
    article = asdict(found[0])
    doi = article.get("doi") or ""
    tried: list[dict] = []

    def attempt(name: str, skip: str, lookup) -> OaLinks | None:
        if skip:
            tried.append({"source": name, "result": skip})
            return None
        try:
            links = lookup().get(pmid)
        except Exception as exc:  # one source failing must not hide the others
            tried.append({"source": name, "result": f"hiba: {redact(exc)}"})
            return None
        ok = links is not None and links.pdf_source in AUTO_DOWNLOAD_SOURCES
        tried.append({"source": name, "result": "PDF" if ok else "nincs letölthető PDF"})
        return links if ok else None

    epmc = europepmc_links(http, [pmid]).get(pmid)
    pmcid = (epmc.pmcid if epmc and epmc.pmcid else article.get("pmcid")) or ""
    article["pmcid"] = pmcid
    by_doi = {pmid: doi}
    steps = (
        ("pmc-s3", "" if pmcid else "nincs PMCID",
         lambda: pmc_s3_links(http, {pmid: pmcid}, {pmid: epmc.license if epmc else ""})),
        ("unpaywall", "" if doi and src.unpaywall_email else ("nincs DOI" if not doi else "nincs beállítva"),
         lambda: unpaywall_links(http, by_doi, src.unpaywall_email)),
        ("elsevier", _skip(doi, src.elsevier_api_key, ELSEVIER_PREFIXES),
         lambda: elsevier_links(http, by_doi, src.elsevier_api_key, src.elsevier_insttoken)),
        ("wiley", _skip(doi, src.wiley_tdm_token, WILEY_PREFIXES),
         lambda: wiley_links(http, by_doi, src.wiley_tdm_token)),
        ("core", _skip(doi, src.core_api_key), lambda: core_links(http, by_doi, src.core_api_key)),
        ("openalex", _skip(doi, src.openalex_api_key), lambda: openalex_links(http, by_doi, src.openalex_api_key)),
    )
    for name, skip, lookup in steps:
        links = attempt(name, skip, lookup)
        if links is not None:
            return article, links, tried
    return article, None, tried


def _skip(doi: str, key: str, prefixes: tuple[str, ...] = ()) -> str:
    if not doi:
        return "nincs DOI"
    if not key:
        return "nincs kulcs beállítva"
    if prefixes and not doi.lower().startswith(prefixes):
        return "nem ennek a kiadónak a cikke"
    return ""

