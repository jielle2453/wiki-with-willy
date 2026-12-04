"""本庫的背景比對排程指向別的庫（B-698 第 5 節，D-573）：例如複製出來的庫帶著舊的知識庫編號，兩個庫輪流把排程改成自己的。
列一件待處理請服務人員看；不做全台掃描（全台看 kb schedule list）。每台各自查（排程是這台的）。"""
from kb._lib import schedule
from kb.lint import runner

SCOPE = "local"
NAME = "背景比對排程"
KEY = "schedule_elsewhere"
TEXT = "這個知識庫的背景比對排程指向另一個夾（{target}），可能是複製過來的庫跟原本那個共用編號；請服務人員看一下（kb schedule list）"


def run(ctx):
    target = schedule.points_elsewhere(ctx.vault)
    if not target:
        return []
    return [runner.finding("schedule_elsewhere", "decide", KEY, TEXT.format(target=target), items=[target],
                           data={"target": target})]
