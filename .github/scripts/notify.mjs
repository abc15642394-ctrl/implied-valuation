// 收盤通知的發送端。由 .github/workflows/prices.yml 在抓完收盤價之後呼叫。
//
//     node .github/scripts/notify.mjs --new docs/prices.json --old /tmp/prev.json
//
// 只推兩種（使用者自己選的），沒事就完全不響：
//   1. 落差跨過 ±5pp 的門檻  —— 門檻值從 docs/app.js 讀出來，不在這裡抄第二份
//   2. 電腦太久沒推上 gist   —— 手機上看到的估值已經過期了
//
// ## 這個檔案最重要的一條規則：**Actions 的 log 是公開的**
//
// 這個 repo 是公開的，workflow 的 log 任何人都看得到。而通知內容裡有他的股票代號
// 與落差數字——**那就是他的估值**，整個 gist 走 secret 就是為了不公開它。
// 所以這裡**只准印筆數與固定字串**，絕對不准印代號、名稱、落差值或訊息內文。
// 連例外訊息都要攔：fetch 失敗的 message 可能帶著含 gist id 的網址。
//
// ## 為什麼拆成 decide() 與 main()
//
// 沿用 build_prices.py 已經驗證有效的結構（它把 build(sources) 拆出來就是為了可測）。
// decide() 是純函式：不碰網路、不碰 secret、不印任何東西。所以本機餵假資料就能
// 驗完所有判斷邏輯，**不需要任何 dry-run 旗標**——也就沒有「不小心把內文印進
// 公開 log」這個風險存在的空間。

import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

// 電腦幾天沒推上 gist 就提醒。跟 app.js 的 BACKUP_NUDGE_DAYS 同一個數字，
// 意思也一樣：超過一週沒推，手機上那份就該被懷疑了。
export const STALE_PUSH_DAYS = 7;

// 一則通知塞不下太多檔，列到第三檔就改成「等 N 檔」。
const MAX_LISTED = 3;

// ---- 把 app 的數學原封不動載進來 ----
//
// 絕對不要在這裡重寫二分搜尋。通知說的落差必須跟他畫面上看到的是同一個數字，
// 而兩份實作遲早會因為某個邊界條件而分歧——那時候他會更不信任哪一邊都說不清。
export function loadValuation() {
  const ctx = { window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, 'docs/valuation.js'), 'utf8'), ctx);
  return ctx.window.Valuation;
}

// 門檻值從 app.js 讀出來，不在這裡抄一份常數。抄了就會有一天畫面說紅燈、
// 通知說沒事——而那種不一致幾乎不可能被發現。
export function loadThresholds(appSource) {
  const src = appSource !== undefined
    ? appSource
    : fs.readFileSync(path.join(ROOT, 'docs/app.js'), 'utf8');
  const good = src.match(/var\s+GAP_GOOD\s*=\s*(-?[\d.]+)\s*;/);
  const bad = src.match(/var\s+GAP_BAD\s*=\s*(-?[\d.]+)\s*;/);
  if (good && bad) {
    return { good: parseFloat(good[1]), bad: parseFloat(bad[1]), fromSource: true };
  }
  return { good: -5, bad: 5, fromSource: false };
}

// ---- secret 的讀取 ----
//
// 五個 secret 一律去頭尾空白。貼進 GitHub 的欄位時多一個空白或換行是最常見的失誤，
// 而尾端一個換行會讓網址變成 `.../gists/abc123%0A`——**必定 404，而且看起來跟
// 「id 打錯」一模一樣**。2026-11-16 到 11-20 五次執行全部靜默跳過就是這樣來的。
// app 那一邊早就有這道紀律（`store.js` 的 deviceConfig 讀與寫都 trim），發送端漏了。
//
// VAPID 的兩把更不能漏：它們不在 try 裡，`setVapidDetails()` 丟出來會被最外層
// catch 接走，印一句「通知腳本出錯」然後 exit 1——每日的 job 會紅，而信上看不出原因。
//
// 抽成純函式是為了可測（沿用這個檔案自己 decide() 的做法）。
export const SECRET_KEYS = ['GIST_ID', 'VAPID_PUBLIC_KEY', 'VAPID_PRIVATE_KEY',
  'VAPID_SUBJECT', 'PUSH_SUB'];

export function readSecrets(env) {
  const src = env || {};
  const out = {};
  for (const k of SECRET_KEYS) {
    out[k] = typeof src[k] === 'string' ? src[k].trim() : '';
  }
  return out;
}

// ---- 純邏輯 ----

function num(v, fallback) {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : fallback;
}

// 跟 store.js 的 readSettings 一致，包含「折現率不大於永續成長率就整組退回 10/2」
// 那條保險——不然 DCF 會算出無限大或負數。
export function readSettings(state) {
  const s = (state && state.settings) || {};
  const out = {
    discountRate: num(s.discountRate, 10),
    perpetualGrowth: num(s.perpetualGrowth, 2),
    defaultCagr6_10: num(s.defaultCagr6_10, 5)
  };
  if (!(out.discountRate > out.perpetualGrowth)) {
    out.discountRate = 10;
    out.perpetualGrowth = 2;
  }
  return out;
}

// 排序方式必須跟 store.js 的 recordsOf 一致：date 新→舊，同一天再比 createdAt。
// 不一致的話，同一天估過兩次的那些檔會拿到不同的「最新一筆」，
// 通知算出來的落差就跟畫面不一樣。
export function latestRecord(records, stockId) {
  let best = null;
  for (const r of records) {
    if (!r || r.stockId !== stockId) continue;
    if (!best) { best = r; continue; }
    const d = String(r.date || '');
    const bd = String(best.date || '');
    if (d > bd || (d === bd && String(r.createdAt || '') > String(best.createdAt || ''))) {
      best = r;
    }
  }
  return best;
}

// 落差＝市場隱含 − 我估。跟 app.js 的 computeRecord 同一條式子。
// 算不出來（股價超出可反推範圍、EPS ≤ 0）回 null，**不可以當成 0**。
export function gapAt(V, rec, settings, price) {
  if (!(price > 0)) return null;
  if (!(rec.eps > 0)) return null;
  if (rec.myCagr1_5 === null || rec.myCagr1_5 === undefined
      || !Number.isFinite(rec.myCagr1_5)) return null;
  const g610 = num(rec.cagr6_10, settings.defaultCagr6_10) / 100;
  const res = V.impliedCagr1_5(price, rec.eps, g610,
    settings.discountRate / 100, settings.perpetualGrowth / 100);
  if (res.status !== 'ok') return null;
  return res.cagr * 100 - rec.myCagr1_5;
}

export function bandOf(gap, th) {
  if (gap === null) return null;
  if (gap <= th.good) return 'good';
  if (gap >= th.bad) return 'bad';
  return 'mid';
}

const BAND_NAME = { good: '低估', mid: '中間', bad: '市場更樂觀' };

function priceOf(prices, ticker) {
  const row = prices && prices[ticker];
  if (!Array.isArray(row)) return null;
  const p = parseFloat(row[1]);
  return p > 0 ? { name: String(row[0] || ''), price: p, date: String(row[2] || '') } : null;
}

export function daysSince(iso, now) {
  if (typeof iso !== 'string' || !iso) return null;
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return null;
  return Math.floor((now - t) / 86400000);
}

// 電腦太久沒推：第 7 天響一次，之後每 7 天一次。
// 刻意不是「超過 7 天就天天響」——那會變成他每天都要忽略的雜訊，
// 而雜訊會連帶讓他忽略真正要看的那一種。
export function staleDue(days) {
  return days !== null && days >= STALE_PUSH_DAYS
    && (days - STALE_PUSH_DAYS) % 7 === 0;
}

// ---- 「太久沒推」只由固定的一槽送 ----
//
// ## 為什麼需要這個
//
// build 29 把排程從一天一槽改成三槽（因為 GitHub 會整天不觸發，見 prices.yml）。
// 而 `daysSince` 算的是**滾動 24 小時**，不是日曆天——所以同一天的兩槽
// 有可能落在同一個 `days` 值裡。實測（lastPushAt = 2026-12-22T10:00Z）：
//
//     台北 16:29（槽1）→ days=6 → 不響
//     台北 20:43（槽2）→ days=7 → **響**
//     台北 00:11（槽3）→ days=7 → **響**
//
// `tag: 'iv-stale'` 會讓手機上只留一則（後到的取代前一則），**但會震兩次**。
// 落差那一種不會重複，因為它比的是「上一次 commit 的 prices.json → 這一次」，
// 第一槽寫檔之後第二槽的 old 就等於 new，自然算不出跨門檻。只有這一種會。
//
// ## 為什麼是第二槽
//
// **不是第一槽**：台北 16:29 是最早的，最可能遇到兩個市場的收盤日期還沒對齊
// （`build_prices.py` 的 `NotReadyYet`）→ `ready=false` → 連通知這一步都被
// workflow 的 `if:` 跳過，提醒會整週不見。
// **不是第三槽**：台北 00:11 準點的話是半夜。
// 第二槽台北 20:43，兩個市場早就都發布了，準點的話是晚上。
//
// ## 代價，講清楚
//
// 這一槽被 GitHub 丟掉的那一週（實測整天不觸發的機率不低）**就不會提醒**，
// 要等下一個 7 天。拿「偶爾晚一週」換「不會重複震」。
// 沒有不花代價的解法：要真正做到「一天只響一次」需要一份狀態檔，而唯一能寫的
// 地方是他那份 secret gist——那會跟他自己的推送打架，絕對不划算。
export const STALE_SLOT = '43 12 * * 1-5';   // UTC → 台北 20:43

// 把「現在」錨到**這一槽原本該跑的時刻**，而不是它實際跑起來的時刻。
//
// ## 為什麼光是指定一槽還不夠
//
// `daysSince` 是 (now − lastPushAt) / 24h 取整，而排程的誤點在 2.1～21.4 小時
// 之間跳（29 次實測）。同一個 cron 連兩天的實際執行時刻因此可以只差 4.7 小時
// ——**遠小於 24 小時，所以兩次落在同一個 days 值裡，那一則就送兩次**。
//
// 這不是 build 29 的三槽造成的。實際發生過，那時還是單一 cron：
//     run 50882269165  2026-12-21T19:36:36Z  → 送 1 則（stale）
//     run 51121012559  2026-12-22T17:18:26Z  → 送 1 則（stale）  ← 相隔 21.7 小時
//
// ## 錨定之後
//
// 每一次執行都算回「自己那一天的 12:43 UTC」，所以連續兩次的差必定是
// 24 小時的整數倍，**不可能再落在同一個 days**。誤點多久都一樣。
//   2026-12-21T19:36（誤點 6.9h）→ 錨 2026-12-21T12:43
//   2026-12-22T17:18（誤點 4.6h）→ 錨 2026-12-22T12:43
//   2026-12-23T09:00（誤點 20.3h，還是 12-22 那一槽）→ 錨 2026-12-22T12:43
//
// 只有誤點超過 24 小時才可能兩次錨到同一天，而 GitHub 是直接丟掉而不是
// 延後那麼久（實測最久 21.4 小時）。
//
// 認不得的 cron（或手動觸發的空字串）直接回 now——那些情況本來就不送 stale，
// 錨不錨都不影響結果，但不可以在這裡丟例外而讓整個通知腳本掛掉。
export function slotAnchor(nowMs, cron) {
  const m = /^\s*(\d{1,2})\s+(\d{1,2})\s/.exec(typeof cron === 'string' ? cron : '');
  if (!m) return nowMs;
  const min = Number(m[1]);
  const hour = Number(m[2]);
  if (!(min >= 0 && min < 60 && hour >= 0 && hour < 24)) return nowMs;
  const d = new Date(nowMs);
  if (!Number.isFinite(d.getTime())) return nowMs;
  const a = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), hour, min, 0, 0);
  return a <= nowMs ? a : a - 86400000;
}

// ⚠️ **這個字串必須跟 prices.yml 裡的某一個 cron 逐字相同。**
// 不同的話提醒會**完全不響，而且沒有任何地方看得出來**——正好是 build 29 要修的
// 那種默默失敗。`test_notify.mjs` 會讀 workflow 驗這件事，不要只靠這行註解。
//
// 手動觸發（workflow_dispatch）時 `github.event.schedule` 是空的 → 不送。
// 手動跑通常是補資料或驗 CI，不該因此去震他的手機（2026-12-29 驗 build 29 時
// 就這樣送出了一則）。要測通知有「送一則測試通知」那個選項，走 forceTest。
export function staleSlotOk(slot) {
  return typeof slot === 'string' && slot.trim() === STALE_SLOT;
}

/**
 * 純函式：決定要送哪些通知。不碰網路、不碰 secret、不印任何東西。
 *
 * 落差的基準刻意是「前一次收盤 → 這一次收盤」，不是他的 currentPrice：
 *   (a) 他選的是「跨過門檻」，那本質上是價格事件；
 *   (b) 用 currentPrice 當基準的話，他不按「帶入」就會天天收到同一則；
 *   (c) 不需要任何狀態檔，所以不必把他的估值 commit 進這個公開 repo。
 */
export function decide({ V, th, state, oldPrices, newPrices, now, forceTest, slot }) {
  const out = [];

  if (forceTest) {
    out.push({
      kind: 'test',
      tag: 'iv-test',
      title: '測試通知',
      body: '收到這則就表示整條路都通了：Actions → Apple → 這支手機。'
    });
  }

  const settings = readSettings(state);
  const stocks = Array.isArray(state && state.stocks) ? state.stocks : [];
  const records = Array.isArray(state && state.records) ? state.records : [];

  const crossed = [];
  for (const st of stocks) {
    if (!st || !st.ticker) continue;
    const rec = latestRecord(records, st.id);
    if (!rec) continue;

    const now_ = priceOf(newPrices, st.ticker);
    const then_ = priceOf(oldPrices, st.ticker);
    if (!now_ || !then_) continue;              // 名錄裡沒有這一檔，跳過不報錯

    const gNew = gapAt(V, rec, settings, now_.price);
    const gOld = gapAt(V, rec, settings, then_.price);
    const bNew = bandOf(gNew, th);
    const bOld = bandOf(gOld, th);
    if (!bNew || !bOld || bNew === bOld) continue;

    crossed.push({
      name: now_.name || st.name || st.ticker,
      ticker: st.ticker,
      from: bOld, to: bNew,
      gap: gNew,
      price: now_.price,
      prevPrice: then_.price,
      date: now_.date
    });
  }

  if (crossed.length) {
    // 最戲劇性的排前面：跨到 good／bad 的比跨回 mid 的值得先看。
    crossed.sort((a, b) => Math.abs(b.gap) - Math.abs(a.gap));
    const one = crossed[0];
    const pp = (g) => `${g > 0 ? '+' : ''}${g.toFixed(1)}pp`;

    // **日期要列出全部不重複的，不能拿其中一檔的套用到所有檔。**
    // 兩個交易所的日期**可能**不一樣（build 27 換掉上市的端點之後通常一樣了，
    // 但遇到某一邊停市、或某天只有一邊有資料時仍會有兩個日期）。
    // 先前這裡寫 `crossed[0].date`，而 crossed 剛剛才按 |gap| 排過序——
    // 等於隨便挑一檔的日期去標註另一個交易所的股票，那個日期是錯的。
    // app 的橫幅 renderCloseBanner() 本來就是列出全部日期（Store.closeDates()），
    // 這裡照同一個做法。
    const dates = [...new Set(crossed.map((c) => c.date).filter(Boolean))].sort();
    const dateNote = dates.length ? `（依 ${dates.join('、')} 收盤）` : '';

    let body;
    if (crossed.length === 1) {
      // 標題已經寫了名稱與分帶，內文再寫一次是廢話。改成給他標題沒有的資訊：
      // 落差數字與這一天的價格變化。
      body = `${pp(one.gap)}，${one.prevPrice} → ${one.price}${dateNote}`;
    } else {
      const listed = crossed.slice(0, MAX_LISTED).map((c) =>
        `${c.name} 轉為${BAND_NAME[c.to]} ${pp(c.gap)}`);
      const rest = crossed.length - listed.length;
      body = listed.join('、') + (rest > 0 ? `，等 ${crossed.length} 檔` : '') + dateNote;
    }

    out.push({
      kind: 'gap',
      tag: 'iv-gap',
      title: crossed.length === 1
        ? `${one.name} 落差轉為${BAND_NAME[one.to]}`
        : `${crossed.length} 檔的落差換了帶`,
      body: body
    });
  }

  // **slot 沒給就是不送。** 刻意不是「沒給就照送」：那樣的話 workflow 哪天漏掉
  // 這個環境變數，會安靜地退回成一天震兩次。寧可讓測試去鎖住 workflow 有傳。
  //
  // 天數一律從**那一槽該跑的時刻**算起，不是實際跑起來的時刻（見 slotAnchor）。
  // 兩道守門缺一不可：slot 擋「同一天的三槽」，錨定擋「同一槽連兩天」。
  const days = daysSince(state && state.lastPushAt, slotAnchor(now, slot));
  if (staleDue(days) && staleSlotOk(slot)) {
    out.push({
      kind: 'stale',
      tag: 'iv-stale',
      title: `電腦 ${days} 天沒推資料了`,
      body: '手機上的估值是那時候的。在 LINE 查到的數字，可能已經不是你最新的判斷。'
    });
  }

  return out;
}

// ---- 以下開始碰外界 ----

/**
 * 自己丟的 gist 錯誤。掛一個 `.reason` 當記號。
 *
 * 為什麼需要記號：`fetchGist` 與 `parseGistState` 丟的訊息全部是**手寫的固定字串**，
 * 而且 `testGistParseNoLeak` 用十個會洩漏的輸入證明過它們不夾帶 gist 內容——
 * 所以它們是可以印進公開 log 的。不能印的是 `fetch`／`res.json()` 丟的例外：
 * 訊息我們控制不了，可能夾帶含 gist id 的網址或內容片段。
 *
 * 先前一律只印 `e2.name`，結果五種原因（404／403／沒有檔案／不是合法 JSON／
 * schemaVersion 不對）**全部印成同一個字「Error」**，只有真的連不上才印 TypeError。
 * 等於出事的時候 log 什麼都沒說——查了一整個 session 才確定是哪一種。
 */
function gistError(reason) {
  const e = new Error(reason);
  e.name = 'GistError';
  e.reason = reason;
  return e;
}

function arg(name) {
  const i = process.argv.indexOf(name);
  return i !== -1 && process.argv[i + 1] ? process.argv[i + 1] : null;
}

function readJson(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, 'utf8')); }
  catch (e) { return fallback; }
}

// PUSH_SUB 收單一物件或陣列（將來 Mac 也能訂一份）。
function parseSubs(raw) {
  let parsed;
  try { parsed = JSON.parse(raw); } catch (e) { return []; }
  const list = Array.isArray(parsed) ? parsed : [parsed];
  return list.filter((s) => s && typeof s.endpoint === 'string' && s.keys
    && typeof s.keys.p256dh === 'string' && typeof s.keys.auth === 'string');
}

// 抓 gist。不帶 token——secret gist 允許未登入讀取（build 18 實機確認過），
// 所以手機與 Actions 都只需要 gist id。
//
// 例外一律不往外丟原訊息：它可能含有帶 gist id 的網址，而 log 是公開的。
async function fetchGist(gistId) {
  const url = `https://api.github.com/gists/${encodeURIComponent(gistId)}?_=${Date.now()}`;
  const res = await fetch(url, {
    headers: { Accept: 'application/vnd.github+json' },
    cache: 'no-store'
  });
  if (!res.ok) throw gistError(`GitHub 回應 ${res.status}`);
  const g = await res.json();
  const files = g.files || {};
  const f = files['iv-data.json'] || files[Object.keys(files)[0]];
  if (!f) throw gistError('gist 裡沒有檔案');
  let text = f.content;
  if (f.truncated && f.raw_url) {
    const r2 = await fetch(f.raw_url, { cache: 'no-store' });
    if (!r2.ok) throw gistError(`抓 gist 內容回應 ${r2.status}`);
    text = await r2.text();
  }
  return parseGistState(text);
}

/**
 * 把 gist 的內容字串轉成 state。錯誤訊息**全部由這裡控制**。
 *
 * 為什麼要單獨一支：`JSON.parse` 的錯誤訊息會夾帶輸入的前 10 個字。實測 V8 給的是
 *
 *     Unexpected token '台', "台積電 2330 我"... is not valid JSON
 *
 * 而 Actions 的 log 是公開的——一旦哪天 gist 內容不是合法 JSON（他手動貼錯、
 * 或 GitHub 回了非預期的東西），那段就會把他的估值印出去。
 * `store.js` 的 `parseGistText` 本來就是這樣處理的，這裡照同一個做法。
 */
export function parseGistState(text) {
  let state;
  try {
    state = JSON.parse(text);
  } catch (e) {
    // 刻意不帶 e.message：它含有內容片段。
    throw gistError('gist 裡的內容不是有效的 JSON');
  }
  if (!state || typeof state !== 'object' || Array.isArray(state)) {
    throw gistError('gist 裡的內容不是一個物件');
  }
  // schemaVersion **只有在它真的是數字時才印值**。
  //
  // build 24 這裡原本是 `JSON.stringify(state.schemaVersion)`，註解寫著
  // 「這是我們自己的欄位、只會是小整數」——**那是假設，不是保證**。gist 的內容是
  // 一個檔案，壞成什麼樣都有可能，而這個訊息會進公開的 Actions log。實測：
  //   schemaVersion: "台積電 2330 我估 18.5%"  → 整串印出去
  //   schemaVersion: { note: "富喬 1815 …" }    → 整個物件印出去
  // 這跟當初要修的 `e2.message` 完全是同一類錯誤：假設某個值安全就直接印。
  // 不是數字就只印型別，看的人仍然知道「版本號長得不對」，而且洩漏不了東西。
  if (state.schemaVersion !== 2) {
    var v = state.schemaVersion;
    var shown = (typeof v === 'number' || v === null || v === undefined)
      ? String(v) : typeof v;
    throw gistError('gist 裡的 schemaVersion 是 ' + shown + '，不是 2');
  }
  return state;
}

async function main() {
  // 一律走 readSecrets：它會去頭尾空白。直接讀 process.env 的話，貼進 GitHub 時
  // 多的那一個換行會一路帶到網址裡（見 readSecrets 的註解）。
  const sec = readSecrets(process.env);
  const missing = SECRET_KEYS.filter((k) => !sec[k]);
  if (missing.length) {
    // 通知沒設好，不能讓每日收盤價的 job 跟著失敗——那是比通知重要的產出。
    console.log(`通知沒設定（缺 ${missing.length} 個 secret），跳過。`);
    return 0;
  }

  const subs = parseSubs(sec.PUSH_SUB);
  if (!subs.length) {
    console.log('PUSH_SUB 解不出有效的訂閱（要有 endpoint 與 keys.p256dh／keys.auth），跳過。');
    return 0;
  }

  const newPrices = readJson(arg('--new') || path.join(ROOT, 'docs/prices.json'), null);
  const oldPrices = readJson(arg('--old') || '', {});
  if (!newPrices) {
    console.log('讀不到這一次的 prices.json，跳過。');
    return 0;
  }

  const th = loadThresholds();
  if (!th.fromSource) {
    console.log('⚠️ 從 docs/app.js 讀不到 GAP_GOOD／GAP_BAD，改用預設 ±5。請檢查常數名稱有沒有被改掉。');
  }

  // **forceTest 必須在抓 gist 之前算出來。** 「送一則測試通知」驗的是
  // Actions → Apple → 手機這一段，跟 gist 一點關係都沒有；先前它排在抓 gist 之後，
  // 所以 gist 一失敗就 return 0，**最需要用它來分辨問題的時候反而送不出去**。
  // 2026-11-16 那次手動測試加上四次排程全部靜默，就是這個順序造成的。
  const forceTest = String(process.env.FORCE_TEST || '').trim().toLowerCase() === 'true';

  // 這一槽是哪一個 cron。workflow 傳 `github.event.schedule`；手動觸發時是空字串。
  const slot = String(process.env.SLOT || '').trim();

  let state = null;
  try {
    state = await fetchGist(sec.GIST_ID);
  } catch (e1) {
    // 網路抖動不值得寄一封失敗信給他。重試一次，還是不行就跳過（或只送測試通知）。
    try {
      state = await fetchGist(sec.GIST_ID);
    } catch (e2) {
      // **絕對不要印 e2.message。** 但 `.reason` 是我們自己掛的記號（見 gistError）：
      // 有它就代表這句話是我們手寫的固定字串，印出來是安全的，而且它才真的說明了
      // 是哪一種失敗。沒有 `.reason` 的是 fetch／res.json() 丟的，只印型別。
      const why = (e2 && e2.reason) ? e2.reason : `不明（${(e2 && e2.name) || '無型別'}）`;
      console.log(`抓 gist 失敗兩次（${why}），這一次拿不到你的估值。`
        + '請確認 GIST_ID 這個 secret 是對的（貼的時候尾端多一個空白或換行也會變成 404），'
        + '以及那個 gist 裡的 iv-data.json 是合法的 JSON。');
      if (!forceTest) return 0;
      console.log('不過有勾「送一則測試通知」，所以還是送一則——那一段跟 gist 無關。');
    }
  }

  const messages = decide({
    V: loadValuation(), th, state,
    oldPrices: oldPrices || {}, newPrices,
    now: Date.now(), forceTest, slot
  });

  // 從這裡開始到結束，log 只准出現數字與固定字串。
  // state 可能是 null（抓 gist 失敗但勾了測試通知），所以不能直接讀 .stocks。
  console.log(`追蹤 ${((state && state.stocks) || []).length} 檔；決定要送 ${messages.length} 則`
    + `（${messages.map((m) => m.kind).join('／') || '無'}）；訂閱 ${subs.length} 個`);

  // **這一行是刻意無條件印的。** 不重算一次條件（那會變成第二份邏輯遲早分歧），
  // 只把「這一槽是誰、哪一槽負責那則提醒」攤開來，讓「為什麼這次沒提醒」
  // 在公開 log 上看得出來。cron 字串本來就寫在公開的 workflow 裡，沒有洩漏。
  console.log(`這一槽：${slot || '手動觸發'}；「電腦太久沒推」的提醒只由 ${STALE_SLOT} 那一槽送`);

  if (!messages.length) return 0;

  const webpush = (await import('web-push')).default;
  webpush.setVapidDetails(sec.VAPID_SUBJECT, sec.VAPID_PUBLIC_KEY, sec.VAPID_PRIVATE_KEY);

  let sent = 0;
  let dead = 0;
  let failed = 0;
  for (const sub of subs) {
    for (const m of messages) {
      const payload = JSON.stringify({ title: m.title, body: m.body, tag: m.tag, url: './' });
      try {
        await webpush.sendNotification(sub, payload);
        sent++;
      } catch (err) {
        const code = err && err.statusCode;
        if (code === 404 || code === 410) { dead++; }
        else { failed++; console.log(`  一則送失敗，HTTP ${code || '不明'}`); }
      }
    }
  }

  console.log(`送出 ${sent} 則；訂閱已失效 ${dead}；其他失敗 ${failed}`);

  if (dead) {
    // 這個他必須知道，所以讓 job 失敗、GitHub 寄信。
    // 訂閱失效是靜默的，不報的話他只會覺得「怎麼好久沒通知」。
    console.log('有訂閱已經失效（404／410）。到 app 的「同步 → 收盤通知設定」'
      + '重新按「開啟通知」，再把新的訂閱資訊貼回 PUSH_SUB。');
    return 1;
  }
  if (failed && !sent) return 1;
  return 0;
}

// 直接執行時才跑 main，被 import 當模組時不跑（測試要用那些純函式）。
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      // 例外訊息可能帶著含 gist id 的網址，而 log 是公開的，所以只印類型。
      console.log(`通知腳本出錯：${err && err.name ? err.name : '不明錯誤'}`);
      process.exit(1);
    });
}
