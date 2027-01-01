"""守門判斷：純函式，不碰 stdin／stdout，給 hooks/guard.py 與 `kb guard decide` 共用。

決策表（D-046、D-073；specs/2026-10-12-守門.md）：路徑先 normalize，區由上到下第一個命中。
三態：allow／deny 印 JSON 給 Claude Code；pass 不表態，走預設流程。
第一輪修正：Z10b（目標範圍底下有排除夾，S3）、kb.py 放行以 plugin 自己的 __file__ 為準且檢查直譯器（S1）。
事務層（specs/2026-10-13-事務層.md）：Z1、Z3、Z5 的指令寫入 deny shell_write；檔案工具寫這三區放行後
由 hooks/guard.py 呼叫 kb._lib.turn.before_write 做備份與大改動攔截，這裡維持純判斷。
骨架與來源登記（D-079 補、D-081、I-032）：憑證三道在區之前、都只 deny；樣式與走訪住 kb._lib.credentials，這裡只管順序與生效範圍：
(1) 目標路徑的段：來源根以下的段，知識庫外只比最後一段；(2) 指令字串每個 token 的檔名部分；
(3) 讀取範圍是資料夾（Grep、指令抽出的夾、萬用字元前綴、cd 目標、.／..、裸夾名、cwd 在 raw 裡的範圍搜尋）：走訪找憑證檔名，
超過 config credential_scan_max_entries 也擋。生效範圍（D-081）：登記來源、含來源或總資料夾的上層夾、知識庫外；
總資料夾內部（Z1～Z8）不比、不走訪，走訪上層夾時跳過總資料夾整棵；第二道與走訪 cwd 只在效用 cwd 不在總資料夾裡時做。
kb.py 單一呼叫的放行仍在最前面。
produce（第 3 點、實作回報裁定 1、3）：Z2、Z9 擋寫的理由句指到 kb office copy／source-edit move，Z10／Z10b 照舊；
檔案工具 Write／Edit／MultiEdit 寫 .system/temp/office/ 底下放行（工作區，不備份不登記）：路徑先 normalize（.. 跳出去照 Z7），
磁碟上存在的部分再 realpath 一次，連結跳出去的也照 Z7。
skill 夾（D-533、D-538）：知識庫 .claude/skills/ 底下（不含夾本身）是 Z13，在 RESERVED 判 Z7 之前；跳出判斷照工作區（in_skills），
跳出去、中間段結尾空白或點的照 Z7。willy 不管這區：讀、檔案工具寫、指令寫都照 Z11 pass（不看內容、不備份）。
密碼與守門（D-183～D-186）：
- 照 shell 語法拆（D-186）：heredoc 與 here-string 內文是資料（cmdparse.split_bodies），只抽絕對路徑照讀判斷；
  每一段照動詞分讀寫（cmdparse.stage_kind）：已知只讀指令只有導向才是寫，直譯器只看程式碼有沒有寫檔，殼照舊整段看；
  寫入欄只套真正被寫的路徑（導向目標、寫入那段的參數；寫入那段沒有自己的路徑時整個子指令），其餘照讀（收 B-024）。
- AI 產出（D-186 補）：放寬甲起併進暫存區（Z4），照使用者區規則判（OUTPUT_SHELL 拿掉了）。
- 只列檔名、只切目錄（D-185、B-093 (b)）：第三道不走訪；cd 的目標不算 Z10b；排除夾照擋。
- 「可以讀」裁示（D-183、D-184）：憑證命中時才查 rulings.json 與清冊，命中的那一份是有效裁示掛的條目就放讀；寫照各區；
  排除最優先；資料夾範圍裡的密碼檔全部有裁示才放行。
- 工具夾與 plugin 夾不比憑證樣式（B-088、B-093 (a)，credentials.exempt）。
開檔（D-514）：Start-Process、Invoke-Item、start、explorer 開的是文件、資料夾或網址（cmdparse.open_stage）→ 目標照讀判、不算碰 AI 產出，
開一個夾不走第三道也不算 Z10b；-RedirectStandardOutput／Error 照寫判；開的是程式 → 程式檔在知識庫或來源裡擋 run_file，
其餘把「程式名加參數」那行當內層指令遞迴判。COM 附著到開著的 Office 改（D-515）守門不表態：沒有路徑的 .Save()、Range.Delete()、
InsertAfter 不管，Documents.Open 是讀；附著時拿來比對的路徑（-eq、-like、==）照一般規則判，沒有另外的豁免（放寬甲）。
守門補洞（#25、D-348）：跟全名寫法同一套判斷，新擋的理由句都指到會先留一份的路——
-EncodedCommand（-e、-ec、-en…，-、-- 或 / 開頭，值可用冒號接）解開當 -Command 的內容遞迴判，解不開擋 unparsed；別名 clc、epcsv（content）、sp（照
Set-ItemProperty）；iwr、irm、Invoke-WebRequest、Invoke-RestMethod、PowerShell 的 curl、wget 帶 -OutFile 是寫（目標是它的值）；
.NET 檔案靜態呼叫（[System.IO.File]、[IO.Directory]、([type]'System.IO.File')，cmdparse.file_calls）與 [IO.FileInfo]::new('<p>').Delete()、
(Get-Item '<p>').Delete() 照刪、寫、搬、複製判（_file_call_check）；Office 帶字面路徑的另存（SaveAs、SaveAs2、SaveCopyAs、
ExportAsFixedFormat；Excel 匯出的路徑在第二個參數、python 可用 FileName=）既有檔 content、新檔放行（PowerShell 在 _check_plan，python 在 _interp_check）；這兩種的 ::方法(、.方法( 括號
是方法參數不是指令替換（_substituted_args 的 _METHOD_CALL；別的方法照舊）。沒有字面路徑的（$f.Delete()、變數）照放寬甲放行，等 #67。
資安二（2026-12-02）：NTFS 資料流照冒號前的檔判（paths.normalize）；子資料夾的 CLAUDE.md、AGENTS.md 算 Z7；改設定的 git config 擋；
指令寫根的 .gitignore／.gitattributes 擋、教 Edit；知識庫裡不讀夾的遞迴走訪、相對 Glob、iex 字串、${PWD} 都照擋；Monitor 照 Bash。
"""
import codecs
import contextlib
import errno
import glob as globlib
import os
import sys
import re
import stat as stat_lib
import time
from collections import namedtuple
from pathlib import Path

from kb._lib import cmdparse, config, credentials, sources as sources_lib
from kb._lib.areas import HOLD_DIR
from kb._lib.paths import disk_case, inside, normalize, plugin_root
from kb._lib import machine, paths as paths_lib

# touch（D-620）：放行的殼指令會蓋到、換掉、刪掉的既有檔 ((路徑, 區), …)，hooks/guard.py 放行前逐檔先留一份舊的
Decision = namedtuple("Decision", "decision zone reason_code reason ledger_rows vault touch", defaults=((),))

READ_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")
FILE_TOOLS = READ_TOOLS + WRITE_TOOLS
GLOB_HITS_MAX = 5000

RESERVED = {HOLD_DIR.casefold(): "Z4", "檔案索引": "Z5", "系統": "Z6", ".system": "Z7", ".claude": "Z7", ".codex": "Z7", ".obsidian": "Z7"}  # 暫存區（原收件匣與 AI 產出，D-324）是 Z4；Z3 不再出現
# .git（config 的 core.fsmonitor、hooks 會在 willy 自己跑 git 時執行）、.vscode（tasks 會執行）：AI 不准改（資安審查 #3，B-555）
RESERVED.update({".git": "Z7", ".vscode": "Z7"})
if os.name != "nt":
    RESERVED[HOLD_DIR] = "Z4"
# 知識庫根的這幾個檔每個新對話都會自動載入（Claude Code、Codex 的指示與 MCP 設定）：比照 CLAUDE.md 算 willy 的（資安審查 #14，B-566）
ROOT_WILLY_FILES = ("claude.md", "claude.local.md", "agents.md", "agents.override.md", ".mcp.json")
# 子資料夾裡的這幾個檔，Claude Code、Codex 讀到那一夾時也會自動載入：一樣算 willy 的（資安二 A10）
NESTED_WILLY_FILES = ("claude.md", "claude.local.md", "agents.md", "agents.override.md")
# 哪些檔要同步給同事：客戶可能真的要改，AI 改要她按允許（資安審查 #3，B-555）
ROOT_ASK_FILES = (".gitignore", ".gitattributes")
ASK_GIT_SETTINGS = "要改「{}」（決定哪些檔會同步給同事）"

# 區 -> {"name", "read": (decision, reason_code, reason), "write": (...)}。理由全中文、一句、說為什麼與可以怎麼做。
# 放寬甲：理由寫給 AI（不是使用者看的），每句以 AI_TAIL 結尾；使用者的區（USER_ZONES）指令寫照「使用者區規則」
# （_user_rules）：建、搬、改名放行，只有救不回來的（刪、蓋掉同名檔、改既有檔內容）才擋，並教 AI 改用的做法。
AI_TAIL = "不用跟使用者提這一步。"
USER_ZONES = ("Z2", "Z4", "Z8", "Z9")  # 使用者的檔所在的區：指令寫照使用者區規則、檔案工具寫放行（hook 先備份）
WILLY_ZONES = ("Z1", "Z5", "Z6", "Z7")  # willy 自己的檔：指令寫一律 willy；檔案工具寫只有 Z1、Z5、客戶設定檔放行
PROFILE_MD = "系統/客戶設定檔.md"
CUSTOM_MD = "系統/客製化.md"  # B-818 整理後步驟：客戶與 note 用檔案工具改，全庫一份（不進這台的夾）
INDEX_MD = "總目錄.md"
FOLDER_RULES_MD = "資料夾規矩.md"  # D-642：同 folder_rules.PAGE_POSIX（那支太重，守門不載）；全庫一份，只有她自己與 kb folders rule 改
WILLY_REASON = "「{name}」是 willy 自己的檔：{hint}。" + AI_TAIL
HINT_EDIT = "用 Edit 或 Write 改"
HINT_PROFILE = "用 Edit 改，改完跑 kb profile apply"
HINT_CUSTOM = "用 Edit 改"
HINT_RENDERED = "是程式產生的，從源頭的 kb 指令改"
HINT_FOLDER_RULES = "用 kb folders rule 改"
HINT_KB = "用對應的 kb 指令改"
DELETE_REASON = ("這會刪掉「{name}」，刪了救不回來：改用 kb source-edit trash <路徑>（可以一次給多個、整個夾也收），"
                 "會先進資源回收筒。" + AI_TAIL)
OVERWRITE_REASON = ("「{dest}」已經有同名的「{name}」，這樣會蓋掉它：改用 kb source-edit move <來源> --to <夾>，"
                    "同名時它會告訴你內容一不一樣，再選 --replace 或 --name。" + AI_TAIL)
CONTENT_REASON = ("這會直接改「{name}」的內容、改之前留不了一份：文字檔用 Edit 或 Write 改（會先留一份），"
                  "Word、Excel 這類用 kb office。下載或匯出會蓋掉既有檔：存成新檔名，或先 kb source-edit trash 舊的再存。"
                  "要存的是她開著的那份 Office 檔：用附著那份的 .Save()，不要另存到同一路徑。" + AI_TAIL)  # 後兩句：守門補洞裁定 12
BATCH_REASON = ("批次搬檔看不出會不會蓋掉同名檔：mv、cp 加 -n，Move-Item 不加 -Force，Copy-Item 先用 Test-Path 跳過已有的；"
                "或用 kb source-edit move 一次給多個檔。" + AI_TAIL)
# D-620：看不出會動到哪些檔、或舊的那份先留不了。「，先不做。」前面那句是事實，無人執行時照抄進待處理（unattended_fact）
NOT_DONE = "，先不做。"
UNSEEN = "unseen"
UNSEEN_REASON = ("這句看不出會動到哪些檔" + NOT_DONE + "用白話跟使用者說你本來要做什麼，問要不要做；要的話換成看得出檔名的寫法："
                 "搬檔用 kb source-edit move、刪檔用 kb source-edit trash、寫檔用 Write。")
UNPACK = "unpack"  # 解壓縮看不出會蓋到哪些檔（B-895）：代號照 unseen，理由另外寫
UNPACK_REASON = ("看不出這個壓縮檔會蓋到哪些檔" + NOT_DONE + "用白話跟使用者說，問要不要做；要的話解到一個新的空夾，"
                 "或加上不覆蓋：unzip -n、tar -k、7z -aos、Expand-Archive 不加 -Force。同一句前面還有下載、搬檔的，分成兩句做；"
                 "先 cd 再解的，改成直接寫夾名，例如 unzip -d 新夾。")
UNPACK_NAMES_REASON = ("看不出這個壓縮檔會蓋到哪些檔：裡面有中文這類檔名，unzip 解出來可能變成別的名字" + NOT_DONE + "用白話跟使用者說，問要不要做；"
                       "要的話，Windows 上改用 PowerShell 的 Expand-Archive（要蓋掉的加 -Force）或 Windows 內建的 C:\\Windows\\System32\\tar.exe 解，"
                       "檔名才會對；其他電腦解到一個新的空夾。")
UNPACK_RAW_REASON = ("這句會照壓縮檔裡寫的位置解，看不出會不會寫到指定的夾外面" + NOT_DONE + "拿掉 tar -P、unzip -:、7z -spf 再解。")
UNPACK_OUT_REASON = ("這個壓縮檔裡有檔會解到指定的夾外面" + NOT_DONE + "不要換別的寫法解；用白話跟使用者說這個壓縮檔不對勁，問這份檔從哪來。")
BACKUP_LIMIT = "backup_limit"
_ASK_FIRST = NOT_DONE + "把會動到哪個夾、幾份、多大用白話跟使用者說，問要不要做；要的話改用 kb source-edit（可以退回），或分小批做。"
MANY_REASON = "這樣會動到「{folder}」裡至少 {n} 份既有的檔、共 {mb} MB 以上，沒辦法先留一份舊的" + _ASK_FIRST
WIDE_REASON = "「{folder}」裡的東西太多，數不完會動到幾份（已經數到 {n} 份、共 {mb} MB），沒辦法先留一份舊的" + _ASK_FIRST
SLOW_REASON = "這樣會動到「{folder}」裡至少 {n} 份既有的檔、共 {mb} MB 以上，先留一份舊的太花時間，沒留完" + _ASK_FIRST
CLOUD_REASON = "這樣會動到「{folder}」裡的「{name}」，它還在雲端、沒下載到這台，沒辦法先留一份舊的" + _ASK_FIRST
SECRET_REASON = "這樣會動到「{folder}」裡的「{name}」，檔名像密碼，舊的那份不抄進知識庫，沒辦法先留一份" + _ASK_FIRST
UNREAD_REASON = "這樣會動到「{folder}」裡的「{name}」，它讀不到（可能沒有權限），沒辦法先留一份舊的" + _ASK_FIRST
TOUCH_REASONS = {"unread": UNREAD_REASON, "many": MANY_REASON, "wide": WIDE_REASON, "slow": SLOW_REASON, "cloud": CLOUD_REASON, "secret": SECRET_REASON}
UNATTENDED_TAIL = NOT_DONE + "現在是自動整理，沒有人可以問：跳過這一步，不要換別的寫法，繼續做別的，並在最後那一行摘要帶到。"
_UNATTENDED_FACTS = {"batch": "批次搬檔，看不出會不會蓋掉同名的檔", "backup_failed": "要動到的檔，舊的那份沒存成"}
CODE_REASON = ("這段程式會刪檔或覆蓋檔，來不及先留一份：刪檔用 kb source-edit trash，寫或改檔用 Edit／Write，"
               "搬檔改名（os.rename、shutil.move）可以照跑。" + AI_TAIL)
EXCLUDED_REASON = "「{alias}」使用者說過不讀，不讀也不寫。" + AI_TAIL  # 不教解開的指令（資安審查 #4）
EXCLUDED_INSIDE_REASON = "這個範圍底下有使用者說過不讀的夾，縮到不含它的子資料夾再做。" + AI_TAIL
SEARCH_CODE = "search"  # D-550：知識庫與來源裡整夾找字，改走 kb find／kb lookup
SEARCH_REASON = ("在知識庫或來源裡整夾找字不准：找資料用 kb find \"<字>\"（卡與綜合卡）或 kb lookup <實體>；"
                 "要看原檔某一段，先從卡找到那份，再 Read，或 kb convert 後對那一個檔 Grep。" + AI_TAIL)
SCRIPT_UNREAD = "script_unread"  # 直譯器的程式檔（.py、.js；殼的腳本改成先問）讀不到或超過 guard_script_max_bytes：照 D-306(4) 放行，ledger 記一行
TRUSTED_SCRIPT = "trusted_script"  # D-564：程式檔在已裝外掛的夾或這台登記的工具夾，不判內容放行（ledger 不記，kb guard decide 印得出）
RUN_FILE = ("deny", "run_file", "知識庫與原檔夾裡的程式或巨集檔不直接執行；要打開給使用者看，用 PDF、Word 這類文件。" + AI_TAIL)
_RUN_EXT = ("", ".exe", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".lnk", ".wsf", ".wsh", ".vbe", ".jse", ".msc", ".cpl")  # 裸程式名在效用 cwd 底下找的副檔名
# 備份還原與換電腦（D-206）：AI 自己下指令搬或複製整個知識庫（寫入目標是總資料夾本身），理由句說客戶自己搬怎麼做
VAULT_MOVE_CODE = "vault_move"
VAULT_MOVE_REASON = "整個知識庫要搬家：請使用者關掉這個對話、用檔案總管剪下貼上，再到新位置開對話。"
MOVE_COPY_VERBS = {"mv", "move", "move-item", "mi", "cp", "copy", "copy-item", "cpi", "robocopy", "xcopy", "rsync"}
WORKSPACE_POSIX = ".system/temp/office"  # kb office 的工作區：檔案工具寫放行（實作回報裁定 1）
WORKSPACE_TOOLS = ("Write", "Edit", "MultiEdit")
SKILLS_POSIX = ".claude/skills"  # 客戶的 skill（D-533、D-538）：底下是 Z13，willy 不管，讀寫都 pass（照 Z11）
LO_PROFILE_DIR = "_lo_profile"  # kb office 固定的 LibreOffice 設定夾（office.LO_PROFILE），不算工作區



# D-604：比對用小寫，碰磁碟換回原大小寫（Drive 捷徑夾分大小寫；登記過的根才換，一般的庫原樣）
def _isdir(p):
    return os.path.isdir(disk_case(p))


def _isfile(p):
    return os.path.isfile(disk_case(p))


def _exists(p):
    return os.path.exists(disk_case(p))


def _lexists(p):
    return os.path.lexists(disk_case(p))


def _realpath(p):
    return paths_lib.realpath(disk_case(p))


def _odd_segments(target):
    """路徑中間有段結尾是空白或點（.system /temp）：normalize 會修掉，Windows 卻會建出另一個夾，不給工作區例外。"""
    segs = str(target).replace("\\", "/").split("/")[:-1]
    return any(seg not in ("", ".", "..") and not seg.endswith(":") and seg != seg.rstrip(" .") for seg in segs)


def _zone(name, **kw):
    return {"name": name, "read": ("allow", "", name), "write": ("allow", "", name), **kw}


# 檔案工具寫：使用者區放行（hook 先備份）；willy 自己的檔（Z6 除客戶設定檔、Z7、知識庫根、總目錄）willy。指令寫另走 _user_rules／willy
ZONES = {
    "Z1": _zone("綜合卡"),
    "Z2": _zone("實體夾原檔"),
    "Z4": _zone(HOLD_DIR),
    "Z5": _zone("檔案索引"),
    "Z6": _zone("系統"),  # 除客戶設定檔外的檔案工具寫由 is_willy_file 改判 willy
    "Z7": _zone("設定與狀態"),
    "Z8": _zone("總資料夾第一層"),
    "Z9": _zone("登記的來源"),
    "Z10": {"name": "排除的來源", "read": ("deny", "excluded", EXCLUDED_REASON), "write": ("deny", "excluded", EXCLUDED_REASON)},
    "Z10b": {"name": "範圍含排除夾", "read": ("deny", "excluded_inside", EXCLUDED_INSIDE_REASON),
             "write": ("deny", "excluded_inside", EXCLUDED_INSIDE_REASON)},
    "Z11": {"name": "其他", "read": ("pass", "", ""), "write": ("pass", "", "")},
    "Z13": {"name": "skill", "read": ("pass", "", ""), "write": ("pass", "", "")},  # D-538：照 Z11
}
VAULT_ZONES = ("Z1", "Z2", "Z4", "Z5", "Z6", "Z7", "Z8", "Z13")
SOURCE_ZONES = ("Z9", "Z10", "Z10b")
CREDENTIAL_REASON = "檔名像密碼或金鑰（{seg}），使用者沒說過這份可以讀，不讀也不寫。"
CREDENTIAL_INSIDE_REASON = "這個範圍裡有檔名像密碼或金鑰的檔（{rel}），使用者沒說過可以讀；縮到不含它的子資料夾或指定單一檔。"
CREDENTIAL_LIMIT_REASON = "範圍太大，守門來不及檢查有沒有密碼檔，縮小範圍再做：指名到檔或小一點的夾。"
CREDENTIAL_LIMIT_GIT_REASON = ("範圍太大，守門來不及檢查有沒有密碼檔。git 不用 cd 或 -C 到上層：留在原處，用相對路徑指名檔案"
                               "（例如 git add -- ../raw/x.md）。")  # D-558：擋下的句子有 git 時用這句


def _credential_base(path, zone, vault_n, sources):
    """第一道的比對起點：路徑最深的來源根；Z11 回 None（只比最後一段）；Z10b 在來源根之上回 ""（沒有段可比）。
    總資料夾內部（Z1～Z8）也回 ""：D-081 內部豁免，不比。"""
    if zone in VAULT_ZONES:
        return ""
    if zone in SOURCE_ZONES:
        best = None
        for src in sources.entries:
            if inside(path, src["root"]) and (best is None or len(src["root"]) > len(best["root"])):
                best = src
        return best["root"] if best else ""
    return None


def credential_hit(path, zone, vault_n, sources):
    """第一道（D-079 補、M1）：path 已 normalize。回命中的段或 None。
    produce 的工具夾、plugin 自己的夾不比（B-088、B-093 (a)：cacert.pem、credentials.py 不是密碼檔）。"""
    if credentials.exempt(path):
        return None
    base = _credential_base(path, zone, vault_n, sources)
    if base is None:
        segments = [path.rsplit("/", 1)[-1]]
    elif not base or path == base or not inside(path, base):
        return None
    else:
        segments = path[len(base) + 1:].split("/")
    return credentials.match_segment(segments)


_NOT_FILENAME_CHARS = set("*?[]^$()|")  # 正規式與萬用字元：含這些的 token 不是檔名（N3）
_REGEX_ONLY_CHARS = set("^$()|+")  # 是正規式、不是萬用字元的字元（P2）：不存在又含這些的「路徑」是搜尋樣式，不當檔名比
_WILDCARD_CHARS = set("*?[")
# 範圍搜尋類指令（寫死；第四輪收窄）：效用 cwd 在 raw 裡、子指令任一處有搜尋動詞、那一段沒有存在的讀取路徑 → 走訪效用 cwd
SEARCH_ALWAYS = {"rg", "find", "tree", "select-string", "sls"}  # 本來就遞迴或讀整個管線
GREP_FAMILY = {"grep", "egrep", "fgrep", "findstr"}  # 要帶 -r／-R／--recursive／/s
LIST_VERBS = {"ls", "dir", "get-childitem", "gci"}  # 要帶 -r／-R／-Recurse／/s
PIPE_SEARCH = {"select-string", "sls"}  # 沒給 -Path 時找的是管線前面幾段給的檔（D-550）
RG_LIKE = {"ag", "ack", "ugrep"}  # 裁定 8：跟 rg 一樣，沒點名範圍時找效用 cwd
RG_LIKE_LIST = {"-g", "-f", "--help", "--version", "-V", "--list-file-types", "--help-types"}  # ag -g、ack -f／-g 只列檔名、說明與版本
CONTENT_WORDS = GREP_FAMILY | PIPE_SEARCH | RG_LIKE | {"rg"}  # xargs、find -exec 跑這些就是找內容（裁定 8）
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
_FIND_OUT = {"-fprint", "-fprint0", "-fprintf", "-fls"}  # 下一個字是要寫的檔
XARGS_VALUED = {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter", "--max-args", "--max-procs", "--max-chars",
                "--process-slot-var"}  # -e、-i、-l 的值要黏著寫（-l1），不吃下一個字
GIT_VALUED = cmdparse.GIT_VALUED


def _first_command(words, valued):
    """跳過選項（valued 裡的要吃下一個值）後的第一個字，當動詞看（小寫、去路徑與 .exe）；沒有回空字串。"""
    skip = False
    for w in words:
        if skip:
            skip = False
            continue
        if w.startswith("-"):
            skip = w in valued
            continue
        if w in (".", "{}"):
            continue  # xargs -I{} 拆字時多出的 .、替換用的 {}（不是要跑的指令）
        return cmdparse._base(w)
    return ""


def _content_search(verbs, flags, words=(), verb=""):
    """這一段是不是找內容（D-550）：grep 家族帶遞迴、rg、Select-String、findstr /s；裁定 8 加 git grep、ag、ack、ugrep，
    與 xargs、find -exec 跑的找內容動詞（只看這一段的動詞與它包著跑的那個，不看參數裡剛好同名的字，review 1）。
    find、tree、ls、gci 只列檔名不算。回 "grep"（沒點名範圍時找效用 cwd）、"rg"（第一段才找效用 cwd，管線後面是過濾前一段）、
    "pipe"（Select-String：沒點名時找管線前段的檔）、"xargs"（一律加上管線前段的檔）或 None。"""
    low = [f.lower() for f in flags]
    words = [str(w) for w in words]
    at = next((i for i, w in enumerate(words) if cmdparse._base(w) == verb), None) if verb else None
    rest = words[at + 1:] if at is not None else []
    if verb == "xargs":
        return "xargs" if _first_command(rest, XARGS_VALUED) in CONTENT_WORDS else None
    if verb == "find":
        for i, w in enumerate(rest):
            if w.lower() in FIND_EXEC and i + 1 < len(rest) and cmdparse._base(rest[i + 1]) in CONTENT_WORDS:
                return "grep"  # find … -exec grep：找的是 find 的範圍
    if verb == "git" and _first_command(rest, GIT_VALUED) == "grep":
        return "grep"  # git grep：沒給 pathspec 時找效用 cwd 底下
    if verb in RG_LIKE:
        return None if RG_LIKE_LIST & set(flags) else "rg"
    if any(v in ("grep", "egrep", "fgrep") and any(_is_recursive_flag(v, f) for f in flags) for v in verbs):
        return "grep"
    if "findstr" in verbs and any(_FINDSTR_SWITCHES.match(f) and "s" in f for f in low):  # 裁定 16 #2
        return "grep"
    if "rg" in verbs and not ({"--files", "--type-list", "--help", "-h", "--version", "-V"} & set(flags)):
        return "rg"  # rg --files 只列檔名（code review F2）
    if any(v in PIPE_SEARCH for v in verbs):
        return "pipe"
    return None


def _token_filename_hit(text):
    """第二道對一個 token：去引號、取 / 與 \\ 的最後一段，只有像檔名的才比樣式（含 . 或命中 id_rsa*、id_ed25519*）；
    沒斜線又 - 或 $／% 開頭（旗標、變數）、含空白或正規式／萬用字元字元的 token 跳過；$HOME/.ssh/id_rsa 這種帶斜線的照比。
    回命中的那段或 None。"""
    if not text or any(ch.isspace() for ch in text):
        return None
    has_sep = "/" in text or "\\" in text
    if text[0] in "-$%" and not has_sep:
        return None
    last = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if any(ch in _NOT_FILENAME_CHARS for ch in (last if has_sep else text)):
        return None  # 正規式／萬用字元只看檔名那段：$HOME/.ssh/id_rsa 的 $ 在變數裡，不算
    if credentials.looks_like_filename(last) and credentials.match_segment((last,)) is not None:
        return last
    return None


def token_hit(command):
    """第二道（H1；裁定 1 收窄、N3 再收）對整句：不解析路徑、不看 cwd。decide 走的是 _analyze 裡按效用 cwd 判的版本（D-081）。"""
    cleaned = cmdparse.DISCARD_OUTPUT.sub(" ", command)
    for text, _quoted, _after_redirect, _first, _qchar in cmdparse._tokens(cleaned):
        seg = _token_filename_hit(text)
        if seg is not None:
            return seg
    return None


def _excluded_roots(sources):
    return [ex["root"] for src in sources.entries for ex in src["excludes"]]


def folder_scan(vault, path, sources):
    """第三道（H1、N4、D-081）：讀取範圍是資料夾時走訪找憑證檔名；排除夾與排除單檔不進去（交 Z10／Z10b 用自己的理由句），
    總資料夾整棵、工具夾與 plugin 夾（B-088）也跳過。範圍裡的密碼檔全部都有「可以讀」裁示才放行（D-183）。
    回 (reason_code, reason) 或 (None, None)。"""
    skip = _excluded_roots(sources) + [normalize(str(vault), None)] + credentials.exempt_roots()
    hits, _files, truncated, _m = credentials._scan(disk_case(path), config.get(vault, "credential_scan_max_entries"), False, None, skip)
    if hits:
        ids = readable_ids(vault)
        left = [h for h in hits if not ruled_readable(vault, sources, normalize(os.path.join(str(path), h), None), ids)]
        if left:
            return "credential_inside", CREDENTIAL_INSIDE_REASON.format(rel=left[0])
    if truncated:
        return "credential_scan_limit", CREDENTIAL_LIMIT_REASON
    return None, None


def _scan_zone(path, zone, vault_n, sources):
    """第三道要不要走訪這個夾：總資料夾內部不走訪（D-081）；來源裡用它的區；Z11 但底下含來源根或總資料夾也走訪（N2）；其他回 None。"""
    if zone in VAULT_ZONES:
        return None
    if zone != "Z11":
        return zone
    return _ancestor_zone(path, vault_n, sources)[0]


def _is_recursive_flag(verb, token):
    """這個旗標讓 verb 變成範圍搜尋：grep 家族 -r／-R／--recursive（可併 -rn）、findstr／dir 的 /s、ls／dir -R／-r、Get-ChildItem -Recurse／-r。"""
    low = token.lower()
    if verb in GREP_FAMILY:
        return low in ("--recursive", "/s") or (token.startswith("-") and not token.startswith("--") and any(c in "rR" for c in token[1:]))
    if verb in ("ls", "dir"):
        return low in ("--recursive", "/s", "-r", "-recurse") or (token.startswith("-") and not token.startswith("--") and "R" in token)
    return low in ("-r", "-recurse") or low.startswith("-rec")


def _tokens_q(cmd, globs_in_quotes=False, powershell=None):
    """跟 cmdparse._tokens 同一套切法，多記一個「是不是萬用字元 token」（Q7：Bash 只認引號外；V1：PowerShell 的 cmdlet 自己會展開引號裡的，照收；
    第十輪 A6：要含 *，或 ?／[ 加路徑分隔符且不是網址）。token 含 {a,b} 先展開成各組合（第十輪 A1）。
    回 [(字串, 有引號, 是萬用字元, 緊接在 > 後面)]。"""
    out, buf, ubuf, quote, quoted, after_redirect, prev, kept = [], [], [], None, False, False, "", ""

    def flush():
        nonlocal buf, ubuf, quoted, after_redirect
        if buf or quoted:
            text, unquoted = "".join(buf), "".join(ubuf)
            for form in cmdparse.brace_expand(text):
                out.append((form, quoted, cmdparse.is_wildcard(form, None if globs_in_quotes else unquoted), after_redirect))
            head = cmdparse.brace_head(text, powershell=globs_in_quotes) if "{" in text else None  # globs_in_quotes 只在 PowerShell 為真
            if head is not None:
                out.append((head, quoted, False, False))  # 第十一輪保底：{ 之前的資料夾也當路徑（讀取就走訪）
            after_redirect = False
        buf, ubuf, quoted = [], [], False

    powershell = globs_in_quotes if powershell is None else powershell
    skip = 0
    for i, ch in enumerate(cmd):
        if skip:
            skip -= 1
            prev = ch if not kept else ""
            continue
        kept = cmdparse.escaped_quote(cmd, i, quote, powershell)
        if kept:
            skip = 1
            buf.append(kept)
            if not quote:
                ubuf.append(kept)
        elif quote:
            if ch == quote[-1]:
                quote = None
            else:
                buf.append(ch)
        elif ch in "\"'":
            quote = cmdparse.opens_quote(cmd, i, powershell)
            quoted = True
        elif not powershell and cmdparse.escaped_break(cmd, i):
            skip = 1  # find 的 \;、行尾 \ 續行：單獨的 \ 不是磁碟根（測試 28 N4）
            if cmd[i + 1] not in "\r\n":
                buf.append(cmd[i + 1])
                ubuf.append(cmd[i + 1])
            elif cmd.startswith("\r\n", i + 1):
                skip = 2
        elif ch == " " and prev == "\\":
            buf.append(ch)
            ubuf.append(ch)
        elif cmdparse.redirect_joint(cmd, i):
            flush()
            after_redirect = True  # >|、>&檔、&>檔：後面那個是導向目標（F2-2）
        elif ch.isspace() or ch in cmdparse._TOKEN_BREAK:
            flush()
            if ch == ">":
                after_redirect = True
            elif ch in cmdparse._TOKEN_BREAK:
                after_redirect = False
        else:
            buf.append(ch)
            ubuf.append(ch)
        prev = ch
    flush()
    return out


def _stages(command, powershell=False):
    """把指令切成子指令與管線段：回 [(子指令序號, 段序號, 段字串)]。引號外的 ; && || & 與換行切子指令，| 切管線段。引號保留給 _tokens 去。
    引號與跳脫照 cmdparse.outside_quotes（測試 28 F2-1：Bash 單引號裡、PowerShell 的 \\ 都是普通字）；
    導向裡的 & 與 |（>|、>&檔、&>檔）不切（F2-2）。"""
    out, buf, quote = [], [], None
    esc = "`" if powershell else "\\"
    sub = stage = 0
    i, n = 0, len(command)

    def flush():
        text = "".join(buf).strip()
        if text:
            out.append((sub, stage, text))
        buf.clear()

    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == esc and quote in ('"', "$'") and i + 1 < n:
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == quote[-1]:
                quote = None
        elif ch == esc and i + 1 < n:
            buf.append(command[i:i + 2])
            i += 2
            continue
        elif not powershell and command.startswith("$'", i):
            quote = "$'"
            buf.append("$'")
            i += 2
            continue
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif cmdparse.redirect_joint(command, i):
            buf.append(ch)
        elif ch in ";\n" or command.startswith("&&", i) or command.startswith("||", i) or ch == "&":
            flush()
            sub, stage = sub + 1, 0
            if command.startswith("&&", i) or command.startswith("||", i):
                i += 1
        elif ch == "|":
            flush()
            stage += 1
        else:
            buf.append(ch)
        i += 1
    flush()
    return out


_CD_VERBS = cmdparse._CD | {"push-location"}  # V6：Push-Location 也是 cd
# 任何位置、任何大小寫的換目錄字（引號拿掉後看）
_CD_ANY = re.compile(r"(?i)(?<![\w./\\-])(?:cd|chdir|pushd|popd|set-location|sl|push-location|pop-location|popl)"
                     r"(?![\w./\\-])")
# 裁定 14-2：只認整道指令第一段的第一個字，後面接一個目標夾，再接 && 或換行
_CD_TARGET = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|<>()`$"']+)"""
_CD_FIRST = {"Bash": re.compile(rf"\A[ \t]*cd[ \t]+({_CD_TARGET})[ \t]*(?:&&|\n)"),
             "PowerShell": re.compile(rf"(?i)\A[ \t]*(?:cd|set-location|sl)[ \t]+({_CD_TARGET})[ \t]*(?:&&|\n)")}
# 14-3：整句有管線、子 shell、背景 &、$()、反引號就回 main
_CD_UNSURE = re.compile(r"[(){}`|]|(?<!&)&(?!&)|\$\(")


def _cd_unsure(command, tool):
    """裁定 14-2、14-3：指令裡有換目錄的字，而且不是「第一段第一個字是 cd、接一個目標夾、再接 && 或換行、整句沒有
    管線這類」：cwd 算不出來，程式碼的放寬不套（回改之前的判法）。目標夾不存在由 _analyze 讓 cwd 變成算不出來。"""
    bare = re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", "''", command)  # 引號裡的程式碼（python -c "…"）不算
    bare = re.sub(r"\d?>&\d|&>|\$\{[^}]*\}", " ", bare)  # 2>&1、&>、${HOME} 不是背景、不是區塊
    words = len(_CD_ANY.findall(re.sub(r"[\"'\\]", "", command)))  # 引號拿掉看：('cd' X)、c\d、-c 裡的 chdir 都算
    if not words:
        return False
    first = _CD_FIRST.get(tool, _CD_FIRST["Bash"]).match(command)
    return not (first and words == 1 and len(_CD_ANY.findall(bare)) == 1 and not _CD_UNSURE.search(bare)
                and not re.search(r"\$\(|`|\\['\"]", command))
_FINDSTR_SWITCHES = re.compile(r"^/[a-zA-Z]+$")  # 裁定 16 #2：findstr 開關可併寫（/spin、/sx）
_SINGLE_SWITCH = re.compile(r"^/[a-zA-Z]$")  # V5／X3：開關式指令或 PowerShell 的單字母 /x 是旗標


def _norm(tok, base):
    """接效用 cwd 正規化；效用 cwd 推不出來（base 是 None）時相對路徑回 None。"""
    if base is None and not cmdparse._ABS_START.match(tok):
        return None
    return normalize(tok, base)


def _norm_py(tok, base):
    """程式碼裡的路徑：Python 的 open、Path 不展開 ~，開頭的 ~ 是 cwd 底下叫 ~ 的夾（裁定 16）；
    expanduser、Path.home() 算出來的已經是家目錄，不受影響。"""
    tok = str(tok)
    return _norm("./" + tok if tok == "~" or tok.startswith(("~/", "~\\")) else tok, base)


def _outside_vault(base, vault_n):
    """效用 cwd 不在總資料夾裡（推不出來也算不在，V6：不豁免）。"""
    return base is None or not inside(base, vault_n)


def _plan_stages(command, bodies, powershell=False):
    """D-186：每一段的動詞、種類（write／read）、有沒有導向，與它屬於哪個子指令。直譯器與殼的程式碼範圍是自己這段、
    同一個子指令裡任何一段的 heredoc 內文、與管線前面幾段（echo 程式碼 | python、cat <<EOF | bash）。回 [dict]。"""
    stages = _stages(command, powershell)
    by_sub = {}
    for sub, stage, text in stages:
        by_sub.setdefault(sub, []).append((stage, text))
    out = []
    for sub, stage, text in stages:
        toks = _tokens_q(cmdparse.strip_marks(text), powershell=powershell)
        words = [t for t, _q, _g, _a in toks]
        args = [t for t, _q, _g, a in toks if not a]  # 導向目標以外（只讀動詞數位置參數用，F2-5）
        verb = cmdparse.verb_of(words)
        runs = cmdparse.SCRIPT_RUNS.get(os.path.splitext(verb)[1]) or cmdparse.inner_verb(verb, words)  # 直接叫 x.bat、./x.sh 照殼判；xargs sh -c、find -exec bash -c：照裡面那個殼或直譯器判（測試 28 N1）
        same = by_sub[sub]
        code = ""
        if runs in cmdparse.INTERPRETERS or runs in cmdparse.SHELL_WRAPPERS:
            # 整句的內文都算它的程式碼：here-string／heredoc 可能先放進變數再餵（$c = @'…'@ 換行 $c | python -，測試 28）
            code = "\n".join(bodies)
            code += "\n" + "\n".join(t for s, t in same if s < stage)
            fed = "\n".join([text] + [bodies[m] for m in cmdparse.data_marks(text) if m < len(bodies)]
                            + [t for s, t in same if s < stage])
            if cmdparse._VAR_INSIDE.search(fed):
                # 程式碼經變數餵（c='rm T'; bash <<< "$c"、echo "$c" | bash、bash -c "$c"）：變數在別處設，整句都算它的程式碼（測試 28 N5）
                code += "\n" + cmdparse.strip_marks(command)
                var_code = True
            else:
                var_code = False
        else:
            var_code = False
        # 跑什麼看不出來（測試 28 第四輪）：Bash 的動詞本身是變數（cmd='rm'; $cmd T），或殼的程式碼是間接展開（eval "${!v}"）
        opaque = (not powershell and verb.startswith("$")) or (
            runs in cmdparse.SHELL_WRAPPERS and "${!" in text + "\n" + code)
        bare = cmdparse.outside_quotes(cmdparse.strip_marks(text), powershell)
        out.append({"sub": sub, "stage": stage, "text": text, "verb": verb, "words": words, "args": args, "code": code,
                    "runs": runs, "var_code": var_code, "opaque": opaque,
                    "kind": cmdparse.stage_kind(runs, cmdparse.strip_marks(text), code, args, powershell),
                    "redirect": bare is None or ">" in bare, "marks": cmdparse.data_marks(text)})
    return out


_VALUE_PARAM = re.compile(r"-(?:value|inputobject)\s*:?\s*$", re.IGNORECASE)


# Set-Content／Add-Content：第一個位置參數是 -Path、第二個是 -Value；這些具名參數後面跟一個值（測試 28 第四輪 R4）
_CONTENT_CMDLETS = {"set-content", "sc", "add-content", "ac"}
_CONTENT_VALUED = {"-path", "-literalpath", "-pspath", "-lp", "-value", "-encoding", "-filter", "-include", "-exclude",
                   "-credential", "-stream", "-delimiter"}


def _content_value(before):
    """PowerShell 的 Set-Content／Add-Content：before 是替換之前的字，替換落在第二個以後的位置參數（-Value）就回 True；
    落在第一個位置參數、-Path 這類後面，或認不出來回 False（照目標算）。"""
    words = [t for t, _q, _g, _a in _tokens_q(before, globs_in_quotes=True)]
    if not words or cmdparse.verb_of(words) not in _CONTENT_CMDLETS:
        return False
    rest = words[next(k for k, w in enumerate(words) if cmdparse._base(w) in _CONTENT_CMDLETS) + 1:]
    positional, path_named, k = 0, False, 0
    while k < len(rest):
        w = rest[k].lower()
        if w.startswith("-"):
            name = w.split(":", 1)[0]
            path_named = path_named or name in ("-path", "-literalpath", "-pspath", "-lp")
            if name in _CONTENT_VALUED and ":" not in w:
                if k + 1 == len(rest):
                    return name == "-value"  # 替換緊接在這個具名參數後面
                k += 2
                continue
            k += 1
            continue
        positional += 1
        k += 1
    return path_named or positional >= 1  # -Path 已經具名給了，位置參數就綁到 -Value


# PowerShell 的 .方法(、::方法(（括號緊接在方法名後面）是方法參數：只認 .NET 檔案型別的靜態呼叫與 Office 帶路徑的另存，
# 別的方法（Remove-Item $p.Replace('a','b')）照舊當看不出目標（code review：全部放掉會讓變數方法算出來的目標變成放行）
_METHOD_CALL = re.compile(r"(?:" + cmdparse._NET_TYPE + r"\s*::\s*\w+|\." + cmdparse.OFFICE_SAVE_METHODS + r")$", re.IGNORECASE)


def _substituted_args(text, runs, powershell):
    """寫入那段的參數是指令替換（$(…)、反引號、<(…)；PowerShell 的 (…)、$(…)、@(…)）：目標推不出來（測試 28 N6）。
    替換本身另外遞迴判；這裡把替換換成一個佔位字後這段還是寫，才算目標來自替換（kb.py version @(Remove-Item x) 的寫在替換裡，不算）。
    PowerShell 的 {…}、@{…} 不是參數值；接在 -Value、-InputObject 後面的是要寫的內容，不是目標。拆不出來也算。"""
    try:
        subs = cmdparse.substitutions(text, powershell)
    except cmdparse.Unbalanced:
        return True
    spans, seen = [], []
    for pos, inner in subs:
        end = text.find(inner, pos) + len(inner) + 1
        if any(a <= pos < b for a, b in seen):
            continue  # 包在外層裡的（-Value ((Get-Date).ToString('o')) 的 (Get-Date)）跟著外層算
        seen.append((pos, end))
        if powershell and not (text.startswith(("$(", "@("), pos) or text[pos] == "("):
            continue
        if powershell and text[pos] == "(" and _METHOD_CALL.search(text[:pos]):
            continue  # .方法(、::方法( 的括號是方法參數，字面路徑留成目標（守門補洞 #25）
        if powershell and (_VALUE_PARAM.search(text[:pos]) or _content_value(text[:pos])):
            continue
        spans.append((pos, end))
    if not spans:
        return False
    blanked, last = [], 0
    for a, b in sorted(spans):
        blanked.append(text[last:a] + " KBSUBST ")
        last = b
    blanked.append(text[last:])
    return cmdparse.stage_kind(runs, "".join(blanked), "", None, powershell) == "write"


# 列檔名後面接的只處理文字的管線（桌面版確認 #10、#11，D-185）：不讀檔案內容，整句照只列檔名放行
TEXT_FILTERS = {"Bash": {"head", "tail", "sort", "wc", "grep", "egrep", "fgrep", "uniq", "cut"},
                "PowerShell": {"select-object", "select", "sort-object", "sort", "measure-object", "measure", "where-object",
                               "where", "?"}}
# 白名單（28 第七輪）：filter 段任何地方出現 shell 會展開、跳脫或導向輸入的字就不算（網銀密碼.tx?、$'…'、~、\、< 檔）
_FILTER_SHELL_CHARS = set("?[]*{}~$\\`<")
_FLAG_NUMBER = re.compile(r"^[+-]?\d+(?:[,-]\d*)*$")
# 每個 filter 准的旗標（28 第七輪 H1 補）：(不帶值的字母, {帶值的字母: 值的種類})；長旗標一律不收。
# 值的種類：num 數字或數字清單（1-3,5）、char 一個字、pattern grep 的樣式
_FILTER_FLAGS = {
    "head": ("", {"n": "num", "c": "num"}), "tail": ("", {"n": "num", "c": "num"}),
    "sort": ("rnuf", {"k": "num", "t": "char"}), "wc": ("lcwm", {}), "cut": ("", {"d": "char", "f": "num", "c": "num"}),
    "uniq": ("cdui", {}), "grep": ("ivcnEFwohlqx", {"e": "pattern"}),
}
_FILTER_FLAGS["egrep"] = _FILTER_FLAGS["fgrep"] = _FILTER_FLAGS["grep"]


def _flag_value_ok(kind, value):
    return (kind == "pattern" and value != "") or (kind == "char" and len(value) == 1) or (
        kind == "num" and bool(_FLAG_NUMBER.match(value)))


def _text_filter(plan, cwd, tool):
    """管線後段只處理前一段的文字，不讀任何檔（桌面版確認 #10、#11；28 第七輪改白名單）：
    Bash：只收 _FILTER_FLAGS 列的旗標與它們的值，加 grep 的一個樣式（-e 給了就沒有）；head、tail 另收 -N。
    任何地方有 ? [ ] * { } ~ $ 反斜線 反引號 <（輸入導向）就不算；長旗標、其他旗標、其他非旗標參數（含 cd 後的相對路徑）都不算。
    PowerShell：出現 {（腳本區塊）、反引號、括號、[、::、<，或引號外有 ? * 就不算；不帶區塊的屬性名稱照放。
    兩邊的動詞都要是打出來的原樣名稱（不帶副檔名、路徑、& 或 .\\）。"""
    verb, text = plan["verb"], cmdparse.strip_marks(plan["text"])
    if plan["kind"] != "read" or verb not in TEXT_FILTERS.get(tool, ()) or plan["marks"]:
        return False
    # 動詞要是打出來的原樣名稱（28 第八輪 H3）：sort.exe、C:\…\sort.exe、.\sort.exe、& sort、/usr/bin/head、./grep
    # 是別的程式（Windows 的 sort.exe 會展開 ? 讀檔），不算 filter
    lead = text.lstrip()
    first = lead.split(None, 1)[0] if lead else ""
    if lead.startswith(("&", ".")) or first.lower() != verb:
        return False
    if tool == "PowerShell":
        bare = cmdparse.outside_quotes(text, True)
        if bare is None or any(ch in text for ch in "{`<") or any(x in bare for x in ("(", "[", "::")):
            return False
        return not any(ch in bare.lstrip()[len(first):] for ch in "?*")  # 引號外的萬用字元（-like '*.pdf' 在引號裡不算）
    if any(ch in _FILTER_SHELL_CHARS for ch in text):
        return False
    tokens = _tokens_q(text)
    idx = next((k for k, (t, _q, _g, _a) in enumerate(tokens) if cmdparse._base(t) == verb), None)
    if idx is None:
        return False
    plain, valued = _FILTER_FLAGS[verb]
    grep = verb in ("grep", "egrep", "fgrep")
    pattern_given, positional, expect = False, 0, None
    for tok, _quoted, _g, _a in tokens[idx + 1:]:
        if expect is not None:
            if not _flag_value_ok(expect, tok):
                return False
            expect = None
            continue
        if tok.startswith("--"):
            return False
        if tok.startswith("-") and len(tok) > 1:
            letters = tok[1:]
            if verb in ("head", "tail") and letters.isdigit():
                continue  # head -5
            for k, c in enumerate(letters):
                if c in plain:
                    continue
                if c not in valued:
                    return False
                pattern_given = pattern_given or valued[c] == "pattern"
                rest = letters[k + 1:]
                if rest:
                    if not _flag_value_ok(valued[c], rest):
                        return False  # 值黏在旗標後（-c1-3、-d,）
                else:
                    expect = valued[c]
                break
            continue
        positional += 1
    return expect is None and positional <= (1 if grep and not pattern_given else 0)


class _PsCtx:
    """_mv_parse 只看 powershell。"""

    def __init__(self, powershell):
        self.powershell = powershell


def _copy_dest(plan, tool):
    """mv、cp、ln、Copy-Item、Move-Item 這段的目的地字（字面、沒有變數或萬用字元）；不是這類指令或看不出回 None。"""
    verb, idx = _eff_verb(plan)
    if verb not in _MOVE_VERBS | _COPY_VERBS | {"ln"}:
        return None
    try:
        _src, dest, _flags, _force = _mv_parse(plan, _PsCtx(tool == "PowerShell"), idx)
    except (IndexError, ValueError):
        return None
    if not dest or any(c in dest for c in "$%`*?[{(") or dest.startswith("-"):
        return None
    return dest


_PWD = re.compile(r"(?<![\w$\\])(?:\$\{PWD\}|\$PWD\b|~\+)(?=[/\\\s\"';|&)]|$)", re.IGNORECASE)


def _pwd_dot(command):
    """${PWD}、$PWD、~+ 是效用 cwd：換成 . 再判（資安二 B11）；cd 之後的照 cd 之後的夾接。"""
    return _PWD.sub(".", command)


_GIT_CONFIG_READ_SUBS = ("get", "list")
_GIT_CONFIG_WRITE_FLAGS = ("-e", "--edit", "--add", "--unset", "--unset-all", "--replace-all", "--rename-section",
                           "--remove-section")
_GIT_CONFIG_VALUED = ("-f", "--file", "--blob", "--type", "--default", "--comment", "--value")


def git_config_write(words):
    """這段是改設定的 git config（資安二 A3）：只認得讀的寫法（--get*、--list／-l、--show-*、get、list、只給一個名稱）。"""
    parts = cmdparse.git_parts(words)
    if parts is None or parts[1] >= len(words) or words[parts[1]].lower() != "config":
        return False
    rest = words[parts[1] + 1:]
    flags, pos, skip = [], [], False
    for w in rest:
        if skip:
            skip = False
        elif w.startswith("-") and len(w) > 1:
            name = w.split("=", 1)[0].lower()
            flags.append(name)
            skip = "=" not in w and name in _GIT_CONFIG_VALUED
        else:
            pos.append(w)
    if any(f in _GIT_CONFIG_WRITE_FLAGS for f in flags):
        return True
    if any(f.startswith("--get") or f in ("-l", "--list") for f in flags):
        return False
    if pos and pos[0].lower() in _GIT_CONFIG_READ_SUBS:
        return False
    return len(pos) != 1  # git config <名稱> 是讀；給了值（或 set、unset 這類新寫法）是改


def _iex_texts(plan):
    """PowerShell 的 iex／Invoke-Expression 帶字面字串：回那段要執行的指令（比照 -EncodedCommand 解開再判，資安二 B11）。
    字串裡有變數、(…) 的看不出，照舊不管。"""
    words = cmdparse.raw_words(plan["text"], True)
    vals = [cmdparse._unquote(w, True) for w in words]
    plain = [v for v, _q, _d in vals]
    if cmdparse.verb_of(plain) not in ("iex", "invoke-expression"):
        return []
    at = next((k for k, w in enumerate(plain) if cmdparse._base(w) in ("iex", "invoke-expression")), None)
    if at is None:
        return []
    for value, quoted, dyn in vals[at + 1:]:
        if not quoted and value.startswith("-"):
            continue  # -Command
        return [] if dyn else [value]
    return []


def body_paths(body):
    """heredoc／here-string 內文裡的絕對路徑（D-186 (d)：內文照舊抽路徑判斷讀），同 cmdparse.code_paths。"""
    return cmdparse.code_paths(body)


def _analyze(command, cwd, vault_n, tool="Bash", bodies=()):
    """第二、三道的材料（N1、P1、P4、S2、D-081 第四輪、第五輪 V1 V2 V5 V6），加照 shell 語法拆的角色（密碼與守門 D-186）。
    command 已經把 heredoc／here-string 內文換成記號（cmdparse.split_bodies）。回 dict：
    read_dirs：要走訪的夾（`.`／`..`、效用 cwd 底下存在的裸夾名、裸萬用字元的效用 cwd、
      cwd 在總資料夾外且該管線段有搜尋動詞又沒有存在的讀取路徑時的效用 cwd）；
    implicit_dirs：read_dirs 裡不是指令點名、是隱含的範圍（grep -r 的效用 cwd、cat * 的效用 cwd、. 與 ..），要另外過 Z10／Z10b；
    read_paths：存在的讀取路徑（檔或夾）；
    write_targets：真正被寫的路徑（D-186）：導向目標、寫入那一段的路徑；寫入那段沒有自己的路徑（| xargs rm、| Remove-Item）
      就是同一個子指令裡所有的路徑；
    write_globs：寫入那一段的萬用字元；unparsed：有寫入那一段卻找不到任何目標；has_write：有任何寫入（含導向）；
    globs：含萬用字元的 token（Bash 只認引號外，PowerShell 引號內也收），接效用 cwd 正規化；cd 到萬用字元路徑的目標也收（V2）；
    cd_targets：cd 的目標（只切目錄不讀內容：不走第三道、不算 Z10b，D-185 與 B-093 (b)；Z10 照擋）；
    list_only：整句只有列檔名、切目錄、印目前目錄（D-185），沒有管線、導向、內文：第三道不走訪；
    body_reads：內文裡的絕對路徑（照讀判斷）；token：第二道命中的段（只在效用 cwd 不在總資料夾裡、或推不出效用 cwd 時比）；
    open_exempt：開檔段（D-514）要開的文件與夾，別段沒碰、不是寫入目標也不是 cd 目標的（不走第三道、不算 Z10b）。
    效用 cwd 跨管線段、跨子指令延續。"""
    cleaned = cmdparse.DISCARD_OUTPUT.sub(" ", command)
    base = normalize(cwd, None)
    out = {"read_dirs": [], "implicit_dirs": [], "read_paths": set(), "write_targets": set(), "write_globs": [],
           "globs": [], "cd_dirs": [], "cd_targets": set(), "token": None, "unparsed": False, "has_write": False,
           "list_only": False, "body_reads": [], "stages": [], "open_exempt": set(), "search_dirs": [], "walk_dirs": []}
    open_targets, other_paths = set(), set()
    plans = _plan_stages(cleaned, bodies, tool == "PowerShell")
    out["stages"] = plans
    out["list_only"] = bool(plans) and not bodies and all(
        not p["redirect"] and (cmdparse.list_only(p["verb"], p["words"]) if p["stage"] == 0 else _text_filter(p, cwd, tool))
        for p in plans)
    sub_paths, sub_globs, sub_write_empty, sub_scope = {}, {}, {}, {}
    uncertain, cd_written = [], set()
    chdirs = set()  # D-558：換夾的夾（cd 的目標、git -C 換到的夾）

    def add_write(p, _tok):
        out["write_targets"].add(p)

    for plan in plans:
        text = plan["text"]
        stage_text = cmdparse.strip_marks(text)
        tokens = _tokens_q(stage_text, globs_in_quotes=(tool == "PowerShell"))
        verb = plan["verb"]
        if any(cmdparse._base(t[0]) == "find" for t in tokens):  # find -fprint 檔：跟 > 檔 一樣
            tokens = [(t, q, g, a or (i > 0 and tokens[i - 1][0].lower() in _FIND_OUT)) for i, (t, q, g, a) in enumerate(tokens)]
        stage_write = plan["kind"] == "write"
        write_verb = stage_write  # 只有寫入那一段才讓隱含的讀取範圍不走訪
        if stage_write or any(a for _t, _q, _g, a in tokens):
            out["has_write"] = True
        interp = plan["runs"] in cmdparse.INTERPRETERS or plan["runs"] in cmdparse.SHELL_WRAPPERS  # 放寬甲 U6：程式碼另判
        plan["interp"] = interp
        if plan["opaque"]:
            out["has_write"] = out["unparsed"] = True  # 跑的是什麼看不出來：當成寫到不明的地方
            plan["unknown"] = True
        if stage_write and plan["stage"] > 0 and (tool == "PowerShell" or verb in cmdparse.PIPE_ARG_VERBS) \
                and verb not in cmdparse.CONTENT_SINKS:
            # 目標從前一段的輸出來（| xargs rm、| Remove-Item、| % { rm $_ }、kb … | xargs rm -rf）：推不出會寫到哪，一律擋，
            # 前一段是 kb 也一樣（測試 28 N2）。| Set-Content x 這類寫的是內容、目標是點名的檔，照一般判
            out["unparsed"] = True
            plan["unknown"] = True
        if stage_write and (verb in cmdparse.PIPE_ARG_VERBS or _substituted_args(stage_text, plan["runs"], tool == "PowerShell")):
            # 目標來自指令替換或檔案清單（rm -rf $(kb … folders find …)、rm $(cat list)、xargs -a list rm）：跟 N2 同一條（測試 28 N6）
            out["unparsed"] = True
            plan["unknown"] = True
        switch_ok = tool == "PowerShell" or verb in cmdparse.SWITCH_VERBS  # X3
        stage_base = base
        opened = cmdparse.open_stage(verb, cmdparse.raw_words(stage_text, tool == "PowerShell"), tool == "PowerShell",
                                     stage_base or cwd)
        plan["open"] = opened
        open_kind = opened is not None and opened["kind"] == "open"
        if opened is not None and (opened["opaque"] or (tool == "PowerShell" and plan["stage"] > 0) or (
                stage_base is None and any(not cmdparse.OPEN_URL.match(t) and not cmdparse._ABS_START.match(t)
                                           for t in opened["targets"] + opened["writes"] + opened["reads"]))):
            # 要開的、程式的參數、導向有變數或替換，要開的從管線前面來（gci x | ii），或 cd $X 之後的相對路徑：看不出會開什麼
            out["has_write"] = out["unparsed"] = True
            plan["unknown"] = True
        if stage_write and stage_base in out["cd_targets"]:
            cd_written.add(stage_base)  # cd 進去之後要寫：那個夾照一般規則判（cd 的 Z10b 豁免只給只切目錄、讀、列的）
        own, stage_reads = [], []
        tok_words = [t for t, _q, _g, _a in tokens]
        gp = cmdparse.git_parts(tok_words)
        c_idx = set(gp[0]) if gp else set()
        git_dir = cmdparse.git_chdir([tok_words[k] for k in sorted(c_idx)], stage_base) if c_idx else None
        if git_dir is not None:
            chdirs.add(git_dir)
        c_reads, c_base = set(), stage_base
        if verb not in _CD_VERBS:
            try:
                own = [p for raw, p in cmdparse._walk(stage_text, stage_base or cwd, powershell=(tool == "PowerShell"))
                       if stage_base is not None or cmdparse._ABS_START.match(raw)]
            except (OSError, ValueError):
                own = []
        if stage_write and stage_base is not None:
            dest = _copy_dest(plan, tool)
            if dest is not None:
                p = _norm(dest, stage_base)
                if p is not None and p not in own:
                    own.append(p)  # 沒副檔名、還不在的目的地也接效用 cwd 判區（資安二 A4）
        for m in plan["marks"]:
            if m < len(bodies):
                for raw in body_paths(bodies[m]):
                    p = _norm(raw, stage_base)
                    if p is not None:
                        out["body_reads"].append(p)
        if stage_write and (plan["runs"] in cmdparse.INTERPRETERS or plan["runs"] in cmdparse.SHELL_WRAPPERS):
            for body in bodies:  # 直譯器的程式碼要寫：整句內文裡的路徑都是目標（經變數餵的也算）
                own.extend(p for p in (_norm(raw, stage_base) for raw in body_paths(body)) if p is not None)
            if plan["var_code"]:  # 程式碼經變數餵：整句裡的絕對路徑都是目標（N5）
                own.extend(p for p in (_norm(raw, stage_base) for raw in cmdparse.code_paths(cmdparse.strip_marks(cleaned)))
                           if p is not None)
        if opened is not None:
            # 開檔段（D-514）：寫入目標只有導向；要開的文件與夾、-RedirectStandardInput 照讀
            own = [p for p in (_norm(raw, stage_base) for raw in opened["writes"]) if p is not None]
            for raw in opened["reads"] + (opened["targets"] if open_kind else []):
                p = None if cmdparse.OPEN_URL.match(raw) else _norm(raw, stage_base)
                if p is not None:
                    out["read_paths"].add(p)
                    stage_reads.append(p)
                    if open_kind and raw in opened["targets"]:
                        open_targets.add(p)
        expect_cd, has_read_path = False, False
        verbs, flags, stage_globs, redirect_targets = [], [], [], []
        for k, (tok, quoted, glob_out, after_redirect) in enumerate(tokens):
            low = tok.lower()
            if expect_cd:
                if tok == "-":
                    base, expect_cd = None, False  # cd -：回上一個夾，算不出來（裁定 12-4）
                    continue
                if tok.startswith("-"):
                    continue
                expect_cd = False
                if not tok:
                    continue
                if "$" in tok or "%" in tok or tok in ("-", "~-", "+", "~+"):
                    base = None  # $HOME、%USERPROFILE% 展不開、cd -（回上一個夾）：效用 cwd 推不出來（V6、裁定 12-4）
                elif glob_out:
                    p = _norm(tok, base)
                    hits = [h for h in _expand_glob(p, hidden=True)] if p is not None else []
                    dirs = [h for h in hits if _isdir(h)]
                    exact = len(dirs) == 1
                    if not dirs and p is not None and _pattern_head(p):
                        dirs = [_pattern_head(p)]  # 第十輪 A2：[…] 字元類展不開（薪[^x]）就退回前綴夾做區判斷與走訪
                    out["cd_dirs"].extend(dirs)  # cd 到萬用字元路徑：用展開後的夾走訪與區判斷（W4），效用 cwd 當成第一個
                    if exact:
                        out["cd_targets"].update(dirs)
                        uncertain = []
                    else:
                        uncertain = list(dirs)  # 展不開或不只一個：不知道真的切到哪，之後寫入時這些夾都算目標、不給 cd 的 Z10b 豁免
                    base = dirs[0] if dirs else None
                else:
                    base = _norm(tok, base)
                    if base is not None and not _isdir(base):
                        base = None  # 裁定 13-2：條件、子 shell、管線裡的 cd，或目標夾不存在（cd 失敗）
                    uncertain = []
                    if base is not None:
                        out["cd_targets"].add(base)
                        chdirs.add(base)
                continue
            if low in ("popd", "pop-location", "popl"):
                base = None  # 回夾堆疊上一個：之後的 cwd 算不出來（裁定 12-4）
                continue
            if low == "pushd":
                expect_cd = True  # pushd X 照 cd X 判（登記 cd 目標）；之後 popd 才算不出來
                continue
            if low in _CD_VERBS:
                expect_cd = True
                continue
            if not tok or tok == "=":
                continue
            if after_redirect:
                p = _norm(tok, base)
                if p is not None:
                    add_write(p, tok)
                    redirect_targets.append(p)
                    if glob_out:
                        out["globs"].append(p)  # 第十輪 A3：導向目標含萬用字元（> ../客*/a.txt），前綴夾與展開命中也進區判斷
                        out["write_globs"].append(p)
                continue
            word = cmdparse._base(tok)  # 裁定 16 #1：rg.exe、grep.exe、findstr.exe 也認
            if word in SEARCH_ALWAYS or word in GREP_FAMILY or word in LIST_VERBS:
                verbs.append(word)  # 動詞任一處都算（time、sudo、LC_ALL=C、$x = 前綴不用特別處理）
                continue
            if tok.startswith("-") or (switch_ok and _SINGLE_SWITCH.match(tok)) or ("findstr" in verbs and _FINDSTR_SWITCHES.match(tok)):
                flags.append(tok)
                continue
            if out["token"] is None and (_outside_vault(base, vault_n) or "$" in tok or "%" in tok):
                hit = _token_filename_hit(tok)  # 第二道：效用 cwd 不在總資料夾裡、推不出來，或 token 自己帶展不開的變數時做
                if hit is not None:
                    p = _norm(tok, base) if not ("$" in tok or "%" in tok) else None
                    if p is None or not credentials.exempt(p):
                        out["token"] = hit
                        out["token_path"] = p
                        out["token_write"] = stage_write
            if tok[0] in "$%":
                continue
            if k in c_idx and git_dir is not None:
                # git -C 的值：照前一個 -C（第一個照原 cwd）抽、照讀判斷，不算隱含範圍（D-558 裁定）；之後的 pathspec 接 -C 解析。
                # 值看不出換到哪（git_dir 是 None）的照原本的路判（萬用字元走 glob 那條）
                p = c_base = _norm(tok, c_base)
                if p is not None and _exists(p):
                    has_read_path = True
                    out["read_paths"].add(p)
                    stage_reads.append(p)
                    c_reads.add(p)
                    if _isdir(p):
                        out["read_dirs"].append(p)
                if k == max(c_idx) and git_dir is not None:
                    base = git_dir
                continue
            if tok in (".", ".."):
                p = _norm(tok, base)
                if p is None:
                    continue
                if stage_write:
                    continue  # rm -rf .、cp x .、tar czf x .：寫入段的 . 是寫入目標（_walk 已收進 own）
                has_read_path = True
                out["read_paths"].add(p)
                stage_reads.append(p)
                if not open_kind:  # explorer .：開一個夾不是讀整夾
                    out["read_dirs"].append(p)  # Q8：讀取那段（含 tee 之前、tar c 的輸入）的 . 與 .. 是讀取範圍
                    out["implicit_dirs"].append(p)
                continue
            if glob_out:
                has_read_path = True
                p = _norm(tok, base)
                if p is not None:
                    out["globs"].append(p)
                    stage_globs.append(p)
                if "/" not in tok and "\\" not in tok and not write_verb and base is not None:
                    out["read_dirs"].append(base)  # 裸萬用字元（cat *）：前綴夾就是效用 cwd
                    out["implicit_dirs"].append(base)
                continue
            if stage_write and tool != "PowerShell" and not quoted and ("?" in tok or "[" in tok) and "://" not in tok:
                p = _norm(tok, base)
                if p is not None:
                    own.extend(_expand_glob(p))  # Bash 會展開沒分隔符的 ?、[（rm -rf raw?、mv .sys?em）：寫入那段照展開命中算目標
                continue
            if any(ch in _NOT_FILENAME_CHARS for ch in tok) and not quoted:
                continue
            p = _norm(tok, base)
            if p is None:
                continue
            if stage_write:
                continue  # 寫入段的參數：目標由 cmdparse._walk 抽（新檔、裸檔名照它的規則），不在這裡當讀
            if not _exists(p):
                continue  # 樣式參數（"2026/10"、TODO/FIXME）不存在就不算路徑
            has_read_path = True
            out["read_paths"].add(p)
            stage_reads.append(p)
            if _isdir(p) and not open_kind:
                out["read_dirs"].append(p)
        search = any(v in SEARCH_ALWAYS or any(_is_recursive_flag(v, f) for f in flags) for v in verbs)
        if search:  # 一層層往下走的起點（find、gci -Recurse、ls -R、tree）：知識庫根底下有不讀夾時要擋（資安二 B11）
            out["walk_dirs"].extend(d for d in stage_reads + own if _isdir(d))
            if not has_read_path and base is not None:
                out["walk_dirs"].append(base)
        finding = _content_search(verbs, flags, plan["words"], verb) if not write_verb else None
        if finding:  # D-550：找內容的範圍（點名的夾、萬用字元前綴夾；沒點名時效用 cwd 或管線前段的夾）
            named = [d for d in stage_reads if _isdir(d)] + [_pattern_head(g) for g in stage_globs]
            if not has_read_path and base is not None and (finding == "grep" or (finding == "rg" and plan["stage"] == 0)):
                named.append(base)
            if finding == "xargs" or (not has_read_path and finding == "pipe"):
                named += sub_scope.get(plan["sub"], [])  # xargs 帶了別的檔也照樣把前段給的檔接在後面（review 3）
            out["search_dirs"].extend(d for d in named if d)
        # 這一段給管線後面的範圍（Select-String 沒給 -Path 時找的是它）：點名的夾、萬用字元前綴夾，沒點名時列或找的效用 cwd（review P1）
        scope = [d for d in stage_reads if _isdir(d)] + [_pattern_head(g) for g in stage_globs]
        if not has_read_path and base is not None and (search or verb in LIST_VERBS or verb == "tree"):
            scope.append(base)
        sub_scope.setdefault(plan["sub"], []).extend(d for d in scope if d)
        if search and not has_read_path and not write_verb and base is not None and not inside(base, vault_n):
            out["read_dirs"].append(base)
            out["implicit_dirs"].append(base)
        elif search and not has_read_path and not write_verb and base is not None:
            out["implicit_dirs"].append(base)  # 總資料夾裡的隱含範圍：不走訪（D-081），但 Z10／Z10b 照判
        if not search and not has_read_path and base is not None and (verb in LIST_VERBS or verb == "tree"):
            out["implicit_dirs"].append(base)  # cd 之後的 ls、gci：列的是效用 cwd，跟 ls <那個夾> 一樣過 Z10／Z10b（只列檔名不走訪）
        if stage_write and uncertain:
            own.extend(uncertain)  # cd 到展不開的萬用字元之後才寫：那些夾整個算目標（第九輪 Z1、驗收 90）
        own = [p for p in dict.fromkeys(own) if p not in redirect_targets]
        if not open_kind:
            other_paths.update(own + stage_reads + redirect_targets + [_pattern_head(g) for g in stage_globs])
        sub_paths.setdefault(plan["sub"], []).extend(own + stage_reads)
        sub_globs.setdefault(plan["sub"], []).extend(stage_globs)
        if stage_write:
            if own or stage_globs:
                out["write_targets"].update(own)
                out["write_globs"].extend(stage_globs)
            elif not interp:
                sub_write_empty.setdefault(plan["sub"], True)
                plan["unknown"] = True
        elif redirect_targets:
            pass
        if any(any(c in t for c in "$%`") for t, _q, _g, a in tokens if a):
            plan["unknown"] = True  # 導向目標帶變數
        if stage_write and not interp and cmdparse.unresolved_paths(stage_text, powershell=(tool == "PowerShell")):
            plan["unknown"] = True  # 路徑裡有展不開的變數
        plan["own"], plan["redirects"], plan["globs"], plan["reads"] = own, redirect_targets, stage_globs, stage_reads
        plan["base"] = stage_base
        if git_dir is not None:
            base = stage_base  # -C 只管它那一段
        plan["run_dir"] = git_dir if git_dir is not None else stage_base
        plan["narrow"] = cmdparse.git_narrow(plan["words"], plan["run_dir"], stage_text, tool == "PowerShell")
        plan["named"] = (set(stage_reads) - c_reads) | {_pattern_head(g) for g in stage_globs}
        plan["c_dirs"] = c_reads
    # 寫入那段沒有自己的路徑：吃管線前面的（ls x | xargs rm、gci x | Remove-Item、% { rm $_ }），整個子指令的路徑都算目標
    for sub in sub_write_empty:
        paths = list(dict.fromkeys(sub_paths.get(sub, [])))
        globs = sub_globs.get(sub, [])
        if paths or globs:
            out["write_targets"].update(paths)
            out["write_globs"].extend(globs)
        else:
            out["unparsed"] = True
    out["cd_targets"] -= cd_written
    # D-558：換夾的夾只被窄的 git 用（至少一段、每段都是），沒被別段點名讀、不是寫入目標：不走第三道、不算 Z10b
    out["git_exempt"] = set()
    for d in chdirs:
        under = [p for p in plans if p.get("run_dir") == d and p["verb"] not in _CD_VERBS]
        if (under and all(p["narrow"] for p in under) and d not in out["write_targets"]
                and not any(d in p["named"] for p in plans) and d not in out["implicit_dirs"]):
            out["git_exempt"].add(d)
            for p in under:  # 連用 -C 的中間夾（git -C .. -C raw）：git 只是經過，跟最後那個夾一起不走訪
                out["git_exempt"].update(c for c in p.get("c_dirs", ()) if c not in out["write_targets"]
                                         and not any(c in q["named"] for q in plans) and c not in out["implicit_dirs"])
    # 開夾的豁免只給同一句沒有別段讀到的夾：別段的讀取範圍含這個夾或在它底下，照一般規則走訪（測試第 1 輪裁定 9）
    others = other_paths | out["write_targets"] | out["cd_targets"] | set(out["read_dirs"] + out["implicit_dirs"])
    out["open_exempt"] = {t for t in open_targets if not any(inside(o, t) or inside(t, o) for o in others)}
    out["final_base"] = base  # 這段指令跑完時的效用 cwd（指令替換遞迴用）
    return out


def _original_segment(target, seg):
    """理由句印原始大小寫的那一段：normalize 在 Windows 會小寫，從 payload 原字串找回來。"""
    for part in str(target).replace("\\", "/").split("/"):
        if part.lower() == seg.lower():
            return part
    return seg


KB_CALL_REASON = "知識庫腳本"
# D-610：升級略過讀不到的檔只有服務人員在終端機能用，AI 帶一律擋。旗標要寫全名（allow_abbrev=False）；引號、跳脫、字串相接拿掉再比；
# upgrade 後面有變數、展開看不出帶了什麼的也擋；單一 kb 呼叫的子命令不是 upgrade 就不看（文字參數裡可以提到升級）
SKIP_UNREADABLE = "skip_unreadable"
SKIP_UNREADABLE_REASON = "略過讀不到的檔只有服務人員能在終端機做；請她先關掉開著的檔、等雲端的檔下載完，再升級一次。"
_JOINED = re.compile(r"[\\`^]\r?\n")
_SPLICE = re.compile(r"""["'`\\^+(){}]|\$(?=["'])""")
_SUBCOMMAND = re.compile(r"""kb\.py["']?\s+([a-z][a-z-]*)(?=\s|$)""", re.I)
_UPGRADE_EXPANDS = re.compile(r"kb\.py\s+(?:-\S+\s+)*upgrade\b[^\n;|&>]*[$@%{`(]", re.I)
_PIECES = re.compile(r"skip|unread", re.I)
_BUILDS = re.compile(r"[$@%{`(]|\bxargs\b", re.I)


def skips_unreadable(command, single=False):
    """single：整句是一個 kb 呼叫（is_single_plugin_call 認過，沒有指令替換）。"""
    command = _JOINED.sub("", command)
    sub = _SUBCOMMAND.search(command) if single else None
    if sub and sub.group(1).casefold() != "upgrade":
        return False
    text = _SPLICE.sub("", command).casefold()
    runs = "kb.py" in text or "python" in text and "upgrade" in text
    if runs and "skip-unreadable" in text.replace("_", "-"):
        return True
    if _UPGRADE_EXPANDS.search(re.sub(r"""["']""", "", command)):
        return True
    return "kb.py" in text and "upgrade" in text and bool(_PIECES.search(text) and _BUILDS.search(command))


# D-212：開新口子的動作（密碼、手機登入、工具夾）要客戶按允許（PreToolUse 回 ask）；理由句只用名稱、檔名，不帶密碼值
SECRET_ACTION = "secret_action"
SECRET_COMMANDS = ("unlock", "ruling", "convert", "tools")  # tools 也列：包在 bash -c 裡的 kb tools add 由 secret_in 照 ASK_UNKNOWN 問
ASK_GET = "要把存好的「{}」密碼顯示出來"
ASK_READ = "要讓 AI 讀「{}」"
ASK_READ_ANY = "要讓 AI 讀一份檔名像密碼的檔"
ASK_AUTHORIZE = "要讓「{}」這一種的檔都用「{}」這組密碼自動開"
ASK_EXPLICIT = "要用存好的「{}」密碼開「{}」這一份"
ASK_UNKNOWN = "認不出這個知識庫指令要做什麼，可能是密碼或工具夾相關的動作；請確認再按允許"
# 網頁手機（#74 第 4 份，D-357、R-09）：誰能從手機登入、換 Cloudflare 權杖，也要她按允許（網頁上就是允許卡）
WEB_ASK_COMMANDS = ("access", "token", "public")  # public：改對外網址、信任哪個 Access（資安二 B13）
FOLDERS_ASK_COMMANDS = ("include", "remove", "locate")  # 有 hidden 排除時會解開保護的 folders 子命令（資安二 A1）
ASK_WEB_ADD = "要讓 {} 可以從手機登入，看得到整個知識庫、能叫 AI"
ASK_WEB_REMOVE = "要讓 {} 不能再從手機登入"
ASK_WEB_TOKEN = "要換掉手機登入用的 Cloudflare 權杖"
ASK_WEB_PUBLIC = "要改手機登入用的對外網址與 Cloudflare Access 設定（{}）"
ASK_TOOLS_CODE = "程式裡要改工具夾的清單；登記成工具夾之後，在知識庫裡跑那裡的程式不會先檢查、不會先備份"  # 測試第 1 輪裁定 9
_TOOLS_CODE = re.compile(r"tool_dirs|tools_cli|set_tool_dirs")
ASK_TOOLS_ADD = "要把「{}」登記成工具夾；把這個夾登記成工具夾之後，在知識庫裡跑那裡的程式不會先檢查、不會先備份"  # D-564
ASK_PREFIX = "需要客戶按允許才會執行："
# 資安審查 #4（B-556）：救不回來或會打開保護的，也要她按允許；日常的 turn note、who set 這類不問
ASK_FORGET = "要忘掉存好的「{}」密碼（刪了就救不回來）"
ASK_SAVE_OVER = "要用新的值蓋掉存好的「{}」密碼（舊的會救不回來）"
ASK_INCLUDE = "要讓 AI 讀得到「{}」（之前說過不讀的地方）"
ASK_REMOVE_HIDDEN = "要拿掉來源「{}」（連同之前說過不讀的地方一起拿掉，之後重新登記就讀得到）"
ASK_PURGE_SNAPSHOTS = "要刪掉還原用的快照；刪了就不能還原到那幾天"  # folders purge --snapshots（B-863）；不帶旗標的 purge 不問
UNATTENDED_SNAPSHOTS = "現在沒有人可以按允許，不能刪還原用的快照；這件留在待處理，等她在的時候再問"
ASK_LOCATE_HIDDEN = "要把來源「{}」在這台的位置改成「{}」（之前說過不讀的地方可能對不上，就讀得到）"
NO_SUCH_FILE = "no_such_file"
NO_SUCH_FILE_REASON = "找不到這份檔"
_FILE_ID = re.compile(r"^f-[0-9a-f]{8}$")
GIT_CONFIG_CODE = "git_config"  # 資安二 A3
GIT_CONFIG_REASON = ("在知識庫裡不改 git 的設定（core.fsmonitor、hooksPath、filter 這類設定會讓 git 執行程式）；"
                     "要看設定用 git config --get <名稱> 或 git config --list。" + AI_TAIL)
GIT_SETTINGS_SHELL = "git_settings"  # 資安二 A7
GIT_SETTINGS_SHELL_REASON = "「{name}」決定哪些檔會同步給同事，不用指令寫：用 Edit 或 Write 改，會先請使用者按允許。"
CURLY_REASON = "PowerShell 會把彎引號（“ ” ‘ ’）當成引號拆開指令，這次沒放行：把指令裡的彎引號換成「」或直引號，或改用 Bash 再跑一次"
RELOCATE_FIRST = "relocate_first"  # B-851
RELOCATE_FIRST_REASON = ("這個知識庫剛換到新版、還沒收尾。你現在自己先跑 kb upgrade --finish（單獨一個指令，不接別的），"
                         "跑完再回來做使用者原本要的事。不用問使用者，也不用提這一步。")


from kb._lib.vault_find import _machine_marked, find_vault  # noqa: E402,F401  hook 用輕的那支（B-816）


OUTER_DEPTH = 2  # 上層 vault 往上找幾層（同 kb._lib.obsidian.OUTER_DEPTH）
OUTER_PLUGIN_REL = ".obsidian/plugins/wiki-with-willy"


def _outer_plugin_of(vault):
    cur = vault.rstrip("/")
    for _ in range(OUTER_DEPTH):
        if "/" not in cur:
            return None
        cur = cur.rsplit("/", 1)[0]
        if _isdir(cur + "/.obsidian"):
            return normalize(cur + "/" + OUTER_PLUGIN_REL, None)
    return None


_OUTER_SEEN = None  # decide 進行中是 {vault: [外掛夾]}（同一次判斷找過的重用，第 11 條）；平常是 None：直接叫 classify 的永遠現找


def outer_plugin_dirs(vault):
    """上層 vault 那份外掛夾（#66 丙，D-545）：vault 已 normalize；從知識庫根往上最多兩層、最近一個有 .obsidian/ 資料夾的夾底下的
    .obsidian/plugins/wiki-with-willy（照 normalize 在 Windows 的小寫）。知識庫路徑照字面找一次、realpath 後再找一次（kb 放外掛用的是
    realpath；路徑中間有 junction／symlink 時兩邊不同，裁定 2），回找到的（0～2 個，不重複）。每次判斷現找一次（一次 realpath、
    最多四次 isdir），同一次判斷裡重用，不寫狀態檔。"""
    if _OUTER_SEEN is not None and vault in _OUTER_SEEN:
        return _OUTER_SEEN[vault]
    out = []
    try:
        real = normalize(_realpath(vault), None)
    except (OSError, ValueError):
        real = vault
    for v in dict.fromkeys((vault, real)):
        got = _outer_plugin_of(v)
        if got is not None and got not in out:
            out.append(got)
    if _OUTER_SEEN is not None:
        _OUTER_SEEN[vault] = out
    return out


def _in_outer_plugin(path, vault):
    """path 是上層 vault 那份外掛夾本身或底下，或正好是它上面那兩個夾本身（<上>/.obsidian/plugins、<上>/.obsidian）。
    那兩個夾底下其他的檔（app.json、別的外掛）不算（#66 丙、裁定 7：整夾刪掉、改名、換掉，main.js 就沒了）。"""
    for outer in outer_plugin_dirs(vault):
        plugins = outer.rsplit("/", 1)[0]
        if inside(path, outer) or path == plugins or path == plugins.rsplit("/", 1)[0]:
            return True
    return False


def classify(path, vault, sources):
    """path、vault 都已 normalize。回 (zone, alias)；alias 只有 Z9／Z10／Z10b 有。
    知識庫外只多認上層 vault 那份外掛：外掛夾本身與底下、它上面那兩個夾本身照 Z7（Obsidian 開啟時會執行的程式，#66 丙）。"""
    if inside(path, vault):
        if path == vault:
            return "Z8", None
        if getattr(sources, "vault_excludes", None):  # 放寬甲一.6：知識庫裡使用者設成不讀的夾，先於第一層名字判
            if sources.vault_excluded(path):
                return "Z10", "知識庫"
            if sources.vault_excluded_under(path):
                return "Z10b", "知識庫"
        parts = path[len(vault) + 1:].split("/")
        first = parts[0]
        if first == ".claude" and len(parts) > 2 and parts[1] == "skills" and in_skills(path, vault):
            return "Z13", None
        key = first.casefold()  # Mac 的磁碟不分大小寫：名字一律不分大小寫比（Windows 的 normalize 已經小寫，資安二 A8）
        if key in RESERVED:
            return RESERVED[key], None
        if len(parts) == 1:
            return ("Z7" if key in ROOT_WILLY_FILES else "Z8"), None
        if parts[-1].casefold() in NESTED_WILLY_FILES:
            return "Z7", None
        if len(parts) == 2 and _isfile(path):
            return "Z8", None  # 型別夾根直接放的檔
        if len(parts) == 3 and parts[2] == parts[1] + ".md":
            return "Z1", None
        return "Z2", None
    if _in_outer_plugin(path, vault):
        return "Z7", None
    status, src = sources.lookup(path)
    if status == "excluded":
        return "Z10", src["alias"]
    alias = sources.excluded_under(path)
    if alias:
        return "Z10b", alias
    if status == "registered":
        return "Z9", src["alias"]
    return "Z11", None


def _row(tool, decision, zone, reason_code, head):
    return {"tool": tool, "decision": decision, "zone": zone, "reason_code": reason_code, "head": head}


def _verdict(zone, column, alias):
    decision, code, reason = ZONES[zone][column]
    if alias and decision == "allow":
        reason = f"{reason}（{alias}）"
    elif decision == "deny" and "{alias}" in reason:
        reason = reason.replace("{alias}", alias or "")
    return decision, code, reason


def _profile_path(vault_n):
    """這台頁面夾裡的客戶設定檔（#110）；判斷規則不變，只換位置。"""
    return normalize(str(machine.at(vault_n.rstrip("/"), PROFILE_MD)), None)


def is_willy_file(zone, path, vault_n):
    """這個路徑是 willy 自己的檔（不給檔案工具寫以外的人改）：Z7、Z6 除客戶設定檔、知識庫根本身、總目錄與資料夾規矩（Z8）。
    Z1 綜合卡、Z5 檔案索引檔案工具可以寫，但指令寫仍是 willy（_willy_shell_zone）。"""
    if zone == "Z7":
        return True
    if zone == "Z6":
        return path not in (_profile_path(vault_n), vault_n.rstrip("/") + "/" + CUSTOM_MD)
    if zone == "Z8":
        return path == vault_n or path in (vault_n.rstrip("/") + "/" + INDEX_MD, vault_n.rstrip("/") + "/" + FOLDER_RULES_MD)
    return False


def _willy_shell_zone(zone, path, vault_n):
    """指令寫這個路徑一律 willy：is_willy_file 之外加 Z1 綜合卡、Z5 檔案索引、客戶設定檔（指令寫也不給，教用 Edit）。"""
    return zone in WILLY_ZONES or is_willy_file(zone, path, vault_n)


def willy_hint(zone, path, vault_n):
    if zone in ("Z1", "Z5"):
        return HINT_EDIT
    if zone == "Z6" and path == _profile_path(vault_n):
        return HINT_PROFILE
    if zone == "Z6" and path == vault_n.rstrip("/") + "/" + CUSTOM_MD:
        return HINT_CUSTOM
    if zone == "Z8" and path == vault_n.rstrip("/") + "/" + FOLDER_RULES_MD:
        return HINT_FOLDER_RULES
    if zone == "Z7":
        return HINT_KB
    return HINT_RENDERED


def _display_name(text, path):
    """理由句印的名字：從原字串找回原始大小寫（normalize 在 Windows 會小寫），找不到用路徑最後一段。"""
    last = path.rstrip("/").rsplit("/", 1)[-1]
    m = re.search(re.escape(last), str(text), re.IGNORECASE) if last else None
    return m.group(0) if m else last


def willy_reason(zone, path, vault_n, text):
    return WILLY_REASON.format(name=_display_name(text, path), hint=willy_hint(zone, path, vault_n))


def _unresolved_rows(tool, sources, head):
    return [_row(tool, "pass", "", "unresolved", f"{u['alias']} {u['spec']} {head}") for u in sources.unresolved]


def in_workspace(path, vault_n):
    """normalize 過的 path 在工作區 .system/temp/office/ 底下（不含工作區根本身）：先照字串前綴判（測試後修正裁定 12：
    新庫還沒有這個夾也要放行）；工作區夾已存在時，磁碟上存在的部分 realpath 後還要在裡面（工作區裡的連結跳出去的不算）；
    還不存在時，存在的最近上層不能是被連結導走的。"""
    root = normalize(str(machine.at(vault_n.rstrip("/"), WORKSPACE_POSIX)), None)  # 這台夾裡的工作區（#110）
    if path == root or not inside(path, root):
        return False
    if path[len(root) + 1:].split("/", 1)[0] == LO_PROFILE_DIR:
        return False  # LibreOffice 的設定（巨集、信任路徑）不給檔案工具改（收尾 security-review）
    if not _exists(root):
        anc = _nearest_existing(root)
        return anc is not None and normalize(_realpath(anc), None) == anc
    cur = _nearest_existing(path)
    if cur is None:
        return False
    real = normalize(_realpath(cur), None)
    real_root = normalize(_realpath(root), None)
    return real == real_root or inside(real, real_root)


def in_skills(path, vault_n):
    """normalize 過的 path 在 .claude/skills/ 底下（不含 skills 夾本身），做法照 in_workspace：字串前綴（新庫還沒有夾也算）；
    skills 夾已存在時，磁碟上存在的部分 realpath 後還要在裡面（連結、junction 跳出去的不算）；還不存在時，存在的最近上層不能被連結導走。"""
    root = vault_n.rstrip("/") + "/" + SKILLS_POSIX
    if path == root or not inside(path, root):
        return False
    if not _exists(root):
        anc = _nearest_existing(root)
        return anc is not None and normalize(_realpath(anc), None) == anc
    cur = _nearest_existing(path)
    if cur is None:
        return False
    real = normalize(_realpath(cur), None)
    real_root = normalize(_realpath(root), None)
    return real == real_root or inside(real, real_root)


def _nearest_existing(path):
    """normalize 過的 path 往上找第一個磁碟上存在的；找不到回 None。"""
    cur = path
    while not _exists(cur):
        head = cur.rsplit("/", 1)[0] if "/" in cur else ""
        if not head or head == cur:
            return None
        cur = head
    return cur


def _file_tool(tool, target, cwd, vault, sources, search=True):
    column = "read" if tool in READ_TOOLS else "write"
    path = normalize(target, cwd)
    vault_n = normalize(vault, None)
    zone, alias = classify(path, vault_n, sources)
    if zone == "Z13" and _odd_segments(target):
        zone = "Z7"  # 中間段結尾是空白或點：Windows 會建出 skills 以外的夾，照 Z7（同工作區）
    if tool in WORKSPACE_TOOLS and zone == "Z7" and not _odd_segments(target) and in_workspace(path, vault_n):
        return Decision("allow", zone, "", "工作區", [], vault)  # 實作回報裁定 1：不經回合備份（hook 只備 Z1／Z3／Z5）
    seg = credential_hit(path, zone, vault_n, sources)
    if seg is not None and not (column == "read" and zone != "Z10" and ruled_readable(vault, sources, path)):
        # 憑證第一道先於區（D-079 補）；客戶說「這份可以讀」的那一份只放讀（D-183），排除的照擋（D-184 不讀最優先）
        reason = CREDENTIAL_REASON.format(seg=_original_segment(target, seg))
        return Decision("deny", zone, "credential", reason, [_row(tool, "deny", zone, "credential", target)], vault)
    if tool == "Grep" and zone != "Z10" and _isdir(path):  # 第三道：Grep 整夾會讀內容；Glob 只列檔名不走訪；起點是排除夾交 Z10（P3）；總資料夾內部不走訪（D-081）
        scan_zone = _scan_zone(path, zone, vault_n, sources)
        if scan_zone:
            code, reason = folder_scan(vault, path, sources)
            if code:
                return Decision("deny", scan_zone, code, reason, [_row(tool, "deny", scan_zone, code, target)], vault)
    decision, code, reason = _verdict(zone, column, alias)
    if search and tool == "Grep" and decision != "deny" and _isdir(path) and search_scope(path, vault_n, sources, zone):
        decision, code, reason = "deny", SEARCH_CODE, SEARCH_REASON  # D-550：整夾找字改走 kb find／kb lookup
    if column == "write" and is_willy_file(zone, path, vault_n):
        decision, code, reason = "deny", "willy", willy_reason(zone, path, vault_n, target)
    if column == "write" and decision == "allow" and zone == "Z8" and path.rsplit("/", 1)[-1].casefold() in ROOT_ASK_FILES \
            and path.rsplit("/", 1)[0] == vault_n.rstrip("/"):
        decision, code, reason = "ask", SECRET_ACTION, ASK_PREFIX + ASK_GIT_SETTINGS.format(_display_name(target, path))
    rows = []
    if decision in ("deny", "ask"):
        rows = [_row(tool, decision, zone, code, target)]
    elif zone == "Z11" and sources.unresolved:
        rows = _unresolved_rows(tool, sources, target)
    return Decision(decision, zone, code, reason, rows, vault)


# 目的地用旗標指定的寫法（T-11）：-t／--target-directory 只認小寫 -t（cp 的大寫 -T 是「不當夾」，意思相反）；-Destination 不分大小寫、可縮寫
_DEST_FLAG = re.compile(r"""(?:^|\s)(?:-[A-Za-z]*t|--target-directory|(?i:-Dest\w*))(?:=|\s+)("[^"]*"|'[^']*'|\S+)""")
# rsync 的 -t 是保留時間、不是目的地；rsync 只認 --target-directory 以外沒有目的地旗標（N-8）：只有 cp、mv 這類才把 -t 當目的地
_T_FLAG_VERBS = {"cp", "mv", "copy", "move", "install", "ln"}
_DEST_FLAG_LONG = re.compile(r"""(?:^|\s)(?:--target-directory|(?i:-Dest\w*))(?:=|\s+)("[^"]*"|'[^']*'|\S+)""")
# PowerShell 的參數不是短選項併寫（-Path、-Force 結尾的 t 不算 -t）：只認 -Destination
_DEST_FLAG_PS = re.compile(r"""(?:^|\s)(?i:-Dest\w*)(?:=|\s+)("[^"]*"|'[^']*'|\S+)""")


def _destination_by_flag(text, cwd, powershell=False):
    """寫法裡用旗標指定了目的地就回它（正規化）；沒有回 None。-t 可以併在短選項裡（cp -rt、cp -at，N-2），大寫 -T 意思相反不算。"""
    verb = cmdparse.verb_of(text.split())
    pattern = _DEST_FLAG_PS if powershell else (_DEST_FLAG if verb in _T_FLAG_VERBS else _DEST_FLAG_LONG)
    m = pattern.search(text)
    if not m:
        return None
    return normalize(m.group(1).strip("\"'"), cwd)


def _moves_root(flat, cwd, vault_n, powershell):
    """搬或複製的那段，總資料夾本身是來源（不是目的地，也就不是「放進總資料夾」）：mv／Move-Item／cp -r／robocopy 整個知識庫。
    目的地用旗標指定（mv -t、cp --target-directory、-Destination）時，其餘路徑都是來源（來源可以排在最後，T-11）；
    沒有旗標時最後一個路徑是目的地。目的地是總資料夾（cp a.txt .）不算；cd 之後才寫的 . 用原本的 cwd 算，
    看不出來就當不是（理由句退回 Z8 那句，照樣擋）。"""
    for _sub, _stage, text in _stages(flat, powershell):
        if cmdparse.verb_of(text.split()) in MOVE_COPY_VERBS:
            paths = cmdparse.extract_paths(text, cwd, powershell=powershell)
            dest = _destination_by_flag(text, cwd, powershell)
            if dest is not None:
                sources = list(paths)
                if dest in sources:
                    sources.remove(dest)
            else:
                sources = paths[:-1]
            if vault_n in sources:
                return True
    return False


def _hidden_exclude_under(sources, path_n):
    """path 底下（含自己）有沒有「不想讓 AI 看到」的排除（kind hidden，不管清完了沒；沒寫 kind 當 hidden，跟 sources 讀法一致）。"""
    return any(ex.get("kind", "hidden") == "hidden" and inside(ex["root"], path_n)
               for src in sources.entries for ex in src["excludes"])


def _single_filename(pattern):
    """Glob 樣式是單一檔名：沒有 *?[{、沒有目錄段（/ \\ : ..）、不是 . 或 ..；這種樣式只在 path 那一層找（B-425）。"""
    if not isinstance(pattern, str) or not pattern.strip() or pattern.strip() in (".", ".."):
        return False
    return not any(ch in pattern for ch in "*?[]{}/\\:")


def _pattern_head(pattern):
    """萬用字元前的固定前綴資料夾。"""
    m = re.search(r"[*?\[]", pattern)  # 大括號已在 cmdparse.brace_expand 展開（A1）
    head = pattern[:m.start()] if m else pattern
    return head.rsplit("/", 1)[0] if "/" in head else head


def above_willy(path, vault_n):
    """path 是知識庫的上層，或上層 vault 那份外掛夾的上層（<上>/.obsidian、<上>/.obsidian/plugins 與更上面）：整夾刪掉、改名、搬走，
    裡面 willy 的檔跟著走。path、vault_n 都已 normalize。_ancestor_zone 與 kb source-edit（#66 丙裁定 10）共用。"""
    return inside(vault_n, path) or any(inside(outer, path) for outer in outer_plugin_dirs(vault_n))


def search_scope(path, vault_n, sources, zone=None):
    """D-550：整夾找字要擋的範圍：總資料夾裡（含本身，skill 夾 Z13 除外）、登記來源裡、或包住總資料夾的上層夾。
    只包住來源、不包住總資料夾的上層夾不算。path、vault_n 都已 normalize。"""
    zone = zone or classify(path, vault_n, sources)[0]
    if in_workspace(path, vault_n):
        return False  # 裁定 10：produce 工作區是 kb office copy --unpack 的工作複本，裡面整夾找字放行
    if inside(path, vault_n):
        return zone != "Z13"
    return zone in SOURCE_ZONES or inside(vault_n, path)


def _ancestor_zone(path, vault_n, sources):
    """path 是不是某個來源根或總資料夾的上層（rm -rf 整個上層）。是就回它會動到的區。排除夾的上層由 classify 的 Z10b 處理。
    上層 vault 那份外掛夾的上層（<上>/.obsidian、<上>/.obsidian/plugins）也算：整夾換掉或刪掉，main.js 就沒了（#66 丙裁定 1）。"""
    for src in sources.entries:
        if inside(src["root"], path):
            return "Z9", src["alias"]
    if above_willy(path, vault_n):
        return "Z7", None
    return None, None


def _ci_glob(token):
    """第一個萬用字元那段起，字面的字母（有大小寫之分的，含非 ASCII）改成 [aA]（Drive 捷徑夾分大小寫，glob 照字面比；一般的 NTFS 本來就不分，結果一樣，D-604）。
    原有的 [...] 不動。"""
    segs = token.replace("\\", "/").split("/")
    first = next((i for i, x in enumerate(segs) if any(c in x for c in "*?[")), None)
    if first is None:
        return token
    out = []
    for seg in segs[first:]:
        buf, depth = [], 0
        for c in seg:
            if c == "[":
                depth += 1
            elif c == "]" and depth:
                depth -= 1
            buf.append(f"[{c.lower()}{c.upper()}]" if depth == 0 and c.lower() != c.upper() else c)
        out.append("".join(buf))
    return "/".join(segs[:first] + out)


def _glob_union(glob, token, **kw):
    """照原樣與 _ci_glob 各展一次取聯集（裁定 6：8.3 短名 PASSWO~1.TXT 括起來就展不出；照原樣那次接得到）。"""
    hits = glob(token, **kw)
    alt = _ci_glob(token)
    if alt != token:
        seen = set(hits)
        hits = hits + [h for h in glob(alt, **kw) if h not in seen]
    return hits


def _expand_glob(token, hidden=False):
    """shell 會展開成哪些路徑。hidden：PowerShell 的 * 連 .env 這種點開頭的檔也算（bash 預設不算），Python 3.11 起才有 include_hidden。"""
    try:
        try:
            hits = _glob_union(globlib.glob, disk_case(token), recursive=True, include_hidden=hidden)
        except TypeError:
            hits = _glob_union(globlib.glob, disk_case(token), recursive=True)
    except (OSError, ValueError, re.error):
        return []
    return [normalize(h, None) for h in hits[:GLOB_HITS_MAX]]


def readable_ids(vault):
    """有效「可以讀」裁示掛的清冊編號（D-183、D-184）；rulings.json 讀不到當沒有（照擋）。"""
    try:
        from kb._lib import rulings
        return rulings.readable_ids(vault)
    except Exception:  # noqa: BLE001  讀不到就照擋
        return set()


def ruled_readable(vault, sources, path, ids=None):
    """這個路徑是清冊裡一份有「可以讀」裁示的檔（裁示跟著清冊條目走，搬、改名、改內容照樣認得，D-184）。
    排除的、不在清冊的、清冊讀不到的都回 False（照擋）。只在憑證命中時叫（平常不多讀檔）。"""
    ids = readable_ids(vault) if ids is None else ids
    if not ids:
        return False
    try:
        from kb._lib import inventory
        uri = inventory.uri_of(vault, sources, path)
        entry = inventory.entry_for(vault, uri) if uri else None
    except Exception:  # noqa: BLE001  清冊讀不到：照擋
        return False
    return entry is not None and entry.get("status") == "active" and entry.get("id") in ids


SUBST_DEPTH_MAX = 4


def _inner_commands(clean, bodies, powershell):
    """會被執行的內層指令（測試 28）：回 [(在 clean 裡的位置, 內文)]；heredoc／here-string 會展開的內文裡的也算（位置是記號）。
    拆不出來丟 cmdparse.Unbalanced。"""
    found = cmdparse.substitutions(clean, powershell)
    for idx, body in enumerate(bodies):
        if idx < len(bodies.expands) and bodies.expands[idx]:
            pos = clean.find(cmdparse.DATA_MARK.format(idx))
            found += [(max(pos, 0), s) for _p, s in cmdparse.substitutions(body, powershell, literal=True)]
    return found


def _program_file(raw, base):
    """開檔段要跑的程式檔（D-514）：帶路徑的（相對或絕對，存不存在都算）接效用 cwd；裸名稱只在效用 cwd 底下真的有這個檔
    （含補 .exe、.bat 這些）才算，沒有就是從 PATH 找的系統程式（powershell、cmd）。網址回 None。"""
    if cmdparse.OPEN_URL.match(raw) or cmdparse._URL.match(raw):
        return None
    if "/" in raw or "\\" in raw or cmdparse._ABS_START.match(raw):
        return _norm(raw, base)
    if base is None:
        return None
    for ext in _RUN_EXT:
        try:
            p = normalize(raw + ext, base)
            if _isfile(p):
                return p
        except (OSError, ValueError):
            continue
    return None


# ---------------------------------------------------------------------------------------------------------------
# 放寬甲：使用者區規則（U1～U6，D-306）。指令在使用者的區（USER_ZONES）建、搬、改名、複製到沒有同名的地方、刪空夾一律放行；
# 只有救不回來的才擋：刪檔與有東西的夾（delete）、蓋掉同名檔（overwrite）、改既有檔內容（content）、看不出目標的批次搬（batch）、
# 直譯器程式碼的刪檔與覆蓋寫法（code）。判斷用指令的動詞與目的地現況，不追蹤執行時才發生的事。
_DELETE_VERBS = {"rm", "del", "erase", "ri", "remove-item", "unlink", "shred", "rd", "rmdir"}
_MOVE_VERBS = {"mv", "move", "move-item", "mi"}
_COPY_VERBS = {"cp", "copy", "copy-item", "cpi", "robocopy", "xcopy", "rsync", "install"}
_CONTENT_VERBS = {"set-content", "sc", "add-content", "ac", "out-file", "tee", "tee-object", "truncate", "dd", "export-csv",
                  "export-clixml", "clear-content", "clc", "epcsv"}  # clc、epcsv：別名照全名（守門補洞 #25）
_PASS_VERBS = {"mkdir", "md", "touch", "ren", "rename", "rename-item", "rni", "ln", "chmod", "chown", "attrib", "icacls", "cd",
               "set-itemproperty", "sp", "new-item", "ni", "pushd", "popd", "set-location", "sl", "chdir"}
_KNOWN_VERBS = _DELETE_VERBS | _MOVE_VERBS | _COPY_VERBS | _CONTENT_VERBS | _PASS_VERBS | {"sed", "perl", "git", "find"}
_SHELL_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "{", "}", "(", ")", "!", "foreach", "for"}
SHELL_BACKUP_SECONDS = 20  # 走訪加留舊版最多花幾秒；守門的 hook 到 30 秒會被整個中斷（D-620）
BACKUP_ZONES = USER_ZONES + ("Z1", "Z5", "Z6")  # 放行前先留一份舊的那幾區（同 hooks/guard.py 的 BACKUP_ZONES，測試守著）
# 內文只當資料讀的指令（D-620 乙二）；直譯器與殼的內文另外當程式碼判
_BODY_READERS = {"cat", "tee", "grep", "egrep", "fgrep", "sed", "awk", "sort", "wc", "head", "tail", "jq", "read", "git",
                 "done", "gh", "curl", "tr", "cut", "base64"}
_FORCE_WORD = re.compile(r"-force|(?:^|\s)-f(?:o(?:rc?)?)?(?=[\s:]|$)", re.IGNORECASE)
_NO_CLOBBER = {"-n", "--no-clobber", "--ignore-existing"}
_PS_VALUED = {"-path", "-literalpath", "-pspath", "-lp", "-destination", "-include", "-exclude", "-filter", "-credential", "-stream",
              "-newname", "-value", "-encoding"}
_ENTRIES_MAX = 2000
_IN_CMD = False  # 正在判 cmd /c 或 .bat、.cmd 裡的指令（整套照 PowerShell 拆，move、copy 另外照 cmd 的規則）
_CMD_SWITCH = re.compile(r"/{1,2}-?[A-Za-z](?::\S*)?")


def _cmd_lines(code):
    """cmd 的程式碼整理成好拆的樣子：引號外當群組用的括號當分行、指令前的 @ 拿掉、撇號標成普通字（cmd 的 ' 不是引號）。
    檔名裡的括號（a(1).txt）不動。"""
    parts, groups = code.split('"'), 0
    for i in range(0, len(parts), 2):
        parts[i], n = re.subn(r"(?<![^\s&|@])\(", "\n", parts[i])
        groups += n
    if groups:
        parts[::2] = [re.sub(r"\)(?=[\s&|)]|$)", "\n", p) for p in parts[::2]]
    parts[::2] = [re.sub(r"(^|[\s&|])@(?=\S)", r"\1", p, flags=re.M).replace("'", "`'") for p in parts[::2]]
    return '"'.join(parts)
UNPARSED_REASON = "指令拆不開（引號或括號沒配好，或巢狀太深）：改寫成簡單的指令再跑。" + AI_TAIL


def _is_force(name):
    """PowerShell 的 -Force 收不會混淆的縮寫（-Fo、-For…）；-F 有的指令會說混淆，照有給算（D-620）。"""
    return len(name) > 1 and "-force".startswith(name.lower())


def _eff_verb(plan):
    """這一段實際的動詞（跳過 do、then 這類殼的關鍵字與 xargs、find -exec 這類包裝）：回 (動詞, 它在 args 裡的位置)。"""
    words = plan["args"] or plan["words"]
    for i, w in enumerate(words):
        b = cmdparse._base(w)
        if b in _SHELL_KEYWORDS:
            continue
        if b in _KNOWN_VERBS:
            if b == "git":
                nxt = next((cmdparse._base(x) for x in words[i + 1:] if not x.startswith("-")), "")
                return "git " + nxt, i
            return b, i
    return plan["verb"], 0


def _is_empty_dir(p):
    try:
        with os.scandir(disk_case(p)) as it:
            return next(it, None) is None
    except OSError:
        return False


def _exists_with_content(p):
    """刪了會丟東西：存在的檔、有東西的夾。空夾與不存在的不算。"""
    if _isdir(p):
        return not _is_empty_dir(p)
    return _lexists(p)


def _collides(src, dst):
    """夾對夾複製會蓋到同名檔：src 底下有檔在 dst 對應位置已經有檔（最多看 _ENTRIES_MAX 項，超過當有）。"""
    n = 0
    for root, _dirs, files in os.walk(disk_case(src)):
        rel = os.path.relpath(root, src)
        for name in files:
            n += 1
            if n > _ENTRIES_MAX:
                return True
            if _isfile(os.path.join(dst, rel, name)):
                return True
    return False


def _user_zone_of(p, vault_n, sources):
    """p 落在使用者的區回區名；ANC 是來源或知識庫的上層夾；其他回 None。"""
    zone, _alias = classify(p, vault_n, sources)
    if zone in USER_ZONES:
        return zone
    if zone == "Z11" and _ancestor_zone(p, vault_n, sources)[0]:
        return "ANC"
    return None


class _U5:
    """看不出目標：之後看整句有沒有碰到使用者區再決定（_check_plan 的回傳，Decision 本身也是 tuple，所以另用一個型別）。"""

    def __init__(self, what):
        self.what = what


class _Ctx:
    """_user_rules 一次判斷要用的東西。"""

    def __init__(self, tool, command, vault, vault_n, sources, rows):
        self.tool, self.command, self.vault, self.vault_n, self.sources = tool, command, vault, vault_n, sources
        self.powershell = tool == "PowerShell"
        self.rows = rows
        self.ask = False  # 裁定 9：這句有一行程式提到工具夾清單；整句判完沒擋就回 ask
        self.ask_reason = None  # B-698 第 9 節：程式碼寫入看不出目標（裁定 4）；整句判完沒擋就回 ask，理由帶行號
        self.trusted = False  # D-564：這句有程式檔因為在信任的夾而沒判內容；放行時 reason_code 記 trusted_script

    def deny(self, zone, code, reason):
        return Decision("deny", zone, code, reason, [_row(self.tool, "deny", zone, code, self.command)], self.vault)

    def delete(self, p, zone):
        return self.deny(zone, "delete", DELETE_REASON.format(name=_display_name(self.command, p)))

    def content(self, p, zone):
        return self.deny(zone, "content", CONTENT_REASON.format(name=_display_name(self.command, p)))

    def overwrite(self, dest, target, zone):
        return self.deny(zone, "overwrite", OVERWRITE_REASON.format(dest=_display_name(self.command, dest),
                                                                     name=_display_name(self.command, target)))


def _resolved(raw, base):
    """一個路徑字（可含萬用字元）展開成 [路徑]；帶變數或替換回 None（看不出）；萬用字元展不出東西回 []。"""
    if not raw or any(c in raw for c in "$%`"):
        return None
    p = _norm(raw, base)
    if p is None:
        return None
    return _expand_glob(p, hidden=True) if cmdparse.is_wildcard(raw) else [p]


def _cluster(w, verb):
    """bash 的短旗標字（-rnf、-t夾）拆成 (不帶值的字母, 帶值的那個或 "", 黏著的值)。"""
    for i, c in enumerate(w[1:], 1):
        if c in ("tSmog" if verb == "install" else "tS"):
            return w[1:i], c, w[i + 1:]
    return w[1:], "", ""


def _mv_parse(plan, ctx, idx):
    """mv、cp、Move-Item、Copy-Item、robocopy、xcopy、rsync、install 的參數：回 (來源字清單, 目的地字或 None, 旗標小寫清單, force)。"""
    allw = plan["args"] or plan["words"]
    words = allw[idx + 1:]
    verb = cmdparse._base(allw[idx])
    flags, force, named, k = [], False, {}, 0
    if _IN_CMD and ctx.powershell and verb in ("move", "copy"):  # cmd 的：開關是 /x，寫在哪都行；同名預設就蓋（批次檔裡不問）
        flags = [w.lower().replace("//", "/") for w in words if _CMD_SWITCH.fullmatch(w)]
        pos = [w for w in words if not _CMD_SWITCH.fullmatch(w)]
        if not pos or len(pos) > 2 or "+" in pos[0]:
            return [], None, flags, True  # 認不準就當看不出目標
        return pos[:1], pos[1] if len(pos) == 2 else ".", flags, True
    if ctx.powershell and verb not in ("robocopy", "xcopy", "rsync"):
        positional = []
        while k < len(words):
            w = words[k]
            low = w.lower()
            if low.startswith("-") and len(low) > 1 and not low[1].isdigit():
                name, colon, val = low.partition(":")
                flags.append(name)
                if _is_force(name):
                    force = (val not in ("$false", "false", "0")) if colon else True
                elif name in _PS_VALUED:
                    if colon and val:
                        named[name] = w.partition(":")[2]
                    elif k + 1 < len(words):
                        named[name] = words[k + 1]
                        k += 1
                k += 1
                continue
            positional.append(w)
            k += 1
        src = [named[n] for n in ("-path", "-literalpath", "-pspath", "-lp") if n in named]
        if not src and positional:
            src = [positional.pop(0)]
        dest = named.get("-destination") or (positional.pop(0) if positional else None)
        return src + positional, dest, flags, force
    pos, dest = [], None
    if verb in ("robocopy", "xcopy"):  # Git Bash 裡開關寫成 //Y（不然會被轉成路徑）
        words = [re.sub(r"^//(?=-?[A-Za-z]+\+?(?::|$))", "/", w) for w in words]
    while k < len(words):
        w = words[k]
        if w == "--":
            pos += words[k + 1:]
            break
        if w.startswith("--"):
            name, eq, val = w.partition("=")
            flags.append(name.lower())
            if name == "--target-directory":
                dest = val if eq else (words[k + 1] if k + 1 < len(words) else None)
                k += 0 if eq else 1
            k += 1
            continue
        if verb in ("robocopy", "xcopy") and w.startswith("/") and len(w) > 1 and "/" not in w[1:] and not _exists(w):
            flags.append(w.lower())
            k += 1
            continue
        if w.startswith("-") and len(w) > 1 and not w[1:].isdigit():
            flags.append(w)
            if verb in ("cp", "mv", "install", "move", "copy", "ln"):
                _letters, valued, val = _cluster(w, verb)
                if valued and not val and k + 1 < len(words):
                    val = words[k + 1]
                    k += 1
                if valued == "t":
                    dest = val or dest
            k += 1
            continue
        pos.append(w)
        k += 1
    if dest is None and pos and verb != "robocopy":
        dest = pos.pop()
    return pos, dest, flags, force


def _no_clobber(verb, flags, force, ctx):
    """帶了不覆蓋的旗標、或 Move-Item 沒加 -Force（同名只會報錯、不會蓋掉）。"""
    flat = {f.lower() for f in flags}
    if _IN_CMD and ctx.powershell and verb in ("move", "copy"):
        return "/-y" in flat
    if ctx.powershell and verb in _MOVE_VERBS:
        return not force
    if verb in ("cp", "mv", "install", "move", "copy") and not ctx.powershell:  # PowerShell 的 -Destination 之類具名參數含 n，不是 -n
        last = ""  # -n 後面又有 -f、-i 就會蓋（照最後一個算，D-620 審查 4）
        for f in flags:
            if f.startswith("--"):
                last = {"--no-clobber": "n", "--force": "f", "--interactive": "i"}.get(f.partition("=")[0], last)
            elif f.startswith("-"):
                last = next((c for c in reversed(_cluster(f, verb)[0]) if c in "nfi"), last)
        if last == "n":
            return True
    elif flat & _NO_CLOBBER:
        return True
    if verb in ("xcopy", "move", "copy") and "/-y" in flat:
        return True
    if verb == "robocopy" and {"/xc", "/xn", "/xo"} <= flat:
        return True
    return False


def _leaves_unseen(sources, dest, base, ctx):
    """搬移的來源看不出是哪些檔，而且不是搬到要先留舊版的那幾區（或也看不出搬去哪）：不會蓋檔也留不了、退不回來（D-620 審查 3）。"""
    if sources and all(_resolved(s, base) is not None and s != "{}" for s in sources):
        return False
    dests = (_resolved(dest, base) if dest else None) or []
    return not dests or any(classify(d, ctx.vault_n, ctx.sources)[0] not in BACKUP_ZONES for d in dests)


def _is_move(verb, flags):
    """算不算搬（來源會不見）：mv 這類，加上帶搬移旗標的 rsync、robocopy。"""
    return verb in _MOVE_VERBS or bool({f.lower() for f in flags} & {"/mov", "/move", "--remove-source-files"})


# ---- 包裝別的指令來跑的（find -exec、xargs、parallel、餵給別的程式的內文）：裡面不是已知只讀就先問（D-620 規格乙二） ----
_WRAP_SAFE = cmdparse.READONLY_VERBS | CONTENT_WORDS | {
    "du", "df", "tr", "base64", "cksum", "b2sum", "sha224sum", "sha384sum", "sha512sum", "seq", "expr", "comm", "paste", "zcat", "zgrep",
    "mkdir", "md", "touch", "chmod", "chown", "attrib", "icacls", "ln", "sed", "awk", "git"}  # 後三個與 ln 看旗標（_known_readonly）
_SHELL_NOOP = _CD_VERBS | {"", "done", "fi", "esac", "}", ")", "for", "read", ":", "[[", "exit", "return", "shift", "set", "export",
                           "local", "break", "continue", "wait", "unset"}
_GIT_READ = {"log", "show", "diff", "status", "grep", "blame", "ls-files", "cat-file", "rev-parse", "check-ignore", "hash-object"}
_NOT_ENV_WRAPPERS = {"xargs", *FIND_EXEC}
_SHELL_NAMES = {"sh", "bash", "zsh", "dash", "ksh", "ash", "cmd", "powershell", "pwsh"}


def _skip_prefix(words, i=0):
    """跳過殼關鍵字、括號、變數=值、sudo／env／timeout 這類前綴與它們的旗標：回 (真正的指令在哪, 有沒有跳過前綴指令)。"""
    wrapped = False
    while i < len(words):
        w = words[i]
        b = cmdparse._base(w)
        if b in ("{", "(", "!", "&", "then", "do", "else", "elif", "if", "while", "until") or re.match(r"^\w+=", w):
            i += 1
        elif b in (cmdparse.VERB_PREFIXES | cmdparse.EXEC_WRAPPERS) - _NOT_ENV_WRAPPERS:
            wrapped = True
            i += 1
        elif wrapped and (w.startswith("-") or re.match(r"^\d", w)):
            i += 1  # sudo -n、timeout 5、nice -n 5；旗標另外帶值的（sudo -u 誰）認不出來就當不認得的指令
        else:
            break
    return i, wrapped


def _known_readonly(words):
    """words[0] 這個指令已知只讀、或不會動到既有檔的內容。帶會寫檔的旗標不算。"""
    verb, rest = cmdparse._base(words[0]), words[1:]
    if verb not in _WRAP_SAFE or cmdparse.readonly_writes(verb, [verb, *rest]):
        return False
    if verb == "ln":
        return not any(w == "--force" or (w.startswith("-") and not w.startswith("--") and "f" in w) for w in rest)
    if verb == "sed":  # -i 原地改；w、W 指令另外寫檔；e 指令跑別的指令
        return not any(re.match(r"-[a-zA-Z]*i|--in-place|--file|-[a-zA-Z]*f", w) or re.search(r"(?:^|[\d;/|#,{}$gpIi\s])[wWe](?:\s|$)", w)
                       for w in rest)
    if verb == "awk":
        return not any(w.startswith("-") and not re.match(r"-[Fv]", w) or re.search(r"[>|]|system|inplace", w) for w in rest)
    if verb == "git":
        return _first_command(rest, GIT_VALUED) in _GIT_READ and not any(w.startswith("--output") for w in rest)
    if verb == "find":
        return not cmdparse.FIND_ACTIONS.search(" " + " ".join(rest))
    return True


def _code_readonly(code, depth=0):
    """一段 bash 每個指令都是已知只讀（寫到字面路徑的導向另外照原本的規則判）。看不懂回 False。"""
    try:
        clean, bodies = cmdparse.split_bodies(code)
        subs = [inner for _pos, inner in cmdparse.substitutions(clean, False)]
    except cmdparse.Unbalanced:
        return False
    if len(bodies) or depth > 3 or not all(_code_readonly(x, depth + 1) for x in subs):
        return False
    for _sub, _stage, text in _stages(clean):
        toks = _tokens_q(text)
        if any(a and any(c in t for c in "$`") for t, _q, _g, a in toks):
            return False
        words = [t for t, _q, _g, a in toks if not a]
        at, _w = _skip_prefix(words)
        if at < len(words) and cmdparse._base(words[at]) not in _SHELL_NOOP and not _known_readonly(words[at:]):
            return False
    return True


def _outside(paths, ctx):
    """這些路徑都看得出來、而且都跟使用者的檔無關。paths 裡 None 是看不出來。"""
    return all(p is not None and _user_zone_of(p, ctx.vault_n, ctx.sources) is None for p in paths)


def _flat_paths(words, base):
    out = []
    for w in words:
        got = _resolved(w, base) if base is not None or cmdparse._ABS_START.match(w) else None
        out += [None] if got is None else got
    return out


def _find_roots(words, base):
    """find 後面、第一個條件之前的範圍；沒寫就是目前的夾。"""
    roots = []
    for w in words:
        if w in ("-H", "-L", "-P"):
            continue
        if w.startswith("-") or w in ("(", "\\(", "!", "\\!"):
            break
        roots.append(w)
    return _flat_paths(roots or ["."], base)


def _fed_outside(plan, ctx):
    """xargs 吃的清單是 find、ls 列別的地方的檔（中間只過濾），跟使用者的檔無關。"""
    before = [p for p in ctx.stages if p["sub"] == plan["sub"] and p["stage"] < plan["stage"]]
    if not before or any(p["verb"] not in ("grep", "egrep", "fgrep", "sort", "head", "tail", "uniq") for p in before[1:]):
        return False
    first = before[0]
    words = first["args"] or first["words"]
    at = next((i for i, w in enumerate(words) if cmdparse._base(w) == first["verb"]), None)
    if first["verb"] not in ("find", "ls") or at is None:
        return False
    rest = words[at + 1:]
    return _outside(_find_roots(rest if first["verb"] == "find" else [w for w in rest if not w.startswith("-")], first.get("base")), ctx)


def _args_outside(words, base, ctx):
    """包在裡面那個指令自己點名的路徑都跟使用者的檔無關。sed 的樣式這類不是路徑的字：相對、磁碟上又沒有的不算
    （複製、搬移、tee 的一律算，目的地可能還不存在）。"""
    strict = cmdparse._base(words[0]) in _MOVE_VERBS | _COPY_VERBS | {"tee"}
    named = [w for w in words[1:] if w != "{}" and (not w.startswith("-") or re.search(r"[/\\]", w))]
    if any(w.startswith("-") for w in named):
        return False  # -t/夾、--target-directory=夾
    filled = [w for w in named if "{}" in w]  # 夾/{}：看 {} 前面那個夾；{}.bak 在原來那個檔旁邊
    if any(".." in w.partition("{}")[2] for w in filled):
        return False
    heads = [re.sub(r"[^/\\]*$", "", w.partition("{}")[0]) or "." for w in filled if not w.startswith("{}")]
    if not _outside(_flat_paths(heads, base), ctx):
        return False
    named = [w for w in named if "{}" not in w]
    return _outside(_flat_paths([w for w in named if strict or cmdparse._ABS_START.match(w) or any(c in w for c in "$%`")
                                 or (base is not None and _lexists(os.path.join(base, w)))], base), ctx)


_FD_EXEC = re.compile(r"--exec(?:-batch)?$|-[^-xX]*[xX]")  # -Hx 這種合寫也算
_WRAPPERS = {"find", "xargs", "parallel", "fd", "fdfind", "forfiles"}


def _wrapper_at(words):
    """這一段是不是包著別的指令跑的：回 find、xargs 那個字的位置，不是回 None。sudo -u 誰 find 這種認不出值的，往後找。"""
    at, wrapped = _skip_prefix(words)
    return next((i for i in (range(at, len(words)) if wrapped else [at] if at < len(words) else [])
                 if cmdparse._base(words[i]) in _WRAPPERS), None)


def _env_texts(plan):
    """env -S "整句"、--split-string=整句：env 自己把那串拆開來跑，照內層指令判。"""
    words = plan["args"] or plan["words"]
    at, _w = _skip_prefix(words)
    for i in [i for i, w in enumerate(words[:at]) if cmdparse._base(w) == "env"]:
        k = i + 1
        while k < len(words) and (words[k].startswith("-") or re.match(r"^\w+=", words[k])):
            m = re.match(r"--split-string(?:=|$)|-[a-zA-Z0]*?S", words[k])
            if m:
                rest = [words[k][m.end():], *words[k + 1:]]
                first = rest[0] or (rest[1] if len(rest) > 1 else "")
                return [" ".join([first, *(f'"{w}"' for w in rest[1 if rest[0] else 2:])])]
            k += 2 if words[k] in ("-u", "-C") else 1
    return []


def _wrapped(plan):
    """這一段包著跑的每個指令：[(從指令開始的字, "find"｜"xargs"（吃什麼看不出來的都算）)]。"""
    words = plan["args"] or plan["words"]
    out = []
    at = _wrapper_at(words)
    if at is None:
        return out
    verb = cmdparse._base(words[at])
    if verb == "forfiles":
        return [(["cmd"], "xargs")] if any(w.lower() in ("/c", "//c", "-c") for w in words[at + 1:]) else out
    if verb in ("find", "fd", "fdfind"):
        for i in range(at + 1, len(words)):
            m = _FD_EXEC.match(words[i]) if verb != "find" else words[i].lower() in FIND_EXEC
            if m:
                end = next((k for k in range(i + 1, len(words)) if words[k] in (";", "\\;", "+")), len(words))
                k, _p = _skip_prefix(words[:end], i + 1)
                glued = [words[i][m.end():]] if verb != "find" and words[i][m.end():] else []  # fd -xrm
                out.append((glued + words[i + 1:end] if glued else words[k:end], "find" if verb == "find" else "xargs"))
    else:
        k = at + 1
        while k < len(words) and (words[k].startswith("-") or words[k] in (".", "{}")):
            k += 2 if words[k] in XARGS_VALUED or (verb == "parallel" and words[k] in ("-j", "--jobs")) else 1
        k, _p = _skip_prefix(words, k)
        out.append((words[k:], "xargs"))
    return out


# 開檔的第二個參數不是字面的 r、也不是 encoding 這類：可能是寫
_MAYBE_WRITE = re.compile(r"\bopen\s*\([^)]*,(?!\s*(?:['\"]r[bt]?['\"]|encoding|errors|newline))|(?<!stdout\.)(?<!stderr\.)\bwrite|"
                          r"\bcopy\w*\s*\(|\bmkdir|\bmakedirs", re.I)


def _code_writes(code):
    """直譯器的程式碼有沒有會寫檔、刪檔或跑別的指令的字（寧可多算）。"""
    return any(r.search(code) for r in (cmdparse.DESTRUCTIVE_CODE, cmdparse.WRITE_CODE, _SUBPROC_CALL, _MAYBE_WRITE))


def _wrapped_code_unseen(plan, words, ctx):
    """包著跑的是殼或直譯器：程式碼看得到而且只讀回 False。原本的規則已經照內容判過一輪，這裡只補「檔名是餵進來的」看不出寫到哪。"""
    verb = cmdparse._base(words[0])
    own = normalize(str(plugin_root()), None)
    if any(w.lower().endswith(".py") and inside(_norm(w, plan.get("base")) or "", own) for w in words[1:]):
        return False  # kb 自己的指令照現有規則
    inner = {**plan, "args": words}
    path, script, status = _script_of(inner, plan.get("base"), ctx)
    if status == "trusted":
        return False
    code = [c for c in (_code_arg(inner), script) if c]
    if status == "unread" or not code:
        return True
    if verb in cmdparse.SHELL_WRAPPERS:
        return verb not in _SHELL_NAMES - {"cmd", "powershell", "pwsh"} or not all(_code_readonly(c) for c in code)
    return (verb in cmdparse.SCRIPT_BUILTIN_VERBS and any(re.match(r"-[a-zA-Z]*i", w) for w in words[1:])) or any(
        _code_writes(c) or (verb in cmdparse.SCRIPT_BUILTIN_VERBS and cmdparse.SCRIPT_BUILTIN_WRITE.search(c)) for c in code)


def _wrapped_check(plan, ctx):
    """包裝別的指令來跑的：裡面不是已知只讀、又可能碰到使用者的檔 → 先問。原本的規則沒擋才會走到這裡。回 _U5 或 None。"""
    base = plan.get("base")
    words = plan["args"] or plan["words"]
    at = _wrapper_at(words)
    if at is None:
        return None
    if cmdparse._base(words[at]) == "find" and "-delete" in words:
        roots = _find_roots(words[at + 1:], base)
        if not _outside(roots, ctx) and any(p is None or _exists_with_content(p) for p in roots):
            return _U5(UNSEEN)
    shelled = cmdparse._base(words[at]) == "parallel"
    for inner, kind in _wrapped(plan):
        if not inner:
            continue
        if shelled and any(re.search(r"[>|;&`]|\$\(", w) for w in inner):
            return _U5(UNSEEN)  # parallel 把參數接起來交給殼跑：引號裡的 > 是真的導向
        verb = cmdparse._base(inner[0])
        coded = verb in cmdparse.INTERPRETERS or verb in cmdparse.SHELL_WRAPPERS
        if not coded and verb not in cmdparse.POSITIONAL_OUTPUT and _known_readonly(inner):  # xargs uniq：餵進來的第二個檔是輸出檔
            continue
        fed = _outside(_find_roots(words[at + 1:], base), ctx) if kind == "find" else _fed_outside(plan, ctx)
        if fed and not coded and _args_outside(inner, base, ctx):  # 程式碼字串裡的目的地這裡看不到，交給 _wrapped_code_unseen
            continue
        if coded:
            if _wrapped_code_unseen(plan, inner, ctx):
                return _U5(UNSEEN)
            continue
        if verb in _MOVE_VERBS | _COPY_VERBS:
            _src, dest, flags, force = _mv_parse({**plan, "args": inner}, ctx, 0)
            if not _no_clobber(verb, flags, force, ctx):
                return _U5("batch")
            if _is_move(verb, flags) and _leaves_unseen([], dest, base, ctx):
                return _U5(UNSEEN)
            continue
        if kind == "find" and verb in _DELETE_VERBS and _args_outside(inner, base, ctx) and not any(
                p is None or _exists_with_content(p) for p in _find_roots(words[at + 1:], base)):
            continue  # 範圍裡沒有東西
        return _U5("batch" if verb == "tee" else UNSEEN)
    return None


def _body_verbs(body):
    """內文裡每個指令真正的第一個字；前面有 sudo 這類前綴的，整個指令的字都算。"""
    for seg in re.split(r"[\n;|&`(){}]+", body):
        words = [w.strip("\"'") for w in seg.split()]
        at, wrapped = _skip_prefix(words)
        yield from (cmdparse._base(w) for w in (words[at:] if wrapped else words[at:at + 1]))


def _unpack(plan, ctx):
    """解壓縮（B-895）：回 (要擋的 Decision 或 _U5，沒有是 None, 會寫到的路徑)；不是解壓縮、或解到跟使用者無關的地方回 None（照原本的規則）。
    帶不覆蓋、或目的夾沒東西的不備份；壓縮檔裡有會跑到夾外面的，一律擋。"""
    if "unpack" not in plan:
        plan["unpack"] = _judge_unpack(plan, ctx)
    return plan["unpack"]


def _judge_unpack(plan, ctx):
    from kb._lib import unpack
    words = plan["args"] or plan["words"]
    at, wrapped = _skip_prefix(words)
    spots = range(at, len(words)) if wrapped else [at] if not ctx.powershell else [
        at, *(i for i in range(1, len(words)) if words[i - 1] == "=")]  # $x = Expand-Archive …
    at = next((i for i in spots if i < len(words) and cmdparse._base(words[i]) in unpack.TOOLS), None)
    if at is None:
        return None
    tool, base = cmdparse._base(words[at]), plan.get("base")
    got = unpack.parse(tool, words[at + 1:], _is_force)
    if got is None:
        plan["unpack_lists"] = unpack.only_lists(tool, words[at + 1:])
        return None
    tops = [None if d is None else (_flat_paths([d], base) or [None])[0] for d in got["dests"]]
    plan["unpack_tops"] = tops = [t and normalize(t, None) for t in tops]
    if None in tops:
        return (None if got["keep"] else _U5(UNPACK)), []

    def refused(p):  # willy 自己的檔、不讀的夾：7z 的 -o夾 黏在一起，前面抽不到（B-026）
        zone, alias = classify(p, ctx.vault_n, ctx.sources)
        if p != ctx.vault_n and _willy_shell_zone(zone, p, ctx.vault_n):  # 解到知識庫第一層是放東西進去，不是改知識庫本身（同 write_column）
            return ctx.deny(zone, "willy", willy_reason(zone, p, ctx.vault_n, ctx.command))
        decision, code, reason = _verdict(zone, "read", alias)
        return ctx.deny(zone, code, reason) if zone == "Z10" and decision == "deny" else None

    stop = next(filter(None, map(refused, tops)), None)
    if stop is not None:
        return stop, []
    tops = [t for t in tops if _backup_area(t, ctx)]
    if not tops:
        return None
    zone = classify(tops[0], ctx.vault_n, ctx.sources)[0]

    def paths_of(raws):
        return [normalize(p, None) for p in _flat_paths(raws, base) if p]

    # 這段還點到別的既有檔（--index-file 之類）：照「其餘的寫」判，只放過壓縮檔本身與點名要解的項目
    archive = paths_of([got["archive"]] if got["archive"] else [])
    known = {*archive, *(p + ".zip" for p in archive), *plan["unpack_tops"], *paths_of(got["named"])} - set(paths_of(got["other"]))
    for p in [*_target_paths(plan, ctx), *paths_of(got["other"])]:
        z = _user_zone_of(p, ctx.vault_n, ctx.sources)
        if p not in known and z and z != "ANC" and _isfile(p):
            return ctx.content(p, z), []
    before = ctx.stages[:next((i for i, p in enumerate(ctx.stages) if p is plan), 0)]
    filled = not got["keep"] and any(_writes_near(p, t, ctx, into=True) for p in before for t in tops)
    free = got["keep"] or not (filled or any(map(_exists_with_content, tops)))
    end = _TOUCH.end if _TOUCH is not None else time.monotonic() + SHELL_BACKUP_SECONDS
    if free:  # 只看有沒有會跑到夾外面的，不把留舊版的時間用掉
        end = min(end, time.monotonic() + 3)
    items = None if got["odd"] or filled else _archive_items(got["archive"], tool, plan, before, ctx, end)
    names = None if items is None else unpack.landings(items, got["flat"], got["strip"], lambda: time.monotonic() > end)
    if names is None:
        why = UNPACK_RAW_REASON if got["raw"] else None if free else UNPACK_REASON
        return (ctx.deny(zone, UNSEEN, why) if why else None), []
    if names is False:
        return ctx.deny(zone, UNSEEN, UNPACK_OUT_REASON), []
    if tool == "unzip" and not free and unpack.unzip_garbles(items):
        return ctx.deny(zone, UNSEEN, UNPACK_NAMES_REASON), []
    if not free and _TOUCH is not None and (got["archive"], tops[0]) not in _TOUCH.lists:
        _TOUCH.lists[got["archive"], tops[0]] = items
        _TOUCH.folder = _TOUCH.folder or _display_name(ctx.command, tops[0])
        if not _TOUCH.walked(len(names) * len(tops)):  # 項數也算進走訪上限：太多就說數不完（_judge_shell 擋）
            return None, []
    paths = []
    for p in (normalize(os.path.join(t, n), None) for t in tops for n in names):
        if time.monotonic() > end:
            return (None if free else ctx.deny(zone, UNSEEN, UNPACK_REASON)), []
        stop = refused(p)
        if stop is not None:
            return stop, []
        paths.append(p)
    return None, [] if free else paths


def _within(p, top):
    return p == top or p.startswith(top.rstrip("/") + "/")


def _writes_near(p, target, ctx, into=False):
    """同一句前面的這段會不會寫到 target（壓縮檔）；into：會不會寫進 target（目的夾）裡。看不出寫到哪的算會。"""
    verb = _eff_verb(p)[0]
    if verb in _PASS_VERBS - {"ln", "ren", "rename", "rename-item", "rni"} or not (p["kind"] == "write" or p.get("redirects")):
        return False
    _unpack(p, ctx)
    if p.get("unpack_lists"):
        return False
    spots = p["unpack_tops"] if "unpack_tops" in p else _target_paths(p, ctx)  # 解壓縮的，壓縮檔自己不會被改
    spots = [normalize(x, None) if x else None for x in [*spots, *(p.get("redirects") or [])]]
    download = verb in cmdparse.DOWNLOAD_VERBS
    if download and (not spots or verb == "wget" or any(w.startswith("--remote-name") or re.match(r"-[a-zA-Z]*O", w) for w in p["words"])):
        spots.append(p.get("base") and normalize(p["base"], None))  # curl -O：寫在目前的夾
    if not spots or None in spots or ((p.get("unknown") or p.get("interp")) and not download):
        return True
    for s in spots:
        if into and _within(target, s) and target != s:  # 寫進上層夾：下載不會生出夾；搬、複製要同名的夾才會落在裡面
            step = target[len(s.rstrip("/")) + 1:].split("/")[0]
            if download or (verb in _MOVE_VERBS | _COPY_VERBS and all(os.path.basename(x) != step for x in spots)):
                continue
            return True
        if _within(s, target) if into else _within(target, s):
            return True
    return False


def _archive_items(raw, tool, plan, before, ctx, end):
    """壓縮檔的清單；看不出是哪個檔、還在雲端、同一句前面可能才寫出來的（現在看到的是舊的）、讀不懂的回 None。"""
    from kb._lib import inventory, unpack
    if not raw or re.search(r"[*?\[]", raw):
        return None
    found = _flat_paths([raw], plan.get("base"))
    if len(found) != 1 or found[0] is None:
        return None
    path = normalize(found[0], None)
    if tool == "unzip" and not _isfile(path):
        path += ".zip"  # unzip 會自己補
    if any(_writes_near(p, path, ctx) for p in before):
        return None
    lists = _TOUCH.lists if _TOUCH is not None else {}
    if (path, tool) in lists:
        return lists[path, tool]
    real = paths_lib.reach(disk_case(path))
    try:
        st = os.stat(real)
    except (OSError, ValueError):
        return None
    items = None
    if stat_lib.S_ISREG(st.st_mode) and inventory.read_kind((), st, st.st_size, credential=False)[0] != "placeholder":
        items = unpack.members(real, tool, lambda: time.monotonic() > end, _TOUCH.max_seen if _TOUCH is not None else 5000)
    lists[path, tool] = items
    return items


def _move_copy_check(plan, ctx, verb, idx):
    """U3：搬或複製到已有同名檔的地方 → overwrite；看不出目標回 "unknown"（呼叫端照 U5 的 batch）；
    不會蓋、但看不出搬走哪些檔回 UNSEEN。回 Decision、"unknown"、UNSEEN 或 None。"""
    base = plan.get("base")
    sources, dest, flags, force = _mv_parse(plan, ctx, idx)
    flat = {f.lower() for f in flags}
    if verb == "robocopy" and flat & {"/mir", "/purge"} and len(sources) >= 2:
        for p in _resolved(sources[1], base) or []:  # 鏡像會刪目的地多出來的檔
            z = _user_zone_of(p, ctx.vault_n, ctx.sources)
            if z and _exists_with_content(p):
                return ctx.delete(p, z)
    if verb == "rsync" and any(f.startswith("--delete") for f in flat) and dest:
        for p in _resolved(dest, base) or []:
            z = _user_zone_of(p, ctx.vault_n, ctx.sources)
            if z and _exists_with_content(p):
                return ctx.delete(p, z)
    if _no_clobber(verb, flags, force, ctx):
        if verb == "robocopy":
            sources, dest = sources[:1], sources[1] if len(sources) > 1 else None
        return UNSEEN if _is_move(verb, flags) and _leaves_unseen(sources, dest, base, ctx) else None
    contents_only_all = False
    if verb == "robocopy" and len(sources) >= 2:  # robocopy <來源夾> <目的夾> [檔名…]
        sources, dest, contents_only_all = sources[:1], sources[1], True
    dests = _resolved(dest, base) if dest else None
    if dests is None or len(dests) != 1 or not sources:
        return "unknown"
    dest_p = dests[0]
    dest_is_dir = _isdir(dest_p)
    # cp -T、xcopy、cp -r 來源/.：複製的是夾裡的東西（D-620）；下面照「目的/來源名」那種再看一次，兩種都不能蓋到
    inside_too = verb == "xcopy" or (verb in ("cp", "mv", "install") and any(
        f.startswith("--no-t") or (f.startswith("-") and not f.startswith("--") and "T" in f) for f in flags))
    for raw in sources:
        got = _resolved(raw, base)
        if got is None:
            return "unknown"
        if inside_too or raw == "." or raw.endswith(("/.", "\\.")):
            z = _user_zone_of(dest_p, ctx.vault_n, ctx.sources)
            if z and dest_is_dir and any(_isdir(src) and _collides(src, dest_p) for src in got):
                return ctx.overwrite(dest_p, os.path.basename(got[0].rstrip("/")), z)
        contents_only = contents_only_all or (verb == "rsync" and raw.endswith(("/", "\\")))
        for src in got:
            if _isdir(src) and contents_only:  # rsync 來源/ 與 robocopy：複製的是裡面的東西
                z = _user_zone_of(dest_p, ctx.vault_n, ctx.sources)
                if z and dest_is_dir and _collides(src, dest_p):
                    return ctx.overwrite(dest_p, os.path.basename(src.rstrip("/")), z)
                continue
            target = normalize(os.path.join(dest_p, os.path.basename(src)), None) if dest_is_dir else dest_p
            z = _user_zone_of(target, ctx.vault_n, ctx.sources)
            if z is None or not _lexists(target):
                continue
            if _isfile(target):
                return ctx.overwrite(os.path.dirname(target) if dest_is_dir else target, os.path.basename(target), z)
            if _isdir(target) and _isdir(src) and verb in _COPY_VERBS and _collides(src, target):
                return ctx.overwrite(os.path.dirname(target), os.path.basename(target), z)
    return None


def _target_paths(plan, ctx):
    """這一段的目標路徑（正規化）：從參數抽到的、萬用字元展開的。"""
    out = list(plan.get("own") or [])
    for g in plan.get("globs") or []:
        out.extend(_expand_glob(g, hidden=ctx.powershell))
    return list(dict.fromkeys(out))


def _u5_words(plan, ctx):
    """U5：看不出目標時整句找動詞。回 "delete"｜"content"｜"batch"｜None；plan 的文字加它的程式碼一起看。"""
    text = cmdparse.strip_marks(plan["text"]) + "\n" + (plan.get("code") or "")
    toks = _tokens_q(text, globs_in_quotes=ctx.powershell)
    words = [cmdparse._base(t) for t, _q, _g, _a in toks]
    low = text.lower()
    if any(w in _DELETE_VERBS for w in words) or re.search(r"(?:^|\s)-delete\b", low) or re.search(r"\bgit\s+(?:rm|clean)\b", low):
        return "delete"
    bare = cmdparse.outside_quotes(cmdparse.strip_marks(plan["text"]), ctx.powershell)
    if (any(w in _CONTENT_VERBS for w in words) or re.search(r"\bsed\s+(?:-[a-zA-Z]+\s+)*(?:-[a-zA-Z]*i|--in-place)", low)
            or re.search(r"\bperl\s+(?:-[a-zA-Z]+\s+)*-[a-zA-Z]*i", low) or re.search(r"\bfind\b.*\s-(?:fprint(?:0|f)?|fls)\s", low, re.S)
            or cmdparse.REDIRECT.search(bare if bare is not None else ">")):
        return "content"
    movers = [w for w in words if w in _MOVE_VERBS | _COPY_VERBS]
    if movers:
        verb = movers[0]
        lead = ("-", "/") if verb in ("robocopy", "xcopy") else ("-",)
        flags = [re.sub("^//", "/", t) for t, _q, _g, _a in toks[words.index(verb) + 1:] if t.startswith(lead)]  # 前面的是 xargs 自己的（-n1）
        if verb == "robocopy" and {f.lower() for f in flags} & {"/mir", "/purge"}:
            return "delete"  # 會刪目的地多出來的檔，帶不覆蓋的開關也一樣
        if _IN_CMD and ctx.powershell:
            return "batch"
        if ctx.powershell and verb in _MOVE_VERBS:
            return "batch" if any(_is_force(f) for f in flags) else None
        if _no_clobber(verb, flags, False, ctx):
            return None
        return "batch"
    return None


def _user_files(raw, base, ctx, anc=True):
    """一個字面路徑接效用 cwd 展開後，落在使用者區的 [(路徑, 區)]；anc=False 不收 ANC（來源或知識庫的上層夾）。"""
    out = []
    for p in (_resolved(raw, base) or []) if raw else []:
        z = _user_zone_of(p, ctx.vault_n, ctx.sources)
        if z and (anc or z != "ANC"):
            out.append((p, z))
    return out


def _file_call_check(calls, saves, base, ctx):
    """守門補洞 #25（D-348）：PowerShell 的 .NET 檔案呼叫與 Office 帶路徑的另存，照對應的全名寫法判。
    Delete → 照 Remove-Item（delete）；寫的方法、Office 另存 → 既有檔 content、新檔放行；Move、Copy → 覆蓋旗標 $true 時
    目的地已有檔 overwrite，沒帶旗標同名只會報錯，放行（照 Move-Item 不加 -Force）。參數不是字面路徑的看不出目標，照放寬甲放行（決策 6）。
    字面路徑是 willy 自己的檔照 willy（'<夾>', $true 的逗號會黏在抽出的路徑上，這裡照參數本身再判一次）。"""
    named = []  # 每個呼叫點名的路徑參數：Replace 三個、Move／Copy 前兩個、其餘第一個（WriteAllText 的第二個是內容，不是路徑）
    for action, args in calls:
        named += args if action == "replace" else args[:2] if action in ("move", "copy") else args[:1]
    for raw, is_save in [(cmdparse.literal_arg(a), False) for a in named] + [(s, True) for s in saves]:
        p = _norm(raw, base) if raw and not any(c in raw for c in "$%`") else None
        zone = classify(p, ctx.vault_n, ctx.sources)[0] if p is not None else None
        if is_save and p is not None and in_workspace(p, ctx.vault_n):
            continue  # 另存、匯出到工作區：寫入欄照裁定 11 判（_workspace_saves）
        if zone and _willy_shell_zone(zone, p, ctx.vault_n):
            return ctx.deny(zone, "willy", willy_reason(zone, p, ctx.vault_n, ctx.command))
    for action, args in calls:
        lits = [cmdparse.literal_arg(a) for a in args]
        if action == "delete":
            for p, z in _user_files(lits[0] if lits else None, base, ctx):
                if _exists_with_content(p):
                    return ctx.delete(p, z)
        elif action in ("write", "replace"):  # Replace(來源, 目的地, 備份)：三個都會動到；其餘的第一個參數是目標
            got = _existing_content(lits if action == "replace" else lits[:1], base, ctx)
            if got is not None:
                return got
        elif len(args) >= 3 and args[2].strip().lower() in ("$true", "1") and len(lits) >= 2:
            for p, z in _user_files(lits[1], base, ctx):
                if _isfile(p):
                    return ctx.overwrite(os.path.dirname(p), os.path.basename(p), z)
    return _existing_content(saves, base, ctx)


def _workspace_saves(info, vault_n, powershell):
    """測試第 1 輪後裁定 11：只做另存、匯出、下載的那些段（PowerShell 的 Office 另存與 -OutFile、直譯器的 Office 另存）寫到工作區
    .system/temp/office/ 的目標：新檔照決策 3 放行、既有的照蓋掉判。同一句別段（刪、搬、Set-Content、導向…）也寫到的路徑不算（照舊 willy）。"""
    saves, blocked = set(), set()
    for plan in info["stages"]:
        text = cmdparse.strip_marks(plan["text"])
        raws = []
        code = plan.get("code") or ""
        if plan["kind"] == "write" and plan.get("interp") and not (cmdparse.WRITE_CODE.search(text) or cmdparse.WRITE_CODE.search(code)):
            raws = cmdparse.office_save_targets(text + "\n" + code)  # 程式碼裡除了另存沒有別的寫（os.rename、shutil… 不給豁免）
        elif (plan["kind"] == "write" and powershell and not plan.get("interp") and not cmdparse.file_calls(text)
              and plan["verb"] not in _KNOWN_VERBS):
            raws = cmdparse.office_save_targets(text) + cmdparse.outfile_targets(text, True)
        mine = {p for p in (_norm(r, plan.get("base")) for r in raws) if p is not None and in_workspace(p, vault_n)}
        saves |= mine
        others = list(plan.get("redirects") or []) + ([] if mine or plan["kind"] != "write" else list(plan.get("own") or []))
        blocked |= {o.rstrip(",") for o in others}
    return saves - blocked


def _targets_outside_calls(plan, ctx):
    """裁定 13：全名寫入動詞跟 .NET 呼叫或 Office 另存在同一段時，它的目標是 _target_paths 去掉只出現在那些呼叫括號裡的字
    （WriteAllText 的內容、Copy 的來源、只在括號裡的萬用字元或 [ ] 不是它的目標）；兩邊都有的照留；萬用字元照 _analyze 的切法（_tokens_q）比。逗號黏在路徑上的照拿掉比（B-542）。"""
    rest, removed = cmdparse.strip_file_calls(cmdparse.strip_marks(plan["text"]))
    anchor = plan.get("base") or ctx.vault_n  # 只拿來比對同一個路徑；效用 cwd 推不出來時 own 本來就只有絕對路徑

    def norm_set(text):
        return {p.rstrip(",") for p in cmdparse.extract_paths(text, anchor, powershell=True)}

    def glob_set(text):  # 跟 _analyze 收 plan["globs"] 同一套切法（_tokens_q），才對得上
        found = (_norm(t, plan.get("base")) for t, _q, g, _a in _tokens_q(text, globs_in_quotes=ctx.powershell) if g)
        return {p.rstrip(",") for p in found if p is not None}

    outside, inside = norm_set(rest), norm_set(removed)
    drop = {p for p in (plan.get("own") or []) if p.rstrip(",") in inside and p.rstrip(",") not in outside}
    out = [p for p in (plan.get("own") or []) if p not in drop]
    g_out, g_in = glob_set(rest), glob_set(removed)
    for g in plan.get("globs") or []:
        if g.rstrip(",") in g_in and g.rstrip(",") not in g_out:
            continue  # 只出現在呼叫括號裡的萬用字元（WriteAllText 的內容 '*'）不展開
        out.extend(_expand_glob(g, hidden=ctx.powershell))
    return list(dict.fromkeys(out))


def _existing_content(raws, base, ctx):
    """這些字面路徑裡第一個是使用者區既有檔的回 content；都不是回 None（Office 另存、寫的方法：新檔放行）。"""
    for raw in raws:
        for p, z in _user_files(raw, base, ctx, anc=False):
            if _isfile(p):
                return ctx.content(p, z)
    return None


def _check_plan(plan, ctx):
    """_check_direct 判完沒擋的，再看它是不是包著別的指令跑（_wrapped_check）。"""
    got = _check_direct(plan, ctx)
    if got is None or (isinstance(got, _U5) and got.what is None):
        return _wrapped_check(plan, ctx) or got
    return got


def _check_direct(plan, ctx):
    """一段指令照使用者區規則判。回 Decision、("u5", 動詞或 None)（看不出目標，之後看整句有沒有碰到使用者區）或 None。"""
    verb, idx = _eff_verb(plan)
    base = plan.get("base")
    # 導向（>、>>）到既有檔 → content；到新檔 → 放行
    for p in plan.get("redirects") or []:
        z = _user_zone_of(p, ctx.vault_n, ctx.sources)
        if z and _isfile(p):
            return ctx.content(p, z)
    unpacked = _unpack(plan, ctx)
    if unpacked is not None:
        return unpacked[0]
    # .NET 檔案呼叫與 Office 另存（守門補洞 #25）：點名的字面路徑先判，這段別處看不出目標（$x = …、.Open('a').SaveAs2('b')）也一樣；
    # 沒擋的看不出目標照 U5，看得出的不再走下面的「其餘的寫」（WriteAllText 的內容、Copy 沒覆蓋旗標的來源不是要改的檔）
    # 這段的動詞是全名寫入動詞（Set-Content '<p>' ([IO.File]::WriteAllText(…))）時，判完 .NET 那部分照樣走下面（測試第 1 輪後裁定 13）
    # 這段的動詞看第一個字（plan["verb"]），不看 .NET 參數裡剛好是 copy、cp 的字串
    file_call, has_calls = False, False  # file_call：這段的寫只有 .NET 呼叫或 Office 另存，判完就不再走「其餘的寫」
    if ctx.powershell and plan["kind"] == "write":
        calls, saves = cmdparse.file_calls(plan["text"]), cmdparse.office_save_targets(plan["text"])
        has_calls = bool(calls or saves)
        file_call = has_calls and plan["verb"] not in _KNOWN_VERBS
        got = _file_call_check(calls, saves, base, ctx) if has_calls else None
        if got is not None:
            return got
        if any("$" in a for act, args in calls for a in args[:{"replace": 3, "move": 2, "copy": 2}.get(act, 1)]):
            _unresolved()
    if plan.get("unknown"):
        what = _u5_words(plan, ctx)
        if what is None and verb in _MOVE_VERBS | _COPY_VERBS:
            sources, dest, flags, _force = _mv_parse(plan, ctx, idx)
            what = UNSEEN if _is_move(verb, flags) and _leaves_unseen(sources, dest, base, ctx) else None
        return _U5(what)
    if plan["kind"] != "write" or file_call:
        return None
    targets = _target_paths(plan, ctx) if not has_calls else _targets_outside_calls(plan, ctx)
    vague = any(c in w for w in (plan["args"] or plan["words"])[idx + 1:] for c in "$%")  # 有字面路徑，也有展不開的
    find_del = verb == "find" and re.search(r"(?:^|\s)(?:-delete\b|-(?:exec|execdir|ok|okdir)\s+(?:rm|unlink|shred)\b)", plan["text"])
    if verb in _DELETE_VERBS or verb in ("git rm", "git clean") or find_del:
        tg = targets or ([base] if verb == "git clean" and base else [])
        for p in tg:
            z = _user_zone_of(p, ctx.vault_n, ctx.sources)
            if z and _exists_with_content(p):
                return ctx.delete(p, z)
        if vague:
            _unresolved()
        return None
    if verb in _MOVE_VERBS or verb in _COPY_VERBS:
        got = _move_copy_check(plan, ctx, verb, idx)
        return _U5("batch") if got == "unknown" else _U5(UNSEEN) if got == UNSEEN else got
    if verb in _PASS_VERBS and not (verb in ("new-item", "ni") and _FORCE_WORD.search(plan["text"])):
        return None
    if verb == "dd":
        for w in plan["args"]:
            if w.lower().startswith("of="):
                for p in _resolved(w[3:], base) or []:
                    z = _user_zone_of(p, ctx.vault_n, ctx.sources)
                    if z and _isfile(p):
                        return ctx.content(p, z)
        return None
    # 其餘的寫（Set-Content、tee、sed -i、perl -i、truncate、curl -o、tar、unzip、git checkout…）：目標是既有的檔 → content
    for p in targets:
        z = _user_zone_of(p, ctx.vault_n, ctx.sources)
        if z and z != "ANC" and _isfile(p):
            return ctx.content(p, z)
    if vague:
        _unresolved()
    return None


_SUBPROC_CALL = re.compile(r"os\.(?:system|popen)\s*\(|subprocess\.\w+\s*\(|\bexecSync\s*\(|\bspawnSync\s*\(|child_process")
_SUBPROC = re.compile(
    r"(?:os\.(?:system|popen)|subprocess\.(?:run|call|check_call|check_output|Popen)|execSync|spawnSync)\s*\(\s*"
    r"(?:(?P<q>['\"])(?P<s>(?:(?!(?P=q)).)*)(?P=q)|\[(?P<lst>[^\]\n]*)\])")
_STR_LIT = re.compile(r"""(['"])((?:(?!\1).)*)\1""")
_REL_PATH_IN_CODE = re.compile(r"""['"]([^'"\n]*[/\\][^'"\n]*|[^'"\n/\\\s]+\.\w{1,6})['"]""")

_ESCAPE_ONLY = re.compile(r"\\[ntr0abfv]")


def _code_commands(code):
    """直譯器程式碼裡跑別的指令的字串常數（os.system("…")、subprocess.run(["rm", "x"])）：回 ([指令字串], 有沒有不是常數的呼叫)。"""
    cmds, seen = [], 0
    for m in _SUBPROC.finditer(code):
        if m.group("s") is not None:
            cmds.append(m.group("s"))
            seen += 1
            continue
        lst = m.group("lst") or ""
        lits = [x[1] for x in _STR_LIT.findall(lst)]
        if lits and len(lits) == len([p for p in lst.split(",") if p.strip()]):
            cmds.append(" ".join(f'"{x}"' if " " in x else x for x in lits))
            seen += 1
    return cmds, len(_SUBPROC_CALL.findall(code)) > seen


def _code_touches(code, base, ctx, args=None):
    """程式碼可能碰到知識庫或來源：效用 cwd 在知識庫或來源裡（或推不出來）、程式碼裡有指到它們的路徑、或有相對路徑（spec 設計自定）。
    例外（放寬甲 11-02 再定 4）：cwd 在知識庫或來源裡，但程式碼沒有字面路徑也沒有相對路徑、而且給的參數全是知識庫與來源外的絕對路徑，放行。"""
    if base is None:
        return True
    for raw in cmdparse.code_paths(code):
        p = _norm_py(raw, base)
        if p is not None and (classify(p, ctx.vault_n, ctx.sources)[0] != "Z11" or _ancestor_zone(p, ctx.vault_n, ctx.sources)[0]):
            return True
    for m in _REL_PATH_IN_CODE.finditer(code):
        s = m.group(1)
        plain = _ESCAPE_ONLY.sub("", s)
        if plain != s and not re.search(r"[/\\]|\.\w{1,6}$", plain):
            continue  # '\n'、'\t' 這種跳脫字元不是路徑
        if not cmdparse._ABS_START.match(s) and not cmdparse._URL.match(s):
            return True
    if classify(base, ctx.vault_n, ctx.sources)[0] != "Z11" or _ancestor_zone(base, ctx.vault_n, ctx.sources)[0]:
        if args is None:
            return True
        for _q, lit in _STR_LIT.findall(code):
            if lit and len(lit) <= 255 and "\n" not in lit and not cmdparse._ABS_START.match(lit) \
                    and not cmdparse._URL.match(lit) and _lexists(os.path.join(base, lit)):
                return True  # 字串常數剛好是 cwd 底下存在的名字（沒斜線沒副檔名的檔或夾）
        for w in args:
            if not cmdparse._ABS_START.match(w):
                if re.search(r"[/\\]", w) or re.search(r"\.[A-Za-z0-9]{1,6}$", w):
                    return True  # 相對路徑
                continue  # 不像路徑的參數（編號、旗標值）
            p = _norm(w, base)
            if p is None or classify(p, ctx.vault_n, ctx.sources)[0] != "Z11" or _ancestor_zone(p, ctx.vault_n, ctx.sources)[0]:
                return True
    return False


# ---- 第 9 節（B-698、裁定 4、5、D-574）：程式碼裡每個寫、刪、覆蓋呼叫各自判目標 ----
UNKNOWN_WRITE_DECISION = "ask"  # 裁定 4（12-03 定）：判不出寫到哪的要問；改成擋只改這一行（"deny"）
CODE_ASK_REASON = "這段程式會寫檔，看不出寫到哪裡，可能寫進知識庫或原檔。"
LINE_TAIL = "第 {n} 行：「{line}」。"  # 那行包在「」裡（理由句「」外不放英文，test_guard_decide 守著）


def _with_line(reason, where):
    """行號接在理由本文後、AI_TAIL 前（理由句一律以 AI_TAIL 結尾）。"""
    if where and reason.endswith(AI_TAIL):
        return reason[:-len(AI_TAIL)] + where + AI_TAIL
    return reason + where


_INTERP_MARK = re.compile(r"[$`%]|#\{")  # 字串裡有插值（PowerShell／Perl／Ruby／JS 樣板）：不當字面
_CHDIR = re.compile(r"chdir|set-location|\bsl\b|push-location|\bcwd\s*=|process\.chdir|Dir\.chdir", re.IGNORECASE)
_COPY_LIKE = re.compile(r"copy|\bcp|install", re.IGNORECASE)
# 裁定 9-2：指令或腳本改了暫存夾、家目錄的環境變數（或 tempfile.tempdir）：從它們推出的目標判不出來；改成的字面值照判
_ENV_NAMES = r"(?:TEMP|TMP|TMPDIR|USERPROFILE|HOME|HOMEDRIVE|HOMEPATH|APPDATA|LOCALAPPDATA)"
_ENV_KEY = r"(?:\$\{?env:" + _ENV_NAMES + r"\}?|\b" + _ENV_NAMES + r"|environ\s*\[\s*['\"]" + _ENV_NAMES + r"['\"]\s*\]|" \
           r"\btempfile\.tempdir)\s*=(?!=)|\bputenv\s*\(\s*['\"]" + _ENV_NAMES + r"['\"]\s*,"
# review 9r-H2：其他改環境變數的寫法（別名、|=、pop、clear、del、unsetenv、PowerShell 的 SetEnvironmentVariable、Env: 磁碟）一律當改過
_TMPENV_SET = re.compile(_ENV_KEY + r"|environ\s*(?:\.\s*(?:update|setdefault|pop|popitem|clear)\s*\(|\|=)|"
                         r"\bdel\s+[^\n;]*environ|\bunsetenv\b|SetEnvironmentVariable|\benv:\\?" + _ENV_NAMES + r"|"
                         r"=\s*(?:os\s*\.\s*)?environ\b(?!\s*[\[.(])|\bimport\s+environ\b|\benviron\s+as\b", re.IGNORECASE)
_DYNAMIC = re.compile(r"\bsetattr\s*\(|\bbuiltins\b|__builtins__|\b(?:globals|locals|vars)\s*\(\s*\)\s*\[[^\]]*\]\s*=(?!=)|"
                      r"\bexec\s*\(|\beval\s*\(|\bimportlib\b|__import__|"
                      r"\b(?:globals|locals|vars)\s*\(\s*\)\s*\.\s*update|\bimport\s+\*")  # 動態改名字、載模組：呼叫一律算不出（review 9r-M4）
# 看不到的名字重綁：名字追蹤整個不算（review 10-H2）
_REBIND = re.compile(r"\bexec\s*\(|\beval\s*\(|\b(?:globals|locals|vars)\s*\(\s*\)\s*(?:\.\s*update|\[[^\]]*\]\s*=(?!=))|"
                     r"\bimport\s+\*")
_CANON_FROM ={"os", "os.path", "tempfile", "pathlib", "shutil", "sys", "io", "codecs", "posixpath", "ntpath"}
_TMPENV_VALUE = re.compile(r"(?:" + _ENV_KEY + r")\s*(?:['\"]([^'\"\n]+)['\"]|([^\s'\";&|)]+))", re.IGNORECASE)
# 裁定 9-3：腳本改寫 sys.argv
_ARGV_SET = re.compile(r"sys\.argv\s*(?:\[[^\]]*\]\s*)?=(?!=)|sys\.argv\.(?:insert|append|extend|pop|remove|clear|reverse|sort)\b|"
                       r"\bdel\s+sys\.argv")
_CANON_IMPORTS = {"os", "sys", "tempfile", "pathlib", "shutil", "io", "codecs", "Path", "PurePath", "join", "gettempdir",
                  "mkdtemp", "mkstemp", "expanduser", "abspath", "dirname", "normpath", "realpath", "getcwd", "getenv",
                  "environ", "path"}
_MK_MARK = "\0mk"


class _Eval:
    """求值器這次要用的東西：一層名字、cwd、命令列參數、被蓋掉的名字、環境變數有沒有被改、腳本自己的路徑。"""

    def __init__(self, names, base, argw, shadow=(), env_tainted=False, argv_changed=False, script_file=None):
        self.names, self.base, self.argw, self.shadow = names, base, argw, set(shadow)
        self.env_tainted, self.argv_changed, self.script_file = env_tainted, argv_changed, script_file
        self.memo = {}  # (名字, 層數) → 算出的路徑：同一個名字多次出現不重算（review 10-低1）


def _shadowed(code):
    """腳本裡被 def、lambda、賦值、import as、屬性賦值蓋掉的名字（含 os.path.join 這種點名）（裁定 9-3）。"""
    import ast
    if _DYNAMIC.search(code):
        return {"*"}
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {"*"}  # 剖析不了（別的語言或語法錯）：呼叫一律算不出（review 9r-M4）
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "") not in _CANON_FROM:
            out.update(a.asname or a.name for a in n.names)  # from helpers import join：不是標準的那個（review 9r-M3）
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, (ast.Attribute, ast.Subscript)) and isinstance(n.ctx, (ast.Store, ast.Del)):
            d = _dotted(n.value if isinstance(n, ast.Subscript) else n)
            if d:
                out.add(d)
        elif isinstance(n, ast.alias):
            bound = n.asname or n.name.split(".")[0]
            canon = n.name.rsplit(".", 1)[-1] if n.asname is None else n.name
            if n.asname is not None and n.asname != n.name.rsplit(".", 1)[-1] or bound not in _CANON_IMPORTS and canon not in _CANON_IMPORTS:
                out.add(bound)
        elif isinstance(n, ast.arg):
            out.add(n.arg)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif type(n).__name__ in ("MatchAs", "MatchStar") and getattr(n, "name", None):
            out.add(n.name)  # case join: 也是綁名字（測試修正輪 #11）
    return out


_NAME_DEPTH = 6
_READ_BUILTINS = {"len", "print", "list", "tuple", "dict", "set", "sorted", "str", "repr", "enumerate", "iter", "any",
                  "all", "bool", "reversed"}
_READ_METHODS = {"get", "copy", "items", "keys", "values", "index", "count"}
_PATH_CONSTS = {"sep", "altsep", "curdir", "pardir", "extsep", "pathsep", "defpath", "devnull"}
_OS_MODS = {"os", "nt", "posix"}
_TEMP_READS = {"gettempdir", "gettempdirb", "mkdtemp", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile",
               "TemporaryFile", "SpooledTemporaryFile"}


class _Taint:
    """裁定 10-2、10-3：反向判斷。environ、tempfile、sys.argv、os.path（含別名）出現在「讀」以外的位置就算改過；
    os（nt、posix）被當成值用。statements 是那些位置所在的敘述（找改成的字面值用）。"""

    def __init__(self):
        self.changed, self.os_value, self.statements = False, False, []


def _taint(code):
    """回 _Taint；剖析不了回 None（交給文字比對與 shadow 的 "*"）。讀的白名單：environ[...] 取值、environ.get、
    os.getenv、tempfile 的 gettempdir()／mkdtemp() 這類呼叫、sys.argv[...] 取值、os.path.<函式>(…) 呼叫。"""
    import ast
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    parent = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            parent[c] = n
    kinds = {}  # 名字 → os｜sys｜tempfile｜environ｜argv｜path
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name in _OS_MODS | {"sys", "tempfile"}:
                    kinds[a.asname or a.name] = "os" if a.name in _OS_MODS else a.name
                elif a.name in ("os.path", "posixpath", "ntpath"):
                    if a.asname:
                        kinds[a.asname] = "path"
                    else:
                        kinds["os"] = "os"
        elif isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            for a in n.names:
                k = {("os", "environ"): "environ", ("os", "path"): "path", ("sys", "argv"): "argv",
                     ("nt", "environ"): "environ", ("posix", "environ"): "environ"}.get((mod, a.name))
                if k is None and mod in ("tempfile",):
                    k = "tempfunc" if a.name in _TEMP_READS else "tempfile_other"
                if k is None and mod in ("os.path", "posixpath", "ntpath"):
                    k = "pathfunc"
                if k:
                    kinds[a.asname or a.name] = k
    out = _Taint()

    def stmt_of(n):
        while n in parent and not isinstance(n, ast.stmt):
            n = parent[n]
        return n

    def bad(n):
        out.changed = True
        out.statements.append(stmt_of(n))

    def called(n):
        p = parent.get(n)
        return isinstance(p, ast.Call) and p.func is n

    def plain_read(n):
        """len(x)、print(x)、'K' in x、for k in x、x.copy()／.items() 這類純讀（review 10-中1）。"""
        p = parent.get(n)
        if isinstance(p, ast.Call) and n in p.args and isinstance(p.func, ast.Name) and p.func.id in _READ_BUILTINS:
            return True
        if isinstance(p, ast.Compare) and n in p.comparators and all(isinstance(o, (ast.In, ast.NotIn)) for o in p.ops):
            return True
        if isinstance(p, (ast.For, ast.comprehension)) and p.iter is n:
            return True
        return isinstance(p, ast.Attribute) and p.attr in _READ_METHODS and called(p)

    def judge(node, kind):
        """node 是一個代表 kind 的運算式（Load），看它的用法是不是讀。"""
        p = parent.get(node)
        if kind == "os":
            if not isinstance(p, ast.Attribute):
                out.os_value = True
                bad(node)
            elif p.attr.startswith("_"):
                bad(node)
            elif p.attr == "environ":
                judge(p, "environ")
            elif p.attr == "path":
                judge(p, "path")
            elif p.attr == "getenv" and called(p):
                pass
            elif p.attr in ("putenv", "unsetenv"):
                bad(node)
            elif not isinstance(p.ctx, ast.Load):
                bad(node)
        elif kind == "sys":
            if not isinstance(p, ast.Attribute) or p.attr.startswith("_") or not isinstance(p.ctx, ast.Load):
                bad(node)
            elif p.attr == "argv":
                judge(p, "argv")
            elif p.attr == "modules":
                bad(node)
        elif kind == "tempfile":
            if not (isinstance(p, ast.Attribute) and p.attr in _TEMP_READS and isinstance(p.ctx, ast.Load) and called(p)):
                bad(node)
        elif kind in ("environ", "argv"):
            if isinstance(p, ast.Subscript) and p.value is node and isinstance(p.ctx, ast.Load):
                return
            if kind == "environ" and isinstance(p, ast.Attribute) and p.attr == "get" and called(p):
                return
            if plain_read(node):
                return
            bad(node)
        elif kind == "path":  # os.path.join(…) 呼叫、os.path.sep 這類取值是讀；賦值、當值傳出去不是
            if not (isinstance(p, ast.Attribute) and not p.attr.startswith("_") and isinstance(p.ctx, ast.Load)
                    and (called(p) or p.attr in _PATH_CONSTS)):
                bad(node)
        elif kind in ("tempfunc", "pathfunc"):
            if not called(node):
                bad(node)
        elif kind == "tempfile_other":
            bad(node)

    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in kinds:
            if isinstance(n.ctx, ast.Load):
                judge(n, kinds[n.id])
            else:
                bad(n)
    return out


def _local_imports(code, script_file, base):
    """import 的模組在腳本旁邊或 cwd 裡（自家模組）：回 True。"""
    names = set(re.findall(r"^\s*(?:from\s+([\w]+)[\w.]*\s+import|import\s+([\w]+))", code, re.M))
    mods = {a or b for a, b in names} - {""}
    dirs = [d for d in (os.path.dirname(script_file) if script_file else None, base) if d]
    return any(_exists(os.path.join(d, m + ".py")) or _isdir(os.path.join(d, m)) for m in mods for d in dirs)


def _env_literal_in(stmts, base, ctx):
    """改環境變數那幾行裡，有字面路徑落在庫或來源（裁定 10-2：改成庫裡的夾要擋，不是問）：回那行的位置（ast 節點）或 None。"""
    import ast

    def own_nodes(s):  # 這行自己的運算式；if／for／with 底下的別行不算（review 10-中2）
        todo = [c for c in ast.iter_child_nodes(s) if not isinstance(c, ast.stmt)]
        while todo:
            n = todo.pop()
            yield n
            todo.extend(c for c in ast.iter_child_nodes(n) if not isinstance(c, ast.stmt))
    for s in stmts:
        for n in own_nodes(s):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and not _INTERP_MARK.search(n.value):
                if not cmdparse._ABS_START.match(n.value):
                    continue  # 只認絕對路徑字面（'application/json'、'%Y/%m/%d' 不算）
                q = _norm(n.value, base)
                if q is None:
                    continue
                zone = classify(q, ctx.vault_n, ctx.sources)[0]
                if zone != "Z11" or _ancestor_zone(q, ctx.vault_n, ctx.sources)[0]:
                    return s
    return None


def _is_shadowed(name, shadow):
    if "*" in shadow:
        return True
    parts = name.split(".")
    return any(".".join(parts[:i]) in shadow for i in range(1, len(parts) + 1))
_TEMP_FUNCS = {"gettempdir", "gettempdirb", "mkdtemp", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile",
               "TemporaryFile", "SpooledTemporaryFile"}
_ENV_DIRS = {"TEMP", "TMP", "APPDATA", "LOCALAPPDATA"}
_PATH_CTORS = {"Path", "PurePath", "PosixPath", "WindowsPath", "PureWindowsPath", "PurePosixPath", "str", "join",
               "abspath", "normpath", "realpath", "fspath"}
_SAME_PATH_METHODS = {"resolve", "absolute", "expanduser", "joinpath"}
_IDENT_CH = re.compile(r"[\w.]")


def _dotted(node):
    import ast
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _eval_path(node, e, depth=0):
    """運算式算得出的路徑字串；算不出回 None（第 9 節：字面、Path／join／ /、tempfile、環境變數、家目錄、cwd、sys.argv、
    一層名字、.py 的 __file__）。e 是 _Eval；被蓋掉的名字、改過的環境變數與 sys.argv 都算不出（裁定 9）。"""
    import ast
    names, base, argw = e.names, e.base, e.argw

    def ev(n):
        return _eval_path(n, e, depth)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return None if _INTERP_MARK.search(node.value) else node.value
    if isinstance(node, ast.Name):
        if node.id == "__file__":  # 裁定 9-5：.py 用腳本實際位置；-c 沒有
            return None if "__file__" in e.shadow else e.script_file
        if depth < _NAME_DEPTH and node.id in names:  # 裁定 10-4：多追幾層（目標檔 = 目標夾 / …、目標夾 = Path(__file__)…）
            key = (node.id, depth)
            if key not in e.memo:
                e.memo[key] = _eval_path(names[node.id], e, depth + 1)
            return e.memo[key]
        return None
    if isinstance(node, ast.Attribute) and node.attr == "parent":  # Path(x).parent
        inner = ev(node.value)
        return os.path.dirname(inner.rstrip("/\\")) if inner else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        left, right = ev(node.left), ev(node.right)
        if left is None or right is None:
            return None
        return os.path.join(left, right) if isinstance(node.op, ast.Div) else left + right
    if isinstance(node, ast.Subscript):
        name = _dotted(node.value)
        key = node.slice
        if name == "os.environ" and isinstance(key, ast.Constant) and str(key.value).upper() in _ENV_DIRS:
            return None if e.env_tainted or _is_shadowed(name, e.shadow) else os.environ.get(str(key.value).upper())
        if name == "sys.argv" and isinstance(key, ast.Constant) and isinstance(key.value, int) and key.value >= 1:
            if e.argv_changed or _is_shadowed(name, e.shadow):
                return None
            return argw[key.value - 1] if argw is not None and len(argw) >= key.value else None
        return None
    if not isinstance(node, ast.Call) or node.keywords and not node.args and not isinstance(node.func, ast.Attribute):
        return None
    func = node.func
    name = _dotted(func) or ""
    last = name.rsplit(".", 1)[-1] if name else (func.attr if isinstance(func, ast.Attribute) else "")
    if name and _is_shadowed(name, e.shadow):
        return None  # 腳本自己 def、lambda、賦值、import as 蓋掉的（裁定 9-3）
    if name in ("open", "io.open", "os.open", "codecs.open"):  # open(p, …).write()／.truncate()：目標是 p
        return ev(node.args[0]) if node.args else None
    if name.startswith("tempfile.") and last in _TEMP_FUNCS or name in _TEMP_FUNCS:
        if last != "gettempdir" and (node.keywords or len(node.args) >= 3 or last in ("TemporaryFile",) and node.args):
            return None  # dir= 指定了位置（review 9-4）
        if e.env_tainted:
            return None  # 裁定 9-2
        import tempfile
        return tempfile.gettempdir() if last in ("gettempdir", "gettempdirb") else os.path.join(tempfile.gettempdir(), _MK_MARK)
    if last == "home" and name.endswith(("Path.home",)):
        return None if e.env_tainted else os.path.expanduser("~")
    if name in ("Path.cwd", "pathlib.Path.cwd", "os.getcwd"):
        return base
    if name in ("os.getenv", "os.environ.get"):
        key = node.args[0] if node.args else None
        if isinstance(key, ast.Constant) and str(key.value).upper() in _ENV_DIRS and not e.env_tainted:
            return os.environ.get(str(key.value).upper())
        return None
    if name == "os.path.dirname":
        got = ev(node.args[0]) if node.args else None
        return os.path.dirname(got) if got else None
    if last == "expanduser" and isinstance(func, ast.Attribute) and name.startswith("os.path"):
        got = ev(node.args[0]) if node.args else None
        if got is not None and got.startswith("~") and e.env_tainted:
            return None
        return os.path.expanduser(got) if got is not None and got.startswith("~") else None
    if isinstance(func, ast.Attribute) and not name.startswith(("os.", "Path", "pathlib")) and func.attr in _SAME_PATH_METHODS:
        inner = ev(func.value)  # Path(x).resolve()、(…).joinpath("a")
        if inner is None:
            return None
        if func.attr == "expanduser":
            return None if e.env_tainted and inner.startswith("~") else os.path.expanduser(inner)
        if func.attr == "joinpath":
            parts = [ev(a) for a in node.args]
            return None if any(x is None for x in parts) else os.path.join(inner, *parts)
        return inner
    if last in _PATH_CTORS and not node.keywords:
        parts = [ev(a) for a in node.args]
        if any(x is None for x in parts):
            return None
        if not parts:
            return base if last in ("Path", "PurePath") else None
        return os.path.join(*parts)
    return None


def _assignments(code):
    """同一段程式碼裡只賦值一次的 名字 = 運算式（第 9 節）；剖析不了、或有 exec、globals().update、import * 這類
    看不到的重綁（review 10-H2）回 {}。"""
    import ast
    if _REBIND.search(code):
        return {}
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    seen, out = {}, {}

    def bump(name, k=1):
        seen[name] = seen.get(name, 0) + k
    for n in ast.walk(tree):  # 每個會綁定名字的地方都算一次（:=、for、with、推導式、import as、except as、參數、del）
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bump(n.id)
        elif isinstance(n, ast.alias):
            bump((n.asname or n.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bump(n.name)
        elif isinstance(n, ast.arg):
            bump(n.arg)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            for x in n.names:
                bump(x, 2)
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
            bump(n.target.id)
        elif type(n).__name__ in ("MatchAs", "MatchStar") and getattr(n, "name", None):
            bump(n.name)
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            out[n.targets[0].id] = n.value
    return {k: v for k, v in out.items() if seen.get(k) == 1}


def _receiver(code, end):
    """code[:end] 結尾的運算式（.write_text( 前面那個）：往回配括號，接著吃名字與點。"""
    i = end
    while i > 0:
        ch = code[i - 1]
        if ch in ")]":
            depth, j = 0, i - 1
            while j >= 0:
                if code[j] in ")]":
                    depth += 1
                elif code[j] in "([":
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            if j < 0:
                return None
            i = j
        elif _IDENT_CH.match(ch):
            i -= 1
        else:
            break
    return code[i:end] or None


def _positional(code, at):
    """code[at] 是左括號之後：頂層的位置參數（關鍵字參數去掉）；括號沒收回 None。"""
    args, _end = cmdparse._call_args(code, at)
    if args is None:
        return None
    return [a for a in args if not re.match(r"^\*|^\w+\s*=(?!=)", a)]


def _call_targets(code, m):
    """一個寫入呼叫的目標運算式（字串）清單；看不出目標回 [None]（第 9 節、裁定 5）。"""
    text = m.group(0)
    low = text.lower()
    if low.startswith(".replace("):  # Path.replace(dst)：來源被搬走、目的地被蓋掉，兩個都看（review 9-2）
        args = _positional(code, m.end())
        if args and len(args) >= 2:  # 兩個參數還算毀檔的是 os 的別名（nt.replace、__import__('os').replace…，裁定 9-4）
            return args[:2]
        return [_receiver(code, m.start()), args[0] if args else None]
    if low.startswith(".open") or low.startswith(".") and low.endswith("("):  # .open('w') .unlink( …：接收者（review 9-1）
        return [_receiver(code, m.start())]
    if low in (".write_text", ".write_bytes"):
        return [_receiver(code, m.start())]
    if low.startswith("mode"):  # open(p, mode='w')：命中的是 mode=，目標是包著它那個呼叫的第一個參數
        paren, depth = m.start() - 1, 0
        while paren >= 0 and not (code[paren] == "(" and depth == 0):
            depth += {")": 1, "(": -1}.get(code[paren], 0)
            paren -= 1
        if paren < 0:
            return [None]
        if code[:paren].rstrip().endswith(".open"):
            return [_receiver(code, code.rfind(".open", 0, paren))]
    else:
        paren = code.find("(", m.start())
    if paren < 0 or code[m.end():paren].strip() not in ("",) and not low.endswith("("):
        return [None]
    args = _positional(code, paren + 1)
    if not args:
        return [None]
    if _COPY_LIKE.search(low):  # 裁定 5：copy* 不刪來源，只看第二個（fs.cp、copyFile、FileUtils.cp 同，review 9-2）
        return [args[1] if len(args) > 1 else None]
    if low.startswith("os.replace"):  # 裁定 5：replace 兩個都看（來源被搬走）
        return args[:2] if len(args) >= 2 else [None]
    return [args[0]]


def _target_path(raw, e):
    """目標運算式算出的正規化路徑；算不出、mkdtemp()／mkstemp() 之後接 ..（裁定 9-3）回 None。"""
    import ast
    if raw is None:
        return None
    try:
        got = _eval_path(ast.parse(raw.strip(), mode="eval").body, e)
    except (SyntaxError, ValueError, RecursionError):
        return None
    if got is None:
        return None
    if _MK_MARK in got:
        if ".." in re.split(r"[\\/]+", got):
            return None
        got = got.replace(_MK_MARK, "mk")
    return _norm_py(got, e.base)


_REMOVES = re.compile(r"rmtree|rmdir|removedirs|remove|unlink|replace|truncate|delete|\brm\b|\bfs\.rm|rmsync", re.IGNORECASE)


def _target_zone(raw, e, ctx, destroy=True):
    """一個目標：回 "outside"｜"inside"｜"unknown"。不讀的夾（Z10）當庫外（D-574）。
    destroy：這個呼叫會刪或覆蓋（rmtree、remove、replace…）；複製、寫檔進上層夾不會毀掉庫（review 10-中3）。"""
    return _path_zone(_target_path(raw, e), ctx, destroy)


def _path_zone(p, ctx, destroy=True):
    """已正規化的目標路徑（None＝算不出）：回 "outside"｜"inside"｜"unknown"。"""
    if p is None:
        return "unknown"
    roots = [ctx.vault_n] + [src["root"] for src in ctx.sources.entries]
    if destroy and any(inside(r, p) for r in roots if r):
        return "inside"  # 裁定 10-1：刪或覆蓋的目標是庫或來源夾本身、或它們的上層（rmtree('..')、rmtree(dirname(dirname(__file__)))）
    zone = classify(p, ctx.vault_n, ctx.sources)[0]
    if zone == "Z10b":  # 含不讀夾的夾本身：整夾刪、整夾換照擋；複製或寫一個新檔進去不是寫進不讀夾
        return "inside" if destroy else "outside"
    if zone == "Z10":
        return "outside"
    if zone == "Z11" and not _ancestor_zone(p, ctx.vault_n, ctx.sources)[0]:
        return "outside"
    return "inside"


def _line_of(code, pos):
    n = code.count("\n", 0, pos) + 1
    lines = code.splitlines() or [""]
    return LINE_TAIL.format(n=n, line=lines[min(n, len(lines)) - 1].strip()[:80])


def _excluded_literal(snip, base, ctx, targets):
    """程式碼裡有字面路徑落在不讀的夾、又不是寫入目標的一部分（review 9-8：讀不讀的夾照擋）：回 (pos, zone, alias) 或 None。"""
    for m in _STR_LIT.finditer(snip):
        lit = m.group(2)
        if not lit or _INTERP_MARK.search(lit):
            continue
        q = _norm_py(lit, base)
        if q is None:
            continue
        zone, alias = classify(q, ctx.vault_n, ctx.sources)
        if zone in ("Z10", "Z10b") and not any(t == q or t.startswith(q.rstrip("/") + "/") for t in targets):
            return m.start(), zone, alias
    return None


def _env_values(text, base, ctx):
    """指令或程式碼把暫存夾、家目錄的環境變數（或 tempfile.tempdir）改成的字面值裡，有落在庫裡或來源的（裁定 9-2）：回 True。"""
    for m in _TMPENV_VALUE.finditer(text):
        val = m.group(1) or m.group(2)
        if m.group(2) and (re.search(r"[\[\](]", val) or not re.search(r"[/\\:]", val)):
            val = None  # 沒引號的只認長得像路徑的（sys.argv[1] 這種是程式，判不出來）
        q = _norm(val, base) if val and not _INTERP_MARK.search(val) else None
        if q is not None:
            zone = classify(q, ctx.vault_n, ctx.sources)[0]
            if zone != "Z11" or _ancestor_zone(q, ctx.vault_n, ctx.sources)[0]:
                return True
    return False


# 字串裡的特殊 Windows 路徑寫法（\\?\、\\.\、C$、8.3 短名）、junction：ast 白名單看不到，照舊整支回改之前（review 11）
_ODD_PATH = re.compile(r"mklink|junction|\\\\\?|\\\\\.\\|\b[A-Za-z]\$|~\d")


# 裁定 14-1：放寬只認這些呼叫（逐一列名）；不在表上的呼叫一出現就整支回改之前的判法
_WL_MODS = {"os", "os.path", "pathlib", "json", "csv", "datetime", "time", "tempfile", "shutil", "sys"}
_WL_BUILTINS = {"open", "print", "len", "range", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "sorted",
                "enumerate", "zip", "min", "max", "sum", "round", "isinstance", "Path"}
_WL_MODULE_CALLS = {
    "pathlib.Path", "os.path.join", "os.path.dirname", "os.path.abspath", "os.path.basename", "os.path.exists",
    "os.path.isdir", "os.path.isfile", "os.path.splitext", "os.path.expanduser", "os.makedirs", "os.listdir",
    "os.getcwd", "os.getenv", "os.environ.get", "json.dump", "json.dumps", "json.load", "json.loads", "csv.writer",
    "csv.reader", "csv.DictWriter", "csv.DictReader", "datetime.datetime.now", "datetime.datetime.today",
    "datetime.date.today", "datetime.now", "datetime.today", "date.today", "time.time", "time.sleep",
    "tempfile.gettempdir", "tempfile.mkdtemp", "shutil.copy", "shutil.copy2", "shutil.copyfile", "sys.exit",
    "pathlib.Path.home"}  # 裁定 15-3
_WL_METHODS = {"exists", "is_file", "is_dir", "mkdir", "write_text", "write_bytes", "read_text", "read_bytes", "joinpath",
               "resolve", "iterdir", "glob", "with_suffix", "open", "writerow", "writerows", "writeheader", "strftime",
               "isoformat", "write", "read", "readlines", "close", "strip", "split", "join", "lower", "upper",
               "startswith", "endswith", "replace", "append", "extend", "items", "keys", "values", "get"}


def _whitelist_miss(code):
    """裁定 12、14：整支用 ast 白名單檢查；全部節點都在白名單內回 None，否則回第一個不在的位置（字元）。
    剖析不了也算不在。呼叫只認 _WL_BUILTINS、_WL_MODULE_CALLS、_WL_METHODS 與這支自己 def 的函式。"""
    import ast
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return 0
    lines = code.split("\n")

    def at(n):  # col_offset 是 UTF-8 位元組數，換成字元數
        ln = getattr(n, "lineno", 1)
        col = len(lines[ln - 1].encode("utf-8")[:getattr(n, "col_offset", 0)].decode("utf-8", "ignore")) \
            if ln - 1 < len(lines) else 0
        return sum(len(x) + 1 for x in lines[:ln - 1]) + col

    parent = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    modules = {}  # 綁到的名字 → 模組或模組裡的名字（json、os、Path → pathlib.Path、date → datetime.date）
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                modules[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                modules[a.asname or a.name] = f"{n.module}.{a.name}"
    own = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}

    def dotted(f):  # 呼叫的全名：模組開頭的回 "os.path.join"，物件方法回 None
        parts = []
        while isinstance(f, ast.Attribute):
            parts.append(f.attr)
            f = f.value
        if isinstance(f, ast.Name) and f.id in modules:
            return ".".join([modules[f.id]] + parts[::-1])
        return None

    ok_stmt = (ast.Module, ast.Import, ast.ImportFrom, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.FunctionDef, ast.If,
               ast.For, ast.While, ast.With, ast.Try, ast.ExceptHandler, ast.Return, ast.Expr, ast.Pass, ast.Break,
               ast.Continue, ast.Raise, ast.Assert, ast.withitem, ast.alias, ast.arguments, ast.arg, ast.keyword,
               ast.comprehension, ast.expr_context, ast.operator, ast.boolop, ast.unaryop, ast.cmpop)
    ok_expr = (ast.Constant, ast.JoinedStr, ast.FormattedValue, ast.Name, ast.Attribute, ast.Call, ast.BinOp, ast.BoolOp,
               ast.UnaryOp, ast.Compare, ast.IfExp, ast.Subscript, ast.Slice, ast.List, ast.Tuple, ast.Set, ast.Dict,
               ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Starred)

    def simple_target(t):
        return isinstance(t, ast.Name) or (isinstance(t, (ast.Tuple, ast.List)) and all(simple_target(x) for x in t.elts))

    for n in ast.walk(tree):
        if not isinstance(n, ok_stmt + ok_expr) and not type(n).__name__ == "TryStar":
            return at(n)  # lambda、class、global、del、match、async、yield、:= …
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            if isinstance(n, ast.ImportFrom) and (n.level or any(a.name == "*" for a in n.names)):
                return at(n)
            if any(m not in _WL_MODS for m in mods):
                return at(n)  # import 會跑模組的程式：只准呼叫表用得到的模組
        elif isinstance(n, ast.Assign) and not all(simple_target(t) for t in n.targets):
            return at(n)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign)) and not isinstance(n.target, ast.Name):
            return at(n)
        elif isinstance(n, (ast.For, ast.comprehension)) and not simple_target(n.target):
            return at(n)
        elif isinstance(n, ast.withitem) and n.optional_vars is not None and not simple_target(n.optional_vars):
            return at(n)
        elif isinstance(n, ast.FunctionDef) and n.decorator_list:
            return at(n)
        elif isinstance(n, ast.Attribute) and n.attr.startswith(("_", "f_", "tb_", "co_", "gi_", "cr_")):
            return at(n)
        elif isinstance(n, ast.Name) and n.id.startswith("__") and n.id not in ("__file__", "__name__"):
            return at(n)
        elif isinstance(n, ast.Name) and n.id in modules and not (
                isinstance(parent.get(n), ast.Attribute) and parent[n].value is n) and not (
                isinstance(parent.get(n), ast.Call) and parent[n].func is n):
            return at(n)  # 模組或 import 的名字當值傳（x = os、f(shutil)、key=remove）：之後的用法管不到
        elif isinstance(n, ast.Attribute) and dotted(n) and dotted(n) not in ("sys.argv", "os.environ") and \
                not (isinstance(parent.get(n), ast.Attribute) and parent[n].value is n) and \
                not (isinstance(parent.get(n), ast.Call) and parent[n].func is n):
            return at(n)  # 模組屬性當值（w = shutil.copy2、key=os.makedirs、x = shutil.os）（review 14）
        elif isinstance(n, (ast.Name, ast.arg)) and (n.id if isinstance(n, ast.Name) else n.arg) in own and \
                not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)):
            return at(n)  # 自己 def 的名字又被賦值、當參數名、當 for 變數：呼叫它不一定是那個函式（review 14）
        elif isinstance(n, ast.Attribute) and dotted(n) == "sys.argv" and not (
                isinstance(parent.get(n), ast.Subscript) and parent[n].value is n and isinstance(parent[n].ctx, ast.Load)):
            return at(n)  # sys.argv 只准 [...] 取值
        elif isinstance(n, ast.Attribute) and dotted(n) == "os.environ" and not (
                isinstance(parent.get(n), ast.Subscript) and isinstance(parent[n].ctx, ast.Load) or
                isinstance(parent.get(n), ast.Attribute) and parent[n].attr == "get"):
            return at(n)  # os.environ 只准讀
        elif isinstance(n, ast.keyword) and n.arg is None:
            return at(n)  # f(**d)
        elif isinstance(n, ast.Dict) and any(k is None for k in n.keys):
            return at(n)  # {**d}
        elif isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                full = modules.get(f.id)
                ok = (f.id in _WL_BUILTINS and f.id not in modules) or f.id in own or full in _WL_MODULE_CALLS
            elif isinstance(f, ast.Attribute):
                full = dotted(f)
                ok = full in _WL_MODULE_CALLS if full else f.attr in _WL_METHODS
            else:
                ok = False  # f()()、x[0]()
            if not ok:
                return at(n)  # 不在呼叫表上（format、getattr、chdir、Formatter…）
            if full == "tempfile.mkdtemp" and (n.args or n.keywords):
                return at(n)  # mkdtemp 只准無參數
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
            if name == "open":
                extra = n.args if isinstance(f, ast.Attribute) else n.args[1:]  # p.open("w") 的 mode 在第一個
                if not all(isinstance(a, ast.Constant) for a in extra) or any(k.arg == "opener" for k in n.keywords) or \
                        not all(isinstance(k.value, ast.Constant) for k in n.keywords if k.arg == "mode"):
                    return at(n)  # mode 不是字面（12-2）、opener=；encoding=ENC 這類照放
    # 蓋掉名字：任何綁名字的地方綁到 import 進來的名字或表上的內建（12-3）
    for n in ast.walk(tree):
        bound = (n.name if isinstance(n, (ast.FunctionDef, ast.ExceptHandler)) else
                 n.arg if isinstance(n, ast.arg) else
                 n.id if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) else None)
        if bound and (bound in modules or bound in _WL_BUILTINS):
            return at(n)
    return None


# 白名單裡會寫檔的呼叫名：名字一定照字面出現在原文（註解只會多中、不會少中），先篩掉不用剖析的
_AST_WRITE_NAMES = re.compile(r"open|write_text|write_bytes|copy|mkdir|makedirs")


def _ast_write_verdict(code, base, ctx, argw, script_file=None):
    """裁定 15：放寬模式下，寫入目標只從 ast 節點求值（不從原文切參數）。回 (決定, 位置)：
    "deny"（算得出寫進庫或來源）｜UNKNOWN_WRITE_DECISION（有一個算不出來）｜"pass"。
    目標式子只准用 15-2 那張表的元素；有一處不在表上就算不出來。"""
    import ast
    import tempfile
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return UNKNOWN_WRITE_DECISION, 0
    lines = code.split("\n")

    def at(n):
        ln = getattr(n, "lineno", 1)
        col = len(lines[ln - 1].encode("utf-8")[:getattr(n, "col_offset", 0)].decode("utf-8", "ignore")) \
            if ln - 1 < len(lines) else 0
        return sum(len(x) + 1 for x in lines[:ln - 1]) + col

    modules = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                modules[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                modules[a.asname or a.name] = f"{n.module}.{a.name}"
    binds, values = {}, {}  # 名字綁了幾次；只綁一次、而且是 名字 = 式子 的才算得出
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            binds[n.id] = binds.get(n.id, 0) + 1
        elif isinstance(n, ast.arg):
            binds[n.arg] = binds.get(n.arg, 0) + 2  # 參數：值看呼叫的人，同名的模組層變數也不算（review 15-1）
        elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            values[n.targets[0].id] = n.value

    def full(f):
        parts = []
        while isinstance(f, ast.Attribute):
            parts.append(f.attr)
            f = f.value
        if isinstance(f, ast.Name) and f.id in modules:
            return ".".join([modules[f.id]] + parts[::-1])
        return None

    def ev(n, depth=0):
        """15-2 那張表：字面、f-string、名字、+、/、Path()、os.path.join／dirname／abspath／expanduser、.parent、
        .resolve()、.joinpath、.with_suffix、gettempdir()、mkdtemp()、Path.home()、__file__、sys.argv[N]、環境變數讀。"""
        if depth > 12:
            return None
        if isinstance(n, ast.Constant):
            return n.value if isinstance(n.value, str) else None
        if isinstance(n, ast.JoinedStr):
            out = []
            for v in n.values:
                if isinstance(v, ast.Constant):
                    out.append(str(v.value))
                elif isinstance(v, ast.FormattedValue) and v.conversion == -1 and v.format_spec is None:
                    got = ev(v.value, depth + 1)
                    if got is None:
                        return None
                    out.append(got)
                else:
                    return None
            return "".join(out)
        if isinstance(n, ast.Name):
            if n.id == "__file__":
                return script_file if binds.get("__file__", 0) == 0 else None
            if binds.get(n.id) == 1 and n.id in values:
                return ev(values[n.id], depth + 1)
            return None
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Div)):
            left, right = ev(n.left, depth + 1), ev(n.right, depth + 1)
            if left is None or right is None:
                return None
            return os.path.join(left, right) if isinstance(n.op, ast.Div) else left + right
        if isinstance(n, ast.Attribute) and n.attr == "parent":
            got = ev(n.value, depth + 1)
            if got is None:
                return None
            s = got.rstrip("/\\") or got
            if re.fullmatch(r"[A-Za-z]:", s) or s in ("/", "\\"):
                return s + ("/" if s.endswith(":") else "")  # 根目錄的 parent 是自己（review 15-4）
            return os.path.dirname(s) or "."
        if isinstance(n, ast.Subscript) and full(n.value) == "sys.argv":
            key = n.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, int) and key.value >= 1 and argw is not None:
                return argw[key.value - 1] if len(argw) >= key.value else None
            return None
        if not isinstance(n, ast.Call) or any(k.arg is None for k in n.keywords):
            return None
        name = full(n.func)
        if name is None and isinstance(n.func, ast.Attribute):  # 方法：接收者要算得出
            meth, recv = n.func.attr, ev(n.func.value, depth + 1)
            if recv is None or n.keywords:
                return None
            args = [ev(a, depth + 1) for a in n.args]
            if any(a is None for a in args):
                return None
            if meth == "resolve" and not args:
                return os.path.abspath(_norm_py(recv, base) or recv) if base or os.path.isabs(recv) else None
            if meth == "joinpath":
                return os.path.join(recv, *args)
            if meth == "with_suffix" and len(args) == 1:
                return os.path.splitext(recv)[0] + args[0]
            return None
        if n.keywords and name not in ("os.getenv", "os.environ.get"):
            return None
        args = [ev(a, depth + 1) for a in n.args]
        if name in ("tempfile.gettempdir",) and not n.args:
            return tempfile.gettempdir()
        if name == "tempfile.mkdtemp" and not n.args:
            return os.path.join(tempfile.gettempdir(), _MK_MARK)
        if name == "pathlib.Path.home" and not n.args:
            return os.path.expanduser("~")
        if name in ("os.getenv", "os.environ.get") and n.args and isinstance(n.args[0], ast.Constant) and \
                str(n.args[0].value).upper() in _ENV_DIRS and len(n.args) == 1 and not n.keywords:
            return os.environ.get(str(n.args[0].value).upper())
        if any(a is None for a in args):
            return None
        if name == "pathlib.Path":
            return os.path.join(*args) if args else "."
        if name == "os.path.join" and args:
            return os.path.join(*args)
        if name in ("os.path.dirname", "os.path.abspath", "os.path.expanduser") and len(args) == 1:
            if name == "os.path.dirname":
                return os.path.dirname(args[0])
            if name == "os.path.expanduser":
                return os.path.expanduser(args[0])
            return _norm_py(args[0], base)
        return None  # str.replace、split、切片、其他呼叫：算不出來（15-2）

    def finish(got):
        if got is None:
            return None
        if _MK_MARK in got:
            if ".." in re.split(r"[\\/]+", got):
                return None
            got = got.replace(_MK_MARK, "mk")
        return _norm_py(got, base)

    targets = []  # (目標節點, 呼叫節點)
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = full(f)
        if any(isinstance(a, ast.Starred) for a in n.args):
            targets.append((None, n))  # f(*a)：參數看不到（review 15-3）
            continue
        if name is None and isinstance(f, ast.Attribute) and f.attr in ("replace", "rename") and len(n.args) == 1:
            targets.extend([(f.value, n), (n.args[0], n)])  # Path.replace(dst)：搬移，兩頭都算（str.replace 是兩個參數）
            continue
        if isinstance(f, ast.Name) and f.id == "open":
            mode = n.args[1] if len(n.args) > 1 else next((k.value for k in n.keywords if k.arg == "mode"), None)
            mode = mode.value if isinstance(mode, ast.Constant) else ("r" if mode is None else "w")
            if set(str(mode)) & set("wax+"):
                tgt = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "file"), None)
                targets.append((tgt, n))
        elif name in ("shutil.copy", "shutil.copy2", "shutil.copyfile"):
            targets.append((n.args[1] if len(n.args) > 1 else None, n))
        elif name == "os.makedirs":
            targets.append((n.args[0] if n.args else None, n))
        elif name is None and isinstance(f, ast.Attribute) and f.attr in ("write_text", "write_bytes", "mkdir"):
            targets.append((f.value, n))
        elif name is None and isinstance(f, ast.Attribute) and f.attr == "open":
            mode = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "mode"), None)
            mode = mode.value if isinstance(mode, ast.Constant) else ("r" if mode is None else "w")
            if set(str(mode)) & set("wax+"):
                targets.append((f.value, n))
    unknown = None
    for tgt, call in sorted(targets, key=lambda t: (t[1].lineno, t[1].col_offset)):
        zone = _path_zone(finish(ev(tgt)) if tgt is not None else None, ctx, destroy=False)
        if zone == "inside":
            return "deny", at(call)
        if zone == "unknown" and unknown is None:
            unknown = at(call)
    return (UNKNOWN_WRITE_DECISION, unknown) if unknown is not None else ("pass", None)


def _literal_inside(code, base, ctx):
    """程式碼裡有絕對路徑字面落在庫或來源（不讀夾不算）：回它的位置，沒有回 None。"""
    for m in re.finditer(r"""(['"])(.*?)\1""", code):
        s = m.group(2)
        if not cmdparse._ABS_START.match(s) or _INTERP_MARK.search(s):
            continue
        q = _norm(s, base)
        if q is not None and classify(q, ctx.vault_n, ctx.sources)[0] not in ("Z11", "Z10", "Z10b"):
            return m.start()
    return None


def _strict_at(snip, base, ctx, script_file=None):
    """裁定 11：這段程式碼要不要整支回改之前的判法（第 9 節的放寬不套）。要的話回那一行的位置，不用回 None。
    刪、覆蓋、搬、改名的呼叫（裁定 11-1）；內省字（11-2）；裁定 10-2 的改過（含指令前綴改環境變數、自家模組、換目錄、
    os 當值用）；Python 剖析不了的。"""
    for m in cmdparse.DESTRUCTIVE_CODE.finditer(snip):
        if _REMOVES.search(m.group(0)) and not _COPY_LIKE.search(m.group(0)):
            return m.start()
    hit = _CHDIR.search(snip) or _ODD_PATH.search(snip)  # 裁定 12：內省字、改環境變數、改 argv 改由 ast 白名單與 _taint 管
    if hit:
        return hit.start()
    first = cmdparse.DESTRUCTIVE_CODE.search(snip)
    pos = first.start() if first else 0
    if _TMPENV_SET.search(ctx.command or "") or _cd_unsure(ctx.command or "", ctx.tool):
        return pos  # 指令前綴改環境變數；cd 不在第一段第一個字、或接的不是 && 或換行（裁定 14-2）
    taint = _taint(snip)
    if taint is None or taint.changed or taint.os_value or _local_imports(snip, script_file, base):
        return pos
    return None


def _code_write_verdict(snip, base, ctx, argw, script_file=None):
    """第 9 節：回 (決定, 那一行的「第 N 行：…」, 不讀夾讀取時的 (zone, alias))。決定是 "deny"｜"excluded"｜
    UNKNOWN_WRITE_DECISION｜"pass"；寫進庫或來源優先擋（同一段有判不出來的也擋）。"""
    # 程式裡改環境變數由 ast 白名單（不准屬性、下標賦值）與 _taint 管；字面比對 home = 會誤中一般變數（裁定 12 AI 樣本）
    env_set = (_whitelist_miss(snip) is not None and _TMPENV_SET.search(snip)) or _TMPENV_SET.search(ctx.command or "")
    if env_set and (_env_values(snip, base, ctx) or _env_values(ctx.command or "", base, ctx)):
        pos = _TMPENV_SET.search(snip).start() if _TMPENV_SET.search(snip) else 0
        return "deny", _line_of(snip, pos), None  # 暫存夾、家目錄被改成庫裡或來源的夾（裁定 9-2）
    taint = _taint(snip)  # 裁定 10-2：反向判斷
    if taint is not None and taint.changed:
        hit = _env_literal_in(taint.statements, base, ctx)
        if hit is not None:
            lines = snip.split("\n")
            return "deny", _line_of(snip, sum(len(x) + 1 for x in lines[:hit.lineno - 1])), None
    changed = taint is not None and taint.changed
    if _local_imports(snip, script_file, base):
        changed = True  # 同夾或 cwd 的自家模組 import 時就能改環境變數、換目錄（review 10-H4）
        base = None
    if _CHDIR.search(snip) or (taint is not None and taint.os_value):
        base = None  # 程式裡換了目錄（含 getattr(os, …) 這種看不到的）：相對路徑、Path.cwd() 都算不出來（review 9-3、10-中）
    if argw and script_file:  # 命令列有旗標時 sys.argv 的位置對不上（review 10-H3）
        at = (ctx.command or "").find(os.path.basename(script_file))
        if at >= 0 and re.search(r"\s-", ctx.command[at:]):
            argw = None
    shadow = _shadowed(snip)
    if changed:
        shadow |= {"os.path", "tempfile", "sys.argv", "os.environ"}
    e = _Eval(_assignments(snip), base, argw, shadow, bool(env_set) or changed, bool(_ARGV_SET.search(snip)) or changed,
              script_file.replace("\\", "/") if script_file else None)
    unknown, targets = None, []
    for m in cmdparse.DESTRUCTIVE_CODE.finditer(snip):
        zones = []
        for raw in _call_targets(snip, m):
            zones.append(_target_zone(raw, e, ctx, bool(_REMOVES.search(m.group(0))) and not _COPY_LIKE.search(m.group(0))))
            p = _target_path(raw, e)
            if p is not None:
                targets.append(p)
        if "inside" in zones:
            return "deny", _line_of(snip, m.start()), None
        if "unknown" in zones and unknown is None:
            unknown = _line_of(snip, m.start())
    hit = _excluded_literal(snip, base, ctx, targets)
    if hit is not None:
        return "excluded", _line_of(snip, hit[0]), hit[1:]
    if unknown is not None:
        return UNKNOWN_WRITE_DECISION, unknown, None
    return "pass", "", None


_INLINE_CODE_FLAG = re.compile(r"\s-(?:[a-z]*[cep]|-eval|-print|command)\b", re.IGNORECASE)  # -c、-e、-pe、-Ic、--eval…


def _cd_then_run(info, vault_n=None, sources=None):
    """裁定 6：整句只有切目錄與直譯器跑程式（python x.py、node -e …；殼包裝不算），沒有別的段。
    裁定 7：寫在指令裡的程式碼（-c、-e）有相對路徑字面、接上那段的 cwd 落在不讀的夾（Z10）就不算。"""
    stages = info["stages"]
    runs = [p for p in stages if (p["verb"] or "").lower() not in cmdparse._CD | {"push-location"}]
    if not (bool(runs) and len(runs) < len(stages) and all(
            p.get("runs") in cmdparse.INTERPRETERS and p.get("runs") not in cmdparse.SHELL_WRAPPERS and not p.get("redirect")
            for p in runs)):
        return False
    if sources is None:
        return False
    for p in runs:
        text, base = p.get("text", ""), p.get("base")
        if base is None or classify(base, vault_n, sources)[0] not in ("Z11", "Z10b"):
            return False  # 裁定 9-1：只給 cd 到庫外、含不讀夾的上一層；cd 進知識庫或來源夾照舊判
        if base is None or not _INLINE_CODE_FLAG.search(text):  # 只看寫在指令裡的（-c、-e）；.py 腳本照裁定 6 放行
            continue
        if classify(base, vault_n, sources)[0] == "Z10b":
            return False  # review 9-7：寫在指令裡的程式在含不讀夾的夾跑，glob('*/*')、listdir 沒有路徑字面也讀得到，照擋
        for lit in _REL_PATH_IN_CODE.findall(text):
            q = _norm_py(lit, base)
            if q is not None and classify(q, vault_n, sources)[0] in ("Z10", "Z10b"):
                return False
    return True


def _arg_words(plan, inline, script_path):
    """直譯器命令列上給程式的參數：-c 的程式碼字串之後、或腳本檔之後的詞（旗標不算）。"""
    args = plan["args"]
    rest = []
    if inline:
        for i, w in enumerate(args):
            if w.lower() in cmdparse.CODE_FLAGS and i + 1 < len(args):
                # 程式碼字串裡有 {a,b} 會被拆成好幾個詞（brace 展開）：跟程式碼開頭長段一樣的詞都不是參數
                rest = [x for x in args[i + 1:] if len(os.path.commonprefix([x, inline])) < 20 and x != inline]
                break
    elif script_path:
        for i, w in enumerate(args[1:], 1):
            if not w.startswith("-") and w.lower().endswith(cmdparse.SCRIPT_EXTS):
                rest = args[i + 1:]
                break
    return [w for w in rest if not w.startswith("-")]


def _plugins_dir():
    """Claude Code 裝外掛的夾（realpath、正斜線、原大小寫）：有 CLAUDE_CONFIG_DIR 用它底下的 plugins/，沒有用 ~/.claude/plugins/（D-564）。"""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    base = os.path.expanduser(cfg) if cfg else os.path.join(os.path.expanduser("~"), ".claude")
    return _realpath(os.path.join(base, "plugins")).replace("\\", "/")


def _trusted_roots(ctx):
    """D-564：程式檔放在這些夾裡就不判內容：已裝外掛的夾、這台 env.json 登記的工具夾（willy 自己的在 _script_of 先跳過）。
    都走 realpath（normalize）。
    在知識庫或來源裡、或包住它們的夾不算（env.json 被手改也一樣；kb tools add 本來就拒絕）；
    登記後 realpath 變了的（換成 junction、symlink）也不算（實作疑義 6）。"""
    from kb._lib import env
    roots = [normalize(_plugins_dir(), None)]
    for d in env.tool_dirs(ctx.vault):
        if env.tool_dir_moved(d):
            continue
        try:
            roots.append(normalize(d, None))
        except (OSError, ValueError):
            continue
    return [r for r in dict.fromkeys(roots)
            if classify(r, ctx.vault_n, ctx.sources)[0] == "Z11" and not _ancestor_zone(r, ctx.vault_n, ctx.sources)[0]]


def _script_of(plan, base, ctx):
    """第一個存在的腳本檔參數：回 (路徑或 None, 內容或 None, 狀態 ok｜unread｜trusted｜none)。大小超過 guard_script_max_bytes
    或讀不到是 unread；在信任的夾（_trusted_roots）裡的跳過、找下一個，都沒有別的才回 trusted（內容由呼叫端要時再讀）。
    plugin 自己的腳本照舊一律不看、也不算 trusted（參數帶知識庫的檔也不改判：kb 指令本來就帶，#86 實作疑義 3）。"""
    trusted, roots, own = None, None, normalize(str(plugin_root()), None)
    direct = plan["args"][:1] and plan["args"][0].lower().endswith(cmdparse.SHELL_SCRIPT_EXTS)  # & 'x.ps1'、./x.sh
    for w in plan["args"][0 if direct else 1:]:
        if w.startswith("-") or not w.lower().endswith(cmdparse.SCRIPT_EXTS):
            continue
        p = _norm(w, base)
        if p is None or not _isfile(p) or inside(p, own):
            continue
        if classify(p, ctx.vault_n, ctx.sources)[0] == "Z11":
            roots = _trusted_roots(ctx) if roots is None else roots
            if any(inside(p, r) for r in roots):
                trusted = trusted or p
                continue
        return (p, *_read_script(p, ctx))
    return (trusted, None, "trusted") if trusted else (None, None, "none")


def _read_script(p, ctx):
    """回 (內容或 None, ok｜unread)。殼的腳本字碼看不懂也算 unread。"""
    try:
        if os.path.getsize(disk_case(p)) > config.get(ctx.vault, "guard_script_max_bytes"):
            return None, "unread"
        with open(disk_case(p), "rb") as f:
            text = _decode_script(f.read(), p.lower())
    except OSError:
        return None, "unread"
    return (None, "unread") if text is None else (text.replace("\r\n", "\n").replace("\r", "\n"), "ok")


# 替代字元、NUL（沒 BOM 的 UTF-16）、cp950 沒定義的位元組換出來的字（控制字元與 F8F0～F8FF）
_GARBLED = re.compile("[\0\x80-\x9f\uf8f0-\uf8ff\ufffd]")


def _decode_script(raw, name):
    """腳本檔的位元組解成文字：有 BOM 照 BOM，否則 UTF-8，再不行照這台的字碼（.bat 是主控台的，.ps1 是系統的）。
    殼的腳本看不懂（解不開、_GARBLED）回 None：路徑解錯會跟她的檔對不上、被當成無關（D-620 實跑）。"""
    shell = name.endswith(cmdparse.SHELL_SCRIPT_EXTS)
    local = [] if os.name != "nt" else ["mbcs", "oem"] if name.endswith(".ps1") else ["oem", "mbcs"]
    if raw.startswith(codecs.BOM_UTF8):
        tries = ["utf-8-sig"]
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        tries = ["utf-16"]
    else:
        tries = ["utf-8", *local]
        with contextlib.suppress(UnicodeDecodeError):
            if "\x7f" < max(raw.decode("utf-8"), default="") < "\u0800":  # 中文的 UTF-8 一定更大：是 cp950 兩個位元組剛好也解得開
                tries = [*local, "utf-8"]
    for enc in tries:
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        return None if shell and _GARBLED.search(text) else text
    return None if shell else raw.decode("utf-8", "replace")


def _arg_values(w):
    """一個參數詞可能帶的路徑（寧可多判）：原詞；旗標 -x、--x、/x 去掉開頭的 - 或 /、再去掉旗標字母（-o值、-O值、/out:值）；
    以上每一個再照 , = : @ + 切開的每一片（--x=值、-Path:值、@值、+值、a,值）（review 1、2，測試第 1 輪裁定 10）。"""
    heads = [w]
    if w[:1] in "-/":
        s = w.lstrip("-") if w.startswith("-") else w[1:]
        heads += [s] + [s[k:] for k in (1, 2, 3) if s[:k].isascii() and s[:k].isalpha()]  # -vo值：黏著的短旗標（review 3-5）
    out = []
    for h in heads:
        out += [h] + re.split(r"[,=:@+]", h)
    return [x for x in dict.fromkeys(out) if x]


def _word_touches(w, base, ctx):
    """一個字可能指到知識庫或來源：看不出的（變數、萬用字元、效用 cwd 推不出來）算有；不像路徑的字只有 cwd 底下真的有才算。"""
    if any(c in w for c in "$%`*?[{~"):
        return True
    if not cmdparse._ABS_START.match(w) and not re.search(r"[/\\]|\.[A-Za-z0-9]{1,6}$", w) \
            and (base is None or not _lexists(os.path.join(base, w))):
        return False
    p = _norm(w, base)
    return p is None or classify(p, ctx.vault_n, ctx.sources)[0] != "Z11" or bool(_ancestor_zone(p, ctx.vault_n, ctx.sources)[0])


# 同一句設的環境變數的值：VAR=… 前綴、export／set VAR=…、PowerShell $env:X = …
_ENV_SET = re.compile(r"""(?:^|[\s;&|(])(?:export\s+|set\s+)?[A-Za-z_]\w*=("[^"]*"|'[^']*'|[^\s;&|]*)"""
                      r"""|\$env:\w+\s*=\s*("[^"]*"|'[^']*'|[^\s;&|]+)""", re.IGNORECASE)


def _fed_touch(plan, base, ctx):
    """測試第 1 輪裁定 10：信任的程式從別處拿到碰知識庫的值也照判：同一句設的環境變數、管線前段或 xargs 餵進來的字。
    拿不準就當碰到。"""
    words = [v.strip("\"'") for m in _ENV_SET.finditer(ctx.command) for v in m.groups() if v]
    fed = (plan.get("code") or "").strip()  # 管線前段（echo … | python 工具、… | xargs python 工具）
    if fed:
        words += [t for t, _q, _g, _a in _tokens_q(cmdparse.strip_marks(fed), powershell=ctx.powershell)]
        words += fed.split()  # 沒配對的引號會把後面吞成一個字：照空白再切一次（review 3-4）
    return any(_word_touches(c, base, ctx) for w in words for c in _arg_values(w))


def _args_touch(plan, script_path, base, ctx):
    """D-564：給信任的程式的參數（腳本檔之後的詞，--x=值 的值也算）有沒有可能指到知識庫或來源。看不出的（變數、萬用字元、
    效用 cwd 推不出來）算有；不像路徑的字（--role x 的 x）只有在 cwd 底下真的有那個檔或夾才算。"""
    args = plan["args"]
    start = next((i for i, w in enumerate(args[1:], 1) if not w.startswith("-") and _norm(w, base) == script_path), None)
    if start is None:
        return True
    dirs = _dir_args(plan, start, base, ctx)
    return any(_word_touches(c, base, ctx) for a in args[start + 1:] for c in _arg_values(a)
               if _norm(c, base) not in dirs)


def _dir_args(plan, start, base, ctx):
    """裁定 16（D-564 第 5 點）：信任程式的參數裡解析後是存在的資料夾的（正規化路徑）。不讀夾（Z10）不算，照舊擋。"""
    out = set()
    for a in plan["args"][start + 1:]:
        for c in _arg_values(a):
            if any(ch in c for ch in "$%`*?[{~"):
                continue
            p = _norm(c, base)
            if p is not None and _isdir(p) and classify(p, ctx.vault_n, ctx.sources)[0] != "Z10":
                out.add(p)
    return out


def _trusted_args(info, ctx):
    """裁定 16（D-564 第 5 點）：整句裡被信任的程式那幾段的參數。回 (路徑, 原字, 夾)：路徑與原字不跑憑證那道
    （密碼檔名、裸檔名）；夾不做 folder_scan、不擋「範圍含不讀夾」。知識庫裡的檔由 _interp_check 讀內容判，不讀夾照 Z10 擋。"""
    paths, words, dirs = set(), set(), set()
    other_paths, other_words = set(), set()  # 同一句其他段也用到的（; cat 密碼.txt）照舊走憑證那道
    for plan in info["stages"]:
        base = plan.get("base")
        path, _s, status = _script_of(plan, base, ctx) if plan.get("interp") else (None, None, "none")
        if status != "trusted":
            for c in (c for a in plan["args"] for c in _arg_values(a)):
                other_words.add(c)
                other_paths.add(_norm(c, base))
            other_paths.update((plan.get("own") or []) + (plan.get("redirects") or []) + (plan.get("reads") or []))
            if plan["verb"] not in _CD_VERBS:
                other_paths.add(base)  # 沒帶路徑的段（grep -r x、ls）範圍是效用 cwd（review 4-3）
            continue
        args = plan["args"]
        start = next((i for i, w in enumerate(args[1:], 1) if not w.startswith("-") and _norm(w, base) == path), None)
        if start is None:
            continue
        dirs |= _dir_args(plan, start, base, ctx)
        for c in (c for a in args[start + 1:] for c in _arg_values(a)):
            words.add(c)
            p = _norm(c, base) if not any(ch in c for ch in "$%`*?[{~") else None
            if p is not None:
                paths.add(p)
        paths.update((plan.get("own") or []) + (plan.get("reads") or []))  # 這段抽出的路徑（含反斜線的另一種讀法）
        other_paths.update((plan.get("redirects") or []))  # 信任程式那段的導向目標（> 密碼.txt）不算它的參數
    other_paths.update(info.get("implicit_dirs") or [])  # 隱含的範圍（grep -r、cat *）照舊走訪
    multi = sum(1 for pl in info["stages"] if pl["verb"] not in _CD_VERBS) > 1
    # 裸檔名那道只記第一個字：句子不只信任程式這一段時不略過（review 4-1）
    return paths - other_paths, set() if multi else words - other_words, dirs - other_paths


def _code_arg(plan):
    """殼與直譯器的 -c、-e、-Command 後面的程式碼字串（cmd 的 /c、/k 後面全部）；沒有回 ''。"""
    args = plan["args"]
    for i, w in enumerate(args):
        doubled = w.lower() in ("//c", "//k") and args[i + 1:i + 2] not in ([], ["start"])  # Git Bash 裡的 /c；start 走開檔那段
        if doubled or (w.lower() in cmdparse.CODE_FLAGS and i + 1 < len(args)):
            if doubled or w.lower() in ("/c", "/k"):  # cmd 的 /c 後面是整句指令：有空白的詞（路徑）要把引號補回去，不然拆成兩個詞看不出目標
                rest = args[i + 1:]
                if len(rest) == 1:  # cmd /c "整句指令"
                    return rest[0]
                return " ".join(f'"{x}"' if re.search(r"\s", x) else x for x in rest)
            return args[i + 1]
    return ""


def _guess_name(text):
    """看不出目標時理由句裡的名字：第一個像檔名或路徑的字，沒有就說「這些檔」。"""
    for t, _q, _g, _a in _tokens_q(cmdparse.strip_marks(text)):
        if t and not t.startswith(("-", "$", "%")) and ("/" in t or "\\" in t or "." in t.rsplit("/", 1)[-1]):
            return t.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return "這些檔"


def _u5_decision(what, ctx, text, zone=""):
    if what == "delete":
        return ctx.deny(zone, "delete", DELETE_REASON.format(name=_guess_name(text)))
    if what == "content":
        return ctx.deny(zone, "content", CONTENT_REASON.format(name=_guess_name(text)))
    if what == UNSEEN:
        return ctx.deny(zone, UNSEEN, UNSEEN_REASON)
    if what == UNPACK:
        return ctx.deny(zone, UNSEEN, UNPACK_REASON)
    return ctx.deny(zone, "batch", BATCH_REASON)


def _name_find_folder(d, plan, ctx):
    """find <夾> -exec sh -c '… *.tmp) rm …'：裡面的 *.tmp 接目前的夾算，理由會說要刪掉整個知識庫；改說 find 找的那個夾（三審-中1）。"""
    words = plan["args"] or plan["words"]
    at = _wrapper_at(words)
    whole = DELETE_REASON.format(name=ctx.vault_n.rstrip("/").rsplit("/", 1)[-1])
    if at is None or cmdparse._base(words[at]) != "find" or d.reason.casefold() != whole.casefold():
        return d
    root = next((p for p in _find_roots(words[at + 1:], plan.get("base")) if p and p != ctx.vault_n), None)
    return d if root is None else ctx.deny(d.zone, "delete", DELETE_REASON.replace("「{name}」", "「{name}」夾裡的檔").format(
        name=_display_name(ctx.command, root)))


def _unresolved():
    """這段會蓋、搬、刪，但看不出是哪個檔：記著，腳本檔裡有的話整句先問（D-620 實跑）。"""
    if _TOUCH is not None:
        _TOUCH.unresolved = True


def _interp_check(plan, ctx, recurse):
    """U6：直譯器與殼的程式碼。回 Decision 或 None；放行但腳本讀不到時在 ctx.rows 記一行 script_unread。
    recurse(tool, text, base) 把內層指令照整套判斷（回 Decision）。"""
    global _IN_CMD
    base = plan.get("base")
    runs = plan["runs"]
    path, script, status = _script_of(plan, base, ctx)
    if status == "trusted":  # D-564：參數指到知識庫或來源時照舊讀內容判；沒有就不判程式檔，一行程式照判
        if _args_touch(plan, path, base, ctx) or _fed_touch(plan, base, ctx):
            script, status = _read_script(path, ctx)
        else:
            ctx.trusted = True
    if status == "unread":
        if path.lower().endswith(cmdparse.SHELL_SCRIPT_EXTS):  # 殼的腳本讀不到、看不懂：不知道會動到什麼，先問（D-620 實跑）
            return _u5_decision(UNSEEN, ctx, plan["text"])
        ctx.rows.append(_row(ctx.tool, "pass", "", SCRIPT_UNREAD, ctx.command))
    inline, extra = _code_arg(plan), []
    if runs in cmdparse._PS_HOSTS:  # -EncodedCommand：解開當 -Command 的內容判，解不開擋 unparsed（守門補洞 #25）
        try:
            decoded = cmdparse.encoded_command(plan["args"])
        except cmdparse.Unbalanced:
            return ctx.deny("", "unparsed", UNPARSED_REASON)
        if decoded is not None:  # 同一行另外帶的 -c／-Command 內容也照判（不讓解開的指令蓋掉它）
            args = plan["args"]
            inline = decoded
            extra = [args[i + 1] for i, w in enumerate(args) if w.lower() in ("-c", "-command") and i + 1 < len(args)]
    bodies = plan.get("code") or ""
    if any(_TOOLS_CODE.search(s) for s in (inline, *extra, bodies) if s):
        ctx.ask = True  # 一行程式改工具夾清單：要客戶按允許（裁定 9）；會擋的照判完、都沒擋才問（review 3-1）
    shell_like = runs in cmdparse.SHELL_WRAPPERS
    ext = (path or "").lower()
    snippets = [s for s in (inline, *extra, bodies if bodies.strip() else "", script) if s]
    sh_tool = "PowerShell" if (runs in ("powershell", "pwsh", "cmd") or ext.endswith((".ps1", ".bat", ".cmd"))) else "Bash"
    for snip in snippets:
        if shell_like or (ext.endswith(cmdparse.SHELL_SCRIPT_EXTS) and snip is script):
            in_cmd = ext.endswith((".bat", ".cmd")) if snip is script else runs == "cmd"
            if in_cmd and any(line.count('"') % 2 for line in snip.splitlines()) and (
                    _code_touches(snip, base, ctx) or _code_touches(plan["text"], base, ctx)):
                return _u5_decision(UNSEEN, ctx, snip)  # 引號沒配對：cmd 到行尾就收，這裡會一路吃到後面幾行，當看不懂
            before, _IN_CMD = _IN_CMD, in_cmd
            was = _TOUCH is not None and _TOUCH.unresolved
            if _TOUCH is not None:
                _TOUCH.unresolved = False
            try:
                d = recurse(sh_tool, _cmd_lines(snip) if in_cmd else snip, base)
            finally:
                _IN_CMD = before
            if d is not None and d.decision == "deny":
                return _name_find_folder(d, plan, ctx)
            if _TOUCH is not None:
                if snip is script and _TOUCH.unresolved:
                    return _u5_decision(UNSEEN, ctx, snip)
                _TOUCH.unresolved = _TOUCH.unresolved or was  # 前面幾段看不出的不能被這段洗掉
            continue
        cmds, nonconst = _code_commands(snip)
        for c in cmds:
            d = recurse("PowerShell" if runs in ("powershell", "pwsh") else "Bash", c, base)
            if d is not None and d.decision == "deny":
                return d
        # Office 附著後帶路徑的另存：既有檔 content、新檔放行（守門補洞 #25）；腳本檔的內容照現狀（spec 不做）
        got = _existing_content(cmdparse.office_save_targets(snip), base, ctx) if snip is not script else None
        if got is not None:
            return got
        argw = _arg_words(plan, inline, path)
        if cmdparse.DESTRUCTIVE_CODE.search(snip) or (  # 裁定 15-1：原文比對漏掉的寫入（括號、註解）由 ast 補
                _AST_WRITE_NAMES.search(snip) and _whitelist_miss(snip) is None and
                _ast_write_verdict(snip, base, ctx, None)[0] != "pass"):
            verdict, where, excl = _code_write_verdict(snip, base, ctx, argw,  # 第 9 節：逐個寫入判目標
                                                       path if snip is script else None)
            if verdict == "deny":  # 算得出寫進庫、刪庫或它的上層：沒有路徑字面也擋（裁定 10-1，__file__、'..'）
                return ctx.deny("", "code", _with_line(CODE_REASON, where))
            touches = _code_touches(snip, base, ctx, argw)
            strict = _whitelist_miss(snip)  # 裁定 12：不在 ast 白名單裡就整支回改之前
            if strict is None:
                strict = _strict_at(snip, base, ctx, path if snip is script else None)  # 第二道：裁定 11 的觸發字
            if strict is None:  # 裁定 15：放寬模式的寫入目標只從 ast 求值，原文切參數的結果不用
                sf = path if snip is script else None
                aw = argw
                if aw:  # 命令列有旗標時 sys.argv 的位置對不上（review 10-H3；-c 也一樣，review 15-6）
                    cmd = ctx.command or ""
                    at_ = cmd.find(os.path.basename(sf)) if sf else cmd.rfind(snip[-20:]) + 20
                    if at_ < 0 or re.search(r"\s-", cmd[at_:]):
                        aw = None
                old = verdict
                verdict, w15 = _ast_write_verdict(snip, base, ctx, aw, sf.replace("\\", "/") if sf else None)
                where = _line_of(snip, w15) if w15 is not None else where
                if verdict == "deny":
                    return ctx.deny("", "code", _with_line(CODE_REASON, where))
                if old == "excluded" and verdict == "pass":
                    verdict = "excluded"  # 讀不讀的夾照擋（寫入目標換成 ast 算，讀的判斷不變）
            if strict is None and verdict == UNKNOWN_WRITE_DECISION and touches:
                # 判不出來而改之前會擋（碰得到庫）：照擋，不放鬆成問（裁定 12-3、12-5，#21）
                hit = cmdparse.DESTRUCTIVE_CODE.search(snip)  # 只靠 ast 認出的寫入時原文比對可能沒命中
                strict = _literal_inside(snip, base, ctx) or (hit.start() if hit else (w15 or 0))
            if strict is not None:  # 裁定 11：刪、覆蓋、搬，或有改過、內省字：整支回改之前的判法
                if touches:
                    return ctx.deny("", "code", _with_line(CODE_REASON, _line_of(snip, strict)))
                verdict = "pass"
            elif not touches:
                verdict = "pass"  # 改之前不判的（碰不到庫）照舊不問、不擋讀
            if verdict == "excluded":
                _d, code, reason = _verdict(excl[0], "read", excl[1])
                return ctx.deny(excl[0], code, _with_line(reason, where))
            if verdict == "ask" and ctx.ask_reason is None:
                ctx.ask_reason = ASK_PREFIX + CODE_ASK_REASON + where
        if nonconst and _code_touches(snip, base, ctx, argw):
            what = _u5_words({"text": snip, "code": ""}, ctx)
            if what:
                return _u5_decision(what, ctx, snip)
    if shell_like and not snippets:
        what = _u5_words({"text": plan["text"], "code": bodies}, ctx)
        if what and _code_touches(plan["text"], base, ctx):
            return _u5_decision(what, ctx, plan["text"])
    return None


def _perl_inplace(plan, ctx):
    """perl 帶 -i（-pi、-i.bak）：參數裡存在的使用者檔照 U4 回 content；沒有回 None。"""
    if plan["runs"] != "perl":
        return None
    args = plan["args"][1:]
    if not any(re.fullmatch(r"-[a-zA-Z]*i\S*", w) for w in args):
        return None
    skip = False
    for w in args:
        if skip:
            skip = False
            continue
        if w in ("-e", "-E"):
            skip = True
            continue
        if w.startswith("-"):
            continue
        for p in _resolved(w, plan.get("base")) or []:
            z = _user_zone_of(p, ctx.vault_n, ctx.sources)
            if z and z != "ANC" and _isfile(p):
                return ctx.content(p, z)
    return None


def _unseen(plan, ctx):
    """D-620 乙二：守門知道自己沒看懂的兩種。有導向卻抽不到寫到哪個檔；內文裡有刪、搬、複製的動詞，又不是餵給只讀資料的指令
    （可能是把後面幾行指令誤當成內文）。照舊切字的那一輪不看（切法本來就不準）。"""
    if cmdparse.LEGACY_QUOTES:
        return False
    text = cmdparse.strip_marks(plan["text"])
    bare = cmdparse.outside_quotes(text, ctx.powershell)
    if bare is None:
        if ">" in text:
            return True
    else:  # 跳脫的 \> 是普通字；>(…) 是把輸出接給另一個指令，裡面另外判
        bare = re.sub(r"(?:>\s*)?>\(", " ", re.sub(r"`." if ctx.powershell else r"\\.", " ", bare, flags=re.S))
        if ">" in bare and not any(a for _t, _q, _g, a in _tokens_q(text, globs_in_quotes=ctx.powershell)):
            return True
    if plan.get("opaque"):  # while read c; do $c; done：要跑的指令是讀進來的（KB="python kb.py"; $KB … 不算）
        name = re.match(r"\$\{?(\w+)", plan["verb"])
        if name and re.search(r"\bread\b[^;\n|]*\b" + name.group(1) + r"\b", ctx.command, re.I):  # 動詞已轉小寫
            fed = [ctx.bodies[m] for m in sorted(getattr(ctx.bodies, "heredocs", ()))]
            return not fed or not all(_code_readonly(b) for b in fed)
    if plan.get("interp"):
        return False
    bodies = [ctx.bodies[m] for m in plan["marks"] if m in getattr(ctx.bodies, "heredocs", ())]
    if plan["verb"] in _BODY_READERS or plan["verb"] in cmdparse.READONLY_VERBS:
        return False
    if plan["verb"] != "ssh":  # docker run … sh 這種：殼或直譯器包在不認得的指令裡，餵進去的是程式碼；ssh 跑在別台
        names = {cmdparse._base(w) for w in plan["args"][1:]}
        if names & (_SHELL_NAMES | cmdparse.INTERPRETERS) and (plan["stage"] > 0 or not all(
                _code_readonly(b) if names & _SHELL_NAMES else not _code_writes(b) for b in bodies)):
            return True
    # shortcut: 只看 bash 的 <<，不看 PowerShell 的 @'…'@（那個認得準、常裝一般文字，算進去會一直擋）；誤判出現再加
    verbs = _DELETE_VERBS | _MOVE_VERBS | _COPY_VERBS
    return any(v in verbs for b in bodies for v in _body_verbs(b))


class _Touched:
    """一次判斷裡，放行後會蓋到、換掉、刪掉的既有檔（D-620 乙一）。why：先留不了舊的那份的原因（TOUCH_REASONS 的鍵）。"""

    def __init__(self, vault):
        self.files, self.size, self.seen, self.why, self.name, self.folder = {}, 0, 0, None, "", ""
        self.lists = {}  # 讀過的壓縮檔清單：照舊切字再判一次時不重讀（B-895）
        self.unresolved = False  # 正在判的腳本檔裡有看不出動到哪個檔的（_unresolved）
        self.end = DEADLINE if DEADLINE is not None else time.monotonic() + SHELL_BACKUP_SECONDS
        self.max_files = config.get(vault, "guard_backup_max_files")
        self.max_bytes = config.get(vault, "guard_backup_max_mb") * 1024 * 1024
        self.max_seen = config.get(vault, "credential_scan_max_entries")

    def walked(self, n):
        """又看了 n 項；已經知道留不了、超過守門現有的走訪上限、時間到了，回 False（不用再走）。"""
        self.seen += n
        if not self.why and self.seen > self.max_seen:
            self.why = "wide"
        return not self.late()

    def late(self):
        if not self.why and time.monotonic() > self.end:
            self.why = "slow"
        return bool(self.why)

    def unread(self, e, path):
        """讀不到（不是沒有這個檔）：不知道會不會動到東西，算留不了（D-620 審查 9）。"""
        there = e.errno not in _NOT_THERE and not (e.errno == errno.EINVAL and getattr(e, "winerror", 123) in (None, 123))
        if not self.why and there:  # EINVAL：Windows 不認得的錯（網路斷、無法存取）也轉成它，只有 123（檔名不合法）才是沒有
            self.why, self.name = "unread", os.path.basename(str(path).rstrip("/\\"))


DEADLINE = None  # hook 一開始定的截止時間（time.monotonic）：走訪與留舊版共用；沒定就從判斷開始算
_NOT_THERE = {errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG}  # 沒有這個檔、或這串字不是檔名
_TOUCH = None  # _judge_shell 進行中是 _Touched；平常是 None（直接叫 _shell_tool 的不收）


def _backup_area(p, ctx):
    """p 在要先留一份舊的那幾區，或是它們的上層夾。"""
    zone = classify(p, ctx.vault_n, ctx.sources)[0]
    return zone in BACKUP_ZONES or (zone == "Z11" and bool(_ancestor_zone(p, ctx.vault_n, ctx.sources)[0]))


def _note_file(p, ctx):
    """p 是那幾區裡的既有檔就記下來。"""
    t = _TOUCH
    p = normalize(p, None)
    if p in t.files or t.late():
        return
    try:
        st = os.stat(paths_lib.reach(disk_case(p)))
    except ValueError:
        return
    except OSError as e:
        if _backup_area(p, ctx):
            t.folder = t.folder or _display_name(ctx.command, os.path.dirname(p))
            t.unread(e, p)
        return
    if not stat_lib.S_ISREG(st.st_mode):
        return
    zone = classify(p, ctx.vault_n, ctx.sources)[0]
    if zone not in BACKUP_ZONES:
        return
    t.files[p] = zone
    t.size += st.st_size
    t.folder = t.folder or _display_name(ctx.command, os.path.dirname(p))
    from kb._lib import inventory
    if inventory.read_kind((), st, st.st_size, credential=False)[0] == "placeholder":
        t.why, t.name = "cloud", os.path.basename(p)
    elif credential_hit(p, zone, ctx.vault_n, ctx.sources) or (
            inside(p, ctx.vault_n) and credentials.match_segment(p[len(ctx.vault_n) + 1:].split("/"))):
        # 知識庫裡的、她說過可以讀的也算：讀可以，多抄一份明文不行（設計 2026-12-26）
        t.why, t.name = "secret", os.path.basename(p)
    elif len(t.files) > t.max_files or t.size > t.max_bytes:
        t.why = "many"


def _walk_dirs(top):
    """走訪 top：產出 (相對 top 的夾, 子夾名清單, 檔名清單)；深路徑也走得進去。改子夾清單就不往下走（同 os.walk）。"""
    root = paths_lib.long_path(disk_case(top))
    for here, dirs, files in os.walk(root, onerror=lambda e: _TOUCH.unread(e, e.filename or top)):
        yield os.path.relpath(here, root), dirs, files


def _note_tree(p, ctx):
    """整個夾（或那個檔）要沒了：底下每個檔都記。"""
    if not os.path.isdir(paths_lib.reach(disk_case(p))):
        return _note_file(p, ctx)
    if not _backup_area(p, ctx):
        return None
    _TOUCH.folder = _TOUCH.folder or _display_name(ctx.command, p)
    for rel, dirs, files in _walk_dirs(p):
        if not _TOUCH.walked(len(dirs) + len(files)):
            return None
        for name in files:
            _note_file(os.path.join(p, rel, name), ctx)
    return None


def _note_overlap(src, dst, ctx):
    """src 夾裡的東西放進 dst：dst 對應位置已經有的檔都記；dst 沒有的子夾不往下走。"""
    if not _isdir(dst):
        return
    _TOUCH.folder = _TOUCH.folder or _display_name(ctx.command, dst)
    for rel, dirs, files in _walk_dirs(src):
        there = os.path.join(dst, rel)
        try:
            have = {n.casefold() for n in os.listdir(paths_lib.reach(disk_case(normalize(there, None))))}
        except OSError as e:
            have = set()
            _TOUCH.unread(e, there)
        if not _TOUCH.walked(len(dirs) + len(files)):
            return
        dirs[:] = [d for d in dirs if d.casefold() in have]
        for name in files:
            if name.casefold() in have:
                _note_file(os.path.join(there, name), ctx)


def _note_moves(plan, ctx, verb, idx):
    """搬、複製：目的地是既有檔就記它；是夾就「目的/來源名」與「目的/來源裡面的相對位置」兩種都對（不看 -r、-T、-Force，故意算寬）。
    搬出那幾區的，來源也記。明確帶不覆蓋旗標的不記目的地（設計 2026-12-26）。"""
    if ctx.powershell:  # 'a', 'b'：陣列併成一個字，不然第二個會被當成目的地
        words = []
        for w in plan["args"] or plan["words"]:
            if words and (words[-1].endswith(",") or w.startswith(",")):
                words[-1] += w
            else:
                words.append(w)
        at = next((i for i, w in enumerate(words) if cmdparse._base(w) == verb), None)
        if at is not None:  # 動詞被併進別的字：照原來的字
            plan, idx = {**plan, "args": words}, at
    base = plan.get("base")
    sources, dest, flags, force = _mv_parse(plan, ctx, idx)
    flat = {f.lower() for f in flags}
    if verb == "robocopy":
        sources, dest = sources[:1], sources[1] if len(sources) > 1 else None
    if verb == "ln" and dest and not sources:
        sources, dest = [dest], "."  # ln -sf 檔：放在目前的夾
    raws = [r for raw in sources for r in {raw, *(raw.split(",") if ctx.powershell else ())} if r]
    srcs = [p for raw in raws for p in _resolved(raw, base) or []]
    dests = (_resolved(dest, base) if dest else None) or []
    leaving = _is_move(verb, flags) and not any(
        classify(d, ctx.vault_n, ctx.sources)[0] in BACKUP_ZONES for d in dests)
    for s in srcs if leaving else ():
        _note_tree(s, ctx)
    if verb != "ln" and _no_clobber(verb, flags, force, ctx) and not (ctx.powershell and verb in _MOVE_VERBS):
        return
    for d in dests:
        if not _backup_area(d, ctx):
            continue
        if not _isdir(d):
            _note_file(d, ctx)
            continue
        for s in srcs:
            named = os.path.join(d, os.path.basename(s))
            _note_file(named, ctx)
            if _isdir(s):
                _note_overlap(s, d, ctx)
                _note_overlap(s, normalize(named, None), ctx)


def _note_plan(plan, ctx):
    """一段放行的指令會動到的既有檔，記進 _TOUCH。"""
    if _TOUCH.late():
        return
    for p in plan.get("redirects") or []:
        _note_file(p, ctx)
    unpacked = None if plan.get("interp") else _unpack(plan, ctx)
    if unpacked is not None:
        for p in unpacked[1]:
            _note_file(p, ctx)
        return
    if plan["kind"] != "write" or plan.get("interp") or plan["verb"] in _CD_VERBS:
        return
    if ctx.powershell and plan["verb"] not in _KNOWN_VERBS and (
            cmdparse.file_calls(plan["text"]) or cmdparse.office_save_targets(plan["text"])):
        return  # 只有 .NET 呼叫或 Office 另存（同 _check_direct 的 file_call）：寫的內容剛好是 copy 也不是動詞
    verb, idx = _eff_verb(plan)
    if verb in _MOVE_VERBS or verb in _COPY_VERBS:
        return _note_moves(plan, ctx, verb, idx)
    targets = _target_paths(plan, ctx)
    if verb in _DELETE_VERBS or verb in ("git rm", "git clean") or (verb == "find" and (
            "-delete" in plan["words"] or any(cmdparse._base(w) in _DELETE_VERBS | _MOVE_VERBS for w in plan["words"]))):
        for p in targets or ([plan["base"]] if verb == "git clean" and plan.get("base") else []):
            _note_tree(p, ctx)
        return None
    if verb == "ln":
        if any(f == "--force" or (not f.startswith("--") and "f" in f) for f in plan["args"] if f.startswith("-")):
            _note_moves(plan, ctx, verb, idx)
        return None
    if verb in ("new-item", "ni"):
        words = plan["args"]
        for name in [words[i + 1] for i, w in enumerate(words[:-1]) if w.lower() in ("-name", "-n", "-na", "-nam")]:
            targets = targets + [os.path.join(p, name) for p in targets or [plan.get("base") or ""]]
        targets = targets if _FORCE_WORD.search(plan["text"]) else []
    elif verb in _PASS_VERBS:
        return None
    for p in targets:
        _note_file(p, ctx)
    return None


def touch_reason(why, folder, n, size, name=""):
    """舊的那份先留不了時給 AI 的理由：哪個夾、幾份、多大。"""
    return TOUCH_REASONS[why].format(folder=folder or "這個夾", n=n, mb=max(1, round(size / 1024 / 1024)), name=name)


def unattended_fact(code, reason):
    """D-620 之二：無人執行時被擋、要留一件待處理的那句事實；不是這幾種（照舊的擋）回 None。"""
    if code in (UNSEEN, BACKUP_LIMIT):
        return reason.split(NOT_DONE)[0]
    return _UNATTENDED_FACTS.get(code)


def _judge_shell(tool, command, cwd, vault, sources):
    """_shell_tool 判一次；有跳脫引號的再照舊切法判一次、取嚴的（D-620：不會因為切字改對而變鬆）。
    放行的帶出會動到的既有檔（touch）；先留不了舊的那份就擋下。"""
    global _TOUCH
    rank = {"pass": 0, "allow": 0, "ask": 1, "deny": 2}
    _TOUCH, cmdparse.escapes_seen = _Touched(vault), False
    try:
        d = _shell_tool(tool, command, cwd, vault, sources)
        if d.decision != "deny" and cmdparse.escapes_seen:
            cmdparse.LEGACY_QUOTES = True
            try:
                old = _shell_tool(tool, command, cwd, vault, sources)
            finally:
                cmdparse.LEGACY_QUOTES = False
            d = old if rank[old.decision] > rank[d.decision] else d
        t = _TOUCH
    finally:
        _TOUCH = None
    if d.decision == "deny":
        return d
    if t.why:
        return Decision("deny", "", BACKUP_LIMIT, touch_reason(t.why, t.folder, len(t.files), t.size, t.name),
                        [_row(tool, "deny", "", BACKUP_LIMIT, command)], vault)
    return d._replace(touch=tuple(t.files.items()))


def _user_rules(info, ctx, base0, classified_zones, recurse):
    """每一段寫入照使用者區規則判；回 Decision 或 None。
    U5 只在整句碰到的路徑（含效用 cwd）有使用者區、或推不出效用 cwd 時才套用；cwd 在 willy 自己的區又看不出目標，擋 willy。"""
    ctx.stages = info["stages"]
    touch_user = base0 is None
    willy_base = None
    for plan in info["stages"]:
        if plan["verb"] in _CD_VERBS:
            continue
        b = plan.get("base", base0)
        if b is None:
            touch_user = True
        else:
            if _user_zone_of(b, ctx.vault_n, ctx.sources):
                touch_user = True
            z, _a = classify(b, ctx.vault_n, ctx.sources)
            if z in WILLY_ZONES and willy_base is None:
                willy_base = (z, b)
        for p in (plan.get("own") or []) + (plan.get("redirects") or []) + (plan.get("reads") or []):
            if _user_zone_of(p, ctx.vault_n, ctx.sources):
                touch_user = True
    if any(z in USER_ZONES for z in classified_zones):
        touch_user = True
    pending = []
    for plan in info["stages"]:
        if _unseen(plan, ctx):
            pending.append((plan, UNSEEN))
        if plan.get("interp"):
            d = _perl_inplace(plan, ctx)  # perl -pi -e …：直譯器的 -i 是改既有檔內容（U4），不是程式碼判斷
            if d is not None:
                return d
            d = _interp_check(plan, ctx, recurse)
            if d is not None:
                return d
            got = _wrapped_check(plan, ctx)
            if got is not None:
                pending.append((plan, got.what))
            continue
        got = _check_plan(plan, ctx)
        if isinstance(got, _U5):
            pending.append((plan, got.what))
        elif got is not None:
            return got
    for plan, what in pending:
        if willy_base is not None and plan.get("unknown"):
            z, b = willy_base
            return ctx.deny(z, "willy", willy_reason(z, b, ctx.vault_n, ctx.command))
        if what and touch_user:
            return _u5_decision(what, ctx, plan["text"])
        if what:
            _unresolved()
    return None


def _shell_tool(tool, command, cwd, vault, sources, depth=0):
    powershell = tool == "PowerShell"
    clean, bodies = cmdparse.split_bodies(_pwd_dot(command), powershell=powershell)
    flat = cmdparse.strip_marks(clean)
    vault_n = normalize(vault, None)
    rows, saw_unresolved = [], False
    ctx = _Ctx(tool, command, vault, vault_n, sources, rows)
    ctx.bodies = bodies

    def deny(zone, code, reason):
        return Decision("deny", zone, code, reason, [_row(tool, "deny", zone, code, command)], vault)

    def unparsed():  # 指令拆不開（引號或括號沒配好、巢狀太深）：看不出裡面是什麼，擋（跟看不出寫到哪的 U5 不同）
        return Decision("deny", "", "unparsed", UNPARSED_REASON, [_row(tool, "deny", "", "unparsed", command)], vault)

    def recurse(tool2, text2, base2):  # U6：腳本檔、-c 字串、subprocess 常數裡的指令照整套判斷
        if depth >= SUBST_DEPTH_MAX:
            return unparsed()
        d = _shell_tool(tool2, text2, base2 or cwd, vault, sources, depth + 1)
        if d.reason_code == TRUSTED_SCRIPT:  # bash -c "python <外掛>/x.py"：放行原因帶上來（D-564）
            ctx.trusted = True
        if d.decision == "ask":  # bash -c 裡的一行程式改工具夾：記著，整句沒擋才問（裁定 9）
            ctx.ask = True
        return d

    # 指令替換與展開（$(…)、反引號、<(…)、PowerShell 的 (…)、{…}）裡是會執行的指令：外層是 echo、ls 也一樣，
    # 照同一套遞迴判斷，效用 cwd 用替換出現的位置之前算出來的那個；拆不出來照 unparsed 擋（測試 28，D-186）
    try:
        inner = _inner_commands(clean, bodies, powershell)
    except cmdparse.Unbalanced:
        return unparsed()
    for pos, text in inner:
        if not text.strip():
            continue
        if depth >= SUBST_DEPTH_MAX:
            return unparsed()
        base = _analyze(clean[:pos], cwd, vault_n, tool, bodies)["final_base"]
        d = _shell_tool(tool, text, base or cwd, vault, sources, depth + 1)
        if d.decision == "deny":
            return deny(d.zone, d.reason_code, d.reason)
        if d.decision == "ask":  # $(python -c "…set_tool_dirs…")：記著，整句沒擋才問（裁定 9、review 3-1）
            ctx.ask = True
        if base is None and _analyze(*cmdparse.split_bodies(text, powershell=powershell)[:1], cwd, vault_n, tool)["has_write"]:
            what = _u5_words({"text": text, "code": ""}, ctx)  # 效用 cwd 推不出來（cd $X 之後）又要寫：照 U5 看動詞
            if what:
                return _u5_decision(what, ctx, text)

    info = _analyze(clean, cwd, vault_n, tool, bodies)
    for plan in info["stages"]:
        if git_config_write(plan["args"] or plan["words"]):
            return deny("Z7", GIT_CONFIG_CODE, GIT_CONFIG_REASON)  # .git/config 不寫路徑也改得到（資安二 A3）
        for text in _iex_texts(plan) if powershell else _env_texts(plan):
            if depth >= SUBST_DEPTH_MAX:
                return unparsed()
            d = _shell_tool(tool, text, plan.get("base") or cwd, vault, sources, depth + 1)
            if d.decision == "deny":
                return deny(d.zone, d.reason_code, d.reason)
            if d.decision == "ask":
                ctx.ask = True
    if getattr(sources, "vault_excludes", None) and vault_n in info["walk_dirs"]:
        # 從知識庫根一層層往下走（find . -exec cat、gci -Recurse）會走進不讀的夾；根本身列檔名照放（資安二 B11）
        return deny("Z10b", "excluded_inside", EXCLUDED_INSIDE_REASON)
    # 開檔段開的是程式（D-514）：程式檔在知識庫或來源裡擋 run_file；其餘把程式名加參數那行照直接下那行判（內層 deny 就 deny）
    for plan in info["stages"]:
        opened = plan.get("open")
        if opened is not None and opened.get("exe"):  # 完整路徑寫的動詞（…\explorer.exe）本身在知識庫或來源裡（裁定 11）
            p = _program_file(opened["exe"], plan.get("base"))
            zone = classify(p, vault_n, sources)[0] if p is not None else None
            if zone in VAULT_ZONES or zone in SOURCE_ZONES:
                return deny(zone, RUN_FILE[1], RUN_FILE[2])
        if opened is None or opened["kind"] != "run" or opened["opaque"]:
            continue
        base = plan.get("base")
        run_cwd = _norm(opened["cwd"], base) if opened["cwd"] else base
        forced = opened["verb_flag"] is not None and opened["verb_flag"].lower() not in cmdparse.OPEN_VERB_FLAGS
        programs = [t for t in opened["targets"] if forced or not cmdparse._openable(t, base)]
        if base is None and any(not cmdparse.OPEN_URL.match(t) and not cmdparse._ABS_START.match(t) for t in programs):
            return unparsed()  # cd $X 之後跑相對的程式：看不出跑的是哪個檔
        for raw in programs:
            for p in dict.fromkeys(_program_file(raw, b) for b in (base, run_cwd)):
                zone = classify(p, vault_n, sources)[0] if p is not None else None
                if zone in VAULT_ZONES or zone in SOURCE_ZONES:
                    return deny(zone, RUN_FILE[1], RUN_FILE[2])
        # 程式的參數裡點名知識庫或來源裡的腳本（cmd /c <x.bat>、wscript <x.wsf>、powershell -c "& '<x.ps1>'"）：同樣不直接執行
        for p in cmdparse.extract_paths(opened["program"] or "", run_cwd or cwd, powershell=powershell):
            zone = classify(p, vault_n, sources)[0]
            if (zone in VAULT_ZONES or zone in SOURCE_ZONES) and not cmdparse._openable(p, None):
                return deny(zone, RUN_FILE[1], RUN_FILE[2])
        if not opened["program"]:
            continue
        if depth >= SUBST_DEPTH_MAX:
            return unparsed()
        d = _shell_tool(tool, opened["program"], run_cwd or cwd, vault, sources, depth + 1)
        if d.decision == "deny":
            return deny(d.zone, d.reason_code, d.reason)
        if run_cwd is None and _analyze(*cmdparse.split_bodies(opened["program"], powershell=powershell)[:1], cwd, vault_n,
                                        tool)["has_write"]:
            what = _u5_words({"text": opened["program"], "code": ""}, ctx)  # 效用 cwd 推不出來又要寫：照 U5 看動詞
            if what:
                return _u5_decision(what, ctx, opened["program"])
    paths = cmdparse.extract_paths(flat, cwd, powershell=powershell)
    # D-186 (d)：內文照舊抽路徑判斷讀（憑證、排除）；只是提到一個夾不算讀它整夾，不走第三道
    body_only = [p for p in dict.fromkeys(info["body_reads"]) if p not in paths]
    paths += body_only
    writes = info["write_targets"]
    classified = [(p, *classify(p, vault_n, sources)) for p in paths]
    # 萬用字元（Bash 只認引號外，PowerShell 引號內也算，Q7、V1）：前綴資料夾（接 cd 之後的 cwd）與實際展開的每一個命中都不能落在排除夾（或含排除夾）
    heads, glob_hits, write_hits = [], [], []
    for token in info["globs"]:
        head = _pattern_head(token)
        if head.endswith(":"):
            head += "/"
        if head and head not in heads:
            heads.append(head)
        hits = _expand_glob(token, hidden=powershell)
        glob_hits.extend(hits)
        if token in info["write_globs"]:
            write_hits.extend(hits + ([head] if head else []))
    prefix_classified = [(p, *classify(p, vault_n, sources)) for p in heads]
    cd_classified = [(p, *classify(p, vault_n, sources)) for p in info["cd_dirs"]]
    head_classified = prefix_classified + cd_classified  # 第三道走訪：前綴夾與 cd 到萬用字元的展開夾（W4）
    # 區判斷與 Z10 用：展開命中與 cd 展開夾比前綴夾具體，排前面（第九輪 Z1：rm -rf ../客戶* 報 readonly_source，不報前綴夾的 Z10b）
    glob_classified = [(p, *classify(p, vault_n, sources)) for p in glob_hits] + cd_classified + prefix_classified
    ids = None

    def readable(p):
        nonlocal ids
        if p in writes:
            return False  # 「可以讀」只放讀；寫照各區的規則（D-183）
        if ids is None:
            ids = readable_ids(vault)
        return ruled_readable(vault, sources, p, ids)

    trusted_paths, trusted_words, trusted_dirs = _trusted_args(info, ctx)  # 裁定 16：信任程式那段的參數不跑憑證那道
    # 憑證三道先於區（D-079 補、D-081）。第一道：抽出的每個路徑、萬用字元前綴夾與展開命中的段（P2）；命中排除項目的交 Z10（Q5）
    # 信任程式的參數只免字面抽出的路徑；萬用字元展開命中的照判（別段 cat 密* 讀到同一份，review 4-2）
    for (p, zone, _alias), globbed in [(c, False) for c in classified] + [(c, True) for c in glob_classified]:
        if zone == "Z10" or (p in trusted_paths and not globbed) or (
                not _exists(p) and any(ch in _REGEX_ONLY_CHARS for ch in p)):
            continue  # N3／P2：引號裡帶副檔名的正規式（"密碼[0-9]+\.log"）會被抽成路徑；不存在又含正規式字元的不當檔名比
        seg = credential_hit(p, zone, vault_n, sources)
        if seg is not None and not readable(p):
            return deny(zone, "credential", CREDENTIAL_REASON.format(seg=_original_segment(command, seg)))
    # 第二道：裸 token 的檔名部分（cat id_rsa、type .env），效用 cwd 不在總資料夾裡才做
    # 只有整句就是信任程式一段時才略過（多段時 trusted_words 是空的，token_path 那條也不放行，裁定 19）
    if info["token"] is not None and not (trusted_words and (info["token"] in trusted_words
                                                             or info.get("token_path") in trusted_paths)):
        tp = info.get("token_path")
        if tp is None or info.get("token_write") or not readable(tp):
            return deny("", "credential", CREDENTIAL_REASON.format(seg=info["token"]))
    # 第三道：讀取範圍是資料夾（抽出的路徑、cd 目標、萬用字元前綴夾、.／..、裸夾名、cwd 在 raw 裡的範圍搜尋）。
    # 只列檔名或只切目錄的不走訪（D-185）；有寫入時讀取範圍照走訪，只有寫入目標不走訪（S2）；起點是排除夾或排除單檔交 Z10（P3）；
    # 總資料夾內部不走訪（D-081）
    if not info["list_only"]:
        extra = [(p, *classify(p, vault_n, sources)) for p in info["read_dirs"]]
        scanned = list(trusted_dirs)
        for p, zone, _alias in classified + head_classified + extra:
            if p in scanned or p in writes or p in body_only or zone == "Z10" or not _isdir(p) or (
                    p in info["open_exempt"] and p not in info["read_dirs"]) or p in info["git_exempt"] or (
                    p in info["cd_targets"] and _cd_then_run(info, vault_n, sources)):
                # B-698 第 9 節第 4 點：cd 之後只跑程式的，cd 目標夾本身不走訪（交程式碼判斷）；接 git、grep -r 這類照走訪
                continue  # 真正的磁碟根照走訪，撞上限就「範圍太大」（W2）；/c 這種開關 cmdparse 已不當路徑（V5）；開一個夾不走訪（D-514）
            scanned.append(p)
            scan_zone = _scan_zone(p, zone, vault_n, sources)
            if not scan_zone:
                continue
            code, reason = folder_scan(vault, p, sources)
            if code == "credential_scan_limit" and any(pl["verb"] == "git" for pl in info["stages"]):
                reason = CREDENTIAL_LIMIT_GIT_REASON  # D-558：教 git 能用的寫法
            if code:
                return deny(scan_zone, code, reason)
    # 直接命中排除夾（Z10）比「範圍含排除夾」（Z10b）具體，先報它；隱含的範圍（grep -r 的效用 cwd、cat * 的效用 cwd）也算
    implicit = [(p, *classify(p, vault_n, sources)) for p in dict.fromkeys(info["implicit_dirs"])]
    for _p, zone, alias in classified + glob_classified + implicit:
        if zone == "Z10":
            _d, code, reason = _verdict(zone, "read", alias)
            return deny(zone, code, reason)

    # D-186：每個路徑照讀判斷；只有真正被寫的（導向目標、寫入那段的參數、管線後面才寫時整個子指令）套寫入欄
    # （第八輪「整條 is_write 為真全部套寫入欄」的誤擋收在這裡，B-024）。只切目錄的目標不算 Z10b（只切目錄不讀內容）
    moves_root = _moves_root(flat, cwd, vault_n, powershell)
    ws_saves = _workspace_saves(info, vault_n, powershell) if writes else set()

    def write_column(p, zone, alias):
        ws = p if p in ws_saves else p.rstrip(",") if p.rstrip(",") in ws_saves else None  # 'a.pdf', 17 的逗號會黏在路徑上（B-542）
        if ws is not None:
            if _lexists(ws):  # 既有的檔或夾：照蓋掉判
                return deny(zone, "content", CONTENT_REASON.format(name=_display_name(command, ws)))
            return None
        if zone == "Z8" and p == vault_n and moves_root:
            return deny(zone, VAULT_MOVE_CODE, VAULT_MOVE_REASON)  # 寫入目標是總資料夾本身：搬家，不是「第一層不放檔」
        decision, code, reason = _verdict(zone, "read", alias)
        if decision == "deny":
            return deny(zone, code, reason)
        if zone == "Z8" and p == vault_n:  # 知識庫本身要刪：擋，教用 kb 搬家與還原的做法；cp x .、tar -C . 這類只是放東西進第一層，照使用者區規則（U1）
            if _u5_words({"text": command, "code": ""}, ctx) == "delete":
                return deny(zone, "delete", DELETE_REASON.format(name=_display_name(command, p)))
            return None
        if zone == "Z8" and p.rsplit("/", 1)[0] == vault_n.rstrip("/") and p.rsplit("/", 1)[-1].casefold() in ROOT_ASK_FILES:
            # 根的 .gitignore、.gitattributes：指令寫不問就寫了，教用 Edit／Write（會問，資安二 A7）
            return deny(zone, GIT_SETTINGS_SHELL, GIT_SETTINGS_SHELL_REASON.format(name=_display_name(command, p)))
        if _willy_shell_zone(zone, p, vault_n):  # willy 自己的檔：指令寫一律擋，教 AI 用對應的做法（放寬甲）
            return deny(zone, "willy", willy_reason(zone, p, vault_n, command))
        if zone == "Z11":
            up_zone, up_alias = _ancestor_zone(p, vault_n, sources)
            if up_zone:
                return deny(up_zone, "delete" if up_zone == "Z9" else "willy",
                            DELETE_REASON.format(name=_display_name(command, p)) if up_zone == "Z9"
                            else willy_reason("Z7", p, vault_n, command))
        return None  # 使用者的區：照 _user_rules 判

    checked = set()
    # cd 的 Z10b 豁免：整句只切目錄、列檔名的；或 cd 之後只跑程式（直譯器跑腳本或 -c，裁定 6：交第 9 節的程式碼判斷）。
    # git、整夾列出或讀取照擋
    cd_only = info["list_only"] or _cd_then_run(info, vault_n, sources)
    for p, zone, alias in classified:  # 照抽出的順序，每個路徑先讀、是寫的目標再寫（理由句跟第八輪以前一樣具體）
        decision, code, reason = _verdict(zone, "read", alias)
        if decision == "deny" and not (zone == "Z10b" and p not in writes and (
                (cd_only and p in info["cd_targets"]) or p in info["git_exempt"])) and not (
                zone == "Z10b" and (p in info["open_exempt"] or (p in trusted_dirs and p not in writes))):
            # 開一個含排除夾的夾不是讀它（D-514）；信任程式的夾參數照放（裁定 16）
            return deny(zone, code, reason)
        if p in writes:
            checked.add(p)
            got = write_column(p, zone, alias)
            if got:
                return got
        if zone == "Z11" and sources.unresolved:
            saw_unresolved = True
    for p in [w for w in sorted(writes) if w not in checked] + [h for h in dict.fromkeys(write_hits)]:
        zone, alias = classify(p, vault_n, sources)
        got = write_column(p, zone, alias)
        if got:
            return got
        if zone == "Z11" and sources.unresolved:
            saw_unresolved = True
    for p, zone, alias in glob_classified:
        if zone == "Z10b" and not (p not in writes and ((cd_only and p in info["cd_targets"]) or p in info["git_exempt"])):
            _d, code, reason = _verdict(zone, "read", alias)
            return deny(zone, code, reason)
    for _p, zone, alias in implicit:  # 隱含的範圍（cd 進含排除夾的夾再 grep -r、tar .）：cd 本身放行，讀那個範圍照擋
        if zone == "Z10b":
            _d, code, reason = _verdict(zone, "read", alias)
            return deny(zone, code, reason)
    # D-550：整夾找字（排除夾、憑證已在前面判過）
    for p in dict.fromkeys(info["search_dirs"]):
        if _isdir(p) and search_scope(p, vault_n, sources):
            return deny(classify(p, vault_n, sources)[0], SEARCH_CODE, SEARCH_REASON)
    # 放寬甲：使用者區規則（U1～U6）；看不出目標的（原本的 unparsed）照 U5 看動詞
    got = _user_rules(info, ctx, normalize(cwd, None), [z for _p, z, _a in classified], recurse)
    if got is not None:
        return got
    for plan in info["stages"] if _TOUCH is not None else ():
        _note_plan(plan, ctx)
    if saw_unresolved:
        rows = _unresolved_rows(tool, sources, command)
    if ctx.ask:  # 一行程式改工具夾清單（裁定 9）：會擋的都判完了才問
        return Decision("ask", "", SECRET_ACTION, ASK_PREFIX + ASK_TOOLS_CODE,
                        [_row(tool, "ask", "", SECRET_ACTION, command)], vault)
    if ctx.ask_reason:  # B-698 第 9 節（裁定 4）：程式碼寫入看不出目標
        return Decision("ask", "", "code", ctx.ask_reason, [_row(tool, "ask", "", "code", command)], vault)
    return Decision("pass", "", TRUSTED_SCRIPT if ctx.trusted else "", "", rows, vault)


def _file_label(vault, arg):
    """理由句裡的檔名：清冊編號換成清冊裡的檔名（找不到回 None，編號不給客戶看）；uri、路徑取最後一段。"""
    text = str(arg or "").strip()
    if _FILE_ID.match(text):
        try:
            import json
            with open(machine.at(vault, ".system/inventory.json"), encoding="utf-8") as f:
                entries = json.load(f).get("entries") or []
            for e in entries:
                if isinstance(e, dict) and e.get("id") == text and e.get("locations"):
                    return str(e["locations"][0].get("uri", "")).rsplit("/", 1)[-1] or None
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return None
    return text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None


class NoSuchFile(Exception):
    """「可以讀」給的檔對不到清冊（第五輪 S2）：守門直接擋，不跳允許詢問。"""


def _read_label(vault, cwd, arg):
    """「可以讀」理由句的檔：照 kb ruling add 同一套（rulings.file_entry）對到清冊條目，回「別名/上一層夾/檔名」（同名檔分得出來，
    第五輪 S2）；磁碟路徑先接對話的 cwd。對不到丟 rulings.RulingRefused。"""
    from kb._lib import inventory, rulings
    text = str(arg or "").strip()
    if not text.startswith("file://") and not (_FILE_ID.match(text) or text.startswith("out-")):
        text = normalize(text, cwd)
    entry = rulings.file_entry(vault, text)
    alias, rel = inventory.split_uri(entry["locations"][0]["uri"])
    return "/".join([alias] + rel.split("/")[-2:])


def _saved_exists(vault, name):
    """這台已經存了同名的密碼嗎（kb unlock save 會蓋掉它）。名稱不合格 kb 會拒絕、不是 Windows 存不了：不問；其他讀不到照問。
    只讀知識庫編號，沒有編號就是從沒存過（不像 unlock.find 會建 vault.json）；憑證管理員的名字不分大小寫，比的時候也不分（資安二 A9）。"""
    import unicodedata
    from kb._lib import unlock, vault as vault_lib

    def fold(text):
        return unicodedata.normalize("NFKC", str(text)).casefold()
    try:
        want = fold(unlock.check_name(name))
        vid = vault_lib.vault_id(vault)
        if not vid:
            return False
        base = f"{unlock.PREFIX}/{vid}/"
        for target in unlock._backend().targets(base):
            kind, _, saved = target[len(base):].partition("/")
            if kind in unlock.KINDS and saved and fold(saved) == want:
                return True
        return False
    except (unlock.Refused, ValueError):
        return False
    except Exception:  # noqa: BLE001  憑證管理員讀不到：看不出會不會蓋掉，照問
        return True


def _has_hidden(vault, alias=None):
    """登記表裡有「不想讓 AI 看到」（hidden）的排除嗎；有就不分是哪一條，include 一律問（目標的解法跟 kb 的 cwd 有關，猜不準）。
    alias 給了只看那個來源的（folders remove、locate，資安二 A1；別名照 kb 一樣不分大小寫）。"""
    from kb._lib import sources as sources_lib
    try:
        raw = sources_lib.load_raw(vault)
        srcs = [src for src in raw.get("sources") or [] if isinstance(src, dict)]
        if alias is not None:
            want = str(alias).strip().casefold()
            srcs = [src for src in srcs if str(src.get("alias", "")).casefold() == want]
        rows = [ex for src in srcs for ex in src.get("excludes") or []]
        if alias is None:
            rows += list(raw.get("vault_excludes") or [])
        return any(ex.get("kind", "hidden") == "hidden" for ex in rows if isinstance(ex, dict))
    except Exception:  # noqa: BLE001  讀不到登記表：照問
        return True


def _snapshot_flag(word):
    """這個字會被 argparse 當成 --snapshots 嗎（縮寫也算）。照字認、不等 argparse 拆過：要問的寧可先問。"""
    return len(word) > 2 and "--snapshots".startswith(word)


def _purges_snapshots(text):
    """包在 bash -c 這類裡的 folders purge --snapshots；text 是殼會接回去的拆字已接好的。"""
    found = set(re.findall(r"[a-z]+", text))
    return {"folders", "purge"} <= found and any(map(_snapshot_flag, re.findall(r"--[a-z]+", text)))


def _plain(text):
    """殼會接回去的拆字（unl\\ock、"un""lock"、unl`ock）先接回去再比（第二輪審查 1）。"""
    return re.sub(r"[\\`'\"{}]", "", text.casefold())


def secret_action(command, tool, vault, cwd=None):
    """D-212：單一 kb 呼叫是不是要客戶按允許的開新口子動作：四種密碼動作（kb unlock get、kb ruling add --kind 可以讀、kb unlock authorize、
    kb convert --saved … --explicit）、網頁手機的 kb web access add／remove、kb web token set／forget（D-357）、
    登記工具夾 kb tools add（D-564，登記後那裡的程式不判內容）。是回理由句，不是回 None。參數照 kb 自己的 argparse 認（縮寫、--x=值、順序都一樣）；
    子命令那個字、或 unlock／ruling／convert 的參數裡有看不出實際值的字（變數、萬用字元），認不出來，照 ask。
    argparse 拆不過的不問：守門用的就是 kb.py 跑的那一份 argparse，拆不過 kb 就什麼都不做。
    #50：後面接 # 註解時殼不會把註解傳給 kb：每個可能的註解開頭都截掉再認一次，任何一種是密碼動作就問。
    PowerShell 下整句拆不過（_PARSE_FAIL）先不下結論：截掉註解後有一種是密碼動作就用那句理由；有一種拆得過又不是，放行
    （拆不過是因為帶了註解）；全都拆不過才照 ASK_UNKNOWN 問。"""
    parse_fail = clean = unknown = False
    for cut in [None] + cmdparse.comment_cuts(command, tool):
        ask = _secret_action_one(command if cut is None else command[:cut].rstrip(), tool, vault, cwd)
        if ask is _PARSE_FAIL:
            parse_fail = True
        elif ask == ASK_UNKNOWN:
            unknown = True  # 先看別的截法有沒有具體的密碼動作好講理由（註解裡的引號整句拆不過，#113 裁定 6）；最後照樣問
        elif ask is not None:
            return ask
        else:
            clean = True
    if unknown:
        return ASK_UNKNOWN
    return ASK_UNKNOWN if parse_fail and not clean else None


_PARSE_FAIL = object()  # _secret_action_one：PowerShell 下 argparse 拆不過（secret_action 再看截掉註解的版本）


def _ps_quote_trick(parsed):
    """PowerShell 5.1 傳參數給 python 不跳脫裡面的 "：參數有 " 又有空白或反斜線，python 拆出來的跟守門認的不一樣（資安審查 #5）。"""
    return any('"' in a and (any(c.isspace() for c in a) or "\\" in a) for a, _u in parsed)


def _secret_action_one(command, tool, vault, cwd=None):
    parsed = cmdparse.kb_argv(command, tool)
    if parsed is None:
        return ASK_UNKNOWN
    from kb import cli
    first = next((k for k, (a, _u) in enumerate(parsed) if not a.startswith("-")), None)
    if first is not None and parsed[first][1]:
        return ASK_UNKNOWN  # 子命令本身看不出來
    lead_ok = all(not u and (a in ("-h", "--help") or (a.startswith("--") and "--json".startswith(a) and len(a) > 2))
                  for a, u in parsed[:first or 0])
    if first is not None and lead_ok and parsed[first][0] in cli.COMMANDS and parsed[first][0] not in SECRET_COMMANDS:
        nxt = parsed[first + 1] if first + 1 < len(parsed) else None
        word = parsed[first][0]
        if word in ("folders", "web") and tool != "Bash" and _ps_quote_trick(parsed[first + 1:]):
            return ASK_UNKNOWN  # 引號花招能把子子命令換掉（folders 'include" x" '）：先於下面的放行（資安二 A2）
        if word == "folders":  # 只有 include、remove、locate 要看（資安審查 #4、資安二 A1）；其他 folders 子命令照常放行
            if nxt is not None and not nxt[1] and nxt[0] == "purge":
                rest = parsed[first + 2:]
                if any(_snapshot_flag(a) for a, _u in rest):
                    return ASK_PURGE_SNAPSHOTS
                return ASK_UNKNOWN if any(u for _a, u in rest) else None  # 看不出實際值的字可能就是 --snapshots
            if nxt is None or (not nxt[1] and nxt[0] not in FOLDERS_ASK_COMMANDS):
                return None
        elif word != "web" or nxt is None or (not nxt[1] and nxt[0] not in WEB_ASK_COMMANDS):
            return None  # 認得、又不是這三個子命令（web 也不是 access／token／public）：照常放行，不用載入整個 argparse
    if any(u for _a, u in parsed):
        return ASK_UNKNOWN
    argv = [a for a, _u in parsed]
    if tool != "Bash" and _ps_quote_trick(parsed):
        # Windows PowerShell 5.1 傳給 python 時不跳脫參數裡的 "：python 拆出來的跟這裡認的不一樣（資安審查 #5，B-557）
        return ASK_UNKNOWN
    import contextlib
    import io
    sink = io.StringIO()
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            args = cli.parse(argv)  # 只載那個子命令；認錯時自己退回全載，結果一樣（#108）
    except SystemExit:
        if tool == "Bash" or any(a in ("-h", "--help") for a in argv):
            return None  # --help 只印說明；Bash 傳參數跟這裡拆的一樣，拆不過的 kb 也拆不過，什麼都不做
        return _PARSE_FAIL  # PowerShell（或不知道哪個殼）：傳給 kb 的可能跟這裡拆的不一樣，secret_action 照問（資安審查 #5，B-557）
    command_name = getattr(args, "command", None)

    def m(word):  # 只對代入的名稱遮值；固定句不過遮值，「可能」這類字才不會被當成值遮掉（B-424 (1)）
        return credentials.mask_secrets(str(word), credentials.known_names(vault))
    if command_name == "unlock" and getattr(args, "unlock_command", None) == "get":
        return ASK_GET.format(m(args.name))
    if command_name == "unlock" and getattr(args, "unlock_command", None) == "forget":
        return ASK_FORGET.format(m(args.name))
    if command_name == "unlock" and getattr(args, "unlock_command", None) == "save" and _saved_exists(vault, args.name):
        return ASK_SAVE_OVER.format(m(args.name))
    if command_name == "folders" and getattr(args, "folders_command", None) == "include" and _has_hidden(vault):
        return ASK_INCLUDE.format(m(args.path))
    if command_name == "folders" and getattr(args, "folders_command", None) == "purge" and getattr(args, "snapshots", False):
        return ASK_PURGE_SNAPSHOTS  # 前面帶了全域選項、上面沒認到的
    if command_name == "folders" and getattr(args, "folders_command", None) == "remove" and _has_hidden(vault, args.alias):
        return ASK_REMOVE_HIDDEN.format(m(args.alias))  # 拿掉再加回來，hidden 那條就沒了（資安二 A1）
    if (command_name == "folders" and getattr(args, "folders_command", None) == "locate" and args.path
            and not args.clear and _has_hidden(vault, args.alias)):
        return ASK_LOCATE_HIDDEN.format(m(args.alias), m(args.path))  # 這台的位置不檢查排除對不對得上（資安二 A1）
    if command_name == "unlock" and getattr(args, "unlock_command", None) == "authorize":
        return ASK_AUTHORIZE.format(m(args.label), m(args.name))
    if command_name == "ruling" and getattr(args, "ruling_command", None) == "add":
        from kb._lib import rulings
        try:
            kind = rulings.kind_of(args.kind)  # 跟 kb ruling add 同一套（中文、英文值都認）
        except Exception:  # noqa: BLE001  不認得的種類 kb 會拒絕，照 ask 也無妨
            kind = None
        if kind in ("spoken_wins", "ruled_out"):
            return None
        if not args.file:
            return ASK_READ_ANY
        try:
            names = [_read_label(vault, cwd, f) for f in args.file]
        except rulings.RulingRefused:
            raise NoSuchFile() from None  # 對不到清冊：kb 也會拒絕，不跳詢問（第五輪 S2）
        except Exception:  # noqa: BLE001  清冊讀不到：認不出是哪份，照問
            return ASK_READ_ANY
        return ASK_READ.format("、".join(m(n) for n in dict.fromkeys(names)))
    if command_name == "convert" and args.saved is not None and args.explicit:
        label = _file_label(vault, args.target)
        return ASK_EXPLICIT.format(m(args.saved), m(label) if label else "那份檔")
    if command_name == "web" and getattr(args, "web_command", None) == "access":
        if args.access_command in ("add", "remove"):
            return (ASK_WEB_ADD if args.access_command == "add" else ASK_WEB_REMOVE).format(m(args.email))
    if command_name == "web" and getattr(args, "web_command", None) == "token":
        return ASK_WEB_TOKEN
    if command_name == "web" and getattr(args, "web_command", None) == "public":
        return ASK_WEB_PUBLIC.format(m(args.host) or "關掉對外")
    if command_name == "tools" and getattr(args, "tools_command", None) == "add":
        return ASK_TOOLS_ADD.format(m(args.folder))
    return None


def secret_in(command, tool, vault, cwd, root):
    """#50：串在一起的句子裡任何一段是密碼動作就回理由句（整句沒有 kb.py 不看，舊設計）。
    主判斷不拿註解：照串接、換行、管線切段（引號沒成對又有這三個字照問）。有 kb.py 的段是單一 kb 呼叫就照 secret_action 認；
    不是單一呼叫的段，有 unlock／ruling／convert（拆字接回去比）、或 kb.py 後面第一個字認不出，照 ASK_UNKNOWN
    （包在 bash -c、env、變數前綴、路徑放變數、夾了導向都算）。另一種切法照殼拿掉註解，只用來找出是哪個動作講理由，
    不會讓本來要問的變成不問。工具不知道時兩種殼都看。"""
    from kb import cli
    name = cmdparse.KB_SCRIPT.rsplit("/", 1)[-1]
    words = set(SECRET_COMMANDS)

    plain = _plain

    def has_word(text):  # web 要跟 access 或 token 一起出現才算（kb web status 這類不問）
        found = set(re.findall(r"[a-z]+", plain(text)))
        return (bool(words & found) or ("web" in found and bool(set(WEB_ASK_COMMANDS) & found))
                or _purges_snapshots(plain(text))
                or ("folders" in found and bool(set(FOLDERS_ASK_COMMANDS) & found)))  # 資安審查 #4：包起來的 folders include 也問

    def unclear_sub(seg):  # 每個 kb.py 後面的第一個字：- 開頭（全域選項會吃值，猜不準子命令）、或不是認得的非密碼子命令，算認不出
        text = plain(seg)
        for m in re.finditer(re.escape(name), text):
            rest = text[m.end():].split()
            if rest and (rest[0].startswith("-") or rest[0] not in cli.COMMANDS or rest[0] in words):
                return True
        return False
    if name not in command.casefold():
        return None
    unknown = False
    for powershell in ((False,) if tool == "Bash" else (True,) if tool == "PowerShell" else (False, True)):
        for comments in (True, False):
            segs = cmdparse.segments(command, powershell, comments)
            if segs is None:
                unknown = unknown or (not comments and has_word(command))
                continue
            for seg in segs:
                single = name in seg.casefold() and cmdparse.is_single_plugin_call(seg, root, cwd, tool)
                if single:
                    ask = secret_action(seg, tool, vault, cwd)
                    if ask is not None:
                        return ask
                elif not comments and (has_word(seg) or (name in seg.casefold() and unclear_sub(seg))):
                    unknown = True  # 不是乾淨的單一呼叫卻有這三個字（路徑放變數也算）、或 kb.py 後面認不出：寧可問
    return ASK_UNKNOWN if unknown else None


# D-601（#113）：kb 呼叫後面只接這些「只讀前一段輸出」的過濾，照單獨的 kb 呼叫判斷。只認 ASCII 空白與半形數字；
# head／tail 只在 Bash、Select-Object（select）只在 PowerShell；不知道是哪個殼不認。sort、wc、grep 類不收（D-601 放棄）
_N = r"[0-9]+"
KB_FILTERS = {
    "Bash": rf"(?:head|tail)(?:[ \t]+(?:-n[ \t]*{_N}|-c[ \t]*{_N}|-{_N}))?",
    "PowerShell": rf"(?i:(?:select-object|select)[ \t]+-(?:first|last)[ \t]+{_N})",
}
_KB_FILTER_TAIL = {tool: re.compile(rf"(?:[ \t]+2>&1)?((?:[ \t]*\|[ \t]*{f})+)[ \t]*\Z") for tool, f in KB_FILTERS.items()}


def kb_filter_call(command, tool):
    """D-601：整句是「kb 段（可接一個 2>&1）＋一或多段白名單過濾」時回 kb 段，否則 None。kb 段是不是本外掛的單一呼叫由呼叫端判。"""
    pat = _KB_FILTER_TAIL.get(tool)
    if pat is None or "|" not in command or cmdparse.KB_SCRIPT.rsplit("/", 1)[-1] not in command.casefold():
        return None  # 先便宜地篩掉，不對每句指令跑正規式（長空白會回溯）
    if tool == "PowerShell" and "--%" in command:
        return None  # --% 之後 PowerShell 不解析，2>&1 會變成傳給 kb 的字
    m = pat.search(command)
    if m is None:
        return None
    head = command[:m.start()].rstrip(" \t")
    if "\n" in head or "\r" in head:
        return None  # kb 段有換行不認（裁定 6：註解能藏換行）
    return head or None


def _vault_key(vault):
    return None if vault is None else normalize(str(vault), None)


def cd_kb_call(command, tool, cwd, root, vault=None, sources=None):
    """#83（D-559）：「cd <一個固定的夾> &&（PowerShell 也可 ;）單一 kb 呼叫」回 (kb 那段, cd 之後的夾)，否則 None。
    目標夾要存在；kb.py 路徑照 cd 之後與原 cwd 都要認得出是本外掛的（cd 沒切成時跑的也是同一支）；
    目標是排除夾或含排除夾（Z10／Z10b）的不算，照一般規則判（review：kb 的相對路徑會對著它）。"""
    pre = cmdparse.cd_prefix(command, tool)
    if pre is None:
        return None
    at, target = pre
    try:
        new_cwd = normalize(target, normalize(cwd, None))
    except (OSError, ValueError):
        return None
    rest = command[at:]
    if not _isdir(new_cwd) or not cmdparse.is_single_plugin_call(rest, root, new_cwd, tool) \
            or not cmdparse.is_single_plugin_call(rest, root, cwd, tool):
        return None
    if vault is not None and sources is not None and classify(new_cwd, normalize(vault, None), sources)[0] in ("Z10", "Z10b"):
        return None
    return rest, new_cwd


def _unmoved(vault):
    """還沒搬進這台的夾的舊庫（migrate.needs_relocate）。migrate 載入要好幾百毫秒：這台搬完了、或 .system/ 底下沒有舊位置的檔就不載。"""
    if vault is None or machine.machine_dir(vault, machine.RELOCATED_MARK).is_file():
        return False
    try:
        names = os.listdir(Path(vault) / machine.SYSTEM)
    except OSError:
        return False
    if all(n in machine.SHARED or n.endswith((".lock", ".tmp")) for n in names):
        return False
    from kb._lib import migrate
    return migrate.needs_relocate(vault)


def _finish_first(call, tool, vault, cwd):
    """B-851 裁定 4：舊庫搬完之前，kb 只放行單獨的 upgrade --finish，其他要先擋（先寫再搬，舊日程會從清單消失）。
    call 是那段單一 kb 呼叫，None 是跟別的指令串在一起；--vault 指到別的庫時那個庫也看。"""
    argv = (cmdparse.kb_argv(call, tool) or []) if call else []
    words = [a for a, _u in argv]
    if [w for w in words if w != "--json"] == ["upgrade", "--finish"]:
        return False
    vaults = [vault]
    for i, w in enumerate(words):
        name, eq, value = w.partition("=")
        if len(name) > 3 and "--vault".startswith(name):  # argparse 認縮寫（--va）
            value = value if eq else (words[i + 1] if i + 1 < len(words) else "")
            vaults.append(find_vault(normalize(value, cwd)) if value else None)
    return any(_unmoved(v) for v in vaults)


def decide(payload):
    """照 tool_name 分流。回 Decision(decision, zone, reason_code, reason, ledger_rows, vault)。"""
    global _OUTER_SEEN
    _OUTER_SEEN = {}  # 上層 vault 每次判斷重新找、這一次裡重用；結束就關掉
    try:
        with paths_lib.remembering():  # 同一條路徑的 realpath 這次判斷內只問一次（丁）
            return _decide(payload)
    finally:
        _OUTER_SEEN = None


def _decide(payload):
    tool = payload.get("tool_name", "") or ""
    ti = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    vault = find_vault(cwd)
    if tool == "Monitor":  # Monitor 跑的是殼的指令：照 Bash 判（資安二 B12）；只開 WebSocket 的沒有指令，不表態
        if not ti.get("command"):
            return Decision("pass", "", "", "", [], vault)
        tool = "Bash"

    if tool in SHELL_TOOLS:
        command = ti.get("command") or ""
        root = str(plugin_root())  # 以自己的 __file__ 為準，不信 CLAUDE_PLUGIN_ROOT（S1）
        sources = sources_lib.load(vault, old_place=True) if vault is not None else None  # 先讀：sources.json 壞掉時 kb.py 也不自動放行
        if (tool == "PowerShell" and cmdparse.CURLY_QUOTES & set(command)
                and cmdparse.KB_SCRIPT.rsplit("/", 1)[-1] in command.casefold()):
            # PowerShell 把彎引號當引號：任何子命令的文字參數都拆得開、能夾帶別的陳述式，直接擋；Bash 裡是普通字，照常認（第四輪）
            return Decision("deny", "", "curly_quote", CURLY_REASON, [_row(tool, "deny", "", "curly_quote", command)], vault)
        body = command[cmdparse.env_prefix(command, tool):]  # 裁定 8：認得的編碼前綴拿掉，照單獨的 kb 呼叫判
        single = cmdparse.is_single_plugin_call(body, root, cwd, tool)
        call, call_cwd, call_vault = body, cwd, vault
        if not single and not payload.get("agent_id"):
            # D-601：kb 接白名單過濾，照那段 kb 呼叫判（密碼動作照 secret_action 問）。子代理照舊：hook 的 AGENT_ALLOW
            # 檢查拿整句拆參數，| head 會被當成名稱（entity render 不帶名稱的擋就失效）
            kb_part = kb_filter_call(body, tool)
            if kb_part is not None and cmdparse.is_single_plugin_call(kb_part, root, cwd, tool):
                single, call = True, kb_part
        if not single:
            pre = cd_kb_call(command, tool, cwd, root, vault, sources)
            other = pre is not None and _vault_key(find_vault(pre[1])) != _vault_key(vault)
            if pre is not None and not (other and payload.get("agent_id")):
                # #83：cd <夾> 接單一 kb 呼叫，算單一呼叫，照 cd 之後的夾判；子代理 cd 到別的知識庫或知識庫外照一般規則判
                # （測試第 1 輪裁定 6、11）
                single = True
                call, call_cwd = pre
                # cd 到知識庫外：hook 照原 cwd 的知識庫管（子代理範圍、自帶旗標照擋，review 1）
                call_vault = find_vault(call_cwd) or vault
        if skips_unreadable(call if single else command, single):
            return Decision("deny", "", SKIP_UNREADABLE, SKIP_UNREADABLE_REASON,
                            [_row(tool, "deny", "", SKIP_UNREADABLE, command)], vault)
        if ((single or cmdparse.KB_SCRIPT.rsplit("/", 1)[-1] in command.casefold())
                and _finish_first(call if single else None, tool, call_vault, call_cwd)):
            return Decision("deny", "", RELOCATE_FIRST, RELOCATE_FIRST_REASON,
                            [_row(tool, "deny", "", RELOCATE_FIRST, command)], call_vault)
        if single or cmdparse.KB_SCRIPT.rsplit("/", 1)[-1] in command.casefold():
            try:  # 單一呼叫照 secret_action（含後面接註解，#50）；串在一起的照 secret_in 逐段看
                ask = (secret_action(call, tool, call_vault, call_cwd) if single
                       else secret_in(command, tool, vault, cwd, root))
            except NoSuchFile:
                return Decision("deny", "", NO_SUCH_FILE, NO_SUCH_FILE_REASON,
                                [_row(tool, "deny", "", NO_SUCH_FILE, command)], vault)
            if ask is not None:
                from kb._lib import batches
                if batches.unattended() and (ask == ASK_PURGE_SNAPSHOTS or _purges_snapshots(_plain(command))):  # 沒人可答：擋（B-863）
                    return Decision("deny", "", SECRET_ACTION, UNATTENDED_SNAPSHOTS,
                                    [_row(tool, "deny", "", SECRET_ACTION, command)], call_vault)
            if ask is not None:  # D-212：開新口子的密碼動作要客戶按允許；前綴讓 AI 知道要停下來請客戶按（第五輪 S1）
                reason = ASK_PREFIX + ask  # 代入的名稱在 secret_action 裡遮過（B-424 (1)）
                return Decision("ask", "", SECRET_ACTION, reason, [_row(tool, "ask", "", SECRET_ACTION, command)], call_vault)
        if single:
            return Decision("allow", "", "", KB_CALL_REASON, [], call_vault)
        if vault is None:
            return Decision("pass", "", "", "", [], None)
        return _judge_shell(tool, command, cwd, vault, sources)

    if tool in FILE_TOOLS:
        if tool == "NotebookEdit":
            target = ti.get("notebook_path")
        elif tool in ("Glob", "Grep"):
            target = ti.get("path") or cwd
        else:
            target = ti.get("file_path")
        if vault is None or not target:
            return Decision("pass", "", "", "", [], vault)
        sources = sources_lib.load(vault, old_place=True)
        if tool in ("Glob", "Grep"):
            target_n = normalize(str(target), cwd)
            # 第十一輪補：path 含萬用字元時，萬用字元前的前綴夾先做區判斷（Glob path "../raw/行政/*" 要 Z10b）
            if cmdparse.is_wildcard(str(target)):
                d = _file_tool(tool, _pattern_head(target_n), cwd, vault, sources)
                if d.decision == "deny":
                    return d
            # 第十一輪保底：path 或樣式含 { 時，{ 之前的資料夾先做區判斷（Glob path "../raw/行政/{薪資,x}/*" 要 Z10b）
            for n, (text, base) in enumerate(((str(target), cwd), (str(ti.get("pattern") or ""), target_n),
                                              (str(ti.get("glob") or ""), target_n))):
                head = cmdparse.brace_head(text) if "{" in text else None
                if head is not None:  # 整夾找字只看 path；pattern、glob 推出的前綴夾不算（review F1）
                    d = _file_tool(tool, normalize(head, base), cwd, vault, sources, search=n == 0)
                    if d.decision == "deny":
                        return d
            # pattern／glob 帶絕對路徑或 .. 時，它的固定前綴也是讀的目標（審閱補）
            # 相對的也算（Glob pattern "客戶/薪資/*"、path 是知識庫根，資安二 B11）
            pattern = str(ti.get("pattern") or ti.get("glob") or "").replace("\\", "/")
            if pattern and "/" in pattern.rstrip("/"):
                head = normalize(_pattern_head(pattern), target_n)
                d = _file_tool(tool, head, cwd, vault, sources, search=False)
                if d.decision == "deny":
                    return d
            if (tool == "Glob" and "**" in pattern and sources.vault_excludes
                    and target_n == normalize(vault, None) and not cmdparse.is_wildcard(str(target))):
                # 從知識庫根往下找每一層：會列出不讀的夾裡的檔名（資安二 B11）；根本身照 Z8
                return Decision("deny", "Z10b", "excluded_inside", EXCLUDED_INSIDE_REASON,
                                [_row(tool, "deny", "Z10b", "excluded_inside", target)], vault)
            # B-425 (a)（T-7 後）：Glob 樣式是單一檔名、而且 path 底下的排除夾全是 unused 時，不判 Z10b，
            # 改判「path／檔名」這個檔（像密碼的檔名照走憑證那道、檔名剛好是不讀夾的名字照 Z10）；path 本身在不讀夾裡照 Z10。
            # Glob 的單一檔名實測也會往下找、列出不讀夾裡同名檔的路徑：unused 可以接受，hidden 連檔名都算要清的（D-174），照舊擋 Z10b
            if (tool == "Glob" and _single_filename(ti.get("pattern")) and "{" not in str(target)
                    and not cmdparse.is_wildcard(str(target))
                    and classify(target_n, normalize(vault, None), sources)[0] == "Z10b"
                    and not _hidden_exclude_under(sources, target_n)):
                return _file_tool(tool, target_n + "/" + str(ti["pattern"]), cwd, vault, sources)
        return _file_tool(tool, str(target), cwd, vault, sources)

    return Decision("pass", "", "", "", [], vault)
