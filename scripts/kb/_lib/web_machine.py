"""整台電腦一個網頁伺服器的設定（#100 題一，D-581 之 1、3、8）。

~/.wiki-with-willy/web.json（跟 vaults.json 同夾，鎖裡讀改寫）：{"schema": 1, "on", "port", "colors": {代碼: 色},
手機那幾欄（public_host、access_*、cf_*，名字同 0.57 以前各庫的 web.json）, "migrated": 日期, "public_from": 搬手機設定的那個庫}。
各庫 .system/local/web.json 只留 {"on": bool}：這個庫要不要出現在網頁。
listed() 列出現在網頁的庫：清單裡、資料夾還在、是知識庫、on（不在的、不是知識庫的跳過，B-790、B-791 的測試庫也是這樣略過）。
migrate() 第一次起新伺服器或 kb web ensure 時跑一次，照決策 8 把各庫舊的 web.json 搬過來，做完記 migrated 不重跑。
"""
import os
import time
from datetime import date
from pathlib import Path

from kb._lib import vaults
from kb._lib.io import NotSaved, edit_json, settled, write_json_atomic
from kb._lib import machine

SCHEMA = 1
DEFAULT_PORT = 47831
VAULT_REL = ".system/local/web.json"
PUBLIC_KEYS = ("public_host", "access_team", "access_aud", "cf_account", "cf_app", "cf_policy")
ALLOW_KEYS = ("access_emails", "access_domains", "access_revoked")
PALETTE = ("#3b82f6", "#ef4444", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#14b8a6", "#64748b")
CHOOSE_KEY = "web_public_choose"
CHOOSE_TEXT = "好幾個知識庫都設過手機網址（{hosts}），手機先用 {first}；請服務人員選一個留下（kb web public --host …）"


def path():
    return vaults.path().with_name("web.json")


def read(strict=False):
    """沒有檔回 {}。讀不到、讀不懂先重讀（io.settled）；還是不行回 {}，strict 時丟 OSError（讀不到不是關，B-901）。"""
    try:
        data, bad = settled(path(), lambda d: isinstance(d, dict))
        if bad:
            raise OSError(f"{path().name} 讀不懂")
    except OSError:
        if strict:
            raise
        return {}
    return data or {}


def update(fn):
    """鎖裡讀、fn(data) 改、寫回；回寫進去的 data。讀不到、寫不進、等不到鎖丟 NotSaved，設定沒動（B-896）。"""
    def change(data):
        data = data or {}
        fn(data)
        data["schema"] = SCHEMA
        return data
    new, kept, day = edit_json(path(), change, lambda d: isinstance(d, dict), lambda: vaults.broken_copy(path()), vaults.lock_of(path()))
    if kept:
        from kb._lib import ledger
        ledger.rebuilt(None, "這台電腦的網頁設定（連接埠、手機網址，可能要重新設）", "web.json", kept, day, "web")
    return new


def update_quiet(fn):
    """程式自己記的（沒接上的時間、顏色）：這次沒存成只記一行，不擋畫面，下次再記。沒存成回 None。"""
    try:
        return update(fn)
    except NotSaved as e:
        _log(None, str(e))
        return None


def _log(vault, text):
    from kb._lib import ledger
    ledger.log_error(vault, text, source="web")


# ---------- 各庫的開關 ----------

def vault_switch(vault):
    """庫自己的 web.json（舊的整份或新的 {"on"}）；沒有或讀不懂回 {}。"""
    try:
        return settled(machine.at(vault, VAULT_REL), lambda d: isinstance(d, dict))[0] or {}
    except OSError:
        return {}


def vault_on(vault):
    return vault_switch(vault).get("on") is True


def set_vault_on(vault, on):
    p = machine.at(vault, VAULT_REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(p, {"on": bool(on)})


# ---------- 開給 Duet 的庫（#104，D-587 之 2）----------

def mcp_keys(data=None):
    """整台 web.json 的 "mcp": {代碼: true}：開給 Duet（/mcp）的庫，跟網頁的勾選無關。"""
    got = (read() if data is None else data).get("mcp")
    return {k for k, v in got.items() if v is True} if isinstance(got, dict) else set()


def set_mcp(key, on):
    def fn(d):
        got = d.get("mcp") if isinstance(d.get("mcp"), dict) else {}
        got.pop(key, None)
        if on:
            got[key] = True
        d["mcp"] = got
    update(fn)


def mcp_vaults():
    """[(代碼, Path)]：present() 裡開給 Duet 的（每次現讀，off 立即生效）。"""
    keys = mcp_keys()
    return [(k, p) for k, p in present() if k in keys] if keys else []


def is_vault(p):
    """p 本身是知識庫（往上找到外層的庫不算）。"""
    from kb._lib import vault_find
    try:
        found = vault_find.find_vault(str(p))
    except OSError:
        return False
    return found is not None and os.path.normcase(os.path.realpath(found)) == os.path.normcase(os.path.realpath(p))


def present():
    """[(代碼, Path)]：清單裡開場登記過、資料夾還在、是知識庫的（照清單順序，同一個只算一次；#103）。"""
    out, seen = [], set()
    for item in vaults.registered():
        k = vaults.key(item["path"])
        if k in seen:
            continue
        seen.add(k)
        p = Path(os.path.realpath(item["path"]))
        if p.is_dir() and is_vault(p):
            out.append((k, p))
    return out


def listed():
    """出現在網頁的庫 [(代碼, Path)]：present() 裡 on 的。"""
    return [(k, p) for k, p in present() if vault_on(p)]


AWAY_DAYS = 90  # 裁定 10：沒接上超過這麼久的庫當 off


def _drive_there(p):
    return p.is_dir() or Path(p.anchor).exists()


def unreachable(now=None):
    """清單裡磁碟代號本身不在的（外接碟、網路磁碟沒接上）：裡面的庫開不開看不到，不當成關。
    第一次看到沒接上記在 away_since；接回來就清；沒接上超過 AWAY_DAYS 天的不算（當 off，裁定 10）。"""
    now = time.time() if now is None else now
    gone, back = {}, []
    for item in vaults.registered():
        p = Path(item["path"])
        if not p.drive:  # 沒有磁碟代號：不算沒接上
            continue
        (back.append(vaults.key(p)) if _drive_there(p) else gone.__setitem__(vaults.key(p), p))
    since = read().get("away_since")
    since = since if isinstance(since, dict) else {}
    want = {k: since.get(k, now) for k in gone}
    if want != since:
        update_quiet(lambda d: d.__setitem__("away_since", want))
    return [p for k, p in gone.items() if now - want[k] <= AWAY_DAYS * 86400]


def first_vault():
    """機器層的待處理與錯誤記在哪個庫：清單裡第一個還在的庫（裁定 2）；沒有回 None。"""
    got = present()
    return got[0][1] if got else None


# ---------- 顏色 ----------

def colors(keys):
    """{代碼: 色}；沒記過的照 PALETTE 依序給沒用過的（用完再輪），寫回機器設定。"""
    have = read().get("colors")
    have = have if isinstance(have, dict) else {}
    if all(isinstance(have.get(k), str) for k in keys):
        return {k: have[k] for k in keys}

    def fill(data):
        c = data.get("colors") if isinstance(data.get("colors"), dict) else {}
        for k in keys:
            if not isinstance(c.get(k), str):
                used = set(c.values())
                free = [x for x in PALETTE if x not in used]
                c[k] = free[0] if free else PALETTE[len(c) % len(PALETTE)]
        data["colors"] = c
    got = update_quiet(fill)
    if got is None:  # 沒存成：這次先照同一套算法給
        got = {"colors": dict(have)}
        fill(got)
    return {k: got["colors"][k] for k in keys}


def set_color(v, color):
    """她改了某個庫的顏色（題二）：呼叫端已確認 color 在 PALETTE 裡。"""
    def fill(data):
        c = data.get("colors") if isinstance(data.get("colors"), dict) else {}
        c[v] = color
        data["colors"] = c
    update(fill)


def main_vault():
    """★ 主要的庫的代碼（#105 第 8 條，D-588 待決 4：存整台網頁設定）；沒記過 None。"""
    v = read().get("main")
    return v if isinstance(v, str) and v else None


def set_main(v):
    """她換了 ★：呼叫端已確認 v 是出現在網頁的庫。"""
    def fill(data):
        data["main"] = v
    update(fill)


# ---------- 搬家（決策 8） ----------

def _valid_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def _normalize():
    """搬過以後才接上的庫（搬家那時斷線）：舊的整份 web.json 只留 on（埠、手機欄位照整台那份，不再搬）。"""
    for _, p in present():
        raw = vault_switch(p)
        if raw and set(raw) != {"on"}:
            set_vault_on(p, raw.get("on") is True)


def migrate(today=None):
    """搬過了回 False（順手把後來才接上的庫只留 on）；這次搬了回 True。"""
    if read().get("migrated"):
        try:
            _normalize()
        except OSError as e:
            _log(None, f"整理後來接上的庫的網頁開關出錯：{type(e).__name__}: {e}")
        return False
    olds = [(p, raw) for _, p in present() for raw in [vault_switch(p)] if raw]
    pub = [(p, raw) for p, raw in olds if isinstance(raw.get("public_host"), str) and raw["public_host"].strip()]
    done = {}

    def fill(data):
        if data.get("migrated"):
            return
        on = [raw for _, raw in olds if raw.get("on") is True]
        data.setdefault("on", bool(on))
        data.setdefault("port", next((r["port"] for r in on if _valid_port(r.get("port"))), DEFAULT_PORT))
        if pub and not data.get("public_host"):
            src, raw = pub[0]
            for k in PUBLIC_KEYS + ALLOW_KEYS:
                if k in raw:
                    data[k] = raw[k]
            data["public_from"] = str(src)
            done["src"] = src
        data["migrated"] = (today or date.today()).isoformat()
        done["moved"] = True
    update(fill)
    if not done.get("moved"):
        return False
    for p, raw in olds:
        set_vault_on(p, raw.get("on") is True)
    src = done.get("src")
    if src is not None:
        from kb._lib import web_access
        try:
            web_access.move_token(src)
        except Exception as e:  # noqa: BLE001  搬不成照讀舊的（web_access._token）
            _log(src, f"Cloudflare 權杖搬到整台那份沒成，先照讀這個庫的：{type(e).__name__}: {e}")
        if len(pub) > 1:
            from kb._lib import schedule
            hosts = [raw["public_host"].strip().lower() for _, raw in pub]
            schedule.record_pending(first_vault() or src, CHOOSE_KEY, CHOOSE_TEXT.format(hosts="、".join(hosts), first=hosts[0]),
                                    {"hosts": hosts, "vaults": [str(p) for p, _ in pub]}, "web")
    return True
