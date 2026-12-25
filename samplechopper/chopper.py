"""One record in, chops on disk out -- and a record of what refused to happen.

The order matters. The hash and the ledger are checked BEFORE the file is
loaded, because loading and beat-tracking a six-minute transfer is the whole
cost of this tool and doing it to discover there is nothing to do is how a
"keep chopping" loop turns into a space heater.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import zlib

import numpy as np

from .grid import file_hash, load_source
from .project import ChopProject
from .techniques import TECHNIQUES

from samplereader.read import read_file

DEFAULT_BUDGET = 8


@dataclass
class SourceReport:
    path: Path
    source_hash: str
    status: str  # "chopped" | "already" | "unreadable"
    error: str | None = None
    techniques: dict[str, object] = field(default_factory=dict)
    written: list[Path] = field(default_factory=list)
    dropped_silent: int = 0

    @property
    def chop_count(self) -> int:
        return len(self.written)


def chop_source(
    path: str | Path,
    project: ChopProject,
    technique_ids: list[str] | None = None,
    budget: int = DEFAULT_BUDGET,
    stem_dirs: list[Path] | None = None,
    redo: bool = False,
) -> SourceReport:
    path = Path(path)
    wanted = list(technique_ids or TECHNIQUES.keys())
    digest = file_hash(path)

    done = set() if redo else project.done_pairs()
    todo = [tid for tid in wanted if (digest, tid) not in done]
    if not todo:
        return SourceReport(path=path, source_hash=digest, status="already")

    reading = read_file(path)
    if not reading.ok:
        project.record_unreadable(path, digest, reading.error or "unreadable")
        return SourceReport(path=path, source_hash=digest, status="unreadable",
                            error=reading.error)

    source = load_source(path, reading)
    if source is None:
        project.record_unreadable(path, digest, "decode failed after header read")
        return SourceReport(path=path, source_hash=digest, status="unreadable",
                            error="decode failed after header read")

    report = SourceReport(path=path, source_hash=digest, status="chopped")
    for technique_id in todo:
        technique = TECHNIQUES[technique_id]
        # Seeded per technique so adding a technique later cannot change the
        # output of the ones already on disk. crc32 rather than hash(): Python
        # randomises string hashes per process, which would make "already
        # chopped" mean a different file on the next run.
        rng = np.random.default_rng(int(digest, 16) ^ zlib.crc32(technique_id.encode()))
        if technique_id == "vocal_chop":
            result = technique.build(source, rng, budget, stem_dirs=stem_dirs)
        else:
            result = technique.build(source, rng, budget)

        report.dropped_silent += result.dropped_silent
        if result.skipped:
            report.techniques[technique_id] = {"skipped": result.skipped}
            continue
        if not result.chops:
            report.techniques[technique_id] = {"skipped": "produced_nothing_usable",
                                               "dropped_silent": result.dropped_silent}
            continue
        for chop in result.chops:
            report.written.append(project.write_chop(source, chop))
        report.techniques[technique_id] = {"chops": len(result.chops),
                                           "dropped_silent": result.dropped_silent}

    project.record_source(source, report.techniques)
    return report
