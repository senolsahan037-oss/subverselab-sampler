"""Where output goes when the caller does not say.

An explicit environment variable wins. Otherwise a Launchpad checkout (two
levels up) keeps its existing folders, and anywhere else output stays inside
this repository's git-ignored `output/` rather than landing in some parent
folder that happens to be there.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _default(env, launchpad_parts, local_name):
    chosen = os.environ.get(env)
    if chosen:
        return os.path.abspath(os.path.expanduser(chosen))
    shared = os.path.abspath(os.path.join(ROOT, "..", "..", launchpad_parts[0]))
    if os.path.isdir(shared):
        return os.path.join(shared, *launchpad_parts[1:])
    return os.path.join(ROOT, "output", local_name)


def packs_dir():
    return _default("SAMPLER_PACKS_DIR", ("04_Sample_Packs",), "packs")


def chop_project_dir():
    return _default("SAMPLER_CHOP_PROJECT", ("07_Projects", "ChopLab Project"), "ChopLab Project")
