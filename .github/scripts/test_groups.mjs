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
        '_TWII': [0.3, -1.0, -2.16]
      }
    },
    'indices.json': {
      date: '2026-12-22',
      twii: { name: '發行量加權股價指數', close: 38667.49, chgPct: -2.16 },
      sectors: [
        { name: '半導體類指數', close: 1000, chgPct: -3.1 },
        { name: '電子零組件類指數', close: 500, chgPct: -5.08 },
        { name: '運動休閒類指數', close: 51.27, chgPct: null }
      ],
      sectorOf: { 半導體業: '半導體類指數', 電子零組件業: '電子零組件類指數',
        運動休閒: '運動休閒類指數' }
    },
    'groups.json': {
      schemaVersion: 1,
      groups: [
        { id: 'ai', parent: 'AI 伺服器', name: '散熱', members: ['2330', '2454'], note: '' },
        { id: 'ghost', parent: '測試', name: '含不存在的代號', members: ['1815', '7777'], note: '' }
      ]
    },
    'eps-history.json': { '2330': { '115Q3': 78.75 }, '1815': { '115Q2': 2.0, '115Q3': 3.41 } }
  };
  Object.keys(over).forEach((k) => { base[k] = over[k]; });
  return base;
}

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
  eq('**上櫃產業沒有官方指數 → null（頁面標「—」）**',
    S.officialPct(find('ind:上櫃:電子零組件業')), null);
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
  eq('上櫃那一列的官方欄是 null', otc.official, null);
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
  ok('indices.json 有加權指數', !!ix.twii && ix.twii.name === '發行量加權股價指數');
  ok('類指數 30 檔以上', ix.sectors.length >= 30, String(ix.sectors.length));
  ok('產業對照表 30 筆以上', Object.keys(ix.sectorOf).length >= 30,
    String(Object.keys(ix.sectorOf).length));

  const h = JSON.parse(read('docs/history.json'));
  ok('history.json 有 30 個以上交易日', h.dates.length >= 30, String(h.dates.length));
  ok('日期由舊到新排序', h.dates.join() === h.dates.slice().sort().join());
  const lens = new Set(Object.keys(h.pct).map((c) => h.pct[c].length));
  eq('每一檔的陣列長度都一致', [...lens], [h.dates.length]);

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
  await testBeforeLoad();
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
