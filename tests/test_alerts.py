import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from behavior import Store, create_app
import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)

TOKEN = "tk_secret_token_value"
TOPIC = "vesta-private-topic-abc123"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
CAM = "cam_frontgate01"
FORBIDDEN = ("threat", "intruder", "suspect", "%", "probability")


class FakeNtfy(BaseHTTPRequestHandler):
    responses: list = []
    received: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        FakeNtfy.received.append({"path": self.path, "headers": dict(self.headers), "body": body})
        code, headers = FakeNtfy.responses.pop(0) if FakeNtfy.responses else (200, {})
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(b'{"id":"x"}')

    def log_message(self, *args):
        pass


class AlertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNtfy)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/{TOPIC}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeNtfy.responses, FakeNtfy.received = [], []
        self.temp = Path(tempfile.mkdtemp())
        self.store = Store(self.temp)

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def app(self, **config):
        app = create_app({"BEHAVIOR_STORE": self.store, "BEHAVIOR_START_WORKER": False, **config})
        return app, app.config["BEHAVIOR_ALERTS"]

    def configured(self, **config):
        return self.app(VESTA_NTFY_URL=self.url, VESTA_NTFY_TOKEN=TOKEN,
                        BEHAVIOR_TAILSCALE_CANONICAL_ORIGIN="https://vesta.mesh.example", **config)

    def outbox(self, event_id, camera=None, created="2026-12-08T11:59:00Z", action="climbing"):
        self.store.insert("outbox", {"id": f"o-{event_id}", "event_id": event_id, "created_at": created,
                                     "status": "pending_integration", "action": action, "camera_id": camera})

    def boundary_event(self, event_id, session="sess_live", is_test=0, source="rtsp", paused=0):
        self.store.boundary_status(CAM, state="running", source_kind=source, alerts_paused=bool(paused))
        self.store.run("INSERT OR IGNORE INTO boundary_sessions (id,camera_id,epoch,started_at,state,is_test) VALUES (?,?,0,?,?,?)",
                       (session, CAM, "2026-12-08T11:00:00Z", "running", is_test))
        self.store.run("INSERT INTO boundary_event_provenance (event_id,camera_id,session_id,epoch,sequence,view_revision_id,line_id,"
                       "track_id,direction,source_started_at_s,source_observed_at_s,published_at_s,pre_frames,post_frames,tracker_model) "
                       "VALUES (?,?,?,0,0,'r','l','t','in',0,0,0,'[]','[]','m')", (event_id, CAM, session))
        self.outbox(event_id, camera=CAM, action="boundary_entry")

    def assert_safe(self, request):
        text = (request["body"] + request["headers"]["Title"]).lower()
        self.assertFalse([word for word in FORBIDDEN if word in text], text)

    def row(self, event_id):
        return self.store.one("SELECT * FROM outbox WHERE event_id=?", (event_id,))

    def test_unconfigured_stays_pending_and_test_route_400(self):
        app, sender = self.app()
        self.outbox("e1")
        sender.drain_once(NOW)
        self.assertEqual(self.row("e1")["status"], "pending_integration")
        client = app.test_client()
        self.assertEqual(client.post("/api/outbox/test").status_code, 400)
        alerts = client.get("/api/system").get_json()["alerts"]
        self.assertEqual((alerts["channel"], alerts["configured"], alerts["pending"]), ("none", False, 1))
        self.assertEqual(FakeNtfy.received, [])

    def test_invalid_url_rejected(self):
        with self.assertRaisesRegex(ValueError, "VESTA_NTFY_URL"):
            self.app(VESTA_NTFY_URL="ftp://example/topic")

    def test_success_marks_sent_with_safe_wording(self):
        app, sender = self.configured()
        self.outbox("e1")
        sender.drain_once(NOW)
        row = self.row("e1")
        self.assertEqual((row["status"], row["attempts"], row["sent_at"]), ("sent", 1, "2026-12-08T12:00:00Z"))
        request = FakeNtfy.received[0]
        self.assertEqual(request["path"], f"/{TOPIC}")
        self.assertEqual(request["headers"]["Title"], "Vesta: candidate needs review")
        self.assertEqual(request["headers"]["Priority"], "high")
        self.assertEqual(request["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(request["headers"]["Click"], "https://vesta.mesh.example/review?workspace=review&event=e1")
        self.assertIn("possible climbing (advisory, unreviewed)", request["body"])
        self.assert_safe(request)
        items = app.test_client().get("/api/outbox").get_json()["items"]
        self.assertEqual({items[0][k] for k in ("kind", "status")}, {"candidate", "sent"})
        self.assertIn("last_error", items[0])

    def test_500_backs_off_then_fails_and_never_leaks_secrets(self):
        _, sender = self.configured(VESTA_ALERT_MAX_ATTEMPTS=3)
        FakeNtfy.responses = [(500, {})] * 3
        self.outbox("e1")
        with self.assertLogs("behavior.alerts", "INFO") as logs:
            sender.drain_once(NOW)
            row = self.row("e1")
            self.assertEqual((row["status"], row["attempts"], row["last_error"]), ("retrying", 1, "HTTP 500"))
            self.assertEqual(row["next_attempt_at"], "2026-12-08T12:00:30Z")
            sender.drain_once(NOW + timedelta(seconds=10))  # not yet due
            self.assertEqual(len(FakeNtfy.received), 1)
            sender.drain_once(NOW + timedelta(seconds=30))
            self.assertEqual(self.row("e1")["next_attempt_at"], "2026-12-08T12:01:30Z")
            sender.drain_once(NOW + timedelta(seconds=90))
        row = self.row("e1")
        self.assertEqual((row["status"], row["attempts"], row["next_attempt_at"]), ("failed", 3, None))
        stored = " ".join(str(v) for v in tuple(row))
        for secret in (TOKEN, TOPIC):
            self.assertNotIn(secret, "\n".join(logs.output))
            self.assertNotIn(secret, stored)

    def test_429_honors_retry_after(self):
        _, sender = self.configured()
        FakeNtfy.responses = [(429, {"Retry-After": "7"})]
        self.outbox("e1")
        sender.drain_once(NOW)
        row = self.row("e1")
        self.assertEqual((row["status"], row["next_attempt_at"]), ("retrying", "2026-12-08T12:00:07Z"))

    def test_redirect_is_a_failure(self):
        _, sender = self.configured()
        FakeNtfy.responses = [(302, {"Location": "/elsewhere"})]
        self.outbox("e1")
        sender.drain_once(NOW)
        self.assertEqual(self.row("e1")["status"], "retrying")
        self.assertEqual(len(FakeNtfy.received), 1)

    def test_camera_cooldown_suppresses_and_uploads_are_not_cooled(self):
        _, sender = self.configured(VESTA_ALERT_COOLDOWN_S=60)
        self.outbox("c1", camera=CAM, created="2026-12-08T11:59:00Z")
        self.outbox("c2", camera=CAM, created="2026-12-08T11:59:01Z")
        self.outbox("u1", created="2026-12-08T11:59:02Z")
        self.outbox("u2", created="2026-12-08T11:59:03Z")
        sender.drain_once(NOW)
        self.assertEqual(self.row("c1")["status"], "sent")
        self.assertEqual((self.row("c2")["status"], self.row("c2")["last_error"]), ("suppressed", "cooldown"))
        self.assertEqual((self.row("u1")["status"], self.row("u2")["status"]), ("sent", "sent"))
        self.outbox("c3", camera=CAM, created="2026-12-08T11:59:04Z")
        sender.drain_once(NOW + timedelta(seconds=61))
        self.assertEqual(self.row("c3")["status"], "sent")

    def test_review_findings_backlog_start_window_and_old_replay_id(self):
        _, sender = self.configured()
        # Enabling ntfy must not page an old backlog.
        self.outbox("old1", created="2026-12-08T10:00:00Z")
        # A camera that was just started has not reported yet: no stale alert.
        self.store.boundary_set_desired(CAM, "running")
        self.store.run("UPDATE boundary_cameras SET desired_updated_at=?", ("2026-12-08T11:59:50Z",))
        self.store.boundary_status(CAM, state="running")
        self.store.run("UPDATE boundary_collector_status SET last_heartbeat_at=?", ("2026-12-01T00:00:00Z",))
        sender.drain_once(NOW)
        self.assertEqual((self.row("old1")["status"], self.row("old1")["last_error"]), ("suppressed", "stale backlog"))
        self.assertEqual(self.store.one("SELECT count(*) FROM outbox WHERE kind='camera_stale'")[0], 0)
        # Switching from a replay asset back to RTSP clears the old replay id.
        self.store.boundary_status(CAM, state="running", source_kind="replay", replay_asset_id="asset1")
        self.store.boundary_status(CAM, state="running", source_kind="rtsp")
        self.assertIsNone(self.store.one("SELECT replay_asset_id FROM boundary_collector_status WHERE camera_id=?", (CAM,))[0])

    def test_uploads_from_one_video_share_a_cooldown(self):
        _, sender = self.configured(VESTA_ALERT_COOLDOWN_S=60)
        for eid in ("v1a", "v1b"):
            self.store.run("INSERT INTO events (id,video_id) VALUES (?,?)", (eid, "vid1"))
            self.outbox(eid)
        sender.drain_once(NOW)
        self.assertEqual(self.row("v1a")["status"], "sent")
        self.assertEqual((self.row("v1b")["status"], self.row("v1b")["last_error"]), ("suppressed", "cooldown"))

    def test_live_boundary_event_sent_with_monitor_link(self):
        _, sender = self.configured()
        self.boundary_event("b1")
        sender.drain_once(NOW)
        self.assertEqual(self.row("b1")["status"], "sent")
        self.assertIn(f"{CAM}: possible boundary entry", FakeNtfy.received[0]["body"])
        self.assertIn("workspace=monitor", FakeNtfy.received[0]["headers"]["Click"])

    def test_test_session_event_suppressed(self):
        _, sender = self.configured()
        self.boundary_event("b1", session="tsess_x", is_test=1)
        sender.drain_once(NOW)
        self.assertEqual((self.row("b1")["status"], self.row("b1")["last_error"]), ("suppressed", "test or replay session"))
        self.assertEqual(FakeNtfy.received, [])

    def test_replay_source_event_suppressed(self):
        _, sender = self.configured()
        self.boundary_event("b1", source="replay")
        sender.drain_once(NOW)
        self.assertEqual((self.row("b1")["status"], self.row("b1")["last_error"]), ("suppressed", "test or replay session"))
        self.assertEqual(FakeNtfy.received, [])

    def test_alerts_paused_event_suppressed(self):
        _, sender = self.configured()
        self.boundary_event("b1", paused=1)
        sender.drain_once(NOW)
        self.assertEqual((self.row("b1")["status"], self.row("b1")["last_error"]), ("suppressed", "alerts paused"))
        self.assertEqual(FakeNtfy.received, [])

    def test_camera_chunk_events_use_video_source_for_cooldown(self):
        _, sender = self.configured()
        for eid in ("k1", "k2"):
            self.store.run("INSERT INTO events (id,video_id,action,review_status) VALUES (?,?,'climbing','unreviewed')", (eid, f"v{eid}"))
            self.store.run("INSERT INTO video_sources (video_id,source_kind,camera_id) VALUES (?,'camera',?)", (f"v{eid}", CAM))
            self.outbox(eid)
        sender.drain_once(NOW)
        self.assertEqual((self.row("k1")["status"], self.row("k1")["camera_id"]), ("sent", CAM))
        self.assertEqual(self.row("k2")["status"], "suppressed")
        self.assertIn("workspace=review&video=vk1&event=k1", FakeNtfy.received[0]["headers"]["Click"])

    def test_reviewed_event_not_announced_as_unreviewed(self):
        _, sender = self.configured()
        self.store.run("INSERT INTO events (id,video_id,action,review_status) VALUES ('e1','v','climbing','dismissed')")
        self.outbox("e1")
        sender.drain_once(NOW)
        self.assertEqual((self.row("e1")["status"], self.row("e1")["last_error"]), ("suppressed", "already reviewed"))
        self.assertEqual(FakeNtfy.received, [])

    def test_stale_camera_row_once_per_episode(self):
        _, sender = self.configured()
        self.store.boundary_set_desired(CAM, "running")
        self.store.run("UPDATE boundary_cameras SET desired_updated_at=?", ("2026-12-08T11:50:00Z",))
        self.store.boundary_status(CAM, state="running")
        beat = "2026-12-08T11:59:00Z"
        self.store.run("UPDATE boundary_collector_status SET last_heartbeat_at=?", (beat,))
        sender.drain_once(NOW)
        sender.drain_once(NOW + timedelta(seconds=30))
        rows = self.store.all("SELECT * FROM outbox WHERE kind='camera_stale'")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["status"], rows[0]["camera_id"]), ("sent", CAM))
        request = FakeNtfy.received[0]
        self.assertEqual(request["headers"]["Title"], "Vesta: camera not reporting")
        self.assertEqual(request["headers"]["Priority"], "default")
        self.assertEqual(request["body"], f"{CAM} has not reported for 60 s. "
                                          "Live monitoring and alerts for this camera are paused.")
        self.assertEqual(request["headers"]["Click"], f"https://vesta.mesh.example/review?workspace=monitor&camera={CAM}")
        self.assert_safe(request)
        # The camera reports again, then falls silent: a new episode.
        self.store.run("UPDATE boundary_collector_status SET last_heartbeat_at=?", ("2026-12-08T12:05:00Z",))
        sender.drain_once(NOW + timedelta(minutes=5, seconds=5))
        self.assertEqual(self.store.one("SELECT count(*) FROM outbox WHERE kind='camera_stale'")[0], 1)
        sender.drain_once(NOW + timedelta(minutes=6))
        self.assertEqual(self.store.one("SELECT count(*) FROM outbox WHERE kind='camera_stale'")[0], 2)

    def test_tamper_notice_bypasses_cooldown_and_pause(self):
        _, sender = self.configured()
        self.boundary_event("e1", paused=1)
        self.store.insert("outbox", {"id": "t1", "event_id": f"tamper:{CAM}:1", "created_at": "2026-12-08T11:59:30Z",
                                     "status": "pending_integration", "action": "camera_tamper",
                                     "kind": "camera_tamper", "camera_id": CAM})
        sender.drain_once(NOW)
        self.assertEqual(self.store.one("SELECT status FROM outbox WHERE id='t1'")[0], "sent")
        request = [r for r in FakeNtfy.received if r["headers"]["Title"] == "Vesta: camera view needs review"][0]
        self.assertEqual(request["body"], f"{CAM}: camera view may be obstructed or moved; needs review.")
        self.assert_safe(request)

    def test_stopped_camera_is_not_reported_stale(self):
        _, sender = self.configured()
        self.store.boundary_status(CAM, state="stopped")
        self.store.run("UPDATE boundary_collector_status SET last_heartbeat_at='2026-12-08T10:00:00Z'")
        sender.drain_once(NOW)
        self.assertEqual(self.store.one("SELECT count(*) FROM outbox")[0], 0)

    def test_send_test_route_and_system_summary(self):
        app, _ = self.configured()
        client = app.test_client()
        response = client.post("/api/outbox/test")
        self.assertEqual(response.get_json(), {"ok": True, "status_code": 200})
        self.assertEqual(FakeNtfy.received[0]["headers"]["Title"], "Vesta test alert")
        self.assert_safe(FakeNtfy.received[0])
        FakeNtfy.responses = [(500, {})]
        response = client.post("/api/outbox/test")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn(TOPIC, response.get_data(as_text=True))
        alerts = client.get("/api/system").get_json()["alerts"]
        self.assertEqual((alerts["channel"], alerts["configured"]), ("ntfy", True))


if __name__ == "__main__":
    unittest.main()
