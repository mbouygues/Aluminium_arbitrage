# python src/dashboard.py: download, rebuild the database, recompute the netbacks, write docs/index.html

import html
import io
import subprocess
import sys
import traceback
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import config as c, data, flows, netback, sql  # noqa: E402

plt.switch_backend("agg")

ORIGINS = list(c.ORIGINS)
DESTINATIONS = list(c.DESTINATIONS)
NAMES = {"quebec": "Quebec", "iceland": "Iceland", "gulf": "Gulf", "india": "India",
         "malaysia": "Malaysia", "midwest": "Midwest", "rotterdam": "Rotterdam", "japan": "Japan"}
COLORS = {"midwest": "#1f5fa8", "rotterdam": "#c26a00", "japan": "#2e7d32"}
COSTS = ["us_duty", "eu_duty", "cbam", "freight_sea", "freight_land", "handling", "war",
         "insurance", "funding", "curve"]

FREIGHT_SHOCK = 0.3   # as in notebook 02's sensitivities
NEAR_TIPPING = 2.0    # US c/lb
FLAT_SETTLES = 5      # a premium unchanged this many settles in a row is a mark
STALE_DAYS = {"market": 4, "eurusd": 10, "trade": 120}  # days since the observation
MINUS = "−"


def num(x, digits=0, sign=False):
    """1,234 or −56, with a plus when asked; n/a for a missing value."""
    if x is None or pd.isna(x):
        return "n/a"
    text = f"{abs(x):,.{digits}f}"
    if round(x, digits) < 0:
        return MINUS + text
    if sign and round(x, digits) > 0:
        return "+" + text
    return text


def day(d):
    """23 Nov 2026."""
    if d is None or pd.isna(d):
        return "n/a"
    d = pd.Timestamp(d)
    return f"{d.day} {d:%b %Y}"


def committed(path):
    """When a hand file last changed: its last commit, or its modification time if uncommitted."""
    try:
        dirty = subprocess.run(["git", "status", "--porcelain", "--", str(path)], cwd=c.ROOT,
                               capture_output=True, text=True, check=True).stdout.strip()
        last = subprocess.run(["git", "log", "-1", "--format=%cI", "--", str(path)], cwd=c.ROOT,
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    if dirty or not last:
        return pd.Timestamp(path.stat().st_mtime, unit="s").floor("s")
    return pd.Timestamp(last).tz_convert("UTC").tz_localize(None)


def trade_dates(nb):
    """The trade dates on which all fifteen netbacks exist."""
    count = nb.groupby("trade_date")["netback"].count()
    return count[count == len(ORIGINS) * len(DESTINATIONS)].index.sort_values()


def grid(nb, date):
    """Origins by destinations, netback in USD/t, on one trade date."""
    day_rows = nb[nb["trade_date"] == date]
    return day_rows.pivot(index="origin", columns="destination",
                          values="netback").loc[ORIGINS, DESTINATIONS]


def lead(row, best):
    """Netback at the best destination minus the best of the other two."""
    return row[best] - row.drop(best).max()


def decision(nb, date, before):
    """One row per origin: where the next tonne goes, by how much, since when, what would change it."""
    now = grid(nb, date)
    then = grid(nb, before)
    dates = trade_dates(nb)
    complete = nb[nb["trade_date"].isin(dates)]
    cheap_freight = dict(netback.DEFAULTS)
    cheap_freight["freight_scale"] = 1 - FREIGHT_SHOCK
    dear_freight = dict(netback.DEFAULTS)
    dear_freight["freight_scale"] = 1 + FREIGHT_SHOCK
    cheap = grid(netback.table(cheap_freight), date)
    dear = grid(netback.table(dear_freight), date)
    ladder = netback.tipping(nb, date)
    day_rows = nb[nb["trade_date"] == date]

    rows = []
    for o in ORIGINS:
        ranked = now.loc[o].sort_values(ascending=False)
        best = ranked.index[0]
        history = complete[complete["origin"] == o].pivot(index="trade_date", columns="destination",
                                                          values="netback")
        best_by_date = history.idxmax(axis=1)
        chosen = day_rows[(day_rows["origin"] == o) & (day_rows["destination"] == best)]
        other = best_by_date.index[best_by_date != best]
        if len(other) == 0:
            since = dates[0]
        else:
            since = dates[dates > other.max()][0]
        rows.append({"origin": o, "best": best, "netback": ranked.iloc[0],
                     "second": ranked.index[1], "lead": ranked.iloc[0] - ranked.iloc[1],
                     "lead_before": lead(then.loc[o], best), "best_before": then.loc[o].idxmax(),
                     "best_since": since, "variant": chosen["variant"].iloc[0],
                     "lead_cheap_freight": lead(cheap.loc[o], best),
                     "lead_dear_freight": lead(dear.loc[o], best),
                     "midwest_quoted": ladder.loc[o, "midwest_quoted"],
                     "midwest_tipping": ladder.loc[o, "midwest_tipping"]})
    return pd.DataFrame(rows).set_index("origin")


def premiums(nb, date, before):
    """Every premium contract a route sells on today: settle, change, same settles in a row."""
    day_rows = nb[nb["trade_date"] == date]
    used = []
    for _, r in day_rows.iterrows():
        o = r["origin"]
        d = r["destination"]
        p = data.dataset(o, d, r["variant"]).loc[date]
        legs = {"premium": c.PREMIUMS[d]}
        if d == "rotterdam":
            legs["premium_du"] = c.DUTY_UNPAID
        for leg in legs:
            used.append({"product": legs[leg], "contract": p[f"{leg}_contract"],
                         "route": f"{NAMES[o]} {NAMES[d]}"})
    used = pd.DataFrame(used)
    contracts = used[["product", "contract"]].drop_duplicates().sort_values(["product", "contract"])

    names = "'" + "', '".join(contracts["contract"]) + "'"
    settles = sql.query(f"SELECT contract, delivery_month, trade_date, settle FROM futures "
                        f"WHERE contract IN ({names}) AND trade_date <= TIMESTAMP "
                        f"'{date:%Y-%m-%d}' ORDER BY trade_date")
    rows = []
    for _, k in contracts.iterrows():
        product = k["product"]
        contract = k["contract"]
        routes = ", ".join(used[used["contract"] == contract]["route"])
        s = settles[settles["contract"] == contract]
        values = s["settle"].to_numpy()
        flat = 1
        while flat < len(values) and values[-flat - 1] == values[-1]:
            flat += 1
        earlier = s[s["trade_date"] <= before]
        scale = 1
        if product == "AUP":
            scale = 100  # US c/lb
        rows.append({"product": product, "contract": contract,
                     "month": s["delivery_month"].iloc[-1], "settle": values[-1] * scale,
                     "change": (values[-1] - earlier["settle"].iloc[-1]) * scale,
                     "settled": s["trade_date"].iloc[-1], "flat_settles": flat,
                     "flat_since": s["trade_date"].iloc[-flat], "routes": routes})
    return pd.DataFrame(rows)


def market(date, before):
    """The day's LME, funding, euro and Red Sea traffic as the model read them."""
    p = data.dataset("gulf", "rotterdam", "detour")
    now = p.loc[date]
    then = p.loc[before]
    lme = p.loc[:date, "cash"] - p.loc[:date, "three_month"]
    spread = now["cash"] - now["three_month"]
    if spread >= lme.max():
        rank = f"widest since {day(lme.index[0])}"
    else:
        rank = f"{int(100 * (lme < spread).mean())}th percentile since {day(lme.index[0])}"
    rows = [{"series": "LME cash", "unit": "USD/t", "value": now["cash"],
             "change": now["cash"] - then["cash"], "digits": 1, "note": day(date)},
            {"series": "LME 3-month", "unit": "USD/t", "value": now["three_month"],
             "change": now["three_month"] - then["three_month"], "digits": 1, "note": day(date)},
            {"series": "Cash − 3M", "unit": "USD/t", "value": spread,
             "change": spread - (then["cash"] - then["three_month"]), "digits": 1, "note": rank},
            {"series": "EFFR", "unit": "%", "value": now["rate"], "change": now["rate"] - then["rate"],
             "digits": 2, "note": f"rate of {day(now['rate_date'])}"},
            {"series": "EUR/USD", "unit": "", "value": now["eurusd"],
             "change": now["eurusd"] - then["eurusd"], "digits": 4,
             "note": f"weekly, rate of {day(now['eurusd_date'])}"},
            {"series": "Bab el-Mandeb, container transits", "unit": "x 2019",
             "value": now["bab_el_mandeb"], "change": now["bab_el_mandeb"] - then["bab_el_mandeb"],
             "digits": 2, "note": f"detour below {c.CAPE_THRESHOLD:.2f}"}]
    return pd.DataFrame(rows)


def is_old(d, today, limit):
    return (today - pd.Timestamp(d)).days > limit


def freshness(date, today, failed=[]):
    """Each input with its latest observation, its age today, and whether it is stale."""
    obs = sql.query("SELECT series, MAX(obs_date) AS d FROM prices GROUP BY 1").set_index(
        "series")["d"]
    settled = sql.query("SELECT MAX(trade_date) AS d FROM futures")["d"].iloc[0]
    stamps = sql.query("SELECT file, MAX(ingested_at) AS t FROM raw_prices GROUP BY file")
    stamps = stamps.set_index("file")["t"]
    premium_stamp = stamps[stamps.index.str.startswith("premiums/")].max()

    share = data.traffic().dropna(subset=["share"])
    released = share["published_utc"].max()
    week = share[share["published_utc"] == released]["date"].max()
    cbam = sql.query("SELECT quarter, published FROM cbam_price ORDER BY published").iloc[-1]
    newest_month = flows.releases()["period"].max()
    tariff = sql.query("SELECT MAX(signed) AS d FROM tariffs")["d"].iloc[0]
    war = sql.query("SELECT MAX(effective) AS d FROM war_surcharges")["d"].iloc[0]

    flows_stamp = sql.query("SELECT MAX(ingested_at) AS d FROM raw_flows")["d"].iloc[0]
    rows = [
        {"input": "LME official prices", "source": "Westmetall", "latest": day(obs["cash"]),
         "stale": is_old(obs["cash"], today, STALE_DAYS["market"]),
         "ingested": stamps.get("lme/aluminium.csv"), "download": ["lme"]},
        {"input": "Premium futures AUP, EDP, AEP, MJP", "source": "CME settles via TradingView",
         "latest": day(settled), "stale": is_old(settled, today, STALE_DAYS["market"]),
         "ingested": premium_stamp, "download": ["premiums"]},
        {"input": "EFFR", "source": "FRED", "latest": day(obs["rate"]),
         "stale": is_old(obs["rate"], today, STALE_DAYS["market"]),
         "ingested": stamps.get("fred/effr.csv"), "download": ["fred"]},
        {"input": "EUR/USD", "source": "FRED, Fed H.10, weekly", "latest": day(obs["eurusd"]),
         "stale": is_old(obs["eurusd"], today, STALE_DAYS["eurusd"]),
         "ingested": stamps.get("fred/eurusd.csv"), "download": ["fred"]},
        {"input": "Imports of HS 7601", "source": "UN Comtrade, Eurostat Comext",
         "latest": f"{newest_month:%b %Y}", "stale": is_old(newest_month, today, STALE_DAYS["trade"]),
         "ingested": flows_stamp, "download": ["comtrade", "comext"]},
        {"input": "Chokepoint transits", "source": "IMF PortWatch, by hand",
         "latest": f"week to {day(week)}, released {day(released)}",
         "stale": today - released.tz_localize(None) > pd.Timedelta(c.PORTWATCH_TOLERANCE),
         "ingested": committed(c.DATA / "portwatch" / "daily_chokepoints.csv"), "download": []},
        {"input": "CBAM certificate price", "source": "European Commission, by hand",
         "latest": f"{cbam['quarter']}, published {day(cbam['published'])}",
         "stale": today - cbam["published"] > pd.Timedelta(c.CBAM_TOLERANCE),
         "ingested": committed(c.DATA / "policy" / "cbam_price.csv"), "download": []},
        {"input": "Section 232 duties", "source": "Federal Register, by hand",
         "latest": f"last change signed {day(tariff)}", "stale": False,
         "ingested": committed(c.DATA / "policy" / "tariffs.csv"), "download": []},
        {"input": "War-risk surcharges", "source": "carrier notices, by hand",
         "latest": f"last change {day(war)}", "stale": False,
         "ingested": committed(c.DATA / "freight" / "war_surcharges.csv"), "download": []},
        {"input": "Sea freight", "source": "Drewry WCI, fixed in config.py",
         "latest": f"WCI of {day(c.WCI_DATE)}", "stale": False, "ingested": None, "download": []}]
    for row in rows:
        row["failed"] = False
        for name in row["download"]:
            if name in failed:
                row["failed"] = True
    return pd.DataFrame(rows)


def blind(nb, date):
    """Routes priced on the last traffic known because no PortWatch release covers that day."""
    # "gulf midwest", one string per route
    day_rows = nb[nb["trade_date"] == date]
    detours = sql.query("SELECT origin, destination FROM routes WHERE variant = 'detour'")
    out = []
    for _, r in day_rows.merge(detours).iterrows():
        traffic = data.dataset(r["origin"], r["destination"], "direct").loc[date, "bab_el_mandeb"]
        if pd.isna(traffic):
            out.append(f"{r['origin']} {r['destination']}")
    return out


def missing(nb, date):
    """Routes with no netback on the trade dates after the last complete one."""
    later = nb[nb["trade_date"] > date]
    out = []
    for o in ORIGINS:
        for d in DESTINATIONS:
            rows = later[(later["origin"] == o) & (later["destination"] == d)]
            if len(later) and rows["netback"].count() < later["trade_date"].nunique():
                out.append(f"{NAMES[o]} {NAMES[d]}")
    return out


def alerts(dec, prem, mkt, fresh, date, today, gaps=[], unseen=[]):
    """What to check before acting, data problems first: one dict per alert, kind and text."""
    out = []
    if unseen:
        labels = []
        for route_key in unseen:
            origin, destination = route_key.split()
            labels.append(f"{NAMES[origin]} {NAMES[destination]}")
        out.append({"kind": "data", "text": f"No Red Sea traffic for {day(date)}: {', '.join(labels)} "
                    f"keep the route of the last PortWatch release. Update "
                    f"data/portwatch/daily_chokepoints.csv."})
    if gaps:
        out.append({"kind": "data", "text": f"No netback after {day(date)} for {', '.join(gaps)}: a "
                    f"premium leg is missing or older than {c.TOLERANCE}. The page shows "
                    f"{day(date)}, the last date with all fifteen."})
    behind = (today - date).days > STALE_DAYS["market"] and not gaps
    if behind:
        out.append({"kind": "data", "text": f"Prices end on {day(date)}, {(today - date).days} days "
                    f"ago: run python src/dashboard.py."})
    for _, r in fresh.iterrows():
        if behind and len(r["download"]) > 0 and not r["failed"]:
            continue  # the refresh above fixes these
        if r["failed"]:
            out.append({"kind": "data", "text": f"{r['input']}: download failed on this refresh, "
                        f"the data on file are kept."})
        elif r["stale"] and r["input"] == "Chokepoint transits":
            out.append({"kind": "data", "text": f"PortWatch: {r['latest']}, past its 14-day "
                        f"tolerance: on newer trade dates the route rule keeps the last traffic it "
                        f"saw. Download data/portwatch/daily_chokepoints.csv."})
        elif r["stale"] and r["input"] == "CBAM certificate price":
            out.append({"kind": "data", "text": "CBAM price past its tolerance: on newer trade "
                        "dates a duty-paid sale paying CBAM cannot be priced. Add the new quarter "
                        "to data/policy/cbam_price.csv."})
        elif r["stale"]:
            out.append({"kind": "data", "text": f"{r['input']}: latest observation {r['latest']}."})

    for o, r in dec.iterrows():
        if r["best"] != r["best_before"]:
            out.append({"kind": "watch", "text": f"{NAMES[o]} switched from "
                        f"{NAMES[r['best_before']]} to {NAMES[r['best']]}."})
        if r["lead_cheap_freight"] < 0 or r["lead_dear_freight"] < 0:
            if r["lead_cheap_freight"] < 0:
                way = "lower"
            else:
                way = "higher"
            out.append({"kind": "watch", "text": f"{NAMES[o]}: {NAMES[r['best']]} leads by "
                        f"{num(r['lead'])} USD/t, lost with freight {FREIGHT_SHOCK:.0%} {way}."})
        gap = r["midwest_tipping"] - r["midwest_quoted"]
        if abs(gap) < NEAR_TIPPING:
            out.append({"kind": "watch", "text": f"{NAMES[o]} is {num(abs(gap), 1)} US c/lb from "
                        f"its Midwest tipping point ({num(r['midwest_tipping'], 1)})."})

    for _, r in prem[prem["flat_settles"] >= FLAT_SETTLES].iterrows():
        out.append({"kind": "watch", "text": f"{r['contract']} has settled at "
                    f"{num(r['settle'], 2)} for {r['flat_settles']} settles, since "
                    f"{day(r['flat_since'])}: a mark, not a market. Used by {r['routes']}."})
    paid = prem[prem["product"] == c.PREMIUMS["rotterdam"]].set_index("month")["settle"]
    unpaid = prem[prem["product"] == c.DUTY_UNPAID].set_index("month")["settle"]
    for month in paid.index.intersection(unpaid.index):
        if paid[month] < unpaid[month]:
            out.append({"kind": "watch", "text": f"Rotterdam {month:%b %Y}: duty-paid "
                        f"{num(paid[month])} under duty-unpaid {num(unpaid[month])} USD/t, an "
                        f"inversion."})

    spread = mkt.set_index("series").loc["Cash − 3M"]
    note = spread["note"]
    if note.startswith("widest") or note.startswith("99") or note.startswith("98"):
        out.append({"kind": "watch", "text": f"LME cash − 3M at {num(spread['value'])} USD/t, {note}."})
    return out


def chart(nb, date, months=6):
    """Netback by destination for each origin over the last months, as inline SVG."""
    recent = nb[(nb["trade_date"] > date - pd.DateOffset(months=months))
                & (nb["trade_date"] <= date)]
    plt.rcParams.update({"font.size": 8, "svg.fonttype": "none", "font.family": "sans-serif"})
    fig, axes = plt.subplots(1, len(ORIGINS), figsize=(13, 2.4), sharex=True)
    for i in range(len(ORIGINS)):
        ax = axes[i]
        o = ORIGINS[i]
        lines = recent[recent["origin"] == o].pivot(index="trade_date", columns="destination",
                                                   values="netback")
        for d in DESTINATIONS:
            ax.plot(lines.index, lines[d], color=COLORS[d], lw=1.2, label=NAMES[d])
        ax.set_title(NAMES[o], fontsize=9, loc="left")
        ax.axhline(0, color="#999", lw=0.5)
        ax.grid(axis="y", color="#e6e8eb", lw=0.5)
        ax.spines[["top", "right"]].set_visible(False)
        ax.tick_params(axis="x", labelrotation=0)
        ax.xaxis.set_major_formatter(plt.matplotlib.dates.DateFormatter("%b"))
    axes[0].set_ylabel("USD/t")
    axes[-1].legend(frameon=False, loc="upper left", bbox_to_anchor=(1, 1))
    fig.tight_layout()
    out = io.StringIO()
    fig.savefig(out, format="svg")
    plt.close(fig)
    svg = out.getvalue()
    return svg[svg.index("<svg"):]


def table(header, rows, classes, right):
    """An html table: rows of cell texts, the same shape of css classes, right = number columns."""
    head = ""
    for i in range(len(header)):
        if i in right:
            head += f'<th class="n">{header[i]}</th>'
        else:
            head += f"<th>{header[i]}</th>"
    body = ""
    for k in range(len(rows)):
        cells = ""
        for i in range(len(rows[k])):
            cls = classes[k][i]
            if i in right:
                cls = (cls + " n").strip()
            if cls:
                cells += f'<td class="{cls}">{rows[k][i]}</td>'
            else:
                cells += f"<td>{rows[k][i]}</td>"
        body += f"<tr>{cells}</tr>"
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def no_classes(rows):
    """Empty css classes for every cell of rows."""
    classes = []
    for row in rows:
        classes.append([""] * len(row))
    return classes


# passage that names the route, first match wins
VIA = {"south_africa": "Cape", "panama": "Panama", "babalmandab": "Suez"}


def via(origin, destination, variant):
    """How the cargo travels: rail, Suez, the Cape, Panama, or direct."""
    passages = sql.query(f"SELECT passages FROM routes WHERE origin = '{origin}' AND destination "
                         f"= '{destination}' AND variant = '{variant}'")["passages"].iloc[0]
    if variant == "rail":
        return "rail"
    for passage in VIA:
        if passage in passages:
            return VIA[passage]
    return "direct"


def route_text(origin, destination, variant, unseen):
    if f"{origin} {destination}" in unseen:
        return via(origin, destination, variant) + ", last traffic known"
    return via(origin, destination, variant)


def route_class(origin, destination, unseen):
    if f"{origin} {destination}" in unseen:
        return "flag"
    return ""


CSS = """
body{font:13px/1.45 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:#1d2125;
background:#fff;max-width:1200px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:18px;margin:0}h2{font-size:14px;margin:28px 0 8px;padding-bottom:4px;
border-bottom:1px solid #1d2125}p{margin:4px 0}.muted,small{color:#6b7280}
.head{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;align-items:baseline}
table{border-collapse:collapse;font-variant-numeric:tabular-nums;width:100%}
th,td{padding:4px 8px;border-bottom:1px solid #e6e8eb;text-align:left;white-space:nowrap}
th{font-size:11px;font-weight:600;color:#4b5563;background:#f6f7f8}
.n{text-align:right}.wrap{overflow-x:auto}.best{font-weight:700;background:#eef3fa}
.neg{color:#b42318}.flag{color:#b42318;font-weight:600}.amber{color:#a15c00;font-weight:600}
ul.alerts{list-style:none;padding:0;margin:0}ul.alerts li{padding:5px 8px;margin:3px 0;
border-left:3px solid #a15c00;background:#fdf8f0}ul.alerts li.data{border-color:#b42318;
background:#fdf3f2}.ok{padding:5px 8px;border-left:3px solid #2e7d32;background:#f2f8f2}
svg{max-width:100%;height:auto}code{font-size:12px}
"""


def page(nb, refreshed, failed=[]):
    dates = trade_dates(nb)
    date = dates[-1]
    before = dates[-2]
    today = refreshed.tz_localize(None).normalize()
    now = grid(nb, date)
    then = grid(nb, before)
    dec = decision(nb, date, before)
    prem = premiums(nb, date, before)
    mkt = market(date, before)
    fresh = freshness(date, today, failed)
    unseen = blind(nb, date)
    flags = alerts(dec, prem, mkt, fresh, date, today, missing(nb, date), unseen)

    # decision
    rows = []
    classes = []
    for o, r in dec.iterrows():
        gap = r["midwest_tipping"] - r["midwest_quoted"]
        if r["best"] == "midwest":
            needed = f"leaves below {num(r['midwest_tipping'], 1)}"
        else:
            needed = f"switches above {num(r['midwest_tipping'], 1)}"
        stress = min(r["lead_cheap_freight"], r["lead_dear_freight"])
        stress_class = ""
        if stress < 0:
            stress_class = "flag"
        gap_class = ""
        if abs(gap) < NEAR_TIPPING:
            gap_class = "amber"
        rows.append([NAMES[o], NAMES[r["best"]], num(r["netback"]), NAMES[r["second"]],
                     num(r["lead"]), num(r["lead"] - r["lead_before"], sign=True), num(stress),
                     day(r["best_since"]), route_text(o, r["best"], r["variant"], unseen),
                     num(r["midwest_quoted"], 1), needed, num(gap, 1, sign=True)])
        classes.append(["", "best", "", "", "", "", stress_class, "",
                        route_class(o, r["best"], unseen), "", "", gap_class])
    decision_table = table(["Origin", "Best", "Netback", "Second", "Lead", "Lead Δ 1d",
                            f"Lead, freight ±{FREIGHT_SHOCK:.0%}", "Best since", "Route",
                            "Midwest quoted", "Midwest tipping", "Tipping − quoted"],
                           rows, classes, right=[2, 4, 5, 6, 9, 11])

    # matrix
    rows = []
    classes = []
    for o in ORIGINS:
        row = [NAMES[o]]
        row_classes = [""]
        for d in DESTINATIONS:
            value = now.loc[o, d]
            change = value - then.loc[o, d]
            row.append(f"{num(value)} <small>{num(change, sign=True)}</small>")
            if d == dec.loc[o, "best"]:
                row_classes.append("best")
            elif value < 0:
                row_classes.append("neg")
            else:
                row_classes.append("")
        rows.append(row)
        classes.append(row_classes)
    header = ["Origin"]
    for d in DESTINATIONS:
        header.append(NAMES[d])
    matrix = table(header, rows, classes, right=[1, 2, 3])

    # cost stacks
    nb_day = nb[nb["trade_date"] == date]
    rows = []
    classes = []
    for o in ORIGINS:
        for d in DESTINATIONS:
            r = nb_day[(nb_day["origin"] == o) & (nb_day["destination"] == d)].iloc[0]
            p = data.dataset(o, d, r["variant"]).loc[date]
            contract = p["premium_contract"]
            if d == "rotterdam" and not r["duty_paid"]:
                contract = p["premium_du_contract"]
            best_class = ""
            if d == dec.loc[o, "best"]:
                best_class = "best"
            netback_class = best_class
            if not best_class and r["netback"] < 0:
                netback_class = "neg"
            row = [f"{NAMES[o]} → {NAMES[d]}", route_text(o, d, r["variant"], unseen), contract,
                   day(p["arrival"]), num(r["premium"])]
            for k in COSTS:
                if r[k]:
                    row.append(num(-r[k]))
                else:
                    row.append("·")
            row.append(num(r["netback"]))
            rows.append(row)
            row_classes = [best_class, route_class(o, d, unseen)] + [""] * (len(row) - 3)
            row_classes.append(netback_class)
            classes.append(row_classes)
    stacks = table(["Route", "Via", "Contract", "Arrival", "Premium", "US duty", "EU duty",
                    "CBAM", "Sea freight", "Land", "Handling", "War risk", "Insurance",
                    "Funding", "Curve", "Netback"], rows, classes, right=list(range(4, 16)))

    # market and premiums
    rows = []
    for _, r in mkt.iterrows():
        rows.append([r["series"], r["unit"], num(r["value"], r["digits"]),
                     num(r["change"], r["digits"], sign=True), r["note"]])
    market_table = table(["Series", "Unit", day(date), "Δ 1d", ""], rows, no_classes(rows),
                         right=[2, 3])
    rows = []
    classes = []
    for _, r in prem.iterrows():
        unit = "USD/t"
        if r["product"] == "AUP":
            unit = "c/lb"
        flat = r["flat_settles"]
        flat_class = ""
        if flat >= FLAT_SETTLES:
            flat_class = "flag"
        rows.append([r["contract"], f"{r['month']:%b %Y}", unit, num(r["settle"], 2),
                     num(r["change"], 2, sign=True), day(r["settled"]), str(flat), r["routes"]])
        classes.append(["", "", "", "", "", "", flat_class, ""])
    premium_table = table(["Contract", "Delivery", "Unit", "Settle", "Δ 1d", "Settled",
                           "Same settle, in a row", "Routes priced on it"], rows, classes,
                          right=[3, 4, 6])

    # flows check
    agree = flows.agreement(netbacks=nb.copy())
    rows = []
    for o in ORIGINS + ["all"]:
        if o == "all":
            g = agree
            row = ["All origins"]
        else:
            g = agree[agree["origin"] == o]
            row = [NAMES[o]]
        for k in [1, 2, 3]:
            n = int(g[f"agree_{k}"].count())
            row.append(f"{100 * g[f'agree_{k}'].sum() / n:.0f}% <small>of {n}</small>")
        rows.append(row)
    flows_table = table(["Origin", "1 month later", "2 months later", "3 months later"],
                        rows, no_classes(rows), right=[1, 2, 3])

    # freshness
    rows = []
    classes = []
    for _, r in fresh.iterrows():
        if r["failed"]:
            status = "failed"
            status_class = "flag"
        elif r["stale"]:
            status = "stale"
            status_class = "flag"
        else:
            status = "ok"
            status_class = ""
        if pd.isna(r["ingested"]):
            ingested = "fixed"
        else:
            ingested = day(r["ingested"])
        rows.append([r["input"], r["source"], r["latest"], status, ingested])
        classes.append(["", "", "", status_class, ""])
    fresh_table = table(["Input", "Source", "Latest observation", "Status", "Last ingested"],
                        rows, classes, right=[])

    if flags:
        items = ""
        for flag in flags:
            items += f'<li class="{flag["kind"]}">{html.escape(flag["text"])}</li>'
        flag_block = f'<ul class="alerts">{items}</ul>'
    else:
        flag_block = '<p class="ok">Nothing to flag.</p>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aluminium netbacks</title><style>{CSS}</style></head><body>
<div class="head"><div><h1>Primary aluminium netbacks, {day(date)}</h1>
<p class="muted">USD/t FOB at the origin port, over LME cash, as of the New York close.
Previous: {day(before)}.</p></div>
<div class="muted">Data refreshed {refreshed:%d %b %Y %H:%M} UTC ·
<code>python src/dashboard.py</code></div></div>

<h2>Check before acting</h2>{flag_block}

<h2>Where the next tonne goes</h2>{decision_table}
<p class="muted">Lead: best netback minus second best. Freight ±{FREIGHT_SHOCK:.0%}: the smaller
lead of the two cases, negative if the destination changes. Midwest premium in US c/lb, for the
origin's arrival month.</p>

<h2>Netback matrix</h2>{matrix}
<p class="muted">Small: change since {day(before)}. Shaded: best destination.</p>

<h2>Last six months</h2>{chart(nb, date)}

<h2>Premiums priced today</h2>{premium_table}

<h2>Market</h2>{market_table}

<h2>Cost stack, {day(date)}</h2>{stacks}
<p class="muted">Costs negative; each row adds up to its netback. Rotterdam takes the better of
the duty-paid and duty-unpaid sales.</p>

<h2>Do the tonnes follow the netback?</h2>{flows_table}
<p class="muted">Share of months in which the destination whose share of imports rose most was
the one the netback said paid most. Random: 33%.</p>

<h2>Inputs</h2>{fresh_table}
</body></html>
"""


if __name__ == "__main__":
    from src import download

    # 1. download; a failed source keeps its files
    failed = []
    for folder in ["lme", "fred", "premiums", "flows"]:
        (c.DATA / folder).mkdir(parents=True, exist_ok=True)
    for name in download.SOURCES:
        fetch = download.SOURCES[name]
        print(f"--- {name}")
        try:
            fetch()
        except Exception:
            traceback.print_exc()
            failed.append(name)
    # 2. database
    sql.build()
    data.build()
    # 3. netbacks
    sql.write("netbacks", netback.table())
    # 4. page
    refreshed = pd.Timestamp.now(tz="UTC").floor("s")
    nb = sql.query("SELECT * FROM netbacks")
    (c.ROOT / "docs").mkdir(exist_ok=True)
    (c.ROOT / "docs" / "index.html").write_text(page(nb, refreshed, failed))
    print(f"docs/index.html written: market data as of {trade_dates(nb)[-1]:%d %b %Y}, "
          f"refreshed {refreshed:%d %b %Y %H:%M} UTC")
    if failed:
        print(f"download failed for {', '.join(failed)}")
