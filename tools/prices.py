import re

import pandas as pd
import yfinance as yf
from langchain.tools import tool

from tools.turning_points import ensure_derived, migrate_flat_cache, rebuild_symbol

PRICE_COLUMNS = ["Date", "Open", "High", "Low", "Close", "Volume"]
ACTION_COLUMNS = ["Dividends", "Stock Splits"]
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9.\-^=]+$")
PERIOD_PATTERN = re.compile(r"^(\d+)(d|mo|y)$")


def _drop_open_session(prices: pd.DataFrame, now: pd.Timestamp | None = None) -> pd.DataFrame:
    """Drop today's bar while the New York session is still open."""
    if prices.empty:
        return prices
    if now is None:
        now = pd.Timestamp.now(tz="America/New_York")
    elif now.tzinfo is None:
        now = now.tz_localize("America/New_York")
    else:
        now = now.tz_convert("America/New_York")
    if now.weekday() >= 5 or now.hour >= 16:
        return prices
    today = now.strftime("%Y-%m-%d")
    return prices.loc[prices["Date"].astype(str) != today].reset_index(drop=True)


def _persist(symbol: str, prices: pd.DataFrame, now: pd.Timestamp | None = None) -> pd.DataFrame:
    visible = _drop_open_session(prices, now)
    if visible.empty:
        return visible
    _write_cache(migrate_flat_cache(symbol), visible)
    rebuild_symbol(symbol, visible)
    return visible


def _load_saved(symbol: str, now: pd.Timestamp | None = None) -> pd.DataFrame:
    path = migrate_flat_cache(symbol)
    cached = _read_cache(path)
    visible = _drop_open_session(cached, now)
    if len(visible) != len(cached):
        if visible.empty:
            return visible
        _write_cache(path, visible)
        rebuild_symbol(symbol, visible)
    else:
        ensure_derived(symbol, visible)
    return visible


def _fetch(symbol: str, *, period: str | None = None, start: str | None = None) -> pd.DataFrame:
    options: dict = {"interval": "1d", "auto_adjust": True}
    if start is not None:
        options["start"] = start
    else:
        options["period"] = period
    return yf.Ticker(symbol).history(**options)


def _prepare(frame: pd.DataFrame) -> pd.DataFrame:
    columns = PRICE_COLUMNS + ACTION_COLUMNS
    if frame.empty:
        return pd.DataFrame(columns=columns)

    working = frame.copy()
    if getattr(working.index, "tz", None) is not None:
        working.index = working.index.tz_localize(None)
    working = working.reset_index()
    date_column = "Date" if "Date" in working.columns else working.columns[0]
    working[date_column] = pd.to_datetime(working[date_column]).dt.strftime("%Y-%m-%d")
    working = working.rename(columns={date_column: "Date"})
    for column in ("Open", "High", "Low", "Close"):
        working[column] = working[column].round(2)
    working["Volume"] = working["Volume"].fillna(0).round().astype("int64")
    for column in ACTION_COLUMNS:
        if column not in working.columns:
            working[column] = 0.0
        else:
            working[column] = working[column].fillna(0.0)
    return working.loc[:, columns]


def _read_cache(path: Path) -> pd.DataFrame:
    cached = pd.read_csv(path)
    cached["Date"] = cached["Date"].astype(str)
    for column in ("Open", "High", "Low", "Close"):
        cached[column] = cached[column].round(2)
    cached["Volume"] = cached["Volume"].fillna(0).round().astype("int64")
    cached = cached.loc[:, PRICE_COLUMNS]
    return cached.sort_values("Date").drop_duplicates("Date", keep="last").reset_index(drop=True)


def _write_cache(path: Path, prices: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    prices.loc[:, PRICE_COLUMNS].to_csv(path, index=False)


def _has_corporate_action(rows: pd.DataFrame) -> bool:
    if rows.empty:
        return False
    dividends = rows["Dividends"].fillna(0) != 0
    splits = rows["Stock Splits"].fillna(0) != 0
    return bool(dividends.any() or splits.any())


def _bar_changed(saved: pd.Series, fresh: pd.Series) -> bool:
    for column in ("Open", "High", "Low", "Close"):
        if abs(float(saved[column]) - float(fresh[column])) > 0.009:
            return True
    return int(saved["Volume"]) != int(fresh["Volume"])


def _filter_period(prices: pd.DataFrame, period: str) -> pd.DataFrame:
    if prices.empty or period == "max":
        return prices.reset_index(drop=True)
    if period == "ytd":
        start = pd.Timestamp.today().normalize().replace(month=1, day=1)
        dates = pd.to_datetime(prices["Date"])
        return prices.loc[dates >= start].reset_index(drop=True)
    match = PERIOD_PATTERN.fullmatch(period)
    if match is None:
        return prices.reset_index(drop=True)
    count, unit = int(match.group(1)), match.group(2)
    if unit == "d":
        return prices.tail(count).reset_index(drop=True)
    dates = pd.to_datetime(prices["Date"])
    offset = pd.DateOffset(months=count) if unit == "mo" else pd.DateOffset(years=count)
    start = pd.Timestamp.today().normalize() - offset
    return prices.loc[dates >= start].reset_index(drop=True)


def _format_history(symbol: str, prices: pd.DataFrame, downloaded: int, replaced: bool) -> str:
    latest = prices.iloc[-1]
    from_file = len(prices) - downloaded
    if replaced:
        detail = (
            f"Downloaded {downloaded} rows after a split or dividend; replaced the saved file."
        )
    else:
        detail = f"Downloaded {downloaded} new rows; {from_file} rows from the saved file."
    header = (
        f"{symbol} daily prices from {prices.iloc[0]['Date']} to {latest['Date']} "
        f"({len(prices)} rows). Latest close: {latest['Close']}. {detail}"
    )
    return f"{header}\n{prices.to_csv(index=False)}"


def _download_period(symbol: str, period: str) -> pd.DataFrame:
    return _prepare(_fetch(symbol, period=period))


@tool(parse_docstring=True)
def get_price_history(symbol: str, period: str = "25y") -> str:
    """Download daily open, high, low, close, and volume for a stock.

    Saves the rows in data/<symbol>/prices.csv and, on a later call, downloads
    only the days since the last saved date. The last row is the previous
    session's close while the New York market is open. The period is used for
    the first download and for the rows returned.

    Args:
        symbol: Ticker symbol, such as AAPL.
        period: How far back to download on the first call. Examples: 1y, 5y, 20y, max.
    """
    ticker = symbol.strip().upper()
    if not ticker:
        return "No ticker symbol was provided."
    if SYMBOL_PATTERN.fullmatch(ticker) is None:
        return f"{ticker} is not a ticker symbol."

    path = migrate_flat_cache(ticker)
    try:
        if not path.exists():
            stored = _download_period(ticker, period)
            if stored.empty:
                return f"No price history for {ticker} over period {period}."
            prices = _persist(ticker, stored.loc[:, PRICE_COLUMNS])
            if prices.empty:
                return f"No completed session for {ticker} over period {period}."
            returned = _filter_period(prices, period)
            return _format_history(ticker, returned, len(returned), replaced=False)

        cached = _load_saved(ticker)
        if cached.empty:
            return f"No completed session for {ticker} over period {period}."
        last_date = cached["Date"].iloc[-1]
        update = _prepare(_fetch(ticker, start=last_date))
        new_rows = update.loc[update["Date"] > last_date] if not update.empty else update
        overlap = update.loc[update["Date"] == last_date] if not update.empty else update
        refresh_last_bar = not overlap.empty and _bar_changed(cached.iloc[-1], overlap.iloc[-1])
        needs_full_history = _has_corporate_action(new_rows) or (
            refresh_last_bar and _has_corporate_action(overlap)
        )
        if needs_full_history:
            stored = _download_period(ticker, period)
            if stored.empty:
                return f"No price history for {ticker} over period {period}."
            prices = _persist(ticker, stored.loc[:, PRICE_COLUMNS])
            if prices.empty:
                return f"No completed session for {ticker} over period {period}."
            returned = _filter_period(prices, period)
            return _format_history(ticker, returned, len(returned), replaced=True)

        if new_rows.empty and not refresh_last_bar:
            returned = _filter_period(cached, period)
            if returned.empty:
                return f"No price history for {ticker} over period {period}."
            return _format_history(ticker, returned, 0, replaced=False)

        fresh = update.loc[:, PRICE_COLUMNS]
        earlier = cached.loc[cached["Date"] < last_date, PRICE_COLUMNS]
        combined = pd.concat([earlier, fresh], ignore_index=True)
        combined = (
            combined.sort_values("Date").drop_duplicates("Date", keep="last").reset_index(drop=True)
        )
        prices = _persist(ticker, combined)
        if prices.empty:
            return f"No completed session for {ticker} over period {period}."
        returned = _filter_period(prices, period)
        if returned.empty:
            return f"No price history for {ticker} over period {period}."
        downloaded = int(returned["Date"].isin(set(new_rows["Date"])).sum())
        return _format_history(ticker, returned, downloaded, replaced=False)
    except Exception as exc:
        return f"Could not download prices for {ticker}: {exc}"
