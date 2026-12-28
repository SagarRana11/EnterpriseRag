# Retail banking check, 2026-12-28

Command: `scripts/rag-e2e-check.py` on the 12 documents of `docs/retail-banking-real/`. Local models only: `qwen3-embedding:0.6b` for search, no reranker. Langfuse session `rag-e2e-20261228-145939`. Overall result: FAIL (one document lost its text, recall@8 is below 0.80, three questions have no evidence in the index).

## Parsing and chunking

Limits: 90% of the distinct words of the original in the parsed text, 99% of the parsed words in chunks, no chunk over 512 tokens.

| Document | Words kept by parsing | Chunks | Result |
|---|---|---|---|
| AU regional banking paper (docx) | 99.5% | 25 | pass |
| CSB deposit policy | 99.1% | 97 | pass |
| Chase fees | 98.2% | 82 | pass |
| Chase account agreement | 98.0% | 153 | pass |
| FCA complaints (xlsx) | 99.6% | 226 | pass |
| FCA priorities | 98.7% | 33 | pass |
| HDFC deposit policy | 99.7% | 51 | pass |
| RBI KYC direction (html) | 4.0% | 1 | fail, TD-0085 |
| SBI account opening form | 98.8% | 40 | pass |
| UCO deceased claim policy | 96.3% | 182 | pass |
| Union Bank death claim policy, 32 scanned pages, all read | 99.3% | 112 | pass |
| Union Bank deposit policy | 95.9% | 173 | pass |

No chunk is over the limit. The word share does not see a word that is lost in one place and kept in another.

## Retrieval, 42 questions with an answer

| Type | Questions | recall@1 | recall@3 | recall@8 | MRR |
|---|---|---|---|---|---|
| confusable | 5 | 0.40 | 0.60 | 0.80 | 0.55 |
| exact_id | 3 | 0.33 | 0.67 | 0.67 | 0.44 |
| fact | 16 | 0.50 | 0.69 | 0.75 | 0.60 |
| multi_hop | 3 | 0.17 | 0.33 | 0.50 | 0.44 |
| ocr | 2 | 0.00 | 0.00 | 0.50 | 0.10 |
| paraphrase | 6 | 0.67 | 0.67 | 0.67 | 0.67 |
| table | 7 | 0.57 | 0.71 | 0.71 | 0.64 |
| all | 42 | 0.46 | 0.62 | 0.70 | 0.56 |

Looked at more closely (rank of the evidence among 100 candidates, before MMR):

- RB010, RB012, RB013: the evidence is not in the index (TD-0059, TD-0085).
- RB023 (ranks 14 and 12), RB021 (21), RB028 (46), RB009 (90): found, but too low. The spreadsheet questions get the wrong sheet first. A reranker sees 20 candidates by default, so it could help RB023 only.
- RB032: not among the 100.
- RB024: counted as a miss, but the first hit, section 27 of the deposit policy, says the same thing in other words.
- Turning MMR off changes nothing (0.702).

Six questions have no answer in the documents; retrieval cannot score them. The agent's answers were not run.

## Second run, 2026-12-28 evening, after D-0188

RBI KYC, the Chase account agreement and the FCA spreadsheet were uploaded again after the HTML and privacy filter fixes. Same questions, same search settings (20 candidates, prefetch 50), local models, no reranker. Langfuse session `rag-e2e-20261228-200300`. Overall result: still FAIL, recall@8 is just below 0.80.

| | First run | Second run |
|---|---|---|
| Documents that pass parsing | 11 of 12 | 12 of 12 |
| RBI KYC, words kept | 4.0% | 97.6% |
| Questions without evidence in the index | 3 | 0 |
| recall@1 | 0.46 | 0.51 |
| recall@3 | 0.62 | 0.68 |
| recall@8 | 0.70 | 0.79 |
| MRR | 0.56 | 0.63 |

- Now found: RB010, RB012, RB013, and half of RB023. No question got worse at recall@8.
- 100 candidates and prefetch 100 give the same recall@8 (0.79): without a reranker, more candidates do not move the evidence into the first 8.
- The FCA spreadsheet has no LLM context now (D-0189): indexed in 120 s instead of 3603 s, and none of its questions got worse.
- Not fully found: RB009, RB021, RB023, RB024 (strict evidence, see above), RB028, RB032, RB036, RB037, RB040, RB042.
