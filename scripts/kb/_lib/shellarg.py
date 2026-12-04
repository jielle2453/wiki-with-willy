"""指令參數的引號（從 plan 搬出來，B-698 第 6 節）：守門插 --session／--turn 只要這一小塊，不用載 plan 那一整串
（cards、inventory、agenda…）。plan 照舊 re-export shell_arg、CURLY_QUOTES。"""
import re

_SAFE = re.compile(r"[\w./:@+=,\-]+")
_ESCAPE = re.compile(r'(["\\$`])')
CURLY_QUOTES = frozenset(chr(c) for c in range(0x2018, 0x2020))  # ‘’‚‛“”„‟：PowerShell 也當引號（第二輪修）


def shell_arg(arg):
    """指令參數：安全字元（含中文）照寫，有空白或特殊字元加雙引號、裡面的 " \\ 前面加反斜線；有 $ 或反引號改用單引號
    （雙引號裡 PowerShell 會展開，manage 第二版測試）；同時又有單引號就給不出來，回 None。"""
    arg = str(arg)
    if CURLY_QUOTES & set(arg):  # 彎引號比照「有單引號」：單雙引號都包不住，不給指令
        return None
    if "$" in arg or "`" in arg:
        return None if "'" in arg else f"'{arg}'"
    if _SAFE.fullmatch(arg):
        return arg
    return '"' + _ESCAPE.sub(r"\\\1", arg) + '"'
