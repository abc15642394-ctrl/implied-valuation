#!/usr/bin/env python3
"""把近三個月的**每日漲跌幅**存成 docs/history.json。

    python3 .github/scripts/build_history.py --backfill 90   # 一次性回補
    python3 .github/scripts/build_history.py                 # 每日追加一天

## 為什麼存漲跌幅而不是收盤價

走勢圖要畫的是「這段期間誰漲得多」，而**拿頭尾收盤價相除是錯的**：
除權息日股價會跳空下跌，但那不是真的跌，而台股 7–9 月是除權息旺季。

官方的「漲跌價差」是以**除權息參考價**為基準算的，所以：

    當日漲跌%   = 漲跌 ÷ (收盤 − 漲跌)
    區間相對漲幅 = Π(1 + 當日漲跌%) − 1

把每日漲跌串起來，結果自動等於還原股價的報酬，不必另外抓除權息資料。
實測驗證：12-22 的漲跌價差推回的前收 = 2195.00／23.95／3830.00，
跟 12-21 的實際收盤一字不差。

## 為什麼不從 prices.json 追加

`prices.json` 只有收盤價，沒有漲跌價差。多一次請求換掉一個靜默的錯誤，划算。
`prices.json` 的格式維持不動（既有的 app 與五套測試都靠它）。

## 兩個市場一定要同一天

這一支只收「兩邊都有資料」的日期。上市與上櫃各自公布，某一天只有一邊有資料時
就整天跳過——不然同一個族群裡的上市成員比的是 A 日、上櫃成員比的是 B 日，
平均出來的數字沒有意義。
"""
import argparse, datetime, http.client, json, re, sys, time, urllib.error, urllib.parse, urllib.request

OUT = "docs/history.json"
# 走勢圖要畫三個月 ＝ 約 60 個交易日。上限訂 70 是留一點餘裕，
# 同時擋住檔案無限長大——實測 60 天 × 2361 檔約 500KB，手機要下載的就是這個。
KEEP_DAYS = 70
MIN_ROWS = {"TWSE": 900, "TPEx": 600}
SLEEP = 1.5          # 打官方站之間的間隔，回補時會打一百多次


# ---- 瞬斷就重試 ----
#
# **2026-12-24 真的發生過**：build_market 讀櫃買產業別時連線斷在半路
# （IncompleteRead，89720 bytes read, 996960 more expected），整支掛掉。
# 那一步是 continue-on-error，所以 workflow 看起來是綠的，但 market.json
# 與 indices.json 卡在前一天，而 prices.json 已經往前走了——兩個分頁的
# 日期對不上，而且**沒有任何人會收到通知**。隔天的排程才自己補回來。
#
# 一次瞬斷不該丟掉整天的資料，所以退避重試。
RETRIES = 3          # 總共試幾次（含第一次）
RETRY_WAIT = 2.0     # 第一次重試前等幾秒，之後加倍

# 會自己好的失敗：連線斷掉／被對方關掉、逾時、對方 5xx、讀到一半的 JSON。
# （IncompleteRead 與 RemoteDisconnected 都是 HTTPException 的子類。）
TRANSIENT = (urllib.error.URLError, http.client.HTTPException,
             TimeoutError, ConnectionError, json.JSONDecodeError)


def short_name(url):
    """給 log 用的短名字。去掉 query string——日期之類的參數是雜訊。"""
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "request"


def with_retry(label, call):
    """暫時性的失敗就退避重試，其他一律直接往上丟。

    **4xx 不重試**：那是我們自己送錯了（網址、參數），重試只是白等三次。
    5xx 要重試，那是對方的問題，通常過幾秒就好。

    log 只印 label 與例外的類別名稱。**Actions 的 log 是公開的**，
    這裡絕不可以印出回應內容。
    """
    for attempt in range(1, RETRIES + 1):
        try:
            return call()
        except TRANSIENT as e:
            if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500:
                raise
            if attempt == RETRIES:
                raise
            wait = RETRY_WAIT * (2 ** (attempt - 1))
            print("  %s 第 %d 次失敗（%s），%.0f 秒後重試"
                  % (label, attempt, type(e).__name__, wait))
            time.sleep(wait)


def fetch(url):
    def once():
        req = urllib.request.Request(
            url, headers={"User-Agent": "implied-valuation-bot"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    return with_retry(short_name(url), once)


def post_form(url, fields):
    """櫃買網站自己用的端點只吃 form-urlencoded（build_market.py 有一份一樣的）。"""
    data = urllib.parse.urlencode(fields).encode("utf-8")

    def once():
        req = urllib.request.Request(url, data=data, headers={
            "User-Agent": "implied-valuation-bot",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    return with_retry(short_name(url), once)


def to_float(v):
    try:
        return float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def pct_of(close, change):
    """當日漲跌%。用官方的漲跌價差回推前收，所以除權息日自然是對的。"""
    if close is None or change is None:
        return None
    prev = close - change
    if prev <= 0:
        return None
    return round(change / prev * 100, 2)


TWII_KEY = "_TWII"      # 加權指數在 history.json 裡用的假代號
TPEX_KEY = "_TPEX"      # 櫃買指數的假代號（上櫃族群要比的是它，不是加權指數）

# 櫃買指數。跟 build_market.py 用同一支端點，理由見那邊的註解。
URL_TPEX_SECTINX = "https://www.tpex.org.tw/www/zh-tw/indexInfo/sectinx"


def mi_tables(payload, needle):
    tables = payload.get("tables") if isinstance(payload, dict) else None
    return [t for t in (tables or []) if needle in str(t.get("title", ""))]


def twii_pct(payload):
    """加權指數當天的漲跌%。抓不到回 None（那天就不畫 benchmark，不要瞎掰）。

    **一定要連同每日序列一起存。** 只存「今天的漲跌%」的話，走勢圖的圖例會
    把它跟別條線的「區間累積漲幅」並排顯示——−2.16% 擺在 +19.10% 旁邊，
    看起來像同一種東西，其實一個是一天、一個是十天。那是會誤導人的。
    """
    hit = mi_tables(payload, "價格指數")
    if not hit:
        return None
    t = hit[0]
    idx = {f: i for i, f in enumerate(t.get("fields") or [])}
    for need in ("指數", "漲跌百分比(%)", "漲跌(+/-)"):
        if need not in idx:
            return None
    for r in t.get("data") or []:
        if str(r[idx["指數"]]).strip() != "發行量加權股價指數":
            continue
        v = to_float(r[idx["漲跌百分比(%)"]])
        if v is None:
            return None
        sign = str(r[idx["漲跌(+/-)"]])
        if "green" in sign or "-" in sign:
            v = -abs(v)
        return round(v, 2)
    return None


def twse_day(day):
    """上市某一天的 {代號: 漲跌%}，外加加權指數（鍵是 _TWII）。
    那一天沒有資料回 None。"""
    url = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
           "?date=%s&type=ALLBUT0999&response=json" % day.strftime("%Y%m%d"))
    payload = fetch(url)
    hit = mi_tables(payload, "每日收盤行情")
    if not hit or not hit[0].get("data"):
        return None
    t = hit[0]
    idx = {f: i for i, f in enumerate(t.get("fields") or [])}
    for need in ("證券代號", "收盤價", "漲跌價差", "漲跌(+/-)"):
        if need not in idx:
            raise SystemExit("上市 %s 的收盤行情表少了「%s」欄，中止" % (day, need))
    out = {}
    for r in t["data"]:
        code = str(r[idx["證券代號"]]).strip()
        close = to_float(r[idx["收盤價"]])
        chg = to_float(r[idx["漲跌價差"]])
        if chg is not None:
            # 漲跌價差那一欄沒有正負號，正負在「漲跌(+/-)」那一欄的 HTML 裡
            sign = str(r[idx["漲跌(+/-)"]])
            if "green" in sign or "-" in sign:
                chg = -abs(chg)
        p = pct_of(close, chg)
        if code and p is not None:
            out[code] = p
    if not out:
        return None
    tw = twii_pct(payload)
    if tw is not None:
        out[TWII_KEY] = tw
    return out


def tpex_index_pct(day):
    """櫃買指數某一天的漲跌%。抓不到回 None（那天不畫這條 benchmark）。

    ## 為什麼上櫃族群需要它

    第一版只有加權指數，上櫃的族群只能跟它比——**比錯對象**。
    櫃買指數跟加權指數不是同一回事（12-23 一個 −4.63%、一個 −2.16%）。

    ## 為什麼用 sectinx 逐日抓，而不是 inx 月查詢

    姊妹端點 `inx`（月查詢）一次給一整個月，回補只要 4 次請求、看起來划算，
    但有兩個問題：

      1. **`inx` 不檢查日期格式**。實測送 `20261001` 它回 `stat='ok'`，
         直接給最新一個月——錯了卻看起來完全正常。`sectinx` 會回
         `stat='參數輸入錯誤'`，老實得多。
      2. 月查詢要自己處理「追加的那一天落在上個月」的邊界（每月第一個交易日
         就會踩到）。逐日抓沒有這個邊界。

    逐日的代價是回補多打 60 次、每天多打 1 次，換掉兩個會安靜出錯的地方，划算。

    ## 回應自己標的日期一定要核對

    date 送空字串時 `sectinx` 不報錯，直接回**今天**的。不核對的話，
    那份資料會被當成你要的那一天寫進檔案。
    """
    payload = post_form(URL_TPEX_SECTINX,
                        {"date": day.strftime("%Y/%m/%d"), "id": "", "response": "json"})
    if str(payload.get("stat") or "").strip() != "ok":
        return None
    tables = payload.get("tables") or []
    t = tables[0] if tables else None
    if not isinstance(t, dict):
        return None
    want = "%d/%02d/%02d" % (day.year - 1911, day.month, day.day)
    if str(t.get("date") or "").strip() != want:
        return None
    idx = {str(f).strip(): i for i, f in enumerate(t.get("fields") or [])}
    if "類股名稱" not in idx or "收市" not in idx or "漲跌" not in idx:
        return None
    for r in t.get("data") or []:
        if str(r[idx["類股名稱"]]).strip() != "櫃買指數":
            continue
        # 漲跌那一欄是**點數**，所以跟個股一樣用 pct_of 回推前收
        return pct_of(to_float(r[idx["收市"]]), to_float(r[idx["漲跌"]]))
    return None


def tpex_day(day):
    """上櫃某一天的 {代號: 漲跌%}。那一天沒有資料回 None。

    **櫃買指數不在這裡抓**，在 one_day()。這一支維持「一次請求、純解析」，
    測試餵一份假回應就能驗完；混進第二次請求的話，測假資料時它會真的連網。
    """
    url = ("https://www.tpex.org.tw/www/zh-tw/afterTrading/otc"
           "?date=%s&type=EW&response=json" % day.strftime("%Y/%m/%d"))
    payload = fetch(url)
    tables = payload.get("tables") if isinstance(payload, dict) else None
    if not tables or not tables[0].get("data"):
        return None
    t = tables[0]
    # 上櫃的欄名帶著全形空白與 <br>，所以用「去空白之後比對」而不是硬比
    idx = {}
    for i, f in enumerate(t.get("fields") or []):
        idx[re.sub(r"\s|<br>", "", str(f))] = i
    for need in ("代號", "收盤", "漲跌"):
        if need not in idx:
            raise SystemExit("上櫃 %s 的收盤表少了「%s」欄，中止" % (day, need))
    out = {}
    for r in t["data"]:
        code = str(r[idx["代號"]]).strip()
        p = pct_of(to_float(r[idx["收盤"]]), to_float(r[idx["漲跌"]]))
        if code and p is not None:
            out[code] = p
    return out or None


def one_day(day, verbose=True):
    """兩個市場都有資料才算數，回 (日期字串, {代號: 漲跌%})；否則 None。"""
    tw = twse_day(day)
    if tw is None:
        return None
    time.sleep(SLEEP)
    tp = tpex_day(day)
    if tp is None:
        return None
    if len(tw) < MIN_ROWS["TWSE"] or len(tp) < MIN_ROWS["TPEx"]:
        # 半天交易或資料殘缺。**跳過整天，不要只寫一半**——那會讓那一天的
        # 族群平均少掉一個市場的成員，而且是安靜的。
        if verbose:
            print("  %s 筆數異常（上市 %d／上櫃 %d），整天跳過" % (day, len(tw), len(tp)))
        return None
    merged = dict(tw)
    merged.update(tp)
    # 櫃買指數。**放在筆數檢查之後**，這樣它不會把 len(tp) 墊高一筆、
    # 影響「這一天資料是不是殘缺」的判斷。抓不到就不放，那天的 benchmark
    # 是 None，陣列長度仍然對齊（merge_into 會補 None）。
    time.sleep(SLEEP)
    ip = tpex_index_pct(day)
    if ip is not None:
        merged[TPEX_KEY] = ip
    elif verbose:
        print("  %s 沒抓到櫃買指數，那天不畫這條 benchmark" % day)
    return day.isoformat(), merged


def merge_into(hist, date, pct):
    """把一天併進 history。dates 保持由舊到新排序，每一檔的陣列長度一致。"""
    dates = list(hist.get("dates") or [])
    px = dict(hist.get("pct") or {})
    if date in dates:
        i = dates.index(date)
    else:
        dates.append(date)
        dates.sort()
        i = dates.index(date)
        for code in px:
            px[code] = px[code][:i] + [None] + px[code][i:]
    for code in set(px) | set(pct):
        row = px.get(code)
        if row is None:
            row = [None] * len(dates)
        while len(row) < len(dates):
            row.append(None)
        row[i] = pct.get(code)
        px[code] = row
    return {"dates": dates, "pct": px}


def trim(hist, keep):
    dates = hist.get("dates") or []
    if len(dates) <= keep:
        return hist
    cut = len(dates) - keep
    return {"dates": dates[cut:],
            "pct": {c: v[cut:] for c, v in (hist.get("pct") or {}).items()}}


def read_json(path, fallback=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return fallback


def write(hist):
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    import os
    print("寫出 %s：%d 個交易日 × %d 檔，%.0f KB"
          % (OUT, len(hist["dates"]), len(hist["pct"]), os.path.getsize(OUT) / 1024))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0,
                    help="要回補幾個交易日（一次性，在本機跑）")
    args = ap.parse_args()

    hist = read_json(OUT, {"dates": [], "pct": {}})
    have = set(hist.get("dates") or [])

    if args.backfill:
        day = datetime.date.today()
        got = 0
        tried = 0
        while got < args.backfill and tried < args.backfill * 3:
            tried += 1
            if day.weekday() < 5 and day.isoformat() not in have:
                res = one_day(day)
                if res:
                    hist = merge_into(hist, res[0], res[1])
                    got += 1
                    print("  %s 收進 %d 檔（第 %d/%d 天）"
                          % (res[0], len(res[1]), got, args.backfill))
                time.sleep(SLEEP)
            day -= datetime.timedelta(days=1)
        if got == 0:
            raise SystemExit("一天都沒抓到，中止不寫檔")
        write(trim(hist, KEEP_DAYS))
        return

    # 每日：從今天往回找「兩個市場都有、而且還沒收過」的第一天
    day = datetime.date.today()
    for _ in range(10):
        if day.weekday() < 5 and day.isoformat() not in have:
            res = one_day(day)
            if res:
                hist = merge_into(hist, res[0], res[1])
                print("  追加 %s：%d 檔" % (res[0], len(res[1])))
                write(trim(hist, KEEP_DAYS))
                return
            time.sleep(SLEEP)
        day -= datetime.timedelta(days=1)
    print("最近 10 天都沒有新的交易日可以追加，什麼都不做。")


if __name__ == "__main__":
    main()
