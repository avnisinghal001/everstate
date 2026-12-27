"""HTTP driving adapter: FastAPI app, authentication, /api/v2 routes and the dashboard."""

from .app import create_app

__all__ = ["create_app"]
