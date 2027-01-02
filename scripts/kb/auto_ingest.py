"""kb auto-ingest：定時自動整理（B-821，specs/2026-12-20-定時自動整理.md）。

run 是電腦排程每 auto_ingest_minutes 分鐘跑的：快速比對沒變動就結束（不叫 claude、不花錢）；任何對話有認領中的批次、
或上一輪還在跑就跳過這輪；否則在庫裡跑 claude -p「整理一下」，環境設 WILLY_UNATTENDED=1（plan 只留不用問人的步驟、
主對話自己做到收尾，batches.unattended）。每輪有叫 claude 或跳過的記一行進 .system/local/auto-ingest.log（JSON 一行一筆，留最近 LOG_KEEP 筆）。
on／off 改 auto_ingest_minutes 並建或刪排程（預設關，第 5 點）；status 印開關與最近幾筆。
"""
import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime

from kb import inventory_cli
from kb._lib import batches, config, inventory, ledger, machine, paths, schedule
from kb._lib import sources as sources_lib
from kb._lib.io import FileLock, write_text_atomic
from kb._lib import turn as turn_lib

LOG_POSIX = ".system/local/auto-ingest.log"
LOCK_POSIX = ".system/local/auto-ingest"
LOG_KEEP = 50
KEY = "auto_ingest_minutes"
ON_MINUTES = 30  # 預設；on --minutes 可改，MIN_MINUTES～MAX_MINUTES（spec 第 5 點）
MIN_MINUTES = 10
MAX_MINUTES = 24 * 60
BAD_MINUTES = "間隔要在 10 分鐘到 24 小時之間"
RUN_LIMIT = 2 * 3600  # 秒；一輪 claude -p 最多跑這麼久
PROMPT = "整理一下"
SYSTEM = ("這是電腦排程的定時自動整理，沒有人在看、也不會有人回。先用 Skill 工具載入 wiki-with-willy:ingest，照它的步驟："
          "kb changes → kb inventory scan → kb cards todo --json，照 plan 做到完（plan 已經只留不用問人的步驟）；"
          "做卡照 carding 第二節照常 kb entity add、把名字掛上卡（記成 AI 推測）；跳過的新名字只是不替人確認名字，不是不登記、不掛。"
          "不問問題、不收件、不做文件、不改設定；整理完最後一則只寫一行：整理了幾份、跳過幾份與原因（照 cards todo 的 skipped_steps，不寫欄位名）。")
MODEL_KEY = "auto_ingest_model"  # D-594：default 不帶 --model
CHANGED = ("added", "modified", "moved", "missing")
ON_TEXT = "自動整理打開了：電腦開著時每 {m}看一次，有新檔或改過的檔就自己整理（要問你的留到下次對話）"
OFF_TEXT = "自動整理關掉了"
SCHEDULE_FAILED = "排程設不起來，自動整理不會跑；請服務人員看一下"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="action", required=True)
    for name, text in (("run", "排程跑的一輪（AI 不用跑）"), ("on", "打開"), ("off", "關掉"), ("status", "開關與最近幾輪")):
        p = subs.add_parser(name, help=text, description=text)
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        if name == "on":
            p.add_argument("--minutes", type=int, help="每幾分鐘看一次（10～1440，預設 30；改間隔就重建排程）")
        if name == "run":
            p.add_argument("--task", help=argparse.SUPPRESS)


def _log(vault, row):
    p = machine.at(vault, LOG_POSIX)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        old = []
    rows = old[-(LOG_KEEP - 1):] + [json.dumps(dict({"at": datetime.now().isoformat(timespec="seconds")}, **row),
                                               ensure_ascii=False)]
    p.write_bytes(("\n".join(rows) + "\n").encode("utf-8"))


def changes_count(vault):
    report = inventory.scan(vault, sources_lib.load(vault), quick=True)
    return {k: len(report[k]) for k in CHANGED if report[k]}


JUST_TOUCHED = "檔案剛改過，下一輪再整理"


def _nothing_but_just_touched(vault):
    """D-638 裁定 6：新變動全是剛改過、這輪本來就不做的檔，清冊也沒有別的待做；叫了 Claude 也沒事做。
    還有別的變動、或判斷不出來都回 False（照舊叫，寧可多花一次也不漏做）。"""
    from kb._lib import cards
    try:
        minutes = config.get(vault, "auto_ingest_quiet_minutes")
        if minutes <= 0:
            return False
        src = sources_lib.load(vault)
        report = inventory.scan(vault, src, quick=True)
        uris = report["added"] + report["modified"]
        if report["incomplete"] or report["moved"] or report["missing"] or not uris:
            return False
        if not all(cards._still_writing(vault, src, {"locations": [{"uri": u}]}, minutes) for u in uris):
            return False
        return not _measure(vault)[0]  # 不記進 seen：這輪沒做事，不能把日程上「上次沒跑完」標成處理好了
    except Exception:  # noqa: BLE001  判斷不出來照舊叫
        return False


EXTRA_ENV = "WILLY_AUTO_CLAUDE_ARGS"  # 開發測試用：JSON 清單接在 claude 參數後（例如 --plugin-dir 指到工作樹）


def _extra():
    try:
        got = json.loads(os.environ.get(EXTRA_ENV) or "[]")
    except ValueError:
        return []
    return [str(x) for x in got] if isinstance(got, list) else []


def _claude(vault):
    model = config.get(vault, MODEL_KEY)
    return dict(_call(vault, [] if model == "default" else ["--model", model]), model=model)


def _call(vault, model_args):
    from kb._lib import web_chat
    exe = web_chat.find_claude()
    if not exe:
        return {"result": "no_claude"}
    env = dict(os.environ, **{batches.UNATTENDED_ENV: "1"})
    start = time.monotonic()
    try:
        r = subprocess.run([exe, "-p", PROMPT, "--append-system-prompt", SYSTEM, "--permission-mode", "auto",
                            "--output-format", "json"] + model_args + _extra(), cwd=str(vault), env=env, capture_output=True,
                           timeout=RUN_LIMIT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"result": "timeout", "seconds": RUN_LIMIT}
    row = {"result": "ran", "exit": r.returncode, "seconds": round(time.monotonic() - start)}
    try:
        out = json.loads(r.stdout.decode("utf-8", "replace"))
        row.update(cost_usd=out.get("total_cost_usd"), said=str(out.get("result") or "")[-300:])
    except ValueError:
        row["said"] = (r.stdout or r.stderr or b"").decode("utf-8", "replace")[-300:]
    return row


NO_PROGRESS = "上一輪沒進展"
RETRY_DAY = "隔一天再試"
RETRY_AFTER = 24 * 3600  # 秒；沒進展卡超過這麼久放一輪照跑（裁定 7）


def _version():
    return str((paths.read_manifest() or {}).get("version", ""))


def _pending(vault):
    return _measure(vault)[0]


def _measure_into(vault, seen):
    """_measure，跳過的步驟順手記進 seen 給這輪結束寫日程用（裁定 10）。"""
    n, kinds, skipped = _measure(vault)
    seen["skipped"] = skipped
    return n, kinds


def _measure(vault):
    """回 (份數, 算到的步驟種類排序清單, skipped_steps)；裁定 9 補充：前後種類不同的那輪不當基準。
    無人模式 plan 各步 items 加總（裁定 3：collect＋plan.build，不叫 cards.todo，它的 _restore_pdf 會開回合寫待處理）。"""
    from kb._lib import cards, plan
    old = os.environ.get(batches.UNATTENDED_ENV)
    os.environ[batches.UNATTENDED_ENV] = "1"
    try:
        got = plan.build(cards.collect(vault, sources_lib.load(vault)), vault, config)
    finally:
        if old is None:
            os.environ.pop(batches.UNATTENDED_ENV, None)
        else:
            os.environ[batches.UNATTENDED_ENV] = old
    steps = [s for s in got["plan"] if s["items"]]
    return sum(s["items"] for s in steps), sorted({s["step"] for s in steps}), got.get("skipped_steps") or []


def _rows(vault):
    """log 讀成清單；讀不到或某行壞了，從壞的那行之後算。"""
    try:
        lines = machine.at(vault, LOG_POSIX).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            rows = []
    return rows


def _baseline(vault, n):
    """防白燒錢：最近一筆有叫 claude 的 log 是 pending 觸發、ran 且 exit 0（裁定 6，失敗那輪不當基準）、同一版外掛記的
    （裁定 7：沒 ver 或不同版不當基準），同一輪前後比沒少（after >= before）且這輪 pending 還等於它的 after，回那筆；否則 None。
    裁定 9：比同一輪同一算法的 before／after，不拿上一輪的數比這一輪（plan 加總會大起大落）；沒 before／after 的舊筆不當基準。
    skip 的筆（沒進展、有對話在整理、上一輪還在跑）跳過，不然跳一輪、叫一輪，隔輪白燒一次。"""
    for row in reversed(_rows(vault)):
        if row.get("result") == "skip":
            continue
        before, after = row.get("before"), row.get("after")
        if (row.get("result") == "ran" and row.get("exit") == 0 and "changes" not in row
                and isinstance(before, int) and isinstance(after, int) and row.get("ver") == _version()
                and after >= before and n == after and row.get("before_kinds") == row.get("after_kinds")):
            return row
        return None
    return None


def _stuck(vault, n):
    return _baseline(vault, n) is not None


def _over_a_day(row):
    """基準那輪過了 RETRY_AFTER 嗎（沒進展的 skip 從它之後開始；時間讀不懂當沒過）。"""
    try:
        return (datetime.now() - datetime.fromisoformat(str(row.get("at")))).total_seconds() > RETRY_AFTER
    except ValueError:
        return False


NOT_INGEST_HERE = "不是整理台"
NOT_INGEST_ON = "這台不是整理台（整理交給「{name}」那台），自動整理只在那台開；要換整理台說「這台當整理台」"


def _once(vault):
    """升級後做一次的項目還沒做完（runner.ONCE）：背景開健檢去做、不等它。沒有新檔的伺服器不會叫 claude，等不到開場那次。
    做完就不再叫：平常的健檢照舊只由開場開。"""
    try:
        from kb.lint import runner, state
        from kb.lint.checks import excel_misread
        excel_misread.refresh(vault)
        if runner.once_waiting(vault, state.load(vault)):
            runner.opening(vault)
    except Exception as e:  # noqa: BLE001  做不了不擋整理
        ledger.log_error(vault, f"自動整理開不了健檢：{type(e).__name__}: {str(e)[:200]}", source="auto-ingest")


def run_once(vault):
    """一輪；回寫進 log 的那筆，沒變動回 None（不記，第 4 點）。"""
    if config.get(vault, KEY) <= 0:
        return None
    if not config.ingest_here(vault):  # D-603：整理台關著時別台不代整理；同樣的 skip 已記過就不再記
        last = _rows(vault)[-1:]
        return None if last and last[0].get("why") == NOT_INGEST_HERE else {"result": "skip", "why": NOT_INGEST_HERE}
    _once(vault)
    where = machine.at(vault, LOCK_POSIX)
    where.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(where, timeout=0, stale=RUN_LIMIT + 600)
    try:
        lock.__enter__()
    except TimeoutError:
        return {"result": "skip", "why": "上一輪還在跑"}
    try:
        seen = {}
        row = _round(vault, seen)
        lines = _problems(vault, row, seen)
        if lines is not None:
            done = _tell(vault, lines, seen.get("keys"))
            if row is not None and done:
                row["agenda"] = done  # 裁定 10：log 記這輪對日程做了什麼（added／updated／done／failed）
        if not _page(vault, row, seen, lines) and row is not None:
            row["page"] = "failed"
        return row
    finally:
        lock.__exit__(None, None, None)


def _round(vault, seen):
    """run_once 鎖裡的那一輪；量過清冊就把跳過的步驟記進 seen["skipped"]，沒進展記 seen["stuck"]。"""
    from kb._lib import build
    if build.active(vault):  # 建置的對話還在做（D-650）：不量清冊，跳過；同一件事連著只記一筆
        seen["busy"] = True
        last = _rows(vault)[-1:]
        return None if last and last[0].get("why") == BUILDING else {"result": "skip", "why": BUILDING}
    retry = False
    changed = changes_count(vault)
    if changed:
        got = {"changes": changed}
    else:  # 裁定 1（D-597）：沒新變動也接著做清冊裡還沒做成卡的
        n, kinds = _measure_into(vault, seen)
        if not n:
            return None
        base = _baseline(vault, n)
        retry = base is not None and _over_a_day(base)  # 裁定 7：卡超過一天放一輪，免得任何原因卡死
        if base is not None and not retry:  # 同樣的沒進展已經記過就不再記（裁定 5，免得 LOG_KEEP 擠掉基準那筆 ran）
            seen["stuck"] = n
            last = _rows(vault)[-1:]
            if last and last[0].get("why") == NO_PROGRESS and last[0].get("pending") == n:
                return None
            return {"result": "skip", "why": NO_PROGRESS, "pending": n}
        got = {"pending": n, "before_kinds": kinds}
    if batches.busy_any(vault):
        seen["busy"] = True  # 有對話在整理：日程不動（review，不把上一輪記的失敗標完成）
        return dict({"result": "skip", "why": "有對話正在整理"}, **got)
    if changed and _nothing_but_just_touched(vault):
        return dict({"result": "skip", "why": JUST_TOUCHED}, **got)
    row = dict(_claude(vault), **got)
    if row.get("result") == "ran":
        row["ver"] = _version()  # 裁定 7：沒進展的基準只認同版記的
        if "pending" in got:  # 裁定 9：同一輪前後用同一算法再算一次；pending 留 after 給舊的讀者
            row["before"] = got["pending"]
            try:
                row["after"], row["after_kinds"] = _measure_into(vault, seen)
                row["pending"] = row["after"]
            except Exception:  # noqa: BLE001  算不出來就不當基準，下一輪照叫
                pass
    if "changes" in got:  # 有變動那輪沒量過：跑完量一次，日程才知道還有什麼要人（裁定 10）
        try:
            _measure_into(vault, seen)
        except Exception:  # noqa: BLE001  量不到就只記失敗那類
            pass
    if retry:
        row["why"] = RETRY_DAY
    return row


BUILDING = "建置的對話還在做"
AGENDA_TITLE = "自動整理有事要你處理"  # 裁定 10（D-606）：當天一條，主管每天看日程
SAY = "跟我說「整理一下」"
FAILED = {"timeout": "逾時，跑超過 {h} 小時", "no_claude": "這台找不到 claude"}


def _desk(vault):
    """設定的整理台給人看的名字；沒設（單機）回 None。#116 的 config.ingest_machine 還沒合進來時當沒設。"""
    from kb._lib import config
    got = getattr(config, "ingest_machine", None)
    try:
        folder = got(vault) if got else None
    except Exception:  # noqa: BLE001  讀不到當沒設：照單機的字
        return None
    if not folder:
        return None
    label = getattr(config, "machine_label", None)
    return label(folder) if label else folder


def _there(desk, text):
    """#116 裁定 7 丙：有整理台時要到那台的對話才處理得了。"""
    return f"到整理台（{desk}）的對話{text}" if desk else text


def _say(step, n, desk=None):
    from kb._lib import plan
    if step == plan.NAMES and desk:  # 新名字在哪台都問得到（裁定 7 甲）
        return f"在你自己的電腦{SAY}，我會問你"
    return _there(desk, {plan.NAMES: f"{SAY}我會問你這 {n} 個新名字", plan.UNLOCK_STEP: f"{SAY}我會問你這 {n} 份密碼檔怎麼開",
                         "cards": f"{SAY}我在對話裡做這 {n} 份", plan.RESUME: f"跟我說「接著整理」我會把停下的 {n} 份做完"}.get(
        step, f"{SAY}我會在對話裡處理"))


ENCRYPTED = "有密碼"  # 同 convert.KIND_REASONS["encrypted"] 記的 reason
_NAME = re.compile(r"^「(.*?)」(?:（.*）)?(?:讀不到|不見了)$", re.S)  # pending.file_label：「檔名」（資料夾）讀不到／不見了


def _file_name(text):
    got = _NAME.match(str(text or ""))
    return got.group(1) if got else text


def _pdf(item):
    return str(_file_name(item.get("text")) or "").lower().endswith(".pdf")


def _unreadable(vault, desk, unlock_listed=False, keys=None):
    """這台待處理沒結的讀不到，照原因各一行（#116 裁定 7 乙），再原檔不見一行（情境修整 丙）；待處理讀不到就不列。
    unlock 那步已列（授權過種類時就是待處理所有有密碼的 PDF，plan.locked_same_kind）就不再列那些 PDF（review）。
    keys：每行的種類與每份的待處理編號，給勾掉後比有沒有新的（丙補）。"""
    from kb._lib import pending
    keys = set() if keys is None else keys
    try:
        opened = [i for i in pending.load(vault)["items"] if i.get("status") == "open"]
    except Exception as e:  # noqa: BLE001
        ledger.log_error(vault, f"自動整理讀不到待處理：{type(e).__name__}: {e}", source="auto_ingest")
        keys.add(PARTIAL)  # 這輪的 keys 不全：不存、不拿來重開（review）
        return []
    hidden = [i for i in opened if i.get("kind") == "unreadable" and unlock_listed
              and str(i.get("reason") or "").startswith(ENCRYPTED) and _pdf(i)]
    keys.update(f"pending:{i.get('id')}" for i in hidden)  # unlock 那步列的 PDF 不重列，但新的一份照樣算新（review）
    items = [i for i in opened if i.get("kind") == "unreadable" and i not in hidden]
    gone = [i for i in opened if i.get("kind") == "missing_file"]
    groups = {}
    for i in items:
        reason = str(i.get("reason") or "原因不明")
        if reason == ENCRYPTED and not _pdf(i):  # Word／Excel 給密碼也開不了（D-182）
            reason = f"{ENCRYPTED}的 Word／Excel"
        groups.setdefault(reason, []).append(i)
    lines = []
    for reason, got in groups.items():
        ex = [_clean(vault, _file_name(i.get("text"))) for i in got[:3]]
        if reason == ENCRYPTED:
            how = "把密碼拿掉再放一次，或" + (_there(desk, f"說{SAY[3:]}") if desk else f"{SAY}我會問你密碼")
        elif reason.startswith(ENCRYPTED):
            how = "把密碼拿掉再放一次"
        else:
            how = _there(desk, f"{SAY}我在對話裡看怎麼處理")
        lines.append(f"- 讀不到（{_clean(vault, reason)}）：{len(got)} 份（例：{'、'.join(ex)}）。{how}")
        keys.update([f"unreadable:{reason}"] + [f"pending:{i.get('id')}" for i in got])
    if gone:
        ex = [_clean(vault, _file_name(i.get("text"))) for i in gone[:3]]
        how = (f"到整理台（{desk}）的對話說{SAY[3:]}確認要不要拿掉卡" if desk else f"{SAY}我會問你要不要拿掉卡")
        lines.append(f"- 原檔不見：{len(gone)} 份（例：{'、'.join(ex)}），等人確認。{how}")
        keys.update(["missing"] + [f"pending:{i.get('id')}" for i in gone])
    return lines


EXAMPLE_MAX = 80  # 測試 low：檔名、實體名進日程與頁前最長幾字
_WIKI_LINK = re.compile(r"\[\[([^\]|]*)(?:\|[^\]]*)?\]\]")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def _clean(vault, name):
    """舉例的名字：換行與連續空白變一格、Markdown 圖與連結只留字、遮存值與憑證（同工作日誌 journal._mask），再截 EXAMPLE_MAX。"""
    from kb._lib import journal
    text = " ".join(str(name or "").split())
    text = _MD_LINK.sub(r"\1", _WIKI_LINK.sub(r"\1", text))
    text = journal._mask(text, vault)
    return text if len(text) <= EXAMPLE_MAX else text[:EXAMPLE_MAX - 1] + "…"


def _problems(vault, row, seen):
    """這輪要人處理的事，一項一行；這輪沒量過清冊也沒失敗（鎖住、有對話在整理、關著）回 None＝日程不動。"""
    if seen.get("busy"):
        return None
    from kb._lib import plan
    lines, desk, keys = [], _desk(vault), set()
    seen["keys"] = keys
    for s in seen.get("skipped") or []:
        if s.get("n"):
            ex = [_clean(vault, x) for x in (s.get("examples") or [])[:3]]
            keys.update([f"step:{s.get('step')}"] + [f"step:{s.get('step')}:{x}" for x in (s.get("ids") or ex)])
            why, unit = str(s.get("why") or ""), "份"
            if s.get("step") == plan.NAMES:  # 日程與頁那行只要「新名字要你確認：N 個」，括號裡是給 AI 看的（丙補二）
                why, unit = why.split("（")[0], "個"
            lines.append(f"- {why}：{s['n']} {unit}" + (f"（例：{'、'.join(ex[:3])}）" if ex else "") + f"。{_say(s.get('step'), s['n'], desk)}")
    result = (row or {}).get("result")
    if result == "ran" and row.get("exit") != 0:
        keys.add("exit")
        lines.append(f"- 這輪自動整理沒跑完（exit {row.get('exit')}）。{_there(desk, SAY)}我在對話裡重跑一次")
    elif result in FAILED:
        keys.add(f"failed:{result}")
        lines.append(f"- 這輪自動整理沒跑完（{FAILED[result].format(h=RUN_LIMIT // 3600)}）。請服務人員看一下")
    if "stuck" in seen:  # 沒進展是同一批檔，不算勾掉後新的（review）
        lines.append(f"- {NO_PROGRESS}：還有 {seen['stuck']} 份沒動。{_there(desk, SAY)}我在對話裡看卡在哪")
    if "skipped" in seen:  # 量過清冊那輪才看待處理，沒量的輪照舊不動日程
        lines += _unreadable(vault, desk, any(s.get("step") == plan.UNLOCK_STEP and s.get("n") for s in seen["skipped"] or []), keys)
    if not lines and "skipped" not in seen:
        return None
    return lines


PAGE_POSIX = "系統/自動整理.md"  # 裁定 10 補充：這台的夾（machine.at 換成 系統/<這台>/自動整理.md），Duet 每天讀
PAGE_NOTHING = "目前沒有要處理的"


def _outcome(row, seen):
    """上一輪的結果一句話；同樣的沒進展不再記 log（row 是 None）那輪照寫沒進展（review）。"""
    if row is None:
        return f"跳過：{NO_PROGRESS}" if "stuck" in seen else "沒有要整理的"
    result = row.get("result")
    if result == "ran":
        return "整理完成" if row.get("exit") == 0 else f"沒跑完（exit {row.get('exit')}）"
    if result in FAILED:
        return f"沒跑完（{FAILED[result].format(h=RUN_LIMIT // 3600)}）"
    return f"跳過：{row.get('why') or result}"


PAGE_SECTION = "## 今天要你處理的\n\n"


def _page(vault, row, seen, lines):
    """每輪結束整份重寫：上一輪時間與結果、這輪的問題（_problems 的行，跟日程那條勾了沒無關，#116 裁定 8）或「目前沒有要處理的」。
    這輪沒量過（lines 是 None）：問題段留上一輪的。
    程式自己的頁：不經 renders（手改下一輪就蓋掉，不當她說的話）；寫不進去記 hook-errors、回 False，不讓整輪失敗。"""
    try:
        target = machine.at(vault, PAGE_POSIX)
        if lines is None:
            try:
                old = target.read_text(encoding="utf-8")
            except OSError:
                old = ""
            body = old.split(PAGE_SECTION, 1)[1] if PAGE_SECTION in old else f"{PAGE_NOTHING}\n"
        else:
            body = ("\n".join(lines) or PAGE_NOTHING) + "\n"
        text = f"# 自動整理\n\n上一輪：{datetime.now():%Y-%m-%d %H:%M}，{_outcome(row, seen)}\n\n{PAGE_SECTION}{body}"
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, text)
        return True
    except Exception as e:  # noqa: BLE001
        ledger.log_error(vault, f"自動整理寫 {PAGE_POSIX} 失敗：{type(e).__name__}: {str(e)[:200]}", source="auto-ingest")
        return False


def _closed_by_program(it):
    """最後一次改狀態是自動整理自己的回合（代號尾 -auto）改的嗎；網頁、Obsidian、Duet、終端機打勾也記 by=program，
    看回合才分得出來（測試 medium），那些都算人結掉的。"""
    for h in reversed(it.get("history") or []):
        if str(h.get("change", "")).startswith("status "):
            return str(h.get("turn") or "").endswith("-" + turn_lib.VIA_SOURCES["auto"])
    return False


PARTIAL = "?"  # keys 裡有這個＝這輪讀不全
TOLD_POSIX = ".system/local/auto-ingest-told.json"  # 丙補：今天那條最後一次寫進去的問題（keys），勾掉後比有沒有新的


def _told(vault, today):
    try:
        got = json.loads(machine.at(vault, TOLD_POSIX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return set(got.get("keys") or []) if isinstance(got, dict) and got.get("date") == today else None


def _remember(vault, today, keys):
    if keys is not None and PARTIAL in keys:
        return
    target = machine.at(vault, TOLD_POSIX)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, json.dumps({"date": today, "keys": sorted(keys or [])}, ensure_ascii=False))


def _tell(vault, lines, keys=None):
    """裁定 10：當天那條日程（同標題、同日期）有問題就新增或更新內文，沒問題就標完成；走 kb agenda add 同一條路。
    寫不進去不讓整輪失敗：記 hook-errors，回 failed。回 added／updated／done，沒動回 None。"""
    from kb._lib import turn
    try:
        with turn.via(vault, "auto"):  # 自己的回合：不碰 current.json、不掛進正在回答的那句（裁定 10 第 3 點）
            return _tell_in(vault, lines, keys)
    except Exception as e:  # noqa: BLE001
        ledger.log_error(vault, f"自動整理寫日程失敗：{type(e).__name__}: {str(e)[:200]}", source="auto-ingest")
        return "failed"


def _tell_in(vault, lines, keys=None):
    from kb._lib import agenda, turn
    today = datetime.now().date().isoformat()
    items = agenda.load(vault)["items"]
    mine = [i for i in items if i.get("text") == AGENDA_TITLE and i.get("date") == today]
    old = [i for i in items if i.get("text") == AGENDA_TITLE and str(i.get("date") or "") < today and i.get("status") == "open"]
    for it in old:  # #116 裁定 7 測試後：前幾天還開著的內文過期，一併標完成（人勾掉的不是 open，不動）
        agenda.set_status(vault, it["id"], "done", turn.current(vault)["turn"], by="program")
    if not lines:
        if keys is not None and PARTIAL in keys:
            return "done" if old else None  # 待處理讀不到那輪不當作沒事（review）
        todo = [i for i in mine if i.get("status") == "open"]
        if not todo:
            return "done" if old else None
        tid = turn.current(vault)["turn"]
        for it in todo:
            agenda.set_status(vault, it["id"], "done", tid, by="program")
        return "done"
    note = "\n".join(lines)
    if len(note) > agenda.NOTE_MAX:
        note = note[:agenda.NOTE_MAX - 1] + "…"
    tid = turn.current(vault)["turn"]
    if not mine:
        agenda.add(vault, "reminder", today, AGENDA_TITLE, [], tid, note=note)
        _remember(vault, today, keys)
        return "added"
    it = mine[0]
    if it.get("status") != "open" and not _closed_by_program(it):
        told = _told(vault, today)  # 人勾掉的：只有勾掉時沒有的問題才重開（丙補）；沒記錄的照舊不重開
        if told is None or PARTIAL in (keys or ()) or not (set(keys or []) - told):
            return None
    elif it.get("status") == "open" and it.get("note") == note:
        _remember(vault, today, keys)
        return None
    if it.get("status") != "open":
        agenda.set_status(vault, it["id"], "open", tid, by="program")
    if it.get("note") != note:
        agenda.edit(vault, it["id"], tid, by="program", note=note)
    _remember(vault, today, keys)
    return "updated"


def _run(vault):
    try:
        row = run_once(vault)
        if row:
            _log(vault, row)
    except Exception as e:  # noqa: BLE001  排程跑的，沒人看得到輸出
        ledger.log_error(vault, f"自動整理沒跑完：{type(e).__name__}: {str(e)[:200]}", source="auto-ingest")
    return 0


def can(vault):
    """建置要不要問自動整理（D-637）：Windows（排程才建得起來）、這台負責整理、找得到 claude 都符合才 True。
    vault 還沒建給 None。"""
    from kb._lib import web_chat
    return schedule.WINDOWS and (vault is None or config.ingest_here(vault)) and web_chat.find_claude() is not None


def switch(vault, minutes):
    """改 auto_ingest_minutes 並建或刪排程，不印；回 (exit code, 給她看的那句)。建置的 done finish 也用（D-637）。"""
    import contextlib
    import io
    from kb import config_cli, journal_cli
    with contextlib.redirect_stdout(io.StringIO()) as said:
        code = config_cli._set(vault, KEY, str(minutes), False, journal_cli.in_conversation(vault))
    if code:
        return code, said.getvalue().strip()
    got = schedule.ensure_auto(vault)
    if minutes and got == "failed":
        return 1, SCHEDULE_FAILED
    return 0, on_text(minutes) if minutes else OFF_TEXT


def _switch(vault, minutes):
    code, line = switch(vault, minutes)
    print(line)
    return code


def on_text(minutes):
    return ON_TEXT.format(m=_every(minutes))


def _every(minutes):
    return f"{minutes // 60} 小時" if minutes % 60 == 0 else f"{minutes} 分鐘"


def _status(vault):
    m = config.get(vault, KEY)
    print(f"自動整理：{'每 ' + _every(m) if m > 0 else '關'}；模型：{config.CHOICES[MODEL_KEY][config.get(vault, MODEL_KEY)]}")
    try:
        rows = machine.at(vault, LOG_POSIX).read_text(encoding="utf-8").splitlines()[-5:]
    except OSError:
        rows = []
    for line in rows:
        print("- " + line)
    return 0


def run(args):
    vault = inventory_cli.find_vault(args)
    if vault is None:
        if args.action == "run":
            schedule.forget(getattr(args, "task", None))
            return 0
        print(inventory_cli.NOT_IN_VAULT)
        return 3
    if args.action == "run":
        return _run(vault)
    if args.action == "status":
        return _status(vault)
    if args.action == "off":
        return _switch(vault, 0)
    ni = config.not_ingest_machine(vault)
    if ni:
        print(NOT_INGEST_ON.format(name=ni["machine"]))
        return 3
    minutes = args.minutes if args.minutes is not None else (config.get(vault, KEY) or ON_MINUTES)
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        print(BAD_MINUTES)
        return 3
    return _switch(vault, minutes)
