"""網頁首頁與看卡的 API（#74 第 3 份，D-355、D-266、D-268、D-252、D-340、D-328、D-324）：web.py 每個請求先問 route，
回 True 表示這裡處理了。只用標準函式庫。

叫 kb：[python, <plugin>/scripts/kb.py, (--via web), …]，工作目錄＝知識庫、PYTHONIOENCODING=utf-8、不開視窗、60 秒；
結束碼照外掛：0 成功（訊息用 stdout 第一行）、3 被拒（stdout 第一行原樣）、其他「沒做成：<stderr 第一行>」。
同時最多 KB_PARALLEL 個 kb 在跑（B-564）：滿了等 KB_WAIT 秒還排不進去 → 503「主機正在忙」（手機的排隊當沒送到，之後再送）。
只讀的（home、find、lookup、entity panel，D-361 的 agenda list、pending list、cards list）不帶 --via web，跟外掛一樣不開回合；她按的動作帶 --via web 自己開回合（D-255）。
/api/cards 另外直接讀現成的 .system/inventory.json 補每張的原檔副檔名（ext，只讀）。
網頁不能送任意 argv：/api/act 只收幾種動作，參數驗過格式、值一律用 --旗標=值 傳（不會被當成別的旗標）；
「要你確認的」的答案由這裡重抓一次 kb home 找 argv，不收網頁送來的。
POST 一律要 X-Willy: 1、Origin（有的話）要是自己的網址、JSON 64 KB 上限（上傳另計 50 MB）；
GET /api/open 會在主機上開檔，也要 X-Willy: 1（別的網站的 <img>、連結帶不了自訂標頭）。
讀檔照守門的分區：.system、.claude、.obsidian、CLAUDE.md（Z7）與根目錄的 AGENTS.md、說不讀的夾（Z10、Z10b）、憑證樣式的檔名一律 404；
在主機開檔（/api/open）也過同一套，且副檔名要在白名單 OPENABLE；程式檔（EXEC_EXTS，跟 Obsidian 同一份）另外說清楚不開，別台也不給下載。
手機離線排隊（第 4 份，D-358）：/api/act 的 done、edit 可帶 expect（排隊時在首頁看到的 date、start、time、status），
先用 kb agenda list --all --json 找那件，任一個不同或找不到 → 409「情況變了：…」不執行；
「詳細」區塊（#94、D-575）：/api/agenda 照 D-289 只給看得到的（agenda.visible），多帶 members、me；
/api/act 的 set（agenda edit，帶 expect 比 text、whose、owner、repeat、lead_days、note，不同 409；標籤只送加減不比）、
check（agenda check 的 add／done／undo／remove／edit／move／comment／uncomment）、comment（agenda comment／uncomment）；
後兩個逐筆、不比 expect、不給復原、不進離線排隊。多人庫拿掉留言只能拿掉自己的（by 要是 me）。
/api/note 收 {"append": "<字>", "at": "<時間>"}：只在 系統/隨手記.md 檔尾加一行「<字>（手機離線時記的，<時間>）」，不比 base。
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, quote
from kb._lib import machine
from kb._lib.io import NOT_SAVED, NotSaved
from kb._lib.paths import bare, reach

KB_TIMEOUT = 60
KB_PARALLEL = 4
KB_WAIT = 5
BUSY = "主機正在忙，請等一下再試"
POST_MAX = 64 * 1024
UPLOAD_MAX = 50 * 1024 * 1024
PAGE_MAX = 2 * 1024 * 1024
FILE_MAX = 100 * 1024 * 1024
OPENED_REL = ".system/local/web/opened.json"
OPENED_MAX = 30
NOTE_REL = "系統/隨手記.md"
REPORT_DIR = "系統/健檢報告"
UPLOAD_ROOT = Path(tempfile.gettempdir()) / "willy-upload"
UPLOAD_TRIES = 9  # 同名不同內容：改用「<主檔名> 2」…「<主檔名> 10」再試
UPLOAD_NAME = "上傳的檔"
LOCAL_HOSTS = ("127.0.0.1", "localhost")
KINDS = ("到期", "會議", "提醒", "期間")
DEFAULT_KIND = "到期"  # 外掛新增表單的預設
NO_PANEL_DIRS = ("系統/", "檔案索引/")
GONE = "這題已經不在了"
NOTHING_TO_EDIT = "沒有要改的"
OPENED_HERE = "已在電腦上打開"
NETWORK = "這個檔在網路磁碟上，請到檔案總管開：{path}"
NO_ORIGINAL = "這份沒有原檔可以開"
CANT_OPEN = "開不了這份：{why}"
NO_KIND = "這種檔請到檔案總管開：{path}"
NOT_FROM_WEB = "這個檔不能從網頁開"
# 從網頁在主機上開的檔只收這些（白名單）：她自己的文件、圖、影音；巨集檔（xlsm 等）交給 Office 自己的安全設定
OPENABLE = {".pdf", ".txt", ".md", ".csv", ".rtf", ".doc", ".docx", ".docm", ".dot", ".dotx", ".xls", ".xlsx", ".xlsm",
            ".xlsb", ".ppt", ".pptx", ".pptm", ".odt", ".ods", ".odp",
            ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff", ".svg",
            ".mp3", ".m4a", ".wav", ".mp4", ".mov", ".avi",
            ".zip", ".dwg", ".dxf", ".skp"}
# 點一下就會執行的副檔名（B-572）：跟 obsidian/main.js 的 EXEC_EXTS 同一份（test_lib_web_pages 比對）
EXEC_EXTS = {".exe", ".bat", ".cmd", ".com", ".scr", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
             ".hta", ".lnk", ".url", ".msi", ".msp", ".msc", ".jar", ".reg", ".cpl", ".pif", ".chm", ".scf", ".appref-ms",
             ".application", ".command", ".app"}
IS_PROGRAM = "這份是程式檔，為了安全不從這裡開；確定要開請到檔案總管開：{path}"
IS_PROGRAM_FAR = "這份是程式檔，為了安全不從這裡開；確定要開請到主機的檔案總管開"
ROOT_HIDDEN = ("claude.md", "agents.md")  # 知識庫根目錄給 AI 的指示（Claude 版、Codex 版）：不給看
NOTE_CONFLICT = "別的地方剛改過，已重新載入"
NOTE_APPEND = "{text}（手機離線時記的，{at}）"
NOTE_APPEND_MAX = 2000
EXPECT_KEYS = ("date", "start", "time", "status", "text", "whose", "owner", "repeat", "lead_days", "note")
EXPECT_ACTIONS = ("done", "edit", "set")
QUEUE_EXPECT = ("date", "start", "time", "end_time", "status")  # done、edit（離線排隊）收的
SET_EXPECT = ("text", "whose", "owner", "repeat", "lead_days", "note")  # set（「詳細」區塊，D-575）收的
SET_LABEL = {"text": "說明", "whose": "誰的", "owner": "負責人", "repeat": "重複", "lead_days": "提前天數", "note": "註記"}
REPEATS = ("每週", "每月", "每年", "不重複")
LEAD_MAX = 365
TEXT_MAX = 200
COMMENT_MAX = 500
CHECK_OPS = ("add", "done", "undo", "remove", "edit", "move", "comment", "uncomment")
CHANGED = "情況變了：{}"
STATUS_SAID = {"done": "已經做完了", "cancelled": "已經取消了", "open": "又打開了"}
UPLOAD_OK = "已放進暫存區，AI 會接著整理"
CHAT_UPLOADED = "我從網頁傳了 {n} 個檔到暫存區：{names}"
UPLOAD_HAVE = "這份之前收過了：{where}"
CHAT_HAVE = "我從網頁傳了「{name}」，這份之前收過，在 {where}；直接用那一份，不用請我重傳"
BAD_ZONES = ("Z7", "Z10", "Z10b", "Z11", "Z13")
INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}  # SVG 不 inline（裡面可以有程式）
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,80}$")
_FID = re.compile(r"^f-[0-9A-Za-z]+$")
_EID = re.compile(r"^e-[0-9A-Za-z]+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SUB = re.compile(r"^c-[0-9a-f]{1,12}$")
_MID = re.compile(r"^m-[0-9a-f]{1,12}$")
_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')
_lock = threading.Lock()
_act_lock = threading.Lock()  # /api/act 的 expect 比對＋叫 kb 寫，一次只做一個（#95 測試第 1 輪裁定 1）


class Bad(ValueError):
    """請求不對：回 400 與這句。"""


# ---------- 叫 kb ----------

def _python():
    """叫 kb 用的 python：小伺服器若是 pythonw 跑的，換成同一夾的 python.exe（不開視窗靠 CREATE_NO_WINDOW）。"""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return sys.executable


def _exec(argv, cwd, timeout):
    """跑一次，回 (結束碼, stdout, stderr)。測試換掉它。"""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return -2, "", f"超過 {timeout} 秒沒做完"
    except OSError as e:
        return -1, "", f"{type(e).__name__}: {e}"
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


class Busy(Exception):
    """同時在跑的 kb 滿了：route 回 503。"""


_slots = threading.BoundedSemaphore(KB_PARALLEL)


def run_kb(vault, args, via=False):
    """via：True 是 --via web；給字串（"duet"）就帶那個來源。"""
    from kb._lib import paths
    src = via if isinstance(via, str) else "web" if via else None
    argv = [_python(), str(paths.plugin_root() / "scripts" / "kb.py")] + (["--via", src] if src else []) + list(args)
    if not _slots.acquire(timeout=KB_WAIT):  # 別的網頁一直打也不會開出一堆 python
        raise Busy()
    try:
        return _exec(argv, str(vault), KB_TIMEOUT)
    finally:
        _slots.release()


def read_kb(vault, args, cache=True):
    """只讀的 kb 子命令在伺服器裡直接跑（#105，web_read）；回 (結束碼, stdout, stderr)，同 run_kb。"""
    from kb._lib import web_read
    return web_read.run(vault, args, cache)


def _first(text):
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def outcome(code, out, err):
    """(成功嗎, 給她看的一句)。"""
    if code == 0:
        return True, _first(out)
    if code == 3:
        return False, _first(out) or _first(err) or "沒做成"
    return False, "沒做成：" + (_first(err) or _first(out) or f"結束碼 {code}")


def _parse(out):
    try:
        got = json.loads(out)
    except ValueError:
        return None
    return got


# ---------- 回應 ----------

def _send(handler, code, body, ctype="application/json; charset=utf-8", extra=None):
    handler.send_response(code)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    for k, v in (extra or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(body)


def _json(handler, code, obj):
    _send(handler, code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _error(handler, code, text=""):
    handler.close_connection = True
    _json(handler, code, {"error": text or {400: "請求不對", 403: "不准", 404: "找不到", 405: "不收這個方法",
                                            409: "已經變了", 413: "太大了"}.get(code, "出錯了")})


# ---------- 路由 ----------

def route(handler, method, path, query):
    """web.py 每個請求先叫這支（Host 已經檢查過）；處理了回 True。"""
    gets = {"/api/home": _home, "/api/find": _find, "/api/page": _page, "/api/latest-report": _latest,
            "/api/open": _open, "/api/file": _file, "/api/note": _note_get,
            "/api/agenda": _agenda, "/api/entity-types": _entity_types, "/api/pending": _pending, "/api/cards": _cards}
    posts = {"/api/act": _act, "/api/upload": _upload, "/api/note": _note_post}
    table = gets if method == "GET" else posts if method == "POST" else {}
    if path == "/api/vaults" and method == "GET":
        _vaults(handler)
        return True
    if path in ("/api/vaults/color", "/api/vaults/main"):
        if method != "POST":
            _drain(handler)
            handler.close_connection = True
            _send(handler, 405, b"", "text/plain; charset=utf-8", {"Allow": "POST"})
        elif path.endswith("/color"):
            _vault_color(handler)
        else:
            _vault_main(handler)
        return True
    params = {k: v[0] for k, v in parse_qs(query or "", keep_blank_values=True).items()}
    if path in table:
        if not handler._vault(query):  # ?v= 不對：404 no_vault，不跑 kb（D-581 之 2）
            return True
        vault = Path(handler.vault)
        try:
            table[path](handler, vault, params)
        except Busy:  # POST 的本文在叫 kb 之前都讀完了
            _error(handler, 503, BUSY)
        return True
    if path in gets or path in posts:
        allow = ", ".join(m for m, t in (("GET", gets), ("POST", posts)) if path in t)
        _drain(handler)  # 沒讀的本文留在連線上，Windows 關連線送 RST，用戶端讀不到 405（B-901）
        handler.close_connection = True
        _send(handler, 405, b"", "text/plain; charset=utf-8", {"Allow": allow})
        return True
    return False


def _host(handler):
    return (handler.headers.get("Host") or "").strip().lower()


def _is_local(handler):
    """她就在主機前（網址是 127.0.0.1 或 localhost）；第 4 份的手機走別的網域。"""
    return _host(handler).rsplit(":", 1)[0] in LOCAL_HOSTS


DRAIN_MAX = 1024 * 1024


def _drain(handler):
    """擋掉的請求先把 body 讀掉（1 MB 以內）：沒讀的 body 留在連線上，關連線時 Windows 送 RST，用戶端讀不到錯誤碼。"""
    try:
        n = int(handler.headers.get("Content-Length", ""))
    except ValueError:
        return
    if 0 < n <= DRAIN_MAX:
        handler.rfile.read(n)


def _willy_ok(handler):
    """X-Willy: 1，有 Origin 時要是自己的網址；不對送 403 回 False。"""
    from kb._lib import web
    origin = handler.headers.get("Origin")
    if (handler.headers.get("X-Willy") or "").strip() != "1" or (
            origin is not None and origin.strip().lower() not in web.own_origins(handler)):
        if handler.command == "POST":
            _drain(handler)
        _error(handler, 403)
        return False
    return True


def _length(handler, limit):
    """Content-Length；沒有或不對送 400、超過 limit 送 413，回 None。"""
    try:
        n = int(handler.headers.get("Content-Length", ""))
    except ValueError:
        n = -1
    if n < 0:
        _error(handler, 400, "少了 Content-Length")
        return None
    if n > limit:
        _drain(handler)
        _error(handler, 413)
        return None
    return n


def _body(handler):
    """POST 的 JSON（照網頁對話的規矩）；不對送錯誤回 None。"""
    if not _willy_ok(handler):
        return None
    n = _length(handler, POST_MAX)
    if n is None:
        return None
    raw = handler.rfile.read(n)
    try:
        return {"data": json.loads(raw.decode("utf-8"))}
    except (ValueError, UnicodeDecodeError):
        _error(handler, 400, "不是 JSON")
        return None


# ---------- 首頁、找卡 ----------

def _opened_path(vault):
    return machine.at(vault, OPENED_REL)


def _read_opened(vault):
    from kb._lib.io import read_json
    try:
        data = read_json(_opened_path(vault))
    except (OSError, ValueError):
        return []
    ids = data.get("ids") if isinstance(data, dict) else None
    return [i for i in ids if isinstance(i, str) and _FID.match(i)][:OPENED_MAX] if isinstance(ids, list) else []


def _remember(vault, fid):
    """看卡時記「最近開過」：新的在前、最多 30 個。"""
    from kb._lib.io import write_json_atomic
    with _lock:
        ids = [fid] + [i for i in _read_opened(vault) if i != fid]
        p = _opened_path(vault)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(p, {"ids": ids[:OPENED_MAX]})


def _home(handler, vault, params):
    opened = _read_opened(vault)
    code, out, err = read_kb(vault, ["home", "--json"] + (["--opened", ",".join(opened)] if opened else []))
    if code != 0:
        _json(handler, 502, {"error": outcome(code, out, err)[1]})
        return
    _send(handler, 200, out.encode("utf-8"))


def _read_only(handler, vault, args, shape, wrap=None):
    """只讀的 kb 指令（不帶 --via web）的 --json 原樣轉給網頁（D-361）；回的不是 shape（dict／list）就 502。
    wrap：list 包成 {wrap: list}。"""
    code, out, err = read_kb(vault, args)
    got = _parse(out) if code == 0 else None
    if not isinstance(got, shape):
        _json(handler, 502, {"error": outcome(code, out, err)[1] if code else "沒做成：回的看不懂"})
        return
    _json(handler, 200, {wrap: got} if wrap else got)


def _unassigned(vault):
    """日程看板「沒指派 N 件」（D-576）：跟 AI 同一個算法，kb agenda list --unassigned --json 的 id；讀不到回 []。"""
    code, out, _ = read_kb(vault, ["agenda", "list", "--unassigned", "--json"])
    got = _parse(out) if code == 0 else None
    items = got.get("items") if isinstance(got, dict) else None
    return [i["id"] for i in items if isinstance(i, dict) and i.get("id")] if isinstance(items, list) else []


_agenda_gen = {}  # 知識庫 → /api/agenda 抓了幾次；型別快取跟著它失效
_types_cache = {}  # 知識庫 → (抓日程的次數, {名字: 型別})


def _entity_types(handler, vault, params):
    """看板實體篩選的型別小字（#96 實作疑義 1、7）：kb entity list --json 的 {名字: 型別}，失敗回 {}；
    看板畫完才來拿，不拖慢 /api/agenda。日程沒重抓就回上一次的，不重算；失敗不記。"""
    key = str(vault)
    gen = _agenda_gen.get(key, 0)
    hit = _types_cache.get(key)
    if hit and hit[0] == gen:
        _json(handler, 200, hit[1])
        return
    code, out, _ = read_kb(vault, ["entity", "list", "--json"])
    got = _parse(out) if code == 0 else None
    rows = got.get("entities") if isinstance(got, dict) else None
    if not isinstance(rows, list):
        _json(handler, 200, {})
        return
    types = {e["name"]: e["type"] for e in rows
             if isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("type"), str) and e["type"]}
    _types_cache[key] = (gen, types)
    _json(handler, 200, types)


def _agenda(handler, vault, params):
    """日程頁（D-361）：kb agenda list --all --json（含過去、做完、取消的）；照 D-289 只給看得到的（D-575），
    多帶 members（「詳細」區塊的負責人、誰的選單；單人庫 []）、unassigned（沒指派的 id，單人庫 []）與 me（這台的人，單人 None）。"""
    from kb._lib import agenda, people
    _agenda_gen[str(vault)] = _agenda_gen.get(str(vault), 0) + 1  # 日程重抓了：型別下次重算（#96 疑義 7）
    code, out, err = read_kb(vault, ["agenda", "list", "--all", "--json"])
    got = _parse(out) if code == 0 else None
    if not isinstance(got, dict) or not isinstance(got.get("items"), list):
        _json(handler, 502, {"error": outcome(code, out, err)[1] if code else "沒做成：回的看不懂"})
        return
    got["items"] = agenda.visible(vault, [i for i in got["items"] if isinstance(i, dict)])
    seen = {i.get("id") for i in got["items"]}
    for i in got["items"]:  # 前後關係、歷程會帶對方的字：看不到的拿掉（--all 時 kb 不過濾）；網頁不用歷程
        i.pop("history", None)
        links = i.get("links")
        if isinstance(links, dict):
            for k, v in list(links.items()):
                if isinstance(v, list):
                    links[k] = [x for x in v if not isinstance(x, dict) or x.get("id") in seen]
                elif isinstance(v, dict) and v.get("id") not in seen or isinstance(v, str) and k == "duplicate_of" and v not in seen:
                    links[k] = None
    if isinstance(got.get("conflicts"), list):
        got["conflicts"] = [c for c in got["conflicts"] if not isinstance(c, dict) or c.get("id") in seen]
    _doc_files(vault, got["items"])
    got["members"] = people.members(vault) if people.multi(vault) else []
    got["unassigned"] = _unassigned(vault) if got["members"] else []
    got["me"] = people.me(vault)  # 「詳細」區塊：自己的進度留言才給拿掉鈕（單人 None＝都是自己的）
    _json(handler, 200, got)


def _doc_files(vault, items):
    """有附件的件多 doc_files：[{id, name, url, closed}]（B-901）——檔名照清冊；線上文件給網址；說過不讀的 closed、不給名字。
    清冊讀不到就不加，網頁照編號顯示。"""
    from kb._lib import agenda, inventory
    mine = {i: [d for d in i_docs if isinstance(d, str) and _FID.match(d)]
            for i, i_docs in enumerate(x.get("docs") if isinstance(x.get("docs"), list) else [] for x in items)}
    if not any(mine.values()):
        return
    try:
        by_id = {e.get("id"): e for e in inventory.load(vault)["entries"]}
    except (OSError, ValueError):
        return
    for i, ids in mine.items():
        rows = [agenda._doc_row(d, "related", by_id, {})[0] for d in ids]
        if rows:
            items[i]["doc_files"] = [
                {"id": r["id"], "closed": r["status"] == "excluded",
                 "name": agenda.DOC_EXCLUDED_NAME if r["status"] == "excluded" else (r["path"] or "").rsplit("/", 1)[-1] or r["title"],
                 "url": r["uri"] if re.match(r"https?://", r["uri"] or "") else None} for r in rows]


def _pending(handler, vault, params):
    """待處理頁（D-361）：kb pending list --json（還沒處理的，含先放著的），包成 {"items": […]}。"""
    _read_only(handler, vault, ["pending", "list", "--json"], list, "items")


def _cards(handler, vault, params):
    """總目錄頁（D-361）：kb cards list --json（全部的檔案卡：標題、卡型、日期、路徑…），每張補 ext（原檔副檔名，圖示上色用）。"""
    code, out, err = read_kb(vault, ["cards", "list", "--json"])
    got = _parse(out) if code == 0 else None
    if not isinstance(got, dict):
        _json(handler, 502, {"error": outcome(code, out, err)[1] if code else "沒做成：回的看不懂"})
        return
    exts = _exts(vault)
    for c in got.get("cards") or []:
        if isinstance(c, dict):
            c["ext"] = exts.get(c.get("id"), "")
    _json(handler, 200, got)


def _exts(vault):
    """原檔副檔名 {f-編號: "pdf"}：直接讀 .system/inventory.json 現成的（不經 inventory.load，那會重寫衍生副本），
    取每份第一個位置的副檔名；網址條目、讀不到、形狀不對都當沒有（圖示退回照卡型）。"""
    from kb._lib.io import read_json
    try:
        data = read_json(machine.at(vault, ".system/inventory.json"))
    except (OSError, ValueError):
        return {}
    out = {}
    for e in (data.get("entries") if isinstance(data, dict) else None) or []:
        if not isinstance(e, dict) or e.get("kind") == "link" or not isinstance(e.get("id"), str):
            continue
        locs = e.get("locations") if isinstance(e.get("locations"), list) else []
        uri = locs[0].get("uri") if locs and isinstance(locs[0], dict) else ""
        m = re.search(r"\.([0-9A-Za-z]{1,8})$", str(uri or ""))
        if m:
            out[e["id"]] = m.group(1).lower()
    return out


def _find(handler, vault, params):
    q = str(params.get("q") or "").strip()
    if not q:
        _json(handler, 200, {"q": "", "parsed": [], "entities": [], "files": [], "total": 0, "more": False})
        return
    code, out, err = run_kb(vault, ["find", "--json", "--", q] if q.startswith("-") else ["find", "--json", q])  # 找卡可能很慢：另開 kb、不佔讀鎖（#105 裁定 1）
    got = _parse(out) if code == 0 else None
    if not isinstance(got, dict):
        _json(handler, 502, {"error": outcome(code, out, err)[1] if code else "沒做成：找卡回的看不懂"})
        return
    _entity_paths(vault, got.get("entities"))
    _json(handler, 200, got)


def _entity_paths(vault, rows):
    """找卡的實體列補 card_path（綜合卡現在在哪），點了開那張；找不到是 None。"""
    from kb._lib import entities
    try:
        data = entities.load(vault)
    except (OSError, ValueError):
        data = None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        row["card_path"] = None
        try:
            e = entities.find(data, row.get("name"))[0] if data else None
            row["card_path"] = entities.locate(vault, e, data) if e else None
        except (OSError, ValueError, KeyError, TypeError):
            pass


# ---------- 讀知識庫裡的頁 ----------

def _guard_ctx(vault):
    from kb._lib import paths
    from kb._lib import sources as sources_lib
    real = os.path.realpath(str(vault))
    return real, paths.normalize(real, None), sources_lib.load(vault)


def _refused(path_n, vault_n, sources, rel_segments=()):
    """守門的分區：Z7（.system、.claude、.obsidian、CLAUDE.md）、Z13、說不讀的夾（Z10、Z10b）、知識庫外沒登記的（Z11）、
    憑證樣式的檔名（來源裡用守門的第一道；知識庫裡守門不比，這裡另外比每一段）都不給。"""
    from kb import guard
    from kb._lib import credentials
    zone, _alias = guard.classify(path_n, vault_n, sources)
    if zone in BAD_ZONES:
        return True
    if guard.credential_hit(path_n, zone, vault_n, sources) is not None:
        return True
    return credentials.match_segment(list(rel_segments)) is not None


def resolve_page(vault, rel):
    """網頁給的相對路徑（知識庫根目錄起算）→ (真正的路徑, 正規的相對路徑)；不准讀的回 None。"""
    from kb._lib import paths
    text = str(rel or "").replace("\\", "/")
    if not text.strip() or "\x00" in text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    real_v, vault_n, sources = _guard_ctx(vault)
    text = machine.legacy_to_new(vault, text)  # 系統/日程.md、總目錄.md 是這台夾裡那份（#110）
    target = bare(os.path.realpath(reach(os.path.join(real_v, text))))  # 深的路徑也要解開連結再比；比對不帶前綴（D-614）
    target_n = paths.normalize(target, None)
    if not paths.inside(target_n, vault_n) or target_n == vault_n:
        return None
    if not target.lower().endswith(".md") or not os.path.isfile(reach(target)):
        return None
    rel_out = machine.logical(os.path.relpath(target, real_v).replace("\\", "/"))  # 網頁照舊寫法認頁（#110）
    if rel_out.lower() in ROOT_HIDDEN:
        return None
    if _refused(target_n, vault_n, sources, rel_out.split("/")):
        return None
    return target, rel_out


def front_matter(text):
    """開頭 --- 到 --- 的 key: value（只認一行一個的簡單寫法）；回 (dict, 內文從第幾行開始)。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            out = {}
            for line in lines[1:i]:
                m = re.match(r"^([^\s:#][^:]*):\s*(.*?)\s*$", line)
                if m:
                    out[m.group(1).strip()] = m.group(2).strip("\"'")
            return out, i + 1
    return {}, 0


def _title(text, start, rel):
    for line in text.split("\n")[start:]:
        if line.startswith("# "):
            return line[2:].strip() or Path(rel).stem
    return Path(rel).stem


def _page(handler, vault, params):
    got = resolve_page(vault, params.get("path"))
    if got is None:
        _error(handler, 404)
        return
    target, rel = got
    target = reach(target)
    if os.path.getsize(target) > PAGE_MAX:
        _error(handler, 404)
        return
    with open(target, "rb") as f:
        text = f.read().decode("utf-8-sig", "replace").replace("\r\n", "\n")
    front, start = front_matter(text)
    fid = str(front.get("編號") or "")
    panel = None
    if _EID.match(fid) and not rel.startswith(NO_PANEL_DIRS):
        try:
            code, out, _err = read_kb(vault, ["entity", "panel", fid, "--json"])
        except Busy:  # 忙的時候卡照樣給，只是少了旁邊那塊
            code, out = 1, ""
        panel = _parse(out) if code == 0 else None
        if not isinstance(panel, dict):
            panel = None
    elif _FID.match(fid):
        _remember(vault, fid)
    _json(handler, 200, {"path": rel, "title": _title(text, start, rel), "markdown": text, "panel": panel})


def _latest(handler, vault, params):
    """健檢報告最新的一份（檔名排最後的 .md）；沒有回 null。"""
    folder = machine.at(vault, REPORT_DIR)
    names = sorted(p.name for p in folder.glob("*.md") if p.is_file()) if folder.is_dir() else []
    rel = f"{REPORT_DIR}/{names[-1]}" if names else None  # 舊寫法；resolve_page 對到這台的夾
    _json(handler, 200, {"path": rel if rel and resolve_page(vault, rel) else None})


# ---------- 開原檔、下載 ----------

def open_file(target):
    """在主機上用預設程式開（網址用預設瀏覽器）。測試換掉它，不真的開。"""
    if hasattr(os, "startfile"):
        os.startfile(target)  # noqa: S606
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", target])  # noqa: S603


def is_executable(path):
    """副檔名是可執行的嗎；Windows 會吃掉結尾的點與空白（「a.exe.」就是 a.exe），先去掉再看。"""
    parts = [x for x in re.split(r"[\\/]", str(path or "")) if x]
    name = (parts[-1] if parts else "").rstrip(". ")
    dot = name.rfind(".")
    return dot > 0 and name[dot:].lower() in EXEC_EXTS


def _lookup(handler, vault, params):
    """id → kb lookup --id 的結果；id 不對送 400 回 None；kb 不成回 {"error": 句子}。"""
    fid = str(params.get("id") or "")
    if not _FID.match(fid):
        _error(handler, 400, "檔案編號不對")
        return None
    code, out, err = read_kb(vault, ["lookup", "--id", fid, "--json"])
    got = _parse(out) if code == 0 else None
    if not isinstance(got, dict):
        return {"id": fid, "error": outcome(code, out, err)[1] if code else "沒做成：查原檔回的看不懂"}
    got["id"] = fid
    return got


def _open(handler, vault, params):
    if not _willy_ok(handler):
        return
    got = _lookup(handler, vault, params)
    if got is None:
        return
    if got.get("error"):
        _json(handler, 200, {"ok": False, "message": got["error"]})
        return
    target = got.get("open") if isinstance(got.get("open"), dict) else {}
    url, path = str(target.get("url") or ""), str(target.get("path") or "")
    web_url = url if re.match(r"^https?://", url, re.I) else ""
    if not _is_local(handler):
        if path and is_executable(path):
            _json(handler, 200, {"ok": False, "message": IS_PROGRAM_FAR})
        elif path:
            _json(handler, 200, {"download": f"/api/file?id={quote(got['id'])}"})
        elif web_url:
            _json(handler, 200, {"url": web_url})
        else:
            _json(handler, 200, {"ok": False, "message": NO_ORIGINAL})
        return
    if not web_url and not path:
        _json(handler, 200, {"ok": False, "message": NO_ORIGINAL})
        return
    native = web_url or os.path.normpath(path)
    if not web_url and (native.startswith("\\\\") or path.startswith("//")):
        _json(handler, 200, {"ok": False, "message": NETWORK.format(path=native)})
        return
    if not web_url:
        if is_executable(native):
            _json(handler, 200, {"ok": False, "message": IS_PROGRAM.format(path=native)})
            return
        if os.path.splitext(native)[1].lower() not in OPENABLE:
            _json(handler, 200, {"ok": False, "message": NO_KIND.format(path=native)})
            return
        real = resolve_file(vault, native)  # 跟 /api/file 同一套：說不讀的夾、憑證名、知識庫外沒登記的都不開
        if real is None:
            _json(handler, 200, {"ok": False, "message": NOT_FROM_WEB})
            return
        if is_executable(real):  # 連結解出來是程式檔
            _json(handler, 200, {"ok": False, "message": IS_PROGRAM.format(path=real)})
            return
        if os.path.splitext(real)[1].lower() not in OPENABLE:  # 連結解出來是別種檔
            _json(handler, 200, {"ok": False, "message": NO_KIND.format(path=real)})
            return
        native = real
    try:
        open_file(native)
    except OSError as e:
        _json(handler, 200, {"ok": False, "message": CANT_OPEN.format(why=e.strerror or type(e).__name__)})
        return
    _json(handler, 200, {"ok": True, "message": OPENED_HERE})


def resolve_file(vault, path):
    """原檔的絕對路徑 → 真正的路徑；說不讀的、憑證名、知識庫外沒登記的、.system 等回 None。"""
    from kb._lib import paths
    if not path or "\x00" in str(path):
        return None
    real_v, vault_n, sources = _guard_ctx(vault)
    target = os.path.realpath(os.path.normpath(str(path)))
    if not os.path.isfile(target):
        return None
    target_n = paths.normalize(target, None)
    segs = os.path.relpath(target, real_v).replace("\\", "/").split("/") if paths.inside(target_n, vault_n) else ()
    if _refused(target_n, vault_n, sources, segs):
        return None
    return target


def _file(handler, vault, params):
    got = _lookup(handler, vault, params)
    if got is None:
        return
    target = got.get("open") if isinstance(got.get("open"), dict) else {}
    path = resolve_file(vault, target.get("path")) if not got.get("error") else None
    if path is None or is_executable(path):  # 程式檔不給下載（開原檔那邊已說清楚）
        _error(handler, 404)
        return
    size = os.path.getsize(path)
    if size > FILE_MAX:
        _error(handler, 413)
        return
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    ctype = INLINE_TYPES.get(ext, "application/octet-stream")
    how = "inline" if ext in INLINE_TYPES else "attachment"
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(size))
    handler.send_header("Content-Disposition", f"{how}; filename*=UTF-8''{quote(name, safe='')}")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    with open(path, "rb") as f:
        shutil.copyfileobj(f, handler.wfile, 1024 * 1024)


# ---------- 按的動作 ----------

def _id(body, key="id"):
    v = body.get(key)
    if not isinstance(v, str) or not _ID.fullmatch(v):
        raise Bad(f"{key} 不對")
    return v


OPT_BAD = {"date": "日期要寫成 2026-12-17 這樣", "start": "開始日要寫成 2026-12-17 這樣",
           "time": "時間要寫成 14:30 這樣", "end_time": "結束時間要寫成 17:00 這樣"}  # 給她看的中文（#105 第 7 條）
OPT_LABEL = {"date": "日期", "start": "開始日"}


def _opt(body, key, rx):
    v = body.get(key)
    if v is None or v == "":
        return None
    if not isinstance(v, str) or not rx.fullmatch(v):
        raise Bad(OPT_BAD.get(key, f"{key} 格式不對"))
    if rx is _DATE:
        _year_ok(v, OPT_LABEL.get(key, key))
    return v


YEAR_SPAN = 5  # 日期的年份只收今年前後 5 年（#105 裁定 6：鍵盤打進年份的 0231 之類）


def _year_ok(v, label):
    """YYYY-MM-DD 的年份在今年前後 YEAR_SPAN 年、而且是真的日期；不是丟 Bad（中文）。"""
    import datetime as dt
    this = dt.date.today().year
    try:
        y = dt.date.fromisoformat(v).year
    except ValueError:
        raise Bad(f"{label}不是真的日期") from None
    if not this - YEAR_SPAN <= y <= this + YEAR_SPAN:
        raise Bad(f"{label}的年份要在 {this - YEAR_SPAN}～{this + YEAR_SPAN} 之間")


def _item(vault, aid):
    from kb._lib import agenda
    try:
        return next((i for i in agenda.load(vault)["items"] if i.get("id") == aid), None)
    except (OSError, ValueError, KeyError):
        return None


def _orig(it):
    it = it or {}
    return {"date": it.get("date") or "", "start": it.get("start") or "", "time": it.get("time") or "",
            "end_time": it.get("end_time") or ""}


PARTIAL = "只改了一部分：主機正忙，後面的沒做到，請看一下這件再補"
_acting = threading.local()


def _run_act(vault, args):
    code, out, err = run_kb(vault, args, via=getattr(_acting, "via", None) or True)
    _acting.wrote = True  # 這個動作已經寫過一次：之後搶不到名額不能回 503（網頁會重試，前面那個會做兩次，裁定 17）
    ok, msg = outcome(code, out, err)
    return ok, msg, out


def _guard_partial(fn):
    """跑一個動作：還沒寫就搶不到名額照舊丟 Busy（503、網頁重試）；寫過了才搶不到回 200「只改了一部分」，不重試。"""
    _acting.wrote = False
    try:
        return fn()
    except Busy:
        if getattr(_acting, "wrote", False):
            return 200, {"ok": False, "message": PARTIAL, "undo": None}
        raise
    finally:
        _acting.wrote = False


def act(vault, body, via=None, check=None, after=None, do=None):
    """/api/act 的本體（網頁與 MCP 共用，#104）：回 (狀態碼, {ok, message, undo})；格式不對丟 Bad、看不到丟 Hidden、
    還沒寫就忙丟 Busy。via：kb 的來源（None＝web）。check(vault)：拿到鎖之後、寫之前再看一次，回 (狀態碼, 回應) 就不做。
    after(vault, res)：寫成了、還在鎖裡叫（MCP 記退回單的快照，別人改不進來）。
    do(vault, body)：不照 ACTIONS、改跑這個（MCP 的退回改日期要帶 --clear-time，網頁不用；#104 裁定 8）。"""
    if not isinstance(body, dict) or not isinstance(body.get("action"), str) or (do is None and body["action"] not in ACTIONS):
        raise Bad("不認得的動作")
    if body["action"] == "set":
        _set_check(vault, body)
        if "expect" in body:
            _expect_shape(body)
        _seen(vault, _id(body))
    with _act_lock:
        changed = _expect(vault, body) if body["action"] in EXPECT_ACTIONS and "expect" in body else None
        if changed is None and check is not None:
            changed = check(vault)
        if changed is not None:
            return changed
        _acting.via = via
        try:
            status, res = _guard_partial(lambda: (do or ACTIONS[body["action"]])(vault, body))
        finally:
            _acting.via = None
        if after is not None and res.get("ok"):
            after(vault, res)
        return status, res


def _act(handler, vault, params):
    got = _body(handler)
    if got is None:
        return
    try:
        status, res = act(vault, got["data"])
    except Bad as e:
        _error(handler, 400, str(e))
        return
    except Hidden:
        _json(handler, 404, {"ok": False, "message": NOT_FOUND, "undo": None})
        return
    _json(handler, status, res)


def _expect_shape(body):
    """expect 的格式：不對丟 Bad（400），先於看不看得到的判斷。"""
    exp = body.get("expect")
    is_set = body.get("action") == "set"
    keys = SET_EXPECT if is_set else QUEUE_EXPECT
    if (not isinstance(exp, dict) or not exp or any(k not in keys for k in exp)
            or any(not (v is None or isinstance(v, str) or (is_set and (
                (isinstance(v, list) and all(isinstance(x, str) for x in v)) or (isinstance(v, int) and not isinstance(v, bool)))))
                   for v in exp.values())):
        raise Bad("expect 不對")
    return exp


def _expect(vault, body):
    """離線排隊送來的（第 4 份）：那件現在的 date、start、time、status 跟 expect 一樣才做；回 None（照做）或 (狀態碼, 回應)。
    日程讀不到回 503（排隊留著再送），那件不在或欄位不同回 409。"""
    exp = _expect_shape(body)
    is_set = body.get("action") == "set"
    aid = _id(body)
    code, out, err = read_kb(vault, ["agenda", "list", "--all", "--json"], cache=False)
    data = _parse(out) if code == 0 else None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        # 503：排隊那邊當主機暫時不行、留著下次再送（回 200 ok:false 會被當成沒套上而丟掉）
        return 503, {"ok": False, "message": outcome(code, out, err)[1] if code else "沒做成：日程讀不到", "undo": None}
    it = next((i for i in data["items"] if isinstance(i, dict) and i.get("id") == aid), None)
    if it is None:
        return 409, {"ok": False, "message": CHANGED.format("這件已經不在日程上了"), "undo": None}
    name = f"「{it.get('text') or aid}」"
    if is_set:
        for k in SET_EXPECT:
            if k in exp and _norm(k, exp[k]) != _norm(k, it.get(k)):
                now = _show(k, it.get(k))
                said = f"{name}的{SET_LABEL[k]}已經{'改成 ' + now if now else '拿掉了'}"
                return 409, {"ok": False, "message": CHANGED.format(said), "undo": None}
        return None
    for k in QUEUE_EXPECT:
        if k not in exp or (exp[k] or "") == (it.get(k) or ""):
            continue
        now = it.get(k) or ""
        if k == "status":
            said = name + STATUS_SAID.get(now, f"狀態變成 {now}")
        else:
            label = {"date": "日期", "start": "開始日", "time": "時間", "end_time": "結束時間"}[k]
            said = f"{name}的{label}已經{'改成 ' + now if now else '拿掉了'}"
        return 409, {"ok": False, "message": CHANGED.format(said), "undo": None}
    return None


def _simple(args, undo=None):
    def go(vault, body):
        aid = _id(body)
        ok, msg, _out = _run_act(vault, [*args, aid])
        return 200, {"ok": ok, "message": msg, "undo": (undo(aid, body) if undo else None) if ok else None}
    return go


def _done(vault, body):
    """打勾：done；復原 reopen（重複的日程完成會跳到下一次，復原改回原日期，照外掛）。"""
    aid = _id(body)
    it = _item(vault, aid)
    ok, msg, _out = _run_act(vault, ["agenda", "done", aid])
    undo = ({"action": "edit", "id": aid, "date": it["date"]} if it and it.get("repeat") and it.get("date")
            else {"action": "reopen", "id": aid})
    return 200, {"ok": ok, "message": msg, "undo": undo if ok else None}


def _edit(vault, body):
    """改日期、時間：只送有給、跟原本不同的；復原改回原值（原本空的沒辦法清掉，那一項不復原）。"""
    aid = _id(body)
    change = {"date": _opt(body, "date", _DATE), "start": _opt(body, "start", _DATE), "time": _opt(body, "time", _TIME),
              "end_time": _opt(body, "end_time", _TIME)}
    orig = _orig(_item(vault, aid))
    keys = [k for k in ("date", "start", "time", "end_time") if change[k] and change[k] != orig[k]]
    if not keys:
        return 200, {"ok": False, "message": NOTHING_TO_EDIT, "undo": None}
    ok, msg, _out = _run_act(vault, ["agenda", "edit", aid] + [f"--{k.replace('_', '-')}={change[k]}" for k in keys])
    back = {k: orig[k] for k in keys if orig[k]}
    return 200, {"ok": ok, "message": msg, "undo": dict({"action": "edit", "id": aid}, **back) if ok and back else None}


def _add(vault, body):
    """新增日程；復原 = 取消新的那一條。日期沒給用 kb 的今天（網頁不自己算日期，D-252）。"""
    from kb._lib import agenda
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise Bad("要寫做什麼")
    kind = body.get("kind") or DEFAULT_KIND
    if kind not in KINDS:
        raise Bad("種類不對")
    date = _opt(body, "date", _DATE) or agenda._today()
    start, time = _opt(body, "start", _DATE), _opt(body, "time", _TIME)
    end_time = _opt(body, "end_time", _TIME)
    entity = body.get("entity")
    if entity is not None and not isinstance(entity, str):
        raise Bad("entity 不對")
    args = ["agenda", "add", f"--kind={kind}", f"--date={date}", f"--text={text.strip()}"]
    args += [f"--start={start}"] if start else []
    args += [f"--time={time}"] if time else []
    args += [f"--end-time={end_time}"] if end_time else []  # B-814
    args += [f"--entity={entity.strip()}"] if entity and entity.strip() else []
    if body.get("owner") not in (None, []):  # 新增時就給負責人、標籤（#105 第 7 條）
        args += ["--owner=" + ",".join(_names(vault, body["owner"], "負責人"))]
    if body.get("tags") not in (None, []):
        args += [f"--tag={t}" for t in _tags(body["tags"], "標籤")]
    ok, msg, out = _run_act(vault, args + ["--json"])
    if not ok:
        return 200, {"ok": False, "message": msg, "undo": None}
    got = _parse(out) or {}
    it = got.get("item") if isinstance(got.get("item"), dict) else {}
    said = it.get("text") or text.strip()
    if got.get("created") is False:
        return 200, {"ok": True, "message": f"日程裡已經有這條：{said}", "undo": None}
    return 200, {"ok": True, "message": f"已加進日程：{said}",
                 "undo": {"action": "cancel", "id": it["id"]} if it.get("id") else None}


def _answer(vault, body):
    """「要你確認的」選一個答案：重抓 kb home 找這題的第 result 個答案，照它的 argv 跑（{name}／{<fill.name>} 換成她填的），
    有 after 接著跑；找不到這題 409。沒有復原。"""
    key, n = body.get("key"), body.get("result")
    if not isinstance(key, str) or not key or not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise Bad("key 或 result 不對")
    code, out, err = read_kb(vault, ["home", "--json"], cache=False)
    home = _parse(out) if code == 0 else None
    if not isinstance(home, dict):
        return 200, {"ok": False, "message": outcome(code, out, err)[1] if code else "沒做成：首頁回的看不懂", "undo": None}
    ask = next((c for c in home.get("confirm") or [] if isinstance(c, dict) and c.get("key") == key), None)
    if ask is None:
        return 409, {"ok": False, "message": GONE, "undo": None}
    results = ask.get("results") or []
    r = results[n] if n < len(results) and isinstance(results[n], dict) else None
    label = body.get("label")
    if not isinstance(label, str):
        raise Bad("要帶 label")
    if r is None or r.get("label") != label:  # 她按的那個答案已經換了位置或不見了：不跑旁邊那個
        return 409, {"ok": False, "message": GONE, "undo": None}
    if not isinstance(r.get("argv"), list):
        raise Bad("這個答案不能在網頁做")
    fill = r.get("fill") if isinstance(r.get("fill"), dict) else None
    tokens = ["{name}"]
    value = body.get("value")
    if fill:
        if not isinstance(value, str) or not value.strip() or value.strip().startswith("-") or len(value) > 200:
            raise Bad("要填的沒填")
        value = value.strip()
        if fill.get("input") == "date" and not _DATE.match(value):
            raise Bad("日期格式不對")
        if fill.get("input") == "date":
            _year_ok(value, "日期")
        options = fill.get("options")
        if isinstance(options, list) and options and value not in [o.get("value") for o in options if isinstance(o, dict)]:
            raise Bad("要從選單選")
        if fill.get("name"):
            tokens.append("{" + str(fill["name"]) + "}")
    else:
        value = None

    def put(a):
        s = str(a)
        if value is not None:
            for t in tokens:
                s = s.replace(t, value)
        return s
    ok, msg, _out = _run_act(vault, [put(a) for a in r["argv"]])
    if ok and isinstance(r.get("after"), list):
        ok2, msg2, _out2 = _run_act(vault, [put(a) for a in r["after"]])
        if not ok2:
            ok, msg = False, msg2
    return 200, {"ok": ok, "message": msg, "undo": None}


def _inferred_move(vault, body):
    aid = _id(body)
    date = _opt(body, "date", _DATE)
    if not date:
        raise Bad("要給日期")
    back = _orig(_item(vault, aid))["date"]
    ok, msg, _out = _run_act(vault, ["agenda", "edit", aid, f"--date={date}"])
    return 200, {"ok": ok, "message": msg, "undo": {"action": "edit", "id": aid, "date": back} if ok and back else None}


# ---------- 「詳細」區塊（#94、D-575）：set、check、comment ----------

def _norm(k, v):
    """比對用的寫法：清單排序（whose 空、team 都算全隊）、數字與字照字串、空的都算 ""。"""
    if k == "whose":
        return ("team",) if v in (None, "", "team", []) else tuple(sorted(v)) if isinstance(v, list) else (str(v),)
    if k == "owner":
        return tuple(sorted(v)) if isinstance(v, list) else () if v in (None, "") else (str(v),)
    if k == "repeat":
        from kb._lib import agenda
        v = agenda.show(v) if isinstance(v, dict) else v  # 存的是 {every, from}，網頁給的是 每月 之類
        return "" if v in (None, "", agenda.NO_REPEAT) else str(v)
    return "" if v is None else str(v)


def _show(k, v):
    n = _norm(k, v)
    if k == "whose":
        return "全隊" if n == ("team",) else "、".join(n)
    return "、".join(n) if isinstance(n, tuple) else n


def _free(v, key, lo, hi, flag=False):
    """自由輸入的字：lo～hi 字；當位置參數傳的不以 - 開頭（不會被當成旗標），--旗標=值 傳的只擋 -- 開頭。"""
    if not isinstance(v, str) or not lo <= len(v.strip()) <= hi or v.strip().startswith("--" if flag else "-"):
        raise Bad(f"{key} 不對")
    return v.strip()


def _names(vault, v, key):
    from kb._lib import people
    members = people.members(vault) if people.multi(vault) else []
    if not isinstance(v, list) or any(not isinstance(n, str) or n not in members for n in v) or len(set(v)) != len(v):
        raise Bad(f"{key} 要從成員選")
    return v


def _tags(v, key):
    from kb._lib import agenda
    if not isinstance(v, list) or any(not isinstance(t, str) for t in v):
        raise Bad(f"{key} 不對")
    return [_free(t, key, 1, agenda.TAG_LEN, flag=True) for t in v]


def _set_check(vault, body):
    """set 的格式先驗（叫 kb 前、比 expect 前）；回 {欄: 值}。"""
    from kb._lib import agenda
    _id(body)
    got = {}
    if "text" in body:
        got["text"] = _free(body["text"], "text", 1, TEXT_MAX, flag=True)
    if "whose" in body:
        w = body["whose"]
        got["whose"] = "team" if w == "team" else _names(vault, w, "whose")
        if got["whose"] == []:
            raise Bad("whose 要勾成員或全隊")
    if "owner" in body:
        got["owner"] = _names(vault, body["owner"], "owner")
    if "repeat" in body:
        if body["repeat"] not in REPEATS:
            raise Bad("repeat 不對")
        got["repeat"] = body["repeat"]
    if "lead_days" in body:
        n = body["lead_days"]
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= LEAD_MAX:
            raise Bad("lead_days 不對")
        got["lead_days"] = n
    if "note" in body:
        n = body["note"]
        if not isinstance(n, str) or len(n) > agenda.NOTE_MAX or n.strip().startswith("--"):
            raise Bad("note 不對")
        got["note"] = n
    for k in ("tag_add", "tag_remove"):
        if k in body:
            got[k] = _tags(body[k], k)
    if not got:
        raise Bad(NOTHING_TO_EDIT)
    return got


def _set(vault, body):
    """「詳細」區塊按「存」：只送跟現在不同的欄位（標籤只送加減）；復原帶改之前的值，原本空的提前天數清不掉、不復原。"""
    aid = _id(body)
    got = _set_check(vault, body)
    it = _item(vault, aid) or {}
    from kb._lib import agenda
    have = {agenda.tag_key(t) for t in it.get("tags") or []}
    args, back = [], {}
    for k in SET_EXPECT:
        if k not in got or _norm(k, got[k]) == _norm(k, it.get(k)):
            continue
        v = got[k]
        flag = "lead-days" if k == "lead_days" else k
        if k == "whose":
            v = "全隊" if v == "team" else ",".join(v)
        elif k == "owner":
            v = ",".join(v) or "無"
        args.append(f"--{flag}={v}")
        old = it.get(k)
        if k == "lead_days" and old is None:
            continue
        back[k] = {"whose": old if isinstance(old, list) and old else "team", "owner": old if isinstance(old, list) else [],
                   "repeat": _norm("repeat", old) or "不重複", "note": old or ""}.get(k, old)
    add = [t for t in got.get("tag_add", []) if agenda.tag_key(t) not in have]
    drop = [t for t in it.get("tags") or [] if agenda.tag_key(t) in {agenda.tag_key(x) for x in got.get("tag_remove", [])}]
    args += [f"--tag={t}" for t in got.get("tag_add", [])] + [f"--untag={t}" for t in got.get("tag_remove", [])]
    if add:
        back["tag_remove"] = add
    if drop:
        back["tag_add"] = drop
    if not args:
        return 200, {"ok": False, "message": NOTHING_TO_EDIT, "undo": None}
    ok, msg, _out = _run_act(vault, ["agenda", "edit", aid] + args)
    return 200, {"ok": ok, "message": msg, "undo": dict({"action": "set", "id": aid}, **back) if ok and back else None}


NOT_YOURS = "只能拿掉自己的留言"
NOT_FOUND = "找不到這件"


class Hidden(Exception):
    """那件不在或這台的人看不到（D-289）：回 404「找不到這件」，不帶那件的內容（裁定 10）。"""


def _seen(vault, aid):
    from kb._lib import agenda
    it = _item(vault, aid)
    if it is None or not agenda.visible(vault, [it]):
        raise Hidden()


def _own(vault, aid, mid, sub=None):
    """多人庫只能拿掉自己的留言（#94 裁定 2）：那則的 by 不是這台的人 → 400；找不到交給 kb 說。單人庫不擋。"""
    from kb._lib import agenda, people
    me = people.me(vault)
    it = _item(vault, aid)
    if me is None or it is None:
        return
    pub = agenda.public(it)
    rows = pub.get("comments") or []
    if sub is not None:
        rows = next((c.get("comments") or [] for c in pub.get("checklist") or [] if c.get("id") == sub), [])
    hit = next((m for m in rows if m.get("id") == mid), None)
    if hit is None or hit.get("by") not in (None, "", me):  # 沒寫作者的舊留言誰都能拿掉（裁定 8）；找不到完全相同的那則不交給 kb（裁定 9）
        raise Bad(NOT_YOURS)


def _check(vault, body):
    """子項（D-552）：一個動作一次送，不比 expect、不給復原。"""
    from kb._lib import agenda
    aid, op = _id(body), body.get("op")
    if op not in CHECK_OPS:
        raise Bad("op 不對")
    args = ["agenda", "check", op, aid]
    if op != "add":
        sub = body.get("sub")
        if not isinstance(sub, str) or not _SUB.fullmatch(sub):
            raise Bad("sub 不對")
        args.append(sub)
    if op in ("add", "edit"):
        args.append(_free(body.get("text"), "text", 1, agenda.SUB_TEXT_MAX))
    elif op == "comment":
        args.append(_free(body.get("text"), "text", 1, COMMENT_MAX))
    elif op == "uncomment":
        mid = body.get("mid")
        if not isinstance(mid, str) or not _MID.fullmatch(mid):
            raise Bad("mid 不對")
        _seen(vault, aid)
        _own(vault, aid, mid, sub=args[-1])
        args.append(mid)
    elif op == "move":
        to = body.get("to")
        if not isinstance(to, int) or isinstance(to, bool) or not 1 <= to <= agenda.SUB_MAX:
            raise Bad("to 不對")
        args.append(f"--to={to}")
    _seen(vault, aid)
    ok, msg, _out = _run_act(vault, args)
    return 200, {"ok": ok, "message": msg, "undo": None}


def _comment(vault, body):
    """進度留言（D-565）：加一則或拿掉一則；不給復原。"""
    aid = _id(body)
    if "remove" in body:
        mid = body["remove"]
        if not isinstance(mid, str) or not _MID.fullmatch(mid):
            raise Bad("remove 不對")
        _seen(vault, aid)
        _own(vault, aid, mid)
        args = ["agenda", "uncomment", aid, mid]
    else:
        args = ["agenda", "comment", aid, _free(body.get("text"), "text", 1, COMMENT_MAX)]
        _seen(vault, aid)
    ok, msg, _out = _run_act(vault, args)
    return 200, {"ok": ok, "message": msg, "undo": None}


ACTIONS = {
    "set": _set,
    "check": _check,
    "comment": _comment,
    "done": _done,
    "reopen": _simple(["agenda", "reopen"]),
    "edit": _edit,
    "add": _add,
    "cancel": _simple(["agenda", "cancel"]),
    "answer": _answer,
    "dismiss": _simple(["pending", "dismiss"]),
    "inferred_ok": _simple(["agenda", "edit"]),
    "inferred_move": _inferred_move,
    "inferred_cancel": _simple(["agenda", "cancel"], lambda aid, body: {"action": "reopen", "id": aid}),
}


# ---------- 傳檔進暫存區 ----------

def safe_name(name):
    """網頁給的檔名去掉路徑與 Windows 不收的字元；空的用「上傳的檔」。"""
    text = str(name or "").replace("\\", "/").split("/")[-1]
    text = _BAD_NAME.sub("", text).strip().strip(".").strip()
    if not text:
        return UPLOAD_NAME
    stem, ext = os.path.splitext(text)
    if stem.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        stem = f"{UPLOAD_NAME} {stem}"
    return (stem[:120] or UPLOAD_NAME) + ext[:20]


def _conflict(payload):
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("conflict")) or any(isinstance(i, dict) and i.get("result") == "conflict"
                                                for i in payload.get("items") or [])


def _upload(handler, vault, params):
    if not _willy_ok(handler):
        return
    n = _length(handler, UPLOAD_MAX)
    if n is None:
        return
    name = safe_name(params.get("name"))
    folder = Path(UPLOAD_ROOT) / secrets.token_hex(8)
    try:
        folder.mkdir(parents=True)
        tmp = folder / name
        left = n
        with open(tmp, "wb") as f:
            while left > 0:
                chunk = handler.rfile.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            _error(handler, 400, "檔沒傳完")
            return
        stem = os.path.splitext(name)[0]
        args = ["intake", str(tmp), "--json"]
        for i in range(UPLOAD_TRIES + 1):
            code, out, err = run_kb(vault, args, via=True)
            payload = _parse(out)
            if code == 3 and _conflict(payload) and i < UPLOAD_TRIES:
                args = ["intake", str(tmp), f"--title={stem} {i + 2}", "--json"]
                continue
            break
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    ok, msg = outcome(code, out, err)
    res = dict(payload) if isinstance(payload, dict) else {}
    items = [i for i in res.get("items") or [] if isinstance(i, dict)]
    res.update(ok=ok, message=UPLOAD_OK if ok else (next((i.get("said") for i in items if i.get("said")), None) or msg))
    have = next((i.get("path") for i in items if i.get("result") in ("have", "reading") and i.get("path")), None) if ok else None
    if have:  # 內容一樣的收過了：沒有放進暫存區，不說送出了（B-901）
        res.update(have=have, message=UPLOAD_HAVE.format(where=have))
        _tell_chat(handler, CHAT_HAVE.format(name=name, where=have))
    elif ok:
        _tell_chat(handler, CHAT_UPLOADED.format(n=1, names=name))
    _json(handler, 200, res)


def _vaults(handler):
    """GET /api/vaults（D-581 之 3）：[{v, name（資料夾名）, color, me, main}]，只列出現在網頁的庫，照清單順序；顏色沒記過的照色盤給；
    main：★ 記在主機的那個（#105 第 8 條；沒記過或不在清單上都是 false，網頁照瀏覽器存的）。"""
    from kb._lib import people, web_machine
    found = handler.server.vaults()
    cols = web_machine.colors(list(found))
    star = web_machine.main_vault()
    out = []
    for v, vault in found.items():
        try:
            me = people.me(vault)
        except Exception:  # noqa: BLE001  讀不到 null
            me = None
        out.append({"v": v, "name": Path(vault).name, "color": cols[v], "me": me, "main": v == star})
    _json(handler, 200, out)


def _vault_color(handler):
    """POST /api/vaults/color {v, color}（D-581 之 3，題二）：顏色只收固定色盤裡的；庫要是出現在網頁的，不然 404 no_vault。"""
    from kb._lib import web_machine
    got = _body(handler)
    if got is None:
        return
    body = got["data"]
    v = body.get("v") if isinstance(body, dict) else None
    color = body.get("color") if isinstance(body, dict) else None
    if not isinstance(color, str) or color not in web_machine.PALETTE or not isinstance(v, str):
        _error(handler, 400, "顏色要是色盤裡的")
        return
    if v not in handler.server.vaults():
        _error(handler, 404, "no_vault")
        return
    try:
        web_machine.set_color(v, color)
    except NotSaved:
        _error(handler, 503, NOT_SAVED)
        return
    _json(handler, 200, {"ok": True})


def _vault_main(handler):
    """POST /api/vaults/main {v}（#105 第 8 條）：★ 記到整台網頁設定；庫要是出現在網頁的，不然 404 no_vault。"""
    from kb._lib import web_machine
    got = _body(handler)
    if got is None:
        return
    body = got["data"]
    v = body.get("v") if isinstance(body, dict) else None
    if not isinstance(v, str) or not v:
        _error(handler, 400, "要帶 v")
        return
    if v not in handler.server.vaults():
        _error(handler, 404, "no_vault")
        return
    try:
        web_machine.set_main(v)
    except NotSaved:
        _error(handler, 503, NOT_SAVED)
        return
    _json(handler, 200, {"ok": True})


def _tell_chat(handler, text):
    """上傳後在那個庫的對話送一句；小伺服器有 chat 才送（測試用的假伺服器可能沒有）。"""
    chat_of = getattr(handler.server, "chat", None)
    if not callable(chat_of):
        return
    try:
        chat_of(handler.v, handler.vault).send(text)
    except Exception as e:  # noqa: BLE001  送不出去不影響上傳的結果
        from kb._lib import ledger
        ledger.log_error(handler.vault, f"上傳後送對話沒成：{type(e).__name__}: {str(e)[:150]}", source="web")


# ---------- 隨手記 ----------

def _note_bytes(vault):
    p = machine.at(vault, NOTE_REL)
    try:
        return p.read_bytes()
    except FileNotFoundError:
        return b""


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _note_get(handler, vault, params):
    raw = _note_bytes(vault)
    _json(handler, 200, {"text": raw.decode("utf-8", "replace"), "base": _sha(raw)})


def _note_post(handler, vault, params):
    """整頁寫回 系統/隨手記.md（照外掛）；base 是她打開時讀到的 sha256，跟現在的不一樣 → 409，不蓋掉 AI 或別台剛改的。
    帶 append 的（手機離線時記的，第 4 份）只在檔尾加一行。"""
    from kb._lib.io import write_text_atomic
    got = _body(handler)
    if got is None:
        return
    body = got["data"]
    if isinstance(body, dict) and "append" in body:
        _note_append(handler, vault, body)
        return
    if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not isinstance(body.get("base"), str):
        _error(handler, 400, "要有 text 與 base")
        return
    with _lock:
        raw = _note_bytes(vault)
        if _sha(raw) != body["base"]:
            _json(handler, 409, {"ok": False, "message": NOTE_CONFLICT, "text": raw.decode("utf-8", "replace"), "base": _sha(raw)})
            return
        p = machine.at(vault, NOTE_REL)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(p, body["text"])
        new = _note_bytes(vault)
    _json(handler, 200, {"ok": True, "base": _sha(new)})


def _note_append(handler, vault, body):
    text, at = body.get("append"), body.get("at")
    if not isinstance(text, str) or not text.strip() or len(text) > NOTE_APPEND_MAX:
        _error(handler, 400, "append 要是一句話")
        return
    if not isinstance(at, str) or not at.strip() or len(at) > 40:
        _error(handler, 400, "要有 at（記的時間）")
        return
    line = NOTE_APPEND.format(text=" ".join(text.split()), at=" ".join(at.split()))
    p = machine.at(vault, NOTE_REL)
    with _lock:
        raw = _note_bytes(vault)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "ab") as f:  # 只接在最後，不整份覆蓋
            f.write((b"\n" if raw and not raw.endswith(b"\n") else b"") + line.encode("utf-8") + b"\n")
        new = _note_bytes(vault)
    _json(handler, 200, {"ok": True, "base": _sha(new)})
