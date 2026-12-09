"""ntfy delivery for the notification outbox.

Producers insert outbox rows as ``pending_integration``.  When a ntfy topic URL
is configured, :class:`AlertSender` posts advisory "needs review" notices and
records ``sent`` only after a confirmed 2xx.  Without a URL nothing is sent and
rows stay ``pending_integration``.  Status vocabulary: pending_integration,
retrying, sent, failed, suppressed (per-camera cooldown or already reviewed).
"""

from __future__ import annotations

import logging
import os
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit


log = logging.getLogger(__name__)

BATCH = 10
BASE_BACKOFF_S = 30
POLL_S = 5
TIMEOUT_S = 10
STALE_S = 15  # matches heartbeat_stale in store_boundary.boundary_camera
BACKLOG_CUTOFF_S = 600  # rows older than this when first seen are not paged (e.g. ntfy just enabled)


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect would turn the POST into a GET (200, nothing published) and
    # forward the Authorization header, so any 3xx counts as a failure.
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class AlertSender:
    def __init__(self, store, config: dict | None = None):
        config = config or {}

        def setting(name, default=""):
            return str(config.get(name, os.getenv(name, default)) or "").strip()

        self.store = store
        self.url = setting("VESTA_NTFY_URL")
        self.token = setting("VESTA_NTFY_TOKEN")
        self.cooldown_s = float(setting("VESTA_ALERT_COOLDOWN_S", "60") or 60)
        self.max_attempts = int(setting("VESTA_ALERT_MAX_ATTEMPTS", "5") or 5)
        self.origin = setting("BEHAVIOR_TAILSCALE_CANONICAL_ORIGIN").rstrip("/")
        if self.url:
            parts = urlsplit(self.url)
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                raise ValueError("VESTA_NTFY_URL must be an http(s) topic URL")
        self.host = urlsplit(self.url).hostname or ""
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def start(self) -> None:
        if not self.configured or (self.thread and self.thread.is_alive()):
            return
        log.info("alert delivery enabled via ntfy host %s", self.host)
        self.thread = threading.Thread(target=self._loop, name="vesta-alerts", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.drain_once()
            except Exception:  # keep the sender alive; the next cycle retries
                log.exception("alert drain failed")

    # --- delivery -----------------------------------------------------------
    def post(self, title: str, body: str, priority: str, tags: str, click: str | None = None):
        """POST one notice. Returns (status_code, retry_after_s, error)."""
        headers = {"Title": title, "Priority": priority, "Tags": tags, "Content-Type": "text/plain; charset=utf-8"}
        if click:
            headers["Click"] = click
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=body.encode("utf-8"), headers=headers, method="POST")
        try:
            with _opener.open(req, timeout=TIMEOUT_S) as response:
                return response.status, None, None
        except urllib.error.HTTPError as exc:
            exc.close()
            retry_after = None
            try:
                retry_after = min(3600, max(0, int(exc.headers.get("Retry-After", ""))))
            except (TypeError, ValueError):
                pass
            return exc.code, retry_after, f"HTTP {exc.code}"
        except Exception as exc:  # never str(exc): it can carry the topic URL
            return None, None, f"network error ({type(exc).__name__})"

    def send_test(self) -> dict:
        status, _, error = self.post("Vesta test alert", "Test notification from Vesta. No event is attached.",
                                     "default", "vesta,test")
        ok = status is not None and 200 <= status < 300
        log.info("test alert to ntfy host %s: %s", self.host, "ok" if ok else error)
        return {"ok": True, "status_code": status} if ok else {"ok": False, "status_code": status, "error": error}

    # --- outbox -------------------------------------------------------------
    def drain_once(self, now: datetime | None = None) -> None:
        if not self.configured:
            return
        now = now or datetime.now(timezone.utc)
        self._record_stale_cameras(now)
        rows = self.store.all(
            "SELECT o.*,p.camera_id AS boundary_camera,vs.camera_id AS source_camera,e.review_status,"
            "v.name AS video_name,e.video_id,bs.is_test,coalesce(cs.source_kind,bc.source_kind) AS live_source,"
            "cs.replay_asset_id,cs.alerts_paused "
            "FROM outbox o LEFT JOIN boundary_event_provenance p ON p.event_id=o.event_id "
            "LEFT JOIN events e ON e.id=o.event_id LEFT JOIN videos v ON v.id=e.video_id "
            "LEFT JOIN video_sources vs ON vs.video_id=e.video_id "
            "LEFT JOIN boundary_sessions bs ON bs.id=p.session_id "
            "LEFT JOIN boundary_cameras bc ON bc.camera_id=coalesce(o.camera_id,p.camera_id,vs.camera_id) "
            "LEFT JOIN boundary_collector_status cs ON cs.camera_id=bc.camera_id "
            "WHERE o.status IN ('pending_integration','retrying') ORDER BY o.created_at,o.id"
        )
        # ponytail: scans every open row in Python (mixed-precision ISO strings
        # don't compare in SQL); add an index/SQL filter if the backlog grows large.
        due = [r for r in rows if not r["next_attempt_at"] or (_parse(r["next_attempt_at"]) or now) <= now]
        for row in due[:BATCH]:
            self._deliver(row, now)

    def _update(self, row_id: str, **values) -> None:
        self.store.run(f"UPDATE outbox SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), row_id))

    def _deliver(self, row, now: datetime) -> None:
        camera = row["camera_id"] or row["boundary_camera"] or row["source_camera"]
        if camera and not row["camera_id"]:
            self._update(row["id"], camera_id=camera)
        if row["kind"] == "camera_stale":
            heartbeat = _parse(row["event_id"].split(":", 2)[2])
            created = _parse(row["created_at"]) or now
            silent = f" for {int((created - heartbeat).total_seconds())} s" if heartbeat else ""
            title, priority, tags = "Vesta: camera not reporting", "default", "vesta,camera-not-reporting"
            body = f"{camera} has not reported{silent}. Live monitoring and alerts for this camera are paused."
            click = f"{self.origin}/review?workspace=monitor&camera={quote(str(camera))}" if self.origin else None
        elif row["kind"] == "camera_tamper":
            title, priority, tags = "Vesta: camera view needs review", "default", "vesta,camera-view"
            body = f"{camera}: camera view may be obstructed or moved; needs review."
            click = f"{self.origin}/review?workspace=monitor&camera={quote(str(camera))}" if self.origin else None
        elif row["attempts"]:
            if row["review_status"] and row["review_status"] != "unreviewed":
                self._update(row["id"], status="suppressed", last_error="already reviewed")
                return
            title, priority, tags, body, click = self._candidate_message(row, camera)
        else:
            # Suppression is decided once, on first sight, from the state at that time.
            created = _parse(row["created_at"])
            if created and (now - created).total_seconds() > BACKLOG_CUTOFF_S:
                self._update(row["id"], status="suppressed", last_error="stale backlog")
                return
            # Supervised test sessions and replayed footage must never page a phone.
            if row["is_test"] or (row["live_source"] or "rtsp") != "rtsp":
                self._update(row["id"], status="suppressed", last_error="test or replay session")
                return
            if row["alerts_paused"]:
                self._update(row["id"], status="suppressed", last_error="alerts paused")
                return
            if row["review_status"] and row["review_status"] != "unreviewed":
                self._update(row["id"], status="suppressed", last_error="already reviewed")
                return
            if self._recently_sent(camera, row["video_id"], now):
                self._update(row["id"], status="suppressed", last_error="cooldown")
                return
            title, priority, tags, body, click = self._candidate_message(row, camera)
        status, retry_after, error = self.post(title, body, priority, tags, click)
        self._record_result(row, now, status, retry_after, error)

    def _candidate_message(self, row, camera):
        label = camera or row["video_name"] or "Uploaded video"
        action = (row["action"] or "observable event").replace("_", " ")
        title, priority, tags = "Vesta: candidate needs review", "high", "vesta,needs-review"
        body = f"{label}: possible {action} (advisory, unreviewed). Open Vesta to review the evidence."
        if not self.origin:
            click = None
        elif row["boundary_camera"]:
            click = f"{self.origin}/review?workspace=monitor&camera={quote(str(camera))}"
        else:
            video = f"&video={quote(str(row['video_id']))}" if row["video_id"] else ""
            click = f"{self.origin}/review?workspace=review{video}&event={quote(str(row['event_id']))}"
        return title, priority, tags, body, click

    def _record_result(self, row, now, status, retry_after, error):
        if status is not None and 200 <= status < 300:
            self._update(row["id"], status="sent", sent_at=_iso(now), attempts=row["attempts"] + 1,
                         last_error=None, next_attempt_at=None)
            return
        attempts = row["attempts"] + 1
        if attempts >= self.max_attempts:
            self._update(row["id"], status="failed", attempts=attempts, last_error=error, next_attempt_at=None)
        else:
            delay = retry_after if retry_after is not None else BASE_BACKOFF_S * 2 ** (attempts - 1)
            self._update(row["id"], status="retrying", attempts=attempts, last_error=error,
                         next_attempt_at=_iso(now + timedelta(seconds=delay)))
        log.warning("alert delivery to ntfy host %s failed (%s), attempt %d", self.host, error, attempts)

    def _recently_sent(self, camera: str | None, video_id: str | None, now: datetime) -> bool:
        if camera:
            rows = self.store.all("SELECT sent_at FROM outbox WHERE kind='candidate' AND status='sent' AND camera_id=?", (camera,))
        elif video_id:
            rows = self.store.all("SELECT o.sent_at FROM outbox o JOIN events e ON e.id=o.event_id "
                                  "WHERE o.kind='candidate' AND o.status='sent' AND e.video_id=?", (video_id,))
        else:
            return False
        cutoff = now - timedelta(seconds=self.cooldown_s)
        return any((_parse(r["sent_at"]) or cutoff) > cutoff for r in rows)

    def _record_stale_cameras(self, now: datetime) -> None:
        """One camera_stale row per silent episode: the row id embeds the last
        heartbeat, so the UNIQUE event_id dedupes until the camera reports again."""
        rows = self.store.all(
            "SELECT c.camera_id,c.desired_updated_at,s.last_heartbeat_at FROM boundary_cameras c "
            "JOIN boundary_collector_status s ON s.camera_id=c.camera_id "
            "WHERE c.desired_state='running' AND c.source_kind='rtsp'"
        )
        for row in rows:
            heartbeat = _parse(row["last_heartbeat_at"])
            started = _parse(row["desired_updated_at"])
            if heartbeat is None or started is None:
                continue
            if (now - max(heartbeat, started)).total_seconds() <= STALE_S:
                continue
            self.store.insert("outbox", {
                "id": uuid.uuid4().hex, "event_id": f"stale:{row['camera_id']}:{row['last_heartbeat_at']}",
                "created_at": _iso(now), "status": "pending_integration", "action": "camera_stale",
                "kind": "camera_stale", "camera_id": row["camera_id"],
            }, or_ignore=True)

    def status(self) -> dict:
        counts = dict(self.store.all("SELECT status,count(*) FROM outbox GROUP BY status"))
        sent = [r["sent_at"] for r in self.store.all("SELECT sent_at FROM outbox WHERE status='sent'") if _parse(r["sent_at"])]
        last = max(sent, key=_parse, default=None)
        return {"channel": "ntfy" if self.configured else "none", "configured": self.configured,
                "pending": counts.get("pending_integration", 0), "retrying": counts.get("retrying", 0),
                "failed": counts.get("failed", 0), "last_sent_at": last}
