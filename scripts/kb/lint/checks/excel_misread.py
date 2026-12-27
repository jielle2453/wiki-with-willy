"""以前抽字讀錯的 Excel 卡（D-613，B-859）：0.67.3 以前空格會讓後面的值往左補位、長數字只留 10 位，照它做的卡要重做一次。
掃一次清冊裡已經有卡的 Excel（lint.json 的 excel_misread 記掃到哪；讀得到別台掃完的就接它的，git 同步的庫讀不到），一次最多 SCAN_SECONDS 秒，掃不完下次接著；
全部掃完才決定：ingest_auto_max 份以內直接標重做（清冊 redo_why），超過先問她。讀不了、被守門擋的留著，下次健檢再試。
只在整理台掃；沒設整理台就跟共用的檢查同一台。開原檔先過 convert.gate。
卡檔頭有新的「抽字版本」就是新抽字做的，不看也不標（B-897）；沒有的才看，掃完之後才同步過來的也看；標了還沒照新抽字重寫、記號就沒了的再標（同一份卡檔只標一次）。
標好的開一件待處理講影響（一批合成一件，她答過不再開）。
"""
import time
from pathlib import Path

from kb._lib import cards as cards_lib
from kb._lib import config, extract, inventory, ledger, machine, pending
from kb._lib.io import read_json
from kb._lib import sources as sources_lib
from kb.lint import runner, state

SCOPE = "local"
NAME = "以前抽字讀錯的 Excel 卡"
KEY = "excel_misread"
SCAN_SECONDS = 60
SHOWN = 20
IMPACT = "之前從這幾份查到的金額、數量或長號碼可能不對，已經拿去用的請對一下原檔。"
TOLD_TEXT = "有 {n} 份 Excel 以前可能讀錯欄或數字，已標成要重讀，下次整理會照原檔重寫。" + IMPACT + "（{names}）"
ASK_TEXT = "有 {n} 份 Excel 以前可能讀錯欄或數字，要不要照原檔重讀？" + IMPACT + "（{names}）"
REDONE_TEXT = "有 {n} 份 Excel 以前可能讀錯欄或數字，已經照原檔重寫。" + IMPACT + "（{names}）"
DONE_TEXT = "把 {n} 份以前可能讀錯欄或數字的 Excel 標成要重讀"


def due(ctx):
    if config.ingest_machine(ctx.vault):
        return config.ingest_here(ctx.vault)
    return ctx.shared


def _uri(entry):
    return str((entry.get("locations") or [{}])[0].get("uri") or "")


def _names(entries):
    names = [_uri(e).rpartition("/")[2] for e in entries]
    return "、".join(names[:SHOWN]) + (f"……共 {len(names)} 份" if len(names) > SHOWN else "")


def _others(vault):
    """讀得到的別台的掃描紀錄（同一個共用夾的庫；.system/機器/ 不進 git，git 同步的庫沒有）。"""
    mine, out = machine.folder(vault), []
    for p in sorted(Path(vault, machine.ROOT_POSIX).glob("*/lint.json")):
        if p.parent.name == mine:
            continue
        try:
            got = (read_json(p) or {}).get(KEY)
        except (ValueError, OSError, AttributeError) as e:
            ledger.log_error(vault, f"別台的 {p.parent.name}/lint.json 讀不到，Excel 卡這台自己掃：{type(e).__name__}", source="lint")
            continue
        if isinstance(got, dict) and got.get("done"):
            out.append(got)
    return out


def _asks(vault):
    """先問她的那幾件（答過的也算，新的在後）。"""
    return [i for i in pending.load(vault)["items"] if i.get("key") == f"{KEY}:ask"]


def asked_ids(vault):
    """她說好要重讀的那幾份（kb cards redo --misread）：編號從最近一次問她的那件拿，她回答的不一定是掃的那台，也可能先說不用管又改口；
    問完之後才重寫過、標過的不算。"""
    ctx, asks = runner.Context(vault), _asks(vault)
    if not asks:
        return []
    entries = candidates(ctx)
    return [i for i in (asks[-1].get("data") or {}).get("ids") or [] if i in entries and _usable(entries[i])]


def candidates(ctx):
    """{編號: 條目}：是 Excel、有卡、卡上沒有新的抽字版本、沒為這個原因標過、也沒在等重做的；含暫時不見、封存的
    （_scan 留著下次再看，不然回來就沒人看了）。"""
    return {e["id"]: e for e in ctx.inventory()
            if e.get("id") in ctx.cards() and inventory.is_file_uri(_uri(e))
            and Path(_uri(e)).suffix.lower() in extract.EXCEL_EXTS and not cards_lib.misread(e) and not e.get("redo")
            and not cards_lib.read_right(ctx.cards()[e["id"]]["front"])}


def _fp(ctx, fid):
    return str(ctx.cards()[fid]["front"].get("指紋") or "")[:12]


def _usable(entry):
    """現在能看、能標嗎：現行、沒封存。"""
    return entry.get("status") == "active" and not entry.get("archived")


def _scan(ctx, entries, st):
    """照編號掃沒看過的，把結果記進 st：hits 受影響的、retry 讀不了的、seen 看過沒事的（{編號: 卡上指紋前 12 碼}，照新內容
    重做過的要再看）、next 掃到哪（全部掃完是 None、done 是 True）。"""
    from kb import convert
    vault, end = ctx.vault, time.monotonic() + SCAN_SECONDS
    sources, cap = sources_lib.load(vault), ctx.config("fingerprint_max_bytes")
    retry = [i for i in st.get("retry") or [] if i in entries]
    hits = {i for i in st.get("hits") or [] if i in entries}
    seen = {i: v for i, v in (st.get("seen") or {}).items() if i in entries and v == _fp(ctx, i)}
    new = [i for i in sorted(entries) if i not in seen and i not in hits and i not in retry]
    away = sorted(i for i in hits if not _usable(entries[i]))  # 掃到之後才封存或不見的：先不標，回來再看
    hits -= set(away)
    again = retry + away
    left, last, first = set(new), st.get("next"), True
    for fid in new + retry:
        if time.monotonic() >= end:
            break
        entry, bad = entries[fid], None
        try:
            path = inventory.path_of(vault, sources, _uri(entry))
            if _usable(entry):
                convert.gate(vault, sources, entry, path)
                bad = extract.xlsx_misread(path, cap, lambda: time.monotonic() >= end)
        except extract._TooBig:
            pass  # 讀不了，不是時間到
        except extract._Stopped:
            if not first:
                break  # 時間到：這份下次從頭看
        except (convert.Refused, extract.Unreadable, OSError):
            pass
        first = False
        again = [i for i in again if i != fid]
        if bad is None:
            again.append(fid)  # 排到最後：一份掃不完的大檔才不會每次都擋在前面
        elif bad:
            hits.add(fid)
        elif cards_lib.card_state(vault, entry, ctx.cards()[fid]) != "changed":  # 卡照舊的原檔做的：看的不是那一版，不能算看過
            seen[fid] = _fp(ctx, fid)
        if fid in left:
            left.discard(fid)
            last = fid
    st.update(done=not left, next=last if left else None, retry=again, hits=sorted(hits), seen=seen)


def _save(ctx, st):
    state.change(ctx.vault, lambda d: d.update(excel_misread=dict(st)) or True, ctx.turn_id)


def _remark(ctx):
    """標了還沒重寫、記號就沒了的再標一次，原因照舊（還是原來那一批，不另開一件）。回幾份。"""
    again = {}
    for e in ctx.inventory():
        card = ctx.cards().get(e.get("id"))
        if card and _usable(e) and cards_lib.misread_undone(ctx.vault, e, card):
            again.setdefault(e["redo_why"], []).append(e["id"])
    for why, ids in again.items():
        cards_lib.mark_redo_many(ctx.vault, ids, ctx.turn_id, why=why)
    if again:
        ctx.forget("inventory", "synthesis", "findings", "collect")
    return sum(len(ids) for ids in again.values())


def run(ctx):
    marked = _remark(ctx)
    st, others = dict(state.load(ctx.vault).get(KEY) or {}), _others(ctx.vault)
    if not st.get("done") and others:
        st = dict(others[0])  # 別台掃完了：接它的，不重掃
    entries = candidates(ctx)
    _scan(ctx, entries, st)
    out = [runner.finding(KEY, "number", KEY, "", data={"hits": len(st["hits"]), "unreadable": len(st["retry"])})]
    hits = st["hits"] if st["done"] else []  # 沒掃完不先標：分幾次標會繞過份數的門檻
    asks = [i for i in _asks(ctx.vault) if not i.get("cleared") and i.get("how") != pending.LINT_GONE_HOW]  # 還開著，或她答過的
    told = {x for i in asks if i.get("status") != "open" for x in (i.get("data") or {}).get("ids") or []}
    new = [i for i in hits if i not in told]  # 她答過的照她的；之後才同步過來的舊卡另外算
    waiting = any(i.get("status") == "open" for i in asks)
    direct = new if not waiting and len(new) <= ctx.config("ingest_auto_max") else []
    ask = [i for i in new if i not in direct]
    _save(ctx, st)
    if asks and not ask and (not st["done"] or told & set(hits)):  # 問過的還算數（這次沒掃完，或她說不用管的還在）：照原樣回，不然會被當成已經不成立而關掉、之後重問
        last = next(i for i in reversed(asks) if not st["done"] or i.get("status") != "open")
        out.append(runner.finding(KEY, "decide", last["key"], last["text"], items=(last.get("data") or {}).get("ids") or [],
                                  data=last.get("data"), once=True))
    if ask:
        found = [entries[i] for i in ask]
        out.append(runner.finding(
            KEY, "decide", f"{KEY}:ask", ASK_TEXT.format(n=len(ask), names=_names(found)), items=ask,
            data={"ids": ask, "results": [{"label": "好，重讀", "do": ["kb cards redo --misread"],
                               "note": "跑完照 ingest skill 整理（交製卡助手在背景做），跟她說幾份、大約多久"}]}))
    if direct:
        got = cards_lib.mark_redo_many(ctx.vault, direct, ctx.turn_id, why=cards_lib.misread_why(_batch(ctx)))
        marked += len(got["cards"])
        _save(ctx, dict(st, hits=[i for i in hits if i not in direct]))
        ctx.forget("inventory", "synthesis", "findings", "collect")
    if marked:
        out.append(runner.finding(KEY, "fix", KEY, "", apply=lambda _ctx: DONE_TEXT.format(n=marked)))
    return out + _told(ctx)


def _batch(ctx):
    """這一批的日期；今天標過一批了就加 -2、-3：同一天第二批要另開一件，不然她答過第一件就看不到。"""
    used, day, n = {cards_lib.misread_day(e) for e in ctx.inventory()}, ctx.today, 2
    while day in used:
        day, n = f"{ctx.today}-{n}", n + 1
    return day


def _told(ctx):
    """健檢直接標的（redo_why 帶日期）一批一件；不帶 file_ids：封存其中一份時整件會被藏起來。一直回著，她沒答之前不會被當成條件消失關掉。
    全部重寫完換成「已經照原檔重寫」。"""
    def waiting(e):
        card = ctx.cards().get(e["id"])
        return not card or (cards_lib.card_state(ctx.vault, e, card) == "redo" or cards_lib.misread_undone(ctx.vault, e, card))
    days = {}
    for e in ctx.inventory():
        day = cards_lib.misread(e) and cards_lib.misread_day(e)
        if day and _usable(e) and not e.get("skip_kind"):
            days.setdefault(day, []).append(e)
    return [runner.finding(KEY, "decide", f"{KEY}:{day}",
                           (TOLD_TEXT if any(map(waiting, rows)) else REDONE_TEXT).format(n=len(rows), names=_names(rows)), once=True,
                           items=[e["id"] for e in rows],
                           data={"ids": [e["id"] for e in rows], "results": [{"label": "知道了", "note": "跑 kb pending resolve <這件的編號> --how \"知道了\""}]})
            for day, rows in sorted(days.items())]


def refresh(vault, turn_id=None):
    """待處理那件還開著：照現在重寫好了沒換句子，不等下次健檢；換了的話，先放著的也拿回前面。turn_id 沒給開程式自己的回合。
    出錯只記 log。"""
    try:
        opened = {i.get("key"): i for i in pending.load(vault)["items"]
                  if i.get("status") == "open" and str(i.get("key") or "").startswith(f"{KEY}:")}
        if not opened.keys() - {f"{KEY}:ask"}:
            return
        for f in _told(runner.Context(vault)):
            old = opened.get(f["key"])
            if old is not None and old.get("text") != f["text"]:
                turn_id = turn_id or runner._program_turn(vault)
                pending.add_lint(vault, f["key"], f["text"], f["data"], turn_id, once=True, check=KEY, fp=old.get("fp"))
                pending.back(vault, old["id"], turn_id)
    except Exception as e:  # noqa: BLE001
        ledger.log_error(vault, f"Excel 重讀那件的句子沒換：{type(e).__name__}: {e}", source="lint")
