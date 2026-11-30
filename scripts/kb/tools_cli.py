"""kb tools add|remove|list（#86，D-564）：這台電腦的工具夾。在知識庫裡跑工具夾裡的程式時，守門不檢查程式內容。
清單記在 .system/env.json 這台那格的 tool_dirs（每台路徑不同）。add 要客戶按允許（守門 secret_action 回 ask）；remove、list 不問。
"""
import argparse
import json
import os
import tempfile
from pathlib import Path

from kb._lib import env, paths, sources as sources_lib, turn
from kb.inventory_cli import NOT_IN_VAULT, find_vault

ENV_POSIX = env.ENV_REL.as_posix()
NO_FOLDER = "找不到這個夾：{}"
IN_VAULT = "{} 在知識庫或登記的資料夾裡面，不能當工具夾"
WRAPS_VAULT = "{} 包住了知識庫或登記的資料夾，不能當工具夾"
TOO_WIDE = "{} 這個夾太大了，裡面什麼程式都會不檢查；請登記放工具的那個夾"
ALREADY = "已經登記過了"
ADDED = "已把 {} 登記成工具夾：這台電腦在知識庫裡跑這個夾裡的程式時，不檢查程式內容、不會先備份"
NOT_LISTED = "這個夾沒有登記成工具夾"
REMOVED = "已拿掉工具夾 {}：之後在知識庫裡跑這個夾裡的程式，會照常先檢查"
NONE_YET = "這台電腦還沒有登記工具夾"
PLUGINS_LINE = "已裝的外掛（{}）裡的程式也不檢查內容、不先備份"
MOVED_LINE = "{}：這個夾換過位置，暫停不信任；確認沒問題再 add 一次"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="tools_command", metavar="<子子命令>", required=True)
    for name, doc in (("add", "把一個夾登記成這台的工具夾（要客戶按允許）"), ("remove", "拿掉一個工具夾")):
        p = subs.add_parser(name, help=doc, description=doc)
        p.add_argument("folder", help="夾的路徑")
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
    p = subs.add_parser("list", help="列這台的工具夾", description="列這台的工具夾")
    p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def _plugins_shown():
    from kb import guard
    got = guard._plugins_dir()
    default = os.path.join(os.path.expanduser("~"), ".claude", "plugins")
    return got, ("~/.claude/plugins/" if paths.normalize(got, None) == paths.normalize(default, None) else got)


def _real(text):
    """她給的路徑 → realpath（原大小寫、正斜線）；Git Bash 的 /c/… 也認。"""
    return Path(os.path.abspath(paths._text_forms(text)[0])).resolve().as_posix()


def _lit(text):
    """不走 realpath 的比對字：絕對路徑、正斜線、Windows 不分大小寫。env.json 記的是登記當時的 realpath，換過位置的那筆
    要照字面才比得到（normalize 會跟著 junction 走）。"""
    return os.path.normcase(os.path.abspath(paths._text_forms(text)[0])).replace("\\", "/").rstrip("/")


def _key(p):
    return paths.normalize(p, None)


def _refusal(vault, folder):
    """不能登記的理由句；可以回 None。"""
    from kb import guard
    if not os.path.isdir(folder):
        return NO_FOLDER.format(folder)
    vault_n, key = paths.normalize(str(vault), None), _key(folder)
    home = os.path.expanduser("~")
    wide = (os.path.splitdrive(home)[0] + "/", home, tempfile.gettempdir())  # 實作疑義 5：這些與它們的上層都不收
    wide = [_key(os.path.realpath(w)) for w in wide]  # 8.3 短名、junction 先展開再比（review 2-3）
    if os.path.dirname(folder.rstrip("/")) == folder.rstrip("/") or any(paths.inside(w, key) for w in wide):
        return TOO_WIDE.format(folder)
    srcs = sources_lib.load(vault)
    roots = [vault_n] + [src["root"] for src in srcs.entries]
    if any(paths.inside(r, key) and r != key for r in roots):  # 先判包住：上層夾 classify 也不是 Z11（測試第 1 輪 #3）
        return WRAPS_VAULT.format(folder)
    if guard.classify(key, vault_n, srcs)[0] != "Z11" or guard._ancestor_zone(key, vault_n, srcs)[0]:
        return IN_VAULT.format(folder)
    return None


def _save(vault, dirs):
    turn.backup(vault, ENV_POSIX, turn.current(vault)["turn"])  # 寫前備進回合，退得回去
    env.set_tool_dirs(vault, dirs)


def run(args):
    vault = find_vault(args)
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    dirs = env.tool_dirs(vault)
    if args.tools_command == "list":
        real, shown = _plugins_shown()
        moved = [d for d in dirs if env.tool_dir_moved(d)]
        if getattr(args, "json", False):
            print(json.dumps({"tool_dirs": dirs, "moved": moved, "plugins_dir": real}, ensure_ascii=False))
        else:
            ok = [d for d in dirs if d not in moved]
            lines = [f"這台電腦的工具夾：{'、'.join(ok)}"] if ok else ([] if moved else [NONE_YET])
            print("\n".join(lines + [MOVED_LINE.format(d) for d in moved] + [PLUGINS_LINE.format(shown)]))
        return 0
    folder = _real(args.folder)
    if args.tools_command == "remove":  # 照字面比：換過位置的那筆用登記時的路徑也拿得掉（review 2-1）
        want = _lit(args.folder) if any(_lit(d) == _lit(args.folder) for d in dirs) else _lit(folder)
        gone = [d for d in dirs if _lit(d) == want]
        kept = [d for d in dirs if _lit(d) != want]
        if len(kept) == len(dirs):
            print(NOT_LISTED)
            return 3
        _save(vault, kept)
        print(REMOVED.format("、".join(gone)))  # 印被拿掉的那一筆，不是它現在指到的位置（測試第 1 輪 #4）
        return 0
    refuse = _refusal(vault, folder)
    if refuse:
        print(refuse)
        return 3
    # 換過位置的那幾筆（同一個字串、或現在指到這裡的）由這次記的實際位置取代（review 2-2）
    kept = [d for d in dirs if not (env.tool_dir_moved(d) and _lit(folder) in (_lit(d), _lit(os.path.realpath(d))))]
    if any(_lit(d) == _lit(folder) for d in kept):
        if len(kept) != len(dirs):
            _save(vault, kept)
        print(ALREADY)
        return 0
    _save(vault, kept + [folder])
    print(ADDED.format(folder))
    return 0
