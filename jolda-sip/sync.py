#!/usr/bin/env python3
"""Берёт из Jolda линии парка (GoIP и диспетчеры) и пишет их в Asterisk. Новый диспетчер в «Сотрудниках» получает линию за минуту."""
import json, os, subprocess, time, urllib.request

E = os.environ.get
CONF = E("JCONF", "/etc/jolda-tel.conf")
ETC = E("JETC", "/etc/asterisk")


def conf():
    c = {"URL": "https://joldataxi.kz", "KEY": ""}
    for ln in open(CONF, encoding="utf-8"):
        if "=" in ln and not ln.startswith("#"):
            k, v = ln.strip().split("=", 1)
            c[k] = v
    return c


def build(d):
    p = ["; создано sync.py из Jolda — не править руками"]
    for g in d["goip"]:
        u = g["user"]
        p += ["[%s](goip)" % u, "auth=%s" % u, "aors=%s" % u, "[%s](goip-aor)" % u,
              "[%s]" % u, "type=auth", "auth_type=userpass", "username=%s" % u, "password=%s" % g["pass"], ""]
    for x in d["disp"]:
        e = x["ext"]
        p += ["[%s](disp)" % e, "auth=%s" % e, "aors=%s" % e, "[%s](disp-aor)" % e,
              "[%s]" % e, "type=auth", "auth_type=userpass", "username=%s" % e, "password=%s" % x["pass"], ""]
    dial = "&".join("PJSIP/%s" % x["ext"] for x in d["disp"])
    e = ["; создано sync.py из Jolda", "[from-goip]",
         "exten => _X.,1,Goto(in,1)", "exten => s,1,Goto(in,1)",
         "exten => in,1,NoOp(Входящий ${CALLERID(num)})",
         # перезвонил клиент со своим заказом — сначала говорим, что с заказом (ищем / едет / ждёт), потом диспетчер
         " same => n,AGI(/opt/jolda-sip/jolda-status.py)",
         " same => n,GotoIf($[\"${JST}\" = \"\"]?go)",
         " same => n,Answer()",
         " same => n,Playback(${JST})",
         " same => n(go),Set(TRIES=0)",
         " same => n,Set(T0=${EPOCH})",
         # 20 секунд звенит у диспетчеров; никто не взял — приветствие «оставайтесь на линии», музыка, звонок продолжается
         " same => n,Dial(%s,%d)" % (dial, int(d.get("ring") or 15)),
         # диспетчер ответил и разговор закончился (даже если трубку первым положил диспетчер) — на этом всё, «все заняты» не говорим
         " same => n,GotoIf($[\"${DIALSTATUS}\" = \"ANSWER\"]?fin)",
         " same => n,Answer()",
         " same => n,Playback(%s)" % snd("wait_ru"),
         " same => n,Playback(%s)" % snd("wait_kk"),
         # пока ждут — вместо музыки реклама приложения (класс ожидания jolda), звонок у диспетчеров продолжается
         " same => n(loop),Dial(%s,35,m(%s))" % (dial, moh_class()),
         " same => n,GotoIf($[\"${DIALSTATUS}\" = \"ANSWER\"]?fin)",
         " same => n,Set(TRIES=$[${TRIES} + 1])",
         # ждём не больше ~5 минут по часам, а не по числу кругов: когда все диспетчеры заняты на разговоре, Dial возвращается сразу
         " same => n,GotoIf($[${EPOCH} - ${T0} > 300 | ${TRIES} >= 40]?bye)",
         # линия диспетчера занята/недоступна (а не «не ответили 35 с»): играем рекламу вместо быстрого круга по объявлениям
         " same => n,GotoIf($[\"${DIALSTATUS}\" = \"NOANSWER\"]?msg)",
         " same => n,MusicOnHold(%s,12)" % moh_class(),
         " same => n(msg),Playback(%s)" % snd("hold_ru"),
         " same => n,Playback(%s)" % snd("hold_kk"),
         " same => n,Goto(loop)",
         " same => n(bye),Playback(%s)" % snd("sorry_ru"),
         " same => n,Playback(%s)" % snd("sorry_kk"),
         " same => n,Hangup()",
         " same => n(fin),Hangup()", ""]
    # исходящий из Jolda («Перезвонить», звонок клиенту/водителю): по очереди через симки GoIP.
    # Список и префиксы линий — из Jolda (rules.telOut), менять можно без консоли
    out = d.get("out") or [{"u": "goip3", "p": "3"}] + [{"u": "goip%d" % i, "p": ""} for i in (4, 1, 2, 5, 6, 7, 8)]
    e += ["[from-disp]",
          "exten => _[+0-9].,1,Set(N=${FILTER(0-9,${EXTEN})})",
          " same => n,ExecIf($[${LEN(${N})} = 10]?Set(N=8${N}))",
          " same => n,ExecIf($[${LEN(${N})} = 11 & \"${N:0:1}\" = \"7\"]?Set(N=8${N:1}))"]
    for o in out:
        e += [" same => n,Dial(PJSIP/%s${N}@%s,60)" % (o.get("p") or "", o["u"]),
              # дальше пробуем следующую симку, только если эта линия недоступна
              " same => n,GotoIf($[\"${DIALSTATUS}\" != \"CHANUNAVAIL\" & \"${DIALSTATUS}\" != \"CONGESTION\"]?end)"]
    e += [" same => n(end),Hangup()", ""]
    # автодозвон: сообщение один раз (раньше звучало дважды и тратило время)
    e += ["[jolda-autocall1]", "exten => s,1,Answer()", " same => n,Wait(1)", " same => n,Playback(${JFILE})", " same => n,Wait(1)", " same => n,Hangup()", ""]
    return "\n".join(p) + "\n", "\n".join(e) + "\n"


def write_if_changed(path, text):
    try:
        if open(path, encoding="utf-8").read() == text:
            return False
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o640)
    try:  # Asterisk работает от пользователя asterisk — файл должен быть его, иначе линии не видны (401)
        import shutil; shutil.chown(tmp, "asterisk", "asterisk")
    except Exception:
        pass
    os.replace(tmp, path)
    return True


SND = "/var/lib/asterisk/sounds/custom"


def voices(say):
    """Тексты автоответчика приходят из Jolda (rules.telSay) — озвучиваем здесь edge-tts, только когда текст изменился.
    Файлы jolda_<имя>.wav; пока новый файл не готов, играет старый pegas_<имя>.wav."""
    import hashlib, tempfile
    if not isinstance(say, dict):
        return
    os.makedirs(SND, exist_ok=True)
    for name, text in say.items():
        if not text or not name.replace("_", "").isalnum():
            continue
        wav = os.path.join(SND, "jolda_%s.wav" % name)
        tag = wav + ".txt"
        h = hashlib.md5(text.encode()).hexdigest()
        try:
            if os.path.exists(wav) and open(tag).read() == h:
                continue
        except OSError:
            pass
        v = "kk-KZ-AigulNeural" if name.endswith("_kk") else "ru-RU-SvetlanaNeural"
        with tempfile.TemporaryDirectory() as t:
            mp3 = os.path.join(t, "a.mp3")
            ok = False
            for _ in range(4):
                try:
                    subprocess.run(["python3", "-m", "edge_tts", "--voice", v, "--rate=+15%", "--text", text, "--write-media", mp3], stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=30)
                    ok = os.path.getsize(mp3) > 1000
                    if ok:
                        break
                except Exception:
                    time.sleep(2)
            if not ok:
                print("озвучка", name, "не вышла", flush=True)
                continue
            try:
                subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", mp3, "-af", "adelay=200,volume=3.0,alimiter=limit=0.95", "-ar", "8000", "-ac", "1", "-sample_fmt", "s16", wav + ".tmp.wav"], stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=40)
                os.replace(wav + ".tmp.wav", wav)
                open(tag, "w").write(h)
                try:
                    import shutil; shutil.chown(wav, "asterisk", "asterisk")
                except Exception:
                    pass
                print("озвучено", name, flush=True)
            except Exception as e:
                print("перевод звука", name, "не вышел:", e, flush=True)


def snd(name):
    """jolda_<имя>, если уже озвучен, иначе старый pegas_<имя>."""
    return "custom/jolda_" + name if os.path.exists(os.path.join(SND, "jolda_%s.wav" % name)) else "custom/pegas_" + name


MOH = "/var/lib/asterisk/moh-jolda"


def moh_class():
    return "jolda" if os.path.exists(os.path.join(MOH, "1_ad_ru.wav")) else "default"


def moh_setup():
    """Реклама на ожидании: копии jolda_ad_ru/kk в отдельную папку и класс [jolda] в musiconhold.conf."""
    import shutil
    ok = False
    os.makedirs(MOH, exist_ok=True)
    for i, n in enumerate(("ad_ru", "ad_kk"), 1):
        src = os.path.join(SND, "jolda_%s.wav" % n)
        dst = os.path.join(MOH, "%d_%s.wav" % (i, n))
        if os.path.exists(src):
            if not os.path.exists(dst) or open(src, "rb").read() != open(dst, "rb").read():
                shutil.copyfile(src, dst); ok = True
    conf = "; создано sync.py\n[default]\nmode=files\ndirectory=moh\n\n[jolda]\nmode=files\ndirectory=%s\nsort=alpha\n" % MOH
    if write_if_changed(os.path.join(ETC, "musiconhold.conf"), conf) or ok:
        subprocess.run(["asterisk", "-rx", "moh reload"], capture_output=True)


def once(c):
    r = urllib.request.Request(c["URL"].rstrip("/") + "/api/tel/lines", headers={"x-tel-key": c["KEY"], "user-agent": "jolda-sip/1"})
    d = json.loads(urllib.request.urlopen(r, timeout=30).read().decode())
    try:
        voices(d.get("say"))
    except Exception as e:
        print("озвучка:", e, flush=True)
    try:
        moh_setup()
    except Exception as e:
        print("реклама на ожидании:", e, flush=True)
    pj, ex = build(d)
    a = write_if_changed(os.path.join(ETC, "pjsip_jolda.conf"), pj)
    b = write_if_changed(os.path.join(ETC, "extensions_jolda.conf"), ex)
    if a:
        subprocess.run(["asterisk", "-rx", "module reload res_pjsip.so"], capture_output=True)
    if b:
        subprocess.run(["asterisk", "-rx", "dialplan reload"], capture_output=True)
    return a or b


RAW = E("JRAW", "https://raw.githubusercontent.com/aliba210890-del/newtv-releases/main/jolda-sip/")
OPT = os.path.dirname(os.path.abspath(__file__))


def selfupdate():
    """Сам подтягивает свежие sync.py / jolda-autocall.py / jolda-status.py с GitHub — чтобы правки не требовали команд в консоли.
    Заменяет файл, только если он скачался целиком и без ошибок в коде."""
    restart_me = False
    for f in ("jolda-status.py", "jolda-autocall.py", "sync.py"):
        try:
            new = urllib.request.urlopen(urllib.request.Request(RAW + f, headers={"cache-control": "no-cache"}), timeout=20).read()
            compile(new, f, "exec")
            path = os.path.join(OPT, f)
            old = open(path, "rb").read() if os.path.exists(path) else b""
            if new == old or len(new) < 500:
                continue
            tmp = path + ".new"
            open(tmp, "wb").write(new)
            os.chmod(tmp, 0o755)
            os.replace(tmp, path)
            print("обновлён", f, flush=True)
            if f == "jolda-autocall.py":
                subprocess.run(["systemctl", "restart", "jolda-autocall"], capture_output=True)
            if f == "sync.py":
                restart_me = True
        except Exception as e:
            print("обновление", f, "не вышло:", e, flush=True)
    if restart_me:
        import sys
        os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    c = conf()
    import sys
    if "--once" in sys.argv:
        print("изменено" if once(c) else "без изменений")
        raise SystemExit
    n = 0
    while True:
        if n % 20 == 0:
            selfupdate()
        n += 1
        try:
            if once(c):
                print("линии обновлены", flush=True)
        except Exception as e:
            print("ошибка", e, flush=True)
        time.sleep(45)
