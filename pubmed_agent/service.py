"""Helpers to start the service, run a question, approve, and report."""

import os
import sqlite3

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .graph import build_graph
from .pubmed import CachedPubMed, LivePubMed
from .workers import DeterministicWorkers

try:
    from langgraph.checkpoint.sqlite import SqliteSaver
except ImportError:  # pip install langgraph-checkpoint-sqlite
    SqliteSaver = None

_process_memory_saver = InMemorySaver()
QUESTION = "How well do schizophrenia polygenic risk scores perform in non-European ancestry samples?"


def make_workers(mode: str, model=None):
    """mode: 'deterministic', 'claude', or 'auto' (Claude if ANTHROPIC_API_KEY is set)."""
    if mode == "auto":
        mode = "claude" if os.environ.get("ANTHROPIC_API_KEY") else "deterministic"
    if mode == "deterministic":
        return DeterministicWorkers()
    if mode == "claude":
        from .claude_workers import ClaudeWorkers
        return ClaudeWorkers(model=model)
    raise ValueError(f"Unknown mode: {mode!r}")


def make_pubmed(source: str = "cached", email: str | None = None, api_key: str | None = None):
    """source: 'cached' (fictional records, offline) or 'live' (NCBI E-utilities)."""
    if source == "cached":
        return CachedPubMed()
    if source == "live":
        return LivePubMed(email=email or os.environ.get("NCBI_EMAIL", ""),
                          api_key=api_key or os.environ.get("NCBI_API_KEY"))
    raise ValueError(f"Unknown source: {source!r}")


def open_checkpointer(workdir: str):
    if SqliteSaver is None:
        return _process_memory_saver, "in-memory (lost on restart)"
    connection = sqlite3.connect(os.path.join(workdir, "checkpoints.db"), check_same_thread=False)
    return SqliteSaver(connection), "SQLite file"


def start_service(workdir: str, mode: str = "auto", pubmed=None, model=None, outdir: str | None = None):
    """Open everything from disk. Calling it again simulates a restart."""
    os.makedirs(workdir, exist_ok=True)
    workers = make_workers(mode, model=model)
    pubmed = pubmed or make_pubmed("cached")
    checkpointer, kind = open_checkpointer(workdir)
    graph = build_graph(workers, pubmed, checkpointer, outdir or os.path.join(workdir, "exports"))
    return graph, {"workers": workers.name, "pubmed": pubmed.name, "checkpointer": kind}


def run(graph, thread_id: str, question: str = QUESTION, scenario: dict | None = None):
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke({"question": question, "scenario": scenario or {}, "found": {}, "analyses": {},
                  "costs": [], "trace": []}, config)
    return config


def pending_approval(graph, config):
    state = graph.get_state(config)
    if state.next != ("approval",):
        return None
    return state.tasks[0].interrupts[0].value


def hash_matches(typed: str, output_hash: str) -> bool:
    """True if the person typed this run's hash, in full or its first 8 or more characters."""
    typed = typed.strip().lower()
    return len(typed) >= 8 and output_hash.startswith(typed)


def approve(graph, config, output_hash: str, approved: bool = True):
    return graph.invoke(Command(resume={"approved": approved, "output_hash": output_hash}), config)


def report(values: dict) -> dict:
    costs = values.get("costs", [])
    analyses = values.get("analyses", {})
    return {
        "status": values.get("status"),
        "error": values.get("error", ""),
        "papers": len(values.get("papers", {})),
        "relevant": sum(1 for a in analyses.values() if a["status"] == "ok" and a["relevant"]),
        "rows_used": len(values.get("table", [])),
        "rows_set_aside": len(values.get("off_question", [])),
        "rows_rejected": len(values.get("rejected", [])),
        "gaps": len(values.get("gaps", [])),
        "brief_version": values.get("brief_version", 0),
        "model_calls": sum(c["calls"] for c in costs),
        "input_tokens": sum(c["input_tokens"] for c in costs),
        "output_tokens": sum(c["output_tokens"] for c in costs),
        "receipt": values.get("receipt"),
    }
