"""網頁的只讀（#105，D-588 待決 1）：在小伺服器程序裡直接跑 kb 的只讀子命令（home、agenda list、cards list、find…），
不另開 python；結果照知識庫的檔案指紋快取，檔沒變第二次直接回。寫入照舊走 web_pages.run_kb 另開 kb（留紀錄、退回、鎖不變）。
跑的就是 kb.cli.main，輸出跟指令列 `kb … --json` 同一份；stdout 用每條執行緒自己的緩衝收，不搶別的執行緒的輸出。"""
import datetime as dt
import io
import os
import sys
import threading
import time
from pathlib import Path

CACHE_MAX = 64  # 每次超過就整個清掉（換檢視、多庫各幾份，夠用）
CACHE_SECONDS = 30  # 庫外的東西（原檔在不在、這台的設定）指紋看不到：放多久就重跑
WAIT = 30  # 排在別的只讀後面最多等幾秒，等不到丟 web_pages.Busy（503）
READ_MAX = 4  # 同時最多跑幾個只讀（#112 D-599）
# 純讀（不寫任何檔，可以跟別的同時跑）：照 #112 盤點表；沒列的一律當「會寫檔的只讀」，互相排隊（裁定 2）。
# home 會經 asks_cli._collect → cards.todo → turn.current 開回合寫 current.json（盤點表 W1），所以不在這裡。
PURE = (("pending", "list"), ("agenda", "list"), ("cards", "list"), ("entity", "list"), ("entity", "panel"))  # lookup 只有 --id 算（is_pure；裁定 5 (c)）
IN_PROCESS = PURE + (("home",), ("lookup",))  # 網頁在伺服器裡跑的只讀；cli.main 對這些開 profile.call_scope
SKIP_REL = {".git", ".obsidian", ".trash", ".system/journal", ".system/versions", ".system/turns", ".system/guard-status"}
SKIP_FILES = {".system/ledger.tsv", ".system/hook-errors.log"}  # kb 自己每次都寫的紀錄：不算知識庫變了

_slots = threading.BoundedSemaphore(READ_MAX)
_write_lock = threading.Lock()  # 會寫檔的只讀（不在 PURE 的）同一時間只跑一個
_cache_lock = threading.Lock()
_cache = {}  # (知識庫, args) → (指紋, (結束碼, stdout, stderr))
_local = threading.local()


class _Out:
    """裝在 sys.stdout／stderr 上：這條執行緒在收就寫進它的緩衝，不然照舊寫到原本的。"""
    def __init__(self, real, name):
        self._real, self._name = real, name

    def _buf(self):
        return getattr(_local, self._name, None)

    def write(self, s):
        b = self._buf()
        if b is not None:
            return b.write(s)
        return self._real.write(s) if self._real is not None else len(s)

    def flush(self):
        if self._buf() is None and self._real is not None:
            self._real.flush()

    def __getattr__(self, name):
        return getattr(self._real, name)


def _install():
    if not isinstance(sys.stdout, _Out):
        sys.stdout = _Out(sys.stdout, "out")
    if not isinstance(sys.stderr, _Out):
        sys.stderr = _Out(sys.stderr, "err")


def _with_vault(vault, args):
    """子命令的 --vault 放在 `--` 之前（find 的字可能以 - 開頭）。"""
    args = list(args)
    i = args.index("--") if "--" in args else len(args)
    return args[:i] + ["--vault", str(vault)] + args[i:]


def _words(args):
    return tuple(a for a in args if not str(a).startswith("-"))


def _match(args, table):
    w = _words(args)
    return any(w[:len(t)] == t for t in table)


def is_pure(args):
    """這個子命令是純讀（可以跟別的只讀同時跑）嗎；沒列的回 False（排隊）。"""
    return _match(args, PURE) or (_words(args)[:1] == ("lookup",) and "--id" in args)  # lookup <名稱> 會寫，排隊


def in_process(args):
    """網頁在伺服器裡跑的只讀子命令嗎（cli.main 用來開 profile.call_scope）。"""
    return _match(args, IN_PROCESS)


def _inproc(vault, args):
    """跑一次 kb.cli.main，回 (結束碼, stdout, stderr)。測試換掉它。
    會寫檔的先排 _write_lock 再拿位子（排隊的不佔位子，純讀照樣進得來）；等超過 WAIT 丟 Busy。"""
    from kb._lib import web_pages
    deadline = time.monotonic() + WAIT
    pure = is_pure(args)
    if not pure and not _write_lock.acquire(timeout=WAIT):
        raise web_pages.Busy()
    try:
        if not _slots.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise web_pages.Busy()
        try:
            return _call(vault, args)
        finally:
            _slots.release()
    finally:
        if not pure:
            _write_lock.release()


def _call(vault, args):
    from kb import cli
    out, err = io.StringIO(), io.StringIO()
    _install()  # 每次看：別人換掉 sys.stdout 也再裝回來
    _local.out, _local.err = out, err
    try:
        code = cli.main(_with_vault(vault, args))
    except SystemExit as e:  # argparse 看不懂、sys.exit("一句")
        if isinstance(e.code, int) or e.code is None:
            code = e.code or 0
        else:
            err.write(f"{e.code}\n")
            code = 1
    except Exception as e:  # noqa: BLE001
        err.write(f"{type(e).__name__}: {e}\n")
        code = 1
    finally:
        _local.out = _local.err = None
    return (code or 0), out.getvalue(), err.getvalue()


def fingerprint(vault):
    """知識庫的檔案指紋：每個檔（略過 SKIP_REL、SKIP_FILES，都從庫根算）的 (路徑, 修改時間, 大小) 合起來；讀不到的略過。"""
    h, stack = [], [(str(vault), "")]
    while stack:
        d, rel = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    r = f"{rel}/{e.name}" if rel else e.name
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if r not in SKIP_REL and e.name != "__pycache__":
                                stack.append((e.path, r))
                        elif r not in SKIP_FILES:
                            st = e.stat(follow_symlinks=False)
                            h.append((e.path, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        except OSError:
            continue
    h.sort()
    return hash(tuple(h))


def run(vault, args, cache=True):
    """只讀的 kb 子命令 → (結束碼, stdout, stderr)。cache：檔沒變回上次的（只存成功的）；False 一定重跑（寫入前的比對用）。"""
    key = (str(Path(vault)), tuple(args), dt.date.today())  # 換日了首頁的「今天」不同
    fp = fingerprint(vault) if cache else None  # 跑之前算：跑的中間別人改了檔，下次指紋不同會重跑，不會把舊的配新指紋
    if cache:
        with _cache_lock:
            hit = _cache.get(key)
        if hit and hit[0] == fp and time.monotonic() - hit[2] < CACHE_SECONDS:
            return hit[1]
    got = _inproc(vault, args)
    if cache and got[0] == 0:
        with _cache_lock:
            if len(_cache) >= CACHE_MAX:
                _cache.clear()
            _cache[key] = (fp, got, time.monotonic())
    return got


def clear():
    with _cache_lock:
        _cache.clear()
