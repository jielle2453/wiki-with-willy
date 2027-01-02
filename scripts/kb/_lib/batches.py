"""整批製卡的派工帳（card-maker，D-195～D-200）：.system/batches.json schema 1。

jobs：一次整理一筆（這個 session 有 open 的就沿用），turn 是派工那一句的回合；同一個 job 的批次、子代理的寫入都算這個回合。
  選填：source（dispatch --source，之後再派照它）、stopped_turn（cards stop 那一句，這一句不再派）、
  failed（{key: {"kind","reason"}}，這個 job 裡做過、回報沒做成的，這個 job 不再切）。
batches：一批一筆，kind 是 cards｜agenda｜synthesis，items 是項目的 key（卡的清冊編號、日程條目編號、實體編號或綜合卡路徑）；
  status open｜done｜released；選填 failed（{key: 原因}，SubagentStop 從回報抄的）。
  認領 = open、同一個 session、建立不到 card_batch_expire_minutes 分鐘；過期但記上的子代理還沒停，認領到三倍時間為止
  （不讓兩個子代理寫同一張卡）。過期的讀到時當放掉（不改檔）。
agents：SubagentStart 記的子代理（agent_id → session、回合），守門照它把子代理的寫入算回 job 回合；SubagentStop 記 stopped。
failures：跨 job 的失敗紀錄 {key: {"fp","jobs","reason"}}；同一份（指紋沒變）在兩個 job 都沒做成就照讀不到記進待處理，
  檔案改了（指紋變了）重新算（card-maker 第一輪修 S2）。
寫入都在 batches.json 的鎖裡（dispatch 連算 todo 都在鎖裡），寫前備進 job 回合（by program）；壞檔丟 Unreadable 帶檔名。
結束超過 card_batch_expire_minutes 的 job、批次、子代理寫入時清掉（每個 session 最後一個關了的 job 留著）。
派得出去的項目（split）：todo 的 new、stale、有檔頭的 broken、unlinked（cards）；agenda_unscanned、agenda_recheck（agenda）；
synthesis_broken、synthesis_stale、確認過的 synthesis_new（synthesis）。主對話自己做的（main）：link 條目（線上文件，子代理讀不到）、
檔名像密碼的（含裁示可以讀的）、待處理記過「有密碼」（還開著或用密碼打開了）的、找不到是哪個實體的壞綜合卡（第二輪修 R1）；
manage 第二版還沒清的排除夾（purge pending）裡的不切也不算。
壞的綜合卡（synthesis_broken）派給製卡助手時，batch 給跟 synthesis_stale 一樣齊的材料：該有的檔頭（synthesis.header_for）、
該放的路徑（target）、掛的檔案卡、有效口述、裁示、推算、段落（第二輪修 R1，之前只給 path 與 reason，十次全做不成）。
dispatch 每次都給 say：第一次派出去、之後每次收通知再派的進度、做完的收尾，主對話對客戶只說它（第二輪修 R2）。
壞的與要更新的綜合卡（synthesis_broken、synthesis_stale），實體還沒跟客戶確認名字（source inferred）的不切：
plan 的 asks 出名字題（unconfirmed_names），客戶確認之後下一次 dispatch 才派（第三輪修 R5）；AI 判斷登記的（ai_judged，D-202）算確認。
build（第 6 點）：dispatch --ids 只派那幾份（建置抽樣；job 記著 ids，之後再派照它）；第四種工作 adopt（dispatch_adopt）：
build adopt --extract 切好的段（.system/temp/adopt/*.txt）分批交給 card-maker 讀、回報候選；adopt 的 job 帶 kind adopt，
跟整理的 job 分開（open_job 不認它），段讀完（批次 done）就不再派，回報裡「- <段>：<原因>」的記成沒讀成。
build 第一輪修：release_session（接手建置時把前一個對話的 job 與 open 批次放掉，同 stop、不記 stopped_turn，S1）；
close_ids_job（done sample 收掉抽樣的 ids job，S3）；dispatch 帶 --ids 時 job 開著也驗編號（S3）。
桌面版確認修：batch_view 多 vault（總資料夾的絕對路徑），項目裡相對總資料夾的路徑（dir、existing_card、path、target、card_path）
各多一個 <鍵>_abs 絕對路徑；製卡助手不用自己猜總資料夾在哪（之前它從原檔路徑猜，把卡寫到知識庫外面）。
誰做（#85，D-561）：helper_mode 是唯一判斷（建置沒做完照 build.json 的 helper，其他照 card_helper）；ask、never 新開的 job
記 self（做卡、日程、綜合卡、讀舊 wiki 都主對話照批次材料做，做完 cards batch --done [--failed]）；always 照 0.46（做卡份數在
card_self_max 內 self，其他派製卡助手）。job 有沒有 self 一律看 _is_self。
桌面版確認 A 段修：接手之後前一個對話（視窗關了、背景還在跑）收到子代理的通知照樣 dispatch，又開新 job 跟接手的對話搶同一批
日程與綜合卡（份數一直變、日程派 4 份 batch 只剩 2、綜合卡被兩個子代理先後整張寫）。release_session 把它記進 revoked，
那個對話之後的 dispatch／dispatch_adopt 一律不派、say 說交給另一個對話了（TAKEN_OVER），原對話接手回來才解開。
開場的份數（opening_counts）改用 waiting：跟 plan 的門檻與 announce、cards status 同一支（new、stale、unlinked、日程待抽，
扣掉同一套排除），不再自己數 new＋stale。合成卡項目的目標檔已經在（被別的批次寫過）時，batch 給 existing_card（先 Read、紀事只增）。
"""
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path

from kb._lib import config, inventory, turn
from kb._lib.io import FileLock, read_json, write_json_atomic
from kb._lib.paths import plugin_root
from kb._lib import machine

BATCHES_POSIX = ".system/batches.json"
SCHEMA_VERSION = 1
AGENT = "wiki-with-willy:card-maker"
KINDS = ("cards", "agenda", "synthesis")
KIND_TEXT = {"cards": "做卡", "agenda": "日程", "synthesis": "綜合卡", "adopt": "舊 wiki"}
ADOPT = "adopt"
ADOPT_POSIX = ".system/temp/adopt"
ADOPT_BATCH_CHUNKS = 4  # 一批讀幾段（每段最多 adopt_chunk_chars 字）：一個子代理讀四段約五萬字，不會被摺疊
NO_IDS = "這幾份不在要整理的清單裡：{}"
NO_CHUNKS = "還沒切段，先跑 kb build adopt <舊 wiki 的路徑> --extract"
SAY_ADOPT_FIRST = "我在背景讀你以前的筆記，好了跟你說；這期間照常問我"
SAY_ADOPT_PROGRESS = "讀好 {done} 段了{failed}；還在讀 {running} 批"
SAY_ADOPT_DONE = "你以前的筆記讀完了{failed}"
SAY_ADOPT_FAILED = "，{n} 段沒讀成"
TAKEN_OVER = "整理已經交給另一個對話接手，這個對話不再整理"
OTHER_SESSION = "另一個對話正在整理其中 {n} 份，這邊先不做，等那邊做完再說「整理」"
HISTORY_DAYS = 30  # 整理紀錄留幾天（cards redo --job 找得到那次做了哪些卡）
ADOPT_REPORT = ("批次 <批次>：讀了 N 段、沒讀成 M\n"
                "口述｜<實體名稱或「無」>｜<YYYY-MM-DD 或「未載」>｜<一句>\n"
                "規則｜<一句>\n"
                "日程｜<YYYY-MM-DD>｜<實體名稱或「無」>｜<一句>\n"
                "待確認｜<一句>\n"
                "- <段名>：<沒讀成的原因一句>")
CARD_BUCKETS = ("new", "stale", "broken", "unlinked")
AGENDA_BUCKETS = ("agenda_recheck", "agenda_unscanned")  # 先重對再抽（D-140）
SYNTHESIS_BUCKETS = ("synthesis_broken", "synthesis_stale", "synthesis_new")
LOCKED_HEAD = "有密碼"
# 還沒解開（open），或主對話用密碼打開了（done、how 是 convert 的那句）；客戶交代過的（resolve）、說先跳過的（dismissed）不算（第一輪修）
STOPPED = "這批已經停了或做完了"
NOT_SELF = "這批是交給製卡助手的，不用標做完"
NO_SOURCE = "沒有登記這個來源：{}"
APPROVAL_QUESTION = "這次要更新 {n} 份整理好的筆記，比平常多；要繼續嗎？"
PROMPT = "批次 {batch}：{what}。第一步跑 {prefix} cards batch {batch} --json，照它做，做完照你的說明回報。"
# Codex（Codex版 spec 裁定 8；#56 起只給 Codex 的對話）：Codex 沒有子代理定義檔，prompt 自己指到 card-maker.md 並交代收尾（甲乙共用 --done）
PROMPT_CODEX = ("批次 {batch}：{what}。你是製卡者：先讀 {maker}，照它做；第一步跑 {prefix} cards batch {batch} --json。"
          "做完跑 {prefix} cards batch {batch} --done（沒做成的每份加一個 --failed \"<編號>：<原因一句>\"），"
          "最後一則照 card-maker.md 的回報格式。")
DESCRIPTION = "整理第 {n} 批（{what}）"  # 給 Agent 工具的 description：繁中，主對話轉述也不會冒英文（S6）
SAY_FIRST = "我在背景整理，好了跟你說；這期間照常問我"
SAY_PROGRESS = "做好 {done} 份了{failed}；還在做 {running} 批"
SAY_RUNNING = "還在做 {running} 批"
SAY_DONE = "整理完了：做好 {done} 份{failed}"
SAY_DONE_NONE = "整理完了：{n} 份沒做成"
SAY_BUILD = "做好 {done}／{total} 份"  # 建置（D-650）：超過 BUILD_SAY_MIN 份的每做完一成講一次
SAY_BUILD_DONE = "檔案都讀完了：做好 {done} 份{failed}"
SAY_BUILD_FIRST = "先讀的夾讀完了：做好 {done} 份{failed}；接著整理名字和報告，其他夾之後繼續讀"  # 還有後讀的夾（裁定 8）
BUILD_SAY_MIN = 20
SAY_FAILED = "，{n} 份沒做成"
FAIL_TEXT = "這份沒整理成"  # 沒做成的預設原因
TWICE_TEXT = "這份兩次沒整理成：{}"
REF = "skills/ingest/references/"
# 先讀的規則（相對 plugin 的路徑），每份整份讀（D-521：規則拆成模組，每種批次只讀用得到的）
READ = {"cards": [REF + "batch.md", REF + "carding.md", REF + "agenda-scan.md"],
        "agenda": [REF + "batch.md", REF + "agenda-scan.md"],
        "synthesis": ["rules/synthesis.md", REF + "batch.md", REF + "synthesis-batch.md"],
        "adopt": [REF + "batch.md", REF + "adopt.md"]}
BROKEN_READ = REF + "synthesis-broken.md"  # 綜合卡批次的項目有 synthesis_broken 才加


def read_list(kind, buckets=()):
    """批次輸出的 read：要整份讀的規則檔絕對路徑；buckets 是這批項目的 bucket（有 synthesis_broken 多一份）。"""
    root = plugin_root()
    rels = READ[kind] + ([BROKEN_READ] if kind == "synthesis" and "synthesis_broken" in set(buckets) else [])
    return [(root / rel).as_posix() for rel in rels]


def read_text(read):
    """read 清單的人讀版：檔名用「、」接起來。"""
    return "、".join(Path(p).name for p in read)
HOLD_FACTOR = 3  # 過期但子代理沒停、last_seen 還新：認領到幾倍時間
TOUCH_EVERY = 60  # 秒：同一批 last_seen 隔這麼久才再寫一次（子代理每個 kb 呼叫都會碰，不每次都寫檔）
_REPORT_LINE = re.compile(r"^\s*-\s*(\S+?)\s*[：:]\s*(.+?)\s*$")
_TIME = "%Y-%m-%dT%H:%M:%S"


class Unreadable(ValueError):
    pass


class Refused(Exception):
    pass


def _now():
    return datetime.now().replace(microsecond=0)


def _path(vault):
    return machine.at(vault, BATCHES_POSIX)


def empty():
    return {"schema_version": SCHEMA_VERSION, "jobs": [], "batches": [], "agents": []}


def load(vault):
    """沒檔回空的；讀不懂或形狀不對丟 Unreadable（訊息帶檔名）。"""
    try:
        data = read_json(_path(vault))
    except ValueError as e:
        raise Unreadable(f"{BATCHES_POSIX}：{e}") from None
    if data is None:
        return empty()
    if not (isinstance(data, dict) and all(isinstance(data.get(k), list) for k in ("jobs", "batches", "agents"))):
        raise Unreadable(f"{BATCHES_POSIX}：形狀不對")
    if not isinstance(data.get("failures", {}), dict) or not isinstance(data.get("history", []), list):
        raise Unreadable(f"{BATCHES_POSIX}：形狀不對")
    return data


def lock(vault):
    _path(vault).parent.mkdir(parents=True, exist_ok=True)
    return FileLock(_path(vault))


def save(vault, data, turn_id):
    """寫前備進回合（by program：程式自己的帳，大改動不數），清掉結束很久的，再整檔原子寫。呼叫端拿著鎖。"""
    _cleanup(vault, data)
    turn.backup(vault, BATCHES_POSIX, turn_id, by="program")
    write_json_atomic(_path(vault), data)


def _moved(text, mapping):
    for old, new in mapping:
        if text.casefold().startswith(old.casefold() + "/"):
            return new + text[len(old):]
    return text


def _follow(value, mapping):
    """JSON 裡每個字串（含物件的鍵）在舊夾底下的換成新夾。回 (新值, 有沒有改)。"""
    if isinstance(value, str):
        new = _moved(value, mapping)
        return new, new != value
    if isinstance(value, list):
        got = [_follow(v, mapping) for v in value]
        return [v for v, _c in got], any(c for _v, c in got)
    if isinstance(value, dict):
        out, hit = {}, False
        for k, v in value.items():
            k2, c1 = _follow(k, mapping)
            v2, c2 = _follow(v, mapping)
            out[k2] = v2
            hit = hit or c1 or c2
        return out, hit
    return value, False


def follow_dirs(vault, mapping, turn_id):
    """型別夾換了名字（型別夾編號，D-247）：綜合卡路徑當 key 的項目、材料的 dir／path／target… 在 [(舊夾, 新夾)] 底下的
    換成新夾（批次還記著舊路徑，回報與重派才對得上）。沒檔不寫；讀不懂只記 log。回有沒有改。"""
    if not _path(vault).is_file():
        return False
    with lock(vault):
        try:
            data = load(vault)
        except Unreadable as e:
            from kb._lib import ledger
            ledger.log_error(vault, f"型別夾改名時 batches.json 沒跟上：{e}", source="batches")
            return False
        new, hit = _follow(data, [(a, b) for a, b in mapping if a != b])
        if hit:
            save(vault, new, turn_id)
    return hit


def _new_id(prefix, taken):
    while True:
        got = f"{prefix}-{secrets.token_hex(4)}"
        if got not in taken:
            return got


def _parse(text):
    try:
        return datetime.strptime(str(text), _TIME)
    except (TypeError, ValueError):
        return None


def _minutes(vault):
    return config.get(vault, "card_batch_expire_minutes")


def _agents(data):
    return {a.get("agent_id"): a for a in data["agents"]}


def live(batch, now, minutes, agents=None, idle=None):
    """認領中：open、建立不到 minutes 分鐘；過期了但記上的子代理還在跑（沒 stopped）而且 last_seen 還新（idle 分鐘內）
    就認領到 HOLD_FACTOR 倍時間（第一輪修：不讓別的子代理重切同一份；B 段：子代理沒了就不延長）。建立時間讀不懂當過期。"""
    made = _parse(batch.get("created"))
    if batch.get("status") != "open" or made is None:
        return False
    age = now - made
    if age < timedelta(minutes=minutes):
        return True
    agent = (agents or {}).get(batch.get("agent_id"))
    return (bool(agent and not agent.get("stopped")) and age < timedelta(minutes=minutes * HOLD_FACTOR)
            and not _idle(batch, now, idle))


def _idle_minutes(idle):
    return idle if idle is not None else config.defaults().get("card_batch_idle_minutes", 10)


def _idle(batch, now, idle=None):
    """這一批多久沒動靜了（last_seen，沒有用建立時間）：超過 idle 分鐘回 True。"""
    seen = _parse(batch.get("last_seen")) or _parse(batch.get("created"))
    return seen is None or now - seen > timedelta(minutes=_idle_minutes(idle))


def _claimed(data, now, minutes, idle=None, session_id=None):
    """認領中的項目（不分對話，cards stop 與 job 照舊按對話）：{(kind, key)}。別的對話的批次 last_seen 超過 idle 分鐘當沒人在做
    （視窗當掉、強制關收不到 SessionEnd，B 段第 6 步）；自己對話的照舊只看過期。"""
    agents = _agents(data)
    return {(b["kind"], k) for b in data["batches"] if live(b, now, minutes, agents, idle)
            and not (session_id and _job_session(data, b) != session_id and _idle(b, now, idle))
            for k in b.get("items") or []}


def touch(vault, agent_id):
    """子代理有動靜（它跑 kb、寫卡）：它記著的 open 批次 last_seen 改成現在；隔 TOUCH_EVERY 秒才寫一次。回有沒有寫。"""
    if not agent_id or not _path(vault).is_file():
        return False
    now = _now()
    with lock(vault):
        data = load(vault)
        hit = [b for b in data["batches"] if b.get("agent_id") == agent_id and b.get("status") == "open"
               and not ((seen := _parse(b.get("last_seen"))) and (now - seen).total_seconds() < TOUCH_EVERY)]
        if not hit:
            return False
        for b in hit:
            b["last_seen"] = now.strftime(_TIME)
        job = _job_of(data, hit[0]) or {}
        save(vault, data, job.get("turn") or turn.current(vault)["turn"])
    return True


def release_ended(vault, session_id):
    """SessionEnd（B 段第 6 步）：那個對話 open 的 job 關掉、open 批次放掉（released）、它的子代理記成停了，項目回到可派；
    同接手建置的 release_session，但不記 revoked、不記 stopped_turn（那個對話沒說停，只是關了）。回放掉的批數。"""
    if not session_id or not _path(vault).is_file():
        return 0
    now = _now()
    with lock(vault):
        data = load(vault)
        jobs = [j for j in data["jobs"] if j.get("session_id") == session_id and j.get("status") == "open"]
        n = 0
        for b in data["batches"]:
            if b.get("status") == "open" and _job_session(data, b) == session_id:
                b["status"] = "released"
                n += 1
        for a in data["agents"]:
            if a.get("session_id") == session_id and not a.get("stopped"):
                a["stopped"] = now.strftime(_TIME)
        if not jobs and not n:
            return 0
        for j in jobs:
            j["status"], j["closed"], j["released_by_session_end"] = "closed", now.strftime(_TIME), True
        save(vault, data, (jobs[0] if jobs else {}).get("turn") or turn.current(vault)["turn"])
    return n


def running(data, session_id, now, minutes):
    """這個 session 認領中的批次（換了 session 的舊認領不算）。"""
    agents = _agents(data)
    return [b for b in data["batches"] if live(b, now, minutes, agents) and _job_session(data, b) == session_id]


def _job_of(data, batch):
    return next((j for j in data["jobs"] if j.get("job") == batch.get("job")), None)


def _job_session(data, batch):
    job = _job_of(data, batch)
    return job.get("session_id") if job else None


def open_job(data, session_id):
    """這個 session open 的整理 job（adopt 的不算）。"""
    return next((j for j in data["jobs"] if j.get("session_id") == session_id and j.get("status") == "open"
                 and j.get("kind") != ADOPT), None)


def _open_adopt(data, session_id):
    return next((j for j in data["jobs"] if j.get("session_id") == session_id and j.get("status") == "open"
                 and j.get("kind") == ADOPT), None)


def session_of_agent(vault, agent_id):
    """子代理是哪個 session 派的（agents 反查）；查不到回 None。"""
    try:
        data = load(vault)
    except ValueError:
        return None
    a = _agents(data).get(agent_id)
    return a.get("session_id") if a else None


def job_turns_of_session(vault, session_id):
    """這個 session 的 job 回合（cli 驗 --turn 用）。"""
    try:
        data = load(vault)
    except ValueError:
        return set()
    return {j.get("turn") for j in data["jobs"] if j.get("session_id") == session_id}


def _cleanup(vault, data):
    """結束超過 card_batch_expire_minutes 的拿掉：關了的 job（每個 session 最後一個留著，Stop 要換它的結果）、
    沒有 job 的批次、停了的子代理。failures 留著（跨 job 的紀錄）。"""
    now = _now()
    limit = timedelta(minutes=_minutes(vault))
    last_closed = {}
    for j in data["jobs"]:
        if j.get("status") == "closed":
            last_closed[j.get("session_id")] = j.get("job")

    def old(stamp):
        t = _parse(stamp)
        return t is not None and now - t > limit
    gone = [j for j in data["jobs"] if j.get("status") == "closed" and old(j.get("closed"))
            and last_closed.get(j.get("session_id")) != j.get("job")]
    history = data.setdefault("history", [])
    for j in gone:  # 拿掉前留一筆整理紀錄（cards redo --job 找得到那次做了哪些卡，B 段整批重做）
        if j.get("kind") != ADOPT:
            history.append(dict(_brief(j), items=_card_items(data, j)))
    cutoff = now - timedelta(days=HISTORY_DAYS)
    data["history"] = [h for h in history if (_parse(h.get("closed")) or now) >= cutoff]
    data["jobs"] = [j for j in data["jobs"] if j not in gone]
    jobs = {j.get("job") for j in data["jobs"]}
    data["batches"] = [b for b in data["batches"] if b.get("job") in jobs]
    data["agents"] = [a for a in data["agents"] if not (a.get("stopped") and old(a.get("stopped")))]
    revoked = data.get("revoked") or {}
    for sid in [s for s, v in revoked.items() if (lambda t: t is not None and now - t > timedelta(days=1))(_parse(v.get("time")))]:
        revoked.pop(sid)  # 被接手的對話一天後解開（那時建置早就做完，視窗還開著也照常整理）


def _brief(job):
    return {k: job.get(k) for k in ("job", "session_id", "turn", "created", "closed")}


def _card_items(data, job):
    """這個 job 做卡批次的項目（照派的順序、去重）。"""
    got = []
    for b in data["batches"]:
        if b.get("job") == job.get("job") and b.get("kind") == "cards":
            got += [k for k in b.get("items") or [] if k not in got]
    return got


def jobs_of(data):
    """整理紀錄（還在的 job 加留下的紀錄，adopt 的不算）：[{"job","session_id","turn","created","closed","status","items"}]，
    照開始的時間排。"""
    got = [dict(_brief(j), status=j.get("status"), items=_card_items(data, j)) for j in data["jobs"] if j.get("kind") != ADOPT]
    seen = {j["job"] for j in got}
    got += [dict(h, status="closed") for h in data.get("history") or [] if h.get("job") not in seen]
    got.sort(key=lambda j: str(j.get("created") or ""))
    later = set()
    for j in reversed(got):  # 停了放掉、下一次整理才寫好的算後面那次（一份只算一次）
        j["items"] = [k for k in j["items"] if k not in later]
        later.update(j["items"])
    return got


CUSTOM_POSIX = "系統/客製化.md"  # 客戶自訂的整理後步驟（B-818）：有這份，主對話整理完照它做


CUSTOM_LAST_POSIX = ".system/custom-last.json"


def custom(vault):
    """B-818：有 系統/客製化.md 回 {"path", "changed"}，沒有這份回 None。changed＝上次客製化步驟跑過（cards custom --done 記的時間）
    之後開始或收掉的整理做好的卡（照派的順序），不綁同一句、同一個對話（整理常跨好幾句、用 claude -p 跑）；
    沒跑過＝最後一次整理的卡。只看 job，不全庫掃（spec 第 2、8 點）。"""
    from kb._lib import cards  # 晚載入：cards 那邊也用 batches
    if not (Path(vault) / CUSTOM_POSIX).is_file():
        return None
    try:
        data = load(vault)
    except ValueError:
        data = empty()
    last = (read_json(machine.at(vault, CUSTOM_LAST_POSIX)) or {}).get("time") if machine.at(vault, CUSTOM_LAST_POSIX).is_file() else None
    jobs = jobs_of(data)
    if last:
        jobs = [j for j in jobs if str(j.get("closed") or "") > last or str(j.get("created") or "") > last]
    else:
        jobs = jobs[-1:]
    ids = []
    for j in jobs:
        ids += [k for k in j.get("items") or [] if k not in ids]
    groups, _broken = cards._scan_groups(vault) if ids else ({}, [])
    return {"path": CUSTOM_POSIX, "changed": [c["path"] for k in ids for c in groups.get(k) or []]}


def custom_done(vault):
    """cards custom --done：客製化步驟跑完了，記下現在；之後的 changed 從這裡算起。"""
    write_json_atomic(machine.at(vault, CUSTOM_LAST_POSIX), {"time": _now().strftime(_TIME)})


def _failed_lines(failed):
    """--failed 收的每份可以是「編號：原因」，也可以原樣貼製卡助手回報的「- 編號：原因」（一份或好幾行）。"""
    return "\n".join("- " + ln.strip().lstrip("-*•").strip() for x in failed or () for ln in str(x).splitlines() if ln.strip())


def job_cards(vault, job_ids):
    """cards redo --job：這幾次整理做卡批次的項目裡，現在清冊 active、卡寫好了的（照派的順序）。回 (編號, 找不到的 job)。"""
    data = load(vault)
    known = {j["job"]: j for j in jobs_of(data)}
    missing = [j for j in job_ids if j not in known]
    items = []
    for j in job_ids:
        items += [k for k in (known.get(j) or {}).get("items") or [] if k not in items]
    return items, missing


def session_state(vault, session_id, flags=None):
    """這個對話的整理狀態（plan 用，B 段落差 4、6）：有 open 的 job 回 "open"（客戶答應過了，不再問批次題）；
    說過停（回合記 ingest_stopped）回 "stopped"；主對話做的整理被打斷、hook 停在一半的（job 記 paused，#85 裁定 7）回
    "paused"；都不是回 None。讀不到 batches.json 當沒有 job。"""
    try:
        data = load(vault)
    except ValueError:
        data = empty()
    if session_id and open_job(data, session_id) is not None:
        return "open"
    mine = [j for j in data["jobs"] if j.get("session_id") == session_id and j.get("kind") != ADOPT] if session_id else []
    if mine and mine[-1].get("paused") and not (flags or {}).get("ingest_stopped") and not _resumable(mine[-1]):
        return "paused"
    if (flags or {}).get("ingest_stopped") or (mine and mine[-1].get("stopped_turn")):
        return "stopped"
    return None


RESUME_AFTER = 24 * 3600  # 秒；沒標記的舊紀錄暫停超過這麼久，無人那輪當可以接著做（自動整理裁定 8）


def _resumable(job):
    """自動整理裁定 8：無人模式下，這份暫停的工作可以當 dispatch 接著做嗎。無人那輪開的（unattended 是 True）可以；
    人開的（False）不行；沒這欄的舊紀錄暫停（closed）超過 RESUME_AFTER 才可以，時間讀不懂不行。"""
    if not unattended():
        return False
    mark = job.get("unattended")
    if mark is not None:
        return mark is True
    try:
        return (_now() - datetime.strptime(str(job.get("closed")), _TIME)).total_seconds() > RESUME_AFTER
    except ValueError:
        return False


# ---------- 項目 ----------

def key_of(bucket, item):
    if bucket == "synthesis_broken":
        return item["path"]
    if bucket in ("synthesis_stale", "synthesis_new"):
        return item["entity_id"]
    return item["id"]


def _todo_items(out, buckets):
    """[(桶, 項目)]；讀不了、檔頭壞到沒有編號的卡（broken 沒有 id）認不出是哪一份，不算進度也不派（D-614）。"""
    return [(b, i) for b in buckets for i in out.get(b) or [] if b != "broken" or i.get("id")]


def _entry_of_item(bucket, item, by_id):
    """項目對到的清冊條目（看來源、看是不是 link）：卡的 id；agenda_recheck 是出處卡；綜合卡沒有。"""
    if bucket == "agenda_recheck":
        return by_id.get(item.get("card"))
    if bucket in SYNTHESIS_BUCKETS:
        return None
    return by_id.get(item.get("id"))


def _locked_ids(vault):
    from kb._lib import pending
    try:
        items = pending.load(vault)["items"]
    except ValueError:
        return set()
    from kb import convert
    return {(i.get("file_ids") or [None])[0] for i in items
            if i.get("kind") == "unreadable" and str(i.get("reason") or "").startswith(LOCKED_HEAD)
            and (i.get("status") == "open" or (i.get("status") == "done" and i.get("how") == convert.OPENED_HOW))}


def _purge_prefixes_of(pend):
    from kb._lib import purge
    return [purge.folder_uri(p["alias"], p["spec"]) for p in pend or [] if p.get("spec")]


def _in_later(uri, prefixes):
    """uri 在建置先不讀的夾底下；前綴只有別名（file://別名）的是整個來源。"""
    alias = inventory.split_uri(uri)[0].casefold()
    return any(not rel and alias == a.casefold() or rel and inventory._under(uri, p) is not None
               for p in prefixes for a, rel in [inventory.split_uri(p)])


def _in_any(uri, prefixes):
    from kb._lib import purge
    return any(purge._in_folder(uri, p) for p in prefixes)


class _SynthesisContext:
    """壞綜合卡要的材料：實體清單、掛載、設定檔、口述裁示推算、編號 → 綜合卡檔（懶載入，只在有 synthesis_broken 時讀）。"""

    def __init__(self, vault):
        from kb._lib import cards, entities, synthesis
        self.vault = vault
        self.data = entities.load(vault)
        self.mounts = entities.mounts(vault, self.data)
        self.prof = cards._profile_or_default(vault)[0]
        self.know = synthesis.knowledge(vault)
        self.files = entities.synthesis_files(vault)

    def entity(self, entity_id):
        return next((e for e in self.data["entities"] if e.get("id") == entity_id), None)

    def owner(self, path):
        """這張綜合卡是誰的：該放在這個路徑的實體，或檔頭編號指到的實體；有型別、還在（不是 merged）才算。"""
        from kb._lib import synthesis
        key = str(path).casefold()
        live = [e for e in self.data["entities"] if e.get("type") and e.get("status") != "merged"]
        hit = next((e for e in live if synthesis.card_rel(e, self.vault).casefold() == key), None)
        if hit is not None:
            return hit
        by_id = {e.get("id"): e for e in live}
        for eid, rels in self.files.items():
            if any(str(r).casefold() == key for r in rels) and eid in by_id:
                return by_id[eid]
        return None

    def material(self, item):
        from datetime import date
        from kb._lib import synthesis
        e = self.owner(item["path"])
        if e is None:
            return None
        ms = self.mounts.get(e["name"], [])
        stmts, ruls, finds = synthesis.basis(self.know, e["name"], self.mounts)
        return dict(item, entity_id=e["id"], name=e["name"], type=e["type"],
                    category=synthesis.category_text(self.prof, e["type"]), target=synthesis.card_rel(e, self.vault),
                    header=synthesis.header_for(self.vault, e, ms, date.today().isoformat(), self.data, self.mounts,
                                                self.prof, self.know),
                    sections=synthesis.sections_for(self.prof, e["type"]), cards=[synthesis._brief(m) for m in ms],
                    statements=[synthesis.statement_brief(x) for x in stmts],
                    rulings=[synthesis.ruling_brief(self.vault, self.know, r) for r in ruls],
                    findings=[synthesis.finding_brief(self.vault, self.know, c, self.mounts) for c in finds])


def main_only(entry, locked):
    """主對話自己做、不切進批次：link 條目、檔名像密碼的、待處理記過有密碼的。"""
    return entry is not None and (inventory.is_link(entry) or entry.get("read") == "credential"
                                  or entry.get("id") in locked)


def _by_id(vault):
    try:
        return {e.get("id"): e for e in inventory.load(vault)["entries"]}
    except (ValueError, OSError):
        return {}


def split(vault, out, source=None):
    """todo 的結果分成 {"cards","agenda","synthesis","main"}，每項 (bucket, key, item)。
    source 給了只留那個來源的項目（綜合卡不受限）；purge pending 那夾的不切也不列；broken 沒有 header 的不列（照舊不處理）。"""
    by_id = _by_id(vault)
    locked = _locked_ids(vault)
    from kb._lib import build
    prefixes = _purge_prefixes_of(out.get("purge_pending"))
    later = build.later_prefixes(vault)  # 建置先不讀的夾（D-650）：做完才放回來
    got = {k: [] for k in KINDS + ("main",)}
    seen = set()
    ctx = []  # 有 synthesis_broken 才建 _SynthesisContext

    def place(kind, bucket, item):
        key = key_of(bucket, item)
        if (kind, key) in seen:
            return
        entry = _entry_of_item(bucket, item, by_id)
        uri = entry["locations"][0]["uri"] if entry and entry.get("locations") else None
        if uri and prefixes and _in_any(uri, prefixes):
            return
        if uri and later and all(_in_later(loc["uri"], later) for loc in entry["locations"]):
            return  # 同一份內容也在先讀的夾裡的照讀
        if source is not None and kind != "synthesis" and inventory.split_uri(uri or "")[0] != source:
            return
        seen.add((kind, key))
        if kind == "cards" and main_only(entry, locked):
            got["main"].append((bucket, key, item))
        elif bucket == "synthesis_broken" and not _fixable(vault, ctx, item):
            got["main"].append((bucket, key, item))  # 找不到是誰的綜合卡：製卡助手沒材料修，留給主對話
        elif bucket in ("synthesis_broken", "synthesis_stale") and _unconfirmed(vault, ctx, bucket, item) is not None:
            return  # 名字還沒確認：asks 先問（R5）
        else:
            got[kind].append((bucket, key, item))  # 日程照卡抽，主對話做的卡也交得出去
    for bucket in CARD_BUCKETS:
        for item in out.get(bucket) or []:
            if bucket == "broken" and not (item.get("id") and item.get("header")):
                continue
            place("cards", bucket, item)
    for bucket in AGENDA_BUCKETS:
        for item in out.get(bucket) or []:
            place("agenda", bucket, item)
    for bucket in SYNTHESIS_BUCKETS:
        for item in out.get(bucket) or []:
            if bucket == "synthesis_new" and not item.get("confirmed"):
                continue  # 名字沒確認的等 asks
            place("synthesis", bucket, item)
    return got


def _fixable(vault, ctx, item):
    try:
        return _context(vault, ctx).owner(item["path"]) is not None
    except ValueError:  # 實體清單讀不到：照舊交出去，製卡助手回報做不成
        return True


def _context(vault, ctx):
    if not ctx:
        ctx.append(_SynthesisContext(vault))
    return ctx[0]


def _unconfirmed(vault, ctx, bucket, item):
    """壞的或要更新的綜合卡，它的實體還沒確認名字（source inferred）就回那個實體，否則 None；實體清單讀不到回 None。"""
    try:
        c = _context(vault, ctx)
    except ValueError:
        return None
    e = c.entity(item.get("entity_id")) if bucket == "synthesis_stale" else c.owner(item["path"])
    return e if e is not None and e.get("source") == "inferred" else None


NAME_QUESTION = "我要幫「{name}」（{type}，{mounted}）整理一頁現況：名字這樣叫對嗎？它跟其他{type}是同一件嗎？"
MOUNTED = "掛了 {n} 份檔"
NO_CARDS_YET = "還沒做卡"  # 掛 0 份（卡還沒做或都拿掉了）不說「掛了 0 份檔」（build 交界）


def unconfirmed_names(vault, out):
    """synthesis_broken、synthesis_stale 裡實體還沒確認名字的：[{"entity_id","name","type","question"}]，同一個實體一題，
    synthesis_new 已經在問的不重複（plan 的名字題，第三輪修 R5）。問法跟 synthesis_new 的同一句。"""
    asked = {i.get("entity_id") for i in out.get("synthesis_new") or [] if not i.get("confirmed")}
    ctx, got = [], []
    for bucket in ("synthesis_broken", "synthesis_stale"):
        for item in out.get(bucket) or []:
            e = _unconfirmed(vault, ctx, bucket, item)
            if e is None or e["id"] in asked:
                continue
            asked.add(e["id"])
            n = len(_context(vault, ctx).mounts.get(e["name"], []))
            got.append({"entity_id": e["id"], "name": e["name"], "type": e.get("type"),
                        "question": NAME_QUESTION.format(name=e["name"], type=e.get("type"),
                                                         mounted=MOUNTED.format(n=n) if n else NO_CARDS_YET)})
    return got


def waiting(vault, out, parts=None):
    """要整理的份數（plan 的門檻與 announce、開場、cards status、cards stop 同一個數）：new、stale、unlinked 加 agenda_unscanned，
    扣掉還沒清的排除夾裡的；一份只算一次。主對話自己做的（線上文件、可以讀的密碼檔、用密碼打開的）照算，不然它們永遠不會被提醒
    （22 第一輪驗後）。記成有密碼還沒打開、記過讀不到的連結，todo 本來就不列。同一種的加密 PDF 由 plan 另外加。"""
    return waiting_parts(vault, out, parts)["total"]


def waiting_parts(vault, out, parts=None):
    """waiting 拆開講（B 段落差 5：停完印 61，客戶看不出是 49 份還沒做卡、1 份線上文件、11 份卡做好了還沒抽日程）：
    {"cards"（交給製卡助手做卡的）,"main"（我自己做的）,"agenda"（卡做好了還沒抽日程的）,"total"}。"""
    parts = parts if parts is not None else split(vault, out)
    cards_ = {k for b, k, _i in parts["cards"] if b in ("new", "stale", "unlinked")}
    main = {k for b, k, _i in parts["main"] if b in ("new", "stale", "unlinked")} - cards_
    agenda_ = {k for b, k, _i in parts["agenda"] if b == "agenda_unscanned"} - cards_ - main
    return {"cards": len(cards_), "main": len(main), "agenda": len(agenda_), "total": len(cards_) + len(main) + len(agenda_)}


def paused_left_text(parts):
    """停在一半還剩什麼（#85 裁定 12 #9）：照檔算、跟 waiting_parts 同一個數，沒整理的（做卡＋我自己做的）與卡好了在補日程的
    分開講，只有一種只講那種：「還有 3 份沒整理、2 份在補日程」。"""
    todo = parts["cards"] + parts["main"]
    bits = [f"{todo} 份沒整理" if todo else "", f"{parts['agenda']} 份在補日程" if parts["agenda"] else ""]
    return "還有 " + "、".join(b for b in bits if b)


def _collect(vault):
    from kb._lib import cards
    from kb._lib import sources as sources_lib
    return cards.collect(vault, sources_lib.load(vault))


def _settings(vault):
    return {k: config.get(vault, k) for k in ("card_batch_size", "card_parallel", "synthesis_batch_size",
                                               "card_batch_expire_minutes", "card_batch_idle_minutes", "card_self_max")}


UNATTENDED_ENV = "WILLY_UNATTENDED"  # 定時自動整理（B-821）跑 claude -p 時設 1：不問人、主對話自己做到收尾


def unattended():
    return os.environ.get(UNATTENDED_ENV) == "1"


def busy_any(vault):
    """任何對話有認領中的批次（定時自動整理這輪跳過，B-821 第 1 點第 2 步）；batches.json 讀不懂也當忙（不冒險）。"""
    st = _settings(vault)
    try:
        data = load(vault)
    except Unreadable:
        return True
    return bool(_claimed(data, _now(), st["card_batch_expire_minutes"], st["card_batch_idle_minutes"]))


def session_times(vault, session_id):
    """這個對話派的批次最近有動靜的時間（派出、子代理動過、job 關掉）：建置的對話還在不在做（build.active）。"""
    try:
        data = load(vault)
    except ValueError:
        return []
    got = [x.get(k) for x in data["batches"] if _job_session(data, x) == session_id for k in ("created", "last_seen")]
    got += [j.get(k) for j in data["jobs"] if j.get("session_id") == session_id for k in ("created", "closed")]
    return [t for t in map(_parse, got) if t is not None]


def _build_job(vault, data, session_id):
    """新開的 job 算建置的嗎（D-650，進度照建置的說法講）：建置還沒做完；或交付後接著讀先不讀的夾，那個對話的第一個 job。"""
    from kb._lib import build
    try:
        b = build.load(vault)
    except ValueError:
        return False
    if b is None:
        return False
    if b["step"] != "done":
        return True
    return b.get("continuing") == session_id and not any(
        j.get("session_id") == session_id and j.get("build") == "rest" for j in data["jobs"])


def helper_mode(vault):
    """誰做卡（#85，D-561），全程式只在這裡判斷：回 always｜never｜ask。建置還沒做完：build.json 的 helper on → always、
    off 或還沒答 → never，不看 card_helper；其他照 card_helper（讀不懂的 config.get 已記 log 回預設 always，D-563）。"""
    if unattended():  # -p 結束就沒人收背景子代理的尾：一律主對話自己做（B-821 第 2 點）
        return "never"
    from kb._lib import build
    try:
        b = build.load(vault)
    except ValueError:  # build.json 讀不懂：照平常的設定
        b = None
    if b is not None and b.get("step") != "done":
        return "always" if b.get("helper") == "on" else "never"
    return config.get(vault, "card_helper")


def main_does(mode, cards_n, self_max):
    """新開的整理由主對話自己做嗎（#85）：ask、never 一律是；always 只在做卡份數 cards_n 在 card_self_max 內（#48，D-531）。
    dispatch 與 plan 的 announce 共用這一個判斷。"""
    return mode != "always" or 0 < cards_n <= self_max


def _is_self(job):
    """這個 job 是主對話自己做的（#48、#85）。"""
    return bool((job or {}).get("self"))


def job_is_self(vault, job_id):
    """dispatch 回的 job 編號是主對話自己做的嗎（cards dispatch 人讀行照誰做說，#85 裁定 6）；找不到回 False。"""
    try:
        data = load(vault)
    except ValueError:
        return False
    return _is_self(next((j for j in data["jobs"] if j.get("job") == job_id), None))


def prefix():
    return f'python "{plugin_root().as_posix()}/scripts/kb.py"'


def _prompt(vault, session_id):
    """這個對話是 Codex（turn.py 每句替 Codex 的對話標 codex）就給 PROMPT_CODEX，其他照 Claude 版的 PROMPT（#56 決策 2：
    Claude 的製卡助手由 SubagentStop 收尾，不能叫它自己 --done）。"""
    try:
        sess = turn._read_turn(turn._session_file(vault, session_id)) if session_id else None
    except Exception:  # noqa: BLE001  讀不到當 Claude：多半是終端機跑的
        sess = None
    return PROMPT_CODEX if (sess or {}).get("codex") else PROMPT


def maker():
    """製卡者說明的絕對路徑（Codex：prompt 指過去；執行時算、不存，D-019）。"""
    return f'"{plugin_root().as_posix()}/agents/card-maker.md"'


def _what(kind, n):
    if kind == ADOPT:
        return f"讀{KIND_TEXT[kind]} {n} 段"
    return f"{KIND_TEXT[kind]} {n} 張" if kind == "synthesis" else f"{KIND_TEXT[kind]} {n} 份"


def check_source(vault, source):
    """--source 的別名要登記過；不是丟 Refused（一字不差的拒絕句，第一輪修）。"""
    from kb._lib import sources as sources_lib
    if source is not None and source not in {s["alias"] for s in sources_lib.load(vault).entries}:
        raise Refused(NO_SOURCE.format(source))


# ---------- 沒做成的（S2） ----------

def _record_failures(vault, data, job, parts_all, now):
    """這個 job 做完（done）的批次裡、現在還在待做的項目記進 job.failed（原因取回報抄的，沒有用 FAIL_TEXT）；
    做卡的項目另記進 failures（跨 job），同一份指紋沒變、兩個 job 都沒做成就照讀不到記進待處理。回有沒有改到。"""
    pending_now = {(k, key) for k in KINDS for _b, key, _i in parts_all[k]}
    failed = job.setdefault("failed", {})
    changed = False
    by_id = None
    for b in data["batches"]:
        if b.get("job") != job["job"] or b.get("status") != "done":
            continue
        for key in b.get("items") or []:
            told = (b.get("failed") or {}).get(key)
            waiting_still = (b["kind"], key) in pending_now
            if key in failed or not (waiting_still or told):  # 回報沒做成、又已不在待做（記成有密碼等）也算沒做成（B-821）
                continue
            reason = told or FAIL_TEXT
            failed[key] = {"kind": b["kind"], "reason": reason}
            changed = True
            if b["kind"] == "cards" and waiting_still:
                by_id = by_id if by_id is not None else _by_id(vault)
                _cross_job(vault, data, job, key, reason, by_id.get(key))
    return changed


def _cross_job(vault, data, job, key, reason, entry):
    from kb._lib import cards, pending
    fp = cards.current_fp(entry) if entry else None
    rec = data.setdefault("failures", {}).get(key)
    if rec is None or rec.get("fp") != fp:
        rec = {"fp": fp, "jobs": [], "reason": reason}
    if job["job"] not in rec["jobs"]:
        rec["jobs"].append(job["job"])
    rec["reason"] = reason
    data["failures"][key] = rec
    if len(rec["jobs"]) >= 2 and entry is not None:
        label = pending.file_label(entry["locations"][0]["uri"]) if entry.get("locations") else f"「{key}」"
        pending.add(vault, "unreadable", [key], f"{label}讀不到", TWICE_TEXT.format(reason), job["turn"])


# ---------- dispatch ----------

def _only_ids(parts, ids):
    """--ids：只留 cards 裡那幾份與那幾份卡的日程重對（agenda_recheck，出處卡在 ids 裡），抽日程、綜合卡、主對話做的不派
    （建置抽樣，build 第 6 點；製作中裁定 17：md 改了她沒說整理，日程也跟著重對）。"""
    want = set(ids)
    got = {k: [] for k in parts}
    got["cards"] = [x for x in parts["cards"] if x[1] in want]
    got["agenda"] = [x for x in parts.get("agenda") or [] if x[0] == "agenda_recheck" and x[2].get("card") in want]
    return got


def absorb_tag_edits(vault, turn_id):
    """重寫綜合卡前先收她在 Obsidian 手改的標籤行（標籤記在實體上裁定 11）：合字典的照 --from-card 寫進正本（算她說的），
    不合字典的記待處理 tag_edit。回這次不派的實體編號：卡上還有不合字典的標籤行（新認出的，加上已在問、卡還沒改好的）。"""
    from kb._lib import entities, pending
    from kb.lint.checks import tag_edits
    skip = set()
    for g in entities.copy_card_edits(vault, None, turn_id):
        if g["bad"]:
            tag_edits.ask(vault, g["entity"], g["bad"], turn_id)
            skip.add(g["entity"]["id"])
    asking = {(i.get("entity_ids") or [None])[0] for i in pending.load(vault)["items"]
              if i.get("kind") == "tag_edit" and i.get("status") == "open"} - skip
    if asking:
        data = entities.load(vault)
        prof = entities._profile(vault)
        for e in data["entities"]:
            if e.get("id") in asking and e.get("card") and entities.locate(vault, e)                     and entities.card_diffs(vault, e, prof)[1]:
                skip.add(e["id"])
    return skip


def _skipped(vault, skip, keys, ctx=None):
    """keys 裡實體在 skip 的：stale、new 的鍵就是實體編號；壞的綜合卡（鍵是卡路徑）照路徑找回是誰的。卡上有字典外的詞
    驗卡就判成壞的，這時照派會照舊正本寫回、把她寫的詞蓋掉（補驗修）；檔頭真的讀不懂的，absorb 認不出手改，不在 skip，照派。"""
    if not skip:
        return set()
    ctx = ctx or _SynthesisContext(vault)
    out = set()
    for k in keys:
        e = ctx.owner(k) if "/" in str(k) else None
        if k in skip or (e is not None and e.get("id") in skip):
            out.add(k)
    return out


def _skip_entities(vault, parts, skip):
    """綜合卡項目裡實體在 skip 的拿掉（壞的綜合卡也算，_skipped）。"""
    gone = _skipped(vault, skip, [x[1] for x in parts["synthesis"]])
    if not gone:
        return parts
    return dict(parts, synthesis=[x for x in parts["synthesis"] if x[1] not in gone])


def dispatch(vault, session_id, turn_id, source=None, ids=None):
    """派工（kb cards dispatch，D-196、D-197）：沿用或新開這個 session 的 job，從沒被認領、這個 job 沒失敗過的項目切批，
    最多到 card_parallel 個 open；順序 cards → agenda → synthesis，前一種有剩或還在跑就不建後一種；synthesis 前算大改動門檻
    （D-075，綜合卡 stale 與 broken 都算），超過又沒同意回 approval。什麼都不剩也沒在跑：job 關掉、回 note_cmd。
    回 {"job","turn","batches","running","left","approval","done","note_cmd","stopped","failed","say"}。
    job 記著 source：之後不帶 --source 的再派照它。這一句剛跑過 cards stop：不派、stopped 是 true（D-200）。
    算 todo 也在鎖裡：子代理剛做完的不會被重切（第一輪修）。
    ids（build 抽樣）：只派這幾份做卡，不在 todo 可派的做卡項目裡的丟 Refused；job 記著，之後不帶 --ids 的再派照它。"""
    check_source(vault, source)
    explicit_ids = bool(ids)
    st = _settings(vault)
    now = _now()
    with lock(vault):
        data = load(vault)
        if taken_over(data, session_id):
            return _taken_over_reply(turn_id, KINDS)
        mine = [j for j in data["jobs"] if j.get("session_id") == session_id]
        if mine and mine[-1].get("status") == "closed" and mine[-1].get("stopped_turn") == turn_id:
            return {"job": None, "turn": turn_id, "batches": [], "running": 0, "left": {k: 0 for k in KINDS},
                    "approval": None, "done": False, "note_cmd": None, "stopped": True, "failed": [], "say": None}
        job = open_job(data, session_id)
        fresh = job is None
        if fresh:
            job = {"job": _new_id("j", {j.get("job") for j in data["jobs"]}), "session_id": session_id, "turn": turn_id,
                   "created": now.strftime(_TIME), "status": "open", "source": source,
                   "unattended": unattended()}  # 自動整理裁定 8：暫停時分得出是不是無人那輪留下的
            if _build_job(vault, data, session_id):
                from kb._lib import build
                job["build"] = "rest" if build.load(vault)["step"] == "done" else "first"
            inherited = _same_turn_failed(data, session_id, turn_id)
            if inherited:
                job["failed"] = inherited
            if ids:
                job["ids"] = list(ids)
        else:
            if source is None:
                source = job.get("source")
            if ids is None:
                ids = job.get("ids")
        skip = absorb_tag_edits(vault, turn_id)
        out = _collect(vault)
        parts_all = _skip_entities(vault, split(vault, out), skip)
        parts = _skip_entities(vault, split(vault, out, source), skip) if source is not None else parts_all
        if ids:
            if explicit_ids:  # 這一句給的 --ids：job 開著也驗（做過的那幾份算認得，build 第一輪修 S3）
                known = {x[1] for x in parts["cards"]} | {k for b in data["batches"] if b.get("job") == job["job"]
                                                          for k in b.get("items") or []}
                missing = [i for i in ids if i not in known]
                if missing:
                    raise Refused(NO_IDS.format("、".join(missing)))
            parts = _only_ids(parts, ids)
        changed = False if fresh else _record_failures(vault, data, job, parts_all, now)
        failed = job.get("failed") or {}
        jt = job["turn"]
        run = running(data, session_id, now, st["card_batch_expire_minutes"])
        claimed = _claimed(data, now, st["card_batch_expire_minutes"], st["card_batch_idle_minutes"],
                           session_id)  # 任何對話認領中的都扣掉（兩個視窗同時整理不切到同一份）；別的對話沒動靜的不算
        left = {k: [x for x in parts[k] if (k, x[1]) not in claimed and x[1] not in failed] for k in KINDS}
        mode = helper_mode(vault)
        if fresh and any(left.values()) and main_does(mode, len(left["cards"]), st["card_self_max"]):
            job["self"] = True
        elif _is_self(job) and mode == "always" and len(left["cards"]) > st["card_self_max"]:
            job.pop("self")  # 沿用的 job 後來多了一大批：改回派製卡助手（審查 2）
            changed = True
        slots = max(0, (1 if _is_self(job) else st["card_parallel"]) - len(run))  # 主對話一次做一批（_resumed 靠這個）
        made, approval = [], None
        for kind in KINDS:
            busy = any(b["kind"] == kind for b in run)
            if not left[kind]:
                if busy:
                    break
                continue
            if kind == "synthesis":
                tag_flag = job.get("tag_approved")
                approval = _approval(vault, jt, left[kind], st, job, run)
                changed = changed or job.get("tag_approved") != tag_flag
                if approval is WAIT:  # 補標籤的還在跑，別的原因的等它做完再問（裁定 17）
                    approval = None
                    break
                if approval:
                    break
            size = st["synthesis_batch_size"] if kind == "synthesis" else st["card_batch_size"]
            while slots and left[kind]:
                chunk, left[kind] = left[kind][:size], left[kind][size:]
                if kind == "synthesis":  # 補標籤送出去幾張：之後算門檻時從回合已改的扣掉（裁定 25）
                    sent = sum(1 for b, _k, i in chunk if tag_only(b, i) and not i.get("tag_only"))
                    if sent:
                        job["tag_sent"] = job.get("tag_sent", 0) + sent
                bid = _new_id("b", {b.get("batch") for b in data["batches"]})
                made.append({"batch": bid, "job": job["job"], "kind": kind, "items": [x[1] for x in chunk],
                             "source": source, "created": now.strftime(_TIME), "agent_id": None, "status": "open"})
                data["batches"].append(made[-1])
                slots -= 1
            break
        claimed_elsewhere, offline = claim_remote(vault, made, data, now)  # 多人共用 3：每份先推認領標籤，被拒的不做
        if offline:  # 連不上 git：這次全部不派，等連上再整理
            for b in made:
                data["batches"].remove(b)
            made = []
        counts = {k: len(v) for k, v in left.items()}
        others = sum(1 for k in KINDS for x in parts[k] if (k, x[1]) in claimed and x[1] not in failed
                     and not any(x[1] in (b.get("items") or []) and b["kind"] == k for b in run))
        done = not made and not run and approval is None and not any(counts.values()) and not others
        if fresh and (made or approval):
            data["jobs"].append(job)
            changed = True
        if made:
            changed = True
        if done and not fresh:
            job["status"] = "closed"
            job["closed"] = now.strftime(_TIME)
            changed = True
        told = _build_say(data, job, parts_all, out, _has_later(vault)) if job.get("build") and not (fresh and not made) else None
        if changed or told:
            save(vault, data, jt)
    first = fresh and bool(made)
    say = None if (fresh and not made) else _say(first, done, approval, made, run, _done_count(data, job, out), len(failed))
    if job.get("build"):
        say = told
    if _is_self(job) and not done:
        say = None  # 自己當句做完，不說「我在背景整理」
    if not made and not run and others and approval is None:
        say = None if job.get("build") else OTHER_SESSION.format(n=others)  # 別的對話認領著：不說整理完了
    n0 = sum(1 for b in data["batches"] if b.get("job") == job["job"]) - len(made)
    pend = {(k, x[1]) for k in KINDS for x in parts_all[k]}
    shown = _shown(_resumed(job, run) + made, n0, _is_self(job), vault, session_id, pend)
    has_job = not (fresh and not (made or approval))
    wait = {"others": others} if job.get("build") and others and not made and not run else {}  # 建置：等一下再派，不叫她再說（D-650）
    return {**wait, "job": job["job"] if has_job else None, "turn": jt, "batches": shown, "running": len(run), "left": counts,
            "approval": approval, "done": done,
            "note_cmd": f'kb turn note --turn {jt} "{{做了什麼}}"' if done and not fresh else None, "stopped": False,
            "failed": [{"id": k, "kind": v["kind"], "reason": v["reason"]} for k, v in failed.items()],
            "say": say, "offline": offline, "claimed_elsewhere": claimed_elsewhere}


def _self_batch(b, pend=None):
    """主對話自己做的批次：照材料做，做完標 done（做不成的帶 --failed）。items 是還沒做好的份數（pend 是還在待做的
    (kind, key)；被打斷又交回的批次只算剩的，裁定 9 #6）。"""
    n = len(b["items"]) if pend is None else sum(1 for k in b["items"] if (b["kind"], k) in pend)
    return {"batch": b["batch"], "kind": b["kind"], "items": n, "self": True,
            "do": [f"kb cards batch {b['batch']} --json", f"kb cards batch {b['batch']} --done"]}


def _agent_batch(b, n, tpl, pre):
    """派製卡助手的批次：給 Agent 工具的 agent、description、prompt（n 是這個 job 第幾批）。"""
    what = _what(b["kind"], len(b["items"]))
    return {"batch": b["batch"], "kind": b["kind"], "items": len(b["items"]), "agent": AGENT,
            "description": DESCRIPTION.format(n=n, what=what),
            "prompt": tpl.format(batch=b["batch"], what=what, prefix=pre, maker=maker())}


def _resumed(job, run):
    """主對話自己做的 job 還開著的批次（#85 實作疑義 3）：主對話做完一批先 --done 才再 dispatch，dispatch 時還開著的就是被停止
    打斷的，照樣交回去接著做（batch_view 只列沒做完的，做好的不重做），不等認領過期。派製卡助手的不回（助手還在跑）。"""
    return [b for b in run if b.get("job") == job["job"]] if _is_self(job) else []


def _shown(made, n0, is_self, vault, session_id, pend=None):
    if is_self:
        return [_self_batch(b, pend) for b in made]
    pre, tpl = prefix(), _prompt(vault, session_id)
    return [_agent_batch(b, n0 + i + 1, tpl, pre) for i, b in enumerate(made)]


def _say(first, done, approval, made, run, done_n, failed_n):
    """給客戶的那一句（繁中，第二輪修 R2）：第一次派出去說在背景整理；之後每次（收通知再派）說進度；做完說收尾；
    要問大改動、或什麼都沒做的不說（approval 有自己的問句）。"""
    tail = SAY_FAILED.format(n=failed_n) if failed_n else ""
    if first:
        return SAY_FIRST
    if approval is not None:
        return None
    if done:
        if not done_n:
            return SAY_DONE_NONE.format(n=failed_n) if failed_n else None
        return SAY_DONE.format(done=done_n, failed=tail)
    if not (done_n or failed_n):
        return SAY_RUNNING.format(running=len(run) + len(made))
    return SAY_PROGRESS.format(done=done_n, failed=tail, running=len(run) + len(made))


def _has_later(vault):
    from kb._lib import build
    return bool(build.later_prefixes(vault))


def _build_progress(data, phase, out):
    """同一段建置的每個 job 合起來：(做好的, 沒做成的, 講到幾成)。用編號算：中斷後換 job 做完的同一份只算一次。"""
    jobs = [j for j in data["jobs"] if j.get("build") == phase]
    done = set().union(*(_done_keys(data, j, out) for j in jobs))
    failed = {k for j in jobs for k in j.get("failed") or {}} - done
    return done, failed, max([j.get("told", 0) for j in jobs], default=0)


def _build_say(data, job, parts, out, later=False):
    """建置的進度（D-650）：超過 BUILD_SAY_MIN 份的，做卡每過一成講一次「做好 300／3,000 份」，讀完講一次；其他回 None。
    講到幾成記在 job 的 told（改了就要存）。份數：同一段建置的每個 job（接手、排程接著讀的都算）做好的＋還在待做的卡（沒做成的不算）。"""
    done, failed, before = _build_progress(data, job["build"], out)
    did, bad = len(done), len(failed)
    total = did + sum(1 for b, k, _i in parts["cards"] if b in ("new", "stale", "unlinked") and k not in failed)
    if total + bad <= BUILD_SAY_MIN:
        return None
    if did >= total:
        if before == 10:
            return None
        job["told"] = 10
        return (SAY_BUILD_FIRST if later else SAY_BUILD_DONE).format(done=f"{did:,}", failed=SAY_FAILED.format(n=bad) if bad else "")
    tenth = did * 10 // total
    if tenth <= before:
        return None
    job["told"] = tenth
    return SAY_BUILD.format(done=f"{did:,}", total=f"{total:,}")


def _same_turn_failed(data, session_id, turn_id):
    """同一個 session、同一個派工回合裡已經關掉的 job 的 failed（22 第二輪驗後）：同一句話做完又叫一次 dispatch 不算第二次整理，
    沿用它們、不重切、不再記失敗；換了回合才算第二次。"""
    got = {}
    for j in data["jobs"]:
        if j.get("session_id") == session_id and j.get("turn") == turn_id and j.get("status") == "closed":
            got.update(j.get("failed") or {})
    return got


WAIT = object()  # _approval：先不派綜合卡，等在跑的做完


def _approval(vault, jt, items, st, job=None, run=()):
    """綜合卡大改動的問句拿掉了（放寬丙 5，D-322 第 18 件）：永遠回 None，呼叫端的流程不變。"""
    return None


TAG_REASON = "補標籤"


def tag_only(bucket, item):
    """只補標籤的綜合卡項目：synthesis_stale、健檢記的原因全是「補標籤（…）」、內容沒有要改的（added／changed／removed 空）。
    沒有綜合卡的實體補標籤（D-505，項目帶 tag_only: true）也是。"""
    if bucket != "synthesis_stale" or item.get("added") or item.get("changed") or item.get("removed"):
        return False
    reasons = [r for r in str(item.get("reason") or "").split("、") if r]
    return bool(reasons) and all(r.startswith(TAG_REASON) for r in reasons)


# ---------- adopt（build 第 6 點，D-193） ----------

def adopt_chunks(vault):
    """build adopt --extract 切好的段：檔名（001.txt…）照順序。"""
    d = machine.at(vault, ADOPT_POSIX)
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix == ".txt")


def dispatch_adopt(vault, session_id, turn_id):
    """第四種工作（kb cards dispatch --adopt）：段分批交給 card-maker 讀，回報口述、規則、日程、待確認的候選。
    跟 dispatch 同一套認領、同時幾個；做完（批次 done）的段不再派，回報「- <段>：<原因>」的記進 failed。
    回 dispatch 同樣的鍵（left 是 {"adopt": n}）。這一句剛跑過 cards stop：不派。"""
    names = adopt_chunks(vault)
    if not names:
        raise Refused(NO_CHUNKS)
    st = _settings(vault)
    now = _now()
    with lock(vault):
        data = load(vault)
        if taken_over(data, session_id):
            return _taken_over_reply(turn_id, (ADOPT,))
        mine = [j for j in data["jobs"] if j.get("session_id") == session_id and j.get("kind") == ADOPT]
        if mine and mine[-1].get("status") == "closed" and mine[-1].get("stopped_turn") == turn_id:
            return {"job": None, "turn": turn_id, "batches": [], "running": 0, "left": {ADOPT: 0}, "approval": None,
                    "done": False, "note_cmd": None, "stopped": True, "failed": [], "say": None}
        job = _open_adopt(data, session_id)
        fresh = job is None
        if fresh:
            job = {"job": _new_id("j", {j.get("job") for j in data["jobs"]}), "session_id": session_id, "turn": turn_id,
                   "created": now.strftime(_TIME), "status": "open", "kind": ADOPT}
            if helper_mode(vault) != "always":  # 讀舊 wiki 也照誰做（#85 實作疑義 1）
                job["self"] = True
        run = running(data, session_id, now, st["card_batch_expire_minutes"])
        mine_b = [b for b in data["batches"] if b.get("job") == job["job"]]
        read = {k for b in mine_b if b.get("status") == "done" for k in b.get("items") or []}
        failed = {k: v for b in mine_b if b.get("status") == "done" for k, v in (b.get("failed") or {}).items()}
        claimed = {k for b in run if b.get("kind") == ADOPT for k in b.get("items") or []}
        left = [n for n in names if n not in read and n not in claimed]
        slots = max(0, (1 if _is_self(job) else st["card_parallel"]) - len(run))
        made = []
        while slots and left:
            chunk, left = left[:ADOPT_BATCH_CHUNKS], left[ADOPT_BATCH_CHUNKS:]
            bid = _new_id("b", {b.get("batch") for b in data["batches"]})
            made.append({"batch": bid, "job": job["job"], "kind": ADOPT, "items": chunk, "source": None,
                         "created": now.strftime(_TIME), "agent_id": None, "status": "open"})
            data["batches"].append(made[-1])
            slots -= 1
        busy = [b for b in run if b.get("kind") == ADOPT and b.get("job") == job["job"]]
        done = not made and not busy and not left
        changed = bool(made)
        if fresh and made:
            data["jobs"].append(job)
        if done and not fresh:
            job["status"], job["closed"] = "closed", now.strftime(_TIME)
            job["failed"] = {k: {"kind": ADOPT, "reason": v} for k, v in failed.items()}
            changed = True
        if changed:
            save(vault, data, job["turn"])
    tail = SAY_ADOPT_FAILED.format(n=len(failed)) if failed else ""
    if done and not fresh:
        say = SAY_ADOPT_DONE.format(failed=tail)
    elif fresh and not made or _is_self(job):  # 主對話自己讀：當句讀完，不說在背景整理
        say = None
    elif fresh:
        say = SAY_ADOPT_FIRST
    else:
        say = SAY_ADOPT_PROGRESS.format(done=len(read - set(failed)), failed=tail, running=len(busy) + len(made))
    shown = _shown(_resumed(job, busy) + made, len(mine_b), _is_self(job), vault, session_id)
    return {"job": job["job"] if not (fresh and not made) else None, "turn": job["turn"], "batches": shown,
            "running": len(busy), "left": {ADOPT: len(left)}, "approval": None, "done": done and not fresh,
            "note_cmd": f'kb turn note --turn {job["turn"]} "{{做了什麼}}"' if done and not fresh else None,
            "stopped": False, "failed": [{"id": k, "kind": ADOPT, "reason": v} for k, v in failed.items()], "say": say}


def _adopt_view(vault, b):
    d = (machine.at(vault, ADOPT_POSIX)).resolve()
    items = [{"name": n, "chunk": (d / n).as_posix()} for n in b.get("items") or [] if (d / n).is_file()]
    return {"batch": b["batch"], "kind": ADOPT, "prefix": prefix(), "read": read_list(ADOPT),
            "items": items, "report": ADOPT_REPORT.replace("<批次>", b["batch"])}


# ---------- batch ----------

def batch_view(vault, batch_id, agent_id=None):
    """card-maker 拿自己那批（kb cards batch）：項目照 todo 的欄位、多 bucket（來自哪一桶；不用 type，synthesis_new 的
    type 是實體型別）；做完了的項目不再列。批次不在、不是 open、或過期丟 Refused。agent_id 給了就記上這批（第一次記、之後不換）。"""
    st = _settings(vault)
    now = _now()
    data = load(vault)
    b = next((x for x in data["batches"] if x.get("batch") == batch_id), None)
    if b is None or not live(b, now, st["card_batch_expire_minutes"], _agents(data)):
        raise Refused(STOPPED)
    if agent_id and not b.get("agent_id"):
        with lock(vault):
            data = load(vault)
            b2 = next((x for x in data["batches"] if x.get("batch") == batch_id), None)
            if b2 is not None and not b2.get("agent_id"):
                b2["agent_id"] = agent_id
                b2["last_seen"] = now.strftime(_TIME)
                job = _job_of(data, b2) or {}
                save(vault, data, job.get("turn") or turn.current(vault)["turn"])
    if b["kind"] == ADOPT:
        return _adopt_view(vault, b)
    skip = set()
    if b["kind"] == "synthesis":
        skip = absorb_tag_edits(vault, (_job_of(data, b) or {}).get("turn") or turn.current(vault)["turn"])
    out = _collect(vault)
    base = Path(vault).resolve()
    gone = _skipped(vault, skip, b.get("items") or [])
    want = [k for k in b.get("items") or [] if k not in gone]
    buckets = {"cards": CARD_BUCKETS, "agenda": AGENDA_BUCKETS, "synthesis": SYNTHESIS_BUCKETS}[b["kind"]]
    found = {}
    ctx = None
    for bucket, item in _todo_items(out, buckets):
        k = key_of(bucket, item)
        if k in want and k not in found:
            if bucket == "synthesis_broken":
                ctx = ctx or _SynthesisContext(vault)
                item = ctx.material(item) or item
            found[k] = dict(item, bucket=bucket)
            if bucket == "synthesis_new" and (base / item.get("path", "")).is_file() and item.get("path"):
                found[k]["existing_card"] = item["path"]  # 目標已經有檔（別的批次剛寫過）：先 Read、紀事只增（A 段修）
    return {"batch": batch_id, "kind": b["kind"], "prefix": prefix(), "vault": base.as_posix(),
            "read": read_list(b["kind"], [found[k]["bucket"] for k in want if k in found]),
            "items": [_with_abs(base, found[k]) for k in want if k in found], "profile": out.get("profile"),
            "entities": out.get("entities")}


REL_KEYS = ("dir", "existing_card", "path", "target", "card_path")


def _is_abs(text):
    return bool(re.match(r"^[A-Za-z]:[\\/]", text)) or text.startswith(("/", "\\"))


def _with_abs(base, item):
    """項目裡相對總資料夾的路徑各多一個 <鍵>_abs（絕對、正斜線）；本來就是絕對路徑的（原檔的 path）不動。"""
    got = dict(item)
    for key in REL_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value and not _is_abs(value):
            got[key + "_abs"] = (base / value).as_posix()
    return got


# ---------- status、stop ----------

def _done_count(data, job, out):
    """這次做好幾份：這個 job 的 cards 批次裡、現在已不在待做的卡。"""
    return len(_done_keys(data, job, out)) if job is not None else 0


def _done_keys(data, job, out):
    pending_keys = {key_of(b, i) for b, i in _todo_items(out, CARD_BUCKETS)}
    mine = [b for b in data["batches"] if b.get("job") == job["job"] and b.get("kind") == "cards"]
    items = {k for b in mine for k in b["items"]}
    told = {k for b in mine for k in b.get("failed") or {}} | set(job.get("failed") or {})  # 回報沒做成的不算做好（B-821）
    return items - pending_keys - told


def status(vault, session_id):
    """只讀：{"job","running":[{"batch","kind","items"}],"in_progress"（還在做的份數）,"done","left":{kind: n}（還沒派的）,
    "waiting","waiting_parts","failed","unread"（現在打不開的卡，路徑）,"last"（沒有 open 的 job 時：這個對話最後一次整理 {"job","done","stopped"}）,
    "jobs"（這個對話的整理紀錄，舊到新：{"job","turn","created","closed","status","cards"（寫好了的卡）}；整批重做照這個標），
    "other_jobs"（別的對話的，同樣的欄位）}。"""
    st = _settings(vault)
    now = _now()
    data = load(vault)
    out = _collect(vault)
    parts = split(vault, out)
    job = open_job(data, session_id)
    run = running(data, session_id, now, st["card_batch_expire_minutes"]) if job else []
    claimed = _claimed(data, now, st["card_batch_expire_minutes"], st["card_batch_idle_minutes"], session_id)
    failed = (job or {}).get("failed") or {}
    left = {k: sum(1 for x in parts[k] if (k, x[1]) not in claimed and x[1] not in failed) for k in KINDS}
    mine = [j for j in data["jobs"] if j.get("session_id") == session_id and j.get("kind") != ADOPT]
    last = None
    if job is None and mine:
        last = {"job": mine[-1]["job"], "done": _done_count(data, mine[-1], out), "stopped": bool(mine[-1].get("stopped_turn")),
                "paused": bool(mine[-1].get("paused"))}
    pending_keys = {key_of(b, i) for b, i in _todo_items(out, CARD_BUCKETS)}
    have = set(cards_lib_ids(vault))

    def row(j):
        return {"job": j["job"], "turn": j.get("turn"), "created": j.get("created"), "closed": j.get("closed"),
                "status": j.get("status"), "cards": sum(1 for k in j["items"] if k in have and k not in pending_keys)}
    every = jobs_of(data)
    pend = {(k, x[1]) for k in KINDS for x in parts[k]}  # 還沒做好的（批次裡做好了的不算還在做）
    return {"job": job["job"] if job else None,
            "running": [{"batch": b["batch"], "kind": b["kind"], "items": len(b["items"])} for b in run],
            "in_progress": sum(1 for b in run for k in b.get("items") or [] if (b["kind"], k) in pend),
            "done": _done_count(data, job, out), "left": left, "waiting": waiting(vault, out, parts),
            "waiting_parts": waiting_parts(vault, out, parts), "failed": len(failed), "last": last,
            "unread": [i["path"] for i in out.get("broken") or [] if i.get("unread")],
            "jobs": [row(j) for j in every if j.get("session_id") == session_id],
            "other_jobs": [row(j) for j in every if j.get("session_id") != session_id]}


def cards_lib_ids(vault):
    """寫好了的檔案卡編號（清冊 active 的）。"""
    from kb._lib import cards
    return [e["id"] for e, _c in cards.active_cards(vault)]


def stop(vault, session_id, turn_id=None, paused=False):
    """停（D-200）：這個 session 的 open 批次改 released、job 關掉（記 stopped_turn：這一句之後收到的通知不再派；paused：
    hook 停在一半的，job 另記 paused，#85 裁定 7）；
    回 {"job","agents","done","left"}，沒有 job 回 None。
    agents 是要停的子代理：這些批次記的 agent_id，加上這個 job 回合裡還沒收到 SubagentStop 的。"""
    now = _now()
    with lock(vault):
        out = _collect(vault)
        data = load(vault)
        job = open_job(data, session_id)
        adopt = _open_adopt(data, session_id)
        if adopt is not None:  # 讀舊 wiki 的也一起停
            adopt["status"], adopt["closed"], adopt["stopped_turn"] = "closed", now.strftime(_TIME), turn_id
        job = job or adopt
        if job is None:
            return None
        agents = []
        for b in data["batches"]:
            if b.get("status") == "open" and _job_session(data, b) == session_id:
                b["status"] = "released"
                if b.get("agent_id"):
                    agents.append(b["agent_id"])
        agents += [a["agent_id"] for a in data["agents"] if a.get("session_id") == session_id
                   and a.get("turn") == job["turn"] and not a.get("stopped")]
        job["status"] = "closed"
        job["closed"] = now.strftime(_TIME)
        job["stopped_turn"] = turn_id
        if paused:
            job["paused"] = True
            job["unattended"] = unattended()  # 自動整理裁定 8：記的是誰暫停的（人接著做無人開的再停，算人的）
        save(vault, data, job["turn"])
    parts = split(vault, out)
    return {"job": job["job"], "turn": job["turn"], "agents": list(dict.fromkeys(agents)),
            "done": _done_count(data, job, out), "left": waiting(vault, out, parts),
            "waiting_parts": waiting_parts(vault, out, parts)}


def release_session(vault, session_id, turn_id, by=None):
    """接手建置（build 第一輪修 S1）：前一個對話（session_id）open 的 job 關掉、open 批次放掉（released），項目回到可派；
    不記 stopped_turn（不是那一句說了停）。那個對話記進 revoked（之後不准再派，A 段修）；接手的對話（by）若被記過就拿掉。
    回放掉的批數。"""
    if not session_id:
        return 0
    now = _now()
    with lock(vault):
        data = load(vault)
        revoked = data.setdefault("revoked", {})
        revoked[session_id] = {"time": now.strftime(_TIME), "by": by}
        revoked.pop(by, None)
        n = 0
        for b in data["batches"]:
            if b.get("status") == "open" and _job_session(data, b) == session_id:
                b["status"] = "released"
                n += 1
        jobs = [j for j in data["jobs"] if j.get("session_id") == session_id and j.get("status") == "open"]
        for j in jobs:
            j["status"], j["closed"], j["released_by_takeover"] = "closed", now.strftime(_TIME), True
        save(vault, data, turn_id)
    return n


def taken_over(data, session_id):
    """這個對話的整理已經被別的對話接手了嗎（revoked）。"""
    return bool(session_id) and session_id in (data.get("revoked") or {})


def _taken_over_reply(turn_id, kinds):
    return {"job": None, "turn": turn_id, "batches": [], "running": 0, "left": {k: 0 for k in kinds}, "approval": None,
            "done": False, "note_cmd": None, "stopped": True, "taken_over": True, "failed": [], "say": TAKEN_OVER}


def close_ids_job(vault, session_id, turn_id):
    """done sample（build 第一輪修 S3）：這個 session 用 --ids 開、還開著的 job 收掉，下一次 dispatch 開新的 job 全量切。回有沒有收。"""
    if not _path(vault).is_file():
        return False
    with lock(vault):
        data = load(vault)
        job = open_job(data, session_id)
        if job is None or not job.get("ids"):
            return False
        job["status"], job["closed"] = "closed", _now().strftime(_TIME)
        save(vault, data, turn_id)
    return True


def ids_running(vault, session_id):
    """這個 session 用 --ids 開的 job 還在跑的批數（done sample 的前提）。"""
    try:
        data = load(vault)
    except ValueError:
        return 0
    job = open_job(data, session_id)
    if job is None or not job.get("ids"):
        return 0
    run = running(data, session_id, _now(), _minutes(vault))
    return sum(1 for b in run if b.get("job") == job["job"])


def retry_failed(vault, session_id, turn_id):
    """kb build redo cards（D-650）：這個對話沒做成的再試一次（同一個原因失敗一大片、修好之後）。沒做成的紀錄拿掉、
    那幾批改成放掉的（不然下次派工又照做完了還在待做記成沒做成），下一次 dispatch 重切。在跑的批次不動。
    沒回到待做的（記進待處理、讀不到的）紀錄留著，不然會算成做好。回幾份。"""
    if not _path(vault).is_file():
        return 0
    with lock(vault):
        data = load(vault)
        parts = split(vault, _collect(vault))
        back, keys = {x[1] for k in KINDS for x in parts[k]}, set()

        def drop(row):  # 回到待做的拿掉，其他留著
            keys.update(set(row.get("failed") or {}) & back)
            if row.get("failed"):
                row["failed"] = {k: v for k, v in row["failed"].items() if k not in back}
        for j in data["jobs"]:
            if j.get("session_id") == session_id and j.get("kind") != ADOPT:
                drop(j)
        for b in data["batches"]:
            if b.get("status") == "done" and _job_session(data, b) == session_id:
                drop(b)
                if keys & set(b.get("items") or []):
                    b["status"] = "released"
        if not keys:
            return 0
        for k in keys:
            (data.get("failures") or {}).pop(k, None)
        save(vault, data, turn_id)
    return len(keys)


def given_up(vault):
    """沒做成的（每個 job 的 failed）：[{"id","kind","reason","self"}]，同一個只列一次（建置報告，S7）；self 是那個 job
    主對話自己做的（#85：報告照誰做的分說法）。"""
    try:
        data = load(vault)
    except ValueError:
        return []
    got = {}
    for j in data["jobs"]:
        for k, v in (j.get("failed") or {}).items():
            got[k] = {"id": k, "kind": v.get("kind"), "reason": v.get("reason"), "self": _is_self(j)}
    return list(got.values())


# ---------- 子代理 ----------

def agent_start(vault, session_id, agent_id):
    """SubagentStart：記 agent_id → 回合（這個 session open 的 job 的回合，沒有 job 取 session 的目前回合）。回那個回合。"""
    with lock(vault):
        data = load(vault)
        job = open_job(data, session_id) or _open_adopt(data, session_id)
        if job is not None:
            tid = job["turn"]
        else:
            now_turn = turn._read_turn(turn._session_file(vault, session_id)) if session_id else None
            tid = (now_turn or turn.current(vault, session_id))["turn"]
        if any(a.get("agent_id") == agent_id for a in data["agents"]):
            return next(a["turn"] for a in data["agents"] if a.get("agent_id") == agent_id)
        data["agents"].append({"agent_id": agent_id, "session_id": session_id, "turn": tid,
                               "started": _now().strftime(_TIME)})
        save(vault, data, tid)
    return tid


def report_failures(message):
    """card-maker 的回報裡「- <編號>：<原因>」那幾行 → {編號: 原因}（原因不轉述給客戶以外的地方，只給 tell）。"""
    got = {}
    for line in str(message or "").splitlines():
        m = _REPORT_LINE.match(line)
        if m:
            got[m.group(1)] = m.group(2)[:200]
    return got


def adopt_agent(vault, agent_id):
    """這個子代理目前認領的是讀舊 wiki 的批次嗎（守門擋它寫檔，build 第一輪修 S8）；讀不到回 False。"""
    try:
        data = load(vault)
    except ValueError:
        return False
    return any(b.get("agent_id") == agent_id and b.get("status") == "open" and b.get("kind") == ADOPT
               for b in data["batches"])


def agent_stop(vault, session_id, agent_id, message=None):
    """SubagentStop：這個子代理記上的 open 批次改 done（回報裡沒做成的原因抄進批次的 failed）、agents 那筆記 stopped。
    沒認領過批次就停了（第一次 cards batch 之前死掉）：這個 session 還沒人認領的批次比還在跑、沒認領的子代理多出來的，
    從新的放掉（released），不用等過期（第一輪修）。回它的回合（沒記過回 None）。"""
    reasons = report_failures(message)
    now = _now()
    with lock(vault):
        data = load(vault)
        agent = next((a for a in data["agents"] if a.get("agent_id") == agent_id
                      and (not session_id or a.get("session_id") == session_id)), None)
        if agent is None:
            return None
        claimed = False
        for b in data["batches"]:
            if b.get("agent_id") == agent_id and b.get("status") == "open":
                b["status"] = "done"
                b["failed"] = {k: v for k, v in reasons.items() if k in (b.get("items") or [])}
                claimed = True
        agent["stopped"] = now.strftime(_TIME)
        if not claimed:
            _release_orphans(data, agent.get("session_id"), now, _minutes(vault))
        save(vault, data, agent["turn"])
        finished = [k for b in data["batches"] if b.get("agent_id") == agent_id and b.get("kind") == "cards"
                    for k in b.get("items") or [] if k not in (b.get("failed") or {})]
    try:
        release_claims(vault, finished)  # 多人共用 3：做完的卡刪認領標籤；收不掉的留給健檢清
    except Exception as e:  # noqa: BLE001
        from kb._lib import ledger
        ledger.log_error(vault, f"認領標籤沒收掉：{type(e).__name__}: {str(e)[:100]}", source="batches")
    return agent["turn"]


def batch_done(vault, batch_id, failed=()):
    """Codex（Codex版 spec 裁定 8）：交給製卡者（子代理，或沒有子代理時主對話）的批次由它自己記成做完，取代 SubagentStop 的
    agent_stop；self 的 job（#48）走 self_done，這裡不收。認領中（跟 batch_view 同一個 live 判斷）就改 done、`failed`
    （「<編號>：<原因>」）只收這批的編號、做完的卡收認領標籤，回那批（多 `ignored`：不是這批的編號，不存；`turn`：job 的回合，
    給工作日誌補「改了」）；self 的批次丟 Refused（照 #48）；不在、停了、做完了、放掉了、過期了回 None、不改（過期的照舊放回去重派；
    review：記成 done 會把沒做的當沒做成、不再派）。不驗產物：這批還在待做清單的，下次 dispatch 記成沒做成（預設原因）。"""
    reasons = report_failures(_failed_lines(failed))
    minutes = _settings(vault)["card_batch_expire_minutes"]
    with lock(vault):
        data = load(vault)
        b = next((x for x in data["batches"] if x.get("batch") == batch_id), None)
        job = (_job_of(data, b) if b is not None else None) or {}
        if b is not None and _is_self(job):
            raise Refused(NOT_SELF if b.get("status") == "open" else STOPPED)  # self 的批次：別的對話來收，照 #48 的話拒絕
        if b is None or not live(b, _now(), minutes, _agents(data)):
            return None
        b["status"] = "done"
        b["failed"] = {k: v for k, v in reasons.items() if k in (b.get("items") or [])}
        tid = job.get("turn") or turn.current(vault)["turn"]
        save(vault, data, tid)
    if b["kind"] == "cards":
        try:
            release_claims(vault, [k for k in b.get("items") or [] if k not in b["failed"]])
        except Exception as e:  # noqa: BLE001  同 agent_stop：收不掉的留給健檢清
            from kb._lib import ledger
            ledger.log_error(vault, f"認領標籤沒收掉：{type(e).__name__}: {str(e)[:100]}", source="batches")
    return dict(b, ignored=[k for k in reasons if k not in (b.get("items") or [])], turn=tid)


def self_done(vault, session_id, batch_id, failed=()):
    """主對話自己做的批次（job 記 self，#48）做完：跟 agent_stop 同一段，open 改 done、`failed`（「<編號>：<原因>」）只收
    這批的編號（#85 實作疑義 2）、做完的卡收認領標籤。只收這個對話、self 的 job、還開著的批次，其他丟 Refused。回 job 的回合。"""
    reasons = report_failures(_failed_lines(failed))
    with lock(vault):
        data = load(vault)
        b = next((x for x in data["batches"] if x.get("batch") == batch_id), None)
        job = _job_of(data, b) if b is not None else None
        if b is None or b.get("status") != "open":
            raise Refused(STOPPED)
        if not _is_self(job) or job.get("session_id") != session_id:
            raise Refused(NOT_SELF)
        b["status"] = "done"
        b["failed"] = {k: v for k, v in reasons.items() if k in (b.get("items") or [])}
        save(vault, data, job["turn"])
    if b["kind"] == "cards":
        try:
            release_claims(vault, [k for k in b.get("items") or [] if k not in b["failed"]])
        except Exception as e:  # noqa: BLE001
            from kb._lib import ledger
            ledger.log_error(vault, f"認領標籤沒收掉：{type(e).__name__}: {str(e)[:100]}", source="batches")
    return job["turn"]


def _release_orphans(data, session_id, now, minutes):
    agents = _agents(data)
    mine = [b for b in data["batches"] if _job_session(data, b) == session_id and live(b, now, minutes, agents)]
    holders = {b.get("agent_id") for b in mine if b.get("agent_id")}
    waiting_agents = [a for a in data["agents"] if a.get("session_id") == session_id and not a.get("stopped")
                      and a.get("agent_id") not in holders]
    unclaimed = [b for b in mine if not b.get("agent_id") and not _is_self(_job_of(data, b))]  # self 的是主對話在做（#48）
    extra = len(unclaimed) - len(waiting_agents)
    for b in reversed(unclaimed):
        if extra <= 0:
            break
        b["status"] = "released"
        extra -= 1


def job_turns(vault, session_id):
    """主對話 Stop 要補「改了」的 job：這個 session open 的 job，加上最近一個關了、還沒換過結果的。
    同一句裡開過好幾個 job（說停又說整理、做完再派綜合卡）時，那句還有 open 的 job 就先不換；回合檔的 job_result 記換結果時的
    job 編號，後面又關了一個就再換一次（B 段落差 7：第一個 job 關的那次 Stop 拿到的是「還在做 3 批」）。舊版記的 true 當換過。
    回 [(job, 關了嗎)]。"""
    try:
        data = load(vault)
    except ValueError:
        return []
    mine = [j for j in data["jobs"] if j.get("session_id") == session_id]
    got = [(j, False) for j in mine if j.get("status") == "open"]
    closed = [j for j in mine if j.get("status") == "closed"]
    if closed:
        last = closed[-1]
        still_open = any(j.get("status") == "open" and j.get("turn") == last["turn"] for j in mine)
        replaced = (turn.turn_data(vault, last["turn"]) or {}).get("job_result")
        if not still_open and replaced is not True and replaced != last.get("job"):
            got.append((last, True))
    return got


def pause_self(vault, session_id):
    """主對話自己做的整理被打斷（#85 裁定 7）：這個 session 開著的整理 job（不含讀舊 wiki）是 self 就照 stop 同一套停掉、
    記 paused，回 stop 的結果；不記 stopped_turn（打斷那句說「繼續整理」照樣派得出去）。都做好了（剩 0 份）不記 paused。
    沒有或是派助手的回 None、不改。"""
    try:
        data = load(vault)
    except ValueError:
        return None
    if not _is_self(open_job(data, session_id)):
        return None
    got = stop(vault, session_id, None, paused=True)
    if got is not None and not got["left"]:
        with lock(vault):
            data = load(vault)
            job = next((j for j in data["jobs"] if j.get("job") == got["job"]), None)
            if job is not None and job.pop("paused", None):
                save(vault, data, job["turn"])
    return got


def helper_job_open(vault, session_id):
    """這個 session 有開著、派製卡助手的 job 嗎（按停止偵測，#85 裁定 4）：派助手的開著時她打字不算停（D-200）。讀不到回 False。"""
    try:
        data = load(vault)
    except ValueError:
        return False
    return any(j.get("session_id") == session_id and j.get("status") == "open" and not _is_self(j) for j in data["jobs"])


def active_job(vault, session_id, within_minutes=None):
    """這個 session 有在整理（open 的 job），或 within_minutes 分鐘內剛關的嗎（日誌判斷「對話裡」用）。"""
    try:
        data = load(vault)
    except ValueError:
        return False
    now = _now()
    for j in data["jobs"]:
        if j.get("session_id") != session_id:
            continue
        if j.get("status") == "open":
            return True
        closed = _parse(j.get("closed"))
        if within_minutes and closed is not None and now - closed < timedelta(minutes=within_minutes):
            return True
    return False


# ---------- 開場數字 ----------

def opening_counts(vault, sources, deadline=None):
    """開場那行（D-161、B-415）：(還沒整理的份數, 要跟著搬的卡)。份數就是 waiting（plan 的門檻、announce、cards status 同一支，
    桌面版確認 A 段修）：new、stale、unlinked、日程待抽，扣掉還沒清的排除夾裡的；搬的是 moved。只讀，不寫檔。"""
    from kb._lib import agenda, cards, entities
    from kb._lib import sources as sources_lib
    entries = inventory.load(vault)["entries"]
    out, groups, _data = cards._sort_files(vault, sources, entities.load(vault), entries, light=True, deadline=deadline)
    out["purge_pending"] = sources_lib.pending_purges(sources)
    try:
        out.update(agenda.unscanned(vault, agenda.load(vault), groups, entries,
                                    skip={b["id"] for b in out["broken"] if b.get("id")}))
    except ValueError:  # 日程讀不到：日程待抽先不算（todo 也是給空的）
        out["agenda_unscanned"] = []
    return waiting(vault, out), len(out["moved"])



# ---------- 多人共用 3：認領（D-294、D-297） ----------

CLAIM_PREFIX = "willy/claim/"
CLAIM_DAYS = 1  # 超過 1 天沒做完的標籤算作廢
CLAIMS_LOCAL = ".system/local/claims.json"


def _claim_prefix(fid, fp):
    return f"{CLAIM_PREFIX}{fid}-{fp[:12]}-"


def _fresh_claim(names, today):
    """標籤名字尾巴是 YYYYMMDD：1 天內的才算有人在做。回那個名字或 None。"""
    for n in names:
        try:
            d = datetime.strptime(n.rsplit("-", 1)[1], "%Y%m%d")
        except (ValueError, IndexError):
            continue
        if (today - d).days <= CLAIM_DAYS:
            return n
    return None


def claim_remote(vault, made, data, now=None):
    """多人而且是 git repo 時，made 的做卡項目逐份推認領標籤：推成功的做，被拒的拿掉（記 claimed_elsewhere），連不上全部不派。
    回 (claimed_elsewhere 清單, offline)。單人或不是 git 什麼都不做。標籤名字帶指紋前 12 碼，同一份改版是新的標籤。"""
    from kb._lib import git
    if not made or not git.sync_active(vault):
        return [], False
    now = now or _now()
    today = datetime(now.year, now.month, now.day)
    stamp = today.strftime("%Y%m%d")
    me = git.me(vault)
    entries = {e.get("id"): e for e in inventory.load(vault)["entries"]}
    elsewhere_rows, pushed = [], []
    for b in made:
        if b["kind"] != "cards":
            continue
        keep = []
        for fid in b["items"]:
            fps = (entries.get(fid) or {}).get("fingerprints") or []
            fp = (fps[-1].get("sha256") if fps else "") or fid
            names = git.list_remote_tags(vault, _claim_prefix(fid, fp))
            if names is None:
                _undo_claims(vault, pushed)
                return elsewhere_rows, True
            other = _fresh_claim(names, today)
            if other is None:
                name = f"{_claim_prefix(fid, fp)}{stamp}"
                got = git.push_tag(vault, name, me)
                if got == "ok":
                    pushed.append(name)
                    keep.append(fid)
                    continue
                if got == "offline":
                    _undo_claims(vault, pushed)
                    return elsewhere_rows, True
                if got == "error":
                    keep.append(fid)  # 標籤機制出錯：不擋整理，照單機做
                    continue
                other = name
            elsewhere_rows.append({"id": fid, "by": git.tag_message(vault, other) or "同事"})
        b["items"] = keep
    for b in [x for x in made if not x["items"]]:
        made.remove(b)
        data["batches"].remove(b)
    _remember_claims(vault, elsewhere_rows)
    return elsewhere_rows, False


def _undo_claims(vault, names):
    from kb._lib import git
    for n in names:
        git.delete_remote_tag(vault, n)


def _remember_claims(vault, rows):
    p = machine.at(vault, CLAIMS_LOCAL)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(p, {"elsewhere": rows, "time": _now().strftime("%Y-%m-%dT%H:%M:%S")})


def elsewhere(vault):
    """被別台認領中的份數與人名（開場變動行用；opening_counts 回傳的形狀不動，另開這支）：{"count", "by": [...]}。"""
    got = read_json(machine.at(vault, CLAIMS_LOCAL), {}) or {}
    rows = got.get("elsewhere") or []
    return {"count": len(rows), "by": sorted({r.get("by") for r in rows if r.get("by")})}


def release_claims(vault, fids):
    """卡做完：刪掉這台推過的認領標籤（用前綴列出、訊息是這台的人名的才刪）。收不掉的留給健檢清。"""
    from kb._lib import git
    if not git.sync_active(vault):
        return 0
    n = 0
    for fid in fids:
        for name in git.list_remote_tags(vault, f"{CLAIM_PREFIX}{fid}-") or []:
            if git.tag_message(vault, name) == git.me(vault) and git.delete_remote_tag(vault, name):
                n += 1
    return n
