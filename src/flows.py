import pandas as pd

from src import config as c, sql


def releases():
    """The months each destination has published, with the day each first came out."""
    # Comext gives no release date per month: the 46-day convention
    df = sql.query("SELECT reporter AS destination, period, MIN(first_released) AS released "
                   "FROM flows WHERE reporter <> 'canada_exports' GROUP BY 1, 2")
    convention = df["period"] + pd.offsets.MonthEnd(0) + pd.Timedelta(days=c.COMEXT_LAG_DAYS)
    df["published"] = df.pop("released").fillna(convention)
    return df


def shipments():
    """Tonnes each destination declares from each origin, by month, with release and vintages."""
    df = sql.query("SELECT * FROM flows WHERE reporter <> 'canada_exports'")
    codes = {}
    for origin in c.ORIGINS:
        for iso in c.ORIGINS[origin]["partners"]:
            codes[iso] = origin  # Comext, ISO alpha-2
            codes[str(c.ORIGINS[origin]["partners"][iso])] = origin  # Comtrade, M49
    df["origin"] = df["partner"].map(codes)
    df = df.dropna(subset="origin").rename(columns={"reporter": "destination"})
    grouped = df.groupby(["origin", "destination", "period"])
    df = pd.DataFrame({"tonnes": grouped["tonnes"].sum(), "vintages": grouped["vintages"].max()}).reset_index()
    return df.merge(releases(), on=["destination", "period"])


def shares():
    """Each destination's share of an origin's tonnes to the three, %, months all three published."""
    # a destination that declares nothing from the origin took none
    r = releases()
    complete = r.groupby("period")["destination"].nunique() == len(c.DESTINATIONS)
    published = r.groupby("period")["published"].max()[complete]
    rows = pd.MultiIndex.from_product([list(c.ORIGINS), published.index],
                                      names=["origin", "period"])
    tonnes = shipments().pivot_table(index=["origin", "period"], columns="destination",
                                     values="tonnes", aggfunc="sum")
    tonnes = tonnes.reindex(index=rows, columns=list(c.DESTINATIONS)).fillna(0)
    out = 100 * tonnes.div(tonnes.sum(axis=1), axis=0)
    out["tonnes"] = tonnes.sum(axis=1)
    out["published"] = published.reindex(out.index.get_level_values("period")).to_numpy()
    out.columns.name = None
    return out.dropna()


def signal(netbacks=None):
    """Monthly mean netback by origin and destination, the winner and its lead over the second."""
    df = sql.query("SELECT * FROM netbacks") if netbacks is None else netbacks
    df["period"] = df["trade_date"].dt.to_period("M").dt.to_timestamp()
    out = df.pivot_table(index=["origin", "period"], columns="destination", values="netback")
    out = out[list(c.DESTINATIONS)]
    lead = []
    for _, row in out.iterrows():
        ranked = row.sort_values(ascending=False)
        lead.append(ranked.iloc[0] - ranked.iloc[1])
    out["winner"] = out[list(c.DESTINATIONS)].idxmax(axis=1)
    out["lead"] = lead
    out.columns.name = None
    return out


def agreement(lags=[1, 2, 3], netbacks=None):
    """For each month: the netback's winner and, k months later, the destination whose share rose most."""
    s = shares()
    sig = signal(netbacks)
    rows = []
    for origin in c.ORIGINS:
        share = s.loc[origin]
        winner = sig.loc[origin].reindex(share.index)
        out = winner[["winner", "lead"]].copy()
        for k in lags:
            change = share[list(c.DESTINATIONS)].shift(-k) - share[list(c.DESTINATIONS)]
            out[f"rose_{k}"] = change.dropna().idxmax(axis=1)
            out[f"agree_{k}"] = (out[f"rose_{k}"] == out["winner"]).where(out[f"rose_{k}"].notna())
            out[f"available_{k}"] = share["published"].shift(-k)
        out.insert(0, "origin", origin)
        rows.append(out.reset_index())
    return pd.concat(rows, ignore_index=True).dropna(subset="winner")
