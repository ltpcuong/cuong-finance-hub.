from __future__ import annotations

import json
import html as html_lib
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
import requests
import streamlit as st
from bs4 import BeautifulSoup
from streamlit_autorefresh import st_autorefresh

# Optional data providers. App remains usable when either package is unavailable.
try:
    import feedparser
except Exception:
    feedparser = None

try:
    import yfinance as yf
except Exception:
    yf = None

APP_NAME = "TỔNG HỢP TIN TỨC CỦA CƯỜNG"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125 Safari/537.36",
    "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
}
PNJ_URL = "https://www.pnj.com.vn/site/gia-vang"
DOJI_URL = "https://banggia.doji.vn/"
XAU_URL = "https://api.gold-api.com/price/XAU"
FX_URL = "https://open.er-api.com/v6/latest/USD"
BANK_URL = "https://chottop.com/lai-suat-ngan-hang?sap-xep=lai-suat-khong-ky-han"
RSS_FEEDS = {
    "Kinh doanh": "https://vnexpress.net/rss/kinh-doanh.rss",
    "Chứng khoán": "https://vnexpress.net/rss/chung-khoan.rss",
    "Tin mới": "https://vnexpress.net/rss/tin-moi-nhat.rss",
}

st.set_page_config(page_title=APP_NAME, page_icon="📊", layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
:root { color-scheme: dark; }
.stApp { background: radial-gradient(circle at 10% 0%, #1b2a43 0%, #0b1220 46%, #080e18 100%); }
.block-container { max-width: 1580px; padding-top: 1.15rem; padding-bottom: 2.5rem; }
section[data-testid="stSidebar"] { background: #0d1727; border-right: 1px solid #263953; }
[data-testid="stMetric"] { background: linear-gradient(145deg,#192842,#111c2e); border: 1px solid #2b3d59; border-radius: 15px; padding: 14px 16px; }
[data-testid="stMetricLabel"] p { color: #aebdd2 !important; font-weight: 650; }
[data-testid="stMetricValue"] { color: #f6f8fc !important; }
[data-testid="stDataFrame"] { border: 1px solid #293b55; border-radius: 12px; overflow: hidden; }
.hub-eyebrow { color:#c6a96a; letter-spacing:.16em; font-size:.73rem; font-weight:800; }
.hub-card { background:linear-gradient(145deg,#192842,#111c2e); border:1px solid #2b3d59; padding:17px 18px; border-radius:16px; }
.muted { color:#9db0c9; font-size:.86rem; }
.good { color:#4bd5a2; font-weight:700; } .bad { color:#ff9e9e; font-weight:700; }
.news-card { background:linear-gradient(145deg,#16243a,#101a2a); border:1px solid #2b3d59; border-radius:14px; padding:15px 17px; margin-bottom:10px; }
.news-meta { color:#9db0c9; font-size:.78rem; }
.pill { display:inline-block; border:1px solid #52637c; border-radius:99px; padding:2px 9px; font-size:.72rem; color:#c6d1df; }
hr { border-color:#293b55 !important; }
</style>
""", unsafe_allow_html=True)

# ----------------------------- Shared utilities -----------------------------
def now_local() -> datetime:
    return datetime.now(TZ)


def fmt_num(value: Any, decimals: int = 0) -> str:
    try:
        if value is None or pd.isna(value):
            return "—"
        return f"{float(value):,.{decimals}f}".replace(",", ".")
    except Exception:
        return "—"


def fmt_vnd(value: Any) -> str:
    return "—" if value is None or pd.isna(value) else fmt_num(value) + " ₫"


def fmt_usd(value: Any) -> str:
    return "—" if value is None or pd.isna(value) else "$" + fmt_num(value, 2)


def norm_text(value: Any) -> str:
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s).strip().lower()


def parse_num(value: Any) -> float | None:
    if value is None:
        return None
    s = str(value).strip().replace("−", "-")
    if not s or s in {"-", "—", "–"}:
        return None
    s = re.sub(r"[^0-9,.-]", "", s)
    if not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        pos = max(s.rfind(","), s.rfind("."))
        tail = s[pos + 1:]
        if len(tail) in (1, 2):
            s = re.sub(r"[,\.]", "", s[:pos]) + "." + tail
        else:
            s = re.sub(r"[,\.]", "", s)
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts[-1]) in (1, 2):
            s = "".join(parts[:-1]) + "." + parts[-1]
        else:
            s = "".join(parts)
    try:
        return float(s)
    except ValueError:
        return None


def parse_datetime_any(text: str) -> str | None:
    patterns = [
        r"(?:cập nhật(?: ngày| lúc)?|giá vàng ngày)\s*:?\s*([0-3]?\d[/.-][01]?\d[/.-]\d{4}(?:\s+[0-2]?\d:[0-5]\d(?::[0-5]\d)?)?)",
        r"(?:updated at|last updated)\s*:?\s*([^\n|]{5,35})",
    ]
    for pat in patterns:
        m = re.search(pat, text or "", re.I)
        if m:
            return m.group(1).strip()
    return None


def get_html(url: str, timeout: int = 18) -> str:
    response = requests.get(url, headers=HEADERS, timeout=timeout)
    response.raise_for_status()
    return response.text


def table_rows(html: str) -> list[list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    output: list[list[str]] = []
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if cells:
            output.append(cells)
    return output


def price_multiplier(page_text: str, values: list[float]) -> tuple[float | None, str]:
    t = norm_text(page_text)
    if ("nghin dong/chi" in t or "ngan dong/chi" in t or "1.000 dong/chi" in t or "1.000d/chi" in t or "nghin d/chi" in t or "ngan d/chi" in t):
        return 10_000.0, "nghìn đồng/chỉ → VNĐ/lượng"
    if ("nghin dong/luong" in t or "ngan dong/luong" in t or "1.000 dong/luong" in t or "1.000d/luong" in t or "nghin d/luong" in t or "ngan d/luong" in t):
        return 1_000.0, "nghìn đồng/lượng → VNĐ/lượng"
    if "trieu dong/luong" in t or "trieu dong moi luong" in t or "trieu d/luong" in t:
        return 1_000_000.0, "triệu đồng/lượng → VNĐ/lượng"
    # Detect only unmistakable displayed magnitudes; otherwise refuse to guess.
    if values and min(values) > 30_000_000:
        return 1.0, "VNĐ/lượng"
    if values and 1_000_000 <= min(values) <= 30_000_000:
        return 10.0, "VNĐ/chỉ → VNĐ/lượng"
    return None, "Không xác định được đơn vị giá"


def extract_board_prices(html: str, brand: str, url: str, rendered: bool = False) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    full_text = soup.get_text(" ", strip=True)
    rows = table_rows(html)
    chosen: dict[str, tuple[int, list[str]]] = {}
    for row in rows:
        joined = norm_text(" ".join(row))
        if brand.lower() not in joined and brand.lower() not in norm_text(full_text):
            continue
        nums = [parse_num(x) for x in row]
        nums = [x for x in nums if x is not None]
        if len(nums) < 2:
            continue
        # Price row candidates for 24K / 18K. Prefer ring/bullion rows.
        kind = None
        score = 0
        if any(x in joined for x in ["999.9", "9999", "99.99", "24k"]):
            kind, score = "24K", 10
        elif any(x in joined for x in ["750", "18k", "18 karat"]):
            kind, score = "18K", 10
        if kind is None:
            continue
        if "nhan" in joined or "kim bao" in joined or "thanh" in joined:
            score += 3
        if "sjc" in joined:
            score -= 8
        if kind not in chosen or score > chosen[kind][0]:
            chosen[kind] = (score, row)
    out: dict[str, Any] = {"brand": brand, "source": url, "updated_at": parse_datetime_any(full_text), "status": "Đọc từ website chính thức" + (" · Chromium" if rendered else "")}
    for kind, (_, row) in chosen.items():
        nums = [parse_num(x) for x in row]
        nums = [x for x in nums if x is not None]
        buy_raw, sell_raw = nums[-2], nums[-1]
        mult, unit = price_multiplier(full_text, [buy_raw, sell_raw])
        if mult is None:
            # Some pages show values in 1,000 VND/chỉ but omit unit in extracted text;
            # this is intentionally not inferred from ambiguous small values.
            continue
        buy, sell = buy_raw * mult, sell_raw * mult
        if not (1_000_000 < buy < 1_000_000_000 and 1_000_000 < sell < 1_000_000_000 and sell >= buy):
            continue
        out[kind] = {"product": " ".join(row[:-2]), "buy": buy, "sell": sell, "spread": sell-buy, "unit": unit}
    if not any(k in out for k in ["24K", "18K"]):
        raise RuntimeError(f"Không đọc được dòng giá vàng 24K/18K của {brand}; trang có thể đổi cấu trúc hoặc tải dữ liệu bằng JavaScript.")
    return out


@st.cache_data(ttl=30, show_spinner=False)
def fetch_xau() -> dict[str, Any]:
    payload = requests.get(XAU_URL, headers=HEADERS, timeout=12).json()
    price = parse_num(payload.get("price"))
    if not price or price <= 0:
        raise RuntimeError("API không trả về giá XAU hợp lệ")
    return {"price": price, "updated_at": payload.get("updatedAt"), "source": XAU_URL}


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_fx() -> dict[str, Any]:
    data = requests.get(FX_URL, headers=HEADERS, timeout=12).json()
    rate = data.get("rates", {}).get("VND")
    if not rate:
        raise RuntimeError("Không lấy được tỷ giá USD/VND")
    return {"rate": float(rate), "updated_at": data.get("time_last_update_utc"), "source": FX_URL}


@st.cache_data(ttl=120, show_spinner=False)
def fetch_pnj() -> dict[str, Any]:
    errors = []
    for url in [PNJ_URL, "https://giavang.pnj.com.vn/"]:
        try:
            html = get_html(url)
            board = extract_board_prices(html, "PNJ", url)
            if board:
                return board
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError(" | ".join(errors) or "Không truy cập được bảng giá PNJ")


@st.cache_data(ttl=120, show_spinner=False)
def fetch_doji(try_browser: bool = False) -> dict[str, Any]:
    errors = []
    try:
        html = get_html(DOJI_URL)
        return extract_board_prices(html, "DOJI", DOJI_URL)
    except Exception as exc:
        errors.append(str(exc))
    if try_browser:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(locale="vi-VN")
                page.goto(DOJI_URL, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4500)
                html = page.content()
                browser.close()
            return extract_board_prices(html, "DOJI", DOJI_URL, rendered=True)
        except Exception as exc:
            errors.append(f"Chromium: {exc}")
    raise RuntimeError(" | ".join(errors))

# ------------------------------ News feeds -----------------------------------
@st.cache_data(ttl=300, show_spinner=False)
def fetch_news(category: str = "Tất cả", max_items: int = 35) -> list[dict[str, Any]]:
    if feedparser is None:
        raise RuntimeError("Thiếu feedparser; cài requirements.txt để bật bản tin RSS")
    feeds = RSS_FEEDS if category == "Tất cả" else {category: RSS_FEEDS[category]}
    items: list[dict[str, Any]] = []
    for source_name, url in feeds.items():
        parsed = feedparser.parse(url)
        for entry in getattr(parsed, "entries", [])[:max_items]:
            link = getattr(entry, "link", "")
            title = getattr(entry, "title", "Chưa có tiêu đề")
            summary = BeautifulSoup(getattr(entry, "summary", ""), "html.parser").get_text(" ", strip=True)
            published = getattr(entry, "published", "") or getattr(entry, "updated", "")
            items.append({"source": source_name, "title": title, "summary": summary, "link": link, "published": published})
    items.sort(key=lambda x: x.get("published", ""), reverse=True)
    return items[:max_items]

# ------------------------------ Bank rates -----------------------------------
FALLBACK_RATES = pd.DataFrame([
    ["Bắc Á Bank", 4.75, 4.75, 6.55, 6.60], ["GPBank", 3.45, 3.55, 4.90, 5.20],
    ["MBV", 4.00, 4.30, 5.30, 5.70], ["Bảo Việt Bank", 3.90, 4.20, 5.00, 5.30],
    ["Agribank", 2.60, 2.90, 3.50, 5.40], ["ABBank", 3.60, 3.80, 6.05, 6.05],
    ["BIDV", 2.10, 2.40, 3.00, 5.40], ["MBBank", 3.20, 3.60, 4.20, 4.85],
    ["Saigonbank", 4.75, 4.75, 5.90, 6.20], ["Vietcombank", 2.10, 2.40, 3.00, 5.40],
    ["VietinBank", 2.10, 2.40, 3.00, 5.40], ["SCB", np.nan, 1.90, np.nan, 3.70],
    ["MSB", 4.50, 4.50, 5.60, 6.00], ["OCB", 4.75, 4.75, 5.90, 6.20],
    ["PG Bank", 4.75, 4.75, 6.10, 6.20], ["PVcomBank", 3.00, 3.30, 4.20, np.nan],
    ["SeABank", 2.95, 3.45, 3.75, 4.50], ["TPBank", 4.10, 4.10, 4.75, np.nan],
    ["VIB", 4.45, 4.55, 5.20, 6.50], ["Viet Capital Bank", 4.75, 4.75, 6.45, 6.65],
    ["VPBank", 4.65, np.nan, 6.50, 6.60],
], columns=["Ngân hàng", "1 tháng", "3 tháng", "6 tháng", "12 tháng"])
FALLBACK_RATE_DATE = "20/12/2026 · nguồn tổng hợp ChotTop (tại quầy)"


def to_rate(v: Any) -> float:
    if pd.isna(v) or str(v).strip() in {"", "-", "—", "–"}:
        return np.nan
    n = parse_num(str(v).replace("%", ""))
    return float(n) if n is not None else np.nan


@st.cache_data(ttl=900, show_spinner=False)
def fetch_bank_rates() -> tuple[pd.DataFrame, str, str]:
    try:
        html = get_html(BANK_URL, timeout=20)
        tables = pd.read_html(StringIO(html))
        for table in tables:
            cols = [norm_text(c) for c in table.columns]
            if not any("ngan hang" in c for c in cols):
                continue
            df = table.copy()
            df.columns = [str(c).strip() for c in df.columns]
            rename = {}
            for c in df.columns:
                n = norm_text(c)
                if "ngan hang" in n: rename[c] = "Ngân hàng"
                elif "1 thang" in n: rename[c] = "1 tháng"
                elif "3 thang" in n: rename[c] = "3 tháng"
                elif "6 thang" in n: rename[c] = "6 tháng"
                elif "12 thang" in n: rename[c] = "12 tháng"
            df = df.rename(columns=rename)
            wanted = ["Ngân hàng", "1 tháng", "3 tháng", "6 tháng", "12 tháng"]
            if not all(c in df.columns for c in wanted):
                continue
            df = df[wanted].copy()
            for c in wanted[1:]: df[c] = df[c].map(to_rate)
            df = df[df["Ngân hàng"].notna()]
            if not df.empty:
                date_match = re.search(r"Cập nhật\s*([^<\n]{5,40})", BeautifulSoup(html, "html.parser").get_text(" ", strip=True), re.I)
                date_text = date_match.group(1).strip() if date_match else now_local().strftime("%d/%m/%Y %H:%M")
                return df, "Dữ liệu tổng hợp công khai · ChotTop", date_text
    except Exception:
        pass
    return FALLBACK_RATES.copy(), "Dữ liệu dự phòng đóng gói trong ứng dụng · ChotTop", FALLBACK_RATE_DATE

# ------------------------------- Stock data ----------------------------------
def normalize_ohlcv(raw: pd.DataFrame) -> pd.DataFrame:
    if raw is None or raw.empty:
        raise RuntimeError("Nhà cung cấp không trả dữ liệu nến")
    df = raw.copy()
    df.columns = [norm_text(c).replace(" ", "_") for c in df.columns]
    aliases = {
        "trading_date": "date", "tradingdate": "date", "time": "date", "timestamp": "date",
        "open_price": "open", "high_price": "high", "low_price": "low", "close_price": "close",
        "vol": "volume", "total_volume": "volume", "matching_volume": "volume",
    }
    df = df.rename(columns={c: aliases.get(c, c) for c in df.columns})
    if "date" not in df.columns:
        if isinstance(df.index, pd.DatetimeIndex):
            df = df.reset_index().rename(columns={df.reset_index().columns[0]: "date"})
        else:
            for candidate in ["trading_date", "date", "time", "index"]:
                if candidate in df.columns:
                    df = df.rename(columns={candidate: "date"}); break
    required = ["open", "high", "low", "close"]
    if not all(c in df.columns for c in required):
        # VNStock source versions sometimes capitalize or prefix these fields.
        for c in list(df.columns):
            for base in required:
                if c.endswith("_" + base): df = df.rename(columns={c: base})
    if not all(c in df.columns for c in required):
        raise RuntimeError("Không nhận diện được cột OHLC từ nguồn dữ liệu chứng khoán")
    if "date" not in df.columns:
        raise RuntimeError("Dữ liệu chứng khoán không có cột ngày giao dịch")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    if getattr(df["date"].dt, "tz", None) is not None:
        df["date"] = df["date"].dt.tz_localize(None)
    for c in required + (["volume"] if "volume" in df.columns else []):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["date", "open", "high", "low", "close"]).sort_values("date")
    if df.empty:
        raise RuntimeError("Dữ liệu OHLC sau chuẩn hóa đang rỗng")
    if "volume" not in df.columns: df["volume"] = 0
    return df[["date", "open", "high", "low", "close", "volume"]].drop_duplicates("date").reset_index(drop=True)


@st.cache_data(ttl=600, show_spinner=False)
def fetch_market_history(symbol: str = "VNINDEX", is_index: bool = True) -> pd.DataFrame:
    try:
        from vnstock import Market
    except Exception as exc:
        raise RuntimeError("Chưa cài được thư viện vnstock. Chạy pip install -r requirements.txt") from exc
    errors = []
    for source in ["ssi", "tcbs", "dnse", "fhsc"]:
        try:
            market = Market(source)
            instrument = market.index(symbol) if is_index else market.equity(symbol)
            try:
                raw = instrument.ohlcv(length="2Y")
            except Exception:
                raw = instrument.ohlcv(length=500)
            return normalize_ohlcv(raw)
        except Exception as exc:
            errors.append(f"{source}: {exc}")
    raise RuntimeError("Không lấy được dữ liệu từ các nguồn VNStock. " + " | ".join(errors[-2:]))


@st.cache_data(ttl=900, show_spinner=False)
def fetch_xau_history(period: str = "2y") -> pd.DataFrame:
    if yf is None:
        raise RuntimeError("Chưa cài yfinance để lấy lịch sử XAU/USD")
    data = yf.download("XAUUSD=X", period=period, interval="1d", auto_adjust=True, progress=False)
    if data is None or data.empty:
        raise RuntimeError("Yahoo Finance không trả lịch sử XAU/USD; chỉ còn giá giao ngay hiện tại từ Gold API")
    if isinstance(data.columns, pd.MultiIndex):
        data.columns = data.columns.get_level_values(0)
    df = data.reset_index()
    date_col = "Date" if "Date" in df.columns else df.columns[0]
    df = df.rename(columns={date_col: "date", "Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
    return normalize_ohlcv(df)


def aggregate_ohlcv(df: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    if timeframe == "Ngày": return df.copy()
    freq = "W-FRI" if timeframe == "Tuần" else "ME"
    x = df.set_index("date").resample(freq).agg({"open":"first", "high":"max", "low":"min", "close":"last", "volume":"sum"}).dropna(subset=["close"])
    return x.reset_index()


def indicators(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c = d["close"].astype(float)
    d["MA10"] = c.rolling(10).mean()
    d["MA50"] = c.rolling(50).mean()
    ema5 = c.ewm(span=5, adjust=False).mean()
    ema8 = c.ewm(span=8, adjust=False).mean()
    d["MACD"] = ema5 - ema8
    d["Signal"] = d["MACD"].ewm(span=3, adjust=False).mean()
    d["Histogram"] = d["MACD"] - d["Signal"]
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rs = gain / loss.replace(0, np.nan)
    d["RSI"] = 100 - (100 / (1 + rs))
    return d


def market_figure(df: pd.DataFrame, title: str) -> go.Figure:
    d = indicators(df)
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=.035,
                        row_heights=[.62, .20, .18], subplot_titles=(title, "MACD (5, 8, 3)", "RSI (14)"))
    fig.add_trace(go.Candlestick(x=d["date"], open=d["open"], high=d["high"], low=d["low"], close=d["close"], name="Giá"), row=1, col=1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["MA10"], name="MA10", line=dict(width=1.4)), row=1, col=1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["MA50"], name="MA50", line=dict(width=1.5, dash="dot")), row=1, col=1)
    fig.add_trace(go.Bar(x=d["date"], y=d["Histogram"], name="Histogram MACD", opacity=.65), row=2, col=1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["MACD"], name="MACD", line=dict(width=1.5)), row=2, col=1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["Signal"], name="Signal", line=dict(width=1.3, dash="dash")), row=2, col=1)
    fig.add_trace(go.Scatter(x=d["date"], y=d["RSI"], name="RSI", line=dict(width=1.5)), row=3, col=1)
    fig.add_hline(y=70, line_dash="dot", line_color="#d97777", row=3, col=1)
    fig.add_hline(y=30, line_dash="dot", line_color="#52b99b", row=3, col=1)
    fig.update_layout(template="plotly_dark", height=790, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      margin=dict(l=10, r=15, t=65, b=20), xaxis_rangeslider_visible=False, hovermode="x unified",
                      legend=dict(orientation="h", y=1.02, x=0))
    fig.update_yaxes(title_text="Giá", row=1, col=1)
    fig.update_yaxes(title_text="MACD", row=2, col=1)
    fig.update_yaxes(title_text="RSI", range=[0,100], row=3, col=1)
    return fig


def market_summary(df: pd.DataFrame) -> dict[str, Any]:
    d = indicators(df).dropna(subset=["close"])
    last = d.iloc[-1]
    prev = d.iloc[-2] if len(d) > 1 else last
    change = float(last["close"] - prev["close"])
    pct = change / float(prev["close"]) * 100 if float(prev["close"]) else 0
    rsi = float(last["RSI"]) if pd.notna(last["RSI"]) else None
    if pd.notna(last["MA10"]) and pd.notna(last["MA50"]) and last["close"] > last["MA10"] > last["MA50"]:
        trend = "Tích cực · Giá > MA10 > MA50"
    elif pd.notna(last["MA10"]) and pd.notna(last["MA50"]) and last["close"] < last["MA10"] < last["MA50"]:
        trend = "Tiêu cực · Giá < MA10 < MA50"
    else:
        trend = "Trung tính / chưa đồng thuận"
    macd_signal = "MACD trên Signal" if last["MACD"] > last["Signal"] else "MACD dưới Signal"
    return {"close":float(last["close"]), "change":change, "pct":pct, "rsi":rsi, "trend":trend, "macd":macd_signal, "date":last["date"]}


def scan_stocks(symbols: list[str], timeframe: str) -> pd.DataFrame:
    results = []
    for symbol in symbols:
        try:
            raw = fetch_market_history(symbol, is_index=False)
            data = indicators(aggregate_ohlcv(raw, timeframe)).dropna(subset=["close"])
            if data.empty: continue
            last = data.iloc[-1]
            prev = data.iloc[-2] if len(data) > 1 else last
            above = pd.notna(last["MA10"]) and pd.notna(last["MA50"]) and last["close"] > last["MA10"] > last["MA50"]
            cross_up = len(data) > 1 and data.iloc[-2]["MACD"] <= data.iloc[-2]["Signal"] and last["MACD"] > last["Signal"]
            rsi = float(last["RSI"]) if pd.notna(last["RSI"]) else np.nan
            pattern = "Xu hướng tăng" if above else "Đang tích lũy / chưa xác nhận"
            if cross_up: pattern += " · MACD cắt lên"
            results.append({"Mã":symbol, "Giá gần nhất":last["close"], "% thay đổi":(last["close"]/prev["close"]-1)*100 if prev["close"] else np.nan,
                            "RSI":rsi, "MACD":last["MACD"], "MA10":last["MA10"], "MA50":last["MA50"], "Mô hình":pattern})
        except Exception as exc:
            results.append({"Mã":symbol, "Giá gần nhất":np.nan, "% thay đổi":np.nan, "RSI":np.nan, "MACD":np.nan, "MA10":np.nan, "MA50":np.nan, "Mô hình":f"Không có dữ liệu: {str(exc)[:90]}"})
    return pd.DataFrame(results)

# ----------------------------- Local history DB -----------------------------
DATA_DIR = Path.home() / ".cuong_finance_hub"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_FILE = DATA_DIR / "history.sqlite3"


def init_db() -> None:
    with sqlite3.connect(DB_FILE) as con:
        con.execute("CREATE TABLE IF NOT EXISTS gold_history (id INTEGER PRIMARY KEY, ts TEXT, source TEXT, product TEXT, buy REAL, sell REAL, unit TEXT)")
        con.commit()


def save_gold_snapshot(source: str, product: str, buy: float | None, sell: float | None, unit: str) -> None:
    with sqlite3.connect(DB_FILE) as con:
        con.execute("INSERT INTO gold_history(ts,source,product,buy,sell,unit) VALUES(?,?,?,?,?,?)",
                    (datetime.now(timezone.utc).isoformat(), source, product, buy, sell, unit))
        con.execute("DELETE FROM gold_history WHERE ts < ?", ((datetime.now(timezone.utc)-timedelta(days=180)).isoformat(),))
        con.commit()


def load_gold_history(hours: int = 720) -> pd.DataFrame:
    cutoff = (datetime.now(timezone.utc)-timedelta(hours=hours)).isoformat()
    with sqlite3.connect(DB_FILE) as con:
        d = pd.read_sql_query("SELECT * FROM gold_history WHERE ts >= ? ORDER BY ts", con, params=(cutoff,))
    if not d.empty:
        d["time"] = pd.to_datetime(d["ts"], utc=True).dt.tz_convert(TZ)
    return d

init_db()

def load_gold_bundle(try_doji_browser: bool = False) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str]]:
    xau = fx = pnj = doji = None
    errors: dict[str, str] = {}
    try: xau = fetch_xau()
    except Exception as exc: errors["XAU/USD"] = str(exc)
    try: fx = fetch_fx()
    except Exception as exc: errors["USD/VND"] = str(exc)
    try: pnj = fetch_pnj()
    except Exception as exc: errors["PNJ"] = str(exc)
    try: doji = fetch_doji(try_browser=try_doji_browser)
    except Exception as exc: errors["DOJI"] = str(exc)
    return xau, fx, pnj, doji, errors

# --------------------------------- Sidebar -----------------------------------
page_options = ["Tổng quan", "Tin tức", "Giá vàng", "Chứng khoán", "Lãi suất & Máy tính"]
_jump_to = st.session_state.pop("_page_jump", None)
if _jump_to in page_options:
    st.session_state["main_navigation"] = _jump_to
if "main_navigation" not in st.session_state:
    st.session_state["main_navigation"] = "Tổng quan"
with st.sidebar:
    st.markdown("# 📊 CƯỜNG FINANCE HUB")
    st.caption("Vàng · Chứng khoán · Lãi suất · Tin tức")
    page = st.radio("DANH MỤC", page_options, key="main_navigation")
    st.divider()
    refresh_seconds = st.selectbox("Tự làm mới giao diện", [30, 60, 120, 300], index=1, format_func=lambda x: f"Mỗi {x} giây")
    if st.button("↻ Làm mới dữ liệu ngay", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
    st.caption("Tần suất cập nhật thực tế còn phụ thuộc nguồn dữ liệu và giờ giao dịch.")
    st.divider()
    st.markdown("### 🔔 Cảnh báo giá vàng")
    alert_enabled = st.checkbox("Bật cảnh báo khi chạm ngưỡng", value=False)
    alert_source = st.selectbox("Theo dõi giá bán ra", ["PNJ 24K", "PNJ 18K", "DOJI 24K", "DOJI 18K", "XAU/USD"])
    alert_unit = "USD/oz" if alert_source == "XAU/USD" else "VNĐ/lượng"
    alert_target = st.number_input(f"Báo khi giá ≤ ({alert_unit})", min_value=0.0, value=0.0, step=10.0 if alert_source == "XAU/USD" else 500_000.0)
    st.caption("Cảnh báo hoạt động khi ứng dụng đang mở và có dữ liệu mới từ nguồn.")
    st.divider()
    st.markdown("**Liên kết nguồn chính**")
    st.markdown("[PNJ](https://www.pnj.com.vn/site/gia-vang) · [DOJI](https://banggia.doji.vn/) · [VNStock](https://vnstocks.com/) · [Lãi suất](https://chottop.com/lai-suat-ngan-hang)")

st_autorefresh(interval=refresh_seconds * 1000, key="cuong_hub_refresh")

# Check the selected gold-price alert on every active page.
if alert_enabled and alert_target > 0:
    _axau, _afx, _apnj, _adoji, _aerrors = load_gold_bundle(False)
    if alert_source == "XAU/USD":
        _alert_value = _axau.get("price") if _axau else None
    else:
        _brand, _kind = alert_source.split(" ")
        _brand_data = _apnj if _brand == "PNJ" else _adoji
        _alert_value = _brand_data.get(_kind, {}).get("sell") if _brand_data else None
    _alert_key = f"{alert_source}:{alert_target}"
    _is_hit = _alert_value is not None and _alert_value <= alert_target
    _was_hit = st.session_state.get("alert_was_hit", False) if st.session_state.get("alert_key") == _alert_key else False
    if _is_hit and not _was_hit:
        _unit_text = "USD/oz" if alert_source == "XAU/USD" else "VNĐ/lượng"
        _message = f"{alert_source} đã chạm {fmt_num(_alert_value, 2 if alert_source == 'XAU/USD' else 0)} {_unit_text} (ngưỡng {fmt_num(alert_target, 2 if alert_source == 'XAU/USD' else 0)})."
        st.toast("🔔 Cảnh báo giá: " + _message, icon="🟡")
        st.warning("🔔 CẢNH BÁO GIÁ: " + _message)
        try:
            if __import__("os").name == "nt":
                from winotify import Notification
                Notification(app_id="Cường Finance Hub", title="Cảnh báo giá vàng", msg=_message, duration="short").show()
        except Exception:
            pass
    st.session_state["alert_key"] = _alert_key
    st.session_state["alert_was_hit"] = _is_hit
    if _alert_value is None:
        st.caption(f"Chưa thể kiểm tra cảnh báo {alert_source}: {_aerrors.get(_brand if alert_source != 'XAU/USD' else 'XAU/USD', 'nguồn đang lỗi')}")

# ------------------------------ Global header --------------------------------
head_left, head_right = st.columns([3.5, 1])
with head_left:
    st.markdown("<div class='hub-eyebrow'>PERSONAL FINANCE & MARKET DASHBOARD</div>", unsafe_allow_html=True)
    st.title(APP_NAME)
    st.caption("Bảng điều khiển tổng hợp thông tin tài chính theo bố cục từ bản thiết kế của bạn.")
with head_right:
    st.markdown("<div class='hub-card'>", unsafe_allow_html=True)
    st.markdown("**GIỜ VIỆT NAM**")
    st.markdown(f"### {now_local().strftime('%H:%M:%S')}")
    st.markdown(f"<span class='muted'>{now_local().strftime('%A, %d/%m/%Y')}</span>", unsafe_allow_html=True)
    st.markdown("</div>", unsafe_allow_html=True)

# ------------------------------- Gold loader ---------------------------------
# --------------------------------- Pages -------------------------------------
if page == "Tổng quan":
    st.subheader("Tổng quan thị trường")
    xau, fx, pnj, doji, errors = load_gold_bundle(False)
    index_df = None
    try: index_df = fetch_market_history("VNINDEX", True)
    except Exception as exc: errors["VNINDEX"] = str(exc)
    kpis = st.columns(4)
    with kpis[0]:
        if xau: st.metric("XAU/USD", fmt_usd(xau["price"]), "USD / ounce")
        else: st.metric("XAU/USD", "Chưa có dữ liệu")
    with kpis[1]:
        if pnj and pnj.get("24K"): st.metric("PNJ · 24K bán ra", fmt_vnd(pnj["24K"]["sell"]), f"Mua {fmt_vnd(pnj['24K']['buy'])}")
        else: st.metric("PNJ · 24K", "Chưa đọc được")
    with kpis[2]:
        if doji and doji.get("24K"): st.metric("DOJI · 24K bán ra", fmt_vnd(doji["24K"]["sell"]), f"Mua {fmt_vnd(doji['24K']['buy'])}")
        else: st.metric("DOJI · 24K", "Chưa đọc được")
    with kpis[3]:
        if index_df is not None:
            idx = market_summary(index_df)
            st.metric("VNINDEX", fmt_num(idx["close"], 2), f"{idx['change']:+.2f} ({idx['pct']:+.2f}%)")
        else: st.metric("VNINDEX", "Chưa có dữ liệu")
    st.divider()
    c1, c2, c3 = st.columns(3)
    with c1:
        st.markdown("<div class='hub-card'>", unsafe_allow_html=True)
        st.markdown("### 🟡 GIÁ VÀNG")
        st.write("Bảng giá PNJ, DOJI; vàng 24K và 18K, giá mua vào – bán ra.")
        st.caption("Biểu đồ XAU/USD theo ngày, tuần, tháng; MACD (5,8,3), RSI, MA10, MA50.")
        st.markdown("</div>", unsafe_allow_html=True)
        if st.button("Mở bảng giá vàng →", key="go_gold", use_container_width=True):
            st.session_state["_page_jump"] = "Giá vàng"; st.rerun()
    with c2:
        st.markdown("<div class='hub-card'>", unsafe_allow_html=True)
        st.markdown("### 📈 CHỨNG KHOÁN")
        st.write("Đồ thị VNINDEX theo ngày, tuần, tháng.")
        st.caption("MACD (5,8,3), RSI, MA10, MA50 và công cụ lọc mã theo mô hình.")
        st.markdown("</div>", unsafe_allow_html=True)
        if st.button("Mở phân tích chứng khoán →", key="go_stock", use_container_width=True):
            st.session_state["_page_jump"] = "Chứng khoán"; st.rerun()
    with c3:
        st.markdown("<div class='hub-card'>", unsafe_allow_html=True)
        st.markdown("### 🏦 LÃI SUẤT TIẾT KIỆM")
        st.write("So sánh lãi suất ngân hàng kỳ hạn 1, 3, 6, 12 tháng.")
        st.caption("Máy tính tiền gửi và khoản vay tự động.")
        st.markdown("</div>", unsafe_allow_html=True)
        if st.button("Mở công cụ lãi suất →", key="go_rates", use_container_width=True):
            st.session_state["_page_jump"] = "Lãi suất & Máy tính"; st.rerun()
    st.markdown("### Tin tài chính mới")
    try:
        news = fetch_news("Tất cả", 8)
        for item in news[:6]:
            st.markdown(f"<div class='news-card'><div class='news-meta'>{html_lib.escape(item['source'])} · {html_lib.escape(item['published'])}</div><b><a href='{html_lib.escape(item['link'], quote=True)}' target='_blank'>{html_lib.escape(item['title'])}</a></b><div class='muted'>{html_lib.escape(item['summary'][:240])}</div></div>", unsafe_allow_html=True)
    except Exception as exc:
        st.info(f"Chưa tải được bản tin RSS: {exc}")
    st.caption("Giá và tin tức hiển thị theo nguồn bên ngoài; đây không phải khuyến nghị mua bán.")

elif page == "Tin tức":
    st.subheader("Tin tức tài chính và thị trường")
    category = st.selectbox("Chuyên mục", ["Tất cả", "Kinh doanh", "Chứng khoán"])
    try:
        news = fetch_news(category, 40)
        st.caption(f"Tìm thấy {len(news)} bản tin · nguồn RSS VnExpress · tải mới mỗi 5 phút")
        if not news:
            st.info("Nguồn RSS hiện chưa trả bài viết.")
        for item in news:
            summary = item["summary"] or "Mở bài viết để xem nội dung chi tiết."
            st.markdown(f"<div class='news-card'><div class='news-meta'><span class='pill'>{html_lib.escape(item['source'])}</span>　{html_lib.escape(item['published'])}</div><h4 style='margin:.45rem 0 .35rem'><a href='{html_lib.escape(item['link'], quote=True)}' target='_blank'>{html_lib.escape(item['title'])}</a></h4><div class='muted'>{html_lib.escape(summary[:420])}</div></div>", unsafe_allow_html=True)
    except Exception as exc:
        st.error(f"Không tải được bản tin: {exc}")
        st.markdown("[Mở VnExpress Kinh doanh](https://vnexpress.net/kinh-doanh) · [Mở mục Chứng khoán](https://vnexpress.net/kinh-doanh/chung-khoan)")

elif page == "Giá vàng":
    st.subheader("Giá vàng PNJ · DOJI · XAU/USD")
    with st.expander("Tùy chọn lấy dữ liệu DOJI", expanded=False):
        try_doji_browser = st.checkbox("Thử mở DOJI bằng Chromium nếu bảng giá tải động", value=False,
                                       help="Chỉ bật khi đã cài Playwright và Chromium theo README.")
    else_browser = locals().get("try_doji_browser", False)
    with st.spinner("Đang tải bảng giá vàng..."):
        xau, fx, pnj, doji, errors = load_gold_bundle(else_browser)
    for brand, data in [("PNJ", pnj), ("DOJI", doji)]:
        st.markdown(f"### {brand}")
        if not data:
            st.warning(f"Chưa lấy được bảng giá {brand}: {errors.get(brand, 'Không rõ lỗi')}")
            st.markdown(f"[Mở bảng giá chính thức {brand}]({PNJ_URL if brand == 'PNJ' else DOJI_URL})")
            continue
        rows = []
        for kind in ["24K", "18K"]:
            if kind in data:
                row = data[kind]
                rows.append({"Loại vàng": kind, "Sản phẩm": row["product"], "Mua vào (VNĐ/lượng)": row["buy"], "Bán ra (VNĐ/lượng)": row["sell"], "Chênh lệch": row["spread"], "Đơn vị nguồn": row["unit"]})
                save_gold_snapshot(brand, kind, row["buy"], row["sell"], "VNĐ/lượng")
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True, column_config={
                "Mua vào (VNĐ/lượng)": st.column_config.NumberColumn(format="%d ₫"),
                "Bán ra (VNĐ/lượng)": st.column_config.NumberColumn(format="%d ₫"),
                "Chênh lệch": st.column_config.NumberColumn(format="%d ₫"),
            })
        st.caption(f"Nguồn: {data['source']} · Cập nhật hiển thị: {data.get('updated_at') or 'website không cung cấp thời điểm đọc được'}")
    st.markdown("### Vàng thế giới")
    world_cols = st.columns(3)
    with world_cols[0]: st.metric("XAU/USD giao ngay", fmt_usd(xau["price"]) if xau else "Chưa có dữ liệu", "USD / troy ounce" if xau else errors.get("XAU/USD", ""))
    with world_cols[1]: st.metric("Tỷ giá USD/VND", fmt_num(fx["rate"], 0) if fx else "Chưa có dữ liệu")
    with world_cols[2]:
        converted = xau["price"] * fx["rate"] * 37.5 / 31.1034768 if xau and fx else None
        st.metric("Quy đổi lý thuyết", fmt_vnd(converted) if converted else "—", "VNĐ/lượng · chưa premium/phí")
    if xau: st.caption(f"API: {xau['source']} · cập nhật từ nhà cung cấp: {xau.get('updated_at')}")
    st.divider()
    st.markdown("### Biểu đồ XAU/USD và chỉ báo kỹ thuật")
    tf = st.radio("Khung thời gian", ["Ngày", "Tuần", "Tháng"], horizontal=True, key="gold_tf")
    try:
        hist = fetch_xau_history("2y")
        hist = aggregate_ohlcv(hist, tf)
        fig = market_figure(hist, f"XAU/USD · {tf}")
        st.plotly_chart(fig, use_container_width=True)
        m = market_summary(hist)
        metrics = st.columns(4)
        metrics[0].metric("Giá đóng cửa gần nhất", fmt_usd(m["close"]))
        metrics[1].metric("RSI", fmt_num(m["rsi"], 1))
        metrics[2].metric("Xu hướng MA", m["trend"])
        metrics[3].metric("MACD", m["macd"])
    except Exception as exc:
        st.info(f"Không lấy được lịch sử XAU/USD để vẽ biểu đồ: {exc}. Giá giao ngay hiện tại vẫn lấy từ Gold API khi API hoạt động.")
    st.markdown("[PNJ chính thức](https://www.pnj.com.vn/site/gia-vang) · [DOJI chính thức](https://banggia.doji.vn/) · [Gold API](https://gold-api.com/assets/gold)")
    st.caption("Đơn vị chuẩn trên bảng là VNĐ/lượng; quy đổi từ bảng gốc chỉ khi nhận diện được đơn vị. Khi không chắc chắn, chương trình không tự đoán giá.")

elif page == "Chứng khoán":
    st.subheader("Phân tích VNINDEX và lọc mã cổ phiếu")
    timeframe = st.radio("Khung xem VNINDEX", ["Ngày", "Tuần", "Tháng"], horizontal=True, key="index_tf")
    with st.spinner("Đang lấy lịch sử VNINDEX..."):
        try:
            index_raw = fetch_market_history("VNINDEX", True)
            index_data = aggregate_ohlcv(index_raw, timeframe)
            idx = market_summary(index_data)
            k = st.columns(4)
            k[0].metric("VNINDEX", fmt_num(idx["close"], 2), f"{idx['change']:+.2f} ({idx['pct']:+.2f}%)")
            k[1].metric("RSI 14", fmt_num(idx["rsi"], 1))
            k[2].metric("Xu hướng MA", idx["trend"])
            k[3].metric("Tín hiệu MACD", idx["macd"])
            st.plotly_chart(market_figure(index_data, f"VNINDEX · {timeframe}"), use_container_width=True)
            st.caption(f"Nến gần nhất: {pd.to_datetime(idx['date']).strftime('%d/%m/%Y')} · dữ liệu từ VNStock · độ trễ tùy nhà cung cấp.")
        except Exception as exc:
            st.error(f"Không lấy được dữ liệu VNINDEX: {exc}")
            st.markdown("[Mở biểu đồ VNINDEX trên TradingView](https://www.tradingview.com/symbols/VNINDEX/)")
            index_data = None
    st.divider()
    st.markdown("### Danh sách mã cổ phiếu có mô hình tuần/tháng")
    symbols_text = st.text_input("Nhập mã cổ phiếu, cách nhau bằng dấu phẩy", "FPT, HPG, MWG, SSI, VCB, VIC, SHB")
    scan_tf = st.radio("Khung lọc", ["Tuần", "Tháng"], horizontal=True, key="scan_tf")
    if st.button("🔎 Quét mô hình cổ phiếu", type="primary"):
        symbols = list(dict.fromkeys([x.strip().upper() for x in symbols_text.split(",") if x.strip()]))[:20]
        with st.spinner(f"Đang phân tích {len(symbols)} mã..."):
            scan = scan_stocks(symbols, scan_tf)
        st.session_state["stock_scan_results"] = scan
        st.session_state["stock_scan_tf"] = scan_tf
    if "stock_scan_results" in st.session_state:
        scan = st.session_state["stock_scan_results"]
        st.caption(f"Kết quả quét khung {st.session_state.get('stock_scan_tf', scan_tf)} · tối đa 20 mã")
        st.dataframe(scan, use_container_width=True, hide_index=True, column_config={
            "% thay đổi": st.column_config.NumberColumn(format="%.2f%%"),
            "RSI": st.column_config.NumberColumn(format="%.1f"),
            "Giá gần nhất": st.column_config.NumberColumn(format="%.2f"),
        })
        st.download_button("Tải kết quả quét CSV", scan.to_csv(index=False).encode("utf-8-sig"), "loc_ma_co_phieu.csv", "text/csv")
    st.caption("MACD được tính theo EMA(5) − EMA(8), đường tín hiệu EMA(3); RSI sử dụng chu kỳ 14. Đây là bộ lọc kỹ thuật tham khảo, không phải tín hiệu đảm bảo lợi nhuận.")

elif page == "Lãi suất & Máy tính":
    st.subheader("Lãi suất tiết kiệm các ngân hàng")
    rates, rate_source, rate_date = fetch_bank_rates()
    a, b = st.columns(2)
    with a:
        term = st.selectbox("Xếp hạng theo kỳ hạn", ["1 tháng", "3 tháng", "6 tháng", "12 tháng"], index=2)
    with b:
        channel = st.selectbox("Hình thức", ["Tại quầy (nguồn bảng so sánh)", "Tham khảo"], index=0)
    rate_view = rates.sort_values(term, ascending=False, na_position="last")
    st.dataframe(rate_view, use_container_width=True, hide_index=True, column_config={c: st.column_config.NumberColumn(format="%.2f%%") for c in ["1 tháng", "3 tháng", "6 tháng", "12 tháng"] if c in rate_view.columns})
    available = rate_view.dropna(subset=[term])
    if not available.empty:
        best = available.iloc[0]
        st.success(f"Mức cao nhất đang có trong bảng: {best['Ngân hàng']} · {best[term]:.2f}%/năm")
    st.caption(f"Nguồn: {rate_source} · {rate_date}. Lãi suất thay đổi theo kênh gửi, số tiền, địa bàn và chính sách từng ngân hàng; kiểm tra lại biểu lãi suất chính thức trước khi gửi.")
    with st.expander("Cập nhật lãi suất bằng file CSV của bạn"):
        st.write("CSV cần các cột: Ngân hàng, 1 tháng, 3 tháng, 6 tháng, 12 tháng. Các mức lãi suất nhập theo %/năm.")
        uploaded = st.file_uploader("Tải bảng lãi suất CSV", type=["csv"], key="rates_csv")
        if uploaded is not None:
            try:
                user_rates = pd.read_csv(uploaded)
                required = ["Ngân hàng", "1 tháng", "3 tháng", "6 tháng", "12 tháng"]
                if all(c in user_rates.columns for c in required):
                    for c in required[1:]: user_rates[c] = user_rates[c].map(to_rate)
                    rates = user_rates[required]
                    st.success("Đã dùng bảng CSV tải lên cho phiên làm việc hiện tại.")
                    st.dataframe(rates, use_container_width=True, hide_index=True)
                else: st.error("File thiếu một hoặc nhiều cột bắt buộc.")
            except Exception as exc: st.error(f"Không đọc được CSV: {exc}")
        st.download_button("Tải CSV mẫu", rates.to_csv(index=False).encode("utf-8-sig"), "mau_lai_suat.csv", "text/csv")
    st.divider()
    st.markdown("## Công cụ tính lãi tự động")
    tab_deposit, tab_loan = st.tabs(["💰 Tính tiền gửi tiết kiệm", "🧮 Tính khoản vay"])
    with tab_deposit:
        d1, d2, d3 = st.columns(3)
        with d1: principal = st.number_input("Số tiền gửi (VNĐ)", min_value=0, value=100_000_000, step=5_000_000, key="deposit_principal")
        with d2: months = st.selectbox("Kỳ hạn gửi", [1, 3, 6, 12], index=2, format_func=lambda x: f"{x} tháng")
        with d3:
            bank_names = rates["Ngân hàng"].dropna().astype(str).tolist()
            selected_bank = st.selectbox("Ngân hàng", bank_names or ["Tự nhập lãi suất"])
        selected_row = rates[rates["Ngân hàng"].astype(str) == selected_bank].head(1)
        suggested_rate = float(selected_row.iloc[0][f"{months} tháng"]) if not selected_row.empty and pd.notna(selected_row.iloc[0][f"{months} tháng"]) else 0.0
        rate = st.number_input("Lãi suất (%/năm)", min_value=0.0, max_value=30.0, value=float(suggested_rate), step=0.1, key="deposit_rate")
        interest = principal * (rate / 100) * months / 12
        total = principal + interest
        r = st.columns(3)
        r[0].metric("Tiền lãi dự kiến", fmt_vnd(interest))
        r[1].metric("Tổng tiền cuối kỳ", fmt_vnd(total))
        r[2].metric("Lợi suất kỳ hạn", f"{(rate*months/12):.2f}%")
        st.caption("Công thức lãi đơn, nhận lãi cuối kỳ; chưa xét thuế/phí, ngày gửi thực tế hoặc quy tắc làm tròn riêng của ngân hàng.")
    with tab_loan:
        l1, l2, l3 = st.columns(3)
        with l1: loan_amount = st.number_input("Số tiền vay (VNĐ)", min_value=0, value=100_000_000, step=5_000_000, key="loan_amount")
        with l2: annual_rate = st.number_input("Lãi suất vay (%/năm)", min_value=0.0, max_value=60.0, value=8.0, step=0.1)
        with l3: term_months = st.number_input("Thời hạn vay (tháng)", min_value=1, max_value=360, value=12, step=1)
        repayment = st.radio("Phương thức trả nợ", ["Gốc đều, lãi giảm dần", "Trả góp đều hàng tháng"], horizontal=True)
        balance = float(loan_amount)
        monthly_rate = annual_rate / 100 / 12
        schedule = []
        if repayment == "Gốc đều, lãi giảm dần":
            principal_part = loan_amount / term_months if term_months else 0
            for m in range(1, int(term_months)+1):
                interest_part = balance * monthly_rate
                paid_principal = min(principal_part, balance)
                payment = paid_principal + interest_part
                balance = max(0, balance - paid_principal)
                schedule.append([m, paid_principal, interest_part, payment, balance])
        else:
            payment_fixed = (loan_amount * monthly_rate / (1-(1+monthly_rate)**(-term_months))) if monthly_rate > 0 and term_months else (loan_amount/term_months if term_months else 0)
            for m in range(1, int(term_months)+1):
                interest_part = balance * monthly_rate
                paid_principal = min(balance, max(0, payment_fixed-interest_part))
                payment = paid_principal + interest_part
                balance = max(0, balance-paid_principal)
                schedule.append([m, paid_principal, interest_part, payment, balance])
        schedule_df = pd.DataFrame(schedule, columns=["Tháng", "Gốc", "Lãi", "Tổng thanh toán", "Dư nợ còn lại"])
        total_interest = float(schedule_df["Lãi"].sum()) if not schedule_df.empty else 0
        total_paid = float(schedule_df["Tổng thanh toán"].sum()) if not schedule_df.empty else 0
        lr = st.columns(3)
        lr[0].metric("Tổng lãi phải trả", fmt_vnd(total_interest))
        lr[1].metric("Tổng tiền trả", fmt_vnd(total_paid))
        lr[2].metric("Kỳ đầu tiên", fmt_vnd(schedule_df.iloc[0]["Tổng thanh toán"]) if not schedule_df.empty else "—")
        display = schedule_df.copy()
        for c in ["Gốc", "Lãi", "Tổng thanh toán", "Dư nợ còn lại"]: display[c] = display[c].map(lambda x: fmt_vnd(x))
        st.dataframe(display, use_container_width=True, hide_index=True)
        st.download_button("Tải lịch trả nợ CSV", schedule_df.to_csv(index=False).encode("utf-8-sig"), "lich_tra_no.csv", "text/csv")
    st.caption("Công cụ tính toán mang tính tham khảo; lịch trả nợ thật phụ thuộc hợp đồng, phí, bảo hiểm và phương pháp tính lãi của bên cho vay.")

# -------------------------------- Footer --------------------------------------
st.divider()
st.markdown("<div class='muted'>CƯỜNG FINANCE HUB · Tổng hợp thông tin từ các nguồn bên ngoài · Dùng để tham khảo, không phải khuyến nghị đầu tư hay cam kết dữ liệu thời gian thực.</div>", unsafe_allow_html=True)
