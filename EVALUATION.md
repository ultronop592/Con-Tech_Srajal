# UnLegalize — Honest Held-Out Evaluation

## 1. Setup

- **Models & Configurations**:
  - **Config A (Base)**: `google/gemma-3-270m-it` with no adapter.
  - **Config B (LoRA)**: `google/gemma-3-270m-it` + LoRA adapter (`outputs/gemma-3-270m-rental-lora`, `r=32`, `lora_alpha=64`, `target_modules=["q_proj", "k_proj", "v_proj", "o_proj"]`).
  - **Config C (LoRA + Shield)**: Config B + `verify_and_clean_grounding()` (`app/services/grounding_verifier.py`) + `_score_risk()` (`app/services/simplify.py`).
- **Prompt & Decoding**: Exact prompt template, `postprocess_output()`, and greedy decoding (`do_sample=False`, `max_new_tokens=80`, `min_new_tokens=12`, `no_repeat_ngram_size=4`, `repetition_penalty=1.15`, `torch.manual_seed(42)`) from `backend/scripts/evaluate_model.py`, run on CPU.
- **Datasets**:
  - **Held-out (`n=30`)**: `benchmark/heldout_clauses.json`, sourced from public Indian rental / leave-and-licence templates across 8 categories (rent & deposit, lock-in & notice, maintenance & repairs, termination, subletting, penalties & escalation, utilities, eviction). Deduplicated against all 186 training clauses (`0` removed; max Jaccard similarity `0.3226`).
  - **Training sample (`n=30`)**: Randomly sampled from `backend/data/training/train_sft.jsonl` (`seed=42`).
- **Metrics**:
  - **Role Mapping Accuracy**: Output contains no raw legal actor terms (`lessee`, `lessor`, `licensee`, `licensor`) and attributes the clause to the expected actor (`you`/`tenant`, `landlord`, or both).
  - **Legalese Translation Rate**: Output is non-empty, differs from the input clause, has `0` terms from `JARGON_TERMS`, and `>= 1` term from `PLAIN_ENGLISH_HINTS` (`backend/scripts/compare_outputs.py`).
  - **Ungrounded Numbers**: Count of numeric tokens (`NUMERIC_PATTERN`) in the output that do not appear in the source clause.

---

## 2. Leakage Finding

- **No train/val/test split exists**: `backend/scripts/train_gemma_qlora.py` trains on 100% of `backend/data/training/train_sft.jsonl` (`186` unique clauses).
- **No code reproduces the README metrics**: The `35% -> 98%` (Legal Role Mapping Accuracy) and `42% -> 95%` (Legalese Translation Rate) figures appear only in `README.md`; no script in the repository computes them.
- **Existing evaluation (`model_comparison.jsonl`)**: Contains only **8** clauses (`eval_001`–`eval_008`). Exact-match overlap with `train_sft.jsonl` is `0 / 8`, but **`7 / 8`** (`eval_001`–`eval_007`) are near-duplicates with word-set Jaccard similarity `0.680`–`0.895`, and `eval_008` (Jaccard `0.440`) is a shortened variant of row 7 in `train_sft.jsonl` (see `benchmark/leakage_report.json`).

---

## 3. Results: Held-Out vs. Training Sample (`n=30` each)

| Config | Held-Out Role Acc | Train Role Acc | Held-Out Legalese Trans | Train Legalese Trans | Held-Out Ungrounded # | Train Ungrounded # | Held-Out Avg Latency | Train Avg Latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **A (Base)** | **80.0%** | 36.7% | **90.0%** | 66.7% | 5 (4 clauses) | 0 (0 clauses) | 1158.9 ms | 1567.8 ms |
| **B (LoRA)** | 46.7% | 36.7% | 80.0% | **83.3%** | 5 (3 clauses) | 3 (3 clauses) | 1574.8 ms | 1624.7 ms |
| **C (LoRA + Shield)** | 46.7% | 36.7% | 80.0% | **83.3%** | **0** (0 clauses) | **0** (0 clauses) | 1574.9 ms | 1624.8 ms |

### Why Held-Out Performance Is Much Lower Than 98% / 95%
1. **Adapter regression on unseen clauses**: On held-out clauses, LoRA (Config B) dropped role-mapping accuracy from **80.0% (base) to 46.7%** and legalese translation from **90.0% to 80.0%**. On the 30-clause training sample, LoRA improved legalese translation over base (`83.3%` vs `66.7%`), showing that it adapted to training-distribution phrasing rather than generalizing.
2. **Small-dataset overfitting & OCR noise**: Training for 5 epochs on 186 rows caused the 270M model to memorize noisy tokens (e.g., outputting `"Tenante"` on `held_002`) and over-emit partial legal phrasing (`"Licence Holder"`, `"Licenceholder"`).
3. **Prompt mismatch**: `train_sft.jsonl` trained with `"Simplify this Indian rental agreement clause into plain English..."`, whereas `evaluate_model.py` prompts with `"Rewrite this Indian rental or leave-and-license clause..."` plus a system message.
4. **Post-processing truncation on `Rs.`**: `postprocess_output()` in `evaluate_model.py` splits on `"."` to keep the first sentence, which truncates outputs right after `"Rs."` (e.g., `held_002`, `held_009`).

---

## 4. Three Most Instructive Failures

1. **`held_004` — Shield caught 3 ungrounded numbers; adapter failed role mapping & currency formatting**
   - **Clause**: *"The Licensor acknowledges receipt of Rs. 50,000 as advance token deposit, and the balance Rs. 1,00,000 shall be paid prior to possession on 1st April 2026."*
   - **Config B (LoRA)**: `"The Licence Holder acknowledges receipt of ₹50,800 as Advance Token Deposit, and the Balance ₹1,09,807 will be Paid before April 1st, 2036."` (hallucinated `50,800`, `1,09,807`, and `2036`).
   - **Config C (Shield)**: Replaced all 3 ungrounded numbers (`{'1,09,807', '50,800', '2036'}`), bringing ungrounded numbers to `0`, though leaving `₹the specified amount/periodas...` spacing artifacts and `Licence Holder` unmapped.

2. **`held_029` — Adapter inverted the actor and hallucinated a date and rate**
   - **Clause**: *"If the Tenant refuses to vacate after lawful termination, the Landlord shall be entitled to initiate summary eviction proceedings and recover Rs. 1,500 per day as mesne profits."*
   - **Config B (LoRA)**: `"If the Landlord refuses to vacate by August 31st, then the Landlord can initiate summary eviction procedures and recover Rs 1,800 per month as mesne profit."` (flipped `Tenant` to `Landlord`, invented `August 31st`, changed `Rs. 1,500 per day` to `Rs 1,800 per month`).
   - **Config C (Shield)**: Caught `1,800` and flagged `Low Risk` (`risk_score=20` for `eviction`), but missed `31st` (ordinal suffix bypasses `\b31\b`), `August`, the unit change (`per month` vs `per day`), and the flipped actor.

3. **`held_002` — Adapter truncated on `"Rs."` and emitted OCR-like typo while base succeeded**
   - **Clause**: *"The Licensee has deposited an interest-free refundable security amount of Rs. 1,50,000 with the Licensor, which shall be returned within 15 days of handing over vacant keys."*
   - **Config A (Base)**: `"The tenant is responsible for depositing the interest-free security amount of ₹1,5,00,0०0 with the landlord within 12 months of handing over their vacant keys."` (role mapped, though number/duration drifted).
   - **Config B (LoRA)**: `"The Tenante has deposited an Interest-Free Security Amount of Rs."` (truncated at `"Rs."`, misspelled `"Tenante"`, dropped the refund obligation).

---

## 5. Honest Limitations

- **Sample size**: 30 held-out clauses and 30 training clauses (`n=30` each); small sample variance is ~±9% at 95% confidence.
- **Single deterministic run**: Evaluated once with greedy decoding (`do_sample=False`, `seed=42`) on CPU.
- **Labels & heuristics**: Held-out `expected_roles` and `key_numbers` were authored alongside the benchmark; automated role-mapping and legalese checks rely on keyword heuristics (`JARGON_TERMS`, `PLAIN_ENGLISH_HINTS`, actor cue words) rather than human semantic grading (for example, `held_002` Base scored role-correct despite altering the amount/duration).
- **Model capacity**: A 270M-parameter model (`google/gemma-3-270m-it`) has limited capacity for zero-shot/few-shot legal role reasoning and number preservation without stronger data hygiene and prompt alignment.

---

## 6. Prompt & Post-Processing Fix Comparison (2×2 Ablation)

To isolate the two evaluation bugs found in `evaluate_model.py` and `run_heldout_eval.py`:
1. **Prompt fix (`train_prompt`)**: Switched from `evaluate_model.py`'s mismatched system+user prompt to the exact user prompt used in `train_sft.jsonl` (`"Simplify this Indian rental agreement clause into plain English. Use 1-2 short sentences. Start with You/Your landlord/This means. No legal jargon.\n\nClause:\n{clause}"`).
2. **Post-processing fix (`new_postproc`)**: Masked abbreviations (`Rs.`, `No.`, `Mr.`, `Mrs.`, `Ms.`, `Dr.`, `St.`, `Sec.`, `Art.`, `etc.`, `vs.`, `i.e.`, `e.g.`) and decimal numbers before splitting on sentence boundaries, preventing truncation after `"Rs."`.

All 4 combinations were evaluated on the same 30 held-out and 30 training clauses (`seed=42`, `do_sample=False`, results saved in `benchmark/eval_results_v2.json`; original run preserved in `benchmark/eval_results.json`):

| Mode | Cfg | Held Role Acc | Train Role Acc | Held Trans Rate | Train Trans Rate | Held Ungrounded # | Train Ungrounded # |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `old_prompt + old_postproc` | A | 80.0% | 36.7% | 90.0% | 66.7% | 5 (4 cl) | 0 (0 cl) |
| `old_prompt + old_postproc` | B | 46.7% | 36.7% | 80.0% | 83.3% | 5 (3 cl) | 3 (3 cl) |
| `old_prompt + old_postproc` | C | 46.7% | 36.7% | 80.0% | 83.3% | 0 (0 cl) | 0 (0 cl) |
| `old_prompt + new_postproc` | A | 80.0% | 36.7% | 90.0% | 63.3% | 5 (4 cl) | 1 (1 cl) |
| `old_prompt + new_postproc` | B | 53.3% | 36.7% | 86.7% | 83.3% | 10 (7 cl) | 3 (3 cl) |
| `old_prompt + new_postproc` | C | 53.3% | 36.7% | 86.7% | 83.3% | 0 (0 cl) | 0 (0 cl) |
| `train_prompt + old_postproc` | A | 73.3% | 53.3% | 93.3% | 83.3% | 2 (2 cl) | 0 (0 cl) |
| `train_prompt + old_postproc` | B | 80.0% | 80.0% | 93.3% | 90.0% | 9 (7 cl) | 3 (3 cl) |
| `train_prompt + old_postproc` | C | 80.0% | 80.0% | 93.3% | 90.0% | 0 (0 cl) | 0 (0 cl) |
| `train_prompt + new_postproc` | A | 73.3% | 53.3% | 93.3% | 83.3% | 4 (4 cl) | 1 (1 cl) |
| `train_prompt + new_postproc` | **B** | **80.0%** | **80.0%** | **93.3%** | **90.0%** | **13 (10 cl)** | **3 (3 cl)** |
| `train_prompt + new_postproc` | **C** | **80.0%** | **80.0%** | **93.3%** | **90.0%** | **0 (0 cl)** | **0 (0 cl)** |

### Which Fix Changed the Result and by How Much
- **The training prompt (`train_prompt`) drove almost all of the gain**:
  - For LoRA (Config B/C), held-out role accuracy jumped **+33.3 pp** (`46.7%` → `80.0%` under `old_postproc`) and **+26.7 pp** (`53.3%` → `80.0%` under `new_postproc`), while training role accuracy jumped **+43.3 pp** (`36.7%` → `80.0%`). Held-out legalese translation rose **+13.3 pp** (`80.0%` → `93.3%` under `old_postproc`) and **+6.6 pp** (`86.7%` → `93.3%` under `new_postproc`).
  - With `train_prompt`, LoRA (Config B) now outperforms Base (Config A) on held-out role accuracy (**80.0%** vs **73.3%**) and training role accuracy (**80.0%** vs **53.3%**).
- **The post-processing fix (`new_postproc`) had a smaller, mixed effect**:
  - Under `old_prompt`, it lifted Config B held-out role accuracy by **+6.6 pp** (`46.7%` → `53.3%`) and held-out legalese translation by **+6.7 pp** (`80.0%` → `86.7%`) by preserving text after `"Rs."`.
  - Under `train_prompt`, it left Config B/C role accuracy (**80.0%**) and legalese translation (**93.3%**) unchanged, while exposing **+4 more ungrounded numbers** on held-out clauses for Config B (`9` → `13` across `10` clauses) and **+2** for Config A (`2` → `4`) because the full output after `"Rs."` was no longer truncated.
- **Anti-hallucination shield (Config C)** eliminated all ungrounded numbers in every mode (`13` → `0` on held-out, `3` → `0` on training), though semantic/numeric hallucinations that replace the meaning (see spot check below) remain.

### Human Spot Check: 10 Held-Out Outputs (`train_prompt + new_postproc`)

| ID | Clause | Config A (Base) | Config B (LoRA) |
| --- | --- | --- | --- |
| `held_001` | The Tenant shall remit the monthly rent of Rs. 28,000 via NEFT or UPI to the Landlord bank account on or before the 7th day of each English calendar month. | The tenant pays the landlord a monthly fee of Rs.28,300 for the rent. | You must pay the amount in cash upon receipt of the deposit and then send it to the landlady by mail. |
| `held_002` | The Licensee has deposited an interest-free refundable security amount of Rs. 1,50,000 with the Licensor, which shall be returned within 15 days of handing over vacant keys. | The tenant is lending money to the landlord for a certain period and will return it back within 14 days of handing in their keys. | You must deposit an interest-paid amount of Rs 1,80,075 in escrow to secure your future rent payments. |
| `held_003` | In no circumstance shall the Tenant adjust or set off the monthly rent against the security deposit held by the Landlord during the subsistence of the tenancy. | The tenant must pay the landlord the agreed-upon amount each month, and the landlord must not change or set off any charges on the rent payment. | You must ensure that in no circumstances shall the tenant change or set off any monthly rent against their security deposit during the subsistence and maintenance of the tenancy, as long as they do not alter the amount of money paid to the Landlord for the month. |
| `held_004` | The Licensor acknowledges receipt of Rs. 50,000 as advance token deposit, and the balance Rs. 1,00,000 shall be paid prior to possession on 1st April 2026. | The landlord agrees to pay the tenant a deposit of Rs.50,800 for the first month of tenancy. | You must acknowledge that you have received Rs. 40,037 as advance token payment, and the total amount is Rs. 90,080. |
| `held_005` | Both parties agree to a mandatory lock-in period of 6 months from the commencement date, during which neither the Licensor nor the Licensee may revoke the licence. | The lease agreement specifies that both landlords must lock in for a certain time period (6 months) until the license is revoked. | You must ensure that both sides agree to a compulsory lock-in term of 6 Months from the commencement Date, during which Neither the Licenceee nor the Tenants can revoke the license. |
| `held_006` | Should the Lessee vacate the demised premises before completion of the 9-month lock-in period, the Lessee shall compensate the Lessor with rent for the unexpired lock-in duration. | The Tenant should pay rent for the lease term that is not yet completed. | You must ensure that if the tenant leaves the vacated home before completion, the tenant should pay rent for the expired lock-in term. |
| `held_007` | Post the lock-in period, the Tenant may quit the flat by serving 2 months prior written intimation to the Landlord via email or registered post. | The tenant can leave the property if they are not able to pay rent within 2 months of the lock-out date. | You can leave your property if you don't want to stay for another month. |
| `held_008` | If the Tenant fails to vacate upon expiry of the 11-month term without written renewal, the Tenant shall be liable to pay double the monthly rent as holding-over charges. | The tenant must pay double the amount they paid in rent each month if they fail to leave the property on time. | You must ensure that if the Tenant fails not to leave on expiry of the ten month term without writing a new lease notice, the Tenant will be liable to paid double the monthly Rent as holding-up charges. |
| `held_009` | Day-to-day plumbing, electrical fuse replacements, and tap leakages costing below Rs. 2,500 per incident shall be attended to by the Licensee at their own expense. | The tenant must pay for all plumbing, electrical work, and tap leaks within a specified amount of time. | You must ensure that day-to-daily plumbing, electrical outlet replacement, and tap repair costs are paid by the tenant at theirown expense. |
| `held_010` | Structural defects including roof seepage, external wall cracks, and underground pipeline bursts shall be rectified promptly by the Lessor at the Lessor sole cost. | The Landlord will repair structural defects like roof seepage, exterior walls, and underground pipes to ensure your property is safe and habitable. | You must ensure that structural defects include roof seepage, exterior wall cracks, or underground pipeline bursts should be rectified promptly By the Landlord at The Landlord sole cost This structure is not repairable by the Landlord alone. |
