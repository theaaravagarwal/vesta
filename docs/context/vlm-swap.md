# VLM swap preparation

Research date: 2026-12-08. The sources are linked inline. Anything marked
*unverified* could not be confirmed from the source. No published benchmark
matches Vesta's task, which is 16 frames from an 8 s window returned as strict
event JSON. A candidate replaces production only after it is scored on the same
labeled replay set as the current model.

## Current production model

- `qwen2.5vl:3b` served by a dedicated Ollama 0.33.2 on the compute host. See
  `deploy/vesta-inference.service`.
- Configured by `BEHAVIOR_VLM_BASE_URL` and `BEHAVIOR_VLM_MODEL`, so a swap
  needs no code change.
- Known serving failure: `Unexpected empty grammar stack`. See
  [inference reliability](inference-reliability.md).

## Serving failure status

- [Ollama #18369](https://github.com/ollama/ollama/issues/18369) reports the
  same model and error on CUDA. It is still open and has no confirmed root
  cause. In that report the failing request returns HTTP 200 with an empty body
  and no error field.
- [llama.cpp #27619](https://github.com/ggml-org/llama.cpp/issues/27619) has the
  same error text, but it covers tool-calling grammars. It was closed as stale
  without a fix.
- The latest stable Ollama is v0.40.21 (2026-12-04). No release note claims a
  fix for this error, so it is *unverified* whether upgrading helps.
- On the client side, an HTTP 200 with empty or unparsable content counts as a
  failed attempt and gets one retry. This is a project decision, not maintainer
  guidance.

## Candidate models (16 GB VRAM, shared with YOLO)

| Candidate | Approx. weights | Video / multi-image | Serving | License |
|---|---|---|---|---|
| [Qwen3-VL 8B Instruct](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct) | q4_K_M 6.2 GB ([Ollama](https://ollama.com/library/qwen3-vl)) | yes | Ollama ≥ 0.12.7; llama.cpp GGUF + mmproj | Apache-2.0 |
| Qwen3-VL 4B Instruct | q4_K_M ~3.3 GB | yes | Ollama | Apache-2.0 |
| [Gemma 4 E4B / 12B](https://ollama.com/library/gemma4:12b) | 12B q4_K_M 7.6 GB | video per the model card; *unverified* in Ollama | Ollama | Apache-2.0 (secondary source) |
| [InternVL3.5-8B](https://huggingface.co/OpenGVLab/InternVL3_5-8B) | ~5 GB at Q4 (estimate) | yes | community GGUF; Ollama tag *unverified* | Apache-2.0 |
| [MiniCPM-V 4.6](https://huggingface.co/openbmb/MiniCPM-V-4_6) | ~3 GB quantized (secondary source) | yes, up to 128 frames | GGUF listed on the card | Apache-2.0 |

Suggested trial order:

1. Qwen3-VL 8B. It is the same family, so prompts and the schema carry over.
2. Qwen3-VL 4B, if the 8B model leaves too little VRAM headroom.
3. Gemma 4, after confirming that Ollama accepts video input.

Serving alternatives with JSON-schema output:

- [vLLM](https://docs.vllm.ai/en/latest/features/structured_outputs.html) supports
  this and documents multi-image Qwen2.5-VL. Its image-token budget can be
  memory heavy.
- llama.cpp `llama-server` multimodal chat is marked experimental.

## How to swap

Nothing model-specific is hard-coded beyond the default model name. The model,
endpoint, token budgets and timeout all come from the environment. Frame count
comes from the 8 s window at 2 fps, not from the model.

1. Pull the candidate on the compute host (Ollama >= 0.12.7):
   `ollama pull qwen3-vl:8b`
2. Set the environment for a trial run only, leaving production untouched:
   `BEHAVIOR_VLM_MODEL=qwen3-vl:8b` and, if the server differs,
   `BEHAVIOR_VLM_BASE_URL=http://host:port`. The legacy `LLAMACPP_BASE_URL` is
   still read as a fallback for the URL. Optional knobs: `BEHAVIOR_EVENT_MAX_TOKENS`
   (1536), `BEHAVIOR_EVENT_RETRY_MAX_TOKENS` (3072), `BEHAVIOR_EVENT_REQUEST_TIMEOUT_S`
   (180), `BEHAVIOR_VLM_RETRY_BACKOFF_S` (2), `BEHAVIOR_VLM_JSON_FALLBACK` (0).
3. Score both models on the same labeled manifest, one isolated runtime each,
   with the same `BEHAVIOR_EVENT_POLICY` and `BEHAVIOR_FOCUS_VIEW`
   (see `evaluation/README.md`):

   ```bash
   .venv/bin/python evaluation/replay.py MANIFEST.json --output runs/<model>-predictions.json
   .venv/bin/python evaluation/evaluate.py MANIFEST.json runs/<model>-predictions.json
   .venv/bin/python evaluation/record_run.py --manifest MANIFEST.json \
     --run baseline=runs/qwen25-predictions.json --run candidate=runs/<model>-predictions.json \
     --purpose "VLM swap trial" --verdict "<decision>" --out docs/context/benchmarks/<run>.json
   ```
4. Check `GET /api/system` key `inference` during the run: `consecutive_failures`
   and `last_error_kind` show serving trouble separately from model quality.

Promotion rule: no swap without scoring on the same labeled set as the current
model, with failed windows counted in the result. Make no accuracy claim from
anything else, including published model benchmarks.

## Client retry policy

One infer call makes at most 3 requests: the first try, one larger-token retry
after `finish_reason=length`, and one extra retry (after
`BEHAVIOR_VLM_RETRY_BACKOFF_S`) for an empty or unparsable 200, schema-invalid
output, `empty grammar stack` text, HTTP 5xx, or a timeout/connection error.
HTTP 4xx is never retried. With `BEHAVIOR_VLM_JSON_FALLBACK=1` the extra retry
uses `response_format: json_object` with the schema in the prompt; the output
still goes through the strict validator. A final failure is an explicit failed
window whose error ends with `[attempts: n:mode:outcome, ...]`.
