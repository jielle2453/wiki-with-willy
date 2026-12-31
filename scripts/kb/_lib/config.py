"""門檻與預設數字：config/defaults.json 是底，客戶端 .system/config.json 同鍵覆寫。
鍵一定要在 defaults.json 裡（每個鍵旁一個 _why_<鍵>），不在就 KeyError，客戶端檔加不了新鍵。
客戶端的值型別跟預設不同（例如 "十"）、或不在 CHOICES 的允許值裡，就用預設並寫一行 hook-errors.log，不讓守門因此 deny（第一輪 L5）。
"""
from pathlib import Path

from kb._lib import ledger
from kb._lib.io import read_json
from kb._lib.paths import plugin_root
from kb._lib import machine

DEFAULTS_REL = Path("config") / "defaults.json"
# 使用者說一句就改的門檻與頻率（kb config show／set／reset，放寬甲 D-322 第 2 件）；其他鍵是保護用的，不給改。
USER_KEYS = (
    "ingest_auto_max", "answer_verify_max", "agenda_window_days", "agenda_past_days", "lint_background_days",
    "pending_set_aside_days", "set_aside_wake_days", "lint_inferred_days", "preference_lint_days", "versions_keep_days",
    "versions_keep_turns", "backup_keep", "snapshots_keep", "home_timeline_days", "home_recent_max", "find_recent_days",
    "find_results_max", "card_parallel", "preference_max", "preference_max_chars", "ask_expire_days",
    "card_section_map_min_chars", "card_section_map_min_pages", "index_icons", "index_order", "background_scan_minutes",
    "web_chat_keep_days", "card_helper", "auto_ingest_minutes",
    "auto_ingest_model", "auto_ingest_quiet_minutes",
)
# 只收幾個值的鍵：值 → 給客戶看的白話（kb config set 擋其他值；get 讀到別的值照型別不對記 log、用預設）
CHOICES = {"card_helper": {"ask": "份數多時問", "always": "派製卡助手", "never": "我自己做"},
           "auto_ingest_model": {"default": "跟這台預設一樣", "sonnet": "Sonnet（較省）", "opus": "Opus"}}
CLIENT_REL = Path(".system") / "config.json"


_DEFAULTS = {}  # {(路徑, mtime_ns, size): 內容}；defaults.json 變了鍵就不同，才重讀（#57）


def defaults():
    """回記住的那份（呼叫的人只讀；get 對清單、字典值回複本）。"""
    path = plugin_root() / DEFAULTS_REL
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return read_json(path, default={}) or {}
    got = _DEFAULTS.get(key)
    if got is None:  # 先放區域變數再回：網頁同時跑時別條可能在中間清掉（#112 G3）
        got = read_json(path, default={}) or {}
        _DEFAULTS.clear()
        _DEFAULTS[key] = got
    return got


def get(vault, key):
    from kb._lib import memo
    m = memo.table("get")  # home._one_read 裡：這條執行緒同一份只算一次（#112 裁定 5 (b)）
    if m is None:
        return _get(vault, key)
    k = (str(vault), key)
    if k not in m:
        m[k] = _get(vault, key)
    return m[k]


def _get(vault, key):
    base = defaults()
    if key not in base or key.startswith("_why_"):
        raise KeyError(key)
    default = base[key]
    if isinstance(default, (list, dict)):  # 記住的那份不給呼叫的人改
        import copy
        default = copy.deepcopy(default)
    if key == "agenda_export_dir":  # 每台的路徑不同，存這台的 env.json（多人共用 1）；舊的 config.json 值遷移前照舊讀
        from kb._lib import env
        here = env.agenda_export_dir(vault)
        if here is not None:
            return here
    try:
        client = read_json(machine.at(vault, CLIENT_REL), default={})
    except ValueError as e:
        ledger.log_error(vault, f"config.json 讀不了，{key} 用預設 {default!r}：{type(e).__name__}: {e}")
        return default
    if client is None:
        client = {}
    if not isinstance(client, dict):  # 整份不是物件（第二輪 L5 補）
        ledger.log_error(vault, f"config.json 不是物件（{type(client).__name__}），{key} 用預設 {default!r}")
        return default
    if key not in client:
        return default
    value = client[key]
    if type(default) is float and type(value) is int:  # 小數鍵寫整數照收（裁定 30）；bool 不是 int 型別，照擋
        return float(value)
    if type(value) is not type(default):  # bool 不當 int，"十" 不當 10
        ledger.log_error(vault, f"config.json 的 {key} 型別不對（{type(value).__name__}），用預設 {default!r}")
        return default
    if key in CHOICES and value not in CHOICES[key]:
        ledger.log_error(vault, f"config.json 的 {key} 不是允許的值（{value!r}），用預設 {default!r}")
        return default
    return value


def move_export_dir_to_env(vault):
    """遷移：config.json 的 agenda_export_dir 搬到這台的 env.json 並從 config.json 拿掉。回有沒有搬。"""
    from kb._lib import env
    from kb._lib.io import write_json_atomic
    p = machine.at(vault, CLIENT_REL)
    cur = read_json(p, default={})
    if not isinstance(cur, dict) or not isinstance(cur.get("agenda_export_dir"), str):
        return False
    value = cur.pop("agenda_export_dir")
    if value and env.agenda_export_dir(vault) is None:
        env.set_agenda_export_dir(vault, value)
    write_json_atomic(p, cur)
    return True


# ---------- 整理台（D-603、D-605）：記在共用的設定檔（profile 流水檔），值是那台的機器夾名；沒設＝每台都能整理 ----------

INGEST_KEY = "ingest_machine"
NOT_INGEST_SAY = "整理由「{name}」那台負責"  # 情境測試第 25 項：不暗示還沒做
LAST_RUN = "（上次整理 {m}/{d} {hm}）"
NOT_SCANNED = "這台不是整理台：沒有掃、清冊沒更新"  # 第 26 項：被拒的字自己講清楚，不靠 do
NOT_INGEST_DO = ("先照念 say；再照 plan 的 names 一步做；再照「回答」把 asks 一題一題問。"
                 "不做卡、不派製卡助手、不跑 kb inventory scan、不跑 kb cards drop、不叫使用者改設定；"
                 "拖進來的檔照舊收進夾，口述、問答照舊。這段的字不念給客戶聽")


def ingest_machine(vault):
    """設定檔記的整理台（機器夾名）；沒設、設定檔讀不到回 None。"""
    from kb._lib import profile
    try:
        got = (profile.load(vault) or {}).get(INGEST_KEY)
    except (ValueError, OSError):
        return None
    return got if isinstance(got, str) and got else None


def machine_label(folder):
    """機器夾名（<電腦名稱>-<短碼>）→ 給人看的電腦名稱。"""
    import re
    return re.sub(r"-[0-9a-f]{4,8}$", "", folder)


def ingest_here(vault):
    """這台能整理嗎：沒設、或設的就是這台。"""
    from kb._lib import machine
    m = ingest_machine(vault)
    return m is None or m == machine.folder(vault)


def last_run(vault, folder):
    """整理台上一輪自動整理（result ran）的時間句「（上次整理 M/D HH:MM）」；讀不到回空字串。只讀 log 尾端一小段。"""
    import json as _json
    p = Path(vault) / ".system" / "機器" / folder / "local" / "auto-ingest.log"
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4096))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(tail):
        try:
            row = _json.loads(line)
        except ValueError:
            continue
        at = row.get("at") if isinstance(row, dict) and row.get("result") == "ran" else None
        if isinstance(at, str) and len(at) >= 16:
            return LAST_RUN.format(m=int(at[5:7]), d=int(at[8:10]), hm=at[11:16])
    return ""


def not_ingest_machine(vault):
    """不是整理台回 {"machine","folder","say","do"}（say 給 AI 照念，do 是 AI 該怎麼做）；是或沒設回 None。"""
    if ingest_here(vault):
        return None
    m = ingest_machine(vault)
    name = machine_label(m)
    return {"machine": name, "folder": m, "say": NOT_INGEST_SAY.format(name=name), "do": NOT_INGEST_DO}
