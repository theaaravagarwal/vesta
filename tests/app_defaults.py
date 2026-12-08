"""Test-process defaults for apps built with ``create_app``.

``unittest discover -s tests`` never imports ``tests/__init__.py``, so each test
module that builds the app imports this file. It opts the test process into the
development auth bypass and makes Flask test clients send the
``Sec-Fetch-Site: same-origin`` header a browser sends, so mutating requests
pass the CSRF guard. CSRF tests remove the header explicitly.
"""

import os

from flask import Flask
from flask.testing import FlaskClient

os.environ.setdefault("VESTA_DEV_NO_AUTH", "1")


class SameOriginClient(FlaskClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.environ_base["HTTP_SEC_FETCH_SITE"] = "same-origin"


Flask.test_client_class = SameOriginClient
