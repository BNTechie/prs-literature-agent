"""Claude-backed workers with the same interface as DeterministicWorkers.

Each call asks for structured output (a Pydantic schema). The graph's checks
then verify the output: quotes must appear in the abstract, and numbers in
the brief must appear in verified quotes.
"""

import os
from typing import Literal

from pydantic import BaseModel, Field

from .contracts import MAX_QUERIES
from .workers import render_brief

DEFAULT_MODEL = os.environ.get("AGENT_MODEL", "claude-haiku-4-5-20251001")

RELEVANT = ("A paper is relevant only if its abstract reports how well a polygenic score for "
            "schizophrenia performs (for example R2, variance explained, AUC or an odds ratio per "
            "standard deviation) in a sample of non-European ancestry.")


class Plan(BaseModel):
    queries: list[str] = Field(description="PubMed search queries, a few keywords each")


class FindingModel(BaseModel):
    population: str = Field(description="Ancestry of the sample, as described in the abstract")
    metric: str = Field(description="Performance measure, e.g. R2, AUC, variance explained")
    value: str = Field(description="The number exactly as written in the abstract")
    outcome: str = Field(description="What the score was predicting, e.g. 'schizophrenia cases vs controls' "
                                     "or 'treatment-resistant vs other patients'")
    ancestry_group: Literal["non-European", "European", "mixed or unclear"] = Field(
        description="Ancestry of the sample this value was measured in. Use 'European' if the sample "
                    "is of European ancestry, even when the paper also studies other groups.")
    outcome_type: Literal["schizophrenia cases vs controls", "other"] = Field(
        description="'schizophrenia cases vs controls' only if the value measures how well the score "
                    "separates people with schizophrenia from controls (including liability-scale R2). "
                    "Anything else, such as treatment resistance, symptoms or another disorder, is 'other'.")
    quote: str = Field(description="The full sentence from the abstract that states the value, copied exactly")


class PaperAnalysis(BaseModel):
    relevant: bool
    reason: str = Field(description="One short sentence explaining the decision")
    findings: list[FindingModel]


class BriefItem(BaseModel):
    text: str = Field(description="One finding in one sentence")
    pmids: list[str]


class BriefItems(BaseModel):
    items: list[BriefItem]


def _usage(raw) -> dict:
    meta = getattr(raw, "usage_metadata", None) or {}
    return {"calls": 1, "input_tokens": meta.get("input_tokens", 0),
            "output_tokens": meta.get("output_tokens", 0)}


class ClaudeWorkers:
    name = "claude"

    def __init__(self, model=None):
        if model is None:
            from langchain_anthropic import ChatAnthropic
            model = ChatAnthropic(model=DEFAULT_MODEL, temperature=0)
        self.model = model

    def _ask(self, schema, system: str, user: str):
        reply = self.model.with_structured_output(schema, include_raw=True).invoke(
            [("system", system), ("human", user)])
        return reply["parsed"], _usage(reply["raw"])

    def plan(self, question: str):
        plan, usage = self._ask(
            Plan,
            f"Write at most {MAX_QUERIES} PubMed search queries for the question. Use PubMed "
            "syntax with three to five key terms each. Cover different non-European ancestry "
            "groups. Do not answer the question.",
            question)
        queries = [q for q in (plan.queries if plan else []) if q.strip()][:MAX_QUERIES]
        return queries or ["schizophrenia polygenic ancestry"], usage

    def analyze(self, paper: dict):
        analysis, usage = self._ask(
            PaperAnalysis,
            RELEVANT + " Use only the abstract. For each reported performance value, copy the "
            "full sentence that states it exactly, and give the value exactly as written. "
            "If the paper is not relevant, or reports no values, return no findings.",
            f"Title: {paper['title']}\n\nAbstract: {paper['abstract']}")
        if analysis is None:
            return {"pmid": paper["pmid"], "relevant": False, "reason": "model output could not be parsed",
                    "findings": [], "status": "failed"}, usage
        return {"pmid": paper["pmid"], "relevant": analysis.relevant, "reason": analysis.reason,
                "findings": [f.model_dump() for f in analysis.findings] if analysis.relevant else [],
                "status": "ok"}, usage

    def write(self, question: str, table: list, gaps: list, papers: dict, problems: list):
        rows = "\n".join(f"- PMID {r['pmid']} | {r['population']} | {r['metric']} = {r['value']} | "
                         f"outcome: {r['outcome']} | quote: {r['quote']}" for r in table)
        feedback = ""
        if problems:
            feedback = "\n\nThe reviewer rejected the last draft:\n" + "\n".join(f"- {p}" for p in problems)
        brief, usage = self._ask(
            BriefItems,
            "Write the findings for a short evidence brief. Use only the verified rows given. "
            "Each finding is one sentence and lists the PMIDs it rests on. Use numbers only as "
            "they appear in the quotes, and cite every PMID at least once. Say what each value "
            "measures (its outcome), so values for different outcomes are not compared as if they "
            "were the same. Do not explain why results differ unless a quote says so.",
            f"Question: {question}\n\nVerified rows:\n{rows}{feedback}")
        items = [(i.text, i.pmids) for i in (brief.items if brief else [])]
        return render_brief(question, items, gaps, papers), usage
