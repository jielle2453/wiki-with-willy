"""整台網頁伺服器的 /mcp：給 Claude Duet 自訂連接器（#104，D-587；spike B-785 改寫）。只用標準函式庫。

MCP Streamable HTTP，只回 JSON、不開 SSE、不發 session。登入在 web.py：經通道來的要 Access 簽章、email 在名單（D-558）。
開放範圍＝整台 web.json 的 "mcp"（kb web mcp on|off），每次請求現讀，off 立即生效；跟網頁的勾選無關（D-587 之 2）。
只讀三個（agenda、find、read_card）：vault 可省，不給就查全部開放的庫、每筆標 vault；讀法與過濾同網頁
（日程 agenda.visible＝全隊的＋這台的人的，D-289；讀卡 web_pages.resolve_page 擋 Z7／Z10／Z11／Z13 與憑證檔）。
寫入五個（agenda_done／move／add／assign／undo）：vault 必填；走 /api/act 同一套（web_pages.act：鎖、忙時 503 只在寫之前、
寫過一部分回「只改了一部分」），kb 帶 --via duet（回合、日誌、versions 標 Duet）。
退回（D-587 之 5）：每筆寫入記一張退回單在那庫的 .system/local/web/duet-undo.json（反向動作＋寫完當下那件的樣子），
回 undo 代號；agenda_undo 退指定那一筆，那件之後被改過（跟寫完當下不同）就不退、回說明；退過的單拿掉。
"""
import json
import re
import secrets
from datetime import datetime
from pathlib import Path

from kb._lib import web_machine, web_pages
from kb._lib.io import FileLock, read_json, write_json_atomic
from kb._lib import machine

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
BODY_MAX = 64 * 1024
TEXT_MAX = 60 * 1024  # 一次回的字上限（連接器一個結果最多約 25,000 tokens）
UNDO_REL = ".system/local/web/duet-undo.json"
UNDO_KEEP = 200
SNAP_KEYS = ("date", "start", "time", "status", "owner")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FID = re.compile(r"^f-[0-9a-f]{8}$")
_AID = re.compile(r"^a-[0-9a-f]{8}$")
_TIME = re.compile(r"^\d{2}:\d{2}$")
_UNDO = re.compile(r"^u-[0-9a-f]{12}$")
KINDS = web_pages.KINDS
RW = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
RO = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}

NOT_OPEN = "這個庫沒開給 Duet：{v}"
NEED_VAULT = "寫入要給 vault（庫代號）"
NO_UNDO = "這個退回代號不在了（退過了，或不是這個庫的）"
CHANGED_SINCE = "沒退：「{text}」之後又被改過（現在{now}），退回會蓋掉後來改的；要改成什麼直接說"
NOW_LABEL = (("date", "日期"), ("start", "開始"), ("time", "時間"), ("status", "狀態"), ("owner", "負責人"))
STATUS_WORD = {"open": "還沒做", "done": "完成", "cancelled": "取消"}
CANT_UNDO = "（這次改的沒辦法自動退回）"
ALREADY_DONE = "「{text}」本來就完成了，沒動"
ALREADY_CANCELLED = "「{text}」已經取消了，沒動"
SINGLE = "這個知識庫只有一個人，不能指派"
NOT_FOUND_CARD = "找不到這張卡，或這張不給讀"

_VAULT = {"type": "string", "description": "庫代號；不給就查全部開放的庫"}
_VAULT_W = {"type": "string", "description": "庫代號（必填）"}
_ID = {"type": "string", "description": "日程編號 a-xxxxxxxx"}

TOOLS = [
    {"name": "agenda", "title": "看日程",
     "description": "列日程（到期、會議、提醒、期間），每筆標 vault。可篩日期範圍與負責人；預設只列還沒做完的。",
     "inputSchema": {"type": "object", "properties": {
         "vault": _VAULT,
         "from": {"type": "string", "description": "從哪天起 YYYY-MM-DD（含）"},
         "to": {"type": "string", "description": "到哪天 YYYY-MM-DD（含）"},
         "owner": {"type": "string", "description": "負責人名字（多人共用的庫才有）"},
         "include_done": {"type": "boolean", "description": "連做完、取消的也列"}}},
     "annotations": RO},
    {"name": "find", "title": "找卡",
     "description": "用一串字找檔案卡與綜合卡，例：「信義王 報價 上個月」。每筆標 vault，回卡號、標題、卡型、日期與 card_path。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT, "query": {"type": "string"}}, "required": ["query"]},
     "annotations": RO},
    {"name": "read_card", "title": "讀卡",
     "description": "讀一張卡的全文（Markdown）。給卡號 f-xxxxxxxx，或 find 回的 card_path（連同那筆的 vault）。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT, "id": {"type": "string"}, "path": {"type": "string"}}},
     "annotations": RO},
    {"name": "agenda_done", "title": "日程標完成", "description": "把一條日程記成完成。回 undo（退回代號）。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT_W, "id": _ID}, "required": ["vault", "id"]},
     "annotations": RW},
    {"name": "agenda_move", "title": "日程改日期", "description": "改一條日程的日期（可連時間、開始日）。回 undo。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT_W, "id": _ID, "date": {"type": "string"},
                     "time": {"type": "string", "description": "HH:MM"}, "start": {"type": "string"}},
                     "required": ["vault", "id", "date"]}, "annotations": RW},
    {"name": "agenda_add", "title": "新增日程", "description": "加一條日程。kind：到期、會議、提醒、期間（期間要 start）。回 undo。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT_W, "kind": {"type": "string", "enum": list(KINDS)},
                     "date": {"type": "string"}, "text": {"type": "string"}, "time": {"type": "string"},
                     "start": {"type": "string"}, "owner": {"type": "string", "description": "負責人，逗號分開"}},
                     "required": ["vault", "kind", "date", "text"]}, "annotations": RW},
    {"name": "agenda_assign", "title": "指派負責人", "description": "改一條日程的負責人（成員名字，逗號分開；「無」是清空）。回 undo。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT_W, "id": _ID, "owner": {"type": "string"}},
                     "required": ["vault", "id", "owner"]}, "annotations": RW},
    {"name": "agenda_undo", "title": "退回一筆",
     "description": "用寫入工具回的 undo 代號退回那一筆（哪一筆都可以，不限最近）；那件之後又被改過就不退。",
     "inputSchema": {"type": "object", "properties": {"vault": _VAULT_W, "undo": {"type": "string"}},
                     "required": ["vault", "undo"]},
     "annotations": {**RW, "destructiveHint": True}},
]


class ToolError(Exception):
    """給連接器看的錯（isError 的結果，不是協定錯）。"""


def opened():
    """{代碼: Path}：現在開給 Duet 的庫。"""
    return dict(web_machine.mcp_vaults())


def handle(handler):
    """web.py 收到 POST /mcp（登入已過、至少一個庫開著）時叫；回應自己送。"""
    ctype = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/json":  # 網頁表單、text/plain 送不出這個（不先問就能跨站送的只有那幾種）
        web_pages._drain(handler)
        return _send(handler, 415, None)
    size = handler.headers.get("Content-Length")
    if not (size or "").isdigit() or int(size) > BODY_MAX:
        web_pages._drain(handler)
        return _send(handler, 413 if (size or "").isdigit() else 411, None)
    try:
        msg = json.loads(handler.rfile.read(int(size)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _send(handler, 400, _err(None, -32700, "Parse error"))
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _send(handler, 400, _err(None, -32600, "Invalid Request"))
    if "id" not in msg:  # 通知（notifications/initialized 等）
        return _send(handler, 202, None)
    return _send(handler, 200, dispatch(msg))


def dispatch(msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params")
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        want = params.get("protocolVersion")
        keys = "、".join(opened()) or "（沒有）"
        return _ok(mid, {"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                         "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": {"name": "willy", "version": _version()},
                         "instructions": f"willy 知識庫：看日程、找卡、讀卡；日程可以標完成、改日期、新增、指派，"
                                         f"每筆寫入回 undo 代號可退回。開放的庫：{keys}。"})
    if method == "ping":
        return _ok(mid, {})
    if method == "tools/list":
        return _ok(mid, {"tools": TOOLS})
    if method == "tools/call":
        fn = CALLS.get(params.get("name"))
        if fn is None:
            return _err(mid, -32602, "Unknown tool")
        args = params.get("arguments")
        try:
            data = fn(args if isinstance(args, dict) else {})
        except ToolError as e:
            return _tool(mid, str(e), True)
        except web_pages.Busy:
            return _tool(mid, web_pages.BUSY, True)
        except web_pages.Bad as e:
            return _tool(mid, str(e), True)
        except web_pages.Hidden:
            return _tool(mid, web_pages.NOT_FOUND, True)
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        if len(text) > TEXT_MAX:
            text = text[:TEXT_MAX] + "\n…（太長，後面截掉了）"
        return _tool(mid, text, isinstance(data, dict) and data.get("ok") is False)
    return _err(mid, -32601, "Method not found")


def _version():
    from kb._lib import web
    return web._version()


# ---------- 選庫 ----------

def _pick(a, need):
    """[(代碼, Path)]：給了 vault 只那一個（沒開放丟 ToolError）；沒給 need 丟錯、不然全部開放的。"""
    v, open_ = a.get("vault"), opened()
    if v in (None, ""):
        if need:
            raise ToolError(NEED_VAULT)
        return list(open_.items())
    if not isinstance(v, str) or v not in open_:
        raise ToolError(NOT_OPEN.format(v=str(v)[:80]))
    return [(v, open_[v])]


def _read_json(vault, args):
    code, out, err = web_pages.read_kb(vault, args)
    got = web_pages._parse(out) if code == 0 else None
    if not isinstance(got, dict):
        raise ToolError(web_pages.outcome(code, out, err)[1] if code else "沒做成：回的看不懂")
    return got


# ---------- 只讀 ----------

def agenda_tool(a):
    from kb._lib import agenda
    lo, hi, owner = a.get("from"), a.get("to"), a.get("owner")
    for v in (lo, hi):
        if v is not None and (not isinstance(v, str) or not _DATE.match(v)):
            raise ToolError("日期要寫成 YYYY-MM-DD")
    out, bad = [], []
    picked = _pick(a, False)
    for key, vault in picked:
        try:
            got = _read_json(vault, ["agenda", "list", "--all", "--json"])
        except ToolError as e:
            if len(picked) == 1:
                raise
            bad.append({"vault": key, "error": str(e)})  # 一個庫讀不到不擋別的庫
            continue
        items = _visible(vault, [i for i in got.get("items") or [] if isinstance(i, dict)])
        for i in items:
            if not a.get("include_done") and i.get("status") != "open":
                continue
            end, begin = i.get("date") or "", i.get("start") or i.get("date") or ""
            if lo and end < lo or hi and begin > hi:
                continue
            if owner and owner not in (i.get("owner") or []):
                continue
            row = {"vault": key}  # 歷程、前後關係會帶別人私人件的字，不給
            row.update({k: i.get(k) for k in ("id", "kind", "start", "date", "time", "text", "entities", "status",
                                              "owner", "priority") if i.get(k) not in (None, [], "")})
            out.append(row)
    out.sort(key=lambda r: (r.get("date") or "", r.get("time") or ""))
    return dict({"items": out, "count": len(out)}, **({"unreadable": bad} if bad else {}))


def find_tool(a):
    q = a.get("query")
    if not isinstance(q, str) or not q.strip():
        raise ToolError("要給 query")
    q = q.strip()[:200]
    files, ents, bad = [], [], []
    picked = _pick(a, False)
    for key, vault in picked:
        code, out, err = web_pages.run_kb(vault, ["find", "--json", "--", q] if q.startswith("-") else ["find", "--json", q])
        got = web_pages._parse(out) if code == 0 else None
        if not isinstance(got, dict):
            said = web_pages.outcome(code, out, err)[1] if code else "沒做成：找卡回的看不懂"
            if len(picked) == 1:
                raise ToolError(said)
            bad.append({"vault": key, "error": said})
            continue
        for f in got.get("files") or []:
            if isinstance(f, dict):
                f.pop("open", None)  # 主機上的原檔路徑不給外面
                files.append({"vault": key, **f})
        rows = [e for e in got.get("entities") or [] if isinstance(e, dict)]
        web_pages._entity_paths(vault, rows)
        ents += [{"vault": key, **e} for e in rows]
    return dict({"query": q, "entities": ents, "files": files, "total": len(files)}, **({"unreadable": bad} if bad else {}))


def read_card_tool(a):
    rel, fid = a.get("path"), a.get("id")
    if isinstance(fid, str) and fid.strip():
        if not _FID.match(fid.strip()):
            raise ToolError("卡號要像 f-1234abcd")
        for key, vault in _pick(a, False):
            code, out, _err = web_pages.read_kb(vault, ["lookup", "--id", fid.strip(), "--json"])
            got = web_pages._parse(out) if code == 0 else None
            if isinstance(got, dict) and isinstance(got.get("card_path"), str):
                return _card(key, vault, got["card_path"])
        raise ToolError(NOT_FOUND_CARD)
    if not isinstance(rel, str) or not rel.strip():
        raise ToolError("要給 id 或 path")
    vs = _pick(a, False)
    for key, vault in vs:
        if web_pages.resolve_page(vault, rel) is not None:
            return _card(key, vault, rel)
    raise ToolError(NOT_FOUND_CARD)


def _card(key, vault, rel):
    got = web_pages.resolve_page(vault, rel)
    if got is None:
        raise ToolError(NOT_FOUND_CARD)
    target, rel = got
    try:
        with open(target, "rb") as f:
            text = f.read(web_pages.PAGE_MAX).decode("utf-8-sig", "replace").replace("\r\n", "\n")
    except OSError:
        raise ToolError(NOT_FOUND_CARD) from None
    return f"<!-- {key}: {rel} -->\n{text}"


# ---------- 寫入 ----------

def _need(a, key, rx, what):
    v = a.get(key)
    if not isinstance(v, str) or not rx.match(v.strip()):
        raise ToolError(f"{key} 要{what}")
    return v.strip()


def _text(a, key, limit=200):
    v = a.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > limit or "\n" in v:
        raise ToolError(f"{key} 要一行字（{limit} 字內）")
    return v.strip()


def _snap(it):
    return {k: web_pages._norm(k, (it or {}).get(k)) for k in SNAP_KEYS}


def _undo_path(vault):
    return machine.at(vault, UNDO_REL)


def _undo_edit(vault, fn):
    p = _undo_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p.with_name(p.name + ".lock")):
        try:
            data = read_json(p)
        except (OSError, ValueError):
            data = None
        data = data if isinstance(data, dict) else {}
        got = fn(data)
        write_json_atomic(p, data)
        return got


def _record(vault, aid, back):
    """寫成了（在 act 的鎖裡叫）：記退回單（反向動作＋那件現在的樣子），回代號。"""
    code = "u-" + secrets.token_hex(6)
    snap = {k: list(v) if isinstance(v, tuple) else v for k, v in _snap(web_pages._item(vault, aid)).items()}

    def fn(data):
        data[code] = {"id": aid, "back": back, "after": snap, "at": datetime.now().isoformat(timespec="seconds")}
        for old in list(data)[:-UNDO_KEEP]:
            data.pop(old, None)
    _undo_edit(vault, fn)
    return code


def _visible(vault, items):
    """私人件照網頁（agenda.visible，看 people.me）；多人庫沒設這台的人時只給全隊的（裁定 3，網頁那邊是全給）。"""
    from kb._lib import agenda, people
    if people.multi(vault) and people.me(vault) is None:
        return [i for i in items if i.get("whose") in (None, people.TEAM, [], "")]
    return agenda.visible(vault, items)


def _seen(vault, aid):
    it = web_pages._item(vault, aid)
    if it is None or not _visible(vault, [it]):
        raise web_pages.Hidden()


def _write(a, body, aid=None, check=None, do=None):
    """走 /api/act 同一套、--via duet；回 {ok, message, undo}。check 同 web_pages.act（鎖裡、寫之前）。"""
    key, vault = _pick(a, True)[0]
    if aid:
        _seen(vault, aid)
    got = {}

    def after(v, res):  # 鎖裡記退回單：快照不會混進別人剛改的
        back = res.get("undo")
        target = aid or (back or {}).get("id")
        if back and target:
            try:
                got["undo"] = _record(v, target, back)
            except Exception as e:  # noqa: BLE001  已經寫了：照回成功，只是沒有退回代號（不丟 500 讓 Duet 重試寫兩次）
                from kb._lib import ledger
                ledger.log_error(v, f"Duet 退回單記不下來：{type(e).__name__}: {str(e)[:150]}", source="web")
    status, res = web_pages.act(vault, body, via="duet", check=check, after=after, do=do)
    if status == 503:
        raise web_pages.Busy()
    out = {"ok": bool(res.get("ok")), "vault": key, "message": res.get("message") or ""}
    if out["ok"]:
        out["undo"] = got.get("undo")
        if out["undo"] is None and not res.get("nothing") and not (body.get("action") == "add" and res.get("undo") is None):
            out["message"] += CANT_UNDO
    return out


def done_tool(a):
    aid = _need(a, "id", _AID, "像 a-1234abcd")

    def check(v):  # 本來就完成（或取消）了：不叫 kb、不記退回單（裁定 4）
        it = web_pages._item(v, aid)
        if it is not None and it.get("status") in ("done", "cancelled"):
            said = ALREADY_DONE if it["status"] == "done" else ALREADY_CANCELLED
            return 200, {"ok": True, "nothing": True, "undo": None, "message": said.format(text=it.get("text") or aid)}
        return None
    return _write(a, {"action": "done", "id": aid}, aid, check)


def move_tool(a):
    aid = _need(a, "id", _AID, "像 a-1234abcd")
    body = {"action": "edit", "id": aid, "date": _need(a, "date", _DATE, "YYYY-MM-DD")}
    if a.get("time"):
        body["time"] = _need(a, "time", _TIME, "HH:MM")
    if a.get("start"):
        body["start"] = _need(a, "start", _DATE, "YYYY-MM-DD")
    return _write(a, body, aid, do=_move)


EDIT_KEYS = ("date", "start", "time")


def _move(vault, body):
    """改日期（鎖裡）：只送跟原本不同的；退回單改回原值，原本沒有的時間、開始日用 --clear-*（裁定 8，網頁的 _edit 不改，B-798）。"""
    aid = body["id"]
    orig = web_pages._orig(web_pages._item(vault, aid))
    keys = [k for k in EDIT_KEYS if body.get(k) and body[k] != orig[k]]
    if not keys:
        return 200, {"ok": False, "message": web_pages.NOTHING_TO_EDIT, "undo": None}
    ok, msg, _out = web_pages._run_act(vault, ["agenda", "edit", aid] + [f"--{k}={body[k]}" for k in keys])
    back = {"action": "move_back", "id": aid, "set": {k: orig[k] for k in keys if orig[k]},
            "clear": [k for k in keys if not orig[k]]}
    return 200, {"ok": ok, "message": msg, "undo": back if ok else None}


def _move_back(vault, body):
    ok, msg, _out = web_pages._run_act(vault, ["agenda", "edit", body["id"]] + [f"--{k}={v}" for k, v in body["set"].items()]
                                       + [f"--clear-{k}" for k in body["clear"]])
    return 200, {"ok": ok, "message": msg, "undo": None}


def _owners(a):
    raw = _text(a, "owner", 100)
    return [] if raw == "無" else [n.strip() for n in re.split("[,，、]", raw) if n.strip()]


def add_tool(a):
    if a.get("kind") not in KINDS:
        raise ToolError("kind 只收 到期、會議、提醒、期間")
    body = {"action": "add", "kind": a["kind"], "date": _need(a, "date", _DATE, "YYYY-MM-DD"), "text": _text(a, "text")}
    if a.get("time"):
        body["time"] = _need(a, "time", _TIME, "HH:MM")
    if a.get("start"):
        body["start"] = _need(a, "start", _DATE, "YYYY-MM-DD")
    if a.get("owner"):
        _multi(a)
        body["owner"] = _owners(a)
    return _write(a, body)


def _multi(a):
    from kb._lib import people
    if not people.multi(_pick(a, True)[0][1]):
        raise ToolError(SINGLE)


def assign_tool(a):
    aid = _need(a, "id", _AID, "像 a-1234abcd")
    _multi(a)
    return _write(a, {"action": "set", "id": aid, "owner": _owners(a)}, aid)


def undo_tool(a):
    key, vault = _pick(a, True)[0]
    code = _need(a, "undo", _UNDO, "是寫入工具回的 undo 代號")
    rec = _undo_edit(vault, lambda d: d.get(code))
    if not isinstance(rec, dict) or not isinstance(rec.get("back"), dict) or not isinstance(rec.get("id"), str):
        raise ToolError(NO_UNDO)
    aid = rec["id"]
    _seen(vault, aid)
    after = {k: tuple(v) if isinstance(v, list) else v for k, v in (rec.get("after") or {}).items()}

    def check(v):  # 鎖裡、寫之前：那件跟寫完當下不同就不退
        it = web_pages._item(v, aid)
        if it is None or _snap(it) != after:
            return 409, {"ok": False, "message": CHANGED_SINCE.format(text=(it or {}).get("text") or aid, now=_now(it)), "undo": None}
        return None
    back = dict(rec["back"])
    do = None
    if back.get("action") == "move_back":
        if (not isinstance(back.get("set"), dict) or not isinstance(back.get("clear"), list)
                or any(k not in EDIT_KEYS for k in [*back["set"], *back["clear"]])):
            raise ToolError(NO_UNDO)
        do = _move_back
    status, res = web_pages.act(vault, back, via="duet", check=check, do=do)
    if status == 503:
        raise web_pages.Busy()
    if not res.get("ok"):
        raise ToolError(res.get("message") or "沒退成")  # 一句話，跟其他錯誤一樣（裁定 9）
    _undo_edit(vault, lambda d: d.pop(code, None))
    return {"ok": True, "vault": key, "message": res.get("message") or ""}


def _now(it):
    """那件現在的樣子，一句：「：日期 2026-12-28、時間 14:00、狀態 還沒做」；不在了寫「：已經不在日程上」。"""
    if it is None:
        return "：已經不在日程上"
    bits = []
    for k, label in NOW_LABEL:
        v = it.get(k)
        if k == "status":
            v = STATUS_WORD.get(v, v)
        elif isinstance(v, list):
            v = "、".join(v)
        if v:
            bits.append(f"{label} {v}")
    return "：" + "、".join(bits) if bits else ""


CALLS = {"agenda": agenda_tool, "find": find_tool, "read_card": read_card_tool, "agenda_done": done_tool,
         "agenda_move": move_tool, "agenda_add": add_tool, "agenda_assign": assign_tool, "agenda_undo": undo_tool}


# ---------- JSON-RPC ----------

def _tool(mid, text, error):
    return _ok(mid, {"content": [{"type": "text", "text": text}], "isError": bool(error)})


def _ok(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _send(handler, code, obj):
    body = b"" if obj is None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    if obj is not None:
        handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if body:
        handler.wfile.write(body)
