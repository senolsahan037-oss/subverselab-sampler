"""The chop project: a real Ableton project folder that accumulates.

Why a project folder and not a bare output directory: Live treats a folder as a
project root when it contains an "Ableton Project Info" folder, and everything
under Samples/Imported then shows in the browser as that project's own
material, with Live's own preview and warping. That folder is EMPTY in every
one of the producer's existing projects that was checked -- Live needs the
folder to exist and writes the rest itself -- so making one is a mkdir, not a
guess about a file format.

What is deliberately NOT done here: writing an .als. Ableton's set XML can be
cloned reliably (Presetor's chain_builder does exactly that with device chains)
but it cannot be synthesised from nothing, and there is no donor set for a
project that has no tracks yet. The chops land as files; placing them on a
timeline is a separate job with a separate proof.

The ledger is the part that makes "keep chopping into it" safe. Every source is
recorded by content hash, so the same record under a new name is not chopped
twice, and every technique that refused is recorded with its reason next to the
ones that produced audio.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import re

import numpy as np
import soundfile as sf

from .grid import Source
from .techniques import Chop, TECHNIQUES

PROJECT_INFO_DIR = "Ableton Project Info"
SAMPLES_DIR = Path("Samples") / "Imported"
LEDGER_DIR = "_ledger"

# Turkish characters are legal in a file name and Live shows them correctly,
# but they travel badly through the rest of this stack (zip, git, other
# machines). Names are folded, never truncated silently.
_FOLD = str.maketrans({
    "ç": "c", "Ç": "C", "ğ": "g", "Ğ": "G", "ı": "i", "İ": "I",
    "ö": "o", "Ö": "O", "ş": "s", "Ş": "S", "ü": "u", "Ü": "U",
})
SLUG_MAX = 24


def slugify(name: str) -> str:
    folded = name.translate(_FOLD)
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", folded).strip("-")
    return (cleaned[:SLUG_MAX].rstrip("-") or "source")


# Only linear encodings. libsndfile lists MPEG_LAYER_III among WAV's supported
# subtypes, so asking "can WAV hold this?" says yes for an MP3 source and then
# fails on write -- and even if it wrote, re-encoding a chop lossily to match
# the container it came out of would be the wrong thing to preserve.
_LINEAR_SUBTYPES = frozenset({"PCM_U8", "PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"})


def _writable_subtype(subtype: str) -> str:
    """Keep the source's own depth when it is linear PCM, else 24-bit."""
    return subtype if subtype in _LINEAR_SUBTYPES else "PCM_24"


@dataclass
class ChopProject:
    root: Path

    @classmethod
    def open(cls, root: str | Path) -> "ChopProject":
        project = cls(Path(root).expanduser().resolve())
        project.root.mkdir(parents=True, exist_ok=True)
        (project.root / PROJECT_INFO_DIR).mkdir(exist_ok=True)
        (project.root / SAMPLES_DIR).mkdir(parents=True, exist_ok=True)
        (project.root / LEDGER_DIR).mkdir(exist_ok=True)
        readme = project.root / "README.md"
        if not readme.exists():
            readme.write_text(_README, encoding="utf-8")
        return project

    # -- ledger ------------------------------------------------------------

    @property
    def chops_ledger(self) -> Path:
        return self.root / LEDGER_DIR / "chops.jsonl"

    @property
    def sources_ledger(self) -> Path:
        return self.root / LEDGER_DIR / "sources.jsonl"

    def _read_ledger(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows

    def _append(self, path: Path, row: dict) -> None:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def done_pairs(self) -> set[tuple[str, str]]:
        """(source_hash, technique) already handled -- produced OR refused.

        A refusal counts as done. Re-running must not re-analyse a drum break
        every night to skip its texture bed for the same measured reason.
        """
        pairs = set()
        for row in self._read_ledger(self.sources_ledger):
            for technique in (row.get("techniques") or {}):
                pairs.add((row["source_hash"], technique))
        return pairs

    def known_sources(self) -> dict[str, dict]:
        return {row["source_hash"]: row for row in self._read_ledger(self.sources_ledger)}

    def chop_rows(self) -> list[dict]:
        return self._read_ledger(self.chops_ledger)

    # -- writing -----------------------------------------------------------

    def sample_dir(self, source: Source, technique_id: str) -> Path:
        return self.root / SAMPLES_DIR / slugify(source.path.stem) / technique_id

    def write_chop(self, source: Source, chop: Chop) -> Path:
        technique = TECHNIQUES[chop.technique]
        directory = self.sample_dir(source, chop.technique)
        directory.mkdir(parents=True, exist_ok=True)
        name = (
            f"{slugify(source.path.stem)}_{technique.tag}{chop.index:02d}"
            f"_{source.label_bpm()}_{source.label_key()}.wav"
        )
        path = directory / name
        sf.write(
            str(path),
            np.clip(chop.audio.T, -1.0, 1.0),
            chop.sr,
            subtype=_writable_subtype(source.subtype),
        )
        self._append(
            self.chops_ledger,
            {
                "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source_hash": source.source_hash,
                "source_name": source.name,
                "technique": chop.technique,
                "index": chop.index,
                "file": str(path.relative_to(self.root)),
                "seconds": round(chop.seconds, 4),
                "sample_rate": chop.sr,
                "channels": int(chop.audio.shape[0]),
                "subtype": _writable_subtype(source.subtype),
                **chop.provenance,
            },
        )
        return path

    def record_source(self, source: Source, techniques: dict[str, object]) -> None:
        reading = source.reading
        self._append(
            self.sources_ledger,
            {
                "chopped_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source_hash": source.source_hash,
                "path": str(source.path),
                "name": source.name,
                "duration_s": reading.duration_s,
                "sample_rate": source.sr,
                "channels": source.channels,
                "subtype": source.subtype,
                "truncated_to_s": source.truncated_to_s,
                # Two tempo readings, kept apart on purpose: the reader measures
                # a 90 s window, the chopper tracks the whole file. When they
                # disagree the chops followed the second one.
                "reader_tempo_bpm": reading.tempo_bpm,
                "reader_tempo_reason": reading.tempo_reason,
                "chop_bpm": reading.chop_bpm,
                "grid_tempo_bpm": source.tempo_bpm,
                "grid_reason": source.grid_reason,
                "beats_tracked": int(len(source.beats)) if source.beats is not None else 0,
                "key": reading.key,
                "key_reason": reading.key_reason,
                "harmonic_ratio": reading.harmonic_ratio,
                "techniques": techniques,
            },
        )

    def record_unreadable(self, path: Path, source_hash: str, error: str) -> None:
        self._append(
            self.sources_ledger,
            {
                "chopped_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source_hash": source_hash,
                "path": str(path),
                "name": path.name,
                "unreadable": error,
                "techniques": {},
            },
        )


_README = """# ChopLab Project

Bu klasor bir Ableton projesidir. Live, icinde `Ableton Project Info` klasoru
olan her klasoru proje kabul eder; onun icin bu klasor bos durur, geri kalanini
Live'in kendisi yazar.

Icerigi `sample-chopper` uretir:

    Samples/Imported/<kaynak>/<teknik>/<chop>.wav

Dosya adi `kaynak_teknikNN_BPM_TON.wav` bicimindedir. `nobpm` veya `nokey`
gorursen bu bir hata degil: sample-reader o dosyada saglam bir nabiz ya da net
bir ton olcemedi ve tahmin etmedi.

`_ledger/` iki dosya tutar:

* `sources.jsonl` - okunan her kaynak, olculen tempo/ton, ve her teknigin
  ne urettigi ya da NEDEN uretmedigi.
* `chops.jsonl` - yazilan her chop, hangi saniyeden kesildigi ve seviyesi.

Ledger yuzunden `chop` komutunu istedigin kadar tekrar calistirabilirsin:
daha once islenmis kaynak tekrar parcalanmaz, sadece yeni gelen malzeme
islenir.
"""
