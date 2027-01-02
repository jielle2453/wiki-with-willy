"""備份與快照（備份還原與換電腦 要做的事 1，D-203、D-204、D-211）：整個知識庫寫成一個 zip，AI 在對話裡直接跑。

內容：知識庫整個，排除 .system/temp/、.system/snapshots/、鎖檔（*.lock）、.claude/worktrees/（Claude 開對話時另外複製的
一整份庫；還在那裡、沒合併回來的修改不會備份到，D-646）；空夾也記（型別夾）；zip 根目錄多一個
wiki-with-willy-backup.json（schema 1：kind、reason、created、plugin_version、machine、vault_name、vault_id、files、bytes）。
先寫成同目錄的 .tmp、寫完驗一次（testzip、zip slip、meta）再改名；失敗不留 .tmp。長路徑照 paths.long_path。
放哪：env.json 這台電腦的 backup_dir；沒有回 need_to，AI 問客戶，帶 --to 再跑、程式記住。網路位置（\\ 或 // 開頭）不收：
防 AI 被藏在檔案裡的指令騙去把整個知識庫寫到別台（D-204 補）；雲端同步程式的夾（OneDrive、Dropbox）與對應好的磁碟機是本機路徑，照收。
留 backup_keep 份：只算這個夾裡檔名合格、根目錄有 meta、vault_id 相同的 zip；客戶自己放的別的檔不碰。
讀不到的檔不中止、也不無聲略過（D-610）：由 write_zip 數，meta 記 complete、missed、missed_files；快照不完整就不留、丟 Refused。
背景整理（card-maker）只擋還有動靜的批次，判斷用 batches 同一套（live、_idle）：視窗當掉留下的舊批次不擋。
鎖是 .system/revert.lock（跟退回共用），搶不到不等。快照（snapshot）跟備份寫同一種 zip，放 .system/snapshots/，留 snapshots_keep 份。
備份本身不改知識庫，不進回合備份；寫 zip 的程式只讀知識庫。
"""
import contextlib
import errno
import json
import math
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from kb._lib import config, env
from kb._lib import io as kio
from kb._lib import paths
from kb._lib import sources as sources_lib
from kb._lib import vault as vault_lib
from kb._lib import machine

META_NAME = "wiki-with-willy-backup.json"
SNAPSHOT_REL = ".system/snapshots"
LOCK_TRY = 0.2  # 跟 versions.REVERT_LOCK_TRY 同一個，搶不到不排隊
LOCK_REL = ".system/revert"  # 同 versions.revert_lock_path（鎖檔是 .system/revert.lock）
WORKTREES = ".claude/worktrees"  # D-646
EXCLUDED_DIRS = (".system/temp", ".system/snapshots", ".system/local/cache", WORKTREES)  # 快取可重算（多人共用 1）
BACKUP_NAME = re.compile(r"^.+備份 (\d{4}-\d{2}-\d{2})(?: \((\d+)\))?\.zip$")
SNAPSHOT_NAME = re.compile(r"^快照 (\d{4}-\d{2}-\d{2}) (\d{4})（(還原前|升級前)）(?: \((\d+)\))?\.zip$")
REASON_TEXT = {"restore": "還原前", "upgrade": "升級前"}
KINDS = ("backup", "snapshot")

NEED_TO = "還沒說備份要放哪"
NETWORK_PATH = "備份要放在這台電腦的資料夾或隨身碟；網路上的位置請先對應成磁碟機"
IN_VAULT = "備份不能放在知識庫裡面"
IN_SOURCE = "備份不能放在登記的資料夾「{alias}」裡，不然會被當成新檔整理"
NOT_WRITABLE = "那個位置寫不進去：{path}"
NO_SPACE = "空間不夠：要 {need} MB，那裡只剩 {free} MB"
BATCH_RUNNING = "背景整理還在跑，先停掉再{what}"
BUSY = "另一個備份、還原或退回正在跑，等它做完"
NOT_A_VAULT = "這裡不是知識庫"
NOT_OURS = "這份不是 wiki-with-willy 的備份"
BROKEN = "這份備份壞了（{why}），換一份"
NEWER = "這份備份是比較新的版本（{version}）做的，先升級再還原"
FILE_OPEN = "有檔案開著（{name}），關掉再說一次；什麼都沒動"
NOT_FOUND = "找不到這份：{}"
NAMES_MAX = 5  # 句子裡最多列幾份
BUSY_FILES = "有 {n} 份正開著（{names}）：關掉再說一次，還是不行再找服務人員"
UNREADABLE = "有 {n} 份讀不到（{names}）：先關掉可能開著它的程式、雲端的檔等下載完，再說一次；還是不行再找服務人員"
STATE_TEXT = {"restore": "還沒還原，什麼都沒動", "upgrade": "還沒升級，什麼都沒動"}


class Refused(Exception):
    """拒絕：訊息就是要給人看的那句（exit 3、一字不差）。"""


class Incomplete(Refused):
    """還原前、升級前的那份有檔讀不到：後面那一步不做。missed 同 write_zip 回的。"""

    def __init__(self, missed, state):
        super().__init__(f"{missed_text(missed)}。{state}")
        self.missed = missed


def names_text(rels):
    """「a、b、c」，超過 NAMES_MAX 份只列前幾份。"""
    rels = list(rels)
    return "、".join(rels[:NAMES_MAX]) + (" 等" if len(rels) > NAMES_MAX else "")


def missed_text(missed):
    """漏的那幾份給人看的說法：是哪幾份、下一步（先是她自己能做的）。"""
    out = []
    for why, text in (("busy", BUSY_FILES), ("unreadable", UNREADABLE)):
        rels = [m["rel"] for m in missed if m["why"] == why]
        if rels:
            out.append(text.format(n=len(rels), names=names_text(rels)))
    return "。".join(out)


def why_text(e):
    """例外 → 給她看的原因（不印英文例外名）。"""
    if isinstance(e, FileNotFoundError):
        return "有檔案或資料夾找不到"
    if isinstance(e, PermissionError):
        return "有檔案不讓讀寫"
    return "讀寫磁碟時出錯" if isinstance(e, OSError) else "程式出錯"


def plugin_version():
    return str((paths.read_manifest() or {}).get("version", "0"))


def _version_tuple(text):
    nums = re.findall(r"\d+", str(text))
    return tuple(int(n) for n in nums[:3]) or (0,)


def lock_path(vault):
    return machine.at(vault, LOCK_REL)


@contextlib.contextmanager
def acquire(vault):
    """with acquire(vault): 搶備份、還原、清理、退回共用的鎖（搶不到不等，丟 Refused(BUSY)）。"""
    lock = kio.FileLock(lock_path(vault), timeout=LOCK_TRY)
    try:
        lock.__enter__()
    except TimeoutError:
        raise Refused(BUSY) from None
    try:
        yield lock
    finally:
        lock.__exit__(None, None, None)


def batch_running(vault):
    """還有動靜的整理批次（open、沒過期、last_seen 沒超過閒置分鐘數）：判斷照 batches 同一套，讀不到當沒有。"""
    from kb._lib import batches
    try:
        data = batches.load(vault)
    except batches.Unreadable:
        return False
    now = batches._now()
    agents = batches._agents(data)
    minutes = config.get(vault, "card_batch_expire_minutes")
    return any(batches.live(b, now, minutes, agents) and not batches._idle(b, now) for b in data["batches"])


# ---------- 走訪與寫 zip ----------

def _link(path):
    """是不是連結；屬性讀不到照丟 OSError。只認會轉到別處的（name surrogate 位元）：OneDrive 雲端占位的夾、檔也有 reparse 屬性，不是連結。"""
    st = os.lstat(paths.long_path(path))
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400
                                            and getattr(st, "st_reparse_tag", 0) & 0x20000000)


def _is_link(path):
    try:
        return _link(path)
    except OSError:
        return False


def _reopen_code(path):
    """Windows 再開、再從頭讀到尾一次看錯誤碼（open()、read() 的 PermissionError 沒有 winerror，占用、沒權限、壞軌分不出來）；
    都成回 32（剛剛被占用）。"""
    import _winapi
    try:
        handle = _winapi.CreateFile(paths.long_path(path), 0x80000000, 7, 0, 3, 0, 0)  # GENERIC_READ、全分享、OPEN_EXISTING
        try:
            while _winapi.ReadFile(handle, 1 << 20)[0]:
                pass
        finally:
            _winapi.CloseHandle(handle)
    except OSError as e:
        return e.winerror
    return 32


def _vanished(e, base):
    """剛好被刪掉的（不算漏）。磁碟或網路斷線也會變成 FileNotFoundError：知識庫的根不在了就不是被刪掉。"""
    return isinstance(e, FileNotFoundError) and getattr(e, "winerror", None) not in (53, 67) and os.path.isdir(base)


def _miss(rel, path, e):
    """讀不到的一份 → {"rel", "why"}：busy 是正被別的程式開著（Windows 32、33），其他 unreadable。非 Windows 沒有占用鎖，一律 unreadable。"""
    code = getattr(e, "winerror", None)
    if os.name == "nt" and code is None and isinstance(e, PermissionError):
        code = _reopen_code(path)
    return {"rel": rel, "why": "busy" if code in (32, 33) else "unreadable"}


def system_links(links):
    """links 裡是 .system 或它底下的：口述、清冊、升級紀錄這些主資料在連結後面，沒進備份。"""
    return [r for r in links or [] if r == machine.SYSTEM or r.startswith(machine.SYSTEM + "/")]


def whole(meta):
    """這份備份沒有讀不到的檔（只略過 .system 以外的連結也算）：輪替、升級沿用看這個；給人看的完整標記是 complete。舊版做的沒有標記，回 False。"""
    meta = meta or {}
    links = meta.get("links")
    return meta.get("complete") is True or bool(links) and not meta.get("missed") and not system_links(links)


def _excluded(rel):
    low = rel.casefold()  # 工作副本不分大小寫（D-646）
    return low == WORKTREES or low.startswith(WORKTREES + "/") \
        or any(rel == d or rel.startswith(d + "/") for d in EXCLUDED_DIRS) \
        or rel.endswith(".lock") and rel.startswith(machine.SYSTEM + "/") \
        or any(machine.logical(rel) == d or machine.logical(rel).startswith(d + "/") for d in EXCLUDED_DIRS)  # 各台夾裡的（#110）


def collect(vault, missed=None, links=None):
    """要放進 zip 的：(檔案 [(絕對路徑, zip 內路徑)], 空夾 [zip 內路徑/], 未壓縮總位元組)。連結與排除項目略過，略過的連結記進 links。
    走長路徑（256 字以上的夾沒加前綴進不去、也不報錯）。進不去、看不出是不是連結的記進 missed；剛好被刪掉的不算。"""
    root = Path(vault)
    base = paths.long_path(root)
    files, empty, total = [], [], 0
    missed = [] if missed is None else missed
    links = [] if links is None else links
    if machine.local_on(root):  # B-816：回合、回合備份在本機那份，先抄回庫裡再打包
        failed = []
        machine.sync_local(root, failed)
        missed += [{"rel": rel, "why": "unreadable"} for rel in failed]

    def note(path, e):
        if not _vanished(e, base):
            missed.append(_miss(os.path.relpath(path, base).replace("\\", "/"), path, e))

    def usable(path, rel):
        if _excluded(rel):
            return False
        try:
            if not _link(path):
                return True
            links.append(rel)
        except OSError as e:
            note(path, e)
        return False
    for dirpath, dirs, names in os.walk(base, onerror=lambda e: note(e.filename, e)):
        rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
        rel_dir = "" if rel_dir == "." else rel_dir
        here = Path(dirpath)
        dirs[:] = [d for d in dirs if usable(here / d, (rel_dir + "/" + d).lstrip("/"))]
        kept = 0
        for name in names:
            rel = (rel_dir + "/" + name).lstrip("/")
            if not usable(here / name, rel):
                continue
            try:
                size = os.stat(here / name).st_size
            except OSError as e:
                note(here / name, e)
                continue
            files.append((here / name, rel))
            total += size
            kept += 1
        if rel_dir and not dirs and not kept:
            empty.append(rel_dir + "/")
    return files, empty, total


def _open_source(path):
    return open(paths.long_path(path), "rb")


def unreadable(files):
    """files（collect 回的）裡現在打不開的：[{"rel", "why"}]。只開不讀，還原演練用。"""
    out = []
    for src, rel in files:
        try:
            _open_source(src).close()
        except FileNotFoundError:
            continue
        except OSError as e:
            out.append(_miss(rel, src, e))
    return out


def _add(z, src, rel):
    """一份檔寫進 zip，回大小。讀不到丟 _Unread（zip 裡不留半份）；zip 那邊寫不進去的錯照原樣丟。"""
    try:
        with _open_source(src) as f:
            info = zipfile.ZipInfo.from_file(paths.long_path(src), rel, strict_timestamps=False)
            info.compress_type = z.compression
            try:
                with z.open(info, "w") as out:
                    while True:
                        try:
                            data = f.read(1 << 20)
                        except OSError as e:
                            raise _Unread(e) from None
                        if not data:
                            break
                        out.write(data)
            except _Unread:
                z.filelist.remove(info)  # 讀到一半斷的：從目錄拿掉，留下的位元組沒有人指到
                del z.NameToInfo[info.filename]
                raise
    except OSError as e:
        if getattr(e, "filename", None) is None:
            raise  # 寫 zip 的錯（空間不夠）沒有檔名；開檔、看屬性的錯帶來源的檔名
        raise _Unread(e) from None
    return info.file_size


class _Unread(Exception):
    """來源檔讀不到；args[0] 是原本的 OSError。"""


def write_zip(vault, dest_path, meta):
    """把知識庫寫成 dest_path 這個 zip（呼叫端決定要不要先寫 .tmp）；meta 補上 files、bytes、complete、missed、missed_files、links 寫在根目錄（有略過的連結就不是 complete）。
    回 {"files","bytes","missed": [{"rel","why"}],"links": [rel]}。meta 最後才寫、用真的寫進去的份數（走訪到寫入之間被刪掉的檔不算漏）；
    修改時間早於 1980 的檔也照寫（strict_timestamps=False，T-5）。讀不到的那份略過、記進 missed，不中止（D-610）。"""
    missed, links = [], []
    files, empty, _total = collect(vault, missed, links)
    written, size = 0, 0
    with zipfile.ZipFile(str(dest_path), "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for rel in empty:
            z.writestr(rel, "")
        for src, rel in files:
            try:
                size += _add(z, src, rel)
            except _Unread as e:
                if not _vanished(e.args[0], paths.long_path(Path(vault))):
                    missed.append(_miss(rel, src, e.args[0]))
                continue
            written += 1
        z.writestr(META_NAME, json.dumps(dict(meta, files=written, bytes=size, complete=not missed and not links, missed=len(missed),
                                              missed_files=[m["rel"] for m in missed], links=links), ensure_ascii=False, indent=2) + "\n")
    return {"files": written, "bytes": size, "missed": missed, "links": links}


def read_meta(zip_path):
    """zip 根目錄的 meta（dict）；不是 zip、沒有 meta、讀不懂回 None。不驗內容。"""
    try:
        with zipfile.ZipFile(str(zip_path)) as z:
            data = json.loads(z.read(META_NAME).decode("utf-8"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, RuntimeError):
        return None
    return data if isinstance(data, dict) and data.get("kind") in KINDS else None


_DRIVE = re.compile(r"^[A-Za-z]:")


def _unsafe_member(name):
    """zip 成員名會不會跑出解壓的地方（zip slip）。逐段看：全是點與空白的段（..、...、'. '，Windows 會吃掉結尾的點與空白）、
    Windows 上段開頭像磁碟代號（C:.. 在同一顆磁碟等於 ..、D:x 跳到別顆碟）都算（資安審查 #1，B-553）；名字裡有 NUL 也算。
    段中間的冒號（Mac 做的「報價 1:2.docx」）不算，解的時候換成全形（local_parts）。"""
    n = name.replace("\\", "/")
    if "\x00" in n or n.startswith("/") or _DRIVE.match(n):
        return True
    for seg in n.split("/"):
        if seg and not seg.rstrip(". "):
            return True
        if os.name == "nt" and _DRIVE.match(seg):
            return True
    return False


def local_parts(name):
    """zip 成員名 → 這台的路徑段（空段拿掉）。Windows 檔名不能有冒號（還會變成資料流）：換成全形「：」。"""
    segs = [s for s in name.replace("\\", "/").split("/") if s]
    if os.name != "nt":
        return segs
    return [s.replace(":", "：").rstrip(". ") or s for s in segs]  # 結尾的點與空白 Windows 平常會吃掉；加了長路徑前綴就不會，先拿掉


def member_target(dest, name):
    """zip 成員名 → dest 底下的路徑；名字不安全、或解出來不在 dest 底下（realpath 比，連結與短檔名展開）丟 Refused。"""
    if _unsafe_member(name):
        raise Refused(BROKEN.format(why="裡面有不安全的路徑"))
    target = Path(dest).joinpath(*local_parts(name))
    root = os.path.normcase(os.path.realpath(str(dest))).rstrip("\\/")
    real = os.path.normcase(os.path.realpath(os.path.abspath(str(target))))
    if real == root or not real.startswith(root + os.sep):
        raise Refused(BROKEN.format(why="裡面有不安全的路徑"))
    return target


def verify(zip_path, full=True):
    """驗一份 zip：壞了（BadZipFile、testzip）、不安全的路徑（zip slip）、不是我們的備份（沒有 meta）、版本比現在新。
    過了回 meta；不過丟 Refused（句子照 spec）。full 是 False 只讀 meta 與中央目錄、不跑 testzip（列清單用，T-12；完整驗證留給 check、apply）。"""
    try:
        with zipfile.ZipFile(str(zip_path)) as z:
            bad = z.testzip() if full else None
            names = z.namelist()
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, ValueError, zlib.error) as e:  # 壓縮資料壞了丟 zlib.error
        raise Refused(BROKEN.format(why=_why_zip(e))) from None
    if bad:
        raise Refused(BROKEN.format(why=f"{Path(bad).name} 讀不出來"))
    evil = next((n for n in names if _unsafe_member(n)), None)
    if evil:
        raise Refused(BROKEN.format(why="裡面有不安全的路徑"))
    meta = read_meta(zip_path)
    if meta is None:
        raise Refused(NOT_OURS)
    if _version_tuple(meta.get("plugin_version")) > _version_tuple(plugin_version()):
        raise Refused(NEWER.format(version=meta.get("plugin_version")))
    return meta


def _why_zip(e):
    return "不是完整的 zip 檔" if isinstance(e, zipfile.BadZipFile) else "檔案讀不出來"


def oserror_sentence(e, need_mb=None, free_mb=None, source=None, source_path=None):
    """OSError 依 errno 分三種白話（T-6）：檔案開著（帶檔名）、空間不夠、找不到那份；其他回 None 讓呼叫端說「沒有做成」。
    FileNotFoundError 只有找不到的正是來源（source_path）才說「找不到這份」，解壓縮或搬動時別的檔不見了照一般那句（N-4）。"""
    code = getattr(e, "errno", None)
    if code == errno.ENOSPC:
        if need_mb is not None and free_mb is not None:
            return NO_SPACE.format(need=need_mb, free=free_mb)
        return "空間不夠，騰出空間再說一次；什麼都沒動"
    if isinstance(e, FileNotFoundError) and source is not None and source_path is not None:
        missing = getattr(e, "filename", None)
        if missing and _norm(missing) == _norm(source_path):
            return NOT_FOUND.format(source)
        return None
    if isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32, 33):
        name = Path(str(getattr(e, "filename", None) or getattr(e, "filename2", None) or "")).name or "某個檔案"
        return FILE_OPEN.format(name=name)
    return None


# ---------- 放哪、拒絕 ----------

def _norm(p):
    return paths.normalize(str(p), None)


def _nearest(path):
    p = Path(path)
    while not p.exists():
        if p.parent == p:
            return None
        p = p.parent
    return p


def _can_write(path):
    """目的地寫得進去嗎：最近的現有上層夾試建一個暫存檔。"""
    anc = _nearest(path)
    if anc is None or not anc.is_dir():
        return False
    try:
        fd, name = tempfile.mkstemp(prefix=".wwb-", dir=str(anc))
        os.close(fd)
        os.remove(name)
        return True
    except OSError:
        return False


def _free_bytes(path):
    anc = _nearest(path)
    try:
        return shutil.disk_usage(str(anc)).free if anc is not None else 0
    except OSError:
        return 0


def _sync_folder(to):
    roots = [os.environ.get(k) for k in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")]
    n = _norm(to)
    return any(r and paths.inside(n, _norm(r)) for r in roots)


def _mb_up(n):
    return max(1, math.ceil(n / (1024 * 1024)))


_LOCAL_PREFIX = re.compile(r"^//[?.]/[A-Za-z]:(/|$)")


def is_network_path(to):
    """網路位置（UNC，含 @SSL 那種經網路傳出去的寫法），備份不收（D-204 補）。Windows 把 \\ 與 / 混寫也當 UNC（\\/host/share、/\\host\\share），
    所以先把 \\ 換成 / 再看開頭是不是 //（N-1）；\\?\\C:\\、\\.\\C:\\ 這種本機長路徑前綴放行，\\?\\UNC\\ 照擋。"""
    s = str(to).strip().strip("\"'").replace("\\", "/")
    if not s.startswith("//"):
        return False
    return not _LOCAL_PREFIX.match(s)


def _refusal(vault, to, total):
    """放哪有問題回那一句，沒問題回 None（不含鎖：鎖在動手時才搶）。"""
    if is_network_path(to):
        return NETWORK_PATH
    n = _norm(to)
    if paths.inside(n, _norm(vault)):
        return IN_VAULT
    for src in sources_lib.load(vault).entries:
        if paths.inside(n, src["root"]):
            return IN_SOURCE.format(alias=src["alias"])
    if batch_running(vault):
        return BATCH_RUNNING.format(what="備份")
    shown = Path(to).resolve().as_posix()
    if not _can_write(to):
        return NOT_WRITABLE.format(path=shown)
    free = _free_bytes(to)
    if total > free:
        return NO_SPACE.format(need=_mb_up(total), free=free // (1024 * 1024))
    return None


def check(vault, to=None):
    """--check：{"to","need_to","files","bytes","sync_folder","refuse"}；不寫知識庫、不建目的地夾、不記 backup_dir。"""
    target = to or env.backup_dir(vault)
    files, _empty, total = collect(vault)
    got = {"to": None, "need_to": target is None, "files": len(files), "bytes": total,
           "sync_folder": False, "refuse": None}
    if target is None:
        return got
    got["to"] = str(target).strip() if is_network_path(target) else Path(target).resolve().as_posix()
    got["sync_folder"] = False if is_network_path(target) else _sync_folder(target)
    got["refuse"] = _refusal(vault, target, total)
    return got


# ---------- 命名與留份數 ----------

def backup_name(vault, taken, day=None):
    day = day or datetime.now().strftime("%Y-%m-%d")
    base = f"{Path(vault).name}備份 {day}"
    name, n = base + ".zip", 1
    while name in taken:
        n += 1
        name = f"{base} ({n}).zip"
    return name


def _mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _backup_key(path):
    """新舊排序：名字裡的日期，同一天看檔案修改時間（名字的 (2) 會因為舊的被刪而重用，不能當順序）。"""
    m = BACKUP_NAME.match(path.name)
    return (m.group(1), _mtime(path)) if m else None


def _snapshot_key(path):
    m = SNAPSHOT_NAME.match(path.name)
    return (m.group(1), m.group(2), _mtime(path)) if m else None


def keep(directory, vault_id, n):
    """留最近 n 份：只算 directory 裡檔名合格、meta 在、kind 是 backup 而且 vault_id 相同的 zip；更舊的刪。回刪掉的檔名。
    有漏的（complete 是 false，而且不是只略過連結）不占這 n 份，自己只留最新一份（D-610 裁定 4）。"""
    mine, partial = [], []
    for p in Path(directory).glob("*.zip"):
        key = _backup_key(p)
        meta = read_meta(p) if key else None
        if key and meta and meta.get("kind") == "backup" and meta.get("vault_id") == vault_id:
            (partial if meta.get("complete") is False and not whole(meta) else mine).append((key, p))
    mine.sort(key=lambda kp: kp[0], reverse=True)
    partial.sort(key=lambda kp: kp[0], reverse=True)
    removed = []
    for _key, p in mine[n:] + partial[1:]:
        try:
            p.unlink()
            removed.append(p.name)
        except OSError:
            pass
    return removed


def _meta_for(vault, kind, reason):
    return {"schema_version": 1, "kind": kind, "reason": reason, "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "plugin_version": plugin_version(), "machine": env.machine_name(), "vault_name": Path(vault).name,
            "vault_id": vault_lib.ensure_vault_id(vault)}


def _write_verified(vault, dest, meta, accept=None):
    """先寫同目錄的 .tmp、驗過再改名；任何一步失敗拿掉 .tmp。回 write_zip 的結果；accept(missed) 不收有漏的就丟例外。"""
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        got = write_zip(vault, tmp, meta)
        if got["missed"] and accept is not None:
            accept(got["missed"])
        verify(tmp)
        for i in range(kio.REPLACE_RETRIES):
            try:
                os.replace(tmp, dest)
                break
            except PermissionError:
                if i == kio.REPLACE_RETRIES - 1:
                    raise
                import time
                time.sleep(kio.REPLACE_WAIT)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return got


def backup(vault, to=None):
    """做一份備份。回 {"path","files","bytes","removed","clean","missed","links"}；missed 是沒備到的（zip 照留），links 是略過的連結；clean 是清理的結果（做不了回 None，不影響備份）。
    放哪記進 env.json（成功之後）。拒絕丟 Refused。"""
    target = to or env.backup_dir(vault)
    if target is None:
        raise Refused(NEED_TO)
    files, _empty, total = collect(vault)
    refuse = _refusal(vault, target, total)
    if refuse:
        raise Refused(refuse)
    try:  # N-6：寫 zip 之前先記位置、補 vault.json，第一份備份裡才有位置紀錄；寫不了不擋備份
        from kb._lib import moved
        moved.note_place(vault)
    except (OSError, ValueError):
        pass
    dest_dir = Path(target)
    meta = _meta_for(vault, "backup", None)
    with acquire(vault):
        dest_dir.mkdir(parents=True, exist_ok=True)
        taken = {p.name for p in dest_dir.iterdir()}
        dest = dest_dir / backup_name(vault, taken)
        got = _write_verified(vault, dest, meta)
        done = read_meta(dest) or {}
        env.set_backup_dir(vault, dest_dir.resolve().as_posix())
        removed = keep(dest_dir, meta["vault_id"], config.get(vault, "backup_keep"))
    cleaned = None
    try:
        from kb._lib import clean
        cleaned = clean.run(vault)
    except Exception:  # noqa: BLE001  清理做不了不影響備份（Refused 也一樣：鎖被占著，下次再清）
        cleaned = None
    try:
        size = dest.stat().st_size
    except OSError:
        size = total
    return {"path": dest.resolve().as_posix(), "files": done.get("files", len(files)), "bytes": size,
            "removed": removed, "clean": cleaned, "missed": got["missed"], "links": got["links"]}


# ---------- 快照 ----------

def snapshot(vault, reason, rotate=True, protect=(), state=None, skip_unreadable=False):
    """拍快照（還原前、升級前）：跟備份同一種 zip，放 .system/snapshots/，留 snapshots_keep 份。回快照路徑。
    呼叫端（restore、升級）已拿著鎖；這裡不搶。rotate 是 False 先不輪替（還原要等成功了才輪替，失敗才不會擠掉較舊有用的那份，T-10）；
    protect 是輪替時不刪的快照（來源是快照時，T-6）。有檔讀不到就不留這份、丟 Incomplete（D-610 裁定 3），句尾接 state（現在停在哪）；
    skip_unreadable（只有升級、服務人員在終端機帶）略過一直讀不到的、記進 meta；正開著的照擋。"""
    if reason not in REASON_TEXT:
        raise ValueError(f"快照的原因只收 restore、upgrade：{reason}")
    folder = machine.at(vault, SNAPSHOT_REL)
    folder.mkdir(parents=True, exist_ok=True)
    for t in stale_tmps(vault):  # 上次拍到一半被殺留下的（D-580 裁定 10）；呼叫端拿著鎖，沒有別人在寫
        try:
            t.unlink()
        except OSError:
            pass
    now = datetime.now()
    base = f"快照 {now:%Y-%m-%d %H%M}（{REASON_TEXT[reason]}）"
    taken = {p.name for p in folder.iterdir()}
    name, n = base + ".zip", 1
    while name in taken:
        n += 1
        name = f"{base} ({n}).zip"
    dest = folder / name

    def accept(missed):
        if not skip_unreadable or any(m["why"] == "busy" for m in missed):
            raise Incomplete(missed, state or STATE_TEXT[reason])
    _write_verified(vault, dest, dict(_meta_for(vault, "snapshot", reason), **({"skipped": True} if skip_unreadable else {})), accept)
    if rotate:
        rotate_snapshots(vault, protect)
    return dest


def rotate_snapshots(vault, protect=()):
    """快照超過 snapshots_keep 份就刪最舊的；protect 裡的不刪（可能因此多留一份）。"""
    keep_names = {Path(p).name for p in protect}
    for p in snapshots(vault)[config.get(vault, "snapshots_keep"):]:
        if p.name in keep_names:
            continue
        try:
            p.unlink()
        except OSError:
            pass


def stale_tmps(vault):
    """快照夾裡沒寫完的 *.zip.tmp（拍到一半被殺留下的）。"""
    folder = machine.at(vault, SNAPSHOT_REL)
    return sorted(folder.glob("*.zip.tmp")) if folder.is_dir() else []


def snapshots(vault):
    """快照路徑，新的在前。"""
    folder = machine.at(vault, SNAPSHOT_REL)
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.glob("*.zip") if _snapshot_key(p)), key=_snapshot_key, reverse=True)


# ---------- 列出 ----------

def _describe(path, kind_hint):
    path = Path(path)
    meta = read_meta(path) or {}
    try:
        verify(path, full=False)
        usable, why = True, None
    except Refused as e:
        usable, why = False, str(e)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return {"name": path.name, "path": path.resolve().as_posix(), "kind": meta.get("kind") or kind_hint,
            "created": meta.get("created"), "machine": meta.get("machine"), "plugin_version": meta.get("plugin_version"),
            "bytes": size, "usable": usable, "why": why}


def list_backups(vault, extra_dir=None):
    """這台電腦記的備份夾與 extra_dir 裡檔名合格的 zip，加上 .system/snapshots/ 的快照；新的在前。
    vault 是 None（空資料夾還原）時只看 extra_dir。每份帶 usable 與 why。"""
    dirs, seen = [], set()
    for d in ((env.backup_dir(vault) if vault else None), extra_dir):
        if d and _norm(d) not in seen and Path(d).is_dir():
            seen.add(_norm(d))
            dirs.append(Path(d))
    out = [_describe(p, "backup") for d in dirs for p in sorted(d.glob("*.zip")) if BACKUP_NAME.match(p.name)]
    if vault:
        out += [_describe(p, "snapshot") for p in snapshots(vault)]
    out.sort(key=lambda g: (g["created"] or "", g["name"]), reverse=True)
    return out
