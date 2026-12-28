#!/usr/bin/env python3
"""把證交所（上市）與櫃買（上櫃）的每日收盤合併成 docs/prices.json。

為什麼要在這裡抓而不是讓網頁抓：兩個官方 API 都沒有 Access-Control-Allow-Origin，
瀏覽器直接 fetch 一律是 TypeError: Failed to fetch（實測過）。

輸出格式刻意壓到最小：{"代號": ["名稱", 收盤價, "西元日期"]}
"""
import datetime, http.client, json, os, time, urllib.error, urllib.request

# (名稱, 網址, 代號欄, 名稱欄, 收盤欄, 正規化函式)
#
# ## 為什麼上市不是用 OpenAPI 的 STOCK_DAY_ALL（2026-12-23 更正）
#
# 「TWSE 的 OpenAPI 結構性落後一個交易日」這個結論在專案裡**記了八處**
#（workflow 註解、通知設定指南、PROGRESS 的決策 18 與第 4 節第 12／12b 條、
#  store.js、notify.mjs、test_notify.mjs）——**全部都是錯的**。
# 官方有在盤後更新，是我們選錯端點：`STOCK_DAY_ALL` 是 OpenAPI 的**隔夜批次**，
# 而網站的 `MI_INDEX` 收盤後當天就有。上櫃用的那支本來就即時，
# 所以兩個市場差一天**完全是端點造成的**。
#
# 台北 2026-12-23 01:19 實測（最近交易日 12-22）：
#   STOCK_DAY_ALL → 1151221   ❌ 落後一天
#   MI_INDEX      → 1151222   ✅
#
# 換過去是等價替換，已對撞驗證（同一天 12-21）：
#   MI_INDEX(ALLBUT0999) 1382 檔 ／ STOCK_DAY_ALL 1383 檔
#   交集 1382、**收盤價不一致 0 檔**，只差 2887Z1（台新新光己特，特別股）
#
# `type=ALLBUT0999` 已排除權證（42757 列 → 1406 列），不必自己寫過濾規則。
# 不帶 `date` 參數就是最新一個交易日。
SOURCES = [
    ("TWSE", "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
             "?type=ALLBUT0999&response=json",
     "Code", "Name", "ClosingPrice", "twse_mi_index"),
    ("TPEx", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
     "SecuritiesCompanyCode", "CompanyName", "Close", None),
]

# 每個來源的下限。**不要用一個共用的鬆數字。**
# 先前兩邊共用 MIN_ROWS = 500，而實測 TWSE 約 1389 筆、TPEx 約 1020 筆——
# 500 只有 TWSE 的 36%，所以某一邊只回 600 筆（少了 57%）照樣過關、照樣寫檔，
# 而那正是這支腳本的 docstring 說要防的「安靜地少掉半個市場」。
# 取各來源實測值的七成左右。
MIN_ROWS = {"TWSE": 950, "TPEx": 700}
DEFAULT_MIN_ROWS = 500          # 將來多一個來源時的保守預設

# 合併後跟上一版比：少於這個比例就視為異常。
# 絕對下限擋得住「幾乎什麼都沒回來」，擋不住「少了三成」——而後者一樣是安靜的。
SHRINK_TOLERANCE = 0.8

# 最新的收盤日期距今超過這麼多天，就視為資料源凍結。
#
# 為什麼需要這一條：如果 TWSE 哪天一直回同一天的舊資料，build() 會成功、
# 「內容沒變就不 commit」會跳過、Actions 全綠——**沒有 commit、沒有通知、
# 沒有錯誤信**。唯一的線索是 app 橫幅五天後變色。而對一個設計成「只在有事時
# 才響」的系統來說，資料源凍結跟市場平靜長得一模一樣。
# 10 天足以涵蓋連假，又遠短於他自己會察覺的時間。
MAX_STALE_DAYS = 10

OUT = "docs/prices.json"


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


def roc_to_ad(d):
    """民國 1151112 → 2026-11-12。"""
    d = str(d).strip()
    if len(d) != 7 or not d.isdigit():
        raise ValueError("看不懂的日期格式: %r" % d)
    return "%04d-%s-%s" % (int(d[:3]) + 1911, d[3:5], d[5:7])


def normalize_twse(payload):
    """把 MI_INDEX 的回應轉成跟其他來源同一種形狀（一列一個 dict）。

    MI_INDEX 回的是 {date, tables:[{title, fields, data}]}，而 OpenAPI 回的是
    [{...}, ...]。**在邊界轉換，不要讓 build() 去認兩種形狀**——那支是純函式，
    它愈單純，測試愈能真的測到判斷邏輯。

    日期在回應的 `date` 欄（西元 8 碼），不在每一列裡；這裡轉成民國 7 碼，
    跟其他來源一致，build() 的 date_or_none() 就完全不用改。
    """
    tables = payload.get("tables") if isinstance(payload, dict) else None
    hit = [t for t in (tables or []) if "每日收盤行情" in str(t.get("title", ""))]
    if not hit:
        raise SystemExit("TWSE 的回應裡找不到「每日收盤行情」表，格式可能變了，中止不寫檔")
    table = hit[0]
    idx = {f: i for i, f in enumerate(table.get("fields") or [])}
    for need in ("證券代號", "證券名稱", "收盤價"):
        if need not in idx:
            raise SystemExit("TWSE 的「每日收盤行情」表少了「%s」欄，中止不寫檔" % need)

    ad = str(payload.get("date") or "")
    if len(ad) != 8 or not ad.isdigit():
        raise SystemExit("TWSE 的回應沒有看得懂的日期（%r），中止不寫檔" % ad)
    roc = "%03d%s" % (int(ad[:4]) - 1911, ad[4:])

    rows = []
    for r in table.get("data") or []:
        rows.append({
            "Code": r[idx["證券代號"]],
            "Name": r[idx["證券名稱"]],
            "ClosingPrice": r[idx["收盤價"]],
            "Date": roc,
        })
    return rows


NORMALIZERS = {"twse_mi_index": normalize_twse}


def date_or_none(v):
    """日期解不出來就回 None，**不要讓整天的收盤價因為一列壞資料而消失**。

    先前這裡是直接 raise：1389 列裡有一列的 Date 怪怪的，整個 job 就失敗、
    收到一封錯誤信、而且 prices.json 一整天不更新。而同一支腳本對「壞掉的收盤價」
    是跳過那一列並計數（見 price_or_none）——同一類問題（來源給了一列壞資料）
    兩種待遇，而嚴格的那一種代價大得多。

    這不會弱化「不寫出半個市場」的保證：如果是整個格式變了（所有列都解不出來），
    全部跳過之後筆數會撞上來源的下限而中止，來源層的硬失敗一條都沒動。
    """
    try:
        return roc_to_ad(v)
    except (TypeError, ValueError):
        return None


def price_or_none(v):
    """收盤價可能是空字串（TWSE）或 '----'（TPEx，當天沒成交）。
    這兩種每天的筆數都不一樣，所以不靠固定筆數判斷，一律 parse 不出正數就跳過。"""
    try:
        f = float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


class NotReadyYet(Exception):
    """今天的資料還沒到齊——**這不是失敗，是「等下一槽」**。

    刻意**不繼承 SystemExit**：這一包把 cron 從一天一次（台北午夜前後，
    兩個市場一定都發布了）改成一天三次，第一槽是台北 16:29。那個時間點
    很可能上市已經發布、上櫃還沒有，而 build() 原本**只收集每個來源的日期、
    從來沒有比對過**，會安靜寫出一份混日期的 prices.json。

    其他守門（筆數下限、縮水、資料源凍結）都是「真的出事了」，維持 SystemExit。
    這一個是「再等四小時就好」，所以 main() 接住它、exit 0、不寫檔。
    """


def build(sources, prev_count=None, today=None):
    """sources 是 [(名稱, rows, code_k, name_k, close_k)]。純轉換，不碰網路，方便測。

    prev_count：上一版 prices.json 的檔數，用來擋「突然少了一大批」。None＝沒有上一版。
    today：datetime.date，用來擋「資料源凍結」。None＝不檢查（測試方便指定）。
    """
    out, dates, skipped = {}, {}, 0
    for name, rows, code_k, name_k, close_k in sources:
        floor = MIN_ROWS.get(name, DEFAULT_MIN_ROWS)
        if not isinstance(rows, list) or len(rows) < floor:
            raise SystemExit("%s 只回了 %s 筆，低於下限 %d，視為異常，中止不寫檔"
                             % (name, len(rows) if isinstance(rows, list) else "非陣列", floor))
        kept = 0
        for r in rows:
            code = str(r.get(code_k, "")).strip()
            px = price_or_none(r.get(close_k))
            day = date_or_none(r.get("Date"))
            if not code or px is None or day is None:
                skipped += 1
                continue
            out[code] = [str(r.get(name_k, "")).strip(), round(px, 2), day]
            dates.setdefault(name, set()).add(day)
            kept += 1
        print("%s: %d 筆可用、%d 筆跳過，日期 %s"
              % (name, kept, len(rows) - kept, sorted(dates.get(name, []))))

    if len(out) < sum(MIN_ROWS.get(n, DEFAULT_MIN_ROWS) for n, _, _, _, _ in sources):
        raise SystemExit("合併後只有 %d 檔，低於各來源下限的總和，視為異常，中止不寫檔" % len(out))

    # 跟上一版比。絕對下限擋不住「少了三成」，而那一樣是安靜的資料損失。
    if prev_count and len(out) < prev_count * SHRINK_TOLERANCE:
        raise SystemExit("合併後 %d 檔，上一版是 %d 檔（只剩 %.0f%%），視為異常，中止不寫檔"
                         % (len(out), prev_count, 100.0 * len(out) / prev_count))

    # **兩個市場的最新日期要一樣。** 不一樣代表有一邊還沒發布今天的收盤，
    # 這個時候寫檔會做出一份「上市 12-28、上櫃 12-27」的混日期檔案，
    # 而且完全沒有錯誤——隔天也不會自己好，因為 git diff 看得到變動、會 commit。
    newest_per_source = {n: max(ds) for n, ds in dates.items() if ds}
    if len(set(newest_per_source.values())) > 1:
        raise NotReadyYet("、".join("%s %s" % (n, d)
                                    for n, d in sorted(newest_per_source.items())))

    # 資料源凍結：成功、內容沒變、不 commit、全綠——沒有任何人會發現。
    all_days = sorted({d for ds in dates.values() for d in ds})
    if today is not None and all_days:
        newest = datetime.date.fromisoformat(all_days[-1])
        age = (today - newest).days
        if age > MAX_STALE_DAYS:
            raise SystemExit("最新的收盤日期是 %s，距今 %d 天（超過 %d 天），"
                             "資料源可能凍結了，中止不寫檔" % (all_days[-1], age, MAX_STALE_DAYS))

    return out, skipped


def previous_count(path):
    """寫檔之前先讀舊的那一份，拿它的檔數當比較基準。

    workflow 的順序是先跑這支、再 `git show HEAD` 撈舊檔給通知用，所以這個時候
    docs/prices.json 還是上一版，直接讀就好，不必動 workflow。
    讀不到（第一次跑、檔案壞掉）就回 None，那就只靠絕對下限。
    """
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return len(d) if isinstance(d, dict) and d else None
    except Exception:
        return None


def set_output(key, value):
    """寫進 $GITHUB_OUTPUT 給後面的步驟當 if 條件用。本機跑沒有這個變數，就跳過。"""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write("%s=%s\n" % (key, value))


def main():
    # 關鍵：全部抓完、全部驗過才寫檔。只要有一邊失敗就整個中止——
    # 不然寫出去的檔案會少掉半個市場的條目，而那是安靜地不見，
    # 隔天又自己回來，事後幾乎查不出來。
    prev = previous_count(OUT)
    fetched = []
    for name, url, c, n, p, norm in SOURCES:
        rows = fetch(url)
        if norm:
            rows = NORMALIZERS[norm](rows)
        fetched.append((name, rows, c, n, p))
    try:
        out, skipped = build(fetched, prev_count=prev, today=datetime.date.today())
    except NotReadyYet as e:
        # 不寫檔、不算失敗。**後面幾步也要一起跳過**——不跳的話 build_market
        # 會照樣把它自己的新日期寫進 market.json，正好做出我們要防的那種落差。
        print("兩個市場的日期還沒對齊（%s），這一槽先不寫檔，等下一槽" % e)
        set_output("ready", "false")
        return

    set_output("ready", "true")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    print("寫出 %s：%d 檔、共跳過 %d 筆無效收盤價" % (OUT, len(out), skipped))


if __name__ == "__main__":
    main()
