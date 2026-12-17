# Cosmo model setup plan

How the assistant's AI model is set up now, and where it goes next.

## How the model is used

Every chat turn runs one bounded loop (`backend/aios/llm_loop.py`, at most 5 model calls):

1. The model receives the system rules, the conversation's shared session state, recent turns, the skill list,
   and only the tools the signed-in user's own credentials allow.
2. A reply with no tool calls is the answer. "Hi" gets a normal reply with no tools and no Sources.
3. A reply with tool calls runs each one under the user's own delegated session, then sends the results back
   to the model.
4. Write actions never run from the model: they are staged as a Review and Approve card for the user.

The data-class router decides which model may see which data:

| Data class | Allowed model |
|---|---|
| General / internal | AWS Bedrock (Phase 1), or the local Cosmo model |
| Restricted | Local Cosmo model only: never a cloud model |

## Phase 1: AWS Bedrock

| Workload | Model | Why |
|---|---|---|
| Chat with tool use (meetings, Teams, documents, PRs/MRs, CI, WayPoint) | Claude Opus 5.5 | The strongest reasoning over several tools and follow-ups |
| High-volume automations (alert summaries, meeting briefs, CI-failure explanations) | Claude Haiku 5.5 | Much cheaper and fast enough for summaries |

Most automations need no model at all: webhooks, polling, reindexing released documents and detecting failed
pipelines or review requests stay plain code. A model is only called when a person asks for a brief or an
explanation, which keeps cost predictable.

## Phase 2: local Cosmo model (slot kept ready)

- Base: IBM Granite 4.2 (Apache 2.0, US-origin, signed weights, ISO 42001-certified model family, built for
  enterprise tool-calling agents). 3B on a laptop or CPU; 8B on a GPU in the VPC.
- Our own Cosmo: a LoRA adapter fine-tuned on the OS-loop traces and the golden cases with the existing pipeline
  (`backend/aios/training/`). A new version is promoted only if it passes the golden suite.
- Served behind any OpenAI-compatible endpoint (vLLM, Ollama, llama.cpp) as the model named `cosmo`.
- Used for restricted data, and optionally for high-volume automations if Bedrock costs grow.

Alternative bases if needed: Ministral 3 (European, Apache 2.0). Qwen3.5 calls tools best but is Chinese-origin,
which is a procurement and export-review question for aerospace work.

## Demo stage: built-in Cosmo small model

Until Bedrock credentials are added, the backend uses a built-in Cosmo small model trained from scratch on our
own data (no downloads, no keys, trains in seconds, CPU only). It decides which tools to call with which arguments
and resolves follow-ups from the session state; answers are written from the real tool results. Bedrock takes over
automatically for general data as soon as it is configured.

## Configuration (.env)

```
# Phase 1: AWS Bedrock
CLOUD_BEDROCK_ENABLED=true
AWS_REGION=<your region>
BEDROCK_MODEL_ID=<exact Claude Opus 5.5 ID from your Bedrock console>
AWS_ACCESS_KEY_ID=<yours>          # or an AWS profile / IAM role in production
AWS_SECRET_ACCESS_KEY=<yours>

# Phase 2: local Cosmo model on an OpenAI-compatible endpoint
COSMO_MODEL_PROVIDER=openai
COSMO_MODEL_ENDPOINT=http://host.docker.internal:11434/v1
COSMO_MODEL_NAME=cosmo
```

## Bedrock pre-flight checklist

- [ ] Replace the old model in `.env` (Claude Sonnet 4) with a current model.
- [ ] Copy the exact model ID from the Bedrock console. Claude IDs start with `anthropic.`; some regions need an
      inference-profile prefix such as `us.`.
- [ ] Enable model access for Claude Opus 5.5 and Claude Haiku 5.5 in the Bedrock console.
- [ ] Add AWS credentials yourself (keys in `.env` locally, an IAM role when deployed). Never commit them.
- [ ] Check Bedrock pricing on the AWS pricing page (it differs from Anthropic's first-party prices).
- [ ] If any data is ITAR-controlled, have export counsel confirm the AWS region and account setup.
- [ ] Type `/aios-live-debug` in the chat: every check must pass, including the real model round trip.
