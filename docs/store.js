// 資料層：localStorage 單一 key，所有寫入都經過這裡。
//
// 兩層結構：
//   stocks  —— 股票身分與分類（代號、名稱、市場、狀態、分類標籤）
//   records —— 每次估值的快照（日期、標籤、股價、EPS、成長率、備註）
// 一檔股票可以有很多筆 record，走勢就是從這些快照看出來的。
//
// 成長率、折現率一律以「百分比數字」儲存（15 代表 15%），送進 Valuation 前才除以 100。
(function (global) {
  'use strict';

  var STORAGE_KEY = 'iv-calc-v1';   // key 不動，靠 schemaVersion 分辨格式
  var SCHEMA_VERSION = 2;

  // 這台裝置自己的設定：gist id 與 token。
  // **絕對不能放進 state。** 「推上 gist」推的就是整個 state，token 一旦在裡面，
  // 等於把它明文寫進 gist——而 secret gist 是「有網址就看得到」。所以另開一個 key，
  // 它永遠不會被推出去，也不會被「拉最新」的覆蓋動到。
  var DEVICE_KEY = 'iv-device-v1';

  // 取代前的還原快照。只留一份，誤按「取代」時救得回來。
  var UNDO_KEY = 'iv-undo-v1';

  // 隱含總表的顏色分帶：四條界線切出五個分帶。使用者可以自己改。
  // 舊資料沒有這個欄位，readSettings 會補上預設值，所以不需要升 schemaVersion。
  var DEFAULT_BANDS = [0, 10, 20, 30];

  function defaultState() {
    return {
      schemaVersion: SCHEMA_VERSION,
      settings: { discountRate: 10, perpetualGrowth: 2, defaultCagr6_10: 5, bands: DEFAULT_BANDS.slice() },
      stocks: [],
      records: [],
      // AI insight 是試算沙盒：只存「被改過的欄位」，沒有的欄位代表跟著真實資料走。
      aiDraft: {},
      lastExportAt: null,
      // 最後一次推上 gist 的時間。放在 state 裡是刻意的：它會跟著同步到手機，
      // 手機才算得出「這份資料是電腦什麼時候推的」。
      lastPushAt: null
    };
  }

  var state = defaultState();

  function newId(prefix) {
    return prefix + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
  }

  function nowIso() { return new Date().toISOString(); }

  // 一定要用本地年月日。toISOString() 回的是 UTC——台北時間 00:00~08:00 之間
  // 取出來的日期會是前一天，連帶把日期分組、趨勢圖 x 軸、差值基準全部弄錯。
  function localDate(d) {
    d = d || new Date();
    return d.getFullYear() + '-'
      + String(d.getMonth() + 1).padStart(2, '0') + '-'
      + String(d.getDate()).padStart(2, '0');
  }
  function today() { return localDate(); }

  function num(value, fallback) {
    var n = parseFloat(value);
    return isFinite(n) ? n : fallback;
  }

  // 「我估的成長率」可以是「還沒估」，那跟「估 0%」意義完全不同：
  // 前者不該算出合理價與落差，後者會算出一個看似正常的假數字。
  function numOrNull(value) {
    if (value === null || value === undefined || value === '') return null;
    var n = parseFloat(value);
    return isFinite(n) ? n : null;
  }

  // 界線只在反推得出來的範圍內才有意義——Valuation 的二分搜尋夾在
  // CAGR_MIN 與 CAGR_MAX 之間，界線設在範圍外會切出一個永遠空著的分帶。
  function bandMin() { return Math.round(Valuation.CAGR_MIN * 100); }
  function bandMax() { return Math.round(Valuation.CAGR_MAX * 100); }

  // 給 UI 用：回一句話說哪裡不對，沒問題回 null。
  function bandsError(raw) {
    if (!Array.isArray(raw) || raw.length !== DEFAULT_BANDS.length) {
      return '要剛好 ' + DEFAULT_BANDS.length + ' 條界線';
    }
    for (var i = 0; i < raw.length; i++) {
      var n = parseFloat(raw[i]);
      if (!isFinite(n)) return '第 ' + (i + 1) + ' 條界線還沒填，或填的不是數字';
      if (n < bandMin() || n > bandMax()) {
        return '界線要落在 ' + bandMin() + '% 到 ' + bandMax() + '% 之間——反推得出來的成長率就只在這個範圍，'
          + '設在範圍外的那一帶永遠不會有股票落進去。';
      }
      if (i > 0) {
        var prev = parseFloat(raw[i - 1]);
        if (n <= prev) {
          // 「一樣」跟「反過來」是兩回事，別把不適用的解釋貼給另一種情況。
          return '界線要由小到大：第 ' + (i + 1) + ' 條（' + n + '%）必須大於第 ' + i + ' 條（' + prev + '%）。'
            + (n === prev ? '兩條一樣的話中間那一帶寬度是 0，那個顏色永遠不會出現。' : '');
        }
      }
    }
    return null;
  }

  // 壞掉就整組退回預設。半套的界線會畫出一個不可能出現的分帶，
  // 比直接用預設值更難發現出了什麼事。
  function normalizeBands(raw) {
    if (bandsError(raw)) return DEFAULT_BANDS.slice();
    return raw.map(function (v) { return parseFloat(v); });
  }

  // 'YYYY-MM-DD'；收到 ISO 時間戳就截前 10 碼
  function normalizeDate(value) {
    var s = String(value || '').trim();
    if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, 10);
    return today();
  }

  function cleanTags(raw) {
    if (!Array.isArray(raw)) return [];
    var seen = {};
    var out = [];
    raw.forEach(function (t) {
      var v = String(t).trim();
      if (!v || seen[v]) return;   // 去重，否則 'AI,AI,AI' 會原樣存成三個
      seen[v] = true;
      out.push(v);
    });
    return out;
  }

  // 股價一律「0 或空值＝沒填」。股價不可能真的是 0，存成 0 只會讓反推算出假數字。
  function priceOrNull(v) {
    var n = numOrNull(v);
    return (n === null || n === 0) ? null : n;
  }

  // AI 試算沙盒允許覆寫的欄位。白名單是為了讓外來檔案塞不進奇怪的 key。
  // date 與 note 是字串，其餘都是數字；rangeLo / rangeHi 是沙盒專屬，
  // 真實資料沒有對應欄位。
  var AI_DRAFT_KEYS = ['date', 'currentPrice', 'eps', 'myCagr1_5', 'cagr6_10',
    'discountRate', 'perpetualGrowth', 'note', 'rangeLo', 'rangeHi'];
  var AI_DRAFT_TEXT = { date: true, note: true };

  // key 在不在＝有沒有被覆寫。所以「清空」（值是 null）跟「從來沒改過」
  // （key 不存在）必須分得開；混在一起的話，你清掉的格子重整後會自己長回來。
  function normalizeAiDraft(raw) {
    var out = {};
    if (!raw || typeof raw !== 'object') return out;
    AI_DRAFT_KEYS.forEach(function (k) {
      if (!(k in raw)) return;
      var v = raw[k];
      out[k] = AI_DRAFT_TEXT[k] ? (v === null || v === undefined ? null : String(v)) : numOrNull(v);
    });
    return out;
  }

  function normalizeStock(raw) {
    return {
      id: typeof raw.id === 'string' && raw.id ? raw.id : newId('st_'),
      ticker: String(raw.ticker || '').trim().toUpperCase(),
      name: String(raw.name || '').trim(),
      market: raw.market === 'US' ? 'US' : 'TW',
      status: raw.status === 'held' ? 'held' : 'watch',
      tags: cleanTags(raw.tags),
      starred: raw.starred === true,
      starNote: String(raw.starNote || ''),
      // 現價＝今天的價，存在股票上，跟每一筆紀錄的「當時股價」是兩回事。
      // 這裡刻意分「沒有這個 key」與「key 在但值是 null」：前者是加現價之前的
      // 舊資料，要從紀錄帶入；後者是使用者自己清空的，再帶入就等於清不掉。
      // undefined 會被 JSON.stringify 丟掉、null 會留著，剛好對應這兩種狀態。
      currentPrice: ('currentPrice' in raw) ? priceOrNull(raw.currentPrice) : undefined
    };
  }

  function normalizeRecord(raw, stockId, defaults) {
    return {
      id: typeof raw.id === 'string' && raw.id ? raw.id : newId('rc_'),
      stockId: stockId,
      date: normalizeDate(raw.date || raw.updatedAt),
      label: String(raw.label || '').trim(),
      // 股價可以留空：「只用自己的成長率算合理價」是完全合理的用法，
      // 那種紀錄算不出市場隱含，但合理價與永續佔比都算得出來。
      // 舊資料裡存成 0 的，是先前把空值硬塞 0 的產物——股價不可能真的是 0，一律視為未填。
      price: priceOrNull(raw.price),
      eps: num(raw.eps, 0),
      myCagr1_5: numOrNull(raw.myCagr1_5),
      cagr6_10: num(raw.cagr6_10, defaults.defaultCagr6_10),
      note: String(raw.note || ''),
      starred: raw.starred === true,
      starNote: String(raw.starNote || ''),
      createdAt: typeof raw.createdAt === 'string' ? raw.createdAt
        : (typeof raw.updatedAt === 'string' ? raw.updatedAt : nowIso())
    };
  }

  // ---- 持久化 ----

  // 寫入失敗（無痕模式、封鎖網站資料、空間滿）會讓資料只存在記憶體裡，
  // 重新整理就全沒了。所以失敗必須讓上層知道，不能假裝成功。
  var lastWriteOk = true;

  function persist() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      lastWriteOk = true;
      return true;
    } catch (err) {
      console.error('寫入 localStorage 失敗', err);
      lastWriteOk = false;
      return false;
    }
  }

  function canPersist() { return lastWriteOk; }

  function load() {
    var raw = null;
    try { raw = localStorage.getItem(STORAGE_KEY); }
    catch (err) { console.error('讀取 localStorage 失敗', err); }

    if (!raw) { state = defaultState(); return state; }

    var parsed;
    try { parsed = JSON.parse(raw); }
    catch (err) { console.error('資料毀損，改用空白狀態', err); state = defaultState(); return state; }

    state = adopt(parsed);
    return state;
  }

  function readSettings(incoming) {
    var base = defaultState().settings;
    var s = (incoming && incoming.settings) || {};
    var out = {
      discountRate: num(s.discountRate, base.discountRate),
      perpetualGrowth: num(s.perpetualGrowth, base.perpetualGrowth),
      defaultCagr6_10: num(s.defaultCagr6_10, base.defaultCagr6_10),
      bands: normalizeBands(s.bands)
    };
    // 折現率若不大於永續成長率，整個模型會壞掉（Infinity 或負合理價）
    if (!(out.discountRate > out.perpetualGrowth)) {
      out.discountRate = 10;
      out.perpetualGrowth = 2;
    }
    return out;
  }

  // v1 每一筆同時是「股票」也是「一次快照」，拆成一個 stock ＋ 一筆 record。
  // 同代號同市場的多筆 v1 資料會合併成一檔、多筆紀錄。
  function migrateV1(list, settings) {
    var stocks = [];
    var records = [];
    var byKey = {};
    list.forEach(function (raw) {
      if (!String((raw && raw.ticker) || '').trim()) return;
      var s = normalizeStock(raw);
      var key = stockKey(s);
      if (byKey[key]) { s = byKey[key]; } else { byKey[key] = s; stocks.push(s); }
      records.push(normalizeRecord(raw, s.id, settings));
    });
    return { stocks: stocks, records: records };
  }

  // 把任意外來資料（v1 或 v2）轉成目前的格式
  function adopt(incoming) {
    var out = defaultState();
    out.settings = readSettings(incoming);

    if (incoming && incoming.schemaVersion === 2 && Array.isArray(incoming.records)) {
      var ids = {};
      out.stocks = (Array.isArray(incoming.stocks) ? incoming.stocks : [])
        .filter(function (s) { return String((s && s.ticker) || '').trim(); })
        .map(function (s) { var n = normalizeStock(s); ids[n.id] = true; return n; });
      out.records = incoming.records
        .filter(function (r) { return r && ids[r.stockId]; })   // 丟掉沒有歸屬的孤兒紀錄
        .map(function (r) { return normalizeRecord(r, r.stockId, out.settings); });
    } else {
      var m = migrateV1(Array.isArray(incoming && incoming.stocks) ? incoming.stocks : [], out.settings);
      out.stocks = m.stocks;
      out.records = m.records;
    }

    // 沒有現價欄位的舊資料：用它最近一筆有股價的紀錄帶入，這樣升級後
    // 主表與隱含總表看到的數字跟升級前一模一樣，不會突然全部變成「未填」。
    out.stocks.forEach(function (s) {
      if (s.currentPrice !== undefined) return;
      var newest = null;
      out.records.forEach(function (r) {
        if (r.stockId !== s.id || !(r.price > 0)) return;
        if (!newest || r.date > newest.date
            || (r.date === newest.date && (r.createdAt || '') > (newest.createdAt || ''))) {
          newest = r;
        }
      });
      s.currentPrice = newest ? newest.price : null;
    });

    // 試算草稿：丟掉找不到對應股票的孤兒（比照上面孤兒紀錄的處理）。
    // v1 檔的股票會拿到全新的 id，草稿自然一筆都對不上，結果就是空的——這是對的。
    var alive = {};
    out.stocks.forEach(function (s) { alive[s.id] = true; });
    var rawDraft = (incoming && incoming.aiDraft) || {};
    Object.keys(rawDraft).forEach(function (sid) {
      if (!alive[sid]) return;
      var d = normalizeAiDraft(rawDraft[sid]);
      if (Object.keys(d).length) out.aiDraft[sid] = d;
    });

    out.lastExportAt = incoming && typeof incoming.lastExportAt === 'string' ? incoming.lastExportAt : null;
    // lastPushAt 也要帶過來——手機靠它算出「這份資料是電腦什麼時候推的」。
    // 漏掉的話手機永遠顯示「從沒推過」，過期資料就看不出來了。
    out.lastPushAt = incoming && typeof incoming.lastPushAt === 'string' ? incoming.lastPushAt : null;
    return out;
  }

  function getState() { return state; }

  // ---- 設定 ----

  function validateSettings(patch) {
    var dr = num(patch.discountRate, state.settings.discountRate);
    var pg = num(patch.perpetualGrowth, state.settings.perpetualGrowth);
    if (!isFinite(dr) || !isFinite(pg)) return '折現率與永續成長率都必須是數字';
    if (dr <= pg) return '折現率必須大於永續成長率，否則永續價值公式會算出無限大或負數';
    if (dr <= 0) return '折現率必須大於 0';
    if (patch.bands !== undefined) return bandsError(patch.bands);
    return null;
  }

  function updateSettings(patch) {
    var error = validateSettings(patch);
    if (error) return { ok: false, error: error };
    // 整個物件重建：每加一個設定欄位都要記得補進來，
    // 漏掉的話改折現率就會把它無聲清掉。
    state.settings = {
      discountRate: num(patch.discountRate, state.settings.discountRate),
      perpetualGrowth: num(patch.perpetualGrowth, state.settings.perpetualGrowth),
      defaultCagr6_10: num(patch.defaultCagr6_10, state.settings.defaultCagr6_10),
      bands: patch.bands === undefined ? state.settings.bands.slice() : normalizeBands(patch.bands)
    };
    persist();
    return { ok: true };
  }

  // ---- 股票 ----

  function stockKey(stock) { return stock.market + ':' + stock.ticker; }

  function findStock(id) {
    for (var i = 0; i < state.stocks.length; i++) {
      if (state.stocks[i].id === id) return state.stocks[i];
    }
    return null;
  }

  function findByTicker(market, ticker) {
    var key = (market === 'US' ? 'US' : 'TW') + ':' + String(ticker || '').trim().toUpperCase();
    for (var i = 0; i < state.stocks.length; i++) {
      if (stockKey(state.stocks[i]) === key) return state.stocks[i];
    }
    return null;
  }

  // 已存在就更新身分欄位，不存在就新建。回傳該 stock。
  function upsertStock(raw) {
    var incoming = normalizeStock(raw);
    var existing = findByTicker(incoming.market, incoming.ticker);
    if (existing) {
      existing.name = incoming.name || existing.name;
      existing.status = incoming.status;
      if (incoming.tags.length) existing.tags = incoming.tags;
      // 這次估值填了股價＝你剛查到的價，就是現價；留空則不動原本的現價。
      if (incoming.currentPrice !== undefined && incoming.currentPrice !== null) {
        existing.currentPrice = incoming.currentPrice;
      }
      persist();
      return existing;
    }
    if (incoming.currentPrice === undefined) incoming.currentPrice = null;
    state.stocks.push(incoming);
    persist();
    return incoming;
  }

  function updateStock(id, patch) {
    var stock = findStock(id);
    if (!stock) return null;
    Object.keys(patch).forEach(function (k) {
      if (k === 'id') return;
      stock[k] = k === 'tags' ? cleanTags(patch[k]) : patch[k];
    });
    persist();
    return stock;
  }

  // 刪除股票連同它的所有紀錄
  function removeStock(id) {
    state.stocks = state.stocks.filter(function (s) { return s.id !== id; });
    state.records = state.records.filter(function (r) { return r.stockId !== id; });
    delete state.aiDraft[id];   // 不刪就會留下一筆永遠清不掉的孤兒草稿
    persist();
  }

  // ---- 紀錄 ----

  function addRecord(stockId, raw) {
    var rec = normalizeRecord(raw || {}, stockId, state.settings);
    rec.createdAt = nowIso();
    state.records.push(rec);
    persist();
    return rec;
  }

  function findRecord(id) {
    for (var i = 0; i < state.records.length; i++) {
      if (state.records[i].id === id) return state.records[i];
    }
    return null;
  }

  function updateRecord(id, patch) {
    var rec = findRecord(id);
    if (!rec) return null;
    Object.keys(patch).forEach(function (k) {
      if (k === 'id' || k === 'stockId') return;
      rec[k] = patch[k];
    });
    persist();
    return rec;
  }

  // 刪掉最後一筆紀錄時，該檔股票也就沒有存在的意義了，一併移除。
  function removeRecord(id) {
    var rec = findRecord(id);
    if (!rec) return { removedStock: false };
    var stockId = rec.stockId;
    state.records = state.records.filter(function (r) { return r.id !== id; });
    var left = recordsOf(stockId).length;
    if (left === 0) {
      state.stocks = state.stocks.filter(function (s) { return s.id !== stockId; });
      persist();
      return { removedStock: true, stockId: stockId };
    }
    persist();
    return { removedStock: false, stockId: stockId };
  }

  // 新到舊；同一天的用 createdAt 再分
  function recordsOf(stockId) {
    return state.records
      .filter(function (r) { return r.stockId === stockId; })
      .sort(function (a, b) {
        if (a.date !== b.date) return a.date < b.date ? 1 : -1;
        return (a.createdAt || '') < (b.createdAt || '') ? 1 : -1;
      });
  }

  function latestRecord(stockId) {
    var list = recordsOf(stockId);
    return list.length ? list[0] : null;
  }

  // 最近一筆真的有抄股價的紀錄。只算合理價的那些紀錄沒有股價，要跳過。
  function latestPricedRecord(stockId) {
    var list = recordsOf(stockId);
    for (var i = 0; i < list.length; i++) {
      if (list[i].price > 0) return list[i];
    }
    return null;
  }

  function countOf(stockId) {
    var n = 0;
    for (var i = 0; i < state.records.length; i++) {
      if (state.records[i].stockId === stockId) n++;
    }
    return n;
  }

  // 取消星號時保留 starNote，之後標回來原因還在。
  function toggleStar(kind, id) {
    var item = kind === 'stock' ? findStock(id) : findRecord(id);
    if (!item) return null;
    item.starred = !item.starred;
    persist();
    return item;
  }

  function setStarNote(kind, id, text) {
    var item = kind === 'stock' ? findStock(id) : findRecord(id);
    if (!item) return null;
    item.starNote = String(text || '');
    persist();
    return item;
  }

  // 這一檔自己被標記，或底下有任何一筆被標記
  function stockHasStar(stockId) {
    var s = findStock(stockId);
    if (s && s.starred) return true;
    for (var i = 0; i < state.records.length; i++) {
      if (state.records[i].stockId === stockId && state.records[i].starred) return true;
    }
    return false;
  }

  function allTags() {
    var seen = {};
    state.stocks.forEach(function (s) { s.tags.forEach(function (t) { seen[t] = true; }); });
    return Object.keys(seen).sort();
  }

  // ---- AI insight 試算沙盒 ----

  function aiDraftOf(stockId) { return state.aiDraft[stockId] || null; }

  function setAiDraftField(stockId, key, value) {
    if (AI_DRAFT_KEYS.indexOf(key) === -1) return null;
    if (!findStock(stockId)) return null;
    if (!state.aiDraft[stockId]) state.aiDraft[stockId] = {};
    state.aiDraft[stockId][key] = value;
    persist();
    return state.aiDraft[stockId];
  }

  function clearAiDraft(stockId) {
    delete state.aiDraft[stockId];
    persist();
  }

  function clearAllAiDrafts() {
    state.aiDraft = {};
    persist();
  }

  function hasAiDraft(stockId) {
    var d = state.aiDraft[stockId];
    return !!d && Object.keys(d).length > 0;
  }

  function countAiDrafts() {
    return Object.keys(state.aiDraft).filter(hasAiDraft).length;
  }

  // ---- 匯出 / 匯入 ----

  function exportFileName() { return '隱含估值-' + today() + '.json'; }
  function exportBlob() {
    return new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' });
  }

  // iOS 的主畫面 app 裡，<a download> 配 blob 網址常常沒反應或直接把 JSON 當文字
  // 開啟——也就是說「擋版叫你備份、你按了卻沒事發生」。所以會跑在手機上的那條
  // 路徑要先試系統分享面板（可以選「儲存到檔案」「存到 iCloud 雲端硬碟」），
  // 不支援再回退到既有的下載。
  //
  // 桌機的「匯出」維持原本的下載，不動——那條路本來就能用，而且他習慣了。
  function shareJson() {
    var file;
    try {
      file = new File([exportBlob()], exportFileName(), { type: 'application/json' });
    } catch (e) { file = null; }

    var canShare = file && navigator.share && navigator.canShare
      && navigator.canShare({ files: [file] });
    if (!canShare) { exportJson(); return Promise.resolve({ ok: true, how: 'download' }); }

    // 時間戳在分享成功之後才記——使用者在面板上按取消不算備份過。
    return navigator.share({ files: [file] }).then(function () {
      state.lastExportAt = nowIso();
      persist();
      return { ok: true, how: 'share' };
    }).catch(function (err) {
      // AbortError＝他自己按取消，那是正常操作，不要退到下載再給他一個檔案。
      if (err && err.name === 'AbortError') return { ok: false, cancelled: true };
      exportJson();
      return { ok: true, how: 'download' };
    });
  }

  function exportJson() {
    state.lastExportAt = nowIso();
    persist();
    var blob = exportBlob();
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download = exportFileName();
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  // 同時接受 v1 與 v2 檔案；v1 走跟 load() 一樣的搬遷。
  function parseIncoming(incoming) {
    if (!incoming || typeof incoming !== 'object' || Array.isArray(incoming)) {
      return { ok: false, error: '這不是有效的 JSON 物件' };
    }
    var v = incoming.schemaVersion;
    if (v !== 1 && v !== 2) {
      return { ok: false, error: '資料版本不符（檔案是 ' + v + '，本站支援 1 與 2）' };
    }
    if (!Array.isArray(incoming.stocks)) {
      return { ok: false, error: '檔案裡找不到 stocks 清單' };
    }
    if (v === 2 && !Array.isArray(incoming.records)) {
      return { ok: false, error: '檔案裡找不到 records 清單' };
    }
    return { ok: true, data: adopt(incoming) };
  }

  function previewImport(incoming) {
    var p = parseIncoming(incoming);
    if (!p.ok) return p;

    var existing = {};
    state.stocks.forEach(function (s) { existing[stockKey(s)] = true; });

    var newStocks = 0;
    var mergedStocks = 0;
    p.data.stocks.forEach(function (s) {
      if (existing[stockKey(s)]) { mergedStocks++; } else { newStocks++; }
    });

    var skipped = (Array.isArray(incoming.stocks) ? incoming.stocks.length : 0) - p.data.stocks.length;
    return {
      ok: true,
      newStocks: newStocks,
      mergedStocks: mergedStocks,
      records: p.data.records.length,
      skipped: skipped > 0 ? skipped : 0
    };
  }

  // 匯入採「合併」：同代號的股票沿用既有 id，紀錄整批加進去（以 id 去重）。
  function applyImport(incoming) {
    var p = parseIncoming(incoming);
    if (!p.ok) return p;

    var byKey = {};
    state.stocks.forEach(function (s) { byKey[stockKey(s)] = s; });
    var haveRecord = {};
    state.records.forEach(function (r) { haveRecord[r.id] = true; });
    var idMap = {};   // 檔案裡的 stock id → 本機實際存進去的 id

    p.data.stocks.forEach(function (s) {
      var key = stockKey(s);
      var target = byKey[key];
      if (!target) {
        state.stocks.push(s);
        byKey[key] = s;
        target = s;
      } else {
        if (s.name) target.name = s.name;
        if (s.tags.length) target.tags = cleanTags(target.tags.concat(s.tags));
        // 這裡是逐欄列舉的，新欄位沒補進來就會在匯入時無聲消失。
        // 本機已經有現價就不覆蓋——本機那個通常才是你最近改的。
        if (s.currentPrice !== null && s.currentPrice !== undefined
            && (target.currentPrice === null || target.currentPrice === undefined)) {
          target.currentPrice = s.currentPrice;
        }
      }
      p.data.records
        .filter(function (r) { return r.stockId === s.id; })
        .forEach(function (r) {
          if (haveRecord[r.id]) return;
          haveRecord[r.id] = true;
          // 整筆複製，只覆寫 stockId。逐欄列舉的話，以後每加一個欄位
          // 都要記得同步改這裡，忘了就會在匯入時無聲消失。
          var copy = {};
          Object.keys(r).forEach(function (k) { copy[k] = r[k]; });
          copy.stockId = target.id;
          state.records.push(copy);
        });
      idMap[s.id] = target.id;
    });

    // 草稿是用 stock id 當 key 的，而匯入會把紀錄改指向本機既有的那一檔，
    // 所以草稿的 key 也要跟著重映射，否則整包會變成對不到任何股票的孤兒。
    // 本機已經有的覆寫不蓋掉——那是你現在正在試算的東西。
    Object.keys(p.data.aiDraft || {}).forEach(function (sid) {
      var tid = idMap[sid];
      if (!tid) return;
      var incomingDraft = p.data.aiDraft[sid];
      if (!state.aiDraft[tid]) state.aiDraft[tid] = {};
      var cur = state.aiDraft[tid];
      Object.keys(incomingDraft).forEach(function (k) {
        if (!(k in cur)) cur[k] = incomingDraft[k];
      });
      if (!Object.keys(cur).length) delete state.aiDraft[tid];
    });

    if (!validateSettings(p.data.settings)) state.settings = p.data.settings;
    persist();
    return { ok: true };
  }

  // ---- 資料安全 ----


  // ---- 取代匯入（跟上面的合併並存，不是取代它）----
  //
  // 合併是為了「還原備份」「併入另一台的資料」而設計的，刻意只增不改：
  // 改過的紀錄因為 id 沒變會被跳過，刪掉的因為沒有墓碑而無法分辨。
  // 要讓電腦當正本、手機當副本，需要的是「整個換掉」——那同時解掉改與刪，
  // 而且不需要時間戳也不需要墓碑。
  function replaceAll(incoming) {
    var p = parseIncoming(incoming);
    if (!p.ok) return p;

    // 取代前先留一份還原快照。資料才十幾 KB，一份 undo 很便宜，
    // 而這是破壞性操作，誤按時沒有它就真的回不來了。
    try { localStorage.setItem(UNDO_KEY, JSON.stringify(state)); }
    catch (err) { console.error('還原快照寫不進去', err); }

    state = p.data;
    persist();
    return { ok: true, stocks: state.stocks.length, records: state.records.length };
  }

  // 取代之後要先問一次的情形：來源是空的，本機不是。
  // gist 剛建立時放的就是一份「合法但 0 檔」的空白 state，驗證擋不住它，
  // 第一次推之前誤按「拉最新」會把本機清光。
  function replacePreview(incoming) {
    var p = parseIncoming(incoming);
    if (!p.ok) return p;
    return {
      ok: true,
      fromStocks: state.stocks.length,
      fromRecords: state.records.length,
      toStocks: p.data.stocks.length,
      toRecords: p.data.records.length,
      emptyingNonEmpty: p.data.stocks.length === 0 && state.stocks.length > 0,
      shrinkingALot: state.stocks.length > 0
        && p.data.stocks.length < state.stocks.length / 2
    };
  }

  function hasUndo() {
    try { return !!localStorage.getItem(UNDO_KEY); } catch (e) { return false; }
  }

  function undoReplace() {
    var raw;
    try { raw = localStorage.getItem(UNDO_KEY); } catch (e) { return false; }
    if (!raw) return false;
    var parsed;
    try { parsed = JSON.parse(raw); } catch (e) { return false; }
    state = adopt(parsed);
    persist();
    try { localStorage.removeItem(UNDO_KEY); } catch (e) {}
    return true;
  }

  // ---- 這台裝置自己的設定（gist id、token、通知）----
  //
  // 再說一次為什麼不放 state：推上 gist 推的是整個 state，token 在裡面就等於
  // 把它明文公開。這個 key 不同步、不匯出、也不被取代動到。
  //
  // 欄位清單只寫一次。先前讀與寫各自逐欄列舉，加一個欄位漏改其中一邊，結果會是
  // 「存進去了，下一次 setDeviceConfig 把它無聲清掉」——這種錯最難查。
  var DEVICE_FIELDS = ['gistId', 'token', 'vapidKey', 'pushEndpoint', 'pushCopiedAt'];

  function emptyDevice() {
    var o = {};
    DEVICE_FIELDS.forEach(function (k) { o[k] = ''; });
    return o;
  }

  function deviceConfig() {
    var out = emptyDevice();
    var raw;
    try { raw = localStorage.getItem(DEVICE_KEY); } catch (e) { return out; }
    if (!raw) return out;
    try {
      var d = JSON.parse(raw) || {};
      DEVICE_FIELDS.forEach(function (k) {
        if (typeof d[k] === 'string') out[k] = d[k].trim();
      });
    } catch (e) { /* 壞掉就全空，不要讓一個壞掉的 key 擋住整個 app */ }
    return out;
  }

  function setDeviceConfig(patch) {
    var cur = deviceConfig();
    DEVICE_FIELDS.forEach(function (k) {
      if (!(k in patch)) return;
      var v = patch[k];
      cur[k] = String(v === null || v === undefined ? '' : v).trim();
    });
    try { localStorage.setItem(DEVICE_KEY, JSON.stringify(cur)); } catch (e) {}
    return cur;
  }

  // 這台裝置能不能推？沒有 token 就只能拉。提醒與強制擋都看這個，
  // 否則手機會跳出一個它根本做不到的要求。
  function canPush() { var c = deviceConfig(); return !!(c.token && c.gistId); }
  function canPull() { return !!deviceConfig().gistId; }

  function markPushed(at) {
    state.lastPushAt = at || nowIso();
    persist();
    return state.lastPushAt;
  }

  function daysSincePush() {
    if (!state.lastPushAt) return null;
    var then = new Date(state.lastPushAt).getTime();
    if (!isFinite(then)) return null;
    return Math.floor((Date.now() - then) / 86400000);
  }


  // ---- gist 單向同步 ----
  //
  // 電腦推、手機拉。推要 token（走 api.github.com），拉只要 gist id（抓 raw），
  // 所以手機完全不必碰 token。
  //
  // 鐵則：**任何失敗都不准動到本機資料。** 先抓、先驗、全部過了才換。
  // 「抓失敗 → 本機被清空」是這個功能唯一不可接受的結局。
  var GIST_FILE = 'iv-data.json';

  function pushToGist() {
    var c = deviceConfig();
    if (!c.token || !c.gistId) {
      return Promise.resolve({ ok: false, error: '還沒填 gist id 或 token' });
    }
    // 時間戳必須寫進「送出去的那一份」。原本是推完才 markPushed()，但內容在那之前
    // 就序列化好了，所以 gist 裡的 lastPushAt 永遠是 null——手機算不出資料多舊，
    // 「防靜默過期」那道保護等於沒有。實機測出來的。
    //
    // state 本身不動：推失敗的話不能在本機謊報推過，否則下次就不會提醒該備份了。
    var at = nowIso();
    var payload = {};
    Object.keys(state).forEach(function (k) { payload[k] = state[k]; });
    payload.lastPushAt = at;

    var files = {};
    files[GIST_FILE] = { content: JSON.stringify(payload, null, 2) };
    return fetch('https://api.github.com/gists/' + encodeURIComponent(c.gistId), {
      method: 'PATCH',
      headers: {
        'Authorization': 'Bearer ' + c.token,
        'Accept': 'application/vnd.github+json',
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ files: files })
    }).then(function (res) {
      if (res.status === 401 || res.status === 403) {
        return { ok: false, error: 'token 被拒絕（可能過期，或沒有勾 gist 權限）' };
      }
      if (res.status === 404) {
        return { ok: false, error: '找不到這個 gist。gist id 可能打錯了' };
      }
      if (!res.ok) return { ok: false, error: 'GitHub 回應 ' + res.status };
      markPushed(at);          // 本機記的跟推上去的是同一個時間
      return { ok: true, at: state.lastPushAt };
    }).catch(function (err) {
      return { ok: false, error: '連不上 GitHub：' + err.message };
    });
  }

  // 只負責「抓回來並驗證」，不碰 state。要不要取代由呼叫端在看過
  // replacePreview 之後決定——這就是失敗不動資料的做法。
  function fetchFromGist() {
    var c = deviceConfig();
    if (!c.gistId) return Promise.resolve({ ok: false, error: '還沒填 gist id' });

    // 走 API 而不是 raw 網址：raw 有 CDN 快取，推完立刻拉可能拿到舊的。
    // 破快取參數與 no-store 兩道都加。
    //
    // 有 token 就帶上。手機沒有 token，靠的是「secret gist 任何人有 id 都讀得到」——
    // 這一點我沒辦法事先驗證（要有他的 secret gist 才測得出來），所以 404 時的訊息
    // 要把這個可能性講出來，不要只說「id 打錯」。
    var url = 'https://api.github.com/gists/' + encodeURIComponent(c.gistId)
      + '?_=' + Date.now();
    var headers = { 'Accept': 'application/vnd.github+json' };
    if (c.token) headers['Authorization'] = 'Bearer ' + c.token;
    return fetch(url, { headers: headers, cache: 'no-store' })
      .then(function (res) {
        if (res.status === 401 || res.status === 403) {
          return { ok: false, error: 'token 被拒絕（可能過期，或沒有勾 gist 權限）。'
            + '這台裝置只要「拉」的話，其實可以把 token 留空。' };
        }
        if (res.status === 404) {
          return { ok: false, error: c.token
            ? '找不到這個 gist。gist id 可能打錯了'
            : '找不到這個 gist。可能是 id 打錯，也可能是這個 gist 不允許未登入讀取——'
              + '若 id 確定沒錯，請回報，這台裝置就需要改填 token。' };
        }
        if (!res.ok) return { ok: false, error: 'GitHub 回應 ' + res.status };
        return res.json().then(function (g) {
          var f = g.files && (g.files[GIST_FILE] || g.files[Object.keys(g.files)[0]]);
          if (!f) return { ok: false, error: 'gist 裡沒有檔案' };
          if (f.truncated && f.raw_url) {
            return fetch(f.raw_url + '?_=' + Date.now(), { cache: 'no-store' })
              .then(function (r2) { return r2.text(); })
              .then(function (t) { return parseGistText(t); });
          }
          return parseGistText(f.content);
        });
      })
      .catch(function (err) {
        return { ok: false, error: '連不上 GitHub：' + err.message };
      });
  }

  function parseGistText(text) {
    var data;
    try { data = JSON.parse(text); }
    catch (e) { return { ok: false, error: 'gist 裡的內容不是有效的 JSON' }; }
    var p = parseIncoming(data);
    if (!p.ok) return { ok: false, error: p.error };
    return { ok: true, data: data };   // 回傳原始物件，交給 replacePreview／replaceAll
  }

  // ---- 昨收（prices.json）----
  //
  // 由 GitHub Actions 每個交易日產生，格式 {"代號": ["名稱", 收盤價, "西元日期"]}。
  // 兩個交易所的日期**曾經**不一樣，但那是端點造成的，不是交易所的發布時程：
  // 舊的 TWSE OpenAPI（STOCK_DAY_ALL）是隔夜批次，所以落後一個交易日；
  // 2026-12-23 換成網站端點 MI_INDEX 之後，兩邊收盤後當天就都有了。
  // 這裡仍然收集「一組日期」而不是單一日期——換端點前產生的檔案還在用戶的
  // 快取裡，而且哪天某一邊真的延遲了，誠實顯示兩個日期也比假裝只有一個好。
  //
  // **抓不到就當沒有這個功能**：離線、檔案還沒產生、404 都一樣。這是加分項不是相依項，
  // 任何失敗都不准影響既有功能。
  var closes = null;

  function loadCloses() {
    return fetch('prices.json', { cache: 'no-cache' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        closes = (d && typeof d === 'object' && !Array.isArray(d)) ? d : null;
        return closes;
      })
      .catch(function () { closes = null; return null; });
  }

  function closeOf(ticker) {
    if (!closes) return null;
    var row = closes[String(ticker || '').trim()];
    if (!Array.isArray(row) || !(row[1] > 0)) return null;
    return { name: row[0], price: row[1], date: row[2] };
  }

  function hasCloses() { return !!closes; }

  // 橫幅要用的：每個交易所一個日期（不是每一檔一個），所以收集成一組。
  function closeDates() {
    if (!closes) return [];
    var set = {};
    Object.keys(closes).forEach(function (k) {
      var d = closes[k] && closes[k][2];
      if (d) set[d] = true;
    });
    return Object.keys(set).sort();
  }

  // ---- 從一段文字裡找出股票（LINE 直達用）----
  //
  // 收到的是整段 LINE 訊息，不是乾淨的代號。盲目比對 2375 檔名錄會慘不忍睹，
  // 實測過：
  //   「2027 年才看得到貢獻」→ 2027 是大成鋼的代號
  //   「統一發票開獎，大同電鍋很好用，中鋼結構補強」→ 一句話裡有 3 個兩字名稱
  //      會被誤中（統一 1216、中鋼 2002、大同 2371）
  // 名錄裡有一千兩百多個兩字名稱，兩字詞在中文句子裡太容易撞到。
  //（刻意不寫精確數字：先前寫「1243 個」，2026-11-22 實算已經是 1247——
  //  上市櫃每個月都在變，寫死的數字遲早變成一句假話，而沒有任何測試會告訴我們。
  //  跟「誤中 5 檔」「剛好 2 個日期」是同一類錯誤。要精確值跑一行腳本就有。）
  //（這裡原本寫「誤中 5 檔（含台塑、台塑化）」——錯的，那兩檔不在那句話裡。
  //  用 prices.json 實算是 3 檔。數字錯了但結論不變。2026-11-15 更正。）
  //
  // 所以分兩層，信心不同、規則也不同：
  //   追蹤清單：他自己的股票，代號或完整名稱都算，兩字名稱也認。
  //   名錄：他對這些沒有立場，規則嚴格得多（見下）。
  //
  // 代號是 4–6 碼數字，可以再帶一個大寫字母。
  //
  // **為什麼是 6 而不是 5**：原本寫 `{4,5}`，而拿正式站 2386 檔名錄實測，
  // 那樣有 **60 檔永遠比對不到**——全部是六位數字的 ETF 與存託憑證，包含
  // `006208` 富邦台50（最多人持有的台股 ETF 之一）、`006205` 富邦上証、
  // `910322` 康師傅-DR。第三包的紀錄早就寫著「非 4 碼的全是 ETF，**不可以用長度
  // 過濾**」，但 5 位數的上限等於換了一種方式做長度過濾。改成 6 之後比對不到的
  // 只剩 1 檔（`2887Z1`，特別股的兩字元後綴，不值得為它再把正則變複雜）。
  //
  // 放寬不會誤判，因為命中還要同時過三道關：在名錄裡、後面不接量詞、前面不是價格詞。
  // 實測：「營收 123456 千元」→ 無、「電話 0912345678」→ 無、
  // 「編號 1006205 的案子」→ 無（7 位數字邊界不成立）、「庫存 006205 股」→ 被量詞擋掉。
  var CODE_RE = /(?:^|[^0-9A-Za-z])([0-9]{4,6}[A-Z]?)(?![0-9A-Za-z])/g;
  // 代號後面緊跟這些，代表它是年份或數量，不是股票
  var AFTER_RE = /^\s*(年|月|日|季|元|塊|點|％|%|萬|億|股|張)/;
  // 這些詞後面的數字是價格，不是代號
  var BEFORE_RE = /(目標價|股價|現價|收盤|收|漲到|跌到|來到|上看|價位|均價|成本)\s*$/;
  var MIN_DIR_NAME = 3;   // 名錄的名稱至少三個字才採信

  // 追蹤清單的「代號」比對也要避開年份。跟年份撞的那五檔是真的股票
  //（2024 志聯、2025 千興、2027 大成鋼、2028 威致、2030 彰源），所以一旦他追蹤了
  // 其中一檔，一句「2027 年營收會起來」就會把他篩到那一檔去。
  //
  // **不能只看第一次出現。** 一段訊息可能同時有「2027 年」與「大成鋼 2027」——
  // 只檢查 indexOf 找到的第一處，會因為前者就把後面真的命中也擋掉。
  // 所以掃過所有出現位置，任何一次通過守門就算命中。
  //
  // 刻意不套 BEFORE_RE（價格前綴）：「現價 2330」如果他追蹤 2330，他大概就是想看
  // 那一檔，擋掉反而討人厭。年份不一樣——「2027 年」真的跟那檔股票無關。
  function tickerAppears(text, t) {
    var i = text.indexOf(t);
    while (i !== -1) {
      if (!AFTER_RE.test(text.slice(i + t.length))) return true;
      i = text.indexOf(t, i + 1);
    }
    return false;
  }

  function matchTickers(text) {
    text = String(text || '');
    if (!text.trim()) return [];
    var hits = {}, order = [];

    function add(code, name, source) {
      if (hits[code]) return;
      hits[code] = true;
      order.push({ code: code, name: name, source: source });
    }

    state.stocks.forEach(function (st) {
      var t = String(st.ticker || '').trim();
      var n = String(st.name || '').trim();
      // 名稱比對刻意不套 AFTER_RE——名稱後面接「年」是正常中文（「大成鋼年營收」）。
      // 代號比對要套（見 tickerAppears 的註解）。
      if ((t && tickerAppears(text, t)) || (n && text.indexOf(n) !== -1)) {
        add(t, n, 'tracked');
      }
    });

    if (closes) {
      CODE_RE.lastIndex = 0;
      var m;
      while ((m = CODE_RE.exec(text)) !== null) {
        var code = m[1];
        var at = m.index + m[0].length - code.length;
        if (!closes[code]) continue;
        if (AFTER_RE.test(text.slice(at + code.length))) continue;
        if (BEFORE_RE.test(text.slice(0, at))) continue;
        add(code, closes[code][0], 'directory');
      }
      Object.keys(closes).forEach(function (code) {
        var n = closes[code][0];
        if (!n || n.length < MIN_DIR_NAME) return;
        if (text.indexOf(n) !== -1) add(code, n, 'directory');
      });
    }
    return order;
  }

  // ---- 手機暫存區 ----
  //
  // 手機是唯讀副本，寫進真實資料會被下一次「拉最新」整個覆蓋掉。所以在手機上
  // 臨時估的東西放這個獨立的 key，取代只換 iv-calc-v1，碰不到它。
  var INBOX_KEY = 'iv-inbox-v1';

  function inbox() {
    try {
      var raw = localStorage.getItem(INBOX_KEY);
      var a = raw ? JSON.parse(raw) : [];
      return Array.isArray(a) ? a : [];
    } catch (e) { return []; }
  }

  function addToInbox(entry) {
    var list = inbox();
    list.unshift({
      id: newId('ib_'),
      ticker: String(entry.ticker || '').trim(),
      name: String(entry.name || '').trim(),
      price: numOrNull(entry.price),
      eps: numOrNull(entry.eps),
      myCagr1_5: numOrNull(entry.myCagr1_5),
      cagr6_10: numOrNull(entry.cagr6_10),
      at: nowIso()
    });
    try { localStorage.setItem(INBOX_KEY, JSON.stringify(list.slice(0, 50))); } catch (e) {}
    return list;
  }

  function removeFromInbox(id) {
    var list = inbox().filter(function (x) { return x.id !== id; });
    try { localStorage.setItem(INBOX_KEY, JSON.stringify(list)); } catch (e) {}
    return list;
  }

  // ---- 推播通知 ----
  //
  // 架構：手機訂閱 → app 把訂閱資訊顯示出來讓他貼進 GitHub 的 repo secret →
  // Actions 每天收盤後用 VAPID 私鑰簽章送出。
  //
  // 為什麼不是原計畫寫的「訂閱資訊存進現有的 gist 讓 Actions 讀」：**手機沒有
  // token，寫不進 gist**，而訂閱偏偏只能在手機上產生。那條路根本不通。
  //
  // VAPID 公鑰也存在 DEVICE_KEY。公鑰本身不是秘密（寫死在原始碼裡也無所謂），
  // 但它必須跟 Actions 用的私鑰成對，由他自己貼比寫死好——換一組金鑰不必重新發版。
  //
  // Apple 的三條硬規則（實作必須遷就，不是可以選的）：
  //   1. 只有「加到主畫面」的 app 能用。Safari 分頁裡連 Notification 都沒有。
  //   2. 權限必須由使用者的點擊觸發，不能在背景自己跳。
  //   3. 每一則推播都必須真的顯示通知，否則權限會被撤銷（見 sw.js）。

  function pushSupported() {
    return !!(navigator.serviceWorker && window.PushManager && window.Notification
      && navigator.serviceWorker.register);
  }

  function pushPermission() {
    if (!window.Notification) return 'unsupported';
    return Notification.permission;
  }

  // base64url 的 VAPID 公鑰 → Uint8Array。
  // 先自己驗長度與第一個 byte：P-256 的未壓縮公鑰固定 65 bytes 且開頭是 0x04。
  // 不驗的話，貼錯一個字 subscribe() 只會丟一個完全看不出原因的 DOMException。
  function vapidKeyBytes(base64) {
    var s = String(base64 || '').trim();
    if (!s) return null;
    var pad = new Array((4 - s.length % 4) % 4 + 1).join('=');
    var b64 = (s + pad).replace(/-/g, '+').replace(/_/g, '/');
    var bin;
    try { bin = atob(b64); } catch (e) { return null; }
    if (bin.length !== 65 || bin.charCodeAt(0) !== 4) return null;
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  // 只留 Actions 真正需要的兩塊。expirationTime 之類的對它沒用，少貼一點少錯一點。
  function subJson(sub) {
    var j = sub.toJSON ? sub.toJSON() : sub;
    return {
      endpoint: j.endpoint,
      keys: { p256dh: (j.keys || {}).p256dh, auth: (j.keys || {}).auth }
    };
  }

  function currentPushSub() {
    if (!pushSupported()) return Promise.resolve(null);
    return navigator.serviceWorker.ready
      .then(function (reg) { return reg.pushManager.getSubscription(); })
      .catch(function () { return null; });
  }

  // 已經用「同一組」公鑰訂閱過時，subscribe() 依規格會回傳既有的訂閱；
  // 換了公鑰則丟 InvalidStateError。所以不去碰 PushSubscription.options
  // （Safari 上不一定有），直接讓它丟，丟了才退訂重訂。
  function subscribeWith(reg, key) {
    var opts = { userVisibleOnly: true, applicationServerKey: key };
    return reg.pushManager.subscribe(opts).catch(function (err) {
      if (!err || err.name !== 'InvalidStateError') throw err;
      return reg.pushManager.getSubscription().then(function (old) {
        return (old ? old.unsubscribe() : Promise.resolve()).then(function () {
          return reg.pushManager.subscribe(opts);
        });
      });
    });
  }

  // 呼叫端必須在 click handler 裡同步走到這裡，否則 iOS 不認這個手勢。
  function enablePush() {
    if (!pushSupported()) {
      return Promise.resolve({ ok: false, error:
        '這個環境沒有推播功能。iOS 只有「加到主畫面」的 app 才有，Safari 分頁沒有。' });
    }
    var key = vapidKeyBytes(deviceConfig().vapidKey);
    if (!key) {
      return Promise.resolve({ ok: false, error:
        'VAPID 公鑰沒填，或格式不對（應該是 87 個字的英數字串，開頭通常是 B）。' });
    }
    return Notification.requestPermission().then(function (p) {
      if (p !== 'granted') {
        return { ok: false, error: p === 'denied'
          ? '通知權限被拒絕了。瀏覽器不會再問第二次，要到 iOS 的「設定 → 通知 → 隱含估值」自己打開。'
          : '沒有同意通知權限。' };
      }
      // 換公鑰時 subscribeWith 會退訂重訂，endpoint 會變成另一個。先記下舊的。
      var prevEndpoint = deviceConfig().pushEndpoint;
      return navigator.serviceWorker.ready.then(function (reg) {
        return subscribeWith(reg, key);
      }).then(function (sub) {
        var j = subJson(sub);
        // endpoint 記下來，之後才比對得出「訂閱換了但他還沒重新貼」。
        var patch = { pushEndpoint: j.endpoint };
        // **endpoint 跟存的不一樣就一定要清掉 pushCopiedAt。** 不清的話 pushState()
        // 會算出「存的 endpoint === 現在的 endpoint」而回傳 'on'，畫面說「訂閱資訊
        // 也複製過了」——而 GitHub 上還是舊的 endpoint，他一則都收不到又看不到任何
        // 警告。這正是這整套偵測要防的靜默失敗，差點被自己的重新訂閱路徑繞過去。
        //
        // 刻意**不要**寫成 `prevEndpoint && j.endpoint !== prevEndpoint`：那個
        // `prevEndpoint &&` 會讓「pushCopiedAt 有值但 pushEndpoint 空著」漏掉清除
        // （markPushCopied() 在查不到訂閱時只寫 pushCopiedAt），結果一樣謊報 'on'。
        // 空字串跟任何真實 endpoint 本來就不同，而第一次訂閱時 pushCopiedAt 已經
        // 是空的，多清一次沒有副作用。
        if (j.endpoint !== prevEndpoint) patch.pushCopiedAt = '';
        setDeviceConfig(patch);
        return { ok: true, sub: j };
      });
    }).catch(function (err) {
      return { ok: false, error: '訂閱失敗：' + ((err && err.message) ? err.message : String(err)) };
    });
  }

  function disablePush() {
    return currentPushSub().then(function (sub) {
      // 本機設定一律清掉，連退訂失敗也清——不然畫面會顯示「已開啟」卻早就收不到。
      setDeviceConfig({ pushEndpoint: '', pushCopiedAt: '' });
      if (!sub) return { ok: true };
      return sub.unsubscribe().then(function () { return { ok: true }; },
        function () { return { ok: true, warn: '退訂沒成功，但本機已經關掉了。' }; });
    });
  }

  // 他按過「複製」就當成已經貼進 repo secret 了。這是個代理指標，不是事實——
  // app 沒有辦法知道 GitHub 那邊的 secret 長什麼樣。它的用途只有一個：
  // 之後偵測「endpoint 變了而他還沒重新貼」。
  function markPushCopied() {
    return currentPushSub().then(function (sub) {
      var patch = { pushCopiedAt: nowIso() };
      if (sub) patch.pushEndpoint = subJson(sub).endpoint;
      setDeviceConfig(patch);
      return true;
    });
  }

  // 給 UI 用的狀態。重點是 'changed' 與 'lost' 這兩種：**訂閱過期是靜默的**，
  // 他只會覺得「怎麼好久沒收到通知」。endpoint 跟他複製過的那一個不一樣，
  // 是這件事唯一偵測得到的地方。
  function pushState() {
    if (!pushSupported()) return Promise.resolve({ kind: 'unsupported' });
    var c = deviceConfig();
    if (pushPermission() === 'denied') return Promise.resolve({ kind: 'denied' });
    return currentPushSub().then(function (sub) {
      if (!sub) return { kind: c.pushEndpoint ? 'lost' : 'off' };
      var j = subJson(sub);
      if (!c.pushCopiedAt) return { kind: 'uncopied', sub: j };
      if (c.pushEndpoint && j.endpoint !== c.pushEndpoint) return { kind: 'changed', sub: j };
      return { kind: 'on', sub: j };
    });
  }

  // ---- 族群頁的資料（全部懶載入）----
  //
  // 五個檔案都由 GitHub Actions 產生：
  //   market.json      {asOf:{上市,上櫃}, stocks:{代號:{pe, close, eps4q, revYoY, ind, mkt}}}
  //   history.json     {dates:[...60 個交易日...], pct:{代號:[每日漲跌%...]}}
  //   indices.json     {schema:2, date:{上市,上櫃}, 上市:{ok,sectors,sectorOf},
  //                     上櫃:{同上}, twii, tpex}   ← 兩種形狀都吃，見 normIndices
  //   groups.json      {schemaVersion, groups:[{id, parent, name, members, note}]}
  //   eps-history.json {代號:{"115Q3": 累計EPS}}
  //
  // **切到族群頁才抓**：history.json 有 783KB，主 app 的開啟速度與手機的
  // 流量都不該為一個「想看才開」的頁面付代價。
  //
  // **抓不到就當沒有這個功能**，跟 prices.json 同一個原則：這是加分項不是相依項。
  // 但這一頁沒有資料就沒有內容，所以四個核心檔（market／history／indices／groups）
  // 缺任何一個就整頁顯示「資料還沒產生」，不要半套渲染。
  // eps-history 是例外：它要累積四季才有意義，缺了只是少一欄。
  var gdata = null;
  var gdataPromise = null;

  function getJson(name) {
    return fetch(name, { cache: 'no-cache' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .catch(function () { return null; });
  }

  // indices.json 有兩種形狀，**兩種都要吃**。
  //
  //   schema 2（build 28 起）：{schema:2, date:{上市,上櫃}, 上市:{ok,sectors,sectorOf},
  //                            上櫃:{...}, twii, tpex}
  //   舊的（build 27）：       {date, twii, sectors, sectorOf}   ← 只有上市
  //
  // ## 為什麼一定要相容舊的
  //
  // 正式站的 indices.json 由每日排程覆寫，跟 app 的檔案**不是同一個時間點
  // 更新**。只認新形狀的話，舊檔案會讓 `okI` 變成 false——而那不是「官方欄
  // 變空」，是**整個族群頁顯示「資料還沒產生」**。反過來（舊 app 遇到新檔案）
  // 也一樣。所以這裡把兩種都正規化成同一個內部形狀。
  // indices.json 的 date 兩種形狀都要吃：新的是 {上市,上櫃}、舊的是一個字串。
  // 一律回成陣列，沒有就是空陣列——**空陣列不可以被當成「落後」**。
  function datesOf(d) {
    if (typeof d === 'string' && d) return [d];
    if (!d || typeof d !== 'object') return [];
    return ['上市', '上櫃'].map(function (k) { return d[k]; })
      .filter(function (x) { return typeof x === 'string' && x; });
  }

  function normIndices(ix) {
    if (!ix || typeof ix !== 'object' || !ix.twii) return null;
    if (ix.schema >= 2) {
      var listed = ix['上市'], otc = ix['上櫃'];
      if (!listed || !Array.isArray(listed.sectors)) return null;
      return {
        twii: ix.twii,
        tpex: ix.tpex || null,
        // 新形狀的 date 是 {上市, 上櫃} 物件
        dates: datesOf(ix.date),
        byMkt: {
          '上市': { ok: listed.ok !== false, sectors: listed.sectors,
                    sectorOf: listed.sectorOf || {} },
          '上櫃': (otc && Array.isArray(otc.sectors))
            ? { ok: otc.ok === true, sectors: otc.sectors, sectorOf: otc.sectorOf || {} }
            : { ok: false, sectors: [], sectorOf: {} }
        }
      };
    }
    if (!Array.isArray(ix.sectors)) return null;
    return {
      twii: ix.twii,
      tpex: null,
      // 舊形狀的 date 是一個字串，不是物件
      dates: datesOf(ix.date),
      byMkt: {
        '上市': { ok: true, sectors: ix.sectors, sectorOf: ix.sectorOf || {} },
        // 舊檔案沒有上櫃的官方指數，而那是「這份檔案沒有」而不是
        // 「櫃買沒發布」——頁面要分得出來，所以 ok 是 false。
        '上櫃': { ok: false, sectors: [], sectorOf: {} }
      }
    };
  }

  function loadGroupData() {
    if (gdataPromise) return gdataPromise;
    gdataPromise = Promise.all([
      getJson('market.json'), getJson('history.json'), getJson('indices.json'),
      getJson('groups.json'), getJson('eps-history.json')
    ]).then(function (a) {
      var m = a[0], h = a[1], ix = a[2], g = a[3], eh = a[4];
      var okM = m && m.stocks && typeof m.stocks === 'object';
      var okH = h && Array.isArray(h.dates) && h.dates.length && h.pct;
      var ixn = normIndices(ix);
      var okI = !!ixn;
      var okG = g && Array.isArray(g.groups);
      if (!okM || !okH || !okI || !okG) { gdata = null; return null; }
      gdata = {
        stocks: m.stocks, asOf: m.asOf || {},
        dates: h.dates, pct: h.pct,
        twii: ixn.twii, tpex: ixn.tpex, byMkt: ixn.byMkt, ixDates: ixn.dates,
        groups: g.groups,
        eps: (eh && typeof eh === 'object' && !Array.isArray(eh)) ? eh : {}
      };
      return gdata;
    }).catch(function () { gdata = null; return null; });
    return gdataPromise;
  }

  // ---- 資料檔日期對不上（build 29）----
  //
  // 2026-12-24 的排程，build_market.py 讀櫃買產業別時連線斷在半路整支掛掉。
  // 那一步是 continue-on-error，而**實測 run 與那一步的 conclusion 都是
  // success**（真正的結果只在 steps.<id>.outcome，不會出現在任何列表上）。
  // 結果 prices.json 走到 12-24、market.json 與 indices.json 留在 12-23，
  // 兩個分頁的日期對不上，**沒有任何人會知道**。
  //
  // 重試（build 28）只擋得掉瞬斷，擋不掉這個。所以在這裡自己比對，
  // 讓它在頁面上看得見——那是唯一一定會被看到的地方。
  //
  // **只比「收盤價比族群資料新」這一個方向。** 反過來（族群比收盤新）
  // 不可能發生：build_prices 失敗會讓整個 job 失敗，後面幾步根本不會跑。
  function staleWarning() {
    if (!gdata) return null;
    // 收盤價沒載入（離線、404）就**不要亂報**——不能比的時候沉默比猜好。
    var cd = closeDates();
    if (!cd.length) return null;
    var close = cd[cd.length - 1];

    var checks = [
      { file: 'market.json', date: gdata.asOf['上市'] },
      { file: 'market.json', date: gdata.asOf['上櫃'] },
      { file: 'history.json', date: gdata.dates[gdata.dates.length - 1] }
    ];
    (gdata.ixDates || []).forEach(function (d) {
      checks.push({ file: 'indices.json', date: d });
    });

    var seen = {}, lagging = [];
    checks.forEach(function (c) {
      if (typeof c.date !== 'string' || !c.date) return;   // 缺日期≠落後
      if (c.date >= close) return;
      var k = c.file + '|' + c.date;
      if (seen[k]) return;
      seen[k] = true;
      lagging.push(c);
    });
    if (!lagging.length) return null;
    return { close: close, lagging: lagging };
  }

  // 用「某一個價 ＋ 某一個 EPS」反推市場隱含的 1-5 年成長率（build 30）。
  //
  // **一律走 valuation.js**，這個專案只能有一份 DCF。
  // 折現率與永續成長率跟著設定走，6-10 年由呼叫端給（官方那一欄用設定的
  // 預設值，使用者自己那一欄用該筆紀錄的）。
  //
  // 回 null 的情況：價 ≤ 0、EPS ≤ 0（虧損）、不是有限數、或二分法收斂到
  // 上下界（status 不是 'ok'）。**絕不會回 0、NaN 或 Infinity**——
  // 本益比 ≤ 0 相除得到無限大是這個專案的舊傷。
  //
  // ⚠️ **承重的是 `status === 'ok'` 那一層，不是下面的 `eps <= 0`。**
  // 突變測試實測：單獨拿掉 `eps <= 0` 測試照樣全綠（valuation.js 對
  // eps ≤ 0 回 cagr:null / status:'invalid'，被 status 那一關攔下來）；
  // 連 valuation.js 自己的守門一起拿掉也還是綠的（那時 status 會變成
  // 'above'，一樣不是 'ok'）。**要兩層同時破壞才會紅。**
  // 下面那個早退是看得懂的保險，不是唯一的防線——別以為刪掉它沒差。
  function impliedAtPrice(price, eps, g610) {
    if (typeof price !== 'number' || typeof eps !== 'number') return null;
    if (!isFinite(price) || !isFinite(eps) || price <= 0 || eps <= 0) return null;
    var st = state.settings;
    var res = Valuation.impliedCagr1_5(
      price, eps, (g610 || 0) / 100, st.discountRate / 100, st.perpetualGrowth / 100);
    return (res.status === 'ok' && typeof res.cagr === 'number' && isFinite(res.cagr))
      ? res.cagr * 100 : null;
  }

  function hasGroupData() { return !!gdata; }
  function groupData() { return gdata; }

  function marketOf(ticker) {
    if (!gdata) return null;
    return gdata.stocks[String(ticker || '').trim()] || null;
  }

  // 第 i 天的漲跌%。沒有這一檔、或那天沒值，回 null（不是 0）。
  // **「那天沒成交」與「那天沒漲跌」不是同一件事**，混在一起會讓等權平均失真。
  function pctAt(ticker, i) {
    if (!gdata) return null;
    var row = gdata.pct[String(ticker || '').trim()];
    if (!Array.isArray(row)) return null;
    var v = row[i];
    return (typeof v === 'number' && isFinite(v)) ? v : null;
  }

  // 等權平均。**回傳實際用到的家數**，不是名目家數——
  // 一半成員那天沒成交的話，平均值的意義完全不同，頁面要看得到這件事。
  function equalAvg(members, i) {
    var sum = 0, n = 0;
    for (var k = 0; k < members.length; k++) {
      var v = pctAt(members[k], i);
      if (v !== null) { sum += v; n += 1; }
    }
    return n ? { pct: Math.round(sum / n * 100) / 100, used: n } : { pct: null, used: 0 };
  }

  // 一檔股票從 from 到 to（含）的累積漲幅%。
  // **Π(1 + 每日漲跌%) − 1，不是頭尾收盤價相除**——除權息日會變成假跌。
  // 那天沒成交（null）視為 0%：沒有成交就沒有價格變化，這個處理是對的。
  function cumPct(ticker, from, to) {
    if (!gdata) return null;
    var row = gdata.pct[String(ticker || '').trim()];
    if (!Array.isArray(row)) return null;
    var f = 1, any = false;
    for (var i = from; i <= to && i < row.length; i++) {
      var v = row[i];
      if (typeof v === 'number' && isFinite(v)) { f *= 1 + v / 100; any = true; }
    }
    return any ? Math.round((f - 1) * 10000) / 100 : null;
  }

  // 走勢圖用的序列：從 from 起算，每一天的累積漲幅%（第一天是 0）。
  function cumSeries(ticker, from, to) {
    if (!gdata) return [];
    var row = gdata.pct[String(ticker || '').trim()];
    if (!Array.isArray(row)) return [];
    var out = [0], f = 1;
    for (var i = from + 1; i <= to && i < row.length; i++) {
      var v = row[i];
      if (typeof v === 'number' && isFinite(v)) f *= 1 + v / 100;
      out.push(Math.round((f - 1) * 10000) / 100);
    }
    return out;
  }

  // 族群的序列 ＝ 成員各自累積之後取平均（**買進後持有的等權**，
  // 也就是「期初各買一份、中間不調整」——那才是看圖的人心裡想的那個數字）。
  // 不是「每日漲跌先平均再串起來」（那是每天再平衡，結果會不一樣）。
  function groupSeries(members, from, to) {
    if (!gdata) return [];
    var cols = [];
    for (var k = 0; k < members.length; k++) {
      var s = cumSeries(members[k], from, to);
      if (s.length) cols.push(s);
    }
    if (!cols.length) return [];
    var len = 0;
    for (var c = 0; c < cols.length; c++) len = Math.max(len, cols[c].length);
    var out = [];
    for (var i = 0; i < len; i++) {
      var sum = 0, n = 0;
      for (var j = 0; j < cols.length; j++) {
        if (i < cols[j].length) { sum += cols[j][i]; n += 1; }
      }
      out.push(n ? Math.round(sum / n * 100) / 100 : null);
    }
    return out;
  }

  // 族群清單：官方產業別（兩個市場各自一條）＋ 主題族群。
  // 官方產業用 market.json 的 ind 現算，所以不必另外維護名單。
  function groupList() {
    if (!gdata) return [];
    var byInd = {};
    Object.keys(gdata.stocks).forEach(function (code) {
      var v = gdata.stocks[code];
      if (!v.ind || !v.mkt) return;
      var key = 'ind:' + v.mkt + ':' + v.ind;
      if (!byInd[key]) {
        byInd[key] = { key: key, kind: 'ind', parent: v.mkt, name: v.ind,
                       mkt: v.mkt, members: [] };
      }
      byInd[key].members.push(code);
    });
    var out = Object.keys(byInd).sort().map(function (k) { return byInd[k]; });
    gdata.groups.forEach(function (g) {
      out.push({ key: 'theme:' + g.id, kind: 'theme', parent: g.parent,
                 name: g.name, mkt: null, members: (g.members || []).slice(),
                 note: g.note || '' });
    });
    return out;
  }

  // 官方類股指數的漲跌%。上市與上櫃的產業別都有（build 28 起），
  // 主題族群沒有——那是使用者自己圈的，回 null，頁面標「—」。
  // **絕不拿自己算的等權數字冒充官方。**
  //
  // ## ⚠️ 兩個市場的對照表一定要分開查
  //
  // 25 個產業名稱兩個市場都有（半導體業、電子零組件業、生技醫療業…），
  // 而兩邊的指數完全不同。查錯市場不會報錯、不會是 null，
  // 就是靜默顯示另一個市場的數字。
  function officialPct(g) {
    if (!gdata || !g || g.kind !== 'ind') return null;
    var blk = gdata.byMkt[g.mkt];
    if (!blk || !blk.ok) return null;
    var name = blk.sectorOf[g.name];
    if (!name) return null;
    for (var i = 0; i < blk.sectors.length; i++) {
      if (blk.sectors[i].name === name) {
        var v = blk.sectors[i].chgPct;
        return (typeof v === 'number' && isFinite(v)) ? v : null;
      }
    }
    return null;
  }

  // 那一格是「—」的時候，到底是哪一種「沒有」。頁面要說得出原因，
  // 因為三種情況長得一模一樣。
  function officialWhy(g) {
    if (!gdata || !g) return 'none';
    if (g.kind !== 'ind') return 'theme';         // 主題族群：自己圈的
    var blk = gdata.byMkt[g.mkt];
    if (!blk || !blk.ok) return 'unavailable';    // 這份檔案裡沒有這個市場的
    return blk.sectorOf[g.name] ? 'ok' : 'nosector';  // 官方沒發這一類的指數
  }

  // 這個市場的官方類指數這次有沒有拿到。
  function hasOfficial(mkt) {
    return !!(gdata && gdata.byMkt[mkt] && gdata.byMkt[mkt].ok);
  }

  // 排行榜一列。i 預設是最後一天（＝最近一個交易日）。
  //
  // ## ⚠️ official 只有最後一天才有值
  //
  // indices.json 只存**當天**的類指數，沒有歷史。所以問別天的排行榜時，
  // official 必須是 null——第一版沒有這道守門，`groupRanking(0)` 的
  // equal 是第 0 天的、official 卻是今天的，兩個數字並排在同一列，
  // 看起來完全正常。頁面目前兩個呼叫點都沒帶 i，所以那是個還沒爆的雷。
  function groupRanking(i) {
    if (!gdata) return [];
    var last = gdata.dates.length - 1;
    var idx = (typeof i === 'number') ? i : last;
    var latest = idx === last;
    return groupList().map(function (g) {
      var e = equalAvg(g.members, idx);
      return { key: g.key, kind: g.kind, parent: g.parent, name: g.name,
               mkt: g.mkt, members: g.members, count: g.members.length,
               used: e.used, equal: e.pct,
               official: latest ? officialPct(g) : null,
               officialWhy: latest ? officialWhy(g) : 'notlatest' };
    });
  }

  // groups.json 裡找不到的代號（改代號或下市）。
  // **這只是頁面上標一下，不是錯誤**——寫死「某一檔一定在名錄裡」正是
  // build 25／26 讓每日排程三成的日子在失敗的那個坑。
  function unknownMembers() {
    if (!gdata) return [];
    var out = [];
    gdata.groups.forEach(function (g) {
      (g.members || []).forEach(function (c) {
        if (!gdata.stocks[c] && !closeOf(c)) out.push({ group: g.id, ticker: c });
      });
    });
    return out;
  }

  // 加權指數在 history.json 裡用的假代號。它不是股票，所以不會進任何族群
  //（groupList 只看 market.json 的 ind，而 market.json 裡沒有這個鍵）。
  var TWII_KEY = '_TWII';

  // 加權指數的每日序列。有了它，走勢圖的 benchmark 才跟別的線是同一回事
  //（區間累積漲幅）。**回補前產生的 history.json 沒有這個鍵**，
  // 那時候回空陣列，頁面就不畫它，而不是畫一個「只有今天」的假比較。
  function twiiSeries(from, to) { return cumSeries(TWII_KEY, from, to); }
  function hasTwiiSeries() {
    return !!(gdata && Array.isArray(gdata.pct[TWII_KEY]));
  }

  // 櫃買指數。上櫃的族群要比的是它，不是加權指數——兩者不是同一回事
  //（12-23 一個 −4.63%、一個 −2.16%）。
  // 跟 _TWII 一樣，history.json 裡沒有這個鍵時回空陣列、頁面不畫。
  var TPEX_KEY = '_TPEX';

  function tpexSeries(from, to) { return cumSeries(TPEX_KEY, from, to); }
  function hasTpexSeries() {
    return !!(gdata && Array.isArray(gdata.pct[TPEX_KEY]));
  }

  function latestEps(ticker) {
    if (!gdata) return null;
    var m = gdata.eps[String(ticker || '').trim()];
    if (!m) return null;
    var keys = Object.keys(m).sort();
    if (!keys.length) return null;
    var k = keys[keys.length - 1];
    return { quarter: k, eps: m[k], quarters: keys.length };
  }

  function requestPersistence() {
    if (!navigator.storage || !navigator.storage.persist) return Promise.resolve(null);
    return navigator.storage.persisted()
      .then(function (already) { return already ? true : navigator.storage.persist(); })
      .catch(function () { return null; });
  }

  function daysSinceExport() {
    if (!state.lastExportAt) return null;
    var then = new Date(state.lastExportAt).getTime();
    if (!isFinite(then)) return null;
    return Math.floor((Date.now() - then) / 86400000);
  }

  global.Store = {
    SCHEMA_VERSION: SCHEMA_VERSION,
    DEFAULT_BANDS: DEFAULT_BANDS,
    bandsError: bandsError,
    today: today,
    load: load,
    getState: getState,
    validateSettings: validateSettings,
    updateSettings: updateSettings,
    findStock: findStock,
    findByTicker: findByTicker,
    upsertStock: upsertStock,
    updateStock: updateStock,
    removeStock: removeStock,
    addRecord: addRecord,
    findRecord: findRecord,
    updateRecord: updateRecord,
    removeRecord: removeRecord,
    recordsOf: recordsOf,
    latestRecord: latestRecord,
    latestPricedRecord: latestPricedRecord,
    countOf: countOf,
    allTags: allTags,
    toggleStar: toggleStar,
    setStarNote: setStarNote,
    stockHasStar: stockHasStar,
    aiDraftOf: aiDraftOf,
    setAiDraftField: setAiDraftField,
    clearAiDraft: clearAiDraft,
    clearAllAiDrafts: clearAllAiDrafts,
    hasAiDraft: hasAiDraft,
    countAiDrafts: countAiDrafts,
    localDate: localDate,
    exportJson: exportJson,
    shareJson: shareJson,
    previewImport: previewImport,
    applyImport: applyImport,
    replacePreview: replacePreview,
    replaceAll: replaceAll,
    hasUndo: hasUndo,
    undoReplace: undoReplace,
    deviceConfig: deviceConfig,
    setDeviceConfig: setDeviceConfig,
    canPush: canPush,
    canPull: canPull,
    pushToGist: pushToGist,
    fetchFromGist: fetchFromGist,
    markPushed: markPushed,
    daysSincePush: daysSincePush,
    pushSupported: pushSupported,
    pushPermission: pushPermission,
    pushState: pushState,
    enablePush: enablePush,
    disablePush: disablePush,
    markPushCopied: markPushCopied,
    currentPushSub: currentPushSub,
    subJson: subJson,
    loadCloses: loadCloses,
    loadGroupData: loadGroupData,
    hasGroupData: hasGroupData,
    groupData: groupData,
    marketOf: marketOf,
    pctAt: pctAt,
    equalAvg: equalAvg,
    cumPct: cumPct,
    cumSeries: cumSeries,
    groupSeries: groupSeries,
    groupList: groupList,
    officialPct: officialPct,
    officialWhy: officialWhy,
    hasOfficial: hasOfficial,
    staleWarning: staleWarning,
    impliedAtPrice: impliedAtPrice,
    groupRanking: groupRanking,
    unknownMembers: unknownMembers,
    twiiSeries: twiiSeries,
    hasTwiiSeries: hasTwiiSeries,
    tpexSeries: tpexSeries,
    hasTpexSeries: hasTpexSeries,
    latestEps: latestEps,
    closeOf: closeOf,
    hasCloses: hasCloses,
    closeDates: closeDates,
    matchTickers: matchTickers,
    inbox: inbox,
    addToInbox: addToInbox,
    removeFromInbox: removeFromInbox,
    requestPersistence: requestPersistence,
    canPersist: canPersist,
    daysSinceExport: daysSinceExport
  };
})(window);
