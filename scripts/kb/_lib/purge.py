"""kb folders purge 的本體（manage 第二版第 5 點，D-174）：客戶說「不想讓 AI 看到」的夾，排除後把殘留清乾淨。

那夾的條目怎麼找：hidden 排除後清冊條目已整筆拿掉，所以從目前清冊與 versions 裡全部 inventory.json 舊版，找位置在那夾底下的條目編號，
扣掉目前還 active 的（疑義第 6 條）。還有綜合卡的「整理到」引用那些卡就不清（Blocked，先重寫）。
清的範圍（spec 七項加疑義第 5 條）：
1. versions/*/files/ 裡那些檔案卡的每個舊版刪掉；
2. 同一處的綜合卡舊版，「整理到」引用那些卡的刪掉（含這一回合重寫前剛備的那份）；
3. 同一處的 inventory.json、pending.json、agenda.json、rulings.json、findings.json 舊版拿掉那些條目與卡編號後寫回；
   待處理.md、日程.md、裁示.md 舊版從同一回合改過的 JSON 重渲染（沒有同一回合的 JSON、內容又提到那夾的就刪掉）；
   總目錄.md 舊版拿掉連到那些卡的行；moves.jsonl 搬進搬出那夾的那一行兩頭的 uri 換「（已排除）」（之後退回遇到就整個不退）；
   manifest 那幾行 action 改 purged、path 換「（已排除）」（Stop 補記的「改了」才不會帶出卡名，疑義第 4 條）；
4. .system/temp/ 裡那些條目的轉出檔（<編號>.md、<編號>_p<N>.png），office 工作區裡同檔名的副本；
5. 目前的 pending.json 那些條目刪掉、agenda.json 從那些卡抽的推測條目刪掉（確認過的留著、拿掉出處卡）、
   rulings.json 掛那些卡的拿掉卡編號（只掛那些卡的標已收回）、findings.json 依據含那些卡的推算整條刪掉、
   entities.json 數字欄出處是那些卡的值清掉、old 裡那幾筆拿掉（記帳 1b；回合夾的 entities.json 舊版同一支）；
   （#65 起 money.json 與帳頁不碰：willy 不再讀；舊庫留著的帳不在清除範圍）
6. 工作日誌：changed 與 note 裡指到那夾的路徑換「（已排除）」，有指到的回合 result 整欄換掉，prompt 不動（journal.scrub）；
7. ledger.tsv 與 hook-errors.log 裡指到那夾的路徑換「（已排除）」。
（網頁對話的畫面紀錄跟工作日誌同一組字詞清，web_chat.scrub；沒清掉算在「工作日誌」那項。）
先改目前的狀態（備進這一回合），再清全部回合（含這一回合剛備的），最後是暫存、日誌與留痕。
第一輪修（測試報告）：範圍（卡編號、office 副本檔名的雜湊）第一次就記進那條排除（purge_ids、purge_names），
重跑照記下的清（舊版清過之後就算不出來了）；哪一項沒清掉（檔開著、鎖等不到）就留著 pending、回還剩什麼，全部清完才標完成、
拿掉記的範圍。遮罩只換完整路徑（uri、別名/相對、檔案索引/別名/相對、磁碟上的絕對路徑），前後都要是路徑的邊界，不做子字串。
"""
import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path

from kb._lib import agenda, card_base, cards, entities, findings, folder_rules, inventory, journal, ledger, pending, rulings, synthesis, turn
from kb._lib import sources as sources_lib
from kb._lib.io import FileLock, read_json, write_json_atomic, write_text_atomic
from kb._lib.paths import bare, decode_uri, long_path, normalize
from kb._lib import machine

PURGED = journal.PURGED_TEXT
TEMP_POSIX = ".system/temp"
OFFICE = "office"
_STOP = "\t\n\"'「」『』（）()，、。；"
_PNG = re.compile(r"^(?P<id>.+)_p\d+\.png$")


class Blocked(Exception):
    """還有綜合卡寫著那夾的內容：args[0] 是那些綜合卡的名稱清單。"""


def folder_uri(alias, spec):
    return f"file://{alias}/{spec}"


def _in_folder(uri, prefix):
    return inventory.uri_key(uri) == inventory.uri_key(prefix) or inventory._under(uri, prefix) is not None


def _is_reparse(path):
    """存在而且是連結或 junction；不存在回 False（只有 moves.jsonl、沒有 files/ 的回合夾照掃，第三輪修）。"""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & inventory.REPARSE_POINT)


def _version_dirs(vault):
    """versions 底下的回合夾；連結與 junction 跳過、不跟（第二輪修：跟進去會刪到庫外的檔）。"""
    root = machine.at(vault, turn.VERSIONS_REL)
    if not root.is_dir() or _is_reparse(root):
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not _is_reparse(p) and not _is_reparse(p / "files"))


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _loc_uris(entry):
    out = []
    for loc in entry.get("locations") or []:
        out.append(loc.get("uri", "") if isinstance(loc, dict) else str(loc))
    return out


def target(vault, alias, spec):
    """那夾的條目編號與原檔檔名：{"ids", "names"}。"""
    prefix = folder_uri(alias, spec)
    ids, names = set(), set()
    current = inventory.load(vault)["entries"]

    def take(entries):
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict):
                continue
            for uri in _loc_uris(e):
                if _in_folder(uri, prefix):
                    ids.add(e.get("id"))
                    names.add(uri.rpartition("/")[2])
    take(current)
    try:  # 流水檔的歷史：曾經在那夾、後來拿掉的條目（舊版備份不再整份複製，多人共用 1）
        from kb._lib import streams
        if streams.exists(vault, "inventory"):
            take(list(streams.load(vault, "inventory").records.values()))
            take([{"id": r.get("id"), "locations": r["set"]["locations"]} for r in streams.all_lines(vault, "inventory")
                  if isinstance(r.get("set"), dict) and isinstance(r["set"].get("locations"), list)])
    except (OSError, ValueError):
        pass
    for vdir in _version_dirs(vault):
        data = _read_json(turn.backup_file(vdir, inventory.INVENTORY_POSIX))
        if isinstance(data, dict):
            take(data.get("entries"))
    alive = {e.get("id") for e in current if e.get("status") == "active"}
    ids = {i for i in ids if isinstance(i, str) and i not in alive}
    return {"ids": ids, "names": {n for n in names if n}}


def name_hash(name):
    """office 副本檔名記雜湊，不把那夾的檔名寫進 sources.json。"""
    return hashlib.sha256(str(name).casefold().encode("utf-8")).hexdigest()[:16]


def _row(vault, alias, spec):
    """sources.json 裡那條排除（原始 dict）；沒有回 {}。"""
    for src in sources_lib.raw_owners(sources_lib.load_raw(vault)):
        if str(src.get("alias", "")).casefold() == alias.casefold():
            for ex in src.get("excludes") or []:
                if ex.get("spec") == spec:
                    return ex
    return {}


def scope(vault, alias, spec):
    """這次要清的範圍：算得出來的加上記在那條排除裡的。回 {"ids", "hashes"}。補清的（leftover）只認 leftover_ids。"""
    row = _row(vault, alias, spec)
    if row.get("leftover"):
        return {"ids": leftover_ids(vault, folder_uri(alias, spec), row.get("purge_ids") or []), "hashes": set()}
    got = target(vault, alias, spec)
    return {"ids": got["ids"] | _orphan_cards(vault, folder_uri(alias, spec)) | {i for i in row.get("purge_ids") or [] if isinstance(i, str)},
            "hashes": {name_hash(n) for n in got["names"]} | {h for h in row.get("purge_names") or [] if isinstance(h, str)}}


def _uris_in(uris, prefix):
    """檔頭「原檔」全在那夾（D-608：_長路徑/ 的卡不在那夾的卡夾底下，照原檔認；有一份在別夾的不算）。"""
    return isinstance(uris, list) and bool(uris) and all(isinstance(u, str) and _in_folder(u, prefix) for u in uris)


def _alive_ids(vault):
    """清冊裡 active 的編號；讀不到回 None（不知道哪些還在用，就不照原檔認孤兒，只靠編號與夾比對，跟改前一樣）。"""
    try:
        return {e.get("id") for e in inventory.load(vault)["entries"] if e.get("status") == "active"}
    except (OSError, ValueError):
        return None


def _orphan_cards(vault, prefix):
    """清冊已經沒有 active 條目、原檔全在那夾的現有卡的編號（清冊歷史沒記到的孤兒卡，不論放哪個夾）。"""
    alive = _alive_ids(vault)
    if alive is None:
        return set()
    try:
        groups = cards._scan_groups(vault)[0]
    except (OSError, ValueError):
        return set()
    return {cid for cid, group in groups.items()  # 同編號每張都全在那夾才算（有一張列了別夾就不動）
            if cid not in alive and all(_uris_in(c["front"].get("原檔"), prefix) for c in group)}


def leftover_ids(vault, prefix, recorded=()):
    """以前沒清乾淨的（D-614 裁定 9）：清冊沒有現行的那份、原檔全在那夾的卡，連只剩回合備份的；recorded 是上次記下、還沒清完的。
    現在那張卡列了別夾就不算。清冊讀不到丟例外：不知道哪些還在用，一份都不刪。"""
    alive = {e.get("id") for e in inventory.load(vault)["entries"] if e.get("status") == "active"}
    now, orphans = cards._scan_groups(vault)[0], _orphan_cards(vault, prefix)
    old = {front.get("編號") for vdir in _version_dirs(vault) for _f, front in _old_cards(vdir)
           if front and _uris_in(front.get("原檔"), prefix)}
    return orphans | {c for c in old | set(recorded) if isinstance(c, str) and c not in alive and c not in now}


def start_leftover(vault, alias, spec, turn_id):
    """補清開始：那條排除改回 pending、記 leftover（還原用的快照不刪，folders purge 接手時也一樣）。呼叫端持 sources.json 的鎖。"""
    def change(ex):
        ex["purge"], ex["leftover"] = sources_lib.PURGE_PENDING, True
        return True
    return _write_row(vault, alias, spec, turn_id, change)


def _write_row(vault, alias, spec, turn_id, change):
    """改那條排除（呼叫端持 sources.json 的鎖）：change(row) 回真才備份、寫。回有沒有寫。"""
    raw = sources_lib.load_raw(vault)
    for src in sources_lib.raw_owners(raw):
        if str(src.get("alias", "")).casefold() != alias.casefold():
            continue
        for ex in src.get("excludes") or []:
            if ex.get("spec") == spec and change(ex):
                turn.backup(vault, sources_lib.SOURCES_REL, turn_id)
                write_json_atomic(machine.at(vault, sources_lib.SOURCES_REL), raw)
                return True
    return False


def record_scope(vault, alias, spec, sc, turn_id):
    def change(ex):
        ids, names = sorted(sc["ids"]), sorted(sc["hashes"])
        if ex.get("purge_ids") == ids and ex.get("purge_names") == names:
            return False
        ex["purge_ids"], ex["purge_names"] = ids, names
        return True
    return _write_row(vault, alias, spec, turn_id, change)


def _refs(text, ids):
    """綜合卡檔頭「整理到」有沒有引用 ids。"""
    try:
        lines = cards.parse_front(text).get("整理到")
    except ValueError:
        return False
    return isinstance(lines, list) and any(str(x).split(" ")[0] in ids for x in lines)


def blocking(vault, ids):
    """目前還引用那些卡的綜合卡（名稱）。"""
    if not ids:
        return []
    try:
        data = entities.load(vault)
    except ValueError:
        data = {"entities": []}
    by_id = {e.get("id"): e for e in data["entities"]}
    out = []
    for eid, rels in sorted(entities.synthesis_files(vault).items()):
        for rel in rels:
            try:
                text = (machine.at(vault, rel)).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if _refs(text, ids):
                name = (by_id.get(eid) or {}).get("name") or rel.rsplit("/", 1)[-1][:-3]
                if name not in out:
                    out.append(name)
    return out


def _old_cards(vdir):
    """回合夾裡卡的舊版 [(檔, 檔頭)]：照原路徑存的與短代號存的（D-607）都看，不靠 manifest；檔頭壞的給 {}，讀不了的給 None。連結不跟。"""
    out = []
    for name in (cards.CARDS_DIR, turn.KEY_DIR):
        root = long_path(vdir / "files" / name)
        if _is_link(root):  # 不存在也是 True
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not _is_link(os.path.join(dirpath, d))]
            for n in sorted(filenames):
                if not n.lower().endswith(".md"):
                    continue
                f = Path(dirpath, n)
                try:
                    front = cards.parse_front(f.read_text(encoding="utf-8"))
                except OSError:
                    front = None
                except (ValueError, UnicodeDecodeError):
                    front = {}
                out.append((f, front))
    return out


def _titles(vault, ids):
    """那些卡的標題：目前的卡或回合備份裡的舊版（卡已經拿掉了）。"""
    out = {}
    for cid, group in cards._scan_groups(vault)[0].items():
        if cid in ids:
            out[cid] = cards._title(group[0])
    for vdir in _version_dirs(vault):
        for f, front in _old_cards(vdir):
            cid = (front or {}).get("編號")
            if cid in ids and cid not in out:
                title = front.get("標題")
                out[cid] = title if isinstance(title, str) and "（填" not in title else f.stem
    return out


def pending_detail(vault, alias, spec):
    """cards todo 的 purge_pending 一項：要重寫的綜合卡（名稱、路徑、引用了哪幾張那夾的卡與標題）。只讀。"""
    ids = scope(vault, alias, spec)["ids"]
    titles = _titles(vault, ids) if ids else {}
    try:
        data = entities.load(vault)
    except ValueError:
        data = {"entities": []}
    by_id = {e.get("id"): e for e in data["entities"]}
    rows = []
    for eid, rels in sorted(entities.synthesis_files(vault).items()):
        for rel in rels:
            try:
                lines = cards.parse_front((machine.at(vault, rel)).read_text(encoding="utf-8")).get("整理到")
            except (OSError, ValueError, UnicodeDecodeError):
                continue
            hit = [str(x).split(" ")[0] for x in lines or [] if str(x).split(" ")[0] in ids] if isinstance(lines, list) else []
            if hit:
                name = (by_id.get(eid) or {}).get("name") or rel.rsplit("/", 1)[-1][:-3]
                rows.append({"name": name, "path": rel, "cards": [{"id": c, "title": titles.get(c)} for c in hit]})
    return {"name": f"{alias}/{spec}", "alias": alias, "spec": spec, "synthesis": rows}


def masker(vault, alias, spec, root):
    """回 mask(text)：指到那夾的完整路徑（uri、別名/相對、檔案索引/別名/相對、磁碟上的絕對路徑，兩種斜線、大小寫不分）
    連同後面的檔名換「（已排除）」。前面要是開頭或分隔的字、後面要是結尾或路徑分隔，不換子字串（第一輪修）。"""
    forms = {folder_uri(alias, spec), f"{alias}/{spec}", f"{cards.CARDS_DIR}/{alias}/{spec}", str(root)}
    try:
        real = os.path.realpath(str(root))
        forms |= {real, real.replace("\\", "/"), real.replace("/", "\\")}
    except (OSError, ValueError):
        pass
    forms |= {f.replace("/", "\\") for f in list(forms) if not f.startswith("file://")}
    forms = sorted((f for f in forms if f), key=len, reverse=True)
    stop = re.escape(_STOP)
    # 都是含分隔符的完整路徑：左邊不看邊界（「已搬好：客戶案件/私人/…」也要遮，第二輪修），右邊要是結尾或路徑分隔
    rx = re.compile("(?:" + "|".join(re.escape(f) for f in forms)
                    + rf")(?=$|[/\\{stop}\s])(?:[/\\][^{stop}]*)?", re.IGNORECASE)

    def mask(text):
        if not isinstance(text, str):
            return text
        return rx.sub(PURGED, text)
    return mask


# ---------- 拿掉 ids（目前的狀態檔與舊版共用） ----------

def drop_inventory(data, ids, prefix):
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return False
    keep, changed = [], False
    for e in data["entries"]:
        if isinstance(e, dict) and e.get("id") in ids:
            changed = True
            continue
        if isinstance(e, dict) and any(_in_folder(u, prefix) for u in _loc_uris(e)):
            e["locations"] = [loc for loc in e.get("locations") or []
                              if not _in_folder(loc.get("uri", "") if isinstance(loc, dict) else str(loc), prefix)]
            changed = True
            if not e["locations"]:
                continue
        keep.append(e)
    data["entries"] = keep
    return changed


def _item_ids(item):
    """這件待處理提到的檔：file_ids，加上 data.ids（一件講好幾份 Excel 的不帶 file_ids，excel_misread）。"""
    more = (item.get("data") or {}).get("ids") if isinstance(item.get("data"), dict) else None
    return set(item.get("file_ids") or []) | {i for i in (more if isinstance(more, list) else []) if isinstance(i, str)}


def drop_pending(data, ids):
    """提到那些檔的待處理整件拿掉；一件講好幾份、她答過的只拿掉那幾份（答過的紀錄沒了，下次健檢會再問一次）。回動到幾件。"""
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return 0
    keep, n = [], 0
    for i in data["items"]:
        if isinstance(i, dict) and _item_ids(i) & ids:
            n += 1
            rest = [x for x in (i.get("data") or {}).get("ids") or [] if x not in ids]
            if i.get("status") == "open" or not rest or set(i.get("file_ids") or []) & ids:
                continue
            i["data"] = dict(i["data"], ids=rest)
            i["text"] = str(i.get("text") or "").partition("（")[0]  # 檔名都列在括號裡；檔名自己也可能有括號，從第一個切
        keep.append(i)
    data["items"] = keep
    return n


def drop_agenda(data, ids, turn_id=None):
    """清掉的清冊編號：來源卡的推測條目拿掉、其他斷 origin；提議拿掉；掛的相關文件（docs，#88）拿掉，有 turn_id（現在那份）記一筆程式的歷程。"""
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return False
    keep, changed = [], False
    for it in data["items"]:
        origin = it.get("origin") if isinstance(it, dict) else None
        if isinstance(origin, dict) and origin.get("card") in ids:
            changed = True
            if it.get("source") == "inferred":
                continue
            it["origin"] = None
        prop = it.get("proposal") if isinstance(it, dict) else None
        if isinstance(prop, dict) and prop.get("card") in ids:
            it.pop("proposal", None)
            changed = True
        docs = it.get("docs") if isinstance(it, dict) else None
        if isinstance(docs, list) and any(isinstance(d, str) and d in ids for d in docs):
            gone = [d for d in docs if d in ids]
            rest = [d for d in docs if d not in ids]
            if rest:
                it["docs"] = rest
            else:
                it.pop("docs", None)
            if turn_id is not None:
                agenda._log(it, "文件 " + " ".join(f"-{d}" for d in gone), "program", turn_id)
            changed = True
        keep.append(it)
    gone = {it.get("id") for it in data["items"] if isinstance(it, dict)} - {it.get("id") for it in keep if isinstance(it, dict)}
    data["items"] = keep
    if gone and agenda.drop_links_to(data, gone, turn_id):  # #88 第 3 段：指向清掉那件的關係一起拿掉
        changed = True
    return changed


def drop_rulings(data, ids):
    if not isinstance(data, dict) or not isinstance(data.get("rulings"), list):
        return False
    changed = False
    for r in data["rulings"]:
        hooked = r.get("cards") or [] if isinstance(r, dict) else []
        left = [c for c in hooked if not (isinstance(c, dict) and c.get("id") in ids)]
        if len(left) == len(hooked):
            continue
        r["cards"], changed = left, True
        if not left and not r.get("entities") and r.get("status") == "active":
            r["status"], r["revoked"] = "revoked", date.today().isoformat()
    return changed


def drop_findings(data, ids):
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        return 0
    before = len(data["findings"])
    data["findings"] = [c for c in data["findings"]
                        if not (isinstance(c, dict) and {b.get("id") for b in c.get("basis") or [] if isinstance(b, dict)} & ids)]
    return before - len(data["findings"])


def drop_entity_fields(data, ids):
    """實體的數字欄（記帳 1b 第 9 點）：值的出處卡是那些卡的，值清掉（null）；old 裡出處是那些卡的那幾筆拿掉。回有沒有改。"""
    if not isinstance(data, dict) or not isinstance(data.get("entities"), list):
        return False
    changed = False
    for e in data["entities"]:
        if not isinstance(e, dict):
            continue
        for k, v in list(e.items()):
            if not (isinstance(k, str) and k.startswith(entities.FIELD_PREFIX) and isinstance(v, dict)):
                continue
            old = [o for o in v.get("old") or [] if not (isinstance(o, dict) and o.get("card") in ids)]
            new = dict(v, old=old)
            if v.get("card") in ids:
                new.update(value=None, card=None, doc_date=None, at=entities._now_stamp())
            if new != v:
                e[k] = new
                changed = True
    return changed


def _entity_fields(vault, ids, turn_id):
    """目前的實體清單：數字欄的出處卡在那夾的清掉（entities 的鎖、先備進這一回合）。"""
    with entities.lock(vault):
        data = entities.load(vault)
        if not drop_entity_fields(data, ids):
            return
        entities._save(vault, data, turn_id)


def _pending_md(data):
    with tempfile.TemporaryDirectory() as d:
        pending.render(d, data)
        return (machine.at(Path(d), pending.MD_POSIX)).read_text(encoding="utf-8")


# ---------- 清 ----------

def _left(counts, what, rel):
    """沒清掉的一份；路徑只給 --json（帶夾名與標題，正是她要藏的）。"""
    counts["left"][what] += 1
    counts.setdefault("paths", []).append(rel)


def _current_state(vault, ids, turn_id, counts, prefix):
    """第 5 點：目前的狀態檔（各自的鎖、先備進這一回合）；還在的檔案卡也拿掉。"""
    def p_change(items):
        n = folder_rules.purge_items(items, ids, lambda u: _in_folder(u, prefix))  # 資料夾規矩的先（D-642）：別的夾的提醒只拿掉那幾份
        data = {"items": items}
        n += drop_pending(data, ids)
        items[:] = data["items"]
        return n
    def f_change(data):
        before = {c.get("id") for c in data.get("findings") or [] if isinstance(c, dict)}
        n = drop_findings(data, ids)
        counts["finding_ids"] |= before - {c.get("id") for c in data["findings"] if isinstance(c, dict)}
        return n, bool(n)
    parts = ((pending.PENDING_POSIX, lambda: pending._edit(vault, turn_id, p_change)),
             (agenda.AGENDA_POSIX, lambda: agenda._mutate(vault, turn_id, lambda data: (None, drop_agenda(data, ids, turn_id)))),
             (rulings.RULINGS_POSIX, lambda: rulings._mutate(vault, turn_id, lambda data: (None, drop_rulings(data, ids)))),
             (findings.FINDINGS_POSIX, lambda: counts.__setitem__(
                 "findings", counts["findings"] + findings._mutate(vault, turn_id, f_change))),
             (entities.ENTITIES_POSIX, lambda: _entity_fields(vault, ids, turn_id)))
    for rel, act in parts:
        if (machine.at(vault, rel)).exists():
            try:
                act()
            except (OSError, ValueError):
                counts["left"]["state"] += 1
    groups, broken = cards._scan_groups(vault)
    removed = False
    for cid, group in groups.items():
        if cid in ids:
            for c in group:
                try:
                    cards.remove_card(vault, c["path"], turn_id)
                    removed = True
                except OSError:
                    _left(counts, "cards", c["path"])
                    counts.setdefault("stuck", set()).add(cid)  # 剛備的那份等一下會清掉，不可以因此算成拿掉了
            counts["card_ids"].add(cid)
    for b in broken:  # 讀不了的看不出是不是那夾的：不能算清完（D-614 裁定 8）
        if b.get("unread"):
            _left(counts, "unread", b["path"])
    if removed:
        try:
            cards.render_index(vault, turn_id)
        except (OSError, ValueError):
            counts["left"]["state"] += 1


def _folder_rules(vault, ids, prefix, turn_id, counts):
    """資料夾規矩（D-642）：規矩頁與這台的紀錄裡那夾的東西拿掉。回頁上她自己打的字還有幾處提到那個夾名（不動，只回報）。"""
    def inside(uri):
        return _in_folder(uri, prefix)
    try:
        folder_rules.purge_page(vault, inside, turn_id)
        folder_rules.purge_state_now(vault, ids, inside)
        return folder_rules.read(vault).mentions(folder_rules.last_name(prefix))
    except (OSError, ValueError):
        _left(counts, "state", folder_rules.PAGE_POSIX)
        return 0


def _mask_pending(items, mask, derived=(), gone=()):
    """待處理裡衍生的文字（lint 第二輪 T-25）：handedit 件 diff 的每行、健檢件的 text 照 mask 遮（derived 是從那夾抽出的字：
    日程原文、檔名，也換掉）；diff 裡指到這次拿掉的條目（gone：待處理、日程編號）的那幾行，與遮完只剩「（已排除）」的行拿掉。
    原地改，回有沒有改到。"""
    def scrub(text):
        out = mask(text) if isinstance(text, str) else text
        for d in derived:
            if isinstance(out, str) and d and len(d) >= 2:
                out = out.replace(d, PURGED)
        return out

    def empty(line):
        return not re.sub(r"[\s\-。，、：；（）()「」\[\]x]|" + re.escape(PURGED), "", str(line or ""))
    changed = False
    for it in items:
        if not isinstance(it, dict):
            continue
        changed = folder_rules.scrub_item(it, scrub) or changed
        if it.get("kind") == "lint" and isinstance(it.get("text"), str):
            new = scrub(it["text"])
            if new != it["text"]:
                it["text"], changed = new, True
        diff = (it.get("data") or {}).get("diff") if it.get("kind") == "handedit" else None
        if not isinstance(diff, dict):
            continue
        for k in ("checked", "removed", "changed_date"):
            rows = []
            for row in diff.get(k) or []:
                if not isinstance(row, dict):
                    continue
                if row.get("id") in gone:
                    changed = True
                    continue
                line = scrub(row.get("line"))
                if line != row.get("line"):
                    changed = True
                if not empty(line):
                    rows.append(dict(row, line=line))
            diff[k] = rows
        other = [scrub(x) for x in diff.get("other") or []]
        if other != diff.get("other"):
            changed = True
        diff["other"] = [x for x in other if not empty(x)]
    return changed


def _lint_files(vault, ids, words, turn_id, counts, plain=None, derived=(), gone=(), folder=None):
    """lint 題（測試 T-8）：健檢與問法的新檔。推算封存檔拿掉掛那些卡的；口述封存檔、lint.json 的「替你做了」、set_aside.json 的問句、
    renders.json 的整理問題照字詞遮（編號、卡標題、那夾的路徑）；lint.json 的 synthesis_fix 拿掉那些卡的編號；她手改留下的那份
    （.system/handedits/）與健檢報告（系統/健檢報告/）整份照字詞遮。照字詞遮的不備進回合（清掉的本來就退不回，備了反而留下原文）；
    推算封存檔照狀態檔的做法備份，回合夾的舊版照 JSON_DROPS 拿掉。各自 try，寫不了的算進還剩的狀態檔。
    第二輪：待處理裡 handedit 件的每行與健檢件的文字也遮（T-25）；口述封存檔的原話用 plain（只遮編號與夾路徑，不照卡標題，
    恢復回來才不是壞句，T-31）；renders.json 自己讀寫，寫不了算沒清完（T-31）。"""
    from kb._lib import renders, statements
    from kb.lint import state as lint_state
    plain = plain or words

    def f_archive():
        p = machine.at(vault, findings.ARCHIVE_POSIX)
        if not p.exists():
            return
        with FileLock(p):
            data = findings.load_archive(vault)
            n = drop_findings(data, ids)
            if n:
                turn.backup(vault, findings.ARCHIVE_POSIX, turn_id)
                write_json_atomic(p, data)
                counts["findings"] += n

    def s_archive():
        p = machine.at(vault, statements.ARCHIVE_POSIX)
        if not p.exists():
            return
        with FileLock(p):
            data = statements.load_archive(vault)
            new = [dict(s, text=plain(s.get("text"))) for s in data["statements"]]
            if new != data["statements"]:
                write_json_atomic(p, dict(data, statements=new))

    def lint_json():
        if not lint_state.exists(vault):
            return

        def change(d):
            fixes = [dict(f, ids=[i for i in f.get("ids") or [] if i not in ids]) for f in d["synthesis_fix"]]
            done = [dict(x, text=words(x.get("text"))) for x in d["month_done"]]
            if (fixes, done) == (d["synthesis_fix"], d["month_done"]):
                return False
            d["synthesis_fix"], d["month_done"] = fixes, done
            return True
        lint_state.change(vault, change)

    def set_aside():
        from kb._lib import plan
        p = machine.at(vault, plan.SET_ASIDE_POSIX)
        if not p.exists():
            return
        with FileLock(p):
            keys = plan.set_aside_keys(vault)
            new = {k: dict(v, question=words(v.get("question"))) for k, v in keys.items()}
            if new != keys:
                write_json_atomic(p, {"schema_version": 1, "keys": new})

    dropped_pages = set()

    def renders_json():
        p = machine.at(vault, renders.RENDERS_POSIX)
        if not p.exists():
            return
        with FileLock(p):  # 自己讀寫（renders._edit 會吞寫入失敗，這裡要算進沒清完）
            data = renders.load(vault)
            bases = {}
            for k, v in data.get("bases", {}).items():
                masked = {"text": words(v.get("text")), "lines": [[words(ln), i] for ln, i in v.get("lines") or []]}
                if masked == v or k == pending.MD_POSIX:
                    bases[k] = masked  # 待處理.md 下一步會照遮過的重寫、重記
                # 日程、裁示的 bases 被遮過就拿掉：磁碟上的 md 沒重寫，下次手改比對照現在的資料重算（T-37）
            # 「你加的（還沒處理）」（Obsidian 首頁，#22，D-262）：文字或原句含那些字詞的整筆拿掉，那頁下面重寫
            carried = {}
            for rel, items in data.get("carried", {}).items():
                keep_items = [c for c in items if words(c.get("text")) == c.get("text") and words(c.get("orig") or "") == (c.get("orig") or "")]
                carried[rel] = keep_items
                if len(keep_items) != len(items):
                    dropped_pages.add(rel)
            new = dict(data, asks=[words(q) for q in data["asks"]], bases=bases, carried=carried)
            if new != data:
                write_json_atomic(p, new)

    def pending_texts():
        if not (machine.at(vault, pending.PENDING_POSIX)).exists():
            return
        # 沒改到也重寫一次：待處理.md 的「整理時要問你的」照遮過的寫
        pending._edit(vault, turn_id, lambda items: _mask_pending(items, words, derived, gone) or True)

    def carried_pages():
        # 拿掉了「你加的」的日程與裁示頁（待處理.md 上面 pending_texts 已經重寫）照新的重寫，不當成手改
        for rel in sorted(dropped_pages - {pending.MD_POSIX}):
            with renders.suppressed(rel):
                if rel == agenda.MD_POSIX:
                    agenda.render(vault, turn_id, hand={})
                elif rel == rulings.MD_POSIX:
                    rulings.render(vault, turn_id, hand={})

    def obsidian():
        _obsidian_traces(vault, ids, folder, counts)

    def texts():
        for folder in (machine.at(vault, renders.HANDEDITS_POSIX), machine.at(vault, "系統/健檢報告")):
            for f in sorted(folder.glob("*")) if folder.is_dir() else []:
                if f.is_file() and not _is_link(f):
                    _mask_file(f, words, counts)
    for step in (f_archive, s_archive, lint_json, set_aside, renders_json, pending_texts, carried_pages, obsidian, texts):
        try:
            step()
        except (OSError, ValueError):
            counts["left"]["state"] += 1


OBSIDIAN_WORKSPACE = ".obsidian/workspace.json"
OBSIDIAN_DATA = ".obsidian/plugins/wiki-with-willy/data.json"
OBSIDIAN_BOOKMARKS = ".obsidian/bookmarks.json"


def _obsidian_match(path, ids, folder, prefix=""):
    """workspace.json 裡記的檔案路徑是不是那些卡或那夾（檔案索引/<別名>/<夾>/ 底下）。
    prefix（#66 丙）：上層 vault 記的路徑是「<前綴>/<庫內路徑>」，只認這個前綴開頭的，去掉前綴再照庫內的判；別的一律不是。"""
    p = str(path or "").replace("\\", "/").casefold()
    if prefix:
        head = prefix.strip("/").casefold() + "/"
        if not p.startswith(head):
            return False
        p = p[len(head):]
    if folder is not None:
        base = f"檔案索引/{folder[0]}/{folder[1]}".replace("\\", "/").strip("/").casefold()
        if p == base or p.startswith(base + "/"):
            return True
    return any(p.endswith(f"-{str(i)[2:]}.md".casefold()) for i in ids if str(i).startswith("f-"))


def _prune_workspace(node, ids, folder, prefix=""):
    """分頁樹裡指到那些卡或那夾的葉子拿掉（state.file 或 state.state.file）；回 (新的節點或 None, 拿掉幾個)。"""
    if isinstance(node, list):
        out, n = [], 0
        for x in node:
            got, k = _prune_workspace(x, ids, folder, prefix)
            n += k
            if got is not None:
                out.append(got)
        return out, n
    if not isinstance(node, dict):
        return node, 0
    state = node.get("state") if isinstance(node.get("state"), dict) else {}
    inner = state.get("state") if isinstance(state.get("state"), dict) else {}
    if node.get("type") == "leaf" and any(_obsidian_match(f, ids, folder, prefix) for f in (state.get("file"), inner.get("file"))):
        return None, 1
    n, out = 0, dict(node)
    if isinstance(node.get("children"), list):
        out["children"], n = _prune_workspace(node["children"], ids, folder, prefix)
    return out, n


def _prune_bookmarks(items, ids, folder, prefix=""):
    """書籤清單：type 是 file／folder、path 指到那些卡或那夾的拿掉，群組（group）裡的也算；回 (新清單, 拿掉幾個)。"""
    out, n = [], 0
    for b in items:
        if isinstance(b, dict) and b.get("type") in ("file", "folder") and _obsidian_match(b.get("path"), ids, folder, prefix):
            n += 1
            continue
        if isinstance(b, dict) and isinstance(b.get("items"), list):
            inner, k = _prune_bookmarks(b["items"], ids, folder, prefix)
            n += k
            b = dict(b, items=inner) if k else b
        out.append(b)
    return out, n


def _drop_opened(holder, ids):
    """{"opened": [...]} 裡那些卡編號拿掉：回 (新的或原來那個, 拿掉幾筆)。形狀不對的不動。"""
    if not isinstance(holder, dict) or not isinstance(holder.get("opened"), list):
        return holder, 0
    kept = [o for o in holder["opened"] if not (isinstance(o, dict) and o.get("card") in ids)]
    n = len(holder["opened"]) - len(kept)
    return (dict(holder, opened=kept), n) if n else (holder, 0)


def _obsidian_traces(vault, ids, folder, counts):
    """Obsidian 的痕跡（Obsidian 首頁，#22，D-262、裁定 15）：.obsidian/workspace.json 的 lastOpenFiles 與 main／left／right 樹裡指到那些卡或那夾的
    項目拿掉；bookmarks.json（核心外掛「書籤」）指到那些卡或那夾的拿掉；外掛 data.json 的「最近」拿掉那些卡編號。
    讀不懂的整份不動、算沒清完（state）。沒有這些檔就略過。清了幾個記在 counts["obsidian"]，給成功句照實說。
    #66 丙（D-545）：知識庫在上層 vault 裡時，上層那三個檔再做一次——路徑只認「<前綴>/」開頭的，data.json 只動 roots[<前綴>]。"""
    from kb._lib import obsidian
    ids = set(ids)
    counts.setdefault("obsidian", {"workspace": 0, "bookmarks": 0, "recent": 0})
    _obsidian_traces_at(Path(vault), "", ids, folder, counts)
    outer = obsidian.outer_vault(vault)
    if outer is not None:
        _obsidian_traces_at(outer[0], outer[1], ids, folder, counts)


def _obsidian_traces_at(base, prefix, ids, folder, counts):
    """base 的 .obsidian/ 那三個檔清一次。prefix 空的是知識庫自己（data.json 清舊格式最上層的 opened 與新格式的 roots[""]）；
    不空的是上層 vault（路徑只認這個前綴開頭的、data.json 只清 roots[prefix]，別的知識庫與她自己的一律不動）。"""
    got = counts["obsidian"]
    ws = base / OBSIDIAN_WORKSPACE
    if ws.is_file():
        try:
            data = json.loads(ws.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("workspace.json 不是物件")
            new = dict(data)
            n = 0
            if isinstance(data.get("lastOpenFiles"), list):
                new["lastOpenFiles"] = [f for f in data["lastOpenFiles"] if not _obsidian_match(f, ids, folder, prefix)]
                n += len(data["lastOpenFiles"]) - len(new["lastOpenFiles"])
            for part in ("main", "left", "right"):
                if part in data:
                    new[part], k = _prune_workspace(data[part], ids, folder, prefix)
                    n += k
            if new != data:
                write_text_atomic(ws, json.dumps(new, ensure_ascii=False, indent=2) + "\n")
                got["workspace"] += n
        except (ValueError, OSError, UnicodeDecodeError):
            counts["left"]["state"] += 1
    bm = base / OBSIDIAN_BOOKMARKS
    if bm.is_file():
        try:
            data = json.loads(bm.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or (data.get("items") is not None and not isinstance(data["items"], list)):
                raise ValueError("bookmarks.json 格式不對")
            if isinstance(data.get("items"), list):
                items, n = _prune_bookmarks(data["items"], ids, folder, prefix)
                if n:
                    write_text_atomic(bm, json.dumps(dict(data, items=items), ensure_ascii=False, indent=2) + "\n")
                    got["bookmarks"] += n
        except (ValueError, OSError, UnicodeDecodeError):
            counts["left"]["state"] += 1
    dj = base / OBSIDIAN_DATA
    if dj.is_file():
        try:
            data = json.loads(dj.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("data.json 不是物件")
            new, n = (data, 0) if prefix else _drop_opened(data, ids)  # 舊格式：最上層的 opened（只有知識庫自己那份）
            roots = new.get("roots")
            if isinstance(roots, dict) and prefix in roots:  # 新格式（#66 乙）：roots[前綴]，知識庫自己那份的前綴是 ""
                one, k = _drop_opened(roots[prefix], ids)
                if k:
                    new = dict(new, roots=dict(roots, **{prefix: one}))
                    n += k
            if n:
                write_text_atomic(dj, json.dumps(new, ensure_ascii=False, indent=2) + "\n")
                got["recent"] += n
        except (ValueError, OSError, UnicodeDecodeError):
            counts["left"]["state"] += 1


def _derived(vault, ids, names=()):
    """拿掉之前先記（T-25、第三輪 T-33）：(從那些卡推測出的日程原文與那些檔的檔名, 會被拿掉的待處理與推測日程的編號)。
    names 是呼叫端在 exclude 那一刻從清冊取的檔名（之後清冊就沒有那些條目了）。確認過的日程只拿掉出處、條目留著，不算（T-37）。
    讀不到的那一類略過。"""
    words, gone = set(names or ()), set()
    try:
        for i in agenda.load(vault)["items"]:
            if isinstance(i, dict) and (i.get("origin") or {}).get("card") in ids and i.get("source") == "inferred":
                gone.add(i.get("id"))
                if i.get("text"):
                    words.add(str(i["text"]))
    except (OSError, ValueError):
        pass
    try:
        for i in pending.load(vault)["items"]:
            if _item_ids(i) & set(ids):
                gone.add(i.get("id"))
    except (OSError, ValueError):
        pass
    try:
        for e in inventory.load(vault)["entries"]:
            if e.get("id") in ids:
                words.update(str(loc.get("uri", "")).rsplit("/", 1)[-1] for loc in e.get("locations") or [] if isinstance(loc, dict))
    except (OSError, ValueError):
        pass
    return sorted(w for w in words if len(w) >= 3), gone


def record_derived(vault, alias, spec, ids, names, turn_id, undo=None):
    """exclude --kind hidden 記範圍那一刻順便記衍生文字與會拿掉的條目（T-33）：purge 重跑時條目已經拿掉，靠記下的。"""
    words, gone = _derived(vault, set(ids), names)
    record(vault, alias, spec, "words", words, turn_id, undo)
    record(vault, alias, spec, "gone", gone, turn_id, undo)


def derived_masker(words, derived):
    """words 之外，衍生文字（檔名、推測日程原文）也換「（已排除）」：現行檔與她手改的副本、健檢報告用（T-34；備份只換路徑）。"""
    derived = sorted({d for d in derived if d and len(d) >= 3}, key=len, reverse=True)

    def mask(text):
        out = words(text)
        if isinstance(out, str):
            for d in derived:
                out = out.replace(d, PURGED)
        return out
    return mask


def _drop_synced(vault, gone, turn_id, counts):
    """目前的綜合卡檔頭「整理到」拿掉指到清掉的卡與推算的行（第七輪：AI 照 todo 重寫時推算還在，清完就成了懸空的行）；
    改前備進回合（程式改的）。改不了算進還剩的狀態檔。"""
    if not gone:
        return
    for rels in entities.synthesis_files(vault).values():
        for rel in rels:
            p = machine.at(vault, rel)
            try:
                text = p.read_text(encoding="utf-8")
                lines = cards.parse_front(text).get("整理到")
            except ValueError:
                continue
            except (OSError, UnicodeDecodeError):
                counts["left"]["state"] += 1
                continue
            if not isinstance(lines, list):
                continue
            keep = [x for x in lines if str(x).split(" ")[0] not in gone]
            if len(keep) == len(lines):
                continue
            try:
                turn.backup(vault, rel, turn_id, by="program")
                write_text_atomic(p, synthesis.replace_front(text, {"整理到": keep}))
            except OSError:
                counts["left"]["state"] += 1


def _scrub_prompts(vault, words, keep, counts):
    """回合檔（turns/*.json）與回合夾的 turn.json：「問」提到那些卡的編號、標題、那夾路徑的整欄換「（已排除）」，note 照字詞換
    （第七輪）；keep 裡的回合（排除那一句、清那一句）不動。回合檔在它自己的鎖裡改。
    program_notes（kb 指令自帶的「做了」，#46）連 keep 的回合也照字詞換：那一句 Stop 時才寫進日誌，在清之後。"""
    targets = [(p, "state") for p in sorted((machine.at(vault, turn.TURNS_REL)).glob("*.json"))]
    targets += [(d / "turn.json", "backups") for d in _version_dirs(vault)]
    for p, kind in targets:
        if not p.is_file():
            continue
        try:
            with FileLock(p) if kind == "state" else contextlib.nullcontext():
                data = read_json(p)
                if not isinstance(data, dict):
                    continue
                new = dict(data)
                if isinstance(data.get("program_notes"), list):
                    new["program_notes"] = [words(str(x)) for x in data["program_notes"]]
                if {data.get("turn"), data.get("journal_turn")} & keep:
                    if new != data:
                        write_json_atomic(p, new)
                    continue
                head = data.get("prompt_head")
                if isinstance(head, str) and words(head) != head:
                    new["prompt_head"] = PURGED
                if isinstance(data.get("note"), str):
                    new["note"] = words(data["note"])
                if new != data:
                    write_json_atomic(p, new)
        except ValueError:
            continue
        except (OSError, UnicodeDecodeError):
            counts["left"][kind] += 1


def _is_synthesis(rel):
    parts = rel.split("/")
    return (len(parts) == 3 and parts[2].casefold().endswith(".md") and not parts[0].startswith(".")
            and parts[0].casefold() not in inventory.VAULT_RESERVED_DIRS)


def _card_front(path):
    try:
        return cards.parse_front(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _card_id(path):
    try:
        cid = cards.parse_front(path.read_text(encoding="utf-8")).get("編號")
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return cid if isinstance(cid, str) else None


def _drop_pending_all(data, ids, prefix):
    n = folder_rules.purge_items(data["items"], ids, lambda u: _in_folder(u, prefix)) if isinstance(data, dict) and isinstance(data.get("items"), list) else 0
    return bool(n + drop_pending(data, ids))


JSON_DROPS = {
    inventory.INVENTORY_POSIX: lambda data, ids, prefix: drop_inventory(data, ids, prefix),
    pending.PENDING_POSIX: lambda data, ids, prefix: _drop_pending_all(data, ids, prefix),
    folder_rules.STATE_POSIX: lambda data, ids, prefix: isinstance(data, dict) and folder_rules.purge_state(data, ids, lambda u: _in_folder(u, prefix)),
    agenda.AGENDA_POSIX: lambda data, ids, prefix: drop_agenda(data, ids),
    rulings.RULINGS_POSIX: lambda data, ids, prefix: drop_rulings(data, ids),
    findings.FINDINGS_POSIX: lambda data, ids, prefix: bool(drop_findings(data, ids)),
    findings.ARCHIVE_POSIX: lambda data, ids, prefix: bool(drop_findings(data, ids)),  # lint 題：推算封存檔（T-8）
    entities.ENTITIES_POSIX: lambda data, ids, prefix: drop_entity_fields(data, ids),  # 數字欄的出處卡（記帳 1b）
}


def _under_files(files, f):
    try:  # 解連結時帶前綴（深路徑才解得到底），比對時都拿掉
        real, base = (bare(os.path.realpath(long_path(p))) for p in (f, files))
    except (OSError, ValueError):
        return False
    return os.path.normcase(real).startswith(os.path.normcase(base).rstrip("\\/") + os.sep)


def _there(f):
    """檔真的還在嗎；看不到（沒權限這類）丟 OSError，不當成不在（D-614 裁定 8）。"""
    try:
        os.lstat(long_path(f))
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _is_link(path):
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & inventory.REPARSE_POINT)


def _scrub_version(vault, vdir, ids, prefix, mask, counts):
    """一個回合夾；鎖等不到、寫不了的那幾份算進還剩的。"""
    try:
        _scrub_version_locked(vault, vdir, ids, prefix, mask, counts)
    except OSError:
        counts["left"]["backups"] += 1


def _scrub_version_locked(vault, vdir, ids, prefix, mask, counts):
    """一個回合夾：卡與綜合卡舊版刪、狀態檔舊版改寫、md 舊版重渲染、總目錄舊版拿掉那些行、manifest 標 purged、moves.jsonl 遮、
    writes.jsonl 拿掉那些行。
    每一份各自 try（寫不了的算進還剩的），manifest 不管中途怎樣都在最後寫（第二輪修：刪了檔、帳卻沒改，重跑就認不出來）。"""
    files = vdir / "files"
    manifest = vdir / "manifest.jsonl"
    shorts = {cards.short_id(i) for i in ids}
    with FileLock(manifest):
        try:
            lines = manifest.read_text(encoding="utf-8").splitlines() if manifest.is_file() else []
        except (OSError, UnicodeDecodeError):
            lines = []
        rows = []
        for ln in lines:
            try:
                rows.append(json.loads(ln) if ln.strip() else None)
            except ValueError:
                rows.append(None)
        state = {"dirty": False, "alive": _alive_ids(vault)}
        datas = {}
        try:
            _scrub_rows(vault, files, rows, ids, prefix, mask, counts, shorts, datas, state)
            _scrub_md(vault, files, rows, mask, counts, datas, state)
            _sweep(vdir, ids, prefix, counts, state["alive"])
        finally:
            for row in rows:  # 標成 purged 的不留短代號（是原路徑的雜湊，D-607）
                if isinstance(row, dict) and row.get("action") == "purged" and row.pop("key", None) is not None:
                    state["dirty"] = True
            if state["dirty"]:
                try:
                    write_text_atomic(manifest, "".join(
                        (json.dumps(row, ensure_ascii=False) if row is not None else ln) + "\n"
                        for row, ln in zip(rows, lines) if ln.strip()))
                except OSError:
                    counts["left"]["backups"] += 1
        _scrub_moves(vdir, prefix, counts)
        _scrub_writes(vdir, prefix, shorts, counts)
        _scrub_streams_rows(vdir, ids, counts)


def _sweep(vdir, ids, prefix, counts, alive):
    """manifest 沒有那一行、檔卻還在的卡舊版（以前看不到檔就標了 purged，D-614）：照檔頭認，條件同 _scrub_row。"""
    for f, front in _old_cards(vdir):
        if front is None:
            counts["left"]["backups"] += 1
            continue
        cid = front.get("編號")
        if not isinstance(cid, str) or not (cid in ids or (alive is not None and cid not in alive
                                                          and _uris_in(front.get("原檔"), prefix))):
            continue
        try:
            f.unlink()
        except OSError:
            counts["left"]["backups"] += 1
            continue
        counts["card_ids"].add(cid)
        counts["backups"] += 1


def _scrub_streams_rows(vdir, ids, counts):
    """回合夾的 streams.jsonl（多人共用 1，只記 {kind, id, seq}）：筆的編號是那些卡的整行拿掉。"""
    p = vdir / "streams.jsonl"
    if not p.is_file():
        return
    try:
        keep, dropped = [], False
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(ln)
            except ValueError:
                row = None
            if isinstance(row, dict) and row.get("id") in ids:
                dropped = True
                continue
            keep.append(ln)
        if dropped:
            write_text_atomic(p, "".join(ln + "\n" for ln in keep))
    except OSError:
        counts["left"]["backups"] += 1


def _scrub_writes(vdir, prefix, shorts, counts):
    """writes.jsonl（#20 裁定 13，同回合同路徑再寫的時間）：路徑是那些卡或在那夾的卡夾底下的那一行整行拿掉
    （只是時間紀錄，不留遮過的版本；寫入備份只記知識庫裡的檔，來源夾的原檔不會在這裡）。拿 manifest 鎖的呼叫端叫。"""
    try:
        path = vdir / "writes.jsonl"
        if not path.is_file():
            return
        card_dir = _purged_card_dir(prefix)
        text = path.read_text(encoding="utf-8")
        out = []
        for ln in text.splitlines():
            try:
                row = json.loads(ln)
            except ValueError:
                out.append(ln)
                continue
            rel = row.get("path") if isinstance(row, dict) else None
            if isinstance(rel, str) and _purged_card(rel, shorts, card_dir):
                continue
            out.append(ln)
        new = "".join(x + "\n" for x in out)
        if new != text:
            write_text_atomic(path, new)
    except (OSError, UnicodeDecodeError):
        counts["left"]["backups"] += 1


_NODE = re.compile(r"^( *)- (.*?)\r?\n?$")
_LINK = re.compile(r"^(?:[^\s\[]+ )?\[")  # 連結行：前面可以有一個種類圖示（放寬丙 8）


def _drop_index_node(lines, path):
    """總目錄（巢狀清單，兩個空白一層）裡那夾的樹節點連同底下全部拿掉（第三輪修：「 - 私人」那行也帶夾名）。"""
    want = [p.casefold() for p in path]
    out, stack, skip_at = [], [], None
    for ln in lines:
        m = _NODE.match(ln)
        if not m:
            skip_at = None
            out.append(ln)
            continue
        depth = len(m.group(1)) // 2
        if skip_at is not None:
            if depth > skip_at:
                continue
            skip_at = None
        del stack[depth:]
        label = m.group(2)
        stack.append(label.casefold())
        if not _LINK.match(label) and stack == want:
            skip_at = depth
            continue
        out.append(ln)
    return out


def _drop_empty_nodes(lines):
    """拿掉卡之後空掉的夾節點（不是連結、底下沒有更深一層的行）。"""
    while True:
        out = []
        for i, ln in enumerate(lines):
            m = _NODE.match(ln)
            if m and not _LINK.match(m.group(2)):
                nxt = next((x for x in lines[i + 1:] if x.strip()), "")
                n = _NODE.match(nxt)
                if not n or len(n.group(1)) <= len(m.group(1)):
                    continue
            out.append(ln)
        if out == lines:
            return out
        lines = out


def _card_row(rel, shorts):
    """manifest 這行是那些卡的路徑嗎（檔已經不在了也認得：檔名結尾 -<短編號>.md）。"""
    return rel.startswith(cards.CARDS_DIR + "/") and any(rel.endswith(f"-{s}.md") for s in shorts)


def _purged_card_dir(prefix):
    """那夾的卡夾（小寫比對用）。"""
    alias, spec = inventory.split_uri(prefix)
    return f"{cards.CARDS_DIR}/{alias}/{spec}/".casefold()


def _purged_card(rel, shorts, card_dir):
    """這個路徑是那些卡，或在那夾的卡夾底下（manifest 與 writes.jsonl 共用）。"""
    return _card_row(rel, shorts) or rel.casefold().startswith(card_dir)


REPORT_PREFIX = "系統/健檢報告/"
LINT_STATE_POSIX = ".system/lint.json"


def _scrub_rows(vault, files, rows, ids, prefix, mask, counts, shorts, datas, state):
    card_dir = _purged_card_dir(prefix)
    for row in rows:
        if not isinstance(row, dict) or row.get("action") == "purged" or not isinstance(row.get("path"), str):
            continue
        rel = row["path"]
        f = turn.backup_file(files.parent, rel)  # 短代號存的也找得到（D-607）
        if not _under_files(files, f):
            continue  # 紀錄不信（B-080）：解出來不在這個回合的 files/ 底下就不碰
        if _purged_card(rel, shorts, card_dir):
            # 那些卡的每一行（create 也算）都換掉：路徑本身就帶夾名與卡標題（第三輪修）
            try:
                if _there(f):
                    cid = _card_id(f)
                    if cid in ids:
                        counts["card_ids"].add(cid)
                    f.unlink()
                    counts["backups"] += 1
            except OSError:
                _left(counts, "backups", rel)
                continue
            row["action"], row["path"] = "purged", PURGED
            state["dirty"] = True
            continue
        if rel.startswith(REPORT_PREFIX) or rel == LINT_STATE_POSIX or rel.startswith(".system/local/"):
            # 健檢報告與健檢紀錄的舊版：程式產生、隨時能重寫，逐字遮會弄壞備份，整份刪掉（小修一批裁定 6）
            try:
                if _there(f):
                    f.unlink()
                    counts["backups"] += 1
            except OSError:
                counts["left"]["backups"] += 1
                continue
            row["action"], row["path"] = "purged", PURGED
            state["dirty"] = True
            continue
        if not f.is_file():
            continue
        try:
            _scrub_row(row, rel, f, ids, prefix, counts, shorts, datas, state, mask)
        except (OSError, UnicodeDecodeError):
            counts["left"]["backups"] += 1


def _scrub_row(row, rel, f, ids, prefix, counts, shorts, datas, state, mask=None):
    """manifest 一行：那些卡的舊版、引用它們的綜合卡舊版刪掉並標 purged；狀態檔舊版拿掉那些條目；總目錄舊版拿掉那些行。"""
    gone = False
    if rel.startswith(cards.CARDS_DIR + "/") and rel.endswith(".md"):
        front = _card_front(f)
        cid = front.get("編號") if isinstance(front.get("編號"), str) else None
        alive = state.get("alive")
        if cid in ids or (cid and alive is not None and cid not in alive and _uris_in(front.get("原檔"), prefix)):  # 原檔全在那夾的孤兒舊版也算（D-608：_長路徑/）；還在用的卡（搬到別夾了）只換路徑
            counts["card_ids"].add(cid)
            gone = True
        elif mask is not None:  # 別張卡的舊版：「原檔」行等文字裡那夾的路徑換掉（第五輪；第六輪起只換路徑）
            _mask_file(f, mask, counts)
    elif _is_synthesis(rel):
        gone = _refs(f.read_text(encoding="utf-8"), ids)
    elif rel in JSON_DROPS:
        data = _read_json(f)
        datas[rel] = data
        dropped = data is not None and JSON_DROPS[rel](data, ids, prefix)
        if data is not None and rel == pending.PENDING_POSIX and mask is not None:  # 舊版待處理的衍生文字只換路徑（T-25）
            dropped = _mask_pending(data.get("items") or [], mask) or dropped
        if dropped:
            write_json_atomic(f, data)
            counts["backups"] += 1
    elif rel == folder_rules.PAGE_POSIX:
        text, enc = _read_any(f)
        if text is None:
            counts["undecodable"] += 1
            return
        new = folder_rules.Page(text).purge(lambda u: _in_folder(u, prefix)).text()
        new = mask(new) if mask is not None else new  # 舊版裡她自己打的字，寫到那夾路徑的照別的檔一樣遮
        if new != text:
            _write_enc(f, new, enc)
            counts["backups"] += 1
    elif rel == cards.INDEX_POSIX:
        text = f.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        alias, spec = inventory.split_uri(prefix)
        kept = _drop_index_node(lines, [alias] + spec.split("/"))
        kept = [ln for ln in kept if not any(f"-{s}.md)" in ln for s in shorts)]
        kept = _drop_empty_nodes(kept)
        if kept != lines:
            write_text_atomic(f, "".join(kept))
            counts["backups"] += 1
    elif mask is not None and rel != sources_lib.SOURCES_REL and f.suffix.casefold() in TEXT_SUFFIXES \
            and not any(rel == md for _j, md, _r in MD_RENDERS):
        # 別的檔的舊版（其他文字檔）：文字裡那夾的路徑換掉；字詞（編號、標題）只套工作日誌（第六輪）
        _mask_file(f, mask, counts)
    if gone:
        f.unlink()
        row["action"], row["path"] = "purged", PURGED
        counts["backups"] += 1
        state["dirty"] = True


MD_RENDERS = ((pending.PENDING_POSIX, pending.MD_POSIX, lambda vault, data: _pending_md(data)),
              (agenda.AGENDA_POSIX, agenda.MD_POSIX, lambda vault, data: agenda.render_text(vault, data)),
              (rulings.RULINGS_POSIX, rulings.MD_POSIX,
               lambda vault, data: rulings.render_text(data, agenda.card_titles(vault))))


def _scrub_md(vault, files, rows, mask, counts, datas, state):
    """待處理.md、日程.md、裁示.md 的舊版：同一回合有 JSON 舊版就照改過的重渲染，沒有而內容指到那夾就刪掉、標 purged。"""
    for json_rel, md_rel, render in MD_RENDERS:
        md = turn.backup_file(files.parent, md_rel)
        if not _under_files(files, md) or not md.is_file():
            continue  # files/ 底下巢狀的 junction 不跟（第三輪修）
        try:
            _scrub_one_md(vault, md, md_rel, json_rel, render, rows, mask, counts, datas, state)
        except (OSError, UnicodeDecodeError):
            counts["left"]["backups"] += 1


def _scrub_one_md(vault, md, md_rel, json_rel, render, rows, mask, counts, datas, state):
    text = md.read_text(encoding="utf-8")
    data = datas.get(json_rel)
    if isinstance(data, dict):
        try:
            new = render(vault, data)
        except Exception:  # noqa: BLE001  舊版的 JSON 形狀不對：照下一條（提到就刪）
            new = None
        if new is not None:
            if new != text:
                write_text_atomic(md, new)
                counts["backups"] += 1
            return
    streamed = any(isinstance(r, dict) and r.get("path") == json_rel and r.get("stream") for r in rows)
    if streamed or mask(text) != text:  # 流水檔沒有整份舊版可重渲染（多人共用 1）：派生頁的舊版直接拿掉，退回後會重畫
        md.unlink()
        for row in rows:
            if isinstance(row, dict) and row.get("path") == md_rel:
                row["action"], row["path"] = "purged", PURGED
        counts["backups"] += 1
        state["dirty"] = True


def _scrub_moves(vdir, prefix, counts):
    try:
        moves = vdir / "moves.jsonl"
        if moves.is_file():
            text = moves.read_text(encoding="utf-8")
            out = []
            for ln in text.splitlines():
                try:
                    row = json.loads(ln)
                except ValueError:
                    out.append(ln)
                    continue
                if isinstance(row, dict) and any(isinstance(row.get(k), str) and _in_folder(row[k], prefix)
                                                 for k in ("from", "to")):
                    for k in ("from", "to"):  # 搬進搬出那夾的一行兩頭都遮：另一頭也帶著檔名
                        if row.get(k):
                            row[k] = PURGED
                out.append(json.dumps(row, ensure_ascii=False))
            new = "".join(x + "\n" for x in out)
            if new != text:
                write_text_atomic(moves, new)
    except (OSError, UnicodeDecodeError):
        counts["left"]["backups"] += 1


def _temp(vault, ids, hashes, counts):
    """.system/temp 的轉出檔與 office 工作區的同名副本（檔名照記的雜湊比）。刪不掉的算進還剩的。回刪了幾份。"""
    root = machine.at(vault, TEMP_POSIX)
    if not root.is_dir() or _is_link(root):
        return 0
    n = 0
    hits = []
    for p in root.iterdir():
        m = _PNG.match(p.name)
        stem = p.name[:-3] if p.name.endswith(".md") else (m.group("id") if m else None)
        if stem in ids and p.is_file():
            hits.append(p)
    office = root / OFFICE
    if office.is_dir() and not _is_link(office):
        for dirpath, dirnames, filenames in os.walk(long_path(office)):
            dirnames[:] = [d for d in dirnames if not _is_link(os.path.join(dirpath, d))]  # 連結與 junction 不跟
            hits += [Path(dirpath) / f for f in filenames if name_hash(f) in hashes]
    for p in hits:
        try:
            p.unlink()
            n += 1
        except OSError:
            counts["left"]["temp"] += 1
    return n


def _scrub_text(vault, rel, mask):
    """ledger.tsv、hook-errors.log：鎖住讀改寫（hook 追加時不掉行）。檔不在回 True；寫不了回 False。"""
    p = machine.at(vault, rel)
    if not p.exists():
        return True
    try:
        with FileLock(p):
            text = p.read_text(encoding="utf-8")
            new = "\n".join(mask(ln) for ln in text.split("\n"))
            if new != text:
                write_text_atomic(p, new)
    except (OSError, UnicodeDecodeError):
        return False
    return True


TEXT_SUFFIXES = (".md", ".txt", ".json", ".jsonl", ".tsv", ".csv")
PENDING_POSIX = ".system/purge-pending.json"  # 還沒清完的那幾條排除的卡標題（不寫進 sources.json，清完刪掉；第六輪）
# 一條記的東西：卡標題（第六輪）、排除那一句與清那一句的回合代號（「問」不換）、清掉的推算編號（「整理到」照拿掉；第七輪）
PENDING_KEYS = ("titles", "turns", "findings", "words", "gone")  # words、gone：衍生文字與會拿掉的條目（lint 第三輪 T-33）


def load_pending(vault):
    try:
        with open(machine.at(vault, PENDING_POSIX), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"schema_version": 1, "items": {}}
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {"schema_version": 1, "items": {}}
    return data


def recorded(vault, alias, spec, what="titles"):
    item = load_pending(vault)["items"].get(f"{alias}/{spec}") or {}
    return {t for t in item.get(what) or [] if isinstance(t, str)}


def recorded_titles(vault, alias, spec):
    return recorded(vault, alias, spec, "titles")


def record(vault, alias, spec, what, values, turn_id, undo=None):
    """記到那一條的 what（PENDING_KEYS 之一），跟範圍一起留到清完（重跑時卡、舊版、推算可能已經刪了，就取不到）。
    有變才備進回合、寫。"""
    data = load_pending(vault)
    key = f"{alias}/{spec}"
    item = data["items"].get(key) if isinstance(data["items"].get(key), dict) else {}
    have = set(item.get(what) or [])
    want = sorted(have | {v for v in values if v})
    if want == sorted(have) and key in data["items"]:
        return False
    data["items"][key] = dict(item, **{what: want})
    if undo is not None:
        undo.file(PENDING_POSIX)
    turn.backup(vault, PENDING_POSIX, turn_id)
    write_json_atomic(machine.at(vault, PENDING_POSIX), data)
    return True


def record_titles(vault, alias, spec, titles, turn_id, undo=None):
    return record(vault, alias, spec, "titles", titles, turn_id, undo)


def own_turns(vault):
    """對話裡這一句的回合代號與它在工作日誌那行的 key（退回自己這句時接著原回合）；終端機跑的（current.json 沒有 session_id
    或已答完）回空的，不讀 turn.current、不開新回合（第八輪）。"""
    try:
        cur = turn.now(vault)
    except (OSError, ValueError):
        return set()
    if not (cur and cur.get("session_id") and not cur.get("done") and cur.get("turn")):
        return set()
    return {cur["turn"], turn.journal_key(cur)}


def _strip_own(vdir, alias, spec):
    """回合夾裡 sources.json 與 purge-pending.json 的舊版：拿掉那條排除記的範圍（卡編號、檔名雜湊）與記的標題
    （第八輪：排除與清不在同一回合時，收尾前的舊版留著明碼標題與編號）。改不了丟 OSError。"""
    key = f"{alias}/{spec}"
    src = turn.backup_file(vdir, sources_lib.SOURCES_REL)
    data = _read_json(src) if src.is_file() else None
    if isinstance(data, dict):
        changed = False
        for s in data.get("sources") or []:
            if not isinstance(s, dict) or str(s.get("alias", "")).casefold() != alias.casefold():
                continue
            for ex in s.get("excludes") or []:
                if isinstance(ex, dict) and ex.get("spec") == spec:
                    for k in ("purge_ids", "purge_names"):
                        if k in ex:
                            ex.pop(k)
                            changed = True
        if changed:
            write_json_atomic(src, data)
    pend = turn.backup_file(vdir, PENDING_POSIX)
    data = _read_json(pend) if pend.is_file() else None
    if isinstance(data, dict) and isinstance(data.get("items"), dict) and key in data["items"]:
        data["items"].pop(key)
        write_json_atomic(pend, data)


def clear_titles(vault, alias, spec, turn_id):
    """清完：拿掉那一條；空了整個檔刪掉（先備進回合）。"""
    p = machine.at(vault, PENDING_POSIX)
    data = load_pending(vault)
    if data["items"].pop(f"{alias}/{spec}", None) is None:
        return
    if data["items"]:
        turn.backup(vault, PENDING_POSIX, turn_id)
        write_json_atomic(p, data)
    elif p.exists():
        turn.backup(vault, PENDING_POSIX, turn_id, action="delete")
        p.unlink()


def word_titles(vault, titles):
    """當字詞比的卡標題：3 字以上，而且不是設定檔的卡型名、不是實體的名稱或別名（第六輪：「報價單」「信義王」這種標題
    當字詞比會把無關的回合整欄換掉，這種只靠編號與路徑認）。"""
    from kb._lib import profile
    skip = set()
    try:
        prof = profile.load(vault) or {}
        skip |= {str(c.get("name", "")).casefold() for c in prof.get("card_types") or []}
    except ValueError:
        pass
    try:
        for e in entities.load(vault)["entities"]:
            skip |= {str(w).casefold() for w in [e.get("name")] + list(e.get("aliases") or []) if w}
    except ValueError:
        pass
    return {t for t in titles if t and len(t) >= TITLE_MIN and t.casefold() not in skip}


def _read_any(f):
    """先 UTF-8、再 cp950；都解不開回 (None, None)（第六輪：讀不懂的備份跳過，不算沒清完）。"""
    raw = f.read_bytes()
    for enc in ("utf-8", "cp950"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return None, None


def _write_enc(f, text, enc):
    if enc == "utf-8":
        write_text_atomic(f, text)
        return
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_bytes(text.encode(enc))
    os.replace(tmp, f)


def _mask_file(f, mask, counts):
    text, enc = _read_any(f)
    if text is None:
        counts["undecodable"] += 1
        return
    new = mask(text)
    if new != text:
        _write_enc(f, new, enc)
        counts["backups"] += 1
TITLE_MIN = 3  # 太短的標題（兩個字）當字詞比對會誤遮一大片，不比


def word_masker(path_mask, ids, titles):
    """路徑之外，那些卡的編號與卡標題也換「（已排除）」（第五輪：回答裡列了卡標題、編號的回合要認得出來）。"""
    words = sorted({i for i in ids if i} | {t for t in titles if t and len(t) >= TITLE_MIN}, key=len, reverse=True)
    wx = re.compile("|".join(re.escape(w) for w in words)) if words else None

    def mask(text):
        if not isinstance(text, str):
            return text
        out = path_mask(text)
        return wx.sub(PURGED, out) if wx else out
    return mask


LEFT_WORDS = (("cards", "卡 {n} 張刪不掉"), ("unread", "{n} 張卡現在打不開、看不出是不是那夾的"), ("state", "狀態檔 {n} 個"), ("backups", "備份 {n} 份"), ("temp", "暫存 {n} 份"),
              ("journal", "工作日誌 {n} 個月"), ("logs", "留痕 {n} 個"), ("snapshots", "還原用的快照 {n} 份"),
              ("active", "清冊裡還有 {n} 份那夾的檔是讀得到的"))


def snapshot_names(vault):
    folder = machine.at(vault, ".system/snapshots")
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _snapshots(vault, counts, keep=(), only=None):
    """備份還原與換電腦第 8 點：快照是整包 zip、裡面有那夾的卡，整包全刪（不對 zip 做文字遮罩）；客戶自己放在外面的備份程式不碰。
    keep 是這次還原拍的還原前快照（呼叫端確認拍的時候現在的 hidden 排除都已清完，裡面沒有那夾的東西）：跳過、不算刪。
    only 給了只刪這幾份（補清之後她說要刪的，D-614）。回刪掉幾份；刪不掉的算進 left（沒清完）。"""
    folder = machine.at(vault, ".system/snapshots")
    keep_names = {Path(k).name for k in keep}
    n = 0
    for p in sorted(folder.iterdir()) if folder.is_dir() else []:
        if p.name in keep_names or (only is not None and p.name not in only):
            continue
        try:
            if p.is_dir():
                shutil.rmtree(long_path(p))
            else:
                p.unlink()
            n += 1
        except OSError:
            counts["left"]["snapshots"] += 1
    return n


def left_words(left):
    return "、".join(w.format(n=left[k]) for k, w in LEFT_WORDS if left.get(k))


def remaining_text(left):
    return "還沒清完：" + left_words(left)


def next_step(left):
    """照實際原因說下一步，不一律叫她關檔（D-614 裁定 8）。"""
    out = []
    if left.get("unread"):
        out.append("打不開的可能被別的程式開著，稍後再清一次")
    if any(left.get(k) for k, _w in LEFT_WORDS if k not in ("unread", "active")):
        out.append("可能有檔開著，關掉後再清一次")
    if left.get("active"):
        out.append("先重掃一次再清")
    return "；".join(out)


def _active_inside(vault, alias, spec):
    """清冊裡位置全在那夾裡、卻還是 active 的條目數（排除對帳應該已經把它們拿掉或標 excluded；還有就不能說清完了，測試 T-1）。
    同一份內容在那夾以外還讀得到的（有別處的位置）不算。清冊讀不到當 0（別的步驟會報）。"""
    prefix = folder_uri(alias, spec)
    try:
        entries = inventory.load(vault)["entries"]
    except ValueError:
        return 0
    n = 0
    for e in entries:
        locs = [loc.get("uri", "") for loc in e.get("locations") or [] if isinstance(loc, dict)]
        if e.get("status") == "active" and locs and all(_in_folder(u, prefix) for u in locs):
            n += 1
    return n


def purge(vault, alias, spec, root, turn_id, keep_snapshots=()):
    from kb._lib import streams
    streams.hard_delete = True
    try:
        return _purge(vault, alias, spec, root, turn_id, keep_snapshots)
    finally:
        streams.hard_delete = False


def _purge(vault, alias, spec, root, turn_id, keep_snapshots=()):
    """清那夾的殘留（呼叫端持 sources.json 的鎖、已確認是 pending 的 hidden 排除）。還有綜合卡引用就丟 Blocked。
    先把範圍記進那條排除，再清；回 {"cards","backups","temp","journal","findings","remaining"}，remaining 有東西就是沒清完
    （呼叫端不標完成）；清冊裡那夾還有 active 的條目也算沒清完（active）。keep_snapshots：刪快照時跳過的（還原前快照）。"""
    leftover = bool(_row(vault, alias, spec).get("leftover"))
    sc = scope(vault, alias, spec)
    ids = sc["ids"]
    names_blocking = blocking(vault, ids)
    if names_blocking:
        record(vault, alias, spec, "turns", own_turns(vault), turn_id)  # 被擋的這一句也是清那一句（第八輪）
        raise Blocked(names_blocking)
    record_scope(vault, alias, spec, sc, turn_id)
    titles = recorded_titles(vault, alias, spec) | (set(_titles(vault, ids).values()) if ids else set())
    record_titles(vault, alias, spec, titles, turn_id)  # 重跑時卡與舊版已經刪了，標題靠記下的
    record(vault, alias, spec, "turns", own_turns(vault), turn_id)
    keep = recorded(vault, alias, spec, "turns")  # 排除那一句、清那一句：「問」不換
    counts = {"card_ids": set(), "finding_ids": set(), "backups": 0, "temp": 0, "journal": 0, "findings": 0,
              "undecodable": 0, "obsidian": {"workspace": 0, "bookmarks": 0, "recent": 0}, "left": {k: 0 for k, _w in LEFT_WORDS}}
    prefix = folder_uri(alias, spec)
    mask = masker(vault, alias, spec, root)  # 備份、ledger、hook-errors 只換路徑（第六輪）
    words = word_masker(mask, ids, word_titles(vault, titles))  # 工作日誌與回合檔的「問」、result、note 另比編號與標題
    derived, gone = _derived(vault, ids)  # 拿掉之前先記：健檢件的文字、手改的差異裡列了它們（T-25）
    derived = sorted(set(derived) | recorded(vault, alias, spec, "words"))  # exclude 那一刻記下的（T-33：那時清冊還有檔名）
    gone = set(gone) | recorded(vault, alias, spec, "gone")
    _current_state(vault, ids, turn_id, counts, prefix)
    mentions = _folder_rules(vault, ids, prefix, turn_id, counts)
    try:
        card_base.scrub(vault, lambda text: words(text) != text)  # 手改卡的基準存卡全文，提到那夾的洗掉（D-270 裁定 5 #6）
    except (OSError, ValueError):
        counts["left"]["state"] += 1
    _lint_files(vault, ids, derived_masker(words, derived), turn_id, counts, plain=word_masker(mask, ids, ()), derived=derived,
                gone=gone, folder=(alias, spec))
    record(vault, alias, spec, "findings", counts["finding_ids"], turn_id)
    _drop_synced(vault, set(ids) | recorded(vault, alias, spec, "findings"), turn_id, counts)
    for vdir in _version_dirs(vault):
        try:
            _strip_own(vdir, alias, spec)  # 先拿掉：遮路徑會把記的那條的鍵換掉，之後就認不出來
        except OSError:
            counts["left"]["backups"] += 1
        _scrub_version(vault, vdir, ids, prefix, mask, counts)
    _scrub_prompts(vault, words, keep, counts)
    counts["temp"] = _temp(vault, ids, sc["hashes"], counts)
    try:
        counts["journal"] = journal.scrub(vault, words, mention=lambda text: words(text) != text, keep=keep)
    except OSError:
        counts["left"]["journal"] += 1
    try:  # 網頁對話的畫面紀錄（#74 第 2 份，D-353）：同一組字詞
        from kb._lib import web_chat
        web_chat.scrub(vault, words, mention=lambda text: words(text) != text, keep=keep)
    except OSError:
        counts["left"]["journal"] += 1
    for rel in (ledger.LEDGER_REL, ledger.ERROR_LOG_REL):
        if not _scrub_text(vault, rel, mask):
            counts["left"]["logs"] += 1
    _scrub_streams(vault, words, counts)
    counts["left"]["active"] += _active_inside(vault, alias, spec)
    snapshots = 0 if leftover else _snapshots(vault, counts, keep_snapshots)  # 補清不自動刪快照：開一件讓她決定（D-614 裁定 9）
    return {"cards": len(counts["card_ids"] - counts.get("stuck", set())), "leftover": leftover,
            "snapshots_left": snapshot_names(vault) if leftover else [], "left_paths": counts.get("paths", []),
            "backups": counts["backups"], "temp": counts["temp"],
            "journal": counts["journal"], "findings": counts["findings"], "undecodable": counts["undecodable"],
            "obsidian": counts["obsidian"], "rule_mentions": mentions, "snapshots": snapshots, "history": (Path(vault) / ".git").exists(),
            "remaining": {k: v for k, v in counts["left"].items() if v},
            "local_left": machine.stranded(vault), "local_dir": str(machine.local_dir(vault))}  # 沒抄回庫裡的本機檔：這裡清不到（B-869）


def _scrub_streams(vault, mask, counts):
    """流水檔（多人共用 1）：這台自己的檔照字詞遮（別台的檔只有 git 改得動，不碰；git 歷史裡的舊版本這版不清）；
    快取刪掉、衍生副本從遮過的流水檔重算；遷移留下的舊 JSON 也遮。"""
    from kb._lib import streams
    root = Path(vault)
    quiet = {"undecodable": 0, "backups": 0}  # 流水檔遮字不算進「備份幾份」
    try:
        own = streams.machine_id(vault)
        for kind in streams.KINDS:
            streams.purge_tombstones(vault, kind)
        for f in sorted((root / streams.STREAMS_REL).glob(f"*/{own}.jsonl")):
            if f.parent.name in ("card_base", "entities", "agenda", "rulings", "findings", "set_aside", "money"):
                _mask_file(f, mask, quiet)  # 其他種類（清冊、待處理、口述、來源登記）各有自己的清法，不整檔遮
        legacy = machine.at(root, streams.LEGACY_REL)
        for f in sorted(legacy.rglob("*.json")) if legacy.is_dir() else []:
            _mask_file(f, mask, quiet)
        cache = machine.at(root, streams.LOCAL_REL) / "cache"
        for f in sorted(cache.glob("*")) if cache.is_dir() else []:
            f.unlink()
        for kind in streams.KINDS:
            if streams.exists(vault, kind):
                streams.load(vault, kind)  # 從遮過的流水檔重算快取與衍生副本
    except (OSError, ValueError):
        counts["left"]["state"] += 1


def mark_done(vault, alias, spec, turn_id):
    """全部清完：那條排除的 purge 改成今天、拿掉記的範圍（呼叫端持 sources.json 的鎖）；先備進回合。回有沒有寫。"""
    def change(ex):
        if ex.get("purge") != sources_lib.PURGE_PENDING:
            return False
        ex["purge"] = date.today().isoformat()
        ex.pop("leftover", None)
        ex.pop("purge_ids", None)
        ex.pop("purge_names", None)
        return True
    from kb._lib import streams
    streams.hard_delete = True  # 記的範圍（卡編號）拿掉，這台檔裡的舊行也不留
    try:
        done = _write_row(vault, alias, spec, turn_id, change)
    finally:
        streams.hard_delete = False
    clear_titles(vault, alias, spec, turn_id)
    # 收尾這兩步把改前的 sources.json（卡編號）與 purge-pending.json（標題）備進了這一回合：備份清理已經跑過，這裡再拿掉（第八輪）
    vdir = machine.at(vault, turn.VERSIONS_REL) / turn_id
    try:
        if vdir.is_dir():
            _strip_own(vdir, alias, spec)
    except OSError as e:
        ledger.log_error(vault, f"清完收尾的備份沒拿乾淨：{type(e).__name__}", source="purge")
    return done


def find(vault, sources, target_text, cwd):
    """purge 的對象：「別名/相對」的寫法或路徑，對到 sources 的一條排除。回 {"alias","spec","root","kind","purge"} 或 None。"""
    text = decode_uri(str(target_text).strip())
    if text.startswith("file://"):
        text = text[len("file://"):]
    text = text.replace("\\", "/").strip("/")
    for src in sources.exclude_owners():
        for ex in src["excludes"]:
            if f"{src['alias']}/{ex['spec']}".casefold() == text.casefold():
                return dict(ex, alias=src["alias"])
    path = normalize(str(target_text), str(cwd))
    for src in sources.exclude_owners():
        for ex in src["excludes"]:
            if ex["root"] == path:
                return dict(ex, alias=src["alias"])
    return None
