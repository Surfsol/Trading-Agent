import pandas as pd
from langchain.tools import tool

from tools.prices import get_price_history
from tools.turning_points import _qualified, prices_path

MARKET_SYMBOL = "^GSPC"
SMA_WEEKS = 50


def _now_ny(now: pd.Timestamp | None) -> pd.Timestamp:
    if now is None:
        now = pd.Timestamp.now(tz="America/New_York")
    elif now.tzinfo is None:
        now = now.tz_localize("America/New_York")
    else:
        now = now.tz_convert("America/New_York")
    return now


def _week_friday(day: pd.Timestamp) -> pd.Timestamp:
    day = pd.Timestamp(day).normalize()
    if day.tzinfo is not None:
        day = day.tz_localize(None)
    return day + pd.Timedelta(days=(4 - int(day.weekday())) % 7)


def _week_complete(friday: pd.Timestamp, now: pd.Timestamp) -> bool:
    today = pd.Timestamp(year=now.year, month=now.month, day=now.day)
    friday = pd.Timestamp(friday).normalize()
    if friday < today:
        return True
    if friday > today:
        return False
    return int(now.hour) >= 16


def _date_text(value) -> str:
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def _scan(highs: list[float], lows: list[float], dates: pd.Series, start: int, count: int):
    high_index = start
    low_index = None
    stopped_early = False
    for index in range(start + 1, count):
        if highs[index] > highs[high_index]:
            if _qualified(dates, high_index, low_index):
                stopped_early = True
                break
            high_index = index
            low_index = None
            continue
        if low_index is None or lows[index] < lows[low_index]:
            low_index = index
    return high_index, low_index, stopped_early


def _points_until(
    highs: list[float],
    lows: list[float],
    dates: pd.Series,
    date_strings: list[str],
    end: int,
    lock: dict,
) -> list[tuple[str, float, str]]:
    """Turning points visible through index `end`, advancing a stable prefix."""
    points = list(lock["points"])
    cursor = lock["cursor"]
    count = end + 1
    can_lock = True
    while cursor < count - 1:
        high_index, low_index, stopped_early = _scan(highs, lows, dates, cursor, count)
        if not _qualified(dates, high_index, low_index):
            last_date = points[-1][0] if points else ""
            if date_strings[high_index] > last_date:
                points.append((date_strings[high_index], round(float(highs[high_index]), 2), "high"))
            break
        high_point = (date_strings[high_index], round(float(highs[high_index]), 2), "high")
        low_point = (date_strings[low_index], round(float(lows[low_index]), 2), "low")
        points.append(high_point)
        points.append(low_point)
        if low_index <= cursor:
            break
        if stopped_early and can_lock:
            lock["points"].extend((high_point, low_point))
            lock["cursor"] = low_index
        else:
            can_lock = False
        if not stopped_early and low_index >= count - 1:
            break
        cursor = low_index
    return points


def _completed_bars(prices: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["Date", "High", "Low", "Close", "Week"])
    if prices.empty or "Close" not in prices.columns:
        return empty
    frame = prices.copy()
    frame["Date"] = pd.to_datetime(frame["Date"]).dt.normalize()
    for column in ("High", "Low", "Close"):
        frame[column] = frame[column].astype(float)
    frame = frame.sort_values("Date").drop_duplicates("Date", keep="last").reset_index(drop=True)
    frame["Week"] = frame["Date"].map(_week_friday)
    completed: list[pd.Timestamp] = []
    for week in dict.fromkeys(frame["Week"].tolist()):
        if not _week_complete(week, now):
            break
        completed.append(pd.Timestamp(week))
    if not completed:
        return empty
    kept = frame.loc[frame["Week"].isin(completed)].reset_index(drop=True)
    kept["Week"] = kept["Date"].map(_week_friday)
    return kept


def _weekly(bars: pd.DataFrame) -> pd.DataFrame:
    numbered = bars.reset_index(names="EndIndex")
    close = numbered.groupby("Week", sort=True)["Close"].last()
    end_index = numbered.groupby("Week", sort=True)["EndIndex"].max()
    weekly = pd.DataFrame({"Close": close, "EndIndex": end_index})
    weekly.index = pd.to_datetime(weekly.index).map(lambda value: pd.Timestamp(value).normalize())
    weekly.index.name = "Week"
    weekly["SMA50"] = weekly["Close"].rolling(SMA_WEEKS).mean()
    return weekly.reset_index()


def _higher_highs_and_lows(points: list[tuple[str, float, str]]) -> bool:
    highs = [point for point in points if point[2] == "high"]
    lows = [point for point in points if point[2] == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return False
    return highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1]


def _broke_below(
    points: list[tuple[str, float, str]],
    kind: str,
    clue_week: pd.Timestamp,
    sma_by_week: dict[pd.Timestamp, float],
) -> bool:
    rows = [point for point in points if point[2] == kind]
    for index in range(1, len(rows)):
        prior = rows[index - 1]
        swing = rows[index]
        if pd.Timestamp(swing[0]) <= clue_week:
            continue
        if swing[1] >= prior[1]:
            continue
        sma = sma_by_week.get(_week_friday(pd.Timestamp(swing[0])))
        if sma is None or pd.isna(sma):
            continue
        if swing[1] < float(sma):
            return True
    return False


def _pair(points: list[tuple[str, float, str]], kind: str) -> list[tuple[str, float]]:
    rows = [(point[0], point[1]) for point in points if point[2] == kind]
    return rows[-2:]


def classify_regime(prices: pd.DataFrame, now: pd.Timestamp | None = None) -> dict:
    """Walk completed weeks and return the S&P 500 bull classification."""
    clock = _now_ny(now)
    bars = _completed_bars(prices, clock)
    result = {
        "status": "not_bull",
        "search_open": False,
        "since": None,
        "clue_week": None,
        "reference_week": None,
        "reference_close": None,
        "week": None,
        "close": None,
        "sma": None,
        "highs": [],
        "lows": [],
        "weeks": 0,
        "missing": "prices",
    }
    if bars.empty:
        return result

    weekly = _weekly(bars)
    result["weeks"] = len(weekly)
    last = weekly.iloc[-1]
    result["week"] = _date_text(last["Week"])
    result["close"] = float(last["Close"])
    if weekly["SMA50"].notna().sum() == 0:
        result["missing"] = "sma"
        return result

    dates = bars["Date"]
    date_strings = dates.dt.strftime("%Y-%m-%d").tolist()
    highs = bars["High"].astype(float).tolist()
    lows = bars["Low"].astype(float).tolist()
    lock = {"points": [], "cursor": 0}
    snapshots: dict[int, list[tuple[str, float, str]]] = {}
    for end_index in weekly["EndIndex"].astype(int):
        snapshots[end_index] = _points_until(highs, lows, dates, date_strings, end_index, lock)

    sma_by_week = {
        pd.Timestamp(row["Week"]).normalize(): float(row["SMA50"])
        for _, row in weekly.iterrows()
        if pd.notna(row["SMA50"])
    }
    mode = "out"
    since = None
    clue_week = None
    reference_week = None
    reference_close = None
    final_points: list[tuple[str, float, str]] = []

    for _, row in weekly.iterrows():
        if pd.isna(row["SMA50"]):
            continue
        close = float(row["Close"])
        sma = float(row["SMA50"])
        week = pd.Timestamp(row["Week"]).normalize()
        points = snapshots[int(row["EndIndex"])]
        final_points = points

        if mode == "out":
            if close > sma and _higher_highs_and_lows(points):
                mode = "bull"
                since = week
            continue

        if mode == "bull":
            if close < sma:
                mode = "clue"
                clue_week = week
                reference_week = None
                reference_close = None
            continue

        if reference_close is not None and close > reference_close:
            mode = "bull"
            clue_week = None
            reference_week = None
            reference_close = None
            continue

        if _broke_below(points, "high", clue_week, sma_by_week) and _broke_below(
            points, "low", clue_week, sma_by_week
        ):
            mode = "out"
            since = week
            clue_week = None
            reference_week = None
            reference_close = None
            continue

        if reference_close is None and close > sma:
            reference_week = week
            reference_close = close

    result["highs"] = _pair(final_points, "high")
    result["lows"] = _pair(final_points, "low")
    result["sma"] = float(last["SMA50"]) if pd.notna(last["SMA50"]) else None
    if mode == "out" and (len(result["highs"]) < 2 or len(result["lows"]) < 2):
        result["missing"] = "swings"
    else:
        result["missing"] = None
    result["status"] = "bull" if mode in {"bull", "clue"} else "not_bull"
    result["search_open"] = mode == "clue"
    result["since"] = _date_text(since) if since is not None else None
    result["clue_week"] = _date_text(clue_week) if clue_week is not None else None
    result["reference_week"] = _date_text(reference_week) if reference_week is not None else None
    result["reference_close"] = reference_close
    return result


def _relation(close: float, sma: float) -> str:
    if close > sma:
        return "above"
    if close < sma:
        return "below"
    return "at"


def _structure_text(highs: list[tuple[str, float]], lows: list[tuple[str, float]]) -> str:
    if len(highs) < 2 or len(lows) < 2:
        return "Market structure needs two highs and two lows."
    prior_high, latest_high = highs
    prior_low, latest_low = lows
    if latest_high[1] > prior_high[1]:
        high_name, high_sign = "Higher highs", ">"
    elif latest_high[1] < prior_high[1]:
        high_name, high_sign = "Lower highs", "<"
    else:
        high_name, high_sign = "Equal highs", "="
    if latest_low[1] > prior_low[1]:
        low_name, low_sign = "higher lows", ">"
    elif latest_low[1] < prior_low[1]:
        low_name, low_sign = "lower lows", "<"
    else:
        low_name, low_sign = "equal lows", "="
    return (
        f"{high_name} and {low_name}: "
        f"high {latest_high[0]} {latest_high[1]:.2f} {high_sign} high {prior_high[0]} {prior_high[1]:.2f}; "
        f"low {latest_low[0]} {latest_low[1]:.2f} {low_sign} low {prior_low[0]} {prior_low[1]:.2f}."
    )


def format_regime(result: dict) -> str:
    """Turn a classification into the short text returned by the tool."""
    if result["missing"] == "prices" or result["weeks"] == 0:
        return "S&P 500 (^GSPC) is not a bull market. No completed weeks are available."
    if result["missing"] == "sma":
        return (
            "S&P 500 (^GSPC) is not a bull market. "
            f"The 50-week SMA is not available yet ({result['weeks']} completed weeks)."
        )

    lines = []
    if result["status"] == "bull":
        lines.append(f"S&P 500 (^GSPC) is a BULL MARKET since {result['since']}.")
        if result["search_open"]:
            lines.append(
                f"Weekly close moved below the 50-week SMA on {result['clue_week']}. "
                "Still a bull until a later lower high and lower low both print below that average."
            )
            if result["reference_close"] is not None:
                reference = result["reference_close"]
                lines.append(
                    f"First week back above the 50-week SMA was {result['reference_week']} "
                    f"at {reference:.2f}. A later weekly close above {reference:.2f} cancels the search."
                )
    elif result["since"]:
        lines.append(f"S&P 500 (^GSPC) is not a bull market since {result['since']}.")
    else:
        lines.append("S&P 500 (^GSPC) is not a bull market.")
    if result["missing"] == "swings":
        lines.append("Market structure needs two highs and two lows.")

    lines.append(
        f"Latest completed week {result['week']} close {result['close']:.2f} "
        f"is {_relation(result['close'], result['sma'])} the 50-week SMA {result['sma']:.2f}."
    )
    if result["missing"] != "swings":
        lines.append(_structure_text(result["highs"], result["lows"]))
    return "\n".join(lines)


@tool(parse_docstring=True)
def get_market_regime() -> str:
    """Classify the S&P 500 as a bull market or not.

    Uses completed weekly closes and the 50-week simple moving average, plus
    three-month turning points. A weekly close below the average opens a search
    and the market stays a bull. The search cancels when a later week closes
    above the first week back above the average. The bull ends when a lower high
    and a lower low both print below the average before that cancel.
    """
    message = get_price_history.func(MARKET_SYMBOL, "25y")
    if not str(message).startswith(f"{MARKET_SYMBOL} daily prices"):
        return message
    path = prices_path(MARKET_SYMBOL)
    if not path.exists():
        return message
    return format_regime(classify_regime(pd.read_csv(path)))
