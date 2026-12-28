"""kb web on／off／ensure／status／serve／public／token／access [--vault] [--json]（網頁小伺服器，#74，D-350、D-356、D-357、D-359）：
本體在 _lib/web，手機那幾個在 _lib/web_access。

整台電腦一個伺服器（#100 題一，D-581）：開關、連接埠、手機那幾欄記在 ~/.wiki-with-willy/web.json（_lib/web_machine）；
各庫 .system/local/web.json 只留 {"on"}＝這個庫出不出現在網頁。每個子命令先跑一次 web_machine.migrate（搬過不重跑）。
on（要在庫裡）：這個庫出現在網頁、機器開關開（沒給 --port 用原本的，再沒有用 47831）、跑 ensure，回網址。
off（要在庫裡）：這個庫不出現；出現在網頁的一個都不剩才關機器開關、刪排程，伺服器在下一輪檢查（60 秒內）自己退出。
ensure：機器開關 on → 排程不在或不對就重設；off → 有就刪；舊的 網頁-* 都刪。回 created／updated／ok／off／unsupported／failed（failed exit 3、記待處理）。
status：機器的開關、連接埠、網址、排程（ok／missing／stale／unsupported）、伺服器有沒有在回（GET /api/status 2 秒，回 pid 與版本）、
出現在網頁的庫、對話用的 claude 找到的路徑（沒有是 null，網頁對話第 7 點）。
serve：前景跑整台的小伺服器（排程跑的就是這個）；沒給 --port 用機器設定的；--vault 收但不用（0.57 以前的排程帶著）。
人手動跑（沒有 --task）開關關著說一句、exit 3。
ensure、status、serve、public、token、access 不需要在庫裡跑；在庫裡跑也是改整台那份。
public：--host <網址> --team <team 網域> --aud <AUD> [--account --app --policy]，寫進整台那份（建置時）；--host "" 拿掉對外網址（關對外）。
token set：從 stdin 讀 Cloudflare 權杖（不收參數，免得進指令紀錄；終端機上不顯示打的字）存進認證管理員；token forget 刪掉。守門兩個都問。
access list：列 policy 的 include 裡的信箱；access add|remove <信箱>：GET 整份、改信箱、PUT 整份寫回；守門問（D-212、R-09）。
三個都把讀到（或寫回）的名單記進整台的 web.json，網頁只放名單上的人進來；remove 另記移除時間，之前的登入馬上失效（B-558）。
public 換了 team 或 policy 編號就拿掉記的名單，伺服器下一輪檢查去 Cloudflare 重讀。
mcp on|off（要在庫裡）：這個庫開不開給 Claude Duet 的連接器（/mcp，#104 D-587），記在整台 web.json 的 "mcp"，跟網頁勾選無關；
mcp status：列開給 Duet 的庫（不用在庫裡）。
status 多回對外網址、Access 設好沒、加減名單的編號齊不齊、權杖有沒有存（只說有沒有）、這台記了幾個能登入的。拒絕與 Cloudflare 錯誤 exit 3。
"""
import argparse
import json
import re
import sys

from kb._lib import schedule, vaults, web, web_access, web_chat, web_machine
from kb._lib.io import NOT_SAVED, NotSaved
from kb.inventory_cli import NOT_IN_VAULT, find_vault

BAD_PORT = "連接埠要是 1～65535 的數字"
SWITCHED_OFF = "網頁是關著的：先跑 kb web on"
TASK_TEXT = {"created": "建好了", "updated": "重設好了", "ok": "好的", "off": "已刪掉", "unsupported": "這台不設",
             "failed": "設不起來（我記下來了，請服務人員看一下）"}
NO_CLAUDE_LINE = "Claude：沒找到（照建置步驟「網頁」裝）"
STATE_TEXT = {"ok": "好的", "missing": "沒有", "stale": "要重設（不是這一版或設定不同，跑 kb web ensure）", "unsupported": "這台不設"}
_HOSTNAME = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_AUD = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")
_CF_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
BAD_HOST = "{} 要是網域（例如 willy.example.com），不帶 https:// 與斜線"
BAD_AUD = "--aud 要是 Access 應用的 AUD 標籤（英數字）"
BAD_CF_ID = "--{} 要是 Cloudflare 的編號（英數字與 -）"
NEED_ACCESS = "設對外網址要一起給 --team 與 --aud（Access 的 team 網域與 AUD），不然手機誰都進不來"
PUBLIC_OFF = "對外網址拿掉了，手機連不進來（電腦上照常用）"
PUBLIC_ON = "手機網址：https://{host}（Access：{team}）"
CF_IDS = (("cf_account", "帳號編號"), ("cf_app", "應用編號"), ("cf_policy", "policy 編號"))
TOKEN_PROMPT = "貼上 Cloudflare 權杖（不會顯示），按 Enter："
TOKEN_SAVED = "Cloudflare 權杖存好了（只存在這台電腦的認證管理員）"
TOKEN_SAVED_TEST = "Cloudflare 權杖存好了（測試模式：存在暫存家目錄的測試檔）"
TOKEN_GONE = "Cloudflare 權杖刪掉了"
TOKEN_NONE = "這台本來就沒存 Cloudflare 權杖"
OTHER_RULES = "（另有 {} 條不是單一信箱的規則，照原樣留著；網域規則這台也認，其他種規則的人從手機進不來）"
ALLOW_NONE = "手機登入名單：這台還沒記（伺服器會自己去 Cloudflare 讀，或跑 kb web access list）"
ALLOW_SOME = "手機登入名單：這台記了 {} 個信箱"


def add_arguments(sub):
    subs = sub.add_subparsers(dest="web_command", metavar="<子子命令>", required=True)
    on = subs.add_parser("on", help="打開網頁：記下開關與連接埠、設排程", description="記下開關與連接埠，接著設排程，回網址。")
    off = subs.add_parser("off", help="關掉網頁：刪排程，伺服器 60 秒內自己停", description="記成關、刪排程。")
    en = subs.add_parser("ensure", help="照開關把排程設對", description="開著：排程不在或不對就重設；關著：有就刪。")
    rs = subs.add_parser("restart", help="這台跑著別版的網頁就換成這版（開場背景叫）",
                         description="網頁開著、在回的是別版的 willy 伺服器：停掉、排程立刻跑這版；其他不動。")
    st = subs.add_parser("status", help="開關、連接埠、排程、伺服器有沒有在回", description="只讀。")
    sv = subs.add_parser("serve", help="前景跑小伺服器（排程跑的就是這個）", description="一直跑到關掉、知識庫不見或換版。")
    pb = subs.add_parser("public", help="設手機用的對外網址與 Access（建置時）",
                         description="寫進這台的 web.json；--host \"\" 拿掉對外網址。")
    pb.add_argument("--host", required=True, help="對外網址的網域（例如 willy.example.com）；空字串＝關對外")
    pb.add_argument("--team", help="Access 的 team 網域（例如 xxx.cloudflareaccess.com）")
    pb.add_argument("--aud", help="Access 應用的 AUD 標籤")
    pb.add_argument("--account", help="Cloudflare 帳號編號（加減名單用）")
    pb.add_argument("--app", help="Access 應用編號（加減名單用）")
    pb.add_argument("--policy", help="Access policy 編號（加減名單用）")
    tk = subs.add_parser("token", help="存或刪手機登入用的 Cloudflare 權杖", description="set 從 stdin 讀；forget 刪掉。")
    tks = tk.add_subparsers(dest="token_command", metavar="<動作>", required=True)
    tk_set = tks.add_parser("set", help="從 stdin 讀權杖存進認證管理員（不收參數）", description="從 stdin 讀一行權杖。")
    tk_forget = tks.add_parser("forget", help="刪掉存的權杖", description="刪掉認證管理員裡的 Cloudflare 權杖。")
    ac = subs.add_parser("access", help="誰能從手機登入：列出、加、減信箱", description="改的是 Cloudflare Access 的名單。")
    acs = ac.add_subparsers(dest="access_command", metavar="<動作>", required=True)
    ac_list = acs.add_parser("list", help="列出能從手機登入的信箱", description="只讀。")
    ac_add = acs.add_parser("add", help="讓一個信箱能從手機登入", description="先讀整份名單、加上、整份寫回。")
    ac_rm = acs.add_parser("remove", help="讓一個信箱不能再從手機登入", description="先讀整份名單、拿掉、整份寫回。")
    for p in (ac_add, ac_rm):
        p.add_argument("email", help="信箱")
    mc = subs.add_parser("mcp", help="讓 Claude Duet 也能用這個庫：on／off／status", description="開給 Duet 的連接器（/mcp）。")
    mcs = mc.add_subparsers(dest="mcp_command", metavar="<動作>", required=True)
    mc_on = mcs.add_parser("on", help="這個庫開給 Duet", description="記進整台的網頁設定，立即生效。")
    mc_off = mcs.add_parser("off", help="這個庫不再開給 Duet", description="立即不能讀寫。")
    mc_st = mcs.add_parser("status", help="列開給 Duet 的庫", description="只讀。")
    for p in (on, off, en, rs, st, sv, pb, tk_set, tk_forget, ac_list, ac_add, ac_rm, mc_on, mc_off, mc_st):
        p.add_argument("--vault", help="總資料夾；沒給就從目前目錄往上找")
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="以 JSON 輸出")
    for p in (on, sv):
        p.add_argument("--port", type=int, help="連接埠（預設 47831，給過一次就記住）")
    sv.add_argument("--task", help=argparse.SUPPRESS)


def _print(as_json, data, line):
    print(json.dumps(data, ensure_ascii=False) if as_json else line)


def _current():
    return web.read_switch() or {"on": False, "port": web.DEFAULT_PORT}


def _on(vault, args, as_json):
    port = _current()["port"] if args.port is None else args.port
    if not web.valid_port(port):
        print(BAD_PORT)
        return 3
    vaults.touch(vault)  # 清單裡要有它，網頁才列得到
    web_machine.set_vault_on(vault, True)
    web.write_switch(True, port)
    task = schedule.ensure_web(vault)
    _print(as_json, {"on": True, "port": port, "url": web.url(port), "task": task},
           f"網頁開了：{web.url(port)}（一分鐘內打得開）\n排程：{TASK_TEXT[task]}")
    return 3 if task == "failed" else 0


def _off(vault, as_json):
    port = _current()["port"]
    web_machine.set_vault_on(vault, False)
    left = web_machine.listed()
    away = web_machine.unreachable()
    if not left and not away:  # 最後一個也不出現了：整台關掉（還有庫在沒接上的碟上就不關，接回來照開）
        web.write_switch(False, port)
    task = schedule.ensure_web(vault)
    line = "網頁關了，一分鐘內會停。" if not left else f"這個知識庫不出現在網頁了（還有 {len(left)} 個在）。"
    if not left and away:
        line = f"這個知識庫不出現在網頁了；還有 {len(away)} 個庫在沒接上的磁碟上，網頁先開著。"
    _print(as_json, {"on": bool(left or away), "port": port, "task": task, "vaults": len(left)}, f"{line}\n排程：{TASK_TEXT[task]}")
    return 3 if task == "failed" else 0


def _ensure(vault, as_json):
    got = schedule.ensure_web(vault)
    _print(as_json, {"result": got}, f"網頁的排程：{TASK_TEXT[got]}")
    return 3 if got == "failed" else 0


def _status(as_json):
    sw = _current()
    task = schedule.web_task_state()
    answer = web.probe(sw["port"])
    mine = bool(answer and answer.get("app") == web.APP and answer.get("machine") is True)
    server = {"pid": answer.get("pid"), "version": answer.get("version")} if mine else None
    claude = web_chat.find_claude()
    pub = web.read_public()
    access = bool(pub["access_team"] and pub["access_aud"])
    missing = [name for key, name in CF_IDS if not pub[key]]
    token = web_access.has_token()
    allow = web.read_allow()
    shown = [{"v": k, "name": p.name, "path": str(p)} for k, p in web_machine.listed()]
    data = {"on": sw["on"], "port": sw["port"], "url": web.url(sw["port"]), "task": task, "running": mine,
            "server": server, "claude": claude, "public_host": pub["public_host"], "access": access,
            "cf_ids": not missing, "token": token, "allow_list": None if allow is None else len(allow["emails"]),
            "vaults": shown}
    lines = [f"開關：{'開' if sw['on'] else '關'}", f"網址：{web.url(sw['port'])}", f"排程：{STATE_TEXT[task]}",
             f"伺服器：在回（pid {server['pid']}，版本 {server['version']}）" if mine else "伺服器：沒在回",
             "網頁上的知識庫：" + ("、".join(v["name"] for v in shown) if shown else "沒有"),
             f"Claude：{claude}" if claude else NO_CLAUDE_LINE]
    if pub["public_host"]:
        lines.append(f"手機網址：https://{pub['public_host']}（Access {'設好了' if access else '沒設好：少了 team 或 AUD'}）")
    else:
        lines.append("手機網址：沒設（只在這台電腦用）")
    lines.append("加減登入名單：" + ("編號齊了" if not missing else "還缺 " + "、".join(missing)))
    lines.append("Cloudflare 權杖：" + {True: "有存", False: "沒存", None: "這台存不了（不是 Windows）"}[token])
    if pub["public_host"]:
        lines.append(ALLOW_NONE if allow is None else ALLOW_SOME.format(len(allow["emails"])))
    _print(as_json, data, "\n".join(lines))
    return 0


def _check(value, rx, text):
    if not rx.match(value):
        print(text)
        return False
    return True


def _chose_public():
    """她（服務人員）設了手機網址：好幾個庫設過的那件待處理關掉。"""
    for _, p in web_machine.present():
        try:
            schedule.resolve_pending(p, web_machine.CHOOSE_KEY)
        except Exception:  # noqa: BLE001  關不掉下次再關
            pass


def _public(args, as_json):
    host = args.host.strip().lower()
    if not host:
        web.write_public({"public_host": None})
        _chose_public()
        _print(as_json, {"public_host": None}, PUBLIC_OFF)
        return 0
    new = {"public_host": host, "access_team": (args.team or "").strip().lower() or None,
           "access_aud": (args.aud or "").strip() or None, "cf_account": (args.account or "").strip() or None,
           "cf_app": (args.app or "").strip() or None, "cf_policy": (args.policy or "").strip() or None}
    if not _check(host, _HOSTNAME, BAD_HOST.format("--host")):
        return 3
    if new["access_team"] and not _check(new["access_team"], _HOSTNAME, BAD_HOST.format("--team")):
        return 3
    if new["access_aud"] and not _check(new["access_aud"], _AUD, BAD_AUD):
        return 3
    for key, flag in (("cf_account", "account"), ("cf_app", "app"), ("cf_policy", "policy")):
        if new[key] and not _check(new[key], _CF_ID, BAD_CF_ID.format(flag)):
            return 3
    old = web.read_public()
    merged = {k: new[k] or old[k] for k in web.PUBLIC_KEYS}
    if not merged["access_team"] or not merged["access_aud"]:
        print(NEED_ACCESS)
        return 3
    web.write_public(merged)
    _chose_public()
    if any(merged[k] != old[k] for k in ("access_team", "cf_account", "cf_app", "cf_policy")):
        web.forget_allow()  # 換了應用或 policy：記的名單不準了，伺服器下一輪重讀
    missing = [name for key, name in CF_IDS if not merged[key]]
    line = PUBLIC_ON.format(host=host, team=merged["access_team"])
    line += "\n加減登入名單：" + ("編號齊了" if not missing else "還缺 " + "、".join(missing) + "（--account --app --policy）")
    _print(as_json, dict(merged, cf_ids=not missing), line)
    return 0


def _read_token():
    """權杖從 stdin 讀（不收參數）；終端機上用 getpass 不顯示。"""
    stream = sys.stdin
    if stream is None:
        return ""
    if hasattr(stream, "isatty") and stream.isatty():
        import getpass
        return getpass.getpass(TOKEN_PROMPT)
    return (stream.readline() or "").strip()


def _token(args, as_json):
    try:
        if args.token_command == "set":
            web_access.save_token(_read_token())
            _print(as_json, {"saved": True}, TOKEN_SAVED_TEST if web_access.test_store() else TOKEN_SAVED)
            return 0
        gone = web_access.forget_token()
    except web_access.Refused as e:
        _print(as_json, {"error": str(e)}, str(e))
        return 3
    _print(as_json, {"forgot": gone}, TOKEN_GONE if gone else TOKEN_NONE)
    return 0


def _access(args, as_json):
    cfg = web.read_public()
    try:
        if args.access_command == "list":
            policy = web_access.read_policy(cfg)
            web.save_allow(web_access.allow_of(policy["include"]))
            got = web_access.summary(policy)
            lines = (["能從手機登入的："] + [f"- {e}" for e in got["emails"]]) if got["emails"] else ["名單上沒有信箱"]
            if got["other_rules"]:
                lines.append(OTHER_RULES.format(got["other_rules"]))
            _print(as_json, got, "\n".join(lines))
            return 0
        add = args.access_command == "add"
        changed, said, include = web_access.access_change(cfg, args.email, add)
    except web_access.Refused as e:
        _print(as_json, {"error": str(e)}, str(e))
        return 3
    # 這台的名單跟著 Cloudflare 走；移除的記下時間，那支手機之前的登入馬上不收
    web.save_allow(web_access.allow_of(include), revoke=args.email if changed and not add else None)
    _print(as_json, {"changed": changed, "message": said}, said)
    return 0


MCP_ON = "這個庫（{key}）開給 Duet 了"
MCP_OFF = "這個庫（{key}）不再開給 Duet"
MCP_NONE = "沒有開給 Duet 的庫"
MCP_LIST = "開給 Duet 的庫：{keys}"
MCP_SERVER_OFF = "網頁伺服器關著，Duet 現在連不到；要先在一個庫跑 kb web on"


def _mcp(vault, args, as_json):
    if args.mcp_command == "status":
        keys = [k for k, _p in web_machine.mcp_vaults()]
        _print(as_json, {"vaults": keys, "server": _current()["on"]},
               MCP_LIST.format(keys="、".join(keys)) if keys else MCP_NONE)
        return 0
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    on = args.mcp_command == "on"
    if on:
        vaults.touch(vault)  # 清單裡要有它，/mcp 才找得到
    key = vaults.key(vault)
    web_machine.set_mcp(key, on)
    line = (MCP_ON if on else MCP_OFF).format(key=key)
    server = _current()["on"]
    if on and not server:
        line += "\n" + MCP_SERVER_OFF
    _print(as_json, {"key": key, "mcp": on, "server": server}, line)
    return 0


def run(args):
    try:
        return _run(args)
    except NotSaved as e:
        from kb._lib import ledger
        ledger.log_error(None, str(e), source="web")
        print(NOT_SAVED)
        return 3


def _run(args):
    vault = find_vault(args)
    as_json = getattr(args, "json", False)
    try:
        web_machine.migrate()
    except Exception as e:  # noqa: BLE001  搬不成下次再搬，不擋指令
        from kb._lib import ledger
        ledger.log_error(vault, f"搬網頁設定出錯：{type(e).__name__}: {str(e)[:150]}", source="web")
    cmd = args.web_command
    if cmd == "serve":
        if args.port is not None and not web.valid_port(args.port):
            print(BAD_PORT)
            return 3
        if not args.task and not _current()["on"]:
            print(SWITCHED_OFF)
            return 3
        return web.serve(args.port, args.task)
    if cmd == "ensure":
        return _ensure(vault, as_json)
    if cmd == "restart":  # #110 裁定 29
        done = web.restart_old(vault)
        _print(as_json, {"restarted": done}, "網頁已重開" if done else "網頁不用重開")
        return 0
    if cmd == "status":
        return _status(as_json)
    if cmd == "public":
        return _public(args, as_json)
    if cmd == "token":
        return _token(args, as_json)
    if cmd == "access":
        return _access(args, as_json)
    if cmd == "mcp":
        return _mcp(vault, args, as_json)
    if vault is None:
        print(NOT_IN_VAULT)
        return 3
    if cmd == "on":
        return _on(vault, args, as_json)
    return _off(vault, as_json)
