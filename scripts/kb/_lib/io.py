"""檔案讀寫：一律 UTF-8、LF；寫入先寫 .tmp 再 os.replace，寫一半不會留下壞檔。
os.replace 被暫時拒絕（防毒或索引正在讀，I-018）重試最多 20 次、每次 0.1 秒。
FileLock：建鎖檔實作的簡單檔案鎖，給同時寫同一份狀態檔的程序互斥（I-080）。
"""
import json
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path

REPLACE_RETRIES = 20
REPLACE_WAIT = 0.1
READ_TRIES = 10  # edit_json 讀不到、讀到半份時重讀幾次（每次隔 REPLACE_WAIT，合計約 1 秒）
LOCK_TIMEOUT = 3  # hook timeout 10 秒，鎖等不到就要讓 before_write 回 backup_failed（第一輪 M1）
STALE_LOCK_SECONDS = 30
OWNER_CHECK_SECONDS = 0.5  # 等鎖時多久讀一次鎖檔看持有者還在不在（G 槽讀一次不便宜）


def pid_alive(pid):
    """這個 pid 的行程還在嗎；判不出來當還在（寧可等）。Windows 不用 os.kill：signal 0 在 Windows 會結束那個行程。"""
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


def _host():
    import socket
    return socket.gethostname()


def _owner_gone(path):
    """鎖檔記的持有者（pid 電腦名稱）是這台、而且程序已經不在（hook 被取消，#110 裁定 28）。別台的、讀不到、舊格式回 False。"""
    try:
        with open(path, encoding="utf-8") as f:
            pid, host = f.read(200).split(None, 1)
        return host.strip() == _host() and not pid_alive(int(pid))
    except (OSError, ValueError, UnicodeDecodeError):
        return False


def read_text(path, encoding="utf-8"):
    with open(path, encoding=encoding, newline="") as f:
        return f.read()


def read_json(path, default=None):
    """讀 JSON；沒有檔回 default。.system/*.json 讀不懂（ValueError）時先試 recover_json（放寬丙 6-3，D-311(2)）：
    換回一份讀得懂的就用它，換不回來才照舊丟 ValueError。"""
    from kb._lib import streams
    v = streams.virtual_kind(path)
    if v is not None:
        doc = streams.read_doc(*v)
        if doc is not None:
            return doc
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default if v is None else _old_place(*v, default)
    except ValueError:
        got = _recover_for(path)
        if got is None:
            raise
        return got


def _old_place(vault, kind, default):
    """流水檔種類的狀態檔：沒流水檔、這台的夾也沒有、整個庫都還沒搬過時，讀舊位置那份（B-866）。只讀不搬；壞了照丟 ValueError。
    不讀的話呼叫端以為是空的，整份寫回時 streams 會把舊的轉進流水檔、又當成她刪掉的。登記表除外：只有守門讀（sources.load）。"""
    from kb._lib import machine, streams
    old = Path(vault) / streams.legacy_rel(kind)
    if kind == "sources" or not old.is_file() or not machine.never_relocated(vault):
        return default
    with open(old, encoding="utf-8") as f:
        return json.load(f)


BROKEN_REL = ".system/broken"
_RECOVERING = set()  # 正在還原的檔：還原過程中又讀到同一個檔不再還原（避免繞圈）


def _recover_for(path):
    from kb._lib import machine
    p = Path(path)
    vault = machine.vault_of(p) if p.suffix == ".json" else None  # 這台夾裡的 *.json（#110）
    if vault is None:
        return None
    try:
        if not recover_json(vault, f".system/{p.name}")["ok"]:
            return None
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _readable(raw):
    """備份裡的內容讀得懂（UTF-8、JSON、物件）才算。"""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, AttributeError):
        return False
    return isinstance(data, dict)


def _candidates(vault, rel):
    """由新到舊找這個檔的備份：[(來源說明, 位元組, 備份檔的修改時間)]（用到才讀）：回合備份 versions/*/files/<rel> → 快照 → 最近的 kb backup zip。"""
    import zipfile
    from kb._lib import backup, turn
    from kb._lib import machine
    keys = list(dict.fromkeys([machine.legacy_to_new(vault, rel), machine.logical(rel)]))  # 舊備份認舊鍵（#110 裁定 4）
    root = machine.at(vault, turn.VERSIONS_REL)
    if root.is_dir():
        for d in sorted((x for x in root.iterdir() if x.is_dir()), key=lambda x: x.name, reverse=True):
            f = next((p for p in (turn.backup_file(d, k) for k in keys) if p.is_file()), None)  # 短代號的也認（D-607）
            if f is not None:
                try:
                    yield "回合備份", f.read_bytes(), f.stat().st_mtime
                except OSError:
                    pass
    zips = [("快照", p) for p in backup.snapshots(vault)]
    try:
        zips += [("備份", Path(g["path"])) for g in backup.list_backups(vault) if g["kind"] != "snapshot" and g["usable"]]
    except (OSError, ValueError):
        pass
    for label, z in zips:
        try:
            with zipfile.ZipFile(str(z)) as zf:
                names = set(zf.namelist())
                k = next((k for k in keys if k in names), None)
                if k is not None:
                    yield label, zf.read(k), z.stat().st_mtime
        except (OSError, KeyError, ValueError, zipfile.BadZipFile, RuntimeError):
            continue


def _rebuild_inventory(vault):
    """沒有備份：從檔案卡檔頭（編號、出處、原檔、指紋）重建清冊；位置的大小與時間留空，下次掃描補。沒有任何卡回 None。"""
    from kb._lib import cards
    groups, _broken = cards._scan_groups(vault)
    reverse = {v: k for k, v in cards.ORIGIN_TEXT.items()}
    entries = []
    for cid in sorted(groups):
        front = groups[cid][0]["front"]
        locs = front.get("原檔") if isinstance(front.get("原檔"), list) else []
        fp = front.get("指紋")
        entries.append({"id": cid, "origin": reverse.get(front.get("出處"), "client_file"),
                        "locations": [{"uri": u, "size": None, "mtime": None} for u in locs],
                        "first_seen": front.get("製卡日期"),
                        "fingerprints": [{"sha256": fp, "time": None, "turn": None}] if isinstance(fp, str) and fp else [],
                        "status": "active", "read": "ok", "missing_since": None})
    from kb._lib import inventory
    return {"schema_version": inventory.SCHEMA_VERSION, "entries": entries} if entries else None


def _rebuild_entities(vault):
    """沒有備份：從綜合卡檔頭（編號、型別、名稱、別名）重建實體清單，全部算 active、inferred、有綜合卡。沒有任何綜合卡回 None。
    只在檔案卡實體欄出現、沒有綜合卡的名字不重建（型別不明）。"""
    from kb._lib import cards, entities
    rows = []
    for eid, rels in sorted(entities.synthesis_files(vault).items()):
        try:
            front = cards.parse_front((Path(vault) / rels[0]).read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(front.get("名稱"), str) or not isinstance(front.get("型別"), str):
            continue
        aliases = front.get("別名") if isinstance(front.get("別名"), list) else []
        rows.append({"id": eid, "type": front["型別"], "name": front["名稱"], "aliases": aliases, "self": False,
                     "status": "active", "source": "inferred", "date": datetime.now().strftime("%Y-%m-%d"),
                     "card": True, "created_turn": None})
    return {"schema_version": entities.SCHEMA_VERSION, "entities": rows} if rows else None


REBUILDERS = {".system/inventory.json": _rebuild_inventory, ".system/entities.json": _rebuild_entities}
CANT_RECOVER = "{name}壞了，備份裡也找不到讀得懂的一份，這份沒辦法自己重建"


def recover_json(vault, rel):
    """.system/*.json 讀不懂時自己修（放寬丙 6-3，D-311(2)）：照順序找最近一份讀得懂的（回合備份由新到舊 → 快照 → 最近的 kb backup zip），
    找到就把壞的留在 .system/broken/<時間>-<檔名>、換回去、記工作日誌程式段；都找不到：inventory.json 從檔案卡、entities.json 從綜合卡重建
    （沒有卡可重建就不動），其他回錯誤句。回 {"ok","source"（回合備份｜快照｜備份｜重建）,"broken"（壞的留在哪）,"message"}。
    不持鎖（原子寫），同一個檔還原中再被讀到直接回失敗。"""
    from kb._lib import machine
    vault = Path(vault)
    rel = machine.logical(rel)  # 對照表、備份都用舊寫法認；寫回這台的夾（#110）
    key = (str(vault), rel)
    name = Path(rel).name
    if key in _RECOVERING:
        return {"ok": False, "source": None, "broken": None, "message": CANT_RECOVER.format(name=name)}
    _RECOVERING.add(key)
    try:
        target = machine.at(vault, rel)
        data = source = None
        try:
            for label, raw, _at in _candidates(vault, rel):
                if _readable(raw):
                    data, source = raw.decode("utf-8"), label
                    break
            if data is None and rel in REBUILDERS:
                built = REBUILDERS[rel](vault)
                if built is not None:
                    data, source = json.dumps(built, ensure_ascii=False, indent=2) + "\n", "重建"
        except (OSError, ValueError):
            data = None
        if data is None:
            return {"ok": False, "source": None, "broken": None, "message": CANT_RECOVER.format(name=name)}
        broken = None
        if target.is_file():
            broken = machine.legacy_to_new(vault, f"{BROKEN_REL}/{datetime.now():%Y%m%d-%H%M%S}-{name}")
            (vault / broken).parent.mkdir(parents=True, exist_ok=True)
            (vault / broken).write_bytes(target.read_bytes())
        write_text_atomic(target, data)
        _log(vault, rel, source, broken)
        return {"ok": True, "source": source, "broken": broken, "message": f"{name}壞了，換回{source}的那份"}
    except OSError:
        return {"ok": False, "source": None, "broken": None, "message": CANT_RECOVER.format(name=name)}
    finally:
        _RECOVERING.discard(key)


def _log(vault, rel, source, broken):
    """工作日誌程式段；記不了不影響還原。"""
    try:
        from kb._lib import journal, machine
        word = journal.SYSTEM_WORDS.get(rel, rel)
        how = "從卡重建了一份" if source == "重建" else f"換回{source}裡最近一份讀得懂的"
        journal.record_program(vault, f"{word}的檔壞了，{how}" + (f"；壞的那份留在 {broken}" if broken else ""),
                               [{"path": machine.legacy_to_new(vault, rel), "action": "modify"}], "recover")
    except Exception:  # noqa: BLE001
        pass


class NotSaved(OSError):
    """狀態檔這次沒存成（讀不到、寫不進、等不到鎖）；檔沒動。"""


NOT_SAVED = "這次沒存成（檔正被別的程式用著），等一下再試"


def _load_file(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def settled(path, good, tries=None):
    """讀到穩定的內容，回 (內容, 壞了嗎)；沒有檔是 (None, False)。被佔住、讀到別人寫到一半的先重讀；一直讀不到丟 OSError。"""
    error = None
    for i in range(tries or READ_TRIES):
        if i:
            time.sleep(REPLACE_WAIT)
        try:
            data = _load_file(path)
            if good(data):
                return data, False
            error = None
        except FileNotFoundError:
            return None, False
        except ValueError:
            error = None
        except OSError as e:
            error = e
    if error is not None:
        raise error
    return None, True


def _from_backup(path, good):
    """(最近一份形狀對的備份, 哪一天的)；沒有回 (None, None)。不寫檔：由拿著鎖的 edit_json 寫。"""
    from kb._lib import machine
    vault = machine.vault_of(path)
    if vault is None:  # 整台電腦的檔沒有備份
        return None, None
    try:
        for _label, raw, at in _candidates(vault, f".system/{path.name}"):
            data = json.loads(raw.decode("utf-8")) if _readable(raw) else None
            if data is not None and good(data):
                return data, f"{datetime.fromtimestamp(at):%Y-%m-%d}"
    except (OSError, ValueError):
        pass
    return None, None


def edit_json(path, change, good, broken, lock=None, restore=None):
    """狀態檔的「鎖裡讀、改、寫回」（B-896）：change(舊內容，沒有檔是 None) 回要寫的。回 (寫進去的, 壞掉那份的副本或 None, 換回哪天的備份或 None)。
    讀不到就不寫、丟 NotSaved：當成空的寫回去，原本的會全沒了。good(內容) 看形狀對不對；重讀仍壞才把壞的那份抄到 broken()，
    有備份換回備份（restore 給了就只留它回的）、沒有就從空的重建。lock：鎖哪個檔，沒給就是 path。"""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(lock or path):
            data, bad = settled(path, good)
            kept = day = None
            if bad:
                kept = Path(broken())
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_bytes(path.read_bytes())
                data, day = _from_backup(path, good)
                if data is not None and restore:
                    data = restore(data)
            new = change(data)
            write_json_atomic(path, new)
            return new, kept, day
    except OSError as e:
        raise NotSaved(f"{path.name} 沒寫成：{type(e).__name__}: {e}") from e


_LEFT_TMP = re.compile(r"\.\d+\.[0-9a-f]{8}\.tmp$")


def sweep_tmp(folder, deep=True, older=86400):
    """刪掉 write_text_atomic 寫到一半當掉留下的暫存檔（名字每次不同，不會被下一次蓋掉）；放超過 older 秒的才算。回刪了幾個。"""
    from kb._lib.inventory import _is_link  # junction：舊版 Python 的 os.walk 會跟出去
    n = 0
    for d, dirs, names in os.walk(str(folder)):
        dirs[:] = [x for x in dirs if x != "versions" and not _is_link(os.path.join(d, x))] if deep else []
        for name in names:
            if _LEFT_TMP.search(name):
                try:
                    if time.time() - os.path.getmtime(os.path.join(d, name)) > older:
                        os.remove(os.path.join(d, name))
                        n += 1
                except OSError:
                    pass
    return n


def write_text_atomic(path, text):
    from kb._lib.paths import long_path
    path = Path(path)
    # 每次各寫各的暫存檔：沒拿鎖的兩個程式同時寫同一個檔，不會搶到對方寫到一半的（B-896）；名字變長，套長路徑
    tmp = long_path(path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        for i in range(REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == REPLACE_RETRIES - 1:
                    raise
                time.sleep(REPLACE_WAIT)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path, data):
    from kb._lib import streams
    v = streams.virtual_kind(path)
    if v is not None and isinstance(data, dict):
        streams.write_doc(*v, data)
        return
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class FileLock:
    """with FileLock(path): …。鎖檔是 <path>.lock，O_CREAT|O_EXCL 保證只有一個程序建得成。
    超過 stale 秒的鎖視為殘留（程式中途被中斷）清掉；等超過 timeout 秒丟 TimeoutError（是 OSError 的子類）。
    Windows 上 O_EXCL 碰到待刪除的鎖檔會丟 PermissionError，當成有人持鎖繼續等（L6）。
    """

    def __init__(self, path, timeout=None, stale=None):
        self.path = str(path) + ".lock"
        self.timeout = LOCK_TIMEOUT if timeout is None else timeout  # 呼叫時才讀模組值：CLI 可調成 30（R2-L3）
        self.stale = STALE_LOCK_SECONDS if stale is None else stale
        self.fd = None

    def __enter__(self):
        start = time.time()
        checked = 0.0
        while True:
            if time.time() - start > self.timeout:  # 逾時檢查在每一圈最前面（R2-1）
                raise TimeoutError(f"等待檔案鎖逾時：{self.path}")
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(self.fd, f"{os.getpid()} {_host()}".encode("utf-8"))  # 持有者：被中斷時下一個人認得出來
                except OSError:
                    pass
                return self
            except FileExistsError:
                pass
            except PermissionError:
                if not os.path.exists(self.path):
                    raise  # 鎖檔根本建不起來（回合夾不可寫）：直接丟給呼叫端，不當成有人持鎖（R2-1）
            if time.time() - checked >= OWNER_CHECK_SECONDS:
                checked = time.time()
                if _owner_gone(self.path):
                    try:
                        os.remove(self.path)
                    except OSError:
                        pass
                    continue
            try:
                if time.time() - os.path.getmtime(self.path) > self.stale:
                    try:
                        os.remove(self.path)
                    except FileNotFoundError:
                        pass  # 別的程序先清掉了
                    continue
            except OSError:
                pass  # 鎖檔剛好消失或讀不到 mtime：照走逾時檢查與 sleep
            time.sleep(0.1)

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        for _ in range(20):  # Windows：別的程序正開著鎖檔讀持有者（_owner_gone）時刪不掉，等一下再刪（B-816 寫得快了才撞到）
            try:
                os.remove(self.path)
                return
            except FileNotFoundError:
                return
            except PermissionError:
                time.sleep(0.05)
        # 還是刪不掉：不讓呼叫端失敗；下一個人照持有者已不在（_owner_gone）收掉
