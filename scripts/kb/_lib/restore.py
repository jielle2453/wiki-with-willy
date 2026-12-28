"""還原（備份還原與換電腦 要做的事 2，D-205、D-211）：AI 先演練（check，只讀）、客戶說好才動手（apply）。

check：比現在與那份，會不見的（現在有、那份沒有）與會回來的分開數：口述、裁示、日程、推算、實體、檔案卡、綜合卡
（內容不同也算會變回舊的）、AI 產出、工作日誌的回合；各舉最多 EXAMPLES_MAX 個白話標題（不印編號）。
擋：不是我們的備份、壞了、zip slip、備份版本比現在新、背景整理還在跑、這個資料夾不是空的也不是知識庫（apply 另擋鎖被占著）。
apply：先拍快照（現在是知識庫才拍，reason restore）→ 解到 .system/temp/restore-<時間>/ 並驗 → 現在的東西（除了保留的）移到
.system/temp/restore-old-<時間>/ → 解出來的移到位 → 成功後刪 restore-old；任何一步失敗全部移回去、什麼都沒動，那句帶第一個開著的檔名。
保留、不還原的（PRESERVED）：vault.json、env.json（現在有就留；空資料夾還原用備份的）、turns/、snapshots/、temp/、guard-status/、
ledger.tsv、hook-errors.log、鎖檔。知識庫根的 .git/、.claude/、.vscode/、.mcp.json、CLAUDE.local.md 與 .obsidian/plugins/
也留現在的、不用備份的（KEEP_CURRENT；做過手腳的備份能藏 git 設定、hooks、外掛，資安審查 #8）。
之後：跑 kb init 同一支補骨架與遷移、現在有而那份沒有的 hidden 排除寫回並重清、
清冊快速比一次回「還原後有 N 份要重新整理」、記一段工作日誌（程式段，對話裡叫的併進回合）。
check 用 tempfile 解需要的檔到系統暫存，不寫知識庫。
測試後修正（design/reports/備份還原與換電腦-測試.md）：重清 hidden 走跟 kb folders exclude --kind hidden 同一條路（T-1、T-4：對帳、拿卡、
重寫總目錄與綜合卡快取、purge），kind 不同（備份裡是 unused）也換成 hidden；purge 刪快照跳過這次的還原前快照（拍的時候現在的 hidden 都清完了才留，
使用者定）；換入任何例外（含中斷）都倒回，倒不回就留著 restore-old 並說放哪（T-3）；來源是快照時輪替不刪它、失敗就拿掉這次拍的快照、
動手前做空間檢查、OSError 依 errno 分三種白話（T-6、T-10）；成功句依有沒有還原前快照換說法（T-8）；別個知識庫的備份 check 回 other_vault（照樣放行）。比對用各自的 load（舊備份的 schema 照現有遷移讀）。
D-610：解壓、比對、換入的根路徑都加長路徑前綴（long_path，只在根加一次，往下的 rglob、mkdir 就進得去）。現在有、那份沒有的檔
（_gone_files）check 會說並記下（CHECKED_REL，只記雜湊），apply 發現有沒說過的就先拒絕；check 也走 apply 動手前的檢查（_preflight）。
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from kb._lib import backup, env, paths
from kb._lib import io as kio
from kb._lib import vault as vault_lib
from kb._lib.areas import HOLD_DIR, OLD_INBOX, OLD_OUTPUT
from kb._lib import machine

EXAMPLES_MAX = 3
SYSTEM = ".system"
RESERVED_TOP = {s.casefold() for s in (".system", ".claude", "系統", HOLD_DIR, OLD_INBOX, "檔案索引", OLD_OUTPUT)}  # 不分大小寫（spec 裁定 5）
# 保留、不還原的 .system 底下的項目（名字；鎖檔另判）
PRESERVED = {"vault.json", "env.json", "turns", "snapshots", "temp", "guard-status", "ledger.tsv", "hook-errors.log"}
# 現在有就留、空資料夾還原才用備份的
KEEP_IF_PRESENT = {"vault.json", "env.json"}
# 會被執行的設定：一律留現在的（沒有就沒有），備份裡的不解、不換進來（資安審查 #8，B-560）。比對不分大小寫、去掉結尾點與空白
KEEP_CURRENT = {".git", ".claude", ".vscode", ".mcp.json", "claude.local.md"}
KEEP_CURRENT_SUB = {".obsidian": {"plugins"}}
CLASSES = (("statements", "口述", "條"), ("rulings", "裁示", "條"), ("agenda", "日程", "條"),
           ("findings", "推算", "條"),
           ("entities", "實體", "個"), ("cards", "檔案卡", "張"), ("synthesis", "綜合卡", "張"),
           ("outputs", HOLD_DIR, "份"), ("journal_turns", "工作日誌", "個回合"))
BACK_THEN = "{n} 件會回到備份那天，之後新增、改過的會不見"
REVERTS = (("reports", "健檢報告", "{n} 份會不見，過去月份的不會再產生"), ("pending", "待處理", BACK_THEN), ("profile", "客戶設定檔", BACK_THEN),
           ("set_aside", "先放著的題", BACK_THEN), ("handedits", "你手改過、另外留的底", "{n} 份會不見"))  # 只講幾件，不逐件列（#118）
NOT_EMPTY = "這個資料夾不是空的，也不是知識庫；換一個空資料夾"
NOT_FOUND = "找不到這份：{}"
FILE_OPEN = backup.FILE_OPEN
AFTER_SENTENCE = "已還原到 {when} 的備份；說「剛剛的還原不要了」可以回到還原前。還原後有 {n} 份要重新整理。"


def _rename(src, dst):
    """所有搬動都經這裡（測試換替身）。"""
    os.rename(paths.long_path(src), paths.long_path(dst))


# ---------- 目標與來源 ----------

def target_of(cwd):
    """(知識庫或 None, 目標資料夾)：cwd 在知識庫裡就是那個知識庫，否則 cwd 本身。"""
    from kb._lib import vault_find
    found = vault_find.find_vault(str(cwd))
    if found is not None:
        v = Path(os.path.realpath(str(found)))
        return v, v
    return None, Path(os.path.realpath(str(cwd)))


def find_source(source, vault, cwd):
    """zip 路徑（相對 cwd 也行）、知識庫快照名、或備份夾裡的檔名 → 路徑；找不到丟 Refused。"""
    p = Path(source)
    if not p.is_absolute():
        p = Path(cwd) / p
    if p.is_file():
        return p
    if vault is not None:
        for s in backup.snapshots(vault):
            if s.name == source:
                return s
        d = env.backup_dir(vault)
        if d and (Path(d) / source).is_file():
            return Path(d) / source
    raise backup.Refused(NOT_FOUND.format(source))


def latest_snapshot(vault):
    """最新的快照（「剛剛的還原不要了」用）；沒有回 None。"""
    got = backup.snapshots(vault)
    return got[0] if got else None


def _guard_target(vault, target):
    """不是知識庫、也不是空資料夾就丟 Refused。"""
    from kb._lib import build
    if vault is None and build.not_empty(target):
        raise backup.Refused(NOT_EMPTY)


# ---------- 比對 ----------

def _seg(name):
    return name.rstrip(". ").casefold()


def kept_current(parts):
    """相對知識庫根的路徑段是不是 KEEP_CURRENT 那幾樣（或底下的）。"""
    if not parts:
        return False
    first = _seg(parts[0])
    return first in KEEP_CURRENT or (len(parts) > 1 and _seg(parts[1]) in KEEP_CURRENT_SUB.get(first, ()))


def _extract(zip_path, dest):
    """只解比對要用的小檔（.md、.json、.jsonl，不含回合備份與 KEEP_CURRENT）到 dest；回 zip 的檔名清單（這台的寫法）。"""
    with zipfile.ZipFile(str(zip_path)) as z:
        names = ["/".join(backup.local_parts(n)) + ("/" if n.endswith("/") else "") for n in z.namelist()]
        for info in z.infolist():
            n = info.filename
            if info.is_dir() or n.startswith(".system/versions/") or not n.lower().endswith((".md", ".json", ".jsonl")):
                continue
            if kept_current(backup.local_parts(n)):
                continue
            target = backup.member_target(dest, n)  # check 也會寫檔：先驗名字與位置（資安審查 #1）
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return names


def _safe(fn, *a):
    try:
        return fn(*a)
    except (ValueError, OSError):
        return None


def _labels(root, names):
    """root（知識庫或解出來的資料夾）的比對材料：{類別: {鍵: 標題}}；synthesis 的值是 (標題, sha256)。
    names 是這一邊的檔名清單（AI 產出用，不必解檔）。"""
    from kb._lib import agenda, cards, entities, findings, rulings, statements
    out = {k: {} for k, *_ in CLASSES}
    root = Path(root)
    data = _safe(statements.load, root)
    out["statements"] = {s["id"]: str(s.get("text", "")) for s in (data or {}).get("statements", [])
                         if s.get("status") == "active" and s.get("id")}
    data = _safe(rulings.load, root)
    out["rulings"] = {r["id"]: str(r.get("text", "")) for r in (data or {}).get("rulings", [])
                      if r.get("id") and rulings.is_active(r)}
    data = _safe(agenda.load, root)
    out["agenda"] = {i["id"]: str(i.get("text", "")) for i in (data or {}).get("items", [])
                     if i.get("status") == "open" and i.get("id")}
    data = _safe(findings.load, root)
    out["findings"] = {c["id"]: str(c.get("text", "")) for c in (data or {}).get("findings", [])
                       if c.get("status") == "active" and c.get("id")}
    data = _safe(entities.load, root)
    out["entities"] = {e["id"]: str(e.get("name", "")) for e in (data or {}).get("entities", [])
                       if e.get("status") == "active" and e.get("id")}
    index = root / "檔案索引"
    if index.is_dir():
        for p in index.rglob("*.md"):
            front = _safe(lambda q=p: cards.parse_front(q.read_text(encoding="utf-8")))
            cid = str((front or {}).get("編號", ""))
            if cid.startswith("f-"):
                out["cards"][cid] = str(front.get("標題") or p.stem)
    for top in sorted(root.iterdir()) if root.is_dir() else []:
        if not top.is_dir() or top.name.casefold() in RESERVED_TOP or top.name.startswith("."):
            continue
        for sub in top.iterdir():
            card = sub / f"{sub.name}.md"
            if sub.is_dir() and card.is_file():
                digest = _safe(lambda q=card: __import__("hashlib").sha256(q.read_bytes()).hexdigest())
                out["synthesis"][f"{top.name}/{sub.name}"] = (sub.name, digest)
    out["outputs"] = {n: Path(n).name for n in names if n.startswith((HOLD_DIR + "/", OLD_OUTPUT + "/")) and not n.endswith("/")}
    out["journal_turns"] = {t: t for t in _journal_turns(root)}
    return out


def _local(root, name):
    """root 裡這台的本機檔（.system/機器/<這台>/name）；0.62 以前的備份在 .system/name（#110）。"""
    old = Path(root) / SYSTEM / name
    return old if old.exists() else machine.machine_dir(root, name)


def _journal_turns(root):
    got = set()
    folder = _local(root, "journal")
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    got.add(str(row.get("turn") or line))
        except (OSError, ValueError):
            continue
    return got


def _vault_names(vault):
    """知識庫現在的檔名清單（zip 內路徑的寫法），只為了數 AI 產出。"""
    root = Path(vault) / HOLD_DIR
    if not root.is_dir():
        return []
    return [p.relative_to(vault).as_posix() for p in root.rglob("*") if p.is_file()]


def _hidden_keys(root):
    """sources.json 裡 hidden 排除的 (別名, spec)。讀不到當沒有。"""
    try:
        data = json.loads(_local(root, "sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {(s.get("alias"), ex.get("spec")) for s in data.get("sources", []) if isinstance(s, dict)
            for ex in s.get("excludes") or [] if isinstance(ex, dict) and ex.get("kind") == "hidden"}


def _build_step(root):
    try:
        data = json.loads((Path(root) / SYSTEM / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    step = data.get("step") if isinstance(data, dict) else None
    return step if step and step != "done" else None


def _skeleton_rels():
    """骨架檔（plugin 的 skeleton/ 底下 kb init 會放進知識庫的，跳過 .gitkeep）的相對路徑。"""
    base = paths.plugin_root() / "skeleton"
    if not base.is_dir():
        return []
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file() and p.name != ".gitkeep")


def _skeleton_diff(target, extracted):
    """知識庫的骨架檔（CLAUDE.md 這類她可能改過的）跟那份不一樣的：還原後會變回那份的樣子（桌面版確認 B-5：退回舊版沒講）。"""
    out = []
    for rel in _skeleton_rels():
        if kept_current(rel.split("/")):  # 還原不換這些（.claude/settings.json）：不會變回那份
            continue
        a, b = Path(target) / rel, Path(extracted) / rel
        mine = _safe(lambda p=a: p.read_bytes() if p.is_file() else None)
        theirs = _safe(lambda p=b: p.read_bytes() if p.is_file() else None)
        if mine != theirs:
            out.append(rel)
    return out


GONE = "有 {n} 份現在有、這份備份裡沒有，還原後不會在（{names}）"
MISSED = "這份做的時候有 {n} 份沒備到"
LINKS_AWAY = "有 {n} 個連結的位置在這份備份裡是別的東西，還原後改放「暫存區」的「還原前的連結」夾（{names}）；連到的內容不會動"
LINKS_PUT = "有 {n} 個連結的位置換成備份裡的東西了，連結改放在 {where}（{names}）；連到的內容沒有動"
LINKED_DIR = "「{name}」是連結，還原會動到它連到的地方；先請服務人員換成真的資料夾再還原，什麼都沒動"
NOT_TOLD = "{what}。要先跟你講過、你說好才還原；什麼都沒動"
GONE_KEPT = "有 {n} 份這份備份裡沒有，現在不在了（{names}）；還原前（{when}）另外留了一份，要拿回來再跟我說"
GONE_LOST = "有 {n} 份這份備份裡沒有，現在不在了（{names}）；還原前留的那份也清掉了，拿不回來"
BAD_NAME = "這份備份裡有這台電腦放不下的檔名（{name}），還原不了；請找服務人員"
CHECKED_REL = ".system/temp/restore-check.json"  # 上次演練說過會少哪幾份（只記雜湊：檔名不留在暫存）
RENDERED = {"系統/待處理.md", "系統/日程.md", "系統/裁示.md", "系統/客戶設定檔.md", "系統/自動整理.md", "總目錄.md"}  # 程式會重產的頁；系統/ 底下其他的當她自己的
RENDERED_DIRS = ("系統/健檢報告/", "系統/工作日誌/")


def _same(rel):
    """比對用的鍵：各台的夾換回舊寫法、收件匣與 AI 產出算暫存區（0.62、0.33 以前的排法）、不分大小寫。"""
    segs = machine.logical(rel).split("/")
    k = 1 if segs[0] == "檔案索引" and len(segs) > 1 else 0
    if segs[k] in (OLD_INBOX, OLD_OUTPUT):
        segs[k] = HOLD_DIR
    return "/".join(segs).casefold()


def _gone_files(vault, files, names):
    """現在有（files 是 backup.collect 的）、那份備份裡沒有（names）、還原後不會在的檔。還原不動的、程式自己的
    （.system/ 每句話都會多出回合備份與日誌，算進來每次都對不上）、渲染頁、會自動補的骨架檔不算。"""
    from kb._lib import obsidian, profile
    theirs = {_same(n) for n in names} | {_same(n) for n in _skeleton_rels()}
    me = machine.folder(vault)
    tops = {rel.split("/")[0] for _p, rel in files}
    out = []
    for _path, rel in files:
        segs = rel.split("/")
        numbered = profile._DEFAULT_DIR.match(segs[0])
        if numbered and numbered.group(2) not in tops and _same("/".join([numbered.group(2)] + segs[1:])) in theirs:
            continue  # 升級把「案子」改成「01 案子」：同一份檔，只是夾換了名字
        if segs[0] == SYSTEM or segs[-1] == ".gitkeep" or kept_current(segs) or rel in ("總目錄.md", obsidian.COMMUNITY_REL):
            continue
        page = machine.logical(rel)
        if page in RENDERED or page.startswith(RENDERED_DIRS) or segs[0] == machine.PAGES and len(segs) > 2 \
                and segs[1] != me and machine.is_folder_name(vault, segs[1]):  # 別台的夾還原不動
            continue
        if _same(rel) not in theirs:
            out.append(rel)
    return sorted(out)


def _state_rows(root):
    """待處理、客戶設定檔、先放著的題，每件一串內容（比新增與改過的）。讀不到的當沒有。"""
    from kb._lib import pending, plan, profile

    def rows(pairs):
        return {json.dumps(p, ensure_ascii=False, sort_keys=True) for p in pairs}
    prof = {k: v for k, v in (_safe(profile.load, root) or {}).items() if k not in ("schema_version", "applied", "md_sha256")}
    return {"pending": rows((_safe(pending.load, root) or {}).get("items", [])),
            "profile": rows((k, x) for k, v in prof.items() for x in (v if isinstance(v, list) else [v])),
            "set_aside": rows(plan.set_aside_keys(root).items())}


def _gone_pages(vault, files, names):
    """這台的健檢報告、手改留底裡，那份備份沒有的各幾份（_gone_files 不逐份列這兩種）。"""
    theirs, me = {_same(n) for n in names}, machine.folder(vault)
    out = {"reports": 0, "handedits": 0}
    for _path, rel in files:
        segs, page = rel.split("/"), machine.logical(rel)
        key = "reports" if page.startswith("系統/健檢報告/") else "handedits" if page.startswith(".system/handedits/") else None
        if key and (page == rel or me in segs[1:3]) and _same(rel) not in theirs:  # 別台的夾還原不動
            out[key] += 1
    return out


def _link_home(rel, has_top):
    """連結還原後該在的相對路徑：升級把「案子」改成「01 案子」而備份裡是「案子」時，跟著回「案子」。"""
    from kb._lib import profile
    top, sep, rest = rel.partition("/")
    numbered = profile._DEFAULT_DIR.match(top)
    return numbered.group(2) + sep + rest if numbered and not has_top(top) and has_top(numbered.group(2)) else rel


def _links_away(vault, zip_path, links):
    """現在的連結裡，原來的位置在那份備份是別的東西、還原後放不回去的。"""
    files, dirs = set(), set()
    with zipfile.ZipFile(str(zip_path)) as z:
        for n in z.namelist():
            segs = _same("/".join(backup.local_parts(n))).split("/")
            dirs.update("/".join(segs[:i]) for i in range(1, len(segs)))
            (dirs if n.endswith("/") else files).add("/".join(segs))
    moved = {parts for _src, parts in _top_moves(vault, True, machine.folder(vault))}  # 還原不動的位置（別台的夾、PRESERVED）不算
    out = []
    for rel in links:
        parts = tuple(rel.split("/"))
        if not any(parts[:i] in moved for i in range(1, len(parts) + 1)):
            continue
        segs = _same(_link_home(rel, lambda top: top.casefold() in dirs)).split("/")
        if "/".join(segs) in files | dirs or any("/".join(segs[:i]) in files for i in range(1, len(segs))):
            out.append(rel)
    return sorted(out)


def _digests(rels):
    return {hashlib.sha256(r.encode("utf-8", "surrogatepass")).hexdigest() for r in rels}


def _zip_key(zip_path):
    st = os.stat(zip_path)
    return [paths.normalize(str(zip_path), None), st.st_size, st.st_mtime_ns]


def _told(vault, zip_path):
    """上次演練這份 zip 時說過會少的：(檔與連結的雜湊, 各類會不見幾件)；沒演練過這份回 None。"""
    try:
        data = json.loads(machine.at(vault, CHECKED_REL).read_text(encoding="utf-8"))
        return (set(data["gone"]), dict(data["lose"])) if data["zip"] == _zip_key(zip_path) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _heard(vault, zip_path, rels):
    told = _told(vault, zip_path)
    return told is not None and _digests(rels) <= told[0]


def heard(vault, source, got):
    """got（check 剛算的）裡會少的，上次給人看的演練都說過了。退回舊版動手前用（#118）。
    工作日誌不比：每說一句話就多一個回合，比了永遠退不成。"""
    zip_path = find_source(source, vault, vault)
    # shortcut: 口述、日程這類只比件數，看過之後刪一條又加一條認不出來；要逐條認時改成 _compare 回編號、記雜湊
    return _heard(vault, zip_path, got["gone"] + got["links_away"]) and all(
        n <= _told(vault, zip_path)[1].get(k, 0) for k, n in got["lose"].items() if k != "journal_turns")


def _remember(vault, zip_path, gone, lose):
    try:
        machine.at(vault, CHECKED_REL).parent.mkdir(parents=True, exist_ok=True)
        kio.write_json_atomic(machine.at(vault, CHECKED_REL), {"zip": _zip_key(zip_path), "gone": sorted(_digests(gone)), "lose": lose})
    except OSError as e:
        raise backup.Refused(GENERIC_FAILED.format(why=backup.why_text(e))) from None


def _member_names(zip_path):
    with zipfile.ZipFile(str(zip_path)) as z:
        return ["/".join(backup.local_parts(n)) for n in z.namelist() if not n.endswith("/")]


def _preflight(vault, target, zip_path, meta):
    """check 與 apply 動手前同一套檢查，不過丟 Refused。回 (collect 的檔, 會少的檔, 放不回原位的連結, 要幾 MB, 剩幾 MB)。"""
    _guard_target(vault, target)
    if vault is not None:  # 這幾個夾是逐項搬的：是連結就會搬到、刪到庫外的東西
        for p in (target / SYSTEM, target / SYSTEM / machine.MACHINES, machine.machine_dir(vault), target / machine.PAGES):
            if backup._is_link(p):
                raise backup.Refused(LINKED_DIR.format(name=p.name))
    if vault is not None and backup.batch_running(vault):
        raise backup.Refused(backup.BATCH_RUNNING.format(what="還原"))
    names = _member_names(zip_path)
    if meta.get("files") is not None and len(names) - 1 != meta["files"]:  # 扣掉 meta
        raise backup.Refused(backup.BROKEN.format(why="裡面的檔數對不上"))
    bad = next((s for n in names for s in n.split("/") if len(s) > 255 or os.name == "nt" and _BAD_CHARS.search(s)), None)
    if bad:
        raise backup.Refused(BAD_NAME.format(name=bad[:60]))
    missed, links = [], []
    files, _empty, total = backup.collect(vault, missed, links) if vault is not None else ([], [], 0)
    if missed:
        raise backup.Incomplete(missed, backup.STATE_TEXT["restore"])
    need = int(meta.get("bytes") or 0) + total  # 解出來的未壓縮大小，加上現在知識庫的大小（拍快照）
    free = backup._free_bytes(target)
    need_mb, free_mb = backup._mb_up(need), free // (1024 * 1024)
    if need > free:
        raise backup.Refused(backup.NO_SPACE.format(need=need_mb, free=free_mb))
    if vault is None:
        return files, [], [], need_mb, free_mb
    return files, _gone_files(vault, files, names), _links_away(vault, zip_path, links), need_mb, free_mb


_BAD_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')


def _compare(vault, target, zip_path):
    tmp = Path(paths.long_path(tempfile.mkdtemp(prefix="wwb-check-")))
    target = Path(paths.long_path(target))
    try:
        names = _extract(zip_path, tmp)
        theirs = _labels(tmp, names)
        ours = _labels(target, _vault_names(target)) if vault is not None else {k: {} for k, *_ in CLASSES}
        hidden_theirs = _hidden_keys(tmp)
        hidden_now = _hidden_keys(target) if vault is not None else set()
        build_step = _build_step(tmp)
        skeleton = _skeleton_diff(target, tmp) if vault is not None else []
        reverts = {}
        if vault is not None:
            now, then = _state_rows(target), _state_rows(tmp)
            reverts = {k: len(now[k] - then[k]) for k in now}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    lose, back, examples, examples_back = {}, {}, {}, {}
    for key, _word, _unit in CLASSES:
        mine, other = ours[key], theirs[key]
        if key == "synthesis":
            gone = [k for k in mine if k not in other or mine[k][1] != other[k][1]]
            lose[key] = len(gone)
            back_keys = [k for k in other if k not in mine]
            if gone:
                examples[key] = [mine[k][0] for k in sorted(gone)[:EXAMPLES_MAX]]
            if back_keys:
                examples_back[key] = [other[k][0] for k in sorted(back_keys)[:EXAMPLES_MAX]]
            back[key] = len(back_keys)
            continue
        gone = [k for k in mine if k not in other]
        came = [k for k in other if k not in mine]
        lose[key] = len(gone)
        if key != "journal_turns":
            back[key] = len(came)
        if gone and key != "journal_turns":
            examples[key] = [mine[k] for k in sorted(gone)[:EXAMPLES_MAX]]
        if came and key != "journal_turns":
            examples_back[key] = [other[k] for k in sorted(came)[:EXAMPLES_MAX]]
    reapply = sorted(f"{a}/{s}" for a, s in hidden_now - hidden_theirs)
    return lose, back, examples, examples_back, reapply, build_step, skeleton, reverts


def check(cwd, source, remember=True):
    """演練：回 {"created","machine","kind","lose","back","examples","examples_back","hidden_reapply","build_step",
    "skeleton_changed","reverts","other_vault","gone","links_away","complete","missed","links","refuse"}。reverts 是 REVERTS 各類幾件；gone 是現在有、那份沒有的檔；complete 是那份的 meta 記的（舊版做的沒有，None）。
    links_away 是放不回原位的連結，links 是那份略過幾個連結。
    不動知識庫的內容，只在這台的暫存記下說過會少哪幾份；結果不是給人看的（退回舊版內部那次）帶 remember=False，不記。擋的原因放 refuse（其他欄位盡量算、算不出來給空的）。"""
    vault, target = target_of(cwd)
    got = {"created": None, "machine": None, "kind": None, "lose": {}, "back": {}, "examples": {}, "examples_back": {},
           "hidden_reapply": [], "build_step": None, "skeleton_changed": [], "reverts": {},
           "other_vault": False, "gone": [], "links_away": [], "complete": None, "missed": 0, "links": 0, "refuse": None}
    try:
        zip_path = find_source(source, vault, cwd)
        meta = backup.verify(zip_path)
        got.update(created=meta.get("created"), machine=meta.get("machine"), kind=meta.get("kind"),
                   other_vault=_other_vault(vault, meta), complete=meta.get("complete"), missed=meta.get("missed") or 0,
                   links=len(meta.get("links") or []))
        files, gone, away, _need, _free = _preflight(vault, target, zip_path, meta)
        closed = backup.unreadable(files)
        if closed:
            raise backup.Incomplete(closed, backup.STATE_TEXT["restore"])
        lose, back, ex, exb, reapply, step, skeleton, reverts = _compare(vault, target, zip_path)
        if vault is not None:
            reverts.update(_gone_pages(vault, files, _member_names(zip_path)))
        got.update(lose=lose, back=back, examples=ex, examples_back=exb, hidden_reapply=reapply, build_step=step,
                   skeleton_changed=skeleton, reverts=reverts, gone=gone, links_away=away)
        if vault is not None and remember:
            _remember(vault, zip_path, gone + away, lose)
    except backup.Refused as e:
        got["refuse"] = str(e)
    return got


def _other_vault(vault, meta):
    """這份備份的 vault_id 跟現在的知識庫不同（別個知識庫的備份）；現在沒有知識庫或任何一邊沒有編號都算不是。"""
    if vault is None or not meta.get("vault_id"):
        return False
    try:
        mine = vault_lib.vault_id(vault)
    except (ValueError, OSError):
        return False
    return bool(mine) and mine != meta["vault_id"]


def when_text(created):
    """meta 的 created → 「10-15 14:05」。"""
    try:
        return datetime.strptime(str(created), "%Y-%m-%dT%H:%M:%S").strftime("%m-%d %H:%M")
    except ValueError:
        return str(created)


def lines(result):
    """check 結果的人讀版（不印編號）：第一行「會回到 … 的樣子」，每類一行，最後「你原本的資料夾不會動」。"""
    if result.get("refuse"):
        return [result["refuse"]]
    out = [f"會回到 {when_text(result['created'])} 的樣子"]
    if result.get("other_vault"):
        out.append("這份是另一個知識庫的備份，不是這個知識庫自己的")
    if result.get("machine"):
        out.append(f"這份是 {result['machine']} 做的{'快照' if result.get('kind') == 'snapshot' else '備份'}")
    if result.get("complete") is None:
        out.append("這份是舊版做的，不確定當時有沒有檔沒備到")
    elif result.get("missed"):
        out.append(MISSED.format(n=result["missed"]))
    if result.get("links"):
        out.append(f"這份做的時候有 {result['links']} 個連結沒備到")
    if result.get("gone"):
        out.append(GONE.format(n=len(result["gone"]), names=backup.names_text(result["gone"])))
    if result.get("links_away"):
        out.append(LINKS_AWAY.format(n=len(result["links_away"]), names=backup.names_text(result["links_away"])))
    for key, word, unit in CLASSES:
        n_lose, n_back = result["lose"].get(key, 0), result["back"].get(key, 0)
        parts = []
        if n_lose:
            ex = result["examples"].get(key)
            parts.append(f"會不見 {n_lose} {unit}" + (f"（{'、'.join('「' + e + '」' for e in ex)}）" if ex else ""))
        if n_back:
            ex = result["examples_back"].get(key)
            parts.append(f"會回來 {n_back} {unit}" + (f"（{'、'.join('「' + e + '」' for e in ex)}）" if ex else ""))
        if parts:
            out.append(f"{word}：" + "；".join(parts))
    reverts = result.get("reverts") or {}
    out += [f"{word}：{text.format(n=reverts[key])}" for key, word, text in REVERTS if reverts.get(key)]
    if result.get("skeleton_changed"):
        out.append("這幾個知識庫自己的設定檔會變回那份的樣子（之後改的會不見）：" + "、".join(result["skeleton_changed"]))
    if not any(result["lose"].values()) and not any(result["back"].values()) and not result.get("skeleton_changed") \
            and not result.get("gone") and not result.get("links_away") and not any(reverts.values()):
        out.append("跟現在幾乎一樣，沒有會不見或回來的")
    for name in result.get("hidden_reapply") or []:
        out.append(f"你設成不想讓 AI 看到的「{name}」會留著，還原後再清一次")
    if result.get("build_step"):
        out.append(f"建置會回到做到一半的「{result['build_step']}」那一步，下次打 build 從那裡接著做")
    out.append("你原本的資料夾不會動")
    return out


# ---------- 動手 ----------

# 「沒做完」的句子統一寫成「沒做完：<哪一步>（原因），<怎麼補>」（第三輪 N-7）
UNDO_FAILED = "還原沒做完：有東西沒能移回去（{why}），還原前的東西放在 {where}，先別刪那個夾、請服務人員看一下"
GENERIC_FAILED = "還原沒有做成：{why}；什麼都沒動"
SNAPSHOT_LINE = "已還原到 {when} 的備份；說「剛剛的還原不要了」可以回到還原前。還原後有 {n} 份要重新整理。"
NO_SNAPSHOT_LINE = "已還原到 {when} 的備份；這次沒有還原前的快照，回不到還原前。還原後有 {n} 份要重新整理。"


class _Incomplete(backup.Refused):
    """換入失敗、而且倒不回：restore-old 不能刪（還原前的東西還在裡面）。"""


def oserror_sentence(e, need_mb=None, free_mb=None, source=None, source_path=None):
    """OSError 依 errno 分：檔案開著（帶檔名）、空間不夠、找不到那份（只有真的是來源找不到，N-4）；其他說沒有做成（T-6）。"""
    return (backup.oserror_sentence(e, need_mb, free_mb, source, source_path)
            or GENERIC_FAILED.format(why=backup.why_text(e)))


def _is_lock(name):
    return name.endswith(".lock")


def _keep_now(name, vault_exists, in_system):
    """in_system 的 name 是不是這次不動（保留）。vault.json、env.json 現在有才留。"""
    if _is_lock(name):
        return True
    if name in KEEP_IF_PRESENT:
        return vault_exists
    return name in PRESERVED


def _unpack(zip_path, dest, meta):
    """全部解到 dest 並驗（數量與大小）；KEEP_CURRENT 的不解（只算檔數）。失敗丟 Refused。"""
    skipped = 0
    with zipfile.ZipFile(str(zip_path)) as z:
        infos = z.infolist()
        targets = [backup.member_target(dest, info.filename) for info in infos]  # 全部驗過才開始寫（資安審查 #1）
        for info, target in zip(infos, targets):
            n = info.filename
            if kept_current(backup.local_parts(n)):
                skipped += 0 if info.is_dir() else 1
                continue
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            if os.path.getsize(target) != info.file_size:
                raise backup.Refused(GENERIC_FAILED.format(why=f"{Path(n).name} 解出來的大小不對"))
    got = sum(1 for p in Path(dest).rglob("*") if p.is_file()) - 1 + skipped  # 扣掉 meta、加回沒解的
    if got != sum(1 for i in infos if not i.is_dir()) - 1:  # zip 自己的份數 _preflight 對過了：這裡對不上是我們沒解好
        raise backup.Refused(GENERIC_FAILED.format(why="解出來的檔數對不上"))


def _top_moves(root, vault_exists, folder=None):
    """root 底下要處理的項目：[(來源, 相對路徑 parts)]。.system 底下逐項看保留；KEEP_CURRENT 的兩邊都不動
    （看硬碟上真的名字，不只看 zip 成員名）；.obsidian 底下逐項、plugins 不動；其他頂層整個。
    每台一個夾（#110）：.system/機器/<這台 folder>/ 底下照 .system 的保留規則逐項；別台的夾、系統/ 底下別台的夾兩邊都不動。"""
    items = []
    for entry in sorted(Path(root).iterdir()):
        if entry.name == SYSTEM:
            for sub in sorted(entry.iterdir()):
                if sub.name == machine.MACHINES:
                    mine = sub / folder if folder else None
                    if mine is not None and mine.is_dir():
                        items += [(x, (SYSTEM, machine.MACHINES, folder, x.name)) for x in sorted(mine.iterdir())
                                  if not _keep_now(x.name, vault_exists, True)]
                elif not _keep_now(sub.name, vault_exists, True):
                    items.append((sub, (SYSTEM, sub.name)))
        elif entry.name == machine.PAGES and entry.is_dir() and folder:
            items += [(x, (entry.name, x.name)) for x in sorted(entry.iterdir())
                      if x.name == folder or not (x.is_dir() and machine._FOLDER.search(x.name))]
        elif kept_current((entry.name,)):
            continue
        elif _seg(entry.name) in KEEP_CURRENT_SUB and entry.is_dir() and not backup._is_link(entry):
            items += [(sub, (entry.name, sub.name)) for sub in sorted(entry.iterdir())
                      if not kept_current((entry.name, sub.name))]
        else:
            items.append((entry, (entry.name,)))
    return items



def _move_all(pairs, done):
    """依序搬 (src, dst)，每搬一個記進 done；碰到錯誤原樣丟。"""
    for src, dst in pairs:
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        _rename(src, dst)
        done.append((src, dst))


def _undo(done):
    """倒著搬回去；回倒不回的那幾筆（空的就是全回去了）。"""
    bad = []
    for src, dst in reversed(done):
        try:
            _rename(dst, src)
        except OSError:
            bad.append((src, dst))
    return bad


def _new_layout(extracted, target, vault_exists):
    """解出來的是 0.62 以前的排法（.system/<本機檔>、系統/<頁>）：照升級的搬法搬進這台的夾（#110 裁定 4）。回這台的夾名；
    解出來那份的夾名跟知識庫現在的不同（別的知識庫的備份）就改成現在的名字。"""
    from kb._lib import migrate
    folder = machine.folder(target) if vault_exists else machine.folder(extracted)
    if migrate.needs_relocate(extracted):
        migrate.relocate_machine(extracted)
    got = machine.folder(extracted)
    if got != folder:
        for base in (Path(extracted) / machine.ROOT_POSIX, Path(extracted) / machine.PAGES):
            if (base / got).is_dir() and not (base / folder).exists():
                _rename(base / got, base / folder)
    return folder


def _taken(root, dst):
    """dst 放不進去：那裡已經有東西，或上層有一段是檔。"""
    return os.path.lexists(dst) or any(os.path.lexists(p) and not os.path.isdir(p) for p in dst.parents if p != root and root in p.parents)


def _return_links(target, old_dir, links, hold, done, made):
    """備份裡沒有的連結從 old_dir 搬回來（old_dir 做完就刪）：原位空著就回原位，被占了放 hold。只搬連結本身，不進去。
    回放到 hold 的；done、made 記搬了哪些、建了哪些夾，倒回用。"""
    root, away = Path(paths.long_path(target)), []
    found = [(Path(paths.long_path(old_dir)) / rel, rel, root / _link_home(rel, lambda top: (root / top).is_dir())) for rel in links]
    found = [(src, rel, home) for src, rel, home in found if os.path.lexists(src)]
    for src, rel, home in sorted(found, key=lambda x: not _taken(root, x[2])):  # 被占的先放：連結「暫存區」回了原位就不能往裡放
        dst = home
        if _taken(root, home):
            dst = root / hold / rel
            away.append(rel)
        made[:0] = [p for p in dst.parents if root in p.parents and not p.exists()]  # 先記再建：建到一半失敗也要收得掉
        dst.parent.mkdir(parents=True, exist_ok=True)
        _move_all([(src, dst)], done)
    return away


def _swap_in(target, extracted, old_dir, vault_exists, need_mb=None, free_mb=None, links=(), hold=None):
    """把現在的移到 old_dir、解出來的移到位、連結搬回來（回放到 hold 的那幾個）；任何例外（含中斷）都全部移回。
    倒不回丟 _Incomplete（說還原前的東西放在哪，restore-old 不刪）；倒得回的 OSError 依 errno 說、其他 Exception 說沒有做成，
    KeyboardInterrupt 這類倒回後照原樣往外丟。"""
    moved_old, placed, linked, made = [], [], [], []
    folder = _new_layout(extracted, target, vault_exists)
    try:
        _move_all([(src, Path(old_dir).joinpath(*parts)) for src, parts in _top_moves(target, vault_exists, folder)
                   if parts != (SYSTEM, "temp")], moved_old)
        _move_all([(src, Path(target).joinpath(*parts)) for src, parts in _top_moves(extracted, vault_exists, folder)],
                  placed)
        return _return_links(target, old_dir, links, hold, linked, made)
    except BaseException as e:  # noqa: BLE001  中斷也要倒回，不然還原前的資料會留在 restore-old 裡被刪掉
        bad = _undo(linked)
        for d in made:  # 為了放連結才建的空夾先拿掉，不然原本的夾搬不回來
            with contextlib.suppress(OSError):
                d.rmdir()
        bad += _undo(placed) + _undo(moved_old)
        if bad:
            where = Path(paths.long_path(old_dir)).relative_to(paths.long_path(target)).as_posix()
            raise _Incomplete(UNDO_FAILED.format(where=where, why=backup.why_text(e))) from e
        if isinstance(e, OSError):
            raise backup.Refused(oserror_sentence(e, need_mb, free_mb)) from None
        if isinstance(e, Exception):
            raise backup.Refused(GENERIC_FAILED.format(why=backup.why_text(e))) from None
        raise


def _hidden_rows(vault):
    """現在 sources.json 的 hidden 排除原列：[(別名, spec, 列)]。"""
    try:
        data = json.loads(_local(vault, "sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [(s.get("alias"), ex.get("spec"), dict(ex)) for s in data.get("sources", []) if isinstance(s, dict)
            for ex in s.get("excludes") or [] if isinstance(ex, dict) and ex.get("kind") == "hidden"]


def _hidden_all_clean(rows):
    """現在的 hidden 排除都清完了（purge 是日期、不是 pending）：這時拍的還原前快照裡沒有那夾的東西，purge 可以留著它。"""
    from kb._lib import sources as sources_lib
    return all(row.get("purge") != sources_lib.PURGE_PENDING for _a, _s, row in rows)


def _reapply_hidden(vault, hidden_now, keep_snapshots=()):
    """現在是 hidden、還原後的 sources.json 沒有或不是 hidden 的排除，走跟 kb folders exclude --kind hidden 同一條路
    （寫排除列、清冊對帳標 excluded、拿掉那些卡、重寫總目錄與綜合卡快取、purge），清完要真的找不到才標完成（T-1、T-4）。
    一條一條做。回 (重清的「別名/spec」, 沒清完的說明清單)；失敗整段倒回那一條、說明留給客戶。"""
    from kb import folders
    from kb._lib import cards, inventory, purge, turn
    from kb._lib import sources as sources_lib
    done, left = [], []
    sources_path = machine.at(vault, sources_lib.SOURCES_REL)
    for alias, spec, row in hidden_now:
        name = f"{alias}/{spec}"
        try:
            with kio.FileLock(sources_path):
                raw = sources_lib.load_raw(vault)
                entry = next((s for s in raw["sources"] if s.get("alias") == alias), None)
                if entry is None:
                    continue  # 那個來源不在還原後的登記表裡，沒有東西要清
                rows = entry.setdefault("excludes", [])
                cur = next((ex for ex in rows if ex.get("spec") == spec), None)
                if cur is not None and cur.get("kind") == "hidden":
                    continue
                if cur is not None:
                    cur.update(kind="hidden", purge=sources_lib.PURGE_PENDING)  # 備份裡同一夾是 unused：換成 hidden，不降級
                else:
                    rows.append(dict(row, purge=sources_lib.PURGE_PENDING))
                before = folders._snapshot_status(vault)
                before_entries = inventory.load(vault)["entries"]
                inv_before = folders._inventory_bytes(vault)
                turn_id, original = folders._backup_then_write(vault, raw)
                folders._inventory_step(vault, original, folders._reconcile, vault, raw, turn_id)
                ids = folders._gone(before, folders._snapshot_status(vault))
                root = next(ex["root"] for s in sources_lib.Sources(vault, raw).entries if s["alias"] == alias
                            for ex in s["excludes"] if ex["spec"] == spec)

                def record(undo, ids=ids, before_entries=before_entries, alias=alias, spec=spec, turn_id=turn_id):
                    gone = set(ids)
                    names = {loc.get("uri", "").rpartition("/")[2] for e in before_entries if e.get("id") in gone
                             for loc in e.get("locations") or [] if isinstance(loc, dict)}
                    purge.record_scope(vault, alias, spec, {"ids": gone, "hashes": {purge.name_hash(n) for n in names if n}},
                                       turn_id)
                    groups = cards._scan_groups(vault)[0]
                    purge.record_titles(vault, alias, spec, {cards._title(c) for cid in gone for c in groups.get(cid, [])},
                                        turn_id, undo)
                    purge.record(vault, alias, spec, "turns", purge.own_turns(vault), turn_id, undo)
                    purge.record_derived(vault, alias, spec, gone, names, turn_id, undo)  # lint 第三輪 T-33
                folders._guarded_drop(vault, ids, turn_id, original, inv_before, record)
                blocking = purge.blocking(vault, set(purge.target(vault, alias, spec)["ids"]) | set(ids))
                if blocking:  # 還有綜合卡寫著那夾的內容：留著 pending，照一般流程重寫綜合卡再 purge（不算重清過）
                    left.append(f"還有綜合卡寫著「{name}」的內容：{'、'.join(blocking)}（先照 rules/synthesis.md 重寫，再跑 kb folders purge）")
                    continue
                got = purge.purge(vault, alias, spec, root, turn_id, keep_snapshots=keep_snapshots)
                if got["remaining"]:
                    left.append(f"「{name}」" + purge.remaining_text(got["remaining"]))
                    continue
                purge.mark_done(vault, alias, spec, turn_id)
            done.append(name)  # 真的清完了才算（輸出才不會一行說清了、一行說還沒）
        except folders._Undone as e:
            left.append(f"沒做完：重清「{name}」（{e}，已經倒回），請再說一次不想讓 AI 看到這一夾")
        except purge.Blocked as b:
            left.append(f"還有綜合卡寫著「{name}」的內容：{'、'.join(b.args[0])}")
        except Exception as e:  # noqa: BLE001  換入已經成功：這一步出任何例外都照實說沒做完，不讓 apply 丟出去（N-3）
            left.append(f"沒做完：重清「{name}」（{backup.why_text(e)}），請再說一次不想讓 AI 看到這一夾")
    return done, left


def _run_init(target):
    from kb import init
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = init.run(argparse.Namespace(path=str(target), check=False, json=False))
    if code:  # 停下來沒補（#127：共用的設定檔讀不到）：算沒做完，不能不說
        raise backup.Refused(buf.getvalue().strip())


def _count_to_reorganize(vault):
    from kb._lib import inventory
    from kb._lib import sources as sources_lib
    try:
        report = inventory.scan(vault, sources_lib.load(vault), quick=True)
    except (ValueError, OSError):
        return 0
    return sum(len(report[k]) for k in ("added", "modified", "moved", "missing"))


def apply(cwd, source, conversation=False):
    """還原。回 {"sentence","snapshot","created","hidden_reapplied","hidden_left","to_reorganize","build_step","not_finished","gone","gone_line"}；gone_line 說現在不在的那幾份、換了位置的連結留在哪（沒有回 None）。
    不過、做不到丟 backup.Refused（一句話）。呼叫端在 cwd 跑（cwd 在知識庫裡就還原那個知識庫）。"""
    vault, target = target_of(cwd)
    zip_path = find_source(source, vault, cwd)
    meta = backup.verify(zip_path)
    _files, gone, away, need_mb, free_mb = _preflight(vault, target, zip_path, meta)  # 動手之前：連快照都還沒拍
    what = [text.format(n=len(rels), names=backup.names_text(rels)) for text, rels in ((GONE, gone), (LINKS_AWAY, away)) if rels]
    if meta.get("missed"):  # 沒備到的可能是口述、裁示這類，不在上面兩行裡
        what.insert(0, MISSED.format(n=meta["missed"]))
    if vault is not None and what and not _heard(vault, zip_path, gone + away):
        raise backup.Refused(NOT_TOLD.format(what="。".join(what)))
    (target / SYSTEM).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # 這台夾裡的暫存（#110）；還不是知識庫的夾還沒有「這台的夾」（夾名要等解出來才定），先放 .system/temp、做完收掉
    temp = machine.at(target, ".system/temp") if vault is not None else target / SYSTEM / "temp"
    extracted, old_dir = (Path(paths.long_path(temp)) / f"{n}-{stamp}" for n in ("restore", "restore-old"))  # 往下都帶著前綴（D-610）
    source_is_snapshot = vault is not None and zip_path.parent.resolve() == (machine.at(vault, backup.SNAPSHOT_REL)).resolve()
    if vault is not None and machine.local_on(vault):  # B-816：本機那份先抄回庫裡（快照才拍得到），還原後整份換掉、下次重抄
        failed = []
        machine.sync_local(vault, failed)
        if failed:  # 沒抄成的只有本機那份：不能丟
            raise backup.Incomplete([{"rel": rel, "why": "unreadable"} for rel in failed], backup.STATE_TEXT["restore"])
        machine.drop_local(vault)
    with backup.acquire(target):
        snapshot = None
        hidden_now = _hidden_rows(target) if vault is not None else []
        clean_before = _hidden_all_clean(hidden_now)
        step, links, hold = None, [], f"{HOLD_DIR}/還原前的連結 {stamp}"
        try:
            if vault is not None:
                snapshot = backup.snapshot(vault, "restore", rotate=False)  # 成功了才輪替：失敗時不擠掉較舊有用的快照
                links = (backup.read_meta(snapshot) or {}).get("links") or []
            extracted.mkdir(parents=True)
            _unpack(zip_path, extracted, meta)
            (extracted / backup.META_NAME).unlink()
            step = _build_step(extracted)
            away = _swap_in(target, extracted, old_dir, vault is not None, need_mb, free_mb, links, hold)
        except _Incomplete:
            shutil.rmtree(paths.long_path(extracted), ignore_errors=True)  # restore-old 留著：還原前的東西在裡面
            raise
        except BaseException as e:  # noqa: BLE001
            shutil.rmtree(paths.long_path(extracted), ignore_errors=True)
            shutil.rmtree(paths.long_path(old_dir), ignore_errors=True)
            if snapshot is not None:  # 這次拍的快照拿掉（失敗了不需要，也免得擠掉較舊的）
                try:
                    snapshot.unlink()
                except OSError:
                    pass
            if isinstance(e, backup.Refused):
                raise
            if isinstance(e, (OSError, zipfile.BadZipFile)):
                if isinstance(e, zipfile.BadZipFile):
                    raise backup.Refused(backup.BROKEN.format(why="不是完整的 zip 檔")) from None
                raise backup.Refused(oserror_sentence(e, need_mb, free_mb, source, zip_path)) from None
            if isinstance(e, Exception):
                raise backup.Refused(GENERIC_FAILED.format(why=backup.why_text(e))) from None
            raise
        shutil.rmtree(paths.long_path(old_dir), ignore_errors=True)
        shutil.rmtree(paths.long_path(extracted), ignore_errors=True)
        with contextlib.suppress(OSError):
            machine.at(target, CHECKED_REL).unlink()  # 說過的這次用掉了
        if vault is None:
            try:
                temp.rmdir()
            except OSError:
                pass
            machine.forget()
        not_finished = []  # 換入已經成功：後面哪一步出例外都不再往外丟（客戶會以為還原失敗），照實說哪一步沒做完（N-3）
        for label, fix, fn in (("補知識庫編號 vault.json", "請跑 kb init", lambda: vault_lib.ensure_vault_id(target)),
                               ("補骨架與遷移狀態檔", "請跑 kb init", lambda: _run_init(target)),
                               ("輪替快照", "下次備份或還原會再輪替，不用處理", lambda: backup.rotate_snapshots(
                                   target, protect=(zip_path,) if source_is_snapshot else ()) if vault is not None else None)):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                not_finished.append(f"{label}（{backup.why_text(e)}），{fix}")  # 「<哪一步>（原因），<怎麼補>」，restore_cli 前面接「還原好了，但有一步沒做完：」
    keep = (snapshot,) if snapshot is not None and clean_before else ()
    try:
        reapplied, left = (_reapply_hidden(target, hidden_now, keep) if hidden_now else ([], []))
    except Exception as e:  # noqa: BLE001
        reapplied, left = [], [f"沒做完：重清不想讓 AI 看到的夾（{backup.why_text(e)}），請再說一次不想讓 AI 看到那一夾"]
    kept = snapshot is not None and snapshot.exists()
    gone_line = None
    if gone:
        when_kept = when_text((backup.read_meta(snapshot) or {}).get("created")) if kept else None
        gone_line = (GONE_KEPT if kept else GONE_LOST).format(n=len(gone), names=backup.names_text(gone), when=when_kept)
    if away:
        put = LINKS_PUT.format(n=len(away), where=hold, names=backup.names_text(away))
        gone_line = f"{gone_line}\n{put}" if gone_line else put
    n = _count_to_reorganize(target)
    when = when_text(meta.get("created"))
    sentence = (SNAPSHOT_LINE if kept else NO_SNAPSHOT_LINE).format(when=when, n=n)
    from kb import journal_cli
    journal_cli.record_program_or_warn(target, f"已還原到 {when} 的備份（{meta.get('machine') or '另一台電腦'} 做的）",
                                       [{"path": SYSTEM, "action": "modify"}], "restore apply", conversation)
    return {"sentence": sentence, "snapshot": snapshot.name if kept else None,
            "created": meta.get("created"), "hidden_reapplied": reapplied, "hidden_left": "；".join(left) or None,
            "to_reorganize": n, "build_step": step, "not_finished": not_finished,
            "gone": gone, "gone_line": gone_line}


def list_for(cwd, from_dir=None):
    """restore list 的材料：[{name, path, kind, created, machine, plugin_version, bytes, usable, why}]，新的在前。"""
    vault, _target = target_of(cwd)
    return backup.list_backups(vault, extra_dir=from_dir)
