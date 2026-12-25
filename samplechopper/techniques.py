"""The ten chop techniques, as signal processing rather than as a description.

The ids and roles here are the ones already in Sensei's
DatasetRoot/taxonomy/sample_chop_techniques.json. They are repeated rather than
imported because Sensei lives in another repository and this tool must run
without it -- but they are kept identical so a chop written here can be joined
to a Sensei arrangement decision by id, with no mapping table in between.

Every technique either produces audio or refuses with a reason. The refusals
matter more than the output: a grid technique on a record with no steady pulse,
a vocal chop with no vocal stem, a texture bed on a drum break with almost no
harmonic energy -- each of those would produce a file, and each file would be
a lie about what the record contains. They are skipped, and the reason is
written into the ledger next to the chops that did survive.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import scipy.signal as signal

from .grid import (
    BEATS_PER_BAR,
    FADE_MS,
    Source,
    cut,
    cut_span,
    fade,
    is_silent,
    load_source,
    peak_dbfs,
    rms_dbfs,
    snap_to_zero,
    strongest,
    transients,
)

# A texture bed cut from a drum break is a smear, not a bed.
MIN_HARMONIC_FOR_BED = 0.50
MIN_HARMONIC_FOR_PAD = 0.40
# A slice shorter than this is a click, whatever the grid says.
MIN_SLICE_MS = 40.0


@dataclass
class Chop:
    technique: str
    index: int
    audio: np.ndarray  # (channels, frames), float32
    sr: int
    provenance: dict = field(default_factory=dict)

    @property
    def seconds(self) -> float:
        return self.audio.shape[1] / float(self.sr)


@dataclass
class Result:
    chops: list[Chop] = field(default_factory=list)
    skipped: str | None = None
    dropped_silent: int = 0


@dataclass(frozen=True)
class Technique:
    id: str
    tag: str  # short form, goes in the file name
    display_name: str
    role: str
    needs_grid: bool
    build: Callable[..., Result]


def _normalize(segment: np.ndarray, target_dbfs: float) -> np.ndarray:
    """RMS-normalise, then back off if that would clip. Loud enough to audition
    next to the others, never louder than the file can hold."""
    if segment.shape[1] == 0:
        return segment
    current = rms_dbfs(segment)
    if not np.isfinite(current):
        return segment
    segment = segment * float(10.0 ** ((target_dbfs - current) / 20.0))
    peak = float(np.max(np.abs(segment)))
    if peak > 0.99:
        segment = segment * (0.99 / peak)
    return segment.astype(np.float32)


def _svf_sweep(segment: np.ndarray, sr: int, f_start: float, f_end: float, q: float) -> np.ndarray:
    """Resonant low-pass whose cutoff moves every sample.

    A topology-preserving state variable filter, the same structure Auto Filter
    uses, rather than a chain of static filters faded together: the cutoff has
    to be continuous or the sweep steps audibly at every block boundary. Run per
    channel in plain Python floats -- for a two-bar slice that is faster than
    the same loop over two-element arrays.
    """
    channels, n = segment.shape
    if n == 0:
        return segment
    freqs = np.clip(np.geomspace(f_start, f_end, n), 20.0, sr * 0.45)
    g = np.tan(np.pi * freqs / sr)
    k = 1.0 / q
    a1 = (1.0 / (1.0 + g * (g + k))).tolist()
    a2 = (g / (1.0 + g * (g + k))).tolist()
    a3 = (g * g / (1.0 + g * (g + k))).tolist()

    out = np.empty_like(segment)
    for c in range(channels):
        x = segment[c].astype(np.float64).tolist()
        y = [0.0] * n
        ic1 = 0.0
        ic2 = 0.0
        for i in range(n):
            v3 = x[i] - ic2
            v1 = a1[i] * ic1 + a2[i] * v3
            v2 = ic2 + a2[i] * ic1 + a3[i] * v3
            ic1 = v1 + v1 - ic1
            ic2 = v2 + v2 - ic2
            y[i] = v2
        out[c] = np.asarray(y, dtype=np.float32)
    return out


def _lowpass(segment: np.ndarray, sr: int, cutoff_hz: float) -> np.ndarray:
    sos = signal.butter(4, min(cutoff_hz, sr * 0.45), btype="low", fs=sr, output="sos")
    return signal.sosfilt(sos, segment, axis=1).astype(np.float32)


def _harmonic(segment: np.ndarray) -> np.ndarray:
    import librosa

    return np.ascontiguousarray(librosa.effects.harmonic(segment), dtype=np.float32)


def _min_slice(source: Source) -> int:
    return int(source.sr * MIN_SLICE_MS / 1000.0)


def _collect(source: Source, spans: list[tuple[int, int]], technique: str,
             fade_ms: float | None = None) -> Result:
    """Cut a list of spans, dropping the ones that are only silence."""
    result = Result()
    source_rms = rms_dbfs(source.audio)
    floor = _min_slice(source)
    for start, end in spans:
        if end - start < floor:
            continue
        segment, cut_start, cut_end = cut_span(
            source, start, end, FADE_MS if fade_ms is None else fade_ms
        )
        if is_silent(segment, source_rms):
            result.dropped_silent += 1
            continue
        result.chops.append(
            Chop(
                technique=technique,
                index=len(result.chops) + 1,
                audio=segment,
                sr=source.sr,
                provenance={
                    # Seconds for reading, frames for arithmetic. Four decimal
                    # places is 4.4 samples at 44.1 kHz -- fine for a human,
                    # useless for lining a chop back up against its source.
                    "start_s": round(cut_start / source.sr, 4),
                    "end_s": round(cut_end / source.sr, 4),
                    "start_frame": int(cut_start),
                    "end_frame": int(cut_end),
                    "peak_dbfs": round(peak_dbfs(segment), 2),
                    "rms_dbfs": round(rms_dbfs(segment), 2),
                },
            )
        )
    return result


def _grid_starts(source: Source, step: float) -> np.ndarray:
    """Positions every `step` samples from the first tracked beat to the end."""
    beat = source.beat_samples
    if beat is None:
        return np.empty(0, dtype=np.int64)
    first = int(source.beats[0])
    return np.arange(first, source.frames - int(step), int(step), dtype=np.int64)


# --------------------------------------------------------------------------
# Grid techniques. All refuse without a tracked pulse.
# --------------------------------------------------------------------------

def micro_chop(source: Source, rng: np.random.Generator, budget: int) -> Result:
    beat = source.beat_samples
    if beat is None:
        return Result(skipped=source.grid_reason or "no_grid")
    step = beat / 4.0  # sixteenth notes
    starts = _grid_starts(source, step)
    picked = strongest(source, starts, int(step), budget)
    result = _collect(source, [(s, s + int(step)) for s in picked], "micro_chop")
    for chop in result.chops:
        chop.provenance["division"] = "1/16"
    return result


def phrase_chop(source: Source, rng: np.random.Generator, budget: int) -> Result:
    beat = source.beat_samples
    if beat is None:
        return Result(skipped=source.grid_reason or "no_grid")
    bar = beat * BEATS_PER_BAR
    length = int(bar * 2)
    starts = source.bar_starts()[::2]
    picked = strongest(source, starts, length, budget)
    result = _collect(source, [(s, s + length) for s in picked], "phrase_chop")
    for chop in result.chops:
        chop.provenance["bars"] = 2
        chop.provenance["time_signature_assumed"] = f"{BEATS_PER_BAR}/4"
    return result


def stutter_chop(source: Source, rng: np.random.Generator, budget: int) -> Result:
    """A roll: the head of one beat repeated at 1/8, then 1/16, then 1/32.

    Built by repeating a slice rather than by looping a clip, because the whole
    point is that each repeat is its own cut -- zero-snapped and micro-faded, so
    the roll tightens without the buzz that repeating an unfaded fragment gives.
    """
    beat = source.beat_samples
    if beat is None:
        return Result(skipped=source.grid_reason or "no_grid")
    regions = strongest(source, source.beats, int(beat), max(1, budget // 3))
    mono = source.audio.mean(axis=0)
    source_rms = rms_dbfs(source.audio)

    result = Result()
    for start in regions:
        pieces: list[np.ndarray] = []
        for divisor, repeats in ((8, 2), (16, 4), (32, 8)):
            length = int(beat * BEATS_PER_BAR / divisor)
            if length < _min_slice(source) // 2:
                continue
            head = snap_to_zero(mono, start, source.sr)
            tail = snap_to_zero(mono, start + length, source.sr)
            if tail <= head:
                continue
            piece = fade(
                np.array(source.audio[:, head:tail], dtype=np.float32, copy=True),
                source.sr, 1.0, 1.5,
            )
            pieces.extend([piece] * repeats)
        if not pieces:
            continue
        roll = np.concatenate(pieces, axis=1)
        if is_silent(roll, source_rms):
            result.dropped_silent += 1
            continue
        result.chops.append(
            Chop(
                technique="stutter_chop",
                index=len(result.chops) + 1,
                audio=fade(roll, source.sr, 2.0, 6.0),
                sr=source.sr,
                provenance={
                    "start_s": round(snap_to_zero(mono, start, source.sr) / source.sr, 4),
                    "start_frame": int(snap_to_zero(mono, start, source.sr)),
                    "roll": "1/8 x2 -> 1/16 x4 -> 1/32 x8",
                    "peak_dbfs": round(peak_dbfs(roll), 2),
                    "rms_dbfs": round(rms_dbfs(roll), 2),
                },
            )
        )
    return result


def filter_sweep_chop(source: Source, rng: np.random.Generator, budget: int) -> Result:
    beat = source.beat_samples
    if beat is None:
        return Result(skipped=source.grid_reason or "no_grid")
    bar = int(beat * BEATS_PER_BAR)
    regions = strongest(source, source.bar_starts(), bar, max(1, budget // 2))

    result = Result()
    source_rms = rms_dbfs(source.audio)
    for start in regions:
        segment, cut_start, _ = cut_span(source, start, start + bar, 4.0)
        if segment.shape[1] == 0 or is_silent(segment, source_rms):
            result.dropped_silent += 1
            continue
        for direction, (f0, f1) in (("up", (280.0, 9000.0)), ("down", (9000.0, 280.0))):
            swept = _svf_sweep(segment, source.sr, f0, f1, q=1.3)
            swept = _normalize(fade(swept, source.sr, 4.0, 12.0), -16.0)
            result.chops.append(
                Chop(
                    technique="filter_sweep_chop",
                    index=len(result.chops) + 1,
                    audio=swept,
                    sr=source.sr,
                    provenance={
                        "start_s": round(cut_start / source.sr, 4),
                        "start_frame": int(cut_start),
                        "bars": 1,
                        "sweep": f"{f0:.0f}Hz -> {f1:.0f}Hz",
                        "direction": direction,
                        "resonance_q": 1.3,
                        "peak_dbfs": round(peak_dbfs(swept), 2),
                        "rms_dbfs": round(rms_dbfs(swept), 2),
                    },
                )
            )
    return result


# --------------------------------------------------------------------------
# Transient techniques. These work on a record with no pulse at all.
# --------------------------------------------------------------------------

def reverse_chop(source: Source, rng: np.random.Generator, budget: int) -> Result:
    onsets = transients(source)
    if onsets.size < 2:
        return Result(skipped="no_transients")
    cap = int(source.sr * 2.0)
    spans = []
    for i in range(len(onsets) - 1):
        start = int(onsets[i])
        end = min(int(onsets[i + 1]), start + cap)
        spans.append((start, end))
    keep = {s for s in strongest(source, np.array([s for s, _ in spans]), cap // 4, budget)}
    spans = [span for span in spans if span[0] in keep]

    result = _collect(source, spans, "reverse_chop")
    for chop in result.chops:
        chop.audio = fade(chop.audio[:, ::-1].copy(), source.sr, 3.0, 3.0)
        chop.provenance["reversed"] = True
    return result


def one_shot_hit(source: Source, rng: np.random.Generator, budget: int) -> Result:
    """One transient, cut where it has actually decayed rather than at a length.

    A one-shot cut to a fixed length either chops the tail off a snare or leaves
    the next hit hanging on the end of it. The decay point is measured: the
    first 5 ms frame that falls 24 dB under the hit's own peak.
    """
    onsets = transients(source)
    if onsets.size == 0:
        return Result(skipped="no_transients")
    cap = int(source.sr * 1.2)
    picked = strongest(source, onsets, int(source.sr * 0.15), budget)

    mono = source.audio.mean(axis=0)
    frame = max(1, int(source.sr * 0.005))
    spans: list[tuple[int, int]] = []
    for start in picked:
        window = np.abs(mono[start : start + cap])
        if window.size < frame * 2:
            continue
        usable = window[: (window.size // frame) * frame].reshape(-1, frame)
        envelope = np.sqrt(np.mean(np.square(usable), axis=1))
        if envelope.max() <= 0:
            continue
        threshold = envelope.max() * (10.0 ** (-24.0 / 20.0))
        below = np.flatnonzero(envelope < threshold)
        end = start + (int(below[0]) * frame if below.size else cap)
        spans.append((start, min(end, start + cap)))

    result = _collect(source, spans, "one_shot_hit")
    for chop in result.chops:
        chop.audio = fade(chop.audio, source.sr, 1.0, 5.0)
        chop.provenance["decay_cut_db"] = -24.0
    return result


def granular_spray(source: Source, rng: np.random.Generator, budget: int) -> Result:
    """Grains scattered into a fixed four-second bed. Deterministic.

    The generator is seeded from the record's content hash, so the same record
    sprays the same way on every run. Without that the ledger would be lying:
    "already chopped" has to mean the file on disk is the file this would make.
    """
    if source.duration_s < 1.0:
        return Result(skipped="too_short_to_spray")
    out_frames = int(source.sr * 4.0)
    result = Result()
    for _ in range(max(1, min(budget, 3))):
        bed = np.zeros((source.channels, out_frames), dtype=np.float32)
        placed = 0
        position = 0
        while position < out_frames:
            grain_ms = float(rng.uniform(40.0, 90.0))
            grain_n = int(source.sr * grain_ms / 1000.0)
            take = int(rng.integers(0, max(1, source.frames - grain_n)))
            grain = np.array(source.audio[:, take : take + grain_n], dtype=np.float32, copy=True)
            if grain.shape[1] < grain_n:
                position += grain_n
                continue
            grain *= np.hanning(grain_n).astype(np.float32)
            if rng.random() < 0.3:
                grain = grain[:, ::-1].copy()
            grain *= float(rng.uniform(0.4, 1.0))
            end = min(out_frames, position + grain_n)
            bed[:, position:end] += grain[:, : end - position]
            placed += 1
            position += int(source.sr * float(rng.uniform(0.025, 0.060)))

        bed = _normalize(fade(bed, source.sr, 60.0, 250.0), -18.0)
        result.chops.append(
            Chop(
                technique="granular_spray",
                index=len(result.chops) + 1,
                audio=bed,
                sr=source.sr,
                provenance={
                    "grains": placed,
                    "grain_ms_range": [40, 90],
                    "seeded_from": "source_hash",
                    "peak_dbfs": round(peak_dbfs(bed), 2),
                    "rms_dbfs": round(rms_dbfs(bed), 2),
                },
            )
        )
    return result


# --------------------------------------------------------------------------
# Harmonic techniques. Gated on the reader's measured harmonic ratio.
# --------------------------------------------------------------------------

def _harmonic_window(source: Source, seconds: float) -> tuple[int, int]:
    length = int(min(seconds, source.duration_s * 0.5) * source.sr)
    start = int(source.frames * 0.25)
    return start, min(start + length, source.frames)


def texture_bed(source: Source, rng: np.random.Generator, budget: int) -> Result:
    ratio = source.reading.harmonic_ratio
    if ratio is None:
        return Result(skipped="harmonic_ratio_unreadable")
    if ratio < MIN_HARMONIC_FOR_BED:
        return Result(skipped=f"too_percussive(harmonic={ratio:.2f}<{MIN_HARMONIC_FOR_BED})")

    start, end = _harmonic_window(source, 12.0)
    segment = cut(source, start, end, 4.0)
    if segment.shape[1] < source.sr:
        return Result(skipped="window_too_short")

    bed = _lowpass(_harmonic(segment), source.sr, 4000.0)
    bed = _normalize(fade(bed, source.sr, 400.0, 400.0), -26.0)
    return Result(
        chops=[
            Chop(
                technique="texture_bed",
                index=1,
                audio=bed,
                sr=source.sr,
                provenance={
                    "start_s": round(start / source.sr, 4),
                    "harmonic_ratio": ratio,
                    "lowpass_hz": 4000,
                    "target_rms_dbfs": -26.0,
                    "peak_dbfs": round(peak_dbfs(bed), 2),
                    "rms_dbfs": round(rms_dbfs(bed), 2),
                },
            )
        ]
    )


def time_stretch_pad(source: Source, rng: np.random.Generator, budget: int) -> Result:
    import librosa

    ratio = source.reading.harmonic_ratio
    if ratio is None:
        return Result(skipped="harmonic_ratio_unreadable")
    if ratio < MIN_HARMONIC_FOR_PAD:
        return Result(skipped=f"too_percussive(harmonic={ratio:.2f}<{MIN_HARMONIC_FOR_PAD})")

    beat = source.beat_samples
    if beat is not None:
        start = int(source.bar_starts()[len(source.bar_starts()) // 2]) if source.bar_starts().size else int(source.frames * 0.25)
        end = min(start + int(beat * BEATS_PER_BAR * 2), source.frames)
        window = "2 bars"
    else:
        start, end = _harmonic_window(source, 4.0)
        window = "4 s"

    segment = cut(source, start, end, 4.0)
    if segment.shape[1] < source.sr:
        return Result(skipped="window_too_short")

    stretched = np.ascontiguousarray(
        librosa.effects.time_stretch(segment, rate=0.25), dtype=np.float32
    )
    stretched = _normalize(fade(stretched, source.sr, 300.0, 600.0), -20.0)
    return Result(
        chops=[
            Chop(
                technique="time_stretch_pad",
                index=1,
                audio=stretched,
                sr=source.sr,
                provenance={
                    "start_s": round(start / source.sr, 4),
                    "source_window": window,
                    "stretch_rate": 0.25,
                    "harmonic_ratio": ratio,
                    "peak_dbfs": round(peak_dbfs(stretched), 2),
                    "rms_dbfs": round(rms_dbfs(stretched), 2),
                },
            )
        ]
    )


# --------------------------------------------------------------------------
# Vocal. Fail-closed on a real separated stem.
# --------------------------------------------------------------------------

ABLETON_STEM = re.compile(
    r"^(?P<base>.+) \[\d{4}-\d{2}-\d{2} \d{6}\] \((?P<part>[A-Za-z]+)\)$"
)
STEM_SUFFIXES = {".wav", ".aif", ".aiff", ".flac"}


def find_vocal_stem(source_path: Path, stem_dirs: list[Path]) -> Path | None:
    """A vocals stem for this record, or nothing.

    Two layouts produce stems here. demucs leaves them at
    <root>/<model>/<track>/vocals.wav. Live's own separation leaves them at
    <project>/Samples/Processed/Stems/<track> [YYYY-MM-DD HHMMSS] (Vocals).wav,
    and that is the one that actually gets used, so it is searched too.

    The Live name is matched on the part before the timestamp, compared whole.
    A prefix match would be wrong: "al_senin_olsun_c_major" is a prefix of
    "al_senin_olsun_c_major_yukari", and the two are different records. When
    Live has separated the same record more than once, the newest stem wins.

    There is no fallback that pulls a vocal out of the full mix: a vocal chop
    taken from an unseparated record is a mix chop with a vocal in it, and
    calling it a vocal chop would make the ledger wrong about what is in the
    file.
    """
    wanted = source_path.stem.lower()
    roots = list(stem_dirs)
    roots.append(source_path.parent / "separated")
    roots.append(source_path.parent.parent / "separated")
    for ancestor in source_path.parents:
        roots.append(ancestor / "Samples" / "Processed" / "Stems")

    live_hits: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for candidate in root.rglob("*"):
            if candidate.suffix.lower() not in STEM_SUFFIXES:
                continue
            name = candidate.stem
            if name.lower() == "vocals" and candidate.parent.name.lower() == wanted:
                return candidate
            match = ABLETON_STEM.match(name)
            if (match is not None
                    and match.group("part").lower() == "vocals"
                    and match.group("base").lower() == wanted):
                live_hits.append(candidate)
    if live_hits:
        return max(live_hits, key=lambda c: c.stem)
    return None


def vocal_chop(source: Source, rng: np.random.Generator, budget: int,
               stem_dirs: list[Path] | None = None) -> Result:
    stem_path = find_vocal_stem(source.path, stem_dirs or [])
    if stem_path is None:
        return Result(skipped="no_vocal_stem")

    stem = load_source(stem_path)
    if stem is None:
        return Result(skipped=f"stem_unreadable({stem_path.name})")

    onsets = transients(stem)
    if onsets.size < 2:
        return Result(skipped="no_transients_in_stem")

    cap = int(stem.sr * 1.5)
    spans = []
    for i in range(len(onsets) - 1):
        start = int(onsets[i])
        spans.append((start, min(int(onsets[i + 1]), start + cap)))
    keep = {s for s in strongest(stem, np.array([s for s, _ in spans]), cap // 4, budget)}
    spans = [span for span in spans if span[0] in keep]

    result = _collect(stem, spans, "vocal_chop")
    for chop in result.chops:
        chop.provenance["stem"] = str(stem_path)
        chop.provenance["separated_by"] = stem_path.parent.parent.name
    return result


TECHNIQUES: dict[str, Technique] = {
    t.id: t
    for t in (
        Technique("micro_chop", "micro", "Micro Chop",
                  "Tiny sliced sample fragments for rhythm and texture", True, micro_chop),
        Technique("phrase_chop", "phrase", "Phrase Chop",
                  "Longer musical phrases rearranged across sections", True, phrase_chop),
        Technique("stutter_chop", "stutter", "Stutter Chop",
                  "Repeated slices for tension, bounce and fills", True, stutter_chop),
        Technique("reverse_chop", "rev", "Reverse Chop",
                  "Reversed sample pieces for transitions and emotional pull", False, reverse_chop),
        Technique("texture_bed", "bed", "Texture Bed",
                  "Low-volume sample ambience underneath the groove", False, texture_bed),
        Technique("vocal_chop", "vox", "Vocal Chop",
                  "Vocal fragments used as hooks, responses or ear candy", False, vocal_chop),
        Technique("one_shot_hit", "hit", "One-Shot Hit",
                  "Single impactful sample hits for accents", False, one_shot_hit),
        Technique("time_stretch_pad", "pad", "Time-Stretch Pad",
                  "Stretched sample layer used as harmonic atmosphere", False, time_stretch_pad),
        Technique("granular_spray", "gran", "Granular Spray",
                  "Small scattered grains for modern experimental texture", False, granular_spray),
        Technique("filter_sweep_chop", "sweep", "Filter Sweep Chop",
                  "Filtered chops used for build-ups and transitions", True, filter_sweep_chop),
    )
}
