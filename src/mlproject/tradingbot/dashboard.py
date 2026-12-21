"""Live analysis dashboard: ``python -m mlproject.tradingbot dashboard``
(or ``streamlit run src/mlproject/tradingbot/dashboard.py``).

Read-only: it shows prices, moving averages and signals. It never places orders.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from mlproject.tradingbot.analysis import crossovers, indicators, snapshot
from mlproject.tradingbot.config import API_KEY_ENV, SECRET_KEY_ENV, BotConfig, load_config
from mlproject.tradingbot.data import AlpacaDataSource, CsvDataSource

REPO_ROOT = Path(__file__).resolve().parents[3]
SAMPLE_CSV = REPO_ROOT / "tests" / "tradingbot" / "fixtures" / "sample_bars.csv"
DEFAULT_CONFIG = os.environ.get("TRADINGBOT_CONFIG") or str(REPO_ROOT / "examples" / "bot.example.yaml")

LIVE, REPLAY = "Alpaca (live)", "Sample data (replay)"
BLUE, ORANGE, GREEN, RED = "#2563eb", "#f59e0b", "#16a34a", "#dc2626"

st.set_page_config(page_title="Trading bot: live analysis", page_icon="📈", layout="wide")


def _defaults() -> BotConfig:
    try:
        return load_config(DEFAULT_CONFIG)
    except Exception:  # missing file, PyYAML absent, bad config: fall back to defaults
        return BotConfig()


@st.cache_data(ttl=55, show_spinner=False)
def fetch_live(symbols: tuple[str, ...], timeframe: str, lookback_days: int, feed: str):
    key, secret = os.environ.get(API_KEY_ENV), os.environ.get(SECRET_KEY_ENV)
    end = datetime.now(timezone.utc)
    return AlpacaDataSource(key, secret, feed=feed).get_bars(
        list(symbols), end - timedelta(days=lookback_days), end, timeframe
    )


@st.cache_data(show_spinner=False)
def load_sample():
    return CsvDataSource(SAMPLE_CSV).get_bars(["AAA", "BBB"])


def price_chart(sym: str, ind: pd.DataFrame, fast: int, slow: int, show_bars: int) -> go.Figure:
    view = ind.iloc[-show_bars:]
    cross = crossovers(ind)
    cross = cross[cross["time"] >= view.index[0]]
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.78, 0.22], vertical_spacing=0.03)
    fig.add_trace(go.Candlestick(x=view.index, open=view["open"], high=view["high"], low=view["low"],
                                 close=view["close"], name=sym, increasing_line_color="#0d9488",
                                 decreasing_line_color="#e11d48", showlegend=False), row=1, col=1)
    fig.add_trace(go.Scatter(x=view.index, y=view["sma_fast"], name=f"SMA {fast}",
                             line=dict(color=BLUE, width=1.8)), row=1, col=1)
    fig.add_trace(go.Scatter(x=view.index, y=view["sma_slow"], name=f"SMA {slow}",
                             line=dict(color=ORANGE, width=1.8)), row=1, col=1)
    for kind, color, symbol in (("buy", GREEN, "triangle-up"), ("sell", RED, "triangle-down")):
        pts = cross[cross["type"] == kind]
        fig.add_trace(go.Scatter(x=pts["time"], y=pts["price"], mode="markers", name=f"{kind.title()} signal",
                                 marker=dict(symbol=symbol, size=13, color=color,
                                             line=dict(color="white", width=1))), row=1, col=1)
    fig.add_trace(go.Bar(x=view.index, y=view["volume"], name="Volume", marker_color="#94a3b8",
                         showlegend=False), row=2, col=1)
    fig.update_layout(height=520, margin=dict(l=10, r=10, t=10, b=10), xaxis_rangeslider_visible=False,
                      legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0), hovermode="x unified")
    if len(view) > 1 and (view.index[1] - view.index[0]) >= pd.Timedelta(days=1):
        fig.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"])])  # hide weekend gaps
    fig.update_yaxes(title_text="Price ($)", row=1, col=1)
    fig.update_yaxes(title_text="Volume", row=2, col=1)
    return fig


def summary_table(snaps) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Symbol": s.symbol,
                "Signal": s.signal_label,
                "Last price": s.price,
                "Change": s.change_pct,
                "SMA gap": s.sma_gap_pct,
                "Last cross": (f"{s.last_cross_type} {s.bars_since_cross} bars ago"
                               if s.last_cross_type else "none in window"),
                "As of": s.time.strftime("%Y-%m-%d %H:%M UTC"),
            }
            for s in snaps
        ]
    )


# ---------------------------------------------------------------- sidebar
cfg = _defaults()
params = cfg.strategy.params if cfg.strategy.name == "sma_crossover" else {}

with st.sidebar:
    st.header("Settings")
    has_keys = bool(os.environ.get(API_KEY_ENV) and os.environ.get(SECRET_KEY_ENV))
    source = st.radio("Data source", [LIVE, REPLAY], index=0 if has_keys else 1,
                      help="Replay feeds the bundled synthetic sample one bar per refresh, for trying the app offline.")
    if source == LIVE:
        symbols_text = st.text_input("Symbols", ", ".join(cfg.symbols))
        timeframe = st.selectbox("Bar size", ["1Day", "1Hour", "15Min", "5Min", "1Min"],
                                 index=["1Day", "1Hour", "15Min", "5Min", "1Min"].index(cfg.timeframe)
                                 if cfg.timeframe in ["1Day", "1Hour", "15Min", "5Min", "1Min"] else 0)
        lookback = st.number_input("History (calendar days)", 5, 3650, max(cfg.lookback_days, 120), step=5)
    fast = st.number_input("Fast SMA", 1, 400, int(params.get("fast", 20)))
    slow = st.number_input("Slow SMA", 2, 500, int(params.get("slow", 50)))
    show_bars = st.slider("Bars shown on chart", 30, 1000, 200, step=10)
    refresh = st.select_slider("Refresh every", [5, 15, 30, 60, 120, 300], value=60 if source == LIVE else 5,
                               format_func=lambda s: f"{s}s")
    st.caption(f"Defaults from `{Path(DEFAULT_CONFIG).name}`. The dashboard is read-only and places no orders.")

st.title("Live analysis")
if fast >= slow:
    st.error("Fast SMA must be shorter than slow SMA.")
    st.stop()
if source == LIVE and not has_keys:
    st.warning(f"Set `{API_KEY_ENV}` and `{SECRET_KEY_ENV}` (your Alpaca paper keys) before starting the app, "
               f"or switch to **{REPLAY}** in the sidebar.")
    st.stop()


# ---------------------------------------------------------------- live body
@st.fragment(run_every=refresh)
def live_view():
    if source == LIVE:
        symbols = tuple(s.strip().upper() for s in symbols_text.split(",") if s.strip())
        if not symbols:
            st.info("Enter at least one symbol.")
            return
        try:
            bars = fetch_live(symbols, timeframe, int(lookback), cfg.data_feed)
        except Exception as exc:
            st.error(f"Couldn't fetch bars from Alpaca: {exc}")
            return
    else:
        full = load_sample()
        n = len(next(iter(full.values())))
        cursor = st.session_state.get("replay_cursor", min(slow + 120, n - 1))
        st.session_state["replay_cursor"] = cursor + 1 if cursor + 1 < n else slow + 1  # loop around
        bars = {s: df.iloc[: cursor + 1] for s, df in full.items()}
        symbols = tuple(bars)

    inds, snaps = {}, []
    for sym in symbols:
        frame = bars.get(sym)
        if frame is None or len(frame) <= slow:
            st.warning(f"{sym}: only {0 if frame is None else len(frame)} bars; need more than {slow}. "
                       "Increase the history.")
            continue
        inds[sym] = indicators(frame, int(fast), int(slow))
        snaps.append(snapshot(sym, inds[sym]))
    if not snaps:
        return

    stamp = datetime.now().strftime("%H:%M:%S")
    st.caption(f"{source} · updated {stamp} · refreshes every {refresh}s"
               + (" · synthetic tickers, not real prices" if source == REPLAY else ""))

    cols = st.columns(min(len(snaps), 4))
    for col, s in zip(cols * ((len(snaps) // len(cols)) + 1), snaps):
        with col:
            st.metric(f"{s.symbol} · {s.signal_label}", f"${s.price:,.2f}", f"{s.change_pct:+.2%}")
            near = abs(s.sma_gap_pct) < 0.005
            st.caption(f"SMA gap {s.sma_gap_pct:+.2%}" + (" · **near a cross**" if near else ""))

    st.dataframe(
        summary_table(snaps), hide_index=True, use_container_width=True,
        column_config={
            "Last price": st.column_config.NumberColumn(format="$%.2f"),
            "Change": st.column_config.NumberColumn(format="percent"),
            "SMA gap": st.column_config.NumberColumn(format="percent",
                                                     help="(fast SMA − slow SMA) / slow SMA. Crossing zero flips the signal."),
        },
    )

    tabs = st.tabs(list(inds))
    for tab, sym in zip(tabs, inds):
        with tab:
            st.markdown(f"**{sym}** · price with SMA {int(fast)}/{int(slow)}")
            st.plotly_chart(price_chart(sym, inds[sym], int(fast), int(slow), show_bars),
                            use_container_width=True, key=f"chart-{sym}")
            recent = crossovers(inds[sym]).tail(10).iloc[::-1]
            recent["time"] = recent["time"].dt.strftime("%Y-%m-%d %H:%M")
            if len(recent):
                st.caption("Recent signal changes")
                st.dataframe(recent, hide_index=True, use_container_width=True,
                             column_config={"price": st.column_config.NumberColumn(format="$%.2f")})


live_view()
st.caption("Educational software, not financial advice. Signals are computed on the latest bar, "
           "which may still be forming during market hours.")
