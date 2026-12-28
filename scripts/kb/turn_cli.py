"""kb turn current／approve／note／redact：看目前回合；approve 是無作用的相容指令（放寬丙 5，綜合卡大改動攔截拿掉了）；
note 給這一句的「做了」一句白話（D-084，AI 覆寫程式地板）；redact 把這一句的「問」換成遮好的句子（D-086、B-027）。
CLI 由模型呼叫時拿不到 session_id，用 .system/turns/current.json（最近一句話的回合，B-019）。
note、redact 進來的字一律再過 mask_secrets（多遮不改）；工作日誌那行存在才改，改了就重渲染。
note、redact 先改 jsonl（永久紀錄優先）再改回合檔；鎖等 30 秒，等不到印一句 exit 3、什麼都沒寫（測試後修正 M4）。
approve、note 收 --turn <回合>（card-maker，D-195）：改那個回合（整批整理的 job 回合，dispatch 給的指令帶它），
回合不存在印「回合不存在：<代號>」exit 3。
mask_saved_value 給 kb unlock save：存好後把存之前寫下的客戶原話裡的那個值換成 ███（B-572 (e)），跟 redact 共用改 versions 的那段。
"""
import argparse
import json
import os
from pathlib import Path

from kb._lib import vault_find
from kb.cli import NO_SUCH_TURN
from kb._lib import credentials, journal, turn
from kb._lib import io as kio
from kb._lib.io import read_json, write_json_atomic
from kb._lib import machine

NOT_IN_VAULT = "不在知識庫裡：這裡往上找不到 .system/sources.json"
CLI_LOCK_TIMEOUT = 30
APPROVE_NOOP = "不用了"
LOCK_BUSY = "等不到工作日誌的鎖（別的指令正在寫），沒有寫入；請稍後再試"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="turn_command", metavar="<子子命令>", required=True)
    cur = subs.add_parser("current", help="印目前回合：代號、問、已備份檔數、上限狀態", description="印目前回合。")
    cur.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")
    ap = subs.add_parser("approve", help="（不用了）綜合卡張數上限拿掉了，留著相容舊說明", description="不用了。")
    ap.add_argument("--turn", dest="target_turn", help="改這個回合（整批整理的回合）；沒給是這一句")
    ap.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")
    no = subs.add_parser("note", help="給這一句的「做了」一句白話，寫進工作日誌", description="給這一句的「做了」一句白話。")
    no.add_argument("text", help="白話一句")
    no.add_argument("--turn", dest="target_turn", help="記在這個回合（整批整理的回合）；沒給是這一句")
    rd = subs.add_parser("redact", help="把這一句的「問」換成遮好的句子", description="把這一句的「問」換成遮好的句子。")
    rd.add_argument("text", help="遮好的句子")


def _note(vault, text, target=None):
    t = turn.turn_data(vault, target) if target else turn.last(vault)  # 補記剛答完那句，不開 0000（D-502 裁定 3）
    if t is None:
        print(NO_SUCH_TURN.format(target or ""))
        return 3
    note = credentials.mask_secrets(" ".join(str(text).split()))  # 先壓空白再遮（M2「一律」，驗收 37）
    journal.update_turn(vault, turn.journal_key(t), note=note, note_by="ai")  # 退回後接著的回合寫回原回合那行
    if target:
        turn.change_turn(vault, t["turn"], lambda d: d.update(note=note) or True)
    else:
        turn.set_note(vault, t.get("session_id"), note)
    print("記下了")
    return 0


def _redact(vault, text):
    t = turn.last(vault)  # 同 _note：補記剛答完那句
    if t is None:
        print(NO_SUCH_TURN.format(""))
        return 3
    head = turn.prompt_head(vault, text)
    journal.update_turn(vault, turn.journal_key(t), prompt=head)
    turn.set_prompt_head(vault, t.get("session_id"), head)
    # 原回合與接著它的每個回合（連退幾次就幾個），turn.json 都存著這句問：turn 或 journal_turn 等於 key 的都改（R3-L2）
    key = turn.journal_key(t)
    _rewrite_heads(vault, lambda data, old: head if key in (data.get("turn"), data.get("journal_turn")) else old)
    print(f"這一句的問已改成：「{head}」")
    return 0


def _rewrite_heads(vault, fn):
    """versions/*/turn.json 的 prompt_head 換成 fn(data, 原來的)；沒變的不寫（redact 與存密碼後遮值共用）。"""
    root = machine.at(vault, turn.VERSIONS_REL)
    for meta in sorted(root.glob("*/turn.json")) if root.is_dir() else []:
        try:
            data = read_json(meta, {}) or {}
        except ValueError:
            continue
        old = data.get("prompt_head")
        new = fn(data, old)
        if new != old:
            data["prompt_head"] = new
            write_json_atomic(meta, data)


def mask_saved_value(vault, value):
    """kb unlock save 存好之後（B-572 (e)）：存之前寫下的客戶原話（同一句「記住這組 4821」）裡的這個值換成 ███：
    這一句的回合檔；這個對話的 versions turn.json 與工作日誌各行（問／結果／做了）；網頁對話紀錄（只在本機、對不上回合，整份）。
    別的對話不回頭改（短值會誤遮）。短於 SAVED_VALUE_MIN 不做。"""
    from kb._lib import unlock, web_chat
    values = [value]
    mask = lambda s: unlock.mask_saved(s, values)  # noqa: E731
    if mask(value) == value:
        return
    t = turn.last(vault)
    sid = (t or {}).get("session_id")
    if t is not None and isinstance(t.get("prompt_head"), str) and mask(t["prompt_head"]) != t["prompt_head"]:
        turn.set_prompt_head(vault, sid, mask(t["prompt_head"]))
    if sid:
        _rewrite_heads(vault, lambda data, old: mask(old) if isinstance(old, str) and data.get("session_id") == sid else old)
        journal.mask_saved(vault, values, sid)
    web_chat.scrub(vault, mask)


def run(args):
    vault = vault_find.find_vault(os.getcwd())
    if vault is None:
        print(NOT_IN_VAULT)
        return 2
    kio.LOCK_TIMEOUT = CLI_LOCK_TIMEOUT  # CLI 不受 hook 的時限，跟 folders／versions 一樣等 30 秒
    as_json = getattr(args, "json", False)
    try:
        if args.turn_command == "note":
            return _note(vault, args.text, args.target_turn)
        if args.turn_command == "redact":
            return _redact(vault, args.text)
    except TimeoutError:
        print(LOCK_BUSY)
        return 3
    if args.turn_command == "approve":
        if as_json:
            print(json.dumps({"approved": None, "note": APPROVE_NOOP}, ensure_ascii=False))
        else:
            print(APPROVE_NOOP)
        return 0
    t = turn.current(vault)
    n = len(turn.entries(vault, t["turn"]))
    if as_json:
        print(json.dumps({"turn": t["turn"], "prompt_head": t.get("prompt_head", ""), "backed_up": n},
                         ensure_ascii=False))
    else:
        print(f"{t['turn']}｜問：「{t.get('prompt_head', '')}」｜已備份 {n} 檔")
    return 0
