"""狀態檔與卡檔頭的遷移表（升級打包 要做的事 2，D-054、D-215）：kb upgrade --finish 在新對話開場叫它轉格式。

STATE_FILES 是一張表：哪個檔、現在的 schema 版本、磁碟上存的版本、怎麼寫回。各檔用自己的 load（已有的遷移，在記憶體補欄位）讀、
照自己的寫法寫回（寫前備進回合，versions revert 退得回）。之後新增遷移的題，在這張表加一列（_lib/migrate.py 的表有變，
發行程式 tools/release.py 就不准標成小修，D-217）。
CARD_HEADER_MIGRATIONS 是卡的檔頭遷移：[{"from": 舊範本版本, "to": 新範本版本, "fn": 整張卡的文字 → 新文字}]，目前沒有要遷的（空表，D-054）；
只改檔頭機器欄位、正文不動，寫前備進回合；fn 改壞檔頭（解析不了、版本沒變成 to）就不寫、列進 skipped。
SYNTHESIS_MIGRATIONS 是綜合卡的同一套表（D-523：範本版本 1 → 2，synthesis.migrate_layout 把推算、紀事搬下去）：掃 active
實體的綜合卡，pending 一張一項、apply 遷的張數併進 "cards"；讀不懂、遷壞的列進 skipped，不擋其他張。
不需要遷移登記的：sources.json 排除列的選填欄（purge 等）、purge-pending.json、回合夾的 moves.jsonl、unlock.json、vault.json、
rulings.json（v0.19.0 沒升 schema）、lint.json、renders.json、set_aside.json、statements-archive.json、findings-archive.json（lint 題的新檔，schema 1）、batches.json、build.json（新檔 schema 1）、entities.json 的 ai_judged（schema 沒改）。
pending 只讀；apply 一個檔失敗不擋其他檔，失敗的列進 skipped（原因一句話）；rewrite 回清單的，那幾筆也併進 skipped。
entities.json schema 2 → 3（標籤記在實體上，D-505 七）：每個 active、有綜合卡的實體，檔頭的標籤行（第八節這個型別的欄、有值的）抄進 tags
（字典外的詞、單選寫兩個的那一欄不抄，列進 skipped）；tags_said 空、備份 by program（回答末尾不講）。沒有綜合卡、型別有標籤欄的
下次整理照 cards todo 的只補標籤項目補（裁定 4），不另外記。
型別夾補編號（型別夾編號，D-249）：另一列，rel 也是 profile.json（kb init 已經可能把 schema 升到 7，所以不看 schema）：
型別表有沒有 dir 的列算 6、都有算 7。rewrite 照 dir_plan 把夾名就是型別名的夾改成預設名字（01 案子）、寫 dir；沒有夾的 dir 寫預設名字
（之後照常補建）；她以前改過名、認得出來的（profile.renamed_dirs）dir 記那個夾、不動。設定檔與夾在同一套 _Undo、寫前備進回合，
做完照 profile_cli._follow 跟上清冊、檔案卡、總目錄與綜合卡快取；md 有手改未套用、背景整理在跑時 Skip。
暫存區（D-324，放寬甲第二輪）：再一列，rel 是 暫存區（不是狀態檔）：_lib/hold_migrate 的 needs 判斷第一層還有沒有能做的（收件匣改名、
AI 產出／收件匣的檔搬進暫存區、同名一樣的拿掉、空夾拿掉），有就算 0（要遷）、沒有算 1；升級前照 D-215 拍快照，不另備路徑。
彈性區撤回（#51，D-532）：彈性區那列（dir 是彈性區名改回預設名）與 _extras 改名那列拿掉；schema 6 → 7 照第一列寫回，dir 不動。
apply 按列判斷（同一個 rel 兩列各看各的），migrated 同一個 rel 只列一次；補編號那列多回 notes（「型別夾補上編號：…」，finish 印）。
拿掉記帳（#65）：再一列，rel 也是 profile.json，不看 schema，看內容：設定檔還有第九節（fields）、第十節（money）、第五節的 place，或待處理
還有開著的 money_dupe、money_unsure 就算 0（要遷）、都沒有算 1。rewrite 照 profile.load（讀進來就丟這幾處）寫回 JSON 與 md；
開著的兩種帳待處理關掉（how「記帳改成另外的客製功能」，舊帳不再更新，問了沒處可改）；第十節原本是 on 或 spoken 的（D-534 時已開的庫）
回一句 notes 說舊帳還在 系統/帳.md、不會再更新（finish 印，升級後第一句）。.system/money.json、streams/money/、系統/帳.md、系統/帳/、
實體的 欄:、清冊裡抽過錢的指紋都不碰。md 有手改未套用時 Skip。schema_version 不動。
拿掉承諾（#68，D-547）：再一列，rel 是 .system/agenda.json，一樣不看 schema、看內容：還有 kind 是 agenda.LEGACY_KINDS 的條目算 0、
沒有（或沒檔）算 1、讀不了不算。rewrite 走 agenda._mutate 一次空寫入，轉換由它在手改比對之後做（promise 原地改 deadline，不加歷程），
備份、流水檔、重畫、匯出都跟平常寫入一樣。schema_version 不動。
"""
import json
from collections import namedtuple
from pathlib import Path

from kb._lib import agenda, cards, entities, hold_migrate, inventory, profile
from kb._lib import pending as pending_lib  # 這支自己有 pending()
from kb._lib.io import FileLock, read_json, write_text_atomic
from kb._lib import machine

Migration = namedtuple("Migration", "rel current stored rewrite")


class Skip(Exception):
    """這個檔先不遷：args[0] 是原因（一句白話）。"""


def _raw_version(rel):
    """磁碟上那個檔記的 schema_version（沒檔、壞檔、不是整數回 None；沒寫版本當 1，清冊與實體清單最早的版本）。"""
    def read(vault):
        try:
            data = read_json(machine.at(vault, rel))
        except (ValueError, OSError):
            return None
        if not isinstance(data, dict):
            return None
        version = data.get("schema_version", 1)
        return version if isinstance(version, int) else None
    return read


def _rewrite_profile(vault, turn_id):
    with profile.lock(vault):
        data = profile.load(vault)
        if data is None:
            return
        if profile.md_sha256(vault) not in (None, data.get("md_sha256")):  # md 有沒套用的手改：重渲染會蓋掉，跟 kb init 一樣請先 apply
            raise Skip("設定檔有沒套用的改動，先 kb profile apply 再升級")
        profile.write_locked(vault, data, turn_id)


def _rewrite_inventory(vault, turn_id):
    from kb._lib import turn
    path = inventory._path(vault)
    with FileLock(path):
        turn.backup(vault, inventory.INVENTORY_POSIX, turn_id)
        inventory._write(vault, inventory.load(vault)["entries"])


def _rewrite_entities(vault, turn_id):
    from kb._lib import synthesis
    stored = _raw_version(entities.ENTITIES_POSIX)(vault)
    prof = entities._profile(vault)
    skipped, found = [], {}
    if isinstance(stored, int) and stored < 3:
        for e in entities.load(vault)["entities"]:
            if e.get("status") != "active" or entities.is_self(e) or not e.get("type") or "tags" in e:
                continue
            rel = entities.locate(vault, e) if e.get("card") else None
            if not rel:
                continue
            try:
                front = synthesis.read_front((machine.at(vault, rel)).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as err:
                skipped.append({"rel": rel, "why": f"綜合卡的標籤沒搬成（{_first_line(err)}）"})
                continue
            rows = {entities.key(t["field"]): t for t in profile.tags_for(prof, e["type"])}
            tags = {}
            for f, v in synthesis.card_tags(front, prof, e["type"]):
                if v == "":
                    continue
                row = rows[entities.key(f)]
                why = entities.tag_refusal(row, entities.tag_words(v))
                if why:
                    skipped.append({"rel": rel, "why": f"「{row['field']}」沒搬進實體清單：{why}"})
                    continue
                tags[row["field"]] = entities.tag_normal(row, v)
            if tags:
                found[e["id"]] = tags
    with entities.lock(vault):
        data = entities.load(vault)
        for e in data["entities"]:
            if e.get("id") in found and "tags" not in e:
                e.update(tags=found[e["id"]], tags_said=[], tags_at=entities._now_stamp())
        entities._save(vault, data, turn_id, by="program")
    return skipped


DIRS_PENDING = "設定檔有沒套用的改動，先 kb profile apply 再升級"
DIRS_BUSY = "背景整理還在跑，型別夾先不補編號；等它做完再跑一次 kb upgrade --finish"
DIRS_NOTE = "型別夾補上編號：{pairs}"


def _dirs_stored(vault):
    """補編號那列：型別表有沒有 dir 的列算 6、都有（或沒有型別）算 7；沒有設定檔、讀不了回 None。"""
    try:
        data = profile.load(vault)
    except (ValueError, OSError):
        return None
    if data is None:
        return None
    return 6 if any(not t.get("dir") for t in data["types"]) else profile.SCHEMA_VERSION


def _rewrite_dirs(vault, turn_id):
    """D-249：沒有 dir 的列補上編號（profile.dir_plan(number_legacy=True)）；她以前改過名的記她的夾名。回 notes 給 apply。"""
    from kb import profile_cli
    from kb._lib import backup
    if backup.batch_running(vault):  # 同升級那套判斷（D-215）：還有動靜的批次
        raise Skip(DIRS_BUSY)
    with profile.lock(vault):
        data = profile.load(vault)
        if data is None:
            return None
        if profile.md_sha256(vault) not in (None, data.get("md_sha256")):  # md 不見（不進 git，#42）不算手改
            raise Skip(DIRS_PENDING)
        effective = profile.with_renamed(data["types"], data["types"], [])
        found = profile.renamed_dirs(vault, effective, data["types"])
        plan = profile.dir_plan(vault, profile.with_renamed(data["types"], data["types"], found), data["types"],
                                number_legacy=True)
        if plan["refusal"]:
            raise Skip(plan["refusal"])
        renamed = [r for r in found if not r["default"]]
        pairs = [(r["from"], r["to"]) for r in renamed]
        from kb._lib import turn
        for d in plan["creates"]:  # 沒有夾的照預設名字先建（同 apply 先建夾再寫檔）：建不成這一列不算遷了，下次再試
            if not (Path(vault) / d).exists():
                (Path(vault) / d).mkdir()
                turn.record_folder(vault, turn_id, "make", d)

        def act(undo):
            changed = profile_cli._write_profile(vault, dict(data, types=plan["types"]), turn_id, undo)
            more, touched = profile_cli._dir_work(vault, undo, turn_id, plan["moves"], pairs)
            return changed + more, touched
        _changed, touched = entities._guarded(vault, act)
    if touched or plan["moves"] or pairs:
        profile_cli._refresh(vault, touched + profile_cli._moved_names(vault, data, list(plan["moves"]) + pairs), turn_id)
    notes = [DIRS_NOTE.format(pairs="、".join(f"{a} → {b}" for a, b in sorted(plan["moves"])))] if plan["moves"] else []
    if renamed:
        notes.append(profile_cli.RENAMED_DONE.format(pairs=profile.renamed_pairs(renamed)))
    return {"notes": notes}


MONEY_GONE_HOW = "記帳改成另外的客製功能"
MONEY_GONE_KINDS = ("money_dupe", "money_unsure")
MONEY_GONE_NOTE = "記帳改成另外的客製功能，你之前記的帳還在 系統/帳.md，不會再更新"


def _raw_profile(vault):
    """磁碟上 profile.json 原樣（profile.load 讀進來就丟了第九、十節，這裡要看有沒有）；沒檔、讀不了回 None。"""
    try:
        data = read_json(machine.at(vault, profile.PROFILE_POSIX))
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _open_money_items(vault):
    try:
        return [i for i in pending_lib.load(vault)["items"] if i.get("status") == "open" and i.get("kind") in MONEY_GONE_KINDS]
    except (ValueError, OSError):
        return []


def _money_stored(vault):
    """拿掉記帳那列（#65）：設定檔還有 fields、money、about 的 place，或還有開著的帳待處理算 0，都沒有算 1；沒有設定檔、讀不了回 None。"""
    data = _raw_profile(vault)
    if data is None:
        return None
    if "fields" in data or "money" in data or any(isinstance(a, dict) and "place" in a for a in data.get("about") or []):
        return 0
    return 0 if _open_money_items(vault) else 1


def _rewrite_money(vault, turn_id):
    """拿掉設定檔第九、十節與平常在哪（寫回照 profile.load 丟掉的），關掉開著的帳待處理；原本開著記帳的回一句 notes。"""
    raw = _raw_profile(vault) or {}
    was_on = any(isinstance(m, dict) and m.get("mode") in ("on", "spoken") for m in raw.get("money") or [])
    with profile.lock(vault):
        data = profile.load(vault)
        if data is not None:
            if profile.md_sha256(vault) not in (None, data.get("md_sha256")):  # md 有沒套用的手改：重渲染會蓋掉
                raise Skip(DIRS_PENDING)
            profile.write_locked(vault, data, turn_id)
    if _open_money_items(vault):
        pending_lib.close_kinds(vault, MONEY_GONE_KINDS, MONEY_GONE_HOW, turn_id)
    return {"notes": [MONEY_GONE_NOTE] if was_on else []}


def _rewrite_pending(vault, turn_id):
    """schema 1 → 2（lint 題，D-226）：load 補 set_aside、returned，照 pending 自己的寫法寫回（兩檔備進回合、重渲染）。"""
    pending_lib.refresh(vault, turn_id)


def _hold_stored(vault):
    """暫存區那列（D-324）：不看 schema，看夾——第一層還有能改名、搬、併、拿掉的 收件匣／AI 產出 算 0（要遷），沒有算 1。"""
    try:
        return 0 if hold_migrate.needs(vault) else 1
    except OSError:
        return None


def _promise_stored(vault):
    """拿掉承諾那列（#68）：還有舊種類（promise）的條目算 0，沒有、沒檔算 1；讀不了回 None。"""
    try:
        data = agenda._load_raw(vault)
    except (ValueError, OSError):
        return None
    return 0 if any(i.get("kind") in agenda.LEGACY_KINDS for i in data["items"]) else 1


def _rewrite_promise(vault, turn_id):
    """一次空寫入：_mutate 在手改比對之後把舊種類轉掉（#68）。沒有回合 _mutate 不轉，列進 skipped。"""
    if not turn_id:
        raise ValueError("沒有回合，舊的承諾沒轉")
    agenda._mutate(vault, turn_id, lambda data: (None, False))
    return {"notes": []}


STATE_FILES = (
    Migration(profile.PROFILE_POSIX, lambda: profile.SCHEMA_VERSION, profile.stored_schema, _rewrite_profile),
    Migration(inventory.INVENTORY_POSIX, lambda: inventory.SCHEMA_VERSION, _raw_version(inventory.INVENTORY_POSIX),
              _rewrite_inventory),
    Migration(entities.ENTITIES_POSIX, lambda: entities.SCHEMA_VERSION, _raw_version(entities.ENTITIES_POSIX),
              _rewrite_entities),
    Migration(pending_lib.PENDING_POSIX, lambda: pending_lib.SCHEMA_VERSION, _raw_version(pending_lib.PENDING_POSIX),
              _rewrite_pending),
    Migration(profile.PROFILE_POSIX, lambda: profile.SCHEMA_VERSION, _dirs_stored, _rewrite_dirs),
    Migration(hold_migrate.REL, lambda: 1, _hold_stored, hold_migrate.rewrite),  # 收件匣與 AI 產出合成暫存區（放寬甲第二輪 13）
    Migration(profile.PROFILE_POSIX, lambda: 1, _money_stored, _rewrite_money),  # 拿掉記帳（#65，看內容）
    Migration(agenda.AGENDA_POSIX, lambda: 1, _promise_stored, _rewrite_promise),  # 拿掉承諾（#68，看內容）
)
CARD_HEADER_MIGRATIONS = []


def _synthesis_v2(text):
    from kb._lib import synthesis
    return synthesis.migrate_layout(text)


SYNTHESIS_MIGRATIONS = [{"from": "1", "to": "2", "fn": _synthesis_v2}]  # D-523：紀事放最後


def _synthesis_cards(vault):
    """[(rel, 範本版本)]：active、有綜合卡的實體（客戶自己不算）；讀不懂、檔頭沒有範本版本的卡範本版本是那個例外
    （讀不懂但那行已是現行版本的不算例外，不在遷移範圍）。實體清單讀不了回 None。"""
    from kb._lib import synthesis
    try:
        data = entities.load(vault)
    except (ValueError, OSError):
        return None
    out = []
    for e in data["entities"]:
        if e.get("status") != "active" or entities.is_self(e) or not e.get("card"):
            continue
        rel = entities.locate(vault, e)
        if not rel:
            continue
        p = machine.at(vault, rel)
        try:
            version = synthesis.read_front(p.read_text(encoding="utf-8")).get("範本版本")
            version = ValueError("檔頭沒有範本版本") if version is None else str(version)
        except (OSError, UnicodeDecodeError, ValueError) as err:
            version = synthesis.TEMPLATE_VERSION if _header_version(p) == synthesis.TEMPLATE_VERSION else err
        out.append((rel, version))
    return out


def _header_version(p):
    """讀不懂的卡：只在檔頭（開頭 --- 到下一個 ---）找「範本版本:」那行的值（去引號）；找不到、檔頭沒收尾回 None。"""
    try:
        lines = p.read_bytes().split(b"\n")
    except OSError:
        return None
    if not lines or lines[0].strip().lstrip(b"\xef\xbb\xbf") != b"---":
        return None
    end = next((n for n in range(1, len(lines)) if lines[n].strip() == b"---"), None)
    if end is None:
        return None
    key = "範本版本".encode("utf-8")
    for line in lines[1:end]:
        if line.startswith(key):
            k, sep, v = line.partition(b":")
            if sep and k.strip() == key:
                v = v.strip().strip(b"\"'")
                try:
                    return v.decode("utf-8")
                except UnicodeDecodeError:
                    return None
    return None


def _synthesis_due(version):
    return next((m for m in SYNTHESIS_MIGRATIONS if str(m["from"]) == version), None) if isinstance(version, str) else None


def _migrate_synthesis(vault, turn_id, skipped):
    """綜合卡的版面遷移（D-523）；回遷了幾張。寫前備進回合（by program）；基準照 card_base.record_write 換成搬完的、她沒處理的手改留成待處理（D-270），
    不算她手改。一張讀不懂、遷壞（版本沒變成 to）不寫、列進 skipped，不擋其他張。"""
    from kb._lib import card_base, synthesis, turn
    count = 0
    found = _synthesis_cards(vault)
    if found is None:  # 實體清單自己的遷移已經列了就不重複
        if not any(s.get("rel") == entities.ENTITIES_POSIX for s in skipped):
            skipped.append({"rel": entities.ENTITIES_POSIX, "why": "綜合卡版面沒遷成（實體清單讀不了）"})
        return 0
    for rel, version in found:
        if isinstance(version, Exception):
            skipped.append({"rel": rel, "why": f"綜合卡版面沒遷成（{_first_line(version)}）"})
            continue
        mig = _synthesis_due(version)
        if mig is None:
            continue
        target = machine.at(vault, rel)
        try:
            new = mig["fn"](target.read_bytes().decode("utf-8"))  # 不經 read_text 的換行轉換，CRLF、混用照原樣
            if str(synthesis.read_front(new).get("範本版本")) != str(mig["to"]):
                raise ValueError("遷移後範本版本不對")
            turn.backup(vault, rel, turn_id, by="program")
            write_text_atomic(target, new)
        except (ValueError, OSError, UnicodeDecodeError) as e:
            skipped.append({"rel": rel, "why": f"綜合卡版面沒遷成（{_first_line(e)}）"})
            continue
        # 同 add_events：她沒處理的手改留成待處理，基準換成搬完的（搬的段不算她改）
        card_base.record_write(vault, rel, turn_id, machine.at(vault, turn.VERSIONS_REL) / turn_id / "files" / rel)
        count += 1
    return count


def _due(vault, m):
    stored, current = m.stored(vault), m.current()
    return (stored, current) if isinstance(stored, int) and stored < current else None


def pending(vault):
    """要遷的狀態檔 [{"rel", "from", "to"}]：存的 schema 比現在舊的；同一個 rel 有兩列要遷時併成一項（from 取舊的）。
    再接要遷的綜合卡（一張一項，from／to 是範本版本，D-523）。只讀；沒檔、讀不了的不算。"""
    out = {}
    for m in STATE_FILES:
        due = _due(vault, m)
        if due:
            was = out.get(m.rel)
            if was and was["to"] != due[1]:  # 看內容的列（拿掉記帳算 0／1）不跟看版本號的列併：留先列的那一項
                continue
            out[m.rel] = {"rel": m.rel, "from": min(due[0], was["from"]) if was else due[0], "to": due[1]}
    for rel, version in _synthesis_cards(vault) or []:
        mig = _synthesis_due(version)
        if mig:
            out.setdefault(rel, {"rel": rel, "from": int(mig["from"]), "to": int(mig["to"])})
    return list(out.values())


def _first_line(e):
    text = str(e).strip().splitlines()
    return text[0] if text else type(e).__name__


def _migrate_cards(vault, turn_id, skipped):
    """卡的檔頭遷移；回遷了幾張。表是空的不掃卡。"""
    if not CARD_HEADER_MIGRATIONS:
        return 0
    from kb._lib import turn
    found, _broken = cards.scan_cards(vault)
    count = 0
    for card in found.values():
        rel = card["path"]
        version = str(card["front"].get("範本版本"))
        mig = next((m for m in CARD_HEADER_MIGRATIONS if str(m["from"]) == version), None)
        if mig is None:
            continue
        target = machine.at(vault, rel)
        try:
            text = target.read_text(encoding="utf-8")
            new = mig["fn"](text)
            if str(cards.parse_front(new).get("範本版本")) != str(mig["to"]):
                raise ValueError("遷移後範本版本不對")
            turn.backup(vault, rel, turn_id)
            write_text_atomic(target, new)
        except (ValueError, OSError) as e:
            skipped.append({"rel": rel, "why": f"卡的檔頭沒遷成（{_first_line(e)}）"})
            continue
        count += 1
    return count


def apply(vault, turn_id):
    """遷移全部要遷的。回 {"migrated": [rel…]（同一個 rel 只列一次）, "skipped": [{"rel","why"}], "cards": 遷了幾張卡的檔頭,
    "notes": [句子]（補編號那列講改了哪些夾）, "left_in_output": [{"name","existing"}]（暫存區那列：同名內容不同、留在 AI 產出的）}。按列判斷：每一列照開始時看到的版本決定要不要跑。
    一個檔失敗（Skip、讀不了、寫不進去）列進 skipped，不擋其他檔。rewrite 回清單的併進 skipped；回 {"notes"} 的併進 notes。"""
    migrated, skipped, notes, left = [], [], [], []
    todo = [m for m in STATE_FILES if _due(vault, m)]
    for m in todo:
        try:
            extra = m.rewrite(vault, turn_id)
        except Skip as e:
            if {"rel": m.rel, "why": str(e)} not in skipped:  # 同一個 rel 兩列同一句只列一次
                skipped.append({"rel": m.rel, "why": str(e)})
        except (ValueError, OSError) as e:
            skipped.append({"rel": m.rel, "why": f"沒遷成（{_first_line(e)}）"})
        else:
            if m.rel not in migrated:
                migrated.append(m.rel)
            if isinstance(extra, dict):
                notes += extra.get("notes") or []
                left += extra.get("left_in_output") or []
            else:
                skipped += extra or []
    count = _migrate_cards(vault, turn_id, skipped) + _migrate_synthesis(vault, turn_id, skipped)  # 綜合卡版面併進卡數
    return {"migrated": migrated, "skipped": skipped, "cards": count, "notes": notes, "left_in_output": left,
            "streams": migrate_streams(vault, turn_id)}


CONVERTED_REL = ".system/legacy/converted.jsonl"  # 哪一句做了格式轉換（這台的，不進同步）


def converted_turn(vault, token):
    """token（回合代號或「回合#序」）是做了格式轉換的那一句 → True。"""
    turn_code = str(token).split("#", 1)[0]
    try:
        lines = (machine.at(vault, CONVERTED_REL)).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("turn") == turn_code:
            return True
    return False


def migrate_streams(vault, turn_id=None):
    """舊的整份 JSON 轉成這台的流水檔（多人共用 1）：每種一個檔、每筆一行 create；舊檔搬到 .system/legacy/<版本>/（不進同步，留一個版本）。
    config.json 的 agenda_export_dir 搬到 env.json 這台。回轉了的種類。
    格式轉換不可退（2026-11-05 定，#45）：記下是哪一句，kb versions undo 碰到那一句講一句退不回。"""
    from kb._lib import config as config_lib, streams
    from kb._lib.paths import read_manifest
    try:
        version = read_manifest()["version"]
    except Exception:  # noqa: BLE001
        version = "current"
    done = []
    for kind in streams.KINDS:
        try:
            if streams.migrate_kind(vault, kind, streams.legacy_version_dir(version)):
                done.append(kind)
        except (OSError, ValueError):
            continue
    try:
        config_lib.move_export_dir_to_env(vault)
    except (OSError, ValueError, AttributeError):
        pass
    if done and turn_id:
        try:
            p = machine.at(vault, CONVERTED_REL)
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"turn": turn_id, "version": version, "kinds": done}, ensure_ascii=False) + "\n")
        except OSError:
            pass
    return done


# ---------- 每台一個夾（#110 第 5 點）：舊位置的本機檔、渲染頁搬進這台的夾 ----------

APPEND_EXT = (".jsonl", ".tsv", ".log")  # 只往後加的：兩邊都有時舊的接在前面
RELOCATE_SKIP = (".lock", ".tmp")
RELOCATED_MARK = "relocated.json"  # 這台搬完的標記（在這台的夾裡）：之後舊位置再出現的是別台舊版寫的，不搬（#110 裁定 18 #4）
STALE_TEXT = "有電腦還是舊版的外掛，還在舊位置寫本機檔（{rels}）；請那台也升級，它升級時會自己搬"
STALE_KEY = "relocate:stale"
LINKED_TEXT = "{rel} 的路上有捷徑（junction、symlink），沒搬進這台的夾；請服務人員看一下"


def relocated(vault):
    return machine.machine_dir(vault, RELOCATED_MARK).is_file()


def _linked(vault, *paths):
    """路上（每一層，到知識庫根為止）有重新剖析點（#110 裁定 17 (3)）。"""
    v = Path(vault)
    for p in paths:
        for d in [p, *p.parents]:
            if d == v or v not in d.parents:
                break
            if inventory._is_link(d):
                return True
    return False


def _old_items(vault):
    """舊位置還在的：[(來源, 目的)]。.system/ 底下共用的（streams、vault.json…）與鎖檔不算；系統/ 底下各台的夾不算。"""
    v = Path(vault)
    out = []
    sysd = v / machine.SYSTEM
    if sysd.is_dir():
        for p in sorted(sysd.iterdir()):
            if p.name in machine.SHARED or p.name.endswith(RELOCATE_SKIP):
                continue
            out.append((p, machine.machine_dir(vault, p.name)))
    pages = v / machine.PAGES
    if pages.is_dir():
        for p in sorted(pages.iterdir()):
            if p.is_dir() and (machine.is_folder_name(vault, p.name) or machine._FOLDER.search(p.name)):
                continue  # 名稱像 <電腦名稱>-<短碼> 的一律當別台的（裁定 18 #5）
            if p.name == "客製化.md":
                continue  # B-818：全庫一份（guard.CUSTOM_MD），不進這台的夾
            out.append((p, machine.pages_dir(vault, p.name)))
    if (v / "總目錄.md").is_file():
        out.append((v / "總目錄.md", machine.pages_dir(vault, "總目錄.md")))
    return out


def _movable(vault):
    """(要搬的, 不搬要記待處理的 [(rel, 文字)])。"""
    items, skip = [], []
    if (Path(vault) / machine.SYSTEM).is_dir() and _linked(vault, machine.machine_dir(vault)):
        return [], []
    done = relocated(vault)
    for src, dst in _old_items(vault):
        rel = src.relative_to(vault).as_posix()
        if _linked(vault, src, dst):
            skip.append(("linked", rel))
        elif done:
            skip.append(("stale", rel))
        else:
            items.append((src, dst))
    return items, skip


def needs_relocate(vault):
    """要不要先搬（開場、finish 判斷「要不要先跑 finish」看這個，不只看版號；裁定 17 (1)）。"""
    try:
        return bool(_movable(vault)[0])
    except OSError:
        return False


def _move(src, dst):
    """搬一項；目的已有時：夾逐項合併、只往後加的檔舊的接在前面、其他留新的（新程式已經寫過的那份）、舊的拿掉。重跑接著搬。"""
    import os
    import shutil
    if inventory._is_link(src):  # 夾裡的捷徑不跟（裁定 17 (3)）
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        try:
            os.replace(src, dst)
        except OSError:  # 跨磁碟、被占用：複製後刪
            (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst, **({"symlinks": True} if src.is_dir() else {}))
            (shutil.rmtree if src.is_dir() else os.remove)(src)
        return
    if src.is_dir() and dst.is_dir():
        for child in sorted(src.iterdir()):
            _move(child, dst / child.name)
        try:
            src.rmdir()
        except OSError:
            pass  # 裡面留著捷徑
        return
    if src.is_file() and dst.is_file() and src.name.endswith(APPEND_EXT):
        write_text_atomic(dst, src.read_text(encoding="utf-8", errors="replace") + dst.read_text(encoding="utf-8", errors="replace"))
    elif src.is_file() and dst.is_file() and src.name.endswith(".json"):  # 設定類：逐欄合併，不丟舊的（裁定 22）
        try:
            old, new = (json.loads(x.read_text(encoding="utf-8")) for x in (src, dst))
        except (OSError, ValueError):
            old = new = None
        if isinstance(old, dict) and isinstance(new, dict):
            from kb._lib.io import write_json_atomic
            write_json_atomic(dst, _merged(new, old))
    (shutil.rmtree if src.is_dir() else os.remove)(src)


def _split_env(vault, old):
    """舊的共用 env.json（每台一筆）：這台那筆搬進這台的夾；別台的各自寫進「那台名稱-代號」的夾，別台升級時照代號找回。"""
    from kb._lib import env
    from kb._lib.io import write_json_atomic
    try:
        data = json.loads(old.read_text(encoding="utf-8"))
        machines = data["machines"]
        assert isinstance(machines, dict)
    except (OSError, ValueError, KeyError, AssertionError, TypeError):
        return
    me = env.machine_name()
    for name, rec in machines.items():
        if not isinstance(rec, dict):
            continue
        mid = rec.get("machine_id")
        if name == me:
            d = machine.machine_dir(vault)
        elif machine.valid_id(mid):
            d = Path(vault) / machine.ROOT_POSIX / machine.folder_name(name, mid)
        else:
            continue  # 代號壞了（#110 裁定 17）：那台升級時自己重算
        if d.parent != Path(vault) / machine.ROOT_POSIX:
            continue
        p = d / env.ENV_NAME
        piece = {"schema_version": data.get("schema_version", 1), "machines": {name: rec}}
        d.mkdir(parents=True, exist_ok=True)
        if p.exists():  # 開場在搬家前先寫了新夾的 env.json：逐欄合併，不跳過（#110 裁定 22）
            try:
                new = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                new = None
            piece = _merged(new, piece) if isinstance(new, dict) else piece
        write_json_atomic(p, piece)
    old.unlink()


def _fill(new, old):
    """old 有、new 沒有的欄補進 new（巢狀的 dict 逐層）；兩邊都有的照 new。"""
    for k, v in old.items():
        if k not in new:
            new[k] = v
        elif isinstance(new[k], dict) and isinstance(v, dict):
            _fill(new[k], v)
    return new


def _merged(new, old):
    """新夾已有的 JSON 與舊位置那份合併（裁定 22）：新的沒有的從舊補、兩邊都有的照新的；machines 底下的 machine_id 一律用舊的。"""
    out = _fill(new, old)
    om, nm = old.get("machines"), out.get("machines")
    if isinstance(om, dict) and isinstance(nm, dict):
        for name, rec in om.items():
            if isinstance(rec, dict) and isinstance(nm.get(name), dict) and rec.get("machine_id"):
                nm[name]["machine_id"] = rec["machine_id"]
    return out


def relocate_machine(vault, turn_id=None):
    """舊位置（0.62 以前：.system/<本機檔>、系統/<頁>、總目錄.md）搬進這台的夾（#110 第 5 點）。回搬了幾項。
    別台已經搬走的就沒東西可搬，這台的衍生檔、渲染頁照新 clone 重算。搬到一半中斷，重跑接著搬（每項各自搬完才拿掉舊的）。
    呼叫端先拍快照（upgrade.finish）。"""
    old_env = Path(vault) / machine.SYSTEM / "env.json"
    if old_env.is_file() and not relocated(vault) and not _linked(vault, old_env):
        _split_env(vault, old_env)
    items, skip = _movable(vault)
    for src, dst in items:
        _move(src, dst)
    if not _linked(vault, machine.machine_dir(vault)):
        from kb._lib.io import write_json_atomic
        mark = machine.machine_dir(vault, RELOCATED_MARK)
        if not mark.exists():
            write_json_atomic(mark, {"schema_version": 1})
    _note_skipped(vault, skip, turn_id)
    _drop_old_locks(vault)
    return len(items)


def _drop_old_locks(vault):
    """舊位置留下的空鎖檔（.system/<檔>.lock）沒人持有就清掉（#110 裁定 23 #4）。Windows 有人開著刪不掉；
    其他系統看不出有沒有人開著，只清超過殘留秒數的。"""
    import os
    import time
    from kb._lib import io as kio
    for p in (Path(vault) / machine.SYSTEM).glob("*.lock"):
        try:
            st = p.stat()
            if not p.is_file() or st.st_size or (os.name != "nt" and time.time() - st.st_mtime <= kio.STALE_LOCK_SECONDS):
                continue
            p.unlink()
        except OSError:
            pass  # 有人持有：留著


def note_skipped(vault, turn_id=None):
    """沒東西要搬時也看一次：舊位置又出現的、路上有捷徑的記待處理（#110 裁定 20 #8）。"""
    try:
        _note_skipped(vault, _movable(vault)[1], turn_id)
    except OSError:
        pass


def _note_skipped(vault, skip, turn_id):
    """捷徑的各記一條；舊版又寫的合成一條（列舊位置有哪些），舊位置空了就收掉（#110 裁定 21 #10）。"""
    stale = [rel for kind, rel in skip if kind == "stale"]
    todo = [("relocate:" + rel, LINKED_TEXT.format(rel=rel), {"rel": rel}) for kind, rel in skip if kind == "linked"]
    if stale:
        todo.append((STALE_KEY, STALE_TEXT.format(rels="、".join(stale)), {"rels": stale}))
    try:
        if todo and turn_id is None:
            from kb._lib import turn
            turn_id = turn.start(vault, None, "升級搬家")["turn"]
        for key, text, data in todo:
            pending_lib.add_lint(vault, key, text, data, turn_id, once=True, fp="、".join(data.get("rels") or [data.get("rel")]))
        if not stale and pending_lib._path(vault).exists():
            ids = [i["id"] for i in pending_lib.load(vault)["items"]
                   if i.get("kind") == "lint" and i.get("key") == STALE_KEY and i.get("status") == "open"]
            if ids:
                if turn_id is None:
                    from kb._lib import turn
                    turn_id = turn.start(vault, None, "升級搬家")["turn"]
                pending_lib.close_ids(vault, ids, pending_lib.LINT_GONE_HOW, turn_id)
    except Exception:  # noqa: BLE001  待處理寫不了不擋升級
        pass
