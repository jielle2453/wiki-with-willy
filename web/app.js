// willy 網頁（#74 第 3 份「網頁首頁與看卡」）：首頁、找卡、看卡、隨手記；對話在右欄（chat.js 的 window.WillyChat）。
// 網址用 hash：#/（首頁）、#/find?q=…（找卡）、#/page/<相對路徑>（看卡）、#/note（隨手記）、#/chat（手機的對話分頁）。
// 畫面上的字一律用 textContent 放，只有 md.js 轉好的 HTML（已先跳脫）用 innerHTML。日期都用 kb 給的，網頁不自己算今天（D-252）。
// 手機（第 4 份，D-357、D-358）：/api/status 連不上、逾時 5 秒或回的不是 JSON → 離線：最上面一條「主機沒開，這是 X 的資料」、
// 首頁與看過的卡用 sw.js 存著的；打勾、改日期、新增、隨手記、傳檔、跟 AI 講的先排進 queue.js，打開、切回來、online、
// 主機又連得到時照順序送；搜尋、開原檔、「要你確認的」要主機。手機或平板不是從主畫面開的，首頁最上面提示加到主畫面。
(function () {
  "use strict";

  var STATUS_EVERY = 30000;
  var RECOVER_EVERY = 5000;  // 判成主機沒開後多久試一次（裁定 21）
  var STATUS_TIMEOUT = 5000;
  var HOME_EVERY = 60000;
  var TOAST_MS = 10000;
  var UPLOAD_MAX = 50 * 1024 * 1024;
  var NOTE_DELAY = 1500;
  var WIDE = "(min-width: 900px)";
  var AGENDA_PAGE = "系統/日程.md";
  var INDEX_PAGE = "總目錄.md";
  var PENDING_PAGE = "系統/待處理.md";
  var CARDS_DIR = "檔案索引";
  var AGENDA_KEY = "willy.agendaView";
  var CARDS_TTL = 60000;
  // 待處理的種類（照 kb 的 pending.SECTIONS）：[圖示, 小標籤, 顏色]
  var PENDING_KINDS = {
    missing_file: ["search-x", "原檔不見", "red"], unreadable: ["file", "讀不到", "amber"], close: ["circle-check", "要確認結案", "green"],
    conflict: ["triangle-alert", "兩份寫法不同", "amber"], script_touched: ["shield-alert", "程式動到的檔", "gray"],
    lint: ["heart-pulse", "健檢查到的", "blue"], handedit: ["notebook-pen", "你手改過的", "purple"], tag_edit: ["tag", "改了標籤", "purple"],
    report: ["heart-pulse", "健檢報告", "blue"]
  };
  var PENDING_ORDER = ["missing_file", "unreadable", "close", "conflict", "script_touched", "lint", "handedit", "tag_edit", "report"];
  var CLAUDE_ASK = "有哪些要我跟你一起看的？";
  var COPY_TEXT = "這是副本，改了不會存回去";
  var UPLOAD_ACCEPT = "image/*,application/pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,.md,.zip";
  var MENU = [
    { label: "首頁", hash: "#/", view: "home", icon: "house" },
    { label: "總目錄", page: INDEX_PAGE, icon: "book-open" },
    { label: "日程", page: AGENDA_PAGE, icon: "calendar" },
    { label: "待處理", page: PENDING_PAGE, icon: "inbox" },
    { label: "健檢報告", report: true, icon: "heart-pulse" },
    { label: "隨手記", hash: "#/note", view: "note", icon: "notebook-pen" }
  ];
  var WEEKDAY = "日一二三四五六";
  var NEED_HOST = "主機開了才能用";
  var QUEUED_TEXT = "主機開了才會送出";
  var VOLATILE_TEXT = "這台瀏覽器存不了，關掉網頁就沒了";
  var NOTE_DRAFT = "willy.noteDraft.";  // ＋庫代碼：隨手記還沒存成的字 {text, base}（B-901）
  var NOTE_TOO_LONG = "隨手記太長，存不了";
  var HINT_KEY = "willy.homeHint";
  var HINT_DAYS = 30;
  var VAULT_KEY = "willy.vaultName";
  var VAULT_PICK_KEY = "willy.vault";  // 題一記的那個庫（題二改叫主要的庫，讀一次搬過去）
  var MAIN_KEY = "willy.vaults.main";  // ★ 主要的庫（#100 題二：搜尋、看卡、隨手記、上傳、對話、新增預設都對它）
  var CHECKED_KEY = "willy.vaults.checked";  // 勾了哪些庫（日程、看板、待處理合在一起看），每台各記各的
  var SEEN_KEY = "willy.vaults.seen";  // 看過哪些庫：新出現的自動勾，她自己取消勾的不勾回（裁定 12）
  var ADD_KEY = "willy.vaults.addTo";
  var BUSY_WAITS = [800, 1600, 3200];  // 503 再試的間隔（裁定 15）
  var MERGE_AT_ONCE = 2;  // 合併頁各庫的請求同時最多幾個（裁定 15；伺服器的 kb 子程序上限另見 B-795）  // 新增日程上次放哪個庫
  var PALETTE = ["#3b82f6", "#ef4444", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#14b8a6", "#64748b"];  // 同 web_machine.PALETTE
  var VAULTS_KEY = "willy.vaults.list";  // 上次抓到的 /api/vaults（主機沒開時照樣列）
  var REPEATS = ["不重複", "每週", "每月", "每年"];
  var DETAIL_OFFLINE = "要連上才能改";
  var QUEUE_ACTIONS = { done: "打勾", edit: "改日期", add: "新增" };

  var ENTER_MS = 600;
  var PROP_KEYS = [["卡型", "類型", "tag"], ["型別", "類型", "tag"], ["文件日期", "日期", "calendar"], ["實體", "相關", "folder"],
    ["別名", "別名", "user"], ["更新日", "更新", "clock"]];

  var state = { home: null, homeSeq: 0, view: null, page: null, pageCache: null, chat: false, toastTimer: null, note: null, drawn: false,
    offline: false, login: false, v: null, vaults: [], checked: [], itemV: {}, waiting: 0, homeSaved: null, homeAt: null, queue: [], flushing: false, swVersion: null, bar: null, weekDay: null, agendaMonth: null, agendaDay: null, cardsP: null, cardsAt: 0 };
  var queue = window.WillyQueue ? window.WillyQueue.open() : null;

  // ---------- 小工具 ----------

  function $(id) {
    return document.getElementById(id);
  }

  /** h("div", {cls, text, attrs, on}, [子元素]) */
  function h(tag, props, kids) {
    var el = document.createElement(tag);
    var p = props || {};
    if (p.cls) el.className = p.cls;
    if (p.text !== undefined && p.text !== null) el.textContent = String(p.text);
    Object.keys(p.attrs || {}).forEach(function (k) {
      if (p.attrs[k] !== undefined && p.attrs[k] !== null && p.attrs[k] !== false) el.setAttribute(k, p.attrs[k] === true ? "" : String(p.attrs[k]));
    });
    Object.keys(p.on || {}).forEach(function (k) { el.addEventListener(k, p.on[k]); });
    (kids || []).forEach(function (k) {
      if (k !== null && k !== undefined && k !== false) el.appendChild(typeof k === "string" ? document.createTextNode(k) : k);
    });
    return el;
  }

  function button(text, onClick, cls, iconName) {
    if (!iconName) return h("button", { cls: cls || "btn", text: text, attrs: { type: "button" }, on: { click: onClick } });
    return h("button", { cls: cls || "btn", attrs: { type: "button" }, on: { click: onClick } }, [icon(iconName), h("span", { cls: "btn-label", text: text })]);
  }

  // ---------- 畫面的小零件（圖示、空狀態、骨架） ----------

  /** 線條圖示（icons.js 的 window.WillyIcons）；沒載到就不畫。 */
  function icon(name, cls) {
    return window.WillyIcons ? window.WillyIcons.icon(name, cls) : null;
  }

  /** 只有圖示的按鈕：字放 aria-label 與 title。 */
  function iconButton(name, label, onClick, cls) {
    return h("button", { cls: cls || "icon-btn", attrs: { type: "button", "aria-label": label, title: label }, on: { click: onClick } }, [icon(name)]);
  }

  /** 空的時候：圖示＋一句話（ok＝好消息，綠的）。 */
  function emptyState(iconName, text, ok) {
    return h("div", { cls: "empty" + (ok ? " ok" : "") }, [h("span", { cls: "empty-icon" }, [icon(iconName)]), h("p", { text: text })]);
  }

  /** 載入中的灰色骨架，不寫「讀取中」。 */
  function skeleton(kinds) {
    return h("div", { cls: "skeleton", attrs: { "aria-busy": "true", "aria-label": "載入中" } }, kinds.map(function (k) {
      return h("span", { cls: "sk " + k });
    }));
  }

  function sectionHead(iconName, title, count, extra, countCls) {
    return h("div", { cls: "section-head" }, [icon(iconName), h("h2", { text: title }),
      count ? h("span", { cls: "count" + (countCls ? " " + countCls : ""), text: String(count) }) : null,
      h("span", { cls: "spacer" })].concat(extra || []));
  }

  /** 原檔副檔名：open.path 的，沒有就用 ext（/api/cards 從清冊補的）。 */
  function extOf(f) {
    var m = /\.([a-z0-9]+)$/.exec(String((f && f.open && f.open.path) || "").toLowerCase());
    return m ? m[1] : String((f && f.ext) || "").toLowerCase();
  }

  /** 檔案類型：照原檔副檔名上色（PDF 紅、Excel 綠、Word 藍、圖片紫、其他灰）；拿不到副檔名才照卡型挑灰色圖示。回 [class, 圖示名]。 */
  function fileKind(f) {
    var ext = extOf(f);
    if (ext === "pdf") return ["pdf", "file-text"];
    if (/^(png|jpe?g|gif|webp|bmp|heic|svg)$/.test(ext)) return ["img", "file-image"];
    if (/^(xlsx?|xlsm|csv|numbers)$/.test(ext)) return ["xls", "file-spreadsheet"];
    if (/^(docx?|pages|rtf)$/.test(ext)) return ["doc", "file-text"];
    if (ext) return ["", "file"];
    var t = String((f && (f.type || f.card_type)) || "");
    return ["", /報價|估價|表|帳|款|薪/.test(t) ? "file-spreadsheet" : /照片|圖/.test(t) ? "file-image" : /會議|紀錄|記錄/.test(t) ? "notebook-pen" : "file-text"];
  }

  /** 檔案類型圖示。首頁「最近」、找卡的這筆沒有原檔路徑（這台找不到原檔）時，用 /api/cards 補的副檔名補上顏色：
   *  已經抓過卡清單就用那份（不管過期沒），沒抓過才抓一次。 */
  function fileIcon(f) {
    var k = fileKind(f);
    var el = h("span", { cls: "ftype" + (k[0] ? " " + k[0] : "") }, [icon(k[1])]);
    if (!extOf(f) && f && f.card && !state.offline) {
      (state.cardsP || cardsData()).then(function (d) {
        if (!d._ext) {
          d._ext = {};
          arr(d.cards).forEach(function (c) { if (c && c.ext) d._ext[c.id] = c.ext; });
        }
        var ext = d._ext[f.card];
        if (!ext) return;
        var k2 = fileKind({ ext: ext });
        el.className = "ftype" + (k2[0] ? " " + k2[0] : "");
        el.textContent = "";
        el.appendChild(icon(k2[1]));
      }).catch(function () {});
    }
    return el;
  }

  /** 人、廠商、案子的彩色圓形頭像：第一個字，顏色照名字固定（八色輪流）。 */
  function avatar(name, cls) {
    var s = String(name || "").trim();
    var n = 0;
    Array.from(s).forEach(function (ch) { n = (n * 31 + ch.codePointAt(0)) % 9973; });
    return h("span", { cls: "avatar av" + (n % 8) + (cls ? " " + cls : ""), text: Array.from(s)[0] || "?", attrs: { title: s, "aria-hidden": "true" } });
  }

  /** 實體類型 → 圖示（人、廠商、案子、物料）。 */
  function entIcon(type) {
    var t = String(type || "");
    if (/廠商|工班|師傅/.test(t)) return "store";
    if (/案|工程/.test(t)) return "briefcase";
    if (/物料|材料/.test(t)) return "package";
    return "user";
  }

  /** 長句一行，多的變「…」；滑過看全文（title）。 */
  function line1(tag, text, cls, props) {
    var p = Object.assign({ cls: "clamp" + (cls ? " " + cls : ""), text: text || "" }, props || {});
    p.attrs = Object.assign({ title: text || "" }, p.attrs || {});
    return h(tag, p);
  }

  /** 小標籤：圖示＋短字；title 放這是什麼。 */
  function chip(iconName, text, cls, title) {
    return h("span", { cls: "tag" + (cls ? " " + cls : ""), attrs: { title: title || null } }, [iconName ? icon(iconName) : null, h("span", { text: text })]);
  }

  /** kb 的 YYYY-MM-DD 往後加幾天（只從 kb 給的今天往後排，不自己算今天）。 */
  function addDays(day, n) {
    var t = utc(day);
    return t === null ? "" : new Date(t + n * 86400000).toISOString().slice(0, 10);
  }

  function realDate(d) {
    return /^\d{4}-\d{2}-\d{2}$/.test(String(d || ""));
  }

  /** 卡所在的夾，給人看的：去掉最前面的「檔案索引」，用 / 分開。 */
  function folderText(path) {
    return dirOf(String(path || "")).split("/").filter(function (x, i) { return x && !(i === 0 && x === "檔案索引"); }).join(" / ");
  }

  function enc(s) {
    return encodeURIComponent(s);
  }

  function dec(s) {
    try {
      return decodeURIComponent(s);
    } catch (e) {
      return s;
    }
  }

  function wide() {
    return window.matchMedia ? window.matchMedia(WIDE).matches : true;
  }

  function pageHash(path) {
    return "#/page/" + enc(path);
  }

  function dirOf(path) {
    var i = path.lastIndexOf("/");
    return i >= 0 ? path.slice(0, i) : "";
  }

  /** kb 給的 YYYY-MM-DD → UTC 毫秒（只拿來排版與兩個 kb 日期相減，不算今天）。 */
  function utc(day) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || ""));
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : null;
  }

  function dayText(day, withYear) {
    var t = utc(day);
    if (t === null) return String(day || "");
    var d = new Date(t);
    return (withYear ? d.getUTCFullYear() + " 年 " : "") + (d.getUTCMonth() + 1) + " 月 " + d.getUTCDate() + " 日 星期" + WEEKDAY.charAt(d.getUTCDay());
  }

  function shortDay(day) {
    var t = utc(day);
    if (t === null) return String(day || "");
    var d = new Date(t);
    return (d.getUTCMonth() + 1) + "/" + d.getUTCDate() + "（" + WEEKDAY.charAt(d.getUTCDay()) + "）";
  }

  function greeting() {
    var hour = new Date().getHours();
    return hour >= 5 && hour < 12 ? "早安" : hour >= 12 && hour < 18 ? "午安" : "晚安";
  }

  function arr(x) {
    return Array.isArray(x) ? x : [];
  }

  function pad(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function who(m) {  // 留言的人；代記的寫「乙（甲代記）」（D-579）
    return m.entered_by ? m.by + "（" + m.entered_by + "代記）" : m.by;
  }

  /** 「11/24 14:05」；relative 時今天的寫「今天 14:05」（畫面上用；寫進檔的不用相對的）。 */
  function clock(t, relative) {
    var d = t instanceof Date ? t : new Date(t);
    if (isNaN(d.getTime())) return "";
    var hm = pad(d.getHours()) + ":" + pad(d.getMinutes());
    return relative && d.toDateString() === new Date().toDateString() ? "今天 " + hm : (d.getMonth() + 1) + "/" + d.getDate() + " " + hm;
  }

  function lsGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  }

  function lsSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (e) {
      // 私密瀏覽或關了網站資料：記不住就下次再提醒
    }
  }

  // ---------- 連主機 ----------

  /** fetch 包一層：回 {status, data, saved}（saved＝sw.js 拿存著的那份時記的時間）；POST 一律帶 X-Willy: 1。 */
  function api(path, opts) {
    var o = opts || {};
    var init = { method: o.method || "GET", cache: "no-store", headers: { "X-Willy": "1" } };
    var body = o.body;
    var v = o.v || null;
    if (body && !o.raw && typeof body === "object") {  // 動作送回那件所屬的庫（題二）：帶的 _v，或抓的時候記下的 id → 庫
      v = v || bodyVault(body);
      if (body._v !== undefined) {
        body = Object.assign({}, body);
        delete body._v;
      }
    }
    if (body !== undefined) {
      init.headers["Content-Type"] = o.raw ? "application/octet-stream" : "application/json";
      init.body = o.raw ? body : JSON.stringify(body);
    }
    if (o.signal) init.signal = o.signal;
    var sentV = state.v;
    var url = withV(path, v || state.v);
    state.waiting = (state.waiting || 0) + 1;  // 還在等的請求數：/api/status 逾時時看它（裁定 18）
    var done = function () { state.waiting--; };
    // 伺服器忙（503）照 BUSY_WAITS 再試，還忙回 busy（說「忙」，不說主機沒開，裁定 15）
    return window.WillyQueue.retryBusy(function () {
        return fetch(url, init).then(function (r) {
        // 回來時已經換了主要的庫：這份是上一個庫的，不交給畫面（不 resolve，免得蓋掉新庫的）
        if (!v && sentV !== state.v) {
          done();  // 這份不交給畫面，也不再算在等
          return new Promise(function () {});
        }
        return r.text().then(function (t) {
          var data = null;
          try {
            data = t ? JSON.parse(t) : null;
          } catch (e) {
            data = null;
          }
          if (data && data.error === "no_vault") data.error = "找不到這個知識庫，重新整理再試";  // 錯誤句不露 vault（#106 第 4 條）
          return { status: r.status, data: data, saved: r.headers.get("X-Willy-Saved") };
        });
      });
    }, BUSY_WAITS).then(function (r) { done(); return r; }, function (e) { done(); throw e; });
  }

  /** /api/ 的路徑帶 ?v=<庫代碼>（#100 題一）；/api/status、/api/vaults 與已經帶了的不動。 */
  function withV(path, v) {
    var parts = String(path).split("?");
    if (!v || parts[0].indexOf("/api/") !== 0 || parts[0] === "/api/status" || parts[0].indexOf("/api/vaults") === 0) return path;
    if (parts[1] && ("&" + parts[1]).indexOf("&v=") >= 0) return path;
    return path + (parts.length > 1 ? "&" : "?") + "v=" + encodeURIComponent(v);
  }

  /** 動作的本文該送哪個庫：帶的 _v，或那件（id、待處理的 key）抓的時候記下的庫；都沒有回 null（用主要的庫）。 */
  function bodyVault(body) {
    return body._v || (body.id && state.itemV[body.id]) || (body.key && state.itemV["key:" + body.key]) || null;
  }

  // ---------- 這台的知識庫（#100：勾選、色點、★ 主要的庫） ----------

  function lsJson(key) {
    try {
      return JSON.parse(lsGet(key) || "null");
    } catch (e) {
      return null;
    }
  }

  function cachedVaults() {
    var got = lsJson(VAULTS_KEY);
    return Array.isArray(got) ? got.filter(function (x) { return x && typeof x.v === "string"; }) : [];
  }

  /** 抓 /api/vaults；連不上照上次記的。回 Promise（不 reject）。 */
  var vaultsP = null;

  /** 同時只抓一份：開頁的 start 與 checkStatus 一起叫時共用（裁定 22）。 */
  function loadVaults() {
    if (!vaultsP) vaultsP = fetchVaults().then(function () { vaultsP = null; });
    return vaultsP;
  }

  function fetchVaults() {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, STATUS_TIMEOUT) : null;
    return fetch("/api/vaults", { cache: "no-store", redirect: "manual", signal: ctrl ? ctrl.signal : undefined }).then(function (r) {
      return r.ok ? r.json() : null;
    }).catch(function () { return null; }).then(function (list) {
      if (timer) clearTimeout(timer);
      if (Array.isArray(list)) {
        lsSet(VAULTS_KEY, JSON.stringify(list));
        setVaults(list, true);
      } else if (!state.vaults.length) {
        setVaults(cachedVaults());
      }
    });
  }

  /** 清單來了：主要的庫不在了換第一個；勾選第一次全勾、不見的拿掉；有變才重畫清單（下拉打開時不被關掉）。 */
  /** 資料夾叫 vault 的庫，畫面上寫「知識庫」（#106 第 4 條：「vault 是哪個？」）。 */
  function shownName(name) {
    return /^\s*vault\s*$/i.test(String(name || "")) ? "知識庫" : name;
  }

  function setVaults(list, fromServer) {
    list = list.map(function (x) { return x && shownName(x.name) !== x.name ? Object.assign({}, x, { name: shownName(x.name) }) : x; });
    var keys = list.map(function (x) { return x.v; });
    var server = list.filter(function (x) { return x.main; })[0];  // ★ 記在主機（#105 第 8 條）：每台裝置打開時照主機的
    var main = state.v || lsGet(MAIN_KEY) || lsGet(VAULT_PICK_KEY);
    if (fromServer && !state.mainSynced) {  // 存著的舊清單不算：等主機那份
      if (server) main = server.v;
      state.mainSynced = true;
    }
    if (keys.indexOf(main) < 0 && list.length) main = keys[0];
    var stored = lsJson(CHECKED_KEY);
    var seen = lsJson(SEEN_KEY);
    seen = Array.isArray(seen) ? seen : (Array.isArray(stored) ? stored : []);
    var checked = Array.isArray(stored) ? stored.filter(function (k) { return keys.indexOf(k) >= 0; }) : [];
    keys.forEach(function (k) { if (seen.indexOf(k) < 0 && checked.indexOf(k) < 0) checked.push(k); });
    checked = keys.filter(function (k) { return checked.indexOf(k) >= 0; });
    var listChanged = JSON.stringify(list) !== JSON.stringify(state.vaults);
    var checkedChanged = JSON.stringify(checked) !== JSON.stringify(state.checked);
    var was = state.v;
    state.vaults = list;
    state.checked = checked;
    state.v = main;
    if (list.length) {
      lsSet(MAIN_KEY, main);
      lsSet(CHECKED_KEY, JSON.stringify(checked));
      lsSet(SEEN_KEY, JSON.stringify(keys));
    }
    if (listChanged || checkedChanged || was !== main) drawVaultList();
    var cur = vaultOf(state.v);
    if (cur) showVault(cur.name);
    chatCall("setVault", state.v, cur ? cur.name : "");
    if (!state.drawn) return;
    if (was && was !== main) redrawForVault();
    else if (checkedChanged && mergedView()) drawView(parseHash());  // 只有勾的庫變了才重抓；名字、顏色變了下次畫就跟上（裁定 22：開頁不重抓兩次）
  }

  function vaultOf(v) {
    for (var i = 0; i < state.vaults.length; i++) if (state.vaults[i].v === v) return state.vaults[i];
    return null;
  }

  function currentVault() {
    return vaultOf(state.v);
  }

  function manyVaults() {
    return state.vaults.length > 1;
  }

  /** 勾著的庫（照清單順序）；還不知道有哪些庫時就是主要的那個。 */
  function checkedVaults() {
    if (!state.vaults.length) return state.v ? [{ v: state.v, name: "" }] : [];
    return state.vaults.filter(function (x) { return state.checked.indexOf(x.v) >= 0; });
  }

  function mergedView() {
    return state.view === "page" && (state.page === AGENDA_PAGE || state.page === PENDING_PAGE);
  }

  /** 側欄（電腦）與頂端「看哪些庫」（手機）的庫清單：勾選框、色點、名字、★。只有一個庫時不顯示（畫面跟以前一樣）。 */
  function drawVaultList() {
    var many = manyVaults();
    document.body.classList.toggle("many-vaults", many);
    Array.prototype.forEach.call(document.querySelectorAll(".vault-box"), function (box) { box.hidden = !many; });
    Array.prototype.forEach.call(document.querySelectorAll(".vault-list"), function (box) {
      box.textContent = "";
      if (many) state.vaults.forEach(function (x) { box.appendChild(vaultRow(x)); });
    });
  }

  function vaultRow(x) {
    var main = x.v === state.v;
    var check = h("input", { attrs: { type: "checkbox", "aria-label": "日程、待處理看 " + x.name } });
    check.checked = state.checked.indexOf(x.v) >= 0;
    check.addEventListener("change", function () { toggleChecked(x.v, check.checked); });
    var dot = h("button", { cls: "vdot pick", attrs: { type: "button", title: "換顏色", "aria-label": "換 " + x.name + " 的顏色" } });
    dot.style.backgroundColor = x.color || PALETTE[0];
    dot.addEventListener("click", function (ev) {
      ev.preventDefault();
      colorPicker(dot, x);
    });
    var name = h("span", { cls: "vault-label", text: x.name, attrs: { title: x.name } });
    name.addEventListener("click", function () {
      check.checked = !check.checked;
      toggleChecked(x.v, check.checked);
    });
    var star = h("button", { cls: "vstar" + (main ? " on" : ""), text: main ? "★" : "☆",
      attrs: { type: "button", title: main ? "主要的庫（搜尋、看卡、隨手記、對話對它）" : "設成主要的庫", "aria-pressed": main ? "true" : "false",
               "aria-label": (main ? "主要的庫：" : "設成主要的庫：") + x.name } });
    star.addEventListener("click", function () { setMain(x.v); });
    return h("div", { cls: "vault-row" + (main ? " main" : "") }, [check, dot, name, star]);
  }

  function toggleChecked(v, on) {
    var keys = state.checked.filter(function (k) { return k !== v; });
    if (on) keys.push(v);
    state.checked = state.vaults.map(function (x) { return x.v; }).filter(function (k) { return keys.indexOf(k) >= 0; });
    lsSet(CHECKED_KEY, JSON.stringify(state.checked));
    drawVaultList();
    redrawMerged();
  }

  // 連點勾選框：停 300ms 沒再變才重抓（裁定 18）
  var redrawMerged = window.WillyQueue.debounce(function () {
    if (mergedView()) drawView(parseHash());
    else if (state.view === "home") refreshHome();  // 首頁的數字也照勾選的庫合併：跟著重抓（#105 裁定 7）
  }, 300);
  var mergeAbort = window.WillyQueue.latest();

  /** 點 ☆：對話跟著 ★ 換，先說一聲（#105 第 8 條）；好了才換，並記到主機（別的裝置重新整理後一樣）。 */
  function setMain(v) {
    if (!v || v === state.v) return;
    var x = vaultOf(v);
    var name = x ? x.name : "";
    confirmBox("換主要的庫：" + name, "右邊「跟 AI 說」會換成「" + name + "」的；剛才的對話還在，換回來就看得到。", function () {
      applyMain(v);
      api("/api/vaults/main", { method: "POST", body: { v: v } }).then(function (r) {
        if (r.status !== 200) toast("★ 沒記到主機，別的裝置還是原本的", null, true);
      }, function () { toast("★ 沒記到主機，別的裝置還是原本的", null, true); });
    });
  }

  function applyMain(v) {
    flushNote();  // 隨手記沒存的先存回原本的庫
    state.v = v;
    lsSet(MAIN_KEY, v);
    drawVaultList();
    var cur = currentVault();
    if (cur) showVault(cur.name);
    chatCall("setVault", v, cur ? cur.name : "");
    redrawForVault();
  }

  /** 點色點：八個顏色挑一個，寫回這台（電腦、手機都換）。 */
  function colorPicker(anchor, x) {
    var old = document.querySelector(".vcolors");
    if (old) {
      old.remove();
      if (old.getAttribute("data-v") === x.v) return;
    }
    var pop = h("div", { cls: "vcolors", attrs: { role: "dialog", "aria-label": "換 " + x.name + " 的顏色", "data-v": x.v } });
    PALETTE.forEach(function (c) {
      var b = h("button", { cls: "vdot swatch" + (c === x.color ? " on" : ""), attrs: { type: "button", "aria-label": c, title: c } });
      b.style.backgroundColor = c;
      b.addEventListener("click", function () {
        pop.remove();
        if (c === x.color) return;
        api("/api/vaults/color", { method: "POST", body: { v: x.v, color: c } }).then(function (r) {
          if (r.status !== 200) {
            toast("顏色沒換成", null, true);
            return;
          }
          var list = state.vaults.map(function (y) { return y.v === x.v ? Object.assign({}, y, { color: c }) : y; });
          lsSet(VAULTS_KEY, JSON.stringify(list));
          setVaults(list);
          recolor();
        }).catch(function () { toast("連不上主機", null, true); });
      });
      pop.appendChild(b);
    });
    anchor.parentNode.parentNode.insertBefore(pop, anchor.parentNode.nextSibling);
  }

  /** 換了庫色：日程用剛抓的那份重畫，不重抓 /api/agenda（#106 第 6 條）；其他合併的頁照舊重畫。 */
  function recolor() {
    var pre = agendaHave();
    if (pre) return renderAgenda(true, pre);
    if (mergedView()) drawView(parseHash());
  }

  /** 日程頁剛抓過、還能沿用的那份（勾的庫沒變、沒存過檔）；沒有回 null。換色、月曆翻月與點日子用它重畫，不重抓（#106 第 6 條、裁定 4）。 */
  function agendaHave() {
    var pre = state.agendaPre;
    return state.view === "page" && state.page === AGENDA_PAGE && pre && state.agendaFull && pre[0].key === mergeKey() ? pre : null;
  }

  /** 合在一起看的頁，每件前面一個所屬庫的色點；只有一個庫勾著時不畫。 */
  function vaultDot(it) {
    if (!it || !it.v || checkedVaults().length < 2) return null;
    var x = vaultOf(it.v);
    if (!x) return null;
    var dot = h("span", { cls: "vdot", attrs: { title: x.name, "aria-label": x.name, role: "img" } });
    dot.style.backgroundColor = x.color || PALETTE[0];
    return dot;
  }

  function withDot(el, it) {
    var dot = vaultDot(it);
    if (dot) el.insertBefore(dot, el.firstChild);
    return el;
  }

  /** 勾著的每個庫各抓一次（並行）；回 {ok: [{x, data}], bad: [庫名]}，一個庫讀不到只少那個庫。 */
  var mergeRun = null;

  function fetchEach(path) {
    var key = mergeKey();
    if (!mergeRun) mergeRun = window.WillyQueue.limit(MERGE_AT_ONCE);
    var ctrl = path === "/api/home" ? null : mergeAbort();  // 重抓前 abort 舊的（待處理一次抓兩組，home 那組跟著 pending 那組）
    return Promise.all(checkedVaults().map(function (x) {
      return mergeRun(function () {
        if (ctrl && ctrl.signal.aborted) return Promise.reject(new Error("aborted"));
        return api(path, { v: x.v, signal: ctrl ? ctrl.signal : undefined });
      }).then(function (r) {
        return r.status === 200 && r.data ? { x: x, data: r.data } : { x: x, bad: true, busy: !!r.busy };
      }, function () { return { x: x, bad: true }; });
    })).then(function (rs) {
      if (ctrl && ctrl.signal.aborted) return new Promise(function () {});  // 被新的一輪取代：不畫
      var name = function (r) { return r.x.name || "主機"; };
      return { key: key, ok: rs.filter(function (r) { return !r.bad; }),
               bad: rs.filter(function (r) { return r.bad && !r.busy; }).map(name),
               busy: rs.filter(function (r) { return r.busy; }).map(name) };
    });
  }

  /** 一個庫的日程：每件帶 v，記下 id → 庫（動作送回那個庫）。 */
  function tagItems(items, v) {
    return arr(items).map(function (it) {
      if (it && it.id) state.itemV[it.id] = v;
      return Object.assign({}, it, { v: v });
    });
  }

  /** 各庫的 /api/agenda 合成一份：items 帶 v、members 聯集、unassigned 接起來、me 用主要的庫的；parts 留各庫原本的（「詳細」用那件自己庫的成員）。 */
  function mergeAgenda(parts) {
    var out = { items: [], members: [], unassigned: [], me: null, parts: {} };
    parts.forEach(function (p) {
      out.parts[p.x.v] = p.data;
      out.items = out.items.concat(tagItems(p.data.items, p.x.v));
      arr(p.data.members).forEach(function (m) { if (out.members.indexOf(m) < 0) out.members.push(m); });
      out.unassigned = out.unassigned.concat(arr(p.data.unassigned));
      if (p.x.v === state.v) out.me = p.data.me || null;
    });
    if (out.me === null && parts.length) out.me = parts[0].data.me || null;
    return out;
  }

  /** 這次合併抓的是哪組庫；回來時不一樣了（她又勾了、換了主庫）就丟掉，免得慢的舊結果蓋掉新的。 */
  function mergeKey() {
    return state.v + "|" + state.checked.join(",");
  }

  function badBar(bad, busy) {
    var parts = [];
    if (bad.length) parts.push(bad.join("、") + " 讀不到");
    if (busy && busy.length) parts.push(busy.join("、") + " 主機正忙，稍後重新整理");
    return parts.length ? h("div", { cls: "vault-bad", attrs: { role: "status" } }, [icon("circle-alert"), h("span", { text: parts.join("；") })]) : null;
  }

  function nothingChecked() {
    return state.vaults.length > 0 && !checkedVaults().length;
  }

  /** 換了主要的庫：上一個庫的資料都不用；在看卡就回首頁（那張是上一個庫的），其他重抓目前這頁。 */
  function redrawForVault() {
    if (state.boardPanel) state.boardPanel.close();
    state.home = null;
    state.homeSaved = null;
    state.homeAt = null;
    state.cardsP = null;
    state.pageCache = null;
    state.note = null;
    state.agendaFull = null;
    state.agendaMulti = false;
    state.agendaOnlyUnassigned = false;
    state.entityTypes = null;
    if (!state.drawn) return;
    if (state.view === "page" && [AGENDA_PAGE, PENDING_PAGE, INDEX_PAGE].indexOf(state.page) < 0) {
      location.hash = "#/";
      return;
    }
    drawView(parseHash());
  }

  /** 要重新登入了：sw.js 存著的首頁、卡、對話（willy-data）清掉，登入之前不再給人看（B-565）。 */
  function forgetSaved() {
    try {
      if (window.caches) window.caches.delete("willy-data").catch(function () {});
    } catch (e) {
      // 沒有 Cache Storage（http 的網址、舊瀏覽器）：本來就沒存
    }
  }

  /** 問主機在不在：回 Promise<"ok"|"offline"|"login">（login＝Cloudflare 要她重新登入，轉址到登入頁）。 */
  function probeStatus() {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timedOut = false;
    var timer = ctrl ? setTimeout(function () { timedOut = true; ctrl.abort(); }, STATUS_TIMEOUT) : null;
    return fetch("/api/status", { cache: "no-store", redirect: "manual", signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) {
        if (r.type === "opaqueredirect" || r.status === 403) {
          forgetSaved();
          return "login";
        }
        if (!r.ok) return "offline";
        return r.json().then(function (d) {
          if (!d || d.app !== "wiki-with-willy") return "offline";
          registerWorker(d.version);
          return loadVaults().then(function () { return "ok"; });
        });
      })
      .catch(function () { return timedOut ? "timeout" : "offline"; })
      .then(function (how) {
        if (timer) clearTimeout(timer);
        return how;
      });
  }

  function checkStatus() {
    return probeStatus().then(function (got) {
      var how = window.WillyQueue.statusVerdict(got, state.waiting || 0);
      if (how === "keep") return got;  // 主機在忙、別的請求還在等：先不判沒開，下一輪再看
      applyStatus(how);
      return how;
    });
  }

  var stopRecover = null;

  /** 套用連線狀態；判成沒開就每 RECOVER_EVERY 試 /api/status，第一次 ok 就恢復並重抓（裁定 21）。 */
  function applyStatus(how) {
    var was = state.offline;
    state.login = how === "login";
    state.offline = how !== "ok";
    showConn(!state.offline);
    if (!state.offline && state.note && state.note.unsaved && !state.note.timer) saveNote(state.note);
    if (was !== state.offline) state.stale = true;  // 她正在填：先不重畫，填完的下一輪再畫
    if (state.stale && state.drawn && !busyTyping() && state.view !== "chat") drawView(parseHash());
    if (!state.offline) {
      if (stopRecover) {
        stopRecover();
        stopRecover = null;
      }
      flushQueue();
    } else if (!stopRecover && how !== "login") {
      stopRecover = window.WillyQueue.recoverLoop(probeStatus, RECOVER_EVERY, function () {
        stopRecover = null;
        applyStatus("ok");
      });
    }
  }

  /** 左上與手機頁首放知識庫名稱，方塊放第一個字；記在這台，主機沒開時也照樣顯示上次的名稱。 */
  function showVault(name) {
    if (!name || typeof name !== "string") return;
    name = shownName(name);
    lsSet(VAULT_KEY, name);
    Array.prototype.forEach.call(document.querySelectorAll(".vault-name"), function (el) { el.textContent = name; });
    Array.prototype.forEach.call(document.querySelectorAll(".brand-mark"), function (el) { el.textContent = Array.from(name)[0].toUpperCase(); });
  }

  function showConn(ok) {
    var text = ok ? "主機連線中" : state.login ? "要重新登入" : "主機沒開";
    $("dot").className = ok ? "dot on" : "dot";
    $("state").textContent = text;
    Array.prototype.forEach.call(document.querySelectorAll(".topbar .dot"), function (el) { el.className = ok ? "dot on" : "dot"; });
    Array.prototype.forEach.call(document.querySelectorAll(".conn-text"), function (el) { el.textContent = text; });
    Array.prototype.forEach.call(document.querySelectorAll(".quick-conn"), function (el) {
      el.textContent = text;
    });
    state.connText = text;
    fillBar();
  }

  // ---------- 主機沒開（第 4 份） ----------

  /** 最上面那一條：main() 每次重畫都放一個，狀態變了 fillBar 改它的字。 */
  function offlineBar() {
    state.bar = h("div", { cls: "offline-bar", attrs: { role: "status" } });
    fillBar();
    return state.bar;
  }

  function fillBar() {
    var el = state.bar;
    if (!el) return;
    el.textContent = "";
    el.hidden = !state.offline;
    if (!state.offline) return;
    el.appendChild(icon(state.login ? "circle-alert" : "cloud-off"));
    if (state.login) {
      el.appendChild(h("span", { text: "登入過期了，" }));
      el.appendChild(button("按這裡重新登入", function () { location.reload(); }, "linkish"));
      return;
    }
    var at = state.homeSaved || state.homeAt;
    el.appendChild(h("span", { text: at ? "主機沒開，這是 " + clock(at, true) + " 的資料" : "主機沒開，還沒有存著的資料" }));
  }

  function storeOk() {
    return !!(queue && window.WillyQueue);
  }

  function reloadQueue() {
    if (!storeOk()) return Promise.resolve();
    return queue.all().then(function (items) {
      state.queue = items || [];
    }).catch(function () {
      // 這次讀不到：照上次的清單，不當成沒有排著的
    }).then(showQueue);
  }

  function showQueue() {
    var n = state.queue.length;
    var el = $("pending");
    el.textContent = "";
    if (n) {
      el.appendChild(icon("clock"));
      el.appendChild(h("span", { text: "還有 " + n + " 件沒送出" + (queue.volatile() ? "（" + VOLATILE_TEXT + "）" : "") }));
    }
    el.hidden = !n;
    chatCall("showPending", state.queue.filter(function (q) { return q.kind === "chat"; }).map(function (q) { return q.body.text; }));
  }

  /** 真的排進去之後的那句：存在記憶體時要說關掉就沒了。 */
  function queuedText(where) {
    return "主機沒開，" + (queue.volatile() ? VOLATILE_TEXT + "；網頁開著的話" : where + "，") + QUEUED_TEXT;
  }

  /** 排進去（離線時她做的事），畫面照排著的先改。 */
  function enqueue(kind, body, label, extra) {
    if (!storeOk()) {
      toast("這台存不了，" + NEED_HOST);
      return Promise.resolve(false);
    }
    var item = Object.assign({ t: Date.now(), kind: kind, body: body, label: label }, extra || {});
    var v = (body && typeof body === "object" && bodyVault(body)) || state.v;
    return queue.add(window.WillyQueue.stamp(item, v)).then(function () {
      return reloadQueue();
    }).then(function () {
      if (state.view === "home" && state.home) drawHome(state.home);
      return true;
    }).catch(function () {
      toast("這台存不了，" + NEED_HOST);
      return false;
    });
  }

  function firstVault() {
    return state.vaults[0] ? state.vaults[0].v : state.v;
  }

  /** 一件排著的怎麼送；回 {status, data}，網路錯誤 reject（queue.js 判斷要不要停）。 */
  function sendItem(item) {
    // 排的時候在哪個庫就送回哪個庫；0.57 以前排的沒有 v，送第一個庫（#100，queue.js）
    var v = window.WillyQueue.vaultOf(item, firstVault());
    if (item.kind === "act") return api("/api/act", { method: "POST", body: item.body, v: v });
    if (item.kind === "note") return api("/api/note", { method: "POST", body: item.body, v: v });
    if (item.kind === "chat") return api("/api/chat/send", { method: "POST", body: item.body, v: v });
    if (item.kind === "upload") {
      return (item.data !== undefined ? Promise.resolve(item.data) : queue.file(item.id)).then(function (data) {
        if (data === undefined) return { status: 410, data: { ok: false, message: "檔案本身不在這台了" } };
        var blob = new Blob([data], { type: item.type || "application/octet-stream" });
        return api("/api/upload?name=" + enc(item.name), { method: "POST", body: blob, raw: true, v: v });
      });
    }
    return Promise.resolve({ status: 400, data: { ok: false, message: "看不懂這件" } });
  }

  /** 兩個分頁（或主畫面的跟瀏覽器的）同時開著：有 Web Locks 就只讓一個送，另一個這次跳過。 */
  function oneAtATime(fn) {
    if (navigator.locks && typeof navigator.locks.request === "function") {
      return navigator.locks.request("willy-queue", { ifAvailable: true }, function (lock) {
        return lock ? fn() : null;
      });
    }
    return fn();
  }

  /** 主機連得到：照順序一件一件送；有沒套上的送一句到對話問 AI。 */
  function flushQueue() {
    if (!storeOk() || state.flushing || state.offline) return Promise.resolve();
    state.flushing = true;
    return reloadQueue().then(function () {
      if (!state.queue.length) return null;
      return oneAtATime(function () { return window.WillyQueue.flush(queue, sendItem); }).then(function (res) {
        if (!res) return;
        if (res.stopped) checkStatus();
        if (res.failed.length) {
          var groups = window.WillyQueue.byVault(res.failed, firstVault());  // 沒套上的說明送到那件所屬的庫的對話（測試發現 #2）
          Object.keys(groups).forEach(function (v) {
            api("/api/chat/send", { method: "POST", body: { text: window.WillyQueue.failedText(groups[v]) }, v: v }).catch(function () {});
          });
          toast("離線時排的有 " + res.failed.length + " 件沒套上，已在對話裡問 AI 要怎麼處理");
        } else if (res.sent || res.had.length) {
          toast((res.sent ? ["離線時排的 " + res.sent + " 件都送出了"] : []).concat(res.had).join("；"));
        }
        if (res.sent || res.had.length || res.failed.length) refreshHome();
      });
    }).catch(function () {}).then(function () {
      state.flushing = false;
      return reloadQueue();
    });
  }

  function expectOf(it) {
    return { date: it.date || "", start: it.start || "", time: it.time || "", end_time: it.end_time || "", status: it.status || "open" };
  }

  /** 離線（或送的時候斷了）可以排隊的動作：打勾、改日期、新增；其他的說要主機。 */
  function queueAct(body, it) {
    var what = QUEUE_ACTIONS[body.action];
    if (!what) {
      toast(NEED_HOST);
      return Promise.resolve({ ok: false, error: NEED_HOST });
    }
    var b = Object.assign({}, body);
    if (it && (body.action === "done" || body.action === "edit")) b.expect = expectOf(it);
    var label = what + "：" + (it ? it.text || "" : body.text || "");
    return enqueue("act", b, label).then(function (ok) {
      if (ok) toast(queuedText("先存著"));
      return ok ? undefined : { ok: false, error: "這台存不了，" + NEED_HOST };
    });
  }

  function queuedActs() {
    var out = { done: {}, edit: {}, add: [] };
    state.queue.forEach(function (q) {
      if (q.kind !== "act" || !q.body) return;
      if (q.body.action === "done") out.done[q.body.id] = true;
      else if (q.body.action === "edit") out.edit[q.body.id] = q.body;
      else if (q.body.action === "add") out.add.push(q.body);
    });
    return out;
  }

  // ---------- 加到主畫面（第 4 份） ----------

  function isPhone() {
    var ua = navigator.userAgent || "";
    if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "ios";
    if (/Android/.test(ua)) return "android";
    return null;
  }

  function standalone() {
    var media = window.matchMedia ? window.matchMedia("(display-mode: standalone)").matches : false;
    return media || navigator.standalone === true;
  }

  function homeHint() {
    var kind = isPhone();
    if (!kind || standalone()) return null;
    var last = Number(lsGet(HINT_KEY) || 0);
    if (last && Date.now() - last < HINT_DAYS * 86400000) return null;
    var text = kind === "ios" ? "點下面的分享鈕，選「加入主畫面」，之後從主畫面打開，離線記的才不會被清掉"
      : "點右上角選單，選「加到主畫面」";
    var body = h("div", { cls: "hint-body" }, [h("p", { text: text })]);
    var card = h("div", { cls: "hint" }, [icon("smartphone"), body]);
    body.appendChild(button("知道了", function () {
      lsSet(HINT_KEY, String(Date.now()));
      card.remove();
    }, "linkish"));
    return card;
  }

  // ---------- service worker（第 4 份） ----------

  /** 用 /sw.js?v=<版本> 註冊；版本變了再註冊一次，瀏覽器就換新的。 */
  function registerWorker(version) {
    if (!("serviceWorker" in navigator) || !version || state.swVersion === version) return;
    state.swVersion = version;
    navigator.serviceWorker.register("/sw.js?v=" + enc(version), { scope: "/" }).catch(function () {
      state.swVersion = null;
    });
  }

  // ---------- 對話（網頁對話那份的 window.WillyChat） ----------

  function mountChat() {
    var el = $("chat");
    if (window.WillyChat && typeof window.WillyChat.mount === "function") {
      try {
        window.WillyChat.mount(el);
        state.chat = true;
        return;
      } catch (e) {
        state.chat = false;
      }
    }
    el.textContent = "";
    el.appendChild(h("p", { cls: "chat-missing", text: "對話還沒裝好" }));
  }

  function chatCall(name, arg, arg2) {
    if (!state.chat || typeof window.WillyChat[name] !== "function") return false;
    try {
      window.WillyChat[name](arg, arg2);
      return true;
    } catch (e) {
      return false;
    }
  }

  function setPage(path) {
    chatCall("setPage", path);
  }

  /** 把一句放進對話輸入框（不送）；手機切到對話分頁。 */
  function askAi(text) {
    var ok = chatCall("prefill", text);
    if (!ok && !state.chat) toast("對話還沒裝好");
    if (!wide()) location.hash = "#/chat";
  }

  // ---------- 提示 ----------

  /** 下方中間一行；有 undo 帶「復原」。warn：出錯或做不了（圖示換成琥珀色的驚嘆號）。 */
  function toast(text, undo, warn) {
    var el = $("toast");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    el.textContent = "";
    el.className = "toast" + (warn ? " warn" : "");
    el.appendChild(icon(warn ? "circle-alert" : undo ? "circle-check" : "info"));
    el.appendChild(h("span", { text: text }));
    if (undo) {
      el.appendChild(button("復原", function () {
        el.hidden = true;
        undo();
      }, "", "undo-2"));
    }
    el.hidden = true;  // 重新放一次，動畫才會再跑
    void el.offsetWidth;
    el.hidden = false;
    state.toastTimer = setTimeout(function () { el.hidden = true; }, TOAST_MS);
  }

  // ---------- 選單 ----------

  function menuItems(cls) {
    return MENU.map(function (m) {
      var a = h("a", { cls: cls, attrs: { href: m.page ? pageHash(m.page) : m.hash || "#" } }, [icon(m.icon), h("span", { text: m.label })]);
      a.dataset.key = m.page || m.view || "report";
      if (m.report) {
        a.addEventListener("click", function (ev) {
          ev.preventDefault();
          openReport();
        });
      }
      return a;
    });
  }

  function markMenu() {
    var key = state.view === "page" ? state.page : state.view;
    Array.prototype.forEach.call(document.querySelectorAll(".menu-item"), function (a) {
      a.classList.toggle("on", a.dataset.key === key || (a.dataset.key === "report" && state.view === "page" && /^系統\/健檢報告\//.test(state.page || "")));
    });
    // 手機底下三分頁：選單頁（總目錄、日程、待處理、健檢報告、隨手記）不屬於哪一個，三個都不亮；其他的卡片頁算找卡
    var menuPage = state.view === "note" || (state.view === "page" &&
      (MENU.some(function (m) { return m.page && m.page === state.page; }) || /^系統\/健檢報告\//.test(state.page || "")));
    var tab = state.view === "chat" ? "chat" : state.view === "home" ? "home"
      : state.view === "page" && (state.page === AGENDA_PAGE || state.page === PENDING_PAGE) ? state.page : menuPage ? "" : "find";
    Array.prototype.forEach.call(document.querySelectorAll(".tabs a"), function (a) {
      a.classList.toggle("on", a.dataset.tab === tab);
    });
  }

  /** 手機底下的分頁（#105 第 5 條）：首頁後面加日程、待處理，最後「更多」收總目錄、健檢報告、隨手記。 */
  function moreTabs() {
    var bar = document.querySelector(".tabs");
    var home = bar && bar.querySelector("[data-tab=home]");
    if (!home) return;
    var tab = function (page, label, ic) {
      var a = h("a", { attrs: { href: pageHash(page), "data-tab": page } }, [icon(ic), h("span", { text: label })]);
      return a;
    };
    home.after(tab(AGENDA_PAGE, "日程", "calendar"), tab(PENDING_PAGE, "待處理", "inbox"));
    var sheet = h("div", { cls: "more-sheet", attrs: { hidden: true, role: "menu" } }, menuItems("menu-item").filter(function (a) {
      return ["home", AGENDA_PAGE, PENDING_PAGE].indexOf(a.dataset.key) < 0;
    }));
    var more = h("button", { cls: "tab-more", attrs: { type: "button", "aria-haspopup": "menu", "aria-expanded": "false" } },
      [icon("list"), h("span", { text: "更多" })]);
    var shut = function () {
      sheet.hidden = true;
      more.setAttribute("aria-expanded", "false");
    };
    more.addEventListener("click", function (ev) {
      ev.stopPropagation();
      sheet.hidden = !sheet.hidden;
      more.setAttribute("aria-expanded", sheet.hidden ? "false" : "true");
    });
    sheet.addEventListener("click", shut);
    document.addEventListener("click", function (ev) { if (!sheet.contains(ev.target)) shut(); });
    window.addEventListener("hashchange", shut);
    bar.appendChild(more);
    bar.appendChild(sheet);
  }

  function openReport() {
    api("/api/latest-report").then(function (r) {
      var p = r.data && r.data.path;
      if (p) location.hash = pageHash(p);
      else toast("還沒有健檢報告");
    }).catch(function () { toast("連不上主機", null, true); });
  }

  // ---------- 路由 ----------

  function parseHash() {
    var s = location.hash || "#/";
    var m;
    if ((m = /^#\/find(?:\?q=(.*))?$/.exec(s))) return { view: "find", q: dec(m[1] || "") };
    if ((m = /^#\/page\/(.+)$/.exec(s))) return { view: "page", path: dec(m[1]) };
    if ((m = /^#\/index(?:\/(.*))?$/.exec(s))) return { view: "page", path: INDEX_PAGE, dir: dec(m[1] || "") };
    if (s === "#/chat") return { view: "chat" };
    if (s === "#/note") return { view: "note" };
    return { view: "home" };
  }

  function route() {
    var r = parseHash();
    flushNote();
    if (state.boardPanel) state.boardPanel.close();  // 換頁：看板的詳細覆蓋層收掉
    document.body.setAttribute("data-view", r.view);
    if (r.view === "chat") {
      if (!state.drawn) {
        state.view = "home";
        drawView({ view: "home" });
      }
      state.view = "chat";
      markMenu();
      return;
    }
    drawView(r);
  }

  function drawView(r) {
    state.stale = false;
    state.view = r.view;
    state.page = r.view === "page" ? r.path : null;
    state.drawn = true;
    markMenu();
    enter();
    $("main").scrollTop = 0;
    if (r.view === "page") return specialView(r) || renderPage(r.path);
    setPage(null);
    if (r.view === "find") return renderFind(r.q);
    if (r.view === "note") return renderNote();
    return renderHome();
  }

  /** 換頁時內容輕輕浮上來（只在換頁後一小段時間，60 秒重抓首頁時不閃）。 */
  function enter() {
    var el = $("main");
    if (state.enterTimer) clearTimeout(state.enterTimer);
    el.classList.remove("enter");
    void el.offsetWidth;
    el.classList.add("enter");
    state.enterTimer = setTimeout(function () { el.classList.remove("enter"); }, ENTER_MS);
  }

  function main(kids) {
    var el = $("main");
    el.textContent = "";
    el.appendChild(offlineBar());
    var cur = currentVault();
    var homeMerged = state.view === "home" && checkedVaults().length > 1;  // 首頁合併了勾的庫：不寫「在 主庫」（#105 裁定 9）
    if (manyVaults() && cur && !mergedView() && !homeMerged) {  // 只看主要的庫的頁：寫在哪個庫（題二）
      var dot = h("span", { cls: "vdot" });
      dot.style.backgroundColor = cur.color || PALETTE[0];
      el.appendChild(h("p", { cls: "in-vault" }, [dot, h("span", { text: "在 " + cur.name })]));
    }
    kids.forEach(function (k) {
      if (k) el.appendChild(k);
    });
  }

  // ---------- 首頁 ----------

  function renderHome() {
    if (state.home) drawHome(state.home);
    else main([skeleton(["date", "title", "stats", "block", "line", "line", "short", "strip"])]);
    return loadHome();
  }

  function loadHome() {
    var seq = ++state.homeSeq;
    return Promise.all([api("/api/home"), homeOthers()]).then(function (rs) {
      var r = rs[0];
      if (seq !== state.homeSeq) return;  // 後來又抓了一次：舊的回來晚了不蓋新的
      if (r.status !== 200 || !r.data) throw new Error((r.data && r.data.error) || "首頁讀不到");
      state.home = mergeHome(r.data, rs[1]);
      state.homeSaved = r.saved || null;  // 有值＝sw.js 給的存著那份
      if (!r.saved) state.homeAt = new Date();
      fillBar();
      if (state.view === "home" || (state.view === "chat" && !wide())) drawHome(state.home);
    }).catch(function (e) {
      if (state.view === "home" && !state.home) main([emptyState("cloud-off", "首頁讀不到：" + (e && e.message ? e.message : "連不上主機"))]);
    });
  }

  /** 勾著的其他庫的 /api/home（#105 第 3 條：首頁的過期、今天、這週照勾選的庫合併算）；只勾主要的庫、離線時不抓。 */
  function homeOthers() {
    var others = checkedVaults().filter(function (x) { return x.v !== state.v; });
    if (!others.length || state.offline) return Promise.resolve([]);
    return Promise.all(others.map(function (x) {  // 主要的庫那份另外抓了：只抓其他的
      return api("/api/home", { v: x.v }).then(function (r) {
        return r.status === 200 && r.data ? { x: x, data: r.data } : { x: x, bad: true, busy: !!r.busy };
      }, function () { return { x: x, bad: true }; });
    }));
  }

  /** 主要的庫的首頁＋其他勾著的庫的待辦三組：每件帶 v（色點、動作送回那個庫），照日期、時間排；要確認、最近等照舊只看主要的庫。 */
  function mergeHome(home, got) {
    var name = function (r) { return r.x.name || "主機"; };
    var others = got.filter(function (r) { return !r.bad; });
    var bad = got.filter(function (r) { return r.bad && !r.busy; }).map(name);  // 讀不到的庫：頂端寫一行，跟日程頁一樣（#105 裁定 5）
    var busy = got.filter(function (r) { return r.bad && r.busy; }).map(name);
    var mine = checkedVaults().some(function (x) { return x.v === state.v; });
    if (!got.length && mine) return home;
    var out = Object.assign({}, home, { todo: {}, bad: bad, busy: busy });
    var key = function (it) { return (it.date || "") + " " + (it.time || "") + " " + (it.text || ""); };
    ["overdue", "today", "week"].forEach(function (g) {
      var list = mine ? tagItems(arr((home.todo || {})[g]), state.v) : [];
      others.forEach(function (p) { list = list.concat(tagItems(arr((p.data.todo || {})[g]), p.x.v)); });
      out.todo[g] = list.sort(function (a, b) { return key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0; });
    });
    out.counts = Object.assign({}, home.counts || {}, { overdue: out.todo.overdue.length, today: out.todo.today.length, week: out.todo.week.length });
    return out;
  }

  /** 她正在打字、有開著的表單、隨手記有還沒存成的字時不重畫，免得字不見。 */
  function busyTyping() {
    if (state.view === "note" && state.note && (state.note.unsaved || state.note.timer)) return true;
    if (Array.prototype.some.call($("main").querySelectorAll(".form-row"), openForm)) return true;
    var a = document.activeElement;
    return !!(a && $("main").contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName) && a.type !== "checkbox" && a.type !== "file");
  }

  /** 開著、填得了的表單；離線隨手記那格一直都在，打了字才算。 */
  function openForm(row) {
    var el = row.querySelector("input:not(:disabled), select:not(:disabled), textarea:not(:disabled)");
    return !!el && (!row.classList.contains("offline-note") || !!el.value);
  }

  function refreshHome() {
    if (state.view === "home" && busyTyping()) return Promise.resolve();
    return loadHome();
  }

  /** 大搜尋框：左邊放放大鏡。 */
  function searchBox(input) {
    return h("div", { cls: "searchbox" }, [icon("search"), input]);
  }

  function drawHome(home) {
    var search = h("input", { cls: "input search", attrs: { type: "search", placeholder: state.offline ? "找卡：" + NEED_HOST : "找卡：打字按 Enter",
      "aria-label": "找卡", disabled: state.offline } });
    search.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.isComposing || ev.keyCode === 229) return;
      var q = search.value.trim();
      if (q) location.hash = "#/find?q=" + enc(q);
    });
    main([
      badBar(arr(home.bad), arr(home.busy)),
      homeHint(),
      h("div", { cls: "hello" }, [h("p", { cls: "date" }, [icon("calendar"), h("span", { text: dayText(home.today) })]), h("h1", { text: greeting() })]),
      statsRow(home),
      h("div", { cls: "unassigned-slot" }),
      searchBox(search),
      todaySection(home),
      confirmSection(home),
      weekSection(home),
      recentSection(home)
    ]);
    enrichHome();
  }

  /** 首頁的日程只帶實體與重複（kb home 格式不動）：畫完另抓 /api/agenda，照 id 補上子項、負責人、標籤這些；抓不到照舊。 */
  function enrichHome() {
    if (state.offline) return;
    fetchEach("/api/agenda").then(function (m) {  // 勾著的庫都抓：沒人負責、補欄位跟首頁的待辦同一份（#105 第 3 條）
      if (!m.ok.length || state.view !== "home") return;
      var all = mergeAgenda(m.ok);
      state.agendaFull = all;
      var r = { data: all };
      var slot = $("main").querySelector(".unassigned-slot");
      var bar = slot && unassignedBar(r.data, function () {
        state.agendaOnlyNext = true;  // 照上次選的檢視只看沒人負責的，不改使用者選的（D-577 第 4 點）
        location.hash = pageHash(AGENDA_PAGE);
      }, false);
      if (slot) slot.replaceChildren.apply(slot, bar ? [bar] : []);
      var by = {};
      arr(r.data.items).forEach(function (x) { by[x.id] = x; });
      Array.prototype.forEach.call($("main").querySelectorAll("[data-agenda-id]"), function (row) {
        var full = by[row.getAttribute("data-agenda-id")];
        if (full) patchRow(row, full);
      });
    }).catch(function () {});
  }

  /** 頂端一排數字小卡：大數字、小字、圖示；點了捲到那一區。 */
  function statsRow(home) {
    var todo = home.todo || {};
    var asks = confirmCount(home);
    var cells = [
      ["s-today", "sun", arr(todo.today).length, "今天", "sec-today"],
      ["s-late", "alarm-clock", arr(todo.overdue).length, "過期", "sec-today"],
      ["s-ask", "circle-help", asks, "要確認", "sec-confirm"],
      ["s-week", "calendar-days", arr(todo.week).length, "這週", "sec-week"]
    ];
    return h("div", { cls: "stats" }, cells.map(function (c) {
      return h("button", { cls: "stat " + c[0] + (c[2] ? "" : " zero"), attrs: { type: "button", "aria-label": c[3] + " " + c[2] + " 件" },
        on: { click: function () { goSection(c[4]); } } },
      [h("span", { cls: "stat-icon" }, [icon(c[1])]), h("span", { cls: "stat-num", text: String(c[2]) }), h("span", { cls: "stat-label", text: c[3] })]);
    }));
  }

  function goSection(id) {
    var el = $(id);
    if (!el) return;
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
  }

  function confirmCount(home) {
    var asks = arr(home.confirm).filter(function (c) { return c && arr(c.results).some(function (r) { return r && Array.isArray(r.argv); }); });
    var others = arr(home.others).filter(function (o) { return o && o.dismiss; });
    return asks.length + others.length + arr(home.claude).length;
  }

  function todaySection(home) {
    var todo = home.todo || {};
    var items = arr(todo.overdue).concat(arr(todo.today));
    var queued = queuedActs();
    var adds = queued.add.map(function (b) {
      return h("div", { cls: "todo queued-row" }, [h("span", { cls: "check" }), h("span", { cls: "todo-text", text: b.text || "" }),
        h("span", { cls: "queued" }, [icon("clock"), h("span", { text: QUEUED_TEXT })])]);
    });
    var list = h("div", { cls: "todo-list" }, items.length || adds.length ? items.map(function (it) { return todoRow(it, home, queued); }).concat(adds)
      : [emptyState("circle-check", "今天沒有要做的事", true)]);
    var late = arr(todo.overdue).length;
    return h("section", { cls: "section", attrs: { id: "sec-today" } }, [
      sectionHead("sun", "今天要做的", items.length + adds.length, [uploadButton()], late ? "late" : ""),
      h("div", { cls: "box" }, [list, addRow(home)])
    ]);
  }

  /** " 14:00" 或 " 14:00–17:00"；沒時間空字串（B-814）。 */
  function clockText(it) {
    return it.time ? " " + it.time + (it.end_time ? "\u2013" + it.end_time : "") : "";
  }

  function whenText(it, home) {
    if (it.late) {
      var a = utc(it.date);
      var b = utc(home.today);
      var n = a !== null && b !== null ? Math.round((b - a) / 86400000) : null;
      return n && n > 0 ? "過期 " + n + " 天" : "過期";
    }
    if (it.passed) return "已過 " + shortDay(it.date);
    var clock = clockText(it);
    if (it.date === home.today) return "今天" + clock;
    return shortDay(it.date) + clock;
  }

  /** 照卡的編號開那張卡；別的庫的卡要先設成主要的庫（看卡只看主要的庫）。 */
  function openCardId(fid, v) {
    if (v && v !== state.v) {
      var x = vaultOf(v);
      toast("這份在「" + (x ? x.name : "別的庫") + "」：點那個庫的 ☆ 設成主要的庫再看", null, true);
      return;
    }
    cardsData().then(function (d) {
      var c = arr(d && d.cards).filter(function (y) { return y.id === fid; })[0];
      if (c && c.path) location.hash = pageHash(c.path);
      else toast("找不到這份的卡", null, true);
    }, function () { toast("卡讀不到", null, true); });
  }

  function openItem(it) {
    var fid = it.origin && it.origin.card;
    if (!(it.card && it.card.path) && /^f-/.test(fid || "")) {
      cardsData().then(function (d) {
        var c = arr(d && d.cards).filter(function (x) { return x.id === fid; })[0];
        if (c && c.path) location.hash = pageHash(c.path);
        else toast("找不到這件的卡", null, true);
      });
      return;
    }
    var p = it.card && it.card.path ? it.card.path : AGENDA_PAGE;
    if (p === AGENDA_PAGE && state.page === AGENDA_PAGE) {
      toast("這件沒有對應的卡");
      return;
    }
    location.hash = pageHash(p);
  }

  function todoRow(it, home, queued) {
    var row = h("div", { cls: "todo", attrs: { "data-agenda-id": it.id } });
    var box = h("input", { attrs: { type: "checkbox", "aria-label": "打勾：" + (it.text || "") } });
    box.addEventListener("change", function () {
      box.disabled = true;
      act({ action: "done", id: it.id }, false, it);
    });
    var waiting = queued && (queued.done[it.id] || queued.edit[it.id]);
    withDot(row, it);  // 勾了幾個庫：前面標是哪個庫的（#105 第 3 條）
    var when = h("button", {
      cls: "when " + (it.late ? "late" : it.passed ? "passed" : it.date === home.today ? "today" : ""),
      text: whenText(it, home),
      attrs: { type: "button", title: "改日期與時間" }
    });
    var form = null;
    var toggleForm = function () {
      if (form) {
        form.remove();
        form = null;
        return;
      }
      form = editForm(it, function () {
        form.remove();
        form = null;
      });
      row.insertBefore(form, row.querySelector(".guess"));
      form.querySelector("input").focus();
    };
    when.addEventListener("click", toggleForm);
    row.appendChild(h("label", { cls: "check" }, [box, icon("check")]));
    row.appendChild(line1("button", it.text || "", "linkish todo-text", { attrs: { type: "button" }, on: { click: function () { openItem(it); } } }));
    if (waiting) {  // 離線排著的：先照做（打勾的劃掉、改的日期先顯示），標淡字
      if (queued.done[it.id]) {
        box.checked = true;
        box.disabled = true;
        row.classList.add("queued-done");
      } else {
        var e = queued.edit[it.id];
        when.textContent = shortDay(e.date || it.date) + clockText({ time: e.time || it.time, end_time: e.end_time || it.end_time });
      }
      row.appendChild(h("span", { cls: "queued" }, [icon("clock"), h("span", { text: QUEUED_TEXT })]));
    }
    row.appendChild(bitsEl(it));
    row.appendChild(when);
    var toggleDetail = detailToggle(row, it);
    // 次要動作：滑過才出現（手機沒有滑過，一直顯示）
    row.appendChild(h("span", { cls: "row-actions" }, [
      iconButton("calendar-clock", "改日期與時間", toggleForm),
      iconButton("list", "詳細", toggleDetail),
      iconButton("external-link", "打開這件的卡", function () { openItem(it); })
    ]));
    if (it.inferred) row.appendChild(guessRow(it));
    return row;  // 庫色點上面已經加過（#106 測試：一列兩個點）
  }

  function editForm(it, close) {
    var date = h("input", { cls: "input", attrs: { type: "date", value: it.date || "", "aria-label": "日期" } });
    var time = h("input", { cls: "input", attrs: { type: "time", value: it.time || "", "aria-label": "時間" } });
    var end = h("input", { cls: "input", attrs: { type: "time", value: it.end_time || "", "aria-label": "結束時間（可不填）" } });
    return h("div", { cls: "form-row" }, [
      date,
      time,
      end,
      button("好", function () {
        var body = { action: "edit", id: it.id };
        if (date.value) body.date = date.value;
        if (time.value) body.time = time.value;
        if (end.value) body.end_time = end.value;
        close();
        act(body, false, it);
      }, "btn primary"),
      button("取消", close, "btn ghost")
    ]);
  }

  // ---------- 日程的新欄位（#94、D-575）：一列的小元件與「詳細」區塊 ----------

  /** 最多 n 個，多的「+幾」。 */
  function upTo(list, n, draw) {
    var out = list.slice(0, n).map(draw);
    if (list.length > n) out.push(h("span", { cls: "more", text: "+" + (list.length - n) }));
    return out;
  }

  /** 一列的「詳細」鈕：按了在那列底下展開、再按收起；動作做完用重抓的那件重畫那列的小元件。 */
  function detailToggle(row, it) {
    var detail = null;
    return function () {
      if (detail) {
        detail.remove();
        detail = null;
        return;
      }
      detail = detailForm(it, function () {
        if (detail) detail.remove();
        detail = null;
      }, function (fresh) { patchRow(row, fresh); });
      row.insertBefore(detail, row.querySelector(".guess"));
    };
  }

  function bitsEl(it) {
    return h("span", { cls: "row-bits" }, rowBits(it));
  }

  /** 用重抓回來的那件重畫一列的小元件。 */
  function patchRow(row, it) {
    var old = row.querySelector(".row-bits");
    if (old) old.replaceWith(bitsEl(it));
  }

  /** 一列後面的小元件：掛的實體（最多 3）、子項進度、負責人（最多 2）、重複、標籤（最多 2）、留言數、只給誰；沒有值的不畫。 */
  function rowBits(it) {
    var out = upTo(arr(it.entities), 3, function (n) { return avatar(n, "sm"); });
    var subs = arr(it.checklist);
    if (subs.length) out.push(chip("list-checks", subs.filter(function (c) { return c.done; }).length + "/" + subs.length, "bit", "子項"));
    var owners = arr(it.owner);
    if (owners.length) out.push(h("span", { cls: "bit owners", attrs: { title: "負責人：" + owners.join("、") } },
      upTo(owners, 2, function (n) { return avatar(n, "sm"); })));
    if (repeatText(it.repeat)) out.push(chip("repeat", repeatText(it.repeat), "bit", "重複"));
    upTo(arr(it.tags), 2, function (t) { return chip("tag", t, "bit", "標籤"); }).forEach(function (x) { out.push(x); });
    var said = liveComments(it).length;
    if (said) out.push(chip("message-circle", String(said), "bit", "進度留言"));
    if (Array.isArray(it.whose) && it.whose.length) out.push(chip("lock", "只給 " + it.whose.join("、"), "bit", "誰的"));
    return out;
  }

  /** repeat 存的是 {every: week|month|year, from}，顯示成 每週／每月／每年。 */
  function repeatText(v) {
    if (v && typeof v === "object") return { week: "每週", month: "每月", year: "每年" }[v.every] || "";
    return v || "";
  }

  function liveComments(it) {
    return arr(it.comments).filter(function (c) { return c && !c.del; });
  }

  /** 「詳細」要的那件與成員：日程頁抓過的先用，沒有（首頁）另抓 /api/agenda。 */
  function agendaFull(id, fresh) {
    var v = state.itemV[id] || state.v;  // 那件所屬的庫：成員、me 照那個庫自己的（題二）
    var have = state.agendaFull && state.agendaFull.parts && state.agendaFull.parts[v];
    var get = have && !fresh ? Promise.resolve(have) : api("/api/agenda", { v: v }).then(function (r) {
      if (r.status !== 200 || !r.data) throw new Error((r.data && r.data.error) || "日程讀不到");
      tagItems(r.data.items, v);
      if (state.agendaFull && state.agendaFull.parts) state.agendaFull.parts[v] = r.data;
      return r.data;
    });
    return get.then(function (d) {
      var it = arr(d.items).filter(function (x) { return x.id === id; })[0];
      if (!it) throw new Error("這件已經不在日程上了");
      return { it: it, members: arr(d.members), me: d.me || null };
    });
  }

  /** 寫入「詳細」區塊的動作：要連上才送（不排隊）；409 照訊息提示。回 {ok, status, data}。 */
  /** 送出到回應前：畫面上這件的每一列（data-agenda-id）標「存檔中…」、鈕與欄位暫時不能按；回還原的函式（#106 裁定 6）。
   *  原本就停用的不動，還原時也不打開。 */
  function markSaving(id, root) {
    if (!id) return function () {};
    var sel = "[data-agenda-id=\"" + String(id).replace(/["\\]/g, "\\$&") + "\"]";
    var rows = Array.prototype.slice.call((root || document).querySelectorAll(sel));
    rows.forEach(function (row) {
      row.savingN = (row.savingN || 0) + 1;  // 同一件連送兩次：最後一個回來才還原
      if (row.savingN > 1) return;
      var drag = row.draggable;
      row.draggable = false;  // 看板卡片存檔中不能拖
      var ctl = Array.prototype.filter.call(row.querySelectorAll("button, input, select, textarea"), function (el) { return !el.disabled; });
      ctl.forEach(function (el) { el.disabled = true; });
      var tag = h("span", { cls: "saving-tag", text: "存檔中…", attrs: { role: "status" } });
      row.appendChild(tag);
      row.classList.add("saving");
      row.setAttribute("aria-busy", "true");
      row.savingUndo = function () {
        row.draggable = drag;
        ctl.forEach(function (el) { el.disabled = false; });
        if (tag.parentNode) tag.parentNode.removeChild(tag);
        row.classList.remove("saving");
        row.removeAttribute("aria-busy");
      };
    });
    var once = false;  // act 的 .then 與 catch 可能各叫一次
    return function () {
      if (once) return;
      once = true;
      rows.forEach(function (row) {
        if (--row.savingN > 0) return;
        if (row.savingUndo) row.savingUndo();
        row.savingUndo = null;
      });
    };
  }

  function detailSend(body) {
    if (state.offline) {
      toast(DETAIL_OFFLINE, null, true);
      return Promise.resolve({ ok: false });
    }
    var v = bodyVault(body) || state.v;
    var unmark = markSaving(body.id);
    return api("/api/act", { method: "POST", body: body }).then(function (r) {
      unmark();
      var d = r.data || {};
      var ok = r.status === 200 && d.ok;
      toast(d.message || d.error || (ok ? "好了" : "沒做成"), ok && d.undo ? function () { act(Object.assign({}, d.undo, { _v: v }), true); } : null, !ok);
      return { ok: ok, status: r.status, data: d };
    }).catch(function () {
      unmark();
      toast("連不上主機", null, true);
      return { ok: false };
    });
  }

  /** 每列「詳細」鈕展開的區塊：說明、負責人、誰的、重複、提前、標籤、註記（按「存」一次送，帶打開時看到的值當 expect）；
   *  子項、進度留言每個動作當下送；外部單號、附件只讀。 */
  function detailForm(it, close, onFresh) {
    var box = h("div", { cls: "form-row detail" }, [h("span", { cls: "muted", text: "載入中…" })]);
    var draw = function (fresh, keep) {  // keep：子項、進度送完重抓時，還沒存的欄位帶過去（#105 第 1 條）
      agendaFull(it.id, fresh).then(function (got) {
        box.textContent = "";
        var x = manyVaults() && vaultOf(state.itemV[it.id]);
        if (x) {  // 「詳細」頂端寫是哪個庫的（題二）
          var dot = h("span", { cls: "vdot" });
          dot.style.backgroundColor = x.color || PALETTE[0];
          box.appendChild(h("p", { cls: "in-vault detail-vault" }, [dot, h("span", { text: x.name })]));
        }
        if (onFresh) onFresh(got.it);
        detailFill(box, got, close, draw, keep);
      }).catch(function (e) {
        box.textContent = "";
        box.appendChild(h("span", { cls: "muted", text: e && e.message ? e.message : "連不上主機" }));
        box.appendChild(button("關掉", close, "btn ghost"));
      });
    };
    draw(true);  // 每次打開都重抓：expect 是「打開時看到的值」
    return box;
  }

  function detailFill(box, got, close, redraw, keep) {
    var it = got.it;
    var members = got.members;
    var off = !!state.offline;
    var field = function (label, kids) {
      return h("div", { cls: "detail-field" }, [h("span", { cls: "detail-label", text: label })].concat(kids));
    };
    var picks = function (names, chosen) {
      return members.map(function (n) {
        var b = h("input", { attrs: { type: "checkbox", value: n, "aria-label": n } });
        b.checked = names.indexOf(n) >= 0;
        return h("label", { cls: "detail-pick" }, [b, avatar(n, "sm"), h("span", { text: n })]);
      });
    };
    var picked = function (wrap) {
      return Array.prototype.slice.call(wrap.querySelectorAll("input[type=checkbox]")).filter(function (b) { return b.checked; })
        .map(function (b) { return b.value; });
    };
    var orig = keep ? keep.orig : {  // 帶過來的：expect 仍是打開時看到的值
      text: it.text || "", owner: arr(it.owner).slice(), whose: Array.isArray(it.whose) && it.whose.length ? it.whose.slice() : "team",
      repeat: repeatText(it.repeat) || "不重複", lead_days: it.lead_days === undefined || it.lead_days === null ? "" : String(it.lead_days), note: it.note || ""
    };
    var cur = keep ? keep.now : orig;  // 畫出來的值：帶過來的用她改到一半的
    var text = h("input", { cls: "input grow", attrs: { type: "text", value: cur.text, maxlength: 200, "aria-label": "說明" } });
    box.appendChild(field("說明", [text]));
    var ownerBox = null;
    var whoseBox = null;
    var teamBox = null;
    if (members.length) {
      ownerBox = h("span", { cls: "detail-picks" }, picks(cur.owner || orig.owner));
      box.appendChild(field("負責人", [ownerBox]));
      teamBox = h("input", { attrs: { type: "checkbox", "aria-label": "全隊" } });
      var whose0 = cur.whose || orig.whose;
      teamBox.checked = whose0 === "team";
      whoseBox = h("span", { cls: "detail-picks" }, [h("label", { cls: "detail-pick" }, [teamBox, h("span", { text: "全隊" })])]
        .concat(picks(whose0 === "team" ? [] : whose0)));
      if (it.origin && it.origin.card) whoseBox = null;  // 從檔案整理來的一律全隊（D-289），kb 不收改
      box.appendChild(field("誰的", whoseBox ? [whoseBox] : [h("span", { cls: "muted", text: "全隊（從檔案整理來的）" })]));
    }
    var repeat = h("select", { cls: "input", attrs: { "aria-label": "重複" } }, REPEATS.map(function (r) {
      var o = h("option", { text: r, attrs: { value: r } });
      if (r === cur.repeat) o.selected = true;
      return o;
    }));
    var lead = h("input", { cls: "input", attrs: { type: "number", min: 0, max: 365, value: cur.lead_days, "aria-label": "提前幾天提醒" } });
    box.appendChild(field("重複", [repeat, h("span", { cls: "muted", text: "提前" }), lead, h("span", { cls: "muted", text: "天提醒" })]));
    var tagAdd = keep ? keep.tagAdd.slice() : [];
    var tagDrop = keep ? keep.tagDrop.slice() : [];
    var tagWrap = h("span", { cls: "detail-picks" });
    var tagHintBox = h("span", { cls: "tag-hint-wrap" });  // 放在已有標籤上方：加、拿標籤時建議不會被往下推（#109 第二輪修）
    var hintBase = arr(it.tags).slice();  // 建議照打開時的標籤算一次，加了、拿了都不移位（#109 修正輪）
    var addTag = function (t) {
      var i = tagDrop.indexOf(t);
      if (i >= 0) tagDrop.splice(i, 1);
      else if (arr(it.tags).indexOf(t) < 0 && tagAdd.indexOf(t) < 0) tagAdd.push(t);
      drawTags();
    };
    var drawTags = function () {
      tagWrap.textContent = "";
      var has = arr(it.tags).filter(function (t) { return tagDrop.indexOf(t) < 0; }).concat(tagAdd);
      tagHintBox.textContent = "";
      tagHintBox.appendChild(tagHints(it.v || state.itemV[it.id] || state.v, hintBase, has, addTag));  // 點現有的：跟打字加的一樣，按「存」才送（#109）
      has.forEach(function (t) {
        tagWrap.appendChild(h("span", { cls: "tag" }, [icon("tag"), h("span", { text: t }), iconButton("x", "拿掉標籤 " + t, function () {
          var i = tagAdd.indexOf(t);
          if (i >= 0) tagAdd.splice(i, 1);
          else tagDrop.push(t);
          drawTags();
        }, "icon-btn tiny")]));
      });
    };
    drawTags();
    var tagIn = h("input", { cls: "input", attrs: { type: "text", maxlength: 20, placeholder: "加標籤", "aria-label": "加標籤" } });
    if (keep && keep.tagTyping) tagIn.value = keep.tagTyping;
    tagIn.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.isComposing) return;
      ev.preventDefault();
      var t = tagIn.value.trim().replace(/^#/, "");
      if (!t) return;
      tagIn.value = "";
      addTag(t);
    });
    box.appendChild(field("標籤", [tagHintBox, tagWrap, tagIn]));
    var note = h("textarea", { cls: "input grow", attrs: { rows: 3, maxlength: 1000, "aria-label": "註記" } });
    note.value = cur.note;
    box.appendChild(field("註記", [note]));

    // 她改到一半、還沒按「存」的：說明、負責人、誰的、重複、提前、標籤、註記
    var draft = function () {
      var now = { text: text.value.trim(), repeat: repeat.value, lead_days: lead.value.trim(), note: note.value };
      if (ownerBox) {
        now.owner = picked(ownerBox);
        if (whoseBox) {
          now.whose = teamBox.checked ? "team" : picked(whoseBox);
          if (Array.isArray(now.whose) && !now.whose.length) now.whose = "team";
        }
      }
      return now;
    };
    // 子項、進度：每個動作當下送，送完重抓這件；還沒存的欄位帶過去不丟（#105 第 1 條）
    var after = function (r) {
      if (r.ok || r.status === 409) redraw(true, { orig: orig, now: draft(), tagAdd: tagAdd, tagDrop: tagDrop, tagTyping: tagIn.value });
    };
    var afterSay = function (r) {  // 沒送成（409 也是）不重畫：她打的字留在那格
      if (r.ok) after(r);
      return r;
    };
    var subs = arr(it.checklist);
    var subList = h("div", { cls: "detail-list" }, subs.map(function (c, i) {
      var box2 = h("input", { attrs: { type: "checkbox", "aria-label": "勾：" + (c.text || "") } });
      box2.checked = !!c.done;
      box2.disabled = off;
      box2.addEventListener("change", function () {
        detailSend({ action: "check", id: it.id, op: box2.checked ? "done" : "undo", sub: c.id }).then(after);
      });
      var label = h("button", { cls: "linkish clamp", text: c.text || "", attrs: { type: "button", title: "改字" } });
      label.addEventListener("click", function () {
        if (off) return;
        var inp = h("input", { cls: "input grow", attrs: { type: "text", value: c.text || "", maxlength: 200, "aria-label": "子項的字" } });
        label.replaceWith(inp);
        inp.focus();
        var done = false;
        var save = function () {
          if (done) return;
          done = true;
          var t = inp.value.trim();
          if (!t || t === c.text) return redraw(false, { orig: orig, now: draft(), tagAdd: tagAdd, tagDrop: tagDrop, tagTyping: tagIn.value });
          detailSend({ action: "check", id: it.id, op: "edit", sub: c.id, text: t }).then(after);
        };
        inp.addEventListener("keydown", function (ev) { if (ev.key === "Enter" && !ev.isComposing) save(); });
        inp.addEventListener("blur", save);
      });
      var notes = arr(c.comments);
      var talk = h("div", { cls: "detail-sub-notes", attrs: { hidden: true } }, notes.map(function (m) {
        return h("div", { cls: "muted" }, [h("span", { text: (m.by ? who(m) + "：" : "") + (m.text || "") }),
          off || (got.me && m.by && m.by !== got.me) ? null : iconButton("x", "拿掉這則", function () {
            detailSend({ action: "check", id: it.id, op: "uncomment", sub: c.id, mid: m.id }).then(after);
          }, "icon-btn tiny")]);
      }).concat(off ? [] : [sayBox("在這項底下留言", function (t) {
        return detailSend({ action: "check", id: it.id, op: "comment", sub: c.id, text: t }).then(afterSay);
      })]));
      var move = function (to) { detailSend({ action: "check", id: it.id, op: "move", sub: c.id, to: to }).then(after); };
      var ctl = off ? [] : [
        i > 0 ? iconButton("arrow-up", "上移", function () { move(i); }, "icon-btn tiny") : null,
        i < subs.length - 1 ? iconButton("chevron-down", "下移", function () { move(i + 2); }, "icon-btn tiny") : null,
        iconButton("x", "拿掉這項", function () { detailSend({ action: "check", id: it.id, op: "remove", sub: c.id }).then(after); }, "icon-btn tiny")
      ];
      var talkBtn = iconButton("message-circle", "留言（" + notes.length + "）", function () { talk.hidden = !talk.hidden; }, "icon-btn tiny");
      if (notes.length) talkBtn.appendChild(h("span", { cls: "more", text: String(notes.length) }));
      return h("div", { cls: "detail-sub" }, [h("label", { cls: "check" }, [box2, icon("check")]), label, talkBtn].concat(ctl).concat([talk]));
    }));
    if (!off) subList.appendChild(sayBox("加一項", function (t) {
      return detailSend({ action: "check", id: it.id, op: "add", text: t }).then(afterSay);
    }));
    box.appendChild(field("子項", [subList]));

    // 進度留言：新的在上；自己的能拿掉（單人庫都是自己的）
    var talks = liveComments(it).slice().sort(function (a, b) { return String(b.at || "").localeCompare(String(a.at || "")); });
    var talkList = h("div", { cls: "detail-list" }, (off ? [] : [sayBox("加一則進度", function (t) {
      return detailSend({ action: "comment", id: it.id, text: t }).then(afterSay);
    })]).concat(talks.map(function (m) {
      var mine = !got.me || !m.by || m.by === got.me;
      return h("div", { cls: "detail-talk" }, [h("span", { cls: "muted", text: clock(m.at) + (m.by ? " " + who(m) : "") }),
        h("span", { text: m.text || "" }),
        mine && !off ? iconButton("x", "拿掉這則", function () { detailSend({ action: "comment", id: it.id, remove: m.id }).then(after); }, "icon-btn tiny") : null]);
    })));
    box.appendChild(field("進度", [talkList]));

    var refs = arr(it.refs);
    if (refs.length) box.appendChild(field("外部單號", refs.map(function (r) {
      var t = (r.sys ? r.sys + " " : "") + (r.label || r.key || "");
      return /^https?:\/\//.test(r.url || "") ? h("a", { cls: "tag", text: t, attrs: { href: r.url, target: "_blank", rel: "noopener" } }) : chip(null, t);
    })));
    var docs = arr(it.docs);
    if (docs.length) box.appendChild(field("附件", docs.map(function (d) {
      var f = docLink(d, it.doc_files);
      if (!f.href) return chip(null, f.text);
      return h("a", { cls: "tag", text: f.text, attrs: { href: withV(f.href, it.v || state.itemV[it.id] || state.v), target: "_blank", rel: "noopener", title: f.text } });
    })));

    var save = button("存", function () {
      var body = { action: "set", id: it.id, expect: {} };
      var now = draft();
      Object.keys(now).forEach(function (k) {
        if (JSON.stringify(sorted(now[k])) === JSON.stringify(sorted(orig[k]))) return;
        body[k] = k === "lead_days" ? +now[k] : now[k];
        body.expect[k] = k === "lead_days" ? (orig[k] === "" ? null : orig[k]) : orig[k];
      });
      if (body.lead_days !== undefined && (now.lead_days === "" || !(body.lead_days >= 0 && body.lead_days <= 365))) {
        toast("提前天數要 0～365", null, true);
        return;
      }
      if (tagAdd.length) body.tag_add = tagAdd.slice();
      if (tagDrop.length) body.tag_remove = tagDrop.slice();
      if (!Object.keys(body.expect).length) delete body.expect;
      if (!body.expect && !body.tag_add && !body.tag_remove) return close();
      save.disabled = true;
      detailSend(body).then(function (r) {
        save.disabled = false;
        if (r.ok) {
          state.agendaFull = null;
          close();
          return loadHome().then(redrawSpecial);
        }
        if (r.status === 409) redraw(true);  // 別人剛改過：重抓、顯示新值，不寫
      });
    }, "btn primary");
    save.disabled = off;
    box.appendChild(h("div", { cls: "detail-field" }, [save, button("取消", close, "btn ghost"),
      off ? h("span", { cls: "muted", text: DETAIL_OFFLINE }) : null]));
    if (off) Array.prototype.forEach.call(box.querySelectorAll("input, select, textarea"), function (el) { el.disabled = true; });
  }

  function sorted(v) {
    return Array.isArray(v) ? v.slice().sort() : v;
  }

  /** 一份附件（清冊編號或網址）顯示什麼、連到哪；files 是主機查好的 [{id, name, url, closed}]。說過不讀的沒有連結。 */
  function docLink(d, files) {
    var f = arr(files).filter(function (x) { return x && x.id === d; })[0] || {};
    if (/^https?:\/\//i.test(d)) return { text: String(d).replace(/\/+$/, "").split("/").pop(), href: d };
    return { text: f.name || String(d), href: f.closed ? null : f.url || "/api/file?id=" + encodeURIComponent(d) };
  }

  /** 一個輸入框＋「加」鈕：Enter 或按鈕送，send 回 Promise<{ok}>；ok 才清掉她打的字。 */
  function sayBox(label, send) {
    var inp = h("input", { cls: "input grow", attrs: { type: "text", maxlength: 500, placeholder: label, "aria-label": label } });
    var go = function () {
      var t = inp.value.trim();
      if (!t) return;
      inp.disabled = true;
      send(t).then(function (r) {
        inp.disabled = false;
        if (r && r.ok) inp.value = "";
      }, function () { inp.disabled = false; });
    };
    inp.addEventListener("keydown", function (ev) { if (ev.key === "Enter" && !ev.isComposing) go(); });
    return h("div", { cls: "detail-add" }, [inp, button("加", go, "btn ghost")]);
  }

  /** AI 推測的日程：對、改日期、不用了（照外掛）。 */
  function guessRow(it) {
    var row = h("div", { cls: "guess" }, [h("span", { cls: "guess-tag", attrs: { title: "AI 推測的，對嗎？" } }, [icon("sparkles"), h("span", { text: "AI 推測" })])]);
    row.appendChild(iconButton("check", "對，是這樣", function () { act({ action: "inferred_ok", id: it.id }); }, "icon-btn guess-btn"));
    row.appendChild(iconButton("calendar-clock", "改日期", function () {
      var date = h("input", { cls: "input", attrs: { type: "date", value: it.date || "", "aria-label": "新日期" } });
      var f = h("div", { cls: "form-row" }, [date, button("好", function () {
        if (date.value) act({ action: "inferred_move", id: it.id, date: date.value });
      }, "btn primary"), button("取消", function () { f.remove(); }, "btn ghost")]);
      row.appendChild(f);
      date.focus();
    }, "icon-btn guess-btn"));
    row.appendChild(iconButton("x", "不用了", function () { act({ action: "inferred_cancel", id: it.id }); }, "icon-btn guess-btn"));
    return row;
  }

  var YEAR_SPAN = 5;  // 同主機 web_pages.YEAR_SPAN

  /** 日期的年份不在今年前後 YEAR_SPAN 年：回一句中文；沒問題（或沒填）回 ""。today 是 YYYY-MM-DD，沒有用這台的。 */
  function dateYearBad(day, today) {
    if (!day) return "";
    var y = +String(day).slice(0, 4);
    var now = +String(today || new Date().toISOString()).slice(0, 4);
    return y >= now - YEAR_SPAN && y <= now + YEAR_SPAN ? "" : "日期的年份要在 " + (now - YEAR_SPAN) + "～" + (now + YEAR_SPAN) + " 之間";
  }

  var ADD_KINDS = ["到期", "會議", "提醒"];  // 新增表單的種類（期間要起訖，到詳細或對 AI 說）

  /** 新增日程（#105 第 7 條）：要做什麼、種類、日期、時間、負責人（多人庫）、標籤、放哪個庫；
   *  日期不對時表單留著、寫中文；送出後主機回格式不對也留著。 */
  function addRow(home) {
    var wrap = h("div", { cls: "add" });
    var toggle = button("新增", function () {
      if (wrap.querySelector(".form-row")) return;
      var date = h("input", { cls: "input", attrs: { type: "date", value: home.today || "", "aria-label": "日期" } });
      var time = h("input", { cls: "input", attrs: { type: "time", "aria-label": "時間（可不填）" } });
      var end = h("input", { cls: "input", attrs: { type: "time", "aria-label": "結束時間（可不填）" } });
      var text = h("input", { cls: "input grow", attrs: { type: "text", placeholder: "要做什麼", "aria-label": "要做什麼" } });
      var kind = h("select", { cls: "input", attrs: { "aria-label": "種類" } }, ADD_KINDS.map(function (k) { return h("option", { text: k, attrs: { value: k } }); }));
      var tags = h("input", { cls: "input", attrs: { type: "text", maxlength: 100, placeholder: "標籤（逗號分開）", "aria-label": "標籤" } });
      var err = h("p", { cls: "form-err", attrs: { role: "alert", hidden: true } });
      var typedTags = function () { return tags.value.split(/[,，、]/).map(function (t) { return t.trim().replace(/^#/, ""); }).filter(Boolean); };
      var tagHintBox = h("span", { cls: "tag-hint-wrap" });
      var drawHints = function () {  // 那個庫用過、還沒打進欄位的；點了接在欄位後面，送出時跟打字的一起送（#109）
        tagHintBox.textContent = "";
        tagHintBox.appendChild(tagHints(whereV(), [], typedTags(), function (t) {
          var next = typedTags().concat(t).join("、");
          if (next.length <= 100) tags.value = next;  // 欄位上限 100 字：放不下就不加
          drawHints();
        }));
      };
      tags.addEventListener("input", drawHints);
      var owners = h("span", { cls: "detail-picks add-owners" });
      var say = function (t) {
        err.textContent = t || "";
        err.hidden = !t;
      };
      var where = null;
      var whereV = function () { return where ? where.value : state.v; };
      var drawOwners = function () {  // 那個庫的成員（日程抓過才知道）；單人庫、還不知道就不畫
        owners.textContent = "";
        var v = whereV();
        var part = state.agendaFull && state.agendaFull.parts && state.agendaFull.parts[v];
        if (!part && !state.offline) {  // 這個庫的日程還沒抓過：抓一次拿成員名單再畫
          api("/api/agenda", { v: v }).then(function (r) {
            if (r.status !== 200 || !r.data || whereV() !== v || !owners.isConnected) return;
            owners.textContent = "";
            addOwners(arr(r.data.members));
          }).catch(function () {});
          return;
        }
        addOwners(arr(part.members));
      };
      var addOwners = function (members) {
        members.forEach(function (n) {
          var b = h("input", { attrs: { type: "checkbox", value: n, "aria-label": n } });
          owners.appendChild(h("label", { cls: "detail-pick" }, [b, avatar(n, "sm"), h("span", { text: n })]));
        });
      };
      var send = function () {
        say("");
        if (!text.value.trim()) {
          text.focus();
          return;
        }
        if ((date.validity && date.validity.badInput) || (date.value && !/^\d{4}-\d{2}-\d{2}$/.test(date.value))) {
          say("日期要寫成 2026-12-17 這樣，或用日曆選");
          date.focus();
          return;
        }
        var yearBad = dateYearBad(date.value, home.today);
        if (yearBad) {  // 年份打歪（0231 之類）：留著、寫中文（#105 裁定 6）
          say(yearBad);
          date.focus();
          return;
        }
        var body = { action: "add", text: text.value.trim(), kind: kind.value };
        if (date.value) body.date = date.value;
        if (time.value) body.time = time.value;
        if (end.value) body.end_time = end.value;
        var who = Array.prototype.slice.call(owners.querySelectorAll("input:checked")).map(function (b) { return b.value; });
        if (who.length) body.owner = who;
        var tg = typedTags();
        if (tg.length) body.tags = tg;
        if (where) {  // 放哪個庫（題二）：記住上次選的
          body._v = where.value;
          lsSet(ADD_KEY, where.value);
        }
        ok.disabled = true;
        act(body).then(function (d) {
          ok.disabled = false;
          if (d && d.ok === false) return say(d.error || d.message || "沒做成");  // 沒加成：表單與她打的字留著
          form.remove();
        }, function () { ok.disabled = false; });
      };
      text.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" && !ev.isComposing && ev.keyCode !== 229) send();
      });
      if (manyVaults()) {
        var last = lsGet(ADD_KEY);
        var pick = vaultOf(last) ? last : state.v;
        where = h("select", { cls: "input vault-select", attrs: { "aria-label": "放哪個庫" } });
        state.vaults.forEach(function (x) {
          var o = h("option", { text: x.name, attrs: { value: x.v } });
          o.selected = x.v === pick;
          where.appendChild(o);
        });
        where.addEventListener("change", drawOwners);
        where.addEventListener("change", drawHints);
      }
      drawOwners();
      drawHints();
      var ok = button("送出", send, "btn primary");
      var form = h("div", { cls: "form-row add-form" }, [text, kind, date, time, end, where, owners, tagHintBox, tags, ok,
        button("取消", function () { form.remove(); }, "btn ghost"), err]);
      wrap.appendChild(form);
      text.focus();
    }, "linkish add-toggle", "plus");
    wrap.appendChild(toggle);
    return wrap;
  }

  function confirmSection(home) {
    var asks = arr(home.confirm).filter(function (c) { return c && arr(c.results).some(function (r) { return r && Array.isArray(r.argv); }); });
    var others = arr(home.others).filter(function (o) { return o && o.dismiss; });
    // counts.claude 含 others；others 已經一張一張畫成「知道了」，這行只數還沒畫出來的（claude[]）
    var n = arr(home.claude).length;
    if (!asks.length && !others.length && !n) return null;
    var kids = asks.map(askCard).concat(others.map(otherCard));
    if (n > 0) {
      kids.push(h("button", { cls: "linkish more-line", attrs: { type: "button" }, on: { click: function () { askAi(CLAUDE_ASK); } } },
        [icon("sparkles"), h("span", { cls: "grow", text: "還有 " + n + " 件要跟 AI 一起看" }), icon("arrow-right")]));
    }
    return h("section", { cls: "section", attrs: { id: "sec-confirm" } }, [sectionHead("circle-help", "要你確認的", asks.length + others.length + n)].concat(kids));
  }

  /** 從原句抽「名字」、類型、一句短問題；抽不出名字回 null。 */
  function askParts(text) {
    var t = String(text || "");
    var m = /「([^」]{1,24})」(?:（([^，、）]{1,8}))?/.exec(t);
    if (!m) return null;
    var tail = t.indexOf("：") >= 0 ? t.slice(t.lastIndexOf("：") + 1) : t.slice(m.index + m[0].length);
    var q = /[^？?。！]+[？?]/.exec(tail);
    return { name: m[1], type: m[2] || "", q: (q ? q[0] : tail).trim() };
  }

  function askCard(c) {
    var parts = askParts(c.text);
    var body = h("div", { cls: "ask-body" });
    var card = h("div", { cls: "ask" + (c.urgent ? " urgent" : "") + (parts ? " named" : "") });
    if (parts) {
      card.appendChild(avatar(parts.name, "lg"));
      body.appendChild(h("div", { cls: "ask-head" }, [h("h3", { cls: "ask-name", text: parts.name }),
        parts.type ? chip(entIcon(parts.type), parts.type, "", "類型") : null, c.urgent ? chip("triangle-alert", "急", "amber") : null]));
      body.appendChild(line1("p", parts.q, "ask-q"));
      body.appendChild(h("details", { cls: "ask-more" }, [h("summary", { attrs: { title: "看原句" } }, [icon("chevron-down"), h("span", { cls: "sr", text: "看原句" })]),
        h("p", { text: c.text || "" })]));
    } else {
      card.appendChild(h("span", { cls: "ask-icon" }, [icon(c.urgent ? "triangle-alert" : "circle-help")]));
      body.appendChild(line1("p", c.text || "", "ask-q", { on: { click: function (ev) { ev.currentTarget.classList.toggle("clamp"); } } }));
    }
    card.appendChild(body);
    var answers = h("div", { cls: "answers" });
    var slot = h("div");
    if (state.offline) body.appendChild(chip("cloud-off", NEED_HOST, "", null));
    arr(c.results).forEach(function (r, idx) {
      if (!r || !Array.isArray(r.argv)) return;
      var b = answers.appendChild(button(r.label || "好", function () {
        if (!r.fill) {
          act({ action: "answer", key: c.key, result: idx, label: r.label, _v: c.v });
          return;
        }
        slot.textContent = "";
        slot.appendChild(fillForm(r.fill, function (value) { act({ action: "answer", key: c.key, result: idx, label: r.label, value: value, _v: c.v }); }));
      }));
      b.disabled = state.offline;  // 「要你確認的」不排隊：離線時按鈕停用
    });
    body.appendChild(answers);
    body.appendChild(slot);
    return card;
  }

  function fillForm(fill, done) {
    var input;
    if (fill.input === "select" && Array.isArray(fill.options)) {
      input = h("select", { cls: "input grow", attrs: { "aria-label": fill.name || "選一個" } },
        fill.options.map(function (o) { return h("option", { text: o.label || o.value, attrs: { value: o.value } }); }));
    } else {
      input = h("input", { cls: "input grow", attrs: { type: fill.input === "date" ? "date" : "text", "aria-label": fill.name || "請填", placeholder: fill.name || "" } });
    }
    var ok = function () {
      var v = String(input.value || "").trim();
      if (!v) {
        input.focus();
        return;
      }
      done(v);
    };
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.isComposing && ev.keyCode !== 229) ok();
    });
    setTimeout(function () { input.focus(); }, 0);
    return h("div", { cls: "form-row" }, [input, button("好", ok, "btn primary")]);
  }

  function otherCard(o) {
    return h("div", { cls: "ask" }, [h("span", { cls: "ask-icon" }, [icon("info")]), h("div", { cls: "ask-body" }, [line1("p", o.text || "", "ask-q", {
      on: { click: function (ev) { ev.currentTarget.classList.toggle("clamp"); } } }),
      h("div", { cls: "answers" }, [button("知道了", function () { act({ action: "dismiss", id: o.id }); }, "btn", "check")])])]);
  }

  /** 這週：今天起七天一排格子（星期、日期大字、有事的點），今天主色；點一天只看那天的，再點一次看整週。 */
  function weekSection(home) {
    var todo = home.todo || {};
    var items = arr(todo.week);
    var all = arr(todo.today).concat(items);
    if (utc(home.today) === null) return null;
    var days = [0, 1, 2, 3, 4, 5, 6].map(function (i) {
      var day = addDays(home.today, i);
      return { day: day, items: all.filter(function (it) { return it.date === day; }) };
    });
    if (!days.some(function (d) { return d.day === state.weekDay; })) state.weekDay = null;
    var strip = h("div", { cls: "week-strip", attrs: { role: "group", "aria-label": "這週七天" } });
    var list = h("div", { cls: "box week-list" });
    var draw = function () {
      strip.textContent = "";
      days.forEach(function (d, i) {
        var t = new Date(utc(d.day));
        var n = d.items.length;
        var dots = h("span", { cls: "wd-dots" }, n > 3 ? [h("span", { cls: "wd-more", text: String(n) })]
          : d.items.map(function () { return h("i"); }));
        strip.appendChild(h("button", {
          cls: "wd" + (i === 0 ? " today" : "") + (n ? " has" : "") + (state.weekDay === d.day ? " on" : ""),
          attrs: { type: "button", "aria-pressed": state.weekDay === d.day ? "true" : "false", "aria-label": shortDay(d.day) + " " + n + " 件" },
          on: { click: function () {
            state.weekDay = state.weekDay === d.day ? null : d.day;
            draw();
          } }
        }, [h("span", { cls: "wd-name", text: i === 0 ? "今天" : WEEKDAY.charAt(t.getUTCDay()) }), h("span", { cls: "wd-num", text: String(t.getUTCDate()) }), dots]));
      });
      var pick = state.weekDay ? days.filter(function (d) { return d.day === state.weekDay; })[0].items : items;
      list.textContent = "";
      if (!pick.length) list.appendChild(emptyState("calendar-days", state.weekDay ? "這天沒排事" : "這週沒排事", true));
      pick.forEach(function (it) {
        var wrow = h("div", { cls: "week-row", attrs: { "data-agenda-id": it.id } }, [
          h("span", { cls: "when", text: shortDay(it.date) + clockText(it) }),
          line1("button", it.text || "", "linkish", { attrs: { type: "button" }, on: { click: function () { openItem(it); } } }),
          bitsEl(it)
        ]);
        wrow.appendChild(h("span", { cls: "row-actions" }, [iconButton("list", "詳細", detailToggle(wrow, it))]));
        list.appendChild(wrow);
      });
    };
    draw();
    return h("section", { cls: "section", attrs: { id: "sec-week" } }, [sectionHead("calendar-days", "這週", items.length), strip, list]);
  }

  function recentSection(home) {
    var items = arr(home.recent).slice(0, 6);
    if (!items.length) return null;
    return h("section", { cls: "section" }, [sectionHead("clock", "最近"), h("div", { cls: "cards" }, items.map(function (f) {
      return h("button", { cls: "mini", attrs: { type: "button", title: f.title || "" }, on: { click: function () { if (f.card_path) location.hash = pageHash(f.card_path); } } }, [
        fileIcon(f),
        line1("span", f.title || f.card_path || "", "mini-title"),
        h("span", { cls: "mini-meta" }, [f.type ? h("span", { cls: "tag", text: f.type }) : null, realDate(f.date) ? h("span", { text: shortDay(f.date) }) : null])
      ]);
    }))]);
  }

  /** 首頁的動作：做完提示一行（有 undo 才有「復原」）、重抓首頁。復原本身不再給復原。
   *  主機沒開（或送的時候連不上）：打勾、改日期、新增排進隊伍（it 是那件，打勾與改日期帶 expect），其他的說要主機。 */
  function act(body, isUndo, it) {
    // 判沒開時也先真的送一次，送不到（下面 catch）才排隊（裁定 21）
    var v = bodyVault(body) || state.v;  // 退回也送回同一個庫
    var unmark = markSaving(body.id);
    return api("/api/act", { method: "POST", body: body }).then(function (r) {
      unmark();  // 回來了：還原，接著照常重畫
      if (r.busy) {  // 再試三次還忙：主機開著，不排隊、不說主機沒開（裁定 15）
        toast("主機正忙，等一下再按一次", null, true);
        return { ok: false, error: "主機正忙，等一下再按一次" };
      }
      // 沒到主機（Cloudflare 回的連不上、登入頁或要重新登入）才排；500、524 可能已經做了，不排免得做兩次
      if (window.WillyQueue.unreachable(r.status) || (r.data === null && (r.status < 400 || r.status === 403))) {
        throw new Error("offline");
      }
      if (state.offline) applyStatus("ok");  // 送到了：主機其實開著
      var d = r.data || {};
      var msg = d.message || d.error || (r.status === 200 ? "好了" : "沒做成");
      if (d.ok && body.action === "add" && manyVaults() && vaultOf(v)) msg += "（放在「" + vaultOf(v).name + "」）";  // 加進哪個庫（#105 第 7 條）
      toast(msg, !isUndo && d.ok && d.undo ? function () { act(Object.assign({}, d.undo, { _v: v }), true); } : null, r.status === 400);
      if (r.status === 400) return { ok: false, error: msg };  // 格式不對：什麼都沒改，不重畫（表單留著她打的字）
      redrawSpecial();  // 日程、待處理先重抓（新增的那件立刻出現，測試 #4），不等首頁
      return loadHome().then(function () { return d; });
    }).catch(function () {
      unmark();
      state.offline = true;
      showConn(false);
      checkStatus();
      return queueAct(body, it);
    });
  }

  // ---------- 傳照片或檔案 ----------

  function uploadButton() {
    var input = h("input", { attrs: { type: "file", multiple: true, accept: UPLOAD_ACCEPT, "aria-label": "傳照片或檔案" } });
    input.addEventListener("change", function () {
      var files = Array.prototype.slice.call(input.files || []);
      input.value = "";
      if (files.length) uploadFiles(files);
    });
    return h("label", { cls: "icon-btn upload", attrs: { title: "傳照片或檔案給 AI 整理" } }, [icon("upload"), input]);
  }

  /** 離線時檔案本身存進 IndexedDB（ArrayBuffer，iPhone 舊版存 Blob 不穩），主機開了照 /api/upload 送。 */
  function queueFiles(files) {
    return window.WillyQueue.queueAll(files, UPLOAD_MAX, function (f) {
      return f.arrayBuffer().then(function (data) {
        return enqueue("upload", null, "傳檔：" + f.name, { name: f.name, type: f.type, data: data });
      });
    }).then(function (got) {
      toast(window.WillyQueue.queuedSay(got, queuedText("檔先存在這台")), null, !!(got.big.length || got.bad.length));
    });
  }

  function uploadFiles(files) {
    if (state.offline) {  // 判沒開時先真的問一次主機（檔大，不先整份送），在就照常傳，不在才排（裁定 21）
      return window.WillyQueue.sendFirst(probeStatus, function (how) { return how !== "ok"; }, function () { return "queued"; })
        .then(function (got) {
          if (got === "queued") return queueFiles(files);
          applyStatus("ok");
          return uploadFiles(files);
        });
    }
    var ok = 0;
    var had = [];
    var last = "";
    var chain = Promise.resolve();
    files.forEach(function (f, i) {
      chain = chain.then(function () {
        if (f.size > UPLOAD_MAX) {
          last = f.name + "：檔太大了（50 MB 以內）";
          return null;
        }
        toast("正在傳 " + (i + 1) + "/" + files.length + "：" + f.name);
        return api("/api/upload?name=" + enc(f.name), { method: "POST", body: f, raw: true }).then(function (r) {
          var d = r.data || {};
          if (r.status === 200 && d.ok && d.have) had.push(f.name + "：" + d.message);
          else if (r.status === 200 && d.ok) ok++;
          else last = f.name + "：" + (d.message || d.error || (r.status === 413 ? "檔太大了（50 MB 以內）" : "沒放進去"));
        }).catch(function () {
          last = f.name + "：連不上主機";
        });
      });
    });
    chain.then(function () {
      toast((ok ? ["已放進暫存區，AI 會接著整理"] : []).concat(had, last ? [last] : []).join("；") || "沒放進去");
    });
  }

  // ---------- 找卡 ----------

  function quickRow() {
    return h("div", { cls: "quick" }, menuItems("menu-item").filter(function (a) { return a.dataset.key !== "home"; })
      .concat([h("span", { cls: "quick-conn muted small", text: state.connText || "" })]));
  }

  /** 找卡的一列：類型圖示、標題、所在的夾（淡字）、一段摘要（類型、日期、相關的人與案子）。 */
  function resultRow(iconEl, title, where, snip, path) {
    var kids = [line1("span", title, "result-title")];
    if (where) kids.push(h("span", { cls: "result-where" }, [icon("folder"), line1("span", where)]));
    if (snip) kids.push(h("span", { cls: "result-snip" }, snip));
    return h("button", { cls: "result", attrs: { type: "button", disabled: !path }, on: { click: function () { if (path) location.hash = pageHash(path); } } },
      [iconEl, h("span", { cls: "result-main" }, kids)]);
  }

  function renderFind(q) {
    var input = h("input", { cls: "input search", attrs: { type: "search", placeholder: "找卡：打字按 Enter", value: q || "", "aria-label": "找卡" } });
    input.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.isComposing || ev.keyCode === 229) return;
      var v = input.value.trim();
      location.hash = v ? "#/find?q=" + enc(v) : "#/find";
    });
    var out = h("div", { cls: "results" }, [skeleton(["block", "block", "block", "block"])]);
    main([quickRow(), h("h1", { cls: "find-title", text: "找卡" }), searchBox(input), out]);
    if (state.offline) {
      input.disabled = true;
      out.textContent = "";
      out.appendChild(emptyState("cloud-off", "主機沒開：找卡" + NEED_HOST + "；最近開過的卡在首頁的「最近」點得開"));
      return null;
    }
    if (!q) return fillIndex(out, "", function () { return state.view === "find"; });
    return api("/api/find?q=" + enc(q)).then(function (r) {
      if (state.view !== "find") return;
      out.textContent = "";
      var d = r.data || {};
      if (r.status !== 200) {
        out.appendChild(emptyState("circle-alert", d.error || "沒找成"));
        return;
      }
      var ents = arr(d.entities);
      var files = arr(d.files);
      if (ents.length) {
        out.appendChild(h("p", { cls: "result-head" }, [h("span", { text: "人、案子" }), h("span", { text: String(ents.length) })]));
        ents.forEach(function (e) {
          out.appendChild(resultRow(avatar(e.name, "md"), e.name || "", "", e.type ? [chip(entIcon(e.type), e.type)] : null, e.card_path));
        });
      }
      if (files.length) {
        out.appendChild(h("p", { cls: "result-head" }, [h("span", { text: "檔案" }), h("span", { text: String(d.more && d.total ? d.total : files.length) })]));
        files.forEach(function (f) {
          var snip = [f.type ? h("span", { cls: "tag", text: f.type }) : null, realDate(f.date) ? chip("calendar", shortDay(f.date)) : null]
            .concat(arr(f.entities).slice(0, 4).map(function (n) { return avatar(n, "sm"); }));
          out.appendChild(resultRow(fileIcon(f), f.title || f.card_path || "", folderText(f.card_path), snip, f.card_path));
        });
      }
      if (!ents.length && !files.length) out.appendChild(emptyState("search-x", "沒找到，換幾個字試試"));
      if (d.more) out.appendChild(h("p", { cls: "result-more", text: "還有 " + (d.total - files.length) + " 份，多打幾個字" }));
    }).catch(function () {
      out.textContent = "";
      out.appendChild(emptyState("cloud-off", "連不上主機"));
    });
  }

  // ---------- 看卡 ----------

  function getPage(path) {
    var c = state.pageCache;
    if (c && c.path === path) {
      state.pageCache = null;
      return Promise.resolve(c.r);
    }
    return api("/api/page?path=" + enc(path));
  }

  /** 麵包屑：卡所在的夾，一層一層；檔案卡（檔案索引底下）的夾點了到總目錄那一層，其他的夾不是頁、不能點。 */
  function crumbs(path) {
    var parts = dirOf(path).split("/").filter(Boolean);
    var el = h("nav", { cls: "crumbs", attrs: { "aria-label": "所在的夾" } });
    var cards = parts[0] === CARDS_DIR;
    if (cards) parts[0] = "總目錄";
    if (!parts.length) parts = ["知識庫"];
    parts.forEach(function (p, i) {
      if (i) el.appendChild(icon("chevron-right"));
      el.appendChild(cards ? h("a", { text: p, attrs: { href: i ? "#/index/" + enc(parts.slice(1, i + 1).join("/")) : "#/index" } }) : h("span", { text: p }));
    });
    return el;
  }

  /** 檔頭裡給人看的幾欄做成一排小標籤（滑過看是哪一欄）；人與案子帶頭像。其他欄（編號、指紋…）不顯示。 */
  function propsBlock(front) {
    var tags = [];
    var seen = {};
    PROP_KEYS.forEach(function (k) {
      var raw = String((front && front[k[0]]) || "").trim();
      if (!raw || seen[k[1]]) return;
      var vals = raw.replace(/^\[|\]$/g, "").split(/\s*,\s*/).filter(Boolean);
      if (!vals.length) return;
      seen[k[1]] = true;
      vals.forEach(function (v) {
        if (k[0] === "文件日期" && !realDate(v)) return;  // 「未載」之類不放
        if (k[0] === "實體") tags.push(h("span", { cls: "tag ent", attrs: { title: k[1] } }, [avatar(v, "xs"), h("span", { text: v })]));
        else tags.push(chip(k[2], realDate(v) ? shortDay(v) : v, k[0] === "卡型" || k[0] === "型別" ? "kind" : "", k[1]));
      });
    });
    return tags.length ? h("div", { cls: "props" }, tags) : null;
  }

  /** 長文件（三個以上的二、三級標題）上方放目錄：點了跳過去。 */
  function tocBlock(block) {
    var heads = Array.prototype.slice.call(block.querySelectorAll("h2, h3"));
    if (heads.length < 3) return null;
    return h("nav", { cls: "toc", attrs: { "aria-label": "目錄" } }, [h("span", { cls: "toc-head", attrs: { title: "目錄" } }, [icon("list")])].concat(heads.map(function (el) {
      return line1("button", el.textContent, "toc-item" + (el.tagName === "H3" ? " sub" : ""), { attrs: { type: "button" }, on: { click: function () {
        var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        el.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
      } } });
    })));
  }

  function renderPage(path) {
    setPage(path);
    var title = h("h1", { text: path.split("/").pop().replace(/\.md$/i, "") });
    var head = h("div", { cls: "page-head" }, [title]);
    var actions = h("div", { cls: "page-actions" });
    var back = iconButton("arrow-left", "返回", function () {
      if (history.length > 1) history.back();
      else location.hash = "#/";
    });
    var ask = iconButton("sparkles", "問 AI", function () {
      if (wide()) {
        if (!chatCall("prefill", "")) toast("對話還沒裝好");
      } else {
        location.hash = "#/chat";
      }
    }, "btn icon-only");
    actions.appendChild(ask);
    var body = h("div", { cls: "page-body" }, [skeleton(["line", "line", "short", "line", "line", "short"])]);
    main([h("div", { cls: "page-bar" }, [back, crumbs(path), actions]), head, body]);
    return getPage(path).then(function (r) {
      if (state.view !== "page" || state.page !== path) return;
      body.textContent = "";
      if (r.status !== 200 || !r.data) {
        var off = state.offline || (r.data && r.data.offline);
        body.appendChild(emptyState(off ? "cloud-off" : "file", off ? "主機沒開，這頁沒存著（只看得到最近開過的卡）" : "找不到這頁，或這頁不給看"));
        return;
      }
      title.textContent = r.data.title || title.textContent;
      if (r.data.path && r.data.path !== path) state.page = r.data.path;
      var block = mdBlock(r.data, r.data.path || path);
      dropTitle(block, title.textContent);
      var props = propsBlock(block.front);
      if (props) head.appendChild(props);
      var open = openButton(block.front);
      if (open && !/^f-/.test(block.fileId || "")) actions.insertBefore(open, ask);
      if (/^f-/.test(block.fileId || "")) {
        fileHero(head, title, block.front, r.data.markdown, block.fileId);
      } else if (/^e-/i.test(String(block.front["編號"] || ""))) {
        head.classList.add("hero");
        head.insertBefore(h("div", { cls: "hero-row" }, [avatar(title.textContent, "xl"), title]), head.firstChild);
        sectionize(block);
      } else if (/^系統\/健檢報告\//.test(state.page || "")) {
        // 健檢報告（D-362）：照範本的固定段標題拆成卡片；標題對不上就照舊畫 md，只把每段收成一塊
        if (healthReport(head, title, block)) {
          body.appendChild(block);
          return;
        }
        sectionize(block);
      }
      var panel = panelBlock(r.data.panel);
      if (panel) body.appendChild(panel);
      var toc = tocBlock(block);
      if (toc) body.appendChild(toc);
      body.appendChild(block);
    }).catch(function () {
      body.textContent = "";
      body.appendChild(emptyState("cloud-off", "連不上主機"));
    });
  }

  /** 卡裡第一個 # 標題常跟頁標題一樣（前面可能還有一句說明）：頁首已經有了，不再重複一次。 */
  function dropTitle(block, text) {
    var first = block.querySelector("h1");
    if (first && first.tagName === "H1" && first.textContent.trim() === String(text || "").trim()) first.remove();
  }

  // ---------- 選單各頁的專屬畫面（D-361） ----------

  /** 日程、待處理、總目錄不畫 md，畫專屬畫面；健檢報告與其他頁照舊畫 md。回 undefined＝不是這幾頁。 */
  function specialView(r) {
    if (r.path === AGENDA_PAGE) {
      setPage(r.path);
      state.agendaOnlyUnassigned = !!state.agendaOnlyNext;  // 只看沒人負責的只維持在這一趟：首頁點進來才開
      state.agendaOnlyNext = false;
      return renderAgenda() || true;
    }
    if (r.path === PENDING_PAGE) {
      setPage(r.path);
      return renderPending() || true;
    }
    if (r.path === INDEX_PAGE) {
      setPage(r.path);
      return renderIndex(r.dir || "") || true;
    }
    return undefined;
  }

  function redrawSpecial() {
    if (state.view !== "page") return;
    if (state.page === AGENDA_PAGE) return renderAgenda(true);
    if (state.page === PENDING_PAGE) return renderPending(true);
  }

  /** 專屬畫面的頁首：彩色方塊圖示＋大標題，右邊放切換之類的。 */
  function viewHead(iconName, title, tone, extra) {
    return h("div", { cls: "view-head" }, [h("span", { cls: "view-icon " + tone }, [icon(iconName)]), h("h1", { text: title }),
      h("span", { cls: "spacer" })].concat(extra || []));
  }

  /** 兩三個選項的切換鈕（清單／月曆）。 */
  function segmented(items, on, pick) {
    return h("div", { cls: "seg", attrs: { role: "group" } }, items.map(function (it) {
      return h("button", { cls: "seg-btn" + (it[0] === on ? " on" : ""), attrs: { type: "button", "aria-pressed": it[0] === on ? "true" : "false" },
        on: { click: function () { if (it[0] !== on) pick(it[0]); } } }, [icon(it[1]), h("span", { text: it[2] })]);
    }));
  }

  function offlineEmpty(body, what) {
    body.textContent = "";
    body.appendChild(emptyState("cloud-off", "主機沒開，" + what + NEED_HOST));
  }

  /** 首頁的資料（拿今天的日期、要你確認的）：剛抓過就用那份。 */
  function homeData(fresh) {
    if (state.home && !fresh) return Promise.resolve(state.home);
    return api("/api/home").then(function (r) {
      if (r.status === 200 && r.data) state.home = r.data;
      return state.home;
    });
  }

  /** 全部的檔案卡（kb cards list）：一分鐘內用同一份。 */
  function cardsData(fresh) {
    if (!state.cardsP || fresh || Date.now() - state.cardsAt > CARDS_TTL) {
      state.cardsAt = Date.now();
      state.cardsP = api("/api/cards").then(function (r) {
        if (r.status !== 200 || !r.data) throw new Error((r.data && r.data.error) || "卡讀不到");
        return r.data;
      });
      state.cardsP.catch(function () { state.cardsP = null; });
    }
    return state.cardsP;
  }

  // ----- 日程：清單與月曆 -----

  var TRACKED = ["deadline", "promise"];  // 照 kb agenda.TRACKED（D-129）：只有到期、承諾過了算過期

  /** kb agenda list 的一件 → 跟首頁一樣的欄位（late、passed、inferred）。過期照 D-129（#105 裁定 4）：到期、承諾過了還開著才算；
   *  提醒、會議過了還開著是 passed（「已過」，灰、不算過期）。期間的不算。 */
  function agendaItem(it, today) {
    var open = (it.status || "open") === "open";
    var past = open && !!it.date && it.date < today;
    var late = past && it.kind !== "period" && TRACKED.indexOf(it.kind) >= 0;  // 期間過了也只算「已過」（還列得出來）
    return Object.assign({}, it, { late: late, passed: past && !late, inferred: open && it.source === "inferred" });
  }

  // ---------- 日程的標籤篩選（#109，B-802）：清單、月曆、看板共用 state.agendaTags；只留在這次開著的頁面，不存 ----------

  /** 這些日程用過的標籤，照字排。 */
  function agendaTags(items) {
    var seen = [];
    items.forEach(function (it) { arr(it.tags).forEach(function (t) { if (seen.indexOf(t) < 0) seen.push(t); }); });
    return seen.sort();
  }

  /** 選幾個就要都有；沒選回原來那份。 */
  function tagFilter(items, tags) {
    if (!tags.length) return items;
    return items.filter(function (it) { return tags.every(function (t) { return arr(it.tags).indexOf(t) >= 0; }); });
  }

  /** 選著的標籤整頁都沒有了就拿掉（原地改），不會卡在 0 件。 */
  function pruneTags(sel, items) {
    var have = agendaTags(items);
    for (var i = sel.length - 1; i >= 0; i--) if (have.indexOf(sel[i]) < 0) sel.splice(i, 1);
    return sel;
  }

  /** 可以點的現有標籤：那個庫（v 沒給看全部）用過、has 裡還沒有的；用得多的在前、一樣多照字排，最多 10 個。 */
  function tagSuggest(items, v, has) {
    var n = {};
    items.forEach(function (it) {
      if (v && it.v !== v) return;
      arr(it.tags).forEach(function (t) { if (has.indexOf(t) < 0) n[t] = (n[t] || 0) + 1; });
    });
    return Object.keys(n).sort(function (a, b) { return n[b] - n[a] || (a < b ? -1 : a > b ? 1 : 0); }).slice(0, 10);
  }

  /** 建議那排：照打開時就有的（base）算一次，點過的（has 裡的）留在原位標成已加，其他不移位（#109 修正輪發現 #1）。 */
  function hintList(items, v, base, has) {
    return tagSuggest(items, v, base).map(function (t) { return { t: t, on: has.indexOf(t) >= 0 }; });
  }

  /** 「沒人負責 N 件」的 N：按下去列得出的件數（ids 是沒人負責的、items 已照標籤篩過，只算沒做完的；#109 修正輪發現 #2）。 */
  function unassignedCount(ids, items) {
    return items.filter(function (it) { return (it.status || "open") === "open" && ids.indexOf(it.id) >= 0; }).length;
  }

  /** 標籤鈕（清單、月曆的那一排與看板的篩選列共用）：點了選或取消，用手上那份重畫、不重抓。 */
  function tagPicks(tags) {
    var sel = state.agendaTags || (state.agendaTags = []);
    return tags.map(function (t) {
      var on = sel.indexOf(t) >= 0;
      return h("button", { cls: "board-pick" + (on ? " on" : ""), attrs: { type: "button", "aria-pressed": on ? "true" : "false" },
        on: { click: function () {
          var i = sel.indexOf(t);
          if (i >= 0) sel.splice(i, 1);
          else sel.push(t);
          renderAgenda(true, agendaHave());
        } } }, [h("span", { text: t })]);
    });
  }

  function tagBar(tags) {
    if (!tags.length) return null;
    return h("div", { cls: "tag-filter", attrs: { role: "group", "aria-label": "用標籤篩" } }, [icon("tag")].concat(tagPicks(tags)));
  }

  function tagEmpty() {
    var box = emptyState("tag", "沒有帶這些標籤的日程");
    box.appendChild(button("清掉篩選", function () {
      state.agendaTags = [];
      renderAgenda(true, agendaHave());
    }, "btn"));
    return box;
  }

  /** 「加標籤」下面的現有標籤：點了交給 onPick；日程還沒抓過、沒有可點的就藏起來。 */
  function tagHints(v, base, has, onPick) {
    var items = state.agendaFull ? arr(state.agendaFull.items) : [];
    var box = h("span", { cls: "tag-hints" }, hintList(items, v, base, has).map(function (x) {
      if (x.on) return h("button", { cls: "tag-hint on", attrs: { type: "button", disabled: true, "aria-label": "已加 " + x.t, title: "已加" } },
        [icon("check"), h("span", { text: x.t })]);  // 點過的不能再點，留在原位
      return h("button", { cls: "tag-hint", attrs: { type: "button", "aria-label": "加標籤 " + x.t }, on: { click: function () { onPick(x.t); } } },
        [icon("plus"), h("span", { text: x.t })]);
    }));
    box.hidden = !box.firstChild;
    return box;
  }

  function renderAgenda(quiet, pre) {  // pre：剛抓好的，切換鈕不同只是重畫時沿用，不再抓一次（#105 裁定 9）
    var saved = lsGet(AGENDA_KEY);
    var multi = !!state.agendaMulti;  // 單人庫沒有看板（D-576）；記在 agendaMulti（agendaFull 存檔後會清掉），第一次載入前照上次選的
    var mode = saved === "month" ? "month" : saved === "board" && (multi || state.agendaMulti === undefined) ? "board" : "list";
    var body = h("div", { cls: "view-body" }, [skeleton(["block", "line", "line", "line", "short", "line"])]);
    var views = [["list", "list", "清單"], ["month", "calendar-days", "月曆"]];
    if (multi) views.push(["board", "square-kanban", "看板"]);
    var seg = segmented(views, mode, function (m) {
      lsSet(AGENDA_KEY, m);
      state.agendaOnlyUnassigned = false;
      renderAgenda();
    });
    if (!quiet || !$("main").querySelector(".agenda-view")) main([h("div", { cls: "agenda-view" }, [viewHead("calendar", "日程", "blue", [seg]), body])]);
    else body = $("main").querySelector(".agenda-view .view-body");
    $("main").querySelector(".agenda-view").classList.toggle("wide", mode === "board");  // 看板用整個內容區寬度（#95 測試第 1 輪裁定 2）
    if (state.offline) return offlineEmpty(body, "日程");
    if (nothingChecked()) {
      body.textContent = "";
      body.appendChild(emptyState("square", "沒勾任何知識庫：在左邊勾要看的"));
      return Promise.resolve();
    }
    if (!pre) state.agendaPre = null;  // 重抓中：舊的那份不給翻月、換色沿用
    return (pre ? Promise.resolve(pre) : Promise.all([fetchEach("/api/agenda"), homeData()])).then(function (rs) {
      if (state.view !== "page" || state.page !== AGENDA_PAGE || rs[0].key !== mergeKey()) return;
      var m = rs[0];
      var home = rs[1];
      if (!m.ok.length || !home) throw new Error(m.busy.length ? "主機正忙，稍後重新整理" : m.bad.length ? m.bad.join("、") + " 讀不到" : "日程讀不到");
      state.agendaPre = rs;  // 換色時拿這份重畫（#106 第 6 條）
      var a = { data: mergeAgenda(m.ok) };  // 勾著的庫合成一份（題二）
      var today = home.today;
      state.agendaFull = a.data;
      state.agendaMulti = !!arr(a.data.members).length;
      if (multi !== state.agendaMulti || mode === "board" && !state.agendaMulti) return renderAgenda(false, rs);  // 多人與否跟上次畫的不同：切換鈕重畫
      if (!arr(a.data.unassigned).length) state.agendaOnlyUnassigned = false;  // 都有負責人了：不再只看沒人負責的
      var items = arr(a.data.items).map(function (it) { return agendaItem(it, today); });
      var sel = pruneTags(state.agendaTags || (state.agendaTags = []), items);
      var shown = tagFilter(items, sel);
      body.textContent = "";
      var bad = badBar(m.bad, m.busy);
      if (bad) body.appendChild(bad);
      var tb = mode === "board" ? null : tagBar(agendaTags(items));  // 看板的標籤鈕在它自己的篩選列裡（同一份選擇）
      if (tb) body.appendChild(tb);
      var only = !!(state.agendaOnlyUnassigned && arr(a.data.members).length);
      var bar = unassignedBar(a.data, function () {  // 不改使用者選的檢視（D-577 第 4 點）：月曆暫時列清單、看板只留那欄，再按一次恢復
        state.agendaOnlyUnassigned = !only;
        renderAgenda(true);
      }, only, sel.length ? unassignedCount(arr(a.data.unassigned), shown) : null);
      if (bar) body.appendChild(bar);
      if (mode === "board") {
        drawBoard(body, items, a.data, today, only);
        fillTypes(body);
      }
      else if (mode === "month" && !only) drawMonth(body, shown, today, !!sel.length);
      else drawAgendaList(body, shown, today, only ? arr(a.data.unassigned) : null, !!sel.length);
    }).catch(function (e) {
      body.textContent = "";
      body.appendChild(emptyState("cloud-off", e && e.message ? e.message : "連不上主機"));
    });
  }

  function byDate(a, b) {
    return String(a.date || "9").localeCompare(String(b.date || "9")) || String(a.time || "").localeCompare(String(b.time || ""));
  }

  function drawAgendaList(body, items, today, only, filtered) {
    var open = items.filter(function (it) { return (it.status || "open") === "open" && (!only || only.indexOf(it.id) >= 0); }).sort(byDate);
    var weekEnd = addDays(today, 6);
    var groups = [
      ["alarm-clock", "過期", "late", open.filter(function (it) { return it.late; })],
      ["clock", "已過", "passed", open.filter(function (it) { return it.passed; })],  // 提醒、會議過了還開著：灰、不算過期（#105 裁定 4）
      ["sun", "今天", "", open.filter(function (it) { return it.date === today; })],
      ["calendar-days", "這週", "", open.filter(function (it) { return it.date > today && it.date <= weekEnd; })],
      ["calendar", "之後", "", open.filter(function (it) { return it.date > weekEnd; })],
      ["circle-help", "沒日期", "", open.filter(function (it) { return !it.date; })]
    ];
    var queued = queuedActs();
    var ctx = { today: today };
    body.appendChild(h("div", { cls: "box add-box" }, [addRow(ctx)]));
    var any = false;
    groups.forEach(function (g) {
      if (!g[3].length) return;
      any = true;
      body.appendChild(h("section", { cls: "section" }, [sectionHead(g[0], g[1], g[3].length, null, g[2]),
        h("div", { cls: "box" }, [h("div", { cls: "todo-list" }, g[3].map(function (it) { return todoRow(it, ctx, queued); }))])]));
    });
    var done = only ? [] : items.filter(function (it) { return (it.status || "open") !== "open"; }).sort(byDate).reverse();  // 只看沒人負責的：不列做完的
    if (!any) body.appendChild(filtered && !done.length ? tagEmpty() : emptyState("circle-check", "沒有要做的事", true));
    if (done.length) {
      body.appendChild(h("details", { cls: "section fold" }, [h("summary", {}, [icon("circle-check"), h("span", { text: "做完的、取消的" }),
        h("span", { cls: "count", text: String(done.length) }), icon("chevron-down")]), h("div", { cls: "box" }, done.map(doneRow))]));
    }
  }

  function doneRow(it) {
    var cancelled = it.status === "cancelled";
    return withDot(h("div", { cls: "todo done-row" }, [h("span", { cls: "done-mark" + (cancelled ? " x" : "") }, [icon(cancelled ? "x" : "check")]),
      line1("span", it.text || "", "todo-text"), bitsEl(it)].concat([it.date ? h("span", { cls: "when", text: shortDay(it.date) }) : null,
      iconButton("undo-2", "打開回來", function () { act({ action: "reopen", id: it.id }); })])), it);
  }

  /** 錨點加 n 期（照 kb agenda._shift：月底與 2/29 夾到當月最後一天）。 */
  function shiftRepeat(anchor, every, n) {
    if (every === "week") return addDays(anchor, 7 * n);
    var t = +anchor.slice(5, 7) - 1 + n * (every === "year" ? 12 : 1);
    var y = +anchor.slice(0, 4) + Math.floor(t / 12);
    var m = t % 12 + 1;
    return y + "-" + pad(m) + "-" + pad(Math.min(+anchor.slice(8, 10), new Date(Date.UTC(y, m, 0)).getUTCDate()));
  }

  /** 一件在 [from, to] 裡要畫的日子：記的那次（it.date），重複的再加之後每一期（跟清單算下一期同一個規則，#106 第 1 條）。 */
  function repeatDates(it, from, to) {
    if (!it.date) return [];
    var out = it.date >= from && it.date <= to ? [it.date] : [];
    var rep = it.repeat || {};
    if (!/^(week|month|year)$/.test(rep.every || "") || !/^\d{4}-\d\d-\d\d$/.test(rep.from || "")) return out;
    for (var n = 0; n < 6000; n++) {
      var d = shiftRepeat(rep.from, rep.every, n);
      if (d > to) break;
      if (d > it.date && d >= from) out.push(d);
    }
    return out;
  }

  /** 這個月每天要畫的：{日子: [件]}；之後的期數是 ghost（不算過期、動作不從這裡按）。 */
  function monthEntries(open, ym) {
    var out = {};
    open.forEach(function (it) {
      repeatDates(it, ym + "-01", ym + "-31").forEach(function (d) {
        (out[d] = out[d] || []).push(d === it.date ? it : Object.assign({}, it, { date: d, late: false, passed: false, ghost: true }));
      });
    });
    Object.keys(out).forEach(function (d) { out[d].sort(function (a, b) { return (b.late ? 1 : 0) - (a.late ? 1 : 0) || byDate(a, b); }); });  // 過期排前，寬螢幕前 2 件看得到
    return out;
  }

  /** 月曆的點：庫色；過期不用紅色填滿，改外框（#106 第 5 條，免得跟紅色的庫撞色）。 */
  function calDot(it) {
    var x = it.v ? vaultOf(it.v) : null;
    return { color: (x && x.color) || PALETTE[0], late: !!it.late };
  }

  function calMark(it) {
    var c = calDot(it);
    var dot = h("i", { cls: c.late ? "late" : "" });
    dot.style.backgroundColor = c.color;
    if (c.late) dot.style.color = c.color;
    return dot;
  }

  /** 之後的期數：只列字與重複，點了開那件（動作在記的那次上按）。 */
  function ghostRow(it) {
    return withDot(h("div", { cls: "todo ghost-row" }, [h("span", { cls: "done-mark" }, [icon("repeat")]),
      line1("button", it.text || "", "linkish todo-text", { attrs: { type: "button" }, on: { click: function () { openItem(it); } } }),
      chip("repeat", repeatText(it.repeat), "bit", "重複")]), it);
  }

  function drawMonth(body, items, today, filtered) {
    var open = items.filter(function (it) { return (it.status || "open") === "open" && it.date; });
    var ym = state.agendaMonth || today.slice(0, 7);
    var y = +ym.slice(0, 4);
    var m = +ym.slice(5, 7);
    var days = new Date(Date.UTC(y, m, 0)).getUTCDate();
    var lead = new Date(Date.UTC(y, m - 1, 1)).getUTCDay();
    var pick = state.agendaDay && state.agendaDay.slice(0, 7) === ym ? state.agendaDay : today.slice(0, 7) === ym ? today : null;
    var go = function (n) {
      var d = new Date(Date.UTC(y, m - 1 + n, 1));
      state.agendaMonth = d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1);
      state.agendaDay = null;
      renderAgenda(true, agendaHave());
    };
    var nav = h("div", { cls: "cal-nav" }, [iconButton("chevron-left", "上個月", function () { go(-1); }),
      h("h2", { text: y + " 年 " + m + " 月" }), iconButton("chevron-right", "下個月", function () { go(1); }), h("span", { cls: "spacer" }),
      button("今天", function () {
        state.agendaMonth = null;
        state.agendaDay = null;
        renderAgenda(true, agendaHave());
      }, "btn")]);
    var byDay = monthEntries(open, ym);
    var grid = h("div", { cls: "cal-grid", attrs: { role: "grid" } }, Array.from(WEEKDAY).map(function (w) { return h("span", { cls: "cal-wd", text: w }); }));
    for (var i = 0; i < lead; i++) grid.appendChild(h("span", { cls: "cal-pad" }));
    for (var d = 1; d <= days; d++) {
      (function (day) {
        var list = byDay[day] || [];
        var late = list.some(function (it) { return it.late; });
        var marks = list.length > 3 ? [h("span", { cls: "cal-more", text: String(list.length) })] : list.map(calMark);
        // 寬螢幕寫標題（最多 2 件，其餘 +N）；窄螢幕 CSS 只留點（#106 第 2 條）
        var titles = list.slice(0, 2).map(function (it) {
          var t = h("span", { cls: "cal-title" + (it.late ? " late" : ""), text: (it.late ? "! " : "") + (it.text || "") });
          t.style.borderLeftColor = calDot(it).color;
          return t;
        });
        if (list.length > 2) titles.push(h("span", { cls: "cal-title more" + (list.slice(2).some(function (it) { return it.late; }) ? " late" : ""), text: "+" + (list.length - 2) }));
        grid.appendChild(h("button", {
          cls: "cal-day" + (day === today ? " today" : "") + (day === pick ? " on" : "") + (list.length ? " has" : "") + (late ? " late" : ""),
          attrs: { type: "button", "aria-pressed": day === pick ? "true" : "false", "aria-label": shortDay(day) + " " + list.length + " 件" },
          on: { click: function () {
            state.agendaMonth = ym;
            state.agendaDay = day;
            renderAgenda(true, agendaHave());
          } }
        }, [h("span", { cls: "cal-num", text: String(+day.slice(8)) }), h("span", { cls: "cal-marks" }, marks), h("span", { cls: "cal-titles" }, titles)]));
      })(ym + "-" + pad(d));
    }
    body.appendChild(h("div", { cls: "cal box" }, [nav, grid]));
    if (filtered && !open.length) {  // 篩到沒有排日期的開著的事：月曆照畫（翻月還在），下面說一句、給清掉鈕
      body.appendChild(tagEmpty());
      return;
    }
    if (!pick) return;
    var dayItems = byDay[pick] || [];
    var ctx = { today: today };
    var queued = queuedActs();
    body.appendChild(h("section", { cls: "section" }, [sectionHead(pick === today ? "sun" : "calendar", dayText(pick), dayItems.length),
      dayItems.length ? h("div", { cls: "box" }, [h("div", { cls: "todo-list" }, dayItems.map(function (it) { return it.ghost ? ghostRow(it) : todoRow(it, ctx, queued); }))])
        : emptyState("calendar-days", "這天沒排事", true)]));
  }

  // ---------- 日程看板（#95、D-576、#96 D-577）：照負責人分欄、「換人」鈕與拖曳換人、「沒人負責 N 件」 ----------

  var BOARD_CAP = 8;

  /** 「沒人負責 N 件」一行（多人庫才有；N 是 kb agenda list --unassigned 的件數，跟 AI 同一個算法）。 */
  function unassignedBar(data, onClick, on, n) {  // n：照標籤篩過的件數；沒給就是全部（#109 修正輪發現 #2）
    if (!arr(data.members).length) return null;
    if (!arr(data.unassigned).length) return h("div", { cls: "unassigned-bar ok" }, [icon("circle-check"), h("span", { text: "全部都有負責人" })]);
    return h("button", { cls: "unassigned-bar" + (on ? " on" : ""), attrs: { type: "button", "aria-pressed": on ? "true" : "false",
      title: on ? "再按一次看全部" : "只看沒人負責的" }, on: { click: onClick } },
    [icon("user"), h("span", { text: "沒人負責 " + (n == null ? arr(data.unassigned).length : n) + " 件" }), on ? icon("x") : null]);
  }

  /** 負責人換人的說法：空的寫「沒有負責人」。 */
  function ownersText(list) {
    return list.length ? list.join("、") : "沒有負責人";
  }

  /** 拖到某欄後的負責人：拿掉原本那欄的人（from 是名字陣列；沒人負責那欄是 []），再加上 to（沒人負責是 null）。 */
  function movedOwners(old, from, to) {
    if (to && from.indexOf(to) >= 0) return old.slice();  // 放回原本那欄：不變
    var out = old.filter(function (n) { return from.indexOf(n) < 0; });
    if (to && out.indexOf(to) < 0) out.push(to);
    return out;
  }

  /** 看板的卡片拖曳：拖起時記下那件與原本那欄的人。 */
  function boardDrop(el, to) {
    el.addEventListener("dragover", function (ev) {
      if (!state.boardDrag) return;
      ev.preventDefault();
      el.classList.add("drop-on");
    });
    el.addEventListener("dragleave", function () { el.classList.remove("drop-on"); });
    el.addEventListener("drop", function (ev) {
      ev.preventDefault();
      el.classList.remove("drop-on");
      var d = state.boardDrag;
      state.boardDrag = null;
      if (!d) return;
      var old = arr(d.it.owner);
      var members = arr(state.agendaFull && state.agendaFull.members);
      if (!members.length) return toast(MEMBERS_LOADING, null, true);  // 名單還沒到：不送，免得把現任負責人當外人清掉（#96 裁定 3）
      var next = movedOwners(old, d.from, to).filter(function (n) { return members.indexOf(n) >= 0; });  // set 只收成員：不在名單的拿掉
      if (next.join("\n") === old.join("\n")) return;
      confirmBox("改負責人：" + (d.it.text || ""), changeText(old, next, members), function () { sendOwner(d.it, old, next); });
    });
  }

  var MEMBERS_LOADING = "成員名單還在讀，稍等一下";

  /** 換負責人的一句：原本 → 之後；拿掉的是成員、之後還有成員負責，多說一句（D-577 第 5 點、#96 裁定 5）。 */
  function changeText(old, next, members) {
    var mem = function (n) { return members.indexOf(n) >= 0; };
    var gone = old.filter(function (n) { return mem(n) && next.indexOf(n) < 0; });
    var stay = next.filter(function (n) { return mem(n) && old.indexOf(n) >= 0; });
    var left = gone.length && stay.length ? stay.join("、") + "仍是負責人，這件會留在他那欄" : "";
    return "原本：" + ownersText(old) + " → 之後：" + ownersText(next) + (left ? "。" + left : "");
  }

  /** 送 set（帶 expect）；成功或 409（別人剛改過）都重抓重畫。 */
  function sendOwner(it, old, next) {
    return detailSend({ action: "set", id: it.id, owner: next, expect: { owner: old } }).then(function (r) {
      if (r.ok || r.status === 409) {  // 不清 agendaFull：重抓完成前沿用舊的，成員名單一直在（#96 裁定 3）
        var p = redrawSpecial();  // 看板馬上重抓重畫，不等首頁（#105 第 3 條）
        return Promise.all([p, loadHome()]);
      }
    });
  }

  /** 「換人」對話框（D-577 第 1 點）：成員勾選、不在名單的灰著、即時「原本 → 之後」；按好送 set，沒改不送。 */
  function ownerPicker(it) {
    var old = arr(it.owner);
    var members = arr(state.agendaFull && state.agendaFull.members);
    if (!members.length) return toast(MEMBERS_LOADING, null, true);
    var dlg = h("dialog", { cls: "confirm-box owner-picker" });
    var close = function () {
      dlg.close();
      dlg.remove();
    };
    var boxes = members.map(function (m) {
      var cb = h("input", { attrs: { type: "checkbox", value: m } });
      cb.checked = old.indexOf(m) >= 0;
      return cb;
    });
    var say = h("p", { cls: "owner-change" });
    var next = function () { return boxes.filter(function (cb) { return cb.checked; }).map(function (cb) { return cb.value; }); };
    var update = function () { say.textContent = changeText(old, next(), members); };
    boxes.forEach(function (cb) { cb.addEventListener("change", update); });
    var gone = old.filter(function (n) { return members.indexOf(n) < 0; });
    dlg.appendChild(h("h2", { text: "換負責人：" + (it.text || "") }));
    dlg.appendChild(h("div", { cls: "owner-list" }, boxes.map(function (cb) {
      return h("label", { cls: "owner-opt" }, [cb, avatar(cb.value, "sm"), h("span", { text: cb.value })]);
    }).concat(gone.map(function (n) {
      var cb = h("input", { attrs: { type: "checkbox", disabled: "disabled" } });
      cb.checked = true;
      return h("label", { cls: "owner-opt gone" }, [cb, h("span", { text: n }), h("span", { cls: "owner-note", text: "不在成員名單，存的時候會拿掉" })]);
    }))));
    dlg.appendChild(say);
    update();
    dlg.appendChild(h("div", { cls: "confirm-actions" }, [button("取消", close, "btn ghost"), button("好", function () {
      var got = next();
      close();
      if (got.slice().sort().join("\n") !== old.slice().sort().join("\n")) sendOwner(it, old, got);  // 順序不算改
    }, "btn primary")]));
    dlg.addEventListener("cancel", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  /** 確認框：標題、一句、好／取消；按好才做。 */
  function confirmBox(title, text, onOk) {
    var dlg = h("dialog", { cls: "confirm-box" });
    var close = function () {
      dlg.close();
      dlg.remove();
    };
    dlg.appendChild(h("h2", { text: title }));
    dlg.appendChild(h("p", { text: text }));
    dlg.appendChild(h("div", { cls: "confirm-actions" }, [button("取消", close, "btn ghost"), button("好", function () {
      close();
      onOk();
    }, "btn primary")]));
    dlg.addEventListener("cancel", function () { dlg.remove(); });
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  function boardCard(it, from, today) {
    var card = h("div", { cls: "board-card" + ((it.status || "open") !== "open" ? " done" : ""), attrs: { draggable: "true", "data-agenda-id": it.id } });
    card.addEventListener("dragstart", function (ev) {
      state.boardDrag = { it: it, from: from };
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", it.id);
    });
    card.addEventListener("dragend", function () { state.boardDrag = null; });
    var open = function () { boardPanel(it, card); };  // 詳細改成覆蓋層，不擠在窄欄裡（#105 第 6 條）
    var swap = h("button", { cls: "board-swap", attrs: { type: "button", "aria-label": "換負責人", title: "換負責人" },
      on: { click: function () { ownerPicker(it); } } }, [icon("users"), h("span", { text: "換人" })]);
    card.appendChild(line1("button", it.text || "", "linkish board-text", { attrs: { type: "button" }, on: { click: open } }));
    card.appendChild(h("div", { cls: "board-meta" }, [arr(it.owner).length > 1 ? h("span", { cls: "tag board-shared", text: "共同" }) : null,
      it.date ? h("span", { cls: "when " + (it.late ? "late" : it.passed ? "passed" : it.date === today ? "today" : ""),
        text: shortDay(it.date) + clockText(it) }) : null, bitsEl(it), swap]));  // 「換人」在這行最右邊，不擠標題（#96 裁定 6）
    return withDot(card, it);
  }

  /** 看板卡片的「詳細」：覆蓋層（手機全螢幕、電腦右側固定寬），一次一個；再點同一張關掉，Esc、× 也關。 */
  function boardPanel(it, card) {
    var was = state.boardPanel;
    if (was) was.close();
    if (was && was.id === it.id) return;
    var panel = h("aside", { cls: "board-detail", attrs: { role: "dialog", "aria-label": "詳細：" + (it.text || "") } });
    var onKey = function (ev) { if (ev.key === "Escape") close(); };
    var close = function () {
      panel.remove();
      document.removeEventListener("keydown", onKey);
      if (state.boardPanel && state.boardPanel.panel === panel) state.boardPanel = null;
    };
    panel.appendChild(h("div", { cls: "board-detail-head" }, [line1("h2", it.text || ""), h("span", { cls: "spacer" }),
      iconButton("x", "關掉詳細", close, "icon-btn")]));
    panel.appendChild(detailForm(it, close, function (fresh) { if (card.isConnected) patchRow(card, fresh); }));
    document.addEventListener("keydown", onKey);
    document.body.appendChild(panel);
    state.boardPanel = { id: it.id, panel: panel, close: close };
  }

  /** 看板頂端：含已完成、標籤與實體篩選（多選，都要有）。 */
  function boardFilters(items) {
    var f = state.boardFilter || (state.boardFilter = { done: false, ents: [] });
    var uniq = function (key) {
      var seen = [];
      items.forEach(function (it) { arr(it[key]).forEach(function (x) { if (seen.indexOf(x) < 0) seen.push(x); }); });
      return seen.sort();
    };
    var toggle = function (list, v) {
      var i = list.indexOf(v);
      if (i >= 0) list.splice(i, 1);
      else list.push(v);
      renderAgenda(true);
    };
    var pick = function (list, v, kid) {
      var on = list.indexOf(v) >= 0;
      return h("button", { cls: "board-pick" + (on ? " on" : ""), attrs: { type: "button", "aria-pressed": on ? "true" : "false" },
        on: { click: function () { toggle(list, v); } } }, kid);
    };
    var done = h("input", { attrs: { type: "checkbox" } });
    done.checked = f.done;
    done.addEventListener("change", function () {
      f.done = done.checked;
      renderAgenda(true);
    });
    var tags = agendaTags(items);
    var ents = uniq("entities");
    var types = state.entityTypes || {};
    return h("div", { cls: "board-filters" }, [h("label", { cls: "board-done" }, [done, h("span", { text: "含已完成" })]),
      tags.length ? h("span", { cls: "board-group" }, [icon("tag")].concat(tagPicks(tags))) : null,  // 標籤的選擇三個檢視共用（#109）
      ents.length ? h("span", { cls: "board-group" }, [icon("folder")].concat(ents.map(function (n) {  // 實體不是人：不放頭像，放型別小字（D-577 第 3 點）
        var type = types[n];
        var b = pick(f.ents, n, [type ? h("span", { cls: "board-type", text: type }) : null, h("span", { text: n })]);
        b.setAttribute("data-ent", n);
        return b;
      }))) : null]);
  }

  /** 看板畫完才拿實體型別補上小字（#96 疑義 7）：/api/agenda 不等它；拿不到就只有名字。 */
  function fillTypes(body) {
    return api("/api/entity-types").then(function (r) {
      var types = r.status === 200 && r.data && typeof r.data === "object" ? r.data : {};
      state.entityTypes = types;
      Array.prototype.forEach.call(body.querySelectorAll(".board-pick[data-ent]"), function (b) {
        var t = types[b.getAttribute("data-ent")];
        var had = b.querySelector(".board-type");
        if (had) had.remove();
        if (t) b.insertBefore(h("span", { cls: "board-type", text: t }), b.firstChild);
      });
    }).catch(function () {});
  }

  function drawBoard(body, items, data, today, only) {
    var members = arr(data.members);
    var f = state.boardFilter || (state.boardFilter = { done: false, ents: [] });
    var sel = state.agendaTags || [];
    var expand = state.boardExpand || (state.boardExpand = {});
    body.appendChild(boardFilters(items));
    var openAll = items.filter(function (it) { return (it.status || "open") === "open"; });
    var shown = items.filter(function (it) {
      var st = it.status || "open";
      return (st === "open" || f.done && st === "done") && sel.every(function (t) { return arr(it.tags).indexOf(t) >= 0; })
        && f.ents.every(function (n) { return arr(it.entities).indexOf(n) >= 0; });
    });
    var order = function (a, b) {
      return ((a.status || "open") === "open" ? 0 : 1) - ((b.status || "open") === "open" ? 0 : 1) || byDate(a, b);
    };
    var others = function (it) { return arr(it.owner).filter(function (n) { return members.indexOf(n) < 0; }); };
    var cols = [{ key: "", name: "沒人負責", list: shown.filter(function (it) { return !arr(it.owner).length; }), from: function () { return []; }, to: null }];
    var idle = members.filter(function (m) { return !openAll.some(function (it) { return arr(it.owner).indexOf(m) >= 0; }); });
    if (!only) members.forEach(function (m) {
      var list = shown.filter(function (it) { return arr(it.owner).indexOf(m) >= 0; });
      if (idle.indexOf(m) >= 0 && !list.length) return;  // 沒有任何件的人放下方一排（D-576 第 7 點）；含已完成時有做完的照樣一欄
      cols.push({ key: m, name: m, list: list, from: function () { return [m]; }, to: m });
    });
    var rest = shown.filter(function (it) { return others(it).length; });
    if (rest.length && !only) cols.push({ key: "\u0000其他", name: "其他", list: rest, from: others, to: null, noDrop: true });
    var wrap = h("div", { cls: "board" });
    cols.forEach(function (c) {
      var list = c.list.slice().sort(order);
      var all = !!expand[c.key];
      var col = h("section", { cls: "board-col", attrs: c.key ? {} : { id: "board-unassigned" } }, [
        h("div", { cls: "board-head" }, [c.key && c.name !== "其他" ? avatar(c.name) : h("span", { cls: "avatar none" }, [icon("user")]),
          h("span", { cls: "board-name", text: c.name }), h("span", { cls: "count", text: String(list.length) })])]);
      var cards = h("div", { cls: "board-cards" }, (all ? list : list.slice(0, BOARD_CAP)).map(function (it) { return boardCard(it, c.from(it), today); }));
      col.appendChild(cards);
      if (list.length > BOARD_CAP) {
        col.appendChild(button(all ? "收起" : "看全部 " + list.length + " 件", function () {
          expand[c.key] = !all;
          renderAgenda(true);
        }, "btn ghost board-more"));
      }
      if (!c.noDrop) boardDrop(col, c.to);
      wrap.appendChild(col);
    });
    body.appendChild(wrap);
    if (idle.length) {
      body.appendChild(h("section", { cls: "section board-idle" }, [sectionHead("user", "手上沒事的人", idle.length, [h("span", { cls: "board-hint", text: "把卡拖到名字上＝交給他" })]),
        h("div", { cls: "board-idle-row" }, idle.map(function (m) {
          var el = h("div", { cls: "board-idle-person", attrs: { title: "把卡拖到名字上＝交給 " + m } }, [avatar(m), h("span", { text: m })]);
          boardDrop(el, m);
          return el;
        }))]));
    }
  }

  // ----- 待處理：跟首頁「要你確認的」同一種卡 -----

  var pendingSeq = 0, pendingHomes = null;  // 待處理頁這一輪的序號、上一份 home（#112 裁定 5 (a)）

  function renderPending(quiet) {
    var body = h("div", { cls: "view-body" }, [skeleton(["block", "block", "block"])]);
    if (!quiet || !$("main").querySelector(".pending-view")) main([h("div", { cls: "pending-view" }, [viewHead("inbox", "待處理", "amber"), body])]);
    else body = $("main").querySelector(".pending-view .view-body");
    if (state.offline) return offlineEmpty(body, "待處理");
    if (nothingChecked()) {
      body.textContent = "";
      body.appendChild(emptyState("square", "沒勾任何知識庫：在左邊勾要看的"));
      return Promise.resolve();
    }
    // 勾著的庫各抓待處理與首頁（要問你的、能按知道了的在首頁那份），合在一起；每件帶 v（題二）。
    // 待處理先回先畫，首頁那份（會排在別的首頁後面）回來再補畫要問你的與「知道了」（#112 裁定 5 (a)）
    // 每一輪一個序號：舊一輪的 home 晚回不能蓋掉新一輪；quiet 重畫第一段沿用上一份 home，不讓要問你的、知道了閃掉
    var seq = pendingSeq = pendingSeq + 1;
    var lastHomes = quiet ? pendingHomes : null;
    var homeP = fetchEach("/api/home");
    var here = function (p) { return seq === pendingSeq && state.view === "page" && state.page === PENDING_PAGE && p.key === mergeKey(); };
    return fetchEach("/api/pending").then(function (p) {
      if (!here(p)) return;
      if (!p.ok.length) throw new Error(p.busy.length ? "主機正忙，稍後重新整理" : p.bad.length ? p.bad.join("、") + " 讀不到" : "待處理讀不到");
      if (!lastHomes) drawPending(body, p, null);
      return homeP.then(function (homes) {
        if (!here(p) || !body.isConnected) return;
        pendingHomes = homes;
        drawPending(body, p, homes);
      });
    }).catch(function (e) {
      if (seq !== pendingSeq) return;
      body.textContent = "";
      body.appendChild(emptyState("cloud-off", e && e.message ? e.message : "連不上主機"));
    });
  }

  /** 畫待處理頁；homes 是 null＝首頁那份還沒回（要問你的先顯示載入中、還不能按知道了）。 */
  function drawPending(body, p, homes) {
      var loading = !homes;
      homes = homes || { ok: [], bad: [], busy: [] };
      var items = [];
      p.ok.forEach(function (r) {
        arr(r.data.items).forEach(function (it) { items.push(Object.assign({}, it, { v: r.x.v })); });
      });
      var asks = [];
      var canDismiss = {};
      homes.ok.forEach(function (r) {
        if (r.x.v === state.v) state.home = r.data;
        arr(r.data.confirm).forEach(function (c) {
          if (!c || !arr(c.results).some(function (x) { return x && Array.isArray(x.argv); })) return;
          if (c.key) state.itemV["key:" + c.key] = r.x.v;
          asks.push(Object.assign({}, c, { v: r.x.v }));
        });
        arr(r.data.others).forEach(function (o) { if (o && o.dismiss) canDismiss[r.x.v + "\n" + o.id] = true; });
      });
      body.textContent = "";
      var bad = badBar(p.bad.concat(homes.bad.filter(function (n) { return p.bad.indexOf(n) < 0; })),
                       p.busy.concat(homes.busy.filter(function (n) { return p.busy.indexOf(n) < 0; })));
      if (bad) body.appendChild(bad);
      var front = items.filter(function (it) { return !it.set_aside; });
      var aside = items.filter(function (it) { return it.set_aside; });
      body.appendChild(h("div", { cls: "stats three" }, [
        miniStat("s-ask", "circle-help", loading ? "…" : asks.length, "要問你的"), miniStat("s-late", "inbox", front.length, "要處理的"),
        miniStat("s-zero", "clock", aside.length, "先放著的")]));
      if (loading) body.appendChild(h("section", { cls: "section" }, [sectionHead("sparkles", "整理時要問你的", "…"), skeleton(["block"])]));
      else if (asks.length) body.appendChild(h("section", { cls: "section" }, [sectionHead("sparkles", "整理時要問你的", asks.length)].concat(asks.map(askCard))));
      PENDING_ORDER.forEach(function (kind) {
        var list = front.filter(function (it) { return it.kind === kind; });
        if (!list.length) return;
        var k = PENDING_KINDS[kind];
        body.appendChild(h("section", { cls: "section" }, [sectionHead(k[0], k[1], list.length)].concat(list.map(function (it) {
          return pendingCard(it, canDismiss[it.v + "\n" + it.id]);
        }))));
      });
      var rest = front.filter(function (it) { return !PENDING_KINDS[it.kind]; });
      if (rest.length) body.appendChild(h("section", { cls: "section" }, [sectionHead("info", "其他", rest.length)].concat(rest.map(function (it) {
        return pendingCard(it, canDismiss[it.v + "\n" + it.id]);
      }))));
      if (!loading && !asks.length && !front.length) body.appendChild(emptyState("circle-check", "沒有要你決定的事", true));
      if (aside.length) {
        body.appendChild(h("details", { cls: "section fold" }, [h("summary", {}, [icon("clock"), h("span", { text: "先放著的" }),
          h("span", { cls: "count", text: String(aside.length) }), icon("chevron-down")])].concat(aside.map(function (it) { return pendingCard(it, false); }))));
      }
  }

  /** 不能點的數字小卡（待處理頁頂端）。 */
  function miniStat(cls, iconName, n, label) {
    return h("div", { cls: "stat static " + cls + (n ? "" : " zero") }, [h("span", { cls: "stat-icon" }, [icon(iconName)]),
      h("span", { cls: "stat-num", text: String(n) }), h("span", { cls: "stat-label", text: label })]);
  }

  /** 待處理一件：「」裡的名字當大字、種類小標籤、一句；能按的走現有的路（知道了＝dismiss），其他的「問 AI」帶好那句。 */
  function pendingCard(it, canDismiss) {
    var k = PENDING_KINDS[it.kind] || ["info", "其他", "gray"];
    var text = String(it.text || "") + (it.kind === "unreadable" && it.reason ? "：" + it.reason : "");
    // 名字當大字只用在講一份檔或一件事的（原檔不見、讀不到、要確認結案）；健檢、手改這類整句才看得懂
    var m = /^(missing_file|unreadable|close)$/.test(it.kind || "") ? /「([^」]{1,40})」(?:（[^）]{1,20}）)?/.exec(text) : null;
    var rest = m ? text.slice(m.index + m[0].length).replace(/^[：:，、\s]+/, "") : "";
    var body = h("div", { cls: "ask-body" });
    var card = h("div", { cls: "ask pend" + (m ? " named" : "") }, [h("span", { cls: "ask-icon kt-" + k[2] }, [icon(k[0])]), body]);
    var when = it.created ? chip("calendar", shortDay(String(it.created).slice(0, 10)), "", "記下的日子") : null;
    if (m) {
      body.appendChild(h("div", { cls: "ask-head" }, [h("h3", { cls: "ask-name clamp", text: m[1], attrs: { title: m[1] } }), chip("", k[1], "kt-" + k[2]), when]));
      body.appendChild(line1("p", rest || text, "ask-q"));
    } else {
      body.appendChild(h("div", { cls: "ask-head" }, [chip("", k[1], "kt-" + k[2]), when]));
      body.appendChild(line1("p", text, "ask-q", { on: { click: function (ev) { ev.currentTarget.classList.toggle("clamp"); } } }));
    }
    if (m && rest) {
      body.appendChild(h("details", { cls: "ask-more" }, [h("summary", { attrs: { title: "看原句" } }, [icon("chevron-down"), h("span", { cls: "sr", text: "看原句" })]),
        h("p", { text: text })]));
    }
    var btns = [];
    if (it.kind === "report") btns.push(button("看報告", openReport, "btn primary", "heart-pulse"));
    if (it.kind === "conflict") arr(it.file_ids).slice(0, 2).forEach(function (fid, i) {  // 兩份打開來自己對（#106 第 3 條）
      var title = arr(it.titles)[i];
      var b = button(i ? "看 B" : "看 A", function () { openCardId(fid, it.v); }, "btn", "file-text");
      if (title) b.title = title;
      btns.push(b);
    });
    if (canDismiss) btns.push(button("知道了", function () { act({ action: "dismiss", id: it.id, _v: it.v }); }, "btn", "check"));
    btns.push(button("問 AI", function () { askAi("待處理這件要怎麼處理：" + text); }, "btn" + (btns.length ? "" : " primary-soft"), "sparkles"));
    btns.forEach(function (b) { if (state.offline) b.disabled = true; });
    body.appendChild(h("div", { cls: "answers" }, btns));
    return withDot(card, it);
  }

  // ----- 總目錄：資料夾格子，點進去往下一層 -----

  function renderIndex(dir) {
    var bar = h("nav", { cls: "crumbs index-crumbs", attrs: { "aria-label": "所在的夾" } });
    var parts = dir ? dir.split("/") : [];
    bar.appendChild(h("a", { text: "總目錄", attrs: { href: "#/index" } }));
    parts.forEach(function (p, i) {
      bar.appendChild(icon("chevron-right"));
      bar.appendChild(i === parts.length - 1 ? h("span", { text: p }) : h("a", { text: p, attrs: { href: "#/index/" + enc(parts.slice(0, i + 1).join("/")) } }));
    });
    var out = h("div", { cls: "view-body" }, [skeleton(["block", "block", "line", "line"])]);
    main([viewHead(dir ? "folder" : "book-open", dir ? parts[parts.length - 1] : "總目錄", "green"), parts.length ? bar : null, out]);
    if (state.offline) return offlineEmpty(out, "總目錄");
    return fillIndex(out, dir, function () { return state.view === "page" && state.page === INDEX_PAGE; });
  }

  /** 在 out 裡畫 dir 這一層：先資料夾格子（圖示、名字、幾張卡），再這層的卡。still()：畫面還在才畫。 */
  function fillIndex(out, dir, still) {
    return cardsData().then(function (d) {
      if (!still()) return;
      out.textContent = "";
      var prefix = CARDS_DIR + "/" + (dir ? dir + "/" : "");
      var cards = arr(d.cards).filter(function (c) { return c && typeof c.path === "string" && c.path.indexOf(prefix) === 0 && !c.archived; });
      var folders = {};
      var here = [];
      cards.forEach(function (c) {
        var rest = c.path.slice(prefix.length);
        var cut = rest.indexOf("/");
        if (cut < 0) here.push(c);
        else folders[rest.slice(0, cut)] = (folders[rest.slice(0, cut)] || 0) + 1;
      });
      var names = Object.keys(folders).sort(function (a, b) { return a.localeCompare(b, "zh-Hant"); });
      if (names.length) {
        out.appendChild(h("div", { cls: "folders" }, names.map(function (n) {
          var to = dir ? dir + "/" + n : n;
          return h("a", { cls: "folder", attrs: { href: "#/index/" + enc(to), title: n } }, [h("span", { cls: "folder-icon " + avatarTone(n) }, [icon("folder")]),
            line1("span", n, "folder-name"), h("span", { cls: "folder-count", text: folders[n] + " 張" })]);
        })));
      }
      if (here.length) {
        here.sort(function (a, b) { return String(b.date || "").localeCompare(String(a.date || "")) || String(a.title).localeCompare(String(b.title), "zh-Hant"); });
        out.appendChild(h("p", { cls: "result-head" }, [h("span", { text: "卡" }), h("span", { text: String(here.length) })]));
        here.forEach(function (c) {
          var snip = [c.card_type ? h("span", { cls: "tag", text: c.card_type }) : null, realDate(c.date) ? chip("calendar", shortDay(c.date)) : null]
            .concat(arr(c.entities).slice(0, 4).map(function (n) { return avatar(n, "sm"); }));
          out.appendChild(resultRow(fileIcon(c), c.title || c.path, "", snip, c.path));
        });
      }
      if (!names.length && !here.length) out.appendChild(emptyState("folder", dir ? "這個夾是空的" : "還沒有卡"));
    }).catch(function (e) {
      if (!still()) return;
      out.textContent = "";
      out.appendChild(emptyState("cloud-off", e && e.message ? e.message : "連不上主機"));
    });
  }

  /** 名字固定對到八色裡的一色（頭像與資料夾圖示共用）。 */
  function avatarTone(name) {
    var n = 0;
    Array.from(String(name || "")).forEach(function (ch) { n = (n * 31 + ch.codePointAt(0)) % 9973; });
    return "av" + (n % 8);
  }

  // ----- 卡片頁的頂端 -----

  /** 檔案卡的原檔名：開原檔是 file:// 的取最後一段，不然看檔頭「原檔」底下第一行。 */
  function originalName(front, markdown) {
    var link = String((front && front["開原檔"]) || "");
    if (/^file:/i.test(link)) return dec(link.split(/[\\/]/).pop());
    var m = /^原檔:\s*\n\s*-\s*(\S[^\n]*)$/m.exec(String(markdown || ""));
    return m ? dec(m[1].trim().split("/").pop()) : "";
  }

  /** 檔案卡：大的類型圖示、原檔名、開原檔；原檔是圖片就直接預覽（/api/file）。 */
  function fileHero(head, title, front, markdown, fid) {
    var name = originalName(front, markdown);
    var kind = fileKind({ open: { path: name } });
    var row = h("div", { cls: "hero-row" }, [h("span", { cls: "ftype lg" + (kind[0] ? " " + kind[0] : "") }, [icon(kind[1])]),
      h("div", { cls: "hero-text" }, [title, name ? line1("p", name, "hero-sub") : null])]);
    head.classList.add("hero");
    head.insertBefore(row, head.firstChild);
    var open = openButton(front, true);
    if (open) head.insertBefore(h("div", { cls: "hero-actions" }, [open]), row.nextSibling);
    if (kind[0] === "img" && !state.offline) {
      var img = h("img", { cls: "preview", attrs: { src: withV("/api/file?id=" + enc(fid), state.v), alt: name, loading: "lazy" } });
      img.addEventListener("error", function () { wrap.remove(); });
      var wrap = h("div", { cls: "preview-box" }, [img]);
      head.appendChild(wrap);
    }
  }

  // ----- 健檢報告（D-362）-----

  /** templates/health-report.md 的 ## 段標題，照字比對；範本改了這裡要一起改（tests/test_lib_web.py 守著）。 */
  var REPORT_HEADS = ["一句話", "這個月替你做了什麼", "要你決定的", "先放著超過一個月的", "建議下一步", "數字（給服務人員）"];

  /** 健檢報告拆成：頂端摘要、三格數字、要你決定的每件一張卡（長的收起來）、其他段各一塊、數字段收起來。
   *  沒內容的段報告本來就不寫（report.py），所以只要求有「一句話」、而且每個段標題都認得；對不上就不動 block、回 false（照舊畫 md）。 */
  function healthReport(head, title, block) {
    var heads = Array.prototype.filter.call(block.children, function (el) { return el.tagName === "H2"; })
      .map(function (el) { return el.textContent.trim(); });
    if (heads.indexOf(REPORT_HEADS[0]) < 0 || !heads.every(function (t) { return REPORT_HEADS.indexOf(t) >= 0; })) return false;
    var parts = {};
    var intro = [];
    var cur = null;
    Array.prototype.slice.call(block.children).forEach(function (el) {
      if (el.tagName === "H2") {
        cur = el.textContent.trim();
        parts[cur] = parts[cur] || [];
        el.remove();
        return;
      }
      (cur === null ? intro : parts[cur]).push(el);
    });
    function lis(name) {
      var out = [];
      (parts[name] || []).forEach(function (el) { out = out.concat(Array.prototype.slice.call(el.querySelectorAll("li"))); });
      return out;
    }
    function textOf(name) {
      return (parts[name] || []).map(function (el) { return el.textContent; }).join("\n");
    }
    var decide = lis("要你決定的");
    var m = /已放進待處理（(\d+) 件/.exec(textOf("要你決定的"));
    var nDecide = m ? Number(m[1]) : decide.length;
    var nDone = lis("這個月替你做了什麼").length;
    var nAside = lis("先放著超過一個月的").length;

    head.classList.add("hero");
    head.insertBefore(h("div", { cls: "hero-row" }, [h("span", { cls: "view-icon green" }, [icon("heart-pulse")]), title]), head.firstChild);
    block.textContent = "";
    block.classList.add("report");
    var sum = textOf("一句話").trim();
    if (sum) block.appendChild(h("div", { cls: "report-sum" }, [icon("sparkles"), h("p", { text: sum })]));
    block.appendChild(h("div", { cls: "stats three" }, [miniStat("s-ask", "circle-help", nDecide, "要你決定"),
      miniStat("s-done", "circle-check", nDone, "替你做了"), miniStat("s-zero", "clock", nAside, "先放著")]));

    var cards = decide.map(function (li) {
      var q = h("p", { cls: "ask-q clamp", attrs: { title: li.textContent.trim() } });
      Array.prototype.slice.call(li.childNodes).forEach(function (n) { if (!(n.tagName === "UL" || n.tagName === "OL")) q.appendChild(n); });
      q.addEventListener("click", function (ev) { if (ev.target.tagName !== "A") q.classList.toggle("clamp"); });
      return h("div", { cls: "ask pend rep-ask" }, [h("span", { cls: "ask-icon kt-amber" }, [icon("circle-help")]), h("div", { cls: "ask-body" }, [q])]);
    });
    block.appendChild(h("section", { cls: "section" }, [sectionHead("circle-help", "要你決定的", nDecide,
      [h("a", { cls: "btn", text: "看待處理", attrs: { href: pageHash(PENDING_PAGE) } })])]
      .concat(cards.length ? cards : [h("div", { cls: "md-sec" }, parts["要你決定的"] || [])])));
    [["這個月替你做了什麼", "circle-check"], ["先放著超過一個月的", "clock"], ["建議下一步", "sparkles"]].forEach(function (x) {
      var els = parts[x[0]] || [];
      if (!els.length) return;
      block.appendChild(h("section", { cls: "section" }, [sectionHead(x[1], x[0], lis(x[0]).length), h("div", { cls: "md-sec" }, els)]));
    });
    block.appendChild(h("details", { cls: "fold" }, [h("summary", {}, [icon("list"), h("span", { text: "數字（給服務人員）" }), icon("chevron-down")]),
      h("div", { cls: "md-sec" }, (parts["數字（給服務人員）"] || []).concat(intro))]));
    return true;
  }

  /** 綜合卡：每個 ## 段落收成一塊。 */
  function sectionize(block) {
    var cur = null;
    Array.prototype.slice.call(block.children).forEach(function (el) {
      if (el.tagName === "H2") {
        cur = h("section", { cls: "md-sec" });
        block.insertBefore(cur, el);
      }
      if (cur) cur.appendChild(el);
    });
  }

  /** 綜合卡底下的「接下來」（D-340，kb entity panel）。 */
  function panelBlock(panel) {
    var items = panel && arr(panel.agenda);
    if (!items || !items.length) return null;
    return h("div", { cls: "panel" }, [h("h2", {}, [icon("calendar-clock"), h("span", { text: "接下來" })]), h("ul", {}, items.map(function (a) {
      return h("li", { cls: a.late ? "late" : "" }, [h("span", { cls: "day", text: shortDay(a.date) }), line1("span", a.text || a.line || "")]);
    }))]);
  }

  function mdBlock(data, path) {
    var fid = "";
    var front = window.WillyMd ? window.WillyMd.frontMatter(String(data.markdown || "").replace(/\r\n?/g, "\n")).data : {};
    if (/^f-[0-9a-z]+$/i.test(front["編號"] || "")) fid = front["編號"];
    var el = h("div", { cls: "md" });
    if (window.WillyMd) {
      el.innerHTML = window.WillyMd.render(data.markdown, { dir: dirOf(path), fileId: fid }).html;
    } else {
      el.appendChild(h("pre", { text: data.markdown || "" }));
    }
    el.front = front;
    el.fileId = fid;
    el.addEventListener("click", onMdClick);
    return el;
  }

  /** 檔案卡的「開原檔」在檔頭（不顯示）：照它做一個按鈕。 */
  function openButton(front, labeled) {
    var link = String((front && front["開原檔"]) || "");
    var prefix = "obsidian://wiki-with-willy-open?id=";
    var id = "";
    if (link.toLowerCase().indexOf(prefix) === 0) id = dec(link.slice(prefix.length).split(/[&#]/)[0]);
    else if (/^file:/i.test(link)) id = front["編號"] || "";
    if (/^f-[0-9a-z]+$/i.test(id)) {
      return labeled ? button("開原檔", function () { openOriginal(id); }, "btn primary", "external-link")
        : iconButton("external-link", "開原檔", function () { openOriginal(id); }, "btn icon-only");
    }
    if (/^https?:\/\//i.test(link)) {
      return h("a", { cls: "btn icon-only", attrs: { href: link, target: "_blank", rel: "noopener noreferrer", "aria-label": "開原檔", title: "開原檔" } },
        [icon("external-link")]);
    }
    return null;
  }

  function onMdClick(ev) {
    var a = ev.target.closest ? ev.target.closest("a") : null;
    if (!a) return;
    if (a.classList.contains("md-open")) {
      ev.preventDefault();
      openOriginal(a.getAttribute("data-id"));
      return;
    }
    if (a.classList.contains("md-page")) {
      ev.preventDefault();
      var primary = dec(String(a.getAttribute("href") || "").replace(/^#\/page\//, ""));
      openPageLink(primary, a.getAttribute("data-alt"));
    }
  }

  /** 卡之間的連結：先照這頁的夾，404 再照知識庫根目錄試一次（D-541 之前的舊頁）。 */
  function openPageLink(primary, alt) {
    api("/api/page?path=" + enc(primary)).then(function (r) {
      if (r.status === 200) {
        goPage(primary, r);
        return null;
      }
      if (!alt) {
        toast("找不到這頁，或這頁不給看", null, true);
        return null;
      }
      return api("/api/page?path=" + enc(alt)).then(function (r2) {
        if (r2.status === 200) {
          goPage(alt, r2);
        } else {
          toast("找不到這頁，或這頁不給看", null, true);
        }
      });
    }).catch(function () { toast("連不上主機", null, true); });
  }

  function goPage(path, r) {
    state.pageCache = { path: path, r: r };
    if (location.hash === pageHash(path)) route();
    else location.hash = pageHash(path);
  }

  /** 開原檔：在主機前打開真正的檔；在別台下載一份副本。 */
  function openOriginal(id) {
    if (state.offline) {
      toast("開原檔" + NEED_HOST);
      return;
    }
    api("/api/open?id=" + enc(id)).then(function (r) {
      var d = r.data || {};
      if (d.download) {
        var a = h("a", { attrs: { href: d.download, target: "_blank", rel: "noopener" } });
        document.body.appendChild(a);
        a.click();
        a.remove();
        toast(COPY_TEXT);
      } else if (d.url && /^https?:\/\//i.test(d.url)) {
        window.open(d.url, "_blank", "noopener,noreferrer");
      } else {
        toast(d.message || d.error || "開不了這份");
      }
    }).catch(function () { toast("連不上主機", null, true); });
  }

  // ---------- 隨手記 ----------

  /** 主機沒開：隨手記讀不到，只能先記一句，主機開了接在最後（不整份覆蓋）。 */
  function renderOfflineNote() {
    var input = h("input", { cls: "input grow", attrs: { type: "text", placeholder: "離線時先記一句", "aria-label": "離線時先記一句" } });
    var list = h("div", { cls: "queued-notes" });
    var left = lsJson(NOTE_DRAFT + state.v);  // 上次沒存成的字：主機開了打開隨手記會放回去
    function draw() {
      list.textContent = "";
      state.queue.filter(function (q) { return q.kind === "note"; }).forEach(function (q) {
        list.appendChild(h("p", { cls: "queued-row" }, [h("span", { text: q.body.append }), h("span", { cls: "queued" }, [icon("clock"), h("span", { text: QUEUED_TEXT })])]));
      });
    }
    var save = function () {
      var v = input.value.trim();
      if (!v) return;
      enqueue("note", { append: v, at: clock(new Date()) }, "隨手記：" + v).then(function (ok) {
        if (ok && input.value.trim() === v) input.value = "";
        draw();
      });
    };
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && !ev.isComposing && ev.keyCode !== 229) save();
    });
    main([h("h1", { cls: "note-title", text: "隨手記" }),
      h("p", { cls: "muted", text: "主機沒開，隨手記要主機開了才看得到。可以先記一句，主機開了會接在最後。" }),
      h("div", { cls: "form-row offline-note" }, [input, button("記下", save, "btn primary")]), list, left ? lostBox(left.text).box : null]);
    draw();
    return null;
  }

  function renderNote() {
    if (state.offline) return renderOfflineNote();
    var area = h("textarea", { cls: "note", attrs: { "aria-label": "隨手記", placeholder: "隨手記點什麼，停手一下就會存" } });
    var info = h("p", { cls: "note-info", attrs: { "aria-live": "polite" } });
    var note = { area: area, info: info, base: null, timer: null, saving: false, again: false, unsaved: false, v: state.v };
    state.note = note;
    area.disabled = true;
    main([h("h1", { cls: "note-title", text: "隨手記" }), area, info]);
    area.addEventListener("input", function () {
      if (note.timer) clearTimeout(note.timer);
      info.textContent = "還沒存";
      putDraft(note);
      note.timer = setTimeout(function () { saveNote(note); }, NOTE_DELAY);
    });
    area.addEventListener("blur", function () { flushNote(); });
    return loadNote(note);
  }

  function loadNote(note) {
    var draft = lsJson(NOTE_DRAFT + note.v);
    return api("/api/note").then(function (r) {
      if (r.status !== 200 || !r.data) throw new Error();
      var plan = window.WillyQueue.draftPlan(draft, { text: r.data.text || "", base: r.data.base });
      note.area.value = plan === "put" ? draft.text : r.data.text || "";
      note.base = r.data.base;
      note.area.disabled = false;
      note.info.textContent = "停止打字 1.5 秒自動存";
      if (plan === "none") return lsSet(NOTE_DRAFT + note.v, "");
      toast("上次沒存成的字放回來了");
      if (plan === "aside") return keepUnsaved(note, draft.text, r.data.text || "");
      note.unsaved = true;
      return saveNote(note);
    }).catch(function () {
      note.info.textContent = "連不上主機，隨手記讀不到";
      if (draft) keepUnsaved(note, draft.text, null);
    });
  }

  /** 還沒存成的字先放這台（關掉分頁也在），存成了才拿掉。 */
  function putDraft(note) {
    lsSet(NOTE_DRAFT + note.v, JSON.stringify({ text: note.area.value, base: note.base }));
  }

  function noteSaved(note, text) {
    if (note.area.value !== text) {  // 存的時候她又打了：計時器會再存，草稿的 base 先跟上
      putDraft(note);
      return;
    }
    note.unsaved = false;
    note.info.textContent = "已存";
    var draft = lsJson(NOTE_DRAFT + note.v);
    if (draft && draft.text === text) lsSet(NOTE_DRAFT + note.v, "");
  }

  function noteFailed(note, why) {
    note.unsaved = true;
    note.info.textContent = why;
  }

  function saveNote(note) {
    if (note.timer) {
      clearTimeout(note.timer);
      note.timer = null;
    }
    if (note.base === null) return Promise.resolve();
    if (note.area.value === note.tooLong) {  // 太長存不了的，字沒變就不再送
      noteFailed(note, NOTE_TOO_LONG);
      return Promise.resolve();
    }
    if (note.saving) {
      note.again = true;
      return Promise.resolve();
    }
    note.saving = true;
    var text = note.area.value;
    return api("/api/note", { method: "POST", body: { text: text, base: note.base }, v: note.v }).then(function (r) {
      if ((r.status === 200 && r.data) || (r.status === 409 && r.data && r.data.text === text)) {
        note.base = r.data.base;
        noteSaved(note, text);
      } else if (r.status === 409 && r.data) {
        note.unsaved = false;
        if (!note.area.isConnected) return;  // 已經離開這頁：字在草稿裡，下次打開放在旁邊
        toast("別的地方剛改過，已重新載入");
        keepUnsaved(note, note.area.value, r.data.text || "");
        note.area.value = r.data.text || "";
        note.base = r.data.base;
        note.again = false;
        note.info.textContent = "已重新載入";
      } else if (r.status === 413) {
        note.tooLong = text;
        noteFailed(note, NOTE_TOO_LONG);
      } else {
        noteFailed(note, "還沒存成，等一下會再試；字先留在這台");
      }
    }).catch(function () {
      noteFailed(note, "連不上主機，還沒存；連上會再存一次，字先留在這台");
    }).then(function () {
      note.saving = false;
      if (note.again) {
        note.again = false;
        return saveNote(note);
      }
      return null;
    });
  }

  /** 409 重新載入前，她剛打、沒存到的字放在下面一格，不讓它不見（要的話自己複製回去）。 */
  function keepUnsaved(note, text, server) {
    if (!text || text === server) return;
    if (!note.lost) {
      var made = lostBox("");
      note.lost = made.area;
      note.area.parentNode.appendChild(made.box);
    }
    note.lost.value = text;
  }

  function lostBox(text) {
    var area = h("textarea", { cls: "note", attrs: { readonly: true, "aria-label": "你剛打的（沒存到）" } });
    area.value = text;
    return { area: area, box: h("details", { attrs: { open: true } }, [h("summary", { text: "你剛打的（沒存到，要的話複製回去）" }), area]) };
  }

  /** 離開隨手記或游標離開時：還沒存的馬上存。 */
  function flushNote() {
    var note = state.note;
    if (note && (note.timer || note.unsaved)) saveNote(note);
    if (note && !$("main").contains(note.area)) state.note = null;
  }

  // ---------- 開始 ----------

  /** chat.js 送話時問：主機沒開嗎、排一句。 */
  window.WillyOffline = {
    isOffline: function () { return state.offline; },
    queueChat: function (text, page) {
      var body = { text: text };
      if (page) body.page = page;
      return enqueue("chat", body, "跟 AI 說：" + text.slice(0, 30));
    },
    wentOffline: function () {
      state.offline = true;
      showConn(false);
      checkStatus();
    }
  };

  function start() {
    var menu = $("menu");
    showVault(lsGet(VAULT_KEY));
    menuItems("menu-item").forEach(function (a) { menu.appendChild(a); });
    Array.prototype.forEach.call(document.querySelectorAll(".tabs a"), function (a) {
      var ic = icon(a.getAttribute("data-icon"));
      if (ic) a.insertBefore(ic, a.firstChild);
    });
    moreTabs();
    mountChat();
    window.addEventListener("hashchange", route);
    window.addEventListener("beforeunload", flushNote);
    try {
      if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(function () {});
    } catch (e) {
      // 不給也沒關係（加到主畫面才是主要的保護）
    }
    reloadQueue();
    state.v = lsGet(MAIN_KEY) || lsGet(VAULT_PICK_KEY);
    menu.parentNode.insertBefore(h("div", { cls: "vault-box side-vaults", attrs: { hidden: true } }, [
      h("p", { cls: "vault-head", text: "知識庫" }), h("div", { cls: "vault-list" })]), menu);
    var top = document.querySelector(".topbar");
    if (top) top.appendChild(h("details", { cls: "vault-box vault-menu", attrs: { hidden: true } }, [
      h("summary", { text: "看哪些庫" }), h("div", { cls: "vault-list" })]));
    var known = cachedVaults();
    if (state.v && known.length) {
      setVaults(known);  // 上次記的庫：先畫，清單在 checkStatus 時更新
      route();
    } else {
      loadVaults().then(route);  // 第一次打開：先知道有哪些庫才抓得到資料
    }
    checkStatus();
    setInterval(checkStatus, STATUS_EVERY);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") checkStatus();
    });
    window.addEventListener("online", function () { checkStatus(); });
    // 對話沒有「AI 回完了」的事件可接：每 60 秒重抓首頁，AI 改了日程首頁跟著變
    setInterval(function () {
      if (state.view === "home" && document.visibilityState !== "hidden") refreshHome();
    }, HOME_EVERY);
  }

  start();
}());
