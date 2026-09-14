#!/usr/bin/env python3
"""SubverseLab Sampler — chop agent'i.

Is bolumu:
  chopper  sabit bir teknikle keser (ne kesecegini bilir, neyi denemez)
  agent    teknikleri deneyerek puanlar, denemeleri projeye yazar
  sen      denemeleri puanlarsin

Bir DENEME = bir teknigin bir kayit uzerinde bir parametreyle denenmesi.
Her deneme kendi 32 barlik blogunda, kendi kanallarinda projeye yazilir.
Sonra sen 0-10 arasi puan verirsin; ayrica projede ne yaptigin (kalan /
tasinan / silinen) ortuk sinyal olarak olculur.

    python3 agent.py run kayit.wav --template p.als --record "kayit.wav" \\
        --record-path /yol/kayit.wav --out tezgah.als
    python3 agent.py rate <deneme_id> 8 --not "bagana iyi oturdu"
    python3 agent.py report
"""

import argparse
import datetime as dt
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bench as bench_mod
from engine import analyze as analyze_mod
from engine import fetch
from engine import kiyma as kiyma_mod
from engine import arpslice as arpslice_mod
from engine import score as score_mod

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(HERE, "_ledger")
EXPERIMENTS = os.path.join(LEDGER, "experiments.jsonl")

# Bir teknik = (mod, parametre). Agent bunlari dener; hangisinin tuttugunu
# senin puanin ve projede ne yaptigin soyler.
# Bir teknik = (warp modu, uzunluk). Warp modu isin ASIL teknik ekseni: ayni
# bolge Beats ile Complex Pro'da bambaska duyulur. Olculdu 2026-09-03,
# kullanicinin 20 projesinde: Beats 1435 clip, Complex Pro 1279, Tones 13,
# Texture 9 — yani dagarcik pratikte iki moddan olusuyor, varsayilanlar onlar.
WARP_MODES = {"beats": 0, "tones": 1, "texture": 2, "repitch": 3,
              "complex": 4, "complexpro": 6}

# Teknikler kullanicinin kendi 52 surumunden olculdu (2026-09-03):
# envelope dagarcigi TAM OLARAK iki hedef — SampleOffset 512, Transposition 389.
# Baska hicbir hedef kullanilmamis. Perde tek deger: +9 yari ton (122 clip).
# TransientLoopMode 15.814 clip'te hic degismemis, o yuzden varyant degil.
TECHNIQUES = [
    {"id": "beats_2bar",      "mod": "warp", "bars": 2, "warp": "beats"},
    {"id": "cpro_2bar",       "mod": "warp", "bars": 2, "warp": "complexpro"},
    {"id": "beats_loop_1bar", "mod": "warp", "bars": 2, "warp": "beats",
     "loop_bars": 1},

    # KIYMA MAKINESI — kullanicinin adi ve kullanicinin olculen tarifi.
    # 2026-09-03: envelope tasiyan 469 ham clip'in hepsi bir bardan cok kisa —
    # 0.06 bar (ceyrek vurus, 469 clip) ve 0.16 bar. Ve 389'unda SampleOffset
    # ile Transposition BIRLIKTE var. 2 barlik clip'lerin 8141'inde envelope yok:
    # 2 bar tasiyici loop, kiyma ise ceyrek vuruslук parca.
    {"id": "kiyma_makinesi",  "mod": "fragment", "beats": 0.25, "warp": "beats",
     "generate": "kiyma", "with_transpose": True},
    {"id": "kiyma_uzun",      "mod": "fragment", "beats": 0.64, "warp": "beats",
     "generate": "kiyma"},

    # Perde envelope'u: kullanicinin kendi degeri +9 yari ton.
    {"id": "beats_transpose", "mod": "warp", "bars": 2, "warp": "beats",
     "loop_bars": 1,
     "envelopes": {"transposition": [(0.0, 0), (2.0, 0), (2.0, 9), (4.0, 9)]}},

    # Texture: flux + grain size, kullanicinin bugun elle cizdigi ikili.
    {"id": "texture_grain",   "mod": "warp", "bars": 2, "warp": "texture",
     "clip": {"GranularityTexture": 120, "FluctuationTexture": 60},
     "envelopes": {"grainsize": [(0.0, 1), (4.0, 1), (6.0, -0.65)],
                   "flux": [(0.0, 1), (4.0, 1), (6.0, 0.09)]}},

    # SILINMIS projelerden kurtarilan teknik (O SENMİYDİN, 2025-09-30, cokme
    # yedegi): 69 ham clip'in 39'u loop'lu (%57) ve loop'lularin HEPSI tam 1 bar.
    # Hayatta kalan projelerde bu oran %0-4; yani attigi is tuttugundan farkli
    # bir teknik tasiyor.
    {"id": "tambar_loop",     "mod": "warp", "bars": 1, "warp": "beats",
     "loop_bars": 1},

    # Bir Araya Gelemeyiz'in HAM tekniği (en eski surum 2026-01-30, 470 ham clip):
    # envelope YOK, loop YOK, Beats. Uzunluklar ikili katlarda degil — 1 vurus
    # (70), 1.5 vurus (76), 2.5 ve 3 vurus. Duzensiz vurus/yarim-vurus kiyma.
    {"id": "ince_1vurus",     "mod": "fragment", "beats": 1.0,  "warp": "beats"},
    {"id": "ince_1v5",        "mod": "fragment", "beats": 1.5,  "warp": "beats"},
    {"id": "ince_2v5",        "mod": "fragment", "beats": 2.5,  "warp": "beats"},

    # --- Bir Araya Gelemeyiz projesinden ogrenilenler (14 surum, 2026-09-03) ---
    # O projede envelope ve perde HIC yok, Beats 600'e ComplexPro 2, ama iki
    # baska eksen var: clip'lerin %32'si bir bardan KISA (tepe 0.38 ve 0.5 bar)
    # ve TransientLoopMode degisken (84 kez kapali, 42 kez ileri) — Felekten
    # Beter'de 15.814 clip boyunca hic degismemisti.
    # Not: 0.375 bar (kullanicinin olculen 0.38 tepesi) 1.5 vurus eder ve izgara
    # vurus tabanli oldugu icin 2'ye yuvarlaniyordu — beats_yarim ile ayni sey
    # oluyordu, o yuzden ayri teknik olarak tutulmuyor. Vurus alti kiyma icin
    # izgaranin bolunmesi gerekir.
    {"id": "beats_yarim",     "mod": "warp", "bars": 0.5, "warp": "beats"},


    # --- Simpler-Slicing + Arpeggiator (kullanicinin "sik sik" dedigi teknik) ---
    # Olculdu 2026-09-03: 53 set + backup, 51 kanal, 10 farkli ayar demeti.
    # Rack Tovbe 35-B-Slice'tan hasat (Live yazdi), ayarlar engine/arpslice
    # dilbilgisinden her calismada BASKA bir demet olarak turetilir; tohum
    # deftere yazilir. MIDI: tek basili nota (istisnasiz), 4 veya 8 barda bir.
    # Bolge: Tovbe'nin dilimlenen sample'i ~12,9 s (103 BPM'de ~5,5 bar) —
    # 4 bar ve 8 bar iki ayri teknik olarak.
    {"id": "arp_slice",       "mod": "arpslice", "bars": 4, "warp": None,
     "generate": "arpslice", "repeat": 4},
    {"id": "arp_slice_uzun",  "mod": "arpslice", "bars": 8, "warp": None,
     "generate": "arpslice", "repeat": 3},

    # --- HARMAN: olculen teknikleri birlestiren bilesikler ---
    # arp + kick gate: Tovbe 35-B-Slice rack'inin KENDI Gate'i once VOCAL SYNTH,
    # sonra Kick Buss'a sidechain'liydi ve 2025-11-24'te kapatildi — denenmis,
    # birakilmis bir fikir. Burada tezgahin oneshot kanalindan tetiklenir.
    {"id": "arp_gate",        "mod": "arpslice", "bars": 4, "warp": None,
     "generate": "arpslice", "repeat": 4,
     "devices": ["gate_sidechain"], "sidechain_from": "oneshot"},
    # tasiyici + swell gate: 2 barlik ComplexPro tasiyici (ORIENT), arkasindan
    # Felekten Beter'in yavas gate'i — dogramaz, davulun arkasindan sisirir.
    {"id": "tasiyici_swell",  "mod": "warp", "bars": 2, "warp": "complexpro",
     "repeat": 8, "stride_beats": 8.0,
     "devices": ["gate_swell"], "sidechain_from": "oneshot"},
    # arp + Spectral Resonator: KESIF — 53 sette 0 ornek. Dilimlenmis arp
    # cikisini rezonans gövdesine sokar; olcum degil, Suite denemesi.
    {"id": "arp_spektral",    "mod": "arpslice", "bars": 4, "warp": None,
     "generate": "arpslice", "repeat": 4, "devices": ["spectral_resonator"],
     "kesif": True},

    # --- Live'in KENDI chop rack'lerinden (5420 Core Library + Pack rack'i
    # yapisal tarandi, 2026-09-03). Cihazlar Live'in yazdigi ayarlarla, rack'in
    # ILK dali duz zincir olarak (makro esleme yok). Hepsi kullanicinin hic/az
    # kullandigi cihazlari tasiyor: Beat Repeat (9 set), Corpus (5), Vocoder (0),
    # Grain Delay (17), Frequency Shifter (4). KESIF — kullanicinin verisinde yok.
    {"id": "live_loop_off_beat", "mod": "warp", "bars": 2, "warp": "complexpro",
     "repeat": 8, "stride_beats": 8.0, "devices": ["live_loop_off_beat"], "kesif": True},
    {"id": "live_skips_a_beat",  "mod": "warp", "bars": 2, "warp": "beats",
     "repeat": 8, "stride_beats": 8.0, "devices": ["pack_skips_a_beat"], "kesif": True},
    {"id": "live_distant_stutter", "mod": "warp", "bars": 2, "warp": "complexpro",
     "repeat": 8, "stride_beats": 8.0, "devices": ["pack_distant_stutter"], "kesif": True},
    {"id": "live_mince_and_hack", "mod": "warp", "bars": 2, "warp": "beats",
     "repeat": 8, "stride_beats": 8.0, "devices": ["pack_mince_and_hack"], "kesif": True},
    {"id": "live_rough_diamond", "mod": "warp", "bars": 8, "warp": "complexpro",
     "devices": ["pack_rough_diamond"], "kesif": True},
    {"id": "live_beat_shaper",   "mod": "warp", "bars": 2, "warp": "beats",
     "repeat": 8, "stride_beats": 8.0, "devices": ["pack_beat_shaper"], "kesif": True},
    {"id": "live_multiband_repeat", "mod": "warp", "bars": 2, "warp": "beats",
     "repeat": 8, "stride_beats": 8.0, "devices": ["pack_multiband_repeat"], "kesif": True},

    # Live'in kendi demo setinden (Beat Tools "In the Heart", kanal 7-Audio,
    # 2026-09-03): ayni E-Piano akorunun basindan (kaynak 0,0) BES kez 0,125
    # vurusluk parca, 1/32 bar (0,125 vurus) araliklarla uc uca, sonra 0,375
    # vurusluk kuyruk. Kullanicinin 'kirinti'sinin (0,059 vurus, tekil) Live'daki
    # karsiligi: kirinti tek atiliyor, bu MERDIVEN — tekrar + sabit adim.
    {"id": "live_stutter_roll", "mod": "fragment", "beats": 0.125, "warp": "beats",
     "repeat": 5, "stride_beats": 0.125, "kesif": True},
    {"id": "oneshot",         "mod": "oneshot", "bars": None, "warp": "beats"},

    # --- Tovbe'den ogrenilenler (11 surum, 2025-11-21 -> 2026-05-14) ---
    # Bu projede envelope, perde ve ters clip HIC yok; teknik baska iki eksende.
    # (a) TASIYICI: ORIENT kanalinda 67 clip'in hepsi other.wav'in TEK yerinden
    #     (450,13. vurus) ve 8 vurusta bir. Bolge ikinci kayitta secilmis ve 6 ay
    #     boyunca hic degismemis. Proje capinda 307 clip / 82 bolge = 0,27.
    # (b) UZUNLUK: en sik sure 32 vurus (8 bar, 86 clip), sonra 8 vurus (67).
    {"id": "tovbe_tasiyici",  "mod": "warp", "bars": 2, "warp": "complexpro",
     "repeat": 8, "stride_beats": 8.0},
    {"id": "tovbe_8bar",      "mod": "warp", "bars": 8, "warp": "beats"},

    # Vurgu: 'ami' kanalinda 2 vuruslук parca 8 barda bir dusuyor ve bar cizgisinin
    # yarim bar ONUNDE duruyor (41,5 / 49,5 / 57,5 / 65,5 / 73,5 / 81,5). Proje
    # capinda 46 clip yarim bar kaymis, 226'si izgarada.
    # Olculen 6 tekrar 40 bar eder, blok 32 bar — adim araligi (8 bar) korunup
    # tekrar 4'e indirildi, yoksa teknik hic yazilmiyordu.
    {"id": "tovbe_vurgu",     "mod": "fragment", "beats": 2.0, "warp": "beats",
     "repeat": 4, "stride_beats": 32.0, "offset_beats": 2.0},

    # Kirinti: ayni kanalda 0,059 vurusluk (103 BPM'de ~34 ms) parca, 4 clip.
    {"id": "tovbe_kirinti",   "mod": "fragment", "beats": 0.059, "warp": "beats"},

    # Texture: Tovbe'de elle cizilmis iki clip — grain 18,3 / flux 11,7 ve
    # grain 24,4 / flux 9,4. texture_grain'deki 120/60 baska bir projeden;
    # bu cok daha ince bir ayar, ayri teknik olarak tutuluyor.
    {"id": "tovbe_texture",   "mod": "warp", "bars": 2, "warp": "texture",
     "clip": {"GranularityTexture": 18.3125, "FluctuationTexture": 11.71875}},

    # --- CIHAZLI teknikler (2026-09-03) — tezgah cihaz yazmaz, HASAT eder ---
    # engine/harvest: Live'in yazdigi altagaclar, ya kullanicinin projesinden
    # ya da Core Library preset'inden. Kayit tarafi olculen gramerle ayni.
    #
    # Gate ile dograma: Tovbe'de VOCAL SYNTH <- KİCK, 12-vocals <- SNARE;
    # esik -14,2 dB, 3,5/10/15 ms, taban -40 dB, 6 ay degismedi. Tezgah davul
    # YAZMAZ (kural), o yuzden tetikleyici kaydin kendi perkusif one-shot'lari:
    # tasiyici dongu one-shot track'inden acilip kapanir.
    {"id": "gate_dograma",    "mod": "warp", "bars": 2, "warp": "complexpro",
     "repeat": 8, "stride_beats": 8.0,
     "devices": ["gate_sidechain"], "sidechain_from": "oneshot"},
    # Yavas gate: ayni kurulum, attack 13 ms / release 1993 ms / wet 0,65 —
    # Felekten Beter ROLAND <- SNARE BUSS. Dogramaz, katmani davulun arkasindan
    # sisirir; olculdu 2026-09-03, DEZZY1'de de var (attack 150 / release 3000).
    {"id": "gate_swell",      "mod": "warp", "bars": 8, "warp": "complexpro",
     "devices": ["gate_swell"], "sidechain_from": "oneshot"},

    # Suite'te hic kullanilmamis cihazlar (53 sette 0 ornek), kullanicinin
    # zaten elle yaptigi isin cihaz karsiligi olarak:
    #   ORIENT Texture kanali (Texture warp + reverb ile doku) -> Spectral Resonator
    #   Uzun tasiyici blok -> Spectral Time (freeze/blur)
    #   Kanun/keman gibi telli kaynak -> Corpus / Resonators (rezonans govdesi)
    {"id": "spektral_doku",   "mod": "warp", "bars": 2, "warp": "texture",
     "clip": {"GranularityTexture": 18.3125, "FluctuationTexture": 11.71875},
     "devices": ["spectral_resonator"]},
    {"id": "spektral_zaman",  "mod": "warp", "bars": 8, "warp": "complexpro",
     "devices": ["spectral_time"]},
    {"id": "corpus_govde",    "mod": "warp", "bars": 2, "warp": "beats",
     "repeat": 4, "stride_beats": 8.0, "devices": ["corpus"]},
    {"id": "rezonans",        "mod": "warp", "bars": 2, "warp": "complexpro",
     "devices": ["resonators"]},

    # ComplexPro formant: 84 ComplexPro clip'in 12'sinde Formants 100 degil 98 —
    # hepsi tek kanalda (SAMPLE CHORUS), yani kanal capinda bilincli bir sapma.
    {"id": "tovbe_formant",   "mod": "warp", "bars": 2, "warp": "complexpro",
     "clip": {"ComplexProFormants": 98}},
]


def append(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_all(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def run(args):
    workdir = os.path.join(LEDGER, "_tmp")
    os.makedirs(workdir, exist_ok=True)
    resolved = fetch.resolve(args.source, workdir, quiet=True)
    meta = resolved["meta"]
    title = meta.get("title") or os.path.basename(args.source)

    analysis = analyze_mod.analyze(resolved["wav"])
    if args.bpm:
        analysis = analyze_mod.apply_bpm_override(analysis, args.bpm, None)
    bpm = analysis["bpm"]
    y, sr = analyze_mod.load_mono(resolved["wav"])

    wanted = args.techniques or [t["id"] for t in TECHNIQUES]
    # Sidechain'li teknik kaynagini da ister; kullanici sadece birini yazdiysa
    # digerini sessizce ekle — tezgah ikisini ayni projeye yazmali.
    for tech in TECHNIQUES:
        src = tech.get("sidechain_from")
        if tech["id"] in wanted and src and src not in wanted:
            wanted = list(wanted) + [src]
            print(f"  {tech['id']} sidechain icin '{src}' istiyor — eklendi")
    blocks, records = [], []
    for tech_index, tech in enumerate(TECHNIQUES):
        if tech["id"] not in wanted:
            continue
        if tech["mod"] == "fragment":
            cands = score_mod.fragment_candidates(y, sr, analysis["onset_times"],
                                                  tech["beats"], bpm)
            ranked = score_mod.rank(cands, {"_level": 1.0, "_attack": 1.0})
        elif tech["mod"] in ("warp", "arpslice"):
            cands = score_mod.warp_candidates(y, sr, analysis["beat_times"], tech["bars"], 4)
            ranked = score_mod.rank(cands, {"_level": 1.0, "_flat": 1.5,
                                            "_harm": 1.5, "_grid": 1.0})
        else:
            cands = score_mod.oneshot_candidates(y, sr, analysis["onset_times"])
            ranked = score_mod.rank(cands, {"_attack": 1.5, "_isolation": 1.0,
                                            "_decay": 1.0, "_level": 1.0})
        picked = ranked[:args.per_technique]
        if not picked:
            print(f"  {tech['id']:<12} aday yok — deneme yazilmadi (tahmin edilmedi)")
            continue

        exp_id = uuid.uuid4().hex[:8]
        chops = []
        for index, c in enumerate(picked):
            chop = {"mod": "warp" if tech["mod"] == "fragment" else tech["mod"], "baslangic_s": round(c["start"], 3),
                    "bitis_s": round(c["end"], 3), "puan": c["score"],
                    "warp": tech["warp"], "loop_bars": tech.get("loop_bars"),
                    "clip": tech.get("clip"), "envelopes": tech.get("envelopes"),
                    "repeat": tech.get("repeat"), "stride_beats": tech.get("stride_beats"),
                    "offset_beats": tech.get("offset_beats")}
            if tech.get("generate") == "kiyma":
                # Her clip kendi varyasyonunu alir; tohum deftere yazilir ki
                # begendigin kiyma tekrar uretilebilsin.
                seed = args.seed * 1000 + tech_index * 100 + index if args.seed else None
                span = float(tech.get("beats") or 0.25)
                points, meta = kiyma_mod.generate(seed=seed, span_beats=span,
                                                  steps=span / 4.0)
                chop["envelopes"] = {"sampleoffset": points}
                if tech.get("with_transpose"):
                    # Olculen 469 clip'in 389'unda ikisi BIRLIKTE.
                    chop["envelopes"]["transposition"] = [
                        (0.0, 0), (span / 2, 0), (span / 2, 9), (span, 9)]
                chop["kiyma"] = meta
            if tech.get("generate") == "arpslice":
                seed = args.seed * 1000 + tech_index * 100 + index if args.seed else None
                meta = arpslice_mod.generate(seed=seed)
                chop["arp"] = meta
                chop["etiket"] = arpslice_mod.label(meta)
                # Transient stili icin onset listesi: zaman + goreli enerji.
                # Enerji librosa cercevesinin RMS'i (0-1'e normalize), Live'in
                # NormalizedEnergy'siyle ayni olcek degil — Rank 0, sadece siralama.
                rms = score_mod.frame_rms(y)
                peak = max(float(rms.max()), 1e-9)
                hop = 512
                chop["onsets"] = [(float(t), float(rms[min(len(rms) - 1, int(t * sr / hop))]) / peak)
                                  for t in analysis["onset_times"]
                                  if c["start"] <= t <= c["end"]]
                chop["mod"] = "arpslice"
            chops.append(chop)
        blocks.append({"title": f"{title[:20]} · {tech['id']}", "bpm": bpm,
                       "key": None, "chops": chops, "label": tech["id"],
                       "devices": tech.get("devices"),
                       "sidechain_from": tech.get("sidechain_from")})
        records.append({
            "deneme_id": exp_id, "teknik": tech["id"], "mod": tech["mod"],
            "bars": tech.get("bars"), "beats": tech.get("beats"), "warp_modu": tech.get("warp"), "eser": title,
            "kaynak": os.path.abspath(os.path.expanduser(args.source)),
            "bpm": bpm, "bpm_yontem": analysis["bpm_method"],
            "oneri": len(chops),
            "kiyma": [c["kiyma"] for c in chops if c.get("kiyma")],
            "arp": [c["arp"] for c in chops if c.get("arp")], "ic_puan_ort": round(sum(c["puan"] for c in chops) / len(chops), 1),
            "ic_puanlar": [c["puan"] for c in chops],
            "yazildi_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "kullanici_puani": None, "not": None,
        })
        print(f"  {tech['id']:<12} {len(chops)} oneri · ic puan ort {records[-1]['ic_puan_ort']:.1f} · id {exp_id}")

    if not blocks:
        print("hicbir teknik aday uretemedi.")
        return 1

    template = args.template
    record_name = args.record
    audio = os.path.abspath(os.path.expanduser(args.record_path)) if args.record_path else None

    if args.project:
        # Temiz tezgah: kendi klasoru, kendi sablonu, kaydin kendi kopyasi.
        source_audio = audio or os.path.abspath(os.path.expanduser(args.source))
        template, audio = bench_mod.prepare_project(args.project, source_audio, args.template)
        record_name = os.path.basename(audio)
        print(f"  temiz proje: {args.project}")
        print(f"  kayit kopyasi: Samples/Imported/{record_name}")
    result = bench_mod.build(template, record_name, blocks, args.out,
                             args.block_bars, args.start_bar, audio, args.bpm)
    for w in result["yerlesimler"]:
        w["kaynak_beat"] = round(w["kaynak_s"] * result["tempo"] / 60.0, 3)
    for i, rec in enumerate(records):
        rec["blok"] = i
        rec["tezgah"] = os.path.abspath(args.out)
        append(EXPERIMENTS, rec)

    side = os.path.splitext(args.out)[0] + ".proposal.json"
    with open(side, "w") as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)

    print(f"\n{len(records)} deneme · {result['clip']} clip · {result['tempo']:.0f} BPM")
    print(f"  {args.out}")
    print(f"  {EXPERIMENTS}")
    print("\ndogrulama (Live acilmadan):")
    for k, v in bench_mod.verify(args.out, result["clip"], len(blocks)).items():
        print(f"  {k}: {v}")
    print("\npuanlamak icin:  python3 agent.py rate <deneme_id> <0-10>")
    return 0


def rate(args):
    rows = read_all(EXPERIMENTS)
    hit = [r for r in rows if r["deneme_id"] == args.deneme_id]
    if not hit:
        print(f"deneme yok: {args.deneme_id}", file=sys.stderr)
        return 1
    if not 0 <= args.score <= 10:
        print("puan 0-10 arasi olmali", file=sys.stderr)
        return 1
    append(EXPERIMENTS, {"deneme_id": args.deneme_id, "kullanici_puani": args.score,
                         "not": args.note,
                         "puanlandi_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})
    print(f"{args.deneme_id} → {args.score}/10" + (f"  ({args.note})" if args.note else ""))
    return 0


def report(args):
    rows = read_all(EXPERIMENTS)
    if not rows:
        print("henuz deneme yok.")
        return 0
    exps, scores = {}, {}
    for r in rows:
        if r.get("teknik"):
            exps[r["deneme_id"]] = r
        if r.get("kullanici_puani") is not None:
            scores[r["deneme_id"]] = r["kullanici_puani"]

    by_tech = {}
    for eid, e in exps.items():
        by_tech.setdefault(e["teknik"], []).append((e, scores.get(eid)))

    print(f"{len(exps)} deneme · {len(scores)} tanesi puanlanmis\n")
    head = f"{'TEKNIK':<14}{'deneme':>7}{'puanli':>7}{'senin ort':>11}{'ic puan ort':>13}"
    print(head); print("-" * len(head))
    for tech, items in sorted(by_tech.items()):
        rated = [s for _, s in items if s is not None]
        inner = [e["ic_puan_ort"] for e, _ in items]
        mine = f"{sum(rated)/len(rated):.1f}" if rated else "—"
        print(f"{tech:<14}{len(items):>7}{len(rated):>7}{mine:>11}"
              f"{sum(inner)/len(inner):>13.1f}")
    if len(scores) < 8:
        print(f"\n  not: {len(scores)} puanli deneme, teknikleri karsilastirmak icin az. "
              f"Ic puanla senin puanin arasinda iliski aramak icin en az\n"
              f"  20-30 deneme gerekir; simdilik tablo sadece ne biriktigini gosterir.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="teknikleri dene ve projeye yaz")
    r.add_argument("source")
    r.add_argument("--template")
    r.add_argument("--record")
    r.add_argument("--record-path")
    r.add_argument("--project", help="temiz tezgah projesi klasoru; sablon ve kayit kopyasi burada kurulur")
    r.add_argument("--out", required=True)
    r.add_argument("--techniques", nargs="*")
    r.add_argument("--per-technique", type=int, default=4)
    r.add_argument("--bpm", type=float)
    r.add_argument("--seed", type=int, help="kiyma varyasyonlarini tekrar uretmek icin tohum")
    r.add_argument("--block-bars", type=int, default=32)
    r.add_argument("--start-bar", type=int, default=0)
    r.set_defaults(fn=run)

    p = sub.add_parser("rate", help="bir denemeyi puanla")
    p.add_argument("deneme_id")
    p.add_argument("score", type=float)
    p.add_argument("--note", "--not", dest="note")
    p.set_defaults(fn=rate)

    q = sub.add_parser("report", help="tekniklerin durumu")
    q.set_defaults(fn=report)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
