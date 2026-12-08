# Live view

A monitoring aid on the Monitor tab. It is not a recording and does not change what the collector stores.

- The collector publishes its latest frame as a JPEG (max 960 px wide, quality 70) to `<runtime>/live/<camera_id>.jpg`, at most `BEHAVIOR_LIVE_FPS` times per second (default 4, clamped 1-10), written atomically.
- Frames are produced only while someone watches. The web routes touch `<camera_id>.watch`; the collector skips publishing when that file is older than 30 s. Each frame overwrites the last one, so nothing accumulates.
- `GET /api/cameras/<id>/live.mjpg` streams the frames as multipart MJPEG. At most 4 streams run at once (503 with `Retry-After` beyond that). A stream ends after 10 minutes or 15 s without a new frame, and the browser reconnects with backoff.
- `GET /api/cameras/<id>/live.jpg` returns the newest frame, or 404 if there is none newer than 15 s.
- The view can lag by a few seconds and a missing frame says nothing about the scene. Present it as unavailable, never as clear.

Unverified: behaviour through Tailscale Serve buffering, and Safari rendering of MJPEG in an `<img>`.
