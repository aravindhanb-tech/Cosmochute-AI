# Voice, small models (SLM), inter-agent bus and training: architecture

```
 Chat bar (Next.js)
  mic (push-to-talk) ─► STT ──┐            typed text ──┐
                              ▼                          ▼
                    POST /api/aios/correct  (grammar + domain pass, IDs locked)
                              │
                 inline preview: Accept · Edit · Undo   ── accept/edit/undo event ─► training store
                              │ (only an accepted prompt is sent)
                              ▼
                    POST /api/chat {input_mode: voice|text, voice_reply}
                              │
   aios/router.py ─ intent first ─► slm.tasks.route  (SLM, greetings hard-wired to 0 tools)
        │                                  │ low confidence + non-restricted ─► Bedrock (escalation)
        ▼                                  ▼
   agent loop ── every tool call is a schema-validated envelope on aios/slm/bus.py
        │        orchestrator → teams_calendar | rag_researcher | github_fixer | waypoint_checker
        │        (READ/DRAFT run; WRITE only ever stages a Review and Approve card)
        ▼
   answer ─► voice/speech_safety.py ─► "say" text (restricted data, long numbers, diffs stay screen-only)
                                     ─► TTS adapter (local Piper / private endpoint / browser speechSynthesis)

 Model router (aios/model_router.py → route_task):
   grammar · routing · handoff · restricted Q&A  ─► internal SLM (aios/slm/runtime.py: OpenAI-compatible,
   vLLM, Ollama, ONNX) ─► deterministic rules if no SLM is configured or its output fails validation.
   Restricted / export-controlled data never leaves the boundary: no escalation, ever.

 Closed loop (aios/training/):
   L1 traces + correction events + bus envelopes + golden cases
     ─► export.py (scrubbed, versioned JSONL: SFT grammar/routing/handoff, RLVR tasks; consent mode 'on' only)
     ─► finetune.py (LoRA/QLoRA SFT, GRPO with rewards.py verifiers; external GPU)
     ─► eval_gate.py (golden suite + held-out verifiable tasks; thresholds)
     ─► promote: state/slm/registry.json → the router uses the new checkpoint
```

**Safety rules, all enforced in the backend:**

- **Voice never commits a WRITE.** Chat never approves anything. The approve endpoint requires the on-screen confirmation the Review and Approve card sends after its separate Inspect step. A WRITE staged from a voice turn is flagged, so it can only be approved from the screen.
- **Speech delivery filter.** Restricted or export-controlled answers, long numbers, money amounts, diffs and code are never spoken. A short, safe summary is spoken instead, and the details stay on screen.
- **Correction locks protected text.** Engineering IDs, repository names, tool names, URLs and quoted text are locked before correction. If any locked item changes, the result is rejected and the deterministic rules are used instead.

## Files

| Area | Files |
|---|---|
| Internal model (SLM) | `backend/aios/slm/runtime.py` (adapter), `tasks.py` (correction, routing, restricted Q&A), `bus.py` (envelopes), `schema.py` |
| Model router | `model_router.route_task(task, data_class, confidence)` |
| Voice | `backend/aios/voice/adapters.py` (STT/TTS), `speech_safety.py`, `corrections.py` |
| API | `POST /api/aios/correct`, `/api/aios/correct/feedback`, `/api/aios/voice/transcribe`, `/api/aios/voice/speak`, `/api/aios/bus/dispatch`; `GET /api/aios/voice/config`; `/api/chat` accepts `input_mode` and `voice_reply` |
| Chat bar | `frontend/src/components/VoiceControls.tsx` (mic, voice-reply toggle, Accept/Edit/Undo preview, Settings → Assistant switches) |
| Training | `backend/aios/training/export.py`, `rewards.py`, `finetune.py`, `eval_gate.py` |
| Tests | `eval/test_voice_slm.py` (80 checks; fake OpenAI-compatible SLM on 127.0.0.1) |

## Settings (all optional; without them everything runs on deterministic rules and the browser's speech)

| Variable | Meaning |
|---|---|
| `COSMO_SLM_PROVIDER` | `openai`, `vllm`, `ollama`, `onnx`, or `none` |
| `COSMO_SLM_ENDPOINT` / `COSMO_SLM_MODEL` / `COSMO_SLM_API_KEY` | Private internal model server. A promoted checkpoint in `state/slm/registry.json` overrides the model name. |
| `COSMO_SLM_ONNX_PATH` | Model folder for `onnxruntime-genai` |
| `COSMO_SLM_TIMEOUT_MS` (2500) / `COSMO_SLM_ESCALATE_BELOW` (0.6) | Timeout, and the confidence below which non-restricted routing or synthesis may escalate to Bedrock |
| `COSMO_STT_PROVIDER` | `faster_whisper` (local, `COSMO_STT_MODEL`, `COSMO_STT_DEVICE`), `openai` (private `COSMO_STT_ENDPOINT`), or `browser` |
| `COSMO_TTS_PROVIDER` | `piper` (local, `COSMO_TTS_PIPER_BIN` + `COSMO_TTS_MODEL`), `openai` (private `COSMO_TTS_ENDPOINT`, `COSMO_TTS_VOICE`), or `browser` |

## Training loop

```
python -m backend.aios.training.export                       # needs learning "on" in Settings → Assistant
python -m backend.aios.training.finetune sft  --dataset state/training/datasets/<v> --base-model <base> --out runs/sft1 --qlora
python -m backend.aios.training.finetune grpo --dataset state/training/datasets/<v> --base-model <base> --init-adapter runs/sft1 --out runs/grpo1
python -m backend.aios.training.eval_gate --candidate <served name> --provider vllm --endpoint http://<gpu-host>:8000/v1 --tasks runs/grpo1/held_out_rlvr.jsonl --promote
```

**AWS:**
- The SLM runs as a SageMaker or ECS GPU endpoint inside the VPC with an OpenAI-compatible server (vLLM). Lambda reaches it through `COSMO_SLM_ENDPOINT`.
- Datasets go to a private S3 prefix, and the registry file is copied there as well.
- Nothing needs Docker locally.
