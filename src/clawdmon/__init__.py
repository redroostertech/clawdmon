"""clawdmon — AI-native debugging.

Watch logs / capture errors -> normalize -> dedupe -> diagnose with an LLM ->
write a markdown report (free) and, on the Pro tier, open a ticket and an
autonomous fix PR.
"""
from .config import Config
from .diagnose import Diagnosis, diagnose
from .engine import Engine, ProcessResult
from .fingerprint import fingerprint, short_title
from .schema import Breadcrumb, ErrorEvent, Frame

__version__ = "1.0.0"

__all__ = [
    "Config",
    "Diagnosis",
    "diagnose",
    "Engine",
    "ProcessResult",
    "fingerprint",
    "short_title",
    "Breadcrumb",
    "ErrorEvent",
    "Frame",
    "__version__",
]
