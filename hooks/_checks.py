"""開場（hooks/session.py）與每句開頭（hooks/turn.py）共用的檢查與提示行（放寬丙 3b，D-327）。

從 session.py 搬來，句子照放寬乙定的版本（design/specs/2026-11-01-放寬乙-說法與規則.md 要做的事 3、4），這裡不改字。
開場只留 kb 行、核心規則、偏好、摺疊行與「這台今天第一次」那批（daily）；其他每句開頭做（turn_lines）：
  daily（env.json 的 daily_done 不是今天才做）→ 讀背景比對的清單（file_compare，D-536）→ line_card_edits → line_tags
  → line_profile → line_missing_sources → 搬動、變動（change_lines）、實體夾有變（line_drift）。
只能查的舊對話（old_block，D-647）以上都不做，只請她開新對話、講一次。
新放、改過的檔先算製作中，不叫 AI 整理；md 也一樣（D-525、D-551）。
時間到（TURN_BUDGET 秒，從 hook 開始算）就停，沒做完的下一句接著做。各檢查先比修改時間（記在 session 的回合檔 checks，
上次檢查的時間），沒變不讀；同一件同一個對話講過就不再印（checks 的 told）。全部只讀（卡的基準與 env.json 的記號例外，照舊）。
任何例外只寫 .system/hook-errors.log（source 由呼叫端的 SOURCE 決定），其他檢查照做。
hook 不是從 scripts/ 跑的，sys.path 由 session.py、turn.py 設好（hooks/*.py 是唯一例外，CLAUDE.md 三）。
"""
import os
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

START = time.monotonic()  # hook 的時限從 import 這支算（呼叫端是 hook 的第一件事）
TURN_BUDGET = 1.5  # 秒，每句開頭所有檢查共用；turn_lines 開頭換成設定 turn_scan_seconds
DETECTED_SEEN_KEEP = 300  # session 檔 checks.detected 最多留幾條（已記過的偵測鍵）
SOURCE = "session"  # log 的 source；turn.py 改成 "turn"

WIP_LINE = ("有 {n} 份新放或改過（製作中）：{names}。先回答她這句，不整理；她問的像是其中哪份講的事，照 answer 的 references/verify.md 第九節做，"
            "都不像就不提；回答完再跑 kb inventory scan 記進清冊。")  # D-525、D-648
COLLEAGUE = "（可能是同事動的，不是這台使用者的意思，別從中推測他的偏好）"  # 多人共用 2 第 10 點（D-334(3)）
WIP_LINE_NI = "有 {n} 份新放或改過，整理台會做：{names}。不整理；她問的像是其中哪份講的事，照 answer 的 references/verify.md 第九節做，都不像就不提。"  # 非整理台不叫掃（情境測試第 29、35 項）
MISSING_LINE = "有 {n} 份不見：先回答她這句，回答完再跑 kb inventory scan、kb cards sync 拿掉卡；不派整理、不做卡。"
NAMES_SHOWN = 3
WIP_DAILY = "製作中 {n} 份：{names}；跟客戶說一句還有這幾份沒整理、要整理說一聲，不問、不追。"  # D-525 第 5 點
SCHEDULE_LINE = "設好背景比對（每 {n} 分鐘看一次資料夾有沒有新檔或改過的檔）：回答末尾跟她說一句，不講怎麼設的、不教她操作。"  # D-536
MOVED_HINT = ("有 {n} 件搬動：先回答她這句，回答完再跑 kb changes --moved --json，照內容判斷要不要改掛（搬到結案夾、桌面、客戶自己的夾就不用動也不用提）；"
              "先看夾名、檔名一批一起判斷，看不出來的才讀內容，卡跟著走不重做；看完 changes --moved 之後要讀搬過的檔，再跑 kb inventory scan。")  # 放寬丙 5-3，字句照乙；刪綜合卡說一聲 裁定 6
DRIFT_LINE = ("實體夾有變 {n}：跑 kb cards todo --json，照 ingest「實體夾有變」那段處理"
              "（刪了綜合卡照 entity_drift 判斷、做完說一聲），不做卡。")  # D-525 裁定 1；刪綜合卡說一聲 第 2 點
MOVED_LINE_TEXT = "知識庫換了位置：先跑 kb moved 補好再做別的。"
NEW_MACHINE_LINE = "這台電腦第一次開這個知識庫：先跑 kb moved 看要補什麼。"
MISSING_SOURCES_LINE = "這台電腦找不到來源{names}：跑 kb folders locate <別名> 自己找，找到就 kb folders relocate 接上、說一聲；找不到才問使用者。"
MISSING_SOURCES_SHOWN = 3
MISSING_SOURCE_TEAM = "這台找不到來源「{alias}」（預設在 {spec}），請問她這台的「{alias}」在哪，答了跑 kb folders locate {alias} <路徑>。"  # 多人共用 2 第 3 點
LEARNING_LINE = "這台第一次用，還在認檔案，好了再報變動；先不整理、不跟客戶提變動。"  # D-300
WHO_LINE = "這台第一次用，請先問她這台電腦是誰在用（預設 {name}），答了跑 kb who set <名字>。"  # D-286
FIRST_DAYS = 7
FIRST_LINE = "她問能做什麼：一句講能問資料、記事、做文件，不列例句；她那句提到擔心什麼才答那件，沒有就停。4 行內。"
ME_LINE = ("現在跟你講話的是{name}：「我」「我的事」就是{name}；問她的事先列負責人是{name}的、再列沒寫負責人的，"
           "別人的不列（她問全部才列）；記她自己的事負責人寫{name}，不反問。")  # 情境測試第 4、18 項
CARD_EDITS_LINE = "客戶在 Obsidian 改了 {n} 張卡（kb cards edits）：先照 note skill 處理完再回答；那是客戶的意思，照做、不跟客戶提指令名。"  # D-270
PROFILE_CHANGED = "設定檔被手改了（{summary}）：跑 kb profile apply 套用；做完照核心規則講發現什麼、推測使用者的意思、做了什麼。"
PROFILE_ERROR = "設定檔有改但讀不懂：{error}；改好下次再問"
PROFILE_LINE_MAX = 120
PROFILE_ORDER = "型別順序"  # 只調了型別表的順序（型別夾會改名）：diff 沒有內容差異時的摘要
TAGS_EDITED = ("客戶在 Obsidian 卡的屬性欄改了 {n} 張綜合卡的標籤（{names}）：跑 kb entity tag --from-card 記進去，"
               "跟她說「你在卡的屬性欄改了標籤：…（記了什麼）」；不在字典的詞直接加進字典。")
TAGS_EDITED_SHOWN = 3
AGENDA_OVERDUE_HINT = "（逾期的在回答最後問一件，客戶說先放著就 kb asks set-aside）"
BACKGROUND_LINT_BUDGET = 7  # 秒，從 hook 開始算；前面用掉太多時間這次就不開
SCHEDULE_BUDGET = 2.5  # 秒，從 hook 開始算；過了就不查排程（schtasks 最多叫兩次各 2 秒，turn.py 上限 5 秒），明天再查
TOLD_KEEP = 30  # checks.told 最多留幾條
FILES_KEEP = 1000  # checks.told_files（變動行講過的檔，「wip|uri」等）最多留幾條：一次放很多份也不會每句重講


def log_vault(vault, e):
    try:
        from kb._lib import ledger

        ledger.log_error(vault, f"{type(e).__name__}: {str(e)[:200]}", source=SOURCE)
    except Exception:  # noqa: BLE001
        pass


def over_budget(seconds=None):
    return time.monotonic() - START > (TURN_BUDGET if seconds is None else seconds)


# ---------- 升級、搬家（讓位判斷共用） ----------

_UPGRADE = {}  # vault → upgrade.opening 的結果或 None（出錯）；log 只記一行


def upgrade_state(vault):
    """upgrade.opening 不連網、不等背景（日期不是今天才開 kb upgrade --background 的子行程）；出任何錯回 None、記一行 log。"""
    key = str(vault)
    if key not in _UPGRADE:
        try:
            from kb._lib import upgrade

            _UPGRADE[key] = upgrade.opening(vault)
        except Exception as e:  # noqa: BLE001
            _UPGRADE[key] = None
            log_vault(vault, e)
    return _UPGRADE[key]


def line_version(vault):
    """升級打包（D-060、D-215、D-217）：換了版要 --finish、上次查到可以拿的大升級、清單被指回舊版；其他不印。"""
    state = upgrade_state(vault)
    return state["line"] if state else None


def _versions(vault):
    """(版本紀錄的 current, 這個對話的外掛版本)；沒有紀錄或不是字回 None。只讀兩個小檔，不載 upgrade。"""
    from kb._lib import machine, paths
    from kb._lib.io import read_json

    hist = read_json(machine.at(vault, ".system/upgrade-history.json"), None)
    current = hist.get("current") if isinstance(hist, dict) else None
    return (current, str((paths.read_manifest() or {}).get("version"))) if isinstance(current, str) else None


def old_block(vault):
    """這個對話是前兩位不同的舊版、只能查不能改（D-647）：回 {"mine", "vault", "block"}，不是回 None；出錯當不是。
    平常兩邊前兩位一樣，只讀升級紀錄就回，不載 upgrade（守門每次寫檔都問，載它要二十毫秒）。"""
    try:
        got = _versions(vault)
        if got is None or got[0].split(".")[:2] == got[1].split(".")[:2]:
            return None
        from kb._lib import upgrade

        old = upgrade.old_conversation(vault)
        return old if old and old["block"] else None
    except Exception:  # noqa: BLE001
        return None


def line_finish(vault):
    """換了版還沒收尾（D-647 裁定 16）：不受每天一次限制，收尾前開場與每句都給，不然今天開過對話才換版的要等明天，
    舊對話整天照樣寫得進去。只有這個對話比紀錄新才給：同一個庫兩個版本都在用時，兩邊才不會輪流被叫收尾；比紀錄舊的照舊一天一次
    （裁定 17）。舊對話、沒有紀錄或讀不懂、無人在場回 None；版本相同不載 upgrade。"""
    try:
        got = _versions(vault)
        if got is None or got[0] == got[1]:
            return None
        from kb._lib import batches, upgrade

        current, mine = (upgrade.parse_version(v) for v in got)
        if batches.unattended() or not (current and mine and mine > current):
            return None
        return None if upgrade.old_conversation(vault) else upgrade.FINISH_LINE.format(version=got[1])
    except Exception:  # noqa: BLE001  讀不懂：每日那批會記 log
        return None


def with_finish(vault, lines):
    """收尾那句放最前面；今天那批已經帶了同一句就不再加。"""
    line = line_finish(vault)
    return lines if line is None or any(line in x for x in lines) else [line] + lines


def _fresh_bg(vault, lines):
    """背景算好的那幾行拿掉過時的收尾那句：這句已經直接算了、收尾過了、或是別的版本的對話算的（裁定 16）。
    版本相同但還沒搬到這台的夾、.gitignore 沒擋住的，照舊要收尾；比紀錄舊又不是舊對話的，留著自己版本那句（裁定 17）。"""
    if not any("--finish" in x for x in lines):
        return lines
    from kb._lib import migrate, skeleton, upgrade

    head, tail = upgrade.FINISH_LINE.split("{version}")
    got = _versions(vault)
    if got and got[0] == got[1]:
        keep = migrate.needs_relocate(vault) or not skeleton.machine_ignored(vault)
    else:
        keep = not (line_finish(vault) or upgrade.old_conversation(vault))
    own = upgrade.FINISH_LINE.format(version=got[1]) if got else None
    return [x for x in lines if not (x.startswith(head) and x.endswith(tail)) or keep and own in (None, x)]


_MOVED = {}  # vault → state（moved｜new_machine｜same｜first）或 None（出錯）


def moved_state(vault):
    key = str(vault)
    if key not in _MOVED:
        try:
            from kb._lib import moved

            _MOVED[key] = moved.note_place(vault)  # first 時默默記位置、補 vault.json（測試 T-2），其他狀態只讀
        except Exception as e:  # noqa: BLE001
            _MOVED[key] = None
            log_vault(vault, e)
    return _MOVED[key]


def line_moved(vault):
    """env.json 這台電腦記的位置跟現在不同 → 換了位置；這台沒有紀錄、但有別台的 → 第一次開。只讀。"""
    return {"moved": MOVED_LINE_TEXT, "new_machine": NEW_MACHINE_LINE}.get(moved_state(vault))


def yield_to_upgrade(vault):
    """先補位置、先 kb upgrade --finish 轉格式：整理提示、卡的比對這時都先不做。"""
    state = upgrade_state(vault)
    return bool(line_moved(vault) or (state and state["finish"]))


# ---------- 清冊比對（hook 點）與變動行 ----------

_SCAN = {}  # vault → (sources, report) 或 None（沒有清單、讀不懂）


def file_compare(vault):
    """每句開頭的檔案比對（D-536）：不比原檔，讀電腦排程寫的清單 .system/local/changes.json（changes_list.compare），
    回 (sources, report)；沒有清單或讀不懂回 None、不記 log（排程還沒跑過是正常的）。同一個行程只讀一次。"""
    key = str(vault)
    if key not in _SCAN:
        try:
            from kb._lib import changes_list

            _SCAN[key] = changes_list.compare(vault)
        except Exception as e:  # noqa: BLE001  清單在、來源登記讀不了
            _SCAN[key] = None
            log_vault(vault, e)
    return _SCAN[key]


def listed_cards_mtime(vault):
    """清單記的卡最新修改時間；沒有清單或 null（AI 當場跑的、還沒背景跑過）回 None：這句不比卡的手改。"""
    from kb._lib import changes_list

    data = changes_list.read(vault)
    value = (data or {}).get("cards_mtime")
    return float(value) if isinstance(value, (int, float)) else None


def _session_turn(vault, session_id):
    """這個對話現在的回合代號；讀不到回 None。"""
    from kb._lib import turn

    data = turn._read_turn(turn._session_file(vault, session_id)) if session_id else None
    return (data or {}).get("turn")


def _kb_keys(vault, turn_id):
    """這一句 kb 或守門已記的路徑（moves.jsonl、folders.jsonl、manifest.jsonl），換成清冊 uri 的比對鍵。"""
    from kb._lib import inventory, turn

    keys = set()
    for m in turn.moves(vault, turn_id):
        keys.update(inventory.uri_key(m[k]) for k in ("from", "to") if m.get(k))
    for f in turn.folders(vault, turn_id):
        keys.update(inventory.uri_key(inventory.make_uri(inventory.KNOWLEDGE, f[k])) for k in ("from", "to") if f.get(k))
    for e in turn.entries(vault, turn_id):
        if e.get("uri"):
            keys.add(inventory.uri_key(e["uri"]))
        if e.get("path"):
            keys.add(inventory.uri_key(inventory.make_uri(inventory.KNOWLEDGE, e["path"])))
    return keys


def _colleague_uri(vault, sources, uri):
    """多人時這個位置在共用的夾（來源登記 shared，多人時雲端來源都是）→ True；單人一律 False。"""
    try:
        from kb._lib import people

        if not uri or not people.multi(vault):
            return False
        alias = str(uri)[len("file://"):].partition("/")[0].casefold() if str(uri).startswith("file://") else ""
        return any(s.get("shared") and s["alias"].casefold() == alias for s in sources.entries)
    except Exception as e:  # noqa: BLE001
        log_vault(vault, e)
        return False


def record_detected(vault, session_id, got, by, seen):
    """把這次比對的結果寫進這一句的 detected.jsonl（只寫這個檔）。by：outside（兩句之間）｜turn（這一句 AI 用自己的方法）。
    沒比完不記 added（inventory.detected_rows）；seen（已記過的 op|from|to）有的不重記；by turn 時 kb 或守門已記的同路徑跳過。
    回更新後的 seen（清單，呼叫端存回 session 檔的 checks.detected）。"""
    seen = list(seen or [])
    if got is None or yield_to_upgrade(vault):  # 要先補位置、先 --finish 轉格式時，整個知識庫看起來都不見，不記
        return seen
    tid = _session_turn(vault, session_id)
    if not tid:
        return seen
    from kb._lib import inventory, turn

    rows = inventory.detected_rows(got[0], got[1], by=by)
    for r in rows:  # 多人時落在共用夾的變動不掛這台的人（可能是同事動的）
        if by == "outside" and _colleague_uri(vault, got[0], r.get("from") or r.get("to")):
            r["colleague"] = True
    skip = _kb_keys(vault, tid) if by == "turn" else set()
    fresh = []
    for r in rows:
        key = f"{r['op']}|{r['from']}|{r['to']}"
        if key in seen:
            continue
        if any(inventory.uri_key(r[k]) in skip for k in ("from", "to") if r.get(k)):
            continue
        fresh.append(r)
        seen.append(key)
    turn.record_detected(vault, tid, fresh)
    return seen[-DETECTED_SEEN_KEEP:]


_DRIFT = {}  # vault → 實體夾有變的筆數或 None（出錯）


def drift_count(vault):
    """實體夾有變（D-057）：entities.drift 只讀；實體清單壞了回 None、記一行 log。"""
    key = str(vault)
    if key not in _DRIFT:
        try:
            from kb._lib import entities

            _DRIFT[key] = len(entities.drift(vault))
        except Exception as e:  # noqa: BLE001
            _DRIFT[key] = None
            log_vault(vault, e)
    return _DRIFT[key]


def _stamp(vault, sources, uri):
    """檔現在的「大小:修改時間」（裁定 18：同一份又改了再講）；找不到檔回空字串。"""
    from kb._lib import inventory

    try:
        st = os.stat(inventory.path_of(vault, sources, uri))
    except (OSError, TypeError, ValueError):
        return ""
    return f"{st.st_size}:{st.st_mtime_ns}"


def change_lines(vault, told_files=()):
    """每句開頭的變動（D-525）：回 (行清單, 更新後的 told_files)。新增、修改（md 也是，D-551）→ WIP_LINE（製作中，不叫整理），
    帶最新的 NAMES_SHOWN 個檔名（D-648，只放檔名、一行、截短）；
    不見 → MISSING_LINE。同一份同一個內容一個對話只講一次，又改了再講（裁定 18：
    鍵「wip|uri|大小:修改時間」，記新鍵時同一份的舊鍵拿掉（含升級前的「md|uri|…」，不另遷移）；不見的鍵「missing|uri」在檔回來後拿掉（missing、
    still_missing 都不算回來），又不見再講）。清冊裡記成指路卡、封存、照設定不整理、讀不了的不算（cards.not_wip，裁定 8）。搬動、重複、之前就不見的不算；要先補位置或
    --finish 轉格式時都不印。不報「還有幾份沒整理」（放寬丙 3，D-310(2)）。"""
    told = list(told_files)
    got = file_compare(vault)
    if got is None or yield_to_upgrade(vault):
        return [], told
    sources, report = got
    gone = set(report["missing"]) | set(report.get("still_missing") or [])
    told = [k for k in told if not (k.startswith("missing|") and k[len("missing|"):] not in gone)]
    seen = set(told)
    from kb._lib import inventory

    skip = set()
    listed = report.get("not_wip")
    if isinstance(listed, list):  # 寫清單時算好的，不載清冊（裁定 28）
        skip = {inventory.uri_key(u) for u in listed if isinstance(u, str)}
    elif report["added"] or report["modified"]:  # 升級前寫的舊清單：照舊載一次清冊
        from kb._lib import cards
        try:  # 指路卡、封存、照設定不整理的不算（裁定 8，同 kb cards wip）；清冊讀不到就不篩、記一行 log
            skip = {inventory.uri_key(loc["uri"]) for e in inventory.load(vault)["entries"] if cards.not_wip(e)
                    for loc in e.get("locations") or [] if loc.get("uri")}
        except (ValueError, OSError) as e:
            log_vault(vault, e)

    stamps = {}  # 每份只 stat 一次：過濾與記鍵用同一個（review 第 3 條）

    def key(kind, uri):
        if kind == "missing":
            return f"missing|{uri}"
        if uri not in stamps:
            stamps[uri] = _stamp(vault, sources, uri)
        return f"{kind}|{uri}|{stamps[uri]}"

    def names(uris):
        from kb._lib import unsorted
        newest = sorted(uris, key=lambda u: int(stamps[u].rpartition(":")[2] or 0), reverse=True)  # stamps 是記鍵時 stat 的，不多 stat
        edited = set(report["modified"])
        return "、".join(unsorted.short_name(u.rpartition("/")[2]) + ("（改過）" if u in edited else "")
                         for u in newest[:NAMES_SHOWN]) + ("等" if len(uris) > NAMES_SHOWN else "")

    def fresh(kind, uris):
        return [u for u in dict.fromkeys(uris) if key(kind, u) not in seen]
    changed = [u for u in report["added"] + report["modified"] if inventory.uri_key(u) not in skip]
    if changed:  # 清單寫好之後才設成不讀的、刪掉的：檔名不能再給 AI 看（D-648）
        roots = {r["alias"].casefold(): r for r in reversed(inventory.roots(vault, sources)[0])}

        def showable(uri):
            alias, rel = inventory.split_uri(uri)
            root = roots.get(alias.casefold())
            return root is not None and not inventory.excluded_in(root, rel) and not key("wip", uri).endswith("|")
        changed = [u for u in changed if showable(u)]
    from kb._lib import config
    here = config.ingest_here(vault)  # 非整理台：不見的留給整理台、不提；製作中不叫掃（情境測試第 29、35 項）
    groups = (("wip", fresh("wip", changed)), ("missing", fresh("missing", report["missing"]) if here else []))
    lines, keys = [], []
    for kind, uris in groups:
        if not uris:
            continue
        line = (WIP_LINE if here else WIP_LINE_NI).format(n=len(uris), names=names(uris)) if kind == "wip" else MISSING_LINE.format(n=len(uris))
        if any(_colleague_uri(vault, sources, u) for u in uris):  # 多人時共用夾裡的變動：不說「你」、不掛這台的人
            line += COLLEAGUE
        lines.append(line)
        keys += [key(kind, u) for u in uris]
    old = {k.rsplit("|", 1)[0].split("|", 1)[1] for k in keys if k.startswith("wip|")}  # 同一份的舊鍵（含沒帶指紋、md| 的舊格式）

    def stale(k):
        kind, _, rest = k.partition("|")
        return kind in ("wip", "md") and (rest in old or rest.rsplit("|", 1)[0] in old)
    told = [k for k in told if not stale(k)]
    return lines, told + keys


def line_drift(vault):
    """實體夾有變 N（D-057）自成一行（D-525 裁定 1）；沒有或實體清單壞了回 None。"""
    drift = drift_count(vault) or 0
    return DRIFT_LINE.format(n=drift) if drift else None


def line_moved_files(vault, told):
    """認出搬動時印給 AI 的一行（放寬丙 5-3）：整夾搬算一件（cards.group_moves）；同一件同一個對話只講一次（鍵記進 told，
    「moved|舊|新」）。沒有新的件回 None；回 (句子, 新鍵清單)。非整理台回 None（改掛、掃清冊是整理台的事）。"""
    from kb._lib import config
    if not config.ingest_here(vault):
        return None
    got = file_compare(vault)
    if got is None or not got[1]["moved"]:
        return None
    from kb._lib import cards

    fresh = [k for k in (f"moved|{g['from']}|{g['to']}" for g in cards.group_moves(vault, got[1]["moved"])) if k not in told]
    return (MOVED_HINT.format(n=len(fresh)), fresh) if fresh else None


# ---------- 卡、標籤、設定檔、找不到的來源 ----------

def line_card_edits(vault):
    """客戶手改了卡，系統跟著更新（D-270）：照背景比對清單 card_edits 印（裁定 19），不載基準、不走全部的卡（裁定 21）。
    card_base 的版本跟清單記的不同（kb cards edits --done、AI 寫了卡）→ 這句不印，等下一次背景重算；null 是不知道、不印。
    列的卡已經不在的不算。先 kb upgrade --finish 轉格式、卡要跟著搬的庫先不比。回 (行, 比完了嗎)，一定比完。"""
    if yield_to_upgrade(vault):
        return None, True
    from kb._lib import changes_list

    data = changes_list.read(vault) or {}
    rels = data.get("card_edits")
    if not isinstance(rels, list) or data.get("card_base_stamp") != changes_list.card_base_stamp(vault):
        return None, True
    n = sum(1 for r in rels if isinstance(r, str) and os.path.isfile(os.path.join(str(vault), r)))
    return (CARD_EDITS_LINE.format(n=n) if n else None), True


def line_learning(vault):
    """新同事第一次（D-300）：共用清冊有東西、這台本機清冊是空的 → 背景開 kb inventory learn --background（十分鐘內不重開），回那一句；
    不是這種情況回 None。測試環境變數 WIKI_WITH_WILLY_NO_BACKGROUND 有值時不開背景。"""
    from kb._lib import inventory

    if not inventory.learning(vault):
        return None
    from kb._lib import machine
    marker = str(machine.at(vault, ".system/local/learning-started"))
    fresh = False
    try:
        fresh = time.time() - os.path.getmtime(marker) < 600
    except OSError:
        pass
    if not fresh and not os.environ.get("WIKI_WITH_WILLY_NO_BACKGROUND"):
        try:
            import subprocess

            os.makedirs(os.path.dirname(marker), exist_ok=True)
            with open(marker, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
            from kb._lib import paths

            kw = {"cwd": str(vault), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL, "close_fds": True}
            if os.name == "nt":
                kw["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                       | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            else:
                kw["start_new_session"] = True
            subprocess.Popen([sys.executable, str(paths.plugin_root() / "scripts" / "kb.py"), "inventory", "learn",
                              "--background"], **kw)
        except Exception as e:  # noqa: BLE001  起不來不影響這一句
            log_vault(vault, e)
    return LEARNING_LINE


def line_who(vault):
    """多人共用 2（D-286、設計自定 2）：多人而這台還沒記是誰就問一次；單人、已經記了不印。"""
    from kb._lib import people

    if not people.multi(vault) or people.me(vault):
        return None
    return WHO_LINE.format(name=people.default_name(vault) or "（沒有，請她說）")


def line_me(vault):
    """情境測試第 4、18 項：多人而這台記了是誰，開場明講現在講話的是誰；單人、沒記不印。"""
    from kb._lib import people

    name = people.me(vault)
    return ME_LINE.format(name=name) if name else None


def _team_missing(vault, got_sources, report):
    """多人：找不到的來源一個一句講預設在哪、問這台在哪（同一個對話只報一次由 env 記號管）。"""
    from kb._lib import env, sources as sources_lib

    specs = {s.get("id") or s.get("alias"): s.get("spec", "") for s in sources_lib.load_raw(vault)["sources"]}
    lost = {(m["id"] or m["alias"]): m["alias"] for m in report["missing_sources"]}
    env.clear_missing(vault, [s["id"] or s["alias"] for s in got_sources.entries if (s["id"] or s["alias"]) not in lost])
    new = {k: a for k, a in lost.items() if not env.missing_reported(vault, k)}
    if not new:
        return None
    env.mark_missing(vault, list(new))
    first = next(iter(new))
    line = MISSING_SOURCE_TEAM.format(alias=new[first], spec=specs.get(first, "?"))
    if len(new) > 1:
        line += f"（還有 {len(new) - 1} 個也找不到：{'、'.join(list(new.values())[1:MISSING_SOURCES_SHOWN])}）"
    return line


def line_missing_sources(vault):
    """清冊題：這台電腦找不到的來源，每台電腦只報一次（env.json 記號）；又找得到就清掉記號，之後再失蹤再報。"""
    if line_moved(vault):  # kb moved 會列這台找不到的來源；這裡報了就把「已報過」記號寫掉
        return None
    got = file_compare(vault)
    if got is None:
        return None
    from kb._lib import env, people

    sources, report = got
    if people.multi(vault):
        return _team_missing(vault, sources, report)
    lost = {(m["id"] or m["alias"]): m["alias"] for m in report["missing_sources"]}
    env.clear_missing(vault, [s["id"] or s["alias"] for s in sources.entries if (s["id"] or s["alias"]) not in lost])
    new = {k: alias for k, alias in lost.items() if not env.missing_reported(vault, k)}
    if not new:
        return None
    env.mark_missing(vault, list(new))
    aliases = list(new.values())
    names = "、".join(f"「{alias}」" for alias in aliases[:MISSING_SOURCES_SHOWN])
    if len(aliases) > MISSING_SOURCES_SHOWN:
        names += f"等 {len(aliases)} 個"  # 最多列 3 個，整行守在預算裡（審閱裁定 32）
    return MISSING_SOURCES_LINE.format(names=names)


def line_profile(vault):
    """客戶設定檔與型別第 7 點：profile.status 只讀、不寫 JSON 也不寫 md。有改（有內容差異，或調了型別順序）或讀不懂各一句；
    第一層有不在型別表的夾接在同一行後面，沒有前半時自己成一行；型別夾改名（D-247）認得出來就在同一行講。"""
    from kb._lib import batches, profile

    if batches.unattended():  # 定時自動整理：這裡每一句都叫 AI 跑 kb profile apply，那時一律拒絕（B-933）
        return None
    st = profile.status(vault)
    head = None
    if st["state"] == "changed" and profile.has_change(st):
        head = PROFILE_CHANGED.format(summary=profile.summary_short(st["diff"]) or PROFILE_ORDER)
    elif st["state"] == "error":
        head = PROFILE_ERROR.format(error=st["error"])
    if st.get("renamed"):  # 句子跟 kb profile check 同一支（profile.renamed_line，裁定 8）
        text = profile.renamed_line(st["renamed"], with_change=head is not None)
        head = f"{head}；{text}" if head else text
    return head


def line_tags(vault):
    """標籤記在實體上（D-505、裁定 6）：客戶在 Obsidian 手改了綜合卡的標籤行（entities.tag_edits，只讀）
    就印一行，名稱最多列 3 個。"""
    from kb._lib import entities

    try:
        edits = entities.tag_edits(vault)
    except ValueError:
        return None  # entities.json 壞了由變動行那邊記 log，這裡不重記
    if not edits:
        return None
    names = "、".join(x["name"] for x in edits[:TAGS_EDITED_SHOWN]) + ("…" if len(edits) > TAGS_EDITED_SHOWN else "")
    return TAGS_EDITED.format(n=len(edits), names=names)


# ---------- 每天第一句 ----------

def line_agenda(vault):
    """日程題（D-060、D-129）：逾期、今天、N 天內三個數字，0 的項不印、全 0 整行不印；有逾期時數字後面接一句。只讀。"""
    from kb._lib import agenda, config

    counts = agenda.counts(vault, agenda.load(vault))
    parts = []
    if counts["overdue"]:
        parts.append(f"逾期 {counts['overdue']}{AGENDA_OVERDUE_HINT}")
    if counts["today"]:
        parts.append(f"今天 {counts['today']}")
    if counts["upcoming"]:
        parts.append(f"{config.get(vault, 'agenda_window_days')} 天內 {counts['upcoming']}")
    line = "日程：" + "、".join(parts) if parts else None
    try:  # 會來不及（#88 第 3 段裁定 1）：句子在 _lib 組；出錯只記 log，開場照舊
        late = agenda.late_line(vault)
    except Exception as e:  # noqa: BLE001
        log_vault(vault, e)
        late = None
    return "\n".join(x for x in (line, late) if x) or None


def start_background_lint(vault):
    """背景健檢的觸發（D-221、D-227）：kb.lint.runner.opening 判斷要不要開、開了不等。出錯只記 log。
    要先補位置或先 kb upgrade --finish 時不開。"""
    if yield_to_upgrade(vault) or over_budget(BACKGROUND_LINT_BUDGET):
        return
    try:
        from kb.lint import runner

        runner.opening(vault)
    except Exception as e:  # noqa: BLE001  起不來不影響開場
        log_vault(vault, e)


def _today():
    from datetime import date

    return date.today().isoformat()


def daily_pending(vault):
    """這台今天的那批還沒做嗎。讀不到 env.json 當還沒做。只能查的舊對話不做（背景健檢也在那批裡），留給新對話（D-647）。"""
    if old_block(vault):
        return False
    try:
        from kb._lib import env

        return env.daily_done(vault) != _today()
    except Exception as e:  # noqa: BLE001
        log_vault(vault, e)
        return True


def line_first(vault):
    """這台第一次有對話起 7 天內回一行（第一次打招呼怎麼答）；以前就用過的（有 daily_done、沒有 first_talk）不記不印。
    要在 daily_lines 記 daily_done 之前叫。"""
    from datetime import date

    from kb._lib import env

    first = env.first_talk(vault)
    if first is None:
        from kb._lib import batches

        if env.daily_done(vault) or batches.unattended():
            return None
        first = _today()
        env.set_first_talk(vault, first)
    return FIRST_LINE if 0 <= (date.today() - date.fromisoformat(first)).days < FIRST_DAYS else None


def line_wip(vault):
    """製作中（D-525 第 5 點）：背景比對清單記的份數與前 3 個檔名（D-536，不在這裡算 cards.wip）；沒有、沒有清單或 null 回 None。"""
    from kb._lib import changes_list

    wip = (changes_list.read(vault) or {}).get("wip")
    if not isinstance(wip, dict) or not wip.get("n"):
        return None
    from kb._lib import config
    if not config.ingest_here(vault):  # 不是整理台不催整理（D-605，spec 第 8 點）
        return None
    names = [str(x) for x in wip.get("names") or []]
    return WIP_DAILY.format(n=wip["n"], names="、".join(names[:NAMES_SHOWN]) + ("…" if wip["n"] > NAMES_SHOWN else ""))


def line_schedule(vault):
    """背景比對的排程（D-536）：查在不在、對不對，不對就重設；第一次設或重設回一行給 AI，其他回 None。
    測試環境變數 WIKI_WITH_WILLY_NO_BACKGROUND 有值時不碰排程。"""
    if os.environ.get("WIKI_WITH_WILLY_NO_BACKGROUND") or over_budget(SCHEDULE_BUDGET):
        return None
    from kb._lib import config, schedule

    if schedule.ensure(vault) not in ("created", "updated"):
        return None
    return SCHEDULE_LINE.format(n=config.get(vault, "background_scan_minutes"))




def slow_daily_lines(vault):
    """每天第一句比較慢的兩行（版本查上次結果、背景比對排程對不對；Drive 上合計約 0.45 秒），kb machine daily 在背景跑。"""
    out = []
    for fn in (line_version, line_schedule):
        try:
            line = fn(vault)
        except Exception as e:  # noqa: BLE001
            log_vault(vault, e)
            line = None
        if line is not None:
            out.append(line)
    return out


def _slow_daily(vault):
    """每天第一句：版本、排程兩行背景算（B-816 第 2 點）。從來沒算過（env.json 沒有 daily_bg）就照舊同步算；
    有就開背景重算，算好的那幾行下一句開頭給（take_daily_bg）。回要印的那一行合起來（或 None）。"""
    from kb._lib import env
    if os.environ.get("WIKI_WITH_WILLY_NO_BACKGROUND") or env.daily_bg(vault) is None:
        lines = slow_daily_lines(vault)
        if not os.environ.get("WIKI_WITH_WILLY_NO_BACKGROUND"):
            _save_daily_bg(vault, [])
        return "\n".join(lines) or None
    import subprocess
    kw = {"cwd": str(vault), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kw["start_new_session"] = True
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_daily_bg.py")
    subprocess.Popen([sys.executable, "-E", "-s", script, str(vault)], **kw)
    return None


def _save_daily_bg(vault, lines):
    """存在 env.json 這台那一筆的 daily_bg（開場只寫 env.json）。"""
    from kb._lib import env
    env.set_daily_bg(vault, lines)


def take_daily_bg(vault):
    """背景算好的版本、排程行：有就拿走（只給一次），沒有回 []。平常只讀一個小檔。"""
    from kb._lib import env
    lines = env.daily_bg(vault) or []
    if lines:
        _save_daily_bg(vault, [])
    return _fresh_bg(vault, lines)


def daily_lines(vault):
    """這台每天第一句（開場或第一句，先到先做）：版本、搬家、日程、製作中、背景比對的排程，順便背景開健檢；做完記今天。
    每行各自 try，出錯那行不印、其他照做。"""
    out = []
    try:
        from kb._lib import env

        env.set_daily_done(vault, _today())  # 先記：中途出錯也不重做一整天
    except Exception as e:  # noqa: BLE001
        log_vault(vault, e)
    for fn in (line_moved, line_agenda, line_wip, _slow_daily):
        try:
            line = fn(vault)
        except Exception as e:  # noqa: BLE001
            log_vault(vault, e)
            line = None
        if line is not None:
            out.append(line)
    start_background_lint(vault)
    return out


# ---------- 每句開頭 ----------

def _newest_mtime(paths):
    best = 0.0
    for p in paths:
        try:
            best = max(best, os.stat(p).st_mtime)
        except OSError:
            pass
    return best


def profile_mtime(vault):
    from kb._lib import machine, profile

    return _newest_mtime([str(machine.at(vault, profile.PROFILE_POSIX)), str(machine.at(vault, profile.MD_POSIX))])  # 這台的夾（#110）


REFRESH_STARTED_LINE = "同步剛拉進新的改動，正在背景整理：結果下一句才有，這句照常回答、不用跟客戶提。"  # 確認 #2
UNTRACK_LINE = "同步：有 {n} 個 willy 自己的檔被同步追蹤，會讓別台記的東西被蓋回舊的；要問她要不要停止追蹤（kb sync untrack）"  # 確認 #4
REBASE_LINE = "同步卡住了（rebase 到一半），請聯絡服務人員：跟客戶說一句，不要自己動 git。"
PULLED_LINE = ("git 同步進來 {n} 個檔（{names}）：那是同事動的，跟客戶說「可能是同事動的」、不要說「你」，也不要從中推測客戶的意思。")
CONFLICT_CARD_LINE = ("你跟 {other} 同時改了「{name}」的卡：我留了 {other} 那版、標成要重做，客戶改的那段在 kb cards edits，"
                      "照手改流程補回去；跟客戶說一句收拾了什麼。")
CONFLICT_FILE_LINE = "你跟 {other} 同時改了「{name}」：兩版都留著（另存「{copy}」），問客戶要用哪一版、不要自己挑。"
BIG_LINE = ("「{name}」太大（{mb} MB）推不上 git，這台先不同步：{where}")
BIG_CLOUD = "問客戶要不要搬到團隊雲端的「{cloud}」夾（說好跑 kb source-edit move <檔> --to <夾>）。"
BIG_LOCAL = "建議放到團隊共用的雲端夾。"
REFRESH_NAMES_SHOWN = 3


CARRIED_LINE = ("她在{page}寫了：『{text}』（id {cid}）。照意思記成資料（日程照 D-289 判斷誰的），回答裡說一句記成什麼；看不懂才問。"
                "處理完跑 kb renders drop {cid}")


def saved_notes(vault):
    from kb._lib import ledger

    return ledger.take_notes(vault)


def carried_lines(vault):
    """renders.json 的 carried 還沒交給 AI 的，每筆一行、記 handed（只交一次）。"""
    from kb._lib import hand, renders

    rows = renders.unhanded(vault)
    if not rows:
        return []
    out = [CARRIED_LINE.format(page=hand.PAGE_NAMES.get(rel, rel), text=renders.carried_line(c), cid=c["id"]) for rel, c in rows]
    renders.mark_handed(vault, [c["id"] for _rel, c in rows])
    return out


def syncing(vault):
    """背景對帳還沒做完（HEAD 變了還沒記、或 refresh 鎖 10 分鐘內有人拿著）。只看檔，不叫 git。"""
    from kb._lib import git, refresh

    if git.outer_repo(vault) is None:
        return False
    if refresh.head_changed(vault):
        return True
    try:
        return time.time() - os.path.getmtime(os.path.join(str(vault), refresh.LOCAL, "refresh.lock")) < 600
    except OSError:
        return False


def line_untrack(vault):
    """開場：sync_untrack 待處理還開著就提一行（確認 #4）。只讀待處理檔，不叫 git。"""
    from kb._lib import pending
    from kb._lib.refresh import UNTRACK_KEY

    item = next((i for i in pending.load(vault)["items"]
                 if i.get("kind") == "lint" and i.get("key") == UNTRACK_KEY and i.get("status") == "open"), None)
    n = ((item or {}).get("data") or {}).get("n") if item else None
    return UNTRACK_LINE.format(n=n) if n else None


def refresh_lines(vault):
    """git 對帳（D-293，確認 #2 改背景）：rebase 到一半直接給那句；HEAD 變了或正在合併就開背景 kb refresh --background
    （同一個狀態只開一次），那句給「正在背景整理」；背景做完存的結果這句拿、給完刪掉。回 [(行, once)]。
    只讀檔、開子行程，不叫 git；不是 git 什麼都不做。"""
    from kb._lib import git, refresh

    if git.outer_repo(vault) is None:  # 子夾也叫（D-554 實作疑義 2）；只往上找 .git，不叫子行程
        return []
    if git.rebase_in_progress(vault):
        return [(REBASE_LINE, True)]
    out = []
    if refresh.needs_refresh(vault) and refresh.spawn_background(vault):
        out.append((REFRESH_STARTED_LINE, True))
    got = refresh.take_result(vault)
    if not got:
        return out
    for c in got.get("conflicts") or []:
        name = os.path.basename(c["path"])
        if c["kind"] == "card":
            out.append((CONFLICT_CARD_LINE.format(other=c["other"], name=os.path.splitext(name)[0]), False))
        else:
            out.append((CONFLICT_FILE_LINE.format(other=c["other"], name=name, copy=os.path.basename(c["copy"] or "")), False))
    for b in got.get("big") or []:
        where = BIG_CLOUD.format(cloud=b["cloud"]) if b.get("cloud") else BIG_LOCAL
        out.append((BIG_LINE.format(name=os.path.basename(b["path"]), mb=b["mb"], where=where), False))
    from kb._lib.skeleton import UNTRACKED
    program = {".gitignore", *UNTRACKED}  # 升級換的 .gitignore、不再追蹤的設定檔 md 是程式動的，不說成同事改的（#42 回測）
    dirs = tuple(u + "/" for u in UNTRACKED)  # 不再追蹤的資料夾底下的檔（#89 willy 外掛夾，裁定 5）：別台停止追蹤刪的，也是程式動的
    pulled = [p for p in got.get("pulled") or []
              if not str(p).startswith(".system/") and str(p) not in program and not str(p).startswith(dirs)]  # 流水檔不列給 AI（#45）
    if pulled and not got.get("skipped"):
        names = "、".join(os.path.basename(p) for p in pulled[:REFRESH_NAMES_SHOWN]) + ("…" if len(pulled) > REFRESH_NAMES_SHOWN else "")
        out.append((PULLED_LINE.format(n=len(pulled), names=names), False))
    return out


def turn_lines(vault, session_id):
    """每句開頭要給 AI 的行（additionalContext），照順序、時間到就停。沒有 session_id（終端機）不做。"""
    if not session_id:
        return []
    from kb._lib import turn

    try:
        global TURN_BUDGET
        from kb._lib import config

        TURN_BUDGET = config.get(vault, "turn_scan_seconds")
    except Exception as e:  # noqa: BLE001  讀不到設定就用預設
        log_vault(vault, e)
    checks = turn.get_checks(vault, session_id)
    stamps = dict(checks.get("stamps") or {})
    told = list(checks.get("told") or [])
    told_files = list(checks.get("told_files") or [])
    out = []

    def tell(line, once=False):
        """once：同一個對話講過同一句就不再印。"""
        if line is None or (once and line in told):
            return
        if once:
            told.append(line)
        out.append(line)

    def guarded(fn, *args):
        try:
            return fn(*args)
        except Exception as e:  # noqa: BLE001
            log_vault(vault, e)
            return None

    old = old_block(vault)
    if old:  # 只能查的舊對話（D-647）：請她開新對話，只講一次；對帳、比對、整理提示、健檢都不做
        from kb._lib import upgrade

        tell(upgrade.OLD_SESSION_LINE.format(mine=old["mine"], vault=old["vault"]), once=True)
        if out:
            guarded(turn.set_checks, vault, session_id, dict(checks, told=told[-TOLD_KEEP:]))
        return out
    for line in with_finish(vault, (guarded(daily_lines, vault) or []) if daily_pending(vault) else []):
        tell(line)
    for line in guarded(saved_notes, vault) or []:  # 狀態檔壞了重建過、她改的還沒存進去（B-896）
        tell(line)
    for line in guarded(take_daily_bg, vault) or []:  # 背景算好的版本、排程行（B-816）
        tell(line)
    tell(guarded(line_who, vault), once=True)  # 多人而這台沒記是誰：同一個對話只講一次（D-286）
    # 0. git 對帳（多人共用 3，D-293）：HEAD 變了才叫，排在檔案比對之前；跑完才給比對（對帳不能停一半）
    for line, once in guarded(refresh_lines, vault) or []:
        tell(line, once=once)
    if guarded(syncing, vault):  # 背景對帳還沒做完：pull 進來的還沒記，比對會當成她改的（code review 3），下一句再比
        try:
            turn.set_checks(vault, session_id, {"stamps": stamps, "told": told[-TOLD_KEEP:],
                                                "told_files": told_files[-FILES_KEEP:], "detected": list(checks.get("detected") or [])})
        except Exception as e:  # noqa: BLE001
            log_vault(vault, e)
        return out
    # 1. 檔案比對：搬動、不見、新增寫進這一句的 detected.jsonl（by outside）；變動行與整理提示在最後一步用它的結果
    got = None
    detected = list(checks.get("detected") or [])
    learning = guarded(line_learning, vault)  # 新同事第一次：認完檔案之前不比對、不報變動（D-300）
    tell(learning, once=True)
    if learning:
        checks_done = {"stamps": stamps, "told": told[-TOLD_KEEP:], "told_files": told_files[-FILES_KEEP:],
                       "detected": detected}
        try:
            turn.set_checks(vault, session_id, checks_done)
        except Exception as e:  # noqa: BLE001
            log_vault(vault, e)
        return out
    if not over_budget():
        got = guarded(file_compare, vault)
        detected = guarded(record_detected, vault, session_id, got, "outside", detected) or detected
    # 2. 卡、標籤：清單記的卡最新修改時間比上次看的新才讀（D-536，不走整個知識庫）；沒有或 null 這句不比
    stamp_now = time.time()
    if not over_budget():
        newest = guarded(listed_cards_mtime, vault)
        if newest is not None and newest > stamps.get("cards", 0.0):
            edits, done = guarded(line_card_edits, vault) or (None, True)
            tell(edits, once=not done)
            if not over_budget():
                tell(guarded(line_tags, vault))
                if done:
                    stamps["cards"] = stamp_now
    if not over_budget():
        newest = guarded(profile_mtime, vault) or 0.0
        if newest > stamps.get("profile", 0.0):
            tell(guarded(line_profile, vault))
            stamps["profile"] = stamp_now
    if got is not None or not over_budget():  # 清單讀到了就把句子組完（很快），不再看這裡的預算
        tell(guarded(line_missing_sources, vault))
        moved = guarded(line_moved_files, vault, told)
        if moved and not yield_to_upgrade(vault):
            tell(moved[0])
            told.extend(moved[1])
        lines, told_files = guarded(change_lines, vault, told_files) or ([], told_files)
        for line in lines:
            tell(line)
        tell(guarded(line_drift, vault), once=True)
    for line in guarded(carried_lines, vault) or []:  # 程式頁上沒照格式的字（D-299）：每行只交一次
        tell(line)
    checks = {"stamps": stamps, "told": told[-TOLD_KEEP:], "told_files": told_files[-FILES_KEEP:], "detected": detected}
    try:
        turn.set_checks(vault, session_id, checks)
    except Exception as e:  # noqa: BLE001
        log_vault(vault, e)
    return out
