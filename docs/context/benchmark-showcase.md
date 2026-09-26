# Benchmark results page

`/benchmarks` is a read-only, curated example page, linked from the dashboard.
It shows a recorded source clip with the configured boundary overlay, a link to
the actual saved detector evidence, measured replay results, and known failures.
It is separate from live camera state and the qualification decision.

The initial example uses the MEVA G336 source interval 75–100 seconds. The
clear crossing was detected on two real-detector development replays, with
conservative visible-browser delivery bounds of 3.30 and 3.42 seconds. These
repeat one physical episode. The obstructed development case is also shown as
missed. Overall qualification remains incomplete. See
[crossing diagnostics](crossing-diagnostics.md) for the underlying run records.

## Publishing a reviewed example

The app reads `report.json` under `BEHAVIOR_BENCHMARK_ROOT`, defaulting to
`<behavior runtime>/benchmark-showcase`. Media and the curated report remain
outside git. The report includes only:

- `hero`: title, description, video asset ID, optional evidence asset ID,
  normalized line endpoints, and crossing time in source-clip seconds.
- `assets`: stable asset IDs mapped to relative media filenames in that root.
- `runs`: labels, outcomes, hit/expected counts, delivery bounds (null when
  unmeasured), and explanatory notes.
- `overall`: qualification state and a statement of the evidence limits.
- `dataset`: attribution and the publisher source URL.

Copy only the selected public media into the showcase root. Do not point it at
a dataset tree, private uploads, a database directory, or raw diagnostic traces.
The media endpoint uses an allowlist and supports byte ranges for browser seeking.
The application's existing access policy applies to the page and its media.
No new public listener, external hosting, or camera capture is introduced.

The initial report values were checked against local `score.json` and
`predictions.json` artifacts for `clear-g336-640`, `clear-g336-640-repeat`, and
`trace-g336-baseline`. The source clip SHA-256 is
`76de1382c59fe1f4ddd495320c71e6330a93a10e1dc12e9471773cbe4c4cbc20`.
The evidence is the repeat run's saved event clip, not a generated simulation.
