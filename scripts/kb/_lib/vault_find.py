"""找知識庫（B-816 從 kb.guard 拆出來）：hook 開頭只要知道在不在知識庫裡，不必載入整支守門（import 加編正規式約 0.15 秒）。
kb.guard.find_vault 仍可用（同一支）。"""
from pathlib import Path

from kb._lib import machine
from kb._lib import sources as sources_lib
from kb._lib.paths import normalize, remember_case


def _machine_marked(d):
    """.system/機器/ 底下哪一台的夾裡有 sources.json（同 hooks/guard._marked）。"""
    m = d / machine.ROOT_POSIX
    try:
        return any((x / "sources.json").is_file() for x in m.iterdir())  # 沒有這夾 iterdir 丟 OSError，不先 is_dir（裁定 26）
    except OSError:
        return False


def find_vault(cwd):
    """從 cwd 往上找第一個含 .system/sources.json（或來源流水檔夾）的目錄；找不到回 None（不是在知識庫裡開的對話）。
    新 clone 只有流水檔、沒有 .gitignore 擋掉的衍生副本：先從流水檔補出副本再認（#39）。"""
    if not cwd:
        return None
    try:
        p = Path(normalize(cwd, None, keep_case=True))  # D-604：碰磁碟用原大小寫（Drive 捷徑夾分大小寫）
    except (OSError, ValueError):
        return None
    for d in [p, *p.parents]:
        if (d / sources_lib.SOURCES_REL).is_file() or _machine_marked(d):  # 舊位置（還沒升級）或某台的夾裡有（#110）
            remember_case(str(d))  # 之後守門用小寫比對、碰磁碟換回這個大小寫（D-604）
            return d
        from kb._lib import streams
        if streams.exists(d, "sources"):  # 空的流水檔夾不算
            try:  # load 快取命中時不寫副本，所以直接寫
                streams._mirror(d, "sources", streams.load(d, "sources"))
            except Exception:  # noqa: BLE001  補不出來照樣認：之後讀登記表的地方照舊報讀不了
                pass
            remember_case(str(d))
            return d
    return None
