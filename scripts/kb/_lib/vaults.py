"""這台電腦的知識庫清單（D-580 之 1）：~/.wiki-with-willy/vaults.json，{"schema":1,"vaults":[{"path","seen"}],"seeded":true}。
只記知識庫路徑與最後開的日期，不記外掛路徑（D-019）。開場 touch 加入或更新日期（不查排程）；kb upgrade 收尾其他庫前，沒有清單或壞了才 seed 從工作排程器的 --vault 補（裁定 14）。
kb upgrade 換完程式後用 others 找要一起收尾的庫；B-783（網頁勾選知識庫）用同一份。
WIKI_WITH_WILLY_HOME_DIR 有值就用那個夾（測試套件指到暫存夾，不碰這台真的家目錄）。"""
import os
from datetime import date
from pathlib import Path

from kb._lib.io import FileLock, read_json, write_json_atomic

SCHEMA = 1
HOME_ENV = "WIKI_WITH_WILLY_HOME_DIR"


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
    if not p.exists():
        return [], True
    try:
        data = read_json(p)
        items = data.get("vaults") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("格式不對")
        good = [v for v in items if isinstance(v, dict) and isinstance(v.get("path"), str) and v["path"]]
        return good, data.get("seeded") is not True
    except (OSError, ValueError) as e:
        _log(f"知識庫清單 {p} 讀不懂，當成空的：{type(e).__name__}: {e}")
        return [], True


def _write(items, seeded):
    data = {"schema": SCHEMA, "vaults": items}
    if seeded:
        data["seeded"] = True
    write_json_atomic(path(), data)


def _merge(items, vault, seen):
    k = _key(vault)
    for v in items:
        if _key(v["path"]) == k:
            v["seen"] = seen or v.get("seen")
            return
    items.append({"path": str(Path(os.path.realpath(str(vault)))).replace("\\", "/"), "seen": seen})


def seed_from_schedule():
    """工作排程器裡有 --vault 而且是知識庫的路徑（沒有清單時補用）；讀不到回 []。"""
    try:
        from kb._lib import schedule
        return [t["vault"] for t in schedule.list_tasks() if t.get("vault") and t.get("is_vault")]
    except Exception as e:  # noqa: BLE001
        _log(f"從工作排程器補知識庫清單出錯：{type(e).__name__}: {e}")
        return []


def _update(fn, seeding=False):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p.with_name(p.name + ".lock")):
        items, need = _load()
        fn(items, need)
        _write(items, seeding or not need)


def touch(vault):
    """把 vault 加進清單或更新日期（鎖裡讀改寫）。不查排程（開場有時間上限，查排程要好幾秒；D-580 裁定 14）。
    出錯丟給呼叫端（開場只記 log）。"""
    _update(lambda items, need: _merge(items, vault, date.today().isoformat()))


def seed():
    """還沒從排程補過（沒有清單、壞了、開場建的清單還沒補）就從工作排程器的 --vault 補一次，記 seeded；
    kb upgrade 收尾其他庫之前叫。補過的不再查。"""
    if not _load()[1]:
        return

    def fill(items, need):
        if need:
            for v in seed_from_schedule():
                _merge(items, v, None)
    _update(fill, seeding=True)


def others(vault):
    """清單裡不是 vault 的其他庫路徑（照清單順序，同一個只算一次）。在不在由呼叫端判斷。"""
    me, seen, out = _key(vault), set(), []
    for v in load():
        k = _key(v["path"])
        if k != me and k not in seen:
            seen.add(k)
            out.append(v["path"])
    return out


def key(p):
    """網頁用的庫代碼（D-581 之 2）：路徑的 sha1 前 8 碼，跟 schedule._path_key 同算法。"""
    import hashlib
    from kb._lib import schedule
    return hashlib.sha1(schedule._path_key(p).encode("utf-8")).hexdigest()[:8]


def by_key(k):
    """清單裡代碼是 k 的那個庫路徑；沒有回 None。在不在由呼叫端判斷。"""
    for v in load():
        if key(v["path"]) == k:
            return v["path"]
    return None
