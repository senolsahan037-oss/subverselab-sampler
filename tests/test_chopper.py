"""Headless proof. No Ableton, no .ablx reinstall, no restarting Live.

What these tests DO prove: the chops on disk are the audio the technique says
they are, cut where the ledger says they were cut, at the source's own rate,
without a step at the boundaries, and that a second run of the same folder
writes nothing new.

What they do NOT prove: that the folder behaves as a project inside Live, or
that any of this sounds good. The first needs Live open; the second needs ears.
"""
from __future__ import annotations

from pathlib import Path
import json
import sys

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from samplechopper import ChopProject, chop_source, load_source  # noqa: E402
from samplechopper.grid import snap_to_zero  # noqa: E402
from samplechopper.project import slugify  # noqa: E402
from samplechopper.techniques import TECHNIQUES  # noqa: E402

SR = 44100
BPM = 86.0


def _pulsed_loop(seconds: float = 24.0, bpm: float = BPM) -> np.ndarray:
    """A tone bed with a hard pulse on every beat: something with a real,
    trackable tempo and real harmonic content, so both halves of the technique
    list have something honest to work on."""
    n = int(SR * seconds)
    t = np.arange(n) / SR
    bed = (
        0.22 * np.sin(2 * np.pi * 146.83 * t)     # D3
        + 0.16 * np.sin(2 * np.pi * 220.00 * t)   # A3
        + 0.11 * np.sin(2 * np.pi * 349.23 * t)   # F4
    )
    beat = SR * 60.0 / bpm
    click = np.zeros(n)
    hit_len = int(SR * 0.09)
    envelope = np.exp(-np.linspace(0, 9, hit_len))
    rng = np.random.default_rng(7)
    for k in range(int(seconds * bpm / 60.0)):
        start = int(k * beat)
        end = min(start + hit_len, n)
        click[start:end] += (rng.standard_normal(end - start) * envelope[: end - start]) * 0.85
    stereo = np.stack([bed + click, bed * 0.97 + click])
    return (stereo / np.max(np.abs(stereo)) * 0.9).astype(np.float32)


@pytest.fixture(scope="module")
def loop_wav(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("sources") / "Test Kaydi.wav"
    sf.write(str(path), _pulsed_loop().T, SR, subtype="PCM_24")
    return path


@pytest.fixture(scope="module")
def noise_wav(tmp_path_factory) -> Path:
    """No pulse at all: the grid techniques must refuse this, not guess."""
    path = tmp_path_factory.mktemp("sources") / "gurultu.wav"
    rng = np.random.default_rng(3)
    noise = rng.standard_normal((2, SR * 8)).astype(np.float32) * 0.2
    sf.write(str(path), noise.T, SR, subtype="PCM_16")
    return path


# -- the reading the chopper does for itself -------------------------------

def test_grid_is_tracked_on_the_loop(loop_wav):
    source = load_source(loop_wav)
    assert source is not None
    assert source.has_grid, source.grid_reason
    assert source.tempo_bpm == pytest.approx(BPM, abs=3.0)
    # The beat length it will cut against, in samples.
    assert source.beat_samples == pytest.approx(SR * 60.0 / BPM, rel=0.05)


def test_no_grid_on_unpulsed_noise(noise_wav):
    source = load_source(noise_wav)
    assert source is not None
    assert not source.has_grid
    assert source.grid_reason  # a reason, not a silent None


def test_zero_snap_lands_on_a_sign_change():
    y = np.sin(2 * np.pi * 100 * np.arange(SR) / SR).astype(np.float32)
    for target in (5000, 12345, 30000):
        index = snap_to_zero(y, target, SR)
        assert abs(index - target) <= int(SR * 0.005)
        assert np.signbit(y[index - 1]) != np.signbit(y[index])


# -- what lands on disk ----------------------------------------------------

def test_chop_writes_files_and_two_ledgers(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    report = chop_source(loop_wav, project)

    assert report.status == "chopped"
    assert report.chop_count > 0
    assert project.chops_ledger.exists() and project.sources_ledger.exists()
    assert (project.root / "Ableton Project Info").is_dir()

    rows = project.chop_rows()
    assert len(rows) == report.chop_count
    for row in rows:
        written = project.root / row["file"]
        assert written.exists()
        info = sf.info(str(written))
        # The source's own rate and channel count, not a resampled copy.
        assert info.samplerate == SR
        assert info.channels == 2
        assert row["seconds"] == pytest.approx(info.frames / info.samplerate, abs=0.01)


def test_ledger_frames_are_exact_not_rounded_seconds(tmp_path, loop_wav):
    """Four-decimal seconds are 4.4 samples at 44.1 kHz. The frame numbers are
    what a later pass has to use to find a chop in its source again."""
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["micro_chop"])
    for row in project.chop_rows():
        span = row["end_frame"] - row["start_frame"]
        info = sf.info(str(project.root / row["file"]))
        assert span == info.frames


def test_every_technique_either_produced_or_gave_a_reason(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    report = chop_source(loop_wav, project)
    assert set(report.techniques) == set(TECHNIQUES)
    for technique_id, outcome in report.techniques.items():
        assert ("chops" in outcome) or outcome.get("skipped"), technique_id


def test_grid_techniques_refuse_a_record_with_no_pulse(tmp_path, noise_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    report = chop_source(noise_wav, project)
    for technique_id, technique in TECHNIQUES.items():
        if technique.needs_grid:
            assert "skipped" in report.techniques[technique_id], technique_id
            assert "chops" not in report.techniques[technique_id]


def test_vocal_chop_refuses_without_a_stem(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    report = chop_source(loop_wav, project, technique_ids=["vocal_chop"])
    assert report.techniques["vocal_chop"]["skipped"] == "no_vocal_stem"
    assert report.chop_count == 0


def test_vocal_chop_runs_on_a_real_demucs_layout(tmp_path, loop_wav):
    """Same record, but with a vocals stem filed the way demucs files it."""
    stem_dir = tmp_path / "separated" / "htdemucs" / loop_wav.stem
    stem_dir.mkdir(parents=True)
    sf.write(str(stem_dir / "vocals.wav"), _pulsed_loop(8.0).T, SR, subtype="PCM_24")

    project = ChopProject.open(tmp_path / "ChopLab Project")
    report = chop_source(loop_wav, project, technique_ids=["vocal_chop"],
                         stem_dirs=[tmp_path / "separated"])
    assert report.techniques["vocal_chop"].get("chops", 0) > 0
    assert all("vocals.wav" in row["stem"] for row in project.chop_rows())


# -- the cuts themselves ---------------------------------------------------

def test_reverse_chop_is_actually_reversed(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["reverse_chop"])
    row = project.chop_rows()[0]

    written, _ = sf.read(str(project.root / row["file"]), always_2d=True)
    original, _ = sf.read(str(loop_wav), always_2d=True,
                          start=row["start_frame"], stop=row["end_frame"])
    # Fades and zero-snapping move the ends, so the interiors are compared.
    n = min(len(written), len(original))
    margin = int(SR * 0.02)
    a = written[margin : n - margin, 0]
    b = original[::-1][margin : n - margin, 0]
    assert len(a) > SR // 20
    assert np.corrcoef(a, b)[0, 1] > 0.9


def test_micro_chops_are_sixteenth_notes(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["micro_chop"])
    rows = project.chop_rows()
    assert rows
    expected = (60.0 / BPM) / 4.0
    for row in rows:
        assert row["division"] == "1/16"
        assert row["seconds"] == pytest.approx(expected, rel=0.15)


def test_no_step_at_a_chop_boundary(tmp_path, loop_wav):
    """The click test: after the fades, both ends must start and end at zero."""
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project,
                technique_ids=["micro_chop", "phrase_chop", "one_shot_hit", "reverse_chop"])
    for row in project.chop_rows():
        audio, _ = sf.read(str(project.root / row["file"]), always_2d=True)
        assert abs(audio[0]).max() < 1e-3, row["file"]
        assert abs(audio[-1]).max() < 1e-3, row["file"]


def test_filter_sweep_moves_the_spectrum_in_both_directions(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["filter_sweep_chop"])
    rows = project.chop_rows()
    assert {row["direction"] for row in rows} == {"up", "down"}

    def half_centroids(path: Path) -> tuple[float, float]:
        audio, sr = sf.read(str(path), always_2d=True)
        mono = audio.mean(axis=1)
        halves = np.array_split(mono, 2)
        out = []
        for half in halves:
            spectrum = np.abs(np.fft.rfft(half))
            freqs = np.fft.rfftfreq(len(half), 1 / sr)
            out.append(float((spectrum * freqs).sum() / max(spectrum.sum(), 1e-9)))
        return out[0], out[1]

    for row in rows:
        first, second = half_centroids(project.root / row["file"])
        if row["direction"] == "up":
            assert second > first * 1.2, row["file"]
        else:
            assert first > second * 1.2, row["file"]


def test_stutter_roll_repeats_the_same_head(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["stutter_chop"])
    rows = project.chop_rows()
    assert rows
    for row in rows:
        assert row["roll"] == "1/8 x2 -> 1/16 x4 -> 1/32 x8"
        # 2x1/8 + 4x1/16 + 8x1/32 of a bar = three quarters of a bar.
        expected = (60.0 / BPM) * 4.0 * 0.75
        assert row["seconds"] == pytest.approx(expected, rel=0.2)


def test_granular_spray_is_deterministic(tmp_path, loop_wav):
    first = ChopProject.open(tmp_path / "a Project")
    second = ChopProject.open(tmp_path / "b Project")
    chop_source(loop_wav, first, technique_ids=["granular_spray"])
    chop_source(loop_wav, second, technique_ids=["granular_spray"])

    a_rows, b_rows = first.chop_rows(), second.chop_rows()
    assert a_rows and len(a_rows) == len(b_rows)
    for a_row, b_row in zip(a_rows, b_rows):
        a_audio, _ = sf.read(str(first.root / a_row["file"]))
        b_audio, _ = sf.read(str(second.root / b_row["file"]))
        assert np.array_equal(a_audio, b_audio)


# -- the ledger, which is what makes "keep chopping" safe -------------------

def test_second_run_writes_nothing_new(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    first = chop_source(loop_wav, project)
    before = len(project.chop_rows())

    second = chop_source(loop_wav, project)
    assert second.status == "already"
    assert second.chop_count == 0
    assert len(project.chop_rows()) == before == first.chop_count


def test_a_renamed_copy_is_the_same_source(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["one_shot_hit"])
    before = len(project.chop_rows())

    copy = tmp_path / "baska bir isim.wav"
    copy.write_bytes(loop_wav.read_bytes())
    report = chop_source(copy, project, technique_ids=["one_shot_hit"])
    assert report.status == "already"
    assert len(project.chop_rows()) == before


def test_a_refusal_is_remembered_as_done(tmp_path, noise_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(noise_wav, project, technique_ids=["micro_chop"])
    again = chop_source(noise_wav, project, technique_ids=["micro_chop"])
    assert again.status == "already"


def test_redo_overrides_the_ledger(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    first = chop_source(loop_wav, project, technique_ids=["one_shot_hit"])
    second = chop_source(loop_wav, project, technique_ids=["one_shot_hit"], redo=True)
    assert second.status == "chopped"
    assert second.chop_count == first.chop_count


def test_unreadable_file_is_recorded_not_raised(tmp_path):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    broken = tmp_path / "bozuk.wav"
    broken.write_bytes(b"this is not a wav file")
    report = chop_source(broken, project)
    assert report.status == "unreadable"
    rows = [json.loads(line) for line in
            project.sources_ledger.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["unreadable"]


def test_source_row_keeps_both_tempo_readings(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["micro_chop"])
    row = list(project.known_sources().values())[0]
    assert row["grid_tempo_bpm"] == pytest.approx(BPM, abs=3.0)
    assert "reader_tempo_bpm" in row and "chop_bpm" in row


# -- names -----------------------------------------------------------------

def test_turkish_names_are_folded_for_the_file_system():
    assert slugify("Şarkı Çöl İğne") == "Sarki-Col-Igne"
    assert slugify("!!!") == "source"
    assert len(slugify("a" * 80)) <= 24


def test_file_name_carries_bpm_and_key(tmp_path, loop_wav):
    project = ChopProject.open(tmp_path / "ChopLab Project")
    chop_source(loop_wav, project, technique_ids=["micro_chop"])
    name = Path(project.chop_rows()[0]["file"]).name
    assert name.startswith("Test-Kaydi_micro01_")
    assert "bpm_" in name
