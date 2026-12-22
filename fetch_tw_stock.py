import json
import datetime
import requests
from pathlib import Path

# 設定你要追蹤的個股與 ETF 代號
WATCH_STOCKS = ["2330", "2454", "2317"]
WATCH_ETFS = ["0050", "0056", "00878"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TWStockDashboardBot/1.0)"
}

def safe_float(val, default=0.0):
    """將含有逗號或 '--' 的字串安全轉為 float"""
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
    """呼叫證交所 OpenAPI"""
    url = f"https://openapi.twse.com.tw/v1/{endpoint}"
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.json()

def get_taiex_summary():
    """抓取大盤加權指數最新資訊"""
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
    """抓取上市個股與 ETF 每日收盤行情 (STOCK_DAY_ALL)"""
    data = fetch_twse_openapi("exchangeReport/STOCK_DAY_ALL")
    target_codes = set(WATCH_STOCKS + WATCH_ETFS)
    stocks = []
    etfs = []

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
    """抓取三大法人買賣超金額（證交所網頁 JSON，單位轉為億元）"""
    url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        raw = resp.json()
        if raw.get("stat") != "OK":
            return []

        result = []
        for row in raw.get("data", []):
            name = row[0].strip()
            net_ntd = safe_float(row[3])
            result.append({
                "name": name,
                "net_billion": round(net_ntd / 1e8, 2)
            })
        return result
    except Exception as e:
        print(f"[WARN] 三大法人資料抓取失敗: {e}")
        return []

def main():
    tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    print(f"[{tw_now.isoformat()}] 開始抓取台股/ETF 盤後資料...")

    taiex = get_taiex_summary()
    stocks, etfs = get_daily_stock_and_etf()
    institutions = get_institutional_investors()

    output = {
        "updated_at": tw_now.strftime("%Y-%m-%d %H:%M:%S CST"),
        "taiex": taiex,
        "institutional_investors": institutions,
        "stocks": stocks,
        "etfs": etfs,
    }

    out_path = Path("data.json")
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成！已寫入 {out_path.resolve()}（個股 {len(stocks)} 檔、ETF {len(etfs)} 檔）")

if __name__ == "__main__":
    main()
