# VLM request speed (2026-12-08)

Measured on host .7 (RTX 4090 Laptop 16 GB), Ollama 0.35.1 on port 8078, `qwen3-vl:8b-instruct`, `OLLAMA_CONTEXT_LENGTH=32768`, `OLLAMA_NUM_PARALLEL=1`. One probe request each through `/api/chat` with `num_predict: 1`, while the sim queue was also running. Treat the timings as rough.

| Input | Prompt tokens | Prefill |
|---|---|---|
| 16 MEVA frames at 768 px plus 80 track records | 22,266 | 16.2 s |
| Same 16 frames with a short prompt | 16,556 | 0.02 s (prefix cache hit) |
| 80 track records only, no frames | 5,722 | 1.6 s |

Frames make up about three quarters of the prompt, at roughly 1,000 tokens per 768 px frame. Prefill takes most of the request time, and decoding 5 to 200 tokens is small next to it. A window takes about 19 s end to end in the sims.

## What this means

- None of the documented settings speed up the current configuration without changing its input. Keep `OLLAMA_NUM_PARALLEL=1`. The GPU is already saturated by prefill, and more slots multiply the context memory a 17k to 24k-token prompt needs ([Ollama FAQ](https://docs.ollama.com/faq)).
- Ollama's prefix cache only helps when two requests start with the same frames. Overlapping windows share frames, but not as a prefix, so the cache rarely hits.
- The levers all change what the model sees, so each one has to be scored for accuracy as well as speed:
  - `BEHAVIOR_SAMPLE_FPS=1` sends 8 frames per window instead of 16, which should roughly halve prefill.
  - `BEHAVIOR_FRAME_WIDTH` sends smaller frames. The effect on token count through Ollama is unmeasured.
  - A shorter track list (`BEHAVIOR_TRACK_SAMPLING=even` already drops pixel boxes) saves part of the ~5.7k text tokens.
  - `BEHAVIOR_VLM_REQUIRE_PERSON=1` skips windows with no person track.
- Token pruning methods such as FastV and HoliTom report large prefill savings on other models ([HoliTom](https://arxiv.org/abs/2505.21334), [FastV](https://arxiv.org/abs/2403.06764)). They need a different inference path than Ollama.
- Host .1 has about 3.3 GB of free VRAM beside its resident model. That isn't enough for the 8B. It could host a 2B prefilter, but only after that model's recall is measured.
