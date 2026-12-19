"""每天第一句比較慢的「版本、排程」兩行在背景算（B-816 第 2 點）：_checks._slow_daily 開這支、不等，算好存進這台的
env.json 這台那一筆的 daily_bg，下一句開頭 take_daily_bg 拿走。不是 hook 入口（hooks.json 沒列）；用法：python _daily_bg.py <知識庫>。
跟 hook 一樣不從 scripts/ 跑，所以這裡動 sys.path（CLAUDE.md 三）。"""
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, HERE)

import _checks  # noqa: E402

_checks.SOURCE = "daily"


def main(vault):
    try:
        _checks._save_daily_bg(vault, _checks.slow_daily_lines(vault))
    except BaseException as e:  # noqa: BLE001  背景：只記 log
        _checks.log_vault(vault, e)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main(sys.argv[1])
