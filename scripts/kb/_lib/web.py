"""網頁小伺服器（#74，D-350、D-356、D-359；#100 題一 D-581 改成整台電腦一個）：客戶電腦上一直跑著的小伺服器。只用標準函式庫。

開關、連接埠、手機那幾欄記在整台的 ~/.wiki-with-willy/web.json（web_machine）：{"on", "port", public_host、access_team、access_aud、
cf_account、cf_app、cf_policy（kb web public 寫）, 能登入的名單 access_emails、access_domains、access_revoked（B-558）}。
各庫 .system/local/web.json 只留 {"on"}：出不出現在網頁。srv.vaults() 是出現在網頁的庫 {代碼: 路徑}（60 秒重讀）；
/api/status、/api/vaults、靜態檔以外每個 API 帶 ?v=<庫代碼>，不在裡面 404 {"error": "no_vault"}、不跑 kb。對話一個庫一個（srv.chat）。
只綁 127.0.0.1；鎖＝佔住連接埠（allow_reuse_address = False，Windows 在 bind 前設 SO_EXCLUSIVEADDRUSE）。
綁不上：那個埠回的 /api/status 是新的 willy → 已有一個在跑，安靜退出；是 0.57 以前的舊伺服器 → 安靜，佔滿 10 分鐘才記待處理；
不是或連不上 → 記待處理（check web，記在清單裡第一個還在的庫）再退出，都回 0。
每個請求先看 Host 標頭只收自己的網址（擋 DNS rebinding）；Host 是 public_host 的（經 Cloudflare 通道來的）一律驗 Access 的
簽章（web_access.verify），沒標頭、驗不過、公鑰拿不到、email 不在這台記的名單或是移除前的登入 → 403 一頁「請重新登入」；
127.0.0.1／localhost 不驗（她在主機前；假設這台電腦一個 Windows 帳號一個人用）。
這台還沒記名單（這版之前設好的）：照 Cloudflare 的放行、記一行 hook-errors，每 60 秒的檢查去 Cloudflare 讀一次名單記下來（失敗隔 30 分再試）。
GET /api/status、GET / 與 web/ 夾的靜態檔，其他方法 405。每個回應帶 X-Frame-Options: DENY 與 CSP（不准被別的網站框住）。
/api/*（GET 也算）的 Sec-Fetch-Site 是 cross-site／same-site、或 Origin 不是自己的網址 → 403（B-564）。
首頁與看卡的 API（GET、POST /api/…）交給 web_pages.route（#74 第 3 份）。
對話（第 2 份，D-351～D-353，本體在 web_chat）：每個庫用到才建一個 Chat；GET /api/chat?after=、GET /api/events（SSE，每 20 秒 ping）、
POST /api/chat/send、POST /api/chat/answer（409＝別台回過了）。POST 一律要 X-Willy: 1、Origin 有給就要是自己的網址
（http://127.0.0.1:<port>、http://localhost:<port>、有 public_host 時 https://<public_host>）、
body 最多 64 KB 的 JSON 物件，不符 403／413／400。
背景執行緒每 60 秒查一次：先讓每個對話檢查閒置（web_chat.Chat.tick）、補記登入名單，再看機器開關 off 或檔不見、
連接埠改了、plugin 換了版而且空閒（沒 AI 在回、沒背景助手、沒卡片在等；跑新版的 kb.py web ensure 把排程指到新版，成功才退出），
任一條成立就關掉伺服器（先關對話的 claude）、回 0。
"""
import json
import os
import socket
import subprocess
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, unquote, urlsplit

from kb._lib import web_access, web_chat, web_machine, web_mcp, web_pages
from kb._lib.io import NotSaved, read_json, write_json_atomic

APP = "wiki-with-willy"
DEFAULT_PORT = web_machine.DEFAULT_PORT
HOST = "127.0.0.1"
CHECK_SECONDS = 60
VAULTS_SECONDS = 60  # 出現在網頁的庫：每個請求查，這麼久重讀一次清單
BUSY_PENDING_SECONDS = 10 * 60  # 舊的（一個庫一個）伺服器佔著埠超過這麼久就記「連接埠被佔」（裁定 3）
PROBE_SECONDS = 2
ENSURE_SECONDS = 30
PUBLIC_KEYS = web_machine.PUBLIC_KEYS
ALLOW_KEYS = web_machine.ALLOW_KEYS
ALLOW_RETRY = 30 * 60  # 秒：還沒記名單、去 Cloudflare 讀失敗後隔這麼久再試
NO_ALLOW_LOG = "手機登入的名單這台還沒記（這版之前設好的），先照 Cloudflare 的放行；跑 kb web access list 就會記下"
CSP = "frame-ancestors 'none'; default-src 'self'; object-src 'none'; base-uri 'none'"
LOGIN_CSP = CSP + "; style-src 'unsafe-inline'"  # 請重新登入那頁只有一個 style 屬性
SITE_FOREIGN = ("cross-site", "same-site")
LOGIN_AGAIN = ("<!doctype html><html lang=\"zh-Hant\"><head><meta charset=\"utf-8\">"
               "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>willy</title></head>"
               "<body style=\"font-family:system-ui,sans-serif;padding:24px;line-height:1.6\"><h1>請重新登入</h1>"
               "<p>登入過期了，或這台還沒登入。請關掉這頁再打開一次，輸入你的信箱、收驗證碼登入。</p></body></html>")
PORT_PENDING_KEY = "web_port_busy"
PORT_PENDING_TEXT = "網頁的連接埠 {port} 被別的程式佔了"
PING_SECONDS = 20
BODY_MAX = 64 * 1024
DRAIN_MAX = 1024 * 1024  # 超過 BODY_MAX 但在這以內的先讀掉再回 413
POST_ROUTES = ("/api/chat/send", "/api/chat/answer")
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}


# ---------- 開關（整台一份，#100 題一：web_machine） ----------

def switch_path():
    return web_machine.path()


def read_switch(strict=False):
    """整台的 {"on": bool, "port": int}；檔不在或讀不懂回 None（strict：讀不到、讀不懂丟 OSError）。"""
    data = web_machine.read(strict)
    if not data:
        return None
    port = data.get("port")
    return {"on": data.get("on") is True, "port": port if valid_port(port) else DEFAULT_PORT}


def write_switch(on, port):
    """寫 on、port；其他欄位（對外網址、Access、登入名單、顏色）原樣留著。關掉時清 busy_since（再開重新算 10 分鐘）。"""
    def fill(d):
        d.update(on=bool(on), port=int(port))
        if not on:
            d.pop("busy_since", None)
    web_machine.update(fill)


def read_public(data=None):
    """對外網址與 Access 的設定：PUBLIC_KEYS 每個都有，沒填或不是字串是 None；public_host 一律小寫。"""
    data = web_machine.read() if data is None else data
    out = {k: (data.get(k).strip() or None) if isinstance(data.get(k), str) else None for k in PUBLIC_KEYS}
    if out["public_host"]:
        out["public_host"] = out["public_host"].lower()
    return out


def write_public(fields):
    """改 PUBLIC_KEYS 裡給的那幾個（值 None 或空字串＝拿掉）；on、port 原樣（沒有時寫 on false、預設埠）。"""
    bad = [k for k in fields if k not in PUBLIC_KEYS]
    if bad:
        raise KeyError(bad[0])

    def fill(data):
        data.setdefault("on", False)
        data.setdefault("port", DEFAULT_PORT)
        for k, v in fields.items():
            if v:
                data[k] = v
            else:
                data.pop(k, None)
    web_machine.update(fill)


def read_allow(data=None):
    """這台記的登入名單 {"emails": set, "domains": set, "revoked": {信箱: 秒}}；還沒記過（沒有 access_emails）回 None。"""
    data = web_machine.read() if data is None else data
    found = data.get("access_emails")
    if not isinstance(found, list):
        return None
    domains = data.get("access_domains") if isinstance(data.get("access_domains"), list) else []
    revoked = data.get("access_revoked") if isinstance(data.get("access_revoked"), dict) else {}
    return {"emails": {e.casefold() for e in found if isinstance(e, str)},
            "domains": {d.casefold() for d in domains if isinstance(d, str)},
            "revoked": {k.casefold(): v for k, v in revoked.items()
                        if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}}


def save_allow(allow, revoke=None, now=None):
    """記下名單（web_access.allow_of 的結果）；revoke 給了信箱就記它的移除時間（之前發的登入一律不收）。"""
    import time

    def fill(data):
        data.setdefault("on", False)
        data.setdefault("port", DEFAULT_PORT)
        data["access_emails"] = list(allow["emails"])
        data["access_domains"] = list(allow["domains"])
        revoked = data.get("access_revoked") if isinstance(data.get("access_revoked"), dict) else {}
        if revoke:
            revoked[revoke.strip().casefold()] = int(time.time() if now is None else now)
        if revoked:
            data["access_revoked"] = revoked
    web_machine.update(fill)


def forget_allow():
    """換了 Access 應用或 policy：拿掉記的名單（移除時間留著），伺服器下一輪去 Cloudflare 重讀。"""
    if "access_emails" in web_machine.read() or "access_domains" in web_machine.read():
        web_machine.update(lambda d: (d.pop("access_emails", None), d.pop("access_domains", None)))


def sync_allow():
    """去 Cloudflare 讀一次 policy、記下名單；沒設對外網址回 False，讀不到丟 web_access.Refused。"""
    cfg = read_public()
    if not cfg["public_host"]:
        return False
    save_allow(web_access.allow_of(web_access.read_policy(cfg)["include"]))
    return True


def valid_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def url(port):
    return f"http://{HOST}:{port}/"


# ---------- 伺服器 ----------

def web_root():
    from kb._lib import paths
    return paths.plugin_root() / "web"


def allowed_hosts(port):
    """在主機前用的 Host 標頭（小寫比）；經通道來的 public_host 另外驗 Access（_Handler._host_ok）。"""
    return {f"{HOST}:{port}", f"localhost:{port}"}


def own_origins(handler):
    """POST 的 Origin 收哪些：在主機前的 http://<Host>，有 public_host 時加 https://<public_host>。"""
    out = {f"http://{h}" for h in allowed_hosts(handler.server.server_address[1])}
    public = getattr(handler, "public_host", None)
    if public is None:
        public = read_public()["public_host"] or ""
    if public:
        out.add(f"https://{public}")
    return out


_srv = None  # serve() 跑著的那個伺服器


def idle():
    """可以換版了嗎：每個庫的對話都沒有 AI 在回話、沒有背景助手在跑、沒有卡片在等她；沒有在跑的伺服器回 True。"""
    srv = _srv
    return True if srv is None else all(c.idle() for c in srv.chat_list())


def _log(vault, text):
    """vault 是 None：機器層的事，記在清單裡第一個還在的庫（裁定 2），一個都沒有寫 %TEMP%。"""
    from kb._lib import ledger
    if vault is None:
        try:
            vault = web_machine.first_vault()
        except Exception:  # noqa: BLE001  留痕不能掛
            vault = None
    ledger.log_error(vault, text, source="web")


def _version():
    from kb._lib import paths
    try:
        return str((paths.read_manifest() or {}).get("version") or "")
    except (OSError, ValueError):
        return ""


def _status_info():
    """machine: true＝整台一個的新伺服器（0.57 以前的帶 vault_id，一個庫一個）。"""
    return {"app": APP, "machine": True, "version": _version(), "pid": os.getpid(),
            "started": datetime.now().astimezone().isoformat(timespec="seconds")}


def _status_body(server):
    return json.dumps(dict(server.status, vaults=len(server.vaults())), ensure_ascii=False).encode("utf-8")


class PortBusy(OSError):
    """綁不上連接埠。"""


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # 鎖＝佔住連接埠：不准第二個綁上同一個埠
    daemon_threads = True
    vaults_seconds = VAULTS_SECONDS

    def setup_vaults(self):
        self.vlock = threading.Lock()
        self.vcache, self.vtime = None, 0.0
        self.chat_lock = threading.Lock()
        self.chats = {}
        self.closing = False

    def vaults(self):
        """出現在網頁的庫 {代碼: Path}（照清單順序）；vaults_seconds 秒內用上次讀的。"""
        import time
        with self.vlock:
            now = time.monotonic()
            if self.vcache is not None and now - self.vtime < self.vaults_seconds:
                return dict(self.vcache)
        found = dict(web_machine.listed())  # 鎖外讀磁碟：網路磁碟卡住不擋其他請求
        with self.vlock:
            self.vcache, self.vtime = found, time.monotonic()
        return dict(found)

    def forget_vaults(self):
        with self.vlock:
            self.vcache = None

    def chat(self, v, vault):
        """那個庫的對話：用到才開（D-581 之 6）；伺服器在關丟 web_chat.Closed。"""
        with self.chat_lock:
            c = self.chats.get(v)
            if c is not None:
                return c
            if self.closing:
                raise web_chat.Closed()
        new = web_chat.Chat(vault)  # 鎖外建：讀檔慢不擋其他庫的對話與閒置檢查
        with self.chat_lock:
            c = self.chats.get(v)
            if c is None and not self.closing:
                c = self.chats[v] = new
                return c
        new.close()
        if c is None:
            raise web_chat.Closed()
        return c

    def drop_chat(self, v):
        with self.chat_lock:
            return self.chats.pop(v, None)

    def chat_keys(self):
        with self.chat_lock:
            return list(self.chats)

    def chat_list(self):
        with self.chat_lock:
            return list(self.chats.values())

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows：沒設的話別的程式設 SO_REUSEADDR 還是綁得上
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        TCPServer.server_bind(self)  # 不走 HTTPServer.server_bind：它的 getfqdn 在 Windows 可能卡好幾秒
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        _log(None, f"網頁請求出錯：{sys.exc_info()[0].__name__}: {str(sys.exc_info()[1])[:150]}")

    def server_close(self):
        chats = []
        if hasattr(self, "chat_lock"):  # 綁埠失敗時 TCPServer 在 setup_vaults 之前就叫這裡
            with self.chat_lock:
                self.closing = True
                chats = list(self.chats.values())
        for chat in chats:  # 伺服器要退出：先關每個庫對話背後的 claude
            chat.close()
        super().server_close()


class _Handler(BaseHTTPRequestHandler):
    timeout = 30  # 一條連線讀寫卡住 30 秒就放掉（送一半的 body 不讓執行緒一直等）

    def version_string(self):  # Server 標頭只寫 willy，不帶 Python 版本
        return "willy"

    def log_message(self, format, *args):  # noqa: A002  pythonw 沒有 stderr；請求不記
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")  # 別的網站不能把這頁藏在 iframe 裡騙她按（資安審查 #12）
        self.send_header("Content-Security-Policy", self.__dict__.pop("csp", CSP))  # 只用在這一個回應
        super().end_headers()

    def __getattr__(self, name):
        if name.startswith("do_"):  # GET 以外的方法一律 405（不是 501）
            return self._not_allowed
        raise AttributeError(name)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if host in allowed_hosts(self.server.server_address[1]):
            return True
        data = web_machine.read()
        cfg = read_public(data)
        self.public_host = cfg["public_host"] or ""
        if self.public_host and host == self.public_host:
            try:  # 經通道來的：驗 Access 的簽章（第 4 份第 1 點）
                claims = web_access.verify(self.headers.get(web_access.HEADER), cfg["access_team"], cfg["access_aud"])
            except web_access.Denied:
                return self._login_again()
            allow = read_allow(data)
            if allow is None:  # 這版之前設好的：還沒記名單，先照 Cloudflare 的放行（_watch 會去補記）
                if not getattr(self.server, "warned_allow", False):
                    self.server.warned_allow = True
                    _log(None, NO_ALLOW_LOG)
            elif not web_access.allowed(claims, allow):  # 不在名單上、或移除之前的登入（B-558）
                return self._login_again()
            email = claims.get("email")
            self.access_email = email if isinstance(email, str) else None  # 之後多人用（B-548）；本份不拿來分人
            return True
        if self.command == "POST":
            web_pages._drain(self)  # 同 405：讀掉本文再回，用戶端才拿得到 403
        self.send_error(403)
        return False

    def _login_again(self):
        if self.command == "POST":
            web_pages._drain(self)
        self.close_connection = True
        self.csp = LOGIN_CSP
        self._send(403, "text/html; charset=utf-8", LOGIN_AGAIN.encode("utf-8"), "no-store")
        return False

    def _foreign(self, path):
        """/api/* 是別的網站叫的（Sec-Fetch-Site 是 cross-site／same-site、或 Origin 不是自己的網址）：送 403 回 True。"""
        if not path.startswith("/api/"):
            return False
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        origin = self.headers.get("Origin")
        if site not in SITE_FOREIGN and (origin is None or origin.strip().lower() in own_origins(self)):
            return False
        if self.command == "POST":
            web_pages._drain(self)
        web_pages._error(self, 403)
        return True

    def _not_allowed(self):
        if self._host_ok():
            self.send_response(405)
            self.send_header("Allow", "GET")
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_GET(self):  # noqa: N802
        try:
            if not self._host_ok():
                return
            url = urlsplit(self.path)
            if url.path == "/mcp":  # Duet 連接器只用 POST（不開 SSE）
                if self._mcp_ok():
                    self._not_allowed()
                return
            if self._foreign(url.path):
                return
            if web_pages.route(self, "GET", url.path, url.query):
                return
            if url.path == "/api/status":
                self._send(200, "application/json; charset=utf-8", _status_body(self.server), "no-store")
            elif url.path == "/api/chat":
                if self._vault(url.query):
                    self._chat(url.query)
            elif url.path == "/api/events":
                if self._vault(url.query):
                    self._events()
            else:
                self._static(url.path)
        except Exception as e:  # noqa: BLE001  一個請求出錯不讓伺服器掛掉
            self._failed(e)

    def do_POST(self):  # noqa: N802
        try:
            if not self._host_ok():
                return
            url = urlsplit(self.path)
            path = url.path
            if path == "/mcp":
                if self._mcp_ok():
                    web_mcp.handle(self)
                return
            if self._foreign(path):
                return
            if path not in POST_ROUTES:
                if not web_pages.route(self, "POST", path, url.query):  # 首頁與看卡的 POST（第 3 份）
                    web_pages._drain(self)  # 先讀掉本文再 405：沒讀的本文留在連線上，Windows 關連線送 RST，用戶端讀不到 405
                    self._not_allowed()
                return
            if not self._vault(url.query):
                return
            body = self._body()
            if body is None:
                return
            try:
                chat = self.server.chat(self.v, self.vault)
            except web_chat.Closed:
                self.send_error(503)
                return
            if path == "/api/chat/send":
                text, page = body.get("text"), body.get("page")
                if not isinstance(text, str) or not text.strip() or not (page is None or isinstance(page, str)):
                    self.send_error(400)
                    return
                try:
                    chat.send(text, page or None)
                except web_chat.Closed:  # 伺服器正在關（換版、關掉）：不再開 claude
                    self.send_error(503)
                    return
            else:
                if not isinstance(body.get("card_id"), str):
                    self.send_error(400)
                    return
                try:
                    chat.answer(body["card_id"], body.get("answer"))
                except web_chat.CardGone:
                    self.send_error(409)  # 別台回過了：網頁重抓
                    return
                except web_chat.Closed:
                    self.send_error(503)
                    return
                except ValueError:
                    self.send_error(400)
                    return
            self._json(200, {"ok": True})
        except Exception as e:  # noqa: BLE001
            self._failed(e)

    def _mcp_ok(self):
        """/mcp（#104，D-587）：沒有庫開給 Duet 回 404。其餘一律要 Access 簽章、email 在這台記的名單上，
        127.0.0.1 也不放（cloudflared 進來也是本機；裁定 2）；瀏覽器從網頁送的（帶 Origin 或 Sec-Fetch-Site）回 403。過了回 True。"""
        code = 404 if not web_machine.mcp_keys() else None if self._mcp_signed() else 403
        if code is None:
            return True
        if self.command == "POST":
            web_pages._drain(self)
        web_pages._error(self, code)
        return False

    def _mcp_signed(self):
        if self.headers.get("Origin") is not None or self.headers.get("Sec-Fetch-Site") is not None:
            return False
        data = web_machine.read()
        cfg, allow = read_public(data), read_allow(data)
        if not cfg["access_team"] or not cfg["access_aud"] or allow is None:
            return False
        try:
            claims = web_access.verify(self.headers.get(web_access.HEADER), cfg["access_team"], cfg["access_aud"])
        except web_access.Denied:
            return False
        return web_access.allowed(claims, allow)

    def _vault(self, query):
        """?v=<庫代碼> 要是出現在網頁的庫（D-581 之 2）：對了記在 self.v、self.vault 回 True；
        不對（沒給、不在清單、資料夾不在、off）送 404 {"error": "no_vault"} 回 False，不跑任何 kb。"""
        v = (parse_qs(query or "").get("v") or [""])[0]
        vault = self.server.vaults().get(v) if v else None
        if vault is None:
            if self.command == "POST":
                web_pages._drain(self)
            web_pages._error(self, 404, "no_vault")
            return False
        self.v, self.vault = v, vault
        return True

    def _failed(self, e):
        _log(getattr(self, "vault", None), f"網頁請求出錯（{self.path[:80]}）：{type(e).__name__}: {str(e)[:150]}")
        try:
            self.send_error(500)
        except OSError:
            pass

    def _body(self):
        """POST 的檢查（第 2 份第 2 點）：X-Willy: 1（外站送不出自訂標頭）、Origin 有給要是自己的網址、64 KB 內的 JSON 物件。
        不符就送 403／413／400、回 None。"""
        try:
            size = int(self.headers.get("Content-Length") or "")
        except ValueError:
            size = -1
        origin = self.headers.get("Origin")
        own = own_origins(self)
        if (self.headers.get("X-Willy") or "").strip() != "1" or (origin is not None and origin.strip().lower() not in own):
            return self._reject(403, size)
        if size > BODY_MAX:
            return self._reject(413, size)
        if size < 0:
            return self._reject(400, size)
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            body = None
        if not isinstance(body, dict):
            self.send_error(400)
            return None
        return body

    def _reject(self, code, size):
        """不收這個 POST：body 在 DRAIN_MAX 以內先讀掉再回（沒讀完就關，Windows 會送 RST，對方收不到狀態碼），之後關連線。"""
        self.close_connection = True
        if 0 < size <= DRAIN_MAX:
            self.rfile.read(size)
        self.send_error(code)
        return None

    def _json(self, code, data):
        self._send(code, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"), "no-store")

    def _chat(self, query):
        after = parse_qs(query).get("after")
        if after is not None:
            try:
                after = int(after[0])
            except ValueError:
                self.send_error(400)
                return
        self._json(200, self.server.chat(self.v, self.vault).snapshot(after))

    def _events(self):
        """Server-Sent Events：有新訊息、卡片出現或消失、忙不忙變了就推一筆；沒事每 PING_SECONDS 秒一行 : ping。
        斷了瀏覽器自己重連（EventSource 內建），網頁再用 /api/chat?after= 補。"""
        try:
            chat = self.server.chat(self.v, self.vault)
        except web_chat.Closed:
            self.send_error(503)
            return
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        n = chat.event_count()
        try:
            self.wfile.write(b": willy\n\n")
            self.wfile.flush()
            while not chat.closed:
                n, evs = chat.events_after(n, PING_SECONDS)
                if evs:
                    data = "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in evs).encode("utf-8")
                elif chat.closed:
                    break
                else:
                    data = b": ping\n\n"
                self.wfile.write(data)
                self.wfile.flush()
        except OSError:
            pass  # 那台關了頁面

    def _send(self, code, ctype, body, cache):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path):
        target = static_file(path)
        if target is None:
            self.send_error(404)
            return
        self._send(200, TYPES[target.suffix.lower()], target.read_bytes(), "no-cache")


def static_file(path):
    """網址的路徑對到 web/ 底下的哪個檔；不在 web/ 底下、副檔名不在白名單、不是檔都回 None（送 404）。"""
    name = unquote(path)
    if name == "/":
        name = "/index.html"
    if not name.startswith("/") or any(c in name for c in "\\:\x00"):
        return None
    root = web_root().resolve()
    target = (root / name.lstrip("/")).resolve()
    if root not in target.parents or target.suffix.lower() not in TYPES or not target.is_file():
        return None
    return target


def start(port):
    """綁好 127.0.0.1:<port>、還沒開始收請求的伺服器（整台一個，不綁庫；port 0 讓系統給，實際的在 server_address[1]）；
    綁不上丟 PortBusy。"""
    info = _status_info()
    try:
        srv = _Server((HOST, port), _Handler)
    except OSError as e:
        raise PortBusy(*e.args) from e
    srv.setup_vaults()
    srv.status = info
    return srv


def probe(port, timeout=None):
    """GET 那個埠的 /api/status（不走 proxy）；回 dict，連不上或回的不是 JSON 回 None。"""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{HOST}:{port}/api/status", timeout=PROBE_SECONDS if timeout is None else timeout) as r:
            data = json.loads(r.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None



RESTART_WAIT = 10  # 秒，停掉舊版後等埠空出來


def _kill(pid):
    """停掉那個 pid（Windows 是 TerminateProcess）；測試換掉它。"""
    import signal
    os.kill(pid, signal.SIGTERM)


def _no_schedule():
    """這台不准動排程（測試環境）：停了網頁沒人重開；測試換掉它。"""
    from kb._lib import schedule
    return bool(os.environ.get(schedule.NO_SCHEDULE_ENV))


def restart_old(vault, wait=RESTART_WAIT):
    """kb upgrade --finish 收尾（#110 裁定 25）：網頁開著、這台在回的是別版的 willy 伺服器 → 停掉，排程改指新版並立刻跑；
    回 True＝重開了，沒在跑、已是這版、關著回 False。舊版自己交棒要等空閒，等不到時會照舊位置寫檔，所以這裡直接換。"""
    import time
    from kb._lib import schedule
    sw = read_switch()
    if not sw or not sw["on"]:
        return False
    got = probe(sw["port"])
    if not (got and got.get("app") == APP and got.get("machine") is True and isinstance(got.get("pid"), int)) \
            or got.get("version") == _version():
        return False
    if _no_schedule():  # 排程建不起來，停了就沒人重開（#112 裁定 5 (d)）
        _log(vault, f"升級後看到別版網頁（{got.get('version')}）在跑；設了 {schedule.NO_SCHEDULE_ENV}、沒排程能重開，沒停它")
        return False
    try:
        _kill(got["pid"])
    except OSError as e:
        _log(vault, f"升級後停不掉舊版網頁（pid {got['pid']}）：{e}")
        return False
    end = time.monotonic() + wait
    while probe(sw["port"], timeout=0.5) is not None and time.monotonic() < end:
        time.sleep(0.2)
    if schedule.ensure_web(vault) == "failed" or not schedule.run_web():
        _log(vault, "升級後舊版網頁停了，新版沒能立刻開；排程一分鐘內會再開")
    return True


# ---------- 每 60 秒的檢查 ----------

def _identity():
    """這個 plugin 在 installed_plugins.json 的那筆（市集、範圍）：照清單裡第一個還在的庫查；讀不到或沒有（開發時 --plugin-dir）回 None。"""
    from kb._lib import upgrade
    try:
        vault = web_machine.first_vault()
        return None if vault is None else upgrade.plugin_identity(vault)
    except Exception:  # noqa: BLE001
        return None


def _installed(identity):
    """同 upgrade.installed_version 那筆（市集、範圍、projectPath 相同）的 version 與 installPath；沒有回 None。"""
    from kb._lib import upgrade
    plugins = upgrade._read_installed() or {}
    for rec in plugins.get(f"{upgrade.PLUGIN_NAME}@{identity['market']}") or []:
        if (isinstance(rec, dict) and rec.get("scope") == identity["scope"]
                and rec.get("projectPath") == identity.get("project")):
            return {"version": rec.get("version"), "path": rec.get("installPath")}
    return None


def _run(argv, timeout):
    """跑新版的 ensure，不開視窗；回結束碼。測試換掉它。"""
    r = subprocess.run(argv, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode


def _python():
    from kb._lib import schedule
    return schedule._pythonw() or sys.executable


def _handoff(state):
    """plugin 換了版（升級或退回）而且空閒：跑新版的 kb.py web ensure；成功回 True（該退出），其他回 False 下一輪再試。
    帶 --vault 第一個還在的庫：退回 0.57 以前的版本時它的 ensure 要知識庫。"""
    if state.get("identity") is None:
        state["identity"] = _identity()
        if state["identity"] is None:
            return False
    rec = _installed(state["identity"])
    if not rec or not rec["version"] or not rec["path"] or rec["version"] == _version() or not idle():
        return False
    kb = Path(rec["path"]) / "scripts" / "kb.py"
    if not kb.is_file():
        _warn_once(state, (rec["version"], "missing"), f"plugin 換成 {rec['version']}，新版的 {kb} 不在，網頁還用舊版")
        return False
    first = web_machine.first_vault()
    try:
        code = _run([_python(), str(kb), "web", "ensure"] + (["--vault", str(first)] if first else []), ENSURE_SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        code = f"{type(e).__name__}: {e}"
    if code != 0:
        _warn_once(state, (rec["version"], "ensure"),
                   f"plugin 換成 {rec['version']}，新版的 web ensure 沒成功（{code}），網頁還用舊版；每分鐘再試")
        return False
    return idle()  # ensure 跑的那幾秒她又說話了：先不退，下一輪（空閒時）再交棒


def _warn_once(state, key, text):
    """換版沒交棒成：同一版同一個原因只寫一行 hook-errors（每分鐘再試，不每分鐘寫一行）。"""
    if state.get("warned") != key:
        state["warned"] = key
        _log(None, text)


def _check(state):
    """回該退出的原因；不用退出回 None。知識庫不見只從清單略過（srv.vaults），伺服器照跑、排程不刪。"""
    try:
        sw = read_switch(strict=True)
    except OSError as e:  # 讀不到不是關：這一輪不退出，下一輪再看（B-901）
        _log(None, f"網頁開關這一輪讀不到，先照開著：{type(e).__name__}: {e}")
        return None
    if not sw or not sw["on"]:
        return "off"
    if state.get("port") is not None and sw["port"] != state["port"]:
        return "port"
    if _handoff(state):
        return "upgraded"
    return None


def _fill_allow(state, now=None):
    """有對外網址、這台還沒記登入名單（這版之前設好的）：去 Cloudflare 讀一次記下來；失敗隔 ALLOW_RETRY 再試。"""
    import time
    now = time.time() if now is None else now
    if read_allow() is not None or not read_public()["public_host"]:
        return
    if now - state.get("allow_tried", -ALLOW_RETRY) < ALLOW_RETRY:
        return
    state["allow_tried"] = now
    try:
        sync_allow()
    except (web_access.Refused, NotSaved) as e:
        _log(None, f"手機登入的名單讀不到，先照 Cloudflare 的放行，{ALLOW_RETRY // 60} 分鐘後再試：{e}")


def _close_gone_chats(srv):
    """不在網頁上的庫（off、資料夾不見）：關掉它的對話（含 claude 與還連著的 SSE），之後又出現就重開一個。"""
    srv.forget_vaults()
    shown = srv.vaults()
    for v in srv.chat_keys():
        if v not in shown:
            chat = srv.drop_chat(v)
            if chat is not None:
                chat.close()


def _watch(srv, state, interval, stop):
    while not stop.wait(interval):
        try:
            _close_gone_chats(srv)
        except Exception as e:  # noqa: BLE001
            _log(None, f"關掉不在網頁上的庫的對話出錯：{type(e).__name__}: {str(e)[:150]}")
        for chat in srv.chat_list():
            try:
                chat.tick()  # 閒置太久就關 claude、每天清一次舊的對話紀錄
            except Exception as e:  # noqa: BLE001
                _log(chat.vault, f"網頁對話的定時檢查出錯：{type(e).__name__}: {str(e)[:150]}")
        try:
            _fill_allow(state)
        except Exception as e:  # noqa: BLE001
            _log(None, f"補記手機登入名單出錯：{type(e).__name__}: {str(e)[:150]}")
        try:
            reason = _check(state)
        except Exception as e:  # noqa: BLE001  檢查出錯不讓伺服器掛掉，下一輪再查
            _log(None, f"網頁的定時檢查出錯：{type(e).__name__}: {str(e)[:150]}")
            continue
        if reason:
            srv.shutdown()
            return


def _port_busy(port, now=None):
    """綁不上：那個埠是新的 willy（machine）→ 已有一個在跑，安靜退出；是 0.57 以前一個庫一個的舊伺服器 → 它換版交棒後會自己退，
    先安靜，連續 BUSY_PENDING_SECONDS 還佔著才記待處理（裁定 3）；不是 willy 或連不上 → 記待處理。"""
    import time
    now = time.time() if now is None else now
    other = probe(port)
    if other and other.get("app") == APP:
        if other.get("machine") is True:
            return
        since = web_machine.read().get("busy_since")
        if not isinstance(since, (int, float)) or isinstance(since, bool):
            web_machine.update_quiet(lambda d: d.update(busy_since=int(now)))
            return
        if now - since < BUSY_PENDING_SECONDS:
            return
    vault = web_machine.first_vault()
    if vault is None:
        _log(None, PORT_PENDING_TEXT.format(port=port))
        return
    from kb._lib import schedule
    schedule.record_pending(vault, PORT_PENDING_KEY, PORT_PENDING_TEXT.format(port=port), {"port": port}, "web")


def _started():
    """起來了：關「連接埠被佔」、清舊伺服器佔埠的起算時間。"""
    try:
        if "busy_since" in web_machine.read():
            web_machine.update_quiet(lambda d: d.pop("busy_since", None))
        vault = web_machine.first_vault()
        if vault is not None:
            from kb._lib import schedule
            schedule.resolve_pending(vault, PORT_PENDING_KEY)
    except Exception as e:  # noqa: BLE001
        _log(None, f"關「網頁的連接埠被佔」出錯：{type(e).__name__}: {e}")


def serve(port=None, task=None, interval=CHECK_SECONDS):
    """整台一個（D-581 之 1）：在 127.0.0.1:<port> 一直跑到該退出；port 沒給用機器設定的（之後埠改了也退出，讓排程用新的埠起來）。
    先搬一次舊設定（web_machine.migrate，搬過不重跑）。開關是 off 或沒有設定就不起來。回結束碼：已有一個在跑、埠被佔、
    開關關著、該退出都是 0（不讓排程一直報錯）；伺服器本身起不來寫 hook-errors 回 1。"""
    try:
        web_machine.migrate()
    except Exception as e:  # noqa: BLE001
        _log(None, f"搬網頁設定出錯：{type(e).__name__}: {str(e)[:150]}")
    sw = read_switch()
    if not sw or not sw["on"]:  # 關著（或排程沒刪成）：不起來，免得每分鐘開 60 秒又停
        if "busy_since" in web_machine.read():  # 關著時不再等舊伺服器：之後再開重新算 10 分鐘
            web_machine.update_quiet(lambda d: d.pop("busy_since", None))
        return 0
    follow = port is None
    if follow:
        port = sw["port"]
    try:
        srv = start(port)
    except PortBusy:
        _port_busy(port)
        return 0
    except Exception as e:  # noqa: BLE001
        _log(None, f"網頁小伺服器起不來：{type(e).__name__}: {str(e)[:150]}")
        return 1
    _started()
    state = {"port": port if follow else None, "task": task, "identity": _identity()}
    stop = threading.Event()
    global _srv
    _srv = srv
    threading.Thread(target=_watch, args=(srv, state, interval, stop), daemon=True).start()
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if _srv is srv:
            _srv = None
        srv.server_close()  # 先關每個庫對話的 claude（_Server.server_close）
    return 0
