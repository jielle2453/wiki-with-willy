"""以前沒清乾淨的「不想讓 AI 看到」（D-614 裁定 9，B-864）：0.67.3 以前路徑太長的卡看不到、刪不掉，卻說清好了。升級後補清一次。
只看 kind=hidden 而且標了清完的排除；認卡照 purge.leftover_ids（清冊沒有現行的那份、原檔全在那夾）。整段持 sources.json 的鎖，
照那時的設定做：改回可以讀的、一般「不讀」的都不動。有要清的先把那條改回 pending 記 leftover，再走 purge；綜合卡還引用、檔開著就留著
pending，下次健檢或 kb folders purge 接著清。還原用的快照不自動刪，開一件讓她決定。都不說夾名、檔名。
lint.json 的 hidden_leftover：{"done","cards"（補清掉幾張）,"snapshots"（補清那時就在的快照檔名）}。只在整理台做，同 excel_misread。
"""
import re
from datetime import date

from kb._lib import cards, inventory, machine, pending, purge
from kb._lib import sources as sources_lib
from kb._lib.io import FileLock
from kb.lint import runner, state
from kb.lint.checks.excel_misread import due  # noqa: F401  同一台做

SCOPE = "local"
NAME = "以前沒清乾淨的不讀的夾"
KEY = "hidden_leftover"
DONE_TEXT = "不想讓 AI 看到的夾，有 {n} 張之前沒清掉的，這次清掉了。你自己另外存的備份裡可能還有。"
SNAPSHOT_TEXT = "還原用的快照裡還有：{n} 份（{days}），刪了就不能還原到那幾天，要不要刪？"
DELETE = "快照也刪"  # 她答這個才刪；記法是 kb pending resolve --how，一字不差
WAIT_TEXT = "不想讓 AI 看到的夾，之前有卡沒清掉，現在還沒清完：{why}。"
BLOCKED = "還有綜合卡寫著裡面的內容，下次整理會重寫再清"


def _state(vault):
    return state.load(vault).get(KEY) or {}


def snapshots(vault):
    """補清那時就在、現在還在的快照。"""
    have = set(purge.snapshot_names(vault))
    return [s for s in _state(vault).get("snapshots") or [] if s in have]


def _day(vault, name):
    """快照是哪天的：檔名寫的，沒寫看檔案時間。"""
    m = re.search(r"\d{4}-\d{2}-\d{2}", name)
    return m.group(0) if m else date.fromtimestamp((machine.at(vault, ".system/snapshots") / name).stat().st_mtime).isoformat()


def answered(vault):
    """她答了「快照也刪」、還開著的那幾件：回 ([編號], 問她時講的那幾份裡現在還在的)。沒答、答別的、已關都是空的。"""
    items = [i for i in pending.load(vault)["items"] if i.get("check") == KEY and i.get("status") == "open"
             and (i.get("answer") or {}).get("how") == DELETE]
    told = {s for i in items for s in i["answer"].get("snapshots") or []}
    return [i["id"] for i in items], [s for s in snapshots(vault) if s in told]


def _clean(ctx):
    """回 (都看完了嗎, [還沒清完的原因])。"""
    vault, why, unread = ctx.vault, [], False
    with FileLock(machine.at(vault, sources_lib.SOURCES_REL)):
        sources = sources_lib.Sources(vault, sources_lib.load_raw(vault))
        rows = [(src["alias"], ex) for src in sources.exclude_owners() for ex in src["excludes"] if ex.get("kind") == "hidden"]
        if rows:
            inventory.load(vault)  # 讀不到就丟出去、這項算沒查成：不知道哪些還在用，不刪
            unread = any(b.get("unread") for b in cards._scan_groups(vault)[1])
        for alias, ex in rows:
            spec = ex["spec"]
            if ex.get("purge") == sources_lib.PURGE_PENDING:
                if not purge._row(vault, alias, spec).get("leftover"):
                    continue  # 她這次才設的，照一般流程清
            elif purge.leftover_ids(vault, purge.folder_uri(alias, spec)):
                purge.start_leftover(vault, alias, spec, ctx.turn_id)
            else:
                continue
            try:
                got = purge.purge(vault, alias, spec, ex["root"], ctx.turn_id)
            except purge.Blocked:
                why.append(BLOCKED)
                continue
            if got["remaining"]:
                why.append(f"{purge.left_words(got['remaining'])}（{purge.next_step(got['remaining'])}）")
                continue
            purge.mark_done(vault, alias, spec, ctx.turn_id)
            _record(vault, got)
    return not why and not unread, why


def _record(vault, got):
    def change(d):
        st = d[KEY] or {}
        d[KEY] = dict(st, done=bool(st.get("done")), cards=(st.get("cards") or 0) + got["cards"],
                      snapshots=sorted(set(st.get("snapshots") or []) | set(got["snapshots_left"])))
        return True
    state.change(vault, change)


def _told(vault):
    """清掉幾張、快照要不要刪；一直回著，她沒答之前不會被當成條件消失關掉。又清掉別的算新的一件。"""
    n = _state(vault).get("cards") or 0
    if not n:
        return []
    names, data = snapshots(vault), {}
    if names:
        days = "、".join(sorted({_day(vault, s) for s in names}))
        text = DONE_TEXT.format(n=n) + SNAPSHOT_TEXT.format(n=len(names), days=days)
        data["confirm"] = {"how": DELETE, "snapshots": names}
        results = [{"label": "刪掉", "note": f"她親口說要刪才做：先跑 kb pending resolve <這件的編號> --how \"{DELETE}\"（一字不差，這時還不會關），"
                                           "再跑 kb folders purge --snapshots，照念；刪完會自己關"},
                   {"label": "留著", "note": "跑 kb pending resolve <這件的編號> --how \"留著\""}]
    else:
        text = DONE_TEXT.format(n=n)
        results = [{"label": "知道了", "note": "跑 kb pending resolve <這件的編號> --how \"知道了\""}]
    return [runner.finding(KEY, "decide", f"{KEY}:{n}", text, once=True, data=dict(data, results=results))]


def finish(vault, got, turn_id):
    """kb folders purge 接手清完的：記下來、當場開那件，不等下次健檢。"""
    _record(vault, got)
    for f in _told(vault):
        pending.add_lint(vault, f["key"], f["text"], f["data"], turn_id, once=True, check=KEY, fp=runner._fp(f["items"]))


def run(ctx):
    why = []
    if not _state(ctx.vault).get("done"):
        done, why = _clean(ctx)
        ctx.forget("cards", "synthesis", "findings", "findings_archive", "statements_archive", "rulings", "entities", "mounts", "collect")
        state.change(ctx.vault, lambda d: d.update({KEY: dict(d[KEY] or {}, done=done)}) or True)
    out = _told(ctx.vault)
    if why:
        out.append(runner.finding(KEY, "decide", f"{KEY}:wait", WAIT_TEXT.format(why="、".join(dict.fromkeys(why))), items=why,
                                  data={"results": [{"label": "知道了", "note": "跑 kb pending resolve <這件的編號> --how \"知道了\""}]}))
    return out
