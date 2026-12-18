"""骨架對帳（升級打包 要做的事 3，D-054 周邊、例句 9）：知識庫裡的 CLAUDE.md、.claude/settings.json 這些骨架檔，換版時哪些直接換新、哪些要問客戶。

`.system/skeleton.json`（schema 1）：{"schema_version": 1, "version": "0.21.0", "files": {"<相對路徑>": "<sha256>"}}，
記骨架每個檔「上一次寫進知識庫（或她說保留）」時，新版骨架的 sha256。kb init 建殼與 --finish 換新時更新。
換版時每個骨架檔：知識庫裡的跟記的一樣（她沒改過）→ 直接換新（寫前備進回合）；不一樣 → 列進 ask，AI 問她，
`kb upgrade skeleton <相對路徑> --keep|--replace`。新版這個檔沒改（記的指紋等於新版的）就不問、不動。
沒有 skeleton.json 的舊知識庫：跟 config/skeleton_history.json（發行程式每版追加：版本 → 每個骨架檔的 sha256）
裡任何一版對得上就當她沒改過；對不上就問，除非她那一版（from_version）的指紋跟新版一樣（新版沒改）。
--keep 把記的指紋換成新版的：她的版本留著，下一次新版這個檔又改了才會再問。
骨架檔指紋是檔案位元組的 sha256（init 複製時不改位元組）。只讀 skeleton/ 與 config/，只寫知識庫。
"""
import hashlib
import os
from pathlib import Path

from kb._lib import paths
from kb._lib.io import FileLock, read_json, read_text, write_json_atomic, write_text_atomic
from kb._lib import machine

SKELETON_JSON = ".system/skeleton.json"
SCHEMA_VERSION = 1
GITKEEP = ".gitkeep"
HIDDEN_ITEMS = ("CLAUDE.md", "AGENTS.md", ".claude", ".system")  # 同 init.HIDDEN_ITEMS：換掉檔之後要把隱藏屬性設回去
NOT_SKELETON = "這不是骨架檔：{}"


class Refused(Exception):
    """拒絕：訊息就是要給人看的那句（exit 3、一字不差）。"""


def skeleton_root():
    return paths.plugin_root() / "skeleton"


def history():
    """config/skeleton_history.json：{版本: {骨架檔: sha256}}；沒檔、壞檔回 {}。"""
    try:
        data = read_json(paths.plugin_root() / "config" / "skeleton_history.json", {})
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def plugin_version():
    return str((paths.read_manifest() or {}).get("version", "0"))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def files():
    """skeleton/ 底下 kb init 會複製的檔（相對路徑、正斜線、照字母；跳過 .gitkeep）。"""
    root = skeleton_root()
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name != GITKEEP)


def hashes():
    """{相對路徑: 現在這版骨架檔的 sha256}。"""
    root = skeleton_root()
    return {rel: _sha(root / rel) for rel in files()}


def known(rel, sha):
    """這個內容是不是任何一版骨架的原樣（對 config/skeleton_history.json）。"""
    return any(isinstance(v, dict) and v.get(rel) == sha for v in history().values())


def recorded(vault):
    """.system/skeleton.json 的內容；沒檔、壞檔、形狀不對回 None（當沒有紀錄）。"""
    try:
        data = read_json(machine.at(vault, SKELETON_JSON))
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return None
    return data


def record(vault, rels=None):
    """把 rels（沒給就全部）現在這版骨架檔的指紋記進 skeleton.json，其他的記錄保留；version 換成現在的。"""
    now = hashes()
    pick = list(now) if rels is None else [r for r in rels if r in now]
    p = machine.at(vault, SKELETON_JSON)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        data = recorded(vault) or {"files": {}}
        files_ = dict(data["files"])
        for rel in pick:
            files_[rel] = now[rel]
        write_json_atomic(p, {"schema_version": SCHEMA_VERSION, "version": plugin_version(), "files": files_})


def _write_from_skeleton(vault, rel):
    target = machine.at(vault, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, read_text(skeleton_root() / rel))
    if rel in HIDDEN_ITEMS:  # 換檔之後隱藏屬性會掉（os.replace 換的是新檔）
        from kb import init
        init._hide(target)


def _backup(vault, rel, turn_id):
    from kb._lib import turn
    turn.backup(vault, rel, turn_id)


def claim_rewrite(vault, rel):
    """共用檔改寫認領（多人共用 3 第 10 點，D-298 (3)）：多人而且是 git repo 時先推 willy/upgrade/<版本>/<路徑雜湊前 12 碼>，
    別台推了（taken）這台就不改——別台改了、pull 下來就有；自己推的標籤也算過。單人、不是 git、連不上、標籤出錯都照改。"""
    try:
        from kb._lib import git, upgrade
        if not git.sync_active(vault):
            return True
        name = f"willy/upgrade/{upgrade.plugin_version()}/{hashlib.sha256(rel.encode('utf-8')).hexdigest()[:12]}"
        me = git.me(vault)
        got = git.push_tag(vault, name, me)
        if got == "taken":
            return git.tag_message(vault, name) == me
        return True
    except Exception:  # noqa: BLE001  標籤機制出錯不擋升級
        return True


def reconcile(vault, turn_id, from_version=None):
    """每個骨架檔對一次帳。回 {"created": [...], "replaced": [...], "ask": [...]}（相對路徑）。
    created：知識庫裡沒有、補上；replaced：她沒改過、換成新版（舊的備進回合）；ask：她改過、新版也改了，不動、交給 AI 問。"""
    vault = Path(vault)
    now = hashes()
    rec = (recorded(vault) or {}).get("files") or {}
    have_record = recorded(vault) is not None
    prev = history().get(from_version) if from_version else None
    prev = prev if isinstance(prev, dict) else {}
    created, replaced, ask, settled = [], [], [], []
    for rel in files():
        new, target = now[rel], machine.at(vault, rel)
        if not target.is_file():
            if not claim_rewrite(vault, rel):
                continue
            _write_from_skeleton(vault, rel)
            created.append(rel)
            settled.append(rel)
            continue
        cur = _sha(target)
        bare = _sha_without_machine_rows(target) if rel == ".gitignore" else cur  # 只多這台夾兩行的算沒改過（裁定 21 #12）
        if cur == new:
            settled.append(rel)
            continue
        if have_record and rel in rec:
            if rec[rel] == new:  # 新版沒改這個檔：留著她的，不問
                continue
            untouched = rec[rel] in (cur, bare)
        else:
            if prev.get(rel) == new:  # 她那一版的骨架跟新版一樣：新版沒改，不問
                continue
            untouched = known(rel, cur) or known(rel, bare)
        if untouched:
            if not claim_rewrite(vault, rel):
                continue
            _backup(vault, rel, turn_id)
            _write_from_skeleton(vault, rel)
            replaced.append(rel)
            settled.append(rel)
        else:
            ask.append(rel)
    ensure_ignored(vault, turn_id)  # 先擋住、再停止追蹤（#91）
    untrack_local(vault)
    if settled:
        record(vault, settled)
    return {"created": created, "replaced": replaced, "ask": ask}


# 會在每台電腦執行的設定：同步的話，有推送權限的人就能在每個成員的電腦跑程式（資安審查 #8，B-560）。
# 每台各自一份、不進 git；別台停止追蹤、pull 把這台的刪掉時 refresh 從這台上次的版本寫回。夾不加結尾 /。
MACHINE_OWN = (".obsidian/plugins", ".obsidian/community-plugins.json", ".claude/settings.json",
               ".claude/settings.local.json", ".system/config.json")
UNTRACKED = ("系統/客戶設定檔.md",  # 以前放行進 git、現在擋掉的渲染頁（#42）
             ".system/skeleton.json", ".obsidian/plugins/wiki-with-willy",  # 每台各記的版本戳（#89，D-567；後者是夾）
             *MACHINE_OWN)  # 會在每台執行的設定（資安審查 #8，B-560）


def _log(vault, text):
    try:
        from kb._lib import ledger
        ledger.log_error(vault, text, source="skeleton")
    except Exception:  # noqa: BLE001
        pass


PAGES_IGNORE = "系統/*/"  # 每台的渲染頁夾（#110），同 skeleton/.gitignore 那行
UNTRACKED_DIRS = (".obsidian/plugins", ".obsidian/plugins/wiki-with-willy")  # UNTRACKED 裡是資料夾的
IGNORE_NOTE = "# wiki-with-willy 補的：這幾樣每台電腦各自一份，不同步"


def _allowed(text):
    """她在 .gitignore 用 ! 放行的路徑（去掉 ! 與前後 /）；untrack_local 與 ensure_ignored 共用。"""
    return {ln.strip().lstrip("!").strip("/") for ln in text.splitlines() if ln.strip().startswith("!")}


def _sha_without_machine_rows(path):
    """.gitignore 拿掉 ensure_ignored 補的這台夾兩行（與只剩它們的註解行、補的時候加的換行）後的指紋。"""
    data = Path(path).read_bytes()
    rows = {machine.ROOT_POSIX + "/", PAGES_IGNORE}
    lines = data.decode("utf-8-sig", errors="replace").splitlines(keepends=True)
    kept = [ln for ln in lines if ln.strip() not in rows]
    if len(kept) != len(lines):
        if kept and kept[-1].strip() == IGNORE_NOTE:
            kept.pop()
        out = "".join(kept)
        bom = b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b""
        return hashlib.sha256(bom + out.encode("utf-8")).hexdigest()
    return hashlib.sha256(data).hexdigest()


def _untouched(vault, rel):
    """這個骨架檔她沒改過嗎（指紋等於紀錄，沒紀錄就對歷史任何一版）：沒改過的交給 reconcile 換新版。"""
    cur = _sha(machine.at(vault, rel))
    rec = ((recorded(vault) or {}).get("files") or {}).get(rel)
    return cur == rec if rec else known(rel, cur)


def _to_ignore():
    """ensure_ignored 要擋的：UNTRACKED 裡搬進這台夾的合成一行（#110）：.system/ 底下的成 .system/機器，系統/ 底下的渲染頁成 系統/*/；其他照舊。"""
    out = [r for r in UNTRACKED if not r.startswith((".system/", "系統/"))]
    if any(r.startswith(".system/") for r in UNTRACKED):
        out.append(machine.ROOT_POSIX)
    if any(r.startswith("系統/") for r in UNTRACKED):
        out.append(PAGES_IGNORE)
    return out


def ensure_ignored(vault, turn_id=None):
    """她的 .gitignore 沒擋住的 UNTRACKED 項目補在檔尾（#91，D-570）：她放行的不補、已擋住的不補（資料夾用夾底下一個檔比）、
    原本的位元組不動（換行、BOM 跟著她的檔）、重跑不重複。.gitignore 不在不建（骨架對帳會建完整的）。
    寫前備進回合：沒給 turn_id 就用 turn.current（kb init 單跑），只在真的要補時才開；備不了就不寫。
    不改 skeleton.json 的指紋（她的檔照舊算改過，那一問照舊）。出錯記 log、不擋升級。回補了的行（不含註解行）。"""
    try:
        from kb._lib.refresh import _ignored_by, _rules
        gi = Path(vault) / ".gitignore"
        if not gi.is_file():
            return []
        only = (machine.ROOT_POSIX, PAGES_IGNORE) if _untouched(vault, ".gitignore") else None
        # 沒改過：其他行不補（先補會讓對帳當成她改過，review B1）；這台的夾兩行照樣補（#110 裁定 20）
        data = gi.read_bytes()
        text = data.decode("utf-8-sig", errors="replace")
        allowed, rules, add = _allowed(text), _rules(text), []
        let = [(False, d, rx) for neg, d, rx in rules if neg]  # 她的 ! 規則（含萬用字元）
        for rel in sorted(_to_ignore(), key=lambda r: r.count("/")):  # 上層的夾先補，底下的就算擋住了
            if only and rel not in only:
                continue
            is_dir = rel in UNTRACKED_DIRS or rel == machine.ROOT_POSIX
            if rel == machine.ROOT_POSIX:
                probe = machine.machine_rel(vault, "env.json")
            elif rel == PAGES_IGNORE:
                probe = machine.pages_rel(vault, "客戶設定檔.md")
            else:
                probe = rel + "/manifest.json" if is_dir else rel
            if (rel in allowed or _ignored_by(let, probe) or _ignored_by(rules, probe)
                    or (is_dir and any(a.startswith(rel + "/") for a in allowed))):  # 擋上層夾會讓她放行的底下失效
                continue
            line = rel + "/" if is_dir else rel
            add.append(line)
            rules += _rules(line)
        if not add:
            return []
        nl = "\r\n" if b"\r\n" in data else "\n"
        lines = ([] if IGNORE_NOTE in text else [IGNORE_NOTE]) + add
        tail = ("" if not data or data.endswith(b"\n") else nl) + nl.join(lines) + nl
        if turn_id is None:
            from kb._lib import turn
            turn_id = turn.current(vault)["turn"]
        _backup(vault, ".gitignore", turn_id)
        from kb._lib.refresh import _write_bytes
        _write_bytes(gi, data + tail.encode("utf-8"))
        if only:  # 她沒改過的：指紋跟著換，對帳照舊當沒改過、換新版不問（review B1）
            p = machine.at(vault, SKELETON_JSON)
            with FileLock(p):
                rec = recorded(vault)
                if rec is not None:
                    rec["files"] = dict(rec["files"], **{".gitignore": _sha(gi)})
                    write_json_atomic(p, rec)
        return add
    except Exception as e:  # noqa: BLE001
        _log(vault, f"忽略清單沒能補上不同步的項目：{type(e).__name__}: {e}")
        return []


def machine_ignored(vault):
    """.gitignore 擋住這台的夾了嗎（沒有 .gitignore 算擋住；不是 git 庫也照看）。沒擋住要跑 finish（#110 裁定 20）。"""
    try:
        from kb._lib.refresh import _ignored_by, _rules
        gi = Path(vault) / ".gitignore"
        if not gi.is_file():
            return True
        text = gi.read_bytes().decode("utf-8-sig", errors="replace")
        rules, allowed = _rules(text), _allowed(text)
        let = [(False, d, rx) for neg, d, rx in rules if neg]
        pairs = ((machine.ROOT_POSIX, machine.machine_rel(vault, "env.json")), (PAGES_IGNORE, machine.pages_rel(vault, "客戶設定檔.md")))
        return all(row.strip("/") in allowed or _ignored_by(let, p) or _ignored_by(rules, p)
                   for row, p in pairs)  # 她用 ! 放行的算她選的（裁定 21 #11）
    except Exception:  # noqa: BLE001  看不懂不擋開場
        return True


def untrack_local(vault):
    """UNTRACKED 列的（不再進 git 的渲染頁、每台各記的檔）還在 git 裡的不再追蹤，只動 index、檔留在這台、不 commit；
    她在 .gitignore 用 ! 放行的不動。知識庫是上層 repo 的子夾也做（#89 裁定 1）。別台 pull 後被刪的由 refresh 重畫、寫回、補放。
    重跑無害（--ignore-unmatch）。不是 git、出錯都不擋升級，只記 log。升級對帳收尾與 kb init 都叫。"""
    try:
        from kb._lib import git
        if git.outer_repo(vault) is None:
            return
        gi = Path(vault) / ".gitignore"  # 記事本存的帶 BOM、舊的中文註解不是 UTF-8：規則照讀（同 refresh.own_ignored）
        allowed = _allowed(gi.read_text(encoding="utf-8-sig", errors="replace") if gi.is_file() else "")
        rels = [r for r in UNTRACKED if r not in allowed]
        if rels and not git.untrack(vault, rels):
            raise OSError("git rm --cached 失敗")
    except Exception as e:  # noqa: BLE001
        _log(vault, f"不進 git 的檔沒能停止追蹤：{type(e).__name__}: {e}")


def untrack_outer(vault):
    """上層 Obsidian 資料夾（D-542）在 git repo 裡：只把上層的 willy 外掛夾停止追蹤（#89），上層其他東西一律不碰、不 commit。
    沒有上層、上層不是 git、出錯都只記 log（記在知識庫）。"""
    try:
        from kb._lib import git, obsidian
        outer = obsidian.outer_vault(vault)
        if outer is None or git.outer_repo(outer[0]) is None:
            return
        if not git.untrack(outer[0], [obsidian.PLUGIN_REL]):
            raise OSError("git rm --cached 失敗")
    except Exception as e:  # noqa: BLE001
        _log(vault, f"上層的首頁外掛夾沒能停止追蹤：{type(e).__name__}: {e}")


def _check_rel(rel):
    rel = str(rel).replace("\\", "/")
    if rel not in files():
        raise Refused(NOT_SKELETON.format(rel))
    return rel


def keep(vault, rel):
    """她說保留她那份：檔不動，記的指紋換成新版的（新版這個檔下次又改了才會再問）。"""
    rel = _check_rel(rel)
    record(vault, [rel])


def replace(vault, rel, turn_id):
    """她說換新：先把她那份備進回合、再寫新版、記指紋。"""
    rel = _check_rel(rel)
    target = machine.at(vault, rel)
    if target.is_file():
        _backup(vault, rel, turn_id)
    _write_from_skeleton(vault, rel)
    record(vault, [rel])
