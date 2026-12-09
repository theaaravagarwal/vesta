"""Durable, upload-only temporal review service.

The module deliberately has no import-time model loading or camera access.  A
single :class:`BehaviorWorker` owns queued work and (when enabled) model use.

Implementation lives in submodules; this package re-exports the names that
tests, scripts and ``gunicorn "behavior:create_app()"`` import from it.
"""

from __future__ import annotations

import os
import subprocess  # noqa: F401  (tests patch ``behavior.subprocess.run``)
from pathlib import Path

from flask import Blueprint, Flask, redirect, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from .access import TailscaleAccess
from .alerts import AlertSender
from .analyzer import EVENT_POLICY, TemporalAnalyzer  # noqa: F401
from .boundary import CameraSecrets
from .capture import CameraQueue, CameraQueueLimits
from .common import _valid_scene, json_error  # noqa: F401
from .routes_boundary import register_boundary_routes, register_live_routes
from .routes_review import MAX_UPLOAD_BYTES, register_review_routes
from .store import Store
from .worker import (  # noqa: F401
    CONFIG_VERSION,
    BehaviorWorker,
    _candidate_rejection_reason,
    _has_non_routine_evidence,
    _merge,
    _starts,
    config_version,
)


def create_app(config: dict | None = None) -> Flask:
    config = config or {}
    access = TailscaleAccess.from_config(config)
    root = Path(config.get("BEHAVIOR_RUNTIME", Path("runtime") / "behavior"))
    store = config.get("BEHAVIOR_STORE") or Store(root)
    worker = BehaviorWorker(store, config.get("BEHAVIOR_ANALYZER"))
    alerts = AlertSender(store, config)
    camera_limits = CameraQueueLimits(
        global_pending=int(config.get("BEHAVIOR_CAMERA_GLOBAL_PENDING", 8)),
        per_camera_pending=int(config.get("BEHAVIOR_CAMERA_PER_CAMERA_PENDING", 2)),
        retry_after_s=int(config.get("BEHAVIOR_CAMERA_RETRY_AFTER_S", 10)),
    )
    camera_queue = CameraQueue(store, camera_limits)
    secret_root = Path(config.get("BEHAVIOR_BOUNDARY_SECRETS_DIR", os.getenv(
        "BEHAVIOR_BOUNDARY_SECRETS_DIR", str(store.root / "camera-secrets")
    )))
    boundary_secrets = CameraSecrets(secret_root)
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        BEHAVIOR_STORE=store,
        BEHAVIOR_WORKER=worker,
        BEHAVIOR_ALERTS=alerts,
        BEHAVIOR_CAMERA_QUEUE=camera_queue,
        BEHAVIOR_BOUNDARY_SECRETS=boundary_secrets,
        BEHAVIOR_TAILSCALE_ACCESS=access,
        BEHAVIOR_BOUNDARY_YOLO_MODEL=config.get("BEHAVIOR_BOUNDARY_YOLO_MODEL", os.getenv("BEHAVIOR_BOUNDARY_YOLO_MODEL", "")),
        BEHAVIOR_BOUNDARY_DETECTOR_CONFIG=config.get("BEHAVIOR_BOUNDARY_DETECTOR_CONFIG"),
    )

    @app.before_request
    def require_tailscale_identity():
        if access.denial_reason(request):
            # Do not reveal whether a login header was absent, malformed, or
            # simply belongs to a different tailnet user.
            return json_error("not authorized", 403)

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_):
        return json_error("video too large", 413)

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return json_error(exc.description, exc.code or 500)

    @app.errorhandler(Exception)
    def internal_error(exc):
        # Log the traceback; never send exception text (paths, SQL) to a client.
        app.logger.error("unhandled error on %s %s", request.method, request.path, exc_info=exc)
        return json_error("internal error", 500)

    bp = behavior_blueprint(store, worker, camera_queue, boundary_secrets)
    app.register_blueprint(bp)

    from .saved_annotations import register_saved_annotations
    register_saved_annotations(app, store)
    from .fence_setup import register_fence_setup
    register_fence_setup(app, store, worker)

    from .faces import register_staff_faces
    register_staff_faces(app, store)

    from .site_map import register_site_map
    register_site_map(app, Path(config.get("BEHAVIOR_SITE_MAP_ROOT", os.getenv("BEHAVIOR_SITE_MAP_ROOT", "runtime/meva"))))

    from .site_links import register_site_links
    register_site_links(app, Path(config.get("BEHAVIOR_SITE_MAP_ROOT", os.getenv("BEHAVIOR_SITE_MAP_ROOT", "runtime/meva"))))

    from .benchmark_showcase import register_benchmark_showcase

    register_benchmark_showcase(app, Path(config.get(
        "BEHAVIOR_BENCHMARK_ROOT", os.getenv(
            "BEHAVIOR_BENCHMARK_ROOT", str(store.root / "benchmark-showcase")
        )
    )))

    @app.get("/")
    def home():
        return redirect("/review")

    @app.get("/review")
    def review():
        from flask import render_template

        return render_template("review.html")

    if config.get("BEHAVIOR_START_WORKER", True):
        worker.start()
        alerts.start()
    return app



def behavior_blueprint(store: Store, worker: BehaviorWorker, camera_queue: CameraQueue | None = None,
                       boundary_secrets: CameraSecrets | None = None):
    bp = Blueprint("behavior", __name__)

    @bp.errorhandler(ValueError)
    def _invalid_request(exc):
        return json_error(str(exc))

    camera_queue = camera_queue or CameraQueue(store, CameraQueueLimits())
    boundary_secrets = boundary_secrets or CameraSecrets(store.root / "camera-secrets")
    register_boundary_routes(bp, store, boundary_secrets)
    register_live_routes(bp, store)
    register_review_routes(bp, store, worker, camera_queue, boundary_secrets)
    return bp
