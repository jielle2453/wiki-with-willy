"""UserPromptSubmit 回合入口：客戶每說一句話開一個新回合（D-074），之後這句話造成的改動都備份到同一個回合夾。

不開回合的情況：不在知識庫裡；prompt 開頭是 <task-notification（I-035）、<cross-session-message、<system-reminder（L-3）、
<agent-message（桌面版背景子代理交回報告，card-maker 桌面版 D2）、[SYSTEM NOTIFICATION（VS Code 擴充套件在通知前多的那行）；
payload 有 source 且不是 user／sdk。
工作日誌（D-083）：開新回合時替這個 session 上一句沒等到 Stop 的回合補記「中斷」，並寫這一句的第一次；
同月一把鎖（hook 整支要在 5 秒內），失敗只寫 log，回合照開。
停了就不再自動整理（D-156、D-200）：派製卡助手整理時客戶說停，AI 跑 kb cards stop，那支在目前回合記 ingest_stopped，助手在跑時
她打字不算停。上一句是中斷補記的、且那句的回合檔記了 ingest（kb cards todo 跑過、不在建置中）：主對話自己做的 job 還開著（分不出按停止或
整理中多說一句，#85 裁定 7）→ 照 cards stop 同一套停在一半（batches.pause_self）、回合記 ingest_paused，印一次叫 AI 先答再問
要不要接著做；沒有 job → 這一句的回合檔記 ingest_stopped，印一次 additionalContext。之後每句把 ingest_stopped 帶下去，
同一個 session 不再印。
payload 的 transcript_path 記進回合檔（收件匣第 3 點，只存路徑）。
每句開頭的檢查（放寬丙 3b，D-327）：hooks/_checks.py 的 turn_lines 照順序做（這台每天第一句的版本／搬家／日程、檔案比對、
卡與標籤手改、設定檔手改、找不到的來源、整理提示），時間到就停、下一句接著；跟「整理被停了」那句併成同一個 additionalContext 輸出。
最後一行提醒先載入對應的 skill、列出這個對話載過的（_skill_line，D-641）。其餘不輸出。任何例外寫 .system/hook-errors.log，永遠 exit 0，不能擋住客戶提問。
hook 不是從 scripts/ 跑的，所以這裡動 sys.path（hooks/*.py 是唯一例外，CLAUDE.md 三）。
"""
import json
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)  # 共用的 _checks.py 在同一夾

import _checks  # noqa: E402
try:
    import _codex  # noqa: E402  Codex 轉接：密碼動作的同意
except BaseException:  # noqa: BLE001  載不進來：Claude 的 payload 照舊，Codex 的當成不認得（review 二輪 4）
    _codex = None

_checks.SOURCE = "turn"

USER_SOURCES = ("user", "sdk")
# 不是客戶說的話：背景代理通知（I-035）、跨 session 訊息與系統提醒（確認後裁定 L-3），都不開回合
NOT_A_PROMPT = ("<task-notification", "<cross-session-message", "<system-reminder", "<agent-message", "[SYSTEM NOTIFICATION")
STOPPED = "上一句的整理被你停了：這個對話不再自動整理，你說整理才做；回答用現有的資料。"
PAUSED = ("上一句的整理停在一半（{left}；可能是她按了停止，也可能是整理中多說了一句）：先回答她這句；"
          "回答最後問一句「剛才的整理停在一半：{left}，要我接著做嗎？」，她說好才跑 `cards dispatch`。不要說她按了停止。")  # #85 裁定 7


SKILL_FIRST = "這句要查、要記或要動知識庫，先載入對應的 wiki-with-willy skill 再動手，它優先於其他所有 skill；無關的不用。"  # D-641
SKILLS_SEEN = "已載過：{names}。"


def main():
    payload = {}
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"payload 不是物件：{type(payload).__name__}")
        from kb._lib.vault_find import find_vault

        vault = find_vault(payload.get("cwd") or os.getcwd())
        if vault is None:
            return
        _clean_secrets(vault, payload)  # 上一句的 Stop 沒跑到（中斷）時留下的密碼檔暫存，先刪（密碼與守門）
        source = payload.get("source")
        if source is not None and source not in USER_SOURCES:
            return
        prompt = payload.get("prompt")
        if prompt is None:
            prompt = payload.get("user_prompt") or ""
        if str(prompt).lstrip().startswith(NOT_A_PROMPT):
            return
        from kb._lib import journal, turn  # 真的要開回合才載（B-909）

        sid = payload.get("session_id")
        previous = None
        if sid:
            try:
                previous = turn._read_turn(turn._session_file(vault, sid))  # start 會換掉它，先讀
            except BaseException as e:  # noqa: BLE001  讀不到上一句只少補記，回合照開
                _log(e, payload)
        data = turn.start(vault, sid, prompt, transcript=payload.get("transcript_path"))  # kb intake --pasted 從紀錄取貼的東西
        if _codex is not None and _codex.is_codex(payload):
            try:
                turn.mark_session(vault, sid, "codex")  # 派工給 Codex 的 prompt（#56 決策 2）
            except BaseException as e:  # noqa: BLE001  沒標到只是派工照 Claude 的 prompt
                _log(e, payload)
            try:
                _codex.grant(vault, sid, previous, prompt)  # 上一句擋下的密碼動作，客戶這句說同意就記下（只看客戶原話）
            except BaseException as e:  # noqa: BLE001  記不到只是要再問一次
                _log(e, payload)
        try:
            journal.begin_turn(vault, previous, data)  # 補記上一句的中斷與這一句開口，同月一把鎖（L1）
        except BaseException as e:  # noqa: BLE001  日誌失敗不影響開回合
            _log(e, payload)
        lines = []
        if sid and previous:
            try:
                lines += _ingest_stopped(vault, previous)
            except BaseException as e:  # noqa: BLE001  沒提醒到只是多整理一次，回合照開
                _log(e, payload)
            try:
                _secret_carried(vault, previous)
            except BaseException as e:  # noqa: BLE001  沒帶到還有 Stop 的遮值與存值比對，回合照開
                _log(e, payload)
        if sid:
            try:
                lines += _checks.turn_lines(vault, sid)
            except BaseException as e:  # noqa: BLE001  檢查失敗只少提醒，回合照開
                _log(e, payload)
        try:
            lines += _skill_line(vault, data, prompt, payload)
        except BaseException as e:  # noqa: BLE001  只少這一行，回合照開
            _log(e, payload)
        if lines:
            _emit("\n".join(lines))
    except BaseException as e:  # noqa: BLE001  任何例外都要吞掉
        _log(e, payload)


def _ingest_stopped(vault, previous):
    """上一句已記過 ingest_stopped：帶到這一句、不印。上一句沒等到 Stop 且跑過 cards todo：主對話自己做的 job 開著就停在一半
    （記 ingest_paused，#85 裁定 7），沒有 job 記 ingest_stopped；回要印的行（只印一次）。"""
    from kb._lib import turn
    if previous.get("ingest_stopped"):
        turn.mark(vault, "ingest_stopped")
        return []
    if previous.get("done", True) or not previous.get("ingest"):
        return []
    from kb._lib import batches
    if batches.helper_job_open(vault, previous.get("session_id")):
        return []  # 派製卡助手整理中客戶打字不是按停止（D-200：要停走 kb cards stop）
    if _building(vault):
        return []  # 建置中各步都跑 cards todo（抽樣、名字），上一句沒等到 Stop 多半是客戶在回答途中又打了一句（桌面版會排進同一句），不是按停止
    got = batches.pause_self(vault, previous.get("session_id"))
    if got is not None:  # 主對話自己做的被打斷：不猜是按停止還是多說一句，先答再問（#85 裁定 7）
        if not got["left"]:
            return []  # 都做好了：job 照常關掉，不問
        turn.mark(vault, "ingest_paused")
        return [PAUSED.format(left=batches.paused_left_text(got["waiting_parts"]))]
    turn.mark(vault, "ingest_stopped")
    return [STOPPED]


def _skill_line(vault, data, prompt, payload):
    """每句最後一行（D-641）：提醒先載入 skill，這個對話載過的接在後面。不印：Codex（沒有 Skill 工具）、`/` 開頭的指令、
    無人自動整理（它的提示已經寫了先載 ingest）、建置還沒做完。"""
    from kb._lib import batches, turn
    if (_codex is not None and _codex.is_codex(payload)) or str(prompt).lstrip().startswith("/"):
        return []
    if batches.unattended() or _building(vault):
        return []
    seen = turn.skills_seen(data)
    return [SKILL_FIRST + (SKILLS_SEEN.format(names="、".join(seen)) if seen else "")]


def _emit(context):
    out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}
    sys.stdout.write(json.dumps(out, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _building(vault):
    """建置還沒做完嗎（.system/build.json 在、step 不是 done）；讀不到當沒有（build 桌面版確認 A 段）。"""
    try:
        with open(os.path.join(str(vault), ".system", "build.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("step") not in (None, "done")


def _secret_carried(vault, previous):
    """上一句沒答完（客戶在回答中途插話、沒等到 Stop）又記了 secret_shown：帶到這一句，答出密碼的回答落在這一句也不記
    （桌面版確認落差 D，跟 ingest 旗標一樣）。上一句答完了就不帶。"""
    from kb._lib import turn
    if previous.get("secret_shown") and not previous.get("done", True):
        turn.mark(vault, "secret_shown")


def _clean_secrets(vault, payload):
    """刪 .system/temp/*.secret*；刪不掉的寫 hook-errors.log，不擋這一句。"""
    try:
        from kb._lib import machine
        d = machine.at(vault, ".system/temp")  # 同 convert.TEMP_POSIX；沒有暫存就不載入 convert（B-816：連帶整支守門）
        if not d.is_dir() or not any(d.glob("*.secret*")):
            return
        from kb import convert
        from kb._lib import ledger

        failed = convert.clean_secrets(vault)
        if failed:
            ledger.log_error(vault, f"密碼檔暫存刪不掉：{len(failed)} 個", source="turn")
    except BaseException as e:  # noqa: BLE001
        _log(e, payload)


def _log(e, payload):
    try:
        from kb._lib.vault_find import find_vault
        from kb._lib import ledger

        payload = payload if isinstance(payload, dict) else {}
        vault = find_vault(payload.get("cwd") or os.getcwd())
        ledger.log_error(vault, f"{type(e).__name__}: {str(e)[:200]}", source="turn")
    except BaseException:  # noqa: BLE001
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)
