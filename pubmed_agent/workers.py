"""Deterministic workers. Same interface as the Claude-backed workers.

They use keyword rules and regular expressions. They are a baseline that makes
the pipeline testable without a model, not a serious extraction method: they
miss results phrased in unusual ways, and their outcome labels are guesses from
keywords. Every method returns (output, usage).
"""

import re

from .checks import OTHER_OUTCOMES
from .contracts import CASE_CONTROL, MAX_QUERIES, MIXED, NON_EUROPEAN, OTHER_OUTCOME

NO_TOKENS = {"calls": 1, "input_tokens": 0, "output_tokens": 0}
CASE_CONTROL_WORDS = ("case", "control", "liability")

NON_EUROPEAN_TERMS = [
    "african", "east asian", "south asian", "asian", "chinese", "han chinese", "korean",
    "japanese", "indian", "latino", "hispanic", "admixed", "native american",
]
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")
METRIC = re.compile(
    r"\b(nagelkerke r\^?2\^?|r\^?2\^?|r²|auc)\s*(?:of|=|:|was|reached|to)?\s*(?:an?\s+)?(?:auc\s+of\s+)?(\d+(?:\.\d+)?%?)",
    re.IGNORECASE,
)
VARIANCE = re.compile(r"(\d+(?:\.\d+)?%)\s+of\s+(?:the\s+)?(?:\w+\s+)?variance", re.IGNORECASE)


def population_in(text: str) -> str:
    lowered = text.lower()
    found = [term for term in NON_EUROPEAN_TERMS if term in lowered]
    if not found:
        return ""
    longest = max(found, key=len)            # "south asian" over "asian"
    return longest.title()


def render_brief(question: str, items: list, gaps: list, papers: dict) -> str:
    """items: list of (text, [pmids]). The brief's frame is always built here."""
    lines = [f"# {question}", "", "## Findings"]
    for text, pmids in items:
        lines.append(f"- {text.rstrip()} [PMID: {', '.join(pmids)}]")
    if gaps:
        lines += ["", "## Gaps"] + [f"- {gap}" for gap in gaps]
    cited = sorted({p for _, pmids in items for p in pmids})
    lines += ["", "## Sources"]
    for pmid in cited:
        paper = papers.get(pmid, {})
        doi = f" https://doi.org/{paper['doi']}" if paper.get("doi") else ""
        lines.append(f"- PMID {pmid}: {paper.get('title', 'not in the fetched papers')} "
                     f"({paper.get('journal', '')}, {paper.get('year', '')}).{doi}")
    return "\n".join(lines)


class DeterministicWorkers:
    name = "deterministic"

    def plan(self, question: str):
        terms = ["African", "Asian", "ancestry"]
        return [f"schizophrenia polygenic {t}" for t in terms][:MAX_QUERIES], NO_TOKENS

    def analyze(self, paper: dict):
        text = paper["title"] + " " + paper["abstract"]
        lowered = text.lower()
        population = population_in(paper["title"]) or population_in(paper["abstract"])
        # Screening rule: schizophrenia in the title, polygenic scores anywhere, a non-European sample
        about_scz_prs = ("schizophren" in paper["title"].lower()
                         and ("polygenic" in lowered or "prs" in lowered))
        relevant = bool(about_scz_prs and population)
        if not about_scz_prs:
            reason = "title is not about schizophrenia, or no polygenic score"
        elif not population:
            reason = "no non-European sample mentioned"
        else:
            reason = f"schizophrenia polygenic score, {population} sample"

        abstract_lower = paper["abstract"].lower()
        case_control_study = any(w in abstract_lower for w in CASE_CONTROL_WORDS)

        def labels(sentence: str, sample: str) -> dict:
            other = [w for w in OTHER_OUTCOMES if w in sentence.lower()]
            if other:
                outcome, kind = f"mentions {other[0]} (keyword guess)", OTHER_OUTCOME
            elif case_control_study:
                outcome, kind = "schizophrenia cases vs controls (keyword guess)", CASE_CONTROL
            else:
                outcome, kind = "not confirmed (keyword baseline)", OTHER_OUTCOME
            return {"outcome": outcome, "outcome_type": kind,
                    "ancestry_group": NON_EUROPEAN if population_in(sample) else MIXED}

        findings = []
        if relevant:
            for sentence in SENTENCE.split(paper["abstract"]):
                for metric, value in METRIC.findall(sentence):
                    name = "AUC" if "auc" in metric.lower() else "R2"
                    sample = population_in(sentence) or population
                    findings.append({"population": sample, "metric": name, "value": value,
                                     **labels(sentence, sample), "quote": sentence.strip()})
                for value in VARIANCE.findall(sentence):
                    sample = population_in(sentence) or population
                    findings.append({"population": sample, "metric": "variance explained",
                                     "value": value, **labels(sentence, sample),
                                     "quote": sentence.strip()})
        result = {"pmid": paper["pmid"], "relevant": relevant, "reason": reason,
                  "findings": findings, "status": "ok"}
        return result, NO_TOKENS

    def write(self, question: str, table: list, gaps: list, papers: dict, problems: list):
        items = [(f"{row['population']} sample: reported {row['metric']} of {row['value']}.",
                  [row["pmid"]]) for row in table]
        return render_brief(question, items, gaps, papers), NO_TOKENS
