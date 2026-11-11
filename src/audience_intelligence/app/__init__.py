"""Walking-skeleton application for persisted multi-source research."""

from .database import Database
from .service import ResearchService

__all__ = ["Database", "ResearchService"]
