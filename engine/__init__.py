"""Sampler engine. The code now lives in Loom (~/Desktop/Loom/SampleAgent/sampler_engine)
where the MCP's crate_* tools run it; this package redirects to that single copy."""
import os as _os

_LOOM_COPY = _os.path.join(_os.path.expanduser(_os.environ.get("LOOM_DIR", "~/Desktop/Loom")), "SampleAgent", "sampler_engine")
if not _os.path.isdir(_LOOM_COPY):
    raise ImportError(f"the sampler engine now lives in Loom; not found at {_LOOM_COPY} (set LOOM_DIR)")
__path__ = [_LOOM_COPY]

from . import compat  # noqa: F401,E402  (must run before librosa is imported)

__all__ = ["compat", "fetch", "analyze", "chop", "write"]
