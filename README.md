# PRS literature agent

[![tests](https://github.com/BNTechie/prs-literature-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/BNTechie/prs-literature-agent/actions/workflows/tests.yml)

Companion code for the Medium article [MEDIUM-TITLE](MEDIUM-LINK).

A LangGraph agent that searches PubMed and builds a verified evidence table for one question: **how well do schizophrenia polygenic risk scores perform in non-European ancestry samples?**

![How the agent works](docs/images/architecture.png)

1. A **planner** writes up to three PubMed queries.
2. `Send` runs the **searches** in parallel. A reducer merges the hits by PMID, so a paper found by several queries is fetched once.
3. Each paper is **analyzed** in parallel: is it relevant, and what performance values does its abstract report (population, metric, value, outcome, and the sentence that states it)?
4. **Verify** keeps a row only if its quote appears word for word in the abstract and its value appears in the quote. Everything else is listed as rejected, with the reason.
5. **Question fit** uses a verified row only if it is about a non-European sample and schizophrenia cases vs controls. The worker labels each row; two keyword guards catch a sample plainly described as European and an outcome that names another condition, such as OCD or treatment resistance. Other rows are set aside with the reason.
6. A **writer** drafts a short brief from the verified rows. A rule-based **reviewer** checks that every finding cites a verified PMID and that every number matches a verified quote. A rejected brief goes back to the writer, at most twice.
7. A **person** checks the rows used and the rows set aside, and approves the exact SHA-256 hash of the output.
8. **Export** writes the brief, the rows used and the rows set aside once. Approving the same output again writes nothing new.

Everything runs offline on seven fictional records by default. Two switches turn on the real thing: `--source live` searches PubMed through NCBI E-utilities, and `--mode claude` uses Claude for planning, screening, extraction and writing. The graph, the checks and the tests are the same in every combination.

## Quick start

The quickest way in is the single notebook, `prs_literature_agent.ipynb`. It contains the whole project and needs only the pip packages.

To run the project as a package, with its tests and terminal demo:

```bash
pip install -r requirements.txt
pip install -e .
pytest -q                          # 21 tests, offline, no API key
python run_agent.py                # fictional records, keyword workers
```

The demo prints the rows used, the rows set aside, the rejected rows and the brief, then asks you to approve by typing this run's output hash (in full, or at least its first 8 characters). Press Enter without typing to leave the run paused; `python run_agent.py --thread <id>` continues from the saved checkpoint.

### Live PubMed with Claude

```bash
export ANTHROPIC_API_KEY=...       # never commit this; see .env.example
python run_agent.py --source live --email you@example.org --mode claude
```

NCBI asks every client for a contact email and allows 3 requests per second without an API key. Set `NCBI_API_KEY` to raise that to 10. A live run makes about 3 search requests, 1 fetch request and up to 17 model calls (one plan, one per paper up to 15, one brief, plus any revisions).

## Project layout

```
pubmed_agent/
  pubmed.py           LivePubMed (NCBI E-utilities) and CachedPubMed, same interface
  contracts.py        Paper, Finding, Analysis, the two reducers, graph State, budgets
  checks.py           verify_finding, question_fit and review_brief: rule-based, used in every mode
  workers.py          keyword baseline: plan, analyze, write
  claude_workers.py   Claude versions with structured output
  graph.py            nodes, routes, approval gate, idempotent export
  service.py          start_service, run, approve, report
fixtures/             seven fictional records for offline runs and tests
tests/                21 tests
results/              notes from a run on real PubMed records
prs_literature_agent.ipynb   the whole project in one notebook
run_agent.py          terminal demo with human approval
```

## What the checks can and cannot show

Verification proves that every exported number appears in a cited abstract, inside a quote that also appears there. It cannot prove that the number answers the question. In a live run, 10 of 19 verified rows were about European samples, treatment resistance or OCD. The question-fit rule sets such rows aside, using the model's labels and two keyword guards (`results/baseline_on_real_records.md`). Borderline rows, such as first-episode psychosis vs controls, still need a person's judgment at approval.

## Limitations

- Abstracts only. Results reported only in the full text appear as gaps.
- At most 3 queries and 15 papers per run: a quick evidence scan, not a systematic review.
- The keyword baseline guesses outcomes from keywords and labels populations crudely. Use Claude mode for real questions, and check the rows used and set aside either way.
- Abstracts are copyrighted by their publishers, so this repository ships fictional records, not cached real ones.

## Data protection

The agent sends search terms and published abstracts to NCBI and, in Claude mode, to Anthropic. Do not put participant-level, register or cohort data into it.

## License and citation

MIT License, see `LICENSE`. GitHub's "Cite this repository" button uses `CITATION.cff`.
