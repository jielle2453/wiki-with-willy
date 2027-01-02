"""kb folders add／exclude／remove／include／list：登記來源資料夾、排除裡面的夾或檔、拿掉來源、取消排除、列登記表
（D-077、D-021 補、D-042、D-073、specs/2026-10-16-manage.md）。

add 先過拒絕條件（不存在、整顆磁碟、系統夾、跟總資料夾或既有來源互相包含、另一個知識庫，I-050、I-054），
再數份數並列出憑證樣式的檔（credentials.scan_all，只數、不讀內容），spec 用 paths.compress_spec 壓成可攜；
讀、檢查重疊與別名、備份、寫四步在同一把 FileLock 裡（I-080），改 sources.json 前先備進目前回合（D-074）。
exclude 的對象要真的存在（I-033），spec 相對該來源根；寫回時有 id 用 id、沒有用 alias，找不到就不存檔；兩種 kind 守門都不讀（D-024）。
remove 照別名拿掉整筆（含它的排除；別名去頭尾空白與結尾的點，跟 add 擋重複一樣不分大小寫），客戶的檔不動；
include 只比字串（排除的夾可能已被刪），刪 excludes 裡 root 相等的那列；拒絕分三種：不在登記來源、在某條排除裡面、沒被排除。
--check 只印報告不寫；拒絕一律第一行原因、exit 3；sources.json 壞掉也是一行原因 exit 3；argparse 參數錯 exit 2。
印給人看的路徑用原始大小寫。往上找知識庫一律 vault_find.find_vault。不碰 settings.json（D-079）。
add、exclude、remove、include 寫成功後記一段工作日誌程式段（D-085），note 是印給人的第一行；--check、list 不記。
清冊（D-095）：四個子命令在 sources.json 的鎖裡寫完 sources 之後、鎖還沒放之前接著改清冊（清冊自己的鎖在裡面），
兩份都備進同一回合；add、include 用 inventory.scan 限定那個來源再 apply，exclude、remove 用 inventory.reconcile。
add 第一行的份數與憑證清單從同一個 scan 取（清冊審閱裁定 7，scan_all 只剩找另一個知識庫）；--check 只 scan 不 apply。
第二行印清冊的數字；--json 多 "inventory"；改到清冊時程式段 changed 多 .system/inventory.json。清冊讀不到先擋，exit 3。
manage 第二版（D-174、D-177）：exclude（兩種）與 remove 在清冊對帳之後把那些條目的檔案卡拿掉（備進回合）、重寫總目錄與綜合卡快取，
成功句接「卡拿掉 N 張」；hidden 那條排除記 purge: pending，列出接著要重寫的綜合卡（「整理到」引用那些卡的），
沒有受影響的綜合卡就在同一個指令裡接著清殘留（kb folders purge，本體在 _lib/purge）。
find <名>（manage 第二版第二輪修）：在登記的根（含知識庫、暫存區）底下找夾名，只列「別名/相對路徑」，
跳過排除的、憑證樣式的、. 開頭與隱藏的夾、連結；走訪上限照 credential_scan_max_entries；只讀。
relocate <別名> <新路徑>：資料夾搬家只換登記的位置（別名、排除、清冊 uri 不動），新路徑照 add 的拒絕條件查（跟自己不算重疊），
從清冊抽樣到新位置比對、照實回報；--check 只印，不帶就改 spec、掃描、搬卡、重寫總目錄，先備進回合，退回回到舊位置。
rule（D-642）：每個夾放什麼、檔名怎麼取、用哪份範本；list、show、set、remove、except、skip、checked、suggest、seen，
本體在 _lib/folder_rules，頁是 資料夾規矩.md。不是整理台只收 set、remove、except、skip 與看的。
"""
import argparse
import contextlib
import json
import math
import os
from datetime import date
from pathlib import Path

from kb import journal_cli
from kb._lib import vault_find
from kb._lib import cards, config, credentials, env, inventory, plan, purge, turn
from kb._lib import io as kio
from kb._lib.areas import HOLD_DIR
from kb._lib import sources as sources_lib
from kb._lib.io import FileLock, write_json_atomic
from kb._lib.paths import compress_spec, decode_uri, inside, is_abs_spec, normalize, reach, resolve_spec
from kb._lib import machine

CLI_LOCK_TIMEOUT = 30
NOT_IN_VAULT = "這裡不是知識庫；到知識庫裡執行，或加 --vault"
HOME_TOP_FOLDERS = ("Desktop", "Documents", "Downloads", "桌面", "文件", "下載")
CREDENTIAL_LIST_MAX = 10
KIND_TEXT = {"hidden": "不想讓 AI 看到", "unused": "用不到"}
PURGE_TAIL = ("之前讀過的已送過雲端，Claude 自己的對話紀錄也還有，這兩處清不掉；"
              "以前的回答若沒提到檔名或卡名、只是轉述，認不出來")
OBSIDIAN_LINE = "Obsidian 自己的快取在知識庫外面，下次打開 Obsidian 會自己丟掉"  # Obsidian 首頁 D-262：我碰不到的那一處
SNAPSHOT_LINE = "還原用的快照也清掉了；你自己存在外面的備份我碰不到"  # 備份還原與換電腦第 8 點：快照整包刪、客戶自己的備份程式不碰
NOTHING_TO_PURGE = "「{name}」沒有要清的"
PURGE_BLOCKED = "還有綜合卡寫著那夾的內容：{names}（先重寫再清）"
RESERVED_RELOCATE = "「{alias}」是知識庫自己的，不用換位置"
HIDDEN_LOST = "不想讓 AI 看到的「{spec}」在新位置找不到；先說它現在叫什麼，或重新設不讀，再換過去"
VAULT_ALIAS = sources_lib.VAULT_ALIAS
VAULT_ROOT_EXCLUDE = "知識庫本身不能設成不讀；要設的是裡面的夾"
LOCATE_FOUND = "找到了：{path}（抽樣 {hit}/{n} 份對上）；跑 kb folders relocate {alias} <路徑> 接上，跟使用者說一聲。"
LOCATE_NONE = "找不到；問使用者「{alias}」搬到哪了。"
LEFTOVER_LINE = "你自己另外存的備份裡可能還有"
SNAPSHOTS_LEFT = "；還原用的快照裡還有那幾份，刪了就不能退回那天，要不要刪在待處理那件回答"
SNAPSHOTS_NOT_ASKED = "沒有刪：待處理裡沒有她答應刪快照的那件（還沒問、她說留著、或已經處理完）"
SNAPSHOTS_NONE = "沒有刪：她答應刪的那幾份快照已經不在這台了"
SNAPSHOTS_GONE = "還原用的快照刪了 {n} 份"
PATHS_NOTE = "left_paths 帶夾名與卡名，不可以念給使用者"
ALIAS_BAD_CHARS = '<>:"/\\|?*'
# Windows 保留裝置名（N7）：當夾名會建不出來或指到裝置
DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


RULE_HELP = (("pick", "兩台同時改了同一條：留哪一邊（cards todo --json 的 both）"), ("list", "列出全部規矩、看不懂的段落、找不到的夾"), ("show", "管這個夾的那一條（可能是上層夾的）"),
             ("set", "定規矩或改規矩；沒帶的欄不動，第一次要帶 --put"), ("remove", "拿掉這個夾的規矩"),
             ("except", "這幾份留著，不再提醒"), ("skip", "這個夾不用定規矩，不再問"),
             ("checked", "照規矩對完了，回報哪幾份合、哪幾份放錯"), ("suggest", "提議一條規矩（只開待處理，不寫進規矩）"),
             ("seen", "看過了、看不出規矩"))
RULE_INGEST_ONLY = ("checked", "suggest", "seen")  # 不是整理台不整理，這三個不收
RULE_BUSY = "資料夾規矩那一頁（或待處理）現在讀不到或別的程式正在用，沒有寫入；請稍後再試"
RULE_BROKEN = "資料夾規矩那一頁或相關的紀錄讀不懂，沒有寫入，要先修好：{why}"
RULE_NO_FOLDER = "找不到「{name}」這個夾；先跑 kb folders find <夾名>"
RULE_NOT_REGISTERED = "「{name}」不在登記的資料夾裡，不能定規矩"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="folders_command", metavar="<子子命令>", required=True)
    a = subs.add_parser("add", help="登記一個來源資料夾（只讀）", description="登記一個來源資料夾（只讀）。")
    a.add_argument("path", help="來源資料夾")
    a.add_argument("--alias", help="別名，預設用資料夾名")
    a.add_argument("--check", action="store_true", help="只印報告，不寫")
    a.add_argument("--shared", action="store_true", help="同事也在用的夾（只記，不改任何行為）")
    st = subs.add_parser("set", help="改來源的記號", description="改登記來源的記號：--shared yes|no 記這個來源是不是同事也在用的夾。")
    st.add_argument("alias", help="來源的別名")
    st.add_argument("--shared", required=True, choices=("yes", "no"), help="同事也在用的夾")
    lc = subs.add_parser("locate", help="在這台電腦找搬走的來源夾（只讀）",
                         description="找搬走的來源夾：從家目錄與固定磁碟根往下找同名的夾，用抽樣比對排序，回候選。")
    lc.add_argument("alias", help="來源的別名")
    lc.add_argument("path", nargs="?", help="給了路徑：記這台電腦這個來源的實際位置（共用的登記不動，多人共用）")
    lc.add_argument("--clear", action="store_true", help="拿掉這台電腦記的位置，回到共用登記的")
    e = subs.add_parser("exclude", help="排除來源裡的一個夾或檔", description="排除來源裡的一個夾或檔；對象要真的存在。")
    e.add_argument("path", help="來源裡的夾或檔")
    e.add_argument("--kind", required=True, choices=("hidden", "unused"), help="hidden 不想讓 AI 看到；unused 用不到")
    e.add_argument("--reason", default="", help="一句原因")
    rm = subs.add_parser("remove", help="拿掉一個來源（含它的排除）", description="拿掉一個來源（含它的排除）；客戶的檔不動。")
    rm.add_argument("alias", help="來源的別名")
    inc = subs.add_parser("include", help="取消排除一個夾或檔", description="取消排除一個夾或檔；路徑不存在也可以。")
    inc.add_argument("path", help="排除過的夾或檔")
    ls = subs.add_parser("list", help="列出登記的來源與排除", description="列出登記的來源與排除。")
    rl = subs.add_parser("relocate", help="來源資料夾搬家或改名了，換登記的位置",
                         description="來源資料夾搬家或改名了：抽樣比對新位置，換登記的位置；別名、排除、清冊都不動。")
    rl.add_argument("alias", help="來源的別名")
    rl.add_argument("path", help="新位置")
    rl.add_argument("--check", action="store_true", help="只比對、不換")
    pg = subs.add_parser("purge", help="清「不想讓 AI 看到」那夾的殘留",
                         description="排除成「不想讓 AI 看到」之後，清卡的舊版、備份、暫存與工作日誌裡那夾的東西。")
    pg.add_argument("path", nargs="?", help="那條排除（「別名/相對路徑」或路徑）")
    pg.add_argument("--snapshots", action="store_true", help="補清以前沒清掉的之後，她說還原用的快照也要刪")
    fd = subs.add_parser("find", help="在登記的資料夾裡找某個夾（只讀）",
                         description="在登記的資料夾底下找夾名，列出「別名/相對路徑」；排除的、檔名像密碼的夾不看。")
    fd.add_argument("name", help="夾名（也可以是「上層/夾名」）")
    ru = subs.add_parser("rule", help="資料夾規矩：每個夾放什麼、檔名怎麼取",
                         description="資料夾規矩（資料夾規矩.md）：每個夾放什麼、檔名怎麼取、用哪份範本。")
    rules = ru.add_subparsers(dest="rule_command", metavar="<動作>", required=True)
    more = []
    for name, text in RULE_HELP:
        r = rules.add_parser(name, help=text, description=text + "。")
        more.append(r)
        if name == "pick":
            r.add_argument("line", type=int, help="那組記號開始的行號（both 的 line）")
            r.add_argument("side", type=int, choices=(1, 2), help="1 留上面那邊（ours）、2 留下面那邊（theirs）")
        elif name != "list":
            r.add_argument("folder", help="夾：「別名/相對路徑」（kb folders find 印的那種）或路徑")
        if name in ("set", "suggest"):
            r.add_argument("--put", required=name == "suggest", help="放什麼")
            r.add_argument("--name", help="檔名怎麼取" + ("；給空字串是拿掉" if name == "set" else ""))
            r.add_argument("--template", help="範本是哪一份檔" + ("；給空字串是拿掉" if name == "set" else ""))
        if name == "set":
            r.add_argument("--source", help="誰說的、從哪來；第一次沒給寫「你說的」")
        if name == "suggest":
            r.add_argument("--because", required=True, help="一句：為什麼覺得有規矩")
        if name == "except":
            r.add_argument("files", nargs="+", help="要留著的檔：編號（f-…）或路徑")
            r.add_argument("--why", default="", help="一句：為什麼留著")
        if name == "checked":
            r.add_argument("--ok", nargs="+", action="extend", default=[], help="合規矩（或拿不準）的檔案編號")
            r.add_argument("--bad", nargs="+", action="extend", default=[], help="放錯的：「<編號>：<原因>」")
    for p in (a, st, lc, e, rm, inc, ls, rl, pg, fd, *more):
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")


def system_dirs():
    """照搬舊 kbcommon.system_dirs：Windows 系統夾與使用者的 AppData。"""
    env = os.environ
    cands = [env.get("SystemRoot"), env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("ProgramData"),
             str(Path.home() / "AppData")]
    if os.name == "nt" and not env.get("SystemRoot"):
        cands.append("C:\\Windows")
    return [c for c in cands if c]


def _overlap(a, b):
    """兩個已 normalize 的路徑互相包含（含相等）。"""
    return inside(a, b) or inside(b, a)


def _realcase(p):
    """給人看的路徑（L1）：存在的部分用磁碟上的大小寫（realpath），不存在的尾段原樣接回；一律正斜線。"""
    cur, tail = str(p), []
    try:
        while not os.path.exists(cur):
            head, name = os.path.split(cur)
            if not name or head == cur:
                return str(p).replace("\\", "/")
            tail.insert(0, name)
            cur = head
        real = os.path.realpath(cur)
    except (OSError, ValueError):
        return str(p).replace("\\", "/")
    return (os.path.join(real, *tail) if tail else real).replace("\\", "/")


def _display(spec, base):
    """spec 展開（paths.resolve_spec，N8）後給人看：回 (路徑字串或 None, 存不存在)。"""
    root = resolve_spec(spec, normalize(base, None, keep_case=True), True) if spec else None  # 磁碟大小寫：Drive 捷徑夾分大小寫（0.64.1）
    if root is None:
        return None, False
    return _realcase(root), os.path.exists(root)


def _reject(reason):
    print(reason)
    return 3


def _clean_alias(alias):
    return str(alias).rstrip(" .")


def _alias_problem(alias, raw_sources, allow_hold=False):
    """M2：空、.、..、Windows 不允許的字元或控制字元、保留字、跟既有別名重複（不分大小寫）。alias 已去掉結尾空白與點。"""
    if alias in ("", ".", ".."):
        return "別名不能是空的、「.」或「..」"
    if any(ch in ALIAS_BAD_CHARS or ord(ch) < 32 for ch in alias):
        return f"別名「{alias}」不能含 {' '.join(ALIAS_BAD_CHARS)} 或控制字元"
    if alias.split(".")[0].upper() in DEVICE_NAMES:
        return f"別名「{alias}」是 Windows 保留的裝置名，建不出這個夾；請用 --alias 換一個"
    low = alias.lower()
    if low in {r.lower() for r in sources_lib.RESERVED_ALIASES} and not (allow_hold and alias == HOLD_DIR):
        return f"別名「{alias}」是保留字，檔案索引裡留給知識庫自己用；請用 --alias 換一個"
    if any(str(s.get("alias", "")).lower() == low for s in raw_sources):
        return f"別名「{alias}」已經有了（不分大小寫）；請用 --alias 換一個"
    return None


def _home_n():
    return normalize(str(Path.home()), None)


def _warnings(t, spec, files):
    out = []
    if files == 0:
        out.append("份數 0，這個資料夾裡沒有檔案")
    if is_abs_spec(spec):
        out.append("這個位置存的是絕對路徑，換電腦會找不到")
    if t.name in HOME_TOP_FOLDERS and normalize(str(t.parent), None) == _home_n():
        out.append(f"這是整個「{t.name}」資料夾，範圍很大，可以只加裡面的某個資料夾")
    return out


def _sources_path(vault):
    return machine.at(vault, sources_lib.SOURCES_REL)


def _journal(vault, note, command, inventory_changed=False, more=()):
    """程式段（D-085）：note 是印給人的第一行；對話裡叫的（有 sid 且還沒答完）不寫，改動已併進那一句。
    folders 不會開帶 sid 的回合，所以寫的時候判斷跟指令開始時一樣。改到清冊時 changed 多一筆（清冊題）；more 是卡與總目錄。"""
    changed = [{"path": sources_lib.SOURCES_REL, "action": "modify"}]
    if inventory_changed:
        changed.append({"path": inventory.INVENTORY_POSIX, "action": "modify"})
    changed += list(more)
    journal_cli.record_program_or_warn(vault, note, changed, command, journal_cli.in_conversation(vault))


def _backup_then_write(vault, data):
    """呼叫端持有 sources.json 的鎖：先備進目前回合（D-074），再原子寫回。
    回 (回合代號, 寫之前的原文)：清冊備進同一回合；清冊階段失敗時用原文寫回（審閱裁定 36）。"""
    turn_id = turn.current(vault)["turn"]
    turn.backup(vault, sources_lib.SOURCES_REL, turn_id)
    original = kio.read_text(_sources_path(vault))
    write_json_atomic(_sources_path(vault), data)
    return turn_id, original


class _InventoryFailed(Exception):
    """清冊階段失敗、sources.json 已寫回原文：照「沒有寫入」說。"""

    def __init__(self, cause):
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.cause = cause


class _InventoryLagged(Exception):
    """清冊階段失敗、sources.json 也寫不回去：登記表已改、清冊沒跟上。"""


def _restore_sources(vault, original):
    kio.write_text_atomic(_sources_path(vault), original)
    _adopt_back(vault, _sources_path(vault))


def _adopt_back(vault, path):
    """倒回的整份副本明白吸收進流水檔（D-554 (2)，副本只讀之後不靠讀的時候吸收）。"""
    from kb._lib import streams
    streams.adopt_path(vault, path, "rollback")


def _inventory_step(vault, original, step, *args):
    """D-095 一筆交易：清冊這一步丟例外就把 sources.json 寫回原文（呼叫端還持有它的鎖），再往外丟。"""
    try:
        return step(*args)
    except Exception as e:  # noqa: BLE001  清冊階段任何失敗都要收回登記表
        try:
            _restore_sources(vault, original)
        except Exception:  # noqa: BLE001
            raise _InventoryLagged(f"{type(e).__name__}: {e}") from e
        raise _InventoryFailed(e) from e


def _inventory_bytes(vault):
    try:
        return (machine.at(vault, inventory.INVENTORY_REL)).read_bytes()
    except FileNotFoundError:
        return None


def _reconcile(vault, raw, turn_id):
    """exclude、remove 寫完 sources 後（呼叫端還持有 sources.json 的鎖）：清冊對新登記表。
    回 ({"excluded", "removed"}, 有沒有改到清冊)；hidden 排除的條目整筆拿掉（審閱裁定 40）。"""
    before = _inventory_bytes(vault)
    result = inventory.reconcile(vault, sources_lib.Sources(vault, raw), turn_id)
    return result, _inventory_bytes(vault) != before


def _scan_source(vault, raw, alias, turn_id):
    """add、include：只掃那個來源；turn_id 是 None（--check）只比不套、只看檔名不讀內容（D-650）。回 (report, 有沒有改到清冊)。"""
    look = {"quick": True, "seconds": float("inf"), "hash_budget": 0} if turn_id is None else {}
    report = inventory.scan(vault, sources_lib.Sources(vault, raw),
                            only_roots=alias if isinstance(alias, list) else [alias], **look)
    if turn_id is None or not inventory.has_changes(vault, report):
        return report, False
    inventory.apply(vault, report, turn_id)
    return report, True


def _minutes(vault, n):
    """n 份大約幾分鐘（同 plan._how_long 派製卡助手的算法）。"""
    seconds = n * config.get(vault, "card_seconds_per_file") + config.get(vault, "card_batch_overhead_seconds")
    return math.ceil(seconds / 60) if n else 0


def _first_level(vault, report, alias):
    """--check 的 folders（D-650）：每個第一層夾幾份、大約幾分鐘，份數多的在前；直接放在來源裡的檔算一列。檔名像密碼的不算。"""
    from kb._lib.build import LOOSE
    counts = {}
    for e in report["entries"]:
        if e.get("status") != "active" or e.get("read") == "credential":
            continue
        for a, rel in (inventory.split_uri(loc["uri"]) for loc in e["locations"]):
            if a.casefold() == alias.casefold():
                top = rel.split("/")[0] if "/" in rel else LOOSE
                counts[top] = counts.get(top, 0) + 1
    return [{"name": k, "files": n, "minutes": _minutes(vault, n)} for k, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]


def _credential_rels(report, alias):
    """這個來源底下 read 是 credential 的檔（相對來源根），照發現順序。"""
    key = alias.casefold()
    return [rel for e in report["entries"] if e.get("read") == "credential" and e.get("status") == "active"
            for a, rel in (inventory.split_uri(loc["uri"]) for loc in e["locations"]) if a.casefold() == key]


def _snapshot_status(vault):
    try:
        return {e.get("id"): e.get("status") for e in inventory.load(vault)["entries"]}
    except ValueError:
        return {}


def _gone(before, after):
    """對帳後不讀了的條目：之前 active／missing，現在整筆拿掉（hidden）或改成 excluded。"""
    return sorted(i for i, st in before.items()
                  if st in ("active", "missing") and (i not in after or after[i] == "excluded"))


def _drop_cards(vault, ids, turn_id, undo):
    """D-174：那些條目的檔案卡拿掉（備進回合）、重寫總目錄與綜合卡快取；undo 記下改之前的內容（第六輪：失敗整段倒回）。
    回 (拿掉的卡路徑, 標題, changed)。"""
    from kb._lib import source_edit
    groups = cards._scan_groups(vault)[0]
    group = [c for cid in ids for c in groups.get(cid, [])]
    removed, titles, changed = [], [], []
    for c in group:
        undo.file(c["path"])
        cards.remove_card(vault, c["path"], turn_id)
        removed.append(c["path"])
        titles.append(cards._title(c))
        changed.append({"path": c["path"], "action": "delete"})
    # 同一份內容還在別處讀得到的條目：卡的「原檔」當場改成還在讀的位置，不等下次 sync（第五輪）
    got = cards.sync(vault, sources_lib.load(vault), turn_id, undo)
    changed += got["changed"]
    if removed or got["moved"] or got["updated"] or got["dropped"]:
        undo.file(cards.INDEX_POSIX)
        cards.render_index(vault, turn_id)
        changed.append({"path": cards.INDEX_POSIX, "action": "modify"})
        names = cards.entity_names_of(group) + got["touched"]
        for rel in source_edit._synthesis_rels(vault, names):
            undo.file(rel)
        changed += [{"path": rel, "action": "modify"} for rel in cards.refresh_synthesis(vault, names, turn_id)]
    return removed, titles, changed


def _guarded_drop(vault, ids, turn_id, original, inv_before, before_write=None):
    """拿掉卡＋當場 sync＋總目錄與綜合卡快取，整段跟 sources.json、清冊一起倒回（第六輪）：失敗就把 sources.json 寫回原文、
    清冊寫回改之前的、照 undo 還原改過的卡與總目錄，丟 _Undone（「沒有動：…」）。before_write(undo) 是之前要先做的記帳。"""
    from kb._lib import entities
    undo = entities._Undo(vault)
    try:
        if before_write is not None:
            before_write(undo)
        return _drop_cards(vault, ids, turn_id, undo)
    except Exception as e:  # noqa: BLE001  任何一步不行就整段倒回
        for step in (lambda: _restore_sources(vault, original),
                     lambda: inv_before is not None and (kio.write_text_atomic(
                         machine.at(vault, inventory.INVENTORY_REL), inv_before.decode("utf-8")),
                         _adopt_back(vault, machine.at(vault, inventory.INVENTORY_REL))),
                     undo.rollback):
            try:
                step()
            except Exception as again:  # noqa: BLE001
                from kb._lib import ledger
                ledger.log_error(vault, f"folders 倒回沒還原完：{type(again).__name__}: {again}", source="folders")
        raise _Undone(getattr(e, "strerror", None) or type(e).__name__) from e


class _Undone(Exception):
    """拿掉卡那一段失敗、已整段倒回：照「沒有動：…」說。"""


def _removed_lines(result):
    """不想讓 AI 看到的排除對帳完那句（B-045 (1)）：只拿掉重複檔其中幾個位置、整份還在別處的，不說「0 份已拿掉」。"""
    trimmed = result.get("trimmed") or 0
    out = [f"清冊：{result['removed']} 份已拿掉"] if result["removed"] or not trimmed else []
    if trimmed:
        out.append(f"清冊：{trimmed} 份少了這裡的位置（別處的照常讀）")
    return out


def purge_cmd(name):
    """給 AI 跑的那一行（$、反引號用單引號；引號配不起來的改給 % 編碼的 uri，放寬甲）。"""
    return f"kb folders purge {plan.path_arg(name)}"


def _left_line(got):
    """沒清完那句：幾份、原因、下一步；不帶夾名與檔名（D-614 裁定 8），要跑的指令在 --json 的 purge_command。"""
    return f"{purge.remaining_text(got['remaining'])}；{purge.next_step(got['remaining'])}"


def _obsidian_line(cleared):
    """Obsidian 那行：清了工作區、書籤、外掛最近的就照實說清了幾個，再接我碰不到的那一處（裁定 15）；什麼都沒清就只有後半。"""
    parts = [f"{word} {cleared[key]} {unit}" for key, word, unit in (("workspace", "工作區", "處"), ("bookmarks", "書籤", "個"),
                                                                  ("recent", "外掛最近", "筆")) if (cleared or {}).get(key)]
    return f"Obsidian 裡清了：{'、'.join(parts)}；{OBSIDIAN_LINE}" if parts else OBSIDIAN_LINE


def _purge_sentence(got):
    found = f"、推算 {got['findings']} 條" if got["findings"] else ""
    line = (f"清好了：卡 {got['cards']} 張、備份 {got['backups']} 份、暫存 {got['temp']} 份{found}、"
            f"工作日誌 {got['journal']} 段；{PURGE_TAIL}")
    if got.get("local_left"):  # B-869：不能讓她以為清乾淨了
        line = (f"知識庫裡{line}\n這台電腦還留著 {len(got['local_left'])} 份沒抄回知識庫的舊備份，這次沒清到，裡面可能還有那些內容：{got['local_dir']}\n"
                "請服務人員先處理這幾份，處理前不要再搬知識庫，不然那些內容可能會回到知識庫裡")
    if got.get("undecodable"):  # 讀不懂編碼的備份跳過、不算沒清完（第六輪）
        line += f"\n有 {got['undecodable']} 份備份讀不懂編碼，沒動"
    if got.get("history"):  # 知識庫是同步用的版本庫：已經同步出去的舊版本還在歷史裡（多人共用 1）
        line += "\n已經同步出去的舊版本還留在同步的歷史裡，這一步清不掉"
    if got.get("rule_mentions"):  # 她自己打的字不替她改（D-642）
        line += f"\n資料夾規矩那一頁還有 {got['rule_mentions']} 處你自己寫的字提到這個夾，沒有動"
    last = LEFTOVER_LINE + (SNAPSHOTS_LEFT if got.get("snapshots_left") else "") if got.get("leftover") else SNAPSHOT_LINE
    return line + "\n" + _obsidian_line(got.get("obsidian")) + "\n" + last


def _new_locations(report):
    return len(report["added"]) + len(report["duplicates"]) + len(report["moved"])


def _add(vault, args, as_json):
    t = Path(args.path).resolve()
    if not t.exists():
        return _reject(f"找不到 {t}")
    if not t.is_dir():
        return _reject(f"{t} 是檔案，不能當來源；請指定資料夾")
    if os.path.splitdrive(str(t))[1].strip("\\/") == "":
        return _reject("整顆磁碟不能當來源，請指定裡面的資料夾")
    tn = normalize(str(t), None)
    for s in system_dirs():
        if _overlap(tn, normalize(s, None)):
            return _reject(f"系統資料夾（{s}）不能當來源，也不能包住它")
    if _overlap(tn, normalize(str(vault), None)):
        return _reject("總資料夾和來源不能互相包含")
    other = vault_find.find_vault(str(t))
    if other is not None:
        return _reject(f"{_realcase(other)} 是另一個知識庫，不能當來源")
    alias = _clean_alias(args.alias if args.alias is not None else t.name)
    _creds, _files, _truncated, inner = credentials.scan_all(t, stop_marker=sources_lib.SOURCES_REL)
    if inner is not None:
        return _reject(f"裡面有另一個知識庫 {_realcase(inner)}，不能當來源")
    spec = compress_spec(t, vault, config.get(vault, "source_spec_max_up"))

    entry_id = None
    lock = contextlib.nullcontext() if args.check else FileLock(_sources_path(vault))
    with lock:  # L5：讀、檢查重疊與別名、備份、寫在同一把鎖裡；清冊也在這把鎖裡（D-095）
        raw = sources_lib.load_raw(vault)
        for e in sources_lib.Sources(vault, raw).entries:
            if _overlap(tn, e["root"]):
                return _reject(f"和既有來源「{e['alias']}」重疊，同一份檔會有兩張卡；要細分請在來源裡建子夾")
        from kb._lib import people
        hold = alias == HOLD_DIR and people.multi(vault)  # 多人時暫存區可以登記成團隊雲端的夾（D-324，只有這個保留別名能）
        problem = _alias_problem(alias, raw["sources"], allow_hold=hold)
        if problem:
            return _reject(problem)
        if args.check:
            trial = dict(raw, sources=raw["sources"] + [{"id": "", "alias": alias, "spec": spec, "excludes": []}])
            report, inv_changed = _scan_source(vault, trial, alias, None)
        else:
            entry_id = sources_lib.new_id(s.get("id") for s in raw["sources"])
            new_entry = {"id": entry_id, "alias": alias, "spec": spec, "excludes": []}
            from kb._lib import people
            if getattr(args, "shared", False) or people.multi(vault) or hold:  # 多人時雲端的夾預設共用（設計自定 3）；暫存區一律共用
                new_entry["shared"] = True
            raw["sources"].append(new_entry)
            turn_id, original = _backup_then_write(vault, raw)
            report, inv_changed = _inventory_step(vault, original, _scan_source, vault, raw, alias, turn_id)

    left = _left_in_vault(vault) if alias == HOLD_DIR and not args.check else 0  # 知識庫裡原本的 暫存區/ 還有幾份（D-309 問要不要搬）
    files = report["total"]  # 第一行的份數與清冊入冊同一個數（審閱裁定 7、26）
    creds = _credential_rels(report, alias)
    warnings = _warnings(t, spec, files)
    first = f"{'會登記' if args.check else '已登記'}「{alias}」（{spec}，{files} 份）"
    cred_tail = f"（檔名像密碼或金鑰 {len(creds)} 份不讀）" if creds else ""
    second = f"清冊：{'會入冊' if args.check else '入冊'} {files} 份{cred_tail}"
    if not args.check:
        _journal(vault, first, "folders add", inv_changed)
    if as_json:
        print(json.dumps({"id": entry_id, "alias": alias, "spec": spec, "path": str(t), "files": files,
                          "credential_files": creds, "warnings": warnings, "check": bool(args.check),
                          "inventory": {"added": files, "restored": len(report["restored"]), "credential": len(creds)},
                          **({"folders": _first_level(vault, report, alias),
                              "minutes": _minutes(vault, files - len(creds))} if args.check else {}),
                          **({"left_in_vault": left} if alias == HOLD_DIR else {})},
                         ensure_ascii=False))
        return 0
    print(first)
    print(second)
    if creds:
        shown = "、".join(f"{alias}/{c}" for c in creds[:CREDENTIAL_LIST_MAX])
        more = f"…還有 {len(creds) - CREDENTIAL_LIST_MAX} 份" if len(creds) > CREDENTIAL_LIST_MAX else ""
        print(f"- 其中 {len(creds)} 份檔名像密碼或金鑰，不會讀：{shown}{more}；要讓我讀哪一份跟我說「X 可以讀」")
    for w in warnings:
        print(f"- 提醒：{w}")
    if left:
        print(f"- 知識庫裡原本的暫存區還有 {left} 份：問使用者要不要搬過去（kb source-edit move）")
    return 0


def _left_in_vault(vault):
    d = Path(vault) / HOLD_DIR
    return sum(1 for p in d.rglob("*") if p.is_file() and not p.name.startswith(".")) if d.is_dir() else 0


def _raw_entry(raw, best):
    """M3：寫回時找原始條目：有 id 用 id，沒有用 alias；都找不到回 None。"""
    if best["id"]:
        for s in raw["sources"]:
            if s.get("id") == best["id"]:
                return s
        return None
    for s in raw["sources"]:
        if not s.get("id") and s.get("alias") == best["alias"]:
            return s
    return None


def _target(vault, text):
    """exclude、include 的對象：kb folders find 印的「別名/相對路徑」（跟 source-edit move --to 同一個解法），否則照路徑。"""
    from kb._lib import source_edit
    text = decode_uri(str(text).strip())
    if text.startswith("file://"):  # 清冊 uri（% 編碼已解開）：照 uri 解成磁碟上的路徑
        got = inventory.path_of(vault, sources_lib.load(vault), text)
        if got is not None:
            return Path(os.path.realpath(str(got))) if os.path.exists(got) else Path(got)
    if not os.path.isabs(text) and not text.startswith("file://"):
        p = source_edit._alias_form(vault, sources_lib.load(vault), text)
        if p is not None:
            return Path(os.path.realpath(str(p))) if os.path.exists(p) else Path(p)
    return Path(text).resolve()


def _exclude(vault, args, as_json):
    t = _target(vault, args.path)
    if not t.exists():
        return _reject(f"找不到 {t}；排除的對象要真的存在")
    tn = normalize(str(t), None)
    vn = normalize(str(vault), None)
    in_vault = inside(tn, vn)
    with FileLock(_sources_path(vault)):
        raw = sources_lib.load_raw(vault)
        resolved = sources_lib.Sources(vault, raw)
        best = None
        if in_vault:  # 知識庫裡使用者的夾（放寬甲 D-322 第 23 件）：記在 sources.json 頂層 vault_excludes，別名「知識庫」
            from kb._lib import source_edit
            if tn == vn:
                return _reject(VAULT_ROOT_EXCLUDE)
            try:
                source_edit.check_from(vault, sources_lib.load(vault), t)  # willy 自己的區、不讀的夾不收
            except source_edit.Refused as e:
                return _reject(str(e))
            best = {"id": "", "alias": VAULT_ALIAS, "root": vn, "excludes": resolved.vault_excludes}
        else:
            for e in resolved.entries:
                if inside(tn, e["root"]) and (best is None or len(e["root"]) > len(best["root"])):
                    best = e
        if best is None:
            return _reject(f"{t} 不在任何登記的來源裡；先用 folders add 登記")
        if tn == best["root"]:
            return _reject(f"整個來源用 folders remove {best['alias']}")
        for ex in best["excludes"]:
            if inside(tn, ex["root"]):
                return _reject(f"已經在排除裡：{_realcase(ex['root'])}")
        entry = {"excludes": raw.setdefault("vault_excludes", [])} if in_vault else _raw_entry(raw, best)
        if entry is None:
            shown = best["alias"] if best["alias"] != "?" else f"沒有別名、spec {best['root']}"  # Sources 對沒別名的填 ?，不印給人
            return _reject(f"sources.json 裡找不到「{shown}」這筆，沒有寫入")
        rel = os.path.relpath(str(t), os.path.realpath(best["root"])).replace("\\", "/")
        added = date.today().isoformat()
        row = {"spec": rel, "kind": args.kind, "reason": args.reason or "", "added": added}
        if args.kind == "hidden":
            row["purge"] = sources_lib.PURGE_PENDING  # D-174：殘留清完才改成日期
        entry.setdefault("excludes", []).append(row)
        if in_vault:
            raw["vault_excludes"] = entry["excludes"]
        before = _snapshot_status(vault)
        before_entries = inventory.load(vault)["entries"]
        inv_before = _inventory_bytes(vault)
        turn_id, original = _backup_then_write(vault, raw)
        result, inv_changed = _inventory_step(vault, original, _reconcile, vault, raw, turn_id)
        ids = _gone(before, _snapshot_status(vault))

        def record(undo):
            if args.kind != "hidden":
                return
            # 範圍當場記下：同一回合先掃描再排除時，回合裡的清冊備份沒有這些條目（第一輪修）；標題另記（第六輪）
            gone = set(ids)
            names = {loc.get("uri", "").rpartition("/")[2] for e in before_entries if e.get("id") in gone
                     for loc in e.get("locations") or [] if isinstance(loc, dict)}
            purge.record_scope(vault, best["alias"], rel,
                               {"ids": gone, "hashes": {purge.name_hash(n) for n in names if n}}, turn_id)
            groups = cards._scan_groups(vault)[0]
            purge.record_titles(vault, best["alias"], rel, {cards._title(c) for cid in gone for c in groups.get(cid, [])},
                                turn_id, undo)
            purge.record(vault, best["alias"], rel, "turns", purge.own_turns(vault), turn_id, undo)  # 排除那一句的「問」不換
            purge.record_derived(vault, best["alias"], rel, gone, names, turn_id, undo)  # 檔名、推測日程原文（lint 第三輪 T-33）
        try:
            removed, titles, card_changed = _guarded_drop(vault, ids, turn_id, original, inv_before, record)
        except _Undone as e:
            return _reject(f"沒有動：{e}")
        name = f"{best['alias']}/{rel}"
        first = f"已排除「{name}」（{KIND_TEXT[args.kind]}）。卡拿掉 {len(removed)} 張。"
        _journal(vault, first, "folders exclude", inv_changed, card_changed)  # 先記：接著清的時候這段也一起遮
        rewrite, purged = [], None
        if args.kind == "hidden":
            rewrite = purge.blocking(vault, set(purge.target(vault, best["alias"], rel)["ids"]) | set(ids))
            if not rewrite:  # 沒有受影響的綜合卡：同一個指令接著清（D-174）；沒清完就留著 pending
                purged = purge.purge(vault, best["alias"], rel, str(t), turn_id)
                if not purged["remaining"]:
                    purge.mark_done(vault, best["alias"], rel, turn_id)
    code = 3 if (purged or {}).get("remaining") else 0  # 沒清完不是成功（D-614 裁定 8）
    if code:
        purged["left_paths_note"] = PATHS_NOTE
    if as_json:
        print(json.dumps({"source_id": best["id"], "alias": best["alias"], **row, "inventory": result,
                          "cards_removed": len(removed), "rewrite": rewrite, "removed_titles": titles,
                          "purge": purged, "purge_command": purge_cmd(name) if rewrite or (purged or {}).get("remaining")
                          else None}, ensure_ascii=False))
        return code
    print(first)
    if args.kind == "hidden":
        for line in _removed_lines(result):
            print(line)
    else:
        print(f"清冊：{result['excluded']} 份標為不讀")
    if rewrite:
        what = f"拿掉「{titles[0]}」等 {len(titles)} 張卡的內容" if titles else "拿掉那夾的內容"
        cmd = purge_cmd(name)
        print(f"接著要重寫的綜合卡：{'、'.join(rewrite)}（{what}），" + f"寫完跑 {cmd}")
    elif purged is not None and purged["remaining"]:
        print(_left_line(purged))
        if purged.get("undecodable"):
            print(f"有 {purged['undecodable']} 份備份讀不懂編碼，沒動")
    elif purged is not None:
        print(_purge_sentence(purged))
    return code


def _remove(vault, args, as_json):
    wanted = _clean_alias(args.alias.strip())
    if not wanted:
        return _reject("別名不能是空的；先用 folders list 看有哪些來源")
    with FileLock(_sources_path(vault)):
        raw = sources_lib.load_raw(vault)
        low = wanted.lower()
        entry = next((s for s in raw["sources"] if str(s.get("alias", "")).lower() == low), None)
        if entry is None:
            return _reject(f"沒有叫「{wanted}」的來源")
        raw["sources"].remove(entry)
        before = _snapshot_status(vault)
        inv_before = _inventory_bytes(vault)
        turn_id, original = _backup_then_write(vault, raw)
        result, inv_changed = _inventory_step(vault, original, _reconcile, vault, raw, turn_id)
        try:
            removed, _titles, changed = _guarded_drop(vault, _gone(before, _snapshot_status(vault)), turn_id, original,
                                                      inv_before)
        except _Undone as e:
            return _reject(f"沒有動：{e}")
    alias = entry.get("alias", "")
    first = f"已拿掉來源「{alias}」；你的檔案沒動，從現在起不讀它；卡拿掉 {len(removed)} 張；說「退回上一版」救得回。"
    _journal(vault, first, "folders remove", inv_changed, changed)
    if as_json:
        print(json.dumps({"id": entry.get("id", ""), "alias": alias, "spec": entry.get("spec", ""),
                          "inventory": result, "cards_removed": len(removed)}, ensure_ascii=False))
        return 0
    print(first)
    print(f"清冊：{result['excluded']} 份標為不讀")
    return 0


def _include(vault, args, as_json):
    t = _target(vault, args.path)
    tn = normalize(str(t), None)
    with FileLock(_sources_path(vault)):
        raw = sources_lib.load_raw(vault)
        rows, in_source = [], False  # rows：(來源, 排除列, 排除展開後的 root)
        for src in raw["sources"]:
            root = resolve_spec(src["spec"], str(vault)) if src.get("spec") else None
            if root is None:
                continue
            in_source = in_source or inside(tn, root)
            rows += [(src, ex, resolve_spec(ex["spec"], root)) for ex in src.get("excludes") or [] if ex.get("spec")]
        vn = normalize(str(vault), None)
        if inside(tn, vn):  # 知識庫裡使用者的不讀夾（vault_excludes）
            in_source = True
            vsrc = {"id": "", "alias": VAULT_ALIAS, "excludes": raw.get("vault_excludes") or []}
            rows += [(vsrc, ex, resolve_spec(ex["spec"], vn)) for ex in vsrc["excludes"] if ex.get("spec")]
        found = next(((src, ex) for src, ex, ex_root in rows if ex_root == tn), None)
        if found is None:
            shown = _realcase(t)
            outer = next(((src, ex) for src, ex, ex_root in rows if ex_root and inside(tn, ex_root)), None)
            if outer is not None:
                return _reject(f"{shown} 在排除「{outer[0].get('alias', '')}/{outer[1]['spec']}」裡面；要恢復就取消那條")
            if not in_source:
                return _reject(f"{shown} 不在任何登記的來源裡；先用 folders add 登記")
            return _reject(f"{shown} 不在排除清單裡，本來就讀得到")
        s, ex = found
        s["excludes"].remove(ex)
        turn_id, original = _backup_then_write(vault, raw)
        roots = ([inventory.KNOWLEDGE, inventory.HOLD] if s.get("alias") == VAULT_ALIAS
                 else s.get("alias", ""))
        report, inv_changed = _inventory_step(vault, original, _scan_source, vault, raw, roots, turn_id)
    alias = s.get("alias", "")
    first = f"已取消排除「{alias}/{ex['spec']}」，從現在起讀得到。"
    _journal(vault, first, "folders include", inv_changed)
    restored, added = len(report["restored"]), _new_locations(report)
    if as_json:
        print(json.dumps({"source_id": s.get("id", ""), "alias": alias, "spec": ex["spec"], "kind": ex.get("kind", ""),
                          "inventory": {"added": added, "restored": restored,
                                        "credential": report["read_counts"]["credential"]}}, ensure_ascii=False))
        return 0
    print(first)
    print(f"清冊：恢復 {restored} 份、新增 {added} 份")
    return 0


def _list(vault, as_json):
    raw = sources_lib.load_raw(vault)
    out = []
    for s in raw["sources"]:
        spec = s.get("spec", "")
        path, exists = _display(spec, str(vault))
        excludes = []
        for ex in s.get("excludes", []) or []:
            ex_path, ex_exists = _display(ex.get("spec", ""), path) if path else (None, False)
            excludes.append({"spec": ex.get("spec", ""), "kind": ex.get("kind", ""), "reason": ex.get("reason", ""),
                             "added": ex.get("added", ""), "path": ex_path, "exists": ex_exists})
        out.append({"id": s.get("id", ""), "alias": s.get("alias", ""), "spec": spec, "path": path, "exists": exists,
                    "shared": bool(s.get("shared")), "excludes": excludes})
    vex = [{"spec": ex.get("spec", ""), "kind": ex.get("kind", ""), "reason": ex.get("reason", ""),
            "added": ex.get("added", "")} for ex in raw.get("vault_excludes") or []]
    if as_json:
        print(json.dumps(dict({"sources": out}, **({"vault_excludes": vex} if vex else {})), ensure_ascii=False))
        return 0
    if not out and not vex:
        print("還沒有登記任何來源")
        return 0
    if vex:
        print(f"「{VAULT_ALIAS}」裡設成不讀的夾：")
        for ex in vex:
            parts = "，".join(x for x in (ex["kind"], ex["reason"], ex["added"]) if x)
            print(f"  - 排除 {ex['spec']}（{parts}）")
    for s in out:
        shown = s["path"] if s["path"] is not None else "展不開"
        print(f"「{s['alias']}」 {s['spec']} → {shown}" + ("" if s["exists"] else "（這台電腦找不到）")
              + ("（同事也在用）" if s.get("shared") else ""))
        for ex in s["excludes"]:
            parts = "，".join(x for x in (ex["kind"], ex["reason"], ex["added"]) if x)
            print(f"  - 排除 {ex['spec']}（{parts}）")
    return 0


def _purge_snapshots(vault, as_json):
    """補清之後她說要刪：那件待處理還開著、記著她答了「快照也刪」才刪，只刪問她時講的那幾份（之後拍的不動）；刪完關掉那件。"""
    from kb._lib import pending
    from kb.lint.checks import hidden_leftover
    ids, names = hidden_leftover.answered(vault)
    if not names:
        line = SNAPSHOTS_NONE if ids else SNAPSHOTS_NOT_ASKED
        print(json.dumps({"snapshots": 0, "error": line}, ensure_ascii=False) if as_json else line)
        return 3
    counts = {"left": {"snapshots": 0}}
    n = purge._snapshots(vault, counts, only=names)
    if not counts["left"]["snapshots"]:
        pending.close_ids(vault, ids, hidden_leftover.DELETE, turn.current(vault)["turn"])
    left = counts["left"]["snapshots"]
    line = SNAPSHOTS_GONE.format(n=n) + (f"；{_left_line({'remaining': counts['left']})}" if left else "")
    print(json.dumps({"snapshots": n, "left": left, "text": line}, ensure_ascii=False) if as_json else line)
    return 3 if left else 0


def _purge(vault, args, as_json):
    if args.snapshots:
        return _purge_snapshots(vault, as_json)
    if not args.path:
        return _reject("要給夾的路徑或「別名/相對路徑」")
    with FileLock(_sources_path(vault)):
        sources = sources_lib.Sources(vault, sources_lib.load_raw(vault))
        ex = purge.find(vault, sources, args.path, os.getcwd())
        shown = args.path.strip()
        if ex is None or ex.get("kind") != "hidden" or ex.get("purge") != sources_lib.PURGE_PENDING:
            name = f"{ex['alias']}/{ex['spec']}" if ex else shown
            print(json.dumps({"purged": False, "name": name}, ensure_ascii=False) if as_json
                  else NOTHING_TO_PURGE.format(name=name))
            return 0
        name = f"{ex['alias']}/{ex['spec']}"
        turn_id = turn.current(vault)["turn"]
        try:
            got = purge.purge(vault, ex["alias"], ex["spec"], ex["root"], turn_id)
        except purge.Blocked as b:
            line = PURGE_BLOCKED.format(names="、".join(b.args[0]))
            print(json.dumps({"purged": False, "name": name, "blocked": b.args[0], "error": line}, ensure_ascii=False)
                  if as_json else line)
            return 3
        if got["remaining"]:  # 沒清完：留著 pending 與記下的範圍，重跑接著清
            line = _left_line(got)
            print(json.dumps(dict(got, purged=False, name=name, error=line, purge_command=purge_cmd(name),
                                  left_paths_note=PATHS_NOTE), ensure_ascii=False) if as_json else line)
            return 3
        purge.mark_done(vault, ex["alias"], ex["spec"], turn_id)
        if got["leftover"]:
            from kb.lint.checks import hidden_leftover
            hidden_leftover.finish(vault, got, turn_id)
    sentence = _purge_sentence(got)
    journal_cli.record_program_or_warn(vault, sentence, [{"path": sources_lib.SOURCES_REL, "action": "modify"}],
                                       "folders purge", journal_cli.in_conversation(vault))
    if as_json:
        print(json.dumps(dict(got, purged=True, name=name), ensure_ascii=False))
    else:
        print(sentence)
    return 0


def _sample(vault, alias, new_root):
    """D-177：清冊這個別名 active 的條目抽最多 relocate_sample_max 份（照 uri 排、平均挑），看新位置同一個相對路徑：
    大小相同再算指紋（沒指紋的、只在雲端的只比大小）。回 (抽了幾份, 對得上幾份, 對不上的相對路徑)。"""
    key = alias.casefold()
    pool = sorted((e for e in inventory.load(vault)["entries"] if e.get("status") == "active" and e.get("locations")
                   and inventory.split_uri(e["locations"][0]["uri"])[0].casefold() == key),
                  key=lambda e: inventory.uri_key(e["locations"][0]["uri"]))
    n = config.get(vault, "relocate_sample_max")
    if len(pool) > n:
        step = len(pool) / n
        pool = [pool[int(i * step)] for i in range(n)]
    ok, misses = 0, []
    for e in pool:
        loc = e["locations"][0]
        rel = inventory.split_uri(loc["uri"])[1]
        p = Path(new_root).joinpath(*rel.split("/"))
        try:
            st = os.stat(p)
        except OSError:
            misses.append(rel)
            continue
        same = st.st_size == loc.get("size")
        fps = e.get("fingerprints") or []
        cloud = getattr(st, "st_file_attributes", 0) & inventory.PLACEHOLDER_ATTRS
        if same and fps and e.get("read") == "ok" and not cloud:
            try:
                same = inventory.sha256_of(p) == fps[-1].get("sha256")
            except OSError:
                same = False
        if same:
            ok += 1
        else:
            misses.append(rel)
    return len(pool), ok, misses


def _relocate_lines(t, spec, total, ok, misses, excludes):
    lines = [f"新位置：{_realcase(t)}" + ("（換電腦會找不到，建議放在知識庫旁邊）" if is_abs_spec(spec) else "")]
    if total:
        bad = total - ok
        lines.append(f"抽樣 {total} 份：{ok} 份對得上" + (f"，{bad} 份不在原本的位置（例：{'、'.join(misses[:3])}）" if bad else ""))
    else:
        lines.append("清冊裡還沒有這個來源的檔，沒有抽樣")
    for ex_spec, found in excludes:
        lines.append(f"不讀的夾：{ex_spec} 在新位置{'找到了' if found else '找不到'}")
    return lines


def _relocate(vault, args, as_json):
    wanted = _clean_alias(args.alias.strip())
    if wanted.casefold() in {a.casefold() for a in sources_lib.RESERVED_ALIASES}:
        return _reject(RESERVED_RELOCATE.format(alias=wanted))
    t = Path(args.path).resolve()
    if not t.exists():
        return _reject(f"找不到 {t}")
    if not t.is_dir():
        return _reject(f"{t} 是檔案，不能當來源；請指定資料夾")
    if os.path.splitdrive(str(t))[1].strip("\\/") == "":
        return _reject("整顆磁碟不能當來源，請指定裡面的資料夾")
    tn = normalize(str(t), None)
    for s in system_dirs():
        if _overlap(tn, normalize(s, None)):
            return _reject(f"系統資料夾（{s}）不能當來源，也不能包住它")
    if _overlap(tn, normalize(str(vault), None)):
        return _reject("總資料夾和來源不能互相包含")
    other = vault_find.find_vault(str(t))
    if other is not None:
        return _reject(f"{_realcase(other)} 是另一個知識庫，不能當來源")
    _creds, _files, _truncated, inner = credentials.scan_all(t, stop_marker=sources_lib.SOURCES_REL)
    if inner is not None:
        return _reject(f"裡面有另一個知識庫 {_realcase(inner)}，不能當來源")
    spec = compress_spec(t, vault, config.get(vault, "source_spec_max_up"))
    lock = contextlib.nullcontext() if args.check else FileLock(_sources_path(vault))
    with lock:
        raw = sources_lib.load_raw(vault)
        entry = next((s for s in raw["sources"] if str(s.get("alias", "")).casefold() == wanted.casefold()), None)
        if entry is None:
            return _reject(f"沒有叫「{wanted}」的來源")
        alias = entry.get("alias", "")
        for e in sources_lib.Sources(vault, raw).entries:
            if e["alias"].casefold() != alias.casefold() and _overlap(tn, e["root"]):
                return _reject(f"和既有來源「{e['alias']}」重疊，同一份檔會有兩張卡；要細分請在來源裡建子夾")
        total, ok, misses = _sample(vault, alias, t)
        rows = [ex for ex in entry.get("excludes") or [] if ex.get("spec")]
        found = [resolve_spec(ex["spec"], str(t)) is not None and os.path.exists(resolve_spec(ex["spec"], str(t)))
                 for ex in rows]
        excludes = [(ex["spec"], f) for ex, f in zip(rows, found)]
        lines = _relocate_lines(t, spec, total, ok, misses, excludes)
        lost = [ex["spec"] for ex, f in zip(rows, found) if not f and ex.get("kind", "hidden") == "hidden"]
        if lost and not args.check:  # 不想讓 AI 看到的夾對不上就不換（第一輪修）：換了那條排除就默默失效
            return _reject(HIDDEN_LOST.format(spec=lost[0]))
        if args.check:
            if as_json:
                print(json.dumps({"alias": alias, "spec": spec, "path": str(t), "sampled": total, "matched": ok,
                                  "misses": misses, "excludes": [{"spec": s_, "found": f} for s_, f in excludes],
                                  "check": True, "lines": lines}, ensure_ascii=False))
            else:
                print("\n".join(lines))
            return 0
        old_spec = entry.get("spec", "")
        entry["spec"] = spec
        turn_id, original = _backup_then_write(vault, raw)
        report, inv_changed = _inventory_step(vault, original, _scan_source, vault, raw, alias, turn_id)
        changed = []  # 卡的開原檔是外掛連結、只帶編號（放寬丙 9，D-328）：換位置不用重寫卡
    env.clear_missing(vault, [entry.get("id") or alias])
    first = f"已把「{alias}」換到新位置：{_realcase(t)}；說「退回上一版」換得回來"
    _journal(vault, first, "folders relocate", inv_changed, changed)
    if as_json:
        print(json.dumps({"alias": alias, "spec": spec, "old_spec": old_spec, "path": str(t), "sampled": total,
                          "matched": ok, "misses": misses, "excludes": [{"spec": s_, "found": f} for s_, f in excludes],
                          "check": False}, ensure_ascii=False))
        return 0
    print(first)
    print("\n".join(lines))
    return 0


def _set(vault, args, as_json):
    """kb folders set <別名> --shared yes|no：只記，不改任何行為（D-334(3)）。"""
    wanted = _clean_alias(args.alias.strip())
    value = args.shared == "yes"
    with FileLock(_sources_path(vault)):
        raw = sources_lib.load_raw(vault)
        entry = next((s for s in raw["sources"] if str(s.get("alias", "")).casefold() == wanted.casefold()), None)
        if entry is None:
            return _reject(f"沒有叫「{wanted}」的來源")
        if bool(entry.get("shared")) == value:
            line = f"「{entry.get('alias', '')}」本來就{'是' if value else '不是'}同事也在用的夾"
        else:
            if value:
                entry["shared"] = True
            else:
                entry.pop("shared", None)
            _backup_then_write(vault, raw)
            line = f"已把「{entry.get('alias', '')}」記成{'同事也在用的夾' if value else '只有你用的夾'}"
            _journal(vault, line, "folders set")
    print(json.dumps({"alias": entry.get("alias", ""), "shared": value, "message": line}, ensure_ascii=False)
          if as_json else line)
    return 0


def _locate_roots():
    """找搬走的夾從哪裡開始：使用者家目錄、各固定磁碟的根（Windows）；Mac／Linux 加上 /Volumes、/mnt、/media 底下的磁碟。"""
    from kb._lib import source_edit
    roots = [Path(os.path.expanduser("~"))]
    if os.name == "nt":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            try:
                if os.path.isdir(root) and source_edit._drive_type(root) == source_edit.DRIVE_FIXED:
                    roots.append(Path(root))
            except OSError:
                continue
    else:
        for base in ("/Volumes", "/mnt", "/media"):
            try:
                roots += [Path(base) / n for n in sorted(os.listdir(base))]
            except OSError:
                continue
    seen, out = set(), []
    for r in roots:
        k = os.path.normcase(os.path.realpath(str(r)))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def locate_candidates(vault, name, roots, depth, seconds, skip=()):
    """roots 往下 depth 層裡叫 name 的夾（不分大小寫）；時間到就收手。回 (路徑清單, 花了幾秒)。"""
    import time
    start = time.monotonic()
    want = name.casefold()
    skip_n = {normalize(str(s), None) for s in skip}
    found, seen = [], set()
    for root in roots:
        stack = [(str(root), 0)]
        while stack:
            if time.monotonic() - start > seconds:
                return found, time.monotonic() - start
            here, level = stack.pop()
            try:
                with os.scandir(here) as it:
                    items = sorted(it, key=lambda i: i.name)
            except OSError:
                continue
            for item in items:
                try:
                    if not item.is_dir(follow_symlinks=False):
                        continue
                    attrs = getattr(item.stat(follow_symlinks=False), "st_file_attributes", 0)
                except OSError:
                    continue
                nm = item.name
                if nm.startswith(".") or attrs & FIND_HIDDEN or nm in ("AppData", "node_modules", "$Recycle.Bin",
                                                                       "Windows", "Program Files", "Program Files (x86)"):
                    continue
                full = normalize(item.path, None)
                if full in skip_n or any(inside(full, s) for s in skip_n):
                    continue
                if nm.casefold() == want and full not in seen:
                    seen.add(full)
                    found.append(item.path)
                if level + 1 < depth:
                    stack.append((item.path, level + 1))
    return found, time.monotonic() - start


LOCATE_SET = "記下了：這台電腦的「{alias}」在 {path}（共用的登記沒動）"
LOCATE_CLEARED = "拿掉了這台電腦記的「{alias}」位置，回到共用登記的"


def _locate_here(vault, entry, args, as_json):
    """kb folders locate <別名> <路徑>／--clear：只寫 env.json 這台那一筆的 source_paths，不改 sources.json、不重寫卡（D-292、D-328）。"""
    from kb._lib import env
    alias, src_id = entry.get("alias", ""), entry.get("id", "")
    if args.clear:
        env.set_source_path(vault, src_id, None)
        line = LOCATE_CLEARED.format(alias=alias)
        payload = {"alias": alias, "cleared": True, "message": line}
    else:
        t = Path(args.path).expanduser()
        if not t.is_dir():
            return _reject(f"找不到資料夾 {t}")
        path = normalize(str(t.resolve()), None, keep_case=True)  # 存起來之後拿去開夾（D-604）
        env.set_source_path(vault, src_id, path)
        line = LOCATE_SET.format(alias=alias, path=path)
        payload = {"alias": alias, "path": path, "message": line}
    print(json.dumps(payload, ensure_ascii=False) if as_json else line)
    return 0


def _locate(vault, args, as_json):
    wanted = _clean_alias(args.alias.strip())
    raw = sources_lib.load_raw(vault)
    entry = next((s for s in raw["sources"] if str(s.get("alias", "")).casefold() == wanted.casefold()), None)
    if entry is None:
        return _reject(f"沒有叫「{wanted}」的來源")
    if getattr(args, "path", None) or getattr(args, "clear", False):
        return _locate_here(vault, entry, args, as_json)
    alias = entry.get("alias", "")
    spec = entry.get("spec", "")
    name = Path(spec.replace("\\", "/").rstrip("/")).name
    if not name or name in (".", "..", "~"):
        name = alias
    found, secs = locate_candidates(vault, name, _locate_roots(), config.get(vault, "relocate_search_depth"),
                                    config.get(vault, "relocate_search_seconds"), skip=[str(vault)])
    cands = []
    for path in found:
        total, ok, _misses = _sample(vault, alias, path)
        cands.append({"path": path, "hit": ok, "sampled": total})
    cands.sort(key=lambda c: (-(c["hit"] / c["sampled"]) if c["sampled"] else 0, -c["hit"], c["path"]))
    best = next((c for c in cands if c["sampled"] and c["hit"] * 2 > c["sampled"]), None)
    if best is not None:
        line = LOCATE_FOUND.format(path=best["path"], hit=best["hit"], n=best["sampled"], alias=alias)
    else:
        line = LOCATE_NONE.format(alias=alias)
    if as_json:
        print(json.dumps({"alias": alias, "candidates": cands, "searched_seconds": round(secs, 1), "message": line},
                         ensure_ascii=False))
        return 0
    print(line)
    for c in cands:
        print(f"- {c['path']}（抽樣 {c['hit']}/{c['sampled']} 份對上）")
    return 0


FIND_HIDDEN = 0x2 | 0x4 | 0x400  # 隱藏、系統、重解析點（連結、junction）


def _find_roots(vault, sources):
    vault_s = str(vault)
    out = [(s["alias"], s["path"], [ex["root"] for ex in s["excludes"]]) for s in sources.entries]
    out.append((inventory.KNOWLEDGE, vault_s, []))
    out += [(a, os.path.join(vault_s, a), []) for a in (inventory.HOLD,)]
    return out


def find_folders(vault, name, limit):
    """在登記的根底下找夾名：回 (["別名/相對路徑"], 有沒有走到上限)。name 有「/」就比路徑的尾巴。"""
    want = name.strip().replace("\\", "/").strip("/").casefold()
    sources = sources_lib.load(vault)
    vault_n = normalize(str(vault), None)
    found, seen = [], 0
    for alias, root, skips in _find_roots(vault, sources):
        if not os.path.isdir(root):
            continue
        stack = [""]
        while stack:
            rel = stack.pop()
            here = os.path.join(root, *rel.split("/")) if rel else root
            try:
                with os.scandir(here) as it:
                    items = sorted(it, key=lambda i: i.name)
            except OSError:
                continue
            subdirs = []
            for item in items:
                try:
                    if not item.is_dir(follow_symlinks=False):
                        continue
                    attrs = getattr(item.stat(follow_symlinks=False), "st_file_attributes", 0)
                except OSError:
                    continue
                seen += 1
                if seen > limit:
                    return sorted(found), True
                nm = item.name
                if nm.startswith(".") or attrs & FIND_HIDDEN or credentials.match_segment((nm,)) is not None:
                    continue
                if alias == inventory.KNOWLEDGE and not rel and nm.casefold() in inventory.VAULT_RESERVED_DIRS:
                    continue
                full = normalize(item.path, None)
                if full == vault_n or any(inside(full, s) for s in skips):
                    continue  # 總資料夾本身、排除的夾整棵不看
                child = f"{rel}/{nm}" if rel else nm
                low = child.casefold()
                if ("/" in want and (low == want or low.endswith("/" + want))) or nm.casefold() == want:
                    found.append(f"{alias}/{child}")
                subdirs.append(child)
            stack.extend(reversed(subdirs))
    return sorted(found), False


def _find_item(path):
    """find --json 的一筆：現成的 exclude 指令（照 plan.shell_arg）；知識庫裡的、給不出指令的 exclude 是 null、帶 note。"""
    in_vault = path.split("/", 1)[0].casefold() in {a.casefold() for a in sources_lib.RESERVED_ALIASES}
    arg = plan.path_arg(path)  # 名字有引號一類的字元也給得出來：file:// 加 % 編碼（放寬甲）
    return {"path": path, "in_vault": in_vault,
            "exclude": {k: f"kb folders exclude {arg} --kind {k}" for k in ("hidden", "unused")}}


def _find(vault, name, as_json):
    shown = name.strip()
    found, truncated = find_folders(vault, shown, config.get(vault, "credential_scan_max_entries"))
    items = [_find_item(f) for f in found]
    if as_json:
        print(json.dumps({"name": shown, "found": items, "truncated": truncated}, ensure_ascii=False))
        return 0
    if found:
        print(f"找到 {len(found)} 個叫「{shown}」的夾：")
        for it in items:
            print(f"- {it['path']}" + ("（知識庫裡的夾）" if it["in_vault"] else ""))
    else:
        print(f"登記的資料夾裡沒有叫「{shown}」的夾")
    if truncated:
        print("（資料夾太多，只找了一部分；找不到就請她從檔案總管貼路徑）")
    return 0


def _vault(args):
    found = vault_find.find_vault(args.vault or os.getcwd())
    return Path(os.path.realpath(str(found))) if found is not None else None


# ---------- 資料夾規矩（D-642） ----------

def _rule_folder(vault, sources, text, known=()):
    """夾 → uri。known 是頁上已經有的位置：對得到就用它（夾可能已經不在了）；其他要真的在登記的來源或知識庫的客戶夾裡、沒有被排除。"""
    from kb._lib import folder_rules, source_edit
    given = str(text).strip()
    text = decode_uri(given)
    written = folder_rules._uri_of_text(text)
    hit = next((u for u in known if written and folder_rules.key(u) == folder_rules.key(written)), None)
    if hit:
        return hit
    try:
        path = source_edit.resolve_folder(vault, sources, given, os.getcwd(), long=True)  # 它自己會解編碼，解兩次「%20」這種夾名就找不到
    except source_edit.Refused as e:
        raise folder_rules.Refused(RULE_NO_FOLDER.format(name=text)) from e
    uri = source_edit.uri_of(vault, sources, path)
    alias = inventory.split_uri(uri)[0].casefold() if uri else ""
    if uri is None or alias in ("", inventory.HOME_ALIAS, HOLD_DIR.casefold()):
        raise folder_rules.Refused(RULE_NOT_REGISTERED.format(name=path.name))
    try:
        source_edit.check_from(vault, sources, path)  # willy 自己的區、不讀的、檔名像密碼的不收
    except source_edit.Refused as e:
        raise folder_rules.Refused(f"「{path.name}」不能定規矩：使用者說過不讀，或是 willy 自己的、放密碼的夾") from e
    return next((u for u in known if folder_rules.key(u) == folder_rules.key(uri)), uri)


def _rule_file(vault, sources, text):
    """檔（編號、uri、路徑）→ uri；要在登記的來源或知識庫裡、沒有被排除。"""
    from kb._lib import folder_rules, source_edit
    try:
        _entry, path = source_edit.resolve(vault, sources, text, os.getcwd(), long=True)
        if reach(path).is_dir():
            raise folder_rules.Refused(f"「{path.name}」是資料夾，要給一份檔")
        source_edit.check_from(vault, sources, path)
    except source_edit.Refused as e:
        raise folder_rules.Refused(str(e)) from e
    uri = source_edit.uri_of(vault, sources, path)
    if uri is None or inventory.split_uri(uri)[0] in ("", inventory.HOME_ALIAS):
        raise folder_rules.Refused(RULE_NOT_REGISTERED.format(name=path.name))
    return uri


def _rule_kept(vault, sources, text, folder):
    """except 給的一份 → uri。給編號的：同一份檔放在好幾個夾，只取 folder 裡的那幾個位置。"""
    from kb._lib import folder_rules
    entry = next((e for e in inventory.load(vault)["entries"] if e.get("id") == str(text).strip()), None)
    inside = [u for u in folder_rules._uris(entry or {}) if folder_rules.key(u).startswith(folder_rules.key(folder) + "/")]
    return inside or [_rule_file(vault, sources, text)]


def _rule_line(r):
    parts = [f"放 {r['put']}"] + ([f"檔名 {r['name']}"] if r["name"] else []) + (
        [f"範本 {r['template'].rpartition('/')[2]}"] if r["template"] else [])
    return f"{r['folder']}：" + "；".join(parts)


def _rule_read(vault, sources, args, as_json):
    from kb._lib import folder_rules
    rules = folder_rules.rules_of(vault)
    if args.rule_command == "show":
        known = [r["uri"] for r in rules.list]
        uri = _rule_folder(vault, sources, args.folder, known)
        r = rules.rule_for(uri)
        name = folder_rules.last_name(uri)
        line = f"{_rule_line(r)}（出處：{folder_rules.PAGE_POSIX}）" if r else f"「{name}」沒有定規矩" + ("（說過不用定）" if rules.skipped(uri) else "")
        print(json.dumps({"folder": folder_rules.text_of(uri), "rule": r, "skip": rules.skipped(uri), "page": folder_rules.PAGE_POSIX},
                         ensure_ascii=False) if as_json else line)
        return 0
    lost = folder_rules.lost(vault, sources, rules, inventory.load(vault)["entries"])
    if as_json:
        print(json.dumps({"rules": rules.list, "skip": rules.page.skip, "problems": rules.page.problems, "lost": lost}, ensure_ascii=False))
        return 0
    lines = [f"- {_rule_line(r)}" for r in rules.list]
    lines += [f"- 不用定：{folder_rules.text_of(u)}" for u in rules.page.skip]
    lines += [f"- 第 {p['line']} 行看不懂：{p['text']}" for p in rules.page.problems]
    lines += [f"- 找不到這個夾：{x['folder']}" + (f"（是不是 {x['maybe']}）" if x["maybe"] else "") for x in lost]
    print("\n".join(lines) if lines else "還沒有資料夾規矩")
    return 0


def _rule_bad(rows):
    from kb._lib import folder_rules
    out = {}
    for row in rows:
        fid, sep, why = row.replace("：", ":", 1).partition(":")
        if not sep or not why.strip():
            raise folder_rules.Refused("--bad 要寫成「<編號>：<原因>」")
        out[fid.strip()] = why.strip()
    return out


def _rule(vault, args, as_json):
    from kb._lib import folder_rules
    what = args.rule_command
    ni = config.not_ingest_machine(vault) if what in RULE_INGEST_ONLY else None
    if ni:
        return _reject(ni["say"])
    sources = sources_lib.load(vault)
    if what in ("list", "show"):
        return _rule_read(vault, sources, args, as_json)
    if what == "pick":
        folder_rules.pick(vault, args.line, args.side, turn.current(vault)["turn"])
        folder_rules.tidy(vault, turn.current(vault)["turn"])
        line = "選好了，另一邊的拿掉了"
        _rule_journal(vault, "資料夾規矩：兩台改得不一樣的那一條選好了", what)
        print(json.dumps({"message": line}, ensure_ascii=False) if as_json else line)
        return 0
    rules = folder_rules.rules_of(vault)
    known = [s["uri"] for s in rules.page.sections if s["uri"]] if what in ("remove", "except", "checked") else []
    uri = _rule_folder(vault, sources, args.folder, known)
    name = folder_rules.last_name(uri)
    if what == "seen":
        n = folder_rules.mark_seen(vault, uri)
        print(json.dumps({"folder": folder_rules.text_of(uri), "n": n}, ensure_ascii=False) if as_json else f"記下了：「{name}」看過了")
        return 0
    if what == "checked":
        bad = _rule_bad(args.bad)
        if not args.ok and not bad:
            return _reject("要回報哪幾份：--ok <編號>… 或 --bad \"<編號>：<原因>\"")
        turn_id = turn.current(vault)["turn"]
        got = folder_rules.checked(vault, uri, args.ok, bad, turn_id)
        if got["bad"]:
            _rule_journal(vault, f"「{name}」有 {got['bad']} 份看起來放錯，記進待處理", what, pending_only=True)
        tail = f"；{len(got['skipped'])} 份剛改過或搬走了，下次再對" if got["skipped"] else ""
        print(json.dumps(got, ensure_ascii=False) if as_json else f"對過 {got['checked']} 份，放錯 {got['bad']} 份{tail}")
        return 0
    template = args.template if what in ("set", "suggest") else None
    if template:
        template = _rule_file(vault, sources, template)
    turn_id = turn.current(vault)["turn"]
    extra = {}
    if what == "suggest":
        pid, created = folder_rules.suggest(vault, uri, args.put, args.because, turn_id, args.name, template)
        line = f"記進待處理：問要不要定「{name}」的規矩" if created else ("已經在待處理了" if pid else "這個夾問過了，使用者說不用")
        if created:
            _rule_journal(vault, line, what, pending_only=True)
        extra = {"id": pid, "created": created}
    elif what == "set":
        had = rules.page.at(uri) is not None
        wrote = folder_rules.set_rule(vault, uri, turn_id, args.put, args.name, template, args.source)
        line = f"{'改好' if had else '記下'}了「{name}」的規矩，放錯我會提醒你" if wrote else f"「{name}」的規矩本來就這樣"
        rules = folder_rules.rules_of(vault)
        extra = {"rule": rules.rule_for(uri)}
        if template and not folder_rules.key(template).startswith(folder_rules.key(uri) + "/"):
            used = [r["folder"] for r in rules.list if r["template"] and folder_rules.key(r["template"]) == folder_rules.key(template)
                    and folder_rules.key(r["uri"]) != folder_rules.key(uri)]
            if used or folder_rules.ask_to_move(vault, uri, template):
                extra["template_elsewhere"] = {"path": folder_rules.text_of(template), "used_by": used}
        elif extra["rule"] and not extra["rule"]["template"] and args.template is None:
            hint = folder_rules.known_template(vault, uri)
            if hint:
                extra["template_known"] = folder_rules.text_of(hint)  # 第七節已經有一份就在這個夾裡：拿來提議，不叫她再講一次
    elif what == "remove":
        n = folder_rules.count(vault, uri)
        wrote = folder_rules.remove_rule(vault, uri, turn_id)
        folder_rules.mark_seen(vault, uri, n)  # 她剛拿掉的，不要馬上又提議
        line = f"拿掉了「{name}」的規矩"
    elif what == "except":
        files = [u for f in args.files for u in _rule_kept(vault, sources, f, uri)]
        outside = [f for f in files if not folder_rules.key(f).startswith(folder_rules.key(uri) + "/")]
        if outside:
            return _reject(f"「{folder_rules.last_name(outside[0])}」不在「{name}」裡")
        wrote = folder_rules.add_except(vault, uri, files, turn_id, args.why)
        line = f"記下了：「{name}」裡這 {len(files)} 份留著，不再提醒" if wrote else "本來就記成留著了"
    else:
        wrote = folder_rules.skip(vault, uri, turn_id)
        line = f"記下了：「{name}」不用定規矩，不再問" if wrote else f"「{name}」本來就記成不用定"
    if what != "suggest":
        closed = folder_rules.tidy(vault, turn_id)
        if wrote:
            _rule_journal(vault, line, what, bool(closed))
    print(json.dumps(dict({"folder": folder_rules.text_of(uri), "message": line}, **extra), ensure_ascii=False) if as_json else line)
    if not as_json and extra.get("template_elsewhere"):
        print(f"- 範本在別的夾：{extra['template_elsewhere']['path']}")
    return 0


def _rule_journal(vault, note, command, with_pending=False, pending_only=False):
    from kb._lib import folder_rules, pending
    changed = [] if pending_only else [{"path": folder_rules.PAGE_POSIX, "action": "modify"}]
    if with_pending or pending_only:
        changed += [{"path": pending.PENDING_POSIX, "action": "modify"}, {"path": pending.MD_POSIX, "action": "modify"}]
    journal_cli.record_program_or_warn(vault, note, changed, f"folders rule {command}", journal_cli.in_conversation(vault))


def _run_rule(vault, args, as_json):
    from kb._lib import folder_rules
    try:
        return _rule(vault, args, as_json)
    except folder_rules.Refused as e:
        return _reject(str(e))
    except ValueError as e:  # 頁的編碼壞、清冊或待處理壞
        return _reject(RULE_BROKEN.format(why=e))
    except OSError:  # 鎖等不到（TimeoutError）、檔被別的程式鎖住、寫不了
        return _reject(RULE_BUSY)


def run(args):
    vault = _vault(args)
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    kio.LOCK_TIMEOUT = CLI_LOCK_TIMEOUT
    as_json = getattr(args, "json", False)
    if args.folders_command == "rule":
        return _run_rule(vault, args, as_json)
    if args.folders_command not in ("list", "find", "locate"):
        try:  # 清冊讀不到先擋，sources.json 一行都不改（I-046、清冊審閱裁定 4）
            inventory.load(vault)
        except ValueError as e:
            print(f"清冊讀不到：{e}")
            return 3
    try:
        if args.folders_command == "add":
            return _add(vault, args, as_json)
        if args.folders_command == "exclude":
            return _exclude(vault, args, as_json)
        if args.folders_command == "remove":
            return _remove(vault, args, as_json)
        if args.folders_command == "include":
            return _include(vault, args, as_json)
        if args.folders_command == "relocate":
            return _relocate(vault, args, as_json)
        if args.folders_command == "set":
            return _set(vault, args, as_json)
        if args.folders_command == "locate":
            return _locate(vault, args, as_json)
        if args.folders_command == "purge":
            return _purge(vault, args, as_json)
        if args.folders_command == "find":
            return _find(vault, args.name, as_json)
        return _list(vault, as_json)
    except _InventoryLagged as e:  # 清冊階段失敗、登記表也寫不回去（審閱裁定 36）
        print(f"來源已改、清冊沒跟上：{e}，請跑 kb inventory scan")
        return 3
    except _InventoryFailed as e:  # 清冊階段失敗、登記表已寫回原文
        if isinstance(e.cause, TimeoutError):
            print(f"等不到 {inventory.INVENTORY_POSIX} 的鎖（別的指令正在改它），沒有寫入；請稍後再試")
        else:
            print(f"沒有寫入：{e}")
        return 3
    except ValueError as e:  # L7、N6：sources.json 壞掉或格式不對
        print(f"{sources_lib.SOURCES_REL} 讀不了，請先修好它：{type(e).__name__}: {e}")
        return 3
    except TimeoutError:  # N6：FileLock 等不到
        print(f"等不到 {sources_lib.SOURCES_REL} 的鎖（別的指令正在改它），沒有寫入；請稍後再試")
        return 3
    except OSError as e:  # N6：備份或寫檔失敗
        print(f"沒有寫入：{type(e).__name__}: {e}")
        return 3
