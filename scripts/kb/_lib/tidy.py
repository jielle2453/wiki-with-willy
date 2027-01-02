"""筆記清乾淨（kb cards tidy 的本體，D-639）：原檔早就刪了的舊卡、一檔兩卡。

plan 只讀，回 {"stale","twins","left"}；apply 照 plan 重算一次再做，整段在清冊的鎖裡，中途出錯全部還原（entities._guarded）。
stale：清冊 deleted、superseded 還有卡的；每個位置都確定不用留（檔不在，或已經有別筆 active 的卡代表它）才收，來源讀不到、檔還在的進 left。
twins：同一個路徑有兩筆以上 active 的卡。只有位置包含其他各筆全部位置的可以當留下的（裁定 5），再依序比：她手改過的、照現行內容做的、
  先登記的、編號小的——全用會同步的資料，每台算出來一樣。兩張以上手改過、沒有一筆包得住全部的、「不採用」只蓋到其中幾張的
  （裁定 9：併了會變成整份不採用，或把別信的當真）整組不動，進 left。
正在整理（還沒結束的批次）的一律不動（裁定 3）。
收掉重複的那張之前，出處全部改指留下的（各庫的 swap_cards）；出處原本記的指紋就對不上的只換編號，該提醒的照舊提醒（裁定 4）。
收掉那張掛的實體併進留下那張（裁定 6）、「卡讀錯了」的記號帶過去（裁定 8）；舊卡的檔還在、由另一張現行卡代表的，日程改接到那張（裁定 10）。
"""
import os
from pathlib import Path

from kb._lib import agenda, batches, card_base, cards, entities, findings, inventory, machine, pending, profile, renders, rulings, synthesis, turn
from kb._lib.io import FileLock, write_text_atomic
from kb._lib.paths import long_path, reach

GONE = ("deleted", "superseded")
NAMES_MAX = 10  # 問句與 todo 最多講幾個名字
CARRY = ("card_mode", "track", "credential_declined", "agenda_fp")  # 留下的那筆沒有才帶過去；archived 不帶（裁定 11），redo 見 _swap_inventory
DUP_HOW = "同一份檔的兩份筆記併成一份"


# ---------- 列 ----------

def spot(vault, sources, uri):
    """這個位置：there（檔還在）、gone（不在）、offline（來源夾在這台讀不到，不能說檔不在）。"""
    alias, _rel = inventory.split_uri(uri)
    path = inventory.path_of(vault, sources, uri)
    if path is None:
        return "offline"
    root = Path(path).anchor if alias == "" else inventory.path_of(vault, sources, f"file://{alias}")
    try:
        if root is None:
            return "offline"
        with os.scandir(long_path(root)):
            pass
        os.lstat(long_path(path))
        return "there"
    except (FileNotFoundError, NotADirectoryError):
        return "gone" if os.path.isdir(long_path(root)) else "offline"
    except OSError:
        return "offline"


def _keys(entry):
    return {inventory.uri_key(loc["uri"]) for loc in entry.get("locations") or [] if inventory.is_file_uri(loc.get("uri") or "")}


def _uris(entry, group):
    """這一筆的檔的位置；掃描標 superseded 時位置會清空，改看卡檔頭的「原檔」。"""
    return ([loc["uri"] for loc in entry.get("locations") or [] if inventory.is_file_uri(loc.get("uri") or "")]
            or [u for u in group[0]["front"].get("原檔") or [] if isinstance(u, str) and inventory.is_file_uri(u)])


def _busy(vault):
    """還沒結束的批次裡的卡編號（日程的批次算它的出處卡）；batches.json 讀不懂回 None：當成全部都在做，不冒險。"""
    try:
        data = batches.load(vault)
    except batches.Unreadable:
        return None
    now, minutes, agents = batches._now(), batches._minutes(vault), batches._agents(data)
    keys = {str(k) for b in data["batches"] if batches.live(b, now, minutes, agents) for k in b.get("items") or []}
    if any(k.startswith("a-") for k in keys):
        try:
            items = agenda.load(vault)["items"]
        except ValueError:
            return None
        for it in items:
            if it.get("id") in keys:
                keys |= {(it.get(f) or {}).get("card") for f in ("origin", "proposal") if isinstance(it.get(f), dict)}
    return keys


def _edited(vault, group, recs):
    """她手改過：內文跟基準不同，或改過之後 Claude 又寫了、還沒處理（基準的 pending）。recs 是整份基準，plan 整趟只讀一次（B-1043）。"""
    for c in group:
        if not card_base.in_sync(vault, c["path"], recs):
            return True
        pend = (recs.get(c["path"]) or {}).get("pending")
        if isinstance(pend, dict) and card_base.hunks(pend.get("before") or "", pend.get("after") or ""):  # 改回原樣的不算，同 card_base.edits
            return True
    return False


def _groups_of_twins(live, groups):
    """[(清冊條目, …)]：有卡的 active 條目裡，位置有重疊的收成一組（照編號排），只有一筆的不算。"""
    comps, owners = [], {}
    carded = [(e, _keys(e)) for e in sorted((e for e in live if e["id"] in groups and not inventory.is_link(e)), key=lambda e: e["id"])]
    for _e, keys in carded:
        for k in keys:
            owners[k] = owners.get(k, 0) + 1
    for e, keys in carded:
        if not any(owners[k] > 1 for k in keys):  # 絕大多數的檔只有一筆：先濾掉，大庫才不會兩兩比
            continue
        mine, rest = [(keys, [e])], []
        for c in comps:
            (mine if c[0] & keys else rest).append(c)
        comps = rest + [(set().union(*(c[0] for c in mine)), [x for c in mine for x in c[1]])]
    return [sorted(c[1], key=lambda e: e["id"]) for c in sorted(comps, key=lambda c: min(e["id"] for e in c[1])) if len(c[1]) > 1]


def plan(vault, sources, entries=None, groups=None):
    """回 {"stale": [{"id","path","title","uri","why","edited","replaced"}], "twins": [{"uri","keep":{"id","path","title"},"drop":{…}}],
    "left": [{"id","path","title","why"}]}；why 是 source_offline、file_exists、both_edited、other_places、ruled_out、busy。只讀。"""
    entries = inventory.load(vault)["entries"] if entries is None else entries
    groups = cards._scan_groups(vault)[0] if groups is None else groups
    out = {"stale": [], "twins": [], "left": []}
    live = [e for e in entries if e.get("status") == "active" and e.get("id")]
    old = sorted((e for e in entries if e.get("status") in GONE and e.get("id") in groups), key=lambda e: groups[e["id"]][0]["path"])
    pairs = _groups_of_twins(live, groups)
    if not old and not pairs:
        return out
    busy = _busy(vault)

    def brief(e):
        card = groups[e["id"]][0]
        return {"id": e["id"], "path": card["path"], "title": cards._title(card)}

    recs = None

    def edited(e):
        nonlocal recs
        recs = card_base.load(vault) if recs is None else recs  # 有要判斷的卡才讀
        return _edited(vault, groups[e["id"]], recs)

    def leave(e, why):
        out["left"].append(dict(brief(e), why=why))

    def at_work(es):
        return busy is None or any(e["id"] in busy for e in es)
    carded = {k for e in live if e["id"] in groups for k in _keys(e)}
    for e in old:
        uris = _uris(e, groups[e["id"]])
        spots = [spot(vault, sources, u) for u in uris]
        if at_work([e]):
            leave(e, "busy")
        elif "offline" in spots:
            leave(e, "source_offline")
        elif any(s == "there" and inventory.uri_key(u) not in carded for s, u in zip(spots, uris)):
            leave(e, "file_exists")  # 可能是誤標刪除：先整理一次，有新卡代表它了才收
        else:
            out["stale"].append(dict(brief(e), uri=uris[0] if uris else "", why=e["status"], edited=edited(e),
                                     replaced="there" in spots))  # 檔還在的走到這裡，一定有新的筆記代表它
    ruled = cards.ruled_out_ids(rulings.load(vault)) if pairs else set()
    for comp in pairs:
        hers = {e["id"] for e in comp if edited(e)}
        every = set().union(*(_keys(e) for e in comp))
        can = [e for e in comp if _keys(e) == every]
        why = ("busy" if at_work(comp) else "both_edited" if len(hers) > 1
               else "other_places" if not can or hers and not hers & {e["id"] for e in can}
               else "ruled_out" if 0 < sum(e["id"] in ruled for e in comp) < len(comp) else None)
        if why:
            for e in comp:
                leave(e, why)
            continue
        keep = min(can, key=lambda e: (e["id"] not in hers, cards.card_state(vault, e, groups[e["id"]][0]) is not None,
                                       str(e.get("first_seen") or "9"), e["id"]))
        out["twins"].extend({"uri": e["locations"][0]["uri"], "keep": brief(keep), "drop": brief(e)} for e in comp if e is not keep)
    return out


def _covers(vault, sources, entries, groups, stale):
    """{舊卡編號: 代表它的現行卡編號}（裁定 10）：照舊卡的位置順序，第一個檔還在、有現行卡的位置。檔真的都不在的不列。"""
    by_key, by_id = {}, {e.get("id"): e for e in entries}
    for e in sorted((e for e in entries if e.get("status") == "active" and e.get("id") in groups),
                    key=lambda e: (str(e.get("first_seen") or "9"), e["id"])):
        for k in _keys(e):
            by_key.setdefault(k, e["id"])
    out = {}
    for s in stale:
        for uri in _uris(by_id[s["id"]], groups[s["id"]]):
            if inventory.uri_key(uri) in by_key and spot(vault, sources, uri) == "there":
                out[s["id"]] = by_key[inventory.uri_key(uri)]
                break
    return out


def groups_n(got):
    """重複的有幾組（一組可能不只兩張）。"""
    return len({t["keep"]["id"] for t in got["twins"]})


def why_old(stale, replaced):
    """舊筆記為什麼可以清：「1 份原檔早就刪了、1 份已經有新的筆記」，是 0 的那半不講（裁定 20）；全部是原檔不在的回 None（照原本的句子）。"""
    if not replaced:
        return None
    return "、".join(([f"{stale - replaced} 份原檔早就刪了"] if stale > replaced else []) + [f"{replaced} 份已經有新的筆記"])


def summary(got):
    """給 todo 與問句：{"stale": 幾份, "twins": 幾組, "edited": 舊筆記裡她改過的幾份, "replaced": 原檔還在、已經有新筆記的幾份, "names": 最多 10 個標題（她改過的排前面）,
    "key": 收掉的編號清單的代號（先放著認這個）}。"""
    from kb._lib import plan as plan_lib
    kept = {t["keep"]["id"]: t["keep"]["title"] for t in got["twins"]}
    ids = sorted([s["id"] for s in got["stale"]] + [t["drop"]["id"] for t in got["twins"]])
    stale = sorted(got["stale"], key=lambda s: not s["edited"])
    return {"stale": len(stale), "twins": len(kept), "edited": sum(1 for s in stale if s["edited"]),
            "replaced": sum(1 for s in stale if s["replaced"]),
            "names": ([s["title"] for s in stale] + list(kept.values()))[:NAMES_MAX],
            "key": plan_lib._digest(",".join(ids)) if ids else ""}


# ---------- 收 ----------

def apply(vault, sources, turn_id, only=None):
    """照 plan 重算一次再做；only 給一個編號就只收那張舊卡（kb cards drop）。等不到鎖丟 TimeoutError，什麼都還沒動；
    中途出錯全部還原再丟回去。回 plan 的三鍵加 "changed"（給日誌）、"agenda_cancelled"、
    "agenda_alike"（可能重複、都留著的日程幾件，裁定 7）。
    鎖的順序：實體清單、清冊（entities 改名也是先拿實體清單再拿清冊）。"""
    with entities.lock(vault), FileLock(machine.at(vault, inventory.INVENTORY_POSIX)):
        groups = cards._scan_groups(vault)[0]
        entries = inventory.load(vault)["entries"]
        got = plan(vault, sources, entries, groups)
        if only is not None:
            got = {"stale": [s for s in got["stale"] if s["id"] == only], "twins": [], "left": [x for x in got["left"] if x["id"] == only]}
        got.update(changed=[], agenda_cancelled=[], agenda_alike=0)
        if got["stale"] or got["twins"]:
            covers = _covers(vault, sources, entries, groups, got["stale"])
            entities._guarded(vault, lambda undo: _do(vault, got, groups, covers, turn_id, undo))
    if got["twins"]:
        _copy_textcache(vault, got["twins"])
    if got["changed"]:
        agenda.safe_export(vault)
    return got


def _copy_textcache(vault, twins):
    """指路卡上次看過的文字（本機檔，不進回合）：留下的那筆接手成指路卡、自己沒有的才抄過去，不然下次改檔說不出改了什麼。
    收掉那筆的留著：退回上一版時還用得到。"""
    modes = {e.get("id"): e.get("card_mode") for e in inventory.load(vault)["entries"]}
    for t in twins:
        old, new = t["drop"]["id"], t["keep"]["id"]
        text = cards.read_textcache(vault, old)
        if text is not None and modes.get(new) == cards.POINTER and cards.read_textcache(vault, new) is None:
            try:
                cards.write_textcache(vault, new, text)
            except OSError:
                pass  # 寫不進去不影響已經做完的，下次改檔少一份差異而已


SNAPSHOT = (inventory.INVENTORY_POSIX, entities.ENTITIES_POSIX, agenda.AGENDA_POSIX, agenda.MD_POSIX, rulings.RULINGS_POSIX, rulings.MD_POSIX,
            findings.FINDINGS_POSIX, findings.ARCHIVE_POSIX, pending.PENDING_POSIX, pending.MD_POSIX, profile.PROFILE_POSIX, profile.MD_POSIX,
            card_base.BASE_POSIX, renders.RENDERS_POSIX, ".system/lint.json", cards.INDEX_POSIX)


def _do(vault, got, groups, covers, turn_id, undo):
    for rel in SNAPSHOT:
        undo.file(rel)
    changed = got["changed"]

    def note(*rels, action="modify"):
        changed.extend({"path": r, "action": action} for r in rels)

    def fp_of(cid):
        return agenda.card_fp(groups[cid][0]["front"])
    swap = {t["drop"]["id"]: {"id": t["keep"]["id"], "fp": fp_of(t["keep"]["id"]), "was": fp_of(t["drop"]["id"])} for t in got["twins"]}
    gone = [s["id"] for s in got["stale"]] + list(swap)
    touched = cards.entity_names_of([c for cid in gone + [m["id"] for m in swap.values()] for c in groups[cid]])
    current, fresh = (_current_cards(vault), findings.fresh_ids(vault)) if swap else (set(), set())
    if swap:
        by_id = {e.get("id"): e for e in inventory.load(vault)["entries"]}
        redo = {old for old in swap if cards.card_state(vault, by_id[old], groups[old][0]) == "redo"}  # 記號還有效的
        note(*_merge_mounts(vault, swap, groups, turn_id, undo))
        note(*synthesis.swap_cards(vault, swap, turn_id, undo))
        for store, rels in ((rulings, (rulings.RULINGS_POSIX, rulings.MD_POSIX)), (profile, (profile.PROFILE_POSIX, profile.MD_POSIX)),
                            (pending, (pending.PENDING_POSIX, pending.MD_POSIX))):
            if store.swap_cards(vault, swap, turn_id):
                note(*rels)
        if _swap_entities(vault, swap, turn_id):
            note(entities.ENTITIES_POSIX)
        _swap_lint(vault, swap)
    for s in got["stale"]:
        if pending.auto_done(vault, s["id"], "missing_file", "原檔刪了，舊筆記清掉了", turn_id):
            note(pending.PENDING_POSIX, pending.MD_POSIX)
    for cid in gone:
        for c in groups[cid]:  # 同編號多張一起拿掉
            undo.file(c["path"])
            cards.remove_card(vault, c["path"], turn_id)
            note(c["path"], action="delete")
    if swap:
        _swap_inventory(vault, swap, turn_id, redo, groups)
        note(inventory.INVENTORY_POSIX)
        changed.extend(cards.sync_fronts(vault, turn_id, ids={m["id"] for m in swap.values()}, undo=undo, locked=True))  # 帶過來的指路卡寫進檔頭
        if findings.swap_cards(vault, swap, turn_id, fresh):  # 卡與清冊都改好了才算：掛著的卡變了
            note(findings.FINDINGS_POSIX)
    cards.render_index(vault, turn_id)
    note(cards.INDEX_POSIX)
    data = entities.load(vault)
    hit = {e["id"] for e in (entities.find(data, n)[0] for n in touched) if e}  # 檔頭寫的可能是別名
    for e in data["entities"]:
        if e.get("type") and e.get("status") == "active" and (e["id"] in current or e["id"] in hit):
            undo.file(entities.card_rel(e, vault))
    note(*cards.refresh_synthesis(vault, touched, turn_id))
    late = sorted(current - _current_cards(vault)) if swap else []
    if late:  # 原本不用更新、只差這次換掉的卡：程式標成現行，不叫 AI 重寫
        note(*synthesis.mark_synced(vault, late, turn_id, keep_crlf=True)[0])
    # 日程放最後：條目的歷程只往後加（streams.APPEND_ONLY），前面出錯倒回時才不會留下沒做成的紀錄
    to = {old: swap[new]["id"] if new in swap else new for old, new in covers.items()}  # 代表它的那張這次也收掉：接到再留下的
    links = dict(swap, **{old: {"id": new, "fp": fp_of(new), "was": fp_of(old)} for old, new in to.items()})
    moved, got["agenda_alike"] = agenda.swap_cards(vault, links, turn_id) if links else (False, 0)
    for s in (s for s in got["stale"] if s["id"] not in covers):
        got["agenda_cancelled"] += agenda.cancel_from_card(vault, s["id"], turn_id)
    if moved or got["agenda_cancelled"]:
        note(agenda.AGENDA_POSIX, agenda.MD_POSIX)
    seen = set()
    changed[:] = [c for c in changed if not (c["path"] in seen or seen.add(c["path"]))]


def _current_cards(vault):
    """綜合卡沒有任何問題、不用更新的實體編號。"""
    data = entities.load(vault)
    mounts, prof, know, out = entities.mounts(vault, data), entities._profile(vault), synthesis.knowledge(vault), set()
    for e in data["entities"]:
        if entities.is_self(e) or not e.get("type") or e.get("status") != "active":
            continue
        rel = synthesis.card_rel(e, vault)
        try:
            text = reach(Path(vault) / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not synthesis.safe_problems(vault, rel, text, data, mounts, prof, know):
            out.add(e["id"])
    return out


def _swap_entities(vault, swap, turn_id):
    """實體清單裡的卡編號：狀態歷程的依據、舊庫留著的數字欄。呼叫端持有鎖。回有沒有改。"""
    data = entities.load(vault)
    new = [{k: inventory.swap_ids(v, swap) if k == "progress_history" or str(k).startswith(entities.FIELD_PREFIX) else v
            for k, v in e.items()} for e in data["entities"]]
    if new == data["entities"]:
        return False
    entities._save(vault, dict(data, entities=new), turn_id)
    return True


def _swap_lint(vault, swap):
    """健檢記的要更新綜合卡（這台的 lint.json，不進回合）：編號換掉。"""
    from kb.lint import state

    def fn(data):
        new = [dict(f, ids=inventory.swap_ids(f.get("ids") or [], swap)) for f in data["synthesis_fix"]]
        hit = new != data["synthesis_fix"]
        data["synthesis_fix"] = new
        return hit
    if state.exists(vault):
        state.change(vault, fn)


def _merge_mounts(vault, swap, groups, turn_id, undo):
    """收掉那張檔頭的 實體、提到 併進留下那張（裁定 6）：去掉重複，一邊主要、一邊提到算主要；只動檔頭，不算她手改。
    redo 記號跟著卡檔換。回改到的相對路徑。"""
    written, shas = [], {}
    for keep in dict.fromkeys(new["id"] for new in swap.values()):
        ids = [keep] + [old for old, new in swap.items() if new["id"] == keep]
        fronts = [c["front"] for i in ids for c in groups[i]]

        def names(key_, but=()):
            out = {entities.key(n): None for n in but}
            for n in (n for f in fronts for n in (f.get(key_) if isinstance(f.get(key_), list) else [])):
                out.setdefault(entities.key(n), n)
            return [n for n in out.values() if n]
        main = names("實體")
        mention = names("提到", main)
        for card in groups[keep]:  # 同編號多張的每張都寫：之後 cards sync 留哪張都不會少
            text = new = cards._read(vault, card["path"])
            if main != (card["front"].get("實體") or []):
                new = cards.rewrite_entities(new, main)
            if mention != (card["front"].get("提到") or []):
                new = (cards.rewrite_mentions(new, mention) if "提到" in card["front"]
                       else cards.set_front_value(new, "提到", f"[{', '.join(mention)}]"))
            if new == text:
                continue
            before = inventory.card_sha(vault, card["path"])
            undo.file(card["path"])
            turn.backup(vault, card["path"], turn_id, by="program")
            write_text_atomic(reach(Path(vault) / card["path"]), new)
            if card is groups[keep][0]:
                shas[keep] = (before, inventory.card_sha(vault, card["path"]))
            written.append(card["path"])
    inventory.follow_redo(vault, shas, turn_id, undo, locked=True)
    return written


def _swap_inventory(vault, swap, turn_id, redo, groups):
    """清冊：收掉的標 deleted、記 duplicate_of，選填欄留下的沒有才帶過去；別筆記的編號換掉。呼叫端持有鎖。
    redo：收掉那張標了「卡讀錯了」而且還有效的編號，記號換成留下那張現在的卡檔指紋（裁定 8；之後改檔頭由 sync_fronts 跟著換）。"""
    entries = inventory.load(vault)["entries"]
    by_id = {e.get("id"): e for e in entries}
    for old, new in swap.items():
        for k in CARRY:
            if k in by_id[old] and k not in by_id[new["id"]]:
                by_id[new["id"]][k] = by_id[old][k]
        if old in redo and cards.card_state(vault, by_id[new["id"]], groups[new["id"]][0]) != "redo":
            by_id[new["id"]].pop("redo_why", None)
            by_id[new["id"]].update({k: v for k, v in (("redo", inventory.card_sha(vault, groups[new["id"]][0]["path"])),
                                                       ("redo_why", by_id[old].get("redo_why"))) if v})
        if not by_id[old].get("archived"):  # 收掉的那筆是現行的：留下的也要是，不然這份檔就看不到了（裁定 11）
            by_id[new["id"]].pop("archived", None)
        by_id[old].update(status="deleted", duplicate_of=new["id"])
    for e in entries:
        for k in ("derived_from", "basis", "duplicate_of"):
            if k in e:
                e[k] = inventory.swap_ids(e[k], swap)
    turn.backup(vault, inventory.INVENTORY_POSIX, turn_id)
    inventory._write(vault, entries)
