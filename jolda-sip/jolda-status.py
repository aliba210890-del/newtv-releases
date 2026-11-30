#!/usr/bin/env python3
"""AGI для входящих: клиент перезвонил, а у него уже есть заказ — до диспетчера говорим, что с заказом
(ищем машину / машина едет / машина ждёт). Ставит переменную JST = файл озвучки (или пусто — сразу к диспетчеру).
Тексты строит Jolda (/api/tel/status), озвучка — edge-tts здесь, на сервере, с кэшем по тексту."""
import hashlib, json, os, subprocess, sys, tempfile, urllib.parse, urllib.request

CONF = os.environ.get("JCONF", "/etc/jolda-tel.conf")
SND = "/var/lib/asterisk/sounds/custom"


def agi_env():
    env = {}
    for ln in sys.stdin:
        ln = ln.strip()
        if not ln:
            break
        if ":" in ln:
            k, v = ln.split(":", 1)
            env[k.strip()] = v.strip()
    return env


def setvar(v):
    sys.stdout.write('SET VARIABLE JST "%s"\n' % v)
    sys.stdout.flush()
    sys.stdin.readline()


def conf():
    c = {"URL": "https://joldataxi.kz", "KEY": ""}
    for ln in open(CONF, encoding="utf-8"):
        if "=" in ln and not ln.startswith("#"):
            k, v = ln.strip().split("=", 1)
            c[k] = v
    return c


def tts(text, voice, out):
    for _ in range(3):
        try:
            subprocess.run(["python3", "-m", "edge_tts", "--voice", voice, "--rate=+10%", "--text", text, "--write-media", out],
                           stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=12)
            if os.path.getsize(out) > 1000:
                return True
        except Exception:
            pass
    return False


def main():
    env = agi_env()
    num = "".join(ch for ch in env.get("agi_callerid", "") if ch.isdigit())[-10:]
    if len(num) != 10:
        return setvar("")
    c = conf()
    try:
        r = urllib.request.Request(c["URL"].rstrip("/") + "/api/tel/status?phone=" + urllib.parse.quote(num),
                                   headers={"x-tel-key": c["KEY"], "user-agent": "jolda-status/1"})
        d = json.load(urllib.request.urlopen(r, timeout=4))
    except Exception:
        return setvar("")
    if not d.get("ru"):
        return setvar("")
    name = "st_" + hashlib.md5((d["ru"] + "|" + d.get("kk", "")).encode()).hexdigest()[:16]
    wav = os.path.join(SND, name + ".wav")
    if not os.path.exists(wav):
        with tempfile.TemporaryDirectory() as t:
            parts = []
            for i, (txt, v) in enumerate([(d["ru"], "ru-RU-SvetlanaNeural"), (d.get("kk"), "kk-KZ-AigulNeural")]):
                if txt and tts(txt, v, os.path.join(t, "%d.mp3" % i)):
                    parts.append(os.path.join(t, "%d.mp3" % i))
            if not parts:
                return setvar("")
            args = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error"]
            for p in parts:
                args += ["-i", p]
            flt = "".join("[%d:a]" % i for i in range(len(parts))) + "concat=n=%d:v=0:a=1,volume=2.0,alimiter=limit=0.95,apad=pad_dur=0.4" % len(parts)
            try:
                subprocess.run(args + ["-filter_complex", flt, "-ar", "8000", "-ac", "1", "-sample_fmt", "s16", wav + ".tmp.wav"],
                               stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=15)
                os.replace(wav + ".tmp.wav", wav)
            except Exception:
                return setvar("")
    setvar("custom/" + name)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            setvar("")
        except Exception:
            pass
