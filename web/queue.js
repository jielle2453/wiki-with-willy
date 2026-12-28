// willy 網頁的離線排隊（#74 第 4 份，D-358）：主機沒開時，打勾、改日期、新增、隨手記、傳檔、跟 AI 講的話先存在這台的
// IndexedDB（資料庫 willy、表 queue；檔案本身另放表 files，列清單時不用整個讀出來），她打開網頁、主機連得到時照順序
// 一件一件送（iPhone 沒有背景同步，不靠它）。
// 只管存與送的順序；每件怎麼送（打哪個 API）由 app.js 給的 send(item) 決定。每件記著排的時候在哪個庫（stamp、vaultOf，#100）。瀏覽器裡是 window.WillyQueue，node 測試 require 進來。
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.WillyQueue = factory();
  }
}(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var DB = "willy";
  var TABLE = "queue";
  var FILES = "files";
  // 這幾個狀態碼是 Cloudflare 自己回的（通道那頭沒人、連不上這台）：請求沒到主機，留著再送。
  // 524（主機太久沒回）、500 不算：可能已經做了，再送會重複。
  var UNREACHABLE = [502, 503, 504, 521, 522, 523, 530];

  function unreachable(status) {
    return UNREACHABLE.indexOf(status) >= 0;
  }

  /** IndexedDB 的表：all()（照時間排，不含檔案本身）、add(item)（回新的 id；item.data 另存）、file(id)（那件的檔案）、
   *  remove(id)，都回 Promise。 */
  function idbStore(idb) {
    var opened = null;

    function db() {
      if (!opened) {
        opened = new Promise(function (resolve, reject) {
          var req = idb.open(DB, 2);
          req.onupgradeneeded = function () {
            var names = req.result.objectStoreNames;
            if (!names.contains(TABLE)) req.result.createObjectStore(TABLE, { keyPath: "id", autoIncrement: true });
            if (!names.contains(FILES)) req.result.createObjectStore(FILES, { keyPath: "id" });
          };
          req.onsuccess = function () {
            req.result.onclose = function () { opened = null; };  // 瀏覽器自己關掉的：下次再開
            resolve(req.result);
          };
          req.onerror = function () { reject(req.error); };
        });
        opened.catch(function () { opened = null; });
      }
      return opened;
    }

    /** 一個交易做完才 resolve：fn(t) 回一個 request（或 {result}），交易完成時給它的 result。 */
    function run(stores, mode, fn) {
      return db().then(function (d) {
        return new Promise(function (resolve, reject) {
          var t = d.transaction(stores, mode);
          var req = fn(t);
          t.oncomplete = function () { resolve(req ? req.result : undefined); };
          t.onerror = function () { reject(t.error); };
          t.onabort = function () { reject(t.error); };
        });
      });
    }

    return {
      open: db,
      all: function () {
        return run([TABLE], "readonly", function (t) { return t.objectStore(TABLE).getAll(); }).then(sorted);
      },
      add: function (item) {
        return run([TABLE, FILES], "readwrite", function (t) {
          var row = Object.assign({}, item);
          var data = row.data;
          delete row.data;
          var req = t.objectStore(TABLE).add(row);
          if (data !== undefined) {
            req.onsuccess = function () { t.objectStore(FILES).put({ id: req.result, data: data }); };
          }
          return req;
        });
      },
      file: function (id) {
        return run([FILES], "readonly", function (t) { return t.objectStore(FILES).get(id); }).then(function (r) {
          return r ? r.data : undefined;
        });
      },
      remove: function (id) {
        return run([TABLE, FILES], "readwrite", function (t) {
          t.objectStore(FILES).delete(id);
          return t.objectStore(TABLE).delete(id);
        });
      }
    };
  }

  /** 沒有 IndexedDB（或打不開）時的替身：存在記憶體，關掉網頁就沒了。測試也用它。 */
  function memoryStore() {
    var rows = [];
    var files = {};
    var next = 1;
    return {
      all: function () { return Promise.resolve(sorted(rows.slice())); },
      add: function (item) {
        var row = Object.assign({}, item, { id: next++ });
        if (row.data !== undefined) files[row.id] = row.data;
        delete row.data;
        rows.push(row);
        return Promise.resolve(row.id);
      },
      file: function (id) { return Promise.resolve(files[id]); },
      remove: function (id) {
        rows = rows.filter(function (r) { return r.id !== id; });
        delete files[id];
        return Promise.resolve();
      }
    };
  }

  function sorted(items) {
    return (items || []).slice().sort(function (a, b) {
      return (a.t || 0) - (b.t || 0) || (a.id || 0) - (b.id || 0);
    });
  }

  /** 打得開就用 IndexedDB，一開始就打不開才用記憶體（這時 volatile() 是 true，畫面要說關掉就沒了）；
   *  打開之後某一次寫失敗照樣丟錯，不整個改用記憶體（B-901）。 */
  function open(idb) {
    var source = idb !== undefined ? idb : (typeof indexedDB !== "undefined" ? indexedDB : null);
    var memory = source ? null : memoryStore();
    var store = source ? idbStore(source) : null;
    var picked = null;
    function pick() {
      if (memory) return Promise.resolve(memory);
      if (!picked) picked = store.open().then(function () { return store; }, function () { return (memory = memoryStore()); });
      return picked;
    }
    function via(name) {
      return function (arg) { return pick().then(function (s) { return s[name](arg); }); };
    }
    return { all: via("all"), add: via("add"), file: via("file"), remove: via("remove"), volatile: function () { return !!memory; } };
  }

  /** 離線傳檔：一份一份排，add(f) 回 Promise<排進去了嗎>；超過 max 的不排。回 {ok: 幾份, big: [檔], bad: [檔]}（B-901）。 */
  function queueAll(files, max, add) {
    var out = { ok: 0, big: [], bad: [] };
    return files.reduce(function (chain, f) {
      return chain.then(function () {
        if (f.size > max) {
          out.big.push(f);
          return null;
        }
        return Promise.resolve().then(function () { return add(f); }).then(function (ok) {
          if (ok) out.ok++;
          else out.bad.push(f);
        }, function () { out.bad.push(f); });
      });
    }, Promise.resolve()).then(function () { return out; });
  }

  /** queueAll 的結果怎麼跟她說；saved 是真的有排進去時的那句。 */
  function queuedSay(got, saved) {
    var parts = got.big.map(function (f) {
      return f.name + "：這份太大（" + Math.ceil(f.size / 1048576) + " MB），沒有存，請連上主機再傳";
    });
    if (got.bad.length) parts.push(got.bad.map(function (f) { return f.name; }).join("、") + "：沒有存，請連上主機再傳");
    if (got.ok) parts.push((parts.length ? "其他 " + got.ok + " 份：" : "") + saved);
    return parts.join("；");
  }

  /** 隨手記上次沒存成的字（draft：{text, base}）怎麼處理：server 是主機現在的 {text, base}。
   *  "none"：沒有，或主機上已經是那些字；"put"：主機那份沒變過，放回去；"aside"：主機那份變了，放在旁邊給她複製。 */
  function draftPlan(draft, server) {
    if (!draft || typeof draft.text !== "string" || draft.text === server.text) return "none";
    if (draft.base === server.base) return "put";
    return draft.text ? "aside" : "none";
  }

  /** 一件送出去的結果怎麼算：
   *  "stop"：網路錯誤、Cloudflare 回的連不上（UNREACHABLE）、403（要重新登入）、2xx 但不是 JSON（登入頁）
   *          → 停下，留著下次再送；
   *  "ok"：2xx 而且 ok 不是 false；
   *  "failed"：409（送到時那件已經變了）、其他 4xx、500、524、200 但 ok 是 false → 記下來、拿掉、繼續送下一件
   *          （到了主機、可能做了一半，再送會重複）。 */
  function judge(res) {
    if (!res || typeof res.status !== "number" || res.status === 0 || unreachable(res.status) || res.status === 403) {
      return "stop";
    }
    var json = res.data !== null && typeof res.data === "object";
    if (res.status >= 200 && res.status < 300) {
      if (!json) return "stop";
      return res.data.ok !== false ? "ok" : "failed";
    }
    return "failed";
  }

  /** 照順序一件一件送：send(item) 回 Promise<{status, data}>，網路錯誤就 reject。
   *  回 Promise<{sent, had: [之前收過的那句], failed: [{item, message}], stopped, left}>。 */
  function flush(store, send) {
    var result = { sent: 0, had: [], failed: [], stopped: false, left: 0 };
    return store.all().then(function (items) {
      var chain = Promise.resolve();
      items.forEach(function (item) {
        chain = chain.then(function () {
          if (result.stopped) {
            result.left++;
            return null;
          }
          return Promise.resolve().then(function () { return send(item); }).then(function (res) {
            var how = judge(res);
            if (how === "stop") {
              result.stopped = true;
              result.left++;
              return null;
            }
            if (how === "ok") {
              if (res.data.have) result.had.push((item.name ? item.name + "：" : "") + res.data.message);
              else result.sent++;
            } else {
              var d = (res.data && typeof res.data === "object") ? res.data : {};
              result.failed.push({ item: item, conflict: res.status === 409,
                                   message: String(d.message || d.error || ("沒做成（" + res.status + "）")) });
            }
            return store.remove(item.id);
          }, function () {
            result.stopped = true;
            result.left++;
          });
        });
      });
      return chain.then(function () { return result; });
    });
  }

  /** 帶庫（#100）：排的時候在哪個庫（v＝庫代碼）記在那件上；已經帶了的不改，v 沒有就照原樣。 */
  function stamp(item, v) {
    var out = Object.assign({}, item);
    if (!out.v && v) out.v = v;
    return out;
  }

  /** 那件要送回哪個庫：帶了用它的；0.57 以前排的沒有 v，送第一個庫。 */
  function vaultOf(item, first) {
    return (item && item.v) || first;
  }

  /** 伺服器忙（503：同時跑的 kb 超過上限，裁定 15）：照 waits 隔一段再試，間隔一次比一次長；試完還 503 回那份並標 busy（畫面說「忙」，不說主機沒開）。
   *  run() 回 Promise<{status}>；sleep(ms) 測試可換。 */
  function retryBusy(run, waits, sleep) {
    var wait = sleep || function (ms) { return new Promise(function (res) { setTimeout(res, ms); }); };
    var i = 0;
    function once() {
      return run().then(function (r) {
        if (!r || r.status !== 503) return r;
        if (i >= waits.length) return Object.assign({}, r, { busy: true });
        return wait(waits[i++]).then(once);
      });
    }
    return once();
  }

  /** 等 ms 沒再叫才跑最後那次（連點勾選框，裁定 18）。 */
  function debounce(fn, ms) {
    var timer = null;
    return function () {
      var args = arguments;
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = null;
        fn.apply(null, args);
      }, ms);
    };
  }

  /** 每拿一個新的 AbortController 就 abort 上一個（重抓前取消舊請求，裁定 18）。 */
  function latest() {
    var cur = null;
    return function () {
      if (cur) cur.abort();
      cur = new AbortController();
      return cur;
    };
  }

  /** /api/status 的結果怎麼算：逾時但還有別的請求在等（主機在忙）不改狀態，下一輪再看（裁定 18）。 */
  function statusVerdict(how, waiting) {
    if (how === "timeout") return waiting > 0 ? "keep" : "offline";
    return how;
  }

  /** 判成主機沒開後每 every 毫秒試一次 probe()（回 "ok" 等）；第一次 ok 就停、叫 onBack（裁定 21）。上一次還沒回不再發。回 stop()。 */
  function recoverLoop(probe, every, onBack) {
    var busy = false;
    var stopped = false;
    var timer = setInterval(function () {
      if (busy || stopped) return;
      busy = true;
      Promise.resolve().then(probe).then(function (how) {
        busy = false;
        if (how === "ok" && !stopped) {
          stop();
          onBack();
        }
      }, function () { busy = false; });
    }, every);
    function stop() {
      stopped = true;
      clearInterval(timer);
    }
    return stop;
  }

  /** 判沒開時按送出：先真的送一次（send），送到了照常；連不上（丟錯或 miss(r) 為真）才 fallback（排隊或提示），裁定 21。 */
  function sendFirst(send, miss, fallback) {
    return Promise.resolve().then(send).then(function (r) {
      return miss(r) ? fallback() : r;
    }, function () { return fallback(); });
  }

  /** 排隊跑：同時最多 n 個（合併頁各庫的請求，裁定 15）。回 run(fn)，fn 回 Promise。 */
  function limit(n) {
    var running = 0;
    var waiting = [];
    function next() {
      if (running >= n || !waiting.length) return;
      var job = waiting.shift();
      running++;
      Promise.resolve().then(job.fn).then(job.ok, job.bad).then(function () {
        running--;
        next();
      });
    }
    return function (fn) {
      return new Promise(function (ok, bad) {
        waiting.push({ fn: fn, ok: ok, bad: bad });
        next();
      });
    };
  }

  /** 沒套上的照所屬的庫分開：{v: [failed]}，各自送到那個庫的對話。 */
  function byVault(failed, first) {
    var out = {};
    failed.forEach(function (f) {
      var v = vaultOf(f.item, first);
      (out[v] = out[v] || []).push(f);
    });
    return out;
  }

  /** 送完有沒套上的：送到對話的那一句。全是 409（那時候已經被改過）照 spec 的說法，有別的原因就不說原因、逐件列。 */
  function failedText(failed) {
    var lines = failed.map(function (f) {
      return (f.item && f.item.label ? f.item.label + "：" : "") + f.message;
    });
    var why = failed.every(function (f) { return f.conflict; }) ? "沒套上，因為那時候已經被改過" : "沒送成";
    return "（手機離線時排的 " + failed.length + " 件" + why + "：\n" + lines.join("\n") + "）要怎麼處理？";
  }

  return { open: open, queueAll: queueAll, queuedSay: queuedSay, draftPlan: draftPlan, memoryStore: memoryStore, idbStore: idbStore, flush: flush, judge: judge, failedText: failedText,
           stamp: stamp, vaultOf: vaultOf, byVault: byVault, retryBusy: retryBusy, limit: limit, debounce: debounce, latest: latest, statusVerdict: statusVerdict, recoverLoop: recoverLoop, sendFirst: sendFirst,
           sorted: sorted, unreachable: unreachable, UNREACHABLE: UNREACHABLE };
}));
