"""The PubMed evidence graph.

planner -> search (one task per query) -> fetch -> analyze (one task per paper)
-> verify -> writer -> reviewer -> review_gate -> approval -> export

The `scenario` dict in the input injects faults for testing:
  fail: [pmids]          analysis of these papers fails
  duplicate: [pmids]     these papers are analyzed twice
  invent_quote: [pmids]  quotes for these papers are altered so they no longer match the abstract
  sloppy_briefs: n       the first n briefs lose their citations
  force_route: "name"    the review gate proposes this route after a pass
"""

import csv
import hashlib
import io
import json
import re
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from .checks import question_fit, review_brief, verify_finding
from .contracts import MAX_PAPERS, MAX_RESULTS_PER_QUERY, MAX_REVISIONS, State

ALLOWED_AFTER_REVIEW = {"approval", "writer", "fail"}
TABLE_FIELDS = ["pmid", "population", "ancestry_group", "metric", "value", "outcome", "outcome_type", "quote"]
SET_ASIDE_FIELDS = ["stage", "reason"] + TABLE_FIELDS
_CITATION = re.compile(r"\s*\[PMID:[^\]]*\]\s*$")


def table_csv(table: list, fields: list = TABLE_FIELDS) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: row.get(k, "") for k in fields} for row in table)
    return buffer.getvalue()


def set_aside_rows(rejected: list, off_question: list) -> list:
    """Every extracted row that did not reach the brief, with the stage that stopped it."""
    return ([{"stage": "verification", **r} for r in rejected]
            + [{"stage": "question fit", **r} for r in off_question])


def output_hash(brief: str, table: list, set_aside: list) -> str:
    """The person approves the brief, the table and the list of set-aside rows together."""
    content = brief + "\n" + table_csv(table) + "\n" + table_csv(set_aside, SET_ASIDE_FIELDS)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _cost(node: str, usage: dict) -> list:
    return [{"node": node, **usage}]


NO_COST = {"calls": 0, "input_tokens": 0, "output_tokens": 0}


def build_graph(workers, pubmed, checkpointer, outdir: str):
    outdir = Path(outdir)

    def planner(s: State):
        queries, usage = workers.plan(s["question"])
        return {"queries": queries, "status": "running", "costs": _cost("planner", usage),
                "trace": [f"planner ({workers.name}): {len(queries)} queries"]
                         + [f"  {q}" for q in queries]}

    def dispatch_search(s: State):
        return [Send("search", {"query": q}) for q in s["queries"]]

    def search(payload: dict):
        query = payload["query"]
        pmids = pubmed.search(query, MAX_RESULTS_PER_QUERY)
        return {"found": {p: [query] for p in pmids},
                "trace": [f"search: {len(pmids)} hits for {query!r}"]}

    def fetch(s: State):
        ranked = sorted(s["found"], key=lambda p: -len(s["found"][p]))   # stable: first-seen order kept
        keep, skipped = ranked[:MAX_PAPERS], ranked[MAX_PAPERS:]
        papers = {p["pmid"]: p for p in pubmed.fetch(keep)}
        repeated = [p for p in keep if len(s["found"][p]) > 1]
        update = {"papers": papers, "skipped": skipped,
                  "trace": [f"fetch ({pubmed.name}): {len(papers)} papers, "
                            f"{len(repeated)} found by more than one query, {len(skipped)} over budget"]}
        if not papers:
            update.update(status="failed", error="no papers found")
        return update

    def dispatch_analyze(s: State):
        if s["status"] == "failed":
            return "fail"
        sends = [Send("analyze", {"paper": p, "scenario": s["scenario"]}) for p in s["papers"].values()]
        for pmid in s["scenario"].get("duplicate", []):
            if pmid in s["papers"]:
                sends.append(Send("analyze", {"paper": s["papers"][pmid], "scenario": s["scenario"]}))
        return sends

    def analyze(payload: dict):
        paper, scenario = payload["paper"], payload["scenario"]
        if paper["pmid"] in scenario.get("fail", []):
            result = {"pmid": paper["pmid"], "relevant": False, "reason": "analysis failed",
                      "findings": [], "status": "failed"}
            usage = {"calls": 1, "input_tokens": 0, "output_tokens": 0}
        else:
            result, usage = workers.analyze(paper)
        if paper["pmid"] in scenario.get("invent_quote", []):
            result["findings"] = [{**f, "quote": f["quote"] + " This replicated in every cohort."}
                                  for f in result["findings"]]
        label = result["status"] if result["status"] != "ok" else ("relevant" if result["relevant"] else "excluded")
        return {"analyses": {paper["pmid"]: result},
                "costs": _cost(f"analyze:{paper['pmid']}", usage),
                "trace": [f"analyze {paper['pmid']}: {label}, {len(result['findings'])} findings"]}

    def verify(s: State):
        table, rejected, off_question, gaps = [], [], [], []
        for pmid, analysis in s["analyses"].items():
            if analysis["status"] != "ok":
                gaps.append(f"PMID {pmid}: analysis {analysis['status']}, not used")
                continue
            if not analysis["relevant"]:
                continue
            abstract = s["papers"][pmid]["abstract"]
            verified = used = 0
            for finding in analysis["findings"]:
                problem = verify_finding(finding, abstract)
                if problem:
                    rejected.append({"pmid": pmid, **finding, "reason": problem})
                    continue
                verified += 1
                misfit = question_fit(finding)
                if misfit:
                    off_question.append({"pmid": pmid, **finding, "reason": misfit})
                else:
                    table.append({"pmid": pmid, **finding})
                    used += 1
            if verified == 0:
                gaps.append(f"PMID {pmid}: relevant, but no performance value could be verified in the abstract")
            elif used == 0:
                gaps.append(f"PMID {pmid}: values verified, but none for schizophrenia cases vs controls "
                            f"in a non-European sample")
        if s["skipped"]:
            gaps.append(f"{len(s['skipped'])} papers over the budget of {MAX_PAPERS} were not analyzed")
        relevant = sum(1 for a in s["analyses"].values() if a["status"] == "ok" and a["relevant"])
        if off_question:
            gaps.append(f"{len(off_question)} verified values were set aside because they are not about "
                        f"schizophrenia cases vs controls in a non-European sample")
        update = {"table": table, "rejected": rejected, "off_question": off_question, "gaps": gaps,
                  "trace": [f"verify: {len(s['analyses'])} analyzed, {relevant} relevant, "
                            f"{len(table) + len(off_question)} rows verified, {len(rejected)} rejected; "
                            f"question fit: {len(table)} used, {len(off_question)} set aside"]}
        if not table:
            update.update(status="failed", error="no verified findings that answer the question")
        return update

    def after_verify(s: State):
        return "fail" if s["status"] == "failed" else "writer"

    def writer(s: State):
        version = s.get("brief_version", 0) + 1
        problems = s.get("review", {}).get("problems", []) if version > 1 else []
        brief, usage = workers.write(s["question"], s["table"], s["gaps"], s["papers"], problems)
        if version <= s["scenario"].get("sloppy_briefs", 0):
            brief = "\n".join(_CITATION.sub("", line) for line in brief.splitlines())
        return {"brief": brief, "brief_version": version,
                "revisions": s.get("revisions", 0) + (1 if version > 1 else 0),
                "costs": _cost("writer", usage), "trace": [f"writer: brief v{version}"]}

    def reviewer(s: State):
        problems = review_brief(s["brief"], s["table"], s["gaps"])
        verdict = "passed" if not problems else "; ".join(problems)
        return {"review": {"passed": not problems, "problems": problems},
                "trace": [f"reviewer: v{s['brief_version']} {verdict}"]}

    def review_gate(s: State):
        if s["review"]["passed"]:
            proposed = s["scenario"].get("force_route", "approval")
        elif s["revisions"] < MAX_REVISIONS:
            proposed = "writer"
        else:
            return {"next_step": "fail", "status": "failed", "error": "revision budget exhausted",
                    "trace": ["gate: revision budget exhausted"]}
        if proposed not in ALLOWED_AFTER_REVIEW:
            return {"next_step": "fail", "status": "failed", "error": f"unsupported route: {proposed!r}",
                    "trace": [f"gate: rejected unsupported route {proposed!r}"]}
        update = {"next_step": proposed, "trace": [f"gate: -> {proposed}"]}
        if proposed == "approval":
            update["status"] = "awaiting_approval"
        return update

    def approval(s: State):
        set_aside = set_aside_rows(s["rejected"], s["off_question"])
        current = output_hash(s["brief"], s["table"], set_aside)
        decision = interrupt({"output_hash": current, "brief": s["brief"], "table": s["table"],
                              "rejected": s["rejected"], "off_question": s["off_question"],
                              "gaps": s["gaps"]})
        approved = (isinstance(decision, dict) and decision.get("approved") is True
                    and decision.get("output_hash") == current)
        if not approved:
            return {"approval": {"approved": False}, "status": "rejected",
                    "trace": ["approval: rejected or hash mismatch"]}
        return {"approval": {"approved": True, "output_hash": current},
                "trace": [f"approval: approved {current[:12]}"]}

    def after_approval(s: State):
        return "export" if s["approval"]["approved"] else END

    def export(s: State, config):
        set_aside = set_aside_rows(s["rejected"], s["off_question"])
        current = output_hash(s["brief"], s["table"], set_aside)
        if s["approval"].get("output_hash") != current:
            raise RuntimeError("output changed after approval")
        stem = f"{config['configurable']['thread_id']}_{current[:8]}"
        outdir.mkdir(parents=True, exist_ok=True)
        files = {outdir / f"{stem}.md": s["brief"] + "\n",
                 outdir / f"{stem}.csv": table_csv(s["table"]),
                 outdir / f"{stem}_set_aside.csv": table_csv(set_aside, SET_ASIDE_FIELDS)}
        replayed = all(path.exists() for path in files)
        if not replayed:                                  # idempotent: same key, no second write
            for path, text in files.items():
                path.write_text(text, encoding="utf-8")
        receipt = {"files": [str(path) for path in files], "key": stem, "replayed": replayed}
        return {"receipt": receipt, "status": "exported",
                "trace": [f"export: {stem} ({'already written' if replayed else 'written'})"]}

    def fail(s: State):
        return {"status": "failed", "trace": [f"fail: {s.get('error', 'unknown')}"]}

    b = StateGraph(State)
    for name, fn in [("planner", planner), ("search", search), ("fetch", fetch), ("analyze", analyze),
                     ("verify", verify), ("writer", writer), ("reviewer", reviewer),
                     ("review_gate", review_gate), ("approval", approval), ("export", export),
                     ("fail", fail)]:
        b.add_node(name, fn)
    b.add_edge(START, "planner")
    b.add_conditional_edges("planner", dispatch_search, ["search"])
    b.add_edge("search", "fetch")
    b.add_conditional_edges("fetch", dispatch_analyze, ["analyze", "fail"])
    b.add_edge("analyze", "verify")
    b.add_conditional_edges("verify", after_verify, ["writer", "fail"])
    b.add_edge("writer", "reviewer")
    b.add_edge("reviewer", "review_gate")
    b.add_conditional_edges("review_gate", lambda s: s["next_step"],
                            {"approval": "approval", "writer": "writer", "fail": "fail"})
    b.add_conditional_edges("approval", after_approval, ["export", END])
    b.add_edge("export", END)
    b.add_edge("fail", END)
    return b.compile(checkpointer=checkpointer)
