"""kb agenda add／edit／done／cancel／reopen／recheck／scanned／list／render／export／check（日程第 2 點，D-062、D-125～D-130、D-140）。

日程只准這裡寫（經 _lib/agenda）：每次在 agenda.json 的鎖裡讀改寫（CLI 等 30 秒，等不到「等不到鎖，沒有寫入」exit 3），
寫前備進回合，寫完重渲染 系統/日程.md。拒絕的第一行就是原因、exit 3；成功句與拒絕句一字不差（驗收 1～3）。
終端機跑的記一段工作日誌程式段（D-085），對話裡叫的併進回合；歷程的 by 在對話裡是 ai、終端機是 program。
人讀輸出不印內部編號（a-…、f-…，確認後裁定 6）：客戶聽不懂，AI 還會唸出來；要編號的取 --json。
list 可篩（answer 第 8 點）：--from／--to 照 parse_date（YYYY-MM-DD），期間條目跟那段有重疊就列；--entity 可重複，別名與合併過的
照登記的名稱認。
export（D-500）：不帶參數立刻匯出一次；--set 先試寫一個暫存檔、過了才寫進 .system/config.json（寫前備進回合）再匯出；--off 只清設定、
不刪已經匯出的檔；--status 印設定與 .system/agenda_export.json。匯出失敗與拒絕 exit 1（spec 定的），白話原因。
--stdout（D-568，#90）：把匯出檔那份內容（agenda.export_payload）印到 stdout，UTF-8、一行；不寫任何檔、不用先設資料夾、不開回合、
不記日誌；帶不帶 --json 印的都是那份本身；組不出來一句原因寫 stderr、exit 1、stdout 不印。
check（D-552）：子項 add／done／undo／remove／restore／edit／move／comment／uncomment；本來就那樣的 exit 0、不寫檔，
子項那欄兩邊改得不一樣時照寫一行定下來；--json 印 {id, checklist, progress}。--json 的條目一律是對外的形狀（agenda.public）。
"""
import argparse
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

from kb import journal_cli
from kb._lib import agenda, config, inventory, paths, people, streams, turn
from kb._lib import io as kio
from kb.inventory_cli import NOT_IN_VAULT, find_vault
from kb._lib import machine

CLI_LOCK_TIMEOUT = 30
LOCK_BUSY = "等不到鎖，沒有寫入"
ALL_ONLY_STDOUT = "--all 只能跟 --stdout 一起用"
CHANGED = [{"path": agenda.AGENDA_POSIX, "action": "modify"}, {"path": agenda.MD_POSIX, "action": "modify"}]
CHECK_HELP = "子項目：一件日程底下的幾個步驟，各自可勾；全勾完不會自動標完成"
SETTLED = "（兩邊不一樣那處已照這次的定下來）"
FIELD_LABEL = (("start", "開始"), ("text", "說明"), ("time", "時間"), ("end_time", "結束時間"), ("entities", "掛的實體"), ("lead_days", "提前天數"), ("repeat", "重複"),
               ("whose", "誰的"), ("owner", "負責人"), ("tags", "標籤"))
TAG_HELP = "標籤：短字，可以幾個，大小寫、全形半形算同一個"
NOTE_HELP = "註記：一段可改的字；空字串是清掉"
PRIORITY_HELP = "優先：高、一般、低（一般是沒設）"
GAP_HELP = "隔幾天（整數，可以是負的）；只跟一個 --after 一起給"
LINK_MIX = "前後關係跟別的欄位分開改：先改欄位，再另外一句改關係"
GAP_ALONE = "--gap 只能跟一個 --after 一起給"
DOC_HELP = "相關文件：清冊編號、卡的路徑、原檔位置或 http(s) 網址；要在知識庫裡整理過"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="agenda_command", metavar="<子子命令>", required=True)
    ad = subs.add_parser("add", help="加一條日程", description="加一條日程：到期、會議、提醒、期間。")
    ad.add_argument("--kind", required=True, help="種類：到期、會議、提醒、期間")
    ad.add_argument("--date", required=True, help="日期 YYYY-MM-DD（期間是預計結束）")
    ad.add_argument("--text", required=True, help="一句話")
    ad.add_argument("--start", help="開始日期 YYYY-MM-DD（期間一定要有）")
    ad.add_argument("--time", help="時間 HH:MM")
    ad.add_argument("--end-time", help="結束時間 HH:MM（同一天、晚於 --time；沒講結束就不給）")
    ad.add_argument("--entity", action="append", help="掛的實體名稱，可以重複")
    ad.add_argument("--card", help="出處的檔案卡編號（f-…），製卡抽出的才有，會標成推測")
    ad.add_argument("--lead-days", type=int, help="提前幾天提醒；沒給用 agenda_window_days")
    ad.add_argument("--repeat", help="每年、每月、每週（D-501）")
    ad.add_argument("--whose", help="全隊或名字（可用逗號分開幾個人）；沒給是全隊；製卡抽的一律全隊")
    ad.add_argument("--owner", help="負責人：成員名字（逗號分開幾個人）；無 是空著；只有多人共用用；不影響誰看得到")
    ad.add_argument("--tag", action="append", help=TAG_HELP + "（一個 --tag 給一個）")
    ad.add_argument("--note", help=NOTE_HELP)
    ad.add_argument("--priority", help=PRIORITY_HELP)
    ad.add_argument("--doc", action="append", help=DOC_HELP + "（一個 --doc 給一份）")
    ad.add_argument("--after", action="append", help="這件要等那件（日程編號）；可以重複")
    ad.add_argument("--gap", help=GAP_HELP)
    ed = subs.add_parser("edit", help="改一條日程", description="改日期、開始、時間、說明、掛的實體、提前天數。")
    ed.add_argument("id", help="日程編號（a-…）")
    ed.add_argument("--date", help="新日期 YYYY-MM-DD")
    ed.add_argument("--start", help="新的開始日期")
    ed.add_argument("--time", help="新時間 HH:MM")
    ed.add_argument("--clear-time", action="store_true", help="拿掉時間（結束時間一起拿掉）")
    ed.add_argument("--end-time", help="新的結束時間 HH:MM")
    ed.add_argument("--clear-end-time", action="store_true", help="拿掉結束時間")
    ed.add_argument("--clear-start", action="store_true", help="拿掉開始日")
    ed.add_argument("--text", help="新的一句話")
    ed.add_argument("--entity", action="append", help="換成這些實體，可以重複")
    ed.add_argument("--lead-days", type=int, help="提前幾天提醒")
    ed.add_argument("--repeat", help="每年、每月、每週；不重複 是拿掉")
    ed.add_argument("--whose", help="改成全隊或名字（逗號分開幾個人）；製卡抽的一律全隊")
    ed.add_argument("--owner", help="負責人：成員名字（逗號分開幾個人）；無 是空著；只有多人共用用；不影響誰看得到")
    ed.add_argument("--card", help="照這張卡的新版重對（只能是出處那張）：來源維持推測、記下新版的指紋")
    ed.add_argument("--tag", action="append", help=TAG_HELP + "（加上；一個 --tag 給一個）")
    ed.add_argument("--untag", action="append", help="拿掉這個標籤（沒有就略過）")
    ed.add_argument("--clear-tags", action="store_true", help="標籤全部拿掉")
    ed.add_argument("--note", help=NOTE_HELP)
    ed.add_argument("--priority", help=PRIORITY_HELP)
    ed.add_argument("--doc", action="append", help=DOC_HELP + "（掛上；一個 --doc 給一份）")
    ed.add_argument("--undoc", action="append", help="拿掉掛的這份（清冊編號、路徑或網址）")
    ed.add_argument("--track", help="開單：不開單、清掉（改回還沒決定）")
    ed.add_argument("--after", action="append", help="這件要等那件（日程編號）；可以重複；同一對再給是改間隔")
    ed.add_argument("--gap", help=GAP_HELP)
    ed.add_argument("--not-after", action="append", help="不等那件了（日程編號）")
    ed.add_argument("--relates", action="append", help="跟那件相關（日程編號）")
    ed.add_argument("--not-relates", action="append", help="跟那件不算相關了（日程編號）")
    mg = subs.add_parser("merge", help="兩件是同一件", description="把重複的那件併到留下的那件：重複的取消，關係改接到留下的；子項、留言、文件、單號不搬。")
    mg.add_argument("keep", help="留下的日程編號")
    mg.add_argument("drop", help="併掉的日程編號")
    cm = subs.add_parser("comment", help="加一則進度", description="一件日程加一則進度留言（近況）。")
    cm.add_argument("id", help="日程編號（a-…）")
    cm.add_argument("text", help="進度，最多 500 字")
    cm.add_argument("--by", help="誰說的（多人共用：成員名字；沒給是這台的人）")
    um = subs.add_parser("uncomment", help="拿掉一則進度", description="拿掉一則進度留言。")
    um.add_argument("id", help="日程編號（a-…）")
    um.add_argument("mid", help="留言編號（m-…，可給前幾碼）或第幾則")
    rf = subs.add_parser("ref", help="記外部單號", description="記這件在別的系統的單號；同系統同單號再給是更新網址、標示。")
    rf.add_argument("id", help="日程編號（a-…）")
    rf.add_argument("--sys", required=True, help="系統名，例如 redmine")
    rf.add_argument("--key", required=True, help="單號，例如 #1234")
    rf.add_argument("--url", help="那張單的網址（http／https）")
    rf.add_argument("--label", help="標示，最多 20 字")
    ur = subs.add_parser("unref", help="拿掉外部單號", description="拿掉這件記的一個外部單號。")
    ur.add_argument("id", help="日程編號（a-…）")
    ur.add_argument("--sys", required=True, help="系統名")
    ur.add_argument("--key", required=True, help="單號")
    helps = {"done": "記成完成", "cancel": "取消", "reopen": "重開"}
    status_parsers = [subs.add_parser(name, help=text, description=f"把一條日程{text}。") for name, text in helps.items()]
    for p in status_parsers:
        p.add_argument("id", help="日程編號（a-…）")
    status_parsers[1].add_argument("--check", action="store_true", help="只算取消了會怎樣（--json 回 effects 與 refuse），什麼都不寫")
    rc = subs.add_parser("recheck", help="原檔新版看過了", description="製卡者看過出處卡的新版：不用改，或記下新版的寫法等客戶選。")
    rc.add_argument("id", help="日程編號（a-…）")
    rc.add_argument("--propose-date", help="新版寫的日期 YYYY-MM-DD（只收客戶說過或改過的條目）")
    rc.add_argument("--propose-text", help="新版寫的一句話")
    sc = subs.add_parser("scanned", help="這張卡的日期抽過了",
                         description="製卡者對這張卡抽完日期（沒抽到任何日期也要跑）：清冊記這張卡現在的指紋，卡重做前不再列待抽。")
    sc.add_argument("id", help="檔案卡編號（f-…）")
    rs = subs.add_parser("rescan", help="這些卡的日期重抽一次",
                         description="B-820：抽日期的規則加了（例如有效期限），已抽過的卡要補：拿掉這些卡「抽過了」的記號，"
                                     "下一次日程批次（從現有的卡抽）重抽；已經在日程的同一條不會重複加。")
    rs.add_argument("id", nargs="*", help="檔案卡編號（f-…）")
    rs.add_argument("--name", action="append", default=[], help="原檔路徑含這個詞的都算，可以重複（例如 證書、執照、合約、保固）")
    rs.add_argument("--all", action="store_true", help="全部的卡")
    ls = subs.add_parser("list", help="列出日程", description="預設列 open 的，照日期排；--all 含過去、完成、取消。")
    ls.add_argument("--all", action="store_true", help="全部列出（含過去、完成、取消，多人時也含別人的）")
    ls.add_argument("--from", dest="date_from", help="只列這天（YYYY-MM-DD）以後的")
    ls.add_argument("--to", dest="date_to", help="只列這天（YYYY-MM-DD）以前的")
    ls.add_argument("--entity", action="append", default=[], help="只列掛著這個實體的，可以重複")
    ls.add_argument("--tag", action="append", default=[], help="只列有這個標籤的，可以重複（都要有）；" + TAG_HELP)
    ls.add_argument("--priority", help="只列這一級：高、低")
    ls.add_argument("--waiting", action="store_true", help="只列在等別件（還沒完成的）的")
    ls.add_argument("--late", action="store_true", help="只列會來不及的（前一件比它晚）")
    ls.add_argument("--person", help="只列這個人名下（誰的或負責人有他）、還開著的；多人時連別人的個人事也列")
    ls.add_argument("--unassigned", action="store_true", help="只列還開著、沒有負責人的（多人時只含看得到的）")
    rd = subs.add_parser("render", help="重寫日程.md", description="手動重寫 系統/日程.md。")
    ex = subs.add_parser("export", help="把日程放到指定資料夾",
                         description="不帶參數立刻匯出一次 willy-agenda.json；--set 設定資料夾並匯出、--off 停止匯出、--status 看設定與上次結果；"
                                     "--stdout 把同一份內容印出來，不寫檔。")
    mode = ex.add_mutually_exclusive_group()
    mode.add_argument("--set", dest="set_dir", metavar="<資料夾>", help="之後每次日程有變就放一份到這個資料夾（要已經存在、寫得進去）")
    mode.add_argument("--off", action="store_true", help="不再匯出（已經匯出的檔不刪）")
    mode.add_argument("--status", action="store_true", help="印設定的資料夾與上次匯出的結果")
    mode.add_argument("--stdout", action="store_true", help="把匯出內容印出來，不寫檔、不用先設資料夾")
    ex.add_argument("--all", dest="everyone", action="store_true", help="跟 --stdout 一起用：連別人的私人件都印（給對接程式）")
    ck = subs.add_parser("check", help="子項目", description=CHECK_HELP)
    cks = ck.add_subparsers(dest="check_command", metavar="<動作>", required=True)
    ck_parsers = []
    for name, text in (("add", "加子項（可以一次加幾項）"), ("done", "勾一項"), ("undo", "取消勾"), ("remove", "拿掉一項"),
                       ("restore", "放回拿掉的一項（要完整編號）"), ("edit", "改一項的字（勾的狀態、留言不動）"), ("move", "換一項的位置"), ("comment", "在一項底下留言"),
                       ("uncomment", "拿掉一則留言")):
        cp = cks.add_parser(name, help=text, description=f"{CHECK_HELP}。{text}。")
        cp.add_argument("id", help="日程編號（a-…）")
        if name == "add":
            cp.add_argument("texts", nargs="+", metavar="內容", help="子項的一句話，可以給幾個")
        else:
            cp.add_argument("sub", metavar="子項", help="子項編號（c-… 從 list --json 的 checklist 找；N 是目前第 N 項）")
        if name in ("edit", "comment"):
            cp.add_argument("text", metavar="內容", help="新的字" if name == "edit" else "留言（最多 500 字）")
        if name == "uncomment":
            cp.add_argument("mid", metavar="留言", help="留言編號（m-…；N 是那項目前第 N 則）")
        if name == "move":
            cp.add_argument("--to", type=int, required=True, help="移到第幾項（1 起算）")
        if name in ("done", "undo", "comment", "remove", "restore"):
            cp.add_argument("--by", help="是誰（成員名字；別台代記時用）；單人知識庫不用")
        ck_parsers.append(cp)
    for p in [ad, ed, mg, cm, um, rf, ur, *status_parsers, rc, sc, ls, rd, ex, *ck_parsers]:  # 新子命令記得放進來（#88 裁定 3）
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _out(as_json, lines, payload):
    if as_json:
        if isinstance(payload.get("item"), dict):  # 條目一律對外的形狀（子項濾掉拿掉的、不帶 round，D-552）
            payload = dict(payload, item=agenda.public(payload["item"]))
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print("\n".join(lines))


def _when(it):
    """「2026-11-30（週一）」：日期後接程式算的星期；期間寫成 開始～結束，有時間接在星期後面。"""
    when = agenda.with_weekday(it["date"])
    if it.get("kind") == "period" and it.get("start"):
        when = f"{agenda.with_weekday(it['start'])}～{when}"
    if it.get("time"):
        when += f"{agenda.clock_text(it)} "
    return when


def _describe(it):
    """「2026-11-30（週一）交屋（到期，信義王）」。"""
    inside = [agenda.KIND_TEXT.get(it["kind"], it["kind"])] + list(it.get("entities") or [])
    return f"{_when(it)}{it['text']}（{'，'.join(inside)}）{agenda.repeat_suffix(it)}"


def _origin(vault, it):
    """推測的標「（推測，出處：<卡標題>）」；卡標題讀不到就只標「（推測）」。"""
    if it.get("source") != "inferred" or not it.get("origin"):
        return ""
    title = agenda.card_titles(vault).get(it["origin"].get("card"))
    return f"（推測，出處：{title}）" if title else "（推測）"


def _gap_of(args):
    """--gap：只能跟一個 --after 一起給（#88 第 3 段）。"""
    if args.gap is None:
        return 0
    if len(args.after or []) != 1:
        raise agenda.AgendaRefused(GAP_ALONE)
    return agenda.parse_gap(args.gap)


def _add(vault, args, as_json, conversation, turn_id):
    gap = _gap_of(args)
    if args.after:  # 先驗：日程加了才發現等不了就麻煩
        if args.repeat:
            raise agenda.AgendaRefused(agenda.LINK_REPEAT)
        for to in args.after:
            other = agenda.get(vault, to.strip())
            if other.get("repeat"):
                raise agenda.AgendaRefused(agenda.LINK_REPEAT)
            if other.get("status") == "cancelled":
                raise agenda.AgendaRefused(agenda.LINK_CANCELLED.format(text=other.get("text")))
    it, created = agenda.add(vault, args.kind.strip(), args.date, args.text, args.entity or [], turn_id, start=args.start,
                             time=args.time, end_time=args.end_time, card=args.card, lead_days=args.lead_days, repeat=args.repeat,
                             whose=args.whose, owner=args.owner, tags=args.tag, note=args.note, priority=args.priority,
                             docs=args.doc)
    line = f"{_describe(it)}{_origin(vault, it)}"
    by = "ai" if conversation else "program"
    if not created and (args.priority is not None or args.doc or args.after):  # 裁定 2：已有同一條，這次帶的補上去
        return _add_fill(vault, args, as_json, conversation, turn_id, it, gap, by)
    if not created:
        _out(as_json, [f"日程裡已經有這條：{line}"], {"item": it, "created": False})
        return 0
    journal_cli.record_program_or_warn(vault, f"加進日程：{it['date']} {it['text']}", CHANGED, "agenda add", conversation)
    extra = f"（優先：{agenda.PRIORITY_TEXT[it['priority']]}）" if it.get("priority") else ""
    if it.get("docs"):
        titles = agenda.doc_titles(vault, it["docs"])
        extra += f"（附：{'、'.join(titles[d] for d in it['docs'])}）"
    notes = []
    if args.after:
        got = agenda.link_batch(vault, it["id"], [("add", "after", to, gap) for to in args.after], turn_id, by=by)
        it, notes = got["item"], got["notes"]
        extra += "".join(f"，會等「{d['other']['text']}」（{agenda.md_of(d['other']['date'])}）" + (f"，隔 {gap} 天" if gap else "")
                         for d in got["done"])
    _out(as_json, [f"已加進日程：{line}{extra}"] + notes, {"item": it, "created": True, "notes": notes})
    return 0


def _add_fill(vault, args, as_json, conversation, turn_id, it, gap, by):
    """add 遇到已有同一條（製卡去重）：這次帶的 --after、--priority、--doc 補到那一條上（裁定 2）。關係先做（可能被拒）。"""
    said, notes = [], []
    if args.after:
        got = agenda.link_batch(vault, it["id"], [("add", "after", to, gap) for to in args.after], turn_id, by=by)
        notes = got["notes"]
        said += [f"會等「{d['other']['text']}」（{agenda.md_of(d['other']['date'])}）" + (f"，隔 {gap} 天" if gap else "")
                 for d in got["done"] if d["changed"]]
    before = it
    if args.priority is not None or args.doc:
        it = agenda.edit(vault, it["id"], turn_id, by=by, priority=args.priority, docs_add=args.doc)
        if before.get("priority") != it.get("priority"):
            said.append(f"優先 {agenda.PRIORITY_TEXT[it.get('priority')]}")
        plus = [d for d in it.get("docs") or [] if d not in (before.get("docs") or [])]
        if plus:
            titles = agenda.doc_titles(vault, plus)
            said.append(f"附 {'、'.join(titles[d] for d in plus)}")
    it = agenda.get(vault, it["id"])
    if said:
        journal_cli.record_program_or_warn(vault, f"日程補上：{it['text']}（{'、'.join(said)}）", CHANGED, "agenda add", conversation)
        lines = [f"已有這件，補上了：{'；'.join(said)}"] + notes
    else:
        lines = [f"日程裡已經有這條：{_describe(it)}{_origin(vault, it)}"]
    _out(as_json, lines, {"item": it, "created": False, "notes": notes})
    return 0


def _changes(before, after):
    """(句子片段, 日誌用片段)：日期變了寫「說明 舊 → 新」，其他欄位寫「欄名 舊 → 新」。"""
    parts, labels = [], []
    if before.get("date") != after.get("date"):
        parts.append(f"{before['text']} {agenda.with_weekday(before['date'])}→ {agenda.with_weekday(after['date'])}")
    for key, label in FIELD_LABEL:
        old, new = agenda.show(before.get(key), key), agenda.show(after.get(key), key)
        if old != new:
            parts.append(f"{label}{' ' + old if old else ''} → {new or '沒有' + label}")  # 拿掉了寫「沒有時間」（#104 裁定 9）
            labels.append(label)
    if before.get("note") != after.get("note"):  # 註記不唸內容（D-553）
        parts.append("註記 改了" if after.get("note") else "註記 清掉")
        labels.append("註記")
    return parts, labels


def _edit(vault, args, as_json, conversation, turn_id):
    fields = {"date": args.date, "start": args.start, "time": args.time, "end_time": args.end_time, "text": args.text, "entities": args.entity,
              "lead_days": args.lead_days, "repeat": args.repeat, "whose": args.whose,
              "owner": args.owner}
    before = copy.deepcopy(agenda.get(vault, args.id))
    tagged = bool(args.tag or args.untag or args.clear_tags) or args.note is not None
    cleared = args.clear_time or args.clear_start or args.clear_end_time
    extra = args.priority is not None or args.track is not None or bool(args.doc or args.undoc)  # #88 的欄
    linked = bool(args.after or args.not_after or args.relates or args.not_relates) or args.gap is not None
    if linked:  # #88 第 3 段：前後關係自己一句
        if any(v is not None for v in fields.values()) or tagged or extra or args.card or cleared:
            raise agenda.AgendaRefused(LINK_MIX)
        return _links(vault, args, as_json, conversation, turn_id)
    if all(v is None for v in fields.values()) and not tagged and not extra and not cleared and not args.card and before.get("source") != "inferred":
        print("沒有給要改的欄位")  # 推測的那條不帶欄位是「記成確認」（lint 桌面版確認後）
        return 3
    after = agenda.edit(vault, args.id, turn_id, by="ai" if conversation else "program", card=args.card, tags_add=args.tag,
                        tags_remove=args.untag, tags_clear=args.clear_tags, note=args.note, priority=args.priority,
                        docs_add=args.doc, docs_remove=args.undoc, track=args.track, clear_time=args.clear_time, clear_end_time=args.clear_end_time,
                        clear_start=args.clear_start, **fields)
    parts, labels = _changes(before, after)
    said = _said(vault, before, after, args)
    if said:
        labels += [w for w in ("優先", "文件", "開單") if any(x.startswith(w) for x in said["labels"])]
    settled = "note" in (after.get("_force") or [])  # 註記撞到、這次定下來（D-553）
    if settled and not parts:
        parts, labels = ["註記"], ["註記"]
    more = _fields_json(vault, after) if said else {}  # 裁定 2：--json 原本的 {item, changed, …} 加五欄與 ok，只多不少
    if said and not parts:  # 只動了 #88 的欄：講那幾句
        if said["lines"] and said["changed"]:
            journal_cli.record_program_or_warn(vault, f"改日程：{after['text']}（{'、'.join(said['labels'])}）", CHANGED, "agenda edit",
                                               conversation)
        _out(as_json, said["lines"] or [f"沒有要改的：{after['text']}"], {"item": after, "changed": said["changed"], **more})
        return 0
    if said:
        parts += said["lines"]
    if not parts and before.get("source") == "inferred" and after.get("source") == "confirmed":
        journal_cli.record_program_or_warn(vault, f"日程記成確認：{after['text']}", CHANGED, "agenda edit", conversation)
        _out(as_json, [f"記成確認了：{after['text']}"], {"item": after, "changed": True, **more})
        return 0
    if not parts:
        _out(as_json, [f"沒有要改的：{after['text']}"], {"item": after, "changed": False, **more})
        return 0
    if before.get("date") != after.get("date"):
        note = f"改日程：{after['text']} {agenda.md_of(before['date'])} → {agenda.md_of(after['date'])}"
    else:
        note = f"改日程：{after['text']}（{'、'.join(labels)}）"
    journal_cli.record_program_or_warn(vault, note, CHANGED, "agenda edit", conversation)
    notes = _date_notes(vault, after) if before.get("date") != after.get("date") else []  # 只講、不改（#88）
    lines = ["已改：" + "；".join(parts) + (SETTLED if settled else "")] + notes
    _out(as_json, lines, {"item": after, "changed": True, "notes": notes, **more})
    return 0


def _date_notes(vault, it):
    data = agenda.load(vault)
    return agenda.date_notes(data, it, agenda.shown_ids(vault, data))


def _links_out(vault, as_json, lines, it, notes):
    if as_json:
        data = agenda.load(vault)
        cur = next(i for i in data["items"] if i.get("id") == it["id"])
        print(json.dumps({"id": it["id"], "links": agenda.public_links(agenda.relations(data, cur)), "notes": notes, "ok": True},
                         ensure_ascii=False))
    else:
        print("\n".join(lines + notes))


def _links(vault, args, as_json, conversation, turn_id):
    """edit 的 --after／--not-after／--relates／--not-relates（#88 第 3 段）：只記關係，不改任何日期。"""
    gap = _gap_of(args)
    if args.gap is not None and not args.after:
        raise agenda.AgendaRefused(GAP_ALONE)
    ops = ([("add", "after", to, gap) for to in args.after or []] + [("remove", "after", to, 0) for to in args.not_after or []]
           + [("add", "relates", to, 0) for to in args.relates or []] + [("remove", "relates", to, 0) for to in args.not_relates or []])
    got = agenda.link_batch(vault, args.id, ops, turn_id, by="ai" if conversation else "program")  # 裁定 2：全部驗過才寫
    it = got["item"]
    lines = [_link_said(it, d) for d in got["done"]]
    journal_cli.record_program_or_warn(vault, f"日程關係：{it['text']}", CHANGED, "agenda edit", conversation)
    _links_out(vault, as_json, lines, it, got["notes"])
    return 0


def _link_said(it, d):
    o = d["other"]
    if d["kind"] == "after":
        if d["action"] == "remove":
            return f"「{it['text']}」不用等「{o['text']}」了"
        return f"「{it['text']}」會等「{o['text']}」（{agenda.md_of(o['date'])}）" + (f"，隔 {d['gap']} 天" if d["gap"] else "")
    return f"「{it['text']}」跟「{o['text']}」" + ("記成相關了" if d["action"] == "add" else "不算相關了")


def _merge(vault, args, as_json, conversation, turn_id):
    got = agenda.merge_dup(vault, args.keep.strip(), args.drop.strip(), turn_id, by="ai" if conversation else "program")
    k, n = got["keep"], got["unmoved"]
    line = f"留「{k['text']}」（{agenda.md_of(k['date'])}），另一件取消了"
    left = "、".join(f"{v} {w}" for v, w in ((n["checklist"], "項子項"), (n["comments"], "則進度"), (n["docs"], "份文件"),
                                             (n["refs"], "個單號")) if v)
    if left:
        line += f"；另一件上的 {left}沒有搬過來"
    notes = [f"這條關係沒有接過來：{d}" for d in got["dropped"]]
    journal_cli.record_program_or_warn(vault, f"日程併成一件：{k['text']}", CHANGED, "agenda merge", conversation)
    _links_out(vault, as_json, [line], k, notes)
    return 0


def _status(vault, args, as_json, conversation, turn_id):
    command = args.agenda_command
    status = {"done": "done", "cancel": "cancelled", "reopen": "open"}[command]
    was = agenda.get(vault, args.id).get("date")
    it = agenda.set_status(vault, args.id, status, turn_id, by="ai" if conversation else "program")
    when = agenda.md_of(it["date"])
    if command == "done" and it.get("status") == "open":  # 重複的完成這一次（D-501）
        journal_cli.record_program_or_warn(vault, f"日程完成：{it['text']}（{agenda.md_of(was)}，下次 {when}）", CHANGED,
                                           "agenda done", conversation)
        _out(as_json, [f"已記成完成這一次：{it['text']}，下次 {agenda.with_weekday(it['date'])}"], {"item": it})
        return 0
    line, note = {"done": (f"已記成完成：{it['text']}", f"日程完成：{it['text']}"),
                  "cancel": (f"已取消：{when} {it['text']}", f"日程取消：{when} {it['text']}"),
                  "reopen": (f"已重開：{it['text']}", f"日程重開：{it['text']}")}[command]
    journal_cli.record_program_or_warn(vault, note, CHANGED, f"agenda {command}", conversation)
    data = agenda.load(vault)
    notes = agenda.status_notes(data, it, agenda.shown_ids(vault, data))  # #88 第 3 段：只講
    _out(as_json, [line] + notes, {"item": it, "notes": notes})
    return 0


def _recheck(vault, args, as_json, conversation, turn_id):
    it = agenda.recheck(vault, args.id, turn_id, propose_date=args.propose_date, propose_text=args.propose_text,
                        by="ai" if conversation else "program")
    prop = it.get("proposal")
    if prop:
        if prop["date"] != it["date"]:
            old, new = agenda.md_of(it["date"]), agenda.md_of(prop["date"])
            pair = f"{it['text']} {old}（客戶說的）↔ {new}（新版）"
        else:
            pair = f"「{it['text']}」（客戶說的）↔「{prop['text']}」（新版）"
        line = f"已記下新版的寫法，會問客戶要用哪個：{pair}"
    else:
        line = f"已對過新版，不用改：{it['text']}"
    journal_cli.record_program_or_warn(vault, f"日程對過新版：{it['text']}", CHANGED, "agenda recheck", conversation)
    _out(as_json, [line], {"item": it})
    return 0


def _scanned(vault, args, as_json, conversation, turn_id):
    out = agenda.mark_scanned(vault, args.id, turn_id)
    journal_cli.record_program_or_warn(vault, f"日程抽過：{out['title']}", [{"path": inventory.INVENTORY_POSIX, "action": "modify"}],
                                       "agenda scanned", conversation)
    _out(as_json, [f"已記下：「{out['title']}」的日期抽過了"], out)
    return 0


def _rescan(vault, args, as_json, conversation, turn_id):
    ids, words = set(args.id), [w for w in args.name if w]
    if not (ids or words or args.all):
        print("要給卡編號、--name <詞> 或 --all")
        return 3
    got = inventory.clear_agenda_fp(vault, lambda e: args.all or e.get("id") in ids
                                    or any(w.casefold() in str(loc.get("uri") or "").casefold() for w in words for loc in e.get("locations") or []), turn_id)
    if got:
        journal_cli.record_program_or_warn(vault, f"日程重抽：{len(got)} 張卡", [{"path": inventory.INVENTORY_POSIX, "action": "modify"}],
                                           "agenda rescan", conversation)
    _out(as_json, [f"{len(got)} 張卡的日期會在下一次整理重抽" if got else "沒有要重抽的卡（沒抽過的本來就會抽）"], {"ids": got})
    return 0


def _said(vault, before, after, args):
    """#88 的欄這次的成功句：{"lines", "labels", "changed"}；沒給這些旗標回 None。"""
    if args.priority is None and args.track is None and not args.doc and not args.undoc:
        return None
    text, lines, labels = after["text"], [], []
    if args.priority is not None and before.get("priority") != after.get("priority"):
        lines.append(f"「{text}」{agenda.PRIORITY_SAID[after.get('priority')]}")
        labels.append("優先")
    if args.track is not None and before.get("track") != after.get("track"):
        lines.append(f"「{text}」記成不開單" if after.get("track") else f"「{text}」改回還沒決定")
        labels.append("開單")
    was, now = list(before.get("docs") or []), list(after.get("docs") or [])
    plus, minus = [d for d in now if d not in was], [d for d in was if d not in now]
    titles = agenda.doc_titles(vault, plus + minus)
    if plus:
        lines.append(f"掛了：{'、'.join(titles[d] for d in plus)}")
    if minus:
        lines.append(f"拿掉了：{'、'.join(titles[d] for d in minus)}")
    if plus or minus:
        labels.append("文件")
    forced = after.get("_force") or []
    for field, label in (("priority", "優先"), ("track", "開單")):
        if getattr(args, field) is not None and field in forced and label not in labels:  # 撞到、值一樣也寫一行定下來
            said = agenda.PRIORITY_SAID[after.get("priority")] if field == "priority" else (
                "記成不開單" if after.get("track") else "改回還沒決定")
            lines.append(f"「{text}」{said}{SETTLED}")
            labels.append(label)
    src = (after.get("origin") or {}).get("card")
    if args.doc and src and src in agenda.resolve_docs(vault, args.doc):
        lines.append("那份本來就是這件的來源")
    return {"lines": lines, "labels": labels, "changed": bool(labels)}


def _fields_json(vault, it):
    got = agenda.public_fields(it)
    got["docs"] = agenda.docs_shape(vault, it)
    return {"id": it["id"], **got, "ok": True}


def _fields_out(vault, as_json, lines, it):
    """#88 的指令共用輸出：--json 印 id 與五欄（docs 是匯出檔那種算好的形狀）。"""
    if as_json:
        got = agenda.public_fields(it)
        got["docs"] = agenda.docs_shape(vault, it)
        print(json.dumps({"id": it["id"], **got, "ok": True}, ensure_ascii=False))
    else:
        print("\n".join(lines))


def _comment(vault, args, as_json, conversation, turn_id):
    got = agenda.comment(vault, args.id, args.text, turn_id, by="ai" if conversation else "program", who=args.by)
    journal_cli.record_program_or_warn(vault, f"日程進度：{got['item']['text']}", CHANGED, "agenda comment", conversation)
    _fields_out(vault, as_json, [f"記了一則進度（共 {got['count']} 則）"], got["item"])
    return 0


def _uncomment(vault, args, as_json, conversation, turn_id):
    got = agenda.uncomment(vault, args.id, args.mid, turn_id, by="ai" if conversation else "program")
    if got["changed"]:
        journal_cli.record_program_or_warn(vault, f"日程進度拿掉一則：{got['item']['text']}", CHANGED, "agenda uncomment",
                                           conversation)
    _fields_out(vault, as_json, [f"拿掉那則進度了（剩 {got['count']} 則）" if got["changed"] else "那則進度已經拿掉了"], got["item"])
    return 0


def _ref(vault, args, as_json, conversation, turn_id):
    got = agenda.ref_set(vault, args.id, args.sys, args.key, turn_id, url=args.url, label=args.label,
                         by="ai" if conversation else "program")
    r = got["ref"]
    if got["changed"]:
        journal_cli.record_program_or_warn(vault, f"日程單號：{got['item']['text']} {r['sys']} {r['key']}", CHANGED, "agenda ref",
                                           conversation)
    _fields_out(vault, as_json, [f"記了單號：{r['sys']} {r['key']}"], got["item"])
    return 0


def _unref(vault, args, as_json, conversation, turn_id):
    got = agenda.ref_drop(vault, args.id, args.sys, args.key, turn_id, by="ai" if conversation else "program")
    r = got["ref"]
    journal_cli.record_program_or_warn(vault, f"日程單號拿掉：{got['item']['text']} {r['sys']} {r['key']}", CHANGED, "agenda unref",
                                       conversation)
    _fields_out(vault, as_json, [f"拿掉單號：{r['sys']} {r['key']}"], got["item"])
    return 0


def _more(it):
    """list 每行標籤之後：（附 N 份）（進度 N 則）（單號：redmine #1234）（#88）。"""
    got = agenda.public_fields(it)
    out = f"（附 {len(got['docs'])} 份）" if got["docs"] else ""
    out += f"（進度 {len(got['comments'])} 則）" if got["comments"] else ""
    if got["refs"]:
        refs = "、".join(str(r["sys"]) + " " + str(r["key"]) for r in got["refs"])
        out += f"（單號：{refs}）"
    return out


def _waits(rel):
    """list 每行：（等：報價回來 12/10）（會來不及）（有 N 件在等）（#88 第 3 段）。"""
    out = "".join(f"（等：{w['text']} {agenda.md_of(w['date'])}）" for w in rel["waits_for"] if w["status"] == "open")
    if rel["late"]:
        out += "（會來不及）"
    n = len([o for o in rel["blocks"] if o["status"] == "open"])
    return out + (f"（有 {n} 件在等）" if n else "")


def _rank(it):
    return {"high": "〔高〕", "low": "〔低〕"}.get(it.get("priority"), "")


def _progress(it):
    got = agenda.progress(it)
    return f"（{got[0]}/{got[1]}）" if got else ""


def _marks(conflicts, it):
    """標籤、有註記、註記撞到（D-553）。"""
    out = f"（標籤：{'、'.join(it['tags'])}）" if it.get("tags") else ""
    if it.get("note"):
        out += "（有註記）"
    if any(c.get("id") == it.get("id") and c.get("field") == "note" for c in conflicts):
        out += "（註記兩邊改得不一樣）"
    return out


def _clash(conflicts, it):
    n = agenda.clash_count(conflicts, it.get("id"))
    return f"（子項有 {n} 處兩邊改得不一樣）" if n else ""


def _check(vault, args, as_json, conversation, turn_id):
    by = "ai" if conversation else "program"
    action, aid = args.check_command, args.id
    if action == "add":
        out = agenda.check_add(vault, aid, args.texts, turn_id, by)
        names = "、".join(c["text"] for c in out["added"])
        line = f"已加 {len(out['added'])} 項到「{out['item']['text']}」：{names}{_progress(out['item'])}"
        note = f"日程加子項：{out['item']['text']}：{names}"
    elif action in ("done", "undo"):
        out = agenda.check_set(vault, aid, args.sub, action == "done", turn_id, by, who=args.by)
        it, sub = out["item"], out["sub"]
        if not out["changed"]:
            line = f"「{sub['text']}」本來就{'勾了' if action == 'done' else '沒勾'}{_progress(it)}"
        else:
            line = f"已{'勾' if action == 'done' else '取消勾'}「{sub['text']}」{_progress(it)}"
            got = agenda.progress(it)
            if action == "done" and got[0] == got[1]:
                line += "，子項都勾完了（這件日程本身沒有標完成）"
        note = f"日程子項{'勾' if action == 'done' else '取消勾'}：{it['text']}：{sub['text']}"
    elif action == "remove":
        out = agenda.check_remove(vault, aid, args.sub, turn_id, by, who=args.by)
        line = (f"已拿掉「{out['sub']['text']}」" + (_progress(out["item"]) or "（沒有子項了）")) if out["changed"] else "本來就拿掉了"
        note = f"日程拿掉子項：{out['item']['text']}：{out['sub']['text']}"
    elif action == "restore":
        out = agenda.check_restore(vault, aid, args.sub, turn_id, by, who=args.by)
        line = f"已放回「{out['sub']['text']}」{_progress(out['item'])}" if out["changed"] else f"「{out['sub']['text']}」本來就在"
        note = f"日程放回子項：{out['item']['text']}：{out['sub']['text']}"
    elif action == "edit":
        out = agenda.check_edit(vault, aid, args.sub, args.text, turn_id, by)
        line = f"已把「{out['old']}」改成「{out['sub']['text']}」" if out["changed"] else f"「{out['sub']['text']}」本來就是這樣"
        note = f"日程子項改字：{out['item']['text']}：{out['old']} → {out['sub']['text']}"
    elif action == "move":
        out = agenda.check_move(vault, aid, args.sub, args.to, turn_id, by)
        line = f"已把「{out['sub']['text']}」移到第 {args.to} 項" if out["changed"] else f"「{out['sub']['text']}」本來就是這樣"
        note = f"日程子項換位置：{out['item']['text']}：{out['sub']['text']} 到第 {args.to} 項"
    elif action == "comment":
        out = agenda.check_comment(vault, aid, args.sub, args.text, turn_id, by, who=args.by)
        line = f"已在「{out['sub']['text']}」留言（第 {out['count']} 則）"
        note = f"日程子項留言：{out['item']['text']}：{out['sub']['text']}"
    else:
        out = agenda.check_uncomment(vault, aid, args.sub, args.mid, turn_id, by)
        line = f"已拿掉「{out['sub']['text']}」的一則留言" if out["changed"] else "本來就拿掉了"
        note = f"日程子項拿掉留言：{out['item']['text']}：{out['sub']['text']}"
    if out.get("resolved"):
        line += SETTLED
    if out["changed"]:
        journal_cli.record_program_or_warn(vault, note, CHANGED, f"agenda check {action}", conversation)
    it = out["item"]
    _out(as_json, [line], {"id": it["id"], "checklist": agenda.public_checklist(it, restored=True), "progress": list(agenda.progress(it) or (0, 0))})
    return 0


def _suffix(it):
    label = agenda.STATUS_TEXT.get(it.get("status"), "")
    return (agenda.INFERRED_MARK if it.get("source") == "inferred" else "") + label


def _keys(vault, names):
    """--entity 的名稱 → 登記名稱的 key 集合；沒登記的丟 AgendaRefused（同其他指令的說法）。"""
    from kb._lib import entities
    data = entities.load(vault)
    keys = set()
    for name in names:
        e, _hit = entities.find(data, name.strip())
        if e is None or e.get("status") != "active":
            raise agenda.AgendaRefused(f"實體清單沒有「{name.strip()}」，先 kb entity add")
        keys.add(entities.key(e["name"]))
    return keys


def _in_range(it, start, end):
    first, last = it.get("start") or it.get("date", ""), it.get("date", "")
    return (start is None or last >= start) and (end is None or first <= end)


LATE_MARK = "〔逾期〕"


def _has_today(start, end):
    """問的那段含今天：更早就逾期的也帶（D-621：從今天查起會漏掉最急的）。"""
    today = agenda._today()
    return (start is None or start <= today) and (end is None or end >= today)


NOT_MEMBER = "「{name}」不是團隊成員（kb who 看名單）；是同事的話先 kb profile add 加進成員"


def _names(v):
    if isinstance(v, str):
        return [] if v in ("", people.TEAM) else [v]
    return list(v) if isinstance(v, list) else []


def _person(vault, name):
    """--person 的名字 → 成員正名（別名對得到）；多人時對不到成員拒絕，單人照字面篩。"""
    name = name.strip()
    if not people.multi(vault):
        return name
    got = people.member_of(vault, name)
    if got is None:
        raise agenda.AgendaRefused(NOT_MEMBER.format(name=name))
    return got


HIDDEN_SAY = "另有 {n} 條是同事個人的沒列（{by}）；問某個同事的事用 --person <名>"


def _hidden_hint(hidden):
    """情境修整 43 再修：預設只列全隊加我的時濾掉的同事個人件（範圍內、還開著）→ {"total","by","say"}；沒有回 None。"""
    by = {}
    for it in hidden:
        for name in _names(it.get("whose")):
            by[name] = by.get(name, 0) + 1
    if not hidden:
        return None
    text = "、".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda kv: (-kv[1], kv[0])))
    return {"total": len(hidden), "by": by, "say": HIDDEN_SAY.format(n=len(hidden), by=text)}


SHOWN_MAX = 3  # 一次先講幾件
SHORT_HINT = ("（給你的提示，不唸給她）先講逾期、今天、會來不及的，一件一行、最多 {n} 件；這三種超過 {n} 件就都講。"
              "其餘說「另外還有幾件，要看嗎」。她要全部、或偏好寫了要詳細才全列。")


def _list(vault, args, as_json):
    from kb._lib import entities
    start = agenda.parse_date(args.date_from).isoformat() if args.date_from else None
    end = agenda.parse_date(args.date_to).isoformat() if args.date_to else None
    keys = _keys(vault, args.entity) if args.entity else None
    items = agenda.load(vault)["items"]
    if args.person:  # 情境修整 43：問同事的事不靠模型在長清單裡篩；不經 visible（個人的照列）
        who = _person(vault, args.person)
        items = [i for i in items if i.get("status") == "open" and who in _names(i.get("whose")) + _names(i.get("owner"))]
    hidden = []
    if not args.person and not args.all:
        opened = [i for i in items if i.get("status") == "open"]
        items = agenda.visible(vault, opened)
        shown = {id(i) for i in items}
        hidden = [i for i in opened if id(i) not in shown]  # 同事個人的（多人時才有）
    late = set() if as_json else {i.get("id") for i in agenda.overdue_items({"items": items})}
    bring = late if not args.all and _has_today(start, end) else set()
    items = [i for i in items if i.get("id") in bring or _in_range(i, start, end)]
    hidden = [i for i in hidden if _in_range(i, start, end)]
    if keys is not None:
        items = [i for i in items if any(entities.key(n) in keys for n in i.get("entities") or [])]
        hidden = [i for i in hidden if any(entities.key(n) in keys for n in i.get("entities") or [])]
    no_name = None if args.person or args.all else agenda.no_name_note(vault)
    hint = _hidden_hint(hidden) if people.me(vault) else None  # 不知道這台是誰，不能說那些是「同事的」（#126）；無人執行也是（B-889）
    if args.tag:  # 都要有（D-553）
        want = {agenda.tag_key(agenda._tag(t)) for t in args.tag}
        items = [i for i in items if want <= {agenda.tag_key(t) for t in i.get("tags") or []}]
    data = agenda.load(vault)
    allowed = {i.get("id") for i in agenda.visible(vault, data["items"])} if not args.all else None
    rel = {i.get("id"): agenda.relations(data, i, allowed) for i in items}
    if args.waiting:
        items = [i for i in items if any(w["status"] == "open" for w in rel[i.get("id")]["waits_for"])]
    if args.late:
        items = [i for i in items if rel[i.get("id")]["late"]]
    if args.priority:
        want = agenda._priority(args.priority)
        items = [i for i in items if i.get("priority") == want]
    if args.unassigned:  # 日程看板「沒指派 N 件」（D-576）：跟 --all 一起也只留開著、看得到的
        items = agenda.visible(vault, [i for i in items if i.get("status") == "open" and not i.get("owner")])
    items = sorted(items, key=lambda i: (i.get("start") or i.get("date", ""), i.get("date", ""), agenda.priority_rank(i),
                                         i.get("time") or "", i.get("id", "")))
    conflicts = streams.conflicts_of(vault, "agenda")
    if not args.all and people.multi(vault):  # 別人私人的兩邊改得不一樣也不帶（#126）；列出來的那幾件照帶
        keep = allowed | {i.get("id") for i in items}
        conflicts = [c for c in conflicts if c["id"] in keep]
    if as_json:
        out = {"items": [dict(agenda.public(i), links=agenda.public_links(rel[i.get("id")])) for i in items],
               "conflicts": conflicts}
        if hint:
            out["hidden_personal"] = hint
        if no_name:
            out["no_name"] = no_name
        print(json.dumps(out, ensure_ascii=False))
        return 0
    if not items:
        print("日程是空的")
        if hint or no_name:
            print(no_name or hint["say"])
        return 0
    for it in items:
        names = it.get("entities") or []
        print(f"- {LATE_MARK if it.get('id') in late else ''}{_rank(it)}{_when(it)}{agenda.KIND_TEXT.get(it['kind'], it['kind'])} {it['text']}"
              + (f"（{'、'.join(names)}）" if names else "") + (f"（負責：{'、'.join(it['owner'])}）" if it.get("owner") else "")
              + _progress(it) + _marks(conflicts, it) + _more(it) + _waits(rel[it.get("id")]) + _clash(conflicts, it) + agenda.repeat_suffix(it) + _suffix(it))
    if hint or no_name:
        print(no_name or hint["say"])
    if len(items) > SHOWN_MAX and not args.all:
        print(SHORT_HINT.format(n=SHOWN_MAX))
    return 0


def _render(vault, as_json, conversation, turn_id):
    data = agenda.load(vault)
    wrote = agenda.render(vault, turn_id, data)
    n = len(data["items"])
    if wrote:
        journal_cli.record_program_or_warn(vault, f"重寫日程.md：{n} 條", [{"path": agenda.MD_POSIX, "action": "modify"}],
                                           "agenda render", conversation)
    _out(as_json, [f"日程：{n} 條"], {"items": n, "written": wrote})
    return 0


EXPORT_NOT_SET = "還沒設定日程要放哪個資料夾；用 kb agenda export --set <資料夾> 設定"
CONFIG_POSIX = config.CLIENT_REL.as_posix()


def _folder_of(text):
    """她給的路徑 → 絕對路徑（正斜線）；Git Bash 的 /g/… 也認。"""
    return Path(os.path.abspath(paths._text_forms(text)[0])).as_posix()


def _writable(folder):
    """寫一個暫存檔再刪：寫得進去回 True。"""
    try:
        fd, name = tempfile.mkstemp(dir=folder, prefix=".willy-")
        os.close(fd)
        os.remove(name)
        return True
    except OSError:
        return False


def _save_dir(vault, folder, turn_id):
    """把 agenda_export_dir 寫進 .system/config.json（空字串＝拿掉這個鍵）；鎖裡讀改寫、寫前備進回合。"""
    from kb._lib import env
    env.set_agenda_export_dir(vault, folder)  # 每台自己的路徑，存這台的 env.json（多人共用 1）
    p = machine.at(vault, config.CLIENT_REL)
    with kio.FileLock(p):
        try:
            cur = kio.read_json(p, default={})
        except ValueError as e:
            raise ValueError(f"{CONFIG_POSIX}（JSON 壞了：{e}）") from e
        cur = {} if cur is None else cur
        if not isinstance(cur, dict):
            raise ValueError(f"{CONFIG_POSIX}（不是物件）")
        cur.setdefault("schema_version", 1)
        if folder:
            cur["agenda_export_dir"] = folder
        else:
            cur.pop("agenda_export_dir", None)
        turn.backup(vault, CONFIG_POSIX, turn_id)
        kio.write_json_atomic(p, cur)


def _export_now(vault):
    return agenda.export(vault)  # export 自己拿匯出的鎖；不握 agenda.json 的鎖，匯出夾再慢也不卡日程（T-1、T-3）


def _export_out(as_json, got):
    """印匯出結果；成功 exit 0，失敗 exit 1。"""
    if not got["ok"]:
        _out(as_json, [f"日程放不到 {got['dir']}：{got['reason']}"], {"ok": False, "reason": got["reason"]})
        return 1
    where = f"{got['dir']}/{agenda.EXPORT_NAME}"
    line = f"已放好日程：{where}（{got['items']} 條）" if got["written"] else f"日程沒變，{where} 不用更新（{got['items']} 條）"
    _out(as_json, [line], {"dir": got["dir"], "written": got["written"], "items": got["items"], "ok": True})
    return 0


def _export_stdout(vault, everyone=False):
    """D-568：印匯出檔那份內容。先組好整串才寫出（不印半份）；位元組直接寫，不看主控台的編碼。對知識庫只讀。"""
    try:
        text = json.dumps(agenda.export_payload(vault, agenda.load(vault), everyone), ensure_ascii=False, allow_nan=False) + "\n"
        data = text.encode("utf-8")
    except Exception as e:  # noqa: BLE001  任何原因組不出來都一樣：stdout 不印、exit 1
        print(f"日程匯出內容組不出來：{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    try:
        out = getattr(sys.stdout, "buffer", None)
        if out is None:  # stdout 被換成沒有 buffer 的東西
            sys.stdout.write(text)
            sys.stdout.flush()
        else:
            sys.stdout.flush()
            out.write(data)
            out.flush()
    except (OSError, AttributeError, ValueError) as e:  # 管線斷了、stdout 關了或沒有：不讓外層把別的句子印到 stdout
        try:
            print(f"日程匯出內容印不出去：{type(e).__name__}: {e}", file=sys.stderr)
        except Exception:  # noqa: BLE001
            pass
        return 1
    return 0


def _export(vault, args, as_json):
    everyone = getattr(args, "everyone", False)
    if everyone and not getattr(args, "stdout", False):  # D-572：匯出夾那份照舊只有她看得到的
        _out(as_json, [ALL_ONLY_STDOUT], {"ok": False, "reason": ALL_ONLY_STDOUT})
        return 1
    if getattr(args, "stdout", False):
        return _export_stdout(vault, everyone)
    current = config.get(vault, "agenda_export_dir").strip()
    if args.status:
        state = agenda.export_state(vault)
        out = {"dir": current, "last_ok_at": state.get("last_ok_at"), "last_error_at": state.get("last_error_at"),
               "last_error": state.get("last_error")}
        lines = [f"日程放到：{current}" if current else "沒有設定匯出日程"]
        if out["last_ok_at"]:
            lines.append(f"上次放好：{out['last_ok_at']}")
        if out["last_error_at"]:
            lines.append(f"上次沒放成：{out['last_error_at']}（{out['last_error']}）")
        _out(as_json, lines, out)
        return 0
    if args.off:
        if not current:
            _out(as_json, ["本來就沒有匯出日程"], {"ok": True, "dir": "", "changed": False})
            return 0
        conversation = journal_cli.in_conversation(vault)
        _save_dir(vault, "", turn.current(vault)["turn"])
        journal_cli.record_program_or_warn(vault, "停止匯出日程", [{"path": CONFIG_POSIX, "action": "modify"}],
                                           "agenda export", conversation)
        _out(as_json, [f"已停止匯出日程；{current} 裡那份 {agenda.EXPORT_NAME} 沒刪"], {"ok": True, "dir": "", "changed": True})
        return 0
    if args.set_dir is not None:
        folder = _folder_of(args.set_dir) if args.set_dir.strip() else ""
        reason = None
        if not folder or not Path(folder).is_dir():
            reason = agenda.EXPORT_NO_DIR
        elif not _writable(folder):
            reason = agenda.EXPORT_NO_WRITE
        if reason:
            _out(as_json, [f"沒有設定：{args.set_dir} {reason}"], {"ok": False, "reason": reason})
            return 1
        conversation = journal_cli.in_conversation(vault)
        _save_dir(vault, folder, turn.current(vault)["turn"])
        journal_cli.record_program_or_warn(vault, f"日程匯出到：{folder}", [{"path": CONFIG_POSIX, "action": "modify"}],
                                           "agenda export", conversation)
        return _export_out(as_json, _export_now(vault))
    if not current:
        _out(as_json, [EXPORT_NOT_SET], {"ok": False, "reason": EXPORT_NOT_SET})
        return 1
    return _export_out(as_json, _export_now(vault))


WRITERS = {"add": _add, "edit": _edit, "done": _status, "cancel": _status, "reopen": _status, "recheck": _recheck,
           "scanned": _scanned, "rescan": _rescan, "check": _check, "comment": _comment, "uncomment": _uncomment, "ref": _ref,
           "unref": _unref, "merge": _merge}


def run(args):
    vault = find_vault(args)
    if vault is None:
        to_stdout = not (args.agenda_command == "export" and getattr(args, "stdout", False))
        print(NOT_IN_VAULT, file=sys.stdout if to_stdout else sys.stderr)  # --stdout 的 stdout 只放那份 JSON（#90 裁定 2）
        return 3
    kio.LOCK_TIMEOUT = CLI_LOCK_TIMEOUT
    as_json = getattr(args, "json", False)
    command = args.agenda_command
    try:
        if command == "list":
            return _list(vault, args, as_json)
        if command == "export":
            return _export(vault, args, as_json)
        if getattr(args, "check", False):  # 先算後果、什麼都不寫（也不開回合），Obsidian 的確認框用（#22，D-256）
            from kb._lib import check
            return check.emit(check.agenda_cancel(vault, args.id), as_json)
        conversation = journal_cli.in_conversation(vault)
        turn_id = turn.current(vault)["turn"]
        if command == "render":
            return _render(vault, as_json, conversation, turn_id)
        return WRITERS[command](vault, args, as_json, conversation, turn_id)
    except agenda.AgendaRefused as e:
        print(str(e))
        return 3
    except TimeoutError:
        print(LOCK_BUSY)
        return 3
    except ValueError as e:
        print(f"狀態檔讀不到：{e}")
        return 3
    except OSError as e:
        print(f"沒有寫入：{type(e).__name__}: {e}")
        return 3
