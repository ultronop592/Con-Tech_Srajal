# Benchmark & Leakage Audit

- `heldout_clauses.json`: 30 Indian rental and leave-and-licence clauses from public templates across 8 categories (`max_train_jaccard <= 0.3226` against `backend/data/training/train_sft.jsonl`).
- `leakage_report.json`: Overlap audit between `backend/data/training/train_sft.jsonl` (`186` rows) and `backend/outputs/reports/model_comparison.jsonl` (`8` rows, `7/8` near-duplicates with Jaccard >= 0.6).
- `run_heldout_eval.py`: Evaluates Config A (base), Config B (LoRA), and Config C (LoRA + grounding shield + risk classifier) across all 4 prompt × post-processing combinations on the 30 held-out clauses and 30 sampled training clauses (`seed=42`, `do_sample=False`).
- `eval_results.json`: Initial evaluation output (`old_prompt + old_postproc`).
- `eval_results_v2.json`: Full 2×2 ablation output (`old_prompt` vs `train_prompt` × `old_postproc` vs `new_postproc`).

Run:

```bash
python benchmark/run_heldout_eval.py
```
