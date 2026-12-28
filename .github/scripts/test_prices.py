#!/usr/bin/env python3
"""收盤價管線的測試。用 python3 直接跑，不裝任何東西、不碰網路：

    python3 .github/scripts/test_prices.py

## 為什麼這一支到 build 26 才出現

`build_prices.py` 的 docstring 從第一天就寫著「純轉換，不碰網路，方便測」，
但它**從來沒有測試檔**。而逐字讀回去之後，那支腳本裡有三件事是錯的：

  1. 一列壞掉的 `Date` 會 `raise` → 整個 job 失敗 → **一整天沒有收盤價**，
     而同一支腳本對壞掉的收盤價是跳過那一列並計數。同一類問題兩種待遇。
  2. `MIN_ROWS = 500` 兩邊共用，而實測 TWSE 約 1389、TPEx 約 1020
     ——某一邊只回 600 筆（少 57%）照樣寫檔，正是 docstring 說要防的那件事。
  3. 資料源凍結（一直回同一天的舊資料）會成功、不 commit、全綠，
     **沒有人會發現**。對一個「只在有事時才響」的系統，凍結跟市場平靜長得一樣。

所以這一支鎖的是「資料安靜地壞掉」那三條路。
"""
import datetime
import importlib.util
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location(
    "build_prices", os.path.join(ROOT, ".github/scripts/build_prices.py"))
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)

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


def rows(n, start=1000, date="1151120", price="100.5", name_prefix="測試"):
    """產生 n 列合法的 TWSE 形狀資料。"""
    return [{"Code": str(start + i), "Name": "%s%d" % (name_prefix, i),
             "ClosingPrice": price, "Date": date} for i in range(n)]


def tpex(n, start=6000, date="1151120", price="50.25"):
    return [{"SecuritiesCompanyCode": str(start + i), "CompanyName": "櫃%d" % i,
             "Close": price, "Date": date} for i in range(n)]


def sources(twse_rows, tpex_rows):
    return [("TWSE", twse_rows, "Code", "Name", "ClosingPrice"),
            ("TPEx", tpex_rows, "SecuritiesCompanyCode", "CompanyName", "Close")]


TODAY = datetime.date(2026, 11, 20)      # 跟 1151120 同一天


class quiet:
    """build() 會 print 每個來源的筆數，測試跑 20 次會把輸出洗掉。"""

    def __enter__(self):
        self._old = sys.stdout
        sys.stdout = io.StringIO()
        return self

    def __exit__(self, *a):
        sys.stdout = self._old
        return False


def build(*args, **kw):
    with quiet():
        return bp.build(*args, **kw)


def build_ok(name, *args, **kw):
    """預期 build() 會成功。它要是中止或丟錯，報成一條斷言失敗，不要讓整支測試
    噴 traceback——那樣 workflow 雖然也會紅，但紀錄上看不出是哪一條斷言在講話。"""
    try:
        return build(*args, **kw)
    except BaseException as e:            # SystemExit 也要接
        ok(name, False, "預期會成功，卻中止／丟錯了：%r" % (e,))
        return {}, None


def expect_exit(name, fn, must_contain=None):
    """回傳中止訊息，讓呼叫端可以再對它下斷言。

    **不要寫 ok("訊息裡會寫出那個日期", True) 這種恆真斷言**——我第一版就這樣寫了，
    而這個專案已經為「斷言因為巧合（或因為恆真）而通過」付出過四次代價。
    """
    try:
        with quiet():
            fn()
    except SystemExit as e:
        msg = str(e)
        if must_contain and must_contain not in msg:
            ok(name, False, "訊息是「%s」，裡面沒有「%s」" % (msg, must_contain))
            return msg
        ok(name, True)
        return msg
    except BaseException as e:
        # 中止了，但不是 SystemExit——例如 roc_to_ad 直接 raise ValueError。
        # 那也是壞的（訊息不是我們寫的、workflow 的紀錄裡只會看到 traceback），
        # 所以報成失敗而不是讓它炸掉整支測試。
        ok(name, False, "中止了，但丟的不是 SystemExit 而是 %r" % (e,))
        return ""
    ok(name, False, "居然沒有中止")
    return ""


# ---- 1. 民國年轉西元 ----

def test_roc():
    eq("1151112 → 2026-11-12", bp.roc_to_ad("1151112"), "2026-11-12")
    eq("1150101 → 2026-01-01", bp.roc_to_ad("1150101"), "2026-01-01")
    eq("前後空白照樣解得出來", bp.roc_to_ad(" 1151120 "), "2026-11-20")
    for bad in ["", "115112", "11511123", "11511a2", None, 1151112.0]:
        eq("看不懂的日期 %r 回 None（不丟錯）" % (bad,), bp.date_or_none(bad), None)
    eq("合法的日期 date_or_none 照樣解得出來", bp.date_or_none("1151120"), "2026-11-20")


# ---- 2. 收盤價的過濾（原本就有的行為，鎖住別改壞）----

def test_price():
    eq("正常價", bp.price_or_none("100.5"), 100.5)
    eq("帶千分位", bp.price_or_none("1,085.00"), 1085.0)
    for bad in ["", "----", None, "0", "-3", "abc"]:
        eq("無效收盤價 %r 回 None" % (bad,), bp.price_or_none(bad), None)


# ---- 3. 一列壞掉的 Date 不可以殺掉整天的收盤價 ----
#
# 這是 build 26 修的第一件。先前 `roc_to_ad(r.get("Date"))` 直接 raise，
# 1389 列裡有一列怪怪的就整個 job 失敗、一整天沒有收盤價。

def test_one_bad_date_is_skipped():
    tw = rows(1000)
    tw[500]["Date"] = "壞掉的日期"
    out, skipped = build_ok("壞掉那一列被跳過，不是整個中止（不可以 raise）",
                            sources(tw, tpex(800)), today=TODAY)
    eq("壞掉那一列被跳過，剩下的都寫出來了", len(out), 1799)
    eq("而且被算進 skipped", skipped, 1)
    ok("其餘的列都還在", "1000" in out and "1999" in out)

    # 跟「壞掉的收盤價」待遇一致——這一條就是當初不一致的地方
    tw2 = rows(1000)
    tw2[500]["ClosingPrice"] = "----"
    out2, skipped2 = build_ok("壞價格那一列也是跳過", sources(tw2, tpex(800)), today=TODAY)
    eq("壞價格與壞日期的待遇一樣（都是跳過並計數）", (len(out2), skipped2), (1799, 1))

    # 但整個來源的 Date 都壞掉＝格式變了，必須中止（全部跳過 → 撞下限）
    tw3 = rows(1000)
    for r in tw3:
        r["Date"] = "x"
    expect_exit("整個來源的日期都壞掉 → 中止（不會寫出半個市場）",
                lambda: bp.build(sources(tw3, tpex(800)), today=TODAY),
                "低於各來源下限的總和")


# ---- 4. 每個來源各自的下限 ----
#
# 先前兩邊共用 MIN_ROWS = 500，而 TWSE 實測約 1389 筆——500 只有它的 36%。

def test_per_source_floor():
    ok("TWSE 的下限明顯高於 TPEx", bp.MIN_ROWS["TWSE"] > bp.MIN_ROWS["TPEx"])
    ok("TWSE 的下限不是 500 那種鬆數字", bp.MIN_ROWS["TWSE"] >= 900,
       "現在是 %s" % bp.MIN_ROWS["TWSE"])
    expect_exit("TWSE 只回 600 筆（少 57%）→ 中止",
                lambda: bp.build(sources(rows(600), tpex(1000)), today=TODAY),
                "低於下限")
    expect_exit("TPEx 只回 400 筆 → 中止",
                lambda: bp.build(sources(rows(1300), tpex(400)), today=TODAY),
                "低於下限")
    expect_exit("來源回的不是陣列 → 中止",
                lambda: bp.build(sources({"oops": 1}, tpex(1000)), today=TODAY),
                "非陣列")
    out, _ = build(sources(rows(1300), tpex(1000)), today=TODAY)
    eq("正常筆數會過", len(out), 2300)


# ---- 5. 跟上一版比：少了一大批也要擋 ----

def test_shrink_vs_previous():
    full = sources(rows(1300), tpex(1000))          # 2300 檔
    out, _ = build(full, prev_count=2386, today=TODAY)
    eq("2300 vs 上一版 2386（96%）→ 過", len(out), 2300)

    expect_exit("只剩上一版的 70% → 中止",
                lambda: bp.build(sources(rows(1000), tpex(700)), prev_count=2386, today=TODAY),
                "視為異常")
    # 沒有上一版（第一次跑）就只靠絕對下限
    out2, _ = build(sources(rows(1000), tpex(700)), prev_count=None, today=TODAY)
    eq("沒有上一版時不比較", len(out2), 1700)
    eq("容許比例是 0.8", bp.SHRINK_TOLERANCE, 0.8)


# ---- 6. 資料源凍結 ----
#
# 一直回同一天的舊資料 → build 成功 → 內容沒變 → 不 commit → 全綠 → 沒人發現。

def test_frozen_source():
    old = rows(1300, date="1151101")                # 2026-11-01
    msg = expect_exit("最新日期是 19 天前 → 中止並說出原因",
                      lambda: bp.build(sources(old, tpex(1000, date="1151101")), today=TODAY),
                      "資料源可能凍結")
    ok("訊息裡寫出了那個日期與天數", "2026-11-01" in msg and "19 天" in msg, msg)

    # 剛好在容許範圍內
    recent = rows(1300, date="1151110")             # 2026-11-10，距今 10 天
    out, _ = build(sources(recent, tpex(1000, date="1151110")), today=TODAY)
    eq("剛好 10 天 → 過（連假要撐得過去）", len(out), 2300)
    eq("門檻是 10 天", bp.MAX_STALE_DAYS, 10)

    # 不給 today 就不檢查（本機拿舊資料測的時候不該被擋）
    out2, _ = build(sources(old, tpex(1000, date="1151101")), today=None)
    eq("today 是 None 時不檢查新鮮度", len(out2), 2300)


# ---- 7. 兩個交易所的日期可以不一樣，也可以一樣 ----
#
# TWSE 落後一個交易日**不是結構性的，是「幾點抓」決定的**：2026-11-21 台北 02:06
# 那次是 TWSE 11-19 ＋ TPEx 11-20（兩個日期），09:27 那次就只有 11-20 一個。
# 所以兩種都得支援，不能寫死「一定有兩個日期」。

def test_two_dates_or_one():
    """**build 29 把這條反過來了。**

    原本的斷言是「兩個交易所不同日期時，各自保留自己的」。那在 cron 一天
    只跑一次、而且因為誤點一律落在台北午夜前後時是對的——那個時間點兩邊
    一定都發布了，日期不同只可能是端點本身落後（舊的 TWSE OpenAPI）。

    build 29 把 cron 改成一天三槽，第一槽是**台北 16:29**。那個時間點
    很可能上市已經發布、上櫃還沒有。這時候寫檔會做出一份「上市 12-28、
    上櫃 12-27」的混日期檔案，而且會 commit、會據此送通知——然後四小時後
    的下一槽再寫一次、再送一次。同一天兩個半套狀態。

    所以現在不一致就不寫，等下一槽。`build_history` 的 one_day() 為了
    一模一樣的理由早就這樣做了（見 test_one_day_needs_both_markets）。

    **代價講清楚**：某一邊真的整天掛掉時，另一邊那天的收盤價也不會進來。
    那是罕見狀況，而 MAX_STALE_DAYS=10 的凍結守門會在撐太久時讓整支紅掉。
    """
    hit = []
    try:
        with quiet():
            build(sources(rows(1300, date="1151119"), tpex(1000, date="1151120")),
                  today=TODAY)
    except bp.NotReadyYet as e:
        hit.append(str(e))
    eq("兩個交易所日期不同 → 丟 NotReadyYet、不寫檔", len(hit), 1)
    ok("訊息要說出是誰跟誰（給公開 log 看，只有來源名與日期）",
       hit and "TWSE 2026-11-19" in hit[0] and "TPEx 2026-11-20" in hit[0],
       str(hit))

    # **不可以是 SystemExit 的子類**：那會讓整個 job 失敗、GitHub 寄信，
    # 而這只是「再等四小時」。
    ok("NotReadyYet 不是 SystemExit", not issubclass(bp.NotReadyYet, SystemExit))
    ok("NotReadyYet 不是 BaseException 直系以外的東西",
       issubclass(bp.NotReadyYet, Exception))

    # 其他守門維持 SystemExit——那些是真的出事了。
    for name, bad in (
            ("筆數低於下限", lambda: build(sources(rows(10), tpex(1000)), today=TODAY)),
            ("比上一版縮水", lambda: build(sources(rows(1300), tpex(1000)),
                                      prev_count=9000, today=TODAY)),
            ("資料源凍結", lambda: build(sources(rows(1300, date="1150101"),
                                             tpex(1000, date="1150101")),
                                     today=TODAY)),
    ):
        got = None
        try:
            with quiet():
                bad()
        except BaseException as e:
            got = type(e).__name__
        eq("%s 仍然是 SystemExit" % name, got, "SystemExit")

    out2, _ = build(sources(rows(1300, date="1151120"), tpex(1000, date="1151120")),
                    today=TODAY)
    eq("對齊時照常寫，而且只有一個日期",
       sorted({v[2] for v in out2.values()}), ["2026-11-20"])


def test_ready_output():
    """`ready` 要寫進 $GITHUB_OUTPUT，workflow 的四個步驟靠它決定跳不跳。

    **不跳的話反而更糟**：build_prices 沒寫檔，但 build_market 會照樣把它
    自己的 MI_INDEX 新日期寫進 market.json，正好做出要防的那種落差。
    """
    import tempfile
    fd, path = tempfile.mkstemp()
    os.close(fd)
    old = os.environ.get("GITHUB_OUTPUT")
    os.environ["GITHUB_OUTPUT"] = path
    try:
        bp.set_output("ready", "false")
        bp.set_output("ready", "true")
        with io.open(path, encoding="utf-8") as f:
            got = f.read()
        eq("兩次都寫進去（append，不是覆寫）", got, "ready=false\nready=true\n")
    finally:
        if old is None:
            os.environ.pop("GITHUB_OUTPUT", None)
        else:
            os.environ["GITHUB_OUTPUT"] = old
        os.unlink(path)

    # 沒有這個環境變數時不可以爆（本機直接跑腳本就是這種情況）
    old2 = os.environ.pop("GITHUB_OUTPUT", None)
    try:
        bp.set_output("ready", "true")
        ok("本機沒有 GITHUB_OUTPUT 時安靜跳過", True)
    except Exception as e:
        ok("本機沒有 GITHUB_OUTPUT 時安靜跳過", False, repr(e))
    finally:
        if old2 is not None:
            os.environ["GITHUB_OUTPUT"] = old2


def test_workflow_gates_on_ready():
    """workflow 的四個步驟都要掛 if，而且 build_prices 那一步要有 id。"""
    import re
    with io.open(os.path.join(ROOT, ".github/workflows/prices.yml"),
                 encoding="utf-8") as f:
        wf = f.read()
    ok("build_prices 那一步有 id: prices", re.search(r"id:\s*prices", wf) is not None)
    n = wf.count("if: steps.prices.outputs.ready != 'false'")
    eq("四個下游步驟都掛了 if", n, 4)
    for step in ("抓取族群頁的市場資料", "追加今天的漲跌幅到歷史檔",
                 "有變動才 commit", "送收盤通知"):
        seg = wf.split("- name: " + step)[1].split("- name:")[0]
        ok("「%s」掛了 if" % step,
           "if: steps.prices.outputs.ready != 'false'" in seg, seg[:120])

    # cron：三槽、都避開整點
    crons = re.findall(r"- cron: '([^']+)'", wf)
    eq("三個時段", len(crons), 3)
    for c in crons:
        ok("避開整點：%s" % c, not c.startswith("0 "), c)
    ok("cancel-in-progress 必須是 false（三槽會重疊，true 會砍掉正在 push 的那個）",
       "cancel-in-progress: false" in wf)


# ---- 8. 輸出格式 ----

def test_shape():
    out, _ = build(sources(rows(1300), tpex(1000)), today=TODAY)
    for code, row in list(out.items())[:5]:
        ok("每一筆都是 [名稱, 收盤價, 日期]",
           isinstance(row, list) and len(row) == 3
           and isinstance(row[0], str) and isinstance(row[1], float)
           and isinstance(row[2], str), repr(row))
    ok("收盤價四捨五入到小數兩位", out["1000"][1] == 100.5)
    # 兩邊代號零重疊是實測結論；萬一重疊，後面的來源會蓋掉前面的
    eq("上市與上櫃的代號在這份假資料裡不重疊",
       len(out), 2300)


# ---- 9. previous_count ----

def test_previous_count():
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "prices.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"2330": ["台積電", 1000.0, "2026-11-20"]}, f)
        eq("讀得到上一版的檔數", bp.previous_count(p), 1)
        with open(p, "w", encoding="utf-8") as f:
            f.write("{{{壞掉")
        eq("壞掉的檔案回 None（不要讓它擋住今天的更新）", bp.previous_count(p), None)
        eq("不存在的檔案回 None", bp.previous_count(os.path.join(d, "nope.json")), None)
        with open(p, "w", encoding="utf-8") as f:
            f.write("{}")
        eq("空物件回 None（當成沒有上一版）", bp.previous_count(p), None)


# ---- 10. MI_INDEX 的回應要轉成跟 OpenAPI 同一種形狀 ----
#
# build 27 把上市的來源從 OpenAPI 的 STOCK_DAY_ALL 換成網站的 MI_INDEX，
# 因為前者是隔夜批次、落後一個交易日（專案文件記了三次「TWSE 結構性落後」
# ——那是錯的，是端點造成的）。
#
# 兩邊的回應形狀不同，所以在**邊界**轉換；build() 一個字都沒改。
# 這一組就是鎖住那個轉換。

def mi_payload(rows=None, date="20261222", title="115年12月22日 每日收盤行情(全部)",
               fields=None):
    """造一份 MI_INDEX 形狀的回應。"""
    f = fields if fields is not None else [
        "證券代號", "證券名稱", "成交股數", "收盤價", "漲跌價差", "本益比"]
    data = rows if rows is not None else [
        ["2330", "台積電", "1,000", "2,145.00", "-50.00", "21.83"],
        ["1101", "台泥", "500", "23.65", "0.30", "67.57"],
        ["00625K", "富邦上証正2", "0", "--", "0.00", "0.00"],
    ]
    return {"stat": "OK", "date": date,
            "tables": [{"title": "價格指數", "fields": ["指數"], "data": []},
                       {"title": title, "fields": f, "data": data}]}


def test_normalize_twse():
    out = bp.normalize_twse(mi_payload())
    eq("轉出三列", len(out), 3)
    eq("欄位名稱跟 OpenAPI 那邊一致（build() 靠這些 key 取值）",
       sorted(out[0].keys()), ["ClosingPrice", "Code", "Date", "Name"])
    for k in ("Code", "Name", "ClosingPrice", "Date"):
        ok("有 %s 這個 key" % k, k in out[0], "實際是 %s" % sorted(out[0].keys()))
    eq("代號", out[0].get("Code"), "2330")
    eq("名稱", out[0].get("Name"), "台積電")
    eq("收盤價原樣帶過去（千分位由 price_or_none 處理）", out[0].get("ClosingPrice"), "2,145.00")
    # 日期在回應的 date 欄（西元 8 碼），要轉成民國 7 碼才跟其他來源一致
    eq("西元 20261222 → 民國 1151222", out[0].get("Date"), "1151222")
    # 用 date_or_none 不用 roc_to_ad：前者解不出來回 None，後者會 raise，
    # 而 raise 會讓整支測試噴 traceback，紀錄上看不出是哪一條斷言在講話。
    eq("轉出來的日期 build() 解得開", bp.date_or_none(out[0].get("Date")), "2026-12-22")
    eq("每一列的日期都一樣（MI_INDEX 的日期在表頭不在列裡）",
       len({r.get("Date") for r in out}), 1)

    # 轉出來的東西餵進 build()，要跟 OpenAPI 形狀的來源得到一樣的結果。
    # **代號要是唯一的**：重複的代號會互相覆蓋，去重後撞上筆數下限
    #（第一版就是這樣寫錯的）。
    many = [["%04d" % (3000 + i), "測試%d" % i, "1,000", "100.50", "0.50", "15.0"]
            for i in range(1000)]
    mi_rows = bp.normalize_twse(mi_payload(rows=[
        ["2330", "台積電", "1,000", "2,145.00", "-50.00", "21.83"],
        ["00625K", "富邦上証正2", "0", "--", "0.00", "0.00"],
    ] + many))
    openapi_rows = [{"Code": "2330", "Name": "台積電", "ClosingPrice": "2,145.00",
                     "Date": "1151222"}] + [
        {"Code": "%04d" % (3000 + i), "Name": "測試%d" % i,
         "ClosingPrice": "100.50", "Date": "1151222"} for i in range(1000)]

    # **兩邊的日期要對齊。** mi_payload() 用 20261222（→1151222），而 tpex() 的
    # 預設是 1151120——build 29 起日期不一致會丟 NotReadyYet，不寫檔。
    # 那是 fixture 的隨意值，不是這條測試要講的事，所以直接對齊。
    a, _ = build_ok("MI_INDEX 形狀建得出來",
                    sources(mi_rows, tpex(800, date="1151222")), today=TODAY)
    b, _ = build_ok("OpenAPI 形狀建得出來",
                    sources(openapi_rows, tpex(800, date="1151222")), today=TODAY)
    eq("兩種形狀對 2330 的結果一樣", a.get("2330"), b.get("2330"))
    eq("兩種形狀的檔數一樣", len(a), len(b))
    ok("沒成交那一列（收盤價 '--'）被跳過", "00625K" not in a)
    # build_ok 失敗時回 {}，所以這裡一律走 .get()——直接 a["2330"] 會變成 KeyError，
    # 整支測試噴 traceback，紀錄上就看不出是哪一條斷言在講話。（實際踩到過。）
    eq("台積電的收盤價解得出來（千分位）", (a.get("2330") or [None, None])[1], 2145.0)


def test_normalize_twse_guards():
    expect_exit("找不到「每日收盤行情」表 → 中止",
                lambda: bp.normalize_twse({"date": "20261222", "tables": [
                    {"title": "價格指數", "fields": [], "data": []}]}),
                "找不到")
    expect_exit("回應根本不是物件 → 中止",
                lambda: bp.normalize_twse([1, 2, 3]), "找不到")
    expect_exit("少了「收盤價」欄 → 中止",
                lambda: bp.normalize_twse(mi_payload(
                    rows=[["2330", "台積電", "1,000"]],
                    fields=["證券代號", "證券名稱", "成交股數"])),
                "收盤價")
    expect_exit("日期壞掉 → 中止",
                lambda: bp.normalize_twse(mi_payload(date="")), "日期")
    expect_exit("日期不是 8 碼 → 中止",
                lambda: bp.normalize_twse(mi_payload(date="2026122")), "日期")


def test_sources_use_mi_index():
    """結構性：不要有人把上市的來源改回那個落後一天的端點。"""
    tw = [x for x in bp.SOURCES if x[0] == "TWSE"][0]
    url = tw[1]
    ok("上市用的是 MI_INDEX", "MI_INDEX" in url, url)
    ok("而且帶 ALLBUT0999（不然會拿到四萬多列權證）", "ALLBUT0999" in url, url)
    ok("不再用 STOCK_DAY_ALL（那支是隔夜批次，落後一個交易日）",
       "STOCK_DAY_ALL" not in url, url)
    ok("不寫死 date（不帶就是最新一個交易日）", "date=" not in url, url)
    eq("TWSE 這一筆有指定正規化函式", tw[5], "twse_mi_index")
    tp = [x for x in bp.SOURCES if x[0] == "TPEx"][0]
    eq("上櫃那一筆不需要正規化（本來就是 OpenAPI 形狀，而且不落後）", tp[5], None)


def run():
    test_roc()
    test_price()
    test_one_bad_date_is_skipped()
    test_per_source_floor()
    test_shrink_vs_previous()
    test_frozen_source()
    test_two_dates_or_one()
    test_ready_output()
    test_workflow_gates_on_ready()
    test_shape()
    test_previous_count()
    test_normalize_twse()
    test_normalize_twse_guards()
    test_sources_use_mi_index()

    print("通過 %d 項" % passed)
    if failures:
        print("\n失敗 %d 項：" % len(failures))
        for f in failures:
            print("  ❌ " + f)
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    run()
