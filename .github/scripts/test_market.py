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
"""
import importlib.util
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location(
    "build_market", os.path.join(ROOT, ".github/scripts/build_market.py"))
bm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bm)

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
    m = bm.build_market(prices(), mi(), [], [], [], [], [])
    eq("每一檔都有一列", len(m), 1002)
    eq("台積電的本益比", m["2330"]["pe"], 21.83)
    eq("台積電的 eps4q = 收盤 ÷ 本益比", m["2330"]["eps4q"], round(2195.0 / 21.83, 2))
    eq("ETF 的本益比是 0 → pe 為 None", m["00400A"]["pe"], None)
    eq("ETF 的 eps4q 必須是 None，不是 0、更不是無限大", m["00400A"]["eps4q"], None)
    bad = [c for c, v in m.items()
           if v["eps4q"] is not None
           and (v["eps4q"] != v["eps4q"] or abs(v["eps4q"]) == float("inf"))]
    eq("沒有任何一檔的 eps4q 是 NaN 或無限大", bad, [])

    # 上櫃的本益比走另一支 API，欄位名不同
    m2 = bm.build_market({"5483": ["中美晶", 200.0, "2026-12-22"]}, mi(),
                         [{"SecuritiesCompanyCode": "5483", "PriceEarningRatio": "16.00"}],
                         [], [], [], [])
    eq("上櫃的本益比讀得到", m2["5483"]["pe"], 16.0)
    eq("上櫃的 eps4q 算得出來", m2["5483"]["eps4q"], 12.5)

    # 產業與市場別
    m3 = bm.build_market(
        {"2330": ["台積電", 2195.0, "2026-12-22"], "5483": ["中美晶", 200.0, "2026-12-22"]},
        mi(), [],
        [{"公司代號": "2330", "產業別": "半導體業", "營業收入-去年同月增減(%)": "63.5"}],
        [{"公司代號": "5483", "產業別": "光電業", "營業收入-去年同月增減(%)": "-8.2"}],
        [{"公司代號": "2330", "產業別": "24"}],
        [{"SecuritiesCompanyCode": "5483", "SecuritiesIndustryCode": "24"}])
    eq("上市的產業名稱", m3["2330"]["ind"], "半導體業")
    eq("上市標成上市", m3["2330"]["mkt"], "上市")
    eq("上櫃的產業名稱", m3["5483"]["ind"], "光電業")
    eq("上櫃標成上櫃", m3["5483"]["mkt"], "上櫃")
    eq("月營收年增率（正）", m3["2330"]["revYoY"], 63.5)
    eq("月營收年增率（負）", m3["5483"]["revYoY"], -8.2)

    expect_exit("收盤行情表筆數太少 → 中止",
                lambda: bm.build_market(prices(10), mi(quote_rows=[
                    ["2330", "台積電", "1", "100", RED, "1", "10"]]), [], [], [], [], []),
                "低於下限")
    expect_exit("找不到收盤行情表 → 中止",
                lambda: bm.build_market(prices(), mi(quote_title="別的表"), [], [], [], [], []),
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


def run():
    test_num()
    test_build_market()
    test_industry_map()
    test_build_indices()
    test_build_eps()

    print("通過 %d 項" % passed)
    if failures:
        print("\n失敗 %d 項：" % len(failures))
        for f in failures:
            print("  ❌ " + f)
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    run()
