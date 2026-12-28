"""背景比對的電腦排程（#60、#61，D-536）：Windows 工作排程器每 N 分鐘跑一次 kb changes --background。

工作名稱 wiki-with-willy\\變動比對-<知識庫編號 8 碼>（一台電腦好幾個知識庫各一個）；用 schtasks /create /xml 建（/tr 有 261 字上限）。
設定只用基本的：建好起與登入後每 N 分鐘、只在使用者登入時跑（InteractiveToken）、同一個工作還在跑不開新的；不補跑、不重試；
筆電用電池也照跑（排程器預設用電池不跑，背景比對就停了）。
ensure 回 created｜updated｜ok｜off｜unsupported｜failed，不丟例外；failed 記一件待處理（同一件不重開），之後設好了關掉。

網頁小伺服器（#74，D-356；#100 題一 D-581 改整台一個）：工作 wiki-with-willy\\網頁，同一個樣板，執行上限 PT0S（不設上限）、每 1 分鐘重複；
指令 kb.py web serve --task <名稱>（不帶庫）；開關看 ~/.wiki-with-willy/web.json（web.read_switch）。0.57 以前的 網頁-<8 碼> 由 ensure_web 刪。ensure_web 回傳值同 ensure，
失敗記待處理（check web）。每天第一句不查網頁排程：換版由伺服器自己交棒，建置時 kb web on 建。
"""
import getpass
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

WINDOWS = os.name == "nt"
NO_SCHEDULE_ENV = "WIKI_WITH_WILLY_NO_SCHEDULE"  # 測試套件一律設（tests/__init__.py）：不碰這台真的排程（裁定 11）
FOLDER = "wiki-with-willy"
TASK_PREFIX = FOLDER + "\\變動比對-"
WEB_PREFIX = FOLDER + "\\網頁-"  # 0.57 以前一個庫一個
WEB_TASK = FOLDER + "\\網頁"  # 整台一個（#100 題一）
AUTO_PREFIX = FOLDER + "\\自動整理-"  # 定時自動整理（B-821），一個庫一個
AUTO_LIMIT = "PT3H"
AUTO_DESCRIPTION = "wiki-with-willy 自動整理：每 {minutes} 分鐘看一次，有新檔或改過的檔就在背景整理"
PENDING_KEY = "schedule_failed"
PENDING_TEXT = "背景比對的排程設不起來（{reason}）；新放的檔要等 AI 當場比才看得到，請服務人員看一下"
WEB_PENDING_KEY = "web_schedule_failed"
WEB_PENDING_TEXT = "網頁的排程設不起來（{reason}）；網頁可能打不開，請服務人員看一下"
BACKGROUND_LIMIT = "PT12H"  # 背景比對：第一次冷讀（裁定 15）
WEB_LIMIT = "PT0S"  # 網頁：不設執行時間上限（D-356）
BACKGROUND_DESCRIPTION = "wiki-with-willy 背景比對：每 {minutes} 分鐘看一次資料夾有沒有新檔或改過的檔"
WEB_DESCRIPTION = "wiki-with-willy 網頁：這台電腦上的小伺服器，停了每 {minutes} 分鐘自己起來"
SCHTASKS_TIMEOUT = 2  # 秒，一次 schtasks；每天第一句的 turn.py 上限 5 秒（review 1）
_QUOT = {"&quot;": '"', "&apos;": "'"}
_QUOT_REV = {'"': "&quot;"}

XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{description}</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Repetition><Interval>{interval}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <Enabled>true</Enabled>
    </TimeTrigger>
    <LogonTrigger>
      <Repetition><Interval>{interval}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable>
    <ExecutionTimeLimit>{limit}</ExecutionTimeLimit>
    <Enabled>{enabled}</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{command}</Command><Arguments>{arguments}</Arguments></Exec>
  </Actions>
</Task>
"""


class Failed(Exception):
    """schtasks 失敗；args[0] 是寫進待處理的原因。"""


class Skipped(Exception):
    """設了 NO_SCHEDULE_ENV：不叫 schtasks。"""


LIST_TIMEOUT = 60  # 秒，kb schedule list／prune 的每次 schtasks：電腦忙時才會有人跑它（裁定 9-6：這台忙時 30 秒不夠）
TIMEOUT_TEXT = "這台的排程查太久（超過 {n} 秒）沒回，電腦忙的時候再試一次"
_listing = False  # list_tasks 執行中：NO_SCHEDULE 只擋建、改、刪，唯讀的 /query 照叫（裁定 9-6）


def _schtasks(argv, timeout=None):
    """跑 schtasks，回 (exit code, 輸出文字)。輸出是系統碼頁（實測 /query /xml 也是）。測試換掉它。
    設了 NO_SCHEDULE_ENV 丟 Skipped、不叫（裁定 11）。"""
    if os.environ.get(NO_SCHEDULE_ENV) and not (_listing and argv[1:2] == ["/query"]):
        raise Skipped()
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout or SCHTASKS_TIMEOUT,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise Failed(TIMEOUT_TEXT.format(n=timeout or SCHTASKS_TIMEOUT)) from None  # 不回 argv（裁定 9-6）
    return r.returncode, (r.stdout or b"").decode("mbcs", "replace") + (r.stderr or b"").decode("mbcs", "replace")


def _codepage(text):
    """照系統碼頁來回一次：/query 印出來時碼頁沒有的字會變 ?，比對前兩邊一樣處理。"""
    return text.encode("mbcs", "replace").decode("mbcs", "replace") if WINDOWS else text


def _pythonw():
    """跟這支 python 同一夾的 pythonw.exe（不開黑色視窗）；沒有回 None。"""
    p = Path(sys.executable).with_name("pythonw.exe")
    return str(p) if p.is_file() else None


def _path_key(vault):
    return os.path.normcase(os.path.abspath(str(vault))).rstrip("\\/")


def task_name(vault):
    """照知識庫所在的路徑取名：複製出來的庫跟原庫各有各的排程（裁定 9-7；原本用知識庫編號，複本會共用）。"""
    import hashlib
    return TASK_PREFIX + hashlib.sha1(_path_key(vault).encode("utf-8")).hexdigest()[:8]


def legacy_task_name(vault):
    """0.51 以前照知識庫編號取的名字（升級時照路徑對應過來）。"""
    from kb._lib import vault as vault_lib
    vid = vault_lib.ensure_vault_id(vault)
    return TASK_PREFIX + vid.removeprefix("kb-")[:8]


def _legacy_of(vault, name, legacy):
    """舊名的排程指向這個庫：回它啟用沒有（新名照這個狀態建，建好才刪舊的，review 9r-M2）；舊名不在或指向別的庫回 None（那是別的庫的，不碰）。"""
    if legacy == name:
        return None
    old = _query(legacy)
    if old is None:
        return None
    arg = _vault_arg(old)
    if not arg or _path_key(arg) != _path_key(vault):
        return None
    return _settings_enabled(old)


def web_task_name():
    """整台一個（#100 題一，D-581 之 1）；0.57 以前一個庫一個 網頁-<8 碼>，ensure_web 看到就刪。"""
    return WEB_TASK


def _exp(vault, minutes, name, argv, limit, description, root=None):
    from kb._lib import paths
    pyw = _pythonw()
    if not pyw:
        raise Failed(f"{Path(sys.executable).parent} 找不到 pythonw.exe")
    kb = Path(root or paths.plugin_root()) / "scripts" / "kb.py"
    where = ["--vault", str(Path(vault))] if vault is not None else []
    # list2cmdline 照 Windows 的引號、反斜線規則（裁定 14：手寫 "D:\" 會吞掉後面的參數）
    args = subprocess.list2cmdline([str(kb)] + argv + where + ["--task", name])
    return {"command": pyw, "arguments": args, "interval": f"PT{minutes}M", "minutes": minutes, "limit": limit,
            "description": description.format(minutes=minutes)}


def expected(vault, minutes, name, root=None):
    """這台現在該有的指令與間隔。指令帶 --task 自己的名稱：庫刪了背景照它刪掉自己（裁定 12a）；不設起始夾，
    整條路照 --vault 找庫（裁定 33）。pythonw 找不到丟 Failed。"""
    return _exp(vault, minutes, name, ["changes", "--background"], BACKGROUND_LIMIT, BACKGROUND_DESCRIPTION, root)


def web_expected(name=None):
    """網頁小伺服器的排程：每 1 分鐘、不設執行上限（D-356）、不帶 --vault（整台一個，D-581）；其他同 expected。"""
    return _exp(None, 1, name or WEB_TASK, ["web", "serve"], WEB_LIMIT, WEB_DESCRIPTION)


def _field(xml, tag):
    from xml.sax.saxutils import unescape  # 用到才載：它連帶 urllib.request（B-909）
    m = re.search(rf"<{tag}>(.*?)</{tag}>", xml, re.S)
    return unescape(m.group(1), _QUOT).strip() if m else None


def _same(xml, exp):
    """指令、參數、間隔、執行上限一樣，而且沒有起始夾（裁定 33：舊版設成庫本身，庫刪了工作排程器啟動就失敗 0x8007010B，自刪走不到）。"""
    return _field(xml, "WorkingDirectory") is None and all(_field(xml, tag) == _codepage(exp[key]) for tag, key in
               (("Command", "command"), ("Arguments", "arguments"), ("Interval", "interval"),
                ("ExecutionTimeLimit", "limit")))


def _xml(exp, enabled=True):
    from xml.sax.saxutils import escape  # 用到才載：它連帶 urllib.request（B-909）
    user = (os.environ.get("USERDOMAIN", "") + "\\" if os.environ.get("USERDOMAIN") else "") + getpass.getuser()
    return XML.format(description=escape(exp["description"]), limit=exp["limit"], start=datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), interval=exp["interval"],
                      user=escape(user), command=escape(exp["command"]), arguments=escape(exp["arguments"], _QUOT_REV),
                      enabled="true" if enabled else "false")


def _query(name):
    code, out = _schtasks(["schtasks", "/query", "/tn", name, "/xml"])
    return out if code == 0 else None


def _create(name, exp, enabled=True):
    """建或覆蓋；enabled False 照停用建（使用者停用的不替他打開，裁定 9-7）。"""
    fd, tmp = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        Path(tmp).write_text(_xml(exp, enabled), encoding="utf-16")
        code, out = _schtasks(["schtasks", "/create", "/xml", tmp, "/tn", name, "/f"])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if code != 0:
        raise Failed(" ".join(out.split())[:120] or f"schtasks 回 {code}")


def _delete(name, timeout=None):
    argv = ["schtasks", "/delete", "/tn", name, "/f"]
    code, out = _schtasks(argv, timeout) if timeout else _schtasks(argv)
    if code != 0:
        raise Failed(" ".join(out.split())[:120] or f"schtasks 回 {code}")


def forget(name):
    """背景比對或網頁找不到庫（裁定 12、12a）：照排程帶來的 --task 刪掉自己。不是本 plugin 的名稱不刪；回 True 是刪了。"""
    if not WINDOWS or not name or not (name.startswith((TASK_PREFIX, WEB_PREFIX, AUTO_PREFIX)) or name == WEB_TASK):
        return False
    try:
        _delete(name)
        return True
    except (Failed, Skipped, OSError, subprocess.SubprocessError):
        return False


def _turn_id(vault):
    from kb._lib import turn
    return turn.current(vault)["turn"]


def record_pending(vault, key, text, data, check):
    """記一件待處理（同一件不重開）；記不了只寫 hook-errors。網頁的連接埠被佔也用這個（web.py）。"""
    from kb._lib import ledger, pending
    try:
        pending.add_lint(vault, key, text, data, _turn_id(vault), check=check)
    except Exception as e:  # noqa: BLE001  記不了待處理也不擋開場
        what = "排程失敗" if check == "schedule" else key
        ledger.log_error(vault, f"{what}沒記成待處理：{type(e).__name__}: {e}", source=check)


def resolve_pending(vault, key):
    """好了：之前記的那件（key）關掉。"""
    from kb._lib import pending
    ids = [i["id"] for i in pending.load(vault)["items"] if i.get("key") == key and i.get("status") == "open"]
    if ids:
        pending.close_ids(vault, ids, pending.LINT_GONE_HOW, _turn_id(vault))


def _record_failed(vault, reason):
    record_pending(vault, PENDING_KEY, PENDING_TEXT.format(reason=reason), {"reason": reason}, "schedule")


def _resolve(vault):
    """設好了：之前記的「排程設不起來」關掉。"""
    resolve_pending(vault, PENDING_KEY)


def ensure(vault, root=None):
    """查這台的排程在不在、對不對，不在或不對就重設。background_scan_minutes 是 0 → 有就刪。
    root：指令用哪一版的安裝夾（背景小修換好後，還在跑的是舊版，用新版的夾；B-698 裁定 1）；沒給用這一版。"""
    if not WINDOWS:
        return "unsupported"
    try:
        from kb._lib import config
        minutes = config.get(vault, "background_scan_minutes")
        name = task_name(vault)
        legacy = legacy_task_name(vault)
        moved = _legacy_of(vault, name, legacy)
        current = _query(name)
        if minutes <= 0:
            if current is not None:
                _delete(name)
            got = "off"
        else:
            exp = expected(vault, minutes, name, root)
            enabled = _settings_enabled(current) if current is not None else moved is not False
            if current is not None and _same(current, exp):
                got = "ok"
            else:
                _create(name, exp, enabled)
                got = "updated" if current is not None or moved is not None else "created"
        if moved is not None:
            _delete(legacy)  # 新的建好才刪舊的（review 9r-M2）
    except Skipped:
        return "unsupported"
    except Exception as e:  # noqa: BLE001
        reason = e.args[0] if isinstance(e, Failed) and e.args else f"{type(e).__name__}: {e}"
        _record_failed(vault, str(reason)[:120])
        return "failed"
    try:
        _resolve(vault)
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"關「排程設不起來」出錯：{type(e).__name__}: {e}", source="schedule")
    return got


def auto_task_name(vault):
    return AUTO_PREFIX + task_name(vault).removeprefix(TASK_PREFIX)


def ensure_auto(vault):
    """定時自動整理的排程（B-821 第 5 點）：auto_ingest_minutes 大於 0 建或對齊，0 有就刪。回 created｜updated｜ok｜off｜
    unsupported｜failed；failed 只記 hook-errors（開關的人當場看得到那句）。"""
    if not WINDOWS:
        return "unsupported"
    try:
        from kb._lib import config
        minutes = config.get(vault, "auto_ingest_minutes")
        name = auto_task_name(vault)
        current = _query(name)
        if minutes <= 0:
            if current is not None:
                _delete(name)
            return "off"
        exp = _exp(vault, minutes, name, ["auto-ingest", "run"], AUTO_LIMIT, AUTO_DESCRIPTION)
        if current is not None and _same(current, exp):
            return "ok"
        _create(name, exp)
        return "updated" if current is not None else "created"
    except Skipped:
        return "unsupported"
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"自動整理排程設不起來：{type(e).__name__}: {str(e)[:120]}", source="schedule")
        return "failed"


def _web_on():
    from kb._lib import web
    return bool((web.read_switch() or {}).get("on"))


def _old_web_tasks():
    """0.57 以前一個庫一個的 網頁-<8 碼>；列不出來回 []（下次 ensure 再刪）。"""
    try:
        names = _names()
    except (Skipped, Failed, OSError, subprocess.SubprocessError):
        return []
    return [n.lstrip("\\") for n in names if n.lstrip("\\").startswith(WEB_PREFIX)]


def _web_pending_vault(vault):
    """機器層的待處理記在清單裡第一個還在的庫（裁定 2）；清單是空的才用給的庫。"""
    from kb._lib import web_machine
    return web_machine.first_vault() or vault


def ensure_web(vault=None):
    """整台一個網頁排程：機器開關 on 而排程不在或不對就重設；off（或沒有設定）有就刪。看到舊的 網頁-* 都刪掉。
    回傳值與失敗處理照 ensure，待處理 check web 記在 vault（沒給是清單裡第一個還在的庫）。"""
    if not WINDOWS:
        return "unsupported"
    name = WEB_TASK
    try:
        olds = _old_web_tasks()
        current = _query(name)
        if not _web_on():
            if current is not None:
                _delete(name)
            got = "off"
        else:
            exp = web_expected(name)
            enabled = _settings_enabled(current) if current is not None else True
            if current is not None and _same(current, exp):
                got = "ok"
            else:
                _create(name, exp, enabled)
                got = "updated" if current is not None or olds else "created"
        for old in olds:
            _delete(old)  # 新的建好（或關掉）才刪舊的（review 9r-M2）
    except Skipped:
        return "unsupported"
    except Exception as e:  # noqa: BLE001
        reason = str(e.args[0] if isinstance(e, Failed) and e.args else f"{type(e).__name__}: {e}")[:120]
        where = _web_pending_vault(vault)
        if where is not None:
            record_pending(where, WEB_PENDING_KEY, WEB_PENDING_TEXT.format(reason=reason), {"reason": reason}, "web")
        else:
            from kb._lib import ledger
            ledger.log_error(None, WEB_PENDING_TEXT.format(reason=reason), source="web")
        return "failed"
    try:
        where = _web_pending_vault(vault)
        if where is not None:
            resolve_pending(where, WEB_PENDING_KEY)
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"關「網頁的排程設不起來」出錯：{type(e).__name__}: {e}", source="web")
    return got


def run_web():
    """立刻跑一次網頁排程（升級後換新版，#110 裁定 25）；成功回 True。"""
    if not WINDOWS:
        return False
    try:
        code, _out = _schtasks(["schtasks", "/run", "/tn", WEB_TASK])
    except (Skipped, Failed):
        return False
    return code == 0


def web_task_state():
    """kb web status 用，只查不改：ok 有且指令對；missing 沒有；stale 有但指的不是這一版或設定不同；
    unsupported 不是 Windows 或測試環境（設了 NO_SCHEDULE_ENV）。"""
    if not WINDOWS:
        return "unsupported"
    try:
        current = _query(WEB_TASK)
    except Skipped:
        return "unsupported"
    except (Failed, OSError, subprocess.SubprocessError):
        return "missing"
    if current is None:
        return "missing"
    try:
        return "ok" if _same(current, web_expected()) else "stale"
    except Failed:
        return "stale"


# ---------- 看這台有哪些排程（kb schedule list／prune，B-698 第 5 節） ----------

ROOT_PREFIX = "\\" + FOLDER + "\\"


def _settings_enabled(xml):
    """<Settings> 裡的 Enabled（停用工作改的是這個；觸發條件也各有一個 Enabled）。"""
    m = re.search(r"<Settings>(.*?)</Settings>", xml or "", re.S)
    return (_field(m.group(1), "Enabled") or "true").lower() != "false" if m else True


def _argv(arguments):
    """照 Windows 的規則拆排程的參數（跟 list2cmdline 相反）。"""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        f = ctypes.windll.shell32.CommandLineToArgvW
        f.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        f.restype = ctypes.POINTER(wintypes.LPWSTR)
        n = ctypes.c_int()
        p = f("x " + arguments, ctypes.byref(n))
        try:
            return [p[i] for i in range(1, n.value)]
        finally:
            ctypes.windll.kernel32.LocalFree(p)
    import shlex
    return shlex.split(arguments)


def _vault_arg(xml):
    args = _field(xml, "Arguments") or ""
    try:
        argv = _argv(args)
    except (ValueError, OSError):
        return None
    return argv[argv.index("--vault") + 1] if "--vault" in argv[:-1] else None


def is_vault(path):
    """這個夾本身是知識庫（標記跟守門的 find_vault 一樣，但不往上找）。"""
    p = Path(path)
    from kb._lib import machine
    if machine.at(p, ".system/sources.json").is_file():
        return True
    d = p / ".system" / "streams" / "sources"
    return d.is_dir() and any(d.glob("*.jsonl"))


def _names():
    import csv
    code, out = _schtasks(["schtasks", "/query", "/fo", "csv", "/nh"], LIST_TIMEOUT)
    if code != 0:
        raise Failed(" ".join(out.split())[:120] or f"schtasks 回 {code}")
    seen = []
    for row in csv.reader(out.splitlines()):
        if row and row[0].startswith(ROOT_PREFIX) and row[0] not in seen:
            seen.append(row[0])
    return seen


def _last_run(name):
    """(上次執行時間, 上次結果)：/query /v /fo csv 的第 6、7 欄（欄名照系統語言，欄位順序固定）。"""
    import csv
    code, out = _schtasks(["schtasks", "/query", "/tn", name, "/fo", "csv", "/v", "/nh"], LIST_TIMEOUT)
    rows = [r for r in csv.reader(out.splitlines()) if len(r) > 6] if code == 0 else []
    return (rows[0][5], rows[0][6]) if rows else (None, None)


def list_tasks():
    """這台 wiki-with-willy 資料夾底下的所有排程：name、kind（changes｜web｜other）、enabled、vault（--vault 參數）、
    exists（那個夾在不在）、is_vault、last_run、last_result。不是 Windows 回 []；設了 NO_SCHEDULE_ENV 照列（只讀，裁定 9-6）。"""
    global _listing
    if not WINDOWS:
        return []
    _listing = True
    try:
        return _list_tasks()
    finally:
        _listing = False


def _list_tasks():
    out = []
    for name in _names():
        short = name.lstrip("\\")
        code, xml = _schtasks(["schtasks", "/query", "/tn", name, "/xml"], LIST_TIMEOUT)
        xml = xml if code == 0 else ""
        vault = _vault_arg(xml)
        last_run, last_result = _last_run(name)
        out.append({"name": short,
                    "kind": "changes" if short.startswith(TASK_PREFIX) else "web" if short.startswith(WEB_PREFIX) or short == WEB_TASK else "other",
                    "enabled": _settings_enabled(xml), "vault": vault,
                    "exists": bool(vault) and Path(vault).is_dir(),
                    "drive": bool(vault) and Path(Path(vault).anchor or vault).exists(), "is_vault": bool(vault) and is_vault(vault),
                    "last_run": last_run, "last_result": last_result})
    return out


def _under(path, folder):
    def norm(p):
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
    p, f = norm(path), norm(folder)
    return p == f or p.startswith(f + os.sep)


def prune_targets(tasks, under=None):
    """要刪的：指向的夾不在或不是知識庫；給 under 再加上路徑在那個夾底下的。只看 wiki-with-willy 資料夾底下的（list_tasks 已經只列這些）。"""
    # 讀不到 --vault 的不刪（可能只是一時查不到）；磁碟代號本身不在（外接碟、NAS 沒接）的不算「夾不在」
    return [t for t in tasks if t["name"].startswith(FOLDER + "\\") and t["vault"] and t.get("drive", True)
            and (not t["is_vault"] or (under and _under(t["vault"], under)))]


def prune(targets):
    """刪 targets 這些排程；回 (刪掉的名稱, [(名稱, 原因)])。"""
    done, failed = [], []
    for t in targets:
        try:
            _delete(t["name"], LIST_TIMEOUT)
            done.append(t["name"])
        except Skipped:
            failed.append((t["name"], "設了不碰排程的環境變數，沒刪"))
        except (Failed, OSError, subprocess.SubprocessError) as e:
            failed.append((t["name"], str(e.args[0] if e.args else e)[:120]))
    return done, failed


def points_elsewhere(vault):
    """kb lint 用：本庫的背景比對排程指向的不是本庫（例如複製出來的庫帶著舊的知識庫編號）就回它指向的路徑；
    沒有排程、指向本庫、不是 Windows、測試環境回 None。"""
    if not WINDOWS:
        return None
    try:
        xml = _query(task_name(vault))
    except (Skipped, Failed, OSError, subprocess.SubprocessError):
        return None
    target = _vault_arg(xml) if xml else None
    if not target:
        return None
    same = os.path.normcase(os.path.realpath(target)) == os.path.normcase(os.path.realpath(str(vault)))
    return None if same else target
