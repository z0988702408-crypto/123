import io
import json
import time
import datetime
from pathlib import Path
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

WATCH_STOCKS = ["2330", "2454", "2317"]
WATCH_ETFS = ["0050", "0056", "00878"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TWStockDashboardBot/1.1)"
}

def build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.2,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(HEADERS)
    return session

SESSION = build_session()

def safe_float(val, default=None):
    if val is None:
        return default
    s = str(val).replace(",", "").replace("▲", "").replace("▼", "").replace("%", "").strip()
    if s in ("", "--", "-", "X", "N/A", "---", "None", "null"):
        return default
    try:
        return float(s)
    except ValueError:
        return default

def load_previous_data(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}

def fetch_json(url: str, timeout: int = 20):
    resp = SESSION.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.json()

def get_taiex_summary(fallback: dict):
    try:
        data = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX?type=IND")
        if isinstance(data, list):
            for row in data:
                name = str(row.get("指數") or row.get("Index") or "")
                if "發行量加權股價指數" in name:
                    return {
                        "name": "加權指數",
                        "close": safe_float(row.get("收盤指數"), 0.0),
                        "change": safe_float(row.get("漲跌點數"), 0.0),
                        "change_pct": safe_float(row.get("漲跌百分比"), 0.0),
                        "date": str(row.get("日期") or ""),
                    }
    except Exception as e:
        print(f"[WARN] 加權指數抓取失敗，沿用前次資料: {e}")
    return fallback or {"name": "加權指數", "close": 0.0, "change": 0.0, "change_pct": 0.0, "date": ""}

def get_all_twse_rows(fallback_rows: list):
    try:
        data = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=25)
        if isinstance(data, list) and data:
            return data
    except Exception as e:
        print(f"[WARN] STOCK_DAY_ALL 抓取失敗，沿用前次快取: {e}")
    return fallback_rows or []

def get_daily_stock_and_etf(all_rows: list, prev_stocks: list, prev_etfs: list):
    if not all_rows:
        return prev_stocks or [], prev_etfs or []

    target_stocks = set(WATCH_STOCKS)
    target_etfs = set(WATCH_ETFS)
    stocks, etfs = [], []

    for row in all_rows:
        code = str(row.get("Code", "")).strip()
        if code not in target_stocks and code not in target_etfs:
            continue
        item = {
            "code": code,
            "name": str(row.get("Name", "")).strip(),
            "close": safe_float(row.get("ClosingPrice"), 0.0),
            "change": safe_float(row.get("Change"), 0.0),
            "volume": int(safe_float(row.get("TradeVolume"), 0.0)),
            "open": safe_float(row.get("OpeningPrice"), 0.0),
            "high": safe_float(row.get("HighestPrice"), 0.0),
            "low": safe_float(row.get("LowestPrice"), 0.0),
        }
        if code in target_etfs:
            etfs.append(item)
        else:
            stocks.append(item)

    return stocks or prev_stocks, etfs or prev_etfs

def get_institutional_investors(fallback: list):
    try:
        raw = fetch_json("https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json", timeout=20)
        if raw.get("stat") == "OK" and raw.get("data"):
            return [
                {"name": str(row[0]).strip(), "net_billion": round(safe_float(row[3], 0.0) / 1e8, 2)}
                for row in raw["data"]
                if len(row) >= 4
            ]
    except Exception as e:
        print(f"[WARN] 三大法人抓取失敗: {e}")
    return fallback or []

def parse_taifex_rows(rows):
    tx_rows = []
    for r in rows:
        contract = str(r.get("契約") or r.get("Contract") or "").strip()
        month = str(r.get("到期月份 (週別)") or r.get("ContractMonth") or "").strip()
        if contract != "TX" or "/" in month or not month.isdigit():
            continue
        close = safe_float(r.get("最後成交價") or r.get("LastPrice"))
        if close is None:
            continue
        vol = safe_float(r.get("成交量") or r.get("*成交量") or r.get("Volume"), 0.0)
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
        data = fetch_json("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", timeout=15)
        if isinstance(data, list):
            parsed = parse_taifex_rows(data)
            if parsed:
                return {
                    "name": f"台指期夜盤 ({parsed['month']})",
                    "close": parsed["close"],
                    "change": parsed["change"],
                    "change_pct": parsed["change_pct"],
                    "time": stamp,
                    "source": "TAIFEX OpenAPI（盤後歸檔）",
                }
    except Exception as e:
        print(f"[WARN] TAIFEX OpenAPI 失敗: {e}")

    try:
        import pandas as pd
        resp = SESSION.get("https://www.taifex.com.tw/cht/3/futDailyMarketExcel?marketCode=1", timeout=20)
        resp.raise_for_status()
        tables = pd.read_html(io.BytesIO(resp.content))
        for df in tables:
            cols = [str(c).strip() for c in df.columns]
            if "契約" in cols and "最後成交價" in cols:
                parsed = parse_taifex_rows(df.to_dict(orient="records"))
                if parsed:
                    return {
                        "name": f"台指期夜盤 ({parsed['month']})",
                        "close": parsed["close"],
                        "change": parsed["change"],
                        "change_pct": parsed["change_pct"],
                        "time": stamp,
                        "source": "TAIFEX 盤後行情表 (marketCode=1)",
                    }
    except Exception as e:
        print(f"[WARN] TAIFEX marketCode=1 抓取失敗: {e}")

    if prev_night and prev_night.get("close") is not None:
        base_src = str(prev_night.get("source", "TAIFEX")).split("（沿用前次歸檔）")[0]
        return {**prev_night, "source": f"{base_src}（沿用前次歸檔）"}

    return {
        "name": "台指期夜盤",
        "close": None,
        "change": None,
        "change_pct": None,
        "time": "待盤後歸檔",
        "source": "TAIFEX",
    }

def fetch_yahoo_quote(symbol: str, label: str, source_note: str, fallback: dict):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=5d&interval=1d"
    try:
        data = fetch_json(url, timeout=15)
        meta = data["chart"]["result"][0]["meta"]
        close = safe_float(meta.get("regularMarketPrice"))
        prev = safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
        if close is None:
            raise ValueError("missing regularMarketPrice")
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
        if fallback and fallback.get("close") is not None:
            return {**fallback, "source": f"{source_note}（沿用前次）"}
        return {"name": label, "close": None, "change": None, "change_pct": None, "time": "待更新", "source": source_note}

def calc_ma_spread(symbol: str, fallback: dict | None, fast_period: int = 30, slow_period: int = 90):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1y&interval=1d"
    try:
        data = fetch_json(url, timeout=15)
        res = data["chart"]["result"][0]
        timestamps = res.get("timestamp") or []
        closes_raw = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        paired = [(t, float(c)) for t, c in zip(timestamps, closes_raw) if c is not None]
        if len(paired) < slow_period + 5:
            return fallback

        ts_list = [p[0] for p in paired]
        closes = [p[1] for p in paired]

        def sma_series(arr, n):
            out = [None] * len(arr)
            running = 0.0
            for i, v in enumerate(arr):
                running += v
                if i >= n:
                    running -= arr[i - n]
                if i >= n - 1:
                    out[i] = running / n
            return out

        fast = sma_series(closes, fast_period)
        slow = sma_series(closes, slow_period)
        labels, fast_plot, slow_plot, spread_pct_series = [], [], [], []
        start_idx = max(slow_period - 1, len(closes) - 30)
        for i in range(start_idx, len(closes)):
            dt = datetime.datetime.fromtimestamp(ts_list[i], datetime.timezone(datetime.timedelta(hours=8))).strftime("%m/%d")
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
            "fast_period": fast_period,
            "slow_period": slow_period,
            "fast": fast_plot[-1],
            "slow": slow_plot[-1],
            "spread_pct": curr_spread,
            "delta_5d_pct": delta_spread,
            "signal": signal,
            "level": level,
            "series": {
                "labels": labels,
                "fast": fast_plot,
                "slow": slow_plot,
                "spread_pct": spread_pct_series,
            },
        }
    except Exception as e:
        print(f"[WARN] 均線距離計算失敗 ({symbol}): {e}")
        return fallback

def build_tw_screener(all_rows: list, taiex: dict, institutions: list, ma_taiex: dict | None, fallback: dict):
    if not all_rows:
        return fallback or {
            "scanned_count": 0, "market_score": 50,
            "strategies": ["爆量長紅", "近高強勢", "動能突破", "穩健守盤"],
            "candidates": [], "sectors_top": [], "sectors_bottom": [],
        }

    prefix_map = {
        "23": "電子／半導體與零組件", "24": "電子／IC設計與品牌", "30": "電子／光電與電腦",
        "31": "生技／電子中游", "32": "電子／通訊與零組件", "34": "面板／光電",
        "35": "電子／半導體設備", "36": "電子／顯示與模組", "37": "控股／半導體通路",
        "49": "通訊／網通", "61": "資訊／零組件", "62": "電子／測試與設備",
        "64": "生技／IC設計", "66": "綠能／系統整合", "28": "金融保險",
        "26": "航運物流", "20": "鋼鐵", "11": "水泥", "12": "食品",
        "13": "塑膠", "14": "紡織", "16": "電器電纜", "17": "化學／生技", "99": "傳產綜合",
    }

    candidates = []
    sector_buckets = {}
    scanned_count = 0

    for r in all_rows:
        code = str(r.get("Code", "")).strip()
        if not (code.isdigit() and len(code) == 4):
            continue
        scanned_count += 1
        name = str(r.get("Name", "")).strip()
        close = safe_float(r.get("ClosingPrice"))
        open_p = safe_float(r.get("OpeningPrice"))
        high_p = safe_float(r.get("HighestPrice"))
        change = safe_float(r.get("Change"))
        vol = safe_float(r.get("TradeVolume"), 0.0)
        if not close or close <= 0 or change is None:
            continue
        prev_close = close - change
        if prev_close <= 0:
            continue

        chg_pct = round((change / prev_close) * 100, 2)
        sector = prefix_map.get(code[:2], "其他上市")
        b = sector_buckets.setdefault(sector, {"sum": 0.0, "count": 0, "up": 0})
        b["sum"] += chg_pct
        b["count"] += 1
        if chg_pct > 0:
            b["up"] += 1

        near_high = bool(high_p and high_p > 0 and (high_p - close) / high_p <= 0.015)
        strong_bar = bool(open_p and close > open_p and chg_pct >= 3.0)
        high_vol = vol >= 10_000_000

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

    sectors = [
        {
            "sector": s_name,
            "avg_chg_pct": round(b["sum"] / b["count"], 2),
            "up_ratio": round(b["up"] / b["count"] * 100, 1),
            "count": b["count"],
        }
        for s_name, b in sector_buckets.items()
        if b["count"] >= 5
    ]
    sectors.sort(key=lambda x: x["avg_chg_pct"], reverse=True)

    score = 50.0
    t_pct = safe_float(taiex.get("change_pct"), 0.0)
    score += max(-20.0, min(20.0, t_pct * 8.0))
    if ma_taiex:
        if ma_taiex.get("level") == "healthy":
            score += 12.0
        elif ma_taiex.get("level") == "warning":
            score -= 8.0
    total_net = sum(
        float(i.get("net_billion", 0.0))
        for i in (institutions or [])
        if "合計" not in str(i.get("name", ""))
    )
    if total_net > 50:
        score += 8.0
    elif total_net < -50:
        score -= 8.0

    return {
        "scanned_count": scanned_count,
        "market_score": int(max(0, min(100, round(score)))),
        "strategies": ["爆量長紅", "近高強勢", "動能突破", "穩健守盤"],
        "candidates": candidates[:60],
        "sectors_top": sectors[:8],
        "sectors_bottom": list(reversed(sectors[-5:])) if len(sectors) >= 5 else [],
    }

def main():
    t0 = time.monotonic()
    out_path = Path("data.json")
    prev = load_previous_data(out_path)
    prev_pm = prev.get("premarket") or {}
    prev_ma = prev.get("ma_spread") or {}

    tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))

    all_rows = get_all_twse_rows(prev.get("_raw_rows_cache") or [])
    taiex = get_taiex_summary(prev.get("taiex") or {})
    stocks, etfs = get_daily_stock_and_etf(all_rows, prev.get("stocks") or [], prev.get("etfs") or [])
    institutions = get_institutional_investors(prev.get("institutional_investors") or [])
    night_futures = get_taifex_night_futures(prev_pm.get("night_futures"))

    nasdaq = fetch_yahoo_quote("^IXIC", "那斯達克", "Yahoo Finance", prev_pm.get("nasdaq") or {})
    dow = fetch_yahoo_quote("^DJI", "道瓊", "Yahoo Finance", prev_pm.get("dow") or {})
    vix = fetch_yahoo_quote("^VIX", "VIX 恐慌指數", "CBOE / Yahoo Finance", prev_pm.get("vix") or {})

    ma_taiex = calc_ma_spread("^TWII", prev_ma.get("taiex"), 30, 90)
    prev_ma_stocks = prev_ma.get("stocks") or {}
    prev_ma_etfs = prev_ma.get("etfs") or {}
    ma_spread = {
        "taiex": ma_taiex,
        "stocks": {c: calc_ma_spread(f"{c}.TW", prev_ma_stocks.get(c), 30, 90) for c in WATCH_STOCKS},
        "etfs": {c: calc_ma_spread(f"{c}.TW", prev_ma_etfs.get(c), 30, 90) for c in WATCH_ETFS},
    }
    screener = build_tw_screener(all_rows, taiex, institutions, ma_taiex, prev.get("screener") or {})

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

    tmp_path = Path("data.json.tmp")
    tmp_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(out_path)
    print(f"完成更新 data.json（耗時 {time.monotonic() - t0:.1f}s，掃描 {screener['scanned_count']} 檔）")

if __name__ == "__main__":
    main()
