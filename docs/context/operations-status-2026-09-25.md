# Operations status — 2026-09-25

The primary compute host `software@100.64.0.7` is reachable. Its Vesta web,
inference, and boundary collector user services are active and enabled. The web
service is bound to `127.0.0.1:33263`; the client accesses it through an SSH
localhost tunnel. `/review`, `/benchmarks`, and both benchmark annotation
endpoints returned HTTP 200. The web API reported a live worker and healthy
storage.

The host currently has **zero configured cameras**. An active collector service
therefore does not mean that a camera is streaming. The database contained 26
videos (23 done, three error) and 28 jobs (24 done, four error). The four
failed jobs date from September 15–16; none was queued or processing at this
check. They remain visible as historical failures and were not reset.

The local fast suite passed 249 tests. This is a software check. The benchmark
page still reports `qualified: false`; there is no demonstrated target-camera
accuracy or theft recognition. The existing review workflow remains advisory
and requires a human decision.

The local checkout and host have some deliberate version differences. The
host's web entry point and review page preserve earlier host-specific behavior;
the local checkout also contains replay-source and qualification work that was
not deployed in full. Do not copy the whole local working tree over the host
without reviewing that difference and protecting the host database. The
working tree contains prior uncommitted work.

From this computer, `./scripts/open-review.sh` creates or reuses the SSH
tunnel, verifies `/api/system`, and opens the dashboard. It does not configure
a camera, change the collector state, or expose a public port.
