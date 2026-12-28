# subverselab-sampler — STATUS

The engine lives in Loom (`~/Desktop/Loom/SampleAgent/sampler_engine`); this folder
keeps the CLIs (`agent.py`, `bench.py`, `plan.py`, `liveproj.py`) and the experiment
ledger (`_ledger/experiments.jsonl`).

## 2026-11-03 — Erkin Koray "Cemalim" (1974) on the bench

- Source: YouTube `F-k_Fr67bPQ` (Erkin Koray Official), 468.1 s, saved as
  `~/Desktop/solo/SampleChopVol1/Cemalim/Cemalim.wav` (44.1 kHz, 16-bit, stereo).
- Reader: E minor, peak 0.0 dBFS, RMS −15.1 dBFS, crest 15.1 dB, harmonic 0.90.
  Reader tempo said 63.0 (half time). Onset autocorrelation per 30 s window:
  125.6–131.2 BPM, median **126.4** (live drummer drifts). Project set to 126.4.
- Project: `~/Desktop/solo/SampleChopVol1/Cemalim/Cemalim Tezgah Project/Cemalim Tezgah.als`
  (template `04_Projects/ChopBench Project/tezgah_sablon.als`, seed 74, 4 per technique).
  10 experiments, 64 clips (56 audio + 8 MIDI), one 32-bar block each:

  | block | technique | id | source positions |
  |---|---|---|---|
  | 0 | kiyma_makinesi | 715f0afc | 0:01.8, 0:03.7, 0:15.9, 0:18.7 |
  | 1 | beats_yarim | 83d54efb | 7:21.4, 7:23.3, 7:30.9, 7:31.8 |
  | 2 | arp_slice | 5ef19a8c | 3:49.7 |
  | 3 | arp_gate | 4a11e780 | 3:49.7 |
  | 4 | live_stutter_roll | 6c3afb98 | 0:01.8, 0:14.7, 0:15.9, 0:18.7 |
  | 5 | oneshot (gate trigger) | 2feebe5f | 0:01.8, 0:03.7, 0:31.5, 5:13.4 |
  | 6 | tovbe_tasiyici | 90db4983 | 3:49.7 |
  | 7 | tovbe_vurgu | 175e545b | 0:09.3 |
  | 8 | tovbe_kirinti | 40cf7b63 | 0:01.8, 0:12.4, 0:14.7, 0:18.7 |
  | 9 | gate_dograma | 198cc336 | 3:49.7 |

  Left out on purpose: Spectral/Corpus/Resonators techniques (Live 12 **Standard** is
  installed now, not Suite).
- Opened in Live 12.4.16 Standard: loaded, 0 corrupt, 0 missing files, alive 3 min after
  load with no fatal/MxDCore lines. Live auto-trimmed 26 clips ("partly overlapped",
  e.g. 8.0011 → 8 beats) — sub-ms, inaudible, fixed in bench for future runs.
- Not verified: how anything sounds. Nothing rated yet.

### Fixes this session
- `liveproj.py`: app name was hard-coded to Suite → picks the installed edition; `open`
  now polls up to 180 s on a cold start and follows a new log folder after a Live update
  (it looked at the 12.4.7 log while 12.4.16 was writing).
- `bench.py`: default template path follows the installed edition; clip lengths within
  ~1 ms of a 1/64-beat grid are snapped (checked: 0 overlaps, `tovbe_kirinti` keeps 0.059).

### Open
- 4 of 10 techniques landed on the same region (3:49.7); the intro (0:01–0:19)
  takes most of the rest. If wider coverage is wanted, the warp scorer needs a
  distinct-region rule.
- `tezgah_sablon.als` still carries an old track with a Ferdi Tayfur "Gönül Oyunu"
  clip (from `~/Documents/LİFE`). It was removed from the Cemalim set by hand;
  the template itself was left untouched.

### 2026-11-03 evening — stems, tempo bug
- **Tempo bug (found, fixed in bench):** `tezgah_sablon.als` carries a one-point Tempo
  automation envelope at 90 BPM. Live plays the envelope, not `Manual`, so the Cemalim set
  opened at 90 and every clip played at 71 % speed. Earlier bench sets built from this
  template were affected too. Live set fixed through the Loom bridge (`set_tempo`, read back 90 → 126.4);
  bench now writes the envelope's points too (scratch build: Manual 126.4, envelope 126.4).
  The envelope is still in the open set until it is saved; Live treats the manual change
  as an override.
- Stems: the owner ran ELEK by hand (23:32 → 23:45, 13 min 44 s, 80 windows, Mac at
  6.2 GB swap). Copied to `Cemalim Tezgah Project/Samples/Processed/Stems/Cemalim (…).wav`
  (Drums, Bass, Other, Vocals, Instrumental + elek.json). Two agent-started ELEK runs
  (`SPLITTER_AUTOTEST`) were stopped by the owner; the earlier Python separator was deleted.
- Bridge: tracks `STEM Drums/Bass/Other/Vocals`, clips at beat 1280 (bar 321) → 2266.21,
  end_marker 986.21 = 468.14 s × 126.4 / 60, all four the same. Drums Beats, others
  Complex Pro. Locator "Cemalim · STEMLER (ELEK) · 126.4 BPM" at 1280.
- Open: the Drums clip references `~/Music/ELEK/...` (imported before the copy; the bridge
  will not overwrite or delete it). **File → Collect All and Save** in Live pulls it in.
  After the save: check every audio FileRef is inside the project.
- Loom skill: `~/Desktop/Loom/skills/loom-chop-tezgah` (linked into `~/.claude/skills`).

### 2026-11-04 00:00 — dependencies in, Cemalim beat built (funk hip-hop, Woodpanel drums)
- Live's first save opened Save As and wrote a nested `<project>/<project>/` set: the folder had no
  `Ableton Project Info`. Set moved back to the project root (Drums repointed to the project copy,
  tempo envelope deleted, RelativePaths rewritten), nested folder → Trash; bench now creates the marker.
  Previous file kept in `Backup/`.
- One copy: `~/Music/ELEK/Cemalim_129BPM_Cmaj_2026-11-03 2345` and the downloaded `Cemalim.wav`
  → Trash after `cmp` against the project copies. The ledger's `kaynak` paths still name the old wav.
- Song at bar 601 (beat 2400–2752), **103 BPM** (SampleChopVol1 median; the record is 126.4, chops
  stretch ×0.815). 88 bars: Intro 8 · Verse 16 · Break 4 · Verse 16 · Hook 8 · Verse 16 · Break 4 ·
  Hook 8 · Outro 8, one locator per section. Shape from the owner's sample beats (measured).
  - BEAT Sample 42 clips (intro 0:01.8 ×16 beats, carrier 3:49.7 ×2 bars, hook 7:21.4 ×2 bars),
    BEAT Bas 32 (same regions from the Bass stem), BEAT Vokal 6 (2-beat accent from 0:40.3, half a bar
    before each 8-bar line, Tovbe's 'vurgu').
  - BEAT Davul: Drum Rack, 9 Woodpanel pads (Uptown kick/snare/ghost/hats/open/toms, Parlor rim;
    copied to `Samples/Imported/Woodpanel`), 9 MIDI clips, 1,368 notes; pattern from Loom
    genre_evidence funk+hiphop, 16th swing +0.04 beat, fills every 8th bar, no kick in breaks, kick-only outro.
  - Read back from Live: tempo 103, clip counts as above, 0 repairs, 0 missing, 14 audio files /
    227 refs all inside the project.
- Not verified: how any of it sounds. Regions were chosen by the bench scorer, not by ear.

### 2026-11-04 00:25 — STOPPED by the owner ("bu işi durdur, sonra bakarız")
- Owner: stems not on the tracks, drums not written (they sat at bars 321 / 601, out of view), hip-hop
  should be slower. Asked for: project at the stems' tempo, stems in, warp on, check the tempo sits on
  the drums, prove equal speed by length, then Complex Pro at the ideal funk hip-hop tempo.
- **Live's auto-warp broke the stems:** after import Live analysed each stem on its own; read back at
  103 BPM they were Drums 987.1 / Bass 1000.2 / Other 495.7 / Vocals 498.5 beats (Other and Vocals at
  half tempo). The files are equal: all five 20,644,916 frames (468.139 s). The BEAT chops in
  `Cemalim Tezgah.als` were cloned from those clips and are not trustworthy.
- A constant tempo does not sit on this drummer: drum-stem beats drift ±237 ms per 30 s window against
  126.4 (±215 ms against 129.2); local tempo 126.0–130.8, mean 127.50.
- Beats (librosa, drums stem): 962, 5.097–457.346 s, one interval < 400 ms (7.4 s). Downbeat: kick
  (40–120 Hz) 6× stronger on phase 2, snare (1.5–5 kHz) on phases 1/3 → 6.084 s is a bar start.
  Beats and the builder scripts are in the project's `.loom/` (cemalim_beats.npy, cemalim_beat_set.py,
  cemalim_drums.py, cemalim_chops.py).
- `Cemalim Beat.als` written (NOT yet opened in Live): 4 stems from beat 3.36 to 1000.12, 964 identical
  warp markers each (one per drummer beat), Complex Pro, tempo 127.50, Woodpanel kit track with no
  clips, Reverb/Delay returns kept, no locators. First version was rejected by Live ("Track has more
  send knobs than set has return tracks": the returns had been removed); fixed file not yet loaded.
- Live is showing an empty Untitled set. `Cemalim Tezgah.als` on disk = the 00:04 state (sorted chops).
- Next: open `Cemalim Beat.als`, read back lengths (expect 996.77 beats each), render the drums stem
  pre-fx and measure onset drift against the grid, then set the funk hip-hop tempo and write drums.

### Next session
- Rate: `python3 agent.py rate <id> <0-10> --not "..."`; after editing the set,
  `python3 bench.py --diff "<proposal.json>" "<saved .als>"` measures what was kept.
