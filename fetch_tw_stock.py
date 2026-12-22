import json
import datetime
import requests
from pathlib import Path

WATCH_STOCKS = ["2330", "2454", "2317"]
WATCH_ETFS = ["0050", "0056", "00878"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TWStockDashboardBot/1.0)"
}

def safe_float(val, default=0.0):
    if val is None:
        return default
    s = str(val).replace(",", "").strip()
    if s in ("", "--", "X", "N/A", "---"):
        return default
    try:
        return float(s)
    except ValueError:
        return default

def fetch_twse_openapi(endpoint: str):
    url = f"https://openapi.twse.com.tw/v1/{endpoint}"
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.json()

def get_taiex_summary():
    data = fetch_twse_openapi("exchangeReport/MI_INDEX?type=IND")
    if isinstance(data, list):
        for row in data:
            name = row.get("指數", "") or row.get("Index", "")
            if "發行量加權股價指數" in name:
                return {
                    "name": "加權指數",
                    "close": safe_float(row.get("收盤指數")),
                    "change": safe_float(row.get("漲跌點數")),
                    "change_pct": safe_float(row.get("漲跌百分比")),
                    "date": row.get("日期", "")
                }
    return {"name": "加權指數", "close": 0.0, "change": 0.0, "change_pct": 0.0, "date": ""}

def get_daily_stock_and_etf():
    data = fetch_twse_openapi("exchangeReport/STOCK_DAY_ALL")
    target_codes = set(WATCH_STOCKS + WATCH_ETFS)
    stocks, etfs = [], []

    for row in data:
        code = row.get("Code", "").strip()
        if code not in target_codes:
            continue
        item = {
            "code": code,
            "name": row.get("Name", "").strip(),
            "close": safe_float(row.get("ClosingPrice")),
            "change": safe_float(row.get("Change")),
            "volume": int(safe_float(row.get("TradeVolume"))),
            "open": safe_float(row.get("OpeningPrice")),
            "high": safe_float(row.get("HighestPrice")),
            "low": safe_float(row.get("LowestPrice")),
        }
        if code in WATCH_ETFS:
            etfs.append(item)
        else:
            stocks.append(item)
    return stocks, etfs

def get_institutional_investors():
    url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        raw = resp.json()
        if raw.get("stat") != "OK":
            return []
        return [
            {"name": row[0].strip(), "net_billion": round(safe_float(row[3]) / 1e8, 2)}
            for row in raw.get("data", [])
        ]
    except Exception as e:
        print(f"[WARN] 三大法人抓取失敗: {e}")
        return []

def fetch_yahoo_quote(symbol: str, label: str, source_note: str):
    """抓取美股/VIX 最新收盤（若被擋則回傳待補狀態，不讓整支腳本中斷）"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=5d&interval=1d"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        meta = resp.json()["chart"]["result"][0]["meta"]
        close = safe_float(meta.get("regularMarketPrice"))
        prev = safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
        change = round(close - prev, 2) if prev else 0.0
        change_pct = round((change / prev) * 100, 2) if prev else 0.0
        ts = meta.get("regularMarketTime")
        dt_str = (
            datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            if ts else "最新"
        )
        return {
            "name": label,
            "close": close,
            "change": change,
            "change_pct": change_pct,
            "time": dt_str,
            "source": source_note,
        }
    except Exception as e:
        print(f"[WARN] {label} 抓取失敗: {e}")
        return {"name": label, "close": None, "change": None, "change_pct": None, "time": "待更新", "source": source_note}

def main():
    tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    taiex = get_taiex_summary()
    stocks, etfs = get_daily_stock_and_etf()
    institutions = get_institutional_investors()

    nasdaq = fetch_yahoo_quote("^IXIC", "那斯達克", "Yahoo Finance")
    dow = fetch_yahoo_quote("^DJI", "道瓊", "Yahoo Finance")
    vix = fetch_yahoo_quote("^VIX", "VIX 恐慌指數", "CBOE / Yahoo Finance")

    output = {
        "updated_at": tw_now.strftime("%Y-%m-%d %H:%M:%S CST"),
        "taiex": taiex,
        "institutional_investors": institutions,
        "stocks": stocks,
        "etfs": etfs,
        "premarket": {
            "nasdaq": nasdaq,
            "dow": dow,
            "vix": vix,
            "night_futures": {
                "name": "台指期夜盤",
                "close": None,
                "change": None,
                "change_pct": None,
                "time": "需接期交所/券商源",
                "source": "TAIFEX / 手動補充",
            },
        },
    }

    Path("data.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print("完成更新 data.json")

if __name__ == "__main__":
    main()
