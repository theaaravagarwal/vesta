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
