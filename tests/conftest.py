"""Suite-wide isolation: tests never see the developer's cloud credentials or Cloud Run."""

import os

import pytest

# A developer's .env must not point tests at real infrastructure.
for _name in ("K_SERVICE", "EVERSTATE_PROFILE", "EVERSTATE_STORE", "EVERSTATE_INDEX", "EVERSTATE_CACHE",
              "EVERSTATE_EVENTS", "EVERSTATE_DIRECTORY", "EVERSTATE_EMBEDDER", "EVERSTATE_LLM"):
    os.environ.pop(_name, None)


@pytest.fixture(autouse=True)
def _no_cloud_run(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
