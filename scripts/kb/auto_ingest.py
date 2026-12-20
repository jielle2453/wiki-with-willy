"""kb auto-ingest：定時自動整理（B-821，specs/2026-12-20-定時自動整理.md）。

run 是電腦排程每 auto_ingest_minutes 分鐘跑的：快速比對沒變動就結束（不叫 claude、不花錢）；任何對話有認領中的批次、
或上一輪還在跑就跳過這輪；否則在庫裡跑 claude -p「整理一下」，環境設 WILLY_UNATTENDED=1（plan 只留不用問人的步驟、
主對話自己做到收尾，batches.unattended）。每輪有叫 claude 或跳過的記一行進 .system/local/auto-ingest.log（JSON 一行一筆，留最近 LOG_KEEP 筆）。
on／off 改 auto_ingest_minutes 並建或刪排程（預設關，第 5 點）；status 印開關與最近幾筆。
"""
import argparse
import json
import os
import subprocess
import time
from datetime import datetime

from kb import inventory_cli
from kb._lib import batches, config, inventory, ledger, machine, schedule
from kb._lib import sources as sources_lib
from kb._lib.io import FileLock

LOG_POSIX = ".system/local/auto-ingest.log"
LOCK_POSIX = ".system/local/auto-ingest"
LOG_KEEP = 50
KEY = "auto_ingest_minutes"
ON_MINUTES = 30  # 預設；on --minutes 可改，MIN_MINUTES～MAX_MINUTES（spec 第 5 點）
MIN_MINUTES = 10
MAX_MINUTES = 24 * 60
BAD_MINUTES = "間隔要在 10 分鐘到 24 小時之間"
RUN_LIMIT = 2 * 3600  # 秒；一輪 claude -p 最多跑這麼久
PROMPT = "整理一下"
SYSTEM = ("這是電腦排程的定時自動整理，沒有人在看、也不會有人回：照 ingest 做，cards todo 給的 plan 已經只留不用問人的步驟；"
          "不問問題、不收件、不做文件、不改設定；整理完最後一則只寫一行：整理了幾份、跳過幾份與原因（照 cards todo 的 skipped）。")
CHANGED = ("added", "modified", "moved", "missing")
ON_TEXT = "自動整理打開了：電腦開著時每 {m}看一次，有新檔或改過的檔就自己整理（要問你的留到下次對話）"
OFF_TEXT = "自動整理關掉了"
SCHEDULE_FAILED = "排程設不起來，自動整理不會跑；請服務人員看一下"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="action", required=True)
    for name, text in (("run", "排程跑的一輪（AI 不用跑）"), ("on", "打開"), ("off", "關掉"), ("status", "開關與最近幾輪")):
        p = subs.add_parser(name, help=text, description=text)
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        if name == "on":
            p.add_argument("--minutes", type=int, help="每幾分鐘看一次（10～1440，預設 30；改間隔就重建排程）")
        if name == "run":
            p.add_argument("--task", help=argparse.SUPPRESS)


def _log(vault, row):
    p = machine.at(vault, LOG_POSIX)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        old = []
    rows = old[-(LOG_KEEP - 1):] + [json.dumps(dict({"at": datetime.now().isoformat(timespec="seconds")}, **row),
                                               ensure_ascii=False)]
    p.write_bytes(("\n".join(rows) + "\n").encode("utf-8"))


def changes_count(vault):
    report = inventory.scan(vault, sources_lib.load(vault), quick=True)
    return {k: len(report[k]) for k in CHANGED if report[k]}


EXTRA_ENV = "WILLY_AUTO_CLAUDE_ARGS"  # 開發測試用：JSON 清單接在 claude 參數後（例如 --plugin-dir 指到工作樹）


def _extra():
    try:
        got = json.loads(os.environ.get(EXTRA_ENV) or "[]")
    except ValueError:
        return []
    return [str(x) for x in got] if isinstance(got, list) else []


def _claude(vault):
    from kb._lib import web_chat
    exe = web_chat.find_claude()
    if not exe:
        return {"result": "no_claude"}
    env = dict(os.environ, **{batches.UNATTENDED_ENV: "1"})
    start = time.monotonic()
    try:
        r = subprocess.run([exe, "-p", PROMPT, "--append-system-prompt", SYSTEM, "--permission-mode", "auto",
                            "--output-format", "json"] + _extra(), cwd=str(vault), env=env, capture_output=True,
                           timeout=RUN_LIMIT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"result": "timeout", "seconds": RUN_LIMIT}
    row = {"result": "ran", "exit": r.returncode, "seconds": round(time.monotonic() - start)}
    try:
        out = json.loads(r.stdout.decode("utf-8", "replace"))
        row.update(cost_usd=out.get("total_cost_usd"), said=str(out.get("result") or "")[-300:])
    except ValueError:
        row["said"] = (r.stdout or r.stderr or b"").decode("utf-8", "replace")[-300:]
    return row


def run_once(vault):
    """一輪；回寫進 log 的那筆，沒變動回 None（不記，第 4 點）。"""
    if config.get(vault, KEY) <= 0:
        return None
    where = machine.at(vault, LOCK_POSIX)
    where.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(where, timeout=0, stale=RUN_LIMIT + 600)
    try:
        lock.__enter__()
    except TimeoutError:
        return {"result": "skip", "why": "上一輪還在跑"}
    try:
        changed = changes_count(vault)
        if not changed:
            return None
        if batches.busy_any(vault):
            return {"result": "skip", "why": "有對話正在整理", "changes": changed}
        return dict(_claude(vault), changes=changed)
    finally:
        lock.__exit__(None, None, None)


def _run(vault):
    try:
        row = run_once(vault)
        if row:
            _log(vault, row)
    except Exception as e:  # noqa: BLE001  排程跑的，沒人看得到輸出
        ledger.log_error(vault, f"自動整理沒跑完：{type(e).__name__}: {str(e)[:200]}", source="auto-ingest")
    return 0


def _switch(vault, minutes):
    import contextlib
    import io
    from kb import config_cli, journal_cli
    with contextlib.redirect_stdout(io.StringIO()) as said:
        code = config_cli._set(vault, KEY, str(minutes), False, journal_cli.in_conversation(vault))
    if code:
        print(said.getvalue().strip())
        return code
    got = schedule.ensure_auto(vault)
    if minutes and got == "failed":
        print(SCHEDULE_FAILED)
        return 1
    print(ON_TEXT.format(m=_every(minutes)) if minutes else OFF_TEXT)
    return 0


def _every(minutes):
    return f"{minutes // 60} 小時" if minutes % 60 == 0 else f"{minutes} 分鐘"


def _status(vault):
    m = config.get(vault, KEY)
    print(f"自動整理：{'每 ' + _every(m) if m > 0 else '關'}")
    try:
        rows = machine.at(vault, LOG_POSIX).read_text(encoding="utf-8").splitlines()[-5:]
    except OSError:
        rows = []
    for line in rows:
        print("- " + line)
    return 0


def run(args):
    vault = inventory_cli.find_vault(args)
    if vault is None:
        if args.action == "run":
            schedule.forget(getattr(args, "task", None))
            return 0
        print(inventory_cli.NOT_IN_VAULT)
        return 3
    if args.action == "run":
        return _run(vault)
    if args.action == "status":
        return _status(vault)
    if args.action == "off":
        return _switch(vault, 0)
    minutes = args.minutes if args.minutes is not None else (config.get(vault, KEY) or ON_MINUTES)
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        print(BAD_MINUTES)
        return 3
    return _switch(vault, minutes)
