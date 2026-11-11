"""Production-oriented retained-comment research funnel.

The package deliberately contains no import-time credential loading or network work.
Live services are reached only through explicitly constructed adapters.
"""

from .config import ProductionConfig
from .models import ResearchRequest
from .runner import ProductionRunner

__all__ = ["ProductionConfig", "ProductionRunner", "ResearchRequest"]
