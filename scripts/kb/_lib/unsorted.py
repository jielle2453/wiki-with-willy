"""查到舊資料時，像是同一件事、還沒整理的檔（D-648）：kb lookup、kb find、kb cards list 的 unsorted_files 共用。

程式只列檔名對得上、或跟查到的卡同一個夾的；像不像同一件事由 AI 看檔名與夾判斷（answer 的 references/verify.md 第九節）。
候選三種來源，照 uri 去重：清冊裡還沒整理的（同 cards.wip）、背景比對清單的新增與修改、查到的卡原檔所在的夾當場列一層（B-701）。
哪些檔要略過一律問 inventory（跟掃描同一套）。只讀，不讀檔的內容；唯一例外是當場列到、大小跟清冊某份一樣的新檔，
算一次指紋，分出抄一份的、改名的（掃描也不當新檔）。
"""
import os
import re
import time
import unicodedata
from datetime import datetime

NOTE = "這幾份還沒整理，上面的資料不含它們；像是她問的那件事就照 verify.md 第九節，第一句先講（算份數、加總的放後面），都不像就不提。"
LISTED_MAX = 5
CARDS_MAX = 10  # find、cards list 給前幾張卡
FOLDERS_MAX = 3  # 當場列幾個夾
FOLDER_SECONDS = 0.3  # 當場列夾合計的上限
SORT_SECONDS = 1  # 分桶的上限：過了只用清單與當場列的夾
TEXT_MAX = 40
_BAD_CHARS = ("Cc", "Cf", "Cs", "Zl", "Zp")


def one_line(name):
    """檔名印成一行：換行、控制字元、看不見的格式字元拿掉。"""
    return "".join(ch for ch in str(name) if unicodedata.category(ch) not in _BAD_CHARS)


def short_name(name):
    """每句開頭用的檔名：一行、最多 TEXT_MAX 字。"""
    name = one_line(name)
    return name if len(name) <= TEXT_MAX else name[:TEXT_MAX - 1] + "…"


def _folder_key(uri):
    from kb._lib import inventory
    return inventory.uri_key(uri).rpartition("/")[0]


def _sorted(vault):
    """分桶；太久或狀態檔壞了回 None。"""
    from kb._lib import cards
    try:
        return cards.light_sort(vault, deadline=time.monotonic() + SORT_SECONDS)
    except (OSError, ValueError):  # TimeoutError 也是 OSError
        return None


def _whole(key, stem):
    """字在檔名裡有沒有一處是完整的：尾巴（開頭）是數字時，後面（前面）不能還接著數字——問品項5，品項50 不算。"""
    before = r"(?<!\d)" if key[0].isdigit() else ""
    after = r"(?!\d)" if key[-1].isdigit() else ""
    return re.search(before + re.escape(key) + after, stem) is not None


class _Match:
    """檔名與夾對不對得上；names 是實體名稱與別名，檔名照字比，實體夾照 cards._wip_entities。"""

    def __init__(self, vault, words, names, folders, ent_data):
        from kb._lib import entities
        self.vault, self.folders = vault, folders
        self.keys = {k for k in (entities.key(str(w).strip()) for w in [*words, *names]) if len(k) >= 2}
        wanted = {entities.key(n) for n in names}
        self.entities = {"entities": [e for e in ent_data["entities"] if entities.key(e["name"]) in wanted]}  # 只認要找的，不逐檔比全部

    def rank(self, uri):
        """(why, 第幾級, 對到幾個字)；都對不上回 None。級：0 對到的字都完整、1 有字後面還接著數字、2 只是同一個夾。"""
        from kb._lib import cards, entities
        name = uri.rpartition("/")[2]
        stem = entities.key(os.path.splitext(name)[0])
        found = [k for k in self.keys if k in stem]
        hits = len(found)
        if not hits and self.entities["entities"] and cards._wip_entities({"locations": [{"uri": uri}]}, name, self.entities, self.vault):
            hits = 1
        if hits:
            return "name", int(not all(_whole(k, stem) for k in found)), hits
        return ("folder", 2, 0) if _folder_key(uri) in self.folders else None


class _Roots:
    """uri → 掃描的根；檔在不在、掃描會不會列，問 inventory。"""

    def __init__(self, vault, sources):
        from kb._lib import inventory
        self.by_alias, self.walked = {}, {}
        for root in inventory.roots(vault, sources)[0]:
            self.by_alias.setdefault(root["alias"].casefold(), root)

    def split(self, uri):
        from kb._lib import inventory
        alias, rel = inventory.split_uri(uri)
        return self.by_alias.get(alias.casefold()), rel

    def stat(self, uri):
        from kb._lib import inventory
        root, rel = self.split(uri)
        return inventory.seen_file(root, rel, self.walked) if root and rel else None

    def secret(self, uri):
        """檔名像密碼（來源根以下的段，同 inventory.read_kind；總資料夾內部不算）。"""
        from kb._lib import credentials
        root, rel = self.split(uri)
        return bool(root and root["credential"] and credentials.match_segment(rel.split("/")) is not None)


def _from_inventory(sorted_, by_id):
    """清冊裡還沒整理、或改過還沒重做的（跟 cards.wip 同一批）：(uri, 編號, kind, None)。"""
    from kb._lib import cards, inventory
    for kind, items in (("new", sorted_["out"]["new"]), ("changed", [i for i in sorted_["out"]["stale"] if not i.get("reason")])):
        for item in items:
            entry = by_id.get(item["id"])
            if entry is None or inventory.is_link(entry) or not entry.get("locations") or cards.not_wip(entry):
                continue
            for loc in entry["locations"]:  # 同一份放在好幾處：哪個位置對得上就用哪個
                yield loc["uri"], entry["id"], kind, None


def _from_list(vault, known):
    """背景比對清單的新增與修改：(uri, 編號, kind, 清冊記的位置)。清單可能比清冊舊：已經進清冊的新檔不算（由清冊那邊列），
    修改的帶清冊記的大小時間，跟現在的檔一樣就是記過了，呼叫端不列。有卡的才是 changed；沒卡的是還沒整理的新檔，讀不到的不算。"""
    from kb._lib import cards, changes_list, inventory
    report = (changes_list.read(vault) or {}).get("report") or {}

    def uris(key):
        value = report.get(key)
        return [u for u in value if isinstance(u, str)] if isinstance(value, list) else []
    skip = {inventory.uri_key(u) for u in uris("not_wip")}
    carded = cards._scan_groups(vault)[0] if uris("modified") else {}
    for kind, key in (("new", "added"), ("changed", "modified")):
        for uri in uris(key):
            k = inventory.uri_key(uri)
            entry, loc = known.get(k, (None, None))
            if k in skip or (entry is not None) != (key == "modified"):
                continue
            if entry is None:
                yield uri, None, kind, None
            elif not cards.not_wip(entry) and (entry["id"] in carded or entry.get("read") == "ok"):
                yield uri, entry["id"], kind if entry["id"] in carded else "new", loc


def _from_folders(roots, folders, known, entries):
    """查到的卡原檔所在的夾當場列一層，清冊沒有的：(uri, None, "new", None)。夾讀不到跳過，時間到就停。"""
    from kb._lib import inventory
    end = time.monotonic() + FOLDER_SECONDS

    def late():
        return time.monotonic() > end
    have, back = {}, {}  # 大小 → 清冊記的指紋（抄一份的、改名的不是新檔）；之前不見、排除的位置（原樣回來的也不是）
    for e in entries:
        if e.get("status") in inventory.LIVE + inventory.DORMANT:
            for loc in e.get("locations") or []:
                if e.get("fingerprints"):
                    have.setdefault(loc.get("size"), set()).add(e["fingerprints"][-1].get("sha256"))
                if e["status"] in inventory.DORMANT:
                    back[inventory.uri_key(loc.get("uri", ""))] = loc
    for folder in folders[:FOLDERS_MAX]:
        root, rel_dir = roots.split(folder)
        if root is None:
            continue
        try:
            for rel, st in inventory.list_folder(root, rel_dir):
                if late():
                    return
                uri = inventory.make_uri(root["alias"], rel)
                k = inventory.uri_key(uri)
                if k in known or (k in back and _recorded(back[k], st)) or _same_as_known(root, rel, st, have, late):
                    continue
                yield uri, None, "new", None
        except OSError:
            continue


def _recorded(loc, st):
    """清冊記的大小時間就是現在這份。"""
    from kb._lib import inventory
    return loc.get("size") == st.st_size and loc.get("mtime") == inventory.mtime_str(st.st_mtime)


def _same_as_known(root, rel, st, have, late):
    from kb._lib import inventory
    if st.st_size not in have or inventory.read_kind(rel.split("/"), st, st.st_size, credential=root["credential"])[0] != "ok":
        return False
    try:
        digest = inventory.sha256_of(os.path.join(root["path"], *rel.split("/")), should_stop=late)
    except OSError:
        return False
    return digest is None or digest in have[st.st_size]  # 時間到沒算完：不知道是不是同一份，這次不列


def _order(rank):
    """排序鍵，小的在前：先看級，再看對到幾個字。"""
    return rank[1], -rank[2]


def related(vault, words, names, card_ids, sorted_=None, source=None):
    """像是同一件事、還沒整理的檔：{"files","total","note"}，沒有回 None。
    words 是問的字、names 是查到的實體名稱與別名、card_ids 是查到的卡（排前面的夾先看）；
    sorted_ 是算好的 cards.light_sort，沒給就自己算（上限 SORT_SECONDS）；
    source 是來源別名，給了只列那個來源的。"""
    from kb._lib import cards, entities, inventory
    from kb._lib import sources as sources_lib
    sorted_ = sorted_ or _sorted(vault)
    entries = sorted_["entries"] if sorted_ else inventory.load(vault)["entries"]
    sources = sorted_["sources"] if sorted_ else sources_lib.load(vault)
    ent_data = sorted_["entities"] if sorted_ else entities.load(vault)
    by_id = {e.get("id"): e for e in entries}
    known = {}  # 位置 → (條目, 位置)：清冊現在認得的
    for e in entries:
        if e.get("status") in inventory.LIVE:
            for loc in e.get("locations") or []:
                known.setdefault(inventory.uri_key(loc.get("uri", "")), (e, loc))
    folders = {}  # 比對鍵 → 夾的 uri，照卡的順序
    for cid in card_ids:
        for loc in (by_id.get(cid) or {}).get("locations") or []:
            if inventory.is_file_uri(loc.get("uri", "")):
                folders.setdefault(_folder_key(loc["uri"]), loc["uri"].rpartition("/")[0])
    match = _Match(vault, words, names, folders, ent_data)
    roots = _Roots(vault, sources)
    readable = inventory._readable_ids(vault)
    rows = {}  # 編號（還沒有的用位置）→ 一列；同一份留對得最上的位置，一樣就留先來的（清冊、清單、當場列的順序）
    found = [*(_from_inventory(sorted_, by_id) if sorted_ else ()), *_from_list(vault, known), *_from_folders(roots, list(folders.values()), known, entries)]
    for uri, fid, kind, loc in found:
        if cards.is_draft(uri) or (source and inventory.split_uri(uri)[0].casefold() != source.casefold()):
            continue  # 草稿還在改，不算新檔（同 todo）
        rank, k = match.rank(uri), fid or inventory.uri_key(uri)
        if rank is None or (k in rows and _order(rows[k][0]) <= _order(rank)):
            continue
        if kind == "new" and roots.secret(uri) and fid not in readable:
            continue  # 整理不了的不講（裁定 6）；她說過可以讀的照列
        st = roots.stat(uri)
        if st is None or (loc and _recorded(loc, st)):
            continue
        rows[k] = (rank, st, uri, fid, kind)
    rows = sorted(rows.values(), key=lambda r: (_order(r[0]), -r[1].st_mtime, r[2]))
    if not rows:
        return None
    files = [{"name": uri.rpartition("/")[2], "folder": uri[len("file://"):].rpartition("/")[0], "uri": uri, "id": fid, "kind": kind,
              "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"), "why": rank[0]}
             for rank, st, uri, fid, kind in rows[:LISTED_MAX]]
    return {"files": files, "total": len(rows), "note": NOTE}


def lines(got):
    """人讀：一份一行、沒列的份數、note（lookup、find、cards list 共用）；沒有回 []。"""
    data = got.get("unsorted_files")
    if not data:
        return []
    out = []
    for f in data["files"]:
        head = "改過還沒重做" if f["kind"] == "changed" else "還沒整理"
        out.append(f"{head}：{one_line(f['name'])}（{one_line(f['folder'])}，{int(f['mtime'][5:7])}/{int(f['mtime'][8:10])} 改）")
    more = data["total"] - len(data["files"])
    return out + ([f"還有 {more} 份沒列"] if more else []) + [data["note"]]
