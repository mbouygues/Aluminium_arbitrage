import pandas as pd

from src import config as c


def day_cost(df):
    """What one more day before delivery costs a tonne, by component, on each trade date."""
    out = pd.DataFrame(index=df.index)
    out["demurrage"] = c.DEMURRAGE_USD / c.CARGO_T
    out["funding"] = df["cash"] * (df["rate"] / 100 + c.FUNDING_SPREAD) / 360
    # in backwardation the metal sells later at a lower LME price
    out["curve"] = (df["cash"] - df["three_month"]) / df["days"]
    out["total"] = out[["demurrage", "funding", "curve"]].sum(axis=1)
    return out


def laytime(waiting_days, terms="SHINC"):
    """Laytime allowed and used, days, and demurrage owed (+) or despatch earned (-), USD."""
    working = c.CARGO_T / c.LOAD_RATE + c.CARGO_T / c.DISCHARGE_RATE
    # SHEX leaves Sundays out: one day in seven
    counted = 1.0
    if terms == "SHEX":
        counted = 6 / 7
    used = (max(waiting_days - c.TURN_HOURS / 24, 0) + working) * counted
    allowed = working
    if used > allowed:
        owed = (used - allowed) * c.DEMURRAGE_USD
    else:
        owed = (used - allowed) * c.DESPATCH_USD
    return pd.Series({"allowed_days": allowed, "used_days": used, "demurrage_usd": owed,
                      "per_tonne": owed / c.CARGO_T})
