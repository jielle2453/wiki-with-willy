"""按機器記的提示記號 .system/機器/<這台>/env.json（#110 起每台一份）（schema 1，D-021 補、D-094 補）：找不到的來源每台電腦只在開場報一次。
{"schema_version": 1, "machines": {"<機器名>": {"missing_sources_reported": {"<來源 id 或別名>": "YYYY-MM-DD"},
                                              "vault_path": "D:/知識庫", "backup_dir": "E:/備份"}}}
vault_path、backup_dir 是備份還原與換電腦加的選填欄（D-206、D-204）：這台電腦上次記的知識庫位置（realpath、正斜線）與備份放哪；
跟 missing_sources_reported 各管各的，改一個不動另一個。
update_check 是升級打包加的選填欄（背景查新版的結果）：{"date","latest","kind","allowed","note","auto_patched","error","verify_failed"}，
讀不到、形狀不對一律當沒查過（開場只用上一次查的結果，D-072、D-216）。verify_failed（換版前先驗新版，D-230）是背景驗新版沒過的那份
（upgrade.verify 的回傳，null 是沒有）；同一版、同一個 Python 背景不再重抓，換成功或清單換了新版本時清掉。
tool_dirs 是選填欄（字串陣列，realpath、正斜線、不重複）：這台登記的工具夾，守門在知識庫裡跑那裡的程式時不判程式內容（D-564）。
daily_done 是選填欄（YYYY-MM-DD）：這台電腦每天第一句要做的那批最近做完的日期（放寬丙 3b，D-327）。舊的 inbox_reminded 欄（D-045）不再用，讀到就略過。
first_talk 是選填欄（YYYY-MM-DD）：這台第一次有對話的日期（回答先講急的講短）；記這欄之前就用過的（有 daily_done）不補記。
讀改寫包 FileLock；壞 JSON 或形狀不對當空的重建（這個檔只有提示記號，別讓它拖垮開場，I-046）。
"""
import json
import socket
from datetime import date
from pathlib import Path

from kb._lib.io import FileLock, write_json_atomic

ENV_NAME = "env.json"  # 在這台的夾裡（#110）：machine.machine_dir(vault) / ENV_NAME
MINE_PARTS = ("local", "env.mine.json")  # 這台那份的備份（被忽略、不會被同步帶走；#78 第二段第 6 點）
KEY = "missing_sources_reported"


def machine_name():
    """這台的機器名。用 socket.gethostname（不到 1 ms），不用 platform.node（走 WMI，有負載 1.4～1.7 s）；
    Windows 的 platform.node 本來就是 socket.gethostname、OSError 回 ''，這裡照抄；不用 COMPUTERNAME
    （全大寫，env.json 會當成另一台）（裁定 24）。"""
    try:
        name = socket.gethostname()
    except OSError:
        name = ""
    return name or "unknown"


def env_rel(vault):
    from kb._lib import machine
    return machine.machine_rel(vault, ENV_NAME)


def mine_path(vault):
    from kb._lib import machine
    return machine.machine_dir(vault, *MINE_PARTS)


def _path(vault):
    return Path(vault) / env_rel(vault)


_RECOVER_TRIED = set()


def _recover(vault):
    """env.json 不在：被 pull 進來的 commit 刪掉（別台停止追蹤）就拿 pull 前這台那版寫回（確認 #1，D-554）。
    用另一把鎖（env.json.recover）：寫 env.json 的人都拿著 env.json 的鎖叫 _load，同一把會卡死。
    同一個程序同一個 HEAD 只試一次；新 clone、不是 pull 刪的、拿不回都不寫，照舊當空的。"""
    from kb._lib import git
    key = (str(Path(vault).resolve()), git.outer_head(vault))
    if key in _RECOVER_TRIED or not key[1]:
        return
    _RECOVER_TRIED.add(key)
    try:
        from kb._lib import refresh
        _path(vault).parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(_path(vault)) + ".recover"):
            refresh.recover_local(vault, env_rel(vault))
    except Exception:  # noqa: BLE001  拿不回照舊
        pass


def _save(vault, p, data, mine=False):
    """寫 env.json，同時存一份到 .system/local/env.mine.json（refresh 拿來換回被同步蓋掉的 env.json）。
    env.json 的這台代號跟備份不同（被同步換成別台的，還沒換回）時不蓋備份，免得把別台的身分記成這台的；
    mine（產生代號、測試換代號）一律蓋。備份寫不了不擋。"""
    write_json_atomic(p, data)
    try:
        mp = mine_path(vault)
        if not mine:
            old = _backup_id(vault)  # 備份壞了當沒有，照蓋（review 7）
            if old and old != mine_id(data):
                return
        mp.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(mp, data)
    except OSError:
        pass


def _backup_id(vault):
    """env.mine.json 記的這台代號；沒有、壞了回 None。"""
    try:
        return mine_id(json.loads(mine_path(vault).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


_BACKUP_OK = {}  # vault → 看過的 env.json 樣子（mtime、大小）：沒變就不再比備份


def _own_id(vault, got):
    """env.json 讀到的這台代號 got 要不要信：跟 env.mine.json 不同（同步換進別台的 env.json，兩台機器名一樣時那一筆是別台的，
    review 5）就先換回這台的；還沒有備份（舊版升上來）就照現在的補一份（review 9）。env.json 沒變不重比。"""
    p = _path(vault)
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return got
    key = str(Path(vault))
    if _BACKUP_OK.get(key) == sig:
        return got
    old = _backup_id(vault)
    if old is None:
        try:
            with FileLock(p):
                data = _load(vault)
                if mine_id(data) == got:
                    mp = mine_path(vault)
                    mp.parent.mkdir(parents=True, exist_ok=True)
                    write_json_atomic(mp, data)
        except OSError:
            pass
    elif old != got:
        try:
            from kb._lib import refresh
            if refresh.restore_env(vault):
                return _text_of(vault, "machine_id") or got
        except Exception:  # noqa: BLE001  換不回照舊
            pass
        return got
    _BACKUP_OK[key] = sig
    return got


def mine_id(data):
    """一份 env 內容裡這台的 machine_id；沒有回 None。"""
    machine = data.get("machines", {}).get(machine_name()) if isinstance(data, dict) and isinstance(data.get("machines"), dict) else None
    value = machine.get("machine_id") if isinstance(machine, dict) else None
    return value if isinstance(value, str) and value else None


def _load(vault):
    if not _path(vault).exists():
        _recover(vault)
    try:
        with open(_path(vault), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("machines"), dict):
        return {"schema_version": 1, "machines": {}}
    return data


def _machine(data, create=False):
    """這台電腦的紀錄（物件）；沒有回 None，create 時補一份空的。"""
    machine = data["machines"].get(machine_name())
    if not isinstance(machine, dict):
        others = [k for k, v in data["machines"].items() if isinstance(v, dict)]
        if len(others) == 1:  # 這台的夾只放這台一筆：改了電腦名稱照代號認，那一筆跟著改名（#110 第 3 點）
            machine = data["machines"].pop(others[0])
            data["machines"][machine_name()] = machine
            return machine
        if not create:
            return None
        machine = {}
        data["machines"][machine_name()] = machine
    return machine


def _marks(data, create=False):
    machine = _machine(data, create)
    if machine is None or (not isinstance(machine.get(KEY), dict) and not create):
        return {}
    if not isinstance(machine.get(KEY), dict):
        machine[KEY] = {}
    return machine[KEY]


def missing_reported(vault, src_id):
    return src_id in _marks(_load(vault))


def mark_missing(vault, src_ids):
    """記成已報過；已有的保留第一次的日期。"""
    src_ids = list(src_ids)
    if not src_ids:
        return
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        marks = _marks(data, create=True)
        for src_id in src_ids:
            marks.setdefault(src_id, date.today().isoformat())
        _save(vault, p, data)


def clear_missing(vault, src_ids):
    """來源又找得到：清掉記號，之後再失蹤再報一次。沒有要清的不寫檔。"""
    src_ids = list(src_ids)
    if not src_ids or not any(missing_reported(vault, s) for s in src_ids):
        return
    p = _path(vault)
    with FileLock(p):
        data = _load(vault)
        marks = _marks(data)
        for src_id in src_ids:
            marks.pop(src_id, None)
        _save(vault, p, data)


def _text_of(vault, key):
    machine = _machine(_load(vault))
    value = machine.get(key) if machine else None
    return value if isinstance(value, str) and value else None


def _set_text(vault, key, value):
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        _machine(data, create=True)[key] = str(value)
        _save(vault, p, data, mine=key == "machine_id")


def vault_path(vault):
    """這台電腦記的知識庫位置；沒記過回 None。只讀。"""
    return _text_of(vault, "vault_path")


def set_vault_path(vault, path):
    _set_text(vault, "vault_path", path)


def backup_dir(vault):
    """這台電腦記的備份夾；沒記過回 None。"""
    return _text_of(vault, "backup_dir")


def set_backup_dir(vault, path):
    _set_text(vault, "backup_dir", path)


def other_machines(vault):
    """別台電腦有紀錄的機器名（照檔案裡的順序）；這台自己不算。"""
    return [name for name, rec in _all_machines(vault) if name != machine_name()]


def vault_paths_elsewhere(vault):
    """別台電腦記的知識庫位置（沒記的略過）。"""
    return [rec["vault_path"] for name, rec in _all_machines(vault)
            if name != machine_name() and isinstance(rec.get("vault_path"), str) and rec["vault_path"]]


def _all_machines(vault):
    """各台夾裡 env.json 的紀錄 [(機器名, 紀錄)]（#110：每台一份，別台的在別台的夾）；照夾名排。"""
    from kb._lib import machine
    out = []
    try:
        dirs = sorted(d for d in (Path(vault) / machine.ROOT_POSIX).iterdir() if d.is_dir())
    except OSError:
        dirs = []
    for d in dirs:
        try:
            with open(d / ENV_NAME, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("machines"), dict):
            out += [(k, v) for k, v in data["machines"].items() if isinstance(v, dict)]
    return out


def update_check(vault):
    """這台電腦上一次查新版的結果（物件）；沒查過、形狀不對回 None。只讀。"""
    machine = _machine(_load(vault))
    value = machine.get("update_check") if machine else None
    return dict(value) if isinstance(value, dict) else None


def set_update_check(vault, value):
    """整份換掉這台電腦的查新版結果（背景查新版與開場記日期共用）。"""
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        _machine(data, create=True)["update_check"] = dict(value)
        _save(vault, p, data)


def daily_done(vault):
    """這台電腦每天第一句要做的那批（日程、版本、背景健檢、搬家）最近做完的日期（YYYY-MM-DD）；沒記過回 None。只讀。
    舊的 inbox_reminded 欄（放寬丙 3 拿掉收件匣提醒）讀到就略過，不遷移。"""
    return _text_of(vault, "daily_done")


def set_daily_done(vault, day):
    _set_text(vault, "daily_done", day)


def first_talk(vault):
    """這台第一次有對話的日期（YYYY-MM-DD）；沒記過回 None。只讀。"""
    return _text_of(vault, "first_talk")


def set_first_talk(vault, day):
    _set_text(vault, "first_talk", day)


def daily_bg(vault):
    """每天第一句背景算的「版本、排程」行（B-816）：算好還沒給的那幾行（list）；算過、沒有要給回 []；從來沒算過回 None。只讀。"""
    machine = _machine(_load(vault))
    value = machine.get("daily_bg") if machine else None
    return [str(x) for x in value] if isinstance(value, list) else None


def set_daily_bg(vault, lines):
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        _machine(data, create=True)["daily_bg"] = [str(x) for x in lines]
        _save(vault, p, data)


def machine_id(vault):
    """這台的流水檔代號（m- 加 8 碼 hex）：env.json 這台那一筆的 machine_id，沒有就產生寫回（多人共用 1）。"""
    got = _text_of(vault, "machine_id")
    from kb._lib import machine as machine_dir
    if got and not machine_dir.valid_id(got):  # 壞值不用、重算並記一行（#110 裁定 17）
        from kb._lib import ledger
        ledger.log_error(vault, f"env.json 這台的 machine_id 格式不對（{got[:40]!r}），重算一個", source="env")
        got = bad = None
    else:
        bad = False
    if got:
        return _own_id(vault, got)
    try:  # env.json 被同步換成別台的（沒有這台那一筆）：先用這台的備份換回，不產新代號（#78 第二段第 6 點）
        from kb._lib import refresh
        if bad is False and refresh.restore_env(vault):
            got = _text_of(vault, "machine_id")
            if machine_dir.valid_id(got):
                return got
    except Exception:  # noqa: BLE001  換不回照舊
        pass
    import secrets
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)  # env.json 被同步刪掉時 _load 先拿回（確認 #1）
        machine = _machine(data, create=True)
        if not machine_dir.valid_id(machine.get("machine_id")):
            machine["machine_id"] = "m-" + machine_dir.folder(vault)[-6:] + secrets.token_hex(1)  # 前 6 碼照這台的夾名（#110）
            machine["host"] = machine_dir.host_key()  # 同名的兩台找回夾時分得開（#110 驗收 3）
            _save(vault, p, data, mine=True)
        return machine["machine_id"]


def set_machine_id(vault, value):
    _set_text(vault, "machine_id", value)


def agenda_export_dir(vault):
    """這台的日程匯出夾（每台路徑不同，多人共用 1）；沒設回 None。"""
    return _text_of(vault, "agenda_export_dir")


def set_agenda_export_dir(vault, path):
    """空字串＝拿掉。"""
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        machine = _machine(data, create=True)
        if path:
            machine["agenda_export_dir"] = str(path)
        else:
            machine.pop("agenda_export_dir", None)
        _save(vault, p, data)


def google_dir(vault):
    """這台放 Google 清單的資料夾（D-582）；沒設回 None。"""
    return _text_of(vault, "google_dir")


def google_key(vault):
    """這個庫在 Google 清單裡的代號（D-582）；沒設回 None。"""
    return _text_of(vault, "google_key")


def set_google(vault, folder, key):
    """兩個一起設；folder 空＝兩個都拿掉。"""
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        machine = _machine(data, create=True)
        if folder:
            machine["google_dir"], machine["google_key"] = str(folder), str(key)
        else:
            machine.pop("google_dir", None)
            machine.pop("google_key", None)
        _save(vault, p, data)


def source_paths(vault):
    """這台各來源的實際位置 {來源 id: 路徑}（第 2 份才寫，這份只讀）。"""
    machine = _machine(_load(vault))
    value = machine.get("source_paths") if machine else None
    return {**_old_source_paths(vault), **(value if isinstance(value, dict) else {})}


def _old_source_paths(vault):
    """還沒搬的舊庫，這台在舊位置 .system/env.json 記的來源位置：不讀的話排除夾會算到別的地方、原本不給 AI 看的就讀得到（B-851）。"""
    from kb._lib import machine
    try:
        with open(Path(vault) / machine.SYSTEM / ENV_NAME, encoding="utf-8") as f:  # 搬過的庫沒有這個檔，先試它最省
            value = json.load(f)["machines"][machine_name()]["source_paths"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return dict(value) if isinstance(value, dict) and machine.never_relocated(vault) else {}


def person(vault):
    """這台電腦的人名（多人共用 2）；沒記過回 None。只讀。"""
    return _text_of(vault, "person")


def set_person(vault, name):
    _set_text(vault, "person", name)


def set_source_path(vault, src_id, path):
    """記這台電腦某來源的位置；path 是 None 就拿掉（kb folders locate，D-292）。"""
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        machine = _machine(data, create=True)
        paths = machine.get("source_paths")
        if not isinstance(paths, dict):
            paths = machine["source_paths"] = {}
        if path is None:
            paths.pop(src_id, None)
        else:
            paths[src_id] = str(path)
        _save(vault, p, data)


def tool_dirs(vault):
    """這台登記的工具夾（D-564）；沒記過、形狀不對回 []。只讀：守門每次判斷會叫，env.json 不在就不去拿回（_recover 會跑 git）。"""
    if not _path(vault).exists():
        return []
    machine = _machine(_load(vault))
    value = machine.get("tool_dirs") if machine else None
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v for v in value if isinstance(v, str) and v))


def tool_dir_moved(d):
    """登記的工具夾現在的 realpath 跟登記時記的不同（被換成 junction、symlink）回 True：這個夾暫停不信任（#86 實作疑義 6）。"""
    import os
    def form(p):  # Windows 不分大小寫、POSIX 分（review 2-5）
        return os.path.normcase(p).replace("\\", "/").rstrip("/")
    return form(os.path.realpath(d)) != form(str(d))


def set_tool_dirs(vault, dirs):
    """整份換掉這台的工具夾清單（呼叫端先 realpath）；空的就拿掉這個欄。"""
    dirs = list(dict.fromkeys(str(d) for d in dirs if d))
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = _load(vault)
        machine = _machine(data, create=True)
        if dirs:
            machine["tool_dirs"] = dirs
        else:
            machine.pop("tool_dirs", None)
        _save(vault, p, data)
