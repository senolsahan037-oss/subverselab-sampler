# © 2026 Şenol Şahan / SubverseLab
"""Sampler engine: fetch, analyse, chop, score, write."""
from . import compat  # noqa: F401  (must run before librosa is imported)

__all__ = ["compat", "fetch", "analyze", "chop", "write"]
