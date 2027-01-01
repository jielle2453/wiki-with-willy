"""資料夾規矩（D-642、B-1011）：每個夾放什麼、檔名怎麼取、用哪份範本，記在 資料夾規矩.md 一份文字頁，全庫一份、跟著同步。

頁是真的，程式不另存一份；使用者可以自己改。讀：load、read；寫一律經 _apply（鎖、寫前備進回合、原子寫，只動那一段，
讀進來之後被別人改過就重讀再套一次）。整頁讀不到（鎖住、編碼壞）丟例外，不當成空的重寫。
位置一律「來源別名／相對路徑」（清冊 uri 去掉 file://），不寫這台的絕對路徑；比對照 inventory.uri_key。
這台的紀錄 .system/folder_rule_state.json（不同步）：checked {檔編號: {夾: 雜湊}}（同一份檔可以在兩個有規矩的夾）、
seen {夾: 當時份數}、stay {夾: 問過要不要搬的範本}。
程式只挑「還沒對過的檔」「可能有規矩的夾」「找不到的夾」給 cards todo（todo），合不合由 AI 看；待處理兩種 key：
folder_rule:<夾 uri>（放錯，一個夾一件）、folder_rule_suggest:<夾 uri>（提議），kind 都是 lint、check 是 folder_rule。
不搬、不改使用者的檔。拿頁的鎖時不碰待處理（待處理的鎖裡也不寫這一頁：dismissed 的在鎖外由 settle 接著做）。
"""
import hashlib
import json
import os
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

from kb._lib import config, inventory, machine, paths
from kb._lib import io as kio

PAGE_POSIX = "資料夾規矩.md"  # 知識庫最上層：放 系統/ 會被 0.67.11 以前的搬家當成舊位置搬走（規格裁定 6）；守門那份是 guard.FOLDER_RULES_MD
STATE_POSIX = ".system/folder_rule_state.json"
LOCK_POSIX = ".system/folder_rules"  # 鎖檔放這台的夾，不在客戶看得到的 系統/ 底下留 .lock
HEAD = "# 資料夾規矩\n每個資料夾放什麼、檔名怎麼取。可以直接改這一頁，或跟我說。\n"
SKIP_TITLE = "不用定規矩的資料夾"
CHECK = "folder_rule"
BAD_KEY = "folder_rule:"
ASK_KEY = "folder_rule_suggest:"
VALUE_MAX = 500
SHOWN = 5
SAMPLES = 3
READMES = ("readme", "說明", "讀我")
SCHEME = "file://"
POS, PUT, NAME, TEMPLATE, SOURCE, EXCEPT = "位置", "放什麼", "檔名", "範本", "來源", "例外"
ORDER = (POS, PUT, NAME, TEMPLATE, SOURCE)
WRITE_TRIES = 5
_HEADING = re.compile(r"^##[ \t]+(.*?)\s*$")
_FIELD = re.compile(r"^\s*(位置|放什麼|檔名|範本|來源|例外)[ \t]*[：:](.*)$")
_ITEM = re.compile(r"^\s*[-*][ \t]+(.*?)\s*$")
_DATED = re.compile(r"（(\d{4}-\d{2}-\d{2})(?=[，）])")
_MARK = re.compile(r"^(<{7}|\|{7}|={7}|>{7})(?: |$)")
BOTH_CHANGED = "兩台同時改了同一條，要選一邊"
HELD = "<<<<<<< 要選一邊"
KEPT = "不用管"  # 待處理按了不用管，記成例外時寫的原因


class Refused(ValueError):
    """不收：訊息就是給人看的那句。"""


class Held(Refused):
    """那一段兩台改得不一樣、還沒選：先選一邊才寫。"""


class PageUnreadable(ValueError):
    """整頁讀不到（編碼壞）：寫的一律拒絕，不可以當成空的重寫。"""


# ---------- 位置 ----------

def text_of(uri):
    return uri[len(SCHEME):] if uri.startswith(SCHEME) else uri


def _uri_of_text(text):
    """頁上的位置 → uri；不是「別名/相對路徑」回 None。"""
    s = text.strip().replace("\\", "/")
    s = (s[len(SCHEME):] if s.startswith(SCHEME) else s).rstrip("/")
    if not s or s[0] in "/~" or re.match(r"^[A-Za-z]:", s) or any(p in ("", ".", "..") for p in s.split("/")):
        return None
    return SCHEME + s


def key(uri):
    return inventory.uri_key(uri).rstrip("/")


def _parents(k):
    """k 自己與它的每一層上層（到來源別名為止）。"""
    while len(k) > len(SCHEME):
        yield k
        head = k.rpartition("/")[0]
        if len(head) < len(SCHEME):
            return
        k = head


def _inside(k, base):
    return k == base or k.startswith(base + "/")


def last_name(uri):
    return uri.rstrip("/").rpartition("/")[2]


def is_readme(name):
    return name.casefold().startswith(READMES)


# ---------- 讀頁 ----------

def split_except(text):
    """例外那一行 →（位置, 日期, 原因）；後面沒有「（日期，原因）」的日期與原因是 None。
    檔名與原因都可能自己有「（日期，…）」：取第一個到行尾才關上的括號，前面像檔名（有副檔名）的優先；都不是就取最後一個。"""
    if not text.endswith("）"):
        return text, None, None
    hits = list(_DATED.finditer(text))

    def whole(m):
        depth = 0
        for c in text[m.start():-1]:
            depth += (c == "（") - (c == "）")
            if depth == 0:
                return False
        return True
    fits = [m for m in hits if whole(m)]
    m = next((m for m in fits if re.search(r"\.\w{1,8}$", text[:m.start()])), fits[0] if fits else next((m for m in reversed(hits) if text[m.end()] == "，"), None))
    if m is None:
        return text, None, None
    return text[:m.start()], m.group(1), text[m.end() + 1:-1] or None


class Page:
    """頁的內容，逐行留著（換行照原樣）；sections 是認得的每一段在哪幾行。"""

    def __init__(self, text):
        self.bom = "\ufeff" if text.startswith("\ufeff") else ""  # 有的編輯器存檔會加：不拿開第一行認不得，寫回照留
        text = text[len(self.bom):]
        self.nl = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.split("\n")
        self.sections, self.problems = [], []
        starts = [n for n, ln in enumerate(self.lines) if _HEADING.match(ln) or re.match(r"^#[ \t]", ln)]
        for i, n in enumerate(starts):
            m = _HEADING.match(self.lines[n])
            if m:
                self.sections.append(self._section(m.group(1), n, starts[i + 1] if i + 1 < len(starts) else len(self.lines)))
        seen = set()
        self.skip = []
        self.problems += [{"line": n + 1, "text": BOTH_CHANGED} for n, ln in enumerate(self.lines) if _MARK.match(ln.rstrip("\r")) and ln[0] == "<"]
        for s in self.sections:
            if s["skip"]:
                self.skip += [u for _n, u in s["items"]]
                continue
            bad = None
            if s["uri"] is None:
                bad = "沒有寫位置，或位置不是「來源別名／相對路徑」"
            elif not s["put"]:
                bad = "沒有寫放什麼"
            elif key(s["uri"]) in seen:
                bad = "這個位置前面已經有一段了"
            s["ok"] = bad is None
            if bad:
                self.problems.append({"line": s["start"] + 1, "text": f"「{s['title']}」：{bad}"})
            else:
                seen.add(key(s["uri"]))

    def _section(self, title, start, end):
        s = {"title": title, "start": start, "end": end, "at": {}, "items": [], "uri": None, "put": "", "name": "",
             "template": None, "source": "", "ok": False, "skip": False}
        listing = False
        for n in range(start + 1, end):
            line = self.lines[n].rstrip("\r")
            m = _FIELD.match(line)
            if m:
                label, value = m.group(1), m.group(2).strip()
                listing = label == EXCEPT
                if label in s["at"]:
                    continue
                s["at"][label] = n
                if label == POS:
                    s["uri"] = _uri_of_text(value)
                elif label == TEMPLATE:
                    s["template"] = _uri_of_text(value)
                elif label != EXCEPT:
                    s[{PUT: "put", NAME: "name", SOURCE: "source"}[label]] = value
                elif value and _uri_of_text(value):  # 「例外：」後面直接寫一份
                    s["items"].append((n, _uri_of_text(self._path(value))))
                continue
            m = _ITEM.match(line)
            if m and (listing or title == SKIP_TITLE):
                uri = _uri_of_text(self._path(m.group(1)) if listing else m.group(1))  # 「不用定」後面不寫日期，夾名本身可能有（2026-12-31）
                if uri:
                    s["items"].append((n, uri))
        s["skip"] = title == SKIP_TITLE and POS not in s["at"]
        return s

    @staticmethod
    def _path(text):
        return split_except(text)[0]

    def text(self):
        return self.bom + "\n".join(self.lines)

    def _line(self, text):
        return text + ("\r" if self.nl == "\r\n" else "")

    def reparse(self):
        return Page(self.text())

    def at(self, uri):
        """位置是 uri 的那一段（壞的也算，set 可以把它補好）。"""
        hits = [s for s in self.sections if not s["skip"] and s["uri"] and key(s["uri"]) == key(uri)]
        return next((s for s in hits if s["ok"]), hits[0] if hits else None)

    # 改：每個動作做完回新的 Page（行號會變）

    def _hold(self, s):
        """s 這一段碰到還沒選的合併記號：不寫（寫進其中一邊，選另一邊就不見了）。"""
        for a, b, *_sides in _blocks(self.lines):
            if a < s["end"] and s["start"] < b:
                raise Held(f"第 {a + 1} 行兩台改得不一樣，先選一邊：kb folders rule pick {a + 1} 1 或 2")

    def pick(self, line, side):
        """第 line 行開始的那組記號，side 1 留上面、2 留下面。"""
        for a, b, ours, theirs, _base in _blocks(self.lines):
            if a + 1 == line:
                self.lines[a:b] = ours if side == 1 else theirs
                return self.reparse()
        raise Refused(f"第 {line} 行沒有要選的；重跑 kb cards todo --json 看 both")

    def set_field(self, s, label, value):
        self._hold(s)
        n = s["at"].get(label)
        if value == "":
            if n is not None:
                del self.lines[n]
        elif n is not None:
            self.lines[n] = self._line(f"{label}：{value}")
        else:
            before = [s["at"][x] for x in ORDER[:ORDER.index(label)] if x in s["at"]]
            self.lines.insert(max(before, default=s["start"]) + 1, self._line(f"{label}：{value}"))
        return self.reparse()

    def add_rule(self, title, fields):
        block = [self._line(x) for x in [f"## {title}"] + [f"{k_}：{v}" for k_, v in fields if v] + [""]]
        skip = next((s for s in self.sections if s["skip"]), None)
        if skip:
            self._hold(skip)
            return self._insert(skip["start"], block)
        return self._append(block)

    def _insert(self, n, block):
        if n and self.lines[n - 1].strip():
            block = [self._line("")] + block
        self.lines[n:n] = block
        return self.reparse()

    def _append(self, block):
        if self.lines[-1] != "":  # 最後一行沒有換行
            self.lines[-1] = self._line(self.lines[-1])
            self.lines.append("")
        if len(self.lines) > 1 and self.lines[-2].strip():
            self.lines.insert(-1, self._line(""))
        self.lines[-1:-1] = block[:-1]
        return self.reparse()

    def remove(self, s):
        self._hold(s)
        return self._cut(set(range(s["start"], s["end"])))

    def _cut(self, drop):
        """拿掉這幾行；合併記號留著（不然剩下的不成對，合不起來），兩邊都拿空了才一起拿。"""
        inside = set()
        for a, b, *_sides in _blocks(self.lines):
            if all(n in drop or not self.lines[n].strip() or _MARK.match(self.lines[n].rstrip("\r")) for n in range(a, b)):
                inside.update(range(a, b))
        drop = drop | inside
        drop = {n for n in drop if n in inside or not _MARK.match(self.lines[n].rstrip("\r"))}
        if drop:
            self.lines = [x for n, x in enumerate(self.lines) if n not in drop]
            if not self.lines or self.lines[-1] != "":
                self.lines.append("")
        return self.reparse()

    def add_item(self, s, text):
        """例外（或「不用定」）底下加一行。"""
        self._hold(s)
        if not s["skip"] and EXCEPT not in s["at"]:
            n = max(s["at"].values(), default=s["start"]) + 1
            self.lines.insert(n, self._line(f"{EXCEPT}："))
        else:
            n = max([i for i, _u in s["items"]] + [s["start"] if s["skip"] else s["at"][EXCEPT]])
        self.lines.insert(n + 1, self._line(f"- {text}"))
        return self.reparse()

    def add_skip(self, uri):
        s = next((x for x in self.sections if x["skip"]), None)
        if s is None:
            page = self._append([self._line(f"## {SKIP_TITLE}"), self._line(f"- {text_of(uri)}"), ""])
            return page
        if s["end"] == len(self.lines) and self.lines[-1] != "":
            self.lines[-1] = self._line(self.lines[-1])
            self.lines.append("")
        return self.add_item(s, text_of(uri))

    def drop_skip(self, uri):
        k = key(uri)
        drop = {n for s in self.sections if s["skip"] for n, u in s["items"] if key(u) == k}
        return self._cut(drop) if drop else self.reparse()

    def purge(self, inside):
        """inside(uri) 為真的全拿掉（不讀的夾清殘留）：那夾與子夾的規矩整段、別處指到它的每一行；其他一字不動。"""
        drop = set()
        for s in self.sections:
            if not s["skip"] and s["uri"] and inside(s["uri"]):
                drop.update(range(s["start"], s["end"]))
        for n, line in enumerate(self.lines):
            text = line.rstrip("\r")
            m, item = _FIELD.match(text), _ITEM.match(text)
            written = m.group(2).strip() if m and m.group(1) in (POS, TEMPLATE, EXCEPT) else item.group(1) if item else ""
            if n in drop or not any(u and inside(u) for u in (_uri_of_text(written), _uri_of_text(self._path(written)))):
                continue
            if m and m.group(1) == EXCEPT:  # 底下可能還列著別份，標題留著
                self.lines[n] = self._line(f"{EXCEPT}：")
            else:
                drop.add(n)
        return self._cut(drop)

    def mentions(self, name):
        """自己打的字（放什麼、檔名、來源、說明、例外的原因）裡有幾行提到 name；位置與路徑不算。"""
        n, paths = 0, {at for s in self.sections for at, _u in s["items"]}
        for at, line in enumerate(self.lines):
            m, item = _FIELD.match(line), _ITEM.match(line.rstrip("\r"))
            if _HEADING.match(line) or (m and m.group(1) in (POS, TEMPLATE)):
                continue
            if item and at in paths:
                line = split_except(item.group(1))[2] or ""
            n += name.casefold() in line.casefold()
        return n

    def rewrite(self, move):
        """位置、範本、例外、不用定的每個位置經 move(uri) 換（回 None 是不變）；段名本來就是夾名的跟著換。"""
        def swap(n, uri, new):
            line, old = self.lines[n], text_of(uri)
            self.lines[n] = line.replace(old, text_of(new), 1) if old in line else line.replace(old.replace("/", "\\"), text_of(new), 1)
        for s in self.sections:
            for n, uri in s["items"]:
                new = move(uri)
                if new:
                    swap(n, uri, new)
            for label, uri in ((TEMPLATE, s["template"]), (POS, s["uri"])):
                new = move(uri) if uri else None
                if new:
                    swap(s["at"][label], uri, new)
                    if label == POS and s["title"] == last_name(uri):
                        self.lines[s["start"]] = self.lines[s["start"]].replace(s["title"], last_name(new), 1)
        return self.reparse()


def page_path(vault):
    return Path(vault) / PAGE_POSIX


def _read_bytes(vault):
    try:
        return page_path(vault).read_bytes()
    except FileNotFoundError:
        return None


def _decode(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise PageUnreadable(f"編碼不是 UTF-8：{e}") from e


def read(vault):
    """頁的 Page；沒有這一頁回空的。讀不到丟 OSError 或 PageUnreadable。"""
    raw = _read_bytes(vault)
    return Page(_decode(raw) if raw is not None else "")


class Rules:
    """頁上有效的規矩，查得快（cards todo 每份檔問一次）。"""

    def __init__(self, page):
        self.page = page
        self.list = [{"uri": s["uri"], "folder": text_of(s["uri"]), "title": s["title"], "put": s["put"], "name": s["name"],
                      "template": s["template"], "source": s["source"], "except": [u for _n, u in s["items"]]}
                     for s in page.sections if s["ok"]]
        self.by_key = {key(r["uri"]): r for r in self.list}
        self.skips = {key(u) for u in page.skip}
        self.excepted = {key(u) for r in self.list for u in r["except"]}
        self.kept = {key(r["uri"]): {key(u) for u in r["except"]} for r in self.list}  # 例外只對那一條有效：搬去別的夾照那邊的對
        self.templates = {key(r["template"]) for r in self.list if r["template"]}

    def rule_for(self, uri):
        """管這個夾或檔的那一條：往上找最近的一筆，規矩和「不用定」一起比，不疊加。最近的是不用定、或都沒有，回 None。"""
        return self.by_key.get(self._nearest(uri))

    def skipped(self, uri):
        k = self._nearest(uri)
        return k is not None and k not in self.by_key

    def _nearest(self, uri):
        return next((k for k in _parents(key(uri)) if k in self.by_key or k in self.skips), None)


def rules_of(vault):
    return Rules(read(vault))


def load(vault):
    """{"rules": [...], "skip": [uri], "problems": [{"line","text"}]}：壞的那一段跳過、記進 problems。整頁讀不到丟例外。"""
    got = rules_of(vault)
    return {"rules": got.list, "skip": list(got.page.skip), "problems": got.page.problems}


def rule_for(vault, uri):
    return rules_of(vault).rule_for(uri)


# ---------- 兩台同時改、git 合併留下的記號（規格裁定 8） ----------

def _blocks(lines):
    """[(開始行, 結束行的下一行, 這台的幾行, 別台的幾行, 改之前的幾行)]；記號不成對的不算。改之前只有 diff3 寫法才有，沒有是 None。"""
    out, start, side, ours, theirs, base = [], None, None, [], [], None
    for n, line in enumerate(lines):
        m = _MARK.match(line.rstrip("\r"))
        c = m.group(1)[0] if m else ""
        if c == "<":
            start, side, ours, theirs, base = n, "<", [], [], None
        elif start is not None and c == "|" and side == "<":
            side, base = "|", []
        elif start is not None and c == "=" and side in ("<", "|"):
            side = "="
        elif start is not None and c == ">" and side == "=":
            out.append((start, n + 1, ours, theirs, base))
            start = None
        elif start is not None:
            {"<": ours, "=": theirs, "|": base}[side].append(line)
    return out


def _filled(lines):
    return [ln.rstrip() for ln in lines if ln.strip()]


def _join_items(ours, theirs, base):
    """兩邊都只是清單行：都留，一樣的留一行。同一個位置兩邊寫得不一樣、有一邊是拿掉舊的（base 有、只剩一邊有）回 None。"""
    a, b = _filled(ours), _filled(theirs)
    if not a or not b or not all(_ITEM.match(x) for x in a + b):
        return None
    where = {}
    for x in a + b:
        text = _ITEM.match(x).group(1)
        uri = _uri_of_text(split_except(text)[0])
        if where.setdefault(key(uri) if uri else text, x) != x:
            return None
    if base is not None and set(_filled(base)) & (set(a) ^ set(b)):
        return None
    return [x for x in ours if x.strip()] + [x for x in theirs if x.strip() and x.rstrip() not in a]


def _key_of(section):
    return ("skip",) if section["skip"] else section["uri"] and key(section["uri"])


def _join_sections(ours, theirs, base):
    """ours、theirs 是同一段範圍兩邊各自的樣子（從標題到下一個標題）：兩邊都多了自己的整段規矩、其他都一樣才合，
    別台多的接在後面；不是回 None。base 是改之前的樣子（不知道是 None）：只剩一邊有的是改之前就有的，就是另一邊改名或拿掉了，不合。"""
    sides = []
    for lines in (ours, theirs):
        page = Page("\n".join(lines))
        head = page.sections[0]["start"] if page.sections else len(lines)
        sides.append((_filled(lines[:head]), {_key_of(s): lines[s["start"]:s["end"]] for s in page.sections},
                      len(page.sections)))
    (pre_a, a, na), (pre_b, b, nb) = sides
    if pre_a != pre_b or None in a or None in b or len(a) != na or len(b) != nb:
        return None
    if any(_filled(a[k]) != _filled(b[k]) for k in a.keys() & b.keys()) or not a.keys() - b.keys() or not b.keys() - a.keys():
        return None
    if base is not None and {_key_of(s) for s in Page("\n".join(base)).sections} & (a.keys() ^ b.keys()):
        return None
    out = list(ours)
    cr = "\r" if any(x.endswith("\r") for x in ours) else ""  # 換行照這台的
    for k, lines in b.items():
        if k in a:
            continue
        while out and not out[-1].strip():
            out.pop()
        out += [cr] + [x.rstrip("\r") + cr for x in lines]
    while out and not out[-1].strip():
        out.pop()
    return out


def marked(text):
    return any(_MARK.match(x.rstrip("\r")) for x in text.split("\n"))


def join(text, base=None):
    """把能兩邊都留的記號拿掉；改到同一行的、一邊拿掉或改名的不動（Page.problems 會講）。
    base 是合併前兩台共同的那一版（整頁；git 還在合併時才有）；不知道就看記號裡有沒有，再沒有就當兩邊都是新加的。
    知道 base 而合不了的，在記號上寫 HELD：之後 base 不見了（合併已經 commit）也不再試。"""
    lines, at = text.split("\n"), 0
    whole = None if base is None else base.replace("\r\n", "\n").split("\n")
    while True:
        block = next((b for b in _blocks(lines) if b[0] >= at), None)
        if block is None:
            return "\n".join(lines)
        start, end, ours, theirs, was = block
        if lines[start].rstrip("\r") == HELD:
            at = end
            continue
        items = _join_items(ours, theirs, was if whole is None else whole)
        if items is not None:
            lines[start:end] = items
            at = start
            continue

        def edge(n):  # 標題、別組記號都是邊界
            return _HEADING.match(lines[n]) or re.match(r"^#[ \t]", lines[n]) or _MARK.match(lines[n].rstrip("\r"))
        top = next((n for n in range(start - 1, -1, -1) if edge(n)), 0)
        low = next((n for n in range(end, len(lines)) if edge(n)), len(lines))
        if top < start and _MARK.match(lines[top].rstrip("\r")):
            top += 1
        pre, post = lines[top:start], lines[end:low]
        cut = low < len(lines) and _MARK.match(lines[low].rstrip("\r"))  # 同一段底下還有另一組記號：看不到整段，不合
        got = None if cut else _join_sections(
            pre + ours + post, pre + theirs + post, whole if whole is not None else None if was is None else pre + was + post)
        if got is None:
            if whole is not None:
                lines[start] = HELD + ("\r" if lines[start].endswith("\r") else "")
            at = end
            continue
        tail = post[len(post) - next((i for i, x in enumerate(reversed(post)) if x.strip()), len(post)):]  # 段尾原本的空行照留
        lines[top:low] = got + tail
        at = top + len(got)


def _base(vault):
    """git 還在合併時，這一頁合併前共同的那一版（兩台各自新建的是空的）；不在合併、沒有 git 回 None（不知道）。讀不到丟 OSError。"""
    from kb._lib import git
    stages = git.unmerged_stages(vault).get(PAGE_POSIX)
    if not stages:
        return None
    base = git.show_stage(vault, PAGE_POSIX, 1) if 1 in stages else ""
    if base is None:
        raise OSError("git 讀不到合併前的那一版")
    return base


def _joined(vault, text):
    """text 合過的樣子；沒有記號、讀不到合併前的樣子就照原樣。"""
    if not marked(text):
        return text
    try:
        return join(text, _base(vault))
    except OSError:
        return text


def join_conflict(vault, turn_id):
    """同步收拾衝突時叫（refresh.resolve_conflicts）：這一頁能合的合、不能合的記號留著。讀不到合併前的樣子丟 OSError，下次再試。"""
    base = _base(vault)
    _apply(vault, turn_id, lambda page: Page(join(page.text(), base)))


def _both(page):
    """要她選一邊的：[{"line","near","ours","theirs"}]；near 是記號上面那一段的名字（改到的可能是它，也可能是下一段）。"""
    return [{"line": a + 1, "near": next((s["title"] for s in reversed(page.sections) if s["start"] < a), None),
             "ours": _filled(ours), "theirs": _filled(theirs)} for a, _b, ours, theirs, _was in _blocks(page.lines)]


def pick(vault, line, side, turn_id):
    return _apply(vault, turn_id, lambda page: page.pick(line, side))


# ---------- 寫頁 ----------

def _apply(vault, turn_id, change, undo=None):
    """change(page) 回改好的 Page；內容沒變不寫。回有沒有寫。"""
    from kb._lib import turn
    lock = machine.at(vault, LOCK_POSIX)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with kio.FileLock(lock):
        for _ in range(WRITE_TRIES):
            raw = _read_bytes(vault)
            before = _decode(raw) if raw is not None else HEAD
            after = change(Page(_joined(vault, before))).text()  # 先合再改：改到一半的記號合不起來
            if after == before:
                return False
            if _read_bytes(vault) != raw:
                continue  # 讀進來之後她或同步程式改過：重讀再套一次
            if undo is not None:
                undo.file(PAGE_POSIX)
            turn.backup(vault, PAGE_POSIX, turn_id)
            page_path(vault).parent.mkdir(parents=True, exist_ok=True)
            kio.write_text_atomic(page_path(vault), after)
            return True
    raise TimeoutError("這一頁一直有別人在改")


def check_value(label, text):
    """寫進頁裡的一句：去頭尾空白；換行、密碼、太長的不收（不自己截短）。"""
    from kb._lib import profile
    text = str(text).strip()
    if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in text):
        raise Refused(f"「{label}」不能換行，請寫成一句")
    if len(text) > VALUE_MAX:
        raise Refused(f"「{label}」太長了（{len(text)} 字），最多 {VALUE_MAX} 字")
    if profile.preference_problem(text) == profile.PREFERENCE_SECRET:
        raise Refused(f"「{label}」裡看起來有密碼，不能寫進資料夾規矩")
    return text


def _title(page, uri):
    names = {s["title"].casefold() for s in page.sections} | {SKIP_TITLE.casefold()}
    parts = text_of(uri).split("/")
    for n in range(1, len(parts) + 1):
        title = "／".join(parts[-n:])
        if title.casefold() not in names:
            return title
    return parts[-1] if parts[-1] != SKIP_TITLE else f"「{SKIP_TITLE}」"


def set_rule(vault, uri, turn_id, put=None, name=None, template=None, source=None):
    """新增或改；None 是不動，name、template 給 "" 是拿掉那行。template 是 uri。回有沒有改到頁。"""
    fields = {PUT: check_value(PUT, put) if put is not None else None,
              NAME: check_value(NAME, name) if name is not None else None,
              TEMPLATE: text_of(template) if template is not None else None,
              SOURCE: check_value(SOURCE, source) if source is not None else None}
    if fields[PUT] == "":
        raise Refused("「放什麼」不能是空的；不要這條規矩請用 kb folders rule remove")
    if fields[SOURCE] and not re.match(r"\d{4}-\d{2}-\d{2}", fields[SOURCE]):
        fields[SOURCE] = f"{date.today().isoformat()} {fields[SOURCE]}"

    def change(page):
        s = page.at(uri)
        if fields[PUT] is None and (s is None or not s["put"]):
            raise Refused("這個夾還沒有規矩，第一次要說放什麼（--put）")
        if s is None:
            rows = dict(fields, **{POS: text_of(uri), SOURCE: fields[SOURCE] or f"{date.today().isoformat()} 你說的"})
            page = page.add_rule(_title(page, uri), [(k_, rows[k_]) for k_ in ORDER])
        else:
            for label in ORDER[1:]:
                if fields[label] is not None:
                    page = page.set_field(page.at(uri), label, fields[label])
        return page.drop_skip(uri)
    return _apply(vault, turn_id, change)


def remove_rule(vault, uri, turn_id):
    def change(page):
        s = page.at(uri)
        if s is None:
            raise Refused(f"「{last_name(uri)}」沒有規矩")
        return page.remove(s)
    return _apply(vault, turn_id, change)


def add_except(vault, uri, files, turn_id, why=""):
    """files 是 uri 這個夾裡的檔的 uri；記在管那份檔的那一條底下。"""
    why = check_value("原因", why)
    tail = f"（{date.today().isoformat()}{'，' + why if why else ''}）"

    def change(page):
        rules = Rules(page)
        ruled = [f for f in files if rules.rule_for(f)]  # 同一份另有副本在不用定的子夾：那一份本來就不提醒，不用記
        if files and not ruled:
            raise Refused(f"「{last_name(files[0])}」在說過不用定的子夾裡，本來就不會提醒" if rules.rule_for(uri) else f"「{last_name(uri)}」沒有規矩")
        for f in ruled:
            rules = Rules(page)
            r = rules.rule_for(f)
            if key(f) not in rules.kept[key(r["uri"])]:
                if split_except(text_of(f) + tail)[0] != text_of(f):
                    raise Refused("原因裡的括號會跟檔名混在一起，請換個寫法")
                page = page.add_item(page.at(r["uri"]), text_of(f) + tail)
        return page
    return _apply(vault, turn_id, change)


def skip(vault, uri, turn_id):
    def change(page):
        if page.at(uri) is not None:
            raise Refused(f"「{last_name(uri)}」已經有規矩了；不要的話用 kb folders rule remove")
        return page if key(uri) in Rules(page).skips else page.add_skip(uri)
    return _apply(vault, turn_id, change)


# ---------- 這台的紀錄 ----------

def _state(vault):
    try:
        got = kio.read_json(machine.at(vault, STATE_POSIX))
    except (OSError, ValueError):
        got = None
    got = got if isinstance(got, dict) else {}
    return {k_: got[k_] if isinstance(got.get(k_), dict) else {} for k_ in ("checked", "seen", "stay")}


def _save_state(vault, change):
    p = machine.at(vault, STATE_POSIX)
    p.parent.mkdir(parents=True, exist_ok=True)
    with kio.FileLock(p):
        state = _state(vault)
        change(state)
        kio.write_json_atomic(p, state)


def _digest(rule, uris, fp):
    body = [key(rule["uri"]), rule["put"], rule["name"], key(rule["template"] or "")] + sorted(key(u) for u in uris) + [str(fp)]
    return hashlib.sha1("\n".join(body).encode("utf-8")).hexdigest()[:16]


def ask_to_move(vault, uri, template):
    """範本在別的夾：這台還沒為這一份問過要不要搬就記下來、回 True（她說不用搬，換了範本才再問）。"""
    k = key(uri)
    if _state(vault)["stay"].get(k) == key(template):
        return False
    _save_state(vault, lambda s: s["stay"].update({k: key(template)}))
    return True


# ---------- 對哪幾份、看哪個夾、找不到的夾 ----------

def _uris(entry):
    return [loc["uri"] for loc in entry.get("locations") or [] if inventory.is_file_uri(loc.get("uri") or "")]


def _governed(rules, entry):
    """{規矩的鍵: (規矩, 這份在它底下的位置)}；例外、範本、說明檔自己不算。"""
    out = {}
    for u in _uris(entry):
        k = key(u)
        if k in rules.templates or is_readme(last_name(u)):
            continue
        r = rules.rule_for(u)
        if r is not None and k not in rules.kept[key(r["uri"])]:
            out.setdefault(key(r["uri"]), (r, []))[1].append(u)
    return out


def _current(vault, entry, group):
    """這份現行的卡；沒有卡、檔改過還沒重做、標了要重做回 None。"""
    from kb._lib import cards
    return next((c for c in group or [] if cards.card_state(vault, entry, c) is None), None)


def _check(vault, sources, rules, entries, groups, broken):
    from kb._lib import batches, cards
    if not rules.list:
        return [], 0
    limit = config.get(vault, "folder_rule_check_max")
    quiet = config.get(vault, "auto_ingest_quiet_minutes") if batches.unattended() else 0
    done = _state(vault)["checked"]
    todo = []
    for e in entries:
        fid = e.get("id")
        if e.get("status") != "active" or fid not in groups or fid in broken or e.get("archived"):
            continue
        for rk, (rule, uris) in _governed(rules, e).items():
            if (done.get(fid) or {}).get(rk) == _digest(rule, uris, cards.current_fp(e)):
                continue
            card = _current(vault, e, groups[fid])
            if card is None or (quiet > 0 and cards._still_writing(vault, sources, e, quiet)):
                continue
            todo.append((rk, uris[0], {"id": fid, "title": cards._title(card), "uri": uris[0], "card": card["path"]}))
    order = {key(r["uri"]): n for n, r in enumerate(rules.list)}
    todo.sort(key=lambda t: (order[t[0]], t[1]))
    out = {}
    for rk, _u, row in todo[:limit]:
        r = rules.by_key[rk]
        out.setdefault(rk, {"folder": r["folder"], "put": r["put"], "name": r["name"], "template": r["template"],
                            "files": []})["files"].append(row)
    return list(out.values()), max(0, len(todo) - limit)


def _direct(vault, sources, entries, groups):
    """{夾的鍵: {"uri","cards": [(編號, 卡型, 副檔名, 卡)],"readme"}}：直接放在這層的檔（說明檔不算進 cards）。"""
    from kb._lib import cards
    out, ours = {}, {}
    for e in entries:
        if e.get("status") != "active" or e.get("archived"):
            continue
        group = groups.get(e.get("id"))
        for u in _uris(e):
            folder, _s, name = u.rpartition("/")
            if key(folder) == key(SCHEME + inventory.KNOWLEDGE) or inventory.split_uri(u)[0].casefold() == inventory.HOLD.casefold():
                continue  # 知識庫根、暫存區不是客戶放檔的夾
            if len(folder) <= len(SCHEME):
                continue
            if inventory.split_uri(u)[0].casefold() == inventory.KNOWLEDGE.casefold():  # 型別夾根這類不做卡的地方不算（同一夾問一次）
                if ours.setdefault(key(folder), cards.not_for_card(vault, sources, {"locations": [{"uri": u}]})):
                    continue
            d = out.setdefault(key(folder), {"uri": folder, "cards": [], "ids": set(), "readme": None})
            d["ids"].add(e["id"])
            if is_readme(name):
                d["readme"] = d["readme"] or u
            elif group:
                kind = group[0]["front"].get("卡型")  # 她手改成空的、寫成清單的不是字串
                d["cards"].append((e["id"], kind if isinstance(kind, str) else "", os.path.splitext(name)[1].casefold(), group[0]))
    return out


def count(vault, uri):
    """直接放在這個夾、有卡的份數（seen 記的是這個數）。"""
    from kb._lib import cards
    from kb._lib import sources as sources_lib
    direct = _direct(vault, sources_lib.load(vault), inventory.load(vault)["entries"], cards._scan_groups(vault)[0])
    return len((direct.get(key(uri)) or {"cards": []})["cards"])


def _look(vault, sources, rules, entries, groups, moved, items):
    """這一輪有檔進來的夾（卡是昨天以後做的、檔是昨天以後第一次看到的、或剛搬來的），挑一個看有沒有規矩。"""
    least, share, again = (config.get(vault, k_) for k_ in ("folder_rule_min_files", "folder_rule_same_share", "folder_rule_look_again"))
    since = (date.today() - timedelta(days=1)).isoformat()
    fresh = {e["id"] for e in entries if str(e.get("first_seen") or "") >= since} | set(moved) | {
        fid for fid, g in groups.items() if any(str(c["front"].get("製卡日期") or "") >= since for c in g)}
    seen = _state(vault)["seen"]
    asked = {key(i["key"][len(ASK_KEY):]) for i in items if i.get("status") == "open" and str(i.get("key") or "").startswith(ASK_KEY)}
    best = None
    for k, d in _direct(vault, sources, entries, groups).items():
        if k in asked or not (d["ids"] & fresh) or rules.rule_for(d["uri"]) or rules.skipped(d["uri"]):
            continue
        n = len(d["cards"])
        if k in seen and n < int(seen[k]) + again:
            continue
        kinds = {}
        for row in d["cards"]:
            kinds.setdefault(row[1:3], []).append(row)
        (kind, ext), same = max(kinds.items(), key=lambda kv: len(kv[1]), default=((None, ""), []))
        alike = n >= least and kind and len(same) >= n * share
        if not alike and not d["readme"]:
            continue
        rank = (bool(alike and d["readme"]), n)
        if (best is None or rank > best[0]) and _is_dir(vault, sources, d["uri"]):  # 這台現在打不開的夾提不了議，不佔位子
            why = [f"{n} 份裡有 {len(same)} 份都是「{kind}」（{ext or '沒有副檔名'}）"] if alike else []
            if d["readme"]:
                why.append(f"夾裡有說明檔「{last_name(d['readme'])}」")
            rows = same if alike else d["cards"]
            best = (rank, {"folder": text_of(d["uri"]), "n": n, "why": "；".join(why), "readme": d["readme"],
                           "samples": [r[3]["path"] for r in rows[:SAMPLES]]})
    if best is None:
        return None
    known = known_template(vault, SCHEME + best[1]["folder"], entries)
    return dict(best[1], **({"template": known} if known else {}))


def known_template(vault, uri, entries=None):
    """設定檔第七節（做文件用的範本）已經有一份放在這個夾裡：回它的 uri，定規矩時直接拿來提議。沒有回 None。"""
    from kb._lib import profile
    try:
        ids = {t.get("card") for t in (profile.load(vault) or {}).get("templates") or []}
    except ValueError:
        return None
    if not ids:
        return None
    entries = inventory.load(vault)["entries"] if entries is None else entries
    k = key(uri)
    return next((u for e in entries if e.get("id") in ids and e.get("status") == "active" for u in _uris(e)
                 if key(u).startswith(k + "/")), None)


def _reachable(vault, sources, uri):
    """這個位置的來源這台接得上嗎（知識庫自己的永遠是）；沒登記的來源當接不上。"""
    root = inventory.path_of(vault, sources, SCHEME + inventory.split_uri(uri)[0])
    return root is not None and os.path.isdir(paths.reach(root))


def _is_dir(vault, sources, uri):
    p = inventory.path_of(vault, sources, uri)
    return p is not None and os.path.isdir(paths.reach(p))


def _excluded(sources, uri):
    """在不讀的夾裡嗎（照登記表的寫法比，夾不在了也認得）。"""
    return any(_inside(key(uri), key(f"{SCHEME}{src['alias']}/{ex['spec']}")) for src in sources.exclude_owners() for ex in src["excludes"])


def _missing(vault, sources, rules):
    return [r for r in rules.list if not _excluded(sources, r["uri"]) and _reachable(vault, sources, r["uri"]) and not _is_dir(vault, sources, r["uri"])]


def lost(vault, sources, rules, entries, pairs=()):
    """規矩的位置找不到、sync 也認不出搬去哪的：[{"folder","maybe"}]。"""
    gone = _missing(vault, sources, rules)
    if not gone:
        return []
    moves = _folder_moves(vault, sources, rules, entries, pairs, gone)
    names = {}
    for e in entries:
        if e.get("status") != "active":
            continue
        for u in _uris(e):
            parts = text_of(u).split("/")
            for n in range(2, len(parts)):
                names.setdefault(parts[n - 1].casefold(), {}).setdefault(key(SCHEME + "/".join(parts[:n])), "/".join(parts[:n]))
    out = []
    for r in gone:
        if key(r["uri"]) in moves:
            continue
        same = sorted(v for k, v in names.get(last_name(r["uri"]).casefold(), {}).items()
                      if k not in rules.by_key and _is_dir(vault, sources, SCHEME + v))
        out.append({"folder": r["folder"], "maybe": same[0] if same else None})
    return out


def moved_pairs(moved, groups, entries):
    """cards 分桶的 moved（卡上記的原檔跟清冊不一樣）→ [(舊 uri, 新 uri)]；一份檔好幾個位置的照檔名配。"""
    by_id = {e.get("id"): e for e in entries}
    out = []
    for item in moved:
        card = next((c for c in groups.get(item["id"]) or [] if c["path"] == item["from"]), None)
        front = (card or {"front": {}})["front"].get("原檔")
        now = _uris(by_id.get(item["id"]) or {})
        was = [u for u in front if isinstance(u, str)] if isinstance(front, list) else []
        old = [u for u in was if key(u) not in {key(x) for x in now}]
        new = [u for u in now if key(u) not in {key(x) for x in was}]
        if len(old) == 1 and len(new) == 1:
            out.append((old[0], new[0]))
        else:
            for u in old:
                hit = [x for x in new if last_name(x).casefold() == last_name(u).casefold()]
                if len(hit) == 1:
                    out.append((u, hit[0]))
    return out


def _folder_moves(vault, sources, rules, entries, pairs, gone):
    """{不見的規矩夾的鍵: 新的夾 uri}：同 cards.group_moves 的認法（底下至少兩份、全部搬到同一個新夾、相對位置不變），
    但清冊已經換成新位置，拿卡上記的舊位置比；舊夾真的不在、新夾在、新夾還沒有自己的規矩才算。"""
    out = {}
    if not pairs:
        return out
    still = [key(u) for e in entries if e.get("status") == "active" for u in _uris(e)]
    for r in gone:
        base = key(r["uri"])
        under = [(a, b) for a, b in pairs if key(a).startswith(base + "/")]
        if len(under) < 2 or any(k.startswith(base + "/") for k in still):
            continue
        heads = set()
        for a, b in under:
            rest = a[len(r["uri"]):]
            heads.add(b[:-len(rest)] if key(b).endswith(key(rest)) else None)
        if len({key(h) if h else None for h in heads}) == 1:
            new = heads.pop()
            if new and key(new) not in rules.by_key and _is_dir(vault, sources, new):
                out[base] = new
    return out


def todo(vault, sources, out, groups, entries):
    """cards todo 要多給的鍵：folder_rules（沒有東西要做就沒有）、folder_rule_gone（sync 會收掉的待處理編號，沒有就沒有）、
    folder_rule_join（規矩頁有兩台合併的記號、sync 會合）。
    不是整理台、頁與待處理讀不到都不擋整理。"""
    from kb._lib import ledger, pending
    if config.not_ingest_machine(vault):
        return {}
    try:
        rules = rules_of(vault)
    except (OSError, PageUnreadable) as e:
        ledger.log_error(vault, f"資料夾規矩讀不到：{type(e).__name__}: {e}", source="folder_rules")
        return {"folder_rules": {"check": [], "more": 0, "look": None, "lost": [], "error": f"{PAGE_POSIX} 讀不到，這次沒有照規矩對"}}
    try:
        items = pending.load(vault)["items"]
    except (OSError, ValueError):
        items = []
    broken = {b.get("id") for b in out["broken"]}
    check, more = _check(vault, sources, rules, entries, groups, broken)
    look = _look(vault, sources, rules, entries, groups, [m["id"] for m in out["moved"]], items)
    gone = lost(vault, sources, rules, entries, moved_pairs(out["moved"], groups, entries))
    got = {}
    both, text = [], rules.page.text()
    if marked(text):
        left = _joined(vault, text)
        if left != text:
            got["folder_rule_join"] = 1  # cards sync 收尾會合
        both = _both(Page(left)) if left == text else []  # 先合完，行號才對得上
    if check or look or gone or both:
        got["folder_rules"] = dict({"check": check, "more": more, "look": look, "lost": gone}, **({"both": both} if both else {}))
    nowhere = {key(r["uri"]) for r in _homeless(vault, sources, items)}
    drop = [i["id"] for i in items if _tidied(i, rules, entries, gone=nowhere) is not None]
    if drop:
        got["folder_rule_gone"] = drop
    return got


# ---------- 待處理 ----------

def _arg(value):
    from kb._lib import plan
    return plan.quote(value)


def _do(command, uri, *rest):
    """kb folders rule 的一行；參數給不出引號回 None（plan._result 會改給 note）。"""
    from kb._lib import plan
    try:
        return " ".join(["kb folders rule", command, plan.path_arg(text_of(uri))] + [_arg(x) for x in rest])
    except (ValueError, TypeError):
        return None


def _bad_text(uri, files):
    shown = "；".join(f"「{f['name']}」，{f['why']}" for f in files[:SHOWN])
    more = f"；等 {len(files)} 份" if len(files) > SHOWN else ""
    return f"「{last_name(uri)}」有 {len(files)} 份看起來不該放這裡：{shown}{more}。要搬走，還是留著？"


def _fill_bad(item, uri, files):
    """放錯那件：句子、答案、指紋照 files 重算。"""
    item.update(key=BAD_KEY + uri, check=CHECK, file_ids=[f["id"] for f in files], text=_bad_text(uri, files),
                fp=hashlib.sha1("\n".join(sorted(f"{f['id']} {f['fp']}" for f in files)).encode("utf-8")).hexdigest()[:16])
    item["data"] = {"folder": text_of(uri), "files": files, "results": [
        {"label": "搬走", "note": "照使用者說的夾，一份一份跑 kb source-edit move <位置> --to <夾>（位置是 data.files 的 uri 去掉 file://）；沒說搬去哪，"
                                "有把握才建議一個夾，沒把握就問。搬完跑 kb cards sync"},
        {"label": "留著", "do": [_do("except", uri, *[f["id"] for f in files])]},
        {"label": "規矩不對", "note": f"照使用者說的改：kb folders rule set（夾是 {text_of(uri)}），再照新的規矩把這幾份對一次、跑 kb folders rule checked"}]}


def _fill_ask(item, uri, d):
    parts = [d["put"]] + ([f"檔名是「{d['name']}」"] if d.get("name") else []) + (
        [f"範本用「{last_name(d['template'])}」"] if d.get("template") else [])
    item.update(key=ASK_KEY + uri, check=CHECK, fp=None,
                text=f"「{last_name(uri)}」：{d['because']}，要定成這個資料夾的規矩嗎？好處：之後放錯檔或檔名不對，我會提醒你。"
                     f"我猜的規矩：{'，'.join(parts)}。")
    opts = ["--put", d["put"]] + (["--name", d["name"]] if d.get("name") else []) + (
        ["--template", text_of(d["template"])] if d.get("template") else [])
    item["data"] = dict(d, folder=text_of(uri), own_drop=True, results=[
        {"label": "好，定成規矩", "do": [_do("set", uri, *opts)]},
        {"label": "不用", "do": [_do("skip", uri)]},
        {"label": "我改一下", "note": f"照使用者改的跑 kb folders rule set（夾是 {text_of(uri)}）"}])


def _is_bad(item):
    return item.get("check") == CHECK and str(item.get("key") or "").startswith(BAD_KEY)


def _is_ask(item):
    return item.get("check") == CHECK and str(item.get("key") or "").startswith(ASK_KEY)


def _item_uri(item):
    return item["key"][len(BAD_KEY if _is_bad(item) else ASK_KEY):]


def _files(item):
    return [f for f in (item.get("data") or {}).get("files") or [] if isinstance(f, dict)]


def _homeless(vault, sources, items):
    """開著的提議裡，夾設成不讀的、在這台真的不見了的（來源沒接上的不算）：[{"uri"}]。"""
    uris = [_item_uri(i) for i in items if i.get("status") == "open" and _is_ask(i)]
    return [{"uri": u} for u in uris if _excluded(sources, u) or (_reachable(vault, sources, u) and not _is_dir(vault, sources, u))]


def _tidied(item, rules, entries, by_id=None, gone=()):
    """開著的這件現在該變成什麼：None 是不用動；放錯的回還成立的那幾份（空的就關）；提議回 [] 是關掉（已經定了、說不用、夾不見了；上一層定了或說不用也算）。gone 是 _homeless 的鍵。"""
    if item.get("status") != "open" or not (_is_bad(item) or _is_ask(item)):
        return None
    uri = _item_uri(item)
    if _is_ask(item):
        return [] if rules.rule_for(uri) or rules.skipped(uri) or key(uri) in gone else None
    by_id = by_id or {e.get("id"): e for e in entries}
    keep = []
    for f in _files(item):
        e = by_id.get(f.get("id"))
        if e is not None and e.get("status") == "active" and not e.get("archived") and key(uri) in _governed(rules, e):
            keep.append(f)
    return keep if len(keep) != len(_files(item)) else None


def _item_files(item):
    """這一件提到的檔（放錯的那幾份、提議的範本）的 uri。"""
    return [u for u in [f.get("uri") for f in _files(item)] + [(item.get("data") or {}).get("template")] if u]


def _tidy_items(vault, turn_id, rules, entries, move=None, gone=()):
    """放錯的檔搬走、刪掉、記成例外、規矩拿掉了：從那件拿掉，空了就關；move 給了就先把夾的位置換成新的。回動了幾件。
    拿掉的那幾份「對過」的記號一起拿掉：之後又放回來、規矩又定回來要再對一次。"""
    from kb._lib import pending
    if not machine.at(vault, pending.PENDING_POSIX).exists():
        return 0
    by_id = {e.get("id"): e for e in entries}
    dropped = []

    def change(items):
        n = 0
        dropped.clear()
        for i in items:
            if i.get("status") != "open" or not (_is_bad(i) or _is_ask(i)):
                continue
            new = move and (move(_item_uri(i)) or any(move(u) for u in _item_files(i)))  # 夾沒搬、裡面那份搬走或改名的也要跟
            if new:
                at = move(_item_uri(i)) or _item_uri(i)
                d = dict(i.get("data") or {}, template=move((i["data"] or {}).get("template") or "") or (i["data"] or {}).get("template"))
                files = [dict(f, uri=to, name=last_name(to)) for f in _files(i) for to in [move(f.get("uri") or "") or f.get("uri") or ""]]
                _fill_bad(i, at, files) if _is_bad(i) else _fill_ask(i, at, {k_: d.get(k_) for k_ in ("put", "name", "template", "because")})
            keep = _tidied(i, rules, entries, by_id, gone)
            if keep is None:
                n += bool(new)
                continue
            n += 1
            if _is_bad(i):
                left = {f.get("id") for f in keep}
                dropped.extend((f.get("id"), key(_item_uri(i))) for f in _files(i) if f.get("id") not in left)
            if keep:
                _fill_bad(i, _item_uri(i), keep)
            else:
                pending._close(i, "done", "不用再處理了" if _is_bad(i) else "定好了")
        return n
    done = pending._edit(vault, turn_id, change) or 0
    if dropped:
        _save_state(vault, lambda s: [(s["checked"].get(fid) or {}).pop(rk, None) for fid, rk in dropped])
    return done


def tidy(vault, turn_id):
    """頁改完之後待處理跟上；待處理寫不了只記下來，下次 cards sync 會補（規矩已經存好了）。"""
    from kb._lib import ledger
    try:
        return _tidy_items(vault, turn_id, rules_of(vault), inventory.load(vault)["entries"])
    except (OSError, ValueError) as e:
        ledger.log_error(vault, f"資料夾規矩存好了，待處理沒跟上：{type(e).__name__}: {e}", source="folder_rules")
        return 0


def unsettled(items):
    """按了不用管（或在頁上刪掉那行）、還沒寫進規矩頁的。"""
    return [dict(i) for i in items if i.get("status") == "dismissed" and i.get("check") == CHECK
            and (_is_bad(i) or _is_ask(i)) and not (i.get("data") or {}).get("settled")]


def settle(vault, rows, turn_id):
    """放錯的按不用管＝那幾份都留著；提議按不用管＝這個夾不用定。頁寫不了就留到下次寫待處理時再試。"""
    from kb._lib import ledger, pending
    done = set()
    try:
        by_id = {e.get("id"): e for e in inventory.load(vault)["entries"]}
    except (OSError, ValueError):
        by_id = {}
    for i in rows:
        uri = _item_uri(i)
        try:
            if _is_ask(i):
                skip(vault, uri, turn_id)
            else:
                inside = [[u for u in _uris(by_id.get(f.get("id")) or {}) if _inside(key(u), key(uri))] or [f["uri"]] for f in _files(i)]
                add_except(vault, uri, [u for us in inside for u in us], turn_id, KEPT)  # 照現在的位置記，不照開件那時的
        except Held:
            continue  # 那一段兩台改得不一樣、還沒選：選完下次寫待處理時再記
        except Refused:
            pass  # 規矩已經拿掉、或已經定了：沒有要記的
        except (OSError, ValueError) as e:
            ledger.log_error(vault, f"不用管沒寫進資料夾規矩：{type(e).__name__}: {e}", source="folder_rules")
            continue
        done.add(i["id"])

    def change(items):
        hits = [i for i in items if i.get("id") in done]
        for i in hits:
            i["data"] = dict(i.get("data") or {}, settled=True)
        return len(hits)
    if done:
        pending._edit(vault, turn_id, change)


def checked(vault, uri, ok, bad, turn_id):
    """AI 對完一個夾：ok 是編號、bad 是 {編號: 原因}。記下對過了；放錯的併進這個夾那一件，合的從那件拿掉。
    只記有回報的；檔在這中間又改過、搬走的不記（下一輪再列）。回 {"checked","bad","skipped"}。"""
    from kb._lib import cards, pending
    bad = {k_: check_value("原因", v) for k_, v in bad.items()}
    if any(not v for v in bad.values()):
        raise Refused("--bad 要寫原因，例如 --bad \"f-1234abcd：內容是異常紀錄\"")
    rules = rules_of(vault)
    rule = rules.rule_for(uri)
    if rule is None:
        raise Refused(f"「{last_name(uri)}」沒有規矩")
    rk = key(rule["uri"])
    entries = inventory.load(vault)["entries"]
    by_id = {e.get("id"): e for e in entries}
    unknown = [i for i in list(ok) + list(bad) if i not in by_id]
    if unknown:
        raise Refused(f"清冊沒有這個編號：{'、'.join(unknown)}")
    groups = cards._scan_groups(vault)[0]
    marks, skipped, rows = {}, [], []
    for fid in dict.fromkeys(list(ok) + list(bad)):
        e = by_id[fid]
        hit = _governed(rules, e).get(rk) if e.get("status") == "active" else None
        if hit is None or _current(vault, e, groups.get(fid)) is None:
            skipped.append(fid)
            continue
        marks[fid] = _digest(rule, hit[1], cards.current_fp(e))
        if fid in bad:
            rows.append({"id": fid, "name": last_name(hit[1][0]), "uri": hit[1][0], "why": bad[fid].rstrip("。"), "fp": cards.current_fp(e)})
    fine = {i for i in marks if i not in bad}
    if rows or any(i.get("status") == "open" and _is_bad(i) for i in _pending_items(vault)):
        def change(items):
            old = next((i for i in items if i.get("status") == "open" and _is_bad(i) and key(_item_uri(i)) == rk), None)
            files = [f for f in (_files(old) if old else []) if f.get("id") not in fine and f.get("id") not in {r["id"] for r in rows}] + rows
            if old is None:
                if not rows:
                    return False
                item = pending._new_item(items, "lint", [], "", None, turn_id)
                _fill_bad(item, rule["uri"], files)
                items.append(item)
                return True
            if not files:
                pending._close(old, "done", "改好了")
                return True
            if files == _files(old):
                return False
            if {r["id"] for r in rows} - {f.get("id") for f in _files(old)} and old.get("set_aside"):
                pending._back(old)  # 先放著的又多了新的一份：拿回前面
            _fill_bad(old, rule["uri"], files)
            return True
        pending._edit(vault, turn_id, change)

    def record(state):
        for fid, d in marks.items():
            state["checked"].setdefault(fid, {})[rk] = d
        for fid in [f for f in state["checked"] if f not in by_id]:
            del state["checked"][fid]
    if rows:  # 退回這一句，提醒會不見；記號也要一起退，下一輪才會再對
        from kb._lib import turn
        turn.backup(vault, STATE_POSIX, turn_id)
    _save_state(vault, record)  # 待處理先寫好才記對過：中間斷掉下一輪會再列
    return {"checked": len(marks), "bad": len(rows), "skipped": skipped}


def _pending_items(vault):
    from kb._lib import pending
    return pending.load(vault)["items"]


def suggest(vault, uri, put, because, turn_id, name="", template=None):
    """開一件提議，不寫規矩頁。回 (編號, 新開了嗎)；編號 None 是問過了、不再開。"""
    from kb._lib import pending
    d = {"put": check_value(PUT, put), "name": check_value(NAME, name or ""), "template": template or None,
         "because": check_value("為什麼", because).rstrip("。")}
    if not d["put"] or not d["because"]:
        raise Refused("提議要寫放什麼（--put）與為什麼（--because）")
    rules = rules_of(vault)
    if rules.rule_for(uri):
        raise Refused(f"「{last_name(uri)}」已經有規矩了")
    if rules.skipped(uri):
        raise Refused(f"「{last_name(uri)}」使用者說過不用定規矩")
    n = count(vault, uri)
    got = {}

    def change(items):
        old = [i for i in items if _is_ask(i) and key(_item_uri(i)) == key(uri)]
        opened = next((i for i in old if i.get("status") == "open"), None)
        if opened is not None:
            got.update(id=opened["id"], created=False)
            return False
        if any(pending._answered(i, True, None) and (i.get("status") == "dismissed") for i in old):
            got.update(id=None, created=False)
            return False
        item = pending._new_item(items, "lint", [], "", None, turn_id)
        _fill_ask(item, uri, d)
        items.append(item)
        got.update(id=item["id"], created=True)
        return True
    pending._edit(vault, turn_id, change)
    if got["created"]:  # 退回這一句，提議會不見；「看過了」也要一起退，才會再提
        from kb._lib import turn
        turn.backup(vault, STATE_POSIX, turn_id)
    mark_seen(vault, uri, n)
    return got["id"], got["created"]


def mark_seen(vault, uri, n=None):
    n = count(vault, uri) if n is None else n
    _save_state(vault, lambda s: s["seen"].update({key(uri): n}))
    return n


# ---------- 不讀的夾清殘留（kb folders purge，D-174） ----------

def purge_page(vault, inside, turn_id):
    if page_path(vault).is_file():
        _apply(vault, turn_id, lambda page: page.purge(inside))


def purge_state(state, ids, inside):
    """這台的紀錄（目前的與舊版共用，原地改）：那夾的鍵、那些檔、指到那夾的範本拿掉。回有沒有改到。"""
    before = json.dumps(state, sort_keys=True)
    parts = {k_: state[k_] for k_ in ("checked", "seen", "stay") if isinstance(state.get(k_), dict)}
    for part, rows in parts.items():
        for k, v in list(rows.items()):
            if part == "checked":
                rows[k] = {rk: d for rk, d in v.items() if not inside(rk)} if isinstance(v, dict) else {}
                if k in ids or not rows[k]:
                    del rows[k]
            elif inside(k) or (part == "stay" and inside(str(v))):
                del rows[k]
    return json.dumps(state, sort_keys=True) != before


def purge_state_now(vault, ids, inside):
    if machine.at(vault, STATE_POSIX).is_file():
        _save_state(vault, lambda s: purge_state(s, ids, inside))


def purge_items(items, ids, inside):
    """待處理（目前的與舊版共用，原地改）：那夾的提醒與提議整件拿掉；別的夾的提醒只拿掉那幾份，提議的範本指到那夾就拿掉範本。
    要在 purge.drop_pending 之前：那邊只認編號，會把別的夾的提醒整件丟掉。回動到幾件。"""
    n = 0
    for i in list(items):
        if not isinstance(i, dict) or not (_is_bad(i) or _is_ask(i)):
            continue
        uri, d = _item_uri(i), i.get("data") or {}
        if inside(uri):
            items.remove(i)
            n += 1
        elif _is_ask(i) and inside(str(d.get("template") or "")):
            _fill_ask(i, uri, {k_: d.get(k_) for k_ in ("put", "name", "because")} | {"template": None}
                      | ({"settled": True} if d.get("settled") else {}))
            n += 1
        elif _is_bad(i):
            keep = [f for f in _files(i) if f.get("id") not in ids and not inside(str(f.get("uri") or ""))]
            if len(keep) == len(_files(i)):
                continue
            n += 1
            if not keep:
                items.remove(i)
                continue
            _fill_bad(i, uri, keep)
            if d.get("settled"):
                i["data"]["settled"] = True
    return n


def scrub_item(item, scrub):
    """待處理裡人打的字（原因、提議的規矩）照 scrub 遮，句子與答案照遮過的重算。回有沒有改到。"""
    d = item.get("data") or {}
    if _is_bad(item):
        files = [dict(f, why=scrub(f.get("why"))) for f in _files(item)]
        if files == _files(item):
            return False
        _fill_bad(item, _item_uri(item), files)
    elif _is_ask(item):
        new = {k_: scrub(d.get(k_)) for k_ in ("put", "name", "because")}
        if all(new[k_] == d.get(k_) for k_ in new):
            return False
        _fill_ask(item, _item_uri(item), dict(new, template=d.get("template")))
    else:
        return False
    if d.get("settled"):
        item["data"]["settled"] = True
    return True


# ---------- 跟著搬 ----------

def _mover(moves):
    """moves: [(舊 uri, 新 uri)]，長的先比；回 uri → 新 uri 或 None。"""
    rows = sorted(((key(a), a, b) for a, b in moves), key=lambda m: -len(m[0]))

    def move(uri):
        k = key(uri)
        for ak, a, b in rows:
            if _inside(k, ak):
                return b + uri[len(a):]
        return None
    return move


def _rename(vault, moves, turn_id, undo):
    """頁上每個位置照 moves 換；這台的紀錄（看過、範本不搬）的夾也換。回有沒有改到頁。"""
    move = _mover(moves)
    done = _apply(vault, turn_id, lambda page: page.rewrite(move), undo)
    state = _state(vault)
    if any(move(k) for part in ("seen", "stay") for k in state[part]):
        if undo is not None:
            undo.file(STATE_POSIX)

        def change(s):
            for part in ("seen", "stay"):
                s[part] = {key(move(k) or k): v for k, v in s[part].items()}
        _save_state(vault, change)
    return done


def follow_move(vault, old_uri, new_uri, turn_id, undo=None):
    """kb source-edit 搬了一份檔或一個夾：規矩、例外、範本、不用定的位置跟著改。回 changed。"""
    if not old_uri or not new_uri:
        return []
    from kb._lib import ledger, pending
    try:
        if not page_path(vault).is_file() and not any(i.get("status") == "open" and i.get("check") == CHECK for i in _pending_items(vault)):
            return []
        done = _rename(vault, [(old_uri, new_uri)], turn_id, undo)
        if undo is not None:
            undo.file(pending.PENDING_POSIX)
            undo.file(pending.MD_POSIX)
        _tidy_items(vault, turn_id, rules_of(vault), inventory.load(vault)["entries"], _mover([(old_uri, new_uri)]))
    except (OSError, ValueError) as e:  # 規矩頁讀不到不擋她搬檔；下次 cards todo 會列成找不到
        ledger.log_error(vault, f"資料夾規矩沒跟著搬：{type(e).__name__}: {e}", source="folder_rules")
        return []
    return [{"path": PAGE_POSIX, "action": "modify"}] if done else []


def sync(vault, sources, turn_id, moved, groups, entries, undo=None):
    """cards sync 接著做：清冊認得出的整夾搬走、檔搬走改名，位置跟著改；待處理裡不成立的收掉。
    回 {"changed", "closed"（動了幾件待處理）}。讀不到只記下來，不擋 sync。"""
    from kb._lib import ledger, pending
    out = {"changed": [], "closed": 0}
    try:
        has_page = page_path(vault).is_file()
        if not has_page and not any(i.get("status") == "open" and i.get("check") == CHECK for i in _pending_items(vault)):
            return out
        if has_page and marked(_decode(_read_bytes(vault))) and _apply(vault, turn_id, lambda page: page, undo):  # _apply 會先合
            out["changed"].append({"path": PAGE_POSIX, "action": "modify"})
        rules = rules_of(vault)
        move = None
        nowhere = _homeless(vault, sources, _pending_items(vault))
        pairs = moved_pairs(moved, groups, entries) if moved else []
        if pairs:
            lost_ = _missing(vault, sources, rules) + nowhere
            olds = {key(r["uri"]): r["uri"] for r in lost_}
            folders = _folder_moves(vault, sources, rules, entries, pairs, lost_)
            nowhere = [r for r in nowhere if key(r["uri"]) not in folders]
            named = rules.excepted | rules.templates | {key(u) for i in _pending_items(vault) if i.get("status") == "open" and i.get("check") == CHECK
                                                        for u in _item_files(i)}
            moves = [(olds[k], new) for k, new in folders.items()] + [p for p in pairs if key(p[0]) in named]
            if moves:
                if _rename(vault, moves, turn_id, undo) and not out["changed"]:
                    out["changed"].append({"path": PAGE_POSIX, "action": "modify"})
                move, rules = _mover(moves), rules_of(vault)
        gone = {key(r["uri"]) for r in nowhere}
        if move or any(_tidied(i, rules, entries, gone=gone) is not None for i in _pending_items(vault)):
            if undo is not None:
                undo.file(pending.PENDING_POSIX)
                undo.file(pending.MD_POSIX)
            out["closed"] = _tidy_items(vault, turn_id, rules, entries, move, gone)
            if out["closed"]:
                out["changed"] += [{"path": pending.PENDING_POSIX, "action": "modify"}, {"path": pending.MD_POSIX, "action": "modify"}]
    except (OSError, ValueError) as e:
        ledger.log_error(vault, f"資料夾規矩沒對完：{type(e).__name__}: {e}", source="folder_rules")
    return out
