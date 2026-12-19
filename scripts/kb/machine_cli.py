"""kb machine sync [--json]（B-816）：知識庫在 Google 雲端硬碟時，回合、回合備份先寫本機那份；這個指令把它們跟這台在庫裡的夾對齊。
第一次（本機還沒備好）把庫裡的抄到本機；之後把本機的整批抄回庫裡。開場與每句結束在背景跑，平常不用自己跑。
不在 Drive 上印「不用」、exit 0。人讀「對齊好了：抄了 N 份」；--json 印 {"copied": N, "local": 有沒有在用本機那份}。
"""
import argparse
import json

from kb._lib import machine
from kb.inventory_cli import NOT_IN_VAULT, find_vault


def add_arguments(sub):
    subs = sub.add_subparsers(dest="machine_command", metavar="<子子命令>", required=True)
    sy = subs.add_parser("sync", help="本機那份跟庫裡對齊", description="回合、回合備份的本機那份跟這台在庫裡的夾對齊。")
    sy.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
    sy.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def run(args):
    vault = find_vault(args)
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    if not machine.wanted(vault):
        msg = {"copied": 0, "local": False}
        print(json.dumps(msg) if getattr(args, "json", False) else "這個知識庫不在 Google 雲端硬碟上，不用對齊")
        return 0
    from kb._lib.io import FileLock
    lock = machine.local_dir(vault).parent / (machine.local_dir(vault).name + ".sync")
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(lock, timeout=1):
            n = machine.sync_local(vault)
            from kb._lib import journal
            journal.render_pending(vault)  # 工作日誌月檔頁：hook 裡延後的這裡畫
    except TimeoutError:
        print(json.dumps({"copied": 0, "busy": True}) if getattr(args, "json", False) else "另一個對齊正在跑")
        return 0
    if getattr(args, "json", False):
        print(json.dumps({"copied": n, "local": machine.local_on(vault)}))
    else:
        print(f"對齊好了：抄了 {n} 份")
    return 0
