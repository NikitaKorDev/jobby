"""Resume tailoring: DOCX edits, the no-new-facts guard and the queue worker."""

from .guard import Guard
from .naming import resume_file_name
from .tailor import TailorError, TailorResult, listing_context, tailor_resume
from .worker import ResumeWorker, make_tailor_fn

__all__ = [
    "Guard",
    "ResumeWorker",
    "TailorError",
    "TailorResult",
    "listing_context",
    "make_tailor_fn",
    "resume_file_name",
    "tailor_resume",
]
