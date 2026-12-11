"""Run the PubMed evidence agent from the terminal.

Offline, on fictional records:
    python run_agent.py

Live PubMed, with Claude:
    export ANTHROPIC_API_KEY=...        # never commit this
    python run_agent.py --source live --email you@example.org --mode claude

Resume a run that is waiting for approval:
    python run_agent.py --thread run-1a2b3c4d
"""

import argparse
import textwrap
import uuid

from pubmed_agent import (QUESTION, approve, hash_matches, make_pubmed, pending_approval, report, run,
                          start_service)


def show_table(rows: list, title: str):
    print(f"\n{title} ({len(rows)})")
    for r in rows:
        print(f"  PMID {r['pmid']} | {r['population']} | {r['metric']} = {r['value']} | {r['outcome']}")
        if "reason" in r:
            print(f"    reason: {r['reason']}")
        print(textwrap.indent(textwrap.fill(f'"{r["quote"]}"', 100), "    "))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question", nargs="?", default=QUESTION)
    parser.add_argument("--source", default="cached", choices=["cached", "live"])
    parser.add_argument("--email", help="contact email for NCBI (required with --source live)")
    parser.add_argument("--mode", default="auto", choices=["auto", "deterministic", "claude"])
    parser.add_argument("--thread", help="thread ID; reuse it to resume a paused run")
    parser.add_argument("--workdir", default=".runs")
    parser.add_argument("--outdir", default="exports")
    args = parser.parse_args()

    pubmed = make_pubmed(args.source, email=args.email)
    graph, info = start_service(args.workdir, mode=args.mode, pubmed=pubmed, outdir=args.outdir)
    print(f"Workers: {info['workers']} | PubMed: {info['pubmed']} | Checkpoints: {info['checkpointer']}")

    thread_id = args.thread or f"run-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    if graph.get_state(config).values:
        print(f"Resuming thread {thread_id}")
    else:
        print(f"Starting thread {thread_id}\nQuestion: {args.question}")
        run(graph, thread_id, args.question)

    pending = pending_approval(graph, config)
    if pending:
        show_table(pending["table"], "Rows used in the brief")
        show_table(pending["off_question"], "Set aside: verified, but not about schizophrenia cases vs controls "
                                            "in a non-European sample")
        show_table(pending["rejected"], "Rejected: failed verification")
        print("\n" + pending["brief"] + "\n")
        print(f"Output hash for this run: {pending['output_hash']}")
        answer = input("Check the rows used and the rows set aside. To approve and export, type this "
                       "run's hash (the full hash or at least its first 8 characters). Press Enter "
                       "without typing to leave the run paused: ")
        if not answer.strip():
            print(f"Still paused. Resume later with: python run_agent.py --thread {thread_id}")
            return
        approve(graph, config, pending["output_hash"], approved=hash_matches(answer, pending["output_hash"]))

    values = graph.get_state(config).values
    print("\nTrace:")
    for line in values.get("trace", []):
        print(f"  {line}")
    print("\nReport:", report(values))


if __name__ == "__main__":
    main()
