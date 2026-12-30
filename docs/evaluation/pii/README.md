# Whose data is it: accuracy of the context labels

`labelled.txt` holds 50 invented texts with 80 marked values and the right label for each. Several texts give no hint on purpose; their right label is `unknown`. All names and numbers are made up.

Run it again after changing the model, the rules or the prompt, from `backend/`:

```bash
.venv/bin/python ../scripts/pii-label-check.py --model qwen2.5:7b-instruct
.venv/bin/python ../scripts/pii-label-check.py --rules-only
```

It talks only to the local Ollama. "Weaker" counts values that would stay readable because of a wrong label, under a policy that keeps every type for employees, business contacts, public figures and sample data. NFR-PII-05 allows at most 2% before `PII_LLM_TRUSTED` may be turned on.

## Results of 2026-12-30, `PII_LABEL_MIN_CONFIDENCE=0.7`

| Run | Decided | Right | Weaker | Allowed to be trusted |
|---|---|---|---|---|
| Rules only | 20 of 80 | 17 | 0 (0%) | yes, always used |
| Rules and `qwen2.5:7b-instruct` | 66 of 80 | 54 | 6 (7.5%) | **no**, keep `PII_LLM_TRUSTED=false` |

- All six wrong ones have the same form: the text says nothing about the person and the model answers `employee` with confidence 0.9. A higher threshold does not help: at 0.95 almost nothing is decided.
- One question timed out at 60 s; its value stays uncertain, as designed.
- The set is small and invented. It can show that a model is not good enough; it cannot prove that one is safe on real documents.
- A cloud model was not measured.

## Speed and memory (AC-PII-24)
Measured 2026-12-30 on the owner's machine, which was short of memory at the time, on throwaway stores.

| Requirement | Limit | Measured |
|---|---|---|
| NFR-PII-01: HR-REG-010 (116,000 cells) from the ingest job to its review, with malware scan, parsing, the name model and encryption | 900 s | 253 s, 9,600 detections |
| NFR-PII-02: a page of that review, 20 pages of 10 parts | 2 s at p95 | 0.02 s at p95, 0.10 s at most |
| The first page in a process that does not hold the review yet | counted in NFR-PII-02 | 1.8 s once; 1.3 to 2.5 s for a generated sheet with 34,800 detections |
| NFR-PII-03: time the check of approved values adds to a chat turn | 300 ms | 6 ms at p95 |
| NFR-PII-06: extra memory to encrypt and decrypt 50 MB | 16 MB | met: peak 31.1 MiB with encryption, 33.2 MiB without |
