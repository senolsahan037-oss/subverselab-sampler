#!/usr/bin/env python3
"""SubverseLab Sampler — chop tezgahi.

WAV yazmaz. Onerilen chop'lari bir Ableton projesine, her aday kendi 32 barlik
blogunda ve kendi kanallarinda olacak sekilde yazar. Clip'ler kaydin ORIJINAL
dosyasina bakar; kesim, clip'in bolgesidir — yani Live'da elle tasinabilir,
uzatilabilir, silinebilir.

    python3 bench.py kayit.wav --template proje.als --out tezgah.als --count 8

Amac teslim degil, ogrenme: sen tezgah uzerinde calisirsin, sonra
`python3 bench.py --diff tezgah.als kaydettigin.als` hangi onerinin kaldigini,
hangisinin tasindigini, hangisinin silindigini olcer.

Tek tempo: proje tek bir BPM tasir (Live'da bolum bazli tempo bir eklentiden
yazilamaz). Locator adina olculen gercek BPM ve ton yazilir.
"""

import argparse
import copy
import gzip
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine import alsguard
from engine import harvest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BEATS_PER_BAR = 4
WARP_MODE_VALUES = {"beats": 0, "tones": 1, "texture": 2, "repitch": 3,
                    "complex": 4, "complexpro": 6}


def load(path):
    with gzip.open(path) as fh:
        return ET.fromstring(fh.read())


def save(root, path):
    """Live'in yazdigi bicimi birebir taklit et.

    Olculdu 2026-09-02: ET'nin varsayilan bildirimi tek tirnak ve kucuk harf
    ('1.0' / utf-8) yaziyor, Live ise cift tirnak ve UTF-8 yaziyor. gzip de
    varsayilan olarak dosya adini ve zamani basliga gomuyor; Live'in dosyalarinda
    ikisi de bos. Farkin acmaya engel olup olmadigi ayrica sinandi.
    """
    body = ET.tostring(root, encoding="unicode")
    data = ('<?xml version="1.0" encoding="UTF-8"?>\n' + body).encode("utf-8")
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as fh:
            fh.write(data)


def val(el, tag):
    e = el.find(tag)
    return e.get("Value") if e is not None else None


def setval(el, tag, value):
    e = el.find(tag)
    if e is None:
        e = ET.SubElement(el, tag)
    e.set("Value", str(value))


def clip_source(clip):
    for sr in clip.iter("SampleRef"):
        fr = sr.find("FileRef")
        if fr is None:
            continue
        n, p = fr.find("Name"), fr.find("Path")
        if n is not None and n.get("Value"):
            return n.get("Value")
        if p is not None and p.get("Value"):
            return os.path.basename(p.get("Value"))
    return None


def track_name(tr):
    e = tr.find("Name/EffectiveName")
    return e.get("Value") if e is not None else "?"


def set_track_name(tr, name):
    for tag in ("Name/EffectiveName", "Name/UserName"):
        e = tr.find(tag)
        if e is not None:
            e.set("Value", name)


MAIN_EVENTS = "DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events"


def events_of(track):
    """Track'in arrangement clip kabi.

    Live 12'de iki kap var: ana dizici ve take lane'ler. Olculdu 2026-09-02:
    ornek projede 492 clip'in 482'si ana dizicide, 10'u take lane'de. Once
    ana diziciye bakilir.
    """
    main = track.find(MAIN_EVENTS)
    if main is not None:
        return main
    lane = track.find("TakeLanes/TakeLanes/TakeLane")
    return lane.find("ClipAutomation/Events") if lane is not None else None


def global_max_id(root):
    """Belgedeki en buyuk Id — kopyalara buradan devam edilir."""
    best = 0
    for e in root.iter():
        v = e.get("Id")
        if v is None:
            continue
        try:
            best = max(best, int(v))
        except ValueError:
            pass
    return best


def reindex(subtree, start_id):
    """Kopyalanan altagactaki BUTUN Id'leri benzersiz yap, ic referanslari duzelt.

    Olculdu 2026-09-02: bir AudioTrack'i deepcopy edip eklemek 50'den fazla
    eleman turunde Id'yi cogaltiyordu (163 AutomationTarget, 100 ModulationTarget,
    77 WarpMarker...). Live boyle bir seti hic acmiyor — bos projeye dusuyor.
    Once tum Id'ler yeniden numaralanir, sonra o Id'lere bakan referanslar
    (PointeeId ve Value ile isaret eden esler) ayni haritayla guncellenir.
    """
    mapping = {}
    next_id = start_id
    for el in subtree.iter():
        old = el.get("Id")
        if old is None:
            continue
        next_id += 1
        mapping[old] = str(next_id)
        el.set("Id", mapping[old])

    for el in subtree.iter():
        v = el.get("Value")
        if v is not None and v in mapping and el.tag.endswith(("PointeeId", "Pointee")):
            el.set("Value", mapping[v])
    return next_id, mapping


def max_id(root, tag):
    best = -1
    for e in root.iter(tag):
        try:
            best = max(best, int(e.get("Id", -1)))
        except (TypeError, ValueError):
            pass
    return best


def empty_tracks(root):
    """Sablondaki BOS audio track'ler — tezgah bunlari kullanir.

    Track KLONLAMIYORUZ. Bir AudioTrack'i deepcopy etmek beraberinde butun
    cihazlari, zarflari ve isaretcileri getiriyor; olculdu 2026-09-02, Live
    boyle bir seti yukluyor ama saniyeler icinde segfault ile cokuyordu.
    Kanallari Live'in kendisi yaratsin, biz sadece iceriklerini yazalim.
    """
    out = []
    for track in root.iter("AudioTrack"):
        events = events_of(track)
        if events is not None and len(list(events)) == 0:
            out.append(track)
    return out


MIDI_EVENTS = "DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events"


def empty_midi_tracks(root):
    """Sablondaki BOS MIDI track'ler: clip'i ve cihazi olmayanlar."""
    out = []
    for track in root.iter("MidiTrack"):
        events = track.find(MIDI_EVENTS)
        devs = track.find("DeviceChain/DeviceChain/Devices")
        if events is not None and len(list(events)) == 0 and (devs is None or len(list(devs)) == 0):
            out.append(track)
    return out


def set_manual(el, tag, value):
    """<Tag><Manual Value=../></Tag> bicimindeki cihaz parametresini yaz; Manual yoksa dogrudan."""
    if isinstance(value, bool):
        value = "true" if value else "false"
    target = el.find(tag + "/Manual")
    if target is None:
        target = el.find(tag)
    if target is None:
        return False
    target.set("Value", str(value))
    return True


def adopt_simpler_sample(rack, audio_path, start_s, end_s, project_dir, onsets=(), bpm=120.0):
    """Hasat edilen Slicing-Simpler'i tezgahin kaydina ve secilen bolgeye bagla.

    Prototip Tovbe'nin other.wav'ina bakiyordu; SampleRef/FileRef adopt_record ile
    ayni kurallarla yeniden kurulur — ama SADECE Simpler'in MultiSamplePart'i.
    Rack icinde baska FileRef'ler de var (Max cihazinin .amxd'si, preset
    referanslari); onlara dokunulmaz. Bolge sinirlari ornek sayisiyla yazilir
    (SampleStart/End + SustainLoop). Onset listesi Transient stili icin:
    SlicePoint(TimeInSeconds, Rank, NormalizedEnergy) — sema Tovbe'den olculdu.
    """
    import soundfile as sf

    part = rack.find(".//OriginalSimpler//MultiSamplePart")
    if part is None:
        raise SystemExit("rack icinde Simpler MultiSamplePart yok — fixture beklenmedik")
    with sf.SoundFile(audio_path) as handle:
        frames, rate = len(handle), handle.samplerate
    name = os.path.basename(audio_path)
    try:
        relative = os.path.relpath(audio_path, project_dir)
    except ValueError:
        relative = name

    ref = part.find("SampleRef")
    if ref is None or ref.find("FileRef") is None:
        raise SystemExit("Simpler SampleRef/FileRef yok")
    # Olculdu 2026-09-03 (Live log: 'Tovbe.mp3 could not be opened'): ayni
    # dosyaya bakan audio clip acilirken Simpler acilmiyordu. Uc fark vardi —
    # RelativePathType 3 (clip'te 1), SourceContext/OriginalFileRef hala eski
    # sample'a bakiyordu, warp marker'lar eski sample'in zamanindaydi.
    # SampleRef altindaki BUTUN FileRef'ler (SourceContext dahil) ayni kayda yazilir.
    for fr in ref.iter("FileRef"):
        for tag, value in (("Path", audio_path), ("RelativePath", relative),
                           ("RelativePathType", "1"),
                           ("OriginalFileSize", str(os.path.getsize(audio_path))),
                           ("OriginalCrc", "0"), ("Type", "2")):
            el = fr.find(tag)
            if el is not None:
                el.set("Value", value)
        for extra in ("Name", "HasRelativePath"):
            el = fr.find(extra)
            if el is not None:
                fr.remove(el)
    for bcp in ref.iter("BrowserContentPath"):
        bcp.set("Value", "")
    setval(ref, "DefaultDuration", frames)
    setval(ref, "DefaultSampleRate", rate)
    setval(ref, "LastModDate", int(os.path.getmtime(audio_path)))

    # Warp haritasi: adopt_record ile ayni — sabit tempo, iki marker, butun dosya.
    duration_s = frames / float(rate)
    markers = part.find("SampleWarpProperties/WarpMarkers")
    if markers is not None:
        for old in list(markers):
            markers.remove(old)
        for index, (sec, beat) in enumerate(((0.0, 0.0), (duration_s, duration_s * bpm / 60.0)), start=1):
            m = ET.SubElement(markers, "WarpMarker")
            m.set("Id", str(index))
            m.set("SecTime", f"{sec:.9f}")
            m.set("BeatTime", f"{beat:.9f}")

    s0 = max(0, int(round(start_s * rate)))
    s1 = min(frames, int(round(end_s * rate)))
    setval(part, "Name", os.path.splitext(name)[0])
    setval(part, "SampleStart", s0)
    setval(part, "SampleEnd", s1)
    for loop_tag in ("SustainLoop", "ReleaseLoop"):
        loop = part.find(loop_tag)
        if loop is not None:
            setval(loop, "Start", s0)
            setval(loop, "End", s1)

    pts = part.find("InitialSlicePointsFromOnsets")
    if pts is not None:
        for old in list(pts):
            pts.remove(old)
        for t, energy in onsets:
            if start_s <= t <= end_s:
                sp = ET.SubElement(pts, "SlicePoint")
                sp.set("TimeInSeconds", f"{t:.9f}")
                sp.set("Rank", "0")
                sp.set("NormalizedEnergy", f"{float(energy):.6f}")
    for tag in ("SlicePoints", "ManualSlicePoints", "BeatSlicePoints", "RegionSlicePoints"):
        lst = part.find(tag)
        if lst is not None:
            for old in list(lst):
                lst.remove(old)
    return {"frames": frames, "sample_rate": rate, "region_samples": (s0, s1)}


def apply_arpslice(rack, meta):
    """Uretilen ayar demetini rack'e yaz: Arpeggiator + Simpler dilimleme."""
    arp = rack.find(".//MidiArpeggiator")
    if arp is None:
        raise SystemExit("rack icinde MidiArpeggiator yok")
    for tag, value in meta["arp"].items():
        set_manual(arp, tag, value)
    simpler = rack.find(".//OriginalSimpler")
    set_manual(simpler.find("Globals"), "PlaybackMode", 2)
    part = simpler.find(".//MultiSamplePart")
    for tag, value in meta["slice"].items():
        setval(part, tag, value)
    return True


def write_midi_clip(events, proto, at_beats, length_beats, keys, note_len, velocity, name):
    """Prototipten tek (veya birkac) basili notali MIDI clip yaz."""
    clip = copy.deepcopy(proto)
    clip.set("Id", str(len(list(events))))
    clip.set("Time", str(round(at_beats, 6)))
    setval(clip, "CurrentStart", round(at_beats, 6))
    setval(clip, "CurrentEnd", round(at_beats + length_beats, 6))
    loop = clip.find("Loop")
    if loop is not None:
        setval(loop, "LoopStart", 0)
        setval(loop, "LoopEnd", round(length_beats, 6))
        setval(loop, "StartRelative", 0)
        setval(loop, "OutMarker", round(length_beats, 6))
        setval(loop, "HiddenLoopStart", 0)
        setval(loop, "HiddenLoopEnd", round(length_beats, 6))
    setval(clip, "Name", name)
    key_tracks = clip.find("Notes/KeyTracks")
    if key_tracks is None or len(list(key_tracks)) == 0:
        raise SystemExit("MIDI clip prototipinde KeyTracks yok")
    proto_kt = list(key_tracks)[0]
    for old in list(key_tracks):
        key_tracks.remove(old)
    for index, key in enumerate(keys):
        kt = copy.deepcopy(proto_kt)
        kt.set("Id", str(index))
        setval(kt, "MidiKey", int(key))
        notes = kt.find("Notes")
        for old in list(notes):
            notes.remove(old)
        ev = ET.SubElement(notes, "MidiNoteEvent")
        ev.set("Time", "0")
        ev.set("Duration", f"{note_len:g}")
        ev.set("Velocity", f"{velocity:g}")
        ev.set("OffVelocity", "64")
        ev.set("NoteId", str(index + 1))
        key_tracks.append(kt)
    events.append(clip)
    return clip


def insert_track(tracks_holder, track):
    """Yeni audio track'i ReturnTrack'lerden ONCE koy.

    Olculdu 2026-09-02: Live'in Tracks listesi '...AudioTrack, ReturnTrack,
    ReturnTrack' diye biter. Sona eklemek return'lari ortada birakiyor ve set
    acilmiyor.
    """
    children = list(tracks_holder)
    index = len(children)
    for i, child in enumerate(children):
        if child.tag in ("ReturnTrack", "MainTrack"):
            index = i
            break
    tracks_holder.insert(index, track)


def add_locator(root, time_beats, name, next_id):
    holder = root.find(".//Locators/Locators")
    if holder is None:
        return None
    loc = ET.SubElement(holder, "Locator")
    loc.set("Id", str(next_id))
    for tag, v in (("LomId", 0), ("Time", time_beats), ("Name", name),
                   ("Annotation", ""), ("IsSongStart", "false")):
        ET.SubElement(loc, tag).set("Value", str(v))
    return loc


def repoint(clip, audio_path):
    """Kopyalanan clip'i gercek ses dosyasina baglar.

    SADECE var olan elemanlari gunceller. Olculdu 2026-09-02: `setval` bulamadigi
    icin FileRef'in sonuna <Name> ve <HasRelativePath> ekliyordu; sablonun
    calisan FileRef'inde bu ikisi YOK ve fazladan eleman Live'in sample'i
    cozmesini engelliyor ("sample offline"). Yol, boyut ve CRC dogru olsa bile.
    """
    # Prototip zaten dogru dosyaya bakiyorsa HIC DOKUNMA. Olculdu 2026-09-02:
    # ayni dosya icin farkli OriginalCrc yazmak Live'in belge capindaki sample
    # havuzunu bozuyor ve dokunulmamis clip'lerin sesleri de offline oluyor.
    for fr in clip.iter("FileRef"):
        existing = fr.find("Path")
        if existing is not None and existing.get("Value") == audio_path:
            return
        break

    name = os.path.basename(audio_path)
    size = str(os.path.getsize(audio_path))
    # OriginalCrc prototipten geliyor ve baska bir dosyanin icerigine ait.
    # Ayni boyutta farkli icerik Live'in dogrulamasini dusuruyor ve sample
    # "could not be opened" oluyor. Sifirlanip boyut gercek degerle yazilir.
    for fr in clip.iter("FileRef"):
        for tag, value in (("Path", audio_path), ("RelativePath", name),
                           ("OriginalFileSize", size), ("OriginalCrc", "0")):
            el = fr.find(tag)
            if el is not None:
                el.set("Value", value)
        for extra in ("Name", "HasRelativePath"):
            el = fr.find(extra)
            if el is not None:
                fr.remove(el)


DEFAULT_TEMPLATE = next(
    (p for p in (f"/Applications/Ableton Live 12 {ed}.app/Contents/App-Resources/"
                 "Builtin/Templates/DefaultLiveSet.als" for ed in ("Suite", "Standard", "Intro"))
     if os.path.exists(p)),
    "/Applications/Ableton Live 12 Suite.app/Contents/App-Resources/Builtin/Templates/DefaultLiveSet.als")


def prepare_project(project_dir, record_path, template=None):
    """Temiz bir tezgah projesi kurar ve kaydi icine alir.

    Tezgahi kullanicinin kendi sarkisinin klasorune yazmak yanlisti: sablon
    olarak o proje kullanilinca acilan sey tezgah degil, bitmis sarkinin
    icine serpistirilmis clip'ler oluyordu. Bunun yerine Live'in kendi bos
    sablonundan (0 clip, 2 bos audio track) ayri bir proje kurulur ve kayit
    Live'in yaptigi gibi Samples/Imported altina kopyalanir — boylece goreli
    yol temiz cozulur ve proje kendi kendine yeter.
    """
    project_dir = os.path.abspath(os.path.expanduser(project_dir))
    samples = os.path.join(project_dir, "Samples", "Imported")
    os.makedirs(samples, exist_ok=True)
    # Live bir klasoru ancak icinde "Ableton Project Info" varsa proje sayar.
    # Olculdu 2026-11-03: bu klasor yokken ilk kayitta Save As acildi ve Live
    # seti "<proje>/<proje>/" diye ic ice yeni bir projeye yazdi.
    os.makedirs(os.path.join(project_dir, "Ableton Project Info"), exist_ok=True)

    source = os.path.abspath(os.path.expanduser(template or DEFAULT_TEMPLATE))
    if not os.path.exists(source):
        raise SystemExit(f"Live'in bos sablonu bulunamadi: {source}")

    # Kayit tezgaha WAV olarak girer. Olculdu 2026-09-03: Live'in kendi yazdigi
    # bir mp3 clip'inde DefaultDuration, soundfile'in kare sayisindan 3.362 kare
    # (76 ms) farkliydi — mp3 decoder farki. Audio clip bunu tolere ediyor,
    # Simpler'in ornek analizi etmiyor (arp kanallarinda dilim gorunmedi).
    # WAV'da kare sayisi kesindir; ffmpeg ile 44,1 kHz'e cevrilir, kanal korunur.
    base, ext = os.path.splitext(os.path.basename(record_path))
    if ext.lower() not in (".wav", ".aif", ".aiff"):
        inside = os.path.join(samples, base + ".wav")
        if not os.path.exists(inside):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", record_path,
                            "-ar", "44100", "-c:a", "pcm_s16le", inside], check=True)
    else:
        inside = os.path.join(samples, os.path.basename(record_path))
        if not os.path.exists(inside):
            shutil.copy2(record_path, inside)

    template_copy = os.path.join(project_dir, "_template.als")
    shutil.copy2(source, template_copy)
    return template_copy, inside


ENVELOPE_TARGETS = {
    "transposition": "TranspositionModulationTarget",
    "grainsize": "GrainSizeModulationTarget",
    "flux": "FluxModulationTarget",
    "volume": "VolumeModulationTarget",
    "sampleoffset": "SampleOffsetModulationTarget",
    "transient": "TransientEnvelopeModulationTarget",
    "formants": "ComplexProFormantsModulationTarget",
    "envelope": "ComplexProEnvelopeModulationTarget",
}
ENVELOPE_SENTINEL = "-63072000"

# Bir envelope yalnizca ilgili warp modunda is gorur. Kullanicinin kurali
# (2026-09-03) ve 52 surumluk kendi verisi ortusuyor: Beats projesinde yalnizca
# SampleOffset (512 envelope) ve Transposition (389) kullanilmis; GrainSize/Flux
# hic gecmiyor cunku o proje Texture kullanmiyor.
ENVELOPE_MODES = {
    "grainsize": {"texture"},
    "flux": {"texture"},
    "sampleoffset": {"beats"},
    "transient": {"beats"},
    "formants": {"complexpro"},
    "envelope": {"complexpro"},
    "transposition": None,   # her modda calisir
    "volume": None,
}


def add_envelopes(clip, track, spec, loop_start, warp=None, region_beats=None):
    """Clip envelope yazar — sample'i clip icinde manipule eden sey budur.

    Yapisi kullanicinin Live'da elle cizdigi envelope'tan alindi (2026-09-03):
    ClipEnvelope > EnvelopeTarget/PointeeId + Automation/Events/FloatEvent.
    Zaman birimi clip'in SAMPLE zaman cizgisidir — LoopStart/LoopEnd ile ayni —
    ve ilk nokta her zaman -63072000 sentineliyle baslangic degerini verir.
    Modulasyon hedefleri her audio track'in MainSequencer'inda hazir durur; biz
    yalnizca Id'lerini okuyup gosteririz.
    """
    # Live'in kapsayicisi IC ICE IKI katmanli: <Envelopes><Envelopes><ClipEnvelope/>.
    # Olculdu 2026-09-03: dis katmana koyunca Live envelope'u hic gormuyor —
    # clip basinda mavi nokta cikmiyor, egri duz kaliyor.
    holder = clip.find("Envelopes/Envelopes")
    if holder is None:
        outer = clip.find("Envelopes")
        holder = ET.SubElement(outer, "Envelopes") if outer is not None else None
    if holder is None or not spec:
        return 0
    written = 0
    for name, points in spec.items():
        tag = ENVELOPE_TARGETS.get(name)
        if not tag:
            continue
        allowed = ENVELOPE_MODES.get(name)
        if allowed is not None and warp not in allowed:
            # Modla eslesmeyen envelope sessizce hicbir sey yapmaz — yazmayiz.
            continue
        target = track.find(f".//{tag}")
        if target is None or not target.get("Id"):
            continue
        envelope = ET.SubElement(holder, "ClipEnvelope")
        envelope.set("Id", str(written))
        ET.SubElement(ET.SubElement(envelope, "EnvelopeTarget"),
                      "PointeeId").set("Value", target.get("Id"))
        automation = ET.SubElement(envelope, "Automation")
        events = ET.SubElement(automation, "Events")
        first = ET.SubElement(events, "FloatEvent")
        first.set("Id", "0")
        first.set("Time", ENVELOPE_SENTINEL)
        first.set("Value", str(points[0][1]))
        # Bolge disina tasan nokta ne gorunur ne is gorur — elenir.
        if region_beats:
            points = [(o, v) for o, v in points if 0 <= float(o) <= region_beats]
            if not points:
                continue
        for index, (offset, value) in enumerate(points, start=1):
            event = ET.SubElement(events, "FloatEvent")
            event.set("Id", str(index))
            event.set("Time", f"{loop_start + float(offset):.6f}")
            event.set("Value", str(value))
        view = ET.SubElement(automation, "AutomationTransformViewState")
        ET.SubElement(view, "IsTransformPending").set("Value", "false")
        ET.SubElement(view, "TimeAndValueTransforms")
        ET.SubElement(ET.SubElement(envelope, "LoopSlot"), "Value")
        scroller = ET.SubElement(envelope, "ScrollerTimePreserver")
        ET.SubElement(scroller, "LeftTime").set("Value", "0")
        ET.SubElement(scroller, "RightTime").set("Value", "0")
        written += 1
    return written


def adopt_record(clip, audio_path, bpm, project_dir):
    """Kopyalanan clip'i BASKA bir kayda baglar — sablonda hic gecmemis olsa bile.

    Prototipten gelen her sey o kaydin kendisine aitti: dosya yolu, kare sayisi,
    ornekleme hizi ve 75 warp marker (yani tempo haritasi). Hepsi yeniden kurulur.
    Warp haritasi sabit tempo varsayimiyla IKI markerdan olusur: 0 sn -> 0 vurus
    ve sure -> sure*bpm/60 vurus. Kaydin temposu gercekten sabit degilse dogrulari
    Live'da elle duzeltirsin; burada tahmin edilen tek sey odur ve soylenir.
    """
    import soundfile as sf

    with sf.SoundFile(audio_path) as handle:
        frames = len(handle)
        rate = handle.samplerate
    duration_s = frames / float(rate)
    total_beats = duration_s * bpm / 60.0

    name = os.path.basename(audio_path)
    try:
        relative = os.path.relpath(audio_path, project_dir)
    except ValueError:
        relative = name

    for fr in clip.iter("FileRef"):
        for tag, value in (("Path", audio_path), ("RelativePath", relative),
                           ("OriginalFileSize", str(os.path.getsize(audio_path))),
                           ("OriginalCrc", "0"), ("Type", "2")):
            el = fr.find(tag)
            if el is not None:
                el.set("Value", value)
        for extra in ("Name", "HasRelativePath"):
            el = fr.find(extra)
            if el is not None:
                fr.remove(el)

    for ref in clip.iter("SampleRef"):
        setval(ref, "DefaultDuration", frames)
        setval(ref, "DefaultSampleRate", rate)
        setval(ref, "LastModDate", int(os.path.getmtime(audio_path)))

    markers = clip.find("WarpMarkers")
    if markers is not None:
        for old in list(markers):
            markers.remove(old)
        for index, (sec, beat) in enumerate(((0.0, 0.0), (duration_s, total_beats)), start=1):
            marker = ET.SubElement(markers, "WarpMarker")
            marker.set("Id", str(index))
            marker.set("SecTime", f"{sec:.9f}")
            marker.set("BeatTime", f"{beat:.9f}")

    loop = clip.find("Loop")
    if loop is not None:
        setval(loop, "OutMarker", round(total_beats, 6))
        setval(loop, "HiddenLoopStart", 0)
        setval(loop, "HiddenLoopEnd", round(total_beats, 6))
    return {"frames": frames, "sample_rate": rate,
            "duration_s": round(duration_s, 3), "total_beats": round(total_beats, 3)}


def inject_devices(track, names, id_cursor):
    """Hasat edilmis cihazlari track'in zincirine koy; yeni id imlecini dondur.

    Cihazlar Live'in yazdigi altagaclar (engine/harvest). Iki kural:
      * altagactaki BUTUN Id'ler belge capinda benzersiz olmali -> reindex
      * cihazin KENDI Id'si ise Devices listesi icinde benzersiz kucuk bir
        sayi (Tovbe'de 0,1,2,5,6) — reindex'in verdigi buyuk sayi yerine
        liste sirasi yazilir; ona bakan referans yok, olculdu 2026-09-03.
    """
    devs = track.find("DeviceChain/DeviceChain/Devices")
    if devs is None:
        raise SystemExit("track'te Devices listesi yok — sablon beklenmedik")
    placed = []
    for name in names or ():
        el = harvest.load_fixture(name)
        neutralize_routing(el)
        # <Chain> fixture: .adg rack'inden alinmis duz cihaz listesi
        members = list(el) if el.tag == "Chain" else [el]
        for member in members:
            id_cursor, _ = reindex(member, id_cursor)
            member.set("Id", str(len(list(devs))))
            devs.append(member)
            placed.append(member)
    return id_cursor, placed


def neutralize_routing(subtree):
    """Hasat edilen altagactaki dis yonlendirmeleri sifirla.

    Olculdu 2026-09-03: Tovbe 35-B-Slice rack'i icindeki (kapali) Gate, Tovbe'nin
    'Kick Buss' kanalina (Track.60) sidechain'liydi; tezgahta o kanal yok ve
    alsguard 'var olmayan track' diye reddetti. Kaynak projeye ait her
    AudioIn/Track.* hedefi 'AudioIn/None' yapilir; sidechain anahtari kapatilir.
    route_sidechain sonradan yeni hedef yazabilir.
    """
    cleared = 0
    for rt in subtree.iter("Routable"):
        t = rt.find("Target")
        if t is not None and (t.get("Value") or "").startswith("AudioIn/Track."):
            t.set("Value", "AudioIn/None")
            setval(rt, "UpperDisplayString", "No Output")
            setval(rt, "LowerDisplayString", "")
            cleared += 1
    if cleared:
        for sc in subtree.iter("SideChain"):
            on = sc.find("OnOff")
            if on is not None:
                setval(on, "Manual", "false")
    return cleared


def route_sidechain(device, source_track):
    """Cihazin sidechain girisini baska bir track'in Post FX cikisina bagla.

    Format Tovbe'den olculdu: Target 'AudioIn/Track.<Id>/PostFxOut',
    UpperDisplayString kaynak track adi, LowerDisplayString 'Post FX'.
    """
    rt = device.find("SideChain/RoutedInput/Routable")
    if rt is None:
        return False
    setval(rt, "Target", f"AudioIn/Track.{source_track.get('Id')}/PostFxOut")
    setval(rt, "UpperDisplayString", track_name(source_track))
    setval(rt, "LowerDisplayString", "Post FX")
    on = device.find("SideChain/OnOff")
    if on is not None:
        setval(on, "Manual", "true")
    return True


def build(template, record_name, blocks, out_path, block_bars=32, start_bar=0,
          audio_path=None, project_bpm=None):
    """blocks: [{'title','bpm','key','chops':[{'mod','baslangic_s','bitis_s','puan'}]}]"""
    root = load(template)
    base_dupes = alsguard.baseline(root)

    proto_clip = None
    proto_track = None
    for tr in root.iter("AudioTrack"):
        for c in tr.iter("AudioClip"):
            if clip_source(c) == record_name:
                proto_clip, proto_track = c, tr
                break
        if proto_clip is not None:
            break
    adopt = False
    if proto_clip is None and audio_path:
        adopt = True   # kayit sablonda yok -> clip bastan bu kayda baglanacak
        # ONCE sablondaki GERCEK bir clip: onu Live'in kendisi yazmistir, yani
        # warp haritasi ve butun alanlari gecerlidir. Olculdu 2026-09-03: araci
        # ile gelen bos iskeleti tercih etmek "Empty warp marker array" veriyordu.
        for track in root.iter("AudioTrack"):
            found = next(iter(track.iter("AudioClip")), None)
            if found is not None:
                proto_clip, proto_track = found, track
                break
        # Sablonda hic clip yoksa son care olarak araci ile gelen iskelet.
        if proto_clip is None:
            skeleton = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "engine", "fixtures", "audio_clip_skeleton.xml")
            if os.path.exists(skeleton):
                with open(skeleton) as fh:
                    proto_clip = ET.fromstring(fh.read())
                proto_track = next(iter(root.iter("AudioTrack")), None)

    if proto_clip is None:
        raise SystemExit(
            f"sablonda '{record_name}' kaydina bakan bir clip yok.\n"
            "Tezgah, clip'in ses dosyasi baglantisini ve warp isaretlerini bu\n"
            "prototipten kopyalar; onsuz gecerli bir clip uretemez.")

    tempo_el = root.find(".//Tempo/Manual")
    tempo = float(tempo_el.get("Value")) if tempo_el is not None else 120.0
    if project_bpm:
        # Izgara ile projenin temposu AYNI olmali. Olculdu 2026-09-03: sablon
        # 90 BPM iken izgara 103'te kurulunca 1 barlik teknik 0.87 bar cikiyordu.
        tempo = float(project_bpm)
        if tempo_el is not None:
            tempo_el.set("Value", f"{tempo}")
        # Sablonda Tempo'nun otomasyon zarfi varsa Live Manual'i degil zarfi
        # calar. Olculdu 2026-11-03: tezgah_sablon.als'te tek noktali zarf 90
        # BPM tasiyordu; Manual 126,4 yazilan Cemalim seti Live'da 90'da acildi
        # ve butun clip'ler %71 hizda calisti. Zarfin noktalari da yazilir.
        tempo_node = root.find(".//Tempo")
        target = tempo_node.find("AutomationTarget") if tempo_node is not None else None
        if target is not None:
            for env in root.iter("AutomationEnvelope"):
                pointee = env.find("EnvelopeTarget/PointeeId")
                if pointee is not None and pointee.get("Value") == target.get("Id"):
                    for event in env.iter("FloatEvent"):
                        event.set("Value", f"{tempo}")

    id_cursor = global_max_id(root)
    next_loc_id = max_id(root, "Locator") + 1

    needed = sum(len({c["mod"] for c in blk["chops"] if c["mod"] != "arpslice"}) for blk in blocks)
    needed_midi = sum(1 for blk in blocks if any(c["mod"] == "arpslice" for c in blk["chops"]))
    free = empty_tracks(root)
    free_midi = empty_midi_tracks(root)
    if len(free_midi) < needed_midi:
        raise SystemExit(
            f"sablonda {len(free_midi)} bos MIDI track var, {needed_midi} gerekiyor.\n"
            f"Live'da sablona {needed_midi - len(free_midi)} bos MIDI track ekleyip kaydet.")
    midi_proto = harvest.load_fixture("midi_clip_proto") if needed_midi else None
    if len(free) < needed:
        raise SystemExit(
            f"sablonda {len(free)} bos audio track var, {needed} gerekiyor.\n"
            "Tezgah track KLONLAMAZ — klonlamak Live'i cokertiyordu. Live'da\n"
            f"sablona {needed - len(free)} bos audio track ekleyip kaydet, tekrar calistir.")

    written = []
    slot = 0
    track_by_label = {}
    pending_sidechain = []
    for bi, block in enumerate(blocks):
        block_start = (start_bar + bi * block_bars) * BEATS_PER_BAR
        label = f"{block['title']} · {block['bpm']:.0f} BPM"
        if block.get("key"):
            label += f" · {block['key']}"
        add_locator(root, block_start, label, next_loc_id)
        next_loc_id += 1

        by_mode = {}
        for chop in block["chops"]:
            by_mode.setdefault(chop["mod"], []).append(chop)

        for mode, chops in by_mode.items():
            if mode == "arpslice":
                # MIDI kanali: hasat edilen Slicing-Simpler + Arpeggiator rack'i,
                # tek basili notali clip'ler. Kullanicinin kendi teknigi
                # (Tovbe 35-B-Slice, Felekten Beter 38-...), 10 olculen demet.
                track = free_midi.pop(0)
                set_track_name(track, block.get("label") or f"{block['title'][:22]} · arp")
                devs = track.find("DeviceChain/DeviceChain/Devices")
                rack = harvest.load_fixture("arp_slice_rack")
                # Max for Live cihazlari nakle dayanmiyor: olculdu 2026-09-03,
                # rack icindeki 'Envelope MIDI' yuklenirken MxDCore 'Can't obtain
                # live set' verdi ve Live coktu. Teknigin parcasi degil (arp +
                # dilimleme); rack'ten cikarilir. Yerli cihazlar kalir.
                for devs_in in rack.iter("Devices"):
                    for d in [d for d in devs_in if d.tag.startswith("MxDevice")]:
                        devs_in.remove(d)
                    for index, d in enumerate(devs_in):
                        d.set("Id", str(index))
                neutralize_routing(rack)
                id_cursor, _ = reindex(rack, id_cursor)
                # Rack ICINDEKI Devices listelerinde cihazin kendi Id'si liste
                # sirasi olmali (Tovbe'de 0,1,2,5,6) — reindex'in buyuk sayisi
                # degil; inject_devices ile ayni kural, ona bakan referans yok.
                for devs_in in rack.iter("Devices"):
                    for index, d in enumerate(devs_in):
                        d.set("Id", str(index))
                rack.set("Id", str(len(list(devs))))
                devs.append(rack)
                # Rack'ten SONRA audio efektler: MIDI kanali enstrumandan sonra
                # audio zinciri tasir (Tovbe 35-B-Slice rack'inin kendisi Gate +
                # Utility ile bitiyordu). Bilesik teknikler buradan gecer.
                id_cursor, placed = inject_devices(track, block.get("devices"), id_cursor)
                track_by_label[block.get("label")] = track
                if block.get("sidechain_from"):
                    pending_sidechain.append((block.get("label"), block["sidechain_from"], placed))
                events = track.find(MIDI_EVENTS)
                cursor = block_start
                for chop in chops:
                    meta = chop["arp"]
                    if not audio_path:
                        raise SystemExit("arpslice icin kaydin ses dosyasi gerekli (--record-path / --project)")
                    adopt_simpler_sample(rack, audio_path, chop["baslangic_s"], chop["bitis_s"],
                                         os.path.dirname(os.path.abspath(out_path)),
                                         chop.get("onsets") or (), tempo)
                    apply_arpslice(rack, meta)
                    m = meta["midi"]
                    clip_len = float(m["spacing_bars"]) * BEATS_PER_BAR
                    repeat = max(1, int(chop.get("repeat") or 1))
                    stride = float(chop.get("stride_beats") or clip_len)
                    run = (repeat - 1) * stride + clip_len
                    if cursor + run > block_start + block_bars * BEATS_PER_BAR:
                        break
                    for rep in range(repeat):
                        at = cursor + rep * stride
                        write_midi_clip(events, midi_proto, at, clip_len, m["keys"],
                                        min(m["note_len_beats"], clip_len + 1.25), m["velocity"],
                                        f"arp {chop.get('etiket','')} x{rep + 1}/{repeat}")
                        written.append({"blok": bi, "mod": mode, "puan": chop["puan"],
                                        "arrangement_beat": round(at, 3),
                                        "kaynak_s": chop["baslangic_s"],
                                        "uzunluk_beat": round(clip_len, 3),
                                        "tekrar": f"{rep + 1}/{repeat}", "arp": chop.get("etiket")})
                    cursor += max(run, float(BEATS_PER_BAR))
                    break  # bir blok = bir rack = bir bolge; ikinci aday ayri blok ister
                continue
            track = free[slot]
            slot += 1
            # Kanal adi TEKNIGI soylemeli. Olculdu 2026-09-03: baslik 22
            # karakterde kesilince teknik adi dusuyor ve alti kanal da ayni
            # gorunuyordu — Live'da hangisinin ne oldugu ayirt edilemiyordu.
            set_track_name(track, block.get("label") or f"{block['title'][:22]} · {mode}")
            # Cihazlar bloga (teknige) aittir, clip'e degil: bir kez, track'e.
            id_cursor, placed = inject_devices(track, block.get("devices"), id_cursor)
            track_by_label[block.get("label")] = track
            if block.get("sidechain_from"):
                pending_sidechain.append((block.get("label"), block["sidechain_from"], placed))
            events = events_of(track)
            cursor = block_start
            for chop in chops:
                length_beats = (chop["bitis_s"] - chop["baslangic_s"]) * tempo / 60.0
                # Saniyeler ms'ye yuvarlandigi icin izgaraya oturan bolge 8,0011
                # vurus cikiyordu; Live 2026-11-03'te 26 clip'i "partly overlapped"
                # diye kirpti. 1/64 vurusa ~1 ms'den yakinsa izgaraya oturt
                # (kirinti'nin bilincli 0,059'u 0,0625'ten 3,5 ms uzak, dokunulmaz).
                snapped = round(length_beats * 64) / 64
                if snapped > 0 and abs(snapped - length_beats) < 0.002:
                    length_beats = snapped
                # Tekrar: AYNI kaynak bolgesi sabit araliklarla birden cok kez
                # yazilir. Olculdu 2026-09-03 (Tovbe, 11 surum): ORIENT kanalinda
                # 67 clip'in hepsi other.wav'in TEK bir yerinden (450,13. vurus)
                # geliyor ve 8 vurusta bir tekrarlaniyor. 307 clip, 82 farkli
                # bolge — kayit taranmiyor, birkac bolge esere tasiniyor.
                repeat = max(1, int(chop.get("repeat") or 1))
                stride = float(chop.get("stride_beats") or length_beats)
                offset = float(chop.get("offset_beats") or 0.0)
                run = offset + (repeat - 1) * stride + length_beats
                if cursor + run > block_start + block_bars * BEATS_PER_BAR:
                    break
                for rep in range(repeat):
                    at = cursor + offset + rep * stride
                    clip = copy.deepcopy(proto_clip)
                    # Clip'in KENDI Id'si listede benzersiz olmali — Live aksi
                    # halde "(Non-unique list ids)" deyip belgeyi reddediyor.
                    # Numaralama GLOBAL degil, her track'in kendi Events listesi
                    # icinde: sablonda 0,1,2,3... seklinde gidiyor.
                    clip.set("Id", str(len(list(events))))
                    # Clip'in ICINI yeniden numaralandirmiyoruz. Olculdu
                    # 2026-09-02: clip icinde AutomationTarget/Pointee yok, yani
                    # gerek yoktu; ama FileRef/SampleRef id'lerini degistirmek
                    # Live'in belge capindaki sample havuzunu bozuyor ve
                    # DOKUNULMAMIS clip'lerin sesleri bile "could not be opened"
                    # oluyordu. Dokunulmamis sablon 0 hatayla acilirken bizimki
                    # 15 hata veriyordu.
                    clip.set("Time", str(round(at, 6)))
                    setval(clip, "CurrentStart", round(at, 6))
                    setval(clip, "CurrentEnd", round(at + length_beats, 6))
                    loop = clip.find("Loop")
                    ls = chop["baslangic_s"] * tempo / 60.0
                    if loop is not None:
                        setval(loop, "LoopStart", round(ls, 6))
                        setval(loop, "LoopEnd", round(ls + length_beats, 6))
                        setval(loop, "StartRelative", 0)
                    if audio_path:
                        if adopt:
                            adopt_record(clip, audio_path, tempo,
                                         os.path.dirname(os.path.abspath(out_path)))
                        else:
                            repoint(clip, audio_path)
                    # Clip ICINDE loop: bolgenin bir parcasi loop'a alinir ve
                    # clip suresi boyunca tekrar eder — sample'i "kiyan" sey budur.
                    loop_bars = chop.get("loop_bars")
                    if loop is not None and loop_bars:
                        loop_beats = float(loop_bars) * BEATS_PER_BAR
                        setval(loop, "LoopEnd", round(ls + loop_beats, 6))
                        setval(loop, "LoopOn", "true")
                    for field, value in (chop.get("clip") or {}).items():
                        setval(clip, field, value)
                    region = (float(chop["loop_bars"]) * BEATS_PER_BAR
                              if chop.get("loop_bars") else length_beats)
                    env_written = add_envelopes(clip, track, chop.get("envelopes"), ls,
                                                chop.get("warp"), region)

                    warp = chop.get("warp")
                    if warp:
                        # Warp modu ve moda ait alanlar clip uzerinde durur; asil
                        # teknik ayrimi budur (Beats vs Complex Pro vs Re-Pitch).
                        setval(clip, "WarpMode", WARP_MODE_VALUES.get(warp, 0))
                        setval(clip, "IsWarped", "true")
                    tag = f"{warp or mode}"
                    if loop_bars:
                        tag += f" loop{loop_bars:g}"
                    if repeat > 1:
                        tag += f" x{rep + 1}/{repeat}"
                    setval(clip, "Name", f"{tag} · {chop['puan']:.0f}")
                    events.append(clip)
                    written.append({"blok": bi, "mod": mode, "puan": chop["puan"],
                                    "arrangement_beat": round(at, 3),
                                    "kaynak_s": chop["baslangic_s"],
                                    "uzunluk_beat": round(length_beats, 3),
                                    "tekrar": f"{rep + 1}/{repeat}"})
                # Kisa dilimler uc uca dizilince dinlenemiyor — olculdu
                # 2026-09-03: uc one-shot 0,3 barin icine sikismisti. Her dilim
                # en az bir bar yer kaplar ki tek tek duyulabilsin.
                cursor += max(run, float(BEATS_PER_BAR))

    # Sidechain kaynaklari butun bloklar yerlestikten sonra cozulur — kaynak
    # track daha sonraki bir blokta olabilir.
    for label, source_label, devices in pending_sidechain:
        source = track_by_label.get(source_label)
        if source is None:
            raise SystemExit(f"'{label}' sidechain icin '{source_label}' teknigini istiyor "
                             f"ama o teknik bu calismada yok — ikisini birlikte calistir.")
        routed = sum(1 for d in devices if route_sidechain(d, source))
        if routed == 0:
            raise SystemExit(f"'{label}' icin sidechain'li cihaz bulunamadi")

    # Live'in kimlik sayaci, kullandigimiz en buyuk Id'nin ustunde olmali.
    counter = root.find("LiveSet/NextPointeeId")
    if counter is not None:
        try:
            current = int(counter.get("Value"))
        except (TypeError, ValueError):
            current = 0
        counter.set("Value", str(max(current, global_max_id(root) + 1)))

    problems = alsguard.check_location(template, out_path)
    problems += alsguard.check(root, baseline_dupes=base_dupes)
    if problems:
        raise SystemExit("yazilmadi — .als guvenlik kontrolu gecilemedi:\n  - "
                         + "\n  - ".join(problems))

    save(root, out_path)
    return {"out": out_path, "tempo": tempo, "bloklar": len(blocks),
            "clip": len(written), "yerlesimler": written}


def verify(path, expected_clips, expected_locators):
    """Yazilani geri okuyup sayar — Live'i acmadan yapilabilecek dogrulama."""
    root = load(path)
    clips = sum(1 for _ in root.iter("AudioClip")) + sum(1 for _ in root.iter("MidiClip"))
    locs = sum(1 for _ in root.iter("Locator"))
    tracks = sum(1 for _ in root.iter("AudioTrack"))
    return {"okundu": True, "audio_clip": clips, "locator": locs, "audio_track": tracks,
            "beklenen_yeni_clip": expected_clips, "beklenen_yeni_locator": expected_locators}


def diff(proposal_json, saved_als, tolerance=0.25):
    """Onerilenle kaydedileni karsilastir: kalan / tasinan / silinen."""
    with open(proposal_json) as fh:
        proposal = json.load(fh)
    root = load(saved_als)
    actual = []
    for c in root.iter("AudioClip"):
        cs, ce = val(c, "CurrentStart"), val(c, "CurrentEnd")
        loop = c.find("Loop")
        ls = val(loop, "LoopStart") if loop is not None else None
        if None in (cs, ce, ls):
            continue
        actual.append({"start": float(cs), "end": float(ce), "loop": float(ls)})

    kept, moved, deleted = [], [], []
    for item in proposal["yerlesimler"]:
        same_source = [a for a in actual if abs(a["loop"] - item["kaynak_beat"]) < tolerance]
        if not same_source:
            deleted.append(item)
            continue
        exact = [a for a in same_source if abs(a["start"] - item["arrangement_beat"]) < tolerance]
        (kept if exact else moved).append(item)
    return {"kalan": kept, "tasinan": moved, "silinen": deleted,
            "oran": {"kalan": len(kept), "tasinan": len(moved), "silinen": len(deleted),
                     "toplam": len(proposal["yerlesimler"])}}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--template", help="iskelet olarak kullanilacak .als")
    ap.add_argument("--record", help="clip'lerin bakacagi kaydin dosya adi (sablonda gecmeli)")
    ap.add_argument("--record-path", help="kaydin diskteki gercek yolu; clip'ler buna baglanir")
    ap.add_argument("--plan", help="plan.py --json ciktisi (dosya)")
    ap.add_argument("--out", help="yazilacak .als")
    ap.add_argument("--block-bars", type=int, default=32)
    ap.add_argument("--start-bar", type=int, default=0)
    ap.add_argument("--diff", nargs=2, metavar=("ONERI_JSON", "KAYDEDILEN_ALS"),
                    help="oneriyi kaydedilen projeyle karsilastir")
    args = ap.parse_args(argv)

    if args.diff:
        print(json.dumps(diff(*args.diff), indent=2, ensure_ascii=False))
        return 0

    if not (args.template and args.record and args.plan and args.out):
        ap.error("--template --record --plan --out gerekli (ya da --diff)")

    with open(args.plan) as fh:
        plan = json.load(fh)
    blocks = [{"title": plan["eser"], "bpm": plan["bpm"], "key": plan.get("key"),
               "chops": plan["plan"]}]
    audio = os.path.abspath(os.path.expanduser(args.record_path)) if args.record_path else None
    if audio and not os.path.exists(audio):
        raise SystemExit(f"ses dosyasi yok: {audio}")
    result = build(args.template, args.record, blocks, args.out,
                   args.block_bars, args.start_bar, audio)
    for w in result["yerlesimler"]:
        w["kaynak_beat"] = round(w["kaynak_s"] * result["tempo"] / 60.0, 3)

    side = os.path.splitext(args.out)[0] + ".proposal.json"
    with open(side, "w") as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)

    print(f"tempo {result['tempo']:.1f} BPM · {result['bloklar']} blok · "
          f"{result['clip']} clip yazildi")
    print(f"  {args.out}")
    print(f"  {side}  (diff icin)")
    print("\ndogrulama (Live acilmadan):")
    for k, v in verify(args.out, result["clip"], result["bloklar"]).items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
