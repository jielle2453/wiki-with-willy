"""這台還有沒抄回庫裡的本機檔（B-869，D-619 裁定 17）：一台一件待處理，抄完自己關。
待處理全隊看得到：只寫哪台、幾份，不寫檔名。鍵與 check 都帶這台的夾名、不用模組名，別台的健檢才不會把這件當成不成立關掉。"""
from kb._lib import env, machine, pending
from kb.lint import runner

SCOPE = "local"
NAME = "沒抄回的本機檔"
KEY = "local_left:"
TEXT = "「{name}」這台電腦有 {n} 份回合備份還沒抄回知識庫，先留在那台；請服務人員在那台跑 kb moved 看原因"


def run(ctx):
    key = KEY + machine.folder(ctx.vault)
    # 只看搬離到一半的（.leaving）：沒帶設定的終端機跑健檢，不把正在用的本機那份算進來
    n = len(machine.stranded(ctx.vault)) if (machine.local_dir(ctx.vault) / machine.LEAVING).is_file() else 0
    if not n:
        pending.close_lint_gone(ctx.vault, lambda i: i.get("key"), {key}, (), ctx.turn_id)
        return []
    return [runner.finding(key, "decide", key, TEXT.format(name=env.machine_name(), n=n), items=[n], data={"n": n})]
