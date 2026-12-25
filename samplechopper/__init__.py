"""sample-chopper -- chop what sample-reader measured, into a Live project."""
from .grid import Source, load_source, file_hash, cut, fade, transients
from .techniques import TECHNIQUES, Chop, Result, Technique
from .project import ChopProject, slugify
from .chopper import chop_source, SourceReport, DEFAULT_BUDGET

__version__ = "0.1.0"
__all__ = [
    "Source", "load_source", "file_hash", "cut", "fade", "transients",
    "TECHNIQUES", "Chop", "Result", "Technique",
    "ChopProject", "slugify",
    "chop_source", "SourceReport", "DEFAULT_BUDGET",
]
