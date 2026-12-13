"""kb google set／off／status／pull（D-582，#101）：Google 上的打勾、新增、修改寫回日程。

set --dir <資料夾> --key <代號>：記在這台的 env.json（每台各自，不進 git）；資料夾要已經存在。off 拿掉設定（帳本、清單不刪）。
status 印資料夾、代號、帳本筆數。pull 現在讀一次（第一次搬舊帳本，--legacy 指定舊帳本檔）；背景比對每輪最後也會跑。
"""
import argparse
import json
from pathlib import Path

from kb._lib import env, google_pull
from kb.inventory_cli import NOT_IN_VAULT, find_vault

NOT_SET = "這個庫還沒接 Google（kb google set --dir <資料夾> --key <代號>）"
NO_DIR = "找不到這個資料夾：{}"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="google_command", metavar="<子子命令>", required=True)
    st = subs.add_parser("set", help="設清單資料夾與代號", description="設 Google 清單所在的資料夾與這個庫在清單裡的代號（這台各自記）。")
    st.add_argument("--dir", required=True, help="Google 清單所在的資料夾（雲端硬碟同步到這台的位置）")
    st.add_argument("--key", required=True, help="這個庫在清單裡的代號（同步程式設定裡的那個名字）")
    off = subs.add_parser("off", help="不再讀", description="拿掉這台的設定；帳本與清單不刪。")
    ss = subs.add_parser("status", help="看設定", description="印資料夾、代號與帳本筆數。")
    pl = subs.add_parser("pull", help="現在讀一次", description="讀一次清單，把這個庫的那幾筆寫進日程。")
    pl.add_argument("--legacy", help="舊帳本檔（第一次 pull 才搬；沒給用預設位置）")
    for p in (st, off, ss, pl):
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _out(as_json, line, payload):
    print(json.dumps(payload, ensure_ascii=False) if as_json else line)


def run(args):
    vault = find_vault(args)
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    as_json = getattr(args, "json", False)
    cmd = args.google_command
    if cmd == "set":
        folder = Path(args.dir).expanduser()
        key = args.key.strip()
        if not folder.is_dir():
            print(NO_DIR.format(args.dir))
            return 1
        if not key:
            print("代號不能是空的")
            return 1
        bad = [ch for ch in "/|" if ch in key]
        if bad:
            print(f"代號裡不能有「{'」「'.join(bad)}」")
            return 1
        env.set_google(vault, str(folder.resolve()), key)
        _out(as_json, f"接好了：資料夾 {folder.resolve()}，代號 {key}；背景比對每輪會順手寫回", {"dir": str(folder.resolve()), "key": key})
        return 0
    if cmd == "off":
        env.set_google(vault, "", "")
        _out(as_json, "不再讀 Google 清單了（之前寫進來的不動）", {"dir": None, "key": None})
        return 0
    conf = google_pull.configured(vault)
    if cmd == "status":
        try:
            done = google_pull._load(vault) or {}
        except google_pull.LedgerBroken:
            print(google_pull.BROKEN)
            return 1
        payload = {"dir": str(conf[0]) if conf else None, "key": conf[1] if conf else None, "ledger": len(done),
                   "last": max((v.get("時間", "") for v in done.values() if isinstance(v, dict)), default=None)}
        line = (f"資料夾：{payload['dir']}\n代號：{payload['key']}\n寫過 {payload['ledger']} 筆" + (f"，最近一次 {payload['last']}" if payload["last"] else "")
                if conf else NOT_SET)
        _out(as_json, line, payload)
        return 0
    if conf is None:
        print(NOT_SET)
        return 1
    got = google_pull.pull(vault, legacy=args.legacy)
    if got.get("broken"):
        print(got["broken"])
        return 1
    lines = [f"{k} {r}" for k, r in got["got"]]
    if got["migrated"]:
        lines.insert(0, f"舊帳本搬過來 {got['migrated']} 筆")
    _out(as_json, "\n".join(lines + [got["summary"]]) if got["got"] else "\n".join(lines + ["沒有新的要寫"]),
         {"got": [{"key": k, "result": r} for k, r in got["got"]], "migrated": got["migrated"]})
    return 0
