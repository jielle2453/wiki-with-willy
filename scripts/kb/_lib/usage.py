"""每句用了哪個 skill、等了多久（D-641）。

of_turn：Stop 時讀對話紀錄的尾巴（從檔尾往前到這一句開始），算主對話這句用 Skill 工具載了哪些 wiki-with-willy skill、
有沒有動到知識庫。只回名稱與真假，不帶對話內容或路徑。
stats：從這台的工作日誌算帶入率與每句等多久，給 kb journal stats。
"""
import re
from datetime import datetime, timedelta

READ_LIMIT = 8 << 20  # 從檔尾往前最多讀這麼多；還沒到這句開頭就算不出來
SKILL_NAME = re.compile(r"wiki-with-willy:([A-Za-z0-9_-]+)")
KB_CALL = re.compile(r"(?:^|[\s\\/\"'])kb\.py(?![\w.])")
PATH_KEYS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
             "NotebookEdit": "notebook_path", "Grep": "path", "Glob": "path"}
NO_PATH_IS_CWD = ("Grep", "Glob")
NOT_KNOWLEDGE = (".claude", ".git")
LONG_WAIT = 30 * 60  # 秒；超過的多半是放著沒按，不進中位


def _when(text):
    """時間字串 → epoch 秒；沒帶時區的當當地時間。認不得回 None。"""
    try:
        text = str(text)
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def of_turn(transcript, started, vault):
    """{"skills": [名稱，照載入順序不重複], "used_vault": bool}；算不出來（檔不在、格式不認得、讀超過 READ_LIMIT 還沒到這句開頭、
    紀錄裡沒有這一句）回 None。沒載 willy 的、載了別的 skill 時多 "other_skill": True（不記名稱，spec 裁定 8）。started 是回合記的當地時間。子代理的、被拒絕的 Skill 不算。"""
    from kb._lib import intake, paths
    since = _when(started)
    if not transcript or since is None:
        return None
    skills, other, failed, seen_turn, places = [], False, set(), False, _Places(vault)
    try:
        with paths.remembering():
            for d in intake.records_backwards(transcript, READ_LIMIT):
                if d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
                    continue
                at = _when(d.get("timestamp"))
                if at is None:
                    continue
                if at < since:
                    break
                seen_turn = True
                msg = d.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                for b in reversed(content if isinstance(content, list) else []):
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_result" and b.get("is_error"):
                        failed.add(str(b.get("tool_use_id")))
                    elif b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                        if b.get("name") == "Skill":
                            name = str(b["input"].get("skill") or "")
                            m = SKILL_NAME.fullmatch(name)
                            if str(b.get("id")) in failed:
                                continue
                            if m:
                                skills.append(m.group(1))
                            elif name:
                                other = True
                        else:
                            places.look(b.get("name"), b["input"], d.get("cwd"))
    except (OSError, intake.TooFar):
        return None
    if not seen_turn:
        return None
    got = {"skills": list(dict.fromkeys(reversed(skills))), "used_vault": places.used}
    if other and not skills:
        got["other_skill"] = True
    return got


class _Places:
    """這句的工具有沒有碰到知識庫或登記的來源；碰到一次就不再看。"""

    def __init__(self, vault):
        self.vault, self.roots, self.used, self.seen = vault, None, False, set()

    def look(self, tool, inp, cwd):
        if self.used:
            return
        if isinstance(inp.get("command"), str):
            self.used = bool(KB_CALL.search(inp["command"]))
            return
        path = inp.get(PATH_KEYS.get(tool))
        if not path and tool in NO_PATH_IS_CWD:
            path = "."
        if not path or not isinstance(path, str) or (path, cwd) in self.seen:
            return
        self.seen.add((path, cwd))
        self.used = self._inside(path, cwd)

    def _inside(self, path, cwd):
        from kb._lib import paths, sources
        target = paths.normalize(path, str(cwd or self.vault))
        if self.roots is None:
            src = sources.load(self.vault)
            self.roots = [src.vault] + [e["root"] for e in src.entries]
        return any(paths.inside(target, root) and not set(target[len(root):].split("/")) & set(NOT_KNOWLEDGE)
                   for root in self.roots)


def stats(vault, days, now=None):
    """這台、這個庫最近 days 天答完的句子：帶入率與每句等多久。還沒答完的不算。沒有 skill 紀錄的（舊行、中斷、讀不到對話紀錄）
    與無人自動整理的只報句數，不進帶入率也不進等待（spec 裁定 1、2）。"""
    from kb._lib import journal
    try:
        since = (now or datetime.now()).replace(microsecond=0) - timedelta(days=days)
    except OverflowError:
        since = datetime.min
    out = {"days": days, "turns": 0, "unknown": 0, "unattended": 0, "skill": {"loaded": 0, "had": 0, "missed": 0, "other": 0, "rate": None}}
    skill, waits, over = out["skill"], {"query": [], "other": []}, 0
    cut = since.isoformat()
    for month in journal.months(vault):
        if month < cut[:7]:
            continue
        for r in journal.read_lines(vault, month):
            if r.get("kind") != "turn" or not r.get("done") or str(r.get("time", "")) < cut:
                continue
            out["turns"] += 1
            if r.get("unattended"):
                out["unattended"] += 1
                continue
            if not isinstance(r.get("skills"), list):
                out["unknown"] += 1
                continue
            used = r.get("used_vault") is True
            if r.get("other_skill"):  # 用了別的 skill：看不出該不該用 willy，不進帶入率（裁定 8）
                skill["other"] += 1
            elif r["skills"]:
                skill["loaded"] += 1
            elif used:
                skill["had" if r.get("skills_had") else "missed"] += 1
            wait = _wait(r)
            if wait is None:
                continue
            if wait > LONG_WAIT:
                over += 1
            else:
                waits["query" if used and not r.get("changed") else "other"].append(wait)
    total = skill["loaded"] + skill["had"] + skill["missed"]
    if total:
        skill["rate"] = round((skill["loaded"] + skill["had"]) / total, 4)
    out["wait"] = {k: _spread(v) for k, v in waits.items()}
    out["wait"]["over_30min"] = over
    return out


def _wait(row):
    """這句等了幾秒；中斷的、時間認不得的回 None。"""
    a, b = _when(row.get("time")), _when(row.get("ended"))
    return None if row.get("interrupted") or a is None or b is None else max(0, int(b - a))


def _spread(secs):
    """句數、中位、九成在幾秒內（照順序第 ⌈0.9n⌉ 個）。"""
    import statistics  # Stop 用不到，要算才載
    secs = sorted(secs)
    if not secs:
        return {"n": 0, "median": None, "p90": None}
    return {"n": len(secs), "median": statistics.median(secs), "p90": secs[-(-len(secs) * 9 // 10) - 1]}
