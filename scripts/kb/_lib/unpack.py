"""解壓縮指令（B-895）：tar、unzip、7z、unrar、Expand-Archive 解哪個檔、解到哪、會不會蓋；讀壓縮檔的清單（不解開）。
守門（kb.guard）用來算出會蓋到的既有檔。只用標準函式庫，讀得到清單的只有 zip 與 tar。"""
import os
import re
import stat
import struct
import tarfile
import zipfile

TAR, SEVEN, RAR = {"tar", "gtar", "bsdtar"}, {"7z", "7za", "7zr", "7zz"}, {"unrar", "rar"}
TOOLS = TAR | SEVEN | RAR | {"unzip", "expand-archive"}

_TAR_MODES = {"--create", "--append", "--update", "--delete", "--diff", "--compare", "--catenate", "--concatenate", "--list", "--test-label"}
_TAR_VALUED = {"--file", "--directory", "--strip-components", "--exclude", "--files-from", "--exclude-from", "--index-file",
               "--transform", "--xform"}
# 會換掉檔名、另外跑程式、先刪再解：名單對不上，當讀不到清單
_TAR_ODD = {"--to-command", "--transform", "--xform", "--one-top-level", "--use-compress-program", "--checkpoint-action", "--recursive-unlink",
            "--listed-incremental", "--incremental", "--info-script", "--new-volume-script", "--ignore-zeros", "--files-from"}
_TAR_CLOBBER = {"--overwrite", "--unlink-first", "--keep-newer-files"}
_TAR_KEEP = {"--skip-old-files", "--keep-old-files"}
_TAR_LONG = _TAR_MODES | _TAR_VALUED | _TAR_ODD | _TAR_CLOBBER | _TAR_KEEP | {"--extract", "--get", "--to-stdout", "--overwrite-dir", "--absolute-names"}
_ROOTED = re.compile(r"^(?:[~/\\]|[A-Za-z]:)")
WINDOWS = os.name == "nt"
_NOT_ON_WINDOWS = re.compile(r'[:?*"<>|]')  # 解壓縮工具在 Windows 會換成 _


class Late(Exception):
    """讀清單超過時間。"""


def parse(tool, words, is_force):
    """words 是工具名後面的字。不是在解開（列清單、壓縮、印到畫面）回 None；不然回
    {archive（None 是從管線來）, dests（解到哪；None 是看不出）, keep（不覆蓋）, odd（清單對不上）, raw（照壓縮檔裡寫的位置解）,
    flat（丟掉夾名）, strip（去掉前幾層）, named（點名要解的項目）, other（別的旗標帶的路徑，可能會寫）}。"""
    out = {"archive": None, "dests": ["."], "keep": False, "odd": False, "raw": False, "flat": False, "strip": 0, "named": [], "other": []}
    how = _tar if tool in TAR else _seven if tool in SEVEN else _rar if tool in RAR else _unzip if tool == "unzip" else None
    done = how(words, out) if how else _expand(words, out, is_force)
    if done and out["archive"] == "-":
        out["archive"] = None
    return out if done else None


def only_lists(tool, words):
    """parse 說不是解開的那些裡，只列清單、測試、印出來，不寫檔的。"""
    if tool == "unzip":
        return True
    if tool not in TAR:
        return next((w.lower() for w in words if not w.startswith("-")), "") in ("l", "lb", "lt", "t", "v", "vb", "vt", "p")
    first = words[0] if words else ""
    return first in ("--list", "--to-stdout") or not first.startswith("--") and bool(re.match(r"-?[^cruAf]*[tO][^cruA]*$", first))


def _tar(words, out):
    extract, unsure, k, now, used = False, False, 0, ".", []

    def enter(folder):  # 後面的 -C 接在前面的底下；~ 與絕對路徑重新算
        nonlocal now
        now = folder if now == "." or _ROOTED.match(folder) else f"{now}/{folder}"

    def name_it(word):  # -C 只管它後面點名的項目
        out["named"].append(word)
        used.append(now)

    def value():
        nonlocal k
        k += 1
        return words[k] if k < len(words) else ""

    while k < len(words):
        w = words[k]
        if w == "--":
            for x in words[k + 1:]:
                name_it(x)
            break
        if w.startswith("--"):
            name, eq, val = w.partition("=")
            near = [name] if name in _TAR_LONG else [x for x in _TAR_LONG if x.startswith(name)]  # 長旗標可以縮寫
            if len(near) > 1:
                out["odd"] = True
            name = near[0] if len(near) == 1 else name
            if name in _TAR_VALUED and not eq:
                val = value()
            if name in _TAR_MODES or name == "--to-stdout":
                return False
            extract = extract or name in ("--extract", "--get")
            if name == "--file":
                out["archive"] = val
            elif name == "--directory":
                enter(val)
            elif name == "--strip-components":
                out["strip"], out["odd"] = (int(val), out["odd"]) if val.isdigit() else (0, True)
            elif name in _TAR_KEEP or name in _TAR_CLOBBER:
                out["keep"] = name in _TAR_KEEP  # 照最後一個算
            elif name == "--absolute-names":
                out["raw"] = True
            if name in _TAR_ODD:
                out["odd"] = True
            if name == "--index-file" or (eq and name not in _TAR_VALUED):
                out["other"].append(val)
        elif w.startswith("-") and len(w) > 1 or k == 0:
            bundle = not w.startswith("-")  # tar xzf 檔：帶值的字母照順序各吃後面一個字
            letters = w if bundle else w[1:]
            for i, c in enumerate(letters):
                if c in "crutdA":
                    return False
                if c == "O":
                    return False
                extract = extract or c == "x"
                if c == "k":
                    out["keep"] = True
                elif c == "U":
                    out["keep"] = False
                elif c == "P":
                    out["raw"] = True
                elif c in "IsFgGiT":
                    out["odd"] = True
                if c == "s":  # bsdtar 的 -s 可以黏著值，後面的字母不一定是旗標
                    unsure = True
                    break
                if c in "fCbTXKNVgHLFI":
                    val = value() if bundle or i + 1 == len(letters) else letters[i + 1:]
                    if c == "f":
                        out["archive"] = val
                    elif c == "C":
                        enter(val)
                    elif c == "g":
                        out["other"].append(val)
                    if not bundle:
                        break
        else:
            name_it(w)
        k += 1
    out["dests"] = list(dict.fromkeys([*used, now]))
    return extract or unsure


def _unzip(words, out):
    k, never, always, skipping = 0, False, False, False
    while k < len(words):
        w = words[k]
        if w.startswith("-") and len(w) > 1:
            for i, c in enumerate(w[1:], 1):
                if c in "lptvzcZ":
                    return False
                out["raw"] = out["raw"] or c == ":"
                never, always = never or c == "n", always or c == "o"
                out["flat"] = out["flat"] or c == "j"
                skipping = skipping or c == "x"
                if c in "dPOI":
                    val = w[i + 1:]
                    if not val:
                        k += 1
                        val = words[k] if k < len(words) else ""
                    if c == "d":
                        out["dests"] = [val or "."]
                    else:
                        out["named"].append(val)
                    break
        elif out["archive"] is None and not skipping:
            out["archive"] = w  # 後面的字是要解哪幾個；照全部算
        else:
            out["named"].append(w)
        k += 1
    out["keep"] = never and not always
    return out["archive"] is not None


def _seven(words, out):
    return _command_style(words, out, "-o")


def _rar(words, out):
    return _command_style(words, out, "-op")


def _command_style(words, out, dest_flag):
    """7z x 檔 -o夾 -y、unrar x -o+ 檔 夾/。"""
    names = []
    for w in words:
        low = w.lower()
        if not w.startswith("-"):
            names.append(w)
        elif low in ("-aos", "-aou") or (dest_flag == "-op" and low in ("-o-", "-or")):
            out["keep"] = True
        elif low.startswith("-ao") or low in ("-an", "-spe", "-si") or low.startswith("-ai"):
            out["odd"] = out["odd"] or not low.startswith("-ao")
        elif low == "-so":
            return False
        elif low.startswith("-spf") or low == "-ep3":
            out["raw"] = True
        elif low.startswith(dest_flag) and len(w) > len(dest_flag):
            out["dests"] = [w[len(dest_flag):]]
    if not names or names[0].lower() not in ("x", "e"):
        return False
    out["flat"] = names[0].lower() == "e"
    out["archive"] = names[1] if len(names) > 1 else None
    out["named"] = names[2:]
    if dest_flag == "-op" and len(names) > 2 and names[-1].endswith(("/", "\\")):
        out["dests"] = [names[-1]]
    return True


def _expand(words, out, is_force):
    if any(w.startswith("@") for w in words):  # @p：參數放在變數裡，看不出解到哪、蓋不蓋
        out["dests"], out["odd"] = [None], True
        return True
    k, loose, dest, force = 0, [], None, False
    while k < len(words):
        w = words[k]
        name, colon, val = w.lower().partition(":")
        if not w.startswith("-") or len(w) < 2:
            loose.append(w)
        elif is_force(name):
            force = val not in ("$false", "false", "0")
        elif name.startswith(("-pas", "-c", "-v", "-deb", "-wh")):
            pass  # 開關
        else:
            if colon and val:
                val = w.partition(":")[2]
            else:
                k += 1
                val = words[k] if k < len(words) else ""
            if "-destinationpath".startswith(name):
                dest = val
            elif "-path".startswith(name) or "-literalpath".startswith(name) or name in ("-pspath", "-lp"):
                out["archive"] = val
        k += 1
    if out["archive"] is None and loose:
        out["archive"] = loose.pop(0)
    if dest is None and loose:
        dest = loose.pop(0)
    if out["archive"] and "," in out["archive"]:
        out["odd"] = True
    if dest is None:  # 沒寫就是目前的夾底下、跟壓縮檔同名的夾
        dest = os.path.splitext(re.split(r"[/\\]", out["archive"])[-1])[0] if out["archive"] else "."
    out["dests"], out["keep"], out["named"] = [dest], not force, loose
    return True


class _Watched:
    """讀的時候看時間：gz 要整份解壓才讀得到清單。"""

    def __init__(self, f, late):
        self._f, self._late = f, late

    def read(self, *a):
        if self._late():
            raise Late
        return self._f.read(*a)

    def __getattr__(self, name):
        return getattr(self._f, name)


def _spellings(raw):
    """檔名的位元組可能是哪幾種字：不是 UTF-8 的（中文 Windows 壓的 zip），每個工具解出來的字不一定一樣，都列。"""
    try:
        return [raw.decode("utf-8")]
    except UnicodeDecodeError:
        pass
    out = []
    for code in ("cp950", "gbk", "cp437"):
        try:
            out.append(raw.decode(code))
        except UnicodeDecodeError:
            continue
    return list(dict.fromkeys(out)) or [raw.decode("utf-8", "replace")]


def members(path, tool, late, cap):
    """壓縮檔裡每一項：[([可能的名字], 是夾, 是連結)]，斜線一律 /。認不得、壞掉、超過 cap 項或時間回 None。late() 回 True 就停。"""
    kinds = [_zip] if tool in ("unzip", "expand-archive") else [_plain_tar, _zip] if tool in SEVEN else [_any_tar, _zip]
    try:
        with open(path, "rb") as f:
            for read in kinds:
                f.seek(0)
                try:
                    return [([n.replace("\\", "/") for n in names], folder, link) for names, folder, link in read(_Watched(f, late), late, cap)]
                except Late:
                    return None
                except Exception:  # noqa: BLE001  壞檔會丟各種錯（zlib、lzma、編碼）：都是讀不到清單
                    continue
    except OSError:
        pass
    return None


class _Strict(tarfile.TarInfo):
    """中段的標頭壞掉，tarfile 會當成讀完；解壓縮的工具會跳過去繼續解，所以算讀不到清單。"""

    @classmethod
    def fromtarfile(cls, t):
        try:
            return super().fromtarfile(t)
        except (tarfile.InvalidHeaderError, tarfile.TruncatedHeaderError) as e:
            if t.offset:
                raise ValueError("清單中間壞掉") from e
            raise


def _any_tar(f, late, cap, mode="r:*"):
    out = []
    with tarfile.open(fileobj=f, mode=mode, tarinfo=_Strict) as t:
        for m in t:
            if late() or len(out) >= cap:
                raise Late
            out.append((_spellings(m.name.encode("utf-8", "surrogateescape")), m.isdir(), m.issym() or m.islnk()))
        while True:  # 結尾記號後面還有東西（兩個 tar 接在一起）：不是整份清單
            if late():
                raise Late
            more = t.fileobj.read(1 << 20)
            if not more:
                return out
            if more.strip(b"\0"):
                raise ValueError("結尾後面還有資料")


def _plain_tar(f, late, cap):
    """7z 解 .tar.gz 只解出裡面那個 .tar，清單對不上：只收沒壓的。"""
    return _any_tar(f, late, cap, "r:")


def _zip(f, late, cap):
    f.seek(0, os.SEEK_END)
    f.seek(max(0, f.tell() - 65557))
    tail = f.read()
    at = tail.rfind(b"PK\5\6")
    if at < 0 or len(tail) < at + 22:
        raise ValueError("不是 zip")
    count, size = struct.unpack("<HI", tail[at + 10:at + 16])
    if count > cap or size > cap * 1024:  # zipfile 一次讀完整份清單，中途停不下來：先看結尾寫幾項、清單多大
        raise Late
    out = []
    with zipfile.ZipFile(f) as z:
        for i in z.infolist():
            raw = i.orig_filename
            names = [i.filename] if i.flag_bits & 0x800 or raw.isascii() else _spellings(raw.encode("cp437", "replace")) + [i.filename]
            out.append((names, i.is_dir() or raw.endswith("\\"), stat.S_ISLNK(i.external_attr >> 16)))
    return out


def unzip_garbles(items):
    """unzip 解出來的檔名可能跟清單對不上（B-895 在 Git 附的 unzip 6.00 實跑）：Windows 上英文以外的都算；別的系統只算不是 UTF-8 的（有幾種可能的）。"""
    return any(len(names) > 1 or WINDOWS and not names[0].isascii() for names, _folder, _link in items)


def landings(items, flat, strip, late):
    """每一項解出來在目的夾底下的相對路徑。超過時間回 None；有一項會解到夾外面回 False：絕對路徑、磁碟代號、..，
    或落在這個壓縮檔自己帶的連結上、連結底下。"""
    rows, links = [], {}
    for i, (names, folder, link) in enumerate(items):
        if late():
            return None
        for n in names:
            if _ROOTED.match(n) and not n.startswith("~") or ".." in (p.strip() for p in n.split("/")):
                return False
            for where in _land(n, folder, flat, strip):
                rows.append((i, where))
                if link:
                    links.setdefault(where.casefold(), i)
    for i, where in rows if links else ():
        if late():
            return None
        parts = where.casefold().split("/")
        if links.get("/".join(parts), i) != i or any("/".join(parts[:k]) in links for k in range(1, len(parts))):
            return False
    return list(dict.fromkeys(where for _i, where in rows))


def _land(name, folder, flat, strip):
    raw = [p for p in name.split("/") if p]
    ways = [raw[strip:]] + ([[p for p in raw if p != "."][strip:]] if strip else [])  # 開頭的 ./ 算不算一層，兩種都列
    for parts in ways:
        parts = [_NOT_ON_WINDOWS.sub("_", p.rstrip(" .") or p) for p in parts if p != "."]
        parts = ([] if folder else parts[-1:]) if flat else parts
        if parts:
            yield "/".join(parts)
