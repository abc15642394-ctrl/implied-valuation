// 族群頁資料層的回歸測試。用 node 直接跑，不裝任何東西：
//
//     node .github/scripts/test_groups.mjs
//
// 跟 test_store.mjs 同一套紀律：vm.runInNewContext 自己給 globals、
// store.js 原封不動載入、測的是上線的那一份。
//
// 鎖的是六件「會安靜算錯」的事：
//
//   1. 「那天沒成交」與「那天沒漲跌」不是同一件事。混在一起會讓等權平均失真。
//   2. 等權平均要回報**實際用到的家數**——一半成員沒成交時，平均值的意義完全不同。
//   3. 區間漲幅要 Π(1 + 每日漲跌%) − 1，**不可以拿頭尾收盤價相除**（除權息會變假跌）。
//   4. 族群的線 ＝ 成員各自累積之後取平均（買進後持有），
//      **不是**每日漲跌先平均再串起來（每天再平衡）——兩者結果不一樣。
//   5. 官方類指數**只有上市的產業別有**。上櫃與主題族群要回 null，
//      絕不拿自己算的等權數字冒充官方。
//   6. groups.json 裡有找不到的代號時要標出來，**而不是丟錯或讓測試紅**
//      ——寫死「某一檔一定在名錄裡」正是讓每日排程三成的日子在失敗的那個坑。

import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

let passed = 0;
const failures = [];

function ok(name, cond, detail) {
  if (cond) { passed++; return true; }
  failures.push(detail ? `${name}\n       ${detail}` : name);
  return false;
}

function eq(name, got, want) {
  const g = JSON.stringify(got), w = JSON.stringify(want);
  return ok(name, g === w, `得到 ${g}\n       應為 ${w}`);
}

function near(name, got, want, tol = 0.011) {
  return ok(name, typeof got === 'number' && Math.abs(got - want) <= tol,
    `得到 ${got}\n       應為 ${want} ±${tol}`);
}

// ---- 假資料 ----
//
// 三個交易日、五檔股票。刻意安排的幾件事：
//   2330 上市半導體；1815 上櫃電子零組件（官方沒有上櫃類指數）
//   5555 第二天沒成交（null）——用來分辨 null 與 0
//   7777 在 groups.json 裡但不在名錄裡——用來測「標出來而不是丟錯」
const DATES = ['2026-12-18', '2026-12-21', '2026-12-22'];

function files(over = {}) {
  const base = {
    'market.json': {
      asOf: { 上市: '2026-12-22', 上櫃: '2026-12-22' },
      stocks: {
        '2330': { pe: 21.83, close: 2145, eps4q: 98.26, revYoY: 63.5, ind: '半導體業', mkt: '上市' },
        '2454': { pe: 60, close: 3730, eps4q: 62.17, revYoY: 52.4, ind: '半導體業', mkt: '上市' },
        '1815': { pe: 23.56, close: 96.6, eps4q: 4.1, revYoY: 88.9, ind: '電子零組件業', mkt: '上櫃' },
        '5555': { pe: null, close: 50, eps4q: null, revYoY: null, ind: '電子零組件業', mkt: '上櫃' },
        '00400A': { pe: null, close: 10.65, eps4q: null, revYoY: null, ind: null, mkt: null }
      }
    },
    'history.json': {
      dates: DATES,
      pct: {
        '2330': [1.0, 2.0, -2.28],
        '2454': [-1.0, 50.0, 50.0],
        '1815': [0.5, -50.0, -50.0],
        '5555': [2.0, null, 0.0],
        '00400A': [0.1, 0.2, -2.98],
        // 加權指數。**它跟股票存在同一份檔案裡**，所以 benchmark 跟別條線
        // 畫的是同一種東西（區間累積漲幅），不是「今天漲跌%」。
        '_TWII': [0.3, -1.0, -2.16],
        // 櫃買指數。上櫃的族群要比的是它，不是加權指數。
        '_TPEX': [-0.5, 1.5, -4.63]
      }
    },
    // schema 2：每個市場各一份類指數。
    //
    // ⚠️ **兩個市場刻意都有「電子零組件業」，而且數字不同**（上市 −5.08、
    // 上櫃 +1.23）。真實資料裡有 25 個產業名稱兩邊都有，共用一張對照表的話
    // 823 檔股票會靜默讀到另一個市場的數字——不報錯、不是 null。
    // 這份假資料就是為了讓那種錯誤一定會被抓到。
    'indices.json': {
      schema: 2,
      date: { 上市: '2026-12-22', 上櫃: '2026-12-22' },
      twii: { name: '發行量加權股價指數', close: 38667.49, chgPct: -2.16 },
      tpex: { name: '櫃買指數', close: 289.94, chgPct: -4.63 },
      上市: {
        ok: true,
        sectors: [
          { name: '半導體類指數', close: 1000, chgPct: -3.1 },
          { name: '電子零組件類指數', close: 500, chgPct: -5.08 },
          { name: '運動休閒類指數', close: 51.27, chgPct: null }
        ],
        sectorOf: { 半導體業: '半導體類指數', 電子零組件業: '電子零組件類指數',
          運動休閒: '運動休閒類指數' }
      },
      上櫃: {
        ok: true,
        sectors: [
          { name: '電子零組件業', close: 120, chgPct: 1.23 },
          { name: '生技醫療', close: 90, chgPct: null }
        ],
        sectorOf: { 電子零組件業: '電子零組件業', 生技醫療業: '生技醫療' }
      }
    },
    'groups.json': {
      schemaVersion: 1,
      groups: [
        { id: 'ai', parent: 'AI 伺服器', name: '散熱', members: ['2330', '2454'], note: '' },
        { id: 'ghost', parent: '測試', name: '含不存在的代號', members: ['1815', '7777'], note: '' }
      ]
    },
    'eps-history.json': { '2330': { '115Q3': 78.75 }, '1815': { '115Q2': 2.0, '115Q3': 3.41 } },
    // 收盤價。staleWarning() 拿它跟族群四個日期比。
    'prices.json': {
      '2330': ['台積電', 2145, '2026-12-22'],
      '1815': ['富喬', 96.6, '2026-12-22']
    }
  };
  Object.keys(over).forEach((k) => { base[k] = over[k]; });
  return base;
}

// build 27 的舊形狀：只有上市、一層結構。正式站的 indices.json 由每日排程
// 覆寫，跟 app 的檔案不是同一個時間點更新，所以**這份一定要還能用**。
const OLD_INDICES = {
  date: '2026-12-22',
  twii: { name: '發行量加權股價指數', close: 38667.49, chgPct: -2.16 },
  sectors: [
    { name: '半導體類指數', close: 1000, chgPct: -3.1 },
    { name: '電子零組件類指數', close: 500, chgPct: -5.08 }
  ],
  sectorOf: { 半導體業: '半導體類指數', 電子零組件業: '電子零組件類指數' }
};

function loadStore(fileMap) {
  const localStorage = (() => {
    const data = {};
    return { data, getItem: (k) => (k in data ? data[k] : null),
      setItem: (k, v) => { data[k] = String(v); }, removeItem: (k) => { delete data[k]; } };
  })();
  const ctx = {
    window: {}, localStorage, console, JSON, Date, Math, Array, Object, String,
    parseFloat, parseInt, isFinite, navigator: {}, Promise,
    fetch: (name) => {
      const v = fileMap[name];
      if (v === undefined) return Promise.resolve({ ok: false, status: 404 });
      if (v === null) return Promise.resolve({ ok: false, status: 404 });
      return Promise.resolve({ ok: true, json: () => Promise.resolve(v) });
    }
  };
  vm.runInNewContext(read('docs/valuation.js'), ctx);
  ctx.Valuation = ctx.window.Valuation;
  vm.runInNewContext(read('docs/store.js'), ctx);
  return ctx.window.Store;
}

function withData(over = {}) {
  const S = loadStore(files(over));
  S.load();
  return S.loadGroupData().then(() => S);
}

// staleWarning() 要同時有收盤價與族群資料才比得出來。
async function withCloses(over = {}) {
  const S = loadStore(files(over));
  S.load();
  await S.loadCloses();
  await S.loadGroupData();
  return S;
}

// 把 prices.json 整份換成另一天
function pricesAt(date) {
  return { '2330': ['台積電', 2145, date], '1815': ['富喬', 96.6, date] };
}

// ---- 1. 載入：四個核心檔缺一個就不半套渲染 ----

async function testLoad() {
  const S = await withData();
  ok('四個核心檔都在 → 有資料', S.hasGroupData());
  eq('基準日讀得到', S.groupData().asOf, { 上市: '2026-12-22', 上櫃: '2026-12-22' });
  eq('交易日讀得到', S.groupData().dates, DATES);

  for (const missing of ['market.json', 'history.json', 'indices.json', 'groups.json']) {
    const s2 = await withData({ [missing]: null });
    ok(`缺 ${missing} → 整頁當作沒有資料（不半套渲染）`, !s2.hasGroupData());
  }
  // eps-history 是例外：缺了只是少一欄
  const s3 = await withData({ 'eps-history.json': null });
  ok('缺 eps-history.json → 其他照常（只是少一欄）', s3.hasGroupData());
  eq('缺 eps-history 時 latestEps 回 null', s3.latestEps('2330'), null);

  // 形狀壞掉也要當作沒有，不可以半信半疑地渲染
  const s4 = await withData({ 'history.json': { dates: [], pct: {} } });
  ok('history 沒有任何交易日 → 當作沒有資料', !s4.hasGroupData());
  const s5 = await withData({ 'market.json': { asOf: {} } });
  ok('market 少了 stocks → 當作沒有資料', !s5.hasGroupData());
}

// ---- 2. null 不是 0 ----

async function testPctAt() {
  const S = await withData();
  eq('2330 第三天的漲跌%', S.pctAt('2330', 2), -2.28);
  eq('5555 第三天真的是 0%', S.pctAt('5555', 2), 0);
  eq('5555 第二天沒成交 → null（不是 0）', S.pctAt('5555', 1), null);
  eq('不存在的代號 → null', S.pctAt('9999', 0), null);
  eq('超出範圍的日子 → null', S.pctAt('2330', 99), null);
}

// ---- 3. 等權平均要回報實際用到的家數 ----

async function testEqualAvg() {
  const S = await withData();
  const a = S.equalAvg(['2330', '2454'], 2);
  near('兩檔都有值 → (−2.28 + 50) / 2', a.pct, 23.86);
  eq('用到 2 家', a.used, 2);

  // **這一條是重點**：一半成員沒成交時，平均值的意義完全不同
  const b = S.equalAvg(['1815', '5555'], 1);
  eq('5555 第二天沒成交 → 只拿 1815 算', b.pct, -50);
  eq('所以實際用到的只有 1 家，不是 2 家', b.used, 1);

  const c = S.equalAvg(['9999', '8888'], 0);
  eq('一家都沒有值 → pct 是 null（不是 0）', c.pct, null);
  eq('用到 0 家', c.used, 0);
}

// ---- 4. 區間漲幅要串起來 ----

async function testCum() {
  const S = await withData();
  // 2330：1.0% → 2.0% → −2.28%
  near('三天串起來', S.cumPct('2330', 0, 2),
    (1.01 * 1.02 * (1 - 0.0228) - 1) * 100);
  near('只取第二、三天', S.cumPct('2330', 1, 2), (1.02 * (1 - 0.0228) - 1) * 100);
  eq('不存在的代號 → null', S.cumPct('9999', 0, 2), null);

  const s = S.cumSeries('2330', 0, 2);
  eq('序列長度 ＝ 天數', s.length, 3);
  eq('第一天一律是 0（以區間起點為基準）', s[0], 0);
  near('第二天', s[1], 2.0);
  near('第三天', s[2], (1.02 * (1 - 0.0228) - 1) * 100);

  // 沒成交的那天視為 0%：序列不可以斷，也不可以跳掉一天
  const s2 = S.cumSeries('5555', 0, 2);
  eq('有 null 的序列長度仍然 ＝ 天數', s2.length, 3);
  eq('null 那天視為 0%，不是斷點', s2[1], 0);
}

// ---- 5. 族群的線是「買進後持有」，不是「每天再平衡」 ----

async function testGroupSeries() {
  const S = await withData();
  // 2454：+50% → +50%  ＝ 累積 +125%
  // 1815：−50% → −50%  ＝ 累積 −75%
  // 各自累積後取平均 ＝ (+125 − 75) / 2 ＝ **+25%**
  // 每日漲跌先平均再串 ＝ 0% × 0% ＝ **0%**  ← 不一樣，所以這條測得出差別
  const g = S.groupSeries(['2454', '1815'], 0, 2);
  eq('序列長度 ＝ 天數', g.length, 3);
  eq('第一天是 0', g[0], 0);
  near('第二天 ＝ (+50 − 50) / 2', g[1], 0);
  near('第三天 ＝ (+125 − 75) / 2 ＝ +25（買進後持有）', g[2], 25);
  ok('而不是 0（那是每天再平衡的結果）', Math.abs(g[2]) > 1, `得到 ${g[2]}`);

  eq('成員全都不存在 → 空序列', S.groupSeries(['9999'], 0, 2), []);
}

// ---- 6. 官方類指數只有上市的產業別有 ----

async function testOfficial() {
  const S = await withData();
  const list = S.groupList();
  const find = (k) => list.filter((g) => g.key === k)[0] || null;

  eq('上市半導體業的官方漲跌%', S.officialPct(find('ind:上市:半導體業')), -3.1);
  // build 28 起上櫃也有官方類指數了。**這一條是相撞的守門**：
  // 兩個市場都有「電子零組件業」，上市是 −5.08、上櫃是 +1.23。
  // 查錯市場不會報錯、不會是 null，就是顯示另一個市場的數字。
  eq('**上櫃的電子零組件業拿到上櫃自己的 +1.23**',
    S.officialPct(find('ind:上櫃:電子零組件業')), 1.23);
  ok('**而且絕對不是上市的 −5.08**',
    S.officialPct(find('ind:上櫃:電子零組件業')) !== -5.08);
  eq('同一個名字、問上市 → 拿到上市自己的 −5.08',
    S.officialPct({ kind: 'ind', mkt: '上市', name: '電子零組件業' }), -5.08);
  eq('**主題族群沒有官方指數 → null**', S.officialPct(find('theme:ai')), null);
  // 主題族群就算自稱上市、名字剛好撞到某個產業，也不可以拿到官方數字
  //（第一版只靠 mkt 那道擋，kind 那道其實沒被測到）
  eq('**自稱上市、名字撞到產業的主題族群 → 仍然是 null**',
    S.officialPct({ kind: 'theme', mkt: '上市', name: '半導體業' }), null);
  eq('對照表裡沒有的產業 → null', S.officialPct({ kind: 'ind', mkt: '上市', name: '存託憑證' }), null);
  // 類指數的 chgPct 是 null（當天是 '--'）時也要回 null，不可以回 0
  // 運動休閒類指數當天的漲跌% 是 '--'（build_market 保留了這一檔、chgPct 設 null）。
  // 這裡要回 null 讓頁面標「—」，**回 0 會變成「今天平盤」的假訊息**。
  eq('官方那一格是 null 時回 null，不是 0',
    S.officialPct({ kind: 'ind', mkt: '上市', name: '運動休閒' }), null);
}

// ---- 7. 族群清單與排行榜 ----

async function testList() {
  const S = await withData();
  const list = S.groupList();
  const keys = list.map((g) => g.key);
  ok('上市半導體業自成一條', keys.indexOf('ind:上市:半導體業') !== -1);
  ok('**上櫃電子零組件業是另一條**（兩個市場分開）',
    keys.indexOf('ind:上櫃:電子零組件業') !== -1);
  ok('主題族群也在清單裡', keys.indexOf('theme:ai') !== -1);
  ok('沒有產業別的（ETF）不會自成一條',
    keys.filter((k) => k.indexOf('null') !== -1).length === 0, keys.join(','));

  const semi = list.filter((g) => g.key === 'ind:上市:半導體業')[0] || { members: [] };
  eq('上市半導體業有兩家', semi.members.slice().sort(), ['2330', '2454']);

  const rank = S.groupRanking();
  const semiRow = rank.filter((r) => r.key === 'ind:上市:半導體業')[0] || {};
  eq('排行榜：名目家數', semiRow.count, 2);
  eq('排行榜：實際用到的家數', semiRow.used, 2);
  near('排行榜：等權平均', semiRow.equal, 23.86);
  eq('排行榜：官方數字', semiRow.official, -3.1);

  const otc = rank.filter((r) => r.key === 'ind:上櫃:電子零組件業')[0] || {};
  eq('上櫃那一列的官方欄是上櫃自己的數字', otc.official, 1.23);
  ok('不是上市的 −5.08', otc.official !== -5.08);
  // 第三天 1815 是 −50、5555 是 0（真的 0%，不是沒成交）→ 平均 −25、用到 2 家
  eq('上櫃那一列仍然有等權平均', otc.equal, -25);
  eq('5555 第三天是真的 0%，所以兩家都算進去', otc.used, 2);

  const r0 = S.groupRanking(0).filter((r) => r.key === 'ind:上市:半導體業')[0] || {};
  near('指定第一天：(1.0 − 1.0) / 2', r0.equal, 0);
}

// ---- 8. 找不到的代號要標出來，不是丟錯 ----

async function testUnknown() {
  const S = await withData();
  let out;
  try { out = S.unknownMembers(); }
  catch (e) { ok('unknownMembers 不可以丟錯', false, String(e)); return; }
  eq('7777 被標出來', out, [{ group: 'ghost', ticker: '7777' }]);
  ok('在名錄裡的成員不會被誤標',
    out.filter((x) => x.ticker === '1815').length === 0);

  const rank = S.groupRanking();
  const ghost = rank.filter((r) => r.key === 'theme:ghost')[0] || {};
  eq('含不存在代號的族群仍然算得出來', ghost.count, 2);
  eq('但實際只用到 1 家', ghost.used, 1);
  eq('等權平均就是那一家的值', ghost.equal, -50);
}

// ---- 8.5 加權指數的每日序列 ----

async function testTwii() {
  const S = await withData();
  ok('有加權指數的每日序列', S.hasTwiiSeries());
  const t = S.twiiSeries(0, 2);
  eq('序列長度 ＝ 天數', t.length, 3);
  eq('第一天是 0', t[0], 0);
  near('第三天 ＝ 串起來的累積', t[2], (0.99 * (1 - 0.0216) - 1) * 100);

  // **回補前產生的 history.json 沒有 _TWII。** 那時候要回空陣列，
  // 頁面就不畫 benchmark——而不是拿「今天的漲跌%」當一個點硬湊，
  // 那會跟別條線的區間累積並排顯示，看起來像同一種東西。
  const noTwii = files();
  const pct = {};
  Object.keys(noTwii['history.json'].pct).forEach((k) => {
    if (k !== '_TWII') pct[k] = noTwii['history.json'].pct[k];
  });
  noTwii['history.json'] = { dates: DATES, pct };
  const S2 = loadStore(noTwii);
  S2.load();
  await S2.loadGroupData();
  ok('沒有 _TWII 時 hasTwiiSeries 是 false', !S2.hasTwiiSeries());
  eq('而且 twiiSeries 回空陣列', S2.twiiSeries(0, 2), []);
  ok('其他族群照常算得出來', S2.groupRanking().length > 0);

  // 加權指數不是股票，所以不可以變成一條「族群」
  const keys = S.groupList().map((g) => g.key);
  ok('_TWII 不會出現在族群清單裡',
    keys.every((k) => k.indexOf('_TWII') === -1), keys.join(','));
  eq('也不會被當成找不到的成員', S.unknownMembers().filter((x) => x.ticker === '_TWII'), []);
}

// ---- 9. 季 EPS ----

async function testEps() {
  const S = await withData();
  eq('只有一季時回那一季', S.latestEps('2330'), { quarter: '115Q3', eps: 78.75, quarters: 1 });
  eq('有兩季時回最新那季，並回報累積了幾季',
    S.latestEps('1815'), { quarter: '115Q3', eps: 3.41, quarters: 2 });
  eq('沒有資料的回 null', S.latestEps('2454'), null);
}

// ---- 10. 沒載入之前每一支都要安全 ----

async function testBeforeLoad() {
  const S = loadStore(files());
  S.load();
  ok('載入前 hasGroupData 是 false', !S.hasGroupData());
  eq('載入前 marketOf 回 null', S.marketOf('2330'), null);
  eq('載入前 pctAt 回 null', S.pctAt('2330', 0), null);
  eq('載入前 cumPct 回 null', S.cumPct('2330', 0, 2), null);
  eq('載入前 cumSeries 回空陣列', S.cumSeries('2330', 0, 2), []);
  eq('載入前 groupSeries 回空陣列', S.groupSeries(['2330'], 0, 2), []);
  eq('載入前 groupList 回空陣列', S.groupList(), []);
  eq('載入前 groupRanking 回空陣列', S.groupRanking(), []);
  eq('載入前 unknownMembers 回空陣列', S.unknownMembers(), []);
  eq('載入前 latestEps 回 null', S.latestEps('2330'), null);
  eq('載入前 twiiSeries 回空陣列', S.twiiSeries(0, 2), []);
  ok('載入前 hasTwiiSeries 是 false', !S.hasTwiiSeries());
  eq('載入前 officialPct 回 null', S.officialPct({ kind: 'ind', mkt: '上市', name: '半導體業' }), null);
  const a = S.equalAvg(['2330'], 0);
  eq('載入前 equalAvg 回 null／0 家', [a.pct, a.used], [null, 0]);
}

// ---- 11. 正式資料檔的形狀 ----

function testRealFiles() {
  const g = JSON.parse(read('docs/groups.json'));
  ok('groups.json 有 schemaVersion', g.schemaVersion === 1);
  const ids = g.groups.map((x) => x.id);
  eq('族群 id 沒有重複', ids.length - new Set(ids).size, 0);
  ok('每一條都有 parent／name／members',
    g.groups.every((x) => x.parent && x.name && Array.isArray(x.members) && x.members.length));
  ok('成員代號都是 4–6 碼',
    g.groups.every((x) => x.members.every((c) => /^[0-9]{4,6}[A-Z]?$/.test(c))),
    JSON.stringify(g.groups.flatMap((x) => x.members.filter((c) => !/^[0-9]{4,6}[A-Z]?$/.test(c)))));

  const ix = JSON.parse(read('docs/indices.json'));
  eq('indices.json 是 schema 2', ix.schema, 2);
  ok('indices.json 有加權指數', !!ix.twii && ix.twii.name === '發行量加權股價指數');
  // 降級時 tpex 是 null，那是合法的（理由同上）
  ok('indices.json 的櫃買指數欄位形狀對',
    ix.tpex === null || (!!ix.tpex && ix.tpex.name === '櫃買指數'),
    JSON.stringify(ix.tpex));
  ok('上市類指數 30 檔以上', ix['上市'].sectors.length >= 30,
    String(ix['上市'].sectors.length));
  ok('上市產業對照 30 筆以上', Object.keys(ix['上市'].sectorOf).length >= 30,
    String(Object.keys(ix['上市'].sectorOf).length));
  // ⚠️ **這裡不可以斷言 `上櫃.ok === true`。** 櫃買那支端點抓不到時，
  // 設計上就是要降級（ok:false、頁面標示「這次沒有」），而 workflow 裡
  // build_market 那一步是 continue-on-error——斷言 true 的話，一次連線失敗
  // 就會讓整個 workflow 變紅，剛好跟「降級不是失敗」的設計相反。
  // 這一段測的是**形狀對不對**，不是今天抓到了沒有。
  ok('上櫃那一塊有 ok 旗標', typeof ix['上櫃'].ok === 'boolean');
  ok('上櫃那一塊有 sectors 陣列', Array.isArray(ix['上櫃'].sectors));
  if (ix['上櫃'].ok) {
    ok('上櫃 ok 時類指數 20 檔以上', ix['上櫃'].sectors.length >= 20,
      String(ix['上櫃'].sectors.length));
    ok('上櫃 ok 時產業對照 18 筆以上', Object.keys(ix['上櫃'].sectorOf).length >= 18,
      String(Object.keys(ix['上櫃'].sectorOf).length));
  } else {
    eq('上櫃降級時 sectors 是空的（不要半套）', ix['上櫃'].sectors, []);
    eq('上櫃降級時 sectorOf 是空的', ix['上櫃'].sectorOf, {});
  }

  // **兩個市場的對照表不可以指到同一檔類指數。** 25 個產業名稱兩邊都有，
  // 共用一張表的話 823 檔股票會靜默讀到另一個市場的數字。
  const shared = Object.values(ix['上市'].sectorOf)
    .filter((v) => Object.values(ix['上櫃'].sectorOf).indexOf(v) >= 0);
  eq('兩個市場的對照表沒有任何重疊', shared, []);
  // 而且每一個對照到的名字，都要真的在自己那一塊的 sectors 裡找得到
  for (const mkt of ['上市', '上櫃']) {
    const names = ix[mkt].sectors.map((x) => x.name);
    const miss = Object.values(ix[mkt].sectorOf).filter((v) => names.indexOf(v) < 0);
    eq(`${mkt}：對照到的類指數都在自己的 sectors 裡`, miss, []);
  }
  // 漲跌% 的量級要合理：類指數單日 ±20% 以上一定是算法錯了（例如誤把點數當 %）
  for (const mkt of ['上市', '上櫃']) {
    const wild = ix[mkt].sectors
      .filter((x) => typeof x.chgPct === 'number' && Math.abs(x.chgPct) > 20)
      .map((x) => `${x.name} ${x.chgPct}`);
    eq(`${mkt}：沒有單日超過 ±20% 的類指數`, wild, []);
  }
  ok('櫃買指數的漲跌% 也在合理範圍',
    !ix.tpex || ix.tpex.chgPct === null || Math.abs(ix.tpex.chgPct) <= 20,
    JSON.stringify(ix.tpex));

  const h = JSON.parse(read('docs/history.json'));
  ok('history.json 有 30 個以上交易日', h.dates.length >= 30, String(h.dates.length));
  ok('日期由舊到新排序', h.dates.join() === h.dates.slice().sort().join());
  const lens = new Set(Object.keys(h.pct).map((c) => h.pct[c].length));
  eq('每一檔的陣列長度都一致', [...lens], [h.dates.length]);
  ok('history.json 有加權指數的序列', Array.isArray(h.pct['_TWII']));
  // **_TPEX 的長度一定要跟 dates 一樣**，否則走勢圖的 benchmark 會錯位
  // _TPEX 可以整個不存在（回補前），但**存在的話長度一定要對**，
  // 否則走勢圖的 benchmark 會錯位。
  ok('history.json 有櫃買指數的序列', Array.isArray(h.pct['_TPEX']));
  if (Array.isArray(h.pct['_TPEX'])) {
    eq('櫃買指數的序列長度 ＝ 交易日數', h.pct['_TPEX'].length, h.dates.length);
    const tpNull = h.pct['_TPEX'].filter((v) => v === null).length;
    // 抓不到的日子是 null（陣列長度仍然對齊）。偶爾一兩天可以，一半以上
    // 代表那支端點壞了，而那是安靜壞掉——benchmark 會變成斷斷續續的線。
    ok('櫃買指數沒抓到的日子不到一半', tpNull * 2 < h.dates.length,
      `${tpNull}/${h.dates.length} 天是 null`);
  }

  const m = JSON.parse(read('docs/market.json'));
  ok('market.json 有 asOf', !!m.asOf && !!m.asOf['上市']);
  const inf = Object.keys(m.stocks).filter((c) => {
    const v = m.stocks[c].eps4q;
    return v !== null && (!isFinite(v) || Number.isNaN(v));
  });
  eq('沒有任何一檔的 eps4q 是無限大或 NaN', inf, []);
  // 收盤價與本益比必須同一天來的：抽查 eps4q 真的等於 close ÷ pe
  const bad = Object.keys(m.stocks).filter((c) => {
    const v = m.stocks[c];
    if (!v.pe || !v.close || v.eps4q === null) return false;
    return Math.abs(v.close / v.pe - v.eps4q) > 0.011;
  });
  eq('每一檔的 eps4q 都等於自己那一列的 close ÷ pe', bad, []);

  // groups.json 的成員，絕大多數應該在 market.json 裡找得到。
  // **找不到不算錯**（改代號、下市），但「幾乎全部找不到」就是真的壞了。
  const members = [...new Set(g.groups.flatMap((x) => x.members))];
  const known = members.filter((c) => m.stocks[c]);
  ok(`族群成員 ${known.length}/${members.length} 在名錄裡（低於八成才算壞）`,
    known.length >= members.length * 0.8,
    JSON.stringify(members.filter((c) => !m.stocks[c])));
}


// ---- 7. indices.json 的兩種形狀（build 28）----

async function testIndicesShapes() {
  // **舊形狀一定要還能用。** 正式站的 indices.json 由每日排程覆寫，
  // 跟 app 的檔案不是同一個時間點更新。只認新形狀的話，舊檔案會讓
  // okI 變成 false——而那不是「官方欄變空」，是**整個族群頁顯示
  // 「資料還沒產生」**。反過來（舊 app 遇到新檔案）也一樣。
  const S = await withData({ 'indices.json': OLD_INDICES });
  ok('**舊形狀：整頁照常有資料（不是「資料還沒產生」）**', S.hasGroupData());
  eq('舊形狀：上市的官方數字照樣讀得到',
    S.officialPct({ kind: 'ind', mkt: '上市', name: '半導體業' }), -3.1);
  eq('舊形狀：上櫃回 null（那份檔案裡沒有）',
    S.officialPct({ kind: 'ind', mkt: '上櫃', name: '電子零組件業' }), null);
  // **而且要分得出「這份檔案沒有」與「櫃買沒發布」**
  eq('舊形狀：上櫃的原因是 unavailable，不是 nosector',
    S.officialWhy({ kind: 'ind', mkt: '上櫃', name: '電子零組件業' }), 'unavailable');
  eq('舊形狀：hasOfficial(上市) 是 true', S.hasOfficial('上市'), true);
  eq('舊形狀：hasOfficial(上櫃) 是 false', S.hasOfficial('上櫃'), false);
  eq('舊形狀：沒有櫃買指數', S.groupData().tpex, null);

  // 新形狀
  const S2 = await withData();
  eq('新形狀：hasOfficial 兩個市場都 true',
    [S2.hasOfficial('上市'), S2.hasOfficial('上櫃')], [true, true]);
  eq('新形狀：櫃買指數讀得到', S2.groupData().tpex.chgPct, -4.63);

  // ok=false 的那一塊要當成「沒有」，不是當成空的類指數清單
  const degraded = JSON.parse(JSON.stringify(files()['indices.json']));
  degraded['上櫃'] = { ok: false, sectors: [], sectorOf: {} };
  const S3 = await withData({ 'indices.json': degraded });
  ok('降級：整頁照常有資料', S3.hasGroupData());
  eq('降級：上櫃回 null',
    S3.officialPct({ kind: 'ind', mkt: '上櫃', name: '電子零組件業' }), null);
  eq('降級：原因是 unavailable', S3.officialWhy(
    { kind: 'ind', mkt: '上櫃', name: '電子零組件業' }), 'unavailable');

  // **ok 是 true 但 sectorOf 裡沒有這一類** → 那是「櫃買沒發這一類的指數」
  eq('官方沒發這一類 → 原因是 nosector',
    S2.officialWhy({ kind: 'ind', mkt: '上櫃', name: '食品工業' }), 'nosector');
  eq('主題族群 → 原因是 theme',
    S2.officialWhy({ kind: 'theme', mkt: null, name: 'AI' }), 'theme');
  eq('有數字 → 原因是 ok',
    S2.officialWhy({ kind: 'ind', mkt: '上櫃', name: '電子零組件業' }), 'ok');
  // 類指數的 chgPct 是 null 時，officialPct 回 null 但原因仍然是 ok
  //（指數存在、只是那天沒有數字）——頁面標「—」，**不可以標成 0**
  eq('上櫃：chgPct 是 null → officialPct 回 null，不是 0',
    S2.officialPct({ kind: 'ind', mkt: '上櫃', name: '生技醫療業' }), null);

  // 壞掉的 indices.json → 整頁沒資料，**不要半套渲染**。
  // 檔案整個不見有測（testLoad），但**內容壞掉原本完全沒測**
  //（突變測試 Ⓐ Ⓑ Ⓒ 抓到的）。
  const bad = async (name, mutate) => {
    const ix = JSON.parse(JSON.stringify(files()['indices.json']));
    mutate(ix);
    const Sx = await withData({ 'indices.json': ix });
    eq(name, Sx.hasGroupData(), false);
  };
  await bad('新形狀但缺上市那一塊 → 整頁沒資料', (ix) => { delete ix['上市']; });
  await bad('上市的 sectors 不是陣列 → 整頁沒資料',
    (ix) => { ix['上市'].sectors = { a: 1 }; });
  // twii 不見的話 app.js 的 d.twii.chgPct 會直接丟錯
  await bad('新形狀缺 twii → 整頁沒資料', (ix) => { delete ix.twii; });

  const badOld = async (name, mutate) => {
    const ix = JSON.parse(JSON.stringify(OLD_INDICES));
    mutate(ix);
    const Sx = await withData({ 'indices.json': ix });
    eq(name, Sx.hasGroupData(), false);
  };
  await badOld('舊形狀的 sectors 不是陣列 → 整頁沒資料',
    (ix) => { ix.sectors = 'oops'; });
  await badOld('舊形狀缺 sectors → 整頁沒資料', (ix) => { delete ix.sectors; });
  await badOld('舊形狀缺 twii → 整頁沒資料', (ix) => { delete ix.twii; });
}


// ---- 8. official 只有最後一天才有值 ----

async function testOfficialOnlyLatest() {
  const S = await withData();
  // indices.json 只存**當天**的類指數，沒有歷史。問別天的排行榜時
  // official 必須是 null——不然 equal 是第 0 天的、official 卻是今天的，
  // 兩個數字並排在同一列，看起來完全正常。
  const r0 = S.groupRanking(0).filter((r) => r.key === 'ind:上市:半導體業')[0] || {};
  eq('**問第 0 天 → official 是 null**', r0.official, null);
  eq('問第 0 天 → 原因是 notlatest', r0.officialWhy, 'notlatest');
  ok('但 equal 照樣是第 0 天的', typeof r0.equal === 'number');
  eq('第 0 天的等權平均', r0.equal, 0);

  const rLast = S.groupRanking(2).filter((r) => r.key === 'ind:上市:半導體業')[0] || {};
  eq('明確問最後一天 → official 有值', rLast.official, -3.1);
  const rDef = S.groupRanking().filter((r) => r.key === 'ind:上市:半導體業')[0] || {};
  eq('不帶參數（預設最後一天）→ official 有值', rDef.official, -3.1);
}


// ---- 9. 櫃買指數的每日序列（_TPEX）----

async function testTpexSeries() {
  const S = await withData();
  ok('有 _TPEX 的序列', S.hasTpexSeries());
  const ser = S.tpexSeries(0, 2);
  eq('長度跟交易日一樣', ser.length, 3);
  eq('第一天是 0（那一天是基準日）', ser[0], 0);
  // Π(1+r)−1，從 from+1 開始：(1+0.015)(1−0.0463) − 1
  near('累積漲幅是連乘，不是相加', ser[2], ((1 + 0.015) * (1 - 0.0463) - 1) * 100);
  ok('不是把三天相加（那會是 −3.63）', Math.abs(ser[2] - (-0.5 + 1.5 - 4.63)) > 0.1);
  ok('**跟加權指數不是同一條**', S.tpexSeries(0, 2)[2] !== S.twiiSeries(0, 2)[2]);

  // history.json 沒有這個鍵時（回補前）→ 回空陣列，頁面不畫
  const h = JSON.parse(JSON.stringify(files()['history.json']));
  delete h.pct['_TPEX'];
  const S2 = await withData({ 'history.json': h });
  eq('沒有 _TPEX → hasTpexSeries 是 false', S2.hasTpexSeries(), false);
  eq('沒有 _TPEX → 序列是空陣列', S2.tpexSeries(0, 2), []);
  ok('但加權指數那條照常在', S2.hasTwiiSeries());

  // **_TPEX 不可以跑進任何族群**（它不是股票，market.json 裡沒有這個鍵）
  const keys = S.groupList().map((g) => g.members).reduce((a, b) => a.concat(b), []);
  eq('_TPEX 沒有混進族群成員', keys.indexOf('_TPEX'), -1);
  eq('_TWII 也沒有', keys.indexOf('_TWII'), -1);
}


// ---- 10. 資料檔日期對不上（build 29）----

async function testStaleWarning() {
  // 2026-12-24 的排程，build_market 讀櫃買產業別時連線斷在半路整支掛掉。
  // 那一步是 continue-on-error，而**實測 run 與那一步的 conclusion 都是
  // success**——Actions 上一片綠，而 prices.json 走到 12-24、market.json
  // 與 indices.json 留在 12-23。沒有任何人會知道。這一條就是要讓它看得見。

  const aligned = await withCloses();
  eq('五個日期一致 → 不報（null，不是空物件）', aligned.staleWarning(), null);

  // market.json 落後：上市與上櫃同一天，去重後只算一個檔案
  const mLag = await withCloses({ 'prices.json': pricesAt('2026-12-23') });
  const w1 = mLag.staleWarning();
  ok('收盤價比較新 → 要報', w1 !== null);
  eq('報的是今天的收盤價日期', w1 && w1.close, '2026-12-23');
  eq('三個檔案都落後時三個都列出來',
    w1 && w1.lagging.map((x) => x.file).sort(),
    ['history.json', 'indices.json', 'market.json']);
  eq('同一個檔案同一天只列一次（market 的上市與上櫃一樣）',
    w1 && w1.lagging.filter((x) => x.file === 'market.json').length, 1);

  // 只有 history 落後（market 與 indices 跟上收盤價）
  const hLag = await withCloses({
    'prices.json': pricesAt('2026-12-23'),
    'market.json': { ...files()['market.json'], asOf: { 上市: '2026-12-23', 上櫃: '2026-12-23' } },
    'indices.json': { ...files()['indices.json'], date: { 上市: '2026-12-23', 上櫃: '2026-12-23' } }
  });
  const w2 = hLag.staleWarning();
  eq('只有 history 落後 → 只指名 history.json',
    w2 && w2.lagging.map((x) => x.file), ['history.json']);
  eq('而且帶出它停在哪一天', w2 && w2.lagging[0].date, '2026-12-22');

  // 只有 indices 落後
  const iLag = await withCloses({
    'prices.json': pricesAt('2026-12-23'),
    'market.json': { ...files()['market.json'], asOf: { 上市: '2026-12-23', 上櫃: '2026-12-23' } },
    'history.json': { ...files()['history.json'], dates: ['2026-12-18', '2026-12-21', '2026-12-23'] }
  });
  eq('只有 indices 落後 → 只指名 indices.json',
    (iLag.staleWarning() || {}).lagging?.map((x) => x.file), ['indices.json']);

  // **收盤價沒載入就不要亂報。** 離線、404、還沒抓到都算。
  const noCloses = await withData({ 'prices.json': null });
  eq('prices.json 抓不到 → 不報（不能比的時候沉默）', noCloses.staleWarning(), null);
  const neverLoaded = loadStore(files());
  neverLoaded.load();
  await neverLoaded.loadGroupData();
  eq('沒呼叫過 loadCloses → 不報', neverLoaded.staleWarning(), null);

  // 族群資料本身沒有的時候也不報（那一頁會顯示自己的訊息）
  const noGroup = loadStore(files({ 'market.json': null }));
  noGroup.load();
  await noGroup.loadCloses();
  await noGroup.loadGroupData();
  eq('族群資料載不到 → 不報', noGroup.staleWarning(), null);

  // **舊形狀的 indices.json（date 是字串）不可以誤報。**
  const oldOk = await withCloses({ 'indices.json': OLD_INDICES });
  eq('舊形狀、日期一致 → 不報', oldOk.staleWarning(), null);
  const oldLag = await withCloses({
    'indices.json': { ...OLD_INDICES, date: '2026-12-19' }
  });
  eq('舊形狀、日期落後 → 照樣指名 indices.json',
    (oldLag.staleWarning() || {}).lagging?.filter((x) => x.file === 'indices.json')
      .map((x) => x.date), ['2026-12-19']);

  // 缺日期不等於落後
  const noDate = await withCloses({
    'prices.json': pricesAt('2026-12-22'),
    'market.json': { ...files()['market.json'], asOf: {} }
  });
  eq('market.json 沒有 asOf → 不算落後', noDate.staleWarning(), null);

  // **反方向不可以報。** 族群資料比收盤價新是不可能的（build_prices 失敗
  // 會讓整個 job 失敗，後面幾步根本不會跑），真的發生也不該亂叫。
  const ahead = await withCloses({ 'prices.json': pricesAt('2026-12-01') });
  eq('族群資料比收盤價新 → 不報', ahead.staleWarning(), null);
}

// ---- 11. 成員表的兩欄隱含（build 30）----

async function testImpliedAtPrice() {
  // 使用者要「照今天的收盤價、對照 EPS，算今天的隱含」。兩欄並列：
  // 官方近四季 EPS 一欄、自己填的 EPS 一欄。**同一個價、不同的 EPS。**
  //
  // EPS 差一點隱含就差很多（2330 收盤 2120、eps4q 98.24 → +12.6%；
  // EPS ±20% → +8.1% 與 +18.2%），所以這一支的守門不能鬆。
  const S = await withCloses();
  const V = (() => {
    // 直接拿同一份 valuation.js 當對照組，確認 store 沒有自己另算一套
    const ctx = { window: {}, Math, isFinite, JSON };
    vm.runInNewContext(read('docs/valuation.js'), ctx);
    return ctx.window.Valuation;
  })();
  const st = S.getState().settings;

  // ① 跟 valuation.js 直接算的結果一致（不可以自己寫第二份 DCF）
  for (const [price, eps, g610] of [[2120, 98.24, 5], [223, 16.53, 5],
                                    [3475, 62.16, 8], [58.3, 2.64, 0]]) {
    const want = V.impliedCagr1_5(price, eps, g610 / 100,
      st.discountRate / 100, st.perpetualGrowth / 100);
    eq(`price=${price} eps=${eps} g610=${g610}% 跟 valuation.js 一致`,
      S.impliedAtPrice(price, eps, g610),
      want.status === 'ok' ? want.cagr * 100 : null);
  }

  // ② 已知值對撞（2026-12-28 的台積電）。**寫死數字是刻意的**：
  //    這四個基準數字動到就是整個 app 算錯，跟 test_store 的基準同一個用意。
  near('2330 收盤 2120、近四季 EPS 98.24 → 隱含約 +12.6%',
    S.impliedAtPrice(2120, 98.24, 5), 12.6, 0.1);
  near('EPS +20%（117.89）→ 隱含掉到約 +8.1%',
    S.impliedAtPrice(2120, 117.89, 5), 8.1, 0.1);
  near('EPS −20%（78.59）→ 隱含升到約 +18.2%',
    S.impliedAtPrice(2120, 78.59, 5), 18.2, 0.1);
  ok('**EPS 差兩成，隱含差 10 個百分點**——所以兩欄絕不可以混成一欄',
    Math.abs(S.impliedAtPrice(2120, 78.59, 5) - S.impliedAtPrice(2120, 117.89, 5)) > 9);

  // ③ 算不出來的時候要回 null。**不是 0、不是 NaN、不是 Infinity。**
  //    本益比 ≤ 0 相除得到無限大是這個專案的舊傷。
  for (const [name, price, eps] of [
    ['EPS 是 null（官方沒給，837/2368 檔）', 2120, null],
    ['EPS 是 0', 2120, 0],
    ['EPS 是負的（虧損）', 2120, -3.5],
    ['收盤價是 null（那天沒成交）', null, 98.24],
    ['收盤價是 0', 0, 98.24],
    ['EPS 是 NaN', 2120, NaN],
    ['收盤價是 Infinity', Infinity, 98.24],
    ['EPS 是字串', 2120, '98.24'],
    ['收盤價是 undefined', undefined, 98.24]
  ]) {
    const got = S.impliedAtPrice(price, eps, 5);
    eq(`${name} → null`, got, null);
  }
  const all = [[2120, null], [2120, 0], [2120, -3.5], [null, 98.24]]
    .map(([p, e]) => S.impliedAtPrice(p, e, 5));
  ok('沒有任何一個是 0 或非有限數',
    all.every((x) => x === null), JSON.stringify(all));

  // ④ 6-10 年成長率真的有用到（官方欄吃設定預設、我的欄吃紀錄自己的）
  ok('6-10 年成長率不同 → 隱含不同',
    S.impliedAtPrice(2120, 98.24, 5) !== S.impliedAtPrice(2120, 98.24, 15));
  eq('g610 沒給當 0', S.impliedAtPrice(2120, 98.24, undefined),
    S.impliedAtPrice(2120, 98.24, 0));
}

// ---- 12. 成員表的接線（原始碼層；沒有 DOM 測不到行為）----

function testMemberColumns() {
  const app = read('docs/app.js');
  const css = read('docs/app.css');
  const html = read('docs/index.html');

  ok('有官方隱含那一欄', app.includes("td('impliedOfficial', '官方隱含'"));
  ok('有我的隱含那一欄', app.includes("td('impliedMine', '我的隱含'"));
  ok('表頭兩欄都能排序',
    html.includes('data-msort="impliedOfficial"') && html.includes('data-msort="impliedMine"'));

  // **落差欄要改用今天的收盤價。** 先前是 computeRecord(rec, settings())
  // ——沒傳 priceOverride，用的是那筆紀錄的「當時股價」，而整頁其他欄
  // 都是今天的。兩個數字擺在一起會誤導。
  ok('落差用今天的收盤價算（有傳第三個參數）',
    app.includes('computeRecord(rec, settings(), close === null ? undefined : close)'));
  ok('不再有「不傳 priceOverride」的那個呼叫',
    !app.includes('var comp = rec ? computeRecord(rec, settings()) : null;'));

  // **不可以自己寫第二份 DCF。**
  ok('app.js 的 impliedAt 只是委派給 store',
    app.includes('return Store.impliedAtPrice(price, eps, g610);'));
  // 既有的兩處：computeRecord（吃 record 的那支）與主計算器。
  // **build 30 不可以再多一處**——新的兩欄要走 Store.impliedAtPrice。
  const dcfInApp = (app.match(/Valuation\.impliedCagr1_5/g) || []).length;
  eq('app.js 直接呼叫 impliedCagr1_5 的地方維持兩處（沒有新增第三份 DCF）',
    dcfInApp, 2);
  const dcfInStore = (read('docs/store.js').match(/Valuation\.impliedCagr1_5/g) || []).length;
  eq('store.js 只有 impliedAtPrice 一處', dcfInStore, 1);

  // ≤830px 是卡片版面，**沒設 order 的格子會拿到預設 order:0，排到代號前面**
  //（build 26 的真缺陷就是這樣活下來的）。
  for (const col of ['impliedOfficial', 'impliedMine']) {
    const m = css.match(new RegExp(`td\\[data-mcol="${col}"\\]\\s*\\{\\s*order:\\s*(\\d+)`));
    ok(`${col} 有設 order`, m !== null, '手機卡片會排到代號前面');
  }
  const orders = ['ticker', 'pct', 'name', 'close', 'pe', 'eps4q', 'revYoY', 'myEps',
    'impliedOfficial', 'impliedMine', 'gap', 'mkt', 'quick'].map((c) => {
    const m = css.match(new RegExp(`member-table tbody td\\[data-mcol="${c}"\\][^}]*order:\\s*(\\d+)`));
    return m ? Number(m[1]) : null;
  });
  ok('每一欄都有 order', orders.every((x) => x !== null), JSON.stringify(orders));
  ok('order 不重複', new Set(orders).size === orders.length, JSON.stringify(orders));

  // **textContent 不吃 markdown。** 這一包真的犯過：說明文字用 textContent
  // 卻寫了 ** **，兩個星號原樣印在畫面上。整支掃一遍，不只掃這一塊。
  const badMd = [];
  const re = /\$\('([A-Za-z0-9_]+)'\)\.textContent\s*=\s*([\s\S]{0,400}?);\n/g;
  let mm;
  while ((mm = re.exec(app)) !== null) {
    // 只看字串字面量裡的星號，變數接進來的不算
    const lits = mm[2].match(/'[^']*'/g) || [];
    if (lits.some((L) => L.includes('**'))) badMd.push(mm[1]);
  }
  ok('沒有任何 textContent 指派在字串裡寫 markdown 的 **', badMd.length === 0,
    badMd.join('、'));
  ok('impliedHint 改用 innerHTML（固定字串，沒有插入任何資料）',
    app.includes("$('impliedHint').innerHTML = official"));
  ok('帶了官方名稱的標題仍然是 textContent（不可以是 innerHTML）',
    app.includes("$('impliedTitle').textContent = r.name + '（' + ticker + '）';"));

  // 確認視窗：**不按確認不可以寫入**
  ok('有確認視窗', html.includes('id="impliedModal"'));
  ok('寫入只有一個入口（saveImplied）', app.includes('function saveImplied()'));
  ok('沒有按過確認就什麼都不做', app.includes('if (!pendingImplied) return;'));
  ok('存進去一定有 label（兩種紀錄要分得出來）',
    app.includes("var label = p.official ? '官方近四季EPS' : '今日收盤重算';")
    && app.includes('date: Store.today(), label: label,'));
  // 手機是唯讀副本，寫真實資料會被下次「拉最新」靜默覆蓋
  ok('手機走暫存區那條路', app.includes('if (!Store.canPush() && Store.canPull()) {\n      Store.addToInbox({ ticker: p.ticker'));
}

async function run() {
  await testLoad();
  await testPctAt();
  await testEqualAvg();
  await testCum();
  await testGroupSeries();
  await testOfficial();
  await testList();
  await testUnknown();
  await testTwii();
  await testEps();
  await testIndicesShapes();
  await testOfficialOnlyLatest();
  await testTpexSeries();
  await testBeforeLoad();
  await testStaleWarning();
  await testImpliedAtPrice();
  testMemberColumns();
  testRealFiles();

  console.log(`通過 ${passed} 項`);
  if (failures.length) {
    console.log(`\n失敗 ${failures.length} 項：`);
    failures.forEach((f) => console.log('  ❌ ' + f));
    process.exit(1);
  }
  console.log('全部通過');
}

run();
