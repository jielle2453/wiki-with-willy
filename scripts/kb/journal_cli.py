"""kb journal recent：印最近幾段工作日誌（回答「最近改了什麼」「上次聊過什麼」，D-065、D-158）。
recent 每段兩到三行：時間｜你說（前 30 字）、結果（前 30 字）｜做了、有改動才有「改了」（照路徑分類）；程式段寫「你在終端機跑的」。
--changed、--find <詞>、--since <日期> 可疊加；--json 照舊給全部欄位。
stats（D-641）：這台、這個庫最近幾天的 skill 帶入率與每句等多久（_lib/usage 算）；--json 給數字。
record_program_or_warn 給 init、folders、versions 寫程式段（D-085）：對話裡叫的（有 sid 且還沒答完）不寫，
代號一律用現在時間組（L2）；寫失敗印一行到 stderr，不改 exit code。CLI 鎖等 30 秒，等不到印一句 exit 3（M4）。
"""
import argparse
import json
import os
import sys

from kb._lib import vault_find
from kb._lib import journal, turn
from kb._lib import io as kio

NOT_IN_VAULT = "不在知識庫裡：這裡往上找不到 .system/sources.json"
EMPTY = "還沒有工作日誌"
NO_MATCH = "沒有符合的段"
NO_TURNS = "最近 {days} 天沒有答完的句子"
HAD_NOTE = "　「先前載過」只代表這個對話載過某個 skill，不保證是對的那個"
HEAD_CHARS = 30
INDENT = "　"
CLI_LOCK_TIMEOUT = 30
LOCK_BUSY = "等不到工作日誌的鎖（別的指令正在寫），沒有寫入；請稍後再試"


def _positive(text):
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"要是 1 以上的整數：{text}")
    return n


def _date(text):
    from datetime import datetime
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期要寫成 YYYY-MM-DD：{text}") from None
    return text


def add_arguments(sub):
    subs = sub.add_subparsers(dest="journal_command", metavar="<子子命令>", required=True)
    rc = subs.add_parser("recent", help="由新到舊印最近幾段：你說、結果、做了、改了",
                         description="由新到舊印最近幾段工作日誌；篩法可疊加。")
    rc.add_argument("--n", type=_positive, default=5, help="印幾段（1 以上），預設 5")
    rc.add_argument("--changed", action="store_true", help="只列有改動的段")
    rc.add_argument("--find", help="只列問、結果、做了裡有這個詞的段")
    rc.add_argument("--since", type=_date, help="只列這天（YYYY-MM-DD）以後的段")
    rc.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")
    st = subs.add_parser("stats", help="這台電腦最近幾天的 skill 帶入率與每句等多久",
                         description="從這台電腦、這個知識庫的工作日誌算：先載入 skill 的比例、每句等多久。只讀。")
    st.add_argument("--days", type=_positive, default=30, help="算最近幾天（1 以上），預設 30")
    st.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _head(text):
    text = journal._flat(text)
    return text[:HEAD_CHARS] + "…" if len(text) > HEAD_CHARS else text


def _lines(row):
    when = str(row.get("time", "")).replace("T", " ")[:16]
    changed = journal.changed_text(row.get("changed"))
    tail = [f"{INDENT}改了：{changed}"] if changed else []
    if row.get("kind") == "program":
        if row.get("source") in journal.VIA_LABELS:  # Obsidian 外掛、網頁按的
            head = f"{when}｜{journal.VIA_LABELS[row['source']]}"
        else:
            head = (f"{when}｜{journal.AUTO_LABELS[row.get('command')]}" if row.get("command") in journal.AUTO_LABELS
                    else f"{when}｜你在終端機跑的：kb {row.get('command', '')}".rstrip())  # 自動跑的不說是她跑的
        return [head,
                f"{INDENT}做了：{journal._flat(row.get('note'))}"] + tail
    head = f"{when}｜你說：{_head(row.get('prompt'))}"
    if not row.get("done"):
        return [head, f"{INDENT}結果：{journal.IN_PROGRESS}"]
    return [head, f"{INDENT}結果：{_head(row.get('result'))}｜做了：{journal._flat(row.get('note'))}"] + tail


def _own_turn(vault):
    """對話裡這一句自己的工作日誌那行（turn hook 已經寫了開口）：--find 不算它，不然「以前問過」永遠成立（answer 裁定 12）。"""
    try:
        data = turn.now(vault)
    except OSError:
        return None
    return turn.journal_key(data) if data and data.get("session_id") and not data.get("done") else None


def _recent(vault, args, as_json):
    filtered = args.changed or args.find or args.since
    skip = _own_turn(vault) if args.find else None
    rows = journal.recent(vault, args.n, changed=args.changed, find=args.find, since=args.since, skip=skip)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    if not rows:
        print(NO_MATCH if filtered and journal.recent(vault, 1) else EMPTY)
        return 0
    for row in rows:
        print("\n".join(_lines(row)))
    return 0


def _wait_text(name, w):
    if not w["n"]:
        return f"{INDENT}{name}：沒有"
    return f"{INDENT}{name}：{w['n']} 句，一半在 {w['median']:g} 秒內、九成在 {w['p90']:g} 秒內"


def _stats(vault, args, as_json):
    from kb._lib import usage
    got = usage.stats(vault, args.days)
    if as_json:
        print(json.dumps(got, ensure_ascii=False))
        return 0
    if not got["turns"]:
        print(NO_TURNS.format(days=got["days"]))
        return 0
    skill, wait = got["skill"], got["wait"]
    rate = "算不出來（沒有可以算的句子）" if skill["rate"] is None else f"{skill['rate']:.0%}"
    print(f"最近 {got['days']} 天，這台電腦在這個知識庫答完 {got['turns']} 句")
    print(f"skill 帶入率：{rate}（這句載入 {skill['loaded']}、同一個對話先前載過 {skill['had']}、漏 {skill['missed']}）")
    if skill["other"]:
        print(f"{INDENT}用了別的 skill 的 {skill['other']} 句，沒算進帶入率")
    print(HAD_NOTE)
    print("每句等多久（含等人按允許）：")
    print(_wait_text("查詢", wait["query"]))
    print(_wait_text("其他", wait["other"]))
    if wait["over_30min"]:
        print(f"{INDENT}超過 30 分鐘 {wait['over_30min']} 句，沒算進上面")
    if got["unknown"] or got["unattended"]:
        print(f"沒算進去的：沒有 skill 紀錄 {got['unknown']} 句、自動整理 {got['unattended']} 句")
    return 0


def run(args):
    vault = vault_find.find_vault(os.getcwd())
    if vault is None:
        print(NOT_IN_VAULT)
        return 2
    kio.LOCK_TIMEOUT = CLI_LOCK_TIMEOUT
    as_json = getattr(args, "json", False)
    try:
        return (_stats if args.journal_command == "stats" else _recent)(vault, args, as_json)
    except TimeoutError:
        print(LOCK_BUSY)
        return 3


def in_conversation(vault):
    """對話裡叫的（D-085 補）：current.json 有 session_id 且 done 為 false，改動併進那一句、Stop 會補記，不另寫程式段。
    對話答完（done true）後在終端機跑的不算。只讀不開新回合；versions 在動作前判斷。
    kb.py 帶 --turn（card-maker 的呼叫，守門插的）或 --session（主對話的 cards dispatch 等）一律算對話裡（D-195）。
    回合已經答完、但這個 session 正在背景整理（或剛整理完）時主對話跑的也算（收通知那一輪，card-maker 第一輪修）。
    判斷住在 turn.in_conversation，current() 也用它（D-502 裁定 2）。"""
    return turn.in_conversation(vault)


def record_program_or_warn(vault, note, changed, command, conversation, actions=None):
    """程式段：conversation（in_conversation 的結果）為真不寫程式段，note 遮好記進回合的 program_notes，
    Stop 沒有 AI 的 turn note 時拿它當「做了」（#46）；代號由 record_program 用現在時間組（L2）。
    寫失敗（鎖、IO）印一行到 stderr，不擋指令。"""
    try:
        if conversation:
            turn.add_program_note(vault, journal._mask(" ".join(str(note or "").split()), vault))  # 同程式段：清冊檔名不遮
            return
        journal.record_program(vault, note, changed, command, actions=actions)
    except Exception as e:  # noqa: BLE001  日誌沒記到不能讓指令失敗
        print(f"工作日誌沒記到：{type(e).__name__}: {e}", file=sys.stderr)
