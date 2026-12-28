#!/usr/bin/env python3
"""把「篩選要用的那幾個欄位」合併成 docs/market.json、indices.json、eps-history.json。

這一支服務的是**族群排行榜**那一頁：它要回答「今天哪一群在動、那一群的公司
值不值得花時間跑 DCF」，所以需要本益比、近四季 EPS、月營收年增率與產業歸屬。

## 跟 build_prices.py 的分工

build_prices.py 只管收盤價（docs/prices.json，既有的 app 與四套測試都靠它，
格式一個字都不動）。這一支讀它寫出來的收盤價，再疊上其他欄位。
所以 workflow 裡**必須排在 build_prices.py 後面**。

## 紀律沿用 build_prices.py（那一套已經驗證有效）

  • 純函式 build_*() 與 main() 分開，純函式不碰網路，測試餵假資料就能驗完
  • 每個來源各自的筆數下限，不要用一個共用的鬆數字
  • 跟上一版比不能少太多（絕對下限擋不住「少了三成」）
  • 資料太舊就中止（資料源凍結會成功、不 commit、全綠，沒有人會發現）
"""
import datetime, http.client, json, os, time, urllib.error, urllib.parse, urllib.request

OUT_MARKET = "docs/market.json"
OUT_INDICES = "docs/indices.json"
OUT_EPS = "docs/eps-history.json"
PRICES = "docs/prices.json"

# 上市的收盤行情（含本益比）。跟 build_prices.py 用同一個端點，理由見那邊的註解。
URL_TWSE_MI = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
               "?type=ALLBUT0999&response=json")
URL_TPEX_QUOTES = ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes")
URL_TPEX_PE = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
URL_TWSE_REV = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
URL_TPEX_REV = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"
URL_TWSE_IND = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
URL_TPEX_IND = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
URL_TWSE_EPS = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
URL_TPEX_EPS = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci"

# 上櫃的官方產業類指數。**這一支不在 OpenAPI 目錄裡**——那份目錄的 225 個端點
# 全掃過，一支產業指數都沒有。它是櫃買網站自己用的端點，請求格式是攔截網頁
# 送出的 XHR 得到的（form-urlencoded，date 要斜線格式，見 parse_tpex_sectors）。
#
# ## 一條教訓：猜端點名稱猜不到，不等於它不存在
#
# 前一版這裡寫死「上櫃完全沒有官方類指數」，依據是猜了四個端點名稱（全部 302
# 回 HTML）。那是「猜不到」，不是「不存在」。正確的查法是從網站的選單一層層
# 點下去、看它自己送什麼請求。
URL_TPEX_SECTINX = "https://www.tpex.org.tw/www/zh-tw/indexInfo/sectinx"
TPEX_INDEX_NAME = "櫃買指數"   # sectinx 回應的最後一列是指數本身，不是產業
TPEX_SECT_MIN = 18     # 實測 22 個產業類指數。少一大半要當成格式變了
TPEX_MATCH_MIN = 18    # 實測對上 21 個上櫃產業（28 個裡有 7 個櫃買沒發指數）

# 每個來源的下限。取各來源實測值的七成左右（2026-12-22 實測）。
MIN_ROWS = {
    "twse_mi": 950,    # 實測 1406
    "tpex_pe": 600,    # 實測 899
    "tpex_quotes": 600,  # 實測 1030（上櫃收盤報價，eps4q 要用它的收盤價）
    "twse_rev": 700,   # 實測 1090
    "tpex_rev": 600,   # 實測 900
    "twse_ind": 700,   # 實測 1101
    "tpex_ind": 600,   # 實測 903
    "twse_eps": 700,   # 實測 1056
    "tpex_eps": 600,   # 實測 896
}

SHRINK_TOLERANCE = 0.8     # 跟上一版比，少於這個比例就中止
MAX_STALE_DAYS = 10        # 最新日期距今超過這麼多天，視為資料源凍結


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
    """POST 一個 form-urlencoded 請求。櫃買網站自己用的端點只吃這一種。

    **送 JSON body 不行**：會回 200、但完全忽略 date，直接給最新一期。
    """
    data = urllib.parse.urlencode(fields).encode("utf-8")

    def once():
        req = urllib.request.Request(url, data=data, headers={
            "User-Agent": "implied-valuation-bot",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    return with_retry(short_name(url), once)


def iso_to_roc(date_iso):
    """2026-12-23 → 115/12/23。sectinx 的回應用這個格式標日期。"""
    y, m, d = str(date_iso).split("-")
    return "%d/%s/%s" % (int(y) - 1911, m, d)


def fetch_tpex_sectors(date_iso):
    """抓某一天的上櫃官方產業類指數。

    ## ⚠️ date 一定要是 'YYYY/MM/DD'（斜線）

    實測三種寫法（2026-12-23）：

        date=2026/10/01  → stat='ok'，表日期 115/10/01   ← 只有這個對
        date=20261001    → stat='參數輸入錯誤'
        date=2026-10-01  → stat='參數輸入錯誤'
        date=（空字串）    → stat='ok'，表日期 115/12/23   ← **安靜地回今天**

    所以 `sectinx` 這一支格式錯會老實報錯，**真正的無聲陷阱是空日期**：
    它不報錯，直接給今天的，而那份資料會被當成你要的那一天寫進檔案。
    姊妹端點 `inx`（build_history.py 用的）更糟——`20261001` 它也回 ok，
    直接給最新一個月。所以**兩邊都一定要核對回應自己標的日期**。
    """
    y, m, d = str(date_iso).split("-")
    return post_form(URL_TPEX_SECTINX,
                     {"date": "%s/%s/%s" % (y, m, d), "id": "", "response": "json"})


def parse_tpex_sectors(payload, want_date):
    """sectinx 的回應 → (類指數清單, 櫃買指數)。解不出來一律回 (None, None)。

    ## 漲跌那一欄是**點數**，不是百分比

    上市的 MI_INDEX 直接給「漲跌百分比(%)」，櫃買這邊沒有，只有點數。
    所以要自己回推前收：**漲跌% = 漲跌 ÷ (收市 − 漲跌)**。
    除以收市（而不是前收）會得到一個很接近、但一直偏小的假值——
    實測櫃買指數 12-23 是 −4.63%，除錯的話會變成 −4.85%，看起來毫無異狀。

    已用獨立來源對撞：12-23 收市 289.94、漲跌 −14.07 → 推回前收 304.01，
    跟 OpenAPI `/tpex_index` 的 12-22 收盤一字不差。

    ## 回 (None, None) 而不是中止

    這是加分項：抓不到就讓上櫃那一欄標示「今天沒抓到」，不值得讓收盤價與
    整份 market.json 跟著不更新。中止留給頁面**已經依賴**的那些資料。
    """
    try:
        if str(payload.get("stat") or "").strip() != "ok":
            return None, None
        tables = payload.get("tables") or []
        t = tables[0] if tables else None
        if not isinstance(t, dict):
            return None, None
        fields = [str(x).strip() for x in (t.get("fields") or [])]
        for need in ("類股名稱", "收市", "漲跌"):
            if need not in fields:
                return None, None
        # **核對伺服器自己標的日期**——date 格式送錯時它會安靜回最新一期
        if str(t.get("date") or "").strip() != iso_to_roc(want_date):
            return None, None
        ic, iv, ig = fields.index("類股名稱"), fields.index("收市"), fields.index("漲跌")
        sectors, tpex = [], None
        for r in (t.get("data") or []):
            name = str(r[ic]).strip()
            close = num_or_none(r[iv])
            chg = signed_or_none(r[ig])
            if close is None or not name:
                continue
            prev = None if chg is None else close - chg
            # 前收是 0 或負的 → 算不出百分比，留著這一檔、chgPct 設 None
            pct = None if (chg is None or not prev or prev <= 0) else \
                round(chg / prev * 100, 2)
            row = {"name": name, "close": close, "chgPct": pct}
            if name == TPEX_INDEX_NAME:
                tpex = row
            else:
                sectors.append(row)
        if len(sectors) < TPEX_SECT_MIN or tpex is None:
            return None, None
        return sectors, tpex
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None, None


def num_or_none(v):
    """解不出正數就回 None。

    **本益比 ≤ 0 一律回 None，絕對不可以拿來相除**：實測 ETF 的本益比全部是
    `0.00`（00400A…），虧損公司也沒有本益比。相除會得到無限大，而那個數字
    會一路流到畫面上變成一個看起來像真的的假值。
    """
    try:
        f = float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def signed_or_none(v):
    """可以是負數的數字（月營收年增率）。解不出來回 None，0 是合法的。"""
    try:
        return float(str(v).strip().replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None


def mi_table(payload, keyword):
    """從 MI_INDEX 的回應裡取出某一張表，回 (fields 索引, data)。"""
    tables = payload.get("tables") if isinstance(payload, dict) else None
    hit = [t for t in (tables or []) if keyword in str(t.get("title", ""))]
    if not hit:
        raise SystemExit("MI_INDEX 的回應裡找不到「%s」表，格式可能變了，中止不寫檔" % keyword)
    t = hit[0]
    return {f: i for i, f in enumerate(t.get("fields") or [])}, (t.get("data") or [])


def build_industry_map(ind_rows, rev_rows, code_key, ind_key, rev_code_key, rev_ind_key):
    """產業代碼 → 看得懂的名稱。

    基本資料（t187ap03）的產業別是代碼（'05'），月營收（t187ap05）的是文字
    （'電機機械'）。兩邊用公司代號 join 就得到對照表——實測上市 33 個代碼
    各自只對到一個名稱，零衝突。

    為什麼不直接用月營收那一份當產業歸屬：月營收的覆蓋率比基本資料低
    （沒申報當月營收的公司就不在裡面），而產業歸屬要盡量每一檔都有。
    """
    text = {}
    for r in rev_rows:
        c, n = str(r.get(rev_code_key, "")).strip(), str(r.get(rev_ind_key, "")).strip()
        if c and n:
            text[c] = n
    out = {}
    for r in ind_rows:
        c = str(r.get(code_key, "")).strip()
        code = str(r.get(ind_key, "")).strip()
        if c and code and c in text:
            out.setdefault(code, {})
            out[code][text[c]] = out[code].get(text[c], 0) + 1
    # 同一個代碼對到多個名稱時取最多數的那個（實測不會發生，但不要讓它靜默壞掉）
    return {k: max(v.items(), key=lambda kv: kv[1])[0] for k, v in out.items()}


def roc_to_iso(v):
    """1151222 → 2026-12-22；20261222 也吃。看不懂就回 None。"""
    t = str(v or "").strip()
    if len(t) == 7 and t.isdigit():
        return "%04d-%s-%s" % (int(t[:3]) + 1911, t[3:5], t[5:])
    if len(t) == 8 and t.isdigit():
        return "%s-%s-%s" % (t[:4], t[4:6], t[6:])
    return None


def build_market(prices, twse_mi, tpex_pe, tpex_quotes,
                 twse_rev, tpex_rev, twse_ind, tpex_ind):
    """純轉換，不碰網路。回 {"asOf": {...}, "stocks": {代號: {...}}}。

    ## ⚠️ eps4q 的收盤價一定要跟本益比**同一天**

    `eps4q = 收盤價 ÷ 本益比`。第一版的收盤價取自 `prices.json`、本益比取自
    MI_INDEX，兩者**可以是不同天**——實測 2026-12-22 就差了一天：
    prices.json 的 2330 是 12-21 的 2195，MI_INDEX 的本益比 21.83 對應 12-22 的 2145。
    算出來 100.55，正確值是 98.26，**誤差 2.3%，而且大漲大跌日會更大**。
    這個數字是用來決定「要不要跑 DCF」的，錯了會把人帶往錯的方向。

    所以改成：收盤價一律取自**給出本益比的那一次回應**——
      上市：MI_INDEX 同一列的「收盤價」
      上櫃：tpex_mainboard_quotes 的 Close，而且**要求它的 Date 跟本益比那筆一致**
    對不上就兩個都不給（寧可空白，不要給錯的數字）。
    """
    idx, rows = mi_table(twse_mi, "每日收盤行情")
    for need in ("證券代號", "本益比"):
        if need not in idx:
            raise SystemExit("MI_INDEX 的收盤行情表少了「%s」欄，中止不寫檔" % need)
    if len(rows) < MIN_ROWS["twse_mi"]:
        raise SystemExit("MI_INDEX 只回了 %d 列，低於下限 %d，中止不寫檔"
                         % (len(rows), MIN_ROWS["twse_mi"]))

    # (本益比, 同一次回應裡的收盤價) 成對，絕不跨來源配
    pair = {}
    for r in rows:
        c = str(r[idx["證券代號"]]).strip()
        if c:
            pair[c] = (num_or_none(r[idx["本益比"]]), num_or_none(r[idx["收盤價"]]))

    # 上櫃：本益比與收盤價在兩支 API，**用 Date 對齊**，對不上就不給
    q_close, q_date = {}, {}
    for r in tpex_quotes:
        c = str(r.get("SecuritiesCompanyCode", "")).strip()
        if c:
            q_close[c] = num_or_none(r.get("Close"))
            q_date[c] = str(r.get("Date", "")).strip()
    mismatched = 0
    for r in tpex_pe:
        c = str(r.get("SecuritiesCompanyCode", "")).strip()
        if not c:
            continue
        p = num_or_none(r.get("PriceEarningRatio"))
        d = str(r.get("Date", "")).strip()
        if c in q_date and d and q_date[c] != d:
            mismatched += 1
            pair[c] = (None, q_close.get(c))
            continue
        pair[c] = (p, q_close.get(c))
    if mismatched:
        print("上櫃有 %d 檔的本益比與收盤價日期對不上，那幾檔的本益比留白" % mismatched)

    rev = {}
    for rows_, ck, vk in ((twse_rev, "公司代號", "營業收入-去年同月增減(%)"),
                          (tpex_rev, "公司代號", "營業收入-去年同月增減(%)")):
        for r in rows_:
            c = str(r.get(ck, "")).strip()
            if c:
                rev[c] = signed_or_none(r.get(vk))

    # **兩個市場的產業代碼要各自一份對照表，不可以合併。**
    # 上市與上櫃各自編號，實測 26 個共用代碼裡有 1 個意思不同：
    # `17` 在上市是「金融保險業」、在上櫃是「金融業」。
    # 合成一份的話，後寫入的那一邊會把另一邊蓋掉，而且是靜默的
    #（第一版就是這樣寫的，自己的測試抓到的）。
    twse_name = build_industry_map(twse_ind, twse_rev, "公司代號", "產業別",
                                   "公司代號", "產業別")
    tpex_name = build_industry_map(tpex_ind, tpex_rev, "SecuritiesCompanyCode",
                                   "SecuritiesIndustryCode", "公司代號", "產業別")

    ind = {}
    mkt = {}
    for r in twse_ind:
        c = str(r.get("公司代號", "")).strip()
        if c:
            ind[c] = twse_name.get(str(r.get("產業別", "")).strip())
            mkt[c] = "上市"
    for r in tpex_ind:
        c = str(r.get("SecuritiesCompanyCode", "")).strip()
        if c:
            ind[c] = tpex_name.get(str(r.get("SecuritiesIndustryCode", "")).strip())
            mkt[c] = "上櫃"

    # 只收當天名錄（prices.json）裡有的代號——app 的名稱、現價都靠它，
    # 不在名錄裡的代號畫面上顯示不出來。所以「有本益比的檔數」會比
    # API 給的總數少一些（實測 1525 vs 1555），那是這個取捨造成的，不是漏抓。
    stocks = {}
    for code in prices:
        p, close = pair.get(code, (None, None))
        stocks[code] = {
            "pe": p,
            "close": close,
            # 近四季 EPS。**p 為 None 時不可以相除**（ETF 與虧損公司，見 num_or_none）。
            # close 一定是跟 p 同一次回應來的，見本函式的說明。
            "eps4q": round(close / p, 2) if (p and close and close > 0) else None,
            "revYoY": rev.get(code),
            "ind": ind.get(code),
            "mkt": mkt.get(code),
        }
    as_of = {"上市": roc_to_iso(twse_mi.get("date") if isinstance(twse_mi, dict) else None)}
    tp_dates = sorted({str(r.get("Date", "")).strip() for r in tpex_pe
                       if str(r.get("Date", "")).strip()})
    as_of["上櫃"] = roc_to_iso(tp_dates[-1]) if tp_dates else None
    return {"asOf": as_of, "stocks": stocks}


def sector_of(industries, sectors, min_matched=30):
    """產業別 → 官方類股指數 的對照表。上市與上櫃都走這一支。

    兩邊的命名規則不同（「半導體業」vs「半導體類指數」），所以用「去掉
    『類指數』『工業』『業』『類』之後比對」來配。**在建檔時就配好並守門**，
    不要讓頁面每次自己 munging 字串——那種東西會在命名微調時靜默配錯。

    `min_matched=None` 代表「這裡不守門，呼叫端自己判斷」——上櫃用這條路，
    因為它要降級而不是中止（見 build_indices）。

    ## ⚠️ 兩個市場一定要各建一張表，不可以共用

    **25 個產業名稱兩個市場都有**（半導體業、電子零組件業、生技醫療業…），
    而兩邊的指數完全不同。共用一張表（setdefault、上市先寫入）的實測後果是
    **25 個上櫃產業、823 檔股票靜默讀到上市的指數**——不報錯、不是 None，
    就是顯示另一個市場的數字。跟產業代碼 `17`（上市＝金融保險業／上櫃＝金融業）
    同一個坑。

    ## 實測對照率

    上市（2026-12-22）：33 類產業配到 32 類。配不到的只有「存託憑證」
    （它本來就沒有類指數）。沒被配到的 5 檔類指數都是合成指數
    （化學生技醫療、塑膠化工、機電、水泥窯製、電子工業），不對應單一產業。

    上櫃（2026-12-23）：28 類產業配到 21 類，涵蓋 823/861 檔。
    `norm()` 順便處理掉了兩件事，不必寫任何上櫃專用的規則：

      • 指數叫「生技醫療」、我們叫「生技醫療業」——`norm()` 兩邊都變「生技醫療」。
        **但不可以通則化成「一律去掉業字」**：半導體業、光電業、資訊服務業
        在櫃買那邊的指數名就是帶「業」的，通則化會把已經對上的 20 個全部打壞。
      • 「電子工業」是合成指數，而上櫃的產業別裡沒有這一類，所以它自動配不到
        任何單一產業（`norm()` 後是「電子」，沒有產業對得上）。

    配不到的 7 類是櫃買真的沒發指數：食品工業(11)、金融業(9)、運動休閒(8)、
    農業科技(4)、塑膠工業(3)、油電燃氣業(2)、電器電纜(1)，共 38 檔。
    """
    def norm(x):
        return (x.replace("類指數", "").replace("工業", "")
                 .replace("業", "").replace("類", ""))
    by_norm = {}
    for name in sectors:
        by_norm.setdefault(norm(name), name)
    out = {}
    for ind in industries:
        hit = by_norm.get(norm(ind))
        if hit:
            out[ind] = hit
    if min_matched is not None and len(out) < min_matched:
        raise SystemExit("產業別只配到 %d 檔類指數（實測應有 32 檔），"
                         "命名規則可能變了，中止不寫檔" % len(out))
    return out


def build_indices(twse_mi):
    """上市的官方類股指數與加權指數。上櫃的由 add_tpex_indices() 疊上去。"""
    idx, rows = mi_table(twse_mi, "價格指數")
    # 「漲跌(+/-)」也是必要的：**漲跌百分比那一欄只有絕對值，正負靠它**。
    # 不檢查的話，那一欄哪天不見，所有的跌幅會靜默變成漲幅——排行榜整個顛倒，
    # 而且不會有任何錯誤訊息。
    for need in ("指數", "收盤指數", "漲跌百分比(%)", "漲跌(+/-)"):
        if need not in idx:
            raise SystemExit("MI_INDEX 的價格指數表少了「%s」欄，中止不寫檔" % need)
    sectors, twii = [], None
    for r in rows:
        name = str(r[idx["指數"]]).strip()
        close = signed_or_none(r[idx["收盤指數"]])
        chg = signed_or_none(r[idx["漲跌百分比(%)"]])
        if close is None:
            continue
        # **漲跌% 解不出來時留著這一檔、把 chgPct 設成 None**，不要整個丟掉。
        # 實測「運動休閒類指數」某些日子的漲跌% 是 '--'（當天沒有數字），
        # 第一版直接 continue，結果那個類股整個從排行榜消失——而那正是
        # 這個專案一路在防的「安靜地少掉一批」。頁面上那一格標「—」就好。
        if chg is not None:
            # 漲跌百分比欄只有絕對值，正負看「漲跌(+/-)」那一欄（它是一段 HTML）
            sign = str(r[idx["漲跌(+/-)"]])
            if "green" in sign or "-" in sign:
                chg = -abs(chg)
        if name == "發行量加權股價指數":
            twii = {"name": name, "close": close, "chgPct": chg}
        elif name.endswith("類指數"):
            sectors.append({"name": name, "close": close, "chgPct": chg})
    if twii is None:
        raise SystemExit("MI_INDEX 的價格指數表裡找不到發行量加權股價指數，中止不寫檔")
    # 實測 37 檔。下限訂 30 是容許偶爾增刪，但「少了一大半」要擋下來。
    if len(sectors) < 30:
        raise SystemExit("只抓到 %d 檔類指數（實測應有 37 檔），中止不寫檔" % len(sectors))
    return {"twii": twii, "sectors": sectors}


def tpex_block(payload, want_date, industries):
    """sectinx 的回應 ＋ 上櫃產業清單 → (indices.json 的「上櫃」那一塊, 櫃買指數)。

    **壞掉就降級，不中止**：回 `{"ok": False, ...}`。理由見 parse_tpex_sectors。

    ## 為什麼對照率掉下來就整塊丟掉

    櫃買如果改了類指數的名稱，`norm()` 會對上一部分、對不上一部分——
    而對上的那一部分**不保證配對正確**（改名常常是合併或拆分）。
    這種時候寧可整塊標成沒有，也不要顯示一半可能配錯的官方數字。

    ## 為什麼 ok=False 不能只是讓那一欄變「—」

    「—」跟「這個產業本來就沒有指數」長得一模一樣，使用者分不出是哪一種。
    所以要有這個旗標，讓頁面說得出「今天沒有上櫃的官方類指數」。
    """
    none_block = {"ok": False, "sectors": [], "sectorOf": {}}
    sectors, tpex = parse_tpex_sectors(payload, want_date)
    if sectors is None:
        return none_block, None
    mp = sector_of(industries, [s["name"] for s in sectors], min_matched=None)
    if len(mp) < TPEX_MATCH_MIN:
        return none_block, None
    return {"ok": True, "sectors": sectors, "sectorOf": mp}, tpex


def build_eps(twse_eps, tpex_eps, previous):
    """每季追加一筆官方 EPS。

    官方每次只發**最新一季**，所以年增率要累積一年才算得出來。
    起步只有一季，頁面上要誠實標示，不可以假裝有趨勢。

    ## ⚠️ 「季別 N」是**累計到第 N 季**，不是單季（實測確認）

    2026-12-22 抽查：2330 台積電 115Q3 的營業收入是 3.9 兆，而它單季約 1.3 兆
    ——所以那是前三季累計。1101 台泥 115Q3 營收 1,130 億，它全年約 1,100–1,200 億，
    同樣是累計。

    所以疊在這份檔案上的算法是：
      單季 EPS   = 累計(N) − 累計(N−1)      （N=1 時就是累計本身）
      累計年增率 = 累計(N, 今年) ÷ 累計(N, 去年) − 1

    **而且這跟 market.json 的 eps4q 是三個不同的東西**：eps4q 是「收盤價 ÷ 本益比」
    推出來的**近四季**（trailing 12M），不是累計、也不是單季。
    表上要講清楚是哪一種，混在一起看會得到錯的結論。

    ⚠️ **兩邊的欄位名不一樣**：上市是「公司代號／年度／季別」，
    上櫃是 SecuritiesCompanyCode／Year／Season。只有「基本每股盈餘（元）」一致。
    第一版兩邊都用中文欄名，結果上櫃 896 筆全部被靜默丟掉——而且不會報錯，
    只是 eps-history.json 剛好少了上櫃那一半。
    """
    out = dict(previous or {})
    added = 0
    layouts = ((twse_eps, "公司代號", "年度", "季別"),
               (tpex_eps, "SecuritiesCompanyCode", "Year", "Season"))
    for rows, ck, yk, qk in layouts:
        for r in rows:
            c = str(r.get(ck, "")).strip()
            y, q = str(r.get(yk, "")).strip(), str(r.get(qk, "")).strip()
            eps = signed_or_none(r.get("基本每股盈餘（元）"))
            if not c or not y or not q or eps is None:
                continue
            key = "%sQ%s" % (y, q)
            bucket = out.setdefault(c, {})
            if key not in bucket:
                added += 1
            bucket[key] = eps
    return out, added


def read_json(path, fallback=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return fallback


def main():
    prices = read_json(PRICES)
    if not isinstance(prices, dict) or not prices:
        raise SystemExit("讀不到 %s——這一支必須排在 build_prices.py 後面" % PRICES)

    twse_mi = fetch(URL_TWSE_MI)
    sources = {
        "tpex_pe": fetch(URL_TPEX_PE),
        "tpex_quotes": fetch(URL_TPEX_QUOTES),
        "twse_rev": fetch(URL_TWSE_REV),
        "tpex_rev": fetch(URL_TPEX_REV),
        "twse_ind": fetch(URL_TWSE_IND),
        "tpex_ind": fetch(URL_TPEX_IND),
        "twse_eps": fetch(URL_TWSE_EPS),
        "tpex_eps": fetch(URL_TPEX_EPS),
    }
    for name, rows in sources.items():
        floor = MIN_ROWS[name]
        if not isinstance(rows, list) or len(rows) < floor:
            raise SystemExit("%s 只回了 %s 筆，低於下限 %d，中止不寫檔"
                             % (name, len(rows) if isinstance(rows, list) else "非陣列", floor))
        print("%s: %d 筆" % (name, len(rows)))

    market = build_market(prices, twse_mi, sources["tpex_pe"], sources["tpex_quotes"],
                          sources["twse_rev"], sources["tpex_rev"],
                          sources["twse_ind"], sources["tpex_ind"])
    prev = (read_json(OUT_MARKET) or {}).get("stocks")
    if isinstance(prev, dict) and prev and len(market["stocks"]) < len(prev) * SHRINK_TOLERANCE:
        raise SystemExit("market 只剩 %d 檔，上一版是 %d 檔，視為異常，中止不寫檔"
                         % (len(market["stocks"]), len(prev)))

    twse = build_indices(twse_mi)
    listed_inds = sorted({v["ind"] for v in market["stocks"].values()
                          if v["ind"] and v["mkt"] == "上市"})
    date = sorted({v[2] for v in prices.values()})[-1]
    age = (datetime.date.today() - datetime.date.fromisoformat(date)).days
    if age > MAX_STALE_DAYS:
        raise SystemExit("收盤日期是 %s，距今 %d 天，資料源可能凍結了，中止不寫檔"
                         % (date, age))

    # 上櫃的官方類指數。**抓不到就降級、不中止**——它是加分項，不值得讓
    # 收盤價與整份 market.json 跟著不更新。
    otc_date = market["asOf"].get("上櫃")
    otc_inds = sorted({v["ind"] for v in market["stocks"].values()
                       if v["ind"] and v["mkt"] == "上櫃"})
    otc, tpex = {"ok": False, "sectors": [], "sectorOf": {}}, None
    if otc_date:
        try:
            otc, tpex = tpex_block(fetch_tpex_sectors(otc_date), otc_date, otc_inds)
        except Exception as e:          # 網路、逾時、非 JSON——都只降級
            print("上櫃類指數抓取失敗（%s），這一欄標成沒有" % type(e).__name__)
    if not otc["ok"]:
        print("上櫃類指數：這次沒有（日期 %s）" % otc_date)
    else:
        print("上櫃類指數：%d 檔，對照 %d 個產業"
              % (len(otc["sectors"]), len(otc["sectorOf"])))

    indices = {
        "schema": 2,
        # **這兩個日期要是類指數自己的基準日**，不是 prices.json 的。
        # 上市類指數跟 market.json 的上市基準日同樣來自 MI_INDEX；
        # 上櫃的是 sectinx 回應核對過的那一天。
        # （build 27 這裡放的是 prices.json 的日期，單一個顯示用日期還看不出
        #  差別，但分成兩個市場之後兩邊的意思就不一樣了。）
        "date": {"上市": market["asOf"].get("上市"), "上櫃": otc_date},
        "上市": {"ok": True, "sectors": twse["sectors"],
                 "sectorOf": sector_of(listed_inds,
                                       [x["name"] for x in twse["sectors"]])},
        "上櫃": otc,
        "twii": twse["twii"],
        "tpex": tpex,
    }

    eps, added = build_eps(sources["twse_eps"], sources["tpex_eps"], read_json(OUT_EPS))

    for path, payload in ((OUT_MARKET, market), (OUT_INDICES, indices), (OUT_EPS, eps)):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    st = market["stocks"]
    withpe = sum(1 for v in st.values() if v["pe"])
    withind = sum(1 for v in st.values() if v["ind"])
    withrev = sum(1 for v in st.values() if v["revYoY"] is not None)
    print("寫出 %s：%d 檔（有本益比 %d、有產業 %d、有月營收年增 %d），基準日 %s"
          % (OUT_MARKET, len(st), withpe, withind, withrev, market["asOf"]))
    print("寫出 %s：加權指數 %s、櫃買指數 %s、上市類指數 %d 檔（對照 %d）、"
          "上櫃類指數 %d 檔（對照 %d）"
          % (OUT_INDICES, indices["twii"]["chgPct"],
             (tpex or {}).get("chgPct"),
             len(indices["上市"]["sectors"]), len(indices["上市"]["sectorOf"]),
             len(indices["上櫃"]["sectors"]), len(indices["上櫃"]["sectorOf"])))
    print("寫出 %s：%d 檔、這次新增 %d 筆季 EPS" % (OUT_EPS, len(eps), added))


if __name__ == "__main__":
    main()
