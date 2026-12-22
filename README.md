# UnLegalize ⚖️

UnLegalize is an India-focused legal clause simplifier targeting rental and leave-and-license agreements. Built for the **AI / SLM Fine-Tuning Track**, this platform translates complex Indian legal jargon into plain, accessible English that any tenant can understand without needing a lawyer, while running 100% locally to protect tenant data privacy.

---

## 🏆 Hackathon Track: AI / SLM Fine-Tuning

UnLegalize demonstrates a complete, privacy-first Small Language Model (SLM) engineering lifecycle running fully offline on standard hardware.

### 1. Data Scraping & Quality Control
- **Web Scraping Pipeline**: Collected over 50 public Indian lease and leave-and-license agreements using custom HTML parsing scripts.
- **Cleaning & Isolation**: Stripped boilerplate website layout elements and isolated 113 domain-specific legal clauses.
- **Deduplication & Quality Control**: Constructed a Supervised Fine-Tuning (SFT) dataset combining extracted legal text with 30 handcrafted gold-standard plain-English translations. Heavily deduplicated to prevent model memorization and parrot-learning.

### 2. Fine-Tuning & Model Performance
- **Base Model**: Google Gemma 3 270M IT (`google/gemma-3-270m-it`), selected for its ultra-lightweight parameter footprint under 2GB VRAM.
- **PEFT / LoRA Architecture**: Parameter-Efficient Fine-Tuning using Low-Rank Adaptation (LoRA). Frozen base model weights paired with trainable rank-32 adapters attached to the query, key, value, and output projection layers (`q_proj`, `k_proj`, `v_proj`, `o_proj`).
- **Hyperparameters**: Rank = 32, Alpha = 64, Dropout = 0.03, 5 training epochs with a cosine learning rate scheduler to stabilize convergence on small specialized datasets.
- **Model Storage Footprint**: Generates a 3 Megabyte adapter file (`adapter_model.safetensors`), allowing instant deployment without exceeding file size limits.

### 3. Post-Training Evaluation & Held-Out Benchmark
- **Loss Reduction**: Training loss dropped from an initial **4.27** to a final **1.21** across 5 epochs on `186` SFT rows (`backend/data/training/train_sft.jsonl`, no train/val/test split).
- **Held-Out Evaluation (`n=30` unseen clauses vs. `n=30` training sample, `seed=42`, greedy decoding)**:
  - Using the aligned training prompt and abbreviation-safe post-processing (`train_prompt + new_postproc`, see [EVALUATION.md](EVALUATION.md)), the **LoRA adapter (Config B)** improves **Legal Role Mapping Accuracy** over the base model (**80.0%** vs **73.3%** held-out; **80.0%** vs **53.3%** training) and **Legalese Translation Rate** (**93.3%** held-out; **90.0%** vs **83.3%** training).
  - However, LoRA still introduces **13 ungrounded numbers across 10/30 held-out clauses** (vs 4 across 4/30 for Base). Enabling the **Anti-Hallucination Shield (Config C)** reduces ungrounded numbers to **0** on both held-out and training clauses.
  - Full 2×2 prompt/post-processing ablation, leakage audit (`7/8` near-duplicates in the original 8-clause comparison), and failure cases are documented in [EVALUATION.md](EVALUATION.md) and reproducible via `python benchmark/run_heldout_eval.py`.

| Configuration (`train_prompt + new_postproc`) | Held-Out Role Acc | Train Role Acc | Held-Out Legalese Trans | Train Legalese Trans | Held-Out Ungrounded # | Train Ungrounded # |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Config A: Base (`gemma-3-270m-it`)** | 73.3% | 53.3% | 93.3% | 83.3% | 4 (4 clauses) | 1 (1 clause) |
| **Config B: Base + LoRA (`r=32, alpha=64`)** | **80.0%** | **80.0%** | **93.3%** | **90.0%** | 13 (10 clauses) | 3 (3 clauses) |
| **Config C: LoRA + Anti-Hallucination Shield** | **80.0%** | **80.0%** | **93.3%** | **90.0%** | **0** (0 clauses) | **0** (0 clauses) |

---

## 🏛️ System Architecture & Data Flow

```text
+-----------------------------------------------------------------------+
|                         INPUT SOURCES                                 |
|         (Raw Text Paste / PDF Upload / Image OCR / Web URL)           |
+-----------------------------------┬-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                    PRE-PROCESSING & CLEANING                          |
|    - Legal OCR Typos Repair (e.g., Teant -> Tenant)                   |
|    - HTML & Layout Noise Stripping                                    |
+-----------------------------------┬-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                    CONTEXT WINDOW SPLITTER                            |
|    - Regex-based Clause Boundary Isolation                            |
|      (Supports Digits, Sub-sections, Roman Numerals, Article Headers) |
+-----------------------------------┬-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                 LOCAL MODEL INFERENCE ENGINE                          |
|    - PyTorch Gemma-3-270M + Merged 3MB LoRA Adapter                   |
|    - Deterministic Greedy Decoding (do_sample = False)                |
|    - SHA256 Clause Response Caching                                   |
+-----------------------------------┬-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                ANTI-HALLUCINATION SHIELD                              |
|    - Post-Generation Entity & Number Grounding Verification           |
|    - Negation-Aware Risk Scoring (Handles 'shall NOT forfeit')         |
+-----------------------------------┬-----------------------------------+
                                    |
                                    v
+-----------------------------------------------------------------------+
|                 NEXT.JS 14 USER INTERFACE                             |
|    - Interactive Risk Level Gauges & Plain English Side-by-Side View |
+-----------------------------------------------------------------------+
```

---

## 🛡️ Anti-Hallucination Verification Engine

Small language models (270M parameters) require explicit safeguards to prevent factual hallucinations. UnLegalize implements a multi-layer defense engine:

1. **Greedy Decoding**: Uses deterministic inference (`do_sample = False`) instead of random sampling to prevent creative word generation during translation.
2. **Hardened System Prompts**: Constrains generation with strict negative rules against introducing unmentioned rupee amounts, dates, or penalties.
3. **Post-Generation Grounding Verifier**: Automatically extracts numbers, currency values (INR), and temporal durations from generated summaries and verifies them against source clause text. Hallucinated numbers are caught and sanitized before presentation.
4. **Negation-Aware Risk Classifier**: Analyzes preceding negation terms (`not`, `no`, `never`, `without`) to prevent false-positive risk alerts on protective clauses.
5. **SHA256 Response Caching**: Hashes clause text to deliver instantaneous, deterministic responses for standard legal boilerplate across multiple documents.

---

## 💻 Input Processing Capabilities

- **Copy / Paste Text**: Immediate clause processing bypassing document extraction.
- **Digital PDF Parsing**: Native text layer extraction using multi-page PDF processing.
- **Physical Document OCR**: Offline optical character recognition for photos of physical lease contracts.
- **URL Legal Scraper**: Automated extraction of raw clause text from public website links.

---

## 📊 Reproducing the Benchmark

1. Set `HF_TOKEN` (with access to `google/gemma-3-270m-it`) in `backend/.env` and install backend dependencies (`pip install -r backend/requirements.txt`).
2. Run the 2×2 held-out vs. training evaluation (greedy decoding, `seed=42`):
   ```bash
   python benchmark/run_heldout_eval.py
   ```
3. Inspect [EVALUATION.md](EVALUATION.md), [benchmark/leakage_report.json](benchmark/leakage_report.json), and [benchmark/eval_results_v2.json](benchmark/eval_results_v2.json).

---

## 👥 Team

- Shivam Singh
- Sujeet Jaiswal
- Srajal Tiwari
- Trijal Kumar Anand
