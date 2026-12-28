"""每台一個夾（#110，D-591～D-593）：這台的本機檔在 .system/機器/<電腦名稱>-<短碼>/，渲染頁在 系統/<電腦名稱>-<短碼>/。
組這兩處路徑一律經這裡；hooks/ 不 import 這支，各自照同樣的規則算（hooks/_machine.py）。

夾名：電腦名稱（env.machine_name，檔名不能用的字換成 _）加 D-288 這台代號（m- 加 8 碼 hex）的前 6 碼。
這台是哪個夾記在知識庫外面：家目錄 ~/.wiki-with-willy/machines.json（WIKI_WITH_WILLY_HOME_DIR 有值就用那個夾），
{"schema": 1, "vaults": {<知識庫代號>: <夾名>}}；知識庫代號是 .system/vault.json 的 vault_id，沒有用 path:<realpath>。
小檔不在或沒這一筆：照舊的方法找回——各台夾裡 env.json 記著這台電腦名稱的那一筆（代號前 6 碼要對上夾名），
再來是還沒升級的舊位置 .system/env.json、.system/local/env.mine.json 的這台代號；都沒有才開新夾（隨機 6 碼）。
這台代號第一次產生時（env.machine_id）前 6 碼照夾名，所以夾名與代號永遠對得上。
改電腦名稱後夾名不改：小檔照代號認，env.json 那一筆跟著改名（env._machine）。
"""
import json
import os
import re
import secrets
from pathlib import Path

SYSTEM = ".system"
MACHINES = "機器"
PAGES = "系統"
HOME_ENV = "WIKI_WITH_WILLY_HOME_DIR"  # 同 vaults.HOME_ENV
SCHEMA = 1
ROOT_POSIX = f"{SYSTEM}/{MACHINES}"
SHARED = ("streams", "vault.json", "build.json", "google-who.json", MACHINES)  # .system/ 底下留共用的（D-292 進 git 的，#110 第 2 點）
RELOCATED_MARK = "relocated.json"  # 同 migrate.RELOCATED_MARK（test_old_vault_guard 守著）；migrate 太重，守門每次都走的路不載
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_CACHE = {}


def home_file():
    base = os.environ.get(HOME_ENV)
    return (Path(base) if base else Path.home() / ".wiki-with-willy") / "machines.json"


def _name():
    from kb._lib import env
    return env.machine_name()


def safe(name):
    """電腦名稱裡檔名不能用的字換成 _；尾端的點與空白也換（Windows 會吃掉）。"""
    s = _BAD.sub("_", name or "") or "unknown"
    return re.sub(r"[. ]+$", lambda m: "_" * len(m.group(0)), s)


_ID = re.compile(r"m-[0-9a-f]{4,8}")


def valid_id(mid):
    """machine_id 只收 m- 加 4～8 碼小寫 hex（產生的都是 8 碼；測試用短的）；其他（含 m-/../..、空字串、絕對路徑）都是壞值（#110 裁定 17）。"""
    return isinstance(mid, str) and bool(_ID.fullmatch(mid))


def folder_name(name, mid):
    if not valid_id(mid):
        raise ValueError(f"machine_id 格式不對：{mid!r}")
    return f"{safe(name)}-{mid[2:8]}"


def vault_key(vault):
    try:
        with open(os.path.join(str(vault), SYSTEM, "vault.json"), encoding="utf-8") as f:
            vid = json.load(f).get("vault_id")
        if isinstance(vid, str) and vid:
            return vid
    except (OSError, ValueError, AttributeError):
        pass
    return "path:" + os.path.normcase(os.path.realpath(str(vault)))


def _read_home():
    try:
        with open(home_file(), encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("vaults"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"schema": SCHEMA, "vaults": {}}


def _write_home(key, folder):
    from kb._lib.io import FileLock, write_json_atomic
    p = home_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(p):
            data = _read_home()
            if data["vaults"].get(key) == folder:
                return
            data["vaults"][key] = folder
            write_json_atomic(p, data)
    except OSError:
        pass  # 小檔寫不了：下次照 env.json 找回


def host_key():
    """這台電腦的指紋（網卡位址加家目錄，雜湊前 12 碼）：兩台電腦名稱一樣時，找回夾只認自己那一筆（驗收 3）。"""
    import hashlib
    import uuid
    node = uuid.getnode()
    nic = "" if (node >> 40) & 1 else str(node)  # 拿不到網卡時 getnode 回隨機數（多播位元＝1）：只用家目錄（#110 裁定）
    return hashlib.sha256(f"{nic}|{Path.home()}".encode("utf-8")).hexdigest()[:12]


def _env_id(path, name):
    """env.json 裡這台（電腦名稱 name、指紋對得上或沒記指紋的舊紀錄）的代號；沒有回 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)["machines"][name]
        mid = rec.get("machine_id")
        if rec.get("host") not in (None, host_key()):
            return None
        return mid if valid_id(mid) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _found(vault, name):
    """照舊的方法找回這台的夾名：各台夾裡的 env.json，再來是舊位置。找不到回 (None, None)。"""
    root = Path(vault) / SYSTEM / MACHINES
    try:
        dirs = sorted(d for d in root.iterdir() if d.is_dir())
    except OSError:
        dirs = []
    for d in dirs:
        mid = _env_id(d / "env.json", name)
        if mid and d.name.endswith("-" + mid[2:8]):
            return d.name, mid
    bare = [d for d in dirs if re.fullmatch(re.escape(safe(name)) + r"-[0-9a-f]{6}", d.name) and not (d / "env.json").exists()]
    if len(bare) == 1 and any(re.fullmatch(re.escape(safe(name)) + r"-[0-9a-f]{6}", d.name) for d in dirs if d not in bare):
        bare = []  # 同名的另一台也在：分不出是哪台，開新夾
    if len(bare) == 1:  # 這台開過夾、還沒產生代號（只讀過、沒寫過流水檔）：照電腦名稱認
        return bare[0].name, None
    for rel in (("env.json",), ("local", "env.mine.json")):
        mid = _env_id(Path(vault, SYSTEM, *rel), name)
        if mid:
            return folder_name(name, mid), mid
    return None, None


def folder(vault):
    """這台的夾名（<電腦名稱>-<短碼>）。知識庫還沒有 .system/ 時算出來但不寫任何檔（記在這個程序裡，建好 .system/ 後用同一個）。"""
    name = _name()
    ck = (os.path.normcase(os.path.abspath(str(vault))), name, str(home_file()))
    hit = _CACHE.get(ck)
    if hit and len(hit) > 2:  # 這個程序已確認過夾在（#110 裁定 23 #2：G 槽每次 stat 太慢）；夾被拿掉時 forget()
        return hit[0]
    if hit is None and _known(vault, ck):  # 平常的開場：家目錄記著、夾也在，G 槽只碰 3 次（#110 裁定 26）
        return _CACHE[ck][0]
    exists = (Path(vault) / SYSTEM).is_dir()
    if hit and (not exists or (Path(vault) / SYSTEM / MACHINES / hit[0]).is_dir()):
        if exists:
            _CACHE[ck] = (hit[0], hit[1], True)
        return hit[0]
    key = vault_key(vault)
    vaults = _read_home()["vaults"]
    got, mid = vaults.get(key), None
    if got is None and not key.startswith("path:"):  # 建庫時 vault.json 還沒寫，先用路徑記的：認得，接著改記成 vault_id
        got = vaults.get("path:" + os.path.normcase(os.path.realpath(str(vault))))
    if not (isinstance(got, str) and got and safe(got) == got):
        got, mid = _found(vault, name)
        if got is None:
            got, mid = hit or (None, None)
        if got is None:
            mid = "m-" + secrets.token_hex(4)
            got = folder_name(name, mid)
    if exists:
        _write_home(key, got)
        (Path(vault) / SYSTEM / MACHINES / got).mkdir(parents=True, exist_ok=True)
        if (Path(vault) / PAGES).is_dir():
            (Path(vault) / PAGES / got).mkdir(exist_ok=True)  # 頁面夾跟著有（寫頁的人不用先建）
    _CACHE[ck] = (got, mid, True) if exists else (got, mid)
    return got


def _known(vault, ck):
    """家目錄記的夾名、知識庫裡那台的夾也在：記住、補頁面夾，回 True；其他回 False 走完整的找法。
    夾在就表示 .system/ 在、家目錄那筆對，不用再寫家目錄、不用 mkdir（裁定 26：開場在 G 槽多 1 秒）。"""
    got = _read_home()["vaults"].get(vault_key(vault))
    if not (isinstance(got, str) and got and safe(got) == got and (Path(vault) / SYSTEM / MACHINES / got).is_dir()):
        return False
    pages = Path(vault) / PAGES / got
    if not pages.is_dir() and pages.parent.is_dir():
        try:
            pages.mkdir(exist_ok=True)
        except OSError:
            pass
    _CACHE[ck] = (got, None, True)
    return True


def forget():
    """測試換電腦、換家目錄用：清掉這個程序記住的夾名。"""
    _CACHE.clear()
    _LOCAL.clear()


def machine_rel(vault, *parts):
    """這台本機檔相對知識庫的 posix 路徑（.system/機器/<夾>/…）。"""
    return "/".join((ROOT_POSIX, folder(vault)) + tuple(str(p) for p in parts))


def machine_dir(vault, *parts):
    return Path(vault, SYSTEM, MACHINES, folder(vault), *parts)


def pages_rel(vault, *parts):
    """這台渲染頁相對知識庫的 posix 路徑（系統/<夾>/…）。"""
    return "/".join((PAGES, folder(vault)) + tuple(str(p) for p in parts))


def pages_dir(vault, *parts):
    return Path(vault, PAGES, folder(vault), *parts)


def never_relocated(vault):
    """整個庫都沒搬過（0.62 以前的排法）：沒有任何一台的夾有搬完標記。只有這時舊位置的檔才信得過，搬過之後舊位置是別台舊版寫的（B-851）。
    不看 sources.json：有流水檔的庫，讀一次就會在這台的夾寫出副本。讀不到當搬過（不信舊位置）。"""
    try:
        return not any((d / RELOCATED_MARK).is_file() for d in (Path(vault) / ROOT_POSIX).iterdir())
    except FileNotFoundError:
        return True
    except OSError:
        return False


def vault_of(path):
    """path 是某台本機夾底下第一層的檔（.system/機器/<夾>/x）：回知識庫夾；不是回 None。"""
    p = Path(path)
    if len(p.parts) >= 4 and p.parent.parent.name == MACHINES and p.parents[2].name == SYSTEM:
        return p.parents[3]
    return None


def legacy_to_new(vault, rel):
    """舊位置的鍵（.system/<檔>、系統/<頁>、總目錄.md）換成這台夾裡的新鍵；共用的、已是新鍵的照回（#110 裁定 4）。"""
    r = rel.replace("\\", "/")
    parts = r.split("/")
    if parts[0] == SYSTEM and len(parts) > 1 and parts[1] not in SHARED:
        return machine_rel(vault, *parts[1:])
    if parts[0] == PAGES and len(parts) > 1 and not is_folder_name(vault, parts[1]):
        return pages_rel(vault, *parts[1:])
    if r == "總目錄.md":
        return pages_rel(vault, "總目錄.md")
    return r


def is_folder_name(vault, seg):
    """seg 是不是某台的夾名（.system/機器/ 底下有這個夾）。"""
    return bool(seg) and (Path(vault) / SYSTEM / MACHINES / seg).is_dir()


def at(vault, rel):
    """舊寫法的相對路徑（.system/agenda.json、系統/日程.md、總目錄.md；Path 或字串）→ 這台的實際位置（絕對）。
    知識庫在 Google 雲端硬碟、本機那份備好了（B-816）：回合、回合備份改到本機那份（local_dir）。"""
    new = legacy_to_new(vault, Path(rel).as_posix())
    parts = new.split("/")
    if len(parts) > 3 and parts[:2] == [SYSTEM, MACHINES] and parts[3] in LOCAL_DIRS and local_on(vault):
        return local_dir(vault).joinpath(*parts[3:])
    return Path(vault) / new


# ---------- 本機那份（B-816）：Drive 上每句都寫的回合、回合備份先寫本機，背景再整批抄回這台的夾 ----------
# 只放每句、每個對話自己一份的檔（回合、回合備份）。工作日誌是整個月一份、這台所有對話共用：升級後還開著的舊版對話會直接寫庫裡，
# 本機那份抄回去會蓋掉它們寫的行（B-816 實測 2026-12-18 掉過 5 句），所以不放本機
LOCAL_DIRS = ("turns", "versions")
LOCAL_ENV = "WIKI_WITH_WILLY_LOCAL"  # "1" 用本機那份；其他（沒設、"0"）不用（0.64.0 起預設關）
READY = ".ready"
LEAVING = ".leaving"  # 搬離時還有沒抄回庫裡的（這時沒有 .ready）；抄完整個夾丟掉（B-869）
_LOCAL = {}


def _on_drive(vault):
    """知識庫在 Google 雲端硬碟（Windows 磁碟標籤 Google Drive）；其他系統、讀不到都當不是。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        drive = os.path.splitdrive(os.path.abspath(str(vault)))[0]
        if not drive or drive.startswith("\\\\"):
            return False
        label = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(drive + "\\", label, 261, None, None, None, None, 0)
        return bool(ok) and label.value == "Google Drive"
    except Exception:  # noqa: BLE001
        return False


def local_dir(vault):
    """這台這個知識庫的本機那份：家目錄 ~/.wiki-with-willy/local/<知識庫代號>/<夾名>/（代號裡檔名不能用的字換掉）。"""
    base = os.environ.get(HOME_ENV)
    ck = ("dir", str(vault), base)
    if ck not in _LOCAL:
        root = Path(base) if base else Path.home() / ".wiki-with-willy"
        _LOCAL[ck] = root / "local" / safe(vault_key(vault)).replace(":", "_") / folder(vault)
    return _LOCAL[ck]


def wanted(vault):
    """要不要用本機那份（不看備好沒）。0.64.0 起預設關（2026-12-19 定：試用庫量過再開）：環境變數設 1 才用（_on_drive 留給之後改回「Drive 上自動開」）。"""
    return os.environ.get(LOCAL_ENV) == "1"


def local_on(vault):
    """要用、而且本機那份已從庫裡抄好（有 .ready）。還沒抄好照舊寫庫裡，sync_local 抄好才切過去。"""
    if not wanted(vault):
        return False
    ck = ("on", str(vault), os.environ.get(HOME_ENV))
    if not _LOCAL.get(ck):  # 備好了就記住（同一個程序裡不會變回沒備好；drop_local 會清）
        _LOCAL[ck] = (local_dir(vault) / READY).is_file()
    return _LOCAL[ck]


def _copy_tree(src, dst, mirror):
    """src 的 LOCAL_DIRS 抄到 dst（目的地比較新的不蓋）；mirror 時 dst 有、src 沒有的刪掉。回抄了幾份。第一次抄進本機用。"""
    import shutil
    n = 0
    for d in LOCAL_DIRS:
        s_root, d_root = src / d, dst / d
        seen = set()
        if s_root.is_dir():
            for p in s_root.rglob("*"):
                if not p.is_file() or p.name.endswith((".lock", ".tmp")):
                    continue
                rel = p.relative_to(s_root)
                seen.add(rel)
                q = d_root / rel
                try:
                    st = p.stat()
                    if q.is_file():
                        qs = q.stat()  # 目的地比較新（抄的期間另一邊寫了）不蓋；一樣新一樣大是抄過的
                        if qs.st_mtime > st.st_mtime or (qs.st_mtime == st.st_mtime and qs.st_size == st.st_size):
                            continue
                    q.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, q)
                    n += 1
                except OSError:
                    continue
        if mirror and d_root.is_dir():
            for q in sorted(d_root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
                try:
                    if q.is_file() and q.relative_to(d_root) not in seen and not q.name.endswith((".lock", ".tmp")):
                        q.unlink()
                    elif q.is_dir() and not any(q.iterdir()):
                        q.rmdir()
                except OSError:
                    continue
    return n


SYNCED = ".synced.json"  # 本機那份上次抄回時每份的 [mtime, size]：只抄變了的、刪本機沒了的，不走訪 Drive


def _flush(local, remote, record_only=False, failed=None):
    """本機 → 庫裡：照 .synced.json 只抄變了的、刪掉本機已經沒有的；回抄了幾份。沒抄成的（相對這台的夾）加進 failed，
    那幾份（列不出來的夾是整夾）庫裡的先不刪（分不出是刪掉了還是讀不到），下次再抄；其他本機沒有的照刪。
    record_only：不抄回，只記庫裡有而且大小、時間都一樣的；庫裡比較新的先抄進本機再記；其他的（剛被 hook 改寫的）留給下次抄（B-869）。"""
    import json as _json
    import shutil
    try:
        done = _json.loads((local / SYNCED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        done = {}
    if record_only:
        done = {}  # 上一輪留下的舊清單不算數：照它刪，會刪掉庫裡剛改寫、這次沒記的那幾份
    now, n = {}, 0
    bad = []

    def note(path, e):
        if not isinstance(e, FileNotFoundError):
            bad.append(Path(path).relative_to(local).as_posix())
    for d in LOCAL_DIRS:
        for p in [Path(here) / name for here, _dirs, names in os.walk(local / d, onerror=lambda e: note(e.filename, e)) for name in names]:
            if p.name.endswith((".lock", ".tmp")):
                continue
            rel = p.relative_to(local).as_posix()
            try:
                st = p.stat()
            except OSError as e:
                note(p, e)
                continue
            sig = [st.st_mtime, st.st_size]
            if record_only:
                try:
                    qs = (remote / rel).stat()
                except OSError:
                    continue
                if qs.st_mtime > st.st_mtime:
                    tmp = p.with_name(p.name + ".tmp")
                    try:
                        shutil.copy2(remote / rel, tmp)
                        ts, at = tmp.stat(), p.stat()
                        if [at.st_mtime, at.st_size] != sig:  # 抄的時候 hook 又寫了本機：不蓋、不記，留給下次抄回
                            tmp.unlink()
                            continue
                        os.replace(tmp, p)
                        sig = [ts.st_mtime, ts.st_size]
                    except OSError:
                        # shortcut: 抄不進來就記本機舊的那份（下次才不會拿它蓋庫裡新的），這台先讀到舊的，之後本機再改這份還是會蓋回去；要擋得在平常抄回時也比庫裡的時間
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
                elif [qs.st_mtime, qs.st_size] != sig:
                    continue
            elif done.get(rel) != sig:
                try:
                    q = remote / rel
                    q.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, q)
                    n += 1
                except OSError:
                    if not p.exists():
                        continue  # 剛好被刪掉
                    bad.append(rel)
                    continue  # 這份下次再抄（不記進 now）
            now[rel] = sig
    if bad:
        kept = tuple(b + "/" for b in bad)
        now.update({rel: done[rel] for rel in set(done) - set(now) if (rel + "/").startswith(kept)})
        if failed is not None:
            failed += bad
    for rel in set(done) - set(now):
        if rel.split("/", 1)[0] not in LOCAL_DIRS:  # 舊清單裡不歸本機管的（例如以前的 journal/）：只從清單拿掉，庫裡那份不動
            continue
        try:
            (remote / rel).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            now[rel] = done[rel]  # 刪不掉下次再刪
            continue
        parent = (remote / rel).parent
        while parent != remote and parent.is_dir():
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    tmp = local / (SYNCED + ".tmp")
    tmp.write_text(_json.dumps(now), encoding="utf-8")
    os.replace(tmp, local / SYNCED)
    return n


def sync_lock(vault):
    """對齊與搬離共用的鎖（不可重入，sync_local、leave_local 都由呼叫端拿）：一邊刪本機的，另一邊會當成要跟著刪庫裡的。
    雲端上第一次抄可能很久，殘留秒數放長；持有的程式不在了照樣會被收掉。"""
    from kb._lib.io import FileLock
    local = local_dir(vault)
    return FileLock(local.parent / (local.name + ".sync"), stale=3600)


def sync_local(vault, failed=None):
    """本機那份 ⇄ 這台在庫裡的夾（背景跑，kb machine sync）。
    還沒 .ready：把庫裡的 LOCAL_DIRS 抄到本機、寫 .ready，再補抄一次這段時間庫裡新改的（之後就寫本機）。
    已 .ready：本機為準抄回庫裡——只抄上次抄回後變了的，本機刪掉的庫裡也刪（清理、清空都要跟著走）。回抄了幾份；
    沒抄成的相對知識庫的路徑加進 failed（D-610）。走長路徑。"""
    if not wanted(vault):
        return 0
    from kb._lib.paths import long_path
    local, remote = Path(long_path(local_dir(vault))), Path(long_path(machine_dir(vault)))
    if (local / LEAVING).is_file() and leave_local(vault):
        return 0  # 上次搬離時沒抄回的還在：不切到本機，照舊寫庫裡（拿本機舊的當準會蓋掉庫裡新的）
    if not (local / READY).is_file():
        local.mkdir(parents=True, exist_ok=True)
        n = _copy_tree(remote, local, False)
        (local / READY).write_text("", encoding="utf-8")
        n += _copy_tree(remote, local, False)  # 抄的這段時間 hook 還寫庫裡：再補一次（本機比較新的不蓋）
        _flush(local, remote, record_only=True)  # 記下現況（兩邊一樣，不抄）
        return n
    bad = []
    n = _flush(local, remote, failed=bad)
    if failed is not None:
        failed += [machine_rel(vault, rel) for rel in bad]
    return n


def _same_content(p, q):
    import hashlib

    def digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.digest()
    return p.stat().st_size == q.stat().st_size and digest(p) == digest(q)


CURRENT = "turns/current.json"  # 同 turn._current_file：只指到現在是哪個回合，每次跑 kb 都可能在庫裡重寫；回合本身在 versions


class _Vault:
    """搬離時看庫裡那邊信不信得過（B-869）。record：.synced.json，上次抄回時每份的 [mtime, size]；不在、讀不懂是 None。"""

    def __init__(self, local, remote):
        self.local, self.remote, self._most = local, remote, {}
        try:
            got = json.loads((local / SYNCED).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            got = None
        self.record = got if isinstance(got, dict) else None
        try:
            self.readable = self.record is not None and bool(os.listdir(remote))
        except OSError:
            self.readable = False

    def unchanged(self, p):
        """本機這份從上次抄回後沒再變過；沒有紀錄當成變過。"""
        st = p.stat()
        return (self.record or {}).get(p.relative_to(self.local).as_posix()) == [st.st_mtime, st.st_size]

    def mostly_there(self, p):
        """p 那個夾（turns、versions 分開算）列得出來、紀錄裡的檔過半還在庫裡：缺的那幾份才算是刪掉的，不是夾不見、雲端沒連上。"""
        top = p.relative_to(self.local).parts[0]
        if top not in self._most:
            rels = [r for r in self.record or {} if r.split("/", 1)[0] == top]
            try:
                os.listdir(self.remote / top)
                self._most[top] = self.readable and sum(os.path.exists(self.remote / r) for r in rels) * 2 > len(rels)
            except OSError:
                self._most[top] = False
        return self._most[top]


def _give_back(p, q, vault, pointer=False):
    """本機的一份 p 抄回庫裡的 q，內容核對過才刪 p。做好了回 None；沒做好兩份都不動，回 (原因, 是不是庫裡那份比較新)。
    vault 是 _Vault：上次抄回後本機沒再變過的，以庫裡為準——內容不同用庫裡的；庫裡沒有是刪掉的，本機跟著丟；說不準就留著。
    pointer：CURRENT 那份，庫裡比較新就用庫裡的，不算兩份不一樣（不然每次跑 kb moved 都會報它）。"""
    import shutil
    import stat
    tmp = q.with_name(q.name + ".tmp")
    try:
        same = vault.unchanged(p)
        try:
            theirs = q.stat()  # 不用 is_file：讀取出錯不能當成沒有
        except FileNotFoundError:
            theirs = None
        if theirs is None:
            if not (vault.mostly_there(p) if same else vault.readable):
                return "庫裡沒有這份，說不準是刪掉的還是讀不到", False
            copy = not same
        elif _same_content(p, q):
            copy = False
        elif same:
            with open(q, "rb") as f:  # 讀得到才算數：雲端還沒下載、讀不了的走下面的 OSError，本機留著
                f.read(1)
            copy = False
        else:
            copy = theirs.st_mtime < p.stat().st_mtime
            if not copy and not pointer:
                return "兩份內容不一樣，庫裡那份比較新", True
        if copy:
            q.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(p, tmp)  # 先寫旁邊再換：抄到一半斷掉不會弄壞庫裡原本那份
                os.replace(tmp, q)
            finally:
                tmp.unlink(missing_ok=True)
            if not _same_content(p, q):
                return "抄過去的內容對不上", False
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)  # 唯讀原檔的備份也是唯讀，不改刪不掉
        p.unlink()
        return None
    except (FileExistsError, NotADirectoryError):
        return "庫裡的資料夾建不起來", False
    except PermissionError:
        return "檔案正被別的程式用著，或沒有權限", False
    except OSError as e:
        return f"讀不到或寫不進去（{e.strerror or type(e).__name__}）", False


def _local_files(vault, onerror=None):
    """本機那份裡的檔（LOCAL_DIRS 底下、不含 .lock、.tmp）：[(實際路徑, 相對路徑)]。列不出來的夾交給 onerror。"""
    from kb._lib.paths import long_path
    root = long_path(local_dir(vault))  # 回合備份的路徑很長，不加前綴的會讀不到
    return [(Path(here, n), Path(os.path.relpath(os.path.join(here, n), root)).as_posix())
            for d in LOCAL_DIRS if os.path.isdir(os.path.join(root, d))
            for here, _dirs, names in os.walk(os.path.join(root, d), onerror=onerror)
            for n in names if not n.endswith((".lock", ".tmp"))]


def stranded(vault):
    """這台沒在用本機那份、裡面卻還有檔：[相對路徑]（只讀）。這些不在庫裡的清理範圍內（B-869）。"""
    return [] if local_on(vault) else [rel for _p, rel in _local_files(vault)]


def _stop_local(vault):
    """不再拿本機那份當準：.ready 換成 .leaving。先放再拿掉：中途斷掉，下次還認得沒抄完。"""
    local = local_dir(vault)
    (local / LEAVING).write_text("", encoding="utf-8")
    (local / READY).unlink(missing_ok=True)
    _LOCAL.pop(("on", str(vault), os.environ.get(HOME_ENV)), None)


def leave_local(vault):
    """知識庫搬離 Drive（kb moved）：本機那份抄回庫裡（不刪庫裡的），之後照舊寫庫裡。核對過一份才丟一份，沒抄成的留在這台（B-869）；
    上次抄回後沒再變過的以庫裡為準（_give_back），庫裡刪掉的不會抄回去。
    回留下的：[{"path": 相對路徑, "why": 原因, "conflict": 兩份不同、庫裡比較新}]；全部抄好回 []。"""
    from kb._lib.paths import long_path
    local = local_dir(vault)
    if not (local / READY).is_file() and not (local / LEAVING).is_file():
        drop_local(vault)  # 還沒備好的是從庫裡抄來的半份，庫裡都有
        return []
    _stop_local(vault)
    left = []

    def unread(e):
        left.append({"path": Path(os.path.relpath(e.filename, long_path(local))).as_posix(), "why": "資料夾列不出來", "conflict": False})
    remote = Path(long_path(machine_dir(vault)))
    there = _Vault(Path(long_path(local)), remote)
    for p, rel in _local_files(vault, unread):
        bad = _give_back(p, remote / rel, there, rel == CURRENT)
        if bad:
            left.append({"path": rel, "why": bad[0], "conflict": bad[1]})
    if not left:
        drop_local(vault)
    return left


def spawn_sync(vault):
    """背景開 kb machine sync、不等（開場與每句結束叫）；不在 Drive 上不開。回有沒有開。
    設定關掉了、本機那份還備好著：從這裡起對話寫庫裡，標成沒抄完；之後設回 1 才會先比內容、不拿本機舊的蓋（B-878）。"""
    if not wanted(vault):
        if (local_dir(vault) / READY).is_file():
            _stop_local(vault)
        return False
    if os.environ.get("WIKI_WITH_WILLY_NO_BACKGROUND"):  # 測試：就地跑
        sync_local(vault)
        from kb._lib import journal
        journal.render_pending(vault)
        return True
    import subprocess
    import sys
    from kb._lib import paths
    kw = {"cwd": str(vault), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kw["start_new_session"] = True
    subprocess.Popen([sys.executable, str(paths.plugin_root() / "scripts" / "kb.py"), "machine", "sync"], **kw)
    return True


def drop_local(vault):
    """庫裡那份被換掉了（還原備份）：丟掉本機那份，下次背景重抄（不然本機舊的會蓋回去）。"""
    import shutil
    d = local_dir(vault)
    if d.is_dir():
        from kb._lib.paths import long_path
        shutil.rmtree(long_path(d), ignore_errors=True)
    _LOCAL.pop(("on", str(vault), os.environ.get(HOME_ENV)), None)


_FOLDER = re.compile(r"-[0-9a-f]{6}$")


def logical(rel):
    """反過來：這台夾裡的新鍵 → 舊寫法（給看路徑認東西的對照表用，例如工作日誌的「日程」「待處理」）。不是新鍵照回。"""
    parts = rel.replace("\\", "/").split("/")
    if parts[:2] == [SYSTEM, MACHINES] and len(parts) > 3:
        return "/".join([SYSTEM] + parts[3:])
    if parts[0] == PAGES and len(parts) > 2 and _FOLDER.search(parts[1]):
        rest = parts[2:]
        return "總目錄.md" if rest == ["總目錄.md"] else "/".join([PAGES] + rest)
    return "/".join(parts)
