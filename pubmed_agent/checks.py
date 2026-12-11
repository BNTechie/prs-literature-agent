"""Rule-based checks. They are the same in every mode, so they can check model output.

verify_finding: a quote must appear word for word in the abstract, and the
value must appear inside the quote. This checks that the number really comes
from the paper, which a citation ID alone cannot show.

question_fit: a verified row is used only if it is about a non-European sample
and schizophrenia cases vs controls. Other rows are set aside, with the reason.

review_brief: every finding in the brief must cite a verified PMID, and every
number in it must appear in a verified quote for that PMID.
"""

import re

from .contracts import CASE_CONTROL, NON_EUROPEAN

_SPACE = re.compile(r"\s+")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?%?")


def numbers_in(text: str) -> set:
    """Whole numbers in a text, without thousands separators or % signs."""
    text = re.sub(r"\b[rR]2\b", " ", text)        # "R2" is a metric name, not a value
    return {n.replace(",", "").rstrip("%").rstrip(",") for n in NUMBER.findall(text)}


def normalize(text: str) -> str:
    """Make formatting differences irrelevant: superscripts, spacing, quote marks."""
    text = text.replace("^", "").replace("²", "2").replace(" ", " ").replace(" ", " ")
    text = text.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    return _SPACE.sub(" ", text).strip().lower()


def verify_finding(finding: dict, abstract: str) -> str:
    """Return '' if the finding is supported by the abstract, otherwise the reason."""
    quote, value = normalize(finding["quote"]), normalize(finding["value"])
    if not quote:
        return "no quote given"
    if quote not in normalize(abstract):
        return "quote not found in the abstract"
    if not value or value not in quote:
        return f"value {finding['value']!r} not in the quote"
    return ""


OTHER_OUTCOMES = ("obsessive", "ocd", "anorexia", "bipolar", "depress", "treatment-resistant",
                  "treatment resistant", "trs", "epilepsy", "adhd", "autism", "cognit", "symptom",
                  "response")
NON_EUROPEAN_WORDS = ("african", "asian", "chinese", "korean", "japanese", "indian", "latino",
                      "hispanic", "admixed", "native american", "middle eastern", "pacific")


def question_fit(row: dict) -> str:
    """Return '' if a verified row answers the question, otherwise the reason it is set aside.

    The question is about non-European samples and schizophrenia cases vs controls. The labels
    come from the worker. Two keyword guards catch what a wrong label would let through: a
    sample plainly described as European, and an outcome that names another condition.
    """
    population = row["population"].lower()
    plainly_european = "european" in population and not any(w in population for w in NON_EUROPEAN_WORDS)
    if row["ancestry_group"] != NON_EUROPEAN or plainly_european:
        return f"population is not a non-European sample: {row['population']}"
    outcome_words = re.findall(r"[a-z-]+", row["outcome"].lower())
    other = [w for w in OTHER_OUTCOMES
             if (w in outcome_words if len(w) <= 4 else w in row["outcome"].lower())]
    if row["outcome_type"] != CASE_CONTROL or other:
        return f"outcome is not schizophrenia cases vs controls: {row['outcome']}"
    return ""


def _section(text: str, heading: str) -> list:
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.strip() == heading
            continue
        if inside and line.startswith("- "):
            lines.append(line)
    return lines


CITATION = re.compile(r"\[PMID:\s*([\d,\s]+)\]\s*$")


def review_brief(brief: str, table: list, gaps: list) -> list:
    """Return a list of problems. An empty list means the brief passes."""
    problems = []
    quotes_by_pmid = {}
    for row in table:
        quotes_by_pmid.setdefault(row["pmid"], []).append(normalize(row["quote"]))

    findings = _section(brief, "## Findings")
    if not findings:
        problems.append("format: missing or empty Findings section")
    cited_anywhere = set()
    for bullet in findings:
        match = CITATION.search(bullet)
        if not match:
            problems.append(f"unsupported: no [PMID: ...] citation in '{bullet[2:60]}...'")
            continue
        pmids = {p.strip() for p in match.group(1).split(",") if p.strip()}
        cited_anywhere |= pmids
        unknown = pmids - quotes_by_pmid.keys()
        if unknown:
            problems.append(f"unsupported: {sorted(unknown)} not in the verified table")
            continue
        claim = bullet[2:match.start()]
        support = numbers_in(" ".join(q for p in pmids for q in quotes_by_pmid[p]))
        for number in sorted(numbers_in(normalize(claim)) - support):
            problems.append(f"unsupported number {number} in '{bullet[2:60]}...'")

    missing = set(quotes_by_pmid) - cited_anywhere
    if missing:
        problems.append(f"incomplete: verified papers not used {sorted(missing)}")
    if not brief.startswith("# "):
        problems.append("format: missing title")
    if "## Sources" not in brief:
        problems.append("format: missing Sources section")
    if gaps and "## Gaps" not in brief:
        problems.append("format: gaps are not reported in a Gaps section")
    return problems
