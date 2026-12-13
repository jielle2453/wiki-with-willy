# 建置的每一步

步名對照（`kb build done|redo <步>` 用左邊的）：env 環境、setup 訪談、inventory 盤點、sample 抽樣、cards 全量整理、names 確認名字、synthesis 綜合卡、adopt 收舊 wiki、tags 標籤、obsidian Obsidian、finish 交付報告。跟她說話只用中文的步名。

每一步：動到客戶東西的（登記夾、不讀哪些、解密）先講要做什麼、說好才做；其他直接做 → 做完跑 `kb build done <步>` → 接著下一步（D-194）。

這份檔裡別的 skill 的檔都寫成相對本 skill 資料夾的路徑（`../ingest/…`、`../manage/…`），接在 SKILL.md 給的 skill 資料夾後面讀。

## 環境

- 跑 `kb build env --json`：`ok` 的不用講；`warn`、`fail` 講是什麼、會怎樣、怎麼辦，能自己處理的先處理。
- Python（python）`fail`（太舊）：自己裝（`winget install Python.Python.3.12`），跳出系統管理員視窗請客戶按「是」，一次講一步；裝好請客戶關掉 Claude 重開再打一次 build；這項沒過不建。
- 信任（trust）`fail`：一步一步帶客戶按「信任」（講畫面上會看到的字、按哪裡，按完說一聲）；沒按的話每一步都會被問、自動模式也會被擋。`warn` 是看不出來，問客戶按過沒有。
- 智慧型應用程式控制（sac）：開著沒擋到我們的，一句帶過；「評估中」講它之後可能自己打開，到時被擋的會在這一項看到。她問「要關嗎」→ 白話講：這是 Windows 擋沒有數位簽章的程式的保護，關了以後可能要重灌才開得回來；不建議關，被擋到的那項先不用或換方法、寫進報告；關不關她決定，你不代關。
- PDF 元件（pdf）帶 `fix`：講缺了的話 PDF 都讀不到、要不要現在裝（大約一分鐘、要網路、裝在這台電腦使用者自己的工具夾，不動系統）；說好才跑 `kb office setup`，裝完再跑一次 `kb build env --json` 看那一項。「被擋」的照 sac 那點講。
- Office（office）：`warn` 講做不到的事（轉 PDF、重算 Excel），讀檔不受影響；帶 `fix` 的照 PDF 那點問要不要裝做文件的工具。
- 磁碟（disk）`warn`：講剩多少、建議先清出空間。
- 舊 llm-wiki（old_wiki）`fail`：兩套同時開會注入兩份規則、互搶；自己跑 `claude plugin disable` 停用 llm-wiki，不行再一步一步帶客戶到外掛頁停用（舊的 vault 留著不動，只是沒有 AI 在顧），停好再跑一次 env 確認；`warn` 看一眼是停用的。
- 還沒建知識庫時 `after` 是 `kb build start`：先講「要在這個資料夾建知識庫（幾個夾與設定檔）」，說好才跑。python 或舊 llm-wiki 是 `fail` 先處理好再建；其他項 `warn`、`fail` 講清楚後可以建，之後再補。已經建好、又回到這步的，`after` 照它給的跑。
- `kb build start` 被擋：印的那句原句照貼。是「另一個對話正在建置」照 SKILL 分辨的接手那條；是「這裡已經是建好的知識庫」就帶客戶換一個空資料夾開對話。

## 訪談

只問用得到的（D-191）。有事先填好的設定檔照 D-052 只問缺的。設定檔的欄位照 `kb profile show --json` 給的欄位與指令範本寫。

- 先問有沒有事先填好的客戶設定檔：有就 `kb profile apply --from "<那份>"`；讀不懂照它回的節與列講，改好再跑一次。套好後複述讀到什麼，下面只問缺的。
- 資料夾在哪：每個 `kb folders add "<路徑>"`，先照 `--check` 講份數與有密碼的份數，說好才登記（拒絕怎麼講看 `../manage/references/sources.md`）。
- 哪些不讀與理由：不想讓 AI 看到的 `kb folders exclude "<別名/相對路徑>" --kind hidden --reason "<她的話>"`；只是用不到的 `--kind unused`。
- 公司或她自己叫什麼、有沒有別的叫法：記進設定檔第五節（關於你）。
- 哪些資料只記種類不記值（第三節）：預設已有身分證、帳號、密碼這些；問有沒有別的不想讓你抄下來的，記成「只記種類」（整份不要整理的記成「不整理」）。
- 幾個人用：照她的原話 `kb build set people "<她的話>"`。話裡有數字就一起設好設定檔的人數；設定檔建好後數字沒進去、或抓不到數字，問一次再 `kb profile set people <N>`。2 人以上順便問這台是誰在用（預設 `kb who` 給的名字），答了 `kb who set <名字>`。
- 幾個人用：照她的原話 `kb build set people "<她的話>"`。
- 多人用時多問（D-302、D-323、D-324、D-326；設定給服務人員看 `team.md`）：
  - 「團隊有沒有共用的 OneDrive、Google Drive 或 NAS 夾？」有就 `kb folders add` 登記（多人時預設 `shared: true`）；沒有的建議開一個（原檔留在雲端、git 只放 willy 產的文字），真的不要的原檔才放在知識庫裡，太大的檔 willy 會自己排除在 git 外並問要不要搬。
  - 多人時在團隊雲端開一個暫存區夾，登記成 `暫存區`。
  - 講明資料去哪：git 主機存一份 willy 產的文字（卡、口述、日程、設定、紀錄），原檔與暫存區在團隊雲端硬碟；AI 讀與回答時內容會送到 Claude，自架只保護存放這段。
  - 提醒：只有部分人能看的資料，先別放進共用的知識庫；想讓同事看到的放團隊雲端硬碟。只給自己的、不想讓 AI 看的，放進來後說一句設成不讀，不預先建。
- 以前有沒有用過別的 wiki 或筆記：舊 llm-wiki 的照 `adopt.md` 第一節；其他筆記照一般資料夾登記。
- 不問：型別表與每類最想知道什麼（AI 從抽樣定）、提醒幾天前（用預設）。
- 精確數字：訪談後判斷這位客戶要不要（會計、報稅、財務這類），要的話 `kb profile add 偏好` 記一條「數字先核對再答」，建置報告寫一句；answer 照偏好先核對再答。
- 沒有資料夾的客戶：不用登記；`done setup` 後直接到報告（記了舊 wiki 的話先收舊 wiki，D-044），之後她說的話記在綜合卡，檔案放暫存區。

## 盤點

- 跑 `kb build facts --json`，講：每個來源幾份（`files`，跟登記時講的同一個數；`duplicates` 有數字就加一句幾份內容重複、只做一張卡）、主要是什麼格式、分成哪些夾；讀不到幾份與原因（有密碼的之後給密碼或說哪一份可以讀、舊格式另存新格式、只在雲端的按右鍵保留在這台電腦）；`estimate` 的時間照講，`usage` 有句子就加這一句。不講 token、金額、換算幾次問答（D-199）。
- 接著一定問「這次建置要不要派製卡助手？派的話在背景做、比較快（`estimate.text`），這期間可以繼續；不派的話我一份一份做、要等比較久（`estimate.alone_text`）」，答了跑 `kb build set helper on|off`；再帶一句「之後平常整理，份數多時我會再問。」（只管這次建置，D-561）
- 她說要做才 `kb build done inventory`（沒答派不派會擋）。

## 抽樣

- 從 facts 挑 10 份左右：跨不同的夾與格式，避開讀不到的；從 `kb cards todo --json` 的 `new` 拿編號，跑 `kb cards dispatch --ids <f-…,f-…> --json`，等它做完（還在跑時 `done sample` 會擋）。
- 做完用 `kb cards list --json` 找到那幾張卡讀過，配上 facts，自己定型別表、狀態詞、卡型，只講一句「我會照案子、廠商來整理，之後想改跟我說」（D-192）；哪幾個名字看起來是同一個留到確認名字。
- 她要改的經 kb 寫：型別與卡型照 `kb profile show --json` 的範本加或改，型別改名、合併先 `kb profile type rename|merge … --check` 看影響再做（舊名只在卡的待補型別裡、型別表沒有時，rename 照樣做：新名不在型別表會回問題問大類，照結果帶 `--category`）；實體 `kb entity rename|merge`。
- 每類最想知道什麼：從抽樣的卡自己推、記進設定檔第四節，有疑問照 R-06 問。

## 全量整理

- `kb cards todo --json` 看 `plan`；份數多那題（`asks` 裡 `id` 是 batch 的那題）她在盤點時已經說好，照它「現在做」那個結果的 `then` 做，不再問。
- `kb cards dispatch --json` 做到 `done`；`plan` 有 `cards` 那步（線上文件、密碼檔）照 `../ingest/references/carding.md` 自己做。
- 今天做不完：她說「先到這裡」照 `../ingest/SKILL.md` 骨架的「客戶說停」做；隔天再打 build 就從這步接著做（D-190）。
- `done cards` 被擋「還有 N 份」：多半是還在跑或剛放進來的，再跑一次 dispatch。

## 確認名字

- `kb cards todo --json`：`plan` 的 `names` 每個照 `../ingest/references/carding.md` 第十一節判斷，有把握的跑 `kb entity accept <名>`（記成 AI 判斷，D-202）。
- 有疑慮的：重跑 `kb cards todo --json`，`asks` 裡名字那幾題建置時一次全列（不受一次問一件的限制），每題一行：名字、掛幾份、你的疑慮（可能跟哪個是同一個、分不清是人還是公司），先講猜測；她一題一題答，照那題的結果跑。
- 最後一句講直接登記了幾個、問了幾個，要看名單或有不對的跟我說（`tell` 有那句就照貼）。

## 綜合卡

- 到門檻的全部寫（D-201）：`kb cards dispatch --json` 做到 `done`；`approval` 有帶就直接跑它的 `do`，不問。製卡助手回報的字典外那幾行先記著，到標籤那步一起提，這步不問。

## 收舊 wiki

照 `adopt.md`。

## 標籤

- 先問她平常會不會照條件找（例：做水電的廠商、在意醫療的客戶）；她說不用就 `kb build done tags`（第八節空的也過）。
- 要的話：`kb profile show --json` 看第一節的型別與第八節已有的欄；`kb entity list --json` 找各型別 `has_card` 的實體（綜合卡在 `<型別夾>/<名稱>/<名稱>.md`，型別夾前面有編號，例：`01 案子/信義王/信義王.md`），一個型別讀一輪它們的綜合卡（超過 `build status` 給的 `tag_suggest_cards_max` 張就挑那麼多張讀），提出最常出現的幾類條件、每類的詞與各有幾張（例：工種：水電 3、木作 2、磁磚 1），之前記著的字典外那幾行也併進來，一欄一行列給她。只用卡上寫得到的，不自己編條件。
- 她刪、改名、說好之後，一欄一個指令：`kb profile add 標籤 型別=<型別> 欄名=<欄> 詞=<詞、詞…>`，一張卡能同時有好幾個詞的加 `可多選=✓`。
- 加完程式會把那個型別的綜合卡標成要補標籤；接著 `kb cards dispatch --json` 做到 `done`（原因只有補標籤的只改檔頭的標籤行，內文不動），補完再 `kb build done tags`；被擋照那句講。

## Obsidian

這一步沒有前提，她不用 Obsidian 也能建完（D-259）：問一句、她說不用就直接 `kb build done obsidian`。沒登記資料夾的建置也走這一步。

- 先問她平常會不會用 Obsidian 看這些資料（首頁會把手上的事、待辦、要她確認的放在一起，也能用一個框找檔）；不用就跳過。
- 跑 `kb obsidian status --json`，四項講白話：`installed` 這台電腦有沒有裝 Obsidian、`registered` 這個知識庫 Obsidian 登記了沒、`plugin` 首頁外掛放了沒（`kb init` 會放，沒放好 `open` 會補）、`outer` 知識庫是不是在她原本的 Obsidian 資料夾裡（不是 `null` 就是）。`outer` 不是 `null` 時跟她說「你原本的 Obsidian 資料夾裡就看得到，不用另外開一個」。
- 沒裝：請她到 obsidian.md 下載安裝，裝好再說一次；不替她裝。
- 裝了：先說一聲「Obsidian 第一次打開會問要不要信任這個資料夾的外掛，請按『信任』」，她說好才跑 `kb obsidian open`。`outer` 是 `null`：它會替她把知識庫加進 Obsidian 並打開，她不用自己挑資料夾（選到上一層資料夾外掛和設定都讀不到）。`outer` 不是 `null`：跟她說「會打開你原本的 Obsidian 資料夾，按左邊的首頁按鈕就看得到」。
- 被擋「先關掉 Obsidian 再說一次」：Obsidian 開著的時候加不進去，請她關掉再說一次；其他被擋照印的那句講。
- 打開後請她看一眼：首頁出現了、左邊檔案樹看得到她的資料夾；做完或她說不用，跑 `kb build done obsidian`。

### 網頁（要用網頁的客戶才做）

這台電腦上會一直有一個小伺服器在跑，打開網址看得到一頁、可以跟 AI 對話（D-350、D-351、D-356）。要用網頁的客戶，做完這一小節再跑 `kb build done obsidian`。

網頁在這台電腦上不用登入，假設這台電腦一個 Windows 帳號一個人用、沒有別人的帳號（別的帳號也打得開網頁、叫得動 AI）；有別人的帳號就先別開網頁，記進交付報告（B-564）。

- 裝 Claude Code 命令列版：照 Anthropic 官方的安裝說明裝（網頁對話背後叫的就是它，D-356 第 3 點）。
- 在命令列跑一次 `claude`，讓她用她自己的帳號登入（Anthropic 的流程，我們不碰帳號密碼、不幫她打），登入好就關掉。
- 跑 `kb web on`，用瀏覽器開它回的網址（`http://127.0.0.1:47831/`，一分鐘內打得開），看得到「主機連線中」。打不開跑 `kb web status` 看排程與伺服器，排程設不起來照印的那句講。
- `kb web status` 的「Claude：」那行要是一個路徑；寫「沒找到」就是上面沒裝好，裝好再看一次。
- 在網頁下面的對話框說一句「你好」，AI 有回就好了（第一句要等幾秒）。
- 電源設成插電時不睡眠：設定 → 系統 → 電源 → 「插電時，在以下時間後讓裝置進入睡眠狀態」選「永不」。
- 打開「設定 → 帳戶 → 登入選項 → 使用我的登入資訊，在更新後自動完成設定」（Windows 更新重開機後自動登入並鎖畫面，小伺服器才會起來；D-356）。灰的或沒有這個選項就記進交付報告。

#### 手機與平板（要用手機的客戶才做）

手機經她自己的 Cloudflare 通道連回這台電腦，用信箱收驗證碼登入（D-357）。這台電腦要一直開著（上面那步的不睡眠）。

- 她自己的 Cloudflare 帳號：用她的信箱註冊免費方案（帳號是她的，我們不拿她的密碼），請她到「管理帳戶 → 成員」把我們的信箱加成成員，之後由我們設；設完最後一步會請她把我們移除。
- 網域：她買一個（`.com` 一年約 10 美元，買在她的帳號）或已經有的，掛到她的 Cloudflare。
- Zero Trust：第一次進去選一個團隊名稱（免費方案），記下團隊網域（`xxx.cloudflareaccess.com`）。
- 通道：Zero Trust → 網路 → Tunnels 建一條，這台電腦裝 `cloudflared`，用系統管理員的命令列跑它給的 `cloudflared service install <權杖>`；公開的網址（例如 `willy.她的網域`）指到 `http://127.0.0.1:<kb web status 的連接埠>`。其他設定不要動，特別是**不要設 HTTP Host Header（`httpHostHeader`）**：小伺服器靠 Host 分辨外面來的請求，改成本機的名字會讓外面的請求不用登入。
- Access 應用：Zero Trust → Access → 應用程式，新增「自架」，網域填上面那個網址；登入方式只留「一次性驗證碼」；工作階段時間設最長（一個月）；policy 動作「允許」，名單放她的信箱。
- 記下 Access 應用的 AUD 標籤、帳號編號、應用編號、policy 編號，跑 `kb web public --host <網址> --team <團隊網域> --aud <AUD> --account <帳號編號> --app <應用編號> --policy <policy 編號>`。
- 開權杖：我的設定檔 → API 權杖 → 自訂，權限「Access: Policies Edit」加「Access: Apps and Policies Read」，帳號只選她這個；跑 `kb web token set`，把權杖貼進去按 Enter（不顯示；只存在這台的認證管理員）。
- 跑 `kb web access list`，看得到她的信箱就好了；`kb web status` 的「手機網址」「加減登入名單」「Cloudflare 權杖」三行都要是好的。
- 她的手機打開那個網址：輸入信箱、收驗證碼登入，看得到首頁；照首頁上面的提示加到主畫面（iPhone：分享 → 加入主畫面），之後從主畫面打開。
- 最後在 Cloudflare 用那把權杖試一次動不到網址與通道（例如讀 DNS 或通道清單要被拒絕；D-357，第一位客戶建置時一定要做），結果記進交付報告。
- 收尾：請她到「管理帳戶 → 成員」把我們的信箱移除，我們不留改她登入名單、通道的權限；之後要我們再幫忙設，再請她加回來。移除前確認上面那把權杖是她自己登入時開的（我們帳號開的會跟著失效，不是的話請她登入重開一把、再跑一次 `kb web token set`）；移除後再看一次 `kb web status` 三行都好，記進交付報告。

#### Duet 連接器（要在 Claude 手機或網頁版用知識庫的才做；先做完上面手機那段）

一台一個連接器，讀這台開給 Duet 的所有庫；能寫的只有日程（D-587、D-584）。

- 在要開放的庫跑 `kb web mcp on`（每個庫各跑一次；`kb web mcp status` 看開了哪些）。
- Access 應用：用手機那個應用（同一個網址、同一個 AUD，`kb web public` 記的那個），policy 照舊只放她的信箱；在應用設定打開 **Managed OAuth**（讓 Claude 用 OAuth 登入），允許的回呼網址加 `https://claude.ai/api/mcp/auth_callback`。
- Claude（她的帳號）→ 設定 → 連接器 → 新增自訂連接器，網址填 `https://<手機網址>/mcp`，按連線後用她的信箱收驗證碼登入。
- 驗：在 Duet 問「這週有什麼日程」要看得到、每筆有庫名；標一件完成再叫它退回，日程回到原樣；用名單外的帳號連要被擋（403）。結果記進交付報告。

## 交付報告

- `kb build report --facts --json` 拿數字與清單；`given_up`（沒做成的，`self` 是你自己做的）與 `adopt_skipped`（舊 wiki 裡檔名像密碼、沒讀的）寫進「讀不到的」或「要你決定的」。
- 照 SKILL.md 參考那節給的報告範本（`build-report.md`）寫成白話：六個 `##` 標題都留著，沒內容的留空（程式會拿掉），「數字」那段留空（程式接上）；不寫檔案內容細節、英文或內部編號。用 Write 存到 `build status` 的 `do` 給的工作區路徑。
- 跑 `kb build report --from "<那份>"`：說少了或多了哪一段就照改再跑。
- 對話裡講三句重點：資料去了哪、怎麼開始問、還有什麼要她決定；問她要不要現在試問一個問題。最後 `kb build done finish`。
