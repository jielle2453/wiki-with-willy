"""路徑：plugin 自身的位置（從 __file__ 往上找，不寫死、不讀狀態檔，D-019）；
守門用的正規化、包含判斷、可攜 spec（D-021）展開。

normalize 把同一個檔的各種寫法壓成一個字串，守門比對一律用它的結果（I-101：payload 原樣不正規化）：
C:/、c:/、C:\\、/c/（Git Bash）、相對 cwd、\\\\?\\ 與 \\\\.\\ 前綴、\\\\localhost\\c$ 本機管理共享、C:x 磁碟相對、
每段尾端的點與空白（Win32 會自己吃掉）、8.3 短名與 junction（存在的部分走 realpath）。不做 Unicode NFC。
"""
import contextlib
import os
import re
import urllib.parse
from pathlib import Path

from kb._lib.io import read_json

MANIFEST_REL = Path(".claude-plugin") / "plugin.json"

_GIT_BASH = re.compile(r"^/([a-zA-Z])(?:/(.*))?$")
_DRIVE_ABS = re.compile(r"^[a-zA-Z]:/")
_DRIVE_REL = re.compile(r"^[a-zA-Z]:(?!/)(.*)$")
_UNC_LOCAL = re.compile(r"^//(?:localhost|127\.0\.0\.1)/([a-zA-Z])\$(?:/(.*))?$", re.IGNORECASE)
_ENV_VAR = re.compile(r"\$\{([^}]+)\}")


def decode_uri(text):
    """kb 所有收路徑或 uri 的參數共用（放寬甲）：多收 % 編碼的清冊 uri（file://別名/相對路徑，"→%22、$→%24、反引號→%60、
    \\→%5C、%→%25）。是 file:// 開頭又有 % 的才解，其他原樣；解完還是 file:// 開頭。"""
    text = str(text)
    if text.startswith("file://") and "%" in text:
        return "file://" + urllib.parse.unquote(text[len("file://"):])
    return text


def _placed(rel):
    """本機頁的舊寫法（系統/日程.md、總目錄.md）換成它實際在的深度：系統/<這台>/…（#110）；夾名不影響相對寫法，用一個佔位。"""
    import re
    r = str(rel).replace("\\", "/")
    if r == "總目錄.md":
        return "系統/\0/總目錄.md"
    parts = r.split("/")
    if parts[0] == "系統" and len(parts) > 1 and not (len(parts) > 2 and re.search(r"-[0-9a-f]{6}$", parts[1])):
        return "/".join(["系統", "\0"] + parts[1:])
    return r


def rel_link(page, target):
    """連結目標的相對寫法（#66 甲，D-541）：page 是連結寫在哪一頁、target 是要連到的檔，兩個都是相對知識庫根的 posix 路徑。
    回從 page 所在的夾算起的相對路徑，一律 ./ 或 ../ 開頭、分隔用 /、不動副檔名、不跳脫。
    Obsidian 開在知識庫的上層夾、或同一個 vault 有兩個知識庫時，相對寫法才會開到這個知識庫自己的檔。"""
    here = [s for s in _placed(page).split("/")[:-1] if s]
    there = [s for s in _placed(target).split("/") if s]
    same = 0
    while same < len(here) and same < len(there) - 1 and here[same] == there[same]:
        same += 1
    up = len(here) - same
    return ("../" * up if up else "./") + "/".join(there[same:])


_PLUGIN_ROOT = None  # __file__ 一個行程內不會變，算一次就記住（#57：3 萬張卡每張 config.get 都叫它）


def plugin_root():
    global _PLUGIN_ROOT
    if _PLUGIN_ROOT is not None:
        return _PLUGIN_ROOT
    here = Path(__file__).resolve()
    for d in here.parents:
        if (d / MANIFEST_REL).is_file():
            _PLUGIN_ROOT = d
            return d
    raise FileNotFoundError(f"從 {here} 往上找不到 {MANIFEST_REL}")


def read_manifest():
    return read_json(plugin_root() / MANIFEST_REL)


def _is_abs(p):
    return bool(_DRIVE_ABS.match(p)) or p.startswith("/")


def _text_forms(p):
    """只做字串層的轉換（不接 cwd）：引號、前綴、本機 UNC、~、Git Bash、磁碟相對。回 (路徑, 是否磁碟相對)。"""
    p = str(p).strip()
    if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
        p = p[1:-1]
    p = p.replace("\\", "/")
    if p.startswith("file://"):
        p = p[7:].lstrip("/")
        if not _DRIVE_ABS.match(p):
            p = "/" + p
    if p.startswith("//?/UNC/") or p.startswith("//./UNC/"):
        p = "//" + p[8:]
    elif p.startswith("//?/") or p.startswith("//./"):
        p = p[4:]
    m = _UNC_LOCAL.match(p)
    if m:
        p = f"{m.group(1)}:/{m.group(2) or ''}"
    if p == "~" or p.startswith("~/"):
        p = os.path.expanduser("~").replace("\\", "/") + p[1:]
    m = _GIT_BASH.match(p)
    if m:
        p = f"{m.group(1)}:/{m.group(2) or ''}"
    m = _DRIVE_REL.match(p)
    if m:
        return m.group(1), True
    return p, False


def _strip_segments(p):
    """Win32 會吃掉每段尾端的點與空白：薪資. 等於 薪資。保留 . 與 .. 本身。
    Windows 上第一段以外的冒號是 NTFS 資料流（a.md::$DATA、.git::$INDEX_ALLOCATION、x:$I30:$INDEX_ALLOCATION）：
    檔案系統動的是冒號前那個檔或夾，只留冒號前那段（資安二 A5）。"""
    out = []
    for k, seg in enumerate(p.split("/")):
        if os.name == "nt" and k > 0 and ":" in seg:
            seg = seg.split(":", 1)[0]
        if seg in (".", "..") or seg.endswith(":"):
            out.append(seg)
            continue
        seg = seg.rstrip(" .")
        if seg:
            out.append(seg)
    if p.startswith("//"):
        return "//" + "/".join(s for s in out if s)
    if p.startswith("/"):
        return "/" + "/".join(out)
    return "/".join(out)


_REAL = None  # remembering() 範圍內：{("canonical"|"realpath", 路徑): 結果}；範圍外 None＝每次都問磁碟


@contextlib.contextmanager
def remembering():
    """一次守門判斷裡同一條路徑只解析一次（丁：Drive 串流碟每次 lstat 5～70 ms）；連結在一次判斷內不會變，結束就丟。"""
    global _REAL
    outer = _REAL
    _REAL = {} if outer is None else outer
    try:
        yield
    finally:
        _REAL = outer


def realpath(p):
    """os.path.realpath，remembering() 範圍內記住。"""
    if _REAL is None:
        return os.path.realpath(p)
    key = ("realpath", p)
    if key not in _REAL:
        _REAL[key] = os.path.realpath(p)
    return _REAL[key]


def _canonical(p):
    """存在的部分走 realpath（展開 8.3 短名、junction、符號連結、大小寫），不存在的尾段原樣接回。remembering() 範圍內記住。"""
    if _REAL is None:
        return _canonical_now(p)
    key = ("canonical", p)
    if key not in _REAL:
        _REAL[key] = _canonical_now(p)
    return _REAL[key]


def _canonical_now(p):
    try:
        cur, tail = p, []
        while not os.path.exists(disk_case(cur)):  # D-604：捷徑夾分大小寫，cd 之後的 base 是小寫
            head, _, name = cur.rpartition("/")
            if not head:
                return p
            if head.endswith(":"):
                head += "/"
            tail.insert(0, name)
            if head == cur:
                return p
            cur = head
        real = os.path.realpath(disk_case(cur)).replace("\\", "/")
        if real.startswith("//?/"):
            real = real[4:]
        parts = [real.rstrip("/") if len(real) > 3 else real.rstrip("/")] + tail
        return "/".join(parts) if tail else real
    except (OSError, ValueError):
        return p


def _drive_of(cwd):
    """cwd 的磁碟代號（C:）；cwd 沒給或沒有代號就用程式目前所在的磁碟。"""
    if cwd:
        base, _ = _text_forms(cwd)
        m = re.match(r"^([a-zA-Z]:)", base)
        if m:
            return m.group(1)
    return os.path.splitdrive(os.getcwd())[0]


def normalize(p, cwd, keep_case=False):
    """相對路徑接 cwd；統一正斜線；去尾斜線；Windows 上小寫（keep_case 不轉，給要碰磁碟的路徑：Drive 捷徑夾分大小寫，0.63.1）。回 str。
    B-022（密碼與守門）：Windows 上以 \\ 或 / 開頭、不是 \\\\ UNC、也不是 Git Bash /c/ 的路徑，補上目前所在的磁碟代號。"""
    p, drive_rel = _text_forms(p)
    if os.name == "nt" and p.startswith("/") and not p.startswith("//"):
        p = (_drive_of(cwd) or "") + p
    if drive_rel or not _is_abs(p):
        if cwd:
            base, _ = _text_forms(cwd)
            if not _is_abs(base):
                base = os.getcwd().replace("\\", "/").rstrip("/") + "/" + base
        else:
            base = os.getcwd().replace("\\", "/")
        p = base.rstrip("/") + "/" + p
    p = _strip_segments(p)
    p = os.path.normpath(p).replace("\\", "/")
    if len(p) > 1 and p.endswith("/") and not re.match(r"^[a-zA-Z]:/$", p):
        p = p.rstrip("/")
    if re.match(r"^[a-zA-Z]:$", p):
        p += "/"
    if _DRIVE_ABS.match(p):
        p = _canonical(p)
    if os.name == "nt" and not keep_case:
        p = p.lower()
    return p


_CASE = {}  # 小寫 → 原大小寫（知識庫根、來源根；Drive 捷徑夾分大小寫，D-604）


def remember_case(path):
    """登記一條 keep_case 的路徑（知識庫根、來源根）；之後 disk_case 把跟它共段的 normalize 過的小寫路徑換回磁碟上的大小寫。
    根全小寫也記（根底下的夾、檔可能有大寫，security-review 第二輪）；這台不存在的不記。"""
    if os.name != "nt" or not path:
        return
    path = str(path).replace("\\", "/").rstrip("/")
    low = path.lower()
    if low in _CASE or not os.path.exists(path):  # 這台不存在的（來源搬走了）不記
        return
    _CASE[low] = path


def disk_case(p):
    """normalize 過（小寫）的路徑 → 拿去碰磁碟用的那條：跟登記過的根共有的開頭幾段換回原大小寫（根底下、根的上層、
    根旁邊的夾都算），後面的段在磁碟上找不到再照夾裡的名字對一次（一般的 NTFS 找得到，不多讀夾）；跟哪個根都不共段就原樣回。
    比對照舊用小寫，只有 isdir／exists／realpath／glob 這類用這個。"""
    if not _CASE or not p or not isinstance(p, str):
        return p
    try:
        if os.path.lexists(p):  # 照原樣找得到（一般的 NTFS、已是原大小寫）就不換：字串不變、不多讀夾
            return p
    except (OSError, ValueError):
        return p
    given, p = p, os.path.normpath(p).replace("\\", "/")  # os.path.join 接的反斜線、. 段（review）
    segs = p.split("/")
    best, keep = None, 1  # 至少要共到磁碟代號以下一段
    for low, orig in _CASE.items():
        ls = low.split("/")
        n = 0
        while n < min(len(ls), len(segs)) and ls[n] == segs[n]:
            n += 1
        if n > keep:
            best, keep = orig, n
    if best is None:
        return given
    head = "/".join(best.split("/")[:keep])
    tail = "/".join(segs[keep:])
    out = head + ("/" + tail if tail else "")
    return out if not tail or os.path.lexists(out) else _fix_tail(head, tail)


def _fix_tail(base, tail):
    """根以下的段逐段對磁碟上的名字（不分大小寫比）；對不到的那段起原樣接。"""
    segs = [x for x in tail.split("/") if x]
    for i, seg in enumerate(segs):
        cand = base + "/" + seg
        if not os.path.lexists(cand):
            try:
                hit = next((n for n in os.listdir(base) if n.lower() == seg.lower()), None)
            except OSError:
                hit = None
            if hit is None:
                return "/".join([base] + segs[i:])
            cand = base + "/" + hit
        base = cand
    return base


def inside(path, dir_):
    """分段比對：C:/a/bc 不算在 C:/a/b 裡。兩邊都要先 normalize。"""
    dir_ = dir_.rstrip("/") or dir_
    return path == dir_ or path.startswith(dir_ + "/")


def compress_spec(target, vault, max_up):
    """把絕對路徑壓成可攜 spec（D-021 補；照舊 llm-wiki 的 portable_path）。target、vault 原始大小寫，存在的部分走 realpath。
    順序：同一顆磁碟且往上不超過 max_up 層 → 相對（../來源/x）；在家目錄底下 → ~/x；否則絕對（D:/x）。一律正斜線。
    """
    t = Path(target).resolve()
    v = Path(vault).resolve()
    try:
        rel = os.path.relpath(str(t), str(v)).replace("\\", "/")
        if sum(1 for seg in rel.split("/") if seg == "..") <= max_up:
            return rel
    except ValueError:
        pass  # 不同磁碟
    try:
        return "~/" + t.relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        pass
    return t.as_posix()


def is_abs_spec(spec):
    """spec 是不是沒壓掉的絕對路徑（磁碟代號或 // 開頭）：換電腦會找不到。"""
    s = str(spec or "").replace("\\", "/")
    return bool(re.match(r"^[a-zA-Z]:/", s)) or s.startswith("/")


def long_path(p):
    r"""Windows 加 \\?\ 前綴（UNC 是 \\?\UNC\），避開 260 字元限制（I-017）；非 Windows 原樣。照搬舊 kbcommon.long_path。"""
    s = os.path.abspath(str(p))
    if os.name != "nt" or s.startswith("\\\\?\\"):
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


REACH_MAX = 240  # 卡檔 260 字、夾 256 字起一般寫法就開不了（D-614）；留餘地給 .tmp 這類尾巴


def reach(p):
    """要開檔、列夾、刪檔的那一下用（D-614）：完整路徑快到上限才加長路徑前綴，短的原樣。回 Path。
    比對路徑、算相對路徑不要用這個回的（帶前綴比不起來），先 bare。"""
    return Path(p) if len(os.path.abspath(str(p))) <= REACH_MAX else Path(long_path(p))


def bare(p):
    r"""拿掉 long_path 加的前綴（\\?\UNC\ 換回 \\）。回字串。"""
    s = str(p)
    if s.startswith("\\\\?\\UNC\\"):
        return "\\\\" + s[8:]
    return s[4:] if s.startswith("\\\\?\\") else s


def resolve_spec(spec, base, keep_case=False):
    """D-021 可攜 spec：~/x、${VAR}/x、相對 base 的 x 或 ../x、絕對 C:/x。展不開的環境變數回 None。"""
    spec = str(spec).strip()
    if "${" in spec:
        missing = [name for name in _ENV_VAR.findall(spec) if not os.environ.get(name)]
        if missing:
            return None
        spec = _ENV_VAR.sub(lambda m: os.environ[m.group(1)], spec)
    return normalize(spec, base, keep_case)
