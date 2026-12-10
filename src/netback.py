import numpy as np
import pandas as pd

from src import config as c, data, sql

COSTS = ["us_duty", "eu_duty", "cbam", "freight_sea", "freight_land", "handling", "war",
         "insurance", "funding", "curve"]

# the assumptions a sensitivity can change: copy this dict, change a value, pass it on
DEFAULTS = {"funding_spread": c.FUNDING_SPREAD, "insurance_rate": c.INSURANCE_RATE,
            "port_days": c.PORT_DAYS, "freight_scale": 1.0, "land_scale": 1.0,
            "tonnes_per_box": c.TONNES_PER_BOX, "handling": c.HANDLING_ROTTERDAM,
            "eu_duty": c.EU_DUTY, "us_tariff": None, "cbam_benchmark": c.CBAM_BENCHMARK,
            "emissions": None, "cbam_markup": None}


def netback(origin, destination, variant, df, p=DEFAULTS):
    """Cost stack and netback, USD/t FOB over LME cash, one row per trade date."""
    r = sql.query(f"SELECT * FROM routes WHERE origin = '{origin}' "
                  f"AND destination = '{destination}' AND variant = '{variant}'").iloc[0]
    transit = r["sea_days"] + r["land_days"]

    out = pd.DataFrame(index=df.index)
    out["premium"] = df["premium_settle"] * (c.LB_PER_T if destination == "midwest" else 1)
    out["freight_sea"] = r["freight_sea"] * p["freight_scale"]
    out["freight_land"] = r["land_usd"] * p["land_scale"]
    out["handling"] = p["handling"] if destination == "rotterdam" else 0.0
    out["war"] = (df["war_gulf"] + df["war_red_sea"]) * c.TEU_PER_BOX / p["tonnes_per_box"]
    out["insurance"] = df["cash"] * p["insurance_rate"]
    rate = df["rate"] / 100 + p["funding_spread"]
    out["funding"] = df["cash"] * rate * (transit + p["port_days"]) / 360
    out["curve"] = (df["cash"] - df["three_month"]) / df["days"] * (transit + p["port_days"])
    out["us_duty"] = 0.0
    out["eu_duty"] = 0.0
    out["cbam"] = 0.0
    shipping = out[["freight_sea", "freight_land", "handling", "war", "insurance", "funding",
                    "curve"]].sum(axis=1)

    if destination == "midwest":
        t = df["us_tariff"]
        if p["us_tariff"] is not None:
            t = p["us_tariff"]
        fob = (df["cash"] + out["premium"] - shipping) / (1 + t)
        out["us_duty"] = t * fob
    if destination == "rotterdam":
        year = df["arrival"].dt.year
        markup = year.map(c.CBAM_MARKUP)
        if p["cbam_markup"] is not None:
            markup = p["cbam_markup"]
        emissions = c.ORIGINS[origin]["cbam"]
        if p["emissions"] is not None:
            emissions = p["emissions"]
        certificates = (emissions * (1 + markup)
                        - p["cbam_benchmark"] * year.map(c.CBAM_FACTOR)).clip(lower=0)
        cbam = (certificates * df["cbam_price"] * df["eurusd"]).where(year >= 2026, 0.0)
        if c.ORIGINS[origin]["cbam"] == 0:
            # EEA: outside CBAM
            cbam = pd.Series(0.0, index=df.index)
        free = c.ORIGINS[origin]["eu_free"]
        duty = p["eu_duty"] * (df["cash"] + df["premium_du_settle"]) * (not free)
        paid = out["premium"] - duty - cbam - shipping
        unpaid = df["premium_du_settle"] - shipping
        out["duty_paid"] = paid > unpaid
        out["duty_paid_netback"] = paid
        out["duty_unpaid_netback"] = unpaid
        out["premium"] = out["premium"].where(out["duty_paid"], df["premium_du_settle"])
        out["eu_duty"] = duty.where(out["duty_paid"], 0.0)
        out["cbam"] = cbam.where(out["duty_paid"], 0.0)

    out["netback"] = out["premium"] - out[COSTS].sum(axis=1)
    return out


def route(origin, destination, p=DEFAULTS):
    """Netback by the route the rule picks: the detour when Bab el-Mandeb is under the threshold."""
    variants = sql.query(f"SELECT variant FROM routes WHERE origin = '{origin}' "
                         f"AND destination = '{destination}'")["variant"].tolist()
    first = "direct" if "detour" in variants else variants[0]  # Quebec: rail
    df = data.dataset(origin, destination, first)
    out = netback(origin, destination, first, df, p)
    out["variant"] = first
    if "detour" in variants:
        detour = netback(origin, destination, "detour", data.dataset(origin, destination, "detour"), p)
        # no PortWatch release within the tolerance: the last traffic known; direct before 2019
        traffic = df["bab_el_mandeb"].ffill()
        closed = traffic < c.CAPE_THRESHOLD
        out = out.where(~closed, detour.reindex(out.index))
        out["variant"] = np.where(closed, "detour", "direct")
    return out


def table(p=DEFAULTS):
    """Every origin and destination on every trade date, by the route the rule picks."""
    frames = []
    for origin in c.ORIGINS:
        for destination in c.DESTINATIONS:
            df = route(origin, destination, p).reset_index()
            df.insert(0, "destination", destination)
            df.insert(0, "origin", origin)
            frames.append(df)
    return pd.concat(frames, ignore_index=True)


def tipping(netbacks, date):
    """Midwest (c/lb) and Japan premiums at which each destination ties the origin's best other one."""
    rows = []
    for origin in c.ORIGINS:
        nb = netbacks[(netbacks["origin"] == origin) & (netbacks["trade_date"] == date)]
        variant = nb.set_index("destination")["variant"]
        nb = nb.set_index("destination")["netback"]
        # the variant the rule picked, detour included; Midwest netback moves 1/(1+t) per dollar
        mw = data.dataset(origin, "midwest", variant["midwest"]).loc[date]
        jp = data.dataset(origin, "japan", variant["japan"]).loc[date]
        gap_mw = nb.drop("midwest").max() - nb["midwest"]
        gap_jp = nb.drop("japan").max() - nb["japan"]
        rows.append({"origin": origin, "best": nb.idxmax(),
                     "midwest_quoted": 100 * mw["premium_settle"],
                     "midwest_tipping": 100 * mw["premium_settle"]
                     + 100 * gap_mw * (1 + mw["us_tariff"]) / c.LB_PER_T,
                     "japan_quoted": jp["premium_settle"],
                     "japan_tipping": jp["premium_settle"] + gap_jp})
    return pd.DataFrame(rows).set_index("origin")


def midwest_split(df):
    """Midwest premium cut into the section 232 duty, t/(1+t) of LME + MWP, and what is left."""
    # overstates the duty by t/(1+t) of the freight to the Midwest, still in the value
    out = pd.DataFrame(index=df.index)
    out["premium"] = df["premium_settle"] * c.LB_PER_T
    out["duty"] = df["us_tariff"] / (1 + df["us_tariff"]) * (df["cash"] + out["premium"])
    out["excluding_duty"] = out["premium"] - out["duty"]
    return out


if __name__ == "__main__":
    netbacks = table()
    sql.write("netbacks", netbacks)
    last = netbacks["trade_date"].max()
    print(netbacks[netbacks["trade_date"] == last]
          .pivot(index="origin", columns="destination", values="netback").round(1))
