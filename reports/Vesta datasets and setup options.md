# Fix the VLM path first, then adopt MEVA

Adopt **MEVA** as the base evaluation source, and hand-label Vesta's four event types on it (climbing, boundary entry, forceful access, tampering) with hard negatives. Keep **NWPU Campus** (climbing) and **CHAD** (normal footage) for internal evaluation only, because their licenses bar commercial use. Run **Frigate 0.18.x** on the RTX 4090 Laptop as a recorder and MQTT event source, with its GenAI off, and add its detection only after a shadow comparison with Vesta's tracks. Keep Ollama for now, but treat the 0/8 result as a measurement failure until proven otherwise: empty responses, thinking-token truncation and low-resolution recall are three separate problems, and none of them tells you how good the model is. Host A can hold the 8B model; host B (8 GB, roughly 3 GB free beside the 4.8 GB resident model) fits only the 2B. Use MediaMTX replay (MIT) for load tests and skip Isaac Sim on both hosts.

## No public set labels Vesta's events, so MEVA becomes the base

The public sets do not cover Vesta's event types. **NWPU Campus** is the only set with a climbing label ("Climbing fence", "Climbing tree"), and its terms allow academic, non-commercial use only, with **76.6 GB** of downloads ([NWPU Campus](https://campusvad.github.io)). **UCF-Crime** and its derivatives carry burglary and vandalism, which are the nearest matches to boundary entry and tampering, but none of them labels forceful door or lock access ([UCF-Crime](https://www.crcv.ucf.edu/projects/real-world/); [UCA](https://arxiv.org/pdf/2309.13925)). Vesta will need its own labels for most of its types, so the choice is which base footage makes that labeling worth the effort.

**MEVA** is the strongest base. It has fixed multi-view cameras at up to **1920x1080**, about **328 public hours** (516 GB, 4,259 clips), and can be listed without an account using `aws s3 ls --no-sign-request s3://mevadata-public-01/` ([MEVA paper](https://arxiv.org/abs/2012.00914); [AWS Open Data](https://registry.opendata.aws/mevadata/)). The paper states **CC-BY-4.0**, but the AWS page links to a license text without summarizing it, so read that text before any use beyond internal work. Its activity list was not checked here, so door and climbing activities are unconfirmed. Pull a clip subset rather than the full 516 GB.

The table summarizes the candidates. Blank cells mean the source did not state the value.

| Set | Fit for Vesta | License | Size | Use |
|---|---|---|---|---|
| MEVA | Fixed cameras, up to 1080p, multi-view | CC-BY-4.0 per paper; confirm text | 516 GB public | Base set; self-label four event types |
| NWPU Campus | Only climbing labels; campus scenes | Academic, non-commercial; no redistribution | 76.6 GB | Internal climb recall only |
| CHAD | Four fixed cameras, about 1.09M normal frames | Apache-2.0 on GitHub, but README requires contact for commercial use | Not stated | Internal false-alert footage |
| UCF-Crime / UCA | Burglary, vandalism; 320x240 per the brief (not confirmed in source) | Unverified (CC0 per one loader, "Other" per a mirror) | Not stated | Smoke set only |
| VIRAT | Stationary HD cameras; event list unverified | Protection agreement, not open | Not stated | Only if the agreement permits internal evaluation |
| JTA | Full-HD people tracking | CC BY-NC 4.0; needs GTA V | Not stated | Exclude from anything shipped |
| UBnormal | Synthetic | Not found | Not stated | Skip |

The **UCA** six-clip set Vesta already uses is a smoke test, not an evaluation. Eight events cannot separate two models: a 0/8 and a 2/8 are statistically indistinguishable. Widen the labeled set before drawing any model conclusion.

## Frigate should record and detect, while Vesta keeps the review

Frigate is the one open NVR here with a documented event surface. It is **MIT-licensed**, the latest tag on its releases page is **v0.18.4** (the year is inferred), and the 0.18 line is in a security-patch phase with changes to zone and mask config and to FFmpeg 8 ([Frigate releases](https://github.com/blakeblackshear/frigate/releases)). Pin the version and budget time for config migrations on each upgrade.

Frigate publishes tracked-object events on `frigate/events` with `new`, `update` and `end` types, plus `frigate/reviews` and `frigate/tracked_object_update` ([Frigate MQTT](https://docs.frigate.video/integrations/mqtt)). The payload schema was not fetched, so capture a few messages from a live broker before writing a parser. Do not rely on retained messages for recovery; use the HTTP API after a reconnect.

Keep Frigate's **GenAI off**. Vesta already runs its own VLM review, and a second description model would produce output the project's advisory rule has to label anyway. The Frigate docs call CPU-only GenAI "not recommended" and require `OLLAMA_NUM_PARALLEL=1` for Ollama ([Frigate GenAI config](https://docs.frigate.video/configuration/genai/genai_config)). Its TensorRT status in 0.18 is unverified, so check the detector docs before assuming it on host A.

Running Frigate detection alongside Vesta's YOLO doubles detector load on one 16 GB card. The sensible sequence is recording first, then detection on a single camera while the two track streams are compared. Among the other systems, **Shinobi** has unclear licensing (GPL-3.0 on a fork, a custom EULA on the Community Edition) and no 2026 activity found, and **Viseron** shows a last push of 2025-05-04. **Scrypted's** NVR plugin is paid and its core license is reported inconsistently ([Shinobi license](https://gitlab.com/Shinobi-Systems/Shinobi/blob/master/LICENSE.md); [Viseron](https://awesome.ecosyste.ms/projects/github.com%2Froflcoopter%2Fviseron); [Scrypted](https://billing.scrypted.app)). **ZoneMinder** is a mature GPL option, and its 1.38.5 security release fixed 19 vulnerabilities including an authenticated RCE ([ZoneMinder 1.38.5](https://newreleases.io/project/github/ZoneMinder/zoneminder/release/1.38.5)), but it is a different architecture and not an event source to build on without evaluation. **DeepStream** and **Savant** add TensorRT speed and NVIDIA license terms, and the redistribution question for `libnvbufsurface` in a container remains open ([DS 9.1 legal](https://docs.nvidia.com/metropolis/deepstream/9.1/text/DS_Legal.html)). Defer them until pipeline speed is the measured bottleneck.

## Fix the VLM path before scaling the data

The 0/8 result has three possible causes, and each needs its own test. The first is **parse failure**. Qwen2.5-VL 3B returned empty responses on two clips even with a JSON-object fallback. The Ollama library lists qwen3-vl tags at **2b (1.9 GB), 4b (3.3 GB), 8b (6.2 GB)**, and it does not say which tag is Thinking and which is Instruct ([Ollama qwen3-vl](https://ollama.com/library/qwen3-vl)). Ollama's docs say that `think: false` falls back to the lowest supported level for models that cannot disable thinking, and that you can check `thinking.values` with `/api/show` ([Ollama thinking](https://docs.ollama.com/capabilities/thinking)). A reported Ollama issue says `format` is ignored when a model's think block never closes, but that report is unvalidated and no source contains the string "Unexpected empty grammar stack" ([ollama#14645](https://github.com/ollama/ollama/issues/14645)). Treat that error as unexplained for now.

The second cause is **truncation**. The qwen3-vl:8b Thinking build perceived a climb in a direct probe, then hit the token limit on every pipeline request. Your probes show `reasoning_effort=none` helps. Use the Instruct tag for strict JSON, and confirm which tag you have with `ollama show`. The third cause is **context and resolution**. The Qwen2.5-VL card gives a 28-pixel-per-token scale ([Qwen2.5-VL-7B](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct)). By that rule, a 320x240 frame is roughly 100 visual tokens, so 16 frames is about 1,700 tokens and fits under Ollama's default `num_ctx` of 4096 ([Ollama FAQ](https://docs.ollama.com/faq)). A 640x480 frame is roughly 400 tokens, so 16 frames would overflow the default. This is arithmetic, not a measurement, but it says that resolution and `num_ctx` have to move together. The fallbacks are llama-server with a GGUF and `json_schema`, which keeps multi-image grammar on the 4060 ([llama.cpp multimodal](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md)), and vLLM on host A if throughput becomes the constraint ([vLLM structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html)).

Measure these three causes separately before judging any model. Log empty-response rate, schema-valid rate and event recall as three numbers, across roughly 50 requests per configuration.

## Host A can hold the 8B, host B cannot

Host A, the RTX 4090 Laptop with 16 GB, fits the 8B Instruct model (6.2 GB of weights) with room for KV cache. Its 16-frame prompts at higher resolution need a raised `num_ctx`, and the prefill cost is unmeasured. Host B, the RTX 4060 with 8 GB and a 4.8 GB text model resident, has about 3 GB free, which is enough for the 2B (1.9 GB) and not for the 4B (3.3 GB) with cache. Qwen2.5-VL file sizes are not in the notes, so check `ollama list` on each host. Put the small VLM or a pre-filter on host B and the review model on host A. Running one model across both hosts with llama.cpp RPC is a proof of concept with an explicit security warning, so skip it ([llama.cpp RPC](https://github.com/ggml-org/llama.cpp/tree/master/tools/rpc)).

Simulators do not fit the 4060. **Isaac Sim 6.0** lists a 16 GB minimum and names an RTX 4080 as the minimum GPU, so the 4060 is out and the 4090 Laptop is unverified ([Isaac Sim requirements](https://docs.isaacsim.omniverse.nvidia.com/latest/installation/requirements.html)). **Wan 2.1 1.3B** is Apache-2.0 and its official README gives **8.19 GB** of VRAM, which the 4060 cannot hold beside the resident model, so run it on host A only, and only for plausibility clips, never as labels ([Wan 2.1](https://github.com/Wan-Video/Wan2.1)).

## Simulation tests plumbing, and real labels test detection

Simulators help with load and with state logic, not with detection accuracy. **MediaMTX** is MIT-licensed and can loop real footage as RTSP streams; vary the start offset per camera so the loop boundaries do not repeat identical frames ([MediaMTX](https://github.com/bluenviron/mediamtx)). The replay tests decode, tracking and storage, and it tells you how many cameras one host can sustain.

For scene-level simulation, **CARLA** has MIT code and CC-BY assets, but its pedestrians cannot be redistributed outside the shipped executable, and no climbing animation was found ([CARLA](https://github.com/carla-simulator/carla)). **PeopleSansPeople** is an open Unity generator with 2D and 3D boxes and keypoints, but it is built on old Unity versions and its license is unverified ([arXiv 2112.09290](https://arxiv.org/pdf/2112.09290)). **MOTSynth** and **JTA** give dense person tracks, but JTA is non-commercial and needs GTA V. Sim-only models transfer imperfectly. A 2026 UnrealEvent study found that most of the gain came from the small real subset, not the synthetic pretraining ([arXiv 2611.23078](https://arxiv.org/pdf/2611.23078)). Report any sim-trained result only next to a real labeled score.

## A plan that measures before it buys

The ranking follows from the dependency chain. The VLM measurement blocks any model choice, and the labeled set blocks any metric.

| Priority | Step | Exit check |
|---|---|---|
| 1 | For each qwen tag, run `ollama show` and record `thinking.values`. Run about 50 requests per cell of Instruct vs Thinking, `think` off vs `reasoning_effort=none`, and schema on vs off | Empty-response rate and schema-valid rate reported separately; cause named for each failure |
| 2 | Sweep UCA's six clips at 320x240 and 640x480, with `num_ctx` raised to fit | Recall and prompt tokens per configuration; resolution choice recorded |
| 3 | Read the MEVA license text. Pull a clip subset and label climb, entry, door access and tamper, plus hard negatives (people at fences, carrying bags, reaching) | Per-type counts and negatives; labels reviewed by a second person |
| 4 | Run Frigate 0.18.x on host A, recording only, then detection on one camera. Capture MQTT samples | Recording stable; sample payloads saved; track comparison against Vesta |
| 5 | Score NWPU climb clips for recall (internal) and CHAD footage for alerts per camera-hour | Alerts per camera-hour on negatives reported with the event matching rule fixed in advance |
| 6 | MediaMTX replay across camera counts on each host | Sustained camera count and CPU/GPU load recorded |

Before anything ships, check the licenses that could block it. The detector is an Ultralytics YOLO model, and Roboflow's license page lists YOLOv8 under AGPL-3.0 ([Roboflow licensing](https://inference.roboflow.com/quickstart/licensing)), so confirm the terms for the weights Vesta actually runs. Also resolve UCF-Crime and UCA, XD-Violence (no license stated) and the MEVA text.

## Conclusion

The bottleneck is evaluation, not the model roster. No public set labels forceful access or tampering, so Vesta's accuracy claims will rest on its own labels, and MEVA is the cheapest base that fits fixed-camera use. The 0/8 result does not rank qwen2.5vl against qwen3-vl, because it mixes parse failures, truncation and resolution, and each one is cheap to isolate.

Frigate is worth adopting for what it does well, which is recording and a documented event feed, and it does not replace the review layer. Its detection doubles GPU contention on host A, so it earns a detector role only after a shadow comparison. The hardware split is clear: host A carries the 8B review model, and host B carries a 2B model or a pre-filter, because the 4060 cannot hold anything larger beside its resident model.
