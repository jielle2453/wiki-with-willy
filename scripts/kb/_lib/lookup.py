"""查一個實體（answer 第 1 點，D-153）：kb lookup 的本體，只讀。

照 entities.find 認名稱、別名與合併轉址，一次給齊回答要的材料：實體、綜合卡在哪、掛著的檔案卡（原檔改過或標了重做的
stale、不採用的 ruled_out）、有效口述、有效裁示（口述為準排前面，D-149）、有效推算（各帶 stale）、這個實體 open 的日程、
全庫還沒整理的份數（cards.unsorted，跟 kb cards todo 第一行同一個數）。
名稱沒登記（或已移除）：entity、synthesis 是 null，mentions 列標題或正文出現這個詞的檔案卡（最多 lookup_mentions_max 張，
mentions_total 是全部份數；比對用 entities.key，第一版的卡也找得到）。
D-616：mentions 每張帶 cards 那幾欄加 where、open（原檔在這台哪裡），不用再查一輪；agenda 是內文有這個詞的未結日程（帶 match）。
照名字找的程式分不出是不是同一個對象：兩張以上帶 note。照簡稱查（partial）時，提到問的字、不在那個實體底下的
另外放：卡 elsewhere、日程 elsewhere_agenda、製作中的檔 elsewhere_in_progress。卡的對象有只掛實體的口述為準時，那張卡帶 entity_rulings（不一定是講這份，所以不併進 rulings）。
狀態檔不在當空的；壞了丟 ValueError（帶檔名）。不寫任何檔。
放寬丙：cards 每張多 archived（清冊封存的排後面）、卡上有口述為準裁示的多 rulings；實體封存了頂層 archived 是 true。
tags（標籤字典第四節第 6 點）：實體清單的標籤正本 [{"field","words"}]，照第八節的順序（D-505：沒有綜合卡的也有）；沒標過是空的。
#65 拿掉記帳：不再回 fields、money、owed_to（數字欄與帳都拿掉了；她講到的錢在口述裡）。
D-645：沒登記時 statements 是文字提到問的字的口述（statements.matching，每條多 entities），多 statements_total；照簡稱查時不在它名下、
提到那個字的另放 elsewhere_statements、elsewhere_statements_total，沒有就不帶。
D-648：有 cards、mentions 或 elsewhere 時多 unsorted_files（像是同一件事、還沒整理的檔，unsorted.related），沒有就不帶。
D-650：帶出來的名字有 AI 猜的、還沒跟她確認的，多 unsure [{"name","unsure"}]，沒有就不帶。
推算 stale 的那筆 text 是 null、多 redo「依據變了，要用就重算：<how>」（B-100）；findings.brief 不動，綜合卡待辦要原文。
"""
from pathlib import Path

from kb._lib import card_index, config, entities, profile

NOTHING = "沒有登記這個名稱，也沒有卡提到它"
UNLINKED = "卡還沒連到這個名字：照 mentions 那幾張卡答，不說沒有卡"  # 情境測試第 21 項（answer skill 字數滿了，指示放在回傳）
SAME_NAME = ("這幾張是照名字找到的，程式分不出是不是同一個對象。逐張看標題與原檔在哪個夾：看得出是同一個就照答；看不出、而且答案會因此不同，"
             "先問她是哪一個（說「我找到兩個名字很像的：甲、乙，你問哪一個？」這類）；不要把不同對象的數字合在一起。"
             "對她不說「字面」「登記」「實體」，不念卡的位置與編號。")  # D-616
IN_TEXT = "內文有這個詞"
REDO = "依據變了，要用就重算："


def _brief_entity(vault, e, prof):
    from kb._lib import synthesis
    return {"name": e["name"], "type": e.get("type"), "category": synthesis.category_text(prof, e.get("type")),
            "self": entities.is_self(e), "aliases": list(e.get("aliases") or []),
            "progress": e.get("progress") if e.get("progress") and entities.is_matter(vault, e) else None} | _colleague(vault, e)


def _colleague(vault, e):
    """情境修整 44：多人時第五節的其他成員是同事，不是「你自己」；這台的人、公司、單人照舊。"""
    from kb._lib import people
    if not entities.is_self(e):
        return {}
    mine = people.me(vault)
    member = people.member_of(vault, e["name"]) if mine else None
    return {"self": False, "colleague": True} if member and member != mine else {}


def _on_entity(name):
    k = entities.key(name)
    return lambda i: any(entities.key(n) == k for n in i.get("entities") or [])


def _in_text(word):
    k = entities.key(word)
    return lambda i: bool(k) and k in entities.key(str(i.get("text") or ""))


def _agenda(vault, name, wanted=None):
    from kb._lib import agenda
    wanted = wanted or _on_entity(name)
    items = [i for i in agenda.visible(vault, agenda.load(vault)["items"]) if i.get("status") == "open" and wanted(i)]  # 同事私人的不帶（B-868）
    items.sort(key=lambda i: (i.get("start") or i.get("date", ""), i.get("date", ""), i.get("time") or "", i.get("id", "")))
    out = []
    for i in items:
        row = {"id": i.get("id"), "kind": agenda.KIND_TEXT.get(i.get("kind"), i.get("kind")), "date": i.get("date"),
               "text": i.get("text"), "status": i.get("status")}
        for extra in ("start", "time"):
            if i.get(extra):
                row[extra] = i[extra]
        out.append(row)
    return out


def _body(text):
    lines = str(text).lstrip("﻿").splitlines()
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return "\n".join(lines[i + 1:])
    return ""


def mentions(vault, word):
    """標題或正文出現 word 的檔案卡（清冊 active 的）：[cards.card_brief 的欄位加 "where"]。排序同 kb find：標題有的在前、文件日期新的在前、封存的最後。"""
    from kb._lib import cards, rulings
    k = entities.key(word)
    if not k:
        return []
    by_title, by_body = [], []
    active = cards.active_cards(vault)  # 先讀卡（卡片索引在這裡跟上，#57），再問內文
    hits = card_index.body_hits(vault, [k])
    ruled_out = cards.ruled_out_ids(rulings.load(vault))

    def row(entry, card, where):
        return dict(cards.card_brief(vault, entry, card, ruled_out), where=where)
    for entry, card in active:
        if k in entities.key(cards._title(card)):
            by_title.append(row(entry, card, "標題"))
            continue
        if hits is not None:
            if card["path"] in hits[k]:
                by_body.append(row(entry, card, "正文"))
            continue
        try:
            text = cards._read(vault, card["path"])
        except (OSError, UnicodeDecodeError):
            continue
        if k in entities.key(_body(text)):
            by_body.append(row(entry, card, "正文"))
    return sorted(cards.newest_first(by_title) + cards.newest_first(by_body), key=lambda c: c["archived"])


def _listed(vault, found):
    """前 lookup_mentions_max 張，各加 open：原檔在這台哪裡（同 kb lookup --id），找不到是 None；卡上有口述為準裁示的多 rulings（同 cards），
    卡的對象有只掛實體的口述為準的多 entity_rulings（多 entity 欄）。
    逐個看檔在不在，所以截了才算。"""
    from kb._lib import home, inventory, rulings
    from kb._lib import sources as sources_lib
    found = found[:config.get(vault, "lookup_mentions_max")]
    if not found:
        return []
    sources = sources_lib.load(vault)
    by_id = {e.get("id"): e for e in inventory.load(vault)["entries"]}
    rul = rulings.load(vault)
    spoken, by_entity, ent = spoken_by_card(vault, rul), _spoken_by_entity(rul), entities.load(vault)
    out = []
    for m in found:
        row = dict(m, open=home._open_target(vault, sources, by_id[m["id"]]))
        if m["id"] in spoken:
            row["rulings"] = spoken[m["id"]]
        names = [e["name"] for e in (entities.find(ent, n)[0] for n in m["entities"]) if e]  # 卡上可能是別名、合併前的名字
        theirs = list({r["id"]: r for n in names for r in by_entity.get(entities.key(n), [])}.values())
        if theirs:
            row["entity_rulings"] = theirs
        out.append(row)
    return out


def _spoken_by_entity(rul):
    """{實體名稱的 key: [裁示列加 entity]}：只掛實體、沒掛卡的有效口述為準。"""
    from kb._lib import rulings
    out = {}
    for r in rul["rulings"]:
        if rulings.is_active(r) and r.get("kind") == "spoken_wins" and not rulings.card_ids(r):
            for name in r.get("entities") or []:
                out.setdefault(entities.key(name), []).append(dict(ruling_row(r, {}), entity=name))
    return out


def _tags(entry, prof):
    return [{"field": t["field"], "words": entities.tag_words(entities.tag_value(entry.get("tags"), t["field"]))}
            for t in profile.tags_for(prof, entry.get("type")) if entities.tag_value(entry.get("tags"), t["field"]) is not None]


def _read_ranges(vault, rel):
    """綜合卡要讀的行號範圍（D-522：檔頭、相關檔、紀事不讀，同 synthesis.read_ranges）；沒卡或讀不到回 None。"""
    from kb._lib import synthesis
    if not rel:
        return None
    try:
        text = (Path(vault) / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return synthesis.read_ranges(text) or None


def lookup(vault, query):
    """回 {"query","entity","synthesis","read_ranges","cards","statements","rulings","findings","agenda","unsorted","mentions","verify_max",
    "in_progress"（算在這個實體下的製作中檔，同 cards.wip 的欄位，D-525；沒登記也沒卡提到時是全部製作中的檔，檔名有問的詞的在前，#37）}
    （mentions 有兩張以上，或有 elsewhere：多 note，給 AI 的指示 SAME_NAME；沒登記多 mentions_total 與 similar〔名稱或別名含有問的字的實體 {name,type}〕；沒卡提到再多 in_progress_total；
    similar 只有一個時照它查，多 partial: 全名，query 照舊是問的字，#37 重開；提到問的字、不在它底下的卡多 elsewhere、elsewhere_total，欄位同 mentions，日程多 elsewhere_agenda，口述多 elsewhere_statements（D-645），製作中的檔多 elsewhere_in_progress，D-616）。verify_max 是要逐份核對的份數上限（answer_verify_max，answer 裁定 6）；裁示帶日期（短標用）。"""
    from kb._lib import agenda, cards, findings, inventory, rulings, statements, synthesis
    ent = entities.load(vault)
    sorted_ = cards.light_sort(vault)
    unsorted = cards.unsorted(vault, sorted_=sorted_)
    e, _hit = entities.find(ent, query)
    out = {"query": query, "entity": None, "synthesis": None, "read_ranges": None, "cards": [], "statements": [], "rulings": [], "findings": [],
           "agenda": [], "unsorted": unsorted, "mentions": [], "verify_max": config.get(vault, "answer_verify_max"),
           "tags": [], "in_progress": []}
    similar = partial(ent, query) if e is None or e.get("status") != "active" else []
    if len(similar) == 1:  # 簡稱：名稱或別名含有問的字的只有一個，就照它查（#37 重開）
        e = similar[0]
        out["partial"] = e["name"]
    if e is None or e.get("status") != "active":
        found = mentions(vault, query)
        out["statements"], out["statements_total"] = statements.matching(vault, _as_word(query))
        limit = config.get(vault, "lookup_mentions_max")
        out.update(mentions=_listed(vault, found), mentions_total=len(found),
                   similar=[{"name": x["name"], "type": x.get("type")} for x in similar[:limit]],
                   agenda=[dict(i, match=IN_TEXT) for i in _agenda(vault, query, _in_text(query))])
        if len(found) > 1:
            out["note"] = SAME_NAME
        no_name = agenda.no_name_note(vault)
        if no_name:
            out["no_name"] = no_name
        if not found:  # 還沒整理的檔沒有卡，可能就在裡面（#37）
            out["in_progress"], out["in_progress_total"] = wip_hint(vault, [query], sorted_=sorted_)
        return _with_unsorted(vault, _with_unsure(ent, out), query, [], sorted_)
    prof = entities._profile(vault)
    name = e["name"]
    groups = cards._scan_groups(vault)[0]
    mounts = entities.mounts(vault, ent)
    by_id = {x.get("id"): x for x in inventory.load(vault)["entries"]}
    rul = rulings.load(vault)
    ruled_out = cards.ruled_out_ids(rul)
    ms = mounts.get(name, [])
    out["entity"] = _brief_entity(vault, e, prof)
    out["archived"] = bool(e.get("archived"))  # 實體封存了：不拿來答「現在」的事（放寬丙 12）
    if e.get("type") and not entities.is_self(e):
        out["synthesis"] = entities.locate(vault, e, ent)
        out["read_ranges"] = _read_ranges(vault, out["synthesis"])
        out["tags"] = _tags(e, prof)
    out["cards"] = cards.newest_first([cards.card_brief(vault, by_id[m["id"]], groups[m["id"]][0], ruled_out)
                                       for m in ms if m["id"] in by_id and m["id"] in groups])
    out["statements"] = [synthesis.statement_brief(s, vault) for s in statements.active_for(statements.load(vault), name)]
    titles = agenda.card_titles(vault)
    ruls = sorted(rulings.for_entity(rul, name, mounts), key=lambda r: r.get("kind") != "spoken_wins")
    out["rulings"] = [ruling_row(r, titles) for r in ruls]
    spoken = spoken_by_card(vault, rul)
    for c in out["cards"]:  # 卡上有口述為準裁示的，卡自己也帶（沒有就不帶這欄）
        if c["id"] in spoken:
            c["rulings"] = spoken[c["id"]]
    finds = findings.active_for(findings.load(vault), name, ent)
    if finds:
        ctx = findings.context(vault, ent, mounts, groups)
        out["findings"] = [_finding(findings.brief(vault, c, titles, ctx)) for c in finds]
    out["agenda"] = _agenda(vault, name)
    note = agenda.no_name_note(vault)
    if note:
        out["no_name"] = note
    out["in_progress"] = [r for r in cards.wip(vault, sorted_=sorted_) if name in r["entities"]]  # 製作中（D-525）
    found = []
    if not out["cards"]:  # 情境測試第 21 項：卡做的時候名字還沒登記、卡上沒掛它，照名字找、標還沒連上
        found = mentions(vault, name)
        if found:
            out.update(mentions=_listed(vault, found), mentions_total=len(found), unlinked=UNLINKED)
            if len(found) > 1:
                out["note"] = SAME_NAME
        elif not out["in_progress"]:  # 也沒卡提到：可能還在整理（第 5 項，跟沒登記同一條 #37）
            out["in_progress"], out["in_progress_total"] = wip_hint(vault, [name], [name], sorted_=sorted_)
    if out.get("partial"):  # 簡稱可能是另一個還沒登記的對象：不在它底下的另外列，不混進它的卡（D-616）
        under = {m["id"] for m in ms} | {m["id"] for m in found}
        other = [m for m in mentions(vault, query) if m["id"] not in under]
        if other:
            out.update(elsewhere=_listed(vault, other), elsewhere_total=len(other), note=SAME_NAME)
        listed = {i["id"] for i in out["agenda"]}
        dates = [dict(i, match=IN_TEXT) for i in _agenda(vault, query, _in_text(query)) if i["id"] not in listed]
        if dates:
            out["elsewhere_agenda"] = dates
        said, total = statements.matching(vault, _as_word(query), without=name)
        if said:
            out.update(elsewhere_statements=said, elsewhere_statements_total=total)
        listed, k = {r["id"] for r in out["in_progress"]}, entities.key(query)
        files = [r for r in cards.wip(vault, sorted_=sorted_) if r["id"] not in listed and k in entities.key(r["name"])]
        if files:
            out["elsewhere_in_progress"] = files
    return _with_unsorted(vault, _with_unsure(ent, out), query, [name, *(e.get("aliases") or [])], sorted_)


def _with_unsure(ent, out):
    """這次帶出來的名字裡，AI 猜的、還沒跟她確認的（D-650）放 unsure；沒有就不帶這欄。"""
    names = [out["entity"]["name"]] if out["entity"] else []
    for key in ("cards", "mentions", "elsewhere", "agenda"):
        names += [n for row in out.get(key) or [] for n in row.get("entities") or []]
    got = entities.unsure_of(ent, names)
    if got:
        out["unsure"] = got
    return out


def _with_unsorted(vault, out, query, names, sorted_):
    """有卡可答時加 unsorted_files（D-648）：卡照列出來的順序，夾照這個順序看。"""
    from kb._lib import unsorted
    hits = [c["id"] for key in ("cards", "mentions", "elsewhere") for c in out.get(key) or []]
    got = unsorted.related(vault, [query], names, hits, sorted_=sorted_) if hits else None
    if got:
        out["unsorted_files"] = got
    return out


def _as_word(query):
    """問的字整串當一個字，給 statements.matching（同 mentions、_in_text 的比法，不拆）。"""
    return [{"kind": "word", "text": query}]


def partial(ent, query):
    """名稱或別名的 key 含有 query（至少 2 字）的 active 實體，照名稱長度、名稱排；一個實體只算一次（#37 重開：簡稱）。"""
    k = entities.key(str(query or "").strip())
    if len(k) < 2:
        return []
    rows = [e for e in ent["entities"] if e.get("status") == "active" and any(k in entities.key(w) for w in entities.words(e))]
    return sorted(rows, key=lambda e: (len(e["name"]), e["name"]))


def wip_hint(vault, words, names=(), sorted_=None):
    """lookup、find 找不到時附的製作中檔（#37）：全部 cards.wip，檔名含 words 任一個（同 mentions 的比對）或算在 names 底下的排前面；
    回 (前 lookup_mentions_max 份, 全部份數)。"""
    from kb._lib import cards
    keys = [k for k in (entities.key(w.strip()) for w in words) if k]
    rows = sorted(cards.wip(vault, sorted_=sorted_),
                  key=lambda r: not (any(k in entities.key(r["name"]) for k in keys) or set(names) & set(r["entities"])))
    return rows[:config.get(vault, "lookup_mentions_max")], len(rows)


def ruling_row(r, titles):
    """一條裁示的輸出格式（lookup 的 rulings 與卡上的 rulings 共用）。"""
    from kb._lib import rulings
    return {"id": r["id"], "kind": r.get("kind"), "text": r.get("text"), "date": r.get("date"),
            "cards": [{"id": cid, "title": titles.get(cid)} for cid in rulings.card_ids(r)]}


def spoken_by_card(vault, rul=None):
    """{卡編號: [裁示列]}：掛在那張卡上的有效「口述為準」裁示（放寬丙 13，D-333；格式同 lookup 的 rulings）。沒有就空的。"""
    from kb._lib import agenda, rulings
    rul = rulings.load(vault) if rul is None else rul
    rows = [r for r in rul["rulings"] if rulings.is_active(r) and r.get("kind") == "spoken_wins" and rulings.card_ids(r)]
    if not rows:
        return {}
    titles = agenda.card_titles(vault)
    out = {}
    for r in rows:
        row = ruling_row(r, titles)
        for cid in rulings.card_ids(r):
            out.setdefault(cid, []).append(row)
    return out


def _finding(row):
    """依據變了的推算不給結果文字（B-100）：text 換成 null、多 redo（算法），AI 才不會照寫舊數字。"""
    if not row["stale"]:
        return row
    return dict(row, text=None, redo=REDO + str(row.get("how") or ""))
