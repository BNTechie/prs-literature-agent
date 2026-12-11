"""PubMed access. LivePubMed calls NCBI E-utilities; CachedPubMed reads a local JSON file.

Both have the same two methods, search() and fetch(), so the graph does not
know which one it is using.

NCBI asks clients to identify themselves with a tool name and an email
address, and to make at most 3 requests per second without an API key
(10 with one). LivePubMed spaces its requests to stay under that limit.
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "fictional_records.json"


def parse_pubmed_xml(xml_text: str) -> list:
    """Turn an efetch XML response into a list of Paper dicts."""
    papers = []
    root = ET.fromstring(xml_text)
    for article in root.iter("PubmedArticle"):
        pmid = article.findtext(".//MedlineCitation/PMID", default="").strip()
        title_el = article.find(".//ArticleTitle")
        title = "".join(title_el.itertext()).strip() if title_el is not None else ""
        parts = []
        for block in article.findall(".//Abstract/AbstractText"):
            text = "".join(block.itertext()).strip()
            label = block.get("Label")
            parts.append(f"{label}: {text}" if label else text)
        journal = (article.findtext(".//Journal/ISOAbbreviation")
                   or article.findtext(".//Journal/Title") or "")
        year = (article.findtext(".//JournalIssue/PubDate/Year")
                or (article.findtext(".//JournalIssue/PubDate/MedlineDate") or "")[:4])
        doi = ""
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if aid.get("IdType") == "doi":
                doi = (aid.text or "").strip()
        papers.append({"pmid": pmid, "doi": doi, "title": title,
                       "abstract": " ".join(parts), "journal": journal, "year": year})
    return papers


class LivePubMed:
    name = "live PubMed"

    def __init__(self, email: str, api_key: str | None = None, tool: str = "prs-literature-agent"):
        if not email or "@" not in email:
            raise ValueError("NCBI asks for a contact email address: LivePubMed(email='you@example.org')")
        self.params = {"tool": tool, "email": email}
        if api_key:
            self.params["api_key"] = api_key
        self.min_interval = 0.11 if api_key else 0.34
        self._lock = threading.Lock()
        self._last_call = 0.0

    def _get(self, endpoint: str, params: dict) -> str:
        with self._lock:                       # parallel searches share one rate limit
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
        url = EUTILS + endpoint + "?" + urllib.parse.urlencode({**self.params, **params})
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read().decode("utf-8")

    def search(self, query: str, max_results: int) -> list:
        data = json.loads(self._get("esearch.fcgi", {
            "db": "pubmed", "term": query, "retmax": max_results,
            "retmode": "json", "sort": "relevance"}))
        return data["esearchresult"]["idlist"]

    def fetch(self, pmids: list) -> list:
        if not pmids:
            return []
        xml_text = self._get("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"})
        return parse_pubmed_xml(xml_text)


class CachedPubMed:
    """Searches a local file of records by simple word matching."""

    name = "cached records"

    def __init__(self, path: Path | None = None, records: dict | None = None):
        if records is None:
            data = json.loads(Path(path or FIXTURE).read_text(encoding="utf-8"))
            records = data["records"] if "records" in data else data
        self.records = records

    @staticmethod
    def _words(text: str) -> set:
        words = re.findall(r"[a-z]+", text.lower())
        return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words}

    def search(self, query: str, max_results: int) -> list:
        terms = self._words(re.sub(r"\b(AND|OR|NOT)\b", " ", query))
        hits = [pmid for pmid, r in self.records.items()
                if terms <= self._words(r["title"] + " " + r["abstract"])]
        return hits[:max_results]

    def fetch(self, pmids: list) -> list:
        fields = ("pmid", "doi", "title", "abstract", "journal", "year")
        return [{k: str(self.records[p].get(k, "")) for k in fields}
                for p in pmids if p in self.records]
