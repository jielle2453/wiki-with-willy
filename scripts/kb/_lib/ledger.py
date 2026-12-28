"""留痕：守門事件帳 .system/ledger.tsv（一行一事件，只記 deny、unparsed、unresolved、guard_error）、
guard-status 一機一檔每日一次、hook-errors.log。所有寫入失敗都吞掉，留痕不能讓守門本身掛掉。
ledger.tsv 與 hook-errors.log 的追加跟 kb folders purge 的讀改寫用同一把鎖（<檔>.lock，manage 第二版第二輪修），
追加這邊只等 APPEND_LOCK_WAIT 秒，等不到照樣追加（hook 有時限；那時 purge 剛好在改寫，最多掉這一行，跟沒鎖時一樣）。
"""
import json
import os
import platform
import re
import socket
import tempfile
from datetime import date, datetime
from pathlib import Path
from kb._lib import machine

LEDGER_REL = ".system/ledger.tsv"
STATUS_DIR_REL = ".system/guard-status"
ERROR_LOG_REL = ".system/hook-errors.log"
FALLBACK_ERROR_LOG = "wiki-with-willy-hook-errors.log"
HEADER = ["time", "tool", "decision", "zone", "reason_code", "path_or_command_head"]
HEAD_MAX = 120
APPEND_LOCK_WAIT = 2


def _append_line(target, text, header=None):
    """拿鎖（等不到就不拿）後追加一行；header 給了且檔不存在先寫表頭。失敗丟 OSError 給呼叫端吞。"""
    from kb._lib.io import FileLock
    lock = FileLock(target, timeout=APPEND_LOCK_WAIT)
    try:
        lock.__enter__()
        held = True
    except OSError:
        held = False
    try:
        new = not target.exists()
        with open(target, "a", encoding="utf-8", newline="\n") as f:
            if header and new:
                f.write(header + "\n")
            f.write(text + "\n")
    finally:
        if held:
            lock.__exit__(None, None, None)


_LINE_BREAKS = re.compile("[\t\r\n\x0b\x0c\x1c\x1d\x1e\x85  ]")  # str.splitlines 會斷的全部（L1）


def _clean(text):
    return _LINE_BREAKS.sub(" ", str(text or ""))


def _now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def fallback_error_log():
    return Path(tempfile.gettempdir()) / FALLBACK_ERROR_LOG


def log_error(vault, text, source="guard"):
    """追加一行 `時間\\t<source>\\t訊息`，source 是哪支 hook（guard／turn／output_log）。找不到 vault 就寫到 %TEMP%。"""
    target = (machine.at(vault, ERROR_LOG_REL)) if vault else fallback_error_log()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _append_line(target, f"{_now()}\t{_clean(source)}\t{_clean(text)[:200]}")
    except OSError:
        pass


# ---------- 下一句對話要跟她說一次的話（B-896） ----------
# 一句一個檔、不拿鎖：說的正是「某個狀態檔存不進去」，不能再靠狀態檔記；也常在別的狀態檔的鎖裡叫到

NOTES_REL = ".system/notes"


def _notes_dir(vault):
    if vault:
        return machine.at(vault, NOTES_REL)
    from kb._lib import vaults
    return vaults.path().with_name("notes")  # 整台電腦的檔（知識庫清單、網頁設定）：哪個庫先開口就在哪裡說


def _note_file(vault, key):
    import hashlib
    return _notes_dir(vault) / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]}.txt"


def say_later(vault, key, text):
    """同一個 key 只留最後一句。記不了不擋呼叫端。"""
    try:
        p = _note_file(vault, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    except OSError:
        pass


def unsay(vault, key):
    """後來好了、還沒說的那句拿掉。"""
    try:
        _note_file(vault, key).unlink()
    except OSError:
        pass


def take_notes(vault):
    """拿出還沒說的（這個庫的與整台電腦的），拿了就刪。"""
    out = []
    for folder in (_notes_dir(vault), _notes_dir(None)):
        for p in sorted(folder.glob("*.txt")) if folder.is_dir() else []:
            try:
                text = p.read_text(encoding="utf-8").strip()
                p.unlink()
            except (OSError, UnicodeDecodeError):
                continue
            if text:
                out.append(text)
    return out


def rebuilt(vault, what, name, kept, day, source, more=""):
    """狀態檔壞了、已換回 day 那天的備份或從空的重建（io.edit_json 回了副本）：記一行（路徑在前，一行只留 200 字），下一句對話跟她說。"""
    where = str(kept).replace("\\", "/")
    log_error(vault, f"{where} 是壞掉的 {name}，已{f'換回 {day} 的備份' if day else '重建'}", source=source)
    did = f"已經換回先前留的那份（{day} 的），那天之後記的可能少一些" if day else "沒有備份，已經重新做一份空的，之前記的要重來"
    say_later(vault, f"rebuilt:{name}", f"{what}壞了，{did}；壞的那份留在 {where}。{more}跟她說一句。")


def _masked(head):
    """指令開頭先遮值再截（密碼與守門第 8 點：擋下的指令可能帶著密碼）；遮值出錯整欄不記。"""
    try:
        from kb._lib import credentials
        return credentials.mask_secrets(_clean(head))[:HEAD_MAX]
    except Exception:  # noqa: BLE001  留痕不能掛；寧可不記
        return "（遮值出錯，沒記）"


def append(vault, row):
    """row：{tool, decision, zone, reason_code, head}。檔不存在就建含表頭。head 先遮值再截。"""
    target = machine.at(vault, LEDGER_REL)
    line = "\t".join([
        _now(), _clean(row.get("tool")), _clean(row.get("decision")), _clean(row.get("zone")),
        _clean(row.get("reason_code")), _masked(row.get("head")),
    ])
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _append_line(target, line, "\t".join(HEADER))
    except OSError as e:
        log_error(vault, f"{type(e).__name__}: 寫 ledger 失敗 {e}")


def _safe_host(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name or "") or "unknown"


def touch_status(vault):
    """.system/guard-status/<主機名>.json：{date, python, host, plugin_version}，同一天只寫一次。"""
    try:
        host = socket.gethostname()  # 不叫 platform.node：走 WMI，守門每次都跑（裁定 25）；值一樣、OSError 一樣當 ''
    except OSError:
        host = ""
    target = machine.at(vault, STATUS_DIR_REL) / f"{_safe_host(host)}.json"
    today = date.today().isoformat()
    try:
        with open(target, encoding="utf-8") as f:
            if json.load(f).get("date") == today:
                return
    except Exception:  # noqa: BLE001  狀態檔壞了就重寫，不能影響決定
        pass
    try:
        from kb._lib.paths import read_manifest
        version = read_manifest()["version"]
    except Exception:  # noqa: BLE001  留痕不能掛
        version = "unknown"
    data = {"date": today, "python": platform.python_version(), "host": host, "plugin_version": version}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data, ensure_ascii=False) + "\n")
        os.replace(tmp, target)
    except OSError as e:
        log_error(vault, f"{type(e).__name__}: 寫 guard-status 失敗 {e}")
