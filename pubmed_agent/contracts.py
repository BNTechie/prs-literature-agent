"""Shapes every worker must respect, the reducers, and the graph state."""

import operator
from typing import Annotated, Literal

from typing_extensions import TypedDict

MAX_QUERIES = 3
MAX_RESULTS_PER_QUERY = 8
MAX_PAPERS = 15
MAX_REVISIONS = 2

# Fixed labels for the question-fit rule. A row answers the question only if it is
# NON_EUROPEAN and CASE_CONTROL.
NON_EUROPEAN, EUROPEAN, MIXED = "non-European", "European", "mixed or unclear"
CASE_CONTROL, OTHER_OUTCOME = "schizophrenia cases vs controls", "other"
ANCESTRY_GROUPS = (NON_EUROPEAN, EUROPEAN, MIXED)
OUTCOME_TYPES = (CASE_CONTROL, OTHER_OUTCOME)


class Paper(TypedDict):
    pmid: str
    doi: str
    title: str
    abstract: str
    journal: str
    year: str


class Finding(TypedDict):
    population: str        # e.g. "East Asian (Korean)"
    metric: str            # e.g. "R2", "AUC", "variance explained"
    value: str             # exactly as written in the abstract, e.g. "0.073" or "2.5%"
    outcome: str           # what the score was predicting, e.g. "cases vs controls"
    ancestry_group: str    # one of ANCESTRY_GROUPS
    outcome_type: str      # one of OUTCOME_TYPES
    quote: str             # the sentence from the abstract that states the value


class Analysis(TypedDict):
    pmid: str
    relevant: bool         # reports PRS performance for schizophrenia in a non-European sample
    reason: str
    findings: list[Finding]
    status: Literal["ok", "failed", "conflict"]
    duplicates: int


def check_analysis(result: dict) -> None:
    """Reject a worker result that breaks the contract."""
    required = {"pmid", "relevant", "reason", "findings", "status"}
    missing = required - result.keys()
    if missing:
        raise ValueError(f"Analysis missing fields: {sorted(missing)}")
    if result["status"] not in {"ok", "failed"}:
        raise ValueError(f"Unsupported status: {result['status']!r}")
    for f in result["findings"]:
        absent = {"population", "metric", "value", "outcome", "ancestry_group",
                  "outcome_type", "quote"} - f.keys()
        if absent:
            raise ValueError(f"Finding for {result['pmid']} missing fields: {sorted(absent)}")
        if f["ancestry_group"] not in ANCESTRY_GROUPS:
            raise ValueError(f"Unsupported ancestry_group: {f['ancestry_group']!r}")
        if f["outcome_type"] not in OUTCOME_TYPES:
            raise ValueError(f"Unsupported outcome_type: {f['outcome_type']!r}")


def merge_found(existing: dict, new: dict) -> dict:
    """Reducer for search hits: PMID -> list of queries that found it."""
    merged = {pmid: list(queries) for pmid, queries in existing.items()}
    for pmid, queries in new.items():
        merged.setdefault(pmid, [])
        merged[pmid] += [q for q in queries if q not in merged[pmid]]
    return merged


def merge_analyses(existing: dict, new: dict) -> dict:
    """Reducer for per-paper analyses, keyed by PMID. Counts duplicates, flags conflicts."""
    merged = dict(existing)
    for pmid, result in new.items():
        check_analysis(result)
        if pmid not in merged:
            merged[pmid] = {**result, "duplicates": 0}
            continue
        kept = dict(merged[pmid])
        kept["duplicates"] += 1
        same = (kept["relevant"], kept["findings"]) == (result["relevant"], result["findings"])
        if not same:
            kept["status"] = "conflict"
        merged[pmid] = kept
    return merged


class State(TypedDict):
    question: str
    scenario: dict
    queries: list[str]
    found: Annotated[dict, merge_found]
    papers: dict                      # PMID -> Paper
    skipped: list[str]                # PMIDs over the MAX_PAPERS budget
    analyses: Annotated[dict, merge_analyses]
    table: list[dict]                 # verified rows that answer the question
    rejected: list[dict]              # rows that failed verification, with the reason
    off_question: list[dict]          # verified rows set aside by the question-fit rule, with the reason
    gaps: list[str]
    brief: str
    brief_version: int
    revisions: int
    review: dict
    next_step: str
    approval: dict
    receipt: dict
    status: str
    error: str
    costs: Annotated[list[dict], operator.add]
    trace: Annotated[list[str], operator.add]
