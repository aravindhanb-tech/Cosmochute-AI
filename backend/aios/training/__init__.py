"""Closed-loop training for the internal SLM: scrubbed dataset export (export.py), deterministic verifiable
rewards (rewards.py), LoRA/QLoRA SFT + GRPO fine-tuning for external GPUs (finetune.py) and the promotion
gate (eval_gate.py) that must pass before the router uses a new checkpoint."""
