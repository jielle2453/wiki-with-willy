"""開場的便宜檢查（#110 裁定 29）：這台網頁開著、埠上回的是別版的 willy 伺服器嗎。
不載 web（import 要約 1 秒）：只讀整台的 web.json、問一次 127.0.0.1 的 /api/status（連不上馬上回）。"""
import json
import urllib.request

from kb._lib import paths, vaults

APP = "wiki-with-willy"  # 同 web.APP
DEFAULT_PORT = 47831  # 同 web_machine.DEFAULT_PORT


def stale_server(timeout=0.3):
    try:
        with open(vaults.path().with_name("web.json"), encoding="utf-8") as f:
            sw = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(sw, dict) or sw.get("on") is not True:
        return False
    port = sw.get("port")
    port = port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 else DEFAULT_PORT  # 同 web.valid_port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=timeout) as r:
            got = json.loads(r.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        return False
    try:
        mine = str((paths.read_manifest() or {}).get("version") or "")
    except (OSError, ValueError):
        return False
    return isinstance(got, dict) and got.get("app") == APP and got.get("machine") is True and got.get("version") != mine
