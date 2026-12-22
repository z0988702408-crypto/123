import io
import json
import datetime
from pathlib import Path
import requests

WATCH_STOCKS = ["2330", "2454", "2317"]
WATCH_ETFS = ["0050", "0056", "00878"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TWStockDashboardBot/1.0)"
}

def safe_float(val, default=None):
    if val is None:
        return default
    s = str(val).replace(",", "").replace("▲", "").replace("▼", "").replace("%", "").strip()
    if s in ("", "--", "-", "X", "N/A", "---"):
        return default
    try:
        return float(s)
    except ValueError:
        return default

def load_previous_night_futures(path: Path):
    if not path.exists():
        return None
    try:
        prev = json.loads(path.read_text(encoding="utf-8"))
        nf = (prev.get("premarket") or {}).get("night_futures")
        if nf and nf.get("close") is not None:
            return nf
    except Exception:
        pass
    return None

def fetch_twse_openapi(endpoint: str):
    url = f"https://openapi.twse.com.tw/v1/{endpoint}"
    resp = requests.get(url, headers=HEADERS, timeout=25)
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
                    "close": safe_float(row.get("收盤指數"), 0.0),
                    "change": safe_float(row.get("漲跌點數"), 0.0),
                    "change_pct": safe_float(row.get("漲跌百分比"), 0.0),
                    "date": row.get("日期", "")
                }
    return {"name": "加權指數", "close": 0.0, "change": 0.0, "change_pct": 0.0, "date": ""}

def get_all_twse_rows():
    data = fetch_twse_openapi("exchangeReport/STOCK_DAY_ALL")
    return data if isinstance(data, list) else []

def get_daily_stock_and_etf(all_rows):
    target_codes = set(WATCH_STOCKS + WATCH_ETFS)
    stocks, etfs = [], []
    for row in all_rows:
        code = str(row.get("Code", "")).strip()
        if code not in target_codes:
            continue
        item = {
            "code": code,
            "name": str(row.get("Name", "")).strip(),
            "close": safe_float(row.get("ClosingPrice"), 0.0),
            "change": safe_float(row.get("Change"), 0.0),
            "volume": int(safe_float(row.get("TradeVolume"), 0)),
            "open": safe_float(row.get("OpeningPrice"), 0.0),
            "high": safe_float(row.get("HighestPrice"), 0.0),
            "low": safe_float(row.get("LowestPrice"), 0.0),
        }
        if code in WATCH_ETFS:
            etfs.append(item)
        else:
            stocks.append(item)
    return stocks, etfs

def build_tw_screener(all_rows, taiex, institutions, ma_taiex):
    """台股全市場盤後掃描：策略過關、族群強弱、大盤打分"""
    candidates = []
    for r in all_rows:
        code = str(r.get("Code", "")).strip()
        name = str(r.get("Name", "")).strip()
        # 排除權證/認購售等常見 6 碼以上或特殊代號，保留一般上市股票（4碼）
        if not (code.isdigit() and len(code) == 4):
            continue
        close = safe_float(r.get("ClosingPrice"))
        open_p = safe_float(r.get("OpeningPrice"))
        high_p = safe_float(r.get("HighestPrice"))
        low_p = safe_float(r.get("LowestPrice"))
        change = safe_float(r.get("Change"))
        vol = safe_float(r.get("TradeVolume"), 0.0)
        if not close or close <= 0 or change is None:
            continue
        prev_close = close - change
        chg_pct = round((change / prev_close) * 100, 2) if prev_close > 0 else 0.0
        near_high = bool(high_p and high_p > 0 and (high_p - close) / high_p <= 0.015)
        strong_bar = bool(open_p and close > open_p and chg_pct >= 3.0)
        high_vol = vol >= 10_000_000  # 1萬張以上門檻可依習慣調

        tags = []
        if strong_bar and high_vol:
            tags.append("爆量長紅")
        if near_high and chg_pct > 0:
            tags.append("近高強勢")
        if chg_pct >= 5.0 and vol >= 3_000_000:
            tags.append("動能突破")
        if close >= 50 and 0 < chg_pct <= 3.0 and high_vol:
            tags.append("穩健守盤")

        if tags:
            candidates.append({
                "code": code,
                "name": name,
                "close": close,
                "change_pct": chg_pct,
                "volume_lots": int(vol // 1000),
                "tags": tags,
            })

    candidates.sort(key=lambda x: (len(x["tags"]), x["change_pct"], x["volume_lots"]), reverse=True)

    # 依代號前綴做粗略台股族群分組（盤後快覽用）
    sector_buckets = {}
    prefix_map = {
        "23": "電子／半導體與零組件",
        "24": "電子／IC設計與品牌",
        "30": "電子／光電與電腦",
        "31": "生技／電子中游",
        "32": "電子／通訊與零組件",
        "34": "面板／光電",
        "35": "電子／半導體設備",
        "36": "電子／顯示與模組",
        "37": "控股／半導體通路",
        "49": "通訊／網通",
        "61": "資訊／零組件",
        "62": "電子／測試與設備",
        "64": "生技／IC設計",
        "66": "綠能／系統整合",
        "28": "金融保險",
        "26": "航運物流",
        "20": "鋼鐵",
        "11": "水泥",
        "12": "食品",
        "13": "塑膠",
        "14": "紡織",
        "16": "電器電纜",
        "17": "化學／生技",
        "99": "傳產綜合",
    }
    for r in all_rows:
        code = str(r.get("Code", "")).strip()
        if not (code.isdigit() and len(code) == 4):
            continue
        close = safe_float(r.get("ClosingPrice"))
        change = safe_float(r.get("Change"))
        if not close or change is None or (close - change) <= 0:
            continue
        chg_pct = (change / (close - change)) * 100
        sector = prefix_map.get(code[:2], "其他上市")
        b = sector_buckets.setdefault(sector, {"sum": 0.0, "count": 0, "up": 0})
        b["sum"] += chg_pct
        b["count"] += 1
        if chg_pct > 0:
            b["up"] += 1

    sectors = []
    for name, b in sector_buckets.items():
        if b["count"] >= 5:
            sectors.append({
                "sector": name,
                "avg_chg_pct": round(b["sum"] / b["count"], 2),
                "up_ratio": round(b["up"] / b["count"] * 100, 1),
                "count": b["count"],
            })
    sectors.sort(key=lambda x: x["avg_chg_pct"], reverse=True)

    # 大盤打分（0~100，偏盤後量價與均線結構參考）
    score = 50
    t_pct = safe_float(taiex.get("change_pct"), 0.0)
    score += max(-20, min(20, t_pct * 8))
    if ma_taiex and ma_taiex.get("level") == "healthy":
        score += 12
    elif ma_taiex and ma_taiex.get("level") == "warning":
        score -= 8
    total_net = sum(float(i.get("net_billion", 0)) for i in (institutions or []) if "合計" not in str(i.get("name", "")))
    if total_net > 50:
        score += 8
    elif total_net < -50:
        score -= 8
    market_score = int(max(0, min(100, round(score))))

    return {
        "scanned_count": sum(1 for r in all_rows if str(r.get("Code", "")).isdigit() and len(str(r.get("Code", ""))) == 4),
        "market_score": market_score,
        "strategies": ["爆量長紅", "近高強勢", "動能突破", "穩健守盤"],
        "candidates": candidates[:60],
        "sectors_top": sectors[:8],
        "sectors_bottom": list(reversed(sectors[-5:])) if len(sectors) >= 5 else [],
    }

def get_institutional_investors():
    url = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        raw = resp.json()
        if raw.get("stat") != "OK":
            return []
        return [
            {"name": row[0].strip(), "net_billion": round(safe_float(row[3], 0.0) / 1e8, 2)}
            for row in raw.get("data", [])
        ]
    except Exception as e:
        print(f"[WARN] 三大法人抓取失敗: {e}")
        return []

def parse_taifex_rows(rows):
    tx_rows = []
    for r in rows:
        contract = str(r.get("契約") or r.get("Contract") or "").strip()
        month = str(r.get("到期月份 (週別)") or r.get("ContractMonth") or "").strip()
        if contract != "TX" or "/" in month or not month.isdigit():
            continue
        close = safe_float(r.get("最後成交價") or r.get("LastPrice"))
        vol = safe_float(r.get("成交量") or r.get("*成交量") or r.get("Volume"), 0.0)
        if close is None:
            continue
        change_raw = str(r.get("漲跌價") or r.get("Change") or "")
        sign = -1.0 if ("▼" in change_raw or change_raw.startswith("-")) else 1.0
        change_val = safe_float(change_raw)
        change = round(sign * abs(change_val), 2) if change_val is not None else None
        pct_raw = str(r.get("漲跌%") or r.get("ChangePct") or "")
        pct_sign = -1.0 if ("▼" in pct_raw or pct_raw.startswith("-")) else 1.0
        pct_val = safe_float(pct_raw)
        change_pct = round(pct_sign * abs(pct_val), 2) if pct_val is not None else None
        tx_rows.append((month, vol, close, change, change_pct))
    if not tx_rows:
        return None
    active = [x for x in tx_rows if x[1] > 0]
    pool = active if active else tx_rows
    pool.sort(key=lambda x: x[0])
    month, _, close, change, change_pct = pool[0]
    return {"month": month, "close": close, "change": change, "change_pct": change_pct}

def get_taifex_night_futures(prev_night):
    tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    stamp = tw_now.strftime("%Y-%m-%d %H:%M")
    try:
        resp = requests.get("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            parsed = parse_taifex_rows(data)
            if parsed:
                return {
                    "name": f"台指期夜盤 ({parsed['month']})",
                    "close": parsed["close"], "change": parsed["change"], "change_pct": parsed["change_pct"],
                    "time": stamp, "source": "TAIFEX OpenAPI（盤後歸檔）",
                }
    except Exception as e:
        print(f"[WARN] TAIFEX OpenAPI 失敗: {e}")

    try:
        import pandas as pd
        excel_url = "https://www.taifex.com.tw/cht/3/futDailyMarketExcel?marketCode=1"
        resp = requests.get(excel_url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        tables = pd.read_html(io.BytesIO(resp.content))
        for df in tables:
            cols = [str(c).strip() for c in df.columns]
            if "契約" in cols and "最後成交價" in cols:
                parsed = parse_taifex_rows(df.to_dict(orient="records"))
                if parsed:
                    return {
                        "name": f"台指期夜盤 ({parsed['month']})",
                        "close": parsed["close"], "change": parsed["change"], "change_pct": parsed["change_pct"],
                        "time": stamp, "source": "TAIFEX 盤後行情表 (marketCode=1)",
                    }
    except Exception as e:
        print(f"[WARN] TAIFEX marketCode=1 抓取失敗: {e}")

    if prev_night:
        return {**prev_night, "source": f"{prev_night.get('source', 'TAIFEX')}（沿用前次歸檔）"}
    return {"name": "台指期夜盤", "close": None, "change": None, "change_pct": None, "time": "待盤後歸檔", "source": "TAIFEX"}

def fetch_yahoo_quote(symbol: str, label: str, source_note: str):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=5d&interval=1d"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        meta = resp.json()["chart"]["result"][0]["meta"]
        close = safe_float(meta.get("regularMarketPrice"), 0.0)
        prev = safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"), 0.0)
        change = round(close - prev, 2) if prev else 0.0
        change_pct = round((change / prev) * 100, 2) if prev else 0.0
        ts = meta.get("regularMarketTime")
        dt_str = (
            datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            if ts else "最新"
        )
        return {"name": label, "close": close, "change": change, "change_pct": change_pct, "time": dt_str, "source": source_note}
    except Exception as e:
        print(f"[WARN] {label} 抓取失敗: {e}")
        return {"name": label, "close": None, "change": None, "change_pct": None, "time": "待更新", "source": source_note}

def calc_ma_spread(symbol: str, fast_period: int = 30, slow_period: int = 90):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1y&interval=1d"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        res = resp.json()["chart"]["result"][0]
        timestamps = res.get("timestamp") or []
        closes_raw = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        closes = [float(c) for c in closes_raw if c is not None]
        if len(closes) < slow_period + 5:
            return None

        def sma_series(arr, n):
            out = [None] * len(arr)
            for i in range(n - 1, len(arr)):
                out[i] = sum(arr[i - n + 1:i + 1]) / n
            return out

        fast = sma_series(closes, fast_period)
        slow = sma_series(closes, slow_period)
        labels, fast_plot, slow_plot, spread_pct_series = [], [], [], []
        start_idx = max(slow_period - 1, len(closes) - 30)
        for i in range(start_idx, len(closes)):
            ts = timestamps[i] if i < len(timestamps) else None
            dt = datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=8))).strftime("%m/%d") if ts else str(i)
            labels.append(dt)
            fast_plot.append(round(fast[i], 2))
            slow_plot.append(round(slow[i], 2))
            spread_pct_series.append(round((fast[i] - slow[i]) / slow[i] * 100, 2))

        curr_spread = spread_pct_series[-1]
        prev_spread = spread_pct_series[-6] if len(spread_pct_series) >= 6 else spread_pct_series[0]
        delta_spread = round(curr_spread - prev_spread, 2)
        if abs(curr_spread) < 1.2:
            signal, level = "盤整纏繞（不適用）", "choppy"
        elif curr_spread > 0 and delta_spread <= -1.0:
            signal, level = "距離明顯縮小（提高警覺）", "warning"
        elif curr_spread > 0:
            signal, level = "多頭健康（快線在上）", "healthy"
        else:
            signal, level = "空頭／慢線在上", "bearish"

        return {
            "fast_period": fast_period, "slow_period": slow_period,
            "fast": fast_plot[-1], "slow": slow_plot[-1],
            "spread_pct": curr_spread, "delta_5d_pct": delta_spread,
            "signal": signal, "level": level,
            "series": {"labels": labels, "fast": fast_plot, "slow": slow_plot, "spread_pct": spread_pct_series},
        }
    except Exception as e:
        print(f"[WARN] 均線距離計算失敗 ({symbol}): {e}")
        return None

def main():
    out_path = Path("data.json")
    prev_night = load_previous_night_futures(out_path)
    tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))

    all_rows = get_all_twse_rows()
    taiex = get_taiex_summary()
    stocks, etfs = get_daily_stock_and_etf(all_rows)
    institutions = get_institutional_investors()
    night_futures = get_taifex_night_futures(prev_night)

    nasdaq = fetch_yahoo_quote("^IXIC", "那斯達克", "Yahoo Finance")
    dow = fetch_yahoo_quote("^DJI", "道瓊", "Yahoo Finance")
    vix = fetch_yahoo_quote("^VIX", "VIX 恐慌指數", "CBOE / Yahoo Finance")

    ma_taiex = calc_ma_spread("^TWII", 30, 90)
    ma_spread = {
        "taiex": ma_taiex,
        "stocks": {c: calc_ma_spread(f"{c}.TW", 30, 90) for c in WATCH_STOCKS},
        "etfs": {c: calc_ma_spread(f"{c}.TW", 30, 90) for c in WATCH_ETFS},
    }
    screener = build_tw_screener(all_rows, taiex, institutions, ma_taiex)

    output = {
        "updated_at": tw_now.strftime("%Y-%m-%d %H:%M:%S CST"),
        "taiex": taiex,
        "institutional_investors": institutions,
        "stocks": stocks,
        "etfs": etfs,
        "ma_spread": ma_spread,
        "screener": screener,
        "premarket": {
            "nasdaq": nasdaq,
            "dow": dow,
            "vix": vix,
            "night_futures": night_futures,
        },
    }

    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成更新 data.json（掃描台股 {screener['scanned_count']} 檔、入選 {len(screener['candidates'])} 檔）")

if __name__ == "__main__":
    main()
