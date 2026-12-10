"""Application dependency container (singleton services for FastAPI routes)."""

from __future__ import annotations

from app.config import SettingsManager, settings_manager
from app.db.database import Database
from app.db.repository import MeetingRepository
from app.pipeline.session_manager import MeetingSessionManager


class AppContainer:
    def __init__(self, db: Database | None = None, sm: SettingsManager | None = None) -> None:
        self.db = db or Database()
        self.repo = MeetingRepository(self.db)
        self.settings_mgr = sm or settings_manager
        self.session_mgr = MeetingSessionManager(self.repo, self.settings_mgr)


_container: AppContainer | None = None


def get_container() -> AppContainer:
    global _container
    if _container is None:
        _container = AppContainer()
    return _container


def set_container(container: AppContainer) -> None:
    global _container
    _container = container
