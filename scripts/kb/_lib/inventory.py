"""清冊 .system/inventory.json（schema 2，D-093、D-094、D-095、D-096；最小版 D-076 的延伸）。

一筆一份內容：id（f- 加 8 碼 hex；舊的 out- 不改）、origin（client_file｜intake｜ai_output）、
locations（[{uri, size, mtime}]，uri 是 file://<來源別名>/<相對路徑>，正斜線、原始大小寫；同指紋多位置一筆，第一個是主位置）、
fingerprints（[{sha256, text_sha256?, time, turn}]，最後一筆是現行；text_sha256 只有 OOXML 算得出來才有，D-096；
純文字檔只差換行時也有：放這份內容第一次的 sha256，D-631）、
位置另有只記本機的 fp：這台那份檔對到哪一筆指紋（那筆的 text_sha256，沒有就 sha256；都對不上是檔自己的 sha256，D-632）、
read（ok｜placeholder｜credential｜too_large｜error｜elsewhere：別台登記、這台從沒看過，只記本機，D-631）、status（active｜missing｜excluded｜turn_reverted｜deleted｜superseded）、
first_seen、created_turn、missing_since。選填欄 skip_kind、agenda_fp、redo、redo_why 由各自的 set_ 寫，scan／apply／reconcile 原樣保留；
收件匣（issue #10）的選填欄 intake（kb intake 收的才有：received、from、name、original_name、pasted、copy）由 register_intake 寫，同樣保留；
produce 第 4 點的三個選填欄同樣保留：kind（只有 "link"：Claude artifact，位置是網址，不算指紋、不走訪、不算不見）、
derived_from（成品改自哪份原檔的清冊編號）、unbacked（AI 產出裡沒經程式放進來、掃描才看到的檔，退回拿不掉）；
link 條目另帶 title、type、entities、basis（output link 給的，製卡時預填）。
放寬丙第三輪的選填欄同樣保留：card_mode／track（kb cards mode，會一直改的檔記成指路卡，D-331）、archived（kb archive，D-332）。
redo（note 改知識第 5 點）記的是標記當時卡檔的 sha256 前 12 碼，卡重寫過就不算，下一次寫清冊時拿掉（_drop_stale_redo）。
密碼與守門（D-183、D-184）：有效「可以讀」裁示掛的條目，掃描不記 credential（照一般檔算指紋）；搬到別處、改名後檔名仍像密碼的新位置，
只要內容指紋對得上那筆有裁示的條目就認成同一份（裁示跟著檔走）。選填欄 credential_declined（客戶說這份不要讀的日期，
kb ruling decline 寫）同樣保留。
load 時把 schema 1 在記憶體遷移成 2（I-049），形狀不對一律丟 ValueError（I-046）；寫一律寫 2。

scan 是純函式（不寫檔、不碰回合）：走訪來源與總資料夾三區，跟清冊比出新增、修改、搬動、重複、不見；
apply 在清冊的 FileLock 裡先備進回合（D-074）再寫，順手把這次新指紋與新條目的回合填上；
reconcile 給 folders exclude／remove：排除或拿掉的位置從條目拿掉，全沒了就 excluded。
位置比對用 uri_key（casefold、正斜線）。位置全沒了（missing／excluded）時保留最後的位置清單，好列名字、比大小、恢復。
開不了的夾、快速模式時間到沒走到的部分，底下已知位置原樣不動，不算不見。
指紋先用位元組 sha256（B-018），OOXML 另算內容指紋。讀改寫整段包 FileLock（I-080）。
"""
import contextlib
import copy
import fnmatch
import hashlib
import marshal
import os
import re
import secrets
import stat as stat_lib
import time
from datetime import datetime, timedelta
from pathlib import Path

from kb._lib import config, content_fp, credentials
from kb._lib import sources as sources_lib
from kb._lib.areas import HOLD_DIR, OLD_INBOX, OLD_OUTPUT
from kb._lib.io import FileLock, read_json, write_json_atomic
from kb._lib.paths import inside, long_path, normalize, reach
from kb._lib import machine

INVENTORY_REL = Path(".system") / "inventory.json"
INVENTORY_POSIX = ".system/inventory.json"
SCHEMA_VERSION = 2
EMPTY = {"schema_version": SCHEMA_VERSION, "entries": []}

KNOWLEDGE, HOLD = "知識庫", HOLD_DIR  # 總資料夾自身的兩個保留別名（D-042；D-324 起收件匣與 AI 產出合成暫存區）
RESERVED_CF = {a.casefold() for a in (KNOWLEDGE, HOLD)}
# 知識庫根第一層不當型別夾的保留夾（跟 guard.RESERVED 同一組；隱藏夾另由「. 開頭」跳過）
VAULT_RESERVED_DIRS = {HOLD.casefold(), "檔案索引", "系統"}
SKIP_NAMES = ("~$*", "*.tmp", "Thumbs.db", "desktop.ini", ".DS_Store")
HIDDEN_OR_SYSTEM = 0x2 | 0x4
REPARSE_POINT = 0x400
# 雲端占位檔（照舊 kbcommon.is_cloud_placeholder，I-020）：讀它會觸發下載
PLACEHOLDER_ATTRS = 0x40000 | 0x400000 | 0x1000
SF_DATALESS = 0x40000000  # Mac st_flags：內容只在雲端
LIVE = ("active", "turn_reverted")  # 位置索引收這兩種；turn_reverted 的成品檔還在 AI 產出
DORMANT = ("missing", "excluded")  # 位置全沒了：保留最後的位置清單
READ_PROBLEMS = ("placeholder", "credential", "too_large", "error")
ELSEWHERE = "elsewhere"  # 別台登記、這台從沒看過的檔（B-932）：不算不見
EXAMPLES_MAX = 3
RETIRED_DAYS = 30  # 超過這麼多天沒寫過任何流水檔的電腦算停用（D-632）
HASH_CHUNK = 1 << 20  # 算位元組指紋一次讀 1 MB，每塊之間可以喊停

_clock = time.monotonic  # 測試換掉它觸發時間預算
_MEMO = {}  # vault 絕對路徑 → (靠的檔的樣子, 清冊的 marshal 快照)：同一個 process 內 load 的結果（D-548 (3)）；streams.forget() 一起清


def _path(vault):
    return machine.at(vault, INVENTORY_REL)


def _now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def mtime_str(mtime):
    """修改時間取整秒：YYYY-MM-DDTHH:MM:SS。"""
    return datetime.fromtimestamp(int(mtime)).strftime("%Y-%m-%dT%H:%M:%S")


def make_uri(alias, rel):
    return f"file://{alias}/{rel}"


def split_uri(uri):
    """file://<別名>/<相對路徑> → (別名, 相對路徑)。"""
    body = str(uri)[len("file://"):] if str(uri).startswith("file://") else str(uri)
    alias, _, rel = body.partition("/")
    return alias, rel


def uri_key(uri):
    return str(uri).replace("\\", "/").casefold()


def _fs_key(path):
    """skip_roots 的比對鍵：正斜線、去尾斜線，Windows 小寫（跟 normalize 的結果同形，不走 realpath）。"""
    s = str(path).replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


# ---------- 讀寫與遷移 ----------

def _memo_sig(vault):
    from kb._lib import streams
    return streams.GEN[0], streams.memo_sig(vault, "inventory")


def load(vault):
    """回 {"schema_version": 2, "entries": [...]}。檔不在回空的；壞 JSON、形狀不對、版本比 2 新丟 ValueError。
    同一個 process 內記住：清冊檔（與它的流水檔）沒變就回記住那份的複本，不重讀（D-548 (3)）。"""
    from kb._lib import streams
    key = streams._vkey(vault)
    sig = _memo_sig(vault)
    hit = _MEMO.get(key)
    if hit is not None and hit[0] == sig:
        return marshal.loads(hit[1])  # 複本（同 deepcopy，快 5 倍）
    _MEMO.pop(key, None)
    out = _load(vault)
    after = _memo_sig(vault)
    # 讀的時候只重寫了衍生副本與記號才記（有流水檔時清冊檔就是副本）；沒有流水檔的舊庫清冊檔要一樣
    if after == sig or (after[0] == sig[0] and after[1][:-2] == sig[1][:-2] and streams.exists(vault, "inventory")):
        _MEMO[key] = (after, marshal.dumps(out))
    return out


def _load(vault):
    data = read_json(_path(vault))
    if data is None:
        return copy.deepcopy(EMPTY)
    if not isinstance(data, dict):
        raise ValueError("清冊不是物件")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ValueError("清冊沒有 entries 清單")
    if any(not isinstance(e, dict) for e in entries):
        raise ValueError("清冊有一筆不是物件")
    version = data.get("schema_version", 1)
    if not isinstance(version, int) or version > SCHEMA_VERSION:
        raise ValueError(f"清冊版本 {version!r} 比這版 plugin 新")
    if version < SCHEMA_VERSION:
        entries = [_migrate(vault, e) for e in entries]
    return {"schema_version": SCHEMA_VERSION, "entries": entries}


def _migrate(vault, entry):
    """schema 1 → 2：位置字串包成物件（檔在補大小時間，不在 null）、created 改名 first_seen、補 read 與 missing_since。"""
    e = dict(entry)
    locs = []
    for loc in e.get("locations") or []:
        if isinstance(loc, dict):
            locs.append(loc)
            continue
        uri = str(loc)
        size = mtime = None
        try:
            st = os.stat(long_path(Path(vault) / uri[len("file://"):]))
            size, mtime = st.st_size, mtime_str(st.st_mtime)
        except (OSError, ValueError):
            pass
        locs.append({"uri": uri, "size": size, "mtime": mtime})
    e["locations"] = locs
    if "first_seen" not in e:
        e["first_seen"] = e.get("created")
    e.pop("created", None)
    e.setdefault("fingerprints", [])
    e.setdefault("read", "ok")
    e.setdefault("missing_since", None)
    return e


def _write(vault, entries):
    """呼叫端持有清冊的鎖。"""
    from kb._lib import streams
    _drop_stale_redo(vault, entries)
    try:
        write_json_atomic(_path(vault), {"schema_version": SCHEMA_VERSION, "entries": entries})
    finally:
        streams.forget(vault, "inventory")


def card_sha(vault, rel):
    """檔案卡檔的 sha256 前 12 碼（redo 記號比對用）；讀不了回 None。"""
    try:
        return hashlib.sha256(reach(Path(vault) / rel).read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def _drop_stale_redo(vault, entries):
    """有 redo 的條目：卡不見了、或卡檔現在的 sha256 前 12 碼跟記號不同（重寫過）就拿掉這欄。沒有記號的時候不掃卡。"""
    marked = [e for e in entries if e.get("redo")]
    if not marked:
        return
    from kb._lib import cards
    groups = cards._scan_groups(vault)[0]
    for e in marked:
        group = groups.get(e.get("id"))
        if not group or card_sha(vault, group[0]["path"]) != e["redo"]:
            e.pop("redo", None)


def _attrs_now(path):
    """現在的檔案屬性（os.stat 只讀中繼資料，不下載）；讀不到回 0。"""
    try:
        return getattr(os.stat(long_path(path)), "st_file_attributes", 0)
    except OSError:
        return 0


def _flags_now(path):
    """Mac 的 st_flags（SF_DATALESS 看內容在不在本機）；其他系統沒有這欄回 0。"""
    try:
        return getattr(os.stat(long_path(path)), "st_flags", 0)
    except OSError:
        return 0


def sha256_of(path, should_stop=None):
    """分塊讀；第一塊之後每讀一塊前問 should_stop，喊停回 None（開場的時間預算，審閱裁定 34）。"""
    h = hashlib.sha256()
    with open(long_path(path), "rb") as f:
        for i, chunk in enumerate(iter(lambda: f.read(HASH_CHUNK), b"")):
            if i and should_stop is not None and should_stop():
                return None
            h.update(chunk)
    return h.hexdigest()


def _new_id(taken):
    while True:
        new = "f-" + secrets.token_hex(4)
        if new not in taken:
            return new


def _loc_of(path, uri):
    st = os.stat(long_path(path))
    return {"uri": uri, "size": st.st_size, "mtime": mtime_str(st.st_mtime)}


def _set_read(entry, read, error=None):
    entry["read"] = read
    if read == "error":
        entry["error"] = error or ""
    else:
        entry.pop("error", None)


def has_local(loc):
    """這台看過這個位置嗎：大小與時間只記在本機（streams._split），別台登記、這台沒有過的位置沒有這兩欄（B-932）。"""
    return loc.get("size") is not None


def never_here(entry):
    """整筆的檔這台都沒看過（link 的網址不算）。"""
    locs = [loc for loc in entry.get("locations") or [] if is_file_uri(loc.get("uri", ""))]
    return bool(locs) and not any(has_local(loc) for loc in locs)


def _fp_key(fp):
    """一筆指紋的代號，記進位置的 fp：內容指紋優先，別台把那筆原地換成另存的位元組也還對得到。"""
    return fp.get("text_sha256") or fp.get("sha256")


def _spots(fps, key):
    """fp 記的是清冊第幾筆指紋；同一份內容出現過幾次就有幾個。"""
    return [i for i, fp in enumerate(fps) if key and key in (fp.get("sha256"), fp.get("text_sha256"))]


def older_here(entry):
    """新內容在別台、還沒同步到這台：回這台那份對到的指紋（第一個位置的）；不是這種情形回 None（B-942、D-632）。
    這台有的位置要全部對到較早的指紋，有一個是現行的、或還不知道是哪一筆的都不算。"""
    fps = entry.get("fingerprints") or []
    spots = [_spots(fps, loc.get("fp")) for loc in entry.get("locations") or [] if has_local(loc)]
    if not spots or any(not s or s[-1] == len(fps) - 1 for s in spots):
        return None
    return fps[spots[0][-1]]


def behind(entry):
    return older_here(entry) is not None


def same_content(entry, front):
    """卡上記的那份內容就是清冊現行的那份：指紋一樣，或內容指紋一樣（OOXML 另存、純文字只差換行，D-096、D-631）。"""
    fps = entry.get("fingerprints") or [{}]
    text, mine = fps[-1].get("text_sha256"), front.get("指紋")
    if not text:
        return False
    return text in (front.get("內容指紋"), mine) or any(
        fp.get("sha256") == mine and fp.get("text_sha256") == text for fp in fps)


# ---------- AI 產出成品登記（D-076） ----------

def _manifest_action(vault, rel, turn_id):
    from kb._lib import turn
    for e in turn.entries(vault, turn_id):
        if e.get("path") == rel:
            return e.get("action")
    return None


def _has_location(entry, key):
    return any(uri_key(loc.get("uri", "")) == key for loc in entry.get("locations", []))


def register_output(vault, rel, turn_id, derived_from=None, uri=None, target=None, backup_key=None):
    """同 location 有 status active 的條目：最後一筆指紋相同就不動，不同就追加一筆（位置大小時間跟著更新），回那一筆。
    沒有 active 條目：這回合 manifest 記 create 才新建；曾登記過（turn_reverted／deleted）又再改也新建；
    從沒登記過的既有檔（modify）不登記、回 None（第一輪 M2／M4）。
    derived_from（kb output save --from）：新建的條目記原檔的清冊編號；掃描補登記過的（unbacked）經程式再放一次就拿掉那欄。
    """
    uri = uri or "file://" + str(rel).replace("\\", "/")  # uri、target、backup_key：放在知識庫的別處或登記的來源裡時由呼叫端給（放寬甲）
    key = uri_key(uri)
    target = target or Path(vault) / rel
    digest = sha256_of(target)
    now = _now()
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = load(vault)
        same = [e for e in data["entries"] if _has_location(e, key)]
        active = [e for e in same if e.get("status") == "active"]
        if active:
            entry = active[-1]
            fps = entry.setdefault("fingerprints", [])
            if fps and fps[-1].get("sha256") == digest and not entry.get("unbacked"):
                return entry
            entry.pop("unbacked", None)
            if derived_from:
                entry["derived_from"] = derived_from
            if fps and fps[-1].get("sha256") == digest:
                _write(vault, data["entries"])
                return entry
            fps.append({"sha256": digest, "time": now, "turn": turn_id})
            entry["locations"] = [_loc_of(target, loc["uri"]) if uri_key(loc.get("uri", "")) == key else loc
                                  for loc in entry["locations"]]
            _write(vault, data["entries"])
            return entry
        action = _manifest_action(vault, backup_key or rel, turn_id)
        if not (action == "create" or (action == "modify" and same)):
            return None
        for old in same:  # 同位置後來有新成品：舊的非 active 條目改 superseded（第二輪 R2-3）
            if old.get("status") != "active":
                old["status"] = "superseded"
        entry = {
            "id": _new_id({e.get("id") for e in data["entries"]}),
            "origin": "ai_output",
            "locations": [_loc_of(target, uri)],
            "fingerprints": [{"sha256": digest, "time": now, "turn": turn_id}],
            "read": "ok",
            "status": "active",
            "first_seen": now,
            "created_turn": turn_id,
            "missing_since": None,
        }
        if derived_from:
            entry["derived_from"] = derived_from
        data["entries"].append(entry)
        _write(vault, data["entries"])
        return entry


def register_intake(vault, rel, turn_id, meta, fresh=False, uri=None, target=None):
    """kb intake 收進收件匣的檔（收件匣第 2 點，D-242）：同位置有 active 條目就追加指紋（位置大小時間跟著更新，同 register_output），
    沒有就新建一筆 origin intake、created_turn 是這回合；同位置的舊非 active 條目改 superseded。
    fresh（新收的檔，呼叫端剛建）：一律新建；同位置還記著 active 的（檔在 kb 外被刪、掃描還沒記不見）也改 superseded，不接到舊條目上。
    選填欄 intake = meta（from、name、original_name、pasted、copy，沒有的不寫）加 received（第一次收進來的時間，覆蓋時不改）。回那一筆。"""
    uri = uri or "file://" + str(rel).replace("\\", "/")  # uri、target：放在知識庫的別處或登記的來源裡時由呼叫端給（放寬甲）
    key = uri_key(uri)
    target = target or Path(vault) / rel
    digest = sha256_of(target)
    now = _now()
    info = {k: v for k, v in dict(meta or {}).items() if v not in (None, "", False)}
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = load(vault)
        same = [e for e in data["entries"] if _has_location(e, key)]
        active = [e for e in same if e.get("status") == "active"]
        if active and not fresh:
            entry = active[-1]
            fps = entry.setdefault("fingerprints", [])
            if not fps or fps[-1].get("sha256") != digest:
                fps.append({"sha256": digest, "time": now, "turn": turn_id})
            entry["locations"] = [_loc_of(target, loc["uri"]) if uri_key(loc.get("uri", "")) == key else loc
                                  for loc in entry["locations"]]
            got = dict(entry.get("intake") or {}, **info)
            got.setdefault("received", now)  # 第一次收的時間；覆蓋看那筆指紋的 time（收件匣裁定 6）
            entry["intake"] = got
            _set_read(entry, "ok")
            _write(vault, data["entries"])
            return entry
        for old in same:
            old["status"] = "superseded"
        entry = {
            "id": _new_id({e.get("id") for e in data["entries"]}),
            "origin": "intake",
            "locations": [_loc_of(target, uri)],
            "fingerprints": [{"sha256": digest, "time": now, "turn": turn_id}],
            "read": "ok",
            "status": "active",
            "first_seen": now,
            "created_turn": turn_id,
            "missing_since": None,
            "intake": dict(info, received=now),
        }
        data["entries"].append(entry)
        _write(vault, data["entries"])
        return entry


LINK = "link"


def is_link(entry):
    return entry.get("kind") == LINK


def is_file_uri(uri):
    return str(uri).startswith("file://")


def register_link(vault, url, turn_id, title, type_=None, entities=(), basis=()):
    """kb output link（D-168）：Claude artifact 記成一筆 AI 產出，位置是網址、沒有指紋；同網址已有 active 的原樣回它、不覆蓋
    （測試後修正裁定 14，output 先擋）。呼叫端先備份清冊。"""
    key = uri_key(url)
    now = _now()
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("status") == "active" and is_link(e) and _has_location(e, key)),
                     None)
        if entry is not None:
            return entry
        entry = {"id": _new_id({e.get("id") for e in data["entries"]}), "origin": "ai_output", "kind": LINK,
                 "locations": [{"uri": url}], "fingerprints": [], "read": "ok", "status": "active",
                 "first_seen": now, "created_turn": turn_id, "missing_since": None,
                 "title": title, "type": type_, "entities": list(entities), "basis": list(basis)}
        data["entries"].append(entry)
        _write(vault, data["entries"])
        return entry


def attach_location(vault, link_id, rel, turn_id):
    """kb output save --link：下載回來的檔掛到那筆 link 條目，成為第二個位置，並記一筆指紋。不是 active 的 link 丟 KeyError。"""
    uri = "file://" + str(rel).replace("\\", "/")
    target = Path(vault) / rel
    digest = sha256_of(target)
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == link_id), None)
        if entry is None or not is_link(entry) or entry.get("status") != "active":
            raise KeyError(link_id)
        key = uri_key(uri)
        entry["locations"] = [loc for loc in entry["locations"] if uri_key(loc.get("uri", "")) != key]
        entry["locations"].append(_loc_of(target, uri))
        entry.setdefault("fingerprints", []).append({"sha256": digest, "time": _now(), "turn": turn_id})
        _write(vault, data["entries"])
        return entry


def detach_location(vault, entry_id, rel):
    """versions revert 刪了線上文件下載回來的檔（B-402）：只把那個 file:// 位置從 link 條目拿掉，條目與網址照舊。
    回有沒有改；不是 link 或沒有那個位置不動。呼叫端先備份清冊。"""
    key = uri_key("file://" + str(rel).replace("\\", "/"))
    with FileLock(_path(vault)):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == entry_id), None)
        if entry is None or not is_link(entry) or not _has_location(entry, key):
            return False
        entry["locations"] = [loc for loc in entry["locations"] if uri_key(loc.get("uri", "")) != key]
        _write(vault, data["entries"])
        return True


def outputs_of_turn(vault, turn_id):
    return [e for e in load(vault)["entries"] if e.get("created_turn") == turn_id and e.get("status") == "active"]


def set_status(vault, ids, status):
    ids = set(ids)
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = load(vault)
        for entry in data["entries"]:
            if entry.get("id") in ids:
                entry["status"] = status
        _write(vault, data["entries"])


def set_skip(vault, ids, kind, locked=False):
    """選填欄 skip_kind（客戶設定檔說「不整理」的種類，D-113）：kind 是 None 就拿掉欄。呼叫端先備份。
    locked：呼叫端已持有清冊的鎖（cards skip 整段包在鎖裡，測試後修正裁定 13）。
    scan／apply／reconcile 對既有條目原樣保留它，不在 _migrate 裡補。"""
    ids = set(ids)
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)

    def change():
        data = load(vault)
        for entry in data["entries"]:
            if entry.get("id") in ids:
                if kind is None:
                    entry.pop("skip_kind", None)
                else:
                    entry["skip_kind"] = kind
        _write(vault, data["entries"])
    if locked:
        change()
        return
    with FileLock(p):
        change()


def set_card_mode(vault, fid, mode, track, turn_id):
    """選填欄 card_mode（"pointer" 指路卡；沒有或 "full" 是完整卡）與 track（指路卡要不要記過程，沒有當 true；放寬丙 11，D-331）。
    mode 是 "full" 就拿掉 card_mode；track 是 None 不動那欄。鎖裡備份再寫，沒變什麼都不做；回有沒有寫。清冊沒有這個編號丟 KeyError。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == fid), None)
        if entry is None:
            raise KeyError(fid)
        before = (entry.get("card_mode"), entry.get("track"))
        if mode == "pointer":
            entry["card_mode"] = "pointer"
        else:
            entry.pop("card_mode", None)
        if track is not None:
            entry["track"] = bool(track)
        if before == (entry.get("card_mode"), entry.get("track")):
            return False
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        _write(vault, data["entries"])
    return True


def set_archived(vault, ids, info, turn_id):
    """選填欄 archived（{"date","reason","turn"}；放寬丙 12，D-332）：info 是 None 就拿掉欄。鎖裡備份再寫，沒變不寫；
    回真的改了的編號。清冊沒有的編號丟 KeyError。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        by_id = {e.get("id"): e for e in data["entries"]}
        missing = [fid for fid in ids if fid not in by_id]
        if missing:
            raise KeyError(missing[0])
        hit = [fid for fid in ids if bool(by_id[fid].get("archived")) == (info is None)]  # 已封存的再封存、沒封存的拿掉，都不動
        if not hit:
            return []
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        for fid in hit:
            if info is None:
                by_id[fid].pop("archived", None)
            else:
                by_id[fid]["archived"] = dict(info)
        _write(vault, data["entries"])
    return hit


def set_agenda_fp(vault, fid, fp, turn_id):
    """選填欄 agenda_fp（D-140）：製卡者對這張卡抽完日期時，那張卡的指紋（前 12 碼，同日程條目的 origin.fp）。
    卡重做指紋就變，記號自然不算。scan／apply／reconcile 對既有條目原樣保留它（同 skip_kind）。
    鎖裡備份再寫，值沒變什麼都不做；回有沒有寫。清冊沒有這個編號丟 KeyError。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == fid), None)
        if entry is None:
            raise KeyError(fid)
        if entry.get("agenda_fp") == fp:
            return False
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        entry["agenda_fp"] = fp
        _write(vault, data["entries"])
    return True


def clear_agenda_fp(vault, pick, turn_id):
    """kb agenda rescan（B-820）：pick(entry) 為真、記過 agenda_fp 的條目拿掉這欄，下一次日程批次重抽這幾張卡
    （同卡同種類同日期同文字 agenda add 不重複加）。鎖裡備份再寫；回拿掉的編號。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        hit = [e for e in data["entries"] if e.get("agenda_fp") and pick(e)]
        if hit:
            from kb._lib import turn
            turn.backup(vault, INVENTORY_POSIX, turn_id)
            for e in hit:
                del e["agenda_fp"]
            _write(vault, data["entries"])
    return [e["id"] for e in hit]


def set_credential_declined(vault, fid, day, turn_id):
    """選填欄 credential_declined（密碼與守門 D-181 第 1 點）：檔名像密碼、客戶說不要讀（或 AI 判斷不是同一種）的日期，
    之後 asks 不再問。鎖裡備份再寫，已經記過就不改；回有沒有寫。清冊沒有這個編號丟 KeyError。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == fid), None)
        if entry is None:
            raise KeyError(fid)
        if entry.get("credential_declined"):
            return False
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        entry["credential_declined"] = day
        _write(vault, data["entries"])
    return True


def _readable_ids(vault):
    """有效「可以讀」裁示掛的編號；rulings.json 讀不到當沒有（照記 credential）。"""
    try:
        from kb._lib import rulings
        return rulings.readable_ids(vault)
    except Exception:  # noqa: BLE001  裁示讀不到不能讓掃描掛掉
        return set()


def set_redo(vault, fid, value, turn_id):
    """選填欄 redo（kb cards redo，D-147 第一種）：value 是那張卡檔現在的 sha256 前 12 碼。鎖裡備份再寫，值沒變什麼都不做；
    回有沒有寫。清冊沒有這個編號丟 KeyError。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        entry = next((e for e in data["entries"] if e.get("id") == fid), None)
        if entry is None:
            raise KeyError(fid)
        if entry.get("redo") == value and "redo_why" not in entry:
            return False
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        entry["redo"] = value
        entry.pop("redo_why", None)
        _write(vault, data["entries"])
    return True


def set_redo_many(vault, values, turn_id, why=None):
    """整批標要重做（kb cards redo --job，B 段整批重做）：values 是 {編號: 卡檔 sha 前 12 碼}；一把鎖、備份一次、寫一次，
    值沒變的跳過。回寫了的編號。清冊沒有的編號丟 KeyError。
    why 記進選填欄 redo_why（程式自己找到的原因，D-613）：卡重寫後 redo 拿掉、redo_why 留著；沒給（客戶說的）就清掉。"""
    p = _path(vault)
    with FileLock(p):
        data = load(vault)
        by_id = {e.get("id"): e for e in data["entries"]}
        missing = [fid for fid in values if fid not in by_id]
        if missing:
            raise KeyError(missing[0])
        hit = [fid for fid, v in values.items() if (by_id[fid].get("redo"), by_id[fid].get("redo_why")) != (v, why)]
        if not hit:
            return []
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        for fid in hit:
            by_id[fid]["redo"] = values[fid]
            by_id[fid].pop("redo_why", None)
            if why:
                by_id[fid]["redo_why"] = why
        _write(vault, data["entries"])
    return hit


def follow_redo(vault, changes, turn_id, undo=None, locked=False):
    """程式自己改寫了卡檔（改掛、改名、搬卡；測試第一輪後裁定 6）：changes 是 {卡編號: (改寫前 sha, 改寫後 sha)}，
    redo 記號等於改寫前的就換成改寫後的，記號照樣有效。有動到才在鎖裡備份、寫；undo（entities._Undo）給了先記舊內容；
    locked：呼叫端已持有清冊的鎖。回有沒有寫。"""
    changes = {k: v for k, v in changes.items() if v[0] and v[1] and v[0] != v[1]}
    p = _path(vault)
    if not changes or not p.exists():
        return False
    with contextlib.nullcontext() if locked else FileLock(p):
        data = load(vault)
        hits = [e for e in data["entries"] if e.get("id") in changes and e.get("redo") == changes[e["id"]][0]]
        if not hits:
            return False
        from kb._lib import turn
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        if undo is not None:
            undo.file(INVENTORY_POSIX)
        for e in hits:
            e["redo"] = changes[e["id"]][1]
        _write(vault, data["entries"])
    return True


def swap_ids(value, swap):
    """筆記清乾淨（D-639）：value（字串、清單、物件，可以巢狀）裡的清冊編號照 swap（{收掉的編號: {"id": 留下的, …}}）換掉；
    清單裡因此重複的字串只留第一個，其他原樣。回新的，不改原來的。"""
    if isinstance(value, str):
        for old, new in swap.items():
            if old in value:
                value = re.sub(rf"(?<![0-9A-Za-z_-]){re.escape(old)}(?![0-9A-Za-z_-])", new["id"], value)
        return value
    if isinstance(value, dict):
        return {swap_ids(k, swap): swap_ids(v, swap) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    out, kept = [], {new["id"] for new in swap.values()}
    for v in (swap_ids(v, swap) for v in value):
        if not (isinstance(v, str) and v in kept and v in out):
            out.append(v)
    return out


def swap_refs(refs, swap):
    """出處清單 [{"id","fp"}]（裁示的 cards、推算的 basis）換編號，同一張只留一條。fp 原本等於收掉那張現在的（was）才換成留下那張的，
    原本就對不上的不動；兩條併成一條時留對不上的那條，要重對、要重算的提醒不會消失（裁定 4）。"""
    out = []
    for r in refs or []:
        new = swap.get(r.get("id")) if isinstance(r, dict) else None
        if new:
            r = dict(r, id=new["id"], fp=new["fp"] if r.get("fp") == new["was"] else r.get("fp"))
        now = {x["id"]: x["fp"] for x in swap.values()}.get(r.get("id")) if isinstance(r, dict) else None
        same = next((n for n, x in enumerate(out) if now is not None and isinstance(x, dict) and x.get("id") == r["id"]), None)
        if same is None:
            out.append(r)
        elif out[same].get("fp") == now:
            out[same] = r
    return out


def unskip_kinds(vault, kinds, turn_id=None):
    """skip_kind 是 kinds 之一的條目拿掉該欄，回動到的 id；有動到才在鎖裡備份（給了 turn_id）、寫。"""
    kinds = set(kinds)
    p = _path(vault)
    if not kinds or not p.exists():
        return []
    with FileLock(p):
        data = load(vault)
        hits = [e for e in data["entries"] if e.get("skip_kind") in kinds]
        if not hits:
            return []
        if turn_id:
            from kb._lib import turn
            turn.backup(vault, INVENTORY_POSIX, turn_id)
        for e in hits:
            e.pop("skip_kind", None)
        _write(vault, data["entries"])
    return [e["id"] for e in hits]


# ---------- 走訪 ----------

def _skipped_name(name):
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, pat.lower()) for pat in SKIP_NAMES)


def _skip_path(name, full, skip):
    """看路徑就知道不走訪的：. 開頭、skip（_fs_key 的集合）裡的。"""
    return name.startswith(".") or bool(skip and _fs_key(full) in skip)


def _item_kind(name, st, is_link):
    """一項是 "dir"（往下走）、"file"（列出來）還是 None（略過：連結、隱藏或系統屬性、重解析點、暫存名、特殊檔）。"""
    attrs = getattr(st, "st_file_attributes", 0)
    if is_link or attrs & HIDDEN_OR_SYSTEM:
        return None
    if stat_lib.S_ISDIR(st.st_mode):
        return None if attrs & REPARSE_POINT else "dir"
    if stat_lib.S_ISREG(st.st_mode):
        if attrs & REPARSE_POINT and not attrs & PLACEHOLDER_ATTRS:
            return None
        return None if _skipped_name(name) else "file"
    return None


def _items(base, rel_dir):
    """一個夾那一層的 DirEntry，照名字排；夾開不了丟 OSError。"""
    with os.scandir(long_path(f"{base}/{rel_dir}" if rel_dir else base)) as it:
        return sorted(it, key=lambda item: item.name)


def _level(base, rel_dir, items, skip):
    """_items 的一層篩過：回 (kind, 相對路徑, stat, 錯誤一句)，kind 是 "dir"、"file"、"error"，略過的不回。
    walk 與 list_folder 共用，哪些檔要略過只寫在這裡。"""
    for item in items:
        name = item.name
        rel = f"{rel_dir}/{name}" if rel_dir else name
        if _skip_path(name, f"{base}/{rel}", skip):
            continue
        try:
            st = item.stat(follow_symlinks=False)
            is_link = item.is_symlink()
        except OSError as e:
            yield "error", rel, None, f"無法讀取：{e.strerror or e}"
            continue
        kind = _item_kind(name, st, is_link)
        if kind is not None:
            yield kind, rel, st, None


def walk(root, skip_roots=(), should_stop=None):
    """os.scandir 迭代（不遞迴呼叫）、經 long_path，回 (相對路徑, stat, None) 或 (相對路徑, None, 錯誤一句)。
    跳過 . 開頭、隱藏或系統屬性、重解析點（不跟不列，I-021；帶占位屬性的檔例外，交給 read_kind 判 placeholder）、
    skip_roots（排除夾、排除單檔、總資料夾）、暫存名。開不了的夾 yield 錯誤繼續走。
    should_stop 每走完一個夾問一次，回真就停。同一個夾裡照名字排，結果可重現。"""
    base = str(root).replace("\\", "/").rstrip("/")
    skip = {_fs_key(s) for s in skip_roots}
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        try:
            items = _items(base, rel_dir)
        except OSError as e:
            yield rel_dir, None, f"無法開啟資料夾：{e.strerror or e}"
            continue
        subdirs = []
        for kind, rel, st, err in _level(base, rel_dir, items, skip):
            if kind == "dir":
                subdirs.append(rel)
            else:
                yield rel, st, err
        stack.extend(reversed(subdirs))
        if should_stop is not None and should_stop():
            return


def read_kind(rel_segments, st, size_cap, credential=True):
    """回 (read, error)：占位檔 → placeholder；來源根以下的段命中憑證樣式 → credential（總資料夾內部 credential=False，D-081）；
    超過 size_cap → too_large；其餘 ok。error 只有算指紋失敗才有，這裡一律 None。"""
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & PLACEHOLDER_ATTRS or getattr(st, "st_flags", 0) & SF_DATALESS:
        return "placeholder", None
    if credential and credentials.match_segment(rel_segments) is not None:
        return "credential", None
    if st.st_size > size_cap:
        return "too_large", None
    return "ok", None


def _raw_specs(vault):
    try:
        raw = sources_lib.load_raw(vault)
    except (OSError, ValueError):
        return {}
    return {(s.get("id") or s.get("alias", "")): s.get("spec", "") for s in raw["sources"]}


def _is_link(path):
    """跟 walk 一樣的重解析點判斷（symlink、junction、屬性 0x400）。"""
    try:
        st = os.lstat(long_path(path))
    except OSError:
        return False
    return stat_lib.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE_POINT)


def roots(vault, sources):
    """回 (要掃的根, 這台電腦找不到的來源, 錯誤)。根：每個登記來源（排除與總資料夾不進去）、知識庫（型別夾）、收件匣、AI 產出。
    spec 展不開（只算 kind source，審閱裁定 2）或來源根不是資料夾 → missing_sources [{alias, spec, id}]。
    收件匣、AI 產出的根是連結就不掃（會走到總資料夾外、又不查憑證），錯誤記「<區> 是連結，不掃」（審閱裁定 38）。"""
    vault_s = str(vault)
    vault_n = normalize(vault_s, None)
    specs = _raw_specs(vault)
    out, missing, errors = [], [], []
    for u in sources.unresolved:
        if u.get("kind") == "source":
            missing.append({"alias": u["alias"], "spec": u["spec"], "id": u.get("id", "")})
    for src in sources.entries:
        if not os.path.isdir(long_path(src["path"])):
            missing.append({"alias": src["alias"], "spec": specs.get(src["id"] or src["alias"], src["root"]),
                            "id": src["id"]})
            continue
        skip = [ex["root"] for ex in src["excludes"]]
        if inside(vault_n, src["root"]):
            skip.append(vault_n)
        out.append({"alias": src["alias"], "path": src["path"], "origin": "client_file", "kind": "source",
                    "skip": skip, "credential": True})
    vskip = [ex["root"] for ex in getattr(sources, "vault_excludes", [])]  # 知識庫裡使用者的不讀夾（放寬甲 四.2）
    out.append({"alias": KNOWLEDGE, "path": vault_s, "origin": "client_file", "kind": "knowledge", "skip": vskip,
                "credential": False})
    for alias, origin in ((HOLD, "intake"),):  # 暫存區裡掃描才看到的檔：誰放的看不出來，當使用者放的（對話收件）；AI 經程式或 hook 放的已登記成 ai_output
        area = os.path.join(vault_s, alias)
        if _is_link(area):
            errors.append({"path": f"file://{alias}", "error": f"{alias} 是連結，不掃"})
        elif os.path.isdir(long_path(area)):
            out.append({"alias": alias, "path": area, "origin": origin, "kind": "area", "skip": vskip, "credential": False})
    return out, missing, errors


def _is_card(rel, base=None):
    """型別夾第三層的 .md：檔名等於夾名，或檔頭前 4 KB 解析得到「編號」且以 e- 開頭（夾被改名、卡還是舊名，
    實體與綜合卡第 8 點），都是綜合卡、不入冊。讀不了的照舊入冊。"""
    parts = rel.split("/")
    if len(parts) != 3 or not parts[2].casefold().endswith(".md"):
        return False
    if parts[2].casefold() == (parts[1] + ".md").casefold():
        return True
    if base is None:
        return False
    from kb._lib.entities import head_id
    eid = head_id(long_path(os.path.join(base, *parts)))
    return bool(eid and eid.startswith("e-"))


def _vault_top_skipped(name):
    """知識庫根第一層不當型別夾的：隱藏夾與保留夾。"""
    return name.startswith(".") or name.casefold() in VAULT_RESERVED_DIRS


def _walked_dir(root, rel_dir):
    """走訪會不會走到 root（roots() 的一個根）底下的這個夾：每一段照 walk、_iter_root 的規則看。"""
    parts = rel_dir.split("/") if rel_dir else []
    if root["kind"] == "knowledge" and (not parts or _vault_top_skipped(parts[0])):
        return False  # 知識庫根直接放的檔不掃
    base, skip, here = str(root["path"]).replace("\\", "/").rstrip("/"), {_fs_key(s) for s in root["skip"]}, ""
    for name in parts:
        here = f"{here}/{name}" if here else name
        if _skip_path(name, f"{base}/{here}", skip):
            return False
        try:
            st = os.lstat(long_path(f"{base}/{here}"))
        except OSError:
            return False
        if _item_kind(name, st, stat_lib.S_ISLNK(st.st_mode)) != "dir":
            return False
    return True


def excluded_in(root, rel):
    """這個位置在不在不讀的夾裡、或就是不讀的檔；只比字串，不碰磁碟（每句開頭用，D-648）。"""
    full, skip = str(root["path"]).replace("\\", "/").rstrip("/"), {_fs_key(s) for s in root["skip"]}
    for name in rel.split("/") if skip else ():
        full = f"{full}/{name}"
        if _fs_key(full) in skip:
            return True
    return False


def list_folder(root, rel_dir):
    """只列一個夾那一層，scan 會列的檔才回 (相對路徑, stat)（D-648）。走訪不到的夾回空的；開不了丟 OSError。"""
    if not _walked_dir(root, rel_dir):
        return
    base = str(root["path"]).replace("\\", "/").rstrip("/")
    for kind, rel, st, _err in _level(base, rel_dir, _items(base, rel_dir), {_fs_key(s) for s in root["skip"]}):
        if kind == "file" and not (root["kind"] == "knowledge" and _is_card(rel, root["path"])):
            yield rel, st


def seen_file(root, rel, walked=None):
    """這個檔現在在、而且 scan 會列：回 stat，不然 None（D-648，規則同 list_folder）。
    walked：一次看很多檔時給同一個 dict，同一個夾只看一次。"""
    walked = {} if walked is None else walked
    rel_dir, _, name = rel.rpartition("/")
    full = f"{str(root['path']).replace(chr(92), '/').rstrip('/')}/{rel}"
    if _skip_path(name, full, {_fs_key(s) for s in root["skip"]}):
        return None
    try:
        st = os.lstat(long_path(full))
    except OSError:
        return None
    if _item_kind(name, st, stat_lib.S_ISLNK(st.st_mode)) != "file":
        return None
    key = (root["alias"], rel_dir)
    if key not in walked:
        walked[key] = _walked_dir(root, rel_dir)
    if not walked[key]:
        return None
    return None if root["kind"] == "knowledge" and _is_card(rel, root["path"]) else st


def _iter_root(root, stopper):
    if root["kind"] != "knowledge":
        yield from walk(root["path"], root["skip"], stopper)
        return
    base = root["path"]
    try:
        with os.scandir(long_path(base)) as it:
            tops = sorted(it, key=lambda item: item.name)
    except OSError as e:
        yield "", None, f"無法開啟資料夾：{e.strerror or e}"
        return
    for item in tops:
        if stopper.stopped:
            return
        name = item.name
        if _vault_top_skipped(name):
            continue
        try:
            st = item.stat(follow_symlinks=False)
            is_link = item.is_symlink()
        except OSError:
            continue
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & HIDDEN_OR_SYSTEM:
            continue
        if is_link or attrs & REPARSE_POINT:  # 型別夾是連結：不掃，記一項（審閱裁定 38）
            yield name, None, f"{KNOWLEDGE}/{name} 是連結，不掃"
            continue
        if not stat_lib.S_ISDIR(st.st_mode):
            continue
        skip = {_fs_key(x) for x in root.get("skip") or []}
        if skip and _fs_key(f"{str(base).replace(chr(92), '/').rstrip('/')}/{name}") in skip:
            continue
        for rel, fst, err in walk(os.path.join(base, name), root.get("skip") or (), stopper):
            full = f"{name}/{rel}" if rel else name
            if err is None and _is_card(full, base):
                continue  # 綜合卡是 AI 筆記，不入冊
            yield full, fst, err


def _same_loc(dormant_hit, rec):
    e, loc = dormant_hit
    return (e.get("status") in DORMANT and loc.get("size") == rec["loc"]["size"]
            and loc.get("mtime") == rec["loc"]["mtime"])


def _same_stat(a, b):
    return a.get("size") == b.get("size") and a.get("mtime") == b.get("mtime")


class _Stopper:
    """快速模式的時間預算：每走完一個夾問一次，經過時間 >= 上限就停（審閱裁定 19），停了就一直停。"""

    def __init__(self, seconds):
        self.seconds = seconds
        self.start = _clock()
        self.stopped = False

    def __call__(self):
        if not self.stopped and self.seconds is not None and _clock() - self.start >= self.seconds:
            self.stopped = True
        return self.stopped


# ---------- 比對 ----------

def _drop_retired(vault, entries, away, here, report, now):
    """停用的電腦留下的舊位置（B-941、D-632）：同一筆在這台有檔（here 是這次看到的位置鍵），另一個位置這台沒看過（away）、
    登記它的電腦超過 RETIRED_DAYS 天沒寫過任何流水檔 → 拿掉那個位置，報成搬動；同路徑的另一筆（B-935）跟著搬。
    同路徑有任何一筆是還在用的電腦登記的、或查不到是誰登記的，都不動。判錯時那台再掃描會把位置加回來（scan 的 put_back）。"""
    from kb._lib import streams

    def key_of(loc):
        return uri_key(loc.get("uri", ""))
    active = [e for e in entries if e.get("status") == "active"]
    at = {}  # 位置鍵 → 登記在那裡的條目
    for e in active:
        for loc in e["locations"]:
            if key_of(loc) in away and not has_local(loc):
                at.setdefault(key_of(loc), []).append(e)
    old = {}  # 舊位置鍵 → 這台的位置
    for key, rows in at.items():
        mine = next(((loc, e.get("read")) for e in rows for loc in e["locations"] if has_local(loc) and key_of(loc) in here), None)
        if mine is not None:
            old[key] = mine
    if not old:
        return
    owners = streams.location_owners(vault, {e.get("id") for key in old for e in at[key]})
    limit, idle, me = datetime.fromisoformat(now) - timedelta(days=RETIRED_DAYS), {}, streams.machine_id(vault)

    def retired(mid):
        if mid not in idle:
            try:
                last = streams.last_write(vault, mid) if mid and mid != me else None
            except (OSError, ValueError):  # 那台有檔讀不懂：不知道就當還在用
                last = None
            idle[mid] = last is not None and last < limit
        return idle[mid]
    for key, (mine, read) in old.items():
        if not all(retired(owners.get(e.get("id"), {}).get(key)) for e in at[key]):
            continue
        for e in at[key]:
            gone = next(loc for loc in e["locations"] if key_of(loc) == key)
            rest = [loc for loc in e["locations"] if loc is not gone]
            if not any(has_local(loc) and key_of(loc) in here for loc in rest):  # 同路徑的另一筆：跟到新位置
                new = dict(mine)
                if not _spots(e.get("fingerprints") or [], new.get("fp")):
                    new.pop("fp", None)  # 兩筆的指紋清單不一樣：下次掃描再對
                rest = [loc for loc in rest if key_of(loc) != key_of(mine)] + [new]
                _set_read(e, read)
            e["locations"] = rest
            move = [gone["uri"], mine["uri"]]
            if move not in report["moved"]:
                report["moved"].append(move)
            if len(rest) == 1:  # 剩這一個位置：是搬動，不是多一份
                report["duplicates"] = [d for d in report["duplicates"] if d != [mine["uri"], e.get("id")]]


def scan(vault, sources, *, quick=False, only_roots=None, now=None, seconds=None, hash_budget=None):
    """D-094 的比對，不寫檔、不碰回合（審閱裁定 6）。回 Report dict（見 spec「資料與介面格式」，多 still_missing、restored）。
    quick：開場用；新檔只在大小等於這次不見的位置、休眠條目或任何已知位置時才算指紋，受讀取預算與時間預算。
    only_roots：別名清單，只掃那些根；total、by_source、added 等都只算掃到的（審閱裁定 8）。
    seconds、hash_budget：quick 時蓋過 changes_quick_seconds、changes_quick_hash_budget_bytes（每句開頭與答完的比對用自己的上限，放寬丙）。"""
    now = now or _now()
    size_cap = config.get(vault, "fingerprint_max_bytes")
    if quick:
        hash_budget = config.get(vault, "changes_quick_hash_budget_bytes") if hash_budget is None else hash_budget
        seconds = config.get(vault, "changes_quick_seconds") if seconds is None else seconds
    budget = {"left": hash_budget if quick else None, "out": False}
    stopper = _Stopper(seconds if quick else None)
    entries = copy.deepcopy(load(vault)["entries"])
    readable = _readable_ids(vault)  # 密碼與守門：有「可以讀」裁示的條目
    all_roots, missing_sources, root_errors = roots(vault, sources)
    if only_roots is not None:
        wanted = {a.casefold() for a in only_roots}
        all_roots = [r for r in all_roots if r["alias"].casefold() in wanted]
        missing_sources = [m for m in missing_sources if m["alias"].casefold() in wanted]
        root_errors = [e for e in root_errors if split_uri(e["path"] + "/")[0].casefold() in wanted]
    report = {"added": [], "modified": [], "missing": [], "still_missing": [], "moved": [], "duplicates": [],
              "restored": [], "unchanged": 0, "total": 0, "by_source": {},
              "read_counts": {k: 0 for k in READ_PROBLEMS}, "read_examples": {}, "errors": [],
              "missing_sources": missing_sources, "incomplete": False, "entries": entries}

    # 1. 走訪
    found, walked, protected = [], set(), []
    for err in root_errors:  # 是連結的區：記錯誤，底下已知位置原樣不動
        report["errors"].append(err)
        protected.append(uri_key(err["path"]))
    for root in all_roots:
        if stopper.stopped:
            break
        alias = root["alias"]
        for rel, st, err in _iter_root(root, stopper):
            if err is not None:
                where = f"file://{alias}/{rel}" if rel else f"file://{alias}"
                report["errors"].append({"path": where, "error": err})
                protected.append(uri_key(where))
                continue
            segs = rel.split("/")
            read, _ = read_kind(segs, st, size_cap, credential=root["credential"])
            uri = make_uri(alias, rel)
            found.append({"uri": uri, "key": uri_key(uri), "path": os.path.join(root["path"], *segs), "st": st,
                          "read": read, "error": None, "root": root,
                          "loc": {"uri": uri, "size": st.st_size, "mtime": mtime_str(st.st_mtime)}})
        if not stopper.stopped:
            walked.add(alias.casefold())

    def checked(key):
        """這個位置這次有確實看過它在不在：根走完了、不在開不了的夾底下。"""
        if split_uri(key)[0] not in walked:
            return False
        return not any(key == p or key.startswith(p + "/") for p in protected)

    def out_of_time():
        """快速模式：每算一個指紋前查剩餘時間（審閱裁定 31）；到了就不再算，這次 incomplete。"""
        return stopper()

    def cloud(rec):
        """讀內容之前一刻再看一次屬性：只在雲端（RECALL_ON_DATA_ACCESS、OFFLINE…）就不讀，記成 placeholder
        （manage 第二版第五輪：指紋、內容指紋、快速比對預算都不碰）。"""
        if _attrs_now(rec["path"]) & PLACEHOLDER_ATTRS or _flags_now(rec["path"]) & SF_DATALESS:
            rec["read"] = "placeholder"
            return True
        return False

    def digest_of(rec):
        size = rec["st"].st_size
        if cloud(rec):
            return None
        if out_of_time():
            return None
        if budget["left"] is not None:
            if budget["out"] or size > budget["left"]:
                budget["out"] = True  # 讀取總量到頂後不再算（I-081）
                return None
            budget["left"] -= size
        try:
            digest = sha256_of(rec["path"], should_stop=stopper)
        except OSError as e:
            rec["read"], rec["error"] = "error", f"無法讀取：{e.strerror or e}"
            return None
        return digest  # 算到一半時間到是 None：放棄這個檔，這次 incomplete

    def digest_once(rec):
        if "digest" not in rec:
            rec["digest"] = digest_of(rec)
        return rec["digest"]

    def text_of(rec):
        if cloud(rec) or out_of_time():
            return None
        return content_fp.text_fingerprint(rec["path"], should_stop=stopper)

    def newlines_of(rec):
        """純文字檔兩種換行的指紋（B-937）；同一份只算一次，不是純文字、讀不了回空的。"""
        if "newlines" not in rec:
            rec["newlines"] = None if cloud(rec) or out_of_time() else content_fp.newline_shas(rec["path"], should_stop=stopper)
        return rec["newlines"] or ()

    def adopt(fp, digest):
        """內容沒變、只差換行：現行那筆換成這次的位元組指紋，原本的留作內容指紋（舊卡靠它對上）。"""
        fp.setdefault("text_sha256", fp["sha256"])
        fp["sha256"] = digest

    def heal(fps, rec):
        """舊版把只差換行的記成一筆新指紋：往前找同一份內容，補上內容指紋。都不是就記自己的，下次不再讀。"""
        shas = newlines_of(rec)
        if not shas:
            return
        same = [fp for fp in fps[:-1] if fp.get("sha256") in shas or fp.get("text_sha256") in shas]
        if fps[-1].get("sha256") not in shas:
            same = []  # 換行混用，或檔剛好又變了
        text = (same[0].get("text_sha256") or same[0]["sha256"]) if same else fps[-1].get("sha256")
        for fp in same + [fps[-1]]:
            fp["text_sha256"] = text

    def text_once(rec):
        if "text" not in rec:
            rec["text"] = text_of(rec)
        return rec["text"]

    def which(fps, rec):
        """這台的檔（算過 digest）是清冊的哪一筆：先比位元組，再比內容，再比只差換行的；同一份出現幾次取最後，都不是回 None。"""
        for shas in (lambda: {rec.get("digest")}, lambda: {text_once(rec)}, lambda: set(newlines_of(rec))):
            got = shas() - {None}
            hit = [i for i, fp in enumerate(fps) if got & {fp.get("sha256"), fp.get("text_sha256")}]
            if hit:
                return _spots(fps, _fp_key(fps[hit[-1]]))[-1]
        return None

    def loc_of(e, rec):
        """這次看到的位置，記上這台那份對到 e 的哪一筆（每筆各一份：同路徑兩筆的指紋清單不一定一樣）。"""
        loc = dict(rec["loc"])
        if rec.get("digest"):
            fps = e.get("fingerprints") or []
            i = which(fps, rec)
            loc["fp"] = rec["digest"] if i is None else _fp_key(fps[i])
        return loc

    def fingerprint(digest, text):
        fp = {"sha256": digest}
        if text:
            fp["text_sha256"] = text
        fp.update(time=now, turn=None)
        return fp

    live = {}
    for e in entries:
        if e.get("status") in LIVE:
            for loc in e.get("locations") or []:
                live.setdefault(uri_key(loc.get("uri", "")), []).append(e)  # 兩台各登記一次的同一份會有兩筆（B-935）

    # 2. 已知位置
    seen, unknown, changed = set(), [], {}

    def waiting(fps, old, rec):
        """檔不是現行那份：是別台的新內容還沒同步到（D-632），不是這台改的？
        這台第一次看到這個位置、而且就是較早的那份；或本來就停在較早的那份，內容沒變、或往後走了幾版還沒到最後。
        往前退、不知道原本是哪一份、同一份出現不只一次分不出前後的，都算這台改的。"""
        i = which(fps, rec)
        if i is None or i == len(fps) - 1:
            return False
        if not has_local(old):
            return True
        now, was = _spots(fps, _fp_key(fps[i])), _spots(fps, old.get("fp"))
        if not was or was[-1] == len(fps) - 1:
            return False
        return now == was or (len(now) == len(was) == 1 and now[0] > was[0])

    def known(e, rec, newest):
        """已知位置的一筆對一次；回 "modified"、"unchanged"，讀不了回 None。
        newest：同路徑的幾筆記的內容不一樣時（舊版只更新其中一筆，B-935）最後更新的那筆指紋；檔就是那份才讓這筆跟上，
        不是（這台的檔還沒同步到）就不動，免得把別台的新指紋蓋回舊的。"""
        idx = next(i for i, loc in enumerate(e["locations"]) if uri_key(loc.get("uri", "")) == rec["key"])
        old = e["locations"][idx]
        if rec["read"] == "credential" and e.get("id") in readable:
            rec["read"] = "ok"  # 有「可以讀」裁示：照一般檔（D-183）
        same = old.get("size") == rec["loc"]["size"] and old.get("mtime") == rec["loc"]["mtime"]
        loc = e["locations"][idx] = dict(rec["loc"])  # 只改大小寫的改名：鍵相同算不動，存新大小寫（審閱裁定 12）
        if same and old.get("fp"):
            loc["fp"] = old["fp"]
        if rec["read"] != "ok":
            _set_read(e, rec["read"])
            return "unchanged" if same else "modified"
        fps = e.setdefault("fingerprints", [])
        if same:
            _set_read(e, "ok")
            if not fps and not quick:  # 之前是占位檔或太大、這次讀得到：補一筆指紋，不算變動
                digest = digest_once(rec)
                if digest:
                    fps.append(fingerprint(digest, text_once(rec)))
                    loc["fp"] = _fp_key(fps[-1])
                elif rec["read"] == "placeholder":
                    _set_read(e, "placeholder")
            elif len(fps) > 1 and not quick:
                if not fps[-1].get("text_sha256"):
                    heal(fps, rec)
                if not loc.get("fp"):  # 0.67.6 以前掃過的：讀一次記下是哪一筆，之後不重讀（D-632）
                    if digest_once(rec):
                        e["locations"][idx] = loc = loc_of(e, rec)
                    elif rec["read"] == "placeholder":
                        _set_read(e, "placeholder")
                    else:  # 現在打不開：下次再讀，不算這份檔讀不到
                        rec["read"], rec["error"] = "ok", None
            drifted = newest and fps and fps[-1].get("sha256") != newest.get("sha256")
            if not drifted or digest_once(rec) != newest.get("sha256"):
                return "unchanged"
        digest = digest_once(rec)
        if rec["read"] == "error":
            _set_read(e, "error", rec["error"])
            return None
        if rec["read"] == "placeholder":  # 算之前一刻變成只在雲端：不讀，當修改
            _set_read(e, "placeholder")
            return "modified"
        _set_read(e, "ok")
        if digest is None:  # 讀取預算用完：變了就當修改
            return "modified"
        last = fps[-1] if fps else None
        if last and last.get("sha256") == digest:
            loc["fp"] = _fp_key(last)
            return "unchanged"  # 假變動：只更新位置大小時間
        text = text_once(rec)
        if last and text and last.get("text_sha256") == text:
            last["sha256"] = digest  # OOXML 另存內容沒變（D-096）：現行那筆原地換新，不追加、不報
            loc["fp"] = _fp_key(last)
            return "unchanged"
        if last and not text and {last.get("sha256"), last.get("text_sha256")} & set(newlines_of(rec)):
            adopt(last, digest)  # 純文字只差換行（B-937）
            loc["fp"] = _fp_key(last)
            return "unchanged"
        if not same and not (newest and newest.get("sha256") == digest) and waiting(fps, old, rec):
            e["locations"][idx] = loc_of(e, rec)
            return "unchanged"
        changed.setdefault(id(e), (e, []))[1].append((rec, digest, text))
        return "modified"

    for rec in found:
        if rec["key"] not in live:
            unknown.append(rec)
            continue
        seen.add(rec["key"])
        rows = live[rec["key"]]
        lasts = [e["fingerprints"][-1] for e in rows if e.get("fingerprints")] if len(rows) > 1 and not quick else []
        newest = max(lasts, key=lambda fp: str(fp.get("time") or ""), default=None)
        got = [known(e, rec, newest) for e in rows]
        if "modified" in got:
            report["modified"].append(rec["uri"])
        elif "unchanged" in got:
            report["unchanged"] += 1

    # 2b. 內容真的變了：這筆看到的位置全改成同一份 → 追加指紋；只改了其中幾處 → 改了的拆成新條目（審閱裁定 27）
    taken = {e.get("id") for e in entries}
    for e, changes in changed.values():
        seen_here = sum(1 for loc in e["locations"] if uri_key(loc.get("uri", "")) in seen)
        groups = {}
        for rec, digest, text in changes:
            groups.setdefault(digest, []).append((rec, text))
        if len(groups) == 1 and len(changes) == seen_here:
            digest, ((_rec, text), *_rest) = next(iter(groups.items()))
            e["fingerprints"].append(fingerprint(digest, text))
            keys = {rec["key"] for rec, _d, _t in changes}
            for loc in e["locations"]:
                if uri_key(loc.get("uri", "")) in keys:
                    loc["fp"] = _fp_key(e["fingerprints"][-1])
            continue
        moved_keys = {rec["key"] for rec, _d, _t in changes}
        e["locations"] = [loc for loc in e["locations"] if uri_key(loc.get("uri", "")) not in moved_keys]
        if not e["locations"]:
            e["status"] = "superseded"  # 位置全被拆走：原內容已不在任何地方（審閱裁定 39）
        for digest, recs in groups.items():
            fp = fingerprint(digest, recs[0][1])
            split = {"id": _new_id(taken), "origin": e.get("origin", "client_file"),
                     "locations": [dict(rec["loc"], fp=_fp_key(fp)) for rec, _t in recs], "fingerprints": [fp],
                     "read": "ok", "status": "active", "first_seen": now, "created_turn": None, "missing_since": None}
            taken.add(split["id"])
            entries.append(split)

    # 3. 未知位置：搬動、恢復、重複、新增
    #    這台從沒看過的位置（檔在別台，B-932）另放 away：不算不見，也不當成搬動的來源，免得把別台還在的檔換掉
    unseen, away = set(), set()
    for e in entries:
        if e.get("status") == "active":
            for loc in e["locations"]:
                k = uri_key(loc.get("uri", ""))
                if k not in seen and checked(k):
                    (unseen if has_local(loc) else away).add(k)
    by_fp, dormant, sizes = {}, {}, set()
    older, bare = {}, {}  # 不見的位置：這台那份的指紋 → [(條目, 位置)]；還沒記 fp 的 → 照 (大小, 修改時間)（D-632）
    for e in entries:
        status = e.get("status")
        if status not in LIVE + DORMANT:
            continue
        if e.get("fingerprints"):
            by_fp.setdefault(e["fingerprints"][-1].get("sha256"), []).append(e)
        for loc in e.get("locations") or []:
            sizes.add(loc.get("size"))
            if status in DORMANT:
                dormant.setdefault(uri_key(loc.get("uri", "")), (e, loc))
            if has_local(loc) and (status == "missing" or uri_key(loc.get("uri", "")) in unseen):
                fps = e.get("fingerprints") or []
                if loc.get("fp"):
                    if len(fps) - 1 in _spots(fps, loc["fp"]):
                        continue  # 就是現行那份：by_fp 認得
                    for sha in {loc["fp"], *(x for i in _spots(fps, loc["fp"]) for x in (fps[i].get("sha256"), fps[i].get("text_sha256")))} - {None}:
                        older.setdefault(sha, []).append((e, loc))
                elif status == "active" and len(e.get("fingerprints") or []) > 1:
                    bare.setdefault((loc["size"], loc.get("mtime")), []).append((e, loc))
    # 這台以前在這個位置有過、清冊後來拿掉的（被當成停用過，D-632）：檔還在就把位置加回原本那筆
    kept = {}
    if unknown:
        by_id = {e.get("id"): e for e in entries if e.get("status") == "active"}
        for fid, item in _local_items(vault).items():
            for uri, loc in ((item.get("locs") or {}) if fid in by_id else {}).items():
                kept.setdefault(uri_key(uri), (by_id[fid], loc))

    def reactivate(e, rec):
        """休眠條目（missing／excluded）回來：位置換成這次看到的，回 (舊主位置, 原狀態)。"""
        old_status, old_uri = e.get("status"), (e["locations"][0]["uri"] if e["locations"] else rec["uri"])
        e["locations"] = [loc_of(e, rec)]
        e["status"], e["missing_since"] = "active", None
        if old_status == "missing":
            report["moved"].append([old_uri, rec["uri"]])
        else:
            report["restored"].append(rec["uri"])
        return old_uri, old_status

    def twins_follow(target, old_uri, rec, status):
        """同一路徑的另一筆（B-935）跟著搬，不然會留在舊位置被當成不見。"""
        for e in entries:
            if e is target or e.get("status") != status:
                continue
            for i, loc in enumerate(e.get("locations") or []):
                if uri_key(loc.get("uri", "")) == uri_key(old_uri):
                    e["locations"][i] = loc_of(e, rec)
                    e["status"], e["missing_since"] = "active", None
                    _set_read(e, rec["read"], rec["error"])
                    break

    maybe_moved = bool(unseen or dormant)

    def movable(e):
        return e.get("status") == "missing" or (
            e.get("status") == "active" and any(uri_key(loc["uri"]) in unseen for loc in e["locations"]))

    def gone(e, loc):
        """這個不見的位置還沒被別的檔認走。"""
        return e.get("status") == "missing" or uri_key(loc.get("uri", "")) in unseen

    def moved_older(rec, status):
        """不見的位置在這台的那份內容就是這個檔（清冊現行的是別台的新內容）：回 (條目, 位置)；沒有回 None（D-632）。
        只有抽出的文字一樣的（全是圖的 Word 檔文字都是空的）不夠，大小、修改時間也要一樣。
        位置還沒記 fp 的，要大小、修改時間一樣、內容是那筆較早的指紋，而且只有一個位置符合。"""
        for shas in (lambda: {rec["digest"]}, lambda: {text_once(rec)}, lambda: set(newlines_of(rec))):
            mine = shas() - {None}
            hits = [(e, loc) for s in mine for e, loc in older.get(s, ()) if e.get("status") == status and gone(e, loc)
                    and (rec["digest"] in mine or rec.get("text") not in mine or _same_stat(loc, rec["loc"]))]
            if hits:
                return hits[0]
        hits = [(e, loc) for e, loc in bare.get((rec["loc"]["size"], rec["loc"]["mtime"]), ())
                if gone(e, loc) and which(e["fingerprints"], rec) is not None]
        one = len({uri_key(loc["uri"]) for _e, loc in hits}) == 1  # 同路徑兩筆算一個位置，另一筆跟著搬（B-935）
        return hits[0] if one and hits[0][0].get("status") == status else None

    def put_back(rec):
        """這台以前就記在某一筆的這個位置、內容還是那一筆的（或讀不到、大小時間沒變）：回那一筆。"""
        e, loc = kept.get(rec["key"], (None, None))
        if e is None:
            return None
        if rec.get("digest"):
            return e if which(e.get("fingerprints") or [], rec) is not None else None
        return e if loc.get("size") == rec["loc"]["size"] and loc.get("mtime") == rec["loc"]["mtime"] else None

    for rec in unknown:
        digest = text = None
        # 檔名像密碼的新位置：有「可以讀」裁示的條目在時才算指紋，對得上那筆才當同一份（搬、改名，D-184），對不上就丟掉不記
        probe = rec["read"] == "credential" and bool(readable)
        if (rec["read"] == "ok" or probe) and (not quick or rec["st"].st_size in sizes or rec["key"] in kept):
            digest = digest_once(rec)
            if digest and probe:
                if any(e.get("id") in readable for e in by_fp.get(digest, [])):
                    rec["read"] = "ok"
                else:
                    digest = rec["digest"] = None
            if digest:
                text = text_once(rec)
        target = None
        if digest:
            cands = by_fp.get(digest, [])
            if not cands and maybe_moved:  # 搬動時換行也變了（B-937）
                cands = [e for s in newlines_of(rec) for e in by_fp.get(s, []) if movable(e)]
                for e in cands:
                    adopt(e["fingerprints"][-1], digest)
                by_fp.setdefault(digest, []).extend(cands)
            target = next((e for e in cands if e.get("status") == "active"
                           and any(uri_key(l["uri"]) in unseen for l in e["locations"])), None)
            idx = None if target is None else next(i for i, l in enumerate(target["locations"]) if uri_key(l["uri"]) in unseen)
            if target is None:
                target, loc = moved_older(rec, "active") or (None, None)
                idx = None if target is None else next(i for i, l in enumerate(target["locations"]) if l is loc)
            if target is not None:
                old_uri = target["locations"][idx]["uri"]
                unseen.discard(uri_key(old_uri))
                target["locations"][idx] = loc_of(target, rec)
                report["moved"].append([old_uri, rec["uri"]])
                twins_follow(target, old_uri, rec, "active")
            elif put_back(rec) is not None:
                target = put_back(rec)
                target["locations"].append(loc_of(target, rec))
                report["duplicates"].append([rec["uri"], target["id"]])
            else:
                target = next((e for s in ("missing", "excluded") for e in cands if e.get("status") == s), None)
                if target is None:
                    target = (moved_older(rec, "missing") or (None,))[0]
                if target is not None:
                    old_uri, old_status = reactivate(target, rec)
                    twins_follow(target, old_uri, rec, old_status)
                else:
                    target = next((e for e in cands if e.get("status") in LIVE), None)
                    if target is not None:
                        target["locations"].append(loc_of(target, rec))
                        report["duplicates"].append([rec["uri"], target["id"]])
        elif put_back(rec) is not None:  # 沒算指紋（只在雲端、太大、讀取預算用完），大小時間沒變
            target = put_back(rec)
            fp = kept[rec["key"]][1].get("fp")
            target["locations"].append(dict(rec["loc"], fp=fp) if fp else rec["loc"])
            report["duplicates"].append([rec["uri"], target["id"]])
        elif rec["key"] in dormant and _same_loc(dormant[rec["key"]], rec):
            target = dormant[rec["key"]][0]  # 沒指紋（憑證、占位、太大）的休眠條目：同位置、同大小時間再出現就恢復（審閱裁定 21）
            old_uri, old_status = reactivate(target, rec)
            twins_follow(target, old_uri, rec, old_status)
        if target is not None:
            if target.get("status") == "active":
                _set_read(target, rec["read"], rec["error"])
            continue
        entry = {
            "id": _new_id(taken),
            "origin": rec["root"]["origin"],
            "locations": [rec["loc"]],
            "fingerprints": [fingerprint(digest, text)] if digest else [],
            "read": rec["read"],
            "status": "active",
            "first_seen": now,
            "created_turn": None,
            "missing_since": None,
        }
        if rec["read"] == "error":
            entry["error"] = rec["error"]
        taken.add(entry["id"])
        entries.append(entry)
        if digest:
            entry["locations"] = [loc_of(entry, rec)]
            by_fp.setdefault(digest, []).append(entry)
        report["added"].append(rec["uri"])

    # 4. 這次確實沒看到的位置：拿掉；條目沒有位置剩下 → missing（保留最後的位置清單）
    #    時間到了（走訪或算指紋時）就不判不見：搬動可能還沒認出來（審閱裁定 25、31）
    report["incomplete"] = stopper.stopped or budget["out"]  # 讀取預算用完也算沒比完（審閱裁定 39）
    was_missing = {id(e) for e in entries if e.get("status") == "missing"}
    for e in entries:
        if e.get("status") != "active" or report["incomplete"]:
            continue
        lost = [loc for loc in e["locations"] if has_local(loc) and uri_key(loc.get("uri", "")) in unseen]
        if not lost:
            if e["locations"] and all(uri_key(loc.get("uri", "")) in away for loc in e["locations"]):
                _set_read(e, ELSEWHERE)
            continue
        if len(lost) == len(e["locations"]):
            e["status"], e["missing_since"] = "missing", now
            if e["locations"][0]["uri"] not in report["missing"]:
                report["missing"].append(e["locations"][0]["uri"])
        else:
            e["locations"] = [loc for loc in e["locations"] if loc not in lost]
            if never_here(e):
                _set_read(e, ELSEWHERE)
    for e in entries:  # 舊版已經把這種檔在這台記成不見：改回來（B-932）
        if (id(e) in was_missing and e.get("status") == "missing" and not report["incomplete"] and never_here(e)
                and all(checked(uri_key(loc.get("uri", ""))) for loc in e["locations"])):
            e["status"], e["missing_since"] = "active", None
            _set_read(e, ELSEWHERE)
    for e in entries:
        if id(e) in was_missing and e.get("status") == "missing" and e["locations"]:
            if split_uri(uri_key(e["locations"][0]["uri"]))[0] in walked:
                report["still_missing"].append(e["locations"][0]["uri"])

    if not quick and not report["incomplete"]:
        _drop_retired(vault, entries, away, {rec["key"] for rec in found}, report, now)

    # 5. 數字
    report["total"] = len(found)
    for rec in found:
        alias = rec["root"]["alias"]
        stats = report["by_source"].setdefault(alias, {"files": 0, "bytes": 0})
        stats["files"] += 1
        stats["bytes"] += rec["st"].st_size
        if rec["read"] in READ_PROBLEMS:
            report["read_counts"][rec["read"]] += 1
            examples = report["read_examples"].setdefault(rec["read"], [])
            if len(examples) < EXAMPLES_MAX:
                examples.append(rec["uri"])
    return report


DETECTED_SKIP_ALIASES = (KNOWLEDGE,)  # 知識庫自己的檔（卡、系統檔）由 kb 與守門記，不進事後偵測


def detected_rows(sources, report, *, by, now=None):
    """scan 的 report → detected.jsonl 的行（放寬丙 要做的事 1）：move／missing／added／modified，各帶清冊編號（added 沒有）、by、時間。
    來源登記成共用夾（shared）的多 shared: true。沒比完（report["incomplete"]）時不給 added：沒認出搬動的新檔會被當新增，等下一次接著比。
    只讀 report，不寫任何東西。"""
    now = now or _now()
    ids = {}
    for e in report.get("entries") or []:
        for loc in e.get("locations") or []:
            ids.setdefault(uri_key(loc.get("uri", "")), e.get("id"))
    shared = {s["alias"].casefold() for s in getattr(sources, "entries", []) if s.get("shared")}
    skip = {a.casefold() for a in DETECTED_SKIP_ALIASES}

    def row(op, frm, to):
        alias = split_uri(to or frm)[0]
        if alias.casefold() in skip:
            return None
        out = {"op": op, "kind": "file", "from": frm, "to": to, "id": None if op == "added" else ids.get(uri_key(to or frm)),
               "by": by, "time": now}
        if alias.casefold() in shared:
            out["shared"] = True
        return out

    got = [row("move", old, new) for old, new in report.get("moved") or []]
    got += [row("missing", u, None) for u in report.get("missing") or []]
    if not report.get("incomplete"):
        got += [row("added", None, u) for u in report.get("added") or []]
    got += [row("modified", u, None) for u in report.get("modified") or []]
    return [r for r in got if r]


def public(report):
    """給 --json 印的：去掉 entries。"""
    return {k: v for k, v in report.items() if k != "entries"}


def has_changes(vault, report):
    return report["entries"] != load(vault)["entries"]


def apply(vault, report, turn_id):
    """持清冊的鎖：先備進回合（D-074，備份失敗丟 OSError 不寫），再寫 report 的 entries；
    這次新追加的指紋與新條目（turn／created_turn 是 None）填上 turn_id，舊的不動（審閱裁定 6）。
    scan 之後才登記的成品（id 不在 report 裡）照樣留著。
    寫完、出了清冊的鎖之後接待處理（ingest 製卡第 5 點）：照清冊狀態開／關 missing_file，這次 modified 的條目關掉 unreadable；
    這段任何例外只記 hook-errors.log、不往上丟（folders add 的交易不受影響）。回這次有沒有改到待處理。
    最後叫 agenda.safe_export（D-565：日程匯出檔帶來源文件的位置與狀態，清冊變了要跟上；一樣在清冊的鎖外，失敗不影響回傳）。"""
    from kb._lib import agenda, turn
    p = _path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        turn.backup(vault, INVENTORY_POSIX, turn_id)
        entries = copy.deepcopy(report["entries"])
        have = {e.get("id") for e in entries}
        entries += [e for e in load(vault)["entries"] if e.get("id") not in have]
        for e in entries:
            if e.get("created_turn") is None:
                e["created_turn"] = turn_id
            for fp in e.get("fingerprints") or []:
                if fp.get("turn") is None:
                    fp["turn"] = turn_id
        _write(vault, entries)
    touched = _sync_pending(vault, entries, report.get("modified") or [], turn_id)
    agenda.safe_export(vault)
    return touched


def _sync_pending(vault, entries, modified, turn_id):
    from kb._lib import ledger, pending
    touched = False
    try:
        touched = pending.sync_missing(vault, entries, turn_id)
        keys = {uri_key(u) for u in modified}
        ids = [e["id"] for e in entries if e.get("status") == "active"
               and any(uri_key(loc.get("uri", "")) in keys for loc in e.get("locations") or [])]
        for fid in ids:
            touched = pending.auto_done(vault, fid, "unreadable", "檔案換了，重新讀", turn_id,
                                        statuses=("open", "dismissed")) or touched  # 跳過過的也重讀（裁定 31）
    except Exception as e:  # noqa: BLE001  待處理沒更新不能讓清冊的交易失敗；下次 scan 會補
        ledger.log_error(vault, f"待處理沒更新：{type(e).__name__}: {e}", source="inventory")
    return touched


def _exclude_kind(src, key):
    """key 落進這個來源的哪一條排除：回那條的 kind（hidden｜unused），沒落進回 None。"""
    for ex in src["excludes"]:
        if inside(key, ex["root"]):
            return ex.get("kind") or "hidden"
    return None


def _vault_exclude_kind(sources, vault, alias, rel):
    """知識庫別名的位置落進哪一條 vault_excludes：回 kind（hidden｜unused）或 None。"""
    exs = getattr(sources, "vault_excludes", None)
    if not exs:
        return None
    base = rel if alias.casefold() == KNOWLEDGE.casefold() else f"{alias}/{rel}"
    key = _fs_key(f"{sources.vault}/{base}")
    for ex in exs:
        if inside(key, ex["root"]):
            return ex.get("kind") or "hidden"
    return None


def reconcile(vault, sources, turn_id):
    """給 folders exclude／remove：active、missing、excluded 條目的每個位置對新登記表。
    - 落進 hidden 排除（審閱裁定 40）：位置直接拿掉、不留檔名；條目沒位置剩下就整筆刪。
    - 來源拿掉了、落進 unused 排除（裁定 21）：active／missing 條目位置全沒了 → excluded，保留最後的位置清單。
    保留別名的位置不動（審閱裁定 11）；spec 展不開的來源不算拿掉。有改才在同一把鎖裡備份、寫。
    回 {"excluded": 轉成 excluded 的條目數, "removed": 整筆刪掉的條目數, "trimmed": 只少了 hidden 位置、別處還在的條目數}。
    有改的話出了清冊的鎖之後叫 agenda.safe_export（D-565，同 apply）。"""
    from kb._lib import agenda, turn
    p = _path(vault)
    if not p.exists():
        return {"excluded": 0, "removed": 0, "trimmed": 0}
    by_alias = {s["alias"].casefold(): s for s in sources.entries}
    unresolved = {u["alias"].casefold() for u in sources.unresolved if u.get("kind") == "source"}
    excluded, removed, trimmed, changed = 0, 0, 0, False
    with FileLock(p):
        data = load(vault)
        kept_entries = []
        for e in data["entries"]:
            status = e.get("status")
            if status not in ("active", "missing", "excluded"):
                kept_entries.append(e)
                continue
            keep, dormant, hidden = [], [], 0  # dormant：來源拿掉或 unused 排除的位置
            for loc in e.get("locations") or []:
                if not is_file_uri(loc.get("uri", "")):
                    keep.append(loc)  # link 的網址不屬於任何來源（produce 第 4 點）
                    continue
                alias, rel = split_uri(loc.get("uri", ""))
                a = alias.casefold()
                src = by_alias.get(a)
                if a in unresolved:
                    keep.append(loc)
                elif a in RESERVED_CF:  # 知識庫（含 AI 產出、收件匣）裡使用者設成不讀的夾（放寬甲：folders exclude 在知識庫裡）
                    kind = _vault_exclude_kind(sources, vault, a, rel)
                    if kind == "hidden":
                        hidden += 1
                    elif kind is None:
                        keep.append(loc)
                    else:
                        dormant.append(loc)
                elif src is None:
                    dormant.append(loc)
                else:
                    kind = _exclude_kind(src, _fs_key(f"{src['root']}/{rel}"))
                    if kind == "hidden":
                        hidden += 1
                    elif kind is None:
                        keep.append(loc)
                    else:
                        dormant.append(loc)
            if status == "excluded":  # 已經休眠：只拿掉 hidden 的位置
                keep, dormant = keep + dormant, []
            if not hidden and not dormant:
                kept_entries.append(e)
                continue
            changed = True
            if keep:
                e["locations"] = keep
                trimmed += 1 if hidden and status != "excluded" else 0  # 本來就不讀的不算「別處照常讀」
            elif dormant:
                e["locations"], e["status"], e["missing_since"] = dormant, "excluded", None
                excluded += 1
            else:
                removed += 1
                continue  # 整筆都在 hidden 排除裡：不留痕
            kept_entries.append(e)
        if changed:
            turn.backup(vault, INVENTORY_POSIX, turn_id)
            _write(vault, kept_entries)
    if changed:
        agenda.safe_export(vault)
    return {"excluded": excluded, "removed": removed, "trimmed": trimmed}


def _under(uri, base):
    """uri 在 base 底下（不含 base 本身）：回 base 之後的相對段（正斜線），不在回 None。別名與路徑都不分大小寫。"""
    a, rel = split_uri(uri)
    ba, brel = split_uri(base)
    if a.casefold() != ba.casefold() or not brel:
        return None
    parts, bparts = rel.split("/"), brel.split("/")
    if len(parts) <= len(bparts) or [p.casefold() for p in parts[:len(bparts)]] != [p.casefold() for p in bparts]:
        return None
    return "/".join(parts[len(bparts):])


def move_locations(vault, old_uri, new_uri, turn_id, folder=False, status=None):
    """kb source-edit 搬了一份檔或一個夾之後（manage 第二版，B-095）：直接把條目的位置換成新的，不靠掃描照指紋認搬動
    （只在雲端的檔沒有指紋，掃描會認成新增加不見）。檔是位置相同的換掉；夾是在它底下的換前綴。任何 status 都換。
    有改才在清冊的鎖裡備進回合、寫。回改到的條目編號。
    status 給了（outside：搬到知識庫外沒登記的地方）就把改到的條目記成那個狀態；沒給而條目本來是 outside，搬回登記的地方就回 active。"""
    from kb._lib import turn
    p = _path(vault)
    if not p.exists():
        return []
    key = uri_key(old_uri)
    with FileLock(p):
        data = load(vault)
        hits = []
        for e in data["entries"]:
            hit = False
            for loc in e.get("locations") or []:
                uri = loc.get("uri", "")
                if not is_file_uri(uri):
                    continue
                if uri_key(uri) == key:
                    loc["uri"], hit = new_uri, True
                elif folder:
                    rest = _under(uri, old_uri)
                    if rest is not None:
                        loc["uri"], hit = f"{new_uri}/{rest}", True
            if hit:
                hits.append(e["id"])
                if status:
                    e["status"], e["missing_since"] = status, None
                elif e.get("status") == OUTSIDE:
                    e["status"], e["missing_since"] = "active", None
        if hits:
            turn.backup(vault, INVENTORY_POSIX, turn_id)
            _write(vault, data["entries"])
    return hits


def uri_of(vault, sources, path):
    """磁碟路徑 → 清冊 uri（file://<別名>/<相對路徑>）。總資料夾裡的先認三區（收件匣、AI 產出、知識庫），
    再找包住它的來源（最長的根）；都不是回 None。相對路徑可能是 normalize 過的小寫：比對一律用 uri_key。"""
    target = normalize(str(path), None)
    vault_n = normalize(str(vault), None)
    if inside(target, vault_n):
        rel = target[len(vault_n):].lstrip("/")
        first, _, rest = rel.partition("/")
        for alias in (HOLD,):
            if first == alias.casefold() or first == alias:
                return make_uri(alias, rest) if rest else None
        if first in VAULT_RESERVED_DIRS or first.startswith(".") or not rest:
            return None
        return make_uri(KNOWLEDGE, rel)
    best = None
    for src in sources.entries:
        if inside(target, src["root"]) and target != src["root"] and (best is None or len(src["root"]) > len(best["root"])):
            best = src
    if best is None:
        return None
    return make_uri(best["alias"], target[len(best["root"]):].lstrip("/"))


def entry_for(vault, uri, entries=None):
    """uri 反查清冊條目（kb convert 用）：位置鍵相同的，active 優先，其次 missing／excluded，再其次任何一筆；沒有回 None。"""
    key = uri_key(uri)
    entries = load(vault)["entries"] if entries is None else entries
    hits = [e for e in entries if any(uri_key(loc.get("uri", "")) == key for loc in e.get("locations") or [])]
    for statuses in (("active",), DORMANT):
        for e in hits:
            if e.get("status") in statuses:
                return e
    return hits[-1] if hits else None


def rebase_alias(vault, alias, new_prefix, turn_id):
    """整個登記來源根搬進知識庫或別的來源、那筆登記拿掉之後（放寬甲）：位置在 file://<alias>/… 的條目一律換成
    <new_prefix>/…（任何 status、編號不變）。有改才在清冊的鎖裡備進回合、寫。回改到的條目編號。"""
    from kb._lib import turn
    p = _path(vault)
    if not p.exists():
        return []
    with FileLock(p):
        data = load(vault)
        hits = []
        for e in data["entries"]:
            hit = False
            for loc in e.get("locations") or []:
                uri = loc.get("uri", "")
                if not is_file_uri(uri):
                    continue
                a, rel = split_uri(uri)
                if a.casefold() == str(alias).casefold():
                    loc["uri"] = new_prefix.rstrip("/") + ("/" + rel if rel else "")
                    hit = True
            if hit:
                hits.append(e["id"])
        if hits:
            turn.backup(vault, INVENTORY_POSIX, turn_id)
            _write(vault, data["entries"])
    return hits


OUTSIDE = "outside"  # 清冊 status：搬到知識庫外沒登記的地方（桌面）；位置記成可攜 spec file://~/…，不掃描、卡留著（放寬甲）
HOME_ALIAS = "~"


def outside_uri(path):
    """沒登記的地方的清冊 uri：在使用者家目錄底下回 file://~/相對路徑（可攜 spec，家目錄本身回 file://~），
    家目錄外回絕對路徑 file:///D:/…（POSIX 是 file:///usr/…）；路徑解不開才回 None。"""
    try:
        home = os.path.realpath(os.path.expanduser("~"))
        real = os.path.realpath(str(path))
    except (OSError, ValueError):
        return None
    hn, rn = normalize(home, None), normalize(real, None)
    if rn == hn:
        return "file://~"
    if inside(rn, hn):
        return "file://~/" + os.path.relpath(real, home).replace("\\", "/")
    posix = real.replace("\\", "/")
    return "file://" + (posix if posix.startswith("/") else "/" + posix)


def abs_of_uri(uri):
    """file:///D:/a/b（或 file:///usr/a）→ 絕對路徑 Path；不是這種寫法回 None。"""
    alias, rel = split_uri(uri)
    if alias != "":
        return None
    return Path(rel) if re.match(r"^[A-Za-z]:", rel) else Path("/" + rel)


def _bad_seg(seg):
    """不收的段（B-040、B-572，同 versions._move_path）：空、.、..；Windows 上再加帶冒號（磁碟代號、資料流）、
    結尾是點或空白（Win32 會吃掉，開到的是別的檔）。Mac 上這些是合法檔名，照收。"""
    if seg in ("", ".", ".."):
        return True
    return os.name == "nt" and (":" in seg or seg.endswith((".", " ")))


def _contained(root, parts):
    """root 接上 parts；realpath 後要在 root 底下（或就是 root），不然回 None（連結、短檔名都展開來比）。"""
    full = Path(root).joinpath(*parts)
    real_root = os.path.normcase(os.path.realpath(os.path.abspath(str(root))))
    real = os.path.normcase(os.path.realpath(os.path.abspath(str(full))))
    if real != real_root and not real.startswith(real_root.rstrip("\\/") + os.sep):
        return None
    return full


def path_of(vault, sources, uri):
    """uri 反查絕對路徑；別名對不到、相對路徑有不收的段或解出來跑到根外面回 None。
    file://~/… 是知識庫外沒登記的地方（outside），從家目錄起算。結尾一個 / 照舊當沒有。"""
    alias, rel = split_uri(uri)
    a = alias.casefold()
    if a == "":  # file:///D:/…：知識庫外沒登記的地方，家目錄外的絕對路徑；磁碟代號之後的段照樣檢查
        tail = re.split(r"[\\/]", rel)
        if re.match(r"^[A-Za-z]:$", tail[0] or ""):
            tail = tail[1:]
        if tail and tail[-1] == "":
            tail = tail[:-1]
        if any(_bad_seg(seg) for seg in tail):
            return None
        return abs_of_uri(uri)
    parts = re.split(r"[\\/]", rel) if rel else []
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if any(_bad_seg(seg) for seg in parts):
        return None
    if a == HOME_ALIAS:
        return _contained(os.path.expanduser("~"), parts)
    if a == KNOWLEDGE.casefold():
        return _contained(vault, parts)
    if a == HOLD.casefold():  # 多人把暫存區登記在雲端（D-324）：照登記的位置（#41）
        root = next((s["path"] for s in sources.entries if s["alias"].casefold() == a), None)
        return _contained(root, parts) if root else _contained(Path(vault) / HOLD, parts)
    if a in (OLD_INBOX.casefold(), OLD_OUTPUT.casefold()):  # 舊資料（升級遷移還沒跑）的舊別名：照舊夾名找
        return _contained(Path(vault) / (OLD_INBOX if a == OLD_INBOX.casefold() else OLD_OUTPUT), parts)
    for src in sources.entries:
        if src["alias"].casefold() == a:
            return _contained(src["path"], parts)
    return None


# ---------- 新同事第一次：認檔案（多人共用 2，D-300） ----------

LEARNED_REL = Path(".system") / "local" / "learned.json"
LOCAL_BIG = 4096  # 本機清冊大於這個位元組數就當有東西（裁定 32）


def _local_items(vault):
    from kb._lib import streams
    return streams._read_local(vault, "inventory")


def learning(vault):
    """這台是不是還在認檔案：本機清冊（.system/local/inventory.json）是空的、共用清冊有東西、又還沒學過（learned.json）。只讀。"""
    try:
        from kb._lib import streams
        if not streams.exists(vault, "inventory"):  # 還沒轉成流水檔的舊庫（升級前）不是新 clone
            return False
        if (machine.at(vault, LEARNED_REL)).is_file():
            return False
        try:  # 本機清冊大於 4 KB 就當有東西，不讀整份（3 萬份 0.2 s，裁定 32）
            if streams.local_path(vault, "inventory").stat().st_size > LOCAL_BIG:
                return False
        except FileNotFoundError:
            pass
        if _local_items(vault):
            return False
        return any(e.get("status") in LIVE and e.get("locations") for e in load(vault)["entries"])
    except (OSError, ValueError):
        return False


def learn(vault):
    """對共用清冊每筆位置：這台找得到的，算 sha 對上共用的指紋就把大小、修改時間記進本機那半；雲端占位檔只記大小與時間、不讀內容
    （不然新同事第一次開就把整個雲端硬碟下載下來，丙 1-2b）；對不上的不記（之後掃描會當修改，是真的跟同事不一樣）。
    算完寫 .system/local/learned.json。回 {"learned", "placeholder", "skipped"}。"""
    from kb._lib import streams
    sources = sources_lib.load(vault)
    roots_ = {s["alias"].casefold(): s["path"] for s in sources.entries}
    local = dict(_local_items(vault))
    size_cap = config.get(vault, "fingerprint_max_bytes")
    out = {"learned": 0, "placeholder": 0, "skipped": 0}
    for e in load(vault)["entries"]:
        if e.get("status") not in LIVE:
            continue
        for loc in e.get("locations") or []:
            uri = str(loc.get("uri", ""))
            alias, rel = "", ""
            if uri.startswith("file://"):
                alias, _, rel = uri[len("file://"):].partition("/")
            root = str(vault) if alias.casefold() == KNOWLEDGE.casefold() else roots_.get(alias.casefold())
            if not root or not rel:
                out["skipped"] += 1
                continue
            path = f"{root}/{rel}"
            try:
                st = os.stat(long_path(path))
            except OSError:
                out["skipped"] += 1
                continue
            kind, _err = read_kind(rel.split("/"), st, size_cap, credential=False)
            entry = local.setdefault(str(e.get("id")), {})
            if kind == "placeholder":
                entry["read"] = "placeholder"
                out["placeholder"] += 1
            else:
                fps = e.get("fingerprints") or []
                try:
                    digest = sha256_of(path)
                except OSError:
                    out["skipped"] += 1
                    continue
                if fps and fps[-1].get("sha256") != digest:
                    out["skipped"] += 1
                    continue
            entry.setdefault("locs", {})[loc.get("uri")] = dict(
                {"size": st.st_size, "mtime": mtime_str(st.st_mtime)}, **({"fp": _fp_key(fps[-1])} if kind != "placeholder" and fps else {}))
            out["learned"] += 1
    streams._write_local(vault, "inventory", {k: v for k, v in local.items() if v})
    p = machine.at(vault, LEARNED_REL)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(p, {"schema_version": 1, "date": _now(), **out})
    return out
