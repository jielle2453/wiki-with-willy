"""背景比對的清單（#60、#61，D-536）：.system/local/changes.json，這台電腦自己的，不備份、不進回合帳。

kb changes --background（電腦排程）寫、kb changes 與 kb inventory scan（全部來源）跟著寫；每句開頭（hooks/_checks）只讀這份。
格式：{schema_version: 1, at, seconds, via: background|changes|inventory scan, report, wip: {n, names} 或 null, cards_mtime 或 null,
card_edits: 改過的卡的相對路徑 list 或 null（裁定 19）, card_base_stamp: 算 card_edits 時 card_base 的版本或 null（裁定 21）}。
report 是 inventory.public(report) 去掉 entries，多 ids（變動那幾份的 uri → 清冊編號，給 detected_rows 用）。
讀不懂、schema_version 不是 1 → 當沒有清單（不記 log：排程還沒跑過是正常的）。
"""
import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

from kb._lib.io import read_json

LIST_REL = ".system/local/changes.json"
LOCK_REL = ".system/local/changes.lock"
CARD_BASE_POSIX = ".system/card_base.json"  # 同 card_base.BASE_POSIX（不 import card_base：每句開頭要輕）
LOCK_STALE = 30 * 60  # 秒：超過算上一個中途被砍留下的
SCHEMA_VERSION = 1
WIP_NAMES = 3
VIA = ("background", "changes", "inventory scan")
_NOT_CARD_DIRS = {".system", ".git", ".obsidian", ".claude", ".trash", "系統"}


def path(vault):
    return Path(vault) / LIST_REL


def read(vault):
    """讀清單；沒有、讀不懂、版本不對回 None。"""
    try:
        data = read_json(path(vault))
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("report"), dict):
        return None
    return data


def _ids(report):
    """變動那幾份（修改、不見、之前就不見、搬動兩端）的 uri → 清冊編號。"""
    from kb._lib import inventory
    wanted = set(report["modified"]) | set(report["missing"]) | set(report.get("still_missing") or [])
    for a, b in report["moved"]:
        wanted.update((a, b))
    keys = {inventory.uri_key(u): u for u in wanted}
    out = {}
    for e in report.get("entries") or []:
        for loc in e.get("locations") or []:
            u = keys.get(inventory.uri_key(loc.get("uri", "")))
            if u is not None and e.get("id"):
                out.setdefault(u, e["id"])
    return out


def _not_wip(report):
    """新增與修改裡照 cards.not_wip 要略過的 uri（指路卡、封存、照設定不整理）：寫清單時用手上的清冊算好，
    每句開頭就不用載清冊（裁定 28）。"""
    from kb._lib import cards, inventory
    keys = {inventory.uri_key(u): u for u in list(report["added"]) + list(report["modified"])}
    out = {}
    for e in report.get("entries") or []:
        if keys and cards.not_wip(e):
            for loc in e.get("locations") or []:
                u = keys.get(inventory.uri_key(loc.get("uri", "")))
                if u is not None:
                    out[u] = None
    return list(out)


def write(vault, report, via, seconds, wip=None, cards_mtime=None, card_edits=None, card_base_stamp=None):
    """寫清單（暫存檔再換名）。report 是 inventory.scan 的回傳（帶 entries）。"""
    from kb._lib import inventory
    body = {k: v for k, v in inventory.public(report).items()}
    body["moved"] = [list(m) for m in report["moved"]]
    body["ids"] = _ids(report)
    body["not_wip"] = _not_wip(report)
    data = {"schema_version": SCHEMA_VERSION, "at": datetime.now().isoformat(timespec="seconds"), "seconds": round(seconds, 1),
            "via": via, "report": body, "wip": wip, "cards_mtime": cards_mtime,
            "card_edits": card_edits, "card_base_stamp": card_base_stamp}
    p = path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="changes-", suffix=".tmp", dir=str(p.parent))  # 各寫各的暫存檔：背景與 AI 當場跑的可能同時寫（review 2）
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return data


def newer_than(vault, at):
    """清單是不是在 at（ISO 字串）之後別人寫的：背景比到一半 AI 跑了 kb changes 或 inventory scan，舊結果不蓋過去（review 3）。"""
    data = read(vault)
    return bool(data and str(data.get("at") or "") > at)


def write_carried(vault, report, via, seconds):
    """AI 當場跑的（kb changes、kb inventory scan）：wip、cards_mtime、card_edits、card_base_stamp 沿用舊清單，沒有就 null（實作疑義 1、裁定 19、21）。"""
    old = read(vault) or {}
    return write(vault, report, via, seconds, old.get("wip"), old.get("cards_mtime"), old.get("card_edits"),
                 old.get("card_base_stamp"))


def applied(report):
    """kb inventory scan 套用之後：新增、修改、不見、搬動都是空的；這次不見的併進之前就不見的。"""
    out = dict(report)
    out.update(added=[], modified=[], moved=[], duplicates=[], restored=[], missing=[],
               still_missing=list(dict.fromkeys(list(report.get("still_missing") or []) + list(report["missing"]))))
    return out


def wip_summary(rows):
    return {"n": len(rows), "names": [r["name"] for r in rows[:WIP_NAMES]]}


def compare(vault):
    """每句開頭用：清單還原成 file_compare 的 (sources, report)；沒有清單回 None。sources 重新讀（清單存不下）。"""
    data = read(vault)
    if data is None:
        return None
    from kb._lib import sources as sources_lib
    r = dict(data["report"])
    for k in ("added", "modified", "missing", "still_missing", "moved", "missing_sources"):
        r[k] = list(r.get(k) or [])
    r["moved"] = [tuple(m) for m in r["moved"]]
    r["incomplete"] = bool(r.get("incomplete"))
    r["entries"] = [{"id": eid, "locations": [{"uri": u}]} for u, eid in (r.pop("ids", None) or {}).items()]
    return sources_lib.load(vault), r


def acquire(vault):
    """背景比對的鎖：拿到回 True；別的還在跑（LOCK_STALE 內）回 False。"""
    p = Path(vault) / LOCK_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime < LOCK_STALE:
                    return False
                p.unlink()
            except FileNotFoundError:
                pass
            continue
        try:
            os.write(fd, str(os.getpid()).encode())
        finally:
            os.close(fd)
        return True
    return False


def release(vault):
    try:
        (Path(vault) / LOCK_REL).unlink()
    except OSError:  # 已經不在、防毒暫時佔著：30 分鐘後算殘留
        pass


# 整台的位子（B-698、D-573）：一台電腦同時最多 SLOTS 個背景比對；拿不到等下一輪。放在這台的暫存夾，每個位子一個檔，
# 內容「pid 開始時間」；pid 不在了或超過 LOCK_STALE 沒更新的位子當作沒人（拿到的人每 SLOT_BEAT 秒更新一次修改時間）。
SLOTS = 2
SLOT_NAME = "wiki-with-willy-changes-slot-{n}.lock"
SLOT_DIR_ENV = "WIKI_WITH_WILLY_SLOT_DIR"  # 測試套件指到自己的暫存夾（tests/__init__.py），不跟這台真的背景比對搶位子
SLOT_BEAT = 60
BACKGROUND_SECONDS = 30 * 60  # 冷讀以外，一次背景比對最多跑這麼久（D-573）


def slot_dir():
    return Path(os.environ.get(SLOT_DIR_ENV) or tempfile.gettempdir())


def _alive(pid):
    """這個 pid 的行程還在嗎；判不出來當還在（寧可等下一輪）。Windows 不用 os.kill：signal 0 在 Windows 會結束那個行程。"""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87  # 87 參數錯：沒有這個 pid；拒絕存取等其他錯當還在
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _slot_free(p):
    """位子檔在但沒人用了：pid 不在、或太久沒更新。讀不到（剛建好還沒寫完、防毒佔著）當有人。"""
    try:
        if time.time() - p.stat().st_mtime >= LOCK_STALE:
            return True
        pid = int(p.read_text(encoding="utf-8").split()[0])
    except FileNotFoundError:
        return True
    except (OSError, ValueError, IndexError):
        return False
    return not _alive(pid)


def take_slot():
    """拿整台的一個位子：拿到回位子檔路徑，滿了回 None。"""
    d = slot_dir()
    d.mkdir(parents=True, exist_ok=True)
    for n in range(SLOTS):
        p = d / SLOT_NAME.format(n=n)
        for _ in range(2):
            try:
                fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if not _slot_free(p):
                    break
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    break
                continue
            try:
                os.write(fd, f"{os.getpid()} {datetime.now().isoformat(timespec='seconds')}".encode())
            finally:
                os.close(fd)
            return p
    return None


def beat_lock(vault):
    try:
        os.utime(Path(vault) / LOCK_REL)
    except OSError:
        pass


def beat_slot(p):
    try:
        os.utime(p)
    except OSError:
        pass


def release_slot(p):
    """只放自己的位子（被當成沒人、別人拿走了就不動）。"""
    try:
        if p.read_text(encoding="utf-8").split()[0] == str(os.getpid()):
            p.unlink()
    except (OSError, IndexError):
        pass


def cold(vault):
    """第一次冷讀：這個庫還沒有清單（D-573：冷讀不設時間上限）。"""
    return not path(vault).exists()


def _newest_mtime(paths):
    best = 0.0
    for p in paths:
        try:
            best = max(best, os.stat(p).st_mtime)
        except OSError:
            pass
    return best


def cards_mtime(vault):
    """卡可能被改的最近修改時間：第一層（不含系統夾、暫存區）底下所有 .md，加 entities.json（原 hooks/_checks.cards_mtime）。"""
    from kb._lib.areas import HOLD_DIR

    skip = {s.casefold() for s in _NOT_CARD_DIRS | {HOLD_DIR}}
    best = _newest_mtime([os.path.join(str(vault), ".system", "entities.json")])
    stack = [str(vault)]
    top = True
    while stack:
        root = stack.pop()
        try:
            with os.scandir(root) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if not (top and e.name.casefold() in skip):
                                stack.append(e.path)
                        elif e.name.endswith(".md") and not top:
                            best = max(best, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
        top = False
    return best


def card_base_stamp(vault):
    """card_base 的版本（裁定 21）：[json 檔, 流水檔夾, 夾裡最新的流水檔] 的 mtime_ns，不在的是 None。
    只 stat，不讀內容。流水檔是追加寫的（夾的 mtime 不跟著變），所以另看夾裡的檔。"""
    from kb._lib import streams
    d = streams.stream_dir(vault, "card_base")
    out = []
    for p in (Path(vault) / CARD_BASE_POSIX, d):
        try:
            out.append(os.stat(p).st_mtime_ns)
        except OSError:
            out.append(None)
    try:
        with os.scandir(d) as it:
            out.append(max((e.stat().st_mtime_ns for e in it if e.is_file()), default=None))
    except OSError:
        out.append(None)
    return out
