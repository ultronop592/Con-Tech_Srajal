from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

import torch
from dotenv import load_dotenv
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.services.grounding_verifier import NUMERIC_PATTERN, verify_and_clean_grounding
from app.services.simplify import _score_risk
from scripts.compare_outputs import jargon_count, plain_hint_count
from scripts.evaluate_model import build_messages, build_train_messages, postprocess_output

TRAIN_SFT_PATH = BACKEND_DIR / "data" / "training" / "train_sft.jsonl"
HELDOUT_PATH = ROOT_DIR / "benchmark" / "heldout_clauses.json"
ADAPTER_DIR = BACKEND_DIR / "outputs" / "gemma-3-270m-rental-lora"
PREVIOUS_RESULTS_PATH = ROOT_DIR / "benchmark" / "eval_results.json"
RESULTS_PATH = ROOT_DIR / "benchmark" / "eval_results_v2.json"
ENV_PATH = BACKEND_DIR / ".env"

RAW_LEGAL_ROLES = {"lessee", "lessor", "licensee", "licensor"}
TENANT_CUES = {"you", "your", "tenant"}
LANDLORD_CUES = {"landlord", "owner"}


def postprocess_legacy(text: str, clause: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    split_parts = cleaned.replace("!", ".").replace("?", ".").split(".")
    sentence = split_parts[0].strip() if split_parts else cleaned
    replacements = [
        ("lessee", "tenant"),
        ("lessor", "landlord"),
        ("licensee", "tenant"),
        ("licensor", "landlord"),
        ("premises", "home"),
    ]
    sentence_out = sentence
    for old, new in replacements:
        sentence_out = sentence_out.replace(old, new).replace(old.title(), new.title())
    if sentence_out.lower() == clause.lower() or len(sentence_out.split()) < 5:
        sentence_out = (
            "You should follow this rental clause carefully because it sets "
            "your rights and responsibilities with your landlord"
        )
    if sentence_out and sentence_out[-1] not in ".!?":
        sentence_out += "."
    return sentence_out


def load_training_sample(n: int = 30, seed: int = 42) -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in TRAIN_SFT_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    clauses: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        user_msg = str(row["messages"][0]["content"])
        assistant_msg = str(row["messages"][1]["content"])
        clause = user_msg.split("Clause:\n", 1)[1].strip() if "Clause:\n" in user_msg else user_msg.strip()
        lowered_ref = assistant_msg.lower()
        tokens = re.findall(r"[a-z]+", lowered_ref)
        has_tenant = any(w in tokens for w in ("you", "your", "tenant"))
        has_landlord = "landlord" in tokens
        if has_tenant and has_landlord:
            actor = "both"
        elif has_landlord and not has_tenant:
            actor = "landlord"
        else:
            actor = "tenant"
        clauses.append(
            {
                "id": f"train_{idx:03d}",
                "clause_text": clause,
                "expected_roles": {"primary_actor": actor, "summary": assistant_msg},
                "key_numbers": NUMERIC_PATTERN.findall(clause),
            }
        )
    rng = random.Random(seed)
    return rng.sample(clauses, min(n, len(clauses)))


def infer_role_correct(output: str, expected_actor: str) -> bool:
    tokens = set(re.findall(r"[a-z]+", output.lower()))
    if tokens & RAW_LEGAL_ROLES:
        return False
    has_tenant = bool(tokens & TENANT_CUES)
    has_landlord = bool(tokens & LANDLORD_CUES)
    if expected_actor == "tenant":
        return has_tenant
    if expected_actor == "landlord":
        return has_landlord
    return has_tenant and has_landlord


def infer_legalese_translated(output: str, clause: str) -> bool:
    if not output.strip():
        return False
    if output.strip().lower() == clause.strip().lower():
        return False
    return jargon_count(output) == 0 and plain_hint_count(output) >= 1


def count_ungrounded_numbers(clause: str, output: str) -> int:
    src = set(NUMERIC_PATTERN.findall(clause.lower()))
    tgt = set(NUMERIC_PATTERN.findall(output.lower()))
    return len(tgt - src)


def run_generate_raw(
    model: AutoModelForCausalLM,
    tokenizer: AutoTokenizer,
    clause: str,
    message_builder: Callable[[str], list[dict[str, str]]],
) -> tuple[str, float]:
    torch.manual_seed(42)
    inputs = tokenizer.apply_chat_template(
        message_builder(clause),
        tokenize=True,
        add_generation_prompt=True,
        return_tensors="pt",
    )
    if isinstance(inputs, torch.Tensor):
        inputs = {"input_ids": inputs, "attention_mask": torch.ones_like(inputs)}
    inputs = {k: v.to(model.device) for k, v in inputs.items()}

    t0 = time.perf_counter()
    with torch.no_grad():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=80,
            min_new_tokens=12,
            do_sample=False,
            no_repeat_ngram_size=4,
            repetition_penalty=1.15,
            pad_token_id=tokenizer.eos_token_id,
        )
    latency_ms = (time.perf_counter() - t0) * 1000.0
    generated_ids = output_ids[0][inputs["input_ids"].shape[1]:]
    raw_text = tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
    return raw_text, latency_ms


def score_raw_outputs(
    clauses: list[dict[str, Any]],
    raw_records: dict[str, list[dict[str, Any]]],
    postproc_fn: Callable[[str, str], str],
) -> dict[str, Any]:
    per_config: dict[str, list[dict[str, Any]]] = {"A": [], "B": [], "C": []}

    for idx, item in enumerate(clauses):
        clause = item["clause_text"]
        actor = item["expected_roles"]["primary_actor"]

        raw_a = raw_records["A"][idx]["raw_output"]
        lat_a = raw_records["A"][idx]["latency_ms"]
        out_a = postproc_fn(raw_a, clause)
        per_config["A"].append(
            {
                "id": item["id"],
                "clause_text": clause,
                "raw_output": raw_a,
                "output": out_a,
                "role_mapping_correct": infer_role_correct(out_a, actor),
                "legalese_translated": infer_legalese_translated(out_a, clause),
                "ungrounded_numbers": count_ungrounded_numbers(clause, out_a),
                "risk_label": None,
                "latency_ms": round(lat_a, 2),
            }
        )

        raw_b = raw_records["B"][idx]["raw_output"]
        lat_b = raw_records["B"][idx]["latency_ms"]
        out_b = postproc_fn(raw_b, clause)
        per_config["B"].append(
            {
                "id": item["id"],
                "clause_text": clause,
                "raw_output": raw_b,
                "output": out_b,
                "role_mapping_correct": infer_role_correct(out_b, actor),
                "legalese_translated": infer_legalese_translated(out_b, clause),
                "ungrounded_numbers": count_ungrounded_numbers(clause, out_b),
                "risk_label": None,
                "latency_ms": round(lat_b, 2),
            }
        )

        t0_c = time.perf_counter()
        out_c, shield_modified = verify_and_clean_grounding(clause, out_b)
        risk_info = _score_risk(clause)
        lat_c = lat_b + (time.perf_counter() - t0_c) * 1000.0
        per_config["C"].append(
            {
                "id": item["id"],
                "clause_text": clause,
                "raw_output": raw_b,
                "output": out_c,
                "shield_modified": shield_modified,
                "role_mapping_correct": infer_role_correct(out_c, actor),
                "legalese_translated": infer_legalese_translated(out_c, clause),
                "ungrounded_numbers": count_ungrounded_numbers(clause, out_c),
                "risk_label": risk_info["risk_level"],
                "risk_score": risk_info["risk_score"],
                "latency_ms": round(lat_c, 2),
            }
        )

    summary: dict[str, dict[str, Any]] = {}
    for cfg in ("A", "B", "C"):
        rows = per_config[cfg]
        n = len(rows)
        summary[cfg] = {
            "count": n,
            "role_mapping_acc": round(sum(r["role_mapping_correct"] for r in rows) / n * 100, 1),
            "legalese_translation_rate": round(sum(r["legalese_translated"] for r in rows) / n * 100, 1),
            "total_ungrounded_numbers": sum(r["ungrounded_numbers"] for r in rows),
            "clauses_with_ungrounded_numbers": sum(1 for r in rows if r["ungrounded_numbers"] > 0),
            "avg_latency_ms": round(sum(r["latency_ms"] for r in rows) / n, 1),
        }

    return {"summary": summary, "records": per_config}


def collect_raw_for_split(
    clauses: list[dict[str, Any]],
    base_model: AutoModelForCausalLM,
    tuned_model: AutoModelForCausalLM,
    tokenizer: AutoTokenizer,
    message_builder: Callable[[str], list[dict[str, str]]],
) -> dict[str, list[dict[str, Any]]]:
    raw_records: dict[str, list[dict[str, Any]]] = {"A": [], "B": []}
    for item in clauses:
        clause = item["clause_text"]
        raw_a, lat_a = run_generate_raw(base_model, tokenizer, clause, message_builder)
        raw_records["A"].append({"id": item["id"], "raw_output": raw_a, "latency_ms": lat_a})
        raw_b, lat_b = run_generate_raw(tuned_model, tokenizer, clause, message_builder)
        raw_records["B"].append({"id": item["id"], "raw_output": raw_b, "latency_ms": lat_b})
    return raw_records


def print_comparison_table(modes: dict[str, dict[str, Any]]) -> None:
    print("\n=== PROMPT x POST-PROCESSING COMPARISON (HELD-OUT vs TRAINING, n=30 each) ===")
    header = (
        f"{'Mode':<26} | {'Cfg':<3} | {'Held Role%':>10} | {'Train Role%':>11} | "
        f"{'Held Trans%':>11} | {'Train Trans%':>12} | {'Held Ungrnd':>11} | {'Train Ungrnd':>12}"
    )
    print(header)
    print("-" * len(header))
    for mode_name, data in modes.items():
        hs = data["heldout"]["summary"]
        ts = data["train_sample"]["summary"]
        for cfg in ("A", "B", "C"):
            print(
                f"{mode_name:<26} | {cfg:<3} | {hs[cfg]['role_mapping_acc']:>9.1f}% | {ts[cfg]['role_mapping_acc']:>10.1f}% | "
                f"{hs[cfg]['legalese_translation_rate']:>10.1f}% | {ts[cfg]['legalese_translation_rate']:>11.1f}% | "
                f"{hs[cfg]['total_ungrounded_numbers']:>11d} | {ts[cfg]['total_ungrounded_numbers']:>12d}"
            )


def print_spot_check(mode_data: dict[str, Any], n: int = 10) -> None:
    print("\n=== 10 HELD-OUT SPOT CHECK (train_prompt + fixed_postproc: Config A vs Config B) ===")
    rec_a = mode_data["heldout"]["records"]["A"][:n]
    rec_b = mode_data["heldout"]["records"]["B"][:n]
    for a, b in zip(rec_a, rec_b):
        print(f"\n[{a['id']}] Clause: {a['clause_text']}")
        print(f"  Config A (Base): {a['output']}")
        print(f"  Config B (LoRA): {b['output']}")


def main() -> None:
    load_dotenv(dotenv_path=ENV_PATH, override=True)
    hf_token = os.environ.get("HF_TOKEN", "").strip() or None
    model_id = os.environ.get("GEMMA_MODEL_ID", "google/gemma-3-270m-it")

    heldout_clauses = json.loads(HELDOUT_PATH.read_text(encoding="utf-8"))
    train_clauses = load_training_sample(n=30, seed=42)

    dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
    model_kwargs: dict[str, Any] = {"torch_dtype": dtype}
    if hf_token:
        model_kwargs["token"] = hf_token
    if torch.cuda.is_available():
        model_kwargs["device_map"] = "auto"

    tokenizer = AutoTokenizer.from_pretrained(model_id, token=hf_token)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    base_model = AutoModelForCausalLM.from_pretrained(model_id, **model_kwargs)
    base_model.eval()

    tuned_base = AutoModelForCausalLM.from_pretrained(model_id, **model_kwargs)
    tuned_model = PeftModel.from_pretrained(tuned_base, str(ADAPTER_DIR))
    tuned_model.eval()

    raw_old_held = collect_raw_for_split(heldout_clauses, base_model, tuned_model, tokenizer, build_messages)
    raw_old_train = collect_raw_for_split(train_clauses, base_model, tuned_model, tokenizer, build_messages)
    raw_new_held = collect_raw_for_split(heldout_clauses, base_model, tuned_model, tokenizer, build_train_messages)
    raw_new_train = collect_raw_for_split(train_clauses, base_model, tuned_model, tokenizer, build_train_messages)

    modes: dict[str, dict[str, Any]] = {
        "old_prompt+old_postproc": {
            "heldout": score_raw_outputs(heldout_clauses, raw_old_held, postprocess_legacy),
            "train_sample": score_raw_outputs(train_clauses, raw_old_train, postprocess_legacy),
        },
        "old_prompt+new_postproc": {
            "heldout": score_raw_outputs(heldout_clauses, raw_old_held, postprocess_output),
            "train_sample": score_raw_outputs(train_clauses, raw_old_train, postprocess_output),
        },
        "train_prompt+old_postproc": {
            "heldout": score_raw_outputs(heldout_clauses, raw_new_held, postprocess_legacy),
            "train_sample": score_raw_outputs(train_clauses, raw_new_train, postprocess_legacy),
        },
        "train_prompt+new_postproc": {
            "heldout": score_raw_outputs(heldout_clauses, raw_new_held, postprocess_output),
            "train_sample": score_raw_outputs(train_clauses, raw_new_train, postprocess_output),
        },
    }

    previous_results = None
    if PREVIOUS_RESULTS_PATH.exists():
        previous_results = json.loads(PREVIOUS_RESULTS_PATH.read_text(encoding="utf-8"))

    RESULTS_PATH.write_text(
        json.dumps({"previous_eval_results": previous_results, "modes": modes}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print_comparison_table(modes)
    print_spot_check(modes["train_prompt+new_postproc"], n=10)
    print(f"\nSaved detailed results to {RESULTS_PATH}")


if __name__ == "__main__":
    main()
