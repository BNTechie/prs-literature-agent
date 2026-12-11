"""Checks for the PubMed evidence agent. Run with:  pytest -q

All tests run offline on fictional records. None needs an API key or network access.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from pubmed_agent import approve, pending_approval, report, run, start_service
from pubmed_agent.checks import question_fit, review_brief, verify_finding
from pubmed_agent.claude_workers import BriefItem, BriefItems, FindingModel, PaperAnalysis, Plan
from pubmed_agent.contracts import MAX_REVISIONS, merge_analyses
from pubmed_agent.pubmed import LivePubMed, parse_pubmed_xml
from pubmed_agent.service import SqliteSaver


@pytest.fixture
def service(tmp_path):
    graph, _ = start_service(str(tmp_path), mode="deterministic")
    return graph, tmp_path


def values(graph, config):
    return graph.get_state(config).values


# ---------- search, screening, duplicates ----------

def test_screening_and_duplicate_hits(service):
    graph, _ = service
    config = run(graph, "screen")
    v = values(graph, config)
    assert len(v["papers"]) == 7
    assert sum(len(q) > 1 for q in v["found"].values()) == 5          # same paper, several queries
    excluded = {p: a["reason"] for p, a in v["analyses"].items() if not a["relevant"]}
    assert set(excluded) == {"90000004", "90000005"}                  # off-topic, European only
    assert "no non-European sample" in excluded["90000005"]


def test_relevant_paper_without_numbers_is_a_gap(service):
    graph, _ = service
    v = values(graph, run(graph, "gap"))
    assert any("90000003" in g for g in v["gaps"])
    assert all(r["pmid"] != "90000003" for r in v["table"])


# ---------- verification ----------

def test_invented_quote_is_rejected(service):
    graph, _ = service
    v = values(graph, run(graph, "invent", scenario={"invent_quote": ["90000001"]}))
    rejected = [r for r in v["rejected"] if r["pmid"] == "90000001"]
    assert rejected and all(r["reason"] == "quote not found in the abstract" for r in rejected)
    assert all(r["pmid"] != "90000001" for r in v["table"])
    assert any("90000001" in g for g in v["gaps"])


def test_value_must_be_inside_the_quote():
    abstract = "The score explained little variance (R2 = 0.012)."
    good = {"quote": "The score explained little variance (R2 = 0.012).", "value": "0.012"}
    wrong_value = {**good, "value": "0.12"}
    assert verify_finding(good, abstract) == ""
    assert "not in the quote" in verify_finding(wrong_value, abstract)


def test_reviewer_rejects_numbers_not_in_quotes():
    table = [{"pmid": "1", "quote": "R2 = 0.031 in the African sample."}]
    ok = "# Q\n\n## Findings\n- African sample: R2 of 0.031. [PMID: 1]\n\n## Sources\n- PMID 1: t"
    bad = ok.replace("0.031", "0.31")
    assert review_brief(ok, table, []) == []
    assert any("unsupported number 0.31" in p for p in review_brief(bad, table, []))
    unknown = ok.replace("[PMID: 1]", "[PMID: 2]")
    assert any("not in the verified table" in p for p in review_brief(unknown, table, []))


# ---------- question fit ----------

FITS = {"ancestry_group": "non-European", "outcome_type": "schizophrenia cases vs controls"}


def test_question_fit_uses_the_labels():
    row = {"population": "Korean", "outcome": "schizophrenia cases vs controls", **FITS}
    assert question_fit(row) == ""
    assert "population" in question_fit({**row, "ancestry_group": "European"})
    assert "outcome" in question_fit({**row, "outcome_type": "other"})


def test_guards_catch_wrong_labels():
    european = {"population": "European ancestry", "outcome": "cases vs controls", **FITS}
    ocd = {"population": "Korean", "outcome": "OCD cases vs controls (schizophrenia PRS)", **FITS}
    assert "population" in question_fit(european)
    assert "outcome" in question_fit(ocd)
    admixed = {"population": "admixed African and European ancestry", "outcome": "cases vs controls", **FITS}
    assert question_fit(admixed) == ""        # a non-European sample that mentions European


def test_live_run_rows_are_sorted_even_if_every_label_says_fit():
    """The 19 verified rows of a real live run (population and outcome as the model wrote them).
    With every row wrongly labelled as fitting, the guards alone still set aside the
    European-sample rows and the OCD rows."""
    rows = [("admixed African ancestry", "schizophrenia risk prediction")] * 2 \
        + [("Latino ancestry", "schizophrenia risk prediction")] * 2 \
        + [("African ancestry", "case-control status (first-episode psychosis patients vs controls)"),
           ("European ancestry", "case-control status (first-episode psychosis patients vs controls)"),
           ("European ancestry", "schizophrenia diagnosis vs other psychotic disorders in case subjects"),
           ("European (CardiffCOGS prevalence sample)", "treatment-resistant schizophrenia (TRS) vs non-TRS"),
           ("European (STRATA-G incidence sample)", "treatment-resistant schizophrenia (TRS) vs non-TRS")] \
        + [("Korean", "OCD cases vs controls")] * 2 \
        + [("Korean", f"OCD cases vs controls ({m})") for m in
           ("schizophrenia PRS", "anorexia nervosa PRS", "multi-PRS model", "schizophrenia cross-ancestry PRS")] \
        + [("Korean", "schizophrenia cases vs controls")] * 3 \
        + [("Hong Kong Chinese", "schizophrenia phenotype")]
    used = [r for r in rows if question_fit({"population": r[0], "outcome": r[1], **FITS}) == ""]
    assert len(rows) == 19 and len(used) == 9


def test_set_aside_rows_stay_visible_but_out_of_the_brief(service):
    graph, workdir = service
    config = run(graph, "fit")
    v = values(graph, config)
    assert {r["pmid"] for r in v["off_question"]} == {"90000007"}
    findings = v["brief"].split("## Findings")[1].split("## Gaps")[0]
    assert "90000007" not in findings                       # not used as evidence
    assert "PMID 90000007: values verified" in v["brief"]   # but reported under Gaps
    final = approve(graph, config, pending_approval(graph, config)["output_hash"])
    set_aside_csv = Path(final["receipt"]["files"][2]).read_text()
    assert "question fit" in set_aside_csv and "90000007" in set_aside_csv


# ---------- reducers and contracts ----------

def test_duplicate_analysis_is_merged(service):
    graph, _ = service
    v = values(graph, run(graph, "dup", scenario={"duplicate": ["90000002"]}))
    assert v["analyses"]["90000002"]["duplicates"] == 1
    assert sum(c["node"].startswith("analyze") for c in v["costs"]) == 8    # cost stays visible


def test_conflicting_duplicate_is_flagged():
    base = {"pmid": "1", "relevant": True, "reason": "r", "findings": [], "status": "ok"}
    merged = merge_analyses(merge_analyses({}, {"1": base}), {"1": {**base, "relevant": False}})
    assert merged["1"]["status"] == "conflict"


def test_contract_requires_outcome():
    finding = {"population": "A", "metric": "R2", "value": "0.1", "quote": "q",
               "ancestry_group": "non-European", "outcome_type": "other"}
    bad = {"pmid": "1", "relevant": True, "reason": "r", "findings": [finding], "status": "ok"}
    with pytest.raises(ValueError, match="outcome"):
        merge_analyses({}, {"1": bad})


# ---------- termination ----------

def test_ends_when_nothing_can_be_verified(service):
    graph, _ = service
    config = run(graph, "none", scenario={"fail": ["90000001", "90000002", "90000006"]})
    state = graph.get_state(config)
    assert state.next == () and state.values["status"] == "failed"
    assert state.values["error"] == "no verified findings that answer the question"


def test_revision_then_budget(service):
    graph, _ = service
    once = values(graph, run(graph, "revise", scenario={"sloppy_briefs": 1}))
    assert once["status"] == "awaiting_approval" and once["brief_version"] == 2
    config = run(graph, "budget", scenario={"sloppy_briefs": 10})
    state = graph.get_state(config)
    assert state.next == () and state.values["error"] == "revision budget exhausted"
    assert state.values["revisions"] == MAX_REVISIONS


def test_unsupported_route_is_rejected(service):
    graph, _ = service
    v = values(graph, run(graph, "route", scenario={"force_route": "export"}))
    assert v["status"] == "failed" and "unsupported route" in v["error"]


# ---------- approval and export ----------

@pytest.mark.skipif(SqliteSaver is None, reason="needs langgraph-checkpoint-sqlite")
def test_restart_at_approval_then_export(tmp_path):
    graph, _ = start_service(str(tmp_path), mode="deterministic")
    config = run(graph, "restart")
    pending = pending_approval(graph, config)
    graph, _ = start_service(str(tmp_path), mode="deterministic")       # new process
    final = approve(graph, config, pending["output_hash"])
    assert final["status"] == "exported" and final["receipt"]["replayed"] is False
    assert all(Path(f).exists() for f in final["receipt"]["files"])
    assert final["trace"][0].startswith("planner") and final["trace"][-1].startswith("export")


def test_export_is_idempotent(service):
    graph, workdir = service
    receipts = []
    for _ in range(2):                                        # the same output, approved twice
        config = run(graph, "same-thread")
        pending = pending_approval(graph, config)
        receipts.append(approve(graph, config, pending["output_hash"])["receipt"])
    assert receipts[0]["key"] == receipts[1]["key"]
    assert receipts[1]["replayed"] is True
    assert len(list((workdir / "exports").iterdir())) == 3   # brief, table, set-aside rows


def test_wrong_hash_exports_nothing(service):
    graph, workdir = service
    config = run(graph, "tampered")
    final = approve(graph, config, "0" * 64)
    assert final["status"] == "rejected"
    assert not (workdir / "exports").exists()


# ---------- Claude workers against a scripted model ----------

class ScriptedModel:
    """Stands in for ChatAnthropic. Picks each answer by schema and, for papers, by title,
    because the papers are analyzed in parallel and call in any order."""

    def __init__(self, plan, analyses_by_title, brief):
        self.plan, self.analyses_by_title, self.brief = plan, analyses_by_title, brief

    def with_structured_output(self, schema, include_raw=False):
        def invoke(messages):
            prompt = messages[-1][1]
            if schema is Plan:
                parsed = self.plan
            elif schema is BriefItems:
                parsed = self.brief
            else:
                parsed = next((a for t, a in self.analyses_by_title.items() if t in prompt),
                              PaperAnalysis(relevant=False, reason="not about the question", findings=[]))
            raw = SimpleNamespace(usage_metadata={"input_tokens": 100, "output_tokens": 20})
            return {"raw": raw, "parsed": parsed, "parsing_error": None}
        return SimpleNamespace(invoke=invoke)


def test_claude_workers_keep_the_contracts(tmp_path):
    african = "Schizophrenia polygenic risk scores in a West African"
    model = ScriptedModel(
        plan=Plan(queries=["schizophrenia polygenic African", "schizophrenia polygenic Asian",
                           "schizophrenia polygenic ancestry", "a fourth query over the limit"]),
        analyses_by_title={
            african: PaperAnalysis(relevant=True, reason="West African sample", findings=[
                FindingModel(population="West African", metric="R2", value="0.031",
                             outcome="schizophrenia cases vs controls", ancestry_group="non-European",
                             outcome_type="schizophrenia cases vs controls",
                             quote="A score built from a multi-ancestry meta-analysis performed better (R2 = 0.031)."),
                FindingModel(population="West African", metric="R2", value="0.05",
                             outcome="cases vs controls", ancestry_group="non-European",
                             outcome_type="schizophrenia cases vs controls",
                             quote="The score reached R2 = 0.05 in all cohorts."),
            ]),
            "obsessive-compulsive disorder in Korean adults": PaperAnalysis(
                relevant=True, reason="schizophrenia PRS in a Korean sample", findings=[
                    FindingModel(population="Korean", metric="R2", value="0.012",
                                 outcome="obsessive-compulsive disorder vs controls",
                                 ancestry_group="non-European", outcome_type="other",
                                 quote="The schizophrenia polygenic score explained 1.2% of the variance "
                                       "in OCD status (R2 = 0.012)."),
                ]),
        },
        brief=BriefItems(items=[BriefItem(
            text="In a West African sample, a multi-ancestry score reached R2 = 0.031 for cases vs controls.",
            pmids=["90000001"])]),
    )
    graph, info = start_service(str(tmp_path), mode="claude", model=model)
    config = run(graph, "claude")
    v = values(graph, config)
    assert info["workers"] == "claude"
    assert len(v["queries"]) == 3                                   # plan capped
    assert [r["value"] for r in v["table"]] == ["0.031"]            # invented quote rejected
    assert v["rejected"][0]["reason"] == "quote not found in the abstract"
    assert [r["pmid"] for r in v["off_question"]] == ["90000007"]   # OCD row set aside by its labels
    assert pending_approval(graph, config) is not None
    assert report(v)["input_tokens"] == 100 * (1 + 7 + 1)           # plan, 7 papers, brief


# ---------- PubMed client ----------

SAMPLE_XML = """<?xml version="1.0"?>
<PubmedArticleSet><PubmedArticle>
  <MedlineCitation><PMID Version="1">12345678</PMID>
    <Article><Journal><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue>
      <Title>Example Journal</Title><ISOAbbreviation>Ex J</ISOAbbreviation></Journal>
      <ArticleTitle>A <i>fictional</i> title</ArticleTitle>
      <Abstract>
        <AbstractText Label="BACKGROUND">Scores transfer poorly.</AbstractText>
        <AbstractText Label="RESULTS">The score explained variance (R<sup>2</sup> = 0.04).</AbstractText>
      </Abstract></Article></MedlineCitation>
  <PubmedData><ArticleIdList>
    <ArticleId IdType="pubmed">12345678</ArticleId><ArticleId IdType="doi">10.0000/example</ArticleId>
  </ArticleIdList></PubmedData>
</PubmedArticle></PubmedArticleSet>"""


def test_pubmed_xml_is_parsed():
    paper = parse_pubmed_xml(SAMPLE_XML)[0]
    assert paper["pmid"] == "12345678" and paper["doi"] == "10.0000/example"
    assert paper["title"] == "A fictional title" and paper["journal"] == "Ex J" and paper["year"] == "2024"
    assert paper["abstract"] == "BACKGROUND: Scores transfer poorly. RESULTS: The score explained variance (R2 = 0.04)."


def test_live_pubmed_needs_an_email():
    with pytest.raises(ValueError, match="email"):
        LivePubMed(email="")


def test_hash_matches_full_or_prefix():
    from pubmed_agent import hash_matches
    h = "9368269134e48646b64ede7f774e800c928457ffe2cf660d64447ede9bbf7cbe"
    assert hash_matches(h, h) and hash_matches("93682691", h) and hash_matches(" 9368269134e4 ", h)
    assert not hash_matches("9368269", h)          # too short
    assert not hash_matches("73df1392", h)         # another run's hash
