"""日程前後關係繞成一圈（#88 第 3 段，D-566）：兩台各加一半「在等」才會有；讀的時候不擋不丟，這裡列成一件待處理
agenda_link_cycle（每圈一件），講出那一圈每件的字，她說拿掉哪一條。自動修不了。"""
from kb._lib import agenda
from kb.lint import runner

NAME = "日程關係繞圈"


def run(ctx):
    data = agenda.load(ctx.vault)
    by_id = {i.get("id"): i for i in data["items"] if isinstance(i, dict)}
    team = {i.get("id") for i in agenda.shared(ctx.vault, by_id.values())}
    out = []
    for ring in agenda.link_cycles(data):
        if not team.issuperset(ring):  # 待處理是全隊共用的：圈裡有私人的就不列（#126）
            continue
        names = [by_id[i].get("text") for i in ring]
        pairs = "、".join(f"「{names[n]}」等「{names[(n + 1) % len(names)]}」" for n in range(len(names)))
        out.append(runner.finding("agenda_link_cycle", "decide", "agenda_link_cycle:" + ",".join(ring),
                                  f"日程的前後關係繞成一圈：{pairs}；要拿掉哪一條？", data={"ids": ring}))
    return out
