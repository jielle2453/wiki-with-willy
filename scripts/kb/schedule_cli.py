"""kb schedule list [--json]、kb schedule prune [--under <夾>] [--json]（B-698 第 5 節，D-573）：看與清這台 wiki-with-willy\\ 底下的排程。
服務人員與開發用，不用在知識庫裡也能跑；skill 不教 AI 主動跑（manage 的 reference 只在她說電腦很慢、一直檢查逾時時看 list）。
prune 刪指向的夾不在或不是知識庫了的；--under 再加上路徑在那個夾底下的（測試收尾用）。刪之前先印要刪的清單。"""
import argparse
import json

from kb._lib import schedule

UNSUPPORTED = "這台不是 Windows，或設了不碰排程的環境變數：沒有排程可看"
NONE = "這台沒有 wiki-with-willy 的排程"
HEAD = "這台有 {n} 個 wiki-with-willy 的排程："
NOTHING = "沒有要刪的排程"
WILL = "要刪 {n} 個排程："
DONE = "刪掉 {n} 個"
FAILED = "刪不掉：{name}（{why}）"
QUERY_FAILED = "查不到這台的排程：{why}"


def add_arguments(sub):
    sp = sub.add_subparsers(dest="action", metavar="<動作>", required=True)
    ls = sp.add_parser("list", help="列這台所有 wiki-with-willy 的排程：名稱、啟用、指向的知識庫、在不在、上次跑")
    ls.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")
    pr = sp.add_parser("prune", help="刪掉指向的夾不在或不是知識庫的；--under 再加上那個夾底下的")
    pr.add_argument("--under", help="這個夾底下的也刪（測試收尾用）")
    pr.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _state(t):
    if not t["vault"]:
        return "看不出指向哪個知識庫"
    if not t["exists"]:
        return "夾不在了"
    return "是知識庫" if t["is_vault"] else "不是知識庫"


def _line(t):
    on = "啟用" if t["enabled"] else "停用"
    last = f"；上次 {t['last_run']}（結果 {t['last_result']}）" if t["last_run"] else ""
    return f"- {t['name']}：{on}；{t['vault'] or '（沒有 --vault）'}（{_state(t)}）{last}"


def _out(as_json, text, data):
    print(json.dumps(data, ensure_ascii=False) if as_json else text)


def run(args):
    as_json = getattr(args, "json", False)
    try:
        tasks = schedule.list_tasks()
    except schedule.Skipped:
        _out(as_json, UNSUPPORTED, {"ok": True, "supported": False, "tasks": []})
        return 0
    except (schedule.Failed, OSError, schedule.subprocess.SubprocessError) as e:
        why = str(e.args[0] if e.args else e)
        _out(as_json, QUERY_FAILED.format(why=why), {"ok": False, "message": QUERY_FAILED.format(why=why)})
        return 1
    if args.action == "list":
        text = HEAD.format(n=len(tasks)) + "\n" + "\n".join(_line(t) for t in tasks) if tasks else NONE
        _out(as_json, text, {"ok": True, "supported": schedule.WINDOWS, "tasks": tasks})
        return 0
    targets = schedule.prune_targets(tasks, args.under)
    if not targets:
        _out(as_json, NOTHING, {"ok": True, "targets": [], "deleted": [], "failed": []})
        return 0
    if not as_json:
        print(WILL.format(n=len(targets)) + "\n" + "\n".join(_line(t) for t in targets), flush=True)
    done, failed = schedule.prune(targets)
    lines = [DONE.format(n=len(done))] + [FAILED.format(name=n, why=w) for n, w in failed]
    _out(as_json, "\n".join(lines), {"ok": not failed, "targets": targets, "deleted": done,
                                     "failed": [{"name": n, "why": w} for n, w in failed]})
    return 0 if not failed else 1
