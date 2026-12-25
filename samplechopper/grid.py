"""Where the cuts go, and how a cut is made without a click.

Two sources of cut point, kept strictly apart:

  * TRANSIENTS -- where the record itself starts a sound. Onset detection with
    backtracking, which walks the onset back to the preceding energy minimum,
    the same move as dragging a clip's start marker left until the attack is
    whole instead of clipped.
  * THE GRID -- beat and bar positions from a tempo that was actually tracked
    on this file. When no steady pulse is there, the grid does not exist and
    every grid technique is skipped. Nothing is ever cut against a guessed BPM.

The grid is tracked here on the WHOLE file at the file's own rate, not taken
from sample-reader's Reading: the Reading is measured on a 90 s window that may
start a quarter of the way in, which is the right window to describe a record
and the wrong one to cut it. The Reading's gates (MIN_BEATS, MAX_IBI_CV) are
reused so both tools call a pulse steady on the same evidence, and both numbers
are carried into the ledger so a disagreement is visible rather than silent.

Every cut point is then snapped to the nearest zero crossing and every slice
gets a short fade at both ends. That pair is the entire difference between a
chop and a click, and it is the part of the manual workflow that never shows up
in a screenshot.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import math

import numpy as np
import soundfile as sf

from samplereader.read import (
    FEATURE_SR,
    MAX_IBI_CV,
    MIN_BEATS,
    Reading,
    read_file,
)

import librosa  # noqa: E402  -- imported after samplereader installs its scipy shim

# Live's default clip fade is a couple of milliseconds. Long enough to kill the
# step at the boundary, short enough that a kick still starts like a kick.
FADE_MS = 3.0
# How far a cut point may be moved to land on a zero crossing. At 44.1 kHz this
# is 220 samples -- inaudible as a timing change, which is the point.
ZERO_SNAP_MS = 5.0
# Beat tracking is dynamic programming with a tempo prior: it IMPOSES an even
# grid, so beat intervals come back regular even on material with no pulse at
# all. Measured on this machine: white noise tracks at cv=0.045, a real record
# at cv=0.030 -- the interval gate cannot tell them apart and neither can the
# beat count. What does tell them apart is whether the tracked beats land on
# real onsets. Onset strength at the beats over onset strength everywhere:
#
#   white noise                        1.38     sustained pad, no pulse   1.52
#   16 of the producer's own records   2.74 - 14.69 (median about 5.2)
#
# 2.0 sits in the gap. Below it there is nothing to cut to.
MIN_PULSE_CLARITY = 2.0
# 4/4 is assumed for bar grouping. It is an assumption, not a measurement: the
# Extensions SDK exposes no song time signature and none is readable from audio,
# so it is recorded on every chop rather than hidden.
BEATS_PER_BAR = 4
# A slice this much quieter than the source it came from is a gap in the record,
# not a chop.
SILENCE_BELOW_SOURCE_DB = 24.0
# ...and this is the absolute floor, for sources that are quiet all through.
SILENCE_PEAK_DBFS = -50.0
# Reading a whole 40-minute transfer into RAM to chop it is not a decision this
# should make on its own.
MAX_LOAD_SECONDS = 900.0


def _db(x: float) -> float:
    return 20.0 * math.log10(max(float(x), 1e-12))


def rms_dbfs(audio: np.ndarray) -> float:
    if audio.size == 0:
        return -math.inf
    return _db(float(np.sqrt(np.mean(np.square(audio)))))


def peak_dbfs(audio: np.ndarray) -> float:
    if audio.size == 0:
        return -math.inf
    return _db(float(np.max(np.abs(audio))))


def file_hash(path: str | Path) -> str:
    """Content hash. Identity is the audio, not the path -- the same record
    filed under two names is one source, and re-runs must recognise it."""
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:12]


@dataclass
class Source:
    """One record, loaded whole, with everything the techniques need to cut it."""

    path: Path
    name: str
    source_hash: str
    audio: np.ndarray  # (channels, frames), float32, native rate
    sr: int
    subtype: str
    reading: Reading

    # Grid, tracked here on the whole file. None when there is no steady pulse.
    tempo_bpm: float | None
    beats: np.ndarray | None  # cut points in native-rate samples
    grid_reason: str | None
    truncated_to_s: float | None

    @property
    def frames(self) -> int:
        return int(self.audio.shape[1])

    @property
    def channels(self) -> int:
        return int(self.audio.shape[0])

    @property
    def duration_s(self) -> float:
        return self.frames / float(self.sr)

    @property
    def has_grid(self) -> bool:
        return self.beats is not None and len(self.beats) >= MIN_BEATS

    @property
    def beat_samples(self) -> float | None:
        """Median beat length in samples. Used for lengths; the beat POSITIONS
        stay as tracked, so a chop follows the record's own drift."""
        if not self.has_grid:
            return None
        return float(np.median(np.diff(self.beats)))

    def bar_starts(self) -> np.ndarray:
        """Every BEATS_PER_BAR-th tracked beat, from the first one."""
        if not self.has_grid:
            return np.empty(0, dtype=np.int64)
        return self.beats[::BEATS_PER_BAR]

    def label_bpm(self) -> str:
        bpm = self.tempo_bpm or self.reading.tempo_bpm
        return f"{bpm:.0f}bpm" if bpm else "nobpm"

    def label_key(self) -> str:
        if not self.reading.key:
            return "nokey"
        return self.reading.key.replace("#", "s").replace(" ", "")


def _track_grid(mono: np.ndarray, sr: int) -> tuple[float | None, np.ndarray | None, str | None]:
    """Beat positions in native-rate samples, or a reason there are none.

    Gated exactly as sample-reader gates its own tempo: too few beats, or beat
    intervals wobbling past MAX_IBI_CV, and this is not a pulse worth cutting
    to. A wrong grid is worse than no grid -- it puts every chop a few
    milliseconds off and the producer hears it before they can name it.
    """
    y = librosa.resample(mono, orig_sr=sr, target_sr=FEATURE_SR)
    if y.size < FEATURE_SR:
        return None, None, "too_short_for_grid"

    percussive = librosa.effects.percussive(y)
    onset_env = librosa.onset.onset_strength(y=percussive, sr=FEATURE_SR)
    if not np.any(onset_env):
        return None, None, "no_onsets"

    tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=FEATURE_SR, units="frames"
    )
    tempo = float(np.atleast_1d(tempo)[0])
    if tempo <= 0:
        return None, None, "tracker_returned_zero"
    if len(beat_frames) < MIN_BEATS:
        return None, None, f"too_few_beats({len(beat_frames)})"

    beat_times = librosa.frames_to_time(beat_frames, sr=FEATURE_SR)
    ibi = np.diff(beat_times)
    if ibi.size == 0 or ibi.mean() <= 0:
        return None, None, "no_beat_intervals"
    cv = float(ibi.std() / ibi.mean())
    if cv > MAX_IBI_CV:
        return None, None, f"unsteady_pulse(cv={cv:.2f})"

    clarity = float(onset_env[beat_frames].mean() / max(onset_env.mean(), 1e-9))
    if clarity < MIN_PULSE_CLARITY:
        return None, None, f"beats_not_on_onsets(clarity={clarity:.2f})"

    beats = np.round(beat_times * sr).astype(np.int64)
    return round(tempo, 2), beats, None


def load_source(path: str | Path, reading: Reading | None = None) -> Source | None:
    """Load a record whole at its own rate. None when it cannot be read."""
    path = Path(path)
    reading = reading or read_file(path)
    if not reading.ok:
        return None

    try:
        info = sf.info(str(path))
    except Exception:
        return None

    duration = float(info.frames) / float(info.samplerate) if info.samplerate else 0.0
    truncated = MAX_LOAD_SECONDS if duration > MAX_LOAD_SECONDS else None

    try:
        audio, sr = librosa.load(
            str(path), sr=None, mono=False, duration=truncated or None
        )
    except Exception:
        return None

    if audio.ndim == 1:
        audio = audio[np.newaxis, :]
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    if audio.shape[1] == 0:
        return None

    mono = audio.mean(axis=0)
    tempo, beats, grid_reason = _track_grid(mono, int(sr))
    if beats is not None:
        beats = beats[(beats >= 0) & (beats < audio.shape[1])]

    return Source(
        path=path,
        name=path.name,
        source_hash=file_hash(path),
        audio=audio,
        sr=int(sr),
        subtype=info.subtype or "PCM_24",
        reading=reading,
        tempo_bpm=tempo,
        beats=beats,
        grid_reason=grid_reason,
        truncated_to_s=truncated,
    )


def snap_to_zero(mono: np.ndarray, index: int, sr: int, window_ms: float = ZERO_SNAP_MS) -> int:
    """Nearest sign change to `index`, searching outward. The manual move.

    Falls back to the original index when the region never crosses zero -- an
    all-positive stretch is rare but real, and moving the cut somewhere worse to
    satisfy a rule would be the wrong trade.
    """
    n = mono.size
    if n == 0:
        return 0
    index = int(np.clip(index, 0, n - 1))
    window = max(1, int(sr * window_ms / 1000.0))
    lo = max(1, index - window)
    hi = min(n - 1, index + window)
    if hi <= lo:
        return index

    signs = np.signbit(mono[lo - 1 : hi + 1])
    crossings = np.flatnonzero(signs[:-1] != signs[1:])
    if crossings.size == 0:
        return index
    absolute = crossings + lo
    return int(absolute[np.argmin(np.abs(absolute - index))])


def cut_span(
    source: Source, start: int, end: int, fade_ms: float = FADE_MS
) -> tuple[np.ndarray, int, int]:
    """One slice, plus where it was ACTUALLY cut.

    The snapped points are returned rather than swallowed because they are what
    goes in the ledger. Recording the requested point instead would put the
    ledger up to 5 ms away from the file it describes -- small enough to look
    fine and large enough to make every later comparison against the source
    quietly wrong.
    """
    mono = source.audio.mean(axis=0)
    start = snap_to_zero(mono, start, source.sr)
    end = snap_to_zero(mono, end, source.sr)
    if end <= start:
        return np.empty((source.channels, 0), dtype=np.float32), start, end
    segment = np.array(source.audio[:, start:end], dtype=np.float32, copy=True)
    return fade(segment, source.sr, fade_ms, fade_ms), start, end


def cut(source: Source, start: int, end: int, fade_ms: float = FADE_MS) -> np.ndarray:
    """One slice, zero-snapped at both ends and faded. (channels, frames)."""
    return cut_span(source, start, end, fade_ms)[0]


def fade(segment: np.ndarray, sr: int, in_ms: float, out_ms: float) -> np.ndarray:
    """Linear fades, in place on a copy. Live's clip fades are linear too."""
    n = segment.shape[1]
    if n == 0:
        return segment
    n_in = min(n // 2, max(1, int(sr * in_ms / 1000.0)))
    n_out = min(n // 2, max(1, int(sr * out_ms / 1000.0)))
    if n_in > 0:
        segment[:, :n_in] *= np.linspace(0.0, 1.0, n_in, dtype=np.float32)
    if n_out > 0:
        segment[:, n - n_out :] *= np.linspace(1.0, 0.0, n_out, dtype=np.float32)
    return segment


def is_silent(segment: np.ndarray, source_rms_db: float) -> bool:
    """A slice that is only the gap between two sounds. Dropped, and counted."""
    if segment.shape[1] == 0:
        return True
    return (
        peak_dbfs(segment) < SILENCE_PEAK_DBFS
        or rms_dbfs(segment) < source_rms_db - SILENCE_BELOW_SOURCE_DB
    )


def transients(source: Source, max_points: int | None = None) -> np.ndarray:
    """Onset positions in native-rate samples, backtracked to the attack's foot."""
    mono = source.audio.mean(axis=0)
    y = librosa.resample(mono, orig_sr=source.sr, target_sr=FEATURE_SR)
    if y.size < FEATURE_SR // 8:
        return np.empty(0, dtype=np.int64)
    onsets = librosa.onset.onset_detect(
        y=y, sr=FEATURE_SR, units="samples", backtrack=True
    )
    if onsets.size == 0:
        return np.empty(0, dtype=np.int64)
    scaled = np.round(onsets * (source.sr / float(FEATURE_SR))).astype(np.int64)
    scaled = np.unique(scaled[(scaled >= 0) & (scaled < source.frames)])
    if max_points is not None and scaled.size > max_points:
        scaled = scaled[:max_points]
    return scaled


def strongest(source: Source, starts: np.ndarray, length: int, count: int) -> list[int]:
    """The `count` loudest starts among `starts`. Chopping the quiet passages
    of a record first is how a folder fills with nothing."""
    mono = source.audio.mean(axis=0)
    scored: list[tuple[float, int]] = []
    for start in starts:
        end = min(int(start) + length, source.frames)
        if end - int(start) < length // 2:
            continue
        scored.append((float(np.sqrt(np.mean(np.square(mono[int(start) : end])))), int(start)))
    scored.sort(key=lambda item: -item[0])
    return sorted(start for _, start in scored[:count])
