from pathlib import Path

import pandas as pd
from langchain.tools import tool

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TURN_COLUMNS = ["Date", "Price", "Kind"]
FIB_COLUMNS = [
    "LatestDate",
    "LatestPrice",
    "LatestKind",
    "CompareDate",
    "ComparePrice",
    "CompareKind",
    "Retracement382Price",
    "Retracement50Price",
    "Retracement618Price",
]
RETRACEMENTS = (0.382, 0.5, 0.618)
THREE_MONTHS = pd.DateOffset(months=3)


def prices_path(symbol: str) -> Path:
    return DATA_DIR / symbol / "prices.csv"


def turning_points_path(symbol: str) -> Path:
    return DATA_DIR / symbol / "turning-points.csv"


def current_fib_path(symbol: str) -> Path:
    return DATA_DIR / symbol / "current-fib.csv"


def migrate_flat_cache(symbol: str) -> Path:
    destination = prices_path(symbol)
    flat = DATA_DIR / f"{symbol}.csv"
    if flat.exists() and not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        flat.replace(destination)
    return destination


def find_turning_points(prices: pd.DataFrame) -> pd.DataFrame:
    """Return three-month swing highs and lows, plus a trailing rally high."""
    empty = pd.DataFrame(columns=TURN_COLUMNS)
    if prices.empty or "High" not in prices.columns or "Low" not in prices.columns:
        return empty

    frame = prices.sort_values("Date").reset_index(drop=True)
    dates = pd.to_datetime(frame["Date"])
    highs = frame["High"].astype(float).tolist()
    lows = frame["Low"].astype(float).tolist()
    date_strings = frame["Date"].astype(str).tolist()
    count = len(frame)
    points: list[tuple[str, float, str]] = []
    cursor = 0

    while cursor < count - 1:
        high_index = cursor
        low_index = None
        for index in range(cursor + 1, count):
            if highs[index] > highs[high_index]:
                if _qualified(dates, high_index, low_index):
                    break
                high_index = index
                low_index = None
                continue
            if low_index is None or lows[index] < lows[low_index]:
                low_index = index
        if not _qualified(dates, high_index, low_index):
            last_date = points[-1][0] if points else ""
            if date_strings[high_index] > last_date:
                points.append((date_strings[high_index], round(highs[high_index], 2), "high"))
            break
        points.append((date_strings[high_index], round(highs[high_index], 2), "high"))
        points.append((date_strings[low_index], round(lows[low_index], 2), "low"))
        if low_index <= cursor:
            break
        cursor = low_index

    return pd.DataFrame(points, columns=TURN_COLUMNS)


def build_current_fib(points: pd.DataFrame) -> pd.DataFrame:
    """Compare the latest turn with each earlier turn of the opposite kind."""
    empty = pd.DataFrame(columns=FIB_COLUMNS)
    if points.empty:
        return empty

    ordered = points.sort_values("Date").reset_index(drop=True)
    latest = ordered.iloc[-1]
    opposite = "low" if latest["Kind"] == "high" else "high"
    earlier = ordered[(ordered["Kind"] == opposite) & (ordered["Date"] < latest["Date"])]
    rows = []
    for _, other in earlier.iterrows():
        levels = _retracement_prices(float(latest["Price"]), float(other["Price"]), latest["Kind"])
        rows.append(
            {
                "LatestDate": latest["Date"],
                "LatestPrice": latest["Price"],
                "LatestKind": latest["Kind"],
                "CompareDate": other["Date"],
                "ComparePrice": other["Price"],
                "CompareKind": other["Kind"],
                "Retracement382Price": levels[0],
                "Retracement50Price": levels[1],
                "Retracement618Price": levels[2],
            }
        )
    if not rows:
        return empty
    return pd.DataFrame(rows, columns=FIB_COLUMNS)


def rebuild_symbol(symbol: str, prices: pd.DataFrame) -> None:
    folder = DATA_DIR / symbol
    folder.mkdir(parents=True, exist_ok=True)
    points = find_turning_points(prices)
    fib = build_current_fib(points)
    points.to_csv(turning_points_path(symbol), index=False)
    fib.to_csv(current_fib_path(symbol), index=False)


def ensure_derived(symbol: str, prices: pd.DataFrame) -> None:
    if not turning_points_path(symbol).exists() or not current_fib_path(symbol).exists():
        rebuild_symbol(symbol, prices)


def _qualified(dates: pd.Series, high_index: int, low_index: int | None) -> bool:
    if low_index is None or low_index <= high_index:
        return False
    return dates.iloc[low_index] >= dates.iloc[high_index] + THREE_MONTHS


def _retracement_prices(latest: float, other: float, kind: str) -> list[float]:
    span = abs(latest - other)
    if kind == "high":
        return [round(latest - percentage * span, 2) for percentage in RETRACEMENTS]
    return [round(latest + percentage * span, 2) for percentage in RETRACEMENTS]


@tool(parse_docstring=True)
def get_current_fib(symbol: str) -> str:
    """Return Fibonacci levels for the latest turning point of a stock.

    Each row compares that turn with one earlier turn of the opposite kind.
    Levels are 38.2 percent, 50 percent, and 61.8 percent of the distance
    between those two prices.

    Args:
        symbol: Ticker symbol, such as AAPL.
    """
    ticker = symbol.strip().upper()
    if not ticker:
        return "No ticker symbol was provided."

    price_file = migrate_flat_cache(ticker)
    if price_file.exists():
        prices = pd.read_csv(price_file)
        ensure_derived(ticker, prices)
    fib_file = current_fib_path(ticker)
    if not fib_file.exists():
        return f"No saved prices for {ticker}. Download them with get_price_history first."

    fib = pd.read_csv(fib_file)
    if fib.empty:
        return f"No Fibonacci comparison for {ticker}. A latest turn needs an earlier opposite turn."
    latest = fib.iloc[0]
    header = (
        f"{ticker} current Fibonacci from the {latest['LatestKind']} on {latest['LatestDate']} "
        f"at {latest['LatestPrice']} ({len(fib)} comparisons)."
    )
    return f"{header}\n{fib.to_csv(index=False)}"
