#!/usr/bin/env python3
"""Ableton Live proje katmani — ac, durumu oku, kapat, gec.

Live'in Python API'si proje ACAMAZ; acma/kapama isletim sistemi duzeyinde bir
istir. Bu katman onu guvenli hale getirir:

  * hangi projenin acik oldugunu Live'in KENDI gunlugunden okur
  * acilisin gercekten basarili olup olmadigini gunlukten dogrular
    (bozulma, onarim, eksik dosya, cokme raporu)
  * kaydedilmemis is varsa Live'in kendi diyalogu sorar — biz asla atmayiz

    python3 liveproj.py status
    python3 liveproj.py open tezgah.als
    python3 liveproj.py quit
"""

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time

# Edition is whatever is installed (Suite was replaced by Standard by Nov 2026).
APP = next((name for name in ("Ableton Live 12 Suite", "Ableton Live 12 Standard",
                              "Ableton Live 12 Intro")
            if os.path.isdir(f"/Applications/{name}.app")), "Ableton Live 12 Suite")
NOISE = re.compile(r"MixConsoleLive2|RemoteScriptMessage|_Framework|MemoryUsage")
CRASH_DIR = os.path.expanduser("~/Library/Logs/DiagnosticReports")


def log_path():
    """En son yazilan Live gunlugu."""
    found = glob.glob(os.path.expanduser("~/Library/Preferences/Ableton/Live */Log.txt"))
    return max(found, key=os.path.getmtime) if found else None


def tail(path, kb=400):
    """Gunlugun sonu — dosya 700 MB'a cikabiliyor, tamamini okumayiz."""
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        fh.seek(max(0, size - kb * 1024))
        return fh.read().decode("utf-8", "ignore")


def rsearch(path, needle, max_mb=256, chunk_mb=8):
    """Gunlukte geriye dogru arama.

    Bir Remote Script gunluge dakikada megabaytlarca metre mesaji yaziyor
    (olculdu 2026-09-02: dosya 768 MB'a ulasmisti), o yuzden sabit bir kuyruk
    aramayi kaciriyor. Bulana kadar parca parca geriye gideriz.
    """
    size = os.path.getsize(path)
    step = chunk_mb * 1024 * 1024
    limit = min(size, max_mb * 1024 * 1024)
    read = 0
    with open(path, "rb") as fh:
        while read < limit:
            read = min(read + step, limit)
            fh.seek(size - read)
            text = fh.read(read).decode("utf-8", "ignore")
            if needle in text:
                return text
    return None


def running():
    out = subprocess.run(["pgrep", "-f", f"{APP}.app/Contents/MacOS/Live"],
                         capture_output=True, text=True).stdout.strip()
    return [p for p in out.splitlines() if p]


def window_title():
    res = subprocess.run(
        ["osascript", "-e",
         'tell application "System Events" to tell process "Live" to get name of windows'],
        capture_output=True, text=True)
    if res.returncode != 0:
        return None
    return (res.stdout.strip().split(",")[0] or None)


def current_document(text=None):
    """Gunlukteki son 'Loading document' satiri.

    Gunlugu Remote Script metre mesajlari dolduruyor (olculdu 2026-09-02: 768 MB'a
    kadar cikmisti), o yuzden kuyrugu genis okuyup gurultuyu suzeriz.
    """
    lp = log_path()
    if not lp:
        return None
    text = text if text is not None else rsearch(lp, "Loading document \"")
    if not text:
        return None
    hits = re.findall(r'Loading document "([^"]+)"', text)
    return hits[-1] if hits else None


def load_report(als_path, text=None):
    """Belirli bir dosyanin yuklenisiyle ilgili gunluk bulgulari."""
    lp = log_path()
    if not lp:
        return {"gunluk": None}
    marker = f'Loading document "{os.path.abspath(als_path)}"'
    text = text if text is not None else (rsearch(lp, marker) or tail(lp, kb=4000))
    name = os.path.basename(als_path)
    idx = text.rfind(marker)
    if idx < 0:
        idx = text.rfind(name)
    window = text[idx:] if idx >= 0 else ""
    lines = [l for l in window.splitlines() if not NOISE.search(l)]
    return {
        "gunlukte_gorundu": idx >= 0,
        "bozuk": [l for l in lines if "corrupt" in l.lower()][:3],
        "onarim": sum(1 for l in lines if "Repair Track" in l),
        "acilamayan_dosya": sorted({m for l in lines
                                    for m in re.findall(r'The file "([^"]+)" could not be opened', l)}),
        "yuklendi": any("Loaded document was created by" in l for l in lines),
    }


def recent_crashes(seconds=180):
    now = time.time()
    out = []
    for f in glob.glob(os.path.join(CRASH_DIR, "Live*.ips")):
        if now - os.path.getmtime(f) <= seconds:
            out.append(os.path.basename(f))
    return out


def cmd_status(args):
    pids = running()
    doc = current_document()
    print(f"Live calisiyor : {'evet (' + ','.join(pids) + ')' if pids else 'hayir'}")
    print(f"pencere basligi: {window_title() or '—'}")
    print(f"acik belge     : {doc or '—'}")
    lp = log_path()
    print(f"gunluk         : {lp.replace(os.path.expanduser('~'), '~') if lp else '—'}"
          f"  ({os.path.getsize(lp) // (1024*1024) if lp else 0} MB)")
    crashes = recent_crashes(3600)
    if crashes:
        print(f"son 1 saatte cokme raporu: {len(crashes)} — {crashes[-1]}")
    return 0


def cmd_open(args):
    target = os.path.abspath(os.path.expanduser(args.als))
    if not os.path.exists(target):
        print(f"dosya yok: {target}", file=sys.stderr)
        return 1

    pids = running()
    if pids and not args.yes:
        print("Live zaten acik. Baska bir set acmak, kaydedilmemis isi kaydetmeni\n"
              "isteyen bir diyalog cikarabilir — bu diyaloga sen cevap verirsin,\n"
              "hicbir sey otomatik atilmaz. Devam icin --yes ver.")
        return 2

    before = len(recent_crashes(86400))
    # Karar SADECE bu acma komutundan sonra yazilan gunluge dayanir. Olculdu
    # 2026-09-03: gunlugun tamaminda arayinca ayni dosyanin 15 dk onceki
    # (cokmus) yuklemesi eslesti ve "ACILDI" dendi — belge hic acilmamisti.
    lp = log_path()
    offset = os.path.getsize(lp) if lp else 0
    subprocess.run(["open", "-a", APP, target], check=True)
    # Soguk baslangicta Live ~2 dk surebiliyor ve surum guncellendiyse YENI bir
    # gunluk klasoru acar (olculdu 2026-11-03: 12.4.7 -> 12.4.16). O yuzden
    # bekleme suresi boyunca gunluk yeniden cozulur, belge gorunene kadar yoklanir.
    wait = args.wait if pids else max(args.wait, 180)
    print(f"aciliyor: {os.path.basename(target)}  (en fazla {wait} sn bekleniyor)")
    delta = ""
    deadline = time.time() + wait
    while True:
        now_lp = log_path()
        if now_lp:
            with open(now_lp, "rb") as fh:
                fh.seek(offset if now_lp == lp else 0)
                delta = fh.read().decode("utf-8", "ignore")
        if f'Loading document "{target}"' in delta or time.time() >= deadline:
            break
        time.sleep(3)
    time.sleep(3)  # Loading'den sonra onarim/yukleme satirlari gelir
    if now_lp:
        with open(now_lp, "rb") as fh:
            fh.seek(offset if now_lp == lp else 0)
            delta = fh.read().decode("utf-8", "ignore")
    rep = load_report(target, text=delta)
    title = window_title()
    crashed = len(recent_crashes(args.wait + 60)) > before
    ok = (rep.get("gunlukte_gorundu") and rep.get("yuklendi")
          and not rep.get("bozuk") and not crashed)
    if not rep.get("gunlukte_gorundu"):
        print("  UYARI: gunlukte bu acma komutuna ait 'Loading document' yok — belge acilmadi")

    print(f"\nsonuc          : {'ACILDI' if ok else 'ACILMADI'}")
    print(f"  pencere      : {title or '—'}")
    print(f"  gunluk       : yuklendi={rep.get('yuklendi')} onarim={rep.get('onarim')} "
          f"bozuk={len(rep.get('bozuk') or [])}")
    if crashed:
        print("  COKME        : Live yukleme sirasinda coktu")
    missing = rep.get("acilamayan_dosya") or []
    if missing:
        print(f"  acilamayan ses dosyasi: {len(missing)}")
        for m in missing[:5]:
            print(f"      {m}")
    if args.json:
        print(json.dumps({"acildi": bool(ok), "pencere": title, **rep,
                          "cokme": crashed}, indent=2, ensure_ascii=False))
    return 0 if ok else 1


def cmd_quit(args):
    if not running():
        print("Live zaten kapali")
        return 0
    subprocess.run(["osascript", "-e", 'tell application "Live" to quit'],
                   capture_output=True)
    time.sleep(args.wait)
    still = running()
    print("Live kapandi" if not still else
          "Live hala acik — muhtemelen kaydetme diyalogu bekliyor, ona sen cevap ver")
    return 0 if not still else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="liveproj", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status"); s.set_defaults(fn=cmd_status)
    o = sub.add_parser("open")
    o.add_argument("als")
    o.add_argument("--wait", type=int, default=30)
    o.add_argument("--yes", action="store_true", help="Live acikken de ac")
    o.add_argument("--json", action="store_true")
    o.set_defaults(fn=cmd_open)
    q = sub.add_parser("quit")
    q.add_argument("--wait", type=int, default=8)
    q.set_defaults(fn=cmd_quit)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
