# Keyword baseline on real PubMed records

The deterministic workers were run on a snapshot of 29 real PubMed records, retrieved on 11 December 2026 with three searches for schizophrenia polygenic risk scores in African, East Asian and multi-ancestry samples. The abstracts are not included in this repository because they are copyrighted by their publishers. To reproduce a live run, use `--source live` (see the README).

## What happened

- 14 papers were analyzed (the planner's three queries, at most 8 hits each, merged by PMID). 8 were found by more than one query.
- 7 were excluded by the screening rule, for example a GWAS of anxiety disorders and a study of adolescent depression.
- 7 were judged relevant. 3 of them gave verifiable values (8 rows); 4 became gaps because their abstracts report no performance value the rules could find.
- No row failed verification: the keyword extractor copies sentences directly from the abstract, so its quotes always match.

## Rows the baseline produced, and what a reader should check

| PMID | DOI | Rows | What to check |
|---|---|---|---|
| 31591465 | [10.1038/s41380-019-0517-y](https://doi.org/10.1038/s41380-019-0517-y) | 6 R2 values | The sentence reports Nagelkerke and liability R2 for admixed African and Latino samples. The baseline labels every row "African". |
| 39293130 | [10.1016/j.ajp.2024.104203](https://doi.org/10.1016/j.ajp.2024.104203) | R2 = 0.073 | Korean sample, meta-analysis PRS. The abstract also gives 0.028 (East Asian GWAS) and 0.037 (European GWAS); the baseline misses both. |
| 37944474 | [10.1016/j.ajp.2023.103826](https://doi.org/10.1016/j.ajp.2023.103826) | R2 = 0.029 | East Asian sample. This value is for distinguishing treatment-resistant from other patients, not cases from controls. |

## What this shows

Verification proved that every number is in its abstract. It did not show that each number answers the question: the third row measures a different outcome, and the first row mixes two populations. This is why every row now records an outcome and two labels, and why a question-fit rule decides which rows reach the brief.

## With the question-fit rule

The same baseline run, with the rule added: 8 rows verified, 7 used and 1 set aside. The treatment-resistance row (PMID 37944474) is set aside because its sentence names treatment resistance. The admixed African and Latino rows are still all labelled "African": that is a limit of keyword matching, not of the rule.

## A live run with Claude

A live run on PubMed with Claude Haiku 4.5 (same question, run before the rule existed) verified 19 rows from 6 relevant papers and rejected 1 value that was not in its quote. Applying the rule's two keyword guards to those 19 rows, even assuming the model had labelled every row as fitting, leaves 9 rows used and sets aside 10: the European-sample rows from a first-episode psychosis study and a treatment-resistance study ([DOI](https://doi.org/10.1001/jamapsychiatry.2021.3799)), and six rows about OCD in Korean samples ([DOI](https://doi.org/10.1038/s41398-026-04395-7)). This case is a test in `tests/test_agent.py`. In a new live run, the model's own labels apply as well, so the split may differ.

Source: PubMed (records retrieved through NCBI). DOIs link to the original articles.
