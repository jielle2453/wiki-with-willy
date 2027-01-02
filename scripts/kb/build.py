"""kb build status／start／env／set／facts／done／redo／adopt／report（build 第 2 點，D-189～D-194）。

本體在 _lib/build；這裡只拆參數、印人讀或 JSON。不收 --vault：建置在 cwd（桌面版開對話時選的資料夾）。
拒絕句一字不差、exit 3（--json 時也印那一句）。env、facts、adopt --check、report --facts 只讀；
start、set、done、redo、report --from 寫 build.json（或報告）並記一段工作日誌程式段（D-085），對話裡叫的併進回合。
facts、report、adopt 只在建置中的知識庫跑，建好的照 status 那句擋（第一輪修 S9）；adopt --check 在還不是知識庫的夾也能跑。
終端機不印舊 wiki 的內容（adopt --extract 只印段數）。
"""
import argparse
import json
import os
import sys
from pathlib import Path

from kb import journal_cli
from kb._lib import batches, entities, profile
from kb._lib import build as lib
from kb._lib import io as kio

CLI_LOCK_TIMEOUT = 30
LOCK_BUSY = "等不到鎖，沒有寫入"
LEVEL_TEXT = {"ok": "可以", "warn": "注意", "fail": "不行"}
STEP_CHOICES = [s for s in (*lib.STEPS, *lib.GONE_STEPS) if s != "done"]  # 拿掉的步驟照收，由 _lib/build 說「沒有這一步了」


def add_arguments(sub):
    subs = sub.add_subparsers(dest="build_command", metavar="<子子命令>", required=True)
    st = subs.add_parser("status", help="建置做到哪、這一步做什麼", description="印目前這一步與要跑的指令；還沒開始從環境那步起。")
    st.add_argument("--takeover", action="store_true", help="接手建置：另一個對話已經關掉了，鎖換成這個對話")
    sa = subs.add_parser("start", help="開始建置：在這個資料夾建知識庫", description="在目前的資料夾跑 kb init、記下環境檢查。")
    ev = subs.add_parser("env", help="檢查這台電腦（只讀）", description="Python、kb、信任、自動記憶、智慧型應用程式控制、PDF 元件、Office、磁碟、舊 llm-wiki。")
    se = subs.add_parser("set", help="記下最想問什麼、幾個人用、舊 wiki 在哪、先不讀哪個夾、要不要開自動整理",
                         description="people：幾個人用（她的原話）；adopt：舊 llm-wiki 的資料夾；helper：這次建置派不派製卡助手（on／off）；"
                                     "auto：要不要打開自動整理（on／off，資料夾加好就開）；wants：以後最想問什麼（原話）；"
                                     "later：先不讀的夾（<別名>/<夾>，可以重複跑），交付報告之後接著讀。")
    se.add_argument("key", choices=["people", "adopt", "helper", "auto", "wants", "later"], help="要記哪一項")
    se.add_argument("value", help="值（有空白加引號）")
    fa = subs.add_parser("facts", help="盤點（只讀）", description="每個來源幾份、什麼格式、哪些夾、讀不到幾份與原因、大約多久。")
    dn = subs.add_parser("done", help="這一步做完了", description="程式驗前提，過了往下一步。")
    dn.add_argument("step", choices=STEP_CHOICES, help="步驟名")
    rd = subs.add_parser("redo", help="回到做過的一步", description="例：綜合卡重來 → kb build redo synthesis。")
    rd.add_argument("step", choices=STEP_CHOICES, help="步驟名")
    ad = subs.add_parser("adopt", help="收舊 llm-wiki", description="--check 只看舊 wiki 有什麼；--extract 切成段給製卡助手讀。")
    ad.add_argument("path", help="舊 llm-wiki 的資料夾")
    how = ad.add_mutually_exclusive_group(required=True)
    how.add_argument("--check", action="store_true", help="只看，不寫")
    how.add_argument("--extract", action="store_true", help="切段寫進 .system/temp/adopt/")
    rp = subs.add_parser("report", help="交付報告", description="--facts 給數字與清單；--from 把寫好的那份放進 系統/建置報告.md。")
    which = rp.add_mutually_exclusive_group(required=True)
    which.add_argument("--facts", action="store_true", help="數字與清單（只讀）")
    which.add_argument("--from", dest="from_md", help="在工作區寫好的報告")
    for p in (st, sa, ev, se, fa, dn, rd, ad, rp):
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _out(as_json, lines, payload):
    print(json.dumps(payload, ensure_ascii=False) if as_json else "\n".join(lines))


def _journal(vault, note, changed, command):
    journal_cli.record_program_or_warn(vault, note, changed, command, journal_cli.in_conversation(vault))


TOOL_TEXT = {"pdf": "讀 PDF 的", "docs": "做 Word 和簡報的", "node": "Node.js"}
AUTO_CANNOT = "這台開不了自動整理"
AUTO_CLOSED = "沒開；之後放了新檔，說「整理」"
CONTINUE_DO = "kb cards dispatch --json"
CONTINUE_TEXT = f"先不讀的夾放回來了：接著跑 {CONTINUE_DO}，不用再問份數那題"
BUILD_CHANGED = [{"path": lib.BUILD_POSIX, "action": "modify"}]


def _status(cwd, args, as_json):
    got = lib.status(cwd, args.takeover)
    lines = [f"建置：現在是「{lib.STEP_TEXT[got['step']]}」"] + [f"- {d}" for d in got["do"]] + \
        [f"讀：{got['read']}", f"做完跑：{got['after']}"]
    if got["not_empty"]:
        lines.insert(1, "這個夾裡已經有東西")
    _out(as_json, lines, got)
    return 0


def _start(cwd, as_json):
    vault, data = lib.start(cwd)
    line = lib.DONE_LINE.format(step=lib.STEP_TEXT["env"], next=lib.STEP_TEXT["setup"])
    _out(as_json, [line], {"vault": str(vault), "step": data["step"], "env": data["env"]["items"], "message": line})
    return 0


def _env(cwd, as_json):
    items = lib.env_items(cwd)
    lines = [f"{LEVEL_TEXT[i['level']]}：{i['text']}" + (f"（要裝：{i['fix']}）" if i.get("fix") else "") for i in items]
    tools = lib.tools(cwd)
    if tools["missing"]:
        lines.append("缺的工具：" + "、".join(TOOL_TEXT[x] for x in tools["missing"]))
    _out(as_json, lines, {"items": items, "tools": tools})
    return 0


def _set(cwd, args, as_json):
    if args.key == "helper" and args.value.strip() not in lib.HELPER_VALUES:  # 跟 argparse choices 一樣 exit 2
        print(lib.BAD_HELPER, file=sys.stderr)
        return 2
    if args.key == "auto" and args.value.strip() not in lib.AUTO_VALUES:
        print(lib.BAD_AUTO, file=sys.stderr)
        return 2
    vault, _data, line = lib.set_value(cwd, args.key, args.value)
    _journal(vault, line, BUILD_CHANGED, "build set")
    payload, lines = {"key": args.key, "value": _data.get(args.key), "message": line}, [line]
    if args.key == "auto" and "setup" in _data["done"]:  # 資料夾加好之後才改答案：當場開關（D-650）
        payload["auto_ingest"] = _open_auto(vault, _data) if _data["auto"] == "on" else _close_auto(vault)
        lines += [payload["auto_ingest"]] if payload["auto_ingest"] else []
    _out(as_json, lines, payload)
    return 0


def _vault(cwd):
    return Path(os.path.realpath(str(lib.building(cwd))))


def _in_vault(cwd):
    from kb._lib import vault_find
    return (Path(cwd) / ".system").is_dir() or vault_find.find_vault(str(cwd)) is not None


def _facts(cwd, as_json):
    got = lib.facts(_vault(cwd))
    lines = []
    for s in got["sources"]:
        bad = s["unreadable"]
        why = "、".join(f"{k} {n}" for k, n in bad["reasons"].items())
        dup = f"（其中 {s['duplicates']} 份跟別的檔內容一樣，只做一張卡）" if s["duplicates"] else ""
        lines.append(f"{s['alias']}：{s['files']} 份{dup}" + (f"，讀不到 {bad['count']} 份（{why}）" if bad["count"] else ""))
        lines += [f"- {f['name']}：{f['files']} 份" for f in s["folders"]]
    est = got["estimate"]
    lines.append(f"共 {got['total']} 份；要整理 {est['files']} 份，{est['text']}" + (f"；{est['usage']}" if est["usage"] else ""))
    _out(as_json, lines, got)
    return 0


def _open_auto(vault, data):
    """資料夾加好了，她在建置時說要自動整理就在這裡打開（D-637、D-650）；回要印的那句，沒開回 None。打不開不擋建置；
    已經開著的不動，只說現況（中途她自己說過「自動整理打開」）；設定開著、排程沒建成的再試一次，不行就照實說（裁定 7）。"""
    from kb import auto_ingest
    from kb._lib import config, ledger, schedule
    try:
        minutes = config.get(vault, auto_ingest.KEY)
        if minutes > 0:
            if not auto_ingest.can(vault):
                return AUTO_CANNOT
            if schedule.ensure_auto(vault) == "failed" and not _task_there(vault):
                return auto_ingest.SCHEDULE_FAILED
            return auto_ingest.on_text(minutes)
        if data.get("auto") != "on":
            return None
        if not auto_ingest.can(vault):
            return AUTO_CANNOT
        return auto_ingest.switch(vault, auto_ingest.ON_MINUTES)[1]
    except Exception as e:  # noqa: BLE001  建置已經算完成，這裡出錯只講打不開
        ledger.log_error(vault, f"建置打開自動整理失敗：{type(e).__name__}: {str(e)[:200]}", source="build")
        return auto_ingest.SCHEDULE_FAILED


def _task_there(vault):
    """排程其實在嗎：電腦忙時短查會逾時，說設不起來之前多等一下再看一次。"""
    from kb._lib import schedule
    try:
        return schedule._schtasks(["schtasks", "/query", "/tn", schedule.auto_task_name(vault)], timeout=15)[0] == 0
    except (schedule.Failed, schedule.Skipped, OSError):
        return False


def _close_auto(vault):
    """中途改說不要：開著就關，回要印的那句；本來就關著回 None。"""
    from kb import auto_ingest
    from kb._lib import config
    return auto_ingest.switch(vault, 0)[1] if config.get(vault, auto_ingest.KEY) > 0 else None


def _report_auto(vault, line):
    """補進報告；補不了（檔被佔著）不擋：建置已經記成做完，後面的話與 continue 照印。"""
    from kb._lib import ledger
    try:
        if lib.report_auto(vault, line):
            _journal(vault, "建置報告補上自動整理開了沒", [{"path": lib.REPORT_POSIX, "action": "modify"}], "build done")
    except Exception as e:  # noqa: BLE001
        ledger.log_error(vault, f"建置報告補不上自動整理那行：{type(e).__name__}: {str(e)[:200]}", source="build")


def _done(cwd, args, as_json):
    vault, data, line = lib.done(cwd, args.step)
    _journal(vault, line, BUILD_CHANGED, "build done")
    payload, lines = {"step": args.step, "next": data["step"], "message": line}, [line]
    if args.step in ("setup", "finish"):  # finish 再看一次：資料夾加好那時沒開成的
        off = args.step == "setup" and data.get("auto") == "off"  # 訪談重來改說不要：上次開的關掉
        payload["auto_ingest"] = _close_auto(vault) if off else _open_auto(vault, data)
        lines += [payload["auto_ingest"]] if payload["auto_ingest"] else []
    if args.step == "finish":
        _report_auto(vault, payload["auto_ingest"] or AUTO_CLOSED)
    if args.step == "finish" and data.get("continuing"):
        payload["continue"] = CONTINUE_DO
        lines.append(CONTINUE_TEXT)
    _out(as_json, lines, payload)
    return 0


def _redo(cwd, args, as_json):
    vault, data, line = lib.redo(cwd, args.step)
    _journal(vault, line, BUILD_CHANGED, "build redo")
    _out(as_json, [line], {"step": data["step"], "message": line})
    return 0


def _adopt(cwd, args, as_json):
    if args.check:
        if _in_vault(cwd):
            _vault(cwd)  # 建好的知識庫照 status 那句擋
        got = lib.adopt_check(args.path)
        linked = "、".join(x["path"] + ("" if x["exists"] else "（找不到）") for x in got["linked"])
        lines = [f"舊 wiki：{got['path']}", f"raw：{got['raw'] or '沒有'}" + (f"；外掛的夾：{linked}" if linked else ""),
                 f"wiki 頁 {got['wiki_pages']} 頁；hot.md {got['hot_chars']} 字；log.md {got['log_chars']} 字；"
                 f"規則 {got['rules']} 條；日程 {got['agenda']} 條"]
        if got["skipped"]:
            lines.append("檔名像密碼、不讀：" + "、".join(got["skipped"]))
        _out(as_json, lines, got)
        return 0
    vault = _vault(cwd)
    got = lib.adopt_extract(vault, args.path)
    lines = [f"切好了：{len(got['chunks'])} 段（{len(got['files'])} 份檔）"]
    if got["skipped"]:
        lines.append("檔名像密碼、沒讀：" + "、".join(got["skipped"]))
    _out(as_json, lines, got)
    return 0


def _report(cwd, args, as_json):
    if args.facts:
        got = lib.report_facts(_vault(cwd))
        _out(as_json, lib.numbers_lines(got), got)
        return 0
    vault = lib.report_from(cwd, args.from_md)
    changed = [{"path": lib.REPORT_POSIX, "action": "modify"}, {"path": lib.BUILD_POSIX, "action": "modify"}]
    _journal(vault, "寫了建置報告", changed, "build report")
    _out(as_json, [lib.REPORT_OK], {"path": lib.REPORT_POSIX, "message": lib.REPORT_OK})
    return 0


def run(args):
    kio.LOCK_TIMEOUT = CLI_LOCK_TIMEOUT
    as_json = getattr(args, "json", False)
    cwd = Path(os.getcwd())
    command = args.build_command
    try:
        if command == "status":
            return _status(cwd, args, as_json)
        if command == "start":
            return _start(cwd, as_json)
        if command == "env":
            return _env(cwd, as_json)
        if command == "set":
            return _set(cwd, args, as_json)
        if command == "facts":
            return _facts(cwd, as_json)
        if command == "done":
            return _done(cwd, args, as_json)
        if command == "redo":
            return _redo(cwd, args, as_json)
        if command == "adopt":
            return _adopt(cwd, args, as_json)
        return _report(cwd, args, as_json)
    except lib.Refused as e:
        print(str(e))
        return 3
    except TimeoutError:
        print(LOCK_BUSY)
        return 3
    except (ValueError, batches.Unreadable, entities.Unreadable, profile.ProfileError) as e:
        print(f"狀態檔讀不到：{e}")
        return 3
    except OSError as e:
        print(f"沒有寫入：{type(e).__name__}: {e}")
        return 3
