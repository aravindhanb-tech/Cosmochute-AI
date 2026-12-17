"""Reproducible LoRA / QLoRA SFT and GRPO (RLVR) fine-tuning for Cosmo Model (our own small open-weight
OS-loop model, served afterwards from a local / VPC OpenAI-compatible or vLLM endpoint). Runs on an external GPU
host; nothing here runs inside the app. Heavy libraries are imported only when training actually starts.

    pip install "torch>=2.3" "transformers>=4.44" "peft>=0.12" "trl>=0.12" "datasets>=2.20" bitsandbytes accelerate
    # 1) supervised fine-tune on the exported pairs
    python -m backend.aios.training.finetune sft  --dataset state/training/datasets/<version> --base-model <hf id or path> --out runs/sft1 --qlora
    # 2) reinforcement learning with verifiable rewards (GRPO) from the SFT adapter
    python -m backend.aios.training.finetune grpo --dataset state/training/datasets/<version> --base-model <same> --init-adapter runs/sft1 --out runs/grpo1
    # 3) gate + promote (see eval_gate.py)
Add --dry-run to validate the dataset and print the exact run configuration without importing torch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

DEFAULTS = {"seed": 17, "lora_r": 16, "lora_alpha": 32, "lora_dropout": 0.05, "lr_sft": 2e-4, "lr_grpo": 5e-6, "epochs": 3,
            "batch": 8, "grad_accum": 2, "max_len": 1024, "grpo_generations": 8, "grpo_max_new_tokens": 256, "beta": 0.04,
            "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]}


def load(dataset: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    manifest = json.loads((dataset / "manifest.json").read_text("utf-8"))
    sft = [json.loads(ln) for ln in (dataset / "sft.jsonl").read_text("utf-8").splitlines() if ln.strip()]
    rlvr = [json.loads(ln) for ln in (dataset / "rlvr.jsonl").read_text("utf-8").splitlines() if ln.strip()]
    from backend.aios.training.export import leaks

    bad = [i for i, r in enumerate(sft + rlvr) if leaks(json.dumps(r))]
    if bad:
        raise SystemExit(f"Dataset {dataset} contains {len(bad)} record(s) that are not scrubbed; re-export it.")
    return sft, rlvr, manifest


def split(records: list[dict[str, Any]], seed: int, held_out: float = 0.1) -> tuple[list, list]:
    """Deterministic train / held-out split by content hash, so the gate never scores on training data."""
    def h(r: dict[str, Any]) -> float:
        return int(hashlib.sha256((json.dumps(r, sort_keys=True) + str(seed)).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return [r for r in records if h(r) >= held_out], [r for r in records if h(r) < held_out]


def run_config(a: argparse.Namespace, manifest: dict[str, Any]) -> dict[str, Any]:
    return {"stage": a.stage, "base_model": a.base_model, "dataset_version": manifest["version"], "dataset_sha256": manifest["sha256"],
            "qlora": bool(a.qlora), "init_adapter": a.init_adapter or None, **DEFAULTS,
            "epochs": a.epochs or DEFAULTS["epochs"]}


def _seed(seed: int) -> None:
    import numpy as np  # type: ignore
    import torch  # type: ignore

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def _model(cfg: dict[str, Any]):
    import torch  # type: ignore
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training  # type: ignore
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig  # type: ignore

    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16,
                               bnb_4bit_use_double_quant=True) if cfg["qlora"] else None
    tok = AutoTokenizer.from_pretrained(cfg["base_model"])
    tok.pad_token = tok.pad_token or tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(cfg["base_model"], quantization_config=quant, torch_dtype=torch.bfloat16,
                                                 device_map="auto")
    if cfg["qlora"]:
        model = prepare_model_for_kbit_training(model)
    if cfg["init_adapter"]:
        model = PeftModel.from_pretrained(model, cfg["init_adapter"], is_trainable=True)
    else:
        model = get_peft_model(model, LoraConfig(r=cfg["lora_r"], lora_alpha=cfg["lora_alpha"], lora_dropout=cfg["lora_dropout"],
                                                 target_modules=cfg["target_modules"], task_type="CAUSAL_LM"))
    return model, tok


def train_sft(cfg: dict[str, Any], sft: list[dict[str, Any]], out: Path) -> None:
    from datasets import Dataset  # type: ignore
    from trl import SFTConfig, SFTTrainer  # type: ignore

    _seed(cfg["seed"])
    model, tok = _model(cfg)
    rows = [{"messages": [{"role": "system", "content": r["system"]}, {"role": "user", "content": r["input"]},
                          {"role": "assistant", "content": r["output"]}]} for r in sft]
    args = SFTConfig(output_dir=str(out), num_train_epochs=cfg["epochs"], per_device_train_batch_size=cfg["batch"],
                     gradient_accumulation_steps=cfg["grad_accum"], learning_rate=cfg["lr_sft"], seed=cfg["seed"],
                     max_seq_length=cfg["max_len"], logging_steps=10, save_strategy="epoch", bf16=True, report_to=[])
    SFTTrainer(model=model, tokenizer=tok, train_dataset=Dataset.from_list(rows), args=args).train()
    model.save_pretrained(str(out))
    tok.save_pretrained(str(out))


def task_system(t: dict[str, Any]) -> str:
    from backend.aios.slm import cosmo

    if t.get("kind") == "citation":
        return "Answer only from the passages and cite [n]. If they don't contain the answer, say NOT IN SOURCES."
    return cosmo.system_prompt((t.get("verifier") or {}).get("allowed_tools"))


def train_grpo(cfg: dict[str, Any], rlvr: list[dict[str, Any]], out: Path) -> None:
    from datasets import Dataset  # type: ignore
    from trl import GRPOConfig, GRPOTrainer  # type: ignore

    from backend.aios.training import rewards

    _seed(cfg["seed"])
    model, tok = _model(cfg)
    rows = [{"prompt": [{"role": "system", "content": task_system(t)}, {"role": "user", "content": t.get("input") or t["prompt"]}],
             "task": json.dumps(t)} for t in rlvr]

    def verifiable_reward(prompts, completions, task, **_):  # one deterministic score per completion
        out = []
        for c, t in zip(completions, task):
            text = c[-1]["content"] if isinstance(c, list) else str(c)
            out.append(rewards.score(json.loads(t), text)["total"])
        return out

    args = GRPOConfig(output_dir=str(out), learning_rate=cfg["lr_grpo"], num_generations=cfg["grpo_generations"],
                      max_completion_length=cfg["grpo_max_new_tokens"], beta=cfg["beta"], seed=cfg["seed"],
                      per_device_train_batch_size=cfg["batch"], gradient_accumulation_steps=cfg["grad_accum"],
                      num_train_epochs=cfg["epochs"], logging_steps=5, bf16=True, report_to=[])
    GRPOTrainer(model=model, processing_class=tok, reward_funcs=[verifiable_reward], args=args,
                train_dataset=Dataset.from_list(rows)).train()
    model.save_pretrained(str(out))
    tok.save_pretrained(str(out))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LoRA/QLoRA SFT and GRPO fine-tuning for the internal SLM")
    ap.add_argument("stage", choices=["sft", "grpo"])
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--base-model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--init-adapter", default="")
    ap.add_argument("--qlora", action="store_true")
    ap.add_argument("--epochs", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    sft, rlvr, manifest = load(Path(a.dataset))
    cfg = run_config(a, manifest)
    train_sft_rows, held_sft = split(sft, cfg["seed"])
    train_rl, held_rl = split(rlvr, cfg["seed"])
    out = Path(a.out)
    plan = {**cfg, "train_sft": len(train_sft_rows), "held_out_sft": len(held_sft), "train_rlvr": len(train_rl),
            "held_out_rlvr": len(held_rl)}
    if a.dry_run:
        print(json.dumps(plan, indent=2))
        return 0
    out.mkdir(parents=True, exist_ok=True)
    (out / "run_config.json").write_text(json.dumps(plan, indent=2), "utf-8")
    (out / "held_out_rlvr.jsonl").write_text("".join(json.dumps(r) + "\n" for r in held_rl), "utf-8")
    if a.stage == "sft":
        train_sft(cfg, train_sft_rows, out)
    else:
        train_grpo(cfg, train_rl, out)
    print(f"Saved adapter to {out}. Serve it (e.g. vLLM --enable-lora) and run eval_gate.py before promoting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
