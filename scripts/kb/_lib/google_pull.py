"""Google 上的打勾、新增、修改寫回日程（D-582，#101）。

外部的同步程式把客戶在 Google 上做的事寫成同一個資料夾裡的三份清單（google-打勾.json、google-新增.json、google-變動.json），
這裡只取 repo 等於這個庫代號（env 的 google_key）的那幾筆，一律經 kb agenda 寫入（同一套規則：私人件、留言作者、拒絕）。
一筆只寫一次：帳本 .system/local/google-pull.json 記著（willy 拒絕的也記、不重試；等不到鎖的不記，下一輪再試）。
拒絕回報 google-回寫結果-<代號>.json（7 天內拒絕的 [{key, why, at}]）給同步程式改回 willy 的版本。
第一次 pull（還沒有帳本）把舊帳本（預設 ~/.willy-google/打勾已寫.json）裡這個代號的那幾筆搬過來。
沒設 google 的庫什麼都不讀、不寫（驗收 9）。
日曆新增的事件帶負責人（D-589，#107）：建立者信箱查對照表 .system/google-who.json（跟著庫走、進 git，全隊同一份；kb google who 設），
對到成員就加 --owner；沒對到照舊加進來，結果多一句「負責人沒對到：<信箱>」，kb google status 從帳本近 7 天的結果列出來。
"""
import contextlib
import datetime
import io
import json
import re
from pathlib import Path

from kb._lib import env, people
from kb._lib.io import FileLock, write_json_atomic
from kb._lib import machine

LEDGER_REL = Path(".system") / "local" / "google-pull.json"
TICKS, NEWS, CHANGES = "google-打勾.json", "google-新增.json", "google-變動.json"
RESULT = "google-回寫結果-{key}.json"
LEGACY = Path.home() / ".willy-google" / "打勾已寫.json"
SCHEMA = 1
REJECTED = "willy 沒收："
LOCK_BUSY = "等不到鎖"
BROKEN = "Google 收件的紀錄壞了，已先停收；跟服務人員說"
BROKEN_KEY = "google-pull-ledger-broken"
EDIT_FLAGS = {"--text", "--date", "--start", "--time", "--end-time", "--owner"}
KEEP_DAYS = 7
DELETED_WHY = "在 Google 刪掉了，等你確認"
WHO_REL = Path(".system") / "google-who.json"  # {"schema": 1, "who": {信箱（小寫）: 成員名字}}
WHO_BROKEN = f"對照表讀不了（{WHO_REL.as_posix()}），先修好或從 git 還原"
NO_OWNER = "，負責人沒對到："
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+", re.ASCII)
_CREATOR = re.compile(r"建立者[^\w@]*(" + EMAIL.pattern + ")", re.ASCII)
_NO_OWNER = re.compile(re.escape(NO_OWNER) + r"([^\s，]+)")
DELETED_CHECK = "google-deleted"  # 不用 "google"：帳本壞了那件關掉時不連帶關掉這些（_clear_broken）


def configured(vault):
    """(資料夾, 代號)；沒設、設一半回 None。"""
    d, k = env.google_dir(vault), env.google_key(vault)
    return (Path(d), k) if d and k else None


def ledger_path(vault):
    return machine.at(vault, LEDGER_REL)


def _now():
    return f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}"


def run_agenda(vault, args):
    """在這個行程裡跑 kb agenda <args>：(exit code, 輸出)。"""
    from kb import cli
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = cli.main(["agenda", *args, "--vault", str(vault)])
        except SystemExit as e:  # argparse 擋下的
            code = e.code if isinstance(e.code, int) else 2
    return code or 0, buf.getvalue().strip()


def read_list(path):
    """檔還沒有、或寫到一半：當成空的，下一輪再試。"""
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []


def _readable(path):
    """清單讀得到、是一張表（空的也算）；讀不到、寫到一半回 False。"""
    try:
        return isinstance(json.loads(Path(path).read_text(encoding="utf-8")), list)
    except (OSError, ValueError):
        return False


def _result(code, msg, ok):
    """None＝等不到鎖，不記帳本、下一輪再試。"""
    if code == 0:
        return ok
    if LOCK_BUSY in msg:
        return None
    return REJECTED + msg[-300:]


def _record(done, out, key, result, text):
    if result is None:
        return
    done[key] = {"時間": _now(), "結果": result, "內容": text or ""}
    out.append((key, result))


def collect(vault, key, ticks, done, run=run_agenda):
    """打勾：還開著的記成完成（子項勾起來）。"""
    out = []
    for t in ticks:
        if t.get("repo") != key or not t.get("id"):
            continue
        k = "/".join(x for x in (t["repo"], t["id"], t.get("sub")) if x) + "@" + str(t.get("at", ""))
        if k in done:
            continue
        code, msg = run(vault, ["check", "done", t["id"], t["sub"]] if t.get("sub") else ["done", t["id"]])
        _record(done, out, k, _result(code, msg, "已寫進 willy"), t.get("text"))
    return out


def _kind(n):
    if n.get("kind") in ("到期", "提醒", "會議") or (n.get("kind") == "期間" and n.get("start")):
        return n["kind"]
    if n.get("type") == "event":
        return "期間" if n.get("start") else "會議"
    return "到期" if n.get("date") else "提醒"


class WhoBroken(ValueError):
    """對照表在但讀不了（JSON 壞、合併衝突標記、形狀不對）：不能覆寫，會把別人設的弄丟（裁定 9）。"""


def who_strict(vault):
    """信箱 → 名字的對照表（信箱小寫）；還沒有回 {}，讀不了丟 WhoBroken。"""
    p = Path(vault) / WHO_REL
    if not p.exists():
        return {}
    try:
        got = json.loads(p.read_text(encoding="utf-8")).get("who")
    except (OSError, ValueError, AttributeError) as e:
        raise WhoBroken(WHO_BROKEN) from e
    if not isinstance(got, dict):
        raise WhoBroken(WHO_BROKEN)
    return {k.lower(): v for k, v in got.items() if isinstance(k, str) and isinstance(v, str)}


def who(vault):
    """收新增用：讀不了當沒有表（負責人留空），不讓整輪失敗。"""
    try:
        return who_strict(vault)
    except WhoBroken:
        return {}


def who_change(vault, email, name=None):
    """設一筆（name 給了）或拿掉一筆；回改完的表，要拿掉的不在表裡回 None；表讀不了丟 WhoBroken、不覆寫。"""
    p = Path(vault) / WHO_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p):
        table = who_strict(vault)
        if name is None and email.lower() not in table:
            return None
        if name is None:
            del table[email.lower()]
        else:
            table[email.lower()] = name
        write_json_atomic(p, {"schema": SCHEMA, "who": dict(sorted(table.items()))})
    return table


def creator(n):
    """日曆事件的建立者信箱（小寫）：有 creator 欄用它，沒有從 note 的「建立者 <信箱>」取；Tasks 的、沒寫的回 None。"""
    if n.get("type") != "event":
        return None
    got = n.get("creator")
    m = EMAIL.search(got) if isinstance(got, str) else None  # 「名字 <信箱>」只取信箱
    m = m or _CREATOR.search(str(n.get("note") or ""))
    return m.group(m.lastindex or 0).lower() if m else None


def owner_of(vault, email, table=None):
    """信箱 → 成員正名；不在表裡、對到的名字已不是成員回 None。"""
    name = (who(vault) if table is None else table).get(email)
    return people.member_of(vault, name) if name else None


def unmatched(vault, done, days=KEEP_DAYS):
    """帳本近 7 天「負責人沒對到」的信箱裡，現在還對不到的（不另存）。"""
    since = f"{datetime.datetime.now() - datetime.timedelta(days=days):%Y-%m-%d %H:%M:%S}"
    table, out = who(vault), []
    for k, v in done.items():
        m = _NO_OWNER.search(str(v.get("結果", ""))) if k.startswith("新增/") and isinstance(v, dict) else None
        if m and str(v.get("時間", "")) >= since and m.group(1) not in out and not owner_of(vault, m.group(1), table):
            out.append(m.group(1))
    return sorted(out)


def add_new(vault, key, news, done, run=run_agenda, today=None):
    """Google 上新增的加進日程，記下 Google 編號（agenda ref --sys google）；日曆事件的負責人＝建立者（對照表對得到才帶）。"""
    out = []
    table = who(vault) if people.multi(vault) else None  # 單人庫沒有負責人欄：照舊
    for n in news:
        if n.get("repo") != key or not n.get("gid") or not n.get("title"):
            continue
        k = "新增/" + n["gid"]
        if k in done:
            continue
        args = ["add", "--kind=" + _kind(n), "--date=" + (n.get("date") or today or f"{datetime.date.today()}"), "--text=" + n["title"]]
        args += [f"--{flag.replace('_', '-')}={n[flag]}" for flag in ("start", "time", "end_time", "note") if n.get(flag)]  # 寫成 = 的：- 開頭的字不會被當成旗標；end_time：B-814 裁定 1
        email = creator(n) if table is not None else None
        owner = owner_of(vault, email, table) if email else None
        if owner:
            args.append("--owner=" + owner)
        missed = NO_OWNER + email if email and not owner else ""
        code, msg = run(vault, args + ["--json"])
        if code and owner and LOCK_BUSY not in msg:  # 帶負責人被拒（名字 agenda 不收）：不帶再加一次，當沒對到
            code, msg = run(vault, args[:-1] + ["--json"])
            missed = NO_OWNER + email
        aid = _added_id(msg) if code == 0 else None
        if code:
            result = _result(code, msg, "")
        elif not aid:
            result = "已加進 willy" + missed + "，但讀不到編號、單號沒記上：" + msg[-200:]  # 加了就不能當沒收（Google 會被改回去）
        else:
            code, msg2 = run(vault, ["ref", aid, "--sys", "google", "--key=" + n["gid"]])
            result = f"已加進 willy {aid}" + missed + ("" if code == 0 else "，但單號沒記上：" + msg2[-200:])
        _record(done, out, k, result, n.get("title"))
    return out


def _added_id(msg):
    """agenda add --json 印的那行裡的編號；讀不到回 None。"""
    for line in reversed(msg.splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        aid = got.get("item", {}).get("id") if isinstance(got, dict) and isinstance(got.get("item"), dict) else None
        if isinstance(aid, str) and aid:
            return aid
    return None


def ckey(c):
    """跟同步程式那邊的鍵一樣：庫|日程|子項|動作|欄位|值|指紋。"""
    return "|".join(str(c.get(k) or "") for k in ("repo", "id", "sub", "op", "flag", "value", "fp"))


def _change_args(c):
    op, sub, where = c.get("op"), c.get("sub") or "", c.get("where") or ""
    if op == "edit" and c.get("flag") in EDIT_FLAGS and c.get("value") is not None:
        return (["edit", c["id"], f"{c['flag']}={c['value']}"],
                f"在 Google {where} 改了{c.get('what', '')}：{c.get('old', '')} → {c['value']}")
    if op == "done":
        return ["done", c["id"]], f"在 Google {where} 打勾完成"
    if op == "reopen":
        return ["reopen", c["id"]], f"在 Google {where or 'Tasks'} 取消打勾，重開"
    if op == "undo" and sub:
        return ["check", "undo", c["id"], sub], "在 Google Tasks 取消子項目打勾"
    return None, None


def apply_changes(vault, key, changes, done, run=run_agenda):
    """Google 上改、刪、取消打勾的寫進日程，成功的加一則留言記改了什麼。"""
    out = []
    for c in changes:
        if c.get("repo") != key or not c.get("id"):
            continue
        k = "變動|" + ckey(c)
        if k in done:
            continue
        if c.get("op") == "cancel":  # D-585：不取消，回報拒絕（同步程式把事件補回）、開待處理問她
            _record(done, out, k, _ask_deleted(vault, c), c.get("text"))
            continue
        args, note = _change_args(c)
        if not args:
            _record(done, out, k, "沒寫：看不懂這個改動", c.get("text"))
            continue
        code, msg = run(vault, args)
        result = _result(code, msg, "已寫進 willy")
        if code == 0:
            run(vault, ["comment", c["id"], (note + (f"（改的人 {c['by']}）" if c.get("by") else ""))[:500]])
        _record(done, out, k, result, c.get("text"))
    return out


def _ask_deleted(vault, c):
    """「在 Google 〇〇刪掉了」一件待處理，結果「取消」「留著」各帶指令；回帳本的結果。
    willy 找不到那件：拒絕、不開件；已經不是開著的：兩邊一致、不開件；待處理記不了：None（不記帳本，下一輪再試）。"""
    from kb._lib import agenda, pending, plan, turn
    try:
        it = agenda.get(vault, c["id"])
    except Exception as e:  # noqa: BLE001
        return REJECTED + str(e)[-300:]
    if it.get("status") != "open":
        return "已一致：willy 這邊已經不是開著的"
    try:
        from kb._lib import people
        if people.multi(vault) and it.get("whose") not in (None, "team", [], ""):  # 私人件：待處理全隊看得到，不帶標題日期（裁定 7）
            head = f"一件私人事項（編號 {c['id']}）"
        else:
            when = agenda.md_of(it["date"]) + " " if it.get("date") else ""
            head = f"「{when}{it.get('text') or c.get('text') or ''}」（{c['id']}）"
        text = (f"{head}在 Google {c.get('where') or ''}被刪掉了，willy 先留著、Google 那邊會補回來："
                "要取消就說「取消」，不是就說「留著」")
        key, tid = "google-deleted|" + c["id"], turn.current(vault)["turn"]
        old = next((i for i in pending.load(vault).get("items", []) if i.get("kind") == "lint" and i.get("key") == key
                    and i.get("status") == "open"), None)
        keys = sorted(set((old.get("data") or {}).get("keys") or []) | {ckey(c)}) if old else [ckey(c)]  # 日曆、Tasks 各刪一次：鍵都記著
        pid, _ = pending.add_lint(vault, key, text, {"id": c["id"], "keys": keys}, tid, check=DELETED_CHECK, fp=ckey(c))
        data = {"id": c["id"], "keys": keys, "results": [
            {"label": "取消", "do": [plan.cmd("agenda", "cancel", c["id"]), plan.cmd("pending", "resolve", pid, "--how", "取消")]},
            {"label": "留著", "do": [plan.cmd("pending", "resolve", pid, "--how", "留著")]}]}
        pending.add_lint(vault, key, text, data, tid, check=DELETED_CHECK, fp=ckey(c))
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"Google 刪掉的沒記成待處理：{type(e).__name__}: {str(e)[:200]}", source="scan")
        return None
    return REJECTED + DELETED_WHY


def _release_kept(vault, done, changes):  # changes 是 None＝清單讀不到，這輪不放
    """她答過（取消、留著、不用管、到期關掉）的那件：帳本拿掉那個鍵、那件記 cleared，之後在 Google 再刪同一件會再問（裁定 4）。
    清單上那筆刪除還在（同步程式還沒補回、這輪還沒重寫清單）先不放，免得同一次刪除又問一次。"""
    if changes is None:
        return
    try:
        from kb._lib import pending, turn
        listed = {ckey(c) for c in changes if c.get("op") == "cancel"}

        def keys(i):
            return set((i.get("data") or {}).get("keys") or []) | {str(i.get("fp") or "")}

        def change(items):  # 只記放回的那幾件 cleared（她答過、到期關掉的都算）
            kept = [i for i in items if i.get("kind") == "lint" and i.get("check") == DELETED_CHECK
                    and i.get("status") in ("done", "dismissed", "closed") and not i.get("cleared")
                    and not keys(i) & listed]  # 答「取消」的也放：拒絕不再一直留在回寫結果（裁定 9）
            for i in kept:
                for k in keys(i):
                    done.pop("變動|" + k, None)
                i["cleared"] = pending._today()
            return bool(kept)
        pending._edit(vault, turn.current(vault)["turn"], change)
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"Google 刪掉留著的沒放回：{type(e).__name__}: {str(e)[:200]}", source="scan")


def _close_deleted_done(vault):
    """問刪除的那件、日程已經不是開著的（她直接取消了）：關掉。"""
    try:
        from kb._lib import agenda, pending, turn
        items = pending.load(vault).get("items", [])
        opened = [i for i in items if i.get("kind") == "lint" and i.get("check") == DELETED_CHECK and i.get("status") == "open"]
        if not opened:
            return
        status = {a.get("id"): a.get("status") for a in agenda.load(vault).get("items", [])}
        gone = [i["id"] for i in opened if status.get((i.get("data") or {}).get("id")) != "open"]  # 找不到的也關
        if gone:
            pending.close_ids(vault, gone, "日程已經不是開著的", turn.current(vault)["turn"])
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"Google 刪掉的那件沒關掉：{type(e).__name__}: {str(e)[:200]}", source="scan")


def fails(done, days=KEEP_DAYS):
    """7 天內 willy 拒絕的變動與新增，給同步程式讀。"""
    since = f"{datetime.datetime.now() - datetime.timedelta(days=days):%Y-%m-%d %H:%M:%S}"
    return [{"key": k[3:] if k.startswith("變動|") else k, "why": v["結果"][len(REJECTED):][:200], "at": v["時間"]}
            for k, v in done.items()
            if (k.startswith("變動|") or k.startswith("新增/")) and str(v.get("結果", "")).startswith(REJECTED)
            and (str(v.get("時間", "")) >= since or str(v["結果"]).endswith(DELETED_WHY))]  # 刪除的不過期：同一個鍵再送來帳本會跳過


class LedgerBroken(ValueError):
    pass


def _load(vault):
    """帳本的 done；還沒有回 None。壞了丟 LedgerBroken（不當成第一次，免得整批重寫）。"""
    p = ledger_path(vault)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LedgerBroken(f"{LEDGER_REL.as_posix()} 讀不了：{e}") from e
    if not (isinstance(data, dict) and isinstance(data.get("done"), dict)):
        raise LedgerBroken(f"{LEDGER_REL.as_posix()} 形狀不對")
    return data["done"]


def _mine(k, v, key, gids):
    """舊帳本的這一筆是不是這個代號的：打勾「代號/…」、變動「變動|代號|…」；新增的鍵沒代號，看這一庫有沒有記那個 Google 編號，
    或清單裡那筆是不是這個代號的。"""
    if k.startswith("變動|"):
        return k.split("|", 2)[1] == key
    if k.startswith("新增/"):
        return k[len("新增/"):] in gids
    return k.split("/", 1)[0] == key


def migrate(vault, key, news, legacy=None):
    """舊帳本裡這個代號的那幾筆（鍵不改）；舊帳本沒有、讀不到回 {}。"""
    p = Path(legacy) if legacy else LEGACY
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(old, dict):
        return {}
    gids = {n.get("gid") for n in news if n.get("repo") == key}
    try:
        from kb._lib import agenda
        for it in agenda.load(vault).get("items", []):
            gids.update(r.get("key") for r in it.get("refs") or [] if r.get("sys") == "google")
    except Exception:  # noqa: BLE001  讀不到日程就只看清單
        pass
    return {k: v for k, v in old.items() if isinstance(v, dict) and _mine(k, v, key, gids)}


def summary(got):
    """「Google 回寫：打勾 N、新增 N、改 N、沒收 N」。"""
    counts = {"打勾": 0, "新增": 0, "改": 0, "沒收": 0}
    asked = 0
    for k, r in got:
        if r.endswith(DELETED_WHY):
            asked += 1
        elif not r.startswith("已"):
            counts["沒收"] += 1
        elif k.startswith("新增/"):
            counts["新增"] += 1
        elif k.startswith("變動|"):
            counts["改"] += 1
        else:
            counts["打勾"] += 1
    return "Google 回寫：" + "、".join(f"{n} {c}" for n, c in counts.items()) + (f"、刪掉待確認 {asked}" if asked else "")


def pull(vault, legacy=None, run=run_agenda, today=None):
    """讀一次清單寫回；沒設回 None，有設回 {"got": [(鍵, 結果)], "migrated": N, "summary": 一句}。"""
    conf = configured(vault)
    if conf is None:
        return None
    folder, key = conf
    news = read_list(folder / NEWS)
    try:
        done = _load(vault)
    except LedgerBroken as e:  # 帳本不蓋、這輪不寫；記進待處理讓開場看得到（裁定 9）
        _report_broken(vault, str(e))
        return {"got": [], "migrated": 0, "summary": "", "broken": BROKEN}
    _clear_broken(vault)
    _close_deleted_done(vault)
    migrated = 0
    if done is None:
        done = migrate(vault, key, news, legacy)
        migrated = len(done)
    got, before = [], json.dumps(done, ensure_ascii=False, sort_keys=True)
    changes = read_list(folder / CHANGES)
    _release_kept(vault, done, changes if _readable(folder / CHANGES) else None)
    try:  # 中途出錯也把寫過的記進帳本，下一輪才不會重寫
        got += collect(vault, key, read_list(folder / TICKS), done, run)
        got += add_new(vault, key, news, done, run, today)
        got += apply_changes(vault, key, changes, done, run)
    finally:
        if json.dumps(done, ensure_ascii=False, sort_keys=True) != before or migrated or not ledger_path(vault).exists():
            ledger_path(vault).parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(ledger_path(vault), {"schema": SCHEMA, "done": done})
    out = folder / RESULT.format(key=_safe(key))
    text = json.dumps(fails(done), ensure_ascii=False, indent=1)
    try:
        if not out.exists() or out.read_text(encoding="utf-8") != text:
            out.write_text(text, encoding="utf-8")
    except OSError:
        pass  # 雲端夾暫時寫不進去：下一輪再寫
    line = summary(got) if got else ""
    if got:
        from kb import journal_cli
        journal_cli.record_program_or_warn(vault, line, [{"path": LEDGER_REL.as_posix(), "action": "modify"}], "google pull",
                                           journal_cli.in_conversation(vault))
    return {"got": got, "migrated": migrated, "summary": line}


def _report_broken(vault, why):
    """記不進待處理也不擋那句話（背景跑的另記 log）。"""
    try:
        from kb._lib import pending, turn
        pending.add_lint(vault, BROKEN_KEY, BROKEN, {"why": why[:200]}, turn.current(vault)["turn"], check="google")
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"Google 帳本壞了、待處理沒記上：{type(e).__name__}: {str(e)[:200]}", source="scan")


def _clear_broken(vault):
    """帳本讀得到了：之前記的「壞了」那件關掉（只有開著時才動待處理）。"""
    try:
        from kb._lib import pending, turn
        if not any(i.get("kind") == "lint" and i.get("key") == BROKEN_KEY and i.get("status") == "open"
                   for i in pending.load(vault).get("items", [])):
            return
        pending.close_lint_gone(vault, lambda i: i.get("check"), {"google"}, (), turn.current(vault)["turn"])
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"Google 帳本壞了那件沒關掉：{type(e).__name__}: {str(e)[:200]}", source="scan")


def _safe(key):
    """檔名用：代號裡不能放進檔名的字換成 _。"""
    return re.sub(r'[\\/:*?"<>|]', "_", key)
