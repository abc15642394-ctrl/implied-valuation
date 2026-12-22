#!/usr/bin/env python3
"""族群頁資料層的測試。用 python3 直接跑，不裝任何東西、不碰網路：

    python3 .github/scripts/test_market.py

鎖的是四件「會安靜算錯」的事：

  1. 本益比 ≤ 0（ETF 與虧損公司）時不可以拿來相除——會得到無限大，
     而那個數字會一路流到畫面上變成看起來像真的的假值。
  2. 某一檔類股指數當天的漲跌% 是 '--' 時，**不可以把整個類股丟掉**
     （第一版就是這樣，運動休閒類指數整個從排行榜消失）。
  3. 上市與上櫃的季 EPS **欄位名不一樣**，用錯會靜默少掉一半（896 筆）。
  4. 「季別 N」是累計到第 N 季，不是單季——算年增率時搞錯會差很多。
  5. 區間漲幅要把每日漲跌串起來，**不可以拿頭尾收盤價相除**——除權息日會變成假跌。
"""
import importlib.util
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, ".github/scripts/%s.py" % name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bm = _load("build_market")
bh = _load("build_history")

passed = 0
failures = []


def ok(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        return True
    failures.append(name + ("\n       " + detail if detail else ""))
    return False


def eq(name, got, want):
    return ok(name, got == want, "得到 %r\n       應為 %r" % (got, want))


def call_ok(name, fn):
    """跑 fn 並記一條「解得開」。丟例外（SystemExit 也算）時記紅、回 None，
    而不是讓整個行程中止——SystemExit 不印 traceback，會被誤判成通過。"""
    try:
        got = fn()
    except BaseException as e:
        ok(name, False, "丟了 %r" % (e,))
        return None
    ok(name, True)
    return got


def eq_call(name, fn, want):
    """跟 eq 一樣，但 fn 丟例外時算這一條紅，而不是讓整套測試中斷。
    （除以零之類的 bug 應該被報成「這一條錯了」，不是 traceback。）"""
    try:
        got = fn()
    except BaseException as e:
        return ok(name, False, "丟了例外 %r（應該回 %r）" % (e, want))
    return eq(name, got, want)


class quiet:
    def __enter__(self):
        self._old = sys.stdout
        sys.stdout = io.StringIO()
        return self

    def __exit__(self, *a):
        sys.stdout = self._old
        return False


def expect_exit(name, fn, must_contain=None):
    try:
        with quiet():
            fn()
    except SystemExit as e:
        msg = str(e)
        if must_contain and must_contain not in msg:
            ok(name, False, "訊息是「%s」，少了「%s」" % (msg, must_contain))
            return msg
        ok(name, True)
        return msg
    except BaseException as e:
        ok(name, False, "中止了，但丟的不是 SystemExit 而是 %r" % (e,))
        return ""
    ok(name, False, "居然沒有中止")
    return ""


# ---- 造假資料 ----

MI_QUOTE_FIELDS = ["證券代號", "證券名稱", "成交股數", "收盤價", "漲跌(+/-)",
                   "漲跌價差", "本益比"]
IDX_FIELDS = ["指數", "收盤指數", "漲跌(+/-)", "漲跌點數", "漲跌百分比(%)"]
RED = "<p style ='color:red'>+</p>"
GREEN = "<p style ='color:green'>-</p>"


def mi(quote_rows=None, index_rows=None, quote_title="115年12月22日 每日收盤行情(全部)"):
    q = quote_rows if quote_rows is not None else (
        [["2330", "台積電", "1,000", "2,195.00", GREEN, "50.00", "21.83"],
         ["00400A", "某 ETF", "500", "10.65", RED, "0.05", "0.00"]]
        + [["%04d" % (3000 + i), "測試%d" % i, "1", "100.00", RED, "1.00", "10.00"]
           for i in range(1000)])
    ix = index_rows if index_rows is not None else (
        [["發行量加權股價指數", "38,667.49", GREEN, "850.00", "2.16"]]
        + [["測試%d類指數" % i, "100.00", RED, "1.00", "1.%02d" % i] for i in range(37)])
    return {"date": "20261222",
            "tables": [{"title": "115年12月22日 價格指數(臺灣證券交易所)",
                        "fields": IDX_FIELDS, "data": ix},
                       {"title": quote_title, "fields": MI_QUOTE_FIELDS, "data": q}]}


def prices(n=1000):
    out = {"2330": ["台積電", 2195.0, "2026-12-22"],
           "00400A": ["某 ETF", 10.65, "2026-12-22"]}
    for i in range(n):
        out["%04d" % (3000 + i)] = ["測試%d" % i, 100.0, "2026-12-22"]
    return out


# ---- 1. 數字的解析：本益比 ≤ 0 一律 None ----

def test_num():
    eq("正常本益比", bm.num_or_none("21.83"), 21.83)
    eq("帶千分位", bm.num_or_none("1,085.00"), 1085.0)
    for bad in ["0.00", "0", "-3", "--", "", None, "abc"]:
        eq("本益比 %r → None（不可以拿來相除）" % (bad,), bm.num_or_none(bad), None)
    # 月營收年增率可以是負的，0 也是合法的
    eq("年增率 -12.5 解得出來", bm.signed_or_none("-12.5"), -12.5)
    eq("年增率 0 是合法的", bm.signed_or_none("0"), 0.0)
    eq("帶 % 號也解得出來", bm.signed_or_none("63.52%"), 63.52)
    for bad in ["--", "", None, "abc"]:
        eq("年增率 %r → None" % (bad,), bm.signed_or_none(bad), None)


# ---- 2. market：eps4q 絕對不可以是無限大 ----

def test_build_market():
    out = bm.build_market(prices(), mi(), [], [], [], [], [], [])
    m = out["stocks"]
    eq("每一檔都有一列", len(m), 1002)
    eq("台積電的本益比", m["2330"]["pe"], 21.83)
    eq("基準日（上市）", out["asOf"]["上市"], "2026-12-22")

    # **這一條鎖住第一版的真缺陷**：收盤價要取自給出本益比的那一次回應，
    # 不是 prices.json。fixture 刻意讓兩邊差一天：
    #   prices.json 的 2330 = 2195（前一天）／MI_INDEX 同一列 = 2195.00
    # 所以這裡再造一組兩邊不同的，確認用的是 MI 那一邊。
    px = {"2330": ["台積電", 9999.0, "2026-12-21"]}
    px.update(dict((k, v) for k, v in prices().items() if k != "2330"))
    m2 = bm.build_market(px, mi(), [], [], [], [], [], [])["stocks"]
    eq("收盤價取自 MI_INDEX 同一列（2195），不是 prices.json 的 9999",
       m2["2330"]["close"], 2195.0)
    eq("eps4q 用的是同一列的收盤價", m2["2330"]["eps4q"], round(2195.0 / 21.83, 2))

    eq("ETF 的本益比是 0 → pe 為 None", m["00400A"]["pe"], None)
    eq("ETF 的 eps4q 必須是 None，不是 0、更不是無限大", m["00400A"]["eps4q"], None)
    bad = [c for c, v in m.items()
           if v["eps4q"] is not None
           and (v["eps4q"] != v["eps4q"] or abs(v["eps4q"]) == float("inf"))]
    eq("沒有任何一檔的 eps4q 是 NaN 或無限大", bad, [])

    # 上櫃：本益比與收盤價在兩支 API，**要求 Date 一致**
    tp_px = {"5483": ["中美晶", 999.0, "2026-12-22"]}
    same = bm.build_market(
        tp_px, mi(),
        [{"SecuritiesCompanyCode": "5483", "PriceEarningRatio": "16.00",
          "Date": "1151222"}],
        [{"SecuritiesCompanyCode": "5483", "Close": "200.00", "Date": "1151222"}],
        [], [], [], [])
    eq("上櫃的本益比讀得到", same["stocks"]["5483"]["pe"], 16.0)
    eq("上櫃的收盤價取自報價 API（200），不是 prices.json 的 999",
       same["stocks"]["5483"]["close"], 200.0)
    eq("上櫃的 eps4q 算得出來", same["stocks"]["5483"]["eps4q"], 12.5)
    eq("基準日（上櫃）", same["asOf"]["上櫃"], "2026-12-22")

    with quiet():
        diff = bm.build_market(
            tp_px, mi(),
            [{"SecuritiesCompanyCode": "5483", "PriceEarningRatio": "16.00",
              "Date": "1151222"}],
            [{"SecuritiesCompanyCode": "5483", "Close": "200.00", "Date": "1151219"}],
            [], [], [], [])
    eq("上櫃的本益比與收盤價差一天 → 本益比留白（寧可空白，不要給錯的）",
       diff["stocks"]["5483"]["pe"], None)
    eq("那一檔的 eps4q 也要是 None", diff["stocks"]["5483"]["eps4q"], None)

    # 產業與市場別
    m3 = bm.build_market(
        {"2330": ["台積電", 2195.0, "2026-12-22"], "5483": ["中美晶", 200.0, "2026-12-22"]},
        mi(), [], [],
        [{"公司代號": "2330", "產業別": "半導體業", "營業收入-去年同月增減(%)": "63.5"}],
        [{"公司代號": "5483", "產業別": "光電業", "營業收入-去年同月增減(%)": "-8.2"}],
        [{"公司代號": "2330", "產業別": "24"}],
        [{"SecuritiesCompanyCode": "5483", "SecuritiesIndustryCode": "24"}])["stocks"]
    eq("上市的產業名稱", m3["2330"]["ind"], "半導體業")
    eq("上市標成上市", m3["2330"]["mkt"], "上市")
    eq("上櫃的產業名稱", m3["5483"]["ind"], "光電業")
    eq("上櫃標成上櫃", m3["5483"]["mkt"], "上櫃")
    eq("月營收年增率（正）", m3["2330"]["revYoY"], 63.5)
    eq("月營收年增率（負）", m3["5483"]["revYoY"], -8.2)

    eq("1151222 → 西元", bm.roc_to_iso("1151222"), "2026-12-22")
    eq("20261222 也吃", bm.roc_to_iso("20261222"), "2026-12-22")
    for bad_d in ["", None, "abc", "115122"]:
        eq("看不懂的日期 %r → None" % (bad_d,), bm.roc_to_iso(bad_d), None)

    expect_exit("收盤行情表筆數太少 → 中止",
                lambda: bm.build_market(prices(10), mi(quote_rows=[
                    ["2330", "台積電", "1", "100", RED, "1", "10"]]),
                    [], [], [], [], [], []),
                "低於下限")
    expect_exit("找不到收盤行情表 → 中止",
                lambda: bm.build_market(prices(), mi(quote_title="別的表"),
                                        [], [], [], [], [], []),
                "找不到")


# ---- 3. 產業代碼 → 名稱 ----

def test_industry_map():
    ind = [{"公司代號": "1101", "產業別": "01"}, {"公司代號": "1102", "產業別": "01"},
           {"公司代號": "2330", "產業別": "24"}]
    rev = [{"公司代號": "1101", "產業別": "水泥工業"},
           {"公司代號": "1102", "產業別": "水泥工業"},
           {"公司代號": "2330", "產業別": "半導體業"}]
    mp = bm.build_industry_map(ind, rev, "公司代號", "產業別", "公司代號", "產業別")
    eq("01 → 水泥工業", mp.get("01"), "水泥工業")
    eq("24 → 半導體業", mp.get("24"), "半導體業")
    # 同一個代碼對到兩個名稱時取多數，不要靜默壞掉
    rev2 = rev + [{"公司代號": "1103", "產業別": "水泥工業"}]
    ind2 = ind + [{"公司代號": "1103", "產業別": "01"}]
    mp2 = bm.build_industry_map(ind2 + [{"公司代號": "9999", "產業別": "01"}],
                                rev2 + [{"公司代號": "9999", "產業別": "打錯了"}],
                                "公司代號", "產業別", "公司代號", "產業別")
    eq("一個代碼對到兩個名稱時取多數", mp2.get("01"), "水泥工業")


# ---- 4. 類股指數：漲跌% 是 '--' 不可以把整個類股丟掉 ----

def test_build_indices():
    out = bm.build_indices(mi())
    eq("加權指數抓得到", out["twii"]["name"], "發行量加權股價指數")
    eq("加權指數的跌幅是負的（漲跌欄是綠色）", out["twii"]["chgPct"], -2.16)
    eq("類指數 37 檔", len(out["sectors"]), 37)
    ok("類指數的漲幅是正的（漲跌欄是紅色）",
       all(s["chgPct"] > 0 for s in out["sectors"]),
       str([s for s in out["sectors"] if s["chgPct"] <= 0][:2]))

    # **這一條是第一版的真缺陷**：漲跌% 是 '--' 時整個類股被丟掉
    rows = [["發行量加權股價指數", "38,667.49", GREEN, "850.00", "2.16"]]
    rows += [["測試%d類指數" % i, "100.00", RED, "1.00", "1.00"] for i in range(36)]
    rows.append(["運動休閒類指數", "51.27", "", "--", "--"])
    out2 = bm.build_indices(mi(index_rows=rows))
    eq("漲跌% 是 '--' 的類股仍然留在清單裡", len(out2["sectors"]), 37)
    got = [s for s in out2["sectors"] if s["name"] == "運動休閒類指數"]
    eq("而且留著它的收盤", got[0]["close"] if got else None, 51.27)
    eq("只是 chgPct 是 None（頁面上標「—」）", got[0]["chgPct"] if got else "缺", None)

    # 「漲跌(+/-)」那一欄是正負號的唯一來源（漲跌百分比欄只有絕對值）。
    # 少了它而不擋下來的話，所有跌幅會靜默變成漲幅，排行榜整個顛倒。
    no_sign = {"date": "20261222", "tables": [
        {"title": "價格指數(臺灣證券交易所)",
         "fields": ["指數", "收盤指數", "漲跌點數", "漲跌百分比(%)"],
         "data": [["發行量加權股價指數", "38,667.49", "850.00", "2.16"]]
                 + [["測試%d類指數" % i, "100.00", "1.00", "1.00"] for i in range(37)]},
        {"title": "115年12月22日 每日收盤行情(全部)",
         "fields": MI_QUOTE_FIELDS, "data": []}]}
    expect_exit("價格指數表少了「漲跌(+/-)」欄 → 中止（正負號會全錯）",
                lambda: bm.build_indices(no_sign), "漲跌(+/-)")

    expect_exit("找不到加權指數 → 中止",
                lambda: bm.build_indices(mi(index_rows=[
                    ["測試%d類指數" % i, "100.00", RED, "1.00", "1.00"] for i in range(37)])),
                "發行量加權")
    expect_exit("類指數少了一大半 → 中止",
                lambda: bm.build_indices(mi(index_rows=[
                    ["發行量加權股價指數", "38,667.49", GREEN, "850.00", "2.16"]]
                    + [["測試%d類指數" % i, "100.00", RED, "1.00", "1.00"] for i in range(5)])),
                "類指數")


def test_sector_of():
    """上市產業別 → 官方類股指數。兩邊命名規則不同，要在建檔時配好並守門。"""
    # **合成指數刻意排在最前面**：真實回應的順序不保證，配對不可以靠順序碰運氣。
    # （第一版的假資料把合成指數排在後面，結果「先找到就用」的錯誤寫法也會通過。）
    sectors = ["化學生技醫療類指數", "塑膠化工類指數", "機電類指數",
               "水泥窯製類指數", "電子工業類指數",
               "半導體類指數", "電子零組件類指數", "水泥類指數", "食品類指數",
               "電腦及週邊設備類指數", "金融保險類指數", "化學類指數",
               "生技醫療類指數"]
    inds = ["半導體業", "電子零組件業", "水泥工業", "食品工業",
            "電腦及週邊設備業", "金融保險業", "化學工業", "生技醫療業",
            # 這一類本來就沒有類指數
            "存託憑證"]
    sectors += ["測試%d類指數" % i for i in range(25)]
    inds += ["測試%d" % i for i in range(25)]
    mp = sector_quiet(inds, sectors)
    eq("半導體業 → 半導體類指數", mp.get("半導體業"), "半導體類指數")
    eq("化學工業 → 化學類指數（不是化學生技醫療類指數）",
       mp.get("化學工業"), "化學類指數")
    eq("生技醫療業 → 生技醫療類指數（不是化學生技醫療類指數）",
       mp.get("生技醫療業"), "生技醫療類指數")
    eq("水泥工業 → 水泥類指數（不是水泥窯製類指數）",
       mp.get("水泥工業"), "水泥類指數")
    eq("電子零組件業 → 電子零組件類指數（不是電子工業類指數）",
       mp.get("電子零組件業"), "電子零組件類指數")
    eq("電腦及週邊設備業 → 電腦及週邊設備類指數",
       mp.get("電腦及週邊設備業"), "電腦及週邊設備類指數")
    eq("存託憑證配不到任何類指數", "存託憑證" in mp, False)
    eq("合成指數沒有被任何產業佔走",
       sorted(set(mp.values()) & {"化學生技醫療類指數", "塑膠化工類指數",
                                  "機電類指數", "水泥窯製類指數",
                                  "電子工業類指數"}), [])
    expect_exit("配到的數量掉到 30 以下 → 中止（命名規則可能變了）",
                lambda: bm.sector_of(["半導體業"], ["半導體類指數"]),
                "命名規則")


def sector_quiet(inds, sectors):
    with quiet():
        return bm.sector_of(inds, sectors)


# ---- 5. 季 EPS：兩邊的欄位名不一樣 ----

def test_build_eps():
    tw = [{"公司代號": "2330", "年度": "115", "季別": "3", "基本每股盈餘（元）": "78.75"}]
    tp = [{"SecuritiesCompanyCode": "1815", "Year": "115", "Season": "3",
           "基本每股盈餘（元）": "3.41"}]
    out, added = bm.build_eps(tw, tp, None)
    eq("上市讀得到", out.get("2330"), {"115Q3": 78.75})
    # **這一條鎖住第一版的缺陷**：兩邊都用中文欄名，上櫃 896 筆會全部靜默消失
    eq("上櫃也讀得到（欄位名是 SecuritiesCompanyCode／Year／Season）",
       out.get("1815"), {"115Q3": 3.41})
    eq("新增兩筆", added, 2)

    # 累積：舊的要留著，新的疊上去
    out2, added2 = bm.build_eps(
        [{"公司代號": "2330", "年度": "115", "季別": "4", "基本每股盈餘（元）": "105.00"}],
        [], out)
    eq("舊的季別留著", out2["2330"]["115Q3"], 78.75)
    eq("新的季別加進去", out2["2330"]["115Q4"], 105.0)
    eq("上櫃那筆沒被洗掉", out2.get("1815"), {"115Q3": 3.41})
    eq("只新增一筆", added2, 1)

    # 同一季重跑不會重複計數
    out3, added3 = bm.build_eps(tw, tp, out)
    eq("同一季重跑不算新增", added3, 0)
    eq("值會更新成最新的", out3["2330"]["115Q3"], 78.75)

    # EPS 可以是負的（虧損），不可以被當成「解不出來」而丟掉
    out4, _ = bm.build_eps(
        [{"公司代號": "9999", "年度": "115", "季別": "3", "基本每股盈餘（元）": "-1.25"}],
        [], None)
    eq("虧損的 EPS 留得住", out4.get("9999"), {"115Q3": -1.25})
    # 缺欄位的列要跳過，不要丟錯
    out5, _ = bm.build_eps([{"公司代號": "8888"}, {"年度": "115", "季別": "3"}], [], None)
    eq("缺欄位的列安靜跳過", out5, {})


# ---- 6. history：除權息正確性與日期對齊 ----

def test_pct_of():
    # 官方的漲跌價差是以除權息參考價為基準，所以回推的前收就是正確的基準
    eq("跌：2195 收盤、漲跌 −50 → 前收 2245", bh.pct_of(2195.0, -50.0),
       round(-50.0 / 2245.0 * 100, 2))
    eq("漲：100 收盤、漲跌 +5 → 前收 95", bh.pct_of(100.0, 5.0),
       round(5.0 / 95.0 * 100, 2))
    eq("平盤 → 0", bh.pct_of(100.0, 0.0), 0.0)
    eq("收盤缺 → None", bh.pct_of(None, 1.0), None)
    eq("漲跌缺 → None", bh.pct_of(100.0, None), None)
    # 回推的前收 ≤ 0 是壞資料，不可以相除
    eq_call("漲跌等於收盤（前收 0）→ None，不可以除以零",
            lambda: bh.pct_of(5.0, 5.0), None)
    eq_call("漲跌大於收盤（前收為負）→ None", lambda: bh.pct_of(5.0, 7.0), None)

    # **這一條是整張走勢圖的正確性**：除權息日拿頭尾收盤相除會看到假跌。
    # 假設某檔連四天：100 →（配息 5 元）95 → 96.9 → 98.8
    #   頭尾收盤相除   = 98.8/100 − 1 = **−1.20%**（假跌，其實只是配走了 5 元）
    #   每日漲跌串起來 = 0% × 2.00% × 1.96% = **+4.00%**（＝98.8/95 − 1，真實報酬）
    # 串起來之所以正好等於 98.8/95，就是因為除權息當天官方的漲跌價差是以
    # **除權息參考價**為基準算的（那天是 0），基準自動換成了 95。
    days = [(95.0, 0.0), (96.9, 1.9), (98.8, 1.9)]
    chained = 1.0
    for close, chg in days:
        chained *= 1 + bh.pct_of(close, chg) / 100
    eq("除權息日串起來是 +4.00%（＝98.8/95 − 1，真實報酬）",
       round((chained - 1) * 100, 2), 4.0)
    eq("而頭尾收盤相除是 −1.20%（假跌）——兩者本來就該不同",
       round((98.8 / 100 - 1) * 100, 2), -1.2)


def test_merge_and_trim():
    h = {"dates": [], "pct": {}}
    h = bh.merge_into(h, "2026-12-21", {"2330": 1.0, "1815": 2.0})
    h = bh.merge_into(h, "2026-12-22", {"2330": -2.28, "6488": 3.0})
    eq("日期由舊到新", h["dates"], ["2026-12-21", "2026-12-22"])
    eq("兩天都有的股票", h["pct"]["2330"], [1.0, -2.28])
    eq("只有第一天有的，第二天補 None", h["pct"]["1815"], [2.0, None])
    eq("只有第二天才出現的，第一天補 None", h["pct"]["6488"], [None, 3.0])
    ok("每一檔的陣列長度都等於天數",
       all(len(v) == len(h["dates"]) for v in h["pct"].values()))

    # 回補是從今天往回走，所以插進來的日期會比現有的早——**不可以接在尾巴**
    h2 = bh.merge_into(h, "2026-12-18", {"2330": 0.5})
    eq("早的日期插到前面", h2["dates"], ["2026-12-18", "2026-12-21", "2026-12-22"])
    eq("既有的值跟著右移，沒有錯位", h2["pct"]["2330"], [0.5, 1.0, -2.28])
    eq("那天沒有的股票補 None 在前面", h2["pct"]["1815"], [None, 2.0, None])

    # 同一天重抓要覆蓋，不可以變成兩欄
    h3 = bh.merge_into(h2, "2026-12-22", {"2330": -9.99})
    eq("同一天重抓不會多一欄", len(h3["dates"]), 3)
    eq("同一天重抓會覆蓋", h3["pct"]["2330"], [0.5, 1.0, -9.99])

    t = bh.trim(h3, 2)
    eq("砍成兩天", t["dates"], ["2026-12-21", "2026-12-22"])
    eq("砍的是最舊的那幾欄", t["pct"]["2330"], [1.0, -9.99])
    ok("砍完每一檔長度仍然一致",
       all(len(v) == 2 for v in t["pct"].values()))
    eq("天數沒超過就原封不動", bh.trim(h3, 90), h3)


def test_day_parsing():
    """兩個市場的原始回應怎麼解。**上市的漲跌價差那一欄沒有正負號**，
    正負在「漲跌(+/-)」那一欄的 HTML 裡——不看它的話，所有跌幅會靜默變成漲幅。
    上櫃那邊的「漲跌」欄本身就帶正負號，不必另外判。"""
    import datetime
    day = datetime.date(2026, 12, 22)
    old = bh.fetch
    try:
        bh.fetch = lambda url: {"date": "20261222", "tables": [{
            "title": "115年12月22日 每日收盤行情(全部)",
            "fields": ["證券代號", "證券名稱", "收盤價", "漲跌(+/-)", "漲跌價差"],
            "data": [["2330", "台積電", "2,195.00", GREEN, "50.00"],
                     ["2454", "聯發科", "3,830.00", RED, "30.00"],
                     ["9999", "平盤", "100.00", "<p> </p>", "0.00"],
                     ["8888", "沒成交", "--", "<p> </p>", "--"]]}]}
        got = call_ok("上市的回應解得開", lambda: bh.twse_day(day)) or {}
        # 前收 ＝ 收盤 − 漲跌 ＝ 2195 − (−50) ＝ 2245
        eq("上市：綠色（跌）要變成負的", got.get("2330"),
           round(-50.0 / 2245.0 * 100, 2))
        eq("上市：紅色（漲）是正的", got.get("2454"), round(30.0 / 3800.0 * 100, 2))
        eq("上市：平盤是 0", got.get("9999"), 0.0)
        eq("上市：沒成交的那一檔不收", "8888" in got, False)

        bh.fetch = lambda url: {"tables": [{
            "fields": ["代號", "名稱", "收盤 ", "漲跌", "成交股數  "],
            "data": [["1815", "富喬", "96.60", "-1.40", "1"],
                     ["6488", "環球晶", "500.00", "10.00", "1"],
                     ["7777", "沒成交", "--", "--", "0"]]}]}
        got2 = call_ok("上櫃的回應解得開（欄名帶全形空白與 <br>）",
                       lambda: bh.tpex_day(day)) or {}
        # 上櫃的欄名帶著全形空白與 <br>，所以是「去空白之後比對」
        eq("上櫃：負的漲跌直接就是負的", got2.get("1815"),
           round(-1.40 / 98.0 * 100, 2))
        eq("上櫃：正的漲跌", got2.get("6488"), round(10.0 / 490.0 * 100, 2))
        eq("上櫃：沒成交的那一檔不收", "7777" in got2, False)

        # 那一天沒有資料（假日）要回 None，不是空 dict
        bh.fetch = lambda url: {"tables": [{"title": "每日收盤行情", "fields": [], "data": []}]}
        eq_call("上市：那天沒資料 → None（不是空 dict）",
                lambda: bh.twse_day(day), None)
        bh.fetch = lambda url: {"tables": [{"fields": [], "data": []}]}
        eq_call("上櫃：那天沒資料 → None（不是空 dict）",
                lambda: bh.tpex_day(day), None)

        # 有列、但每一列都解不出來（表還在但全市場沒有價）也要回 None，
        # 不是空 dict——回空 dict 的話 one_day() 會把那天當成「上市有資料」，
        # 然後因為筆數下限才擋下來，守門就剩一道。
        bh.fetch = lambda url: {"tables": [{
            "title": "每日收盤行情",
            "fields": ["證券代號", "收盤價", "漲跌(+/-)", "漲跌價差"],
            "data": [["2330", "--", "<p> </p>", "--"],
                     ["2454", "--", "<p> </p>", "--"]]}]}
        eq_call("上市：有列但全部解不出來 → None", lambda: bh.twse_day(day), None)
        bh.fetch = lambda url: {"tables": [{
            "fields": ["代號", "收盤 ", "漲跌"],
            "data": [["1815", "--", "--"], ["6488", "--", "--"]]}]}
        eq_call("上櫃：有列但全部解不出來 → None", lambda: bh.tpex_day(day), None)

        # 少了正負號那一欄要中止，不可以讓跌幅靜默變成漲幅
        bh.fetch = lambda url: {"tables": [{
            "title": "每日收盤行情",
            "fields": ["證券代號", "收盤價", "漲跌價差"],
            "data": [["2330", "2195.00", "50.00"]]}]}
        expect_exit("上市少了「漲跌(+/-)」欄 → 中止（跌幅會全部變成漲幅）",
                    lambda: bh.twse_day(day), "漲跌(+/-)")
        bh.fetch = lambda url: {"tables": [{
            "fields": ["代號", "收盤 "], "data": [["1815", "96.60"]]}]}
        expect_exit("上櫃少了「漲跌」欄 → 中止", lambda: bh.tpex_day(day), "漲跌")
    finally:
        bh.fetch = old


def test_twii():
    """加權指數的每日漲跌%。**一定要跟股票的漲跌存在同一份檔案裡**，
    不然走勢圖只能拿「今天的漲跌%」當 benchmark，會跟別條線的「區間累積漲幅」
    並排顯示——一個是一天、一個是十天，看起來卻像同一種東西。"""
    def payload(rows, fields=None):
        return {"tables": [
            {"title": "115年12月22日 價格指數(臺灣證券交易所)",
             "fields": fields or IDX_FIELDS, "data": rows},
            {"title": "115年12月22日 每日收盤行情(全部)",
             "fields": ["證券代號", "收盤價", "漲跌(+/-)", "漲跌價差"],
             "data": [["2330", "2195.00", GREEN, "50.00"]]}]}

    eq("紅色（漲）是正的",
       bh.twii_pct(payload([["發行量加權股價指數", "38,667.49", RED, "850.00", "2.16"]])), 2.16)
    eq("綠色（跌）要變成負的",
       bh.twii_pct(payload([["發行量加權股價指數", "38,667.49", GREEN, "850.00", "2.16"]])), -2.16)
    eq("找不到加權指數 → None（那天就不畫 benchmark，不要瞎掰）",
       bh.twii_pct(payload([["半導體類指數", "1000", RED, "1", "1.0"]])), None)
    eq("漲跌% 解不出來 → None",
       bh.twii_pct(payload([["發行量加權股價指數", "38,667.49", RED, "--", "--"]])), None)
    eq("沒有價格指數表 → None",
       bh.twii_pct({"tables": [{"title": "每日收盤行情", "fields": [], "data": []}]}), None)
    eq_call("少了正負號欄 → None（寧可不畫，也不要把跌畫成漲）",
            lambda: bh.twii_pct(payload(
                [["發行量加權股價指數", "38,667.49", "850.00", "2.16"]],
                ["指數", "收盤指數", "漲跌點數", "漲跌百分比(%)"])), None)

    # twse_day 要把它併進回傳值，鍵是 _TWII
    import datetime
    old = bh.fetch
    try:
        bh.fetch = lambda url: payload(
            [["發行量加權股價指數", "38,667.49", GREEN, "850.00", "2.16"]])
        got = call_ok("twse_day 解得開", lambda: bh.twse_day(datetime.date(2026, 12, 22))) or {}
        eq("加權指數併進來了", got.get(bh.TWII_KEY), -2.16)
        eq("股票的漲跌還在", got.get("2330"), round(-50.0 / 2245.0 * 100, 2))
        # 抓不到加權指數時，股票的部分仍然要照收
        bh.fetch = lambda url: payload([["半導體類指數", "1000", RED, "1", "1.0"]])
        got2 = call_ok("沒有加權指數時仍然解得開",
                       lambda: bh.twse_day(datetime.date(2026, 12, 22))) or {}
        eq("那天就沒有 _TWII 這個鍵", bh.TWII_KEY in got2, False)
        eq("但股票照收", got2.get("2330"), round(-50.0 / 2245.0 * 100, 2))
    finally:
        bh.fetch = old


def test_one_day_needs_both_markets():
    """同一天一定要兩個市場都有。只有一邊有就整天跳過——不然同一個族群裡的
    上市成員比的是 A 日、上櫃成員比的是 B 日，平均出來的數字沒有意義。
    （通知那邊為了同一個坑修過兩次。）"""
    import datetime
    day = datetime.date(2026, 12, 22)
    old_tw, old_tp, old_sleep = bh.twse_day, bh.tpex_day, bh.SLEEP
    bh.SLEEP = 0
    full_tw = dict(("%04d" % (1000 + i), 1.0) for i in range(950))
    full_tp = dict(("%04d" % (5000 + i), 2.0) for i in range(700))
    try:
        bh.twse_day = lambda d: full_tw
        bh.tpex_day = lambda d: full_tp
        res = bh.one_day(day)
        eq("兩邊都有 → 收進來", res[0] if res else None, "2026-12-22")
        eq("兩個市場併在一起", len(res[1]) if res else 0, 1650)

        bh.tpex_day = lambda d: None
        eq("只有上市有 → 整天跳過", bh.one_day(day), None)

        bh.twse_day = lambda d: None
        bh.tpex_day = lambda d: full_tp
        eq("只有上櫃有 → 整天跳過", bh.one_day(day), None)

        # 半天交易或資料殘缺：**跳過整天，不要只寫一半**
        bh.twse_day = lambda d: full_tw
        bh.tpex_day = lambda d: {"5000": 2.0}
        eq("上櫃筆數異常 → 整天跳過", bh.one_day(day, verbose=False), None)
        bh.twse_day = lambda d: {"2330": 1.0}
        bh.tpex_day = lambda d: full_tp
        eq("上市筆數異常 → 整天跳過", bh.one_day(day, verbose=False), None)
    finally:
        bh.twse_day, bh.tpex_day, bh.SLEEP = old_tw, old_tp, old_sleep


def run():
    test_num()
    test_build_market()
    test_industry_map()
    test_build_indices()
    test_sector_of()
    test_build_eps()
    test_pct_of()
    test_merge_and_trim()
    test_day_parsing()
    test_twii()
    test_one_day_needs_both_markets()

    print("通過 %d 項" % passed)
    if failures:
        print("\n失敗 %d 項：" % len(failures))
        for f in failures:
            print("  ❌ " + f)
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    run()
