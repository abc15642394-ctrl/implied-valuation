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
import json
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


# **測試一律不准連網。** 把兩個模組的對外出口換成會爆的版本——
# 不這樣做的話，哪天某個純函式裡偷偷多了一次請求，測試會在本機安靜地連出去
# （而且在 CI 上看起來一樣是綠的）。build 28 就是這樣撞到的：
# tpex_day 多抓了一次櫃買指數，餵假資料的測試開始真的打官方站。
# 換掉之前先留住真貨。下面有一條測試要驗「fetch 傳進 with_retry 的是短名字
# 而不是完整網址」——那條必須走真的 fetch，但它把 urlopen 換成會爆的版本，
# 所以一樣不連網。
_REAL = {}


def _no_net(*a, **k):
    raise AssertionError("測試不可以連網——這條路徑有沒有被 stub 住？")


_REAL["bm_fetch"] = bm.fetch
_REAL["bm_post"] = bm.post_form
_REAL["bh_fetch"] = bh.fetch
_REAL["bh_post"] = bh.post_form

bm.fetch = _no_net
bm.post_form = _no_net
bh.fetch = _no_net
bh.post_form = _no_net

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
    old_ix = bh.tpex_index_pct
    bh.SLEEP = 0
    bh.tpex_index_pct = lambda d: -4.63
    full_tw = dict(("%04d" % (1000 + i), 1.0) for i in range(950))
    full_tp = dict(("%04d" % (5000 + i), 2.0) for i in range(700))
    try:
        bh.twse_day = lambda d: full_tw
        bh.tpex_day = lambda d: full_tp
        res = bh.one_day(day)
        eq("兩邊都有 → 收進來", res[0] if res else None, "2026-12-22")
        # 1650 ＝ 950 ＋ 700，**再加櫃買指數那一筆** ＝ 1651
        eq("兩個市場併在一起，外加櫃買指數", len(res[1]) if res else 0, 1651)
        eq("櫃買指數進得來（鍵是 _TPEX）", (res[1] if res else {}).get("_TPEX"), -4.63)
        # 抓不到櫃買指數時**那一天照收**，只是不畫那條 benchmark
        bh.tpex_index_pct = lambda d: None
        with quiet():
            res_noix = bh.one_day(day)
        eq("抓不到櫃買指數 → 那天照收", res_noix[0] if res_noix else None, "2026-12-22")
        eq("只是沒有 _TPEX 這個鍵",
           "_TPEX" in (res_noix[1] if res_noix else {}), False)
        bh.tpex_index_pct = lambda d: -4.63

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
        bh.tpex_index_pct = old_ix


# ---- 8. 上櫃的官方產業類指數（build 28）----

def sectinx(rows, date="115/12/23", stat="ok"):
    """做一份 sectinx 的假回應。rows 是 [(名稱, 收市, 漲跌), ...]。"""
    return {"stat": stat, "tables": [{
        "title": "櫃買指數暨產業分類指數(日查詢)", "date": date,
        "fields": ["類股名稱", "收市", "漲跌", "開市", "最高", "最低"],
        "data": [[n, c, g, c, c, c] for n, c, g in rows]}]}


def tpex_rows(extra=()):
    """22 個產業 ＋ 櫃買指數，跟真實回應同構。"""
    names = ["紡織纖維", "電機機械", "鋼鐵工業", "電子工業", "建材營造", "航運業",
             "觀光餐旅", "其他", "化學工業", "生技醫療", "半導體業",
             "電腦及週邊設備業", "光電業", "通信網路業", "電子零組件業",
             "電子通路業", "資訊服務業", "其他電子業", "文化創意業", "綠能環保",
             "數位雲端", "居家生活"]
    rows = [(n, "100.00", "1.00") for n in names]
    rows += list(extra)
    rows.append(("櫃買指數", "289.94", "-14.07"))
    return rows


OTC_INDS = ["半導體業", "生技醫療業", "電子零組件業", "光電業", "通信網路業",
            "資訊服務業", "電腦及週邊設備業", "其他電子業", "電子通路業",
            "數位雲端", "綠能環保", "文化創意業", "居家生活", "觀光餐旅",
            "建材營造", "航運業", "化學工業", "紡織纖維", "電機機械",
            "鋼鐵工業", "其他",
            # 這 7 類櫃買真的沒發指數
            "塑膠工業", "油電燃氣業", "農業科技", "運動休閒", "金融業",
            "電器電纜", "食品工業"]


def test_tpex_sectors():
    """上櫃的官方類指數。**漲跌那一欄是點數，不是百分比。**"""
    blk, tp = bm.tpex_block(sectinx(tpex_rows()), "2026-12-23", OTC_INDS)
    eq("上櫃類指數抓得到", blk["ok"], True)
    eq("22 個產業類指數（櫃買指數本身不算）", len(blk["sectors"]), 22)
    eq("櫃買指數另外拿出來", tp["name"] if tp else None, "櫃買指數")

    # **這一條鎖住最容易出錯的算法**：漲跌是點數，要除以前收不是收市。
    # 除以收市會得到 -4.85%，跟正確的 -4.63% 很接近、看起來毫無異狀。
    eq("櫃買指數的漲跌% = 漲跌 ÷ (收市 − 漲跌)", tp["chgPct"] if tp else None, -4.63)
    ok("不是把點數當百分比", (tp or {}).get("chgPct") != -14.07)
    ok("不是誤除以收市（那會得到 -4.85）", (tp or {}).get("chgPct") != -4.85)

    # 對照：現成的 norm() 就夠，不必寫上櫃專用的規則
    mp = blk["sectorOf"]
    eq("對上 21 個產業", len(mp), 21)
    eq("半導體業 → 半導體業（完全比對）", mp.get("半導體業"), "半導體業")
    # 指數叫「生技醫療」、我們叫「生技醫療業」，差一個「業」字，
    # 而那是上櫃最大的一群（91 家）。對不上的話那一群永遠是「—」。
    eq("生技醫療業 → 生技醫療（差一個「業」字）", mp.get("生技醫療業"), "生技醫療")
    # 「電子工業」是合成指數，上櫃的產業別裡沒有這一類
    eq("電子工業沒有被任何產業佔走", "電子工業" in mp.values(), False)
    for miss in ("塑膠工業", "油電燃氣業", "農業科技", "運動休閒",
                 "金融業", "電器電纜", "食品工業"):
        eq("%s 配不到（櫃買真的沒發這一類）" % miss, miss in mp, False)


def test_tpex_index_pct():
    """history.json 裡的櫃買指數（_TPEX）。build_history.py 自己解一次 sectinx。

    突變測試 ㊽ 抓到的：這一段原本完全沒有測試，把它的日期核對整段拿掉，
    193 項照樣全綠。
    """
    import datetime
    day = datetime.date(2026, 12, 23)
    old_post = bh.post_form
    try:
        bh.post_form = lambda url, fields: sectinx(tpex_rows())
        # 漲跌是點數：-14.07 ÷ (289.94 + 14.07) = -4.63%
        eq("櫃買指數的漲跌%", bh.tpex_index_pct(day), -4.63)

        # **回應標的日期跟要的不一樣 → None**（空日期時伺服器就是這樣回今天的）
        bh.post_form = lambda url, fields: sectinx(tpex_rows(), date="115/10/01")
        eq("回應標的是別天 → None", bh.tpex_index_pct(day), None)

        bh.post_form = lambda url, fields: sectinx(tpex_rows(), stat="參數輸入錯誤")
        eq("stat 不是 ok → None", bh.tpex_index_pct(day), None)

        # 民國年要對（115 不是 114，也不是 116）
        bh.post_form = lambda url, fields: sectinx(tpex_rows(), date="114/12/23")
        eq("民國年差一年 → None", bh.tpex_index_pct(day), None)

        # 月、日要補零：1 月 5 日是 115/01/05，不是 115/1/5
        bh.post_form = lambda url, fields: sectinx(tpex_rows(), date="115/1/5")
        eq("月日沒補零 → None", bh.tpex_index_pct(datetime.date(2026, 1, 5)), None)
        bh.post_form = lambda url, fields: sectinx(tpex_rows(), date="115/01/05")
        eq("月日補零 → 解得開", bh.tpex_index_pct(datetime.date(2026, 1, 5)), -4.63)

        # 那一天沒有櫃買指數這一列
        bh.post_form = lambda url, fields: sectinx(tpex_rows()[:-1])
        eq("回應裡沒有櫃買指數 → None", bh.tpex_index_pct(day), None)

        # 欄位少了
        bh.post_form = lambda url, fields: {"stat": "ok", "tables": [
            {"date": "115/12/23", "fields": ["類股名稱", "收市"],
             "data": [["櫃買指數", "289.94"]]}]}
        eq("少了漲跌欄 → None", bh.tpex_index_pct(day), None)
    finally:
        bh.post_form = old_post


def test_tpex_date_must_match():
    """**送出的日期一定要 YYYY/MM/DD，而且要核對回應自己標的日期。**

    實測三支端點對 `20261001` 的反應不一樣：

        sectinx  → stat='參數輸入錯誤'      （老實報錯）
        idxsm    → stat='參數輸入錯誤'      （老實報錯）
        inx      → stat='ok'，給最新一個月  ← **錯了卻看起來對**

    而 sectinx 對**空日期**不報錯，直接回今天的。所以不管哪一支，
    都只能靠「核對回應自己標的日期」才安全。
    """
    good = sectinx(tpex_rows())
    s, t = bm.parse_tpex_sectors(good, "2026-12-23")
    ok("日期對得上 → 解得開", s is not None and t is not None)

    # 伺服器安靜地回了別天的（空日期就是這個情況）
    s2, _ = bm.parse_tpex_sectors(sectinx(tpex_rows(), date="115/12/23"), "2026-10-01")
    eq("回應標的是 12/23、要的是 10/01 → 擋下來", s2, None)
    blk2, _ = bm.tpex_block(sectinx(tpex_rows(), date="115/12/23"), "2026-10-01", OTC_INDS)
    eq("tpex_block 也擋（ok=False）", blk2["ok"], False)

    # 伺服器老實報錯
    s3, _ = bm.parse_tpex_sectors(
        {"stat": "參數輸入錯誤"}, "2026-10-01")
    eq("stat 不是 ok → 擋下來", s3, None)
    s4, _ = bm.parse_tpex_sectors(sectinx(tpex_rows(), stat="參數輸入錯誤"), "2026-12-23")
    eq("stat 不是 ok 時，就算有資料也不收", s4, None)

    # 民國年換算不可以算錯
    eq("2026-12-23 → 115/12/23", bm.iso_to_roc("2026-12-23"), "115/12/23")
    eq("2026-01-05 → 115/01/05（月日要補零）", bm.iso_to_roc("2026-01-05"), "115/01/05")


def test_tpex_degrades_not_aborts():
    """上櫃類指數是加分項：**壞掉要降級，不可以讓整個 build 掛掉**。

    掛掉的話收盤價與整份 market.json 都跟著不更新，代價遠大於少一欄。
    但降級**不能只是讓那一欄變「—」**——那跟「這個產業本來就沒有指數」
    長得一模一樣。所以要有 ok 這個旗標，讓頁面說得出是哪一種。
    """
    cases = [
        ("空的 tables", {"stat": "ok", "tables": []}),
        ("data 是空陣列", sectinx([])),
        ("只有 5 個產業（少一大半）",
         sectinx([("測試%d" % i, "100", "1") for i in range(5)]
                 + [("櫃買指數", "300", "-1")])),
        # ⚠️ 這裡一定要用**真的對得上的** 22 個產業名，只拿掉櫃買指數那一列。
        # 第一版用「測試N」當名字，對照率是 0，會先被對照率那道擋下來——
        # 「一定要有櫃買指數」那道完全沒被測到（突變測試 ㊹ 抓到的）。
        ("有 22 檔對得上、但沒有櫃買指數", sectinx(tpex_rows()[:-1])),
        ("tables[0] 不是 dict", {"stat": "ok", "tables": ["壞掉"]}),
        ("整個回應是 None", None),
        ("沒有 stat 這個鍵",
         {"tables": sectinx(tpex_rows())["tables"]}),
    ]
    for name, payload in cases:
        blk, tp = bm.tpex_block(payload, "2026-12-23", OTC_INDS)
        eq("%s → ok=False（不是中止）" % name, blk["ok"], False)
        eq("%s → 櫃買指數也是 None" % name, tp, None)
        eq("%s → sectorOf 是空的（不要半套）" % name, blk["sectorOf"], {})

    # 名稱大改、對照率掉下來 → 整塊丟掉。對上的那一半**不保證配對正確**
    #（改名常常是合併或拆分），寧可標成沒有，也不要顯示可能配錯的官方數字。
    renamed = [("半導體業", "100", "1"), ("光電業", "100", "1")]
    renamed += [("新名字%d" % i, "100", "1") for i in range(20)]
    renamed.append(("櫃買指數", "300", "-1"))
    blk, _ = bm.tpex_block(sectinx(renamed), "2026-12-23", OTC_INDS)
    eq("只對上 2 個產業 → 整塊標成沒有", blk["ok"], False)

    # 前收 ≤ 0 → chgPct 是 None，**不可以是無限大，也不可以是 0**
    weird = [("怪怪業", "100.00", "100.00")] + tpex_rows()
    s, _ = bm.parse_tpex_sectors(sectinx(weird), "2026-12-23")
    got = [x for x in (s or []) if x["name"] == "怪怪業"]
    eq("漲跌 == 收市（前收 0）→ chgPct 是 None", got[0]["chgPct"] if got else "缺", None)
    eq("而且那一檔還留在清單裡", len(got), 1)


def test_two_markets_never_share_one_table():
    """**25 個產業名稱兩個市場都有，而兩邊的指數完全不同。**

    共用一張對照表的實測後果是 25 個上櫃產業、823 檔股票靜默讀到上市的指數
    ——不報錯、不是 None，就是顯示另一個市場的數字。跟產業代碼 17
    （上市＝金融保險業／上櫃＝金融業）同一個坑。
    """
    both = ["半導體業", "電子零組件業", "生技醫療業", "光電業", "通信網路業"]
    twse_sectors = ["%s類指數" % n.replace("業", "") for n in both]
    twse_sectors += ["測試%d類指數" % i for i in range(30)]
    twse_map = sector_quiet(both + ["測試%d" % i for i in range(30)], twse_sectors)
    tpex_map = bm.sector_of(both, ["半導體業", "電子零組件業", "生技醫療",
                                   "光電業", "通信網路業"], min_matched=None)

    eq("上市的半導體業 → 上市的類指數", twse_map.get("半導體業"), "半導體類指數")
    eq("上櫃的半導體業 → 上櫃自己的", tpex_map.get("半導體業"), "半導體業")
    ok("兩張表的值完全不重疊",
       not (set(twse_map.values()) & set(tpex_map.values())),
       str(sorted(set(twse_map.values()) & set(tpex_map.values()))))
    eq("上櫃的生技醫療業配到上櫃的（不是上市的生技醫療類指數）",
       tpex_map.get("生技醫療業"), "生技醫療")


def test_sector_of_stores_the_real_index_name():
    """對照表存的一定要是**類指數自己的名字**，不是正規化之後的。

    `officialPct()` 拿這個值去 `sectors[].name` 裡找，存正規化後的名字
    （「半導體」而不是「半導體業」）會讓每一次查找都落空——那一欄會變成
    全部「—」，而且不會有任何錯誤。

    同時鎖住：上櫃那 21 個是靠現成的 norm() 對上的，其中只有「生技醫療業」
    是靠去掉「業」字，其餘 20 個是完全比對——**所以不可以通則化成
    「一律去掉業字」**，那會把完全比對的那 20 個打壞。
    """
    sects = ["半導體業", "光電業", "資訊服務業", "生技醫療"]
    inds = ["半導體業", "光電業", "資訊服務業", "生技醫療業"]
    mp = bm.sector_of(inds, sects, min_matched=None)
    eq("四個全部對上", len(mp), 4)
    eq("存的是類指數自己的名字，**帶著業字**", mp.get("半導體業"), "半導體業")
    eq("光電業也是", mp.get("光電業"), "光電業")
    eq("資訊服務業也是", mp.get("資訊服務業"), "資訊服務業")
    eq("只有生技醫療那一個是去掉業字對上的", mp.get("生技醫療業"), "生技醫療")
    ok("存進去的每一個值都真的在類指數清單裡",
       all(v in sects for v in mp.values()),
       str([v for v in mp.values() if v not in sects]))
    # 上市那邊同理：存的是「半導體類指數」，不是「半導體」
    tw = sector_quiet(["半導體業"] + ["測試%d" % i for i in range(30)],
                      ["半導體類指數"] + ["測試%d類指數" % i for i in range(30)])
    eq("上市存的是完整的類指數名", tw.get("半導體業"), "半導體類指數")
    # min_matched=None 是「這裡不守門，呼叫端自己判斷」
    eq("min_matched=None 時不中止", len(bm.sector_of(["半導體業"], ["半導體業"],
                                                  min_matched=None)), 1)



# ---- 9. 瞬斷要重試（build 29）----

def test_with_retry():
    """**2026-12-24 真的掛過一次**：讀櫃買產業別時連線斷在半路，
    build_market 整支失敗，而那一步是 continue-on-error——workflow 是綠的，
    market/indices 卻卡在前一天，沒有人會知道。
    """
    import http.client, io as _io, urllib.error
    old_sleep, old_retries, old_wait = bm.time.sleep, bm.RETRIES, bm.RETRY_WAIT
    slept = []
    bm.time.sleep = lambda s: slept.append(s)
    try:
        # ① 前兩次瞬斷、第三次成功 → 要拿到結果，而且真的試了三次
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise http.client.IncompleteRead(b"x" * 10, 999)
            return {"ok": True}
        del slept[:]
        with quiet():
            got = bm.with_retry("測試", flaky)
        eq("瞬斷兩次之後成功 → 拿得到結果", got, {"ok": True})
        eq("總共試了 3 次", len(calls), 3)
        # ② 退避是加倍的：2 秒、4 秒
        eq("退避 2 秒、4 秒（加倍）", slept, [2.0, 4.0])

        # ③ 一直失敗 → 丟出原本的例外，不是吞掉也不是換一個
        def always():
            raise http.client.IncompleteRead(b"x", 999)
        hit = []
        try:
            with quiet():
                bm.with_retry("測試", always)
        except http.client.IncompleteRead:
            hit.append("raised")
        eq("重試用盡 → 把原本的例外丟出來", hit, ["raised"])

        # ④ **4xx 不重試**。那是我們自己送錯網址或參數，重試只是白等三次。
        def err(code):
            def f():
                raise urllib.error.HTTPError("http://x", code, "boom", {}, None)
            return f
        for code in (400, 404, 429):
            calls4 = []

            def f4(c=code):
                calls4.append(1)
                err(c)()
            try:
                with quiet():
                    bm.with_retry("測試", f4)
            except urllib.error.HTTPError:
                pass
            eq("HTTP %d 只試一次（不重試）" % code, len(calls4), 1)

        # ⑤ **5xx 要重試**。那是對方的問題，過幾秒通常就好。
        for code in (500, 502, 503):
            calls5 = []

            def f5(c=code):
                calls5.append(1)
                err(c)()
            try:
                with quiet():
                    bm.with_retry("測試", f5)
            except urllib.error.HTTPError:
                pass
            eq("HTTP %d 會重試到 3 次" % code, len(calls5), 3)

        # ⑥ 讀到一半的 JSON 也算瞬斷（body 被截斷時會長這樣）
        callsj = []

        def badjson():
            callsj.append(1)
            if len(callsj) < 2:
                raise json.JSONDecodeError("Expecting value", "{trunc", 0)
            return {"ok": 1}
        with quiet():
            bm.with_retry("測試", badjson)
        eq("截斷的 JSON 會重試", len(callsj), 2)

        # ⑦ **不是暫時性的例外不可以重試**，否則邏輯錯誤會被重複執行三次
        for exc in (KeyError("k"), SystemExit("中止"), AssertionError("測試不可以連網")):
            callsx = []

            def fx(e=exc):
                callsx.append(1)
                raise e
            try:
                with quiet():
                    bm.with_retry("測試", fx)
            except BaseException:
                pass
            eq("%s 不重試" % type(exc).__name__, len(callsx), 1)

        # ⑧ **log 只准印這四樣**：來源、第幾次、例外的「類別名稱」、等幾秒。
        #    Actions 的 log 是公開的。印出例外本身、或印出完整網址，都可能夾帶內容。
        #
        #    用**整行對比**，不是「有沒有包含某個字串」。後者是空心的：
        #    突變「把 type(e).__name__ 換成 e」實測**抓不到**，因為
        #    IncompleteRead 的 str() 本來就不含 body，那三條斷言永遠成立。
        buf = _io.StringIO()
        old_out = sys.stdout
        sys.stdout = buf
        try:
            callz = []

            def f8():
                callz.append(1)
                if len(callz) < 2:
                    raise http.client.IncompleteRead(
                        "2330 台積電 2145".encode("utf-8"), 999)
                return {"secret": 2145}
            bm.with_retry("tpex_ind", f8)
        finally:
            sys.stdout = old_out
        eq("log 就是固定的那一行（多印一個字都算洩漏）",
           buf.getvalue().strip(),
           "tpex_ind 第 1 次失敗（IncompleteRead），2 秒後重試")
    finally:
        bm.time.sleep, bm.RETRIES, bm.RETRY_WAIT = old_sleep, old_retries, old_wait



def test_fetch_passes_short_label_not_url():
    """**fetch 傳進 with_retry 的要是短名字，不是完整網址。**

    網址帶著 query string（日期、type…），而 Actions 的 log 是公開的。
    這條走真的 fetch／post_form，但把 urlopen 換成一定會爆的版本——
    不連網，只看它印出什麼。
    """
    import http.client, io as _io, urllib.request
    URL = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
           "?date=20261228&type=ALLBUT0999&response=json")
    SECT = "https://www.tpex.org.tw/www/zh-tw/indexInfo/sectinx"

    def boom(*a, **k):
        raise http.client.IncompleteRead(b"x", 999)

    old_open, old_sleep = urllib.request.urlopen, bm.time.sleep
    urllib.request.urlopen = boom
    bm.time.sleep = lambda s: None
    try:
        for name, call, want in (
                ("fetch", lambda: _REAL["bm_fetch"](URL), "MI_INDEX"),
                ("post_form", lambda: _REAL["bm_post"](SECT, {"date": "x"}), "sectinx"),
                ("build_history 的 fetch", lambda: _REAL["bh_fetch"](URL), "MI_INDEX"),
        ):
            buf = _io.StringIO()
            out = sys.stdout
            sys.stdout = buf
            try:
                call()
            except http.client.IncompleteRead:
                pass
            finally:
                sys.stdout = out
            got = buf.getvalue()
            eq("%s 重試兩次（共試三次）" % name, got.count("\u91cd\u8a66"), 2)
            ok("%s 印短名字 %s" % (name, want), want in got, got)
            ok("**%s 不可以印出完整網址**" % name,
               "twse.com.tw" not in got and "tpex.org.tw" not in got, got)
            ok("**%s 不可以印出 query string**" % name, "20261228" not in got, got)
    finally:
        urllib.request.urlopen = old_open
        bm.time.sleep = old_sleep


def test_short_name():
    """log 用的短名字：去掉 query string（日期之類的參數是雜訊）。"""
    eq("OpenAPI 路徑取最後一段",
       bm.short_name("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"),
       "mopsfin_t187ap03_O")
    eq("帶 query 的要去掉 query",
       bm.short_name("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                     "?date=20261228&type=ALLBUT0999&response=json"), "MI_INDEX")
    eq("POST 的端點", bm.short_name("https://www.tpex.org.tw/www/zh-tw/indexInfo/sectinx"),
       "sectinx")
    eq("結尾有斜線也行", bm.short_name("https://example.com/a/b/"), "b")


def test_all_three_scripts_retry():
    """**三支腳本都要有重試**，不是只有出過事的那一支。

    build_prices.py 更關鍵：它不是 continue-on-error，一次瞬斷會讓整個
    workflow 失敗，那一天連收盤價都沒有。
    """
    import importlib.util as _il
    for name in ("build_prices", "build_market", "build_history"):
        mod = _load(name)
        ok("%s 有 with_retry" % name, callable(getattr(mod, "with_retry", None)))
        ok("%s 的 fetch 走 with_retry" % name,
           "with_retry(" in _io_read(".github/scripts/%s.py" % name)
           .split("def fetch(url):")[1].split("\ndef ")[0])
    for name in ("build_market", "build_history"):
        src = _io_read(".github/scripts/%s.py" % name)
        ok("%s 的 post_form 也走 with_retry" % name,
           "with_retry(" in src.split("def post_form(url, fields):")[1].split("\ndef ")[0])


def _io_read(p):
    with io.open(os.path.join(ROOT, p), encoding="utf-8") as f:
        return f.read()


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
    test_tpex_sectors()
    test_tpex_index_pct()
    test_tpex_date_must_match()
    test_tpex_degrades_not_aborts()
    test_two_markets_never_share_one_table()
    test_sector_of_stores_the_real_index_name()
    test_with_retry()
    test_fetch_passes_short_label_not_url()
    test_short_name()
    test_all_three_scripts_retry()

    print("通過 %d 項" % passed)
    if failures:
        print("\n失敗 %d 項：" % len(failures))
        for f in failures:
            print("  ❌ " + f)
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    run()
