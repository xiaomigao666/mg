# -*- coding: utf-8 -*-
"""
大A量能追踪 · 分时累计成交额对比
三条曲线：前前交易日 / 前一交易日 / 今日实时
数据源：东方财富分时接口（免费、无需鉴权）
"""
import time
import json
import re
import requests
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
from streamlit_autorefresh import st_autorefresh
from datetime import datetime, timedelta, timezone

# ---------------- 页面配置 ----------------
st.set_page_config(page_title="大A量能追踪", page_icon="📈", layout="wide")
# 每 60 秒自动刷新（交易时段实时跟新）
st_autorefresh(interval=60_000, key="autorefresh")


def _rerun():
    """兼容不同 streamlit 版本的重新运行（1.27+ 用 rerun，旧版用 experimental_rerun）。"""
    if hasattr(st, "rerun"):
        st.rerun()
    else:
        st.experimental_rerun()

# ---------------- 可选访问密码 ----------------
def require_password():
    try:
        pwd = st.secrets.get("APP_PASSWORD", "")
    except Exception:
        pwd = ""  # streamlit 1.23 无 secrets.toml 时会抛 FileNotFoundError
    if not pwd:
        return  # 未设置密码 = 公开访问
    if st.session_state.get("authed"):
        return
    st.markdown("### 🔒 请输入访问密码")
    u = st.text_input("密码", type="password", key="pw")
    if st.button("进入", key="pw_btn", type="primary"):
        if u == pwd:
            st.session_state["authed"] = True
            _rerun()
        else:
            st.error("密码错误")
    st.stop()

require_password()

# ---------------- 常量 ----------------
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}

# 标的定义：新浪 symbol -> 显示名（沪深两市 = 上证指数 + 深证综指，二者合计覆盖全市场）
INDICES = {
    "沪深两市": [("sh000001", "上证指数"), ("sz399106", "深证综指")],
    "上证指数": [("sh000001", "上证指数")],
    "深证成指": [("sz399001", "深证成指")],
    "创业板指": [("sz399006", "创业板指")],
    "科创50": [("sh000688", "科创50")],
    "上证50": [("sh000016", "上证50")],
    "沪深300": [("sh000300", "沪深300")],
    "中证500": [("sh000905", "中证500")],
}


def _symbol_to_secid(symbol: str) -> str:
    """新浪 symbol(sh000001) -> 东财 secid(1.000001)。"""
    return ("1." if symbol.startswith("sh") else "0.") + symbol[2:]


def _fetch_sina(symbol: str, datalen: int = 750) -> pd.DataFrame:
    """新浪分时接口：返回最近约3个交易日每分钟成交量(股)/成交额(元)，均为增量。"""
    url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData"
    r = requests.get(url, params={"symbol": symbol, "scale": "1", "ma": "no", "datalen": datalen},
                     headers=HEADERS, timeout=15)
    m = re.search(r"\((\[.*\])\)", r.text, re.S)
    arr = json.loads(m.group(1))
    rows = []
    for x in arr:
        rows.append((x["day"], float(x["volume"]) / 100.0, float(x["amount"])))  # 手, 元
    df = pd.DataFrame(rows, columns=["ts", "vol", "amount"])
    if not df.empty:
        df["date"] = df["ts"].str[:10]
        df["time"] = df["ts"].str[11:16]  # HH:MM
    return df


def _fetch_eastmoney(symbol: str, ndays: int = 3) -> pd.DataFrame:
    """东财分时接口（兜底）：返回最近 ndays 个交易日每分钟成交量(手)/成交额(元)，均为增量。"""
    url = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"
    params = {
        "secid": _symbol_to_secid(symbol),
        "ndays": ndays,
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "iscr": "0",
    }
    r = requests.get(url, params=params, headers={**HEADERS, "Referer": "https://quote.eastmoney.com/"}, timeout=15)
    j = r.json()
    trends = (j.get("data") or {}).get("trends") or []
    rows = []
    for s in trends:
        p = s.split(",")
        rows.append((p[0], float(p[5]), float(p[6])))  # 时间, 成交量(手), 成交额(元)
    df = pd.DataFrame(rows, columns=["ts", "vol", "amount"])
    if not df.empty:
        df["date"] = df["ts"].str[:10]
        df["time"] = df["ts"].str[11:16]
    return df


@st.cache_data(ttl=30, show_spinner=False)
def fetch_secid(symbol: str, datalen: int = 750) -> pd.DataFrame:
    """主源新浪，失败后东财兜底。返回每分钟增量（vol 手 / amount 元）。"""
    for attempt in range(3):
        try:
            df = _fetch_sina(symbol, datalen)
            if not df.empty:
                return df
        except Exception:
            pass
        time.sleep(1)
    try:
        df = _fetch_eastmoney(symbol)
        if not df.empty:
            return df
    except Exception:
        pass
    st.error(f"数据拉取失败（{symbol}），稍后自动重试。")
    return pd.DataFrame()


def load_data(choice: str) -> pd.DataFrame:
    symbols = INDICES[choice]
    dfs = [fetch_secid(s) for s, _ in symbols]
    dfs = [d for d in dfs if not d.empty]
    if not dfs:
        return pd.DataFrame()
    if len(dfs) == 1:
        return dfs[0]
    # 沪深两市：按 日期+时间 合并求和
    g = pd.concat(dfs).groupby(["date", "time"], as_index=False)[["vol", "amount"]].sum()
    return g


# ---------------- 分时时间轴工具 ----------------
def time_to_min(t: str) -> int:
    """HH:MM -> 相对 09:30 的分钟数（午休折叠，13:01=121，符合分时图习惯）。"""
    hh, mm = map(int, t.split(":"))
    if hh < 12:
        return (hh - 9) * 60 + mm - 30
    return 120 + (hh - 13) * 60 + mm


def min_to_time(m: int) -> str:
    if m <= 120:
        total = 9 * 60 + 30 + m
    else:
        total = 13 * 60 + (m - 120)
    hh, mm = divmod(total, 60)
    return f"{hh:02d}:{mm:02d}"


# ---------------- 主逻辑 ----------------
st.title("📈 大A量能追踪")
st.caption("分时累计成交额对比 · 今日实时 vs 前两个交易日 · 数据源：新浪分时（东方财富兜底）")

col1, col2, col3 = st.columns([2, 2, 1])
with col1:
    choice = st.selectbox("标的", list(INDICES.keys()), index=0)
with col2:
    metric = st.radio("量能口径", ["成交额（亿元）", "成交量（亿手）"], horizontal=True)
with col3:
    st.write("")
    st.write("")
    if st.button("🔄 立即刷新", type="primary"):
        fetch_secid.clear()
        _rerun()

data = load_data(choice)
if data.empty:
    st.warning("暂无数据（可能接口暂不可用或标的无分时数据）。")
    st.stop()

use_amount = metric.startswith("成交额")
val_col = "amount" if use_amount else "vol"
unit = "亿元" if use_amount else "亿手"
div = 1e8  # 成交额: 元->亿元；成交量: 手->亿手

data["min"] = data["time"].map(time_to_min)
data = data.sort_values(["date", "min"]).reset_index(drop=True)
# 接口返回的是每分钟增量，需按日做累计和才是“累计成交额/量”曲线
data["val"] = data.groupby("date")[val_col].cumsum() / div

dates = sorted(data["date"].unique())
days = {}
for d in dates:
    sub = data[data["date"] == d].sort_values("min")
    days[d] = dict(zip(sub["min"], sub["val"]))

# 前两交易日 / 今日
if len(dates) >= 3:
    d_prev2, d_prev1, d_today = dates[-3], dates[-2], dates[-1]
elif len(dates) == 2:
    d_prev2, d_prev1, d_today = None, dates[0], dates[1]
else:
    d_prev2, d_prev1, d_today = None, None, dates[0]

# 判断最新交易日是否就是“今天”（北京时间 UTC+8）——非交易日/开盘前会不同
today_cn = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
is_live = (d_today == today_cn)
today_label = "今日实时" if is_live else "最近交易日"

if not is_live:
    st.info(f"当前非交易时段（今日 {today_cn} 尚未开盘或无数据），最新交易日为 {d_today}。")

series = []
for label, d, color, width in [
    ("前前交易日", d_prev2, "#9aa0a6", 1.6),
    ("前一交易日", d_prev1, "#3b82f6", 1.6),
    (today_label, d_today, "#e63946", 2.6),
]:
    if d is None:
        continue
    mins = sorted(days[d].keys())
    series.append({
        "label": f"{label} {d[5:]}",
        "date": d,
        "mins": mins,
        "vals": [days[d][m] for m in mins],
        "color": color,
        "width": width,
        "is_today": (d == d_today),
    })

# ---------------- 顶部指标卡 ----------------
today = days[d_today]
today_now_min = max(today.keys())
today_now_val = today[today_now_min]

def same_minute_val(d, m):
    if d is None:
        return None
    dd = days[d]
    return dd.get(m) if m in dd else (dd[max(dd.keys())] if dd else None)

prev1_same = same_minute_val(d_prev1, today_now_min)
prev2_same = same_minute_val(d_prev2, today_now_min)
prev1_full = days[d_prev1][max(days[d_prev1].keys())] if d_prev1 else None
prev2_full = days[d_prev2][max(days[d_prev2].keys())] if d_prev2 else None

def fmt(v):
    return "—" if v is None else f"{v:,.0f}"

def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return (a - b) / b * 100

c = st.columns(4)
c[0].metric("今日当前" + unit, fmt(today_now_val),
            f"截至 {min_to_time(today_now_min)}")
c[1].metric(f"vs 前日同刻", fmt(prev1_same),
            None if pct(today_now_val, prev1_same) is None else f"{pct(today_now_val, prev1_same):+.1f}%")
c[2].metric(f"vs 前前日同刻", fmt(prev2_same),
            None if pct(today_now_val, prev2_same) is None else f"{pct(today_now_val, prev2_same):+.1f}%")
c[3].metric(f"前日全天 {d_prev1[5:] if d_prev1 else ''}", fmt(prev1_full),
            None if pct(today_now_val, prev1_full) is None else f"今日已达 {pct(today_now_val, prev1_full):.0f}%")

# ---------------- 图表 ----------------
fig = go.Figure()
for s in series:
    times = [min_to_time(m) for m in s["mins"]]
    fig.add_trace(go.Scatter(
        x=s["mins"], y=s["vals"], mode="lines", name=s["label"],
        line=dict(color=s["color"], width=s["width"]),
        customdata=times,
        hovertemplate="%{customdata} · %{y:,.0f} " + unit + "<extra>" + s["label"] + "</extra>",
    ))

# 当前时间竖线（仅交易时段显示“现在”）
today_s = next((s for s in series if s["is_today"]), None)
if today_s is not None and is_live:
    fig.add_vline(x=today_now_min, line_dash="dot", line_color="#e63946", opacity=0.5)
    fig.add_annotation(x=today_now_min, y=today_now_val, text=f" 现在 {min_to_time(today_now_min)}",
                       showarrow=False, font=dict(color="#e63946", size=12), xanchor="left")

tick_mins = [0, 60, 120, 180, 240]
tick_labels = ["09:30", "10:30", "11:30", "14:00", "15:00"]
fig.update_xaxes(
    tickvals=tick_mins, ticktext=tick_labels, title="交易时段",
    showgrid=True, gridcolor="#eef0f3", zeroline=False,
)
fig.update_yaxes(
    title=f"累计{unit}", gridcolor="#eef0f3", zeroline=False,
    ticksuffix="" if use_amount else "",
)
fig.update_layout(
    height=520, margin=dict(l=10, r=10, t=30, b=10),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
    hovermode="x unified",
    paper_bgcolor="white", plot_bgcolor="white",
)

st.plotly_chart(fig, use_container_width=True)

# ---------------- 底部说明 ----------------
st.markdown(
    "**说明**：曲线为各交易日盘中**累计**" + unit + "（9:30 起累加）。"
    "今日为实时数据，前两日为完整全天。沪深两市 = 上证指数 + 深证综指合计。"
    "交易日 9:15-15:05 之间自动每 60 秒刷新。"
)
