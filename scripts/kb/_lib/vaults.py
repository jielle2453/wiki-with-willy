"""這台電腦的知識庫清單（D-580 之 1）：~/.wiki-with-willy/vaults.json，{"schema":1,"vaults":[{"path","seen"}],"seeded":true}。
只記知識庫路徑與最後開的日期，不記外掛路徑（D-019）。開場 touch 加入或更新日期（不查排程）；kb upgrade 收尾其他庫前，沒有清單或壞了才 seed 從工作排程器的 --vault 補（裁定 14）。
kb upgrade 換完程式後用 others 找要一起收尾的庫；B-783（網頁勾選知識庫）用同一份。
WIKI_WITH_WILLY_HOME_DIR 有值就用那個夾（測試套件、自我檢查指到暫存夾，不碰這台真的家目錄；#103）。
#103（D-586）：排程補的標 "from":"schedule"、不帶 seen，是「候選」：others、網頁都只收有 seen 的（開場登記過）；
沒有 from 的舊格式有 seen 就當登記過。seed 時拿掉路徑不在、而且 90 天沒開過（或沒開過）的。"""
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from kb._lib.io import edit_json, settled

SCHEMA = 1
HOME_ENV = "WIKI_WITH_WILLY_HOME_DIR"
FROM_SCHEDULE = "schedule"
GONE_DAYS = 90


def path():
    base = os.environ.get(HOME_ENV)
    return (Path(base) if base else Path.home() / ".wiki-with-willy") / "vaults.json"


def _key(p):
    return os.path.normcase(os.path.realpath(str(p)))


def _log(text):
    from kb._lib import ledger
    ledger.log_error(None, text, source="vaults")


def load():
    """回 [{"path","seen"}]；沒有檔回 []，壞檔當空的、記 log。"""
    return _load()[0]


def _load():
    """回 (清單, 要不要從排程補)：沒有檔、壞檔、還沒補過（沒有 seeded）都要補。"""
    p = path()
    try:
        data, bad = settled(p, lambda d: isinstance(d, dict) and isinstance(d.get("vaults"), list))  # 撞上別的程式換檔會重讀（B-901）
        if bad:
            raise ValueError("格式不對")
        if data is None:
            return [], True
        return _good(data["vaults"]), data.get("seeded") is not True
    except (OSError, ValueError) as e:
        _log(f"知識庫清單 {p} 讀不懂，當成空的：{type(e).__name__}: {e}")
        return [], True


def _good(items):
    return [v for v in items if isinstance(v, dict) and isinstance(v.get("path"), str) and v["path"]]


def _merge(items, vault, seen):
    """seen 有值是開場登記（標成登記過）；None 是排程補的候選，已在清單的不動。"""
    k = _key(vault)
    for v in items:
        if _key(v["path"]) == k:
            if seen:
                v["seen"] = seen
                v.pop("from", None)
            return
    item = {"path": str(Path(os.path.realpath(str(vault)))).replace("\\", "/")}
    item.update({"seen": seen} if seen else {"from": FROM_SCHEDULE})
    items.append(item)


def _temp_dir():
    """系統暫存夾（測試換成別的夾：測試的假庫都建在暫存夾）。"""
    import tempfile
    return tempfile.gettempdir()


def _drop_gone(items):
    """路徑不在、而且 GONE_DAYS 天沒開過（沒有 seen 的候選也算）的拿掉；90 天內開過的留著（外接碟短期拔掉）。
    在系統暫存夾底下的不等，不在就拿掉（舊版自我檢查留下的，#103 裁定 6）。"""
    cut = (date.today() - timedelta(days=GONE_DAYS)).isoformat()
    temp = _key(_temp_dir())

    def keep(v):
        if os.path.isdir(v["path"]):
            return True
        k = _key(v["path"])
        if k == temp or k.startswith(temp.rstrip(os.sep) + os.sep):
            return False
        seen = v.get("seen")
        return isinstance(seen, str) and seen >= cut
    items[:] = [v for v in items if keep(v)]


def seed_from_schedule():
    """工作排程器裡有 --vault 而且是知識庫的路徑（沒有清單時補用）；讀不到、設了 NO_SCHEDULE_ENV（測試）回 []。"""
    from kb._lib import schedule
    if os.environ.get(schedule.NO_SCHEDULE_ENV):
        return []  # list_tasks 設了也照讀（kb schedule list 要用）：測試的清單不能混進這台真的庫
    try:
        return [t["vault"] for t in schedule.list_tasks() if t.get("vault") and t.get("is_vault")]
    except Exception as e:  # noqa: BLE001
        _log(f"從工作排程器補知識庫清單出錯：{type(e).__name__}: {e}")
        return []


def _update(fn, seeding=False):
    """鎖裡讀改寫；讀不到、寫不進、等不到鎖丟 io.NotSaved，清單沒動（B-896）。"""
    def change(data):
        items, need = _good((data or {}).get("vaults") or []), (data or {}).get("seeded") is not True
        fn(items, need)
        return dict({"schema": SCHEMA, "vaults": items}, **({"seeded": True} if seeding or not need else {}))
    _new, kept, day = edit_json(path(), change, lambda d: isinstance(d, dict) and isinstance(d.get("vaults"), list),
                           lambda: broken_copy(path()), lock_of(path()))
    if kept:
        from kb._lib import ledger
        ledger.rebuilt(None, "這台電腦的知識庫清單", "vaults.json", kept, day, "vaults")


def lock_of(p):
    """鎖檔因此叫 <檔>.lock.lock（FileLock 自己還會加一次）：改掉的話，新舊版同時在跑時會各拿各的鎖。"""
    return p.with_name(p.name + ".lock")


def broken_copy(p):
    return p.with_name(f"{p.name}.broken-{datetime.now():%Y%m%d-%H%M%S}")


def touch(vault):
    """把 vault 加進清單或更新日期（鎖裡讀改寫）。不查排程（開場有時間上限，查排程要好幾秒；D-580 裁定 14）。
    出錯丟給呼叫端（開場只記 log）。"""
    _update(lambda items, need: _merge(items, vault, date.today().isoformat()))


def seed():
    """還沒從排程補過（沒有清單、壞了、開場建的清單還沒補）就從工作排程器的 --vault 補一次（當候選），記 seeded；
    每次都拿掉不在又太久沒開的。kb upgrade 收尾其他庫之前叫。補過的不再查排程。"""
    def fill(items, need):
        if need:
            for v in seed_from_schedule():
                _merge(items, v, None)
        _drop_gone(items)
    _update(fill, seeding=True)


def registered():
    """開場登記過的（有 seen）；排程補的候選不算。"""
    return [v for v in load() if v.get("seen")]


def others(vault):
    """清單裡開場登記過、不是 vault 的其他庫路徑（照清單順序，同一個只算一次）。在不在由呼叫端判斷。"""
    me, seen, out = _key(vault), set(), []
    for v in registered():
        k = _key(v["path"])
        if k != me and k not in seen:
            seen.add(k)
            out.append(v["path"])
    return out


def candidates(vault):
    """排程補進來、還沒開過的庫幾個（不算 vault 自己）；kb upgrade 結果說一句用。"""
    me = _key(vault)
    return len({_key(v["path"]) for v in load() if not v.get("seen")} - {me})


def key(p):
    """網頁用的庫代碼（D-581 之 2）：路徑的 sha1 前 8 碼，跟 schedule._path_key 同算法。"""
    import hashlib
    from kb._lib import schedule
    return hashlib.sha1(schedule._path_key(p).encode("utf-8")).hexdigest()[:8]


def by_key(k):
    """清單裡開場登記過、代碼是 k 的那個庫路徑；沒有回 None。在不在由呼叫端判斷。"""
    for v in registered():
        if key(v["path"]) == k:
            return v["path"]
    return None
