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
    """舊寫法的相對路徑（.system/agenda.json、系統/日程.md、總目錄.md；Path 或字串）→ 這台的實際位置（絕對）。"""
    return Path(vault) / legacy_to_new(vault, Path(rel).as_posix())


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
