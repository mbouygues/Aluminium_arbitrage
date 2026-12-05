"""The desk page, refreshed by one command from the repository root:

    python src/dashboard.py

It runs the existing pipeline, then writes docs/index.html:

    1. the latest data, every source of src/download.py; a source that fails is named on the
       page, and its files keep their last data
    2. the database: the raw files loaded (sql.build), the routes and the point-in-time panel
       (data.build)
    3. the netbacks of every origin and destination on every trade date (netback.table)
    4. the page, from those tables: the three lines of the day, the netback matrix, the fifteen
       build-ups with the source and dates of every line, the routes for the map, and the check
       on the tonnes (flows.agreement)

Nothing here recomputes the economics. stack() lays out the cost stack the model stored, line by
line, and the lines add up to its netback. The map is drawn in the browser by
docs/assets/dashboard.js from the data written into the page; the style is
docs/assets/dashboard.css.

Two dates are never mixed. "As of" is the date of the number used: the settlement, the rate, the
proclamation, the certificate price. "Last ingested" is when its file last reached the
repository: for a downloaded file the time DuckDB stamped it, for a file kept by hand the last
commit that changed it (its modification time if it has changes not committed yet). A fixed
assumption of config.py is labelled as one and never dated.
"""

import html
import json
import subprocess
import sys
import traceback
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import config as c, data, flows, netback, sql  # noqa: E402

ORIGINS = list(c.ORIGINS)
DESTINATIONS = list(c.DESTINATIONS)
NAMES = {"quebec": "Quebec", "iceland": "Iceland", "gulf": "Gulf", "india": "India",
         "malaysia": "Malaysia", "midwest": "US Midwest", "rotterdam": "Rotterdam",
         "japan": "Japan"}
PASSAGE_NAMES = {**c.PASSAGES, "sunda": "Sunda Strait"}
# map position of each passage
PASSAGE_POINTS = {"Suez Canal": (30.6, 32.35), "Bab el-Mandeb Strait": (12.6, 43.4),
                  "Malacca Strait": (2.6, 101.2), "Panama Canal": (9.1, -79.7),
                  "Gibraltar Strait": (35.95, -5.6), "Cape of Good Hope": (-34.36, 18.47),
                  "Sunda Strait": (-6.0, 105.8), "Strait of Hormuz": (26.55, 56.45)}
# days before a number is flagged stale
STALE_DAYS = {"market": 5, "portwatch": 14, "cbam": 100}
MINUS = "−"


def num(x, digits=0, sign=False):
    """A number with a true minus sign and thousands separators, and a plus when asked."""
    if x is None or pd.isna(x):
        return "n/a"
    text = f"{abs(x):,.{digits}f}"
    if round(x, digits) < 0:
        return MINUS + text
    return ("+" if sign and round(x, digits) > 0 else "") + text


def day(d, short=False):
    """20 November 2026, or 20 Nov 2026."""
    if d is None or pd.isna(d):
        return "n/a"
    d = pd.Timestamp(d)
    return f"{d.day} {d:%b %Y}" if short else f"{d.day} {d:%B %Y}"


def committed(path):
    """When a file kept by hand last changed: its last commit, or its modification time if it
    has changes not committed yet. None outside a git repository."""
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


def stack(origin, destination, date, stamps):
    """The netback of one route on one trade date as the model stored it, line by line: revenue
    positive, costs negative, each line with its source, as-of date and last ingestion. stamps
    maps each downloaded file to the time DuckDB stamped it."""
    date = pd.Timestamp(date)
    nb = sql.query(f"SELECT * FROM netbacks WHERE origin = '{origin}' "
                   f"AND destination = '{destination}' "
                   f"AND trade_date = TIMESTAMP '{date:%Y-%m-%d}'").iloc[0]
    route = sql.query(f"SELECT * EXCLUDE (geometry) FROM routes WHERE origin = '{origin}' "
                      f"AND destination = '{destination}' AND variant = '{nb['variant']}'").iloc[0]
    p = data.dataset(origin, destination, nb["variant"]).loc[date]
    transit = route["sea_days"] + route["land_days"]
    paid = bool(nb["duty_paid"]) if destination == "rotterdam" else None
    lines = []

    def line(key, label, usd, source, kind, as_of=None, updated=None, detail=""):
        lines.append({"key": key, "label": label, "usd": usd, "source": source, "kind": kind,
                      "as_of": as_of, "updated": updated, "detail": detail})

    if paid is False:
        contract, settle, settled = (p["premium_du_contract"], p["premium_du_settle"],
                                     p["premium_du_trade_date"])
    else:
        contract, settle, settled = (p["premium_contract"], p["premium_settle"],
                                     p["premium_trade_date"])
    if destination == "midwest":
        label = "US Midwest premium, duty-paid delivered"
        source = "CME AUP futures (Platts Midwest), via TradingView"
        detail = f"{contract} settle {100 * settle:.2f} US¢/lb x 2,204.6 lb/t"
    elif destination == "rotterdam":
        label = f"Rotterdam in-warehouse premium, {'duty-paid' if paid else 'duty-unpaid'}"
        source = f"CME {'EDP' if paid else 'AEP'} futures (Fastmarkets P1020A), via TradingView"
        detail = f"{contract} settle"
    else:
        label = "Japan premium, CIF main ports"
        source = "CME MJP futures (Platts MJP spot), via TradingView"
        detail = f"{contract} settle"
    line("premium", label, nb["premium"], source, "market", settled,
         stamps.get(f"premiums/{contract}.csv"), f"{detail}; arrival {p['arrival']:%d %b %Y}")

    if nb["us_duty"] > 0:
        # proclaimed by the trade date, in force on arrival
        t = sql.query(f"SELECT signed, effective, rate, document FROM tariffs WHERE origin_group "
                      f"= '{c.ORIGINS[origin]['tariff']}' ORDER BY signed").reset_index(drop=True)
        t = t.loc[min(t.index[t["signed"] <= date].max(),
                      t.index[t["effective"] <= p["arrival"]].max())]
        assert t["rate"] == p["us_tariff"]
        line("us_duty", "Section 232 duty", -nb["us_duty"],
             f"{t['document']}, data/policy/tariffs.csv", "policy", t["effective"],
             committed(c.DATA / "policy" / "tariffs.csv"),
             f"{t['rate']:.0%} of the FOB customs value, in force on arrival")
    if nb["eu_duty"] > 0:
        line("eu_duty", "EU import duty", -nb["eu_duty"], "TARIC CN 7601 10 00, config.EU_DUTY",
             "assumption", detail=f"{c.EU_DUTY:.0%} of LME cash plus the duty-unpaid premium")
    if nb["cbam"] > 0:
        quarter = sql.query(f"SELECT quarter FROM cbam_price WHERE published = "
                            f"TIMESTAMP '{p['cbam_published']:%Y-%m-%d}'")["quarter"].iloc[0]
        certificates = nb["cbam"] / (p["cbam_price"] * p["eurusd"])
        line("cbam", "CBAM certificates", -nb["cbam"],
             f"European Commission, {quarter} certificate price", "policy", p["cbam_published"],
             committed(c.DATA / "policy" / "cbam_price.csv"),
             f"{certificates:.3f} certificates/t x EUR {p['cbam_price']:.2f}/tCO2e x "
             f"{p['eurusd']:.4f} USD/EUR (FRED, {p['eurusd_date']:%d %b %Y})")

    if nb["freight_sea"] > 0:
        line("freight_sea", "Sea freight", -nb["freight_sea"],
             f"Modelled proxy: Drewry WCI Shanghai-Rotterdam, USD {c.WCI_USD_PER_BOX:,}/FEU, "
             f"{c.TONNES_PER_BOX} t/box, scaled by distance", "proxy", pd.Timestamp(c.WCI_DATE),
             detail=f"{route['distance_nm']:,.0f} nm {route['port_from']} to {route['port_to']}, "
                    f"{route['sea_days']:.1f} days at {c.SPEED_KNOTS} knots")
    if nb["freight_land"] > 0:
        how = "Rail or truck" if origin == "quebec" else f"Barge or rail from {route['port_to']}"
        line("freight_land", "Inland freight", -nb["freight_land"], "Model assumption",
             "assumption", detail=f"{how} to the Midwest, {route['land_days']:.0f} days")
    if nb["handling"] > 0:
        line("handling", "Warehouse handling", -nb["handling"], "Model assumption", "assumption",
             detail="discharge and in-charge into an LME-listed shed")
    if nb["war"] > 0:
        war = sql.query("SELECT * FROM war_surcharges ORDER BY effective")
        war = war[war["effective"] <= date].groupby("area").last()
        areas = [a for a in ("gulf", "red_sea") if p[f"war_{a}"] > 0]
        parts = [f"{a.replace('_', ' ').title()} USD {war.loc[a, 'usd_per_teu']:,.0f}/TEU "
                 f"({war.loc[a, 'carrier']}, from {war.loc[a, 'effective']:%d %b %Y})"
                 for a in areas]
        line("war", "War-risk surcharges", -nb["war"],
             "Carrier notices, data/freight/war_surcharges.csv", "policy",
             max(war.loc[a, "effective"] for a in areas),
             committed(c.DATA / "freight" / "war_surcharges.csv"),
             " + ".join(parts) + f", / {c.TONNES_PER_BOX} t per box")

    line("insurance", "Cargo insurance", -nb["insurance"], "Model assumption", "assumption",
         detail=f"{c.INSURANCE_RATE:.2%} of LME cash per voyage")
    line("funding", "Funding", -nb["funding"], "FRED EFFR + model funding spread", "market",
         p["rate_date"], stamps.get("fred/effr.csv"),
         f"(EFFR {p['rate']:.2f}% + {100 * c.FUNDING_SPREAD:.2f}%) on LME cash for "
         f"{transit + c.PORT_DAYS:.0f} days ({transit:.0f} travelling, {c.PORT_DAYS} in port)")
    spread = p["cash"] - p["three_month"]
    line("curve", "LME curve during the voyage", -nb["curve"],
         "LME official prices, via Westmetall", "market", date, stamps.get("lme/aluminium.csv"),
         f"cash - 3M {spread:+,.0f} USD/t over {p['days']} days, for {transit:.0f} days "
         f"travelling ({'backwardation, a cost' if spread > 0 else 'contango, a gain'})")

    other = None  # Rotterdam: the sale not taken
    if destination == "rotterdam":
        other = nb["duty_unpaid_netback"] if paid else nb["duty_paid_netback"]
        other = None if pd.isna(other) else other
    info = {"variant": nb["variant"], "netback": nb["netback"], "duty_paid": paid,
            "alternative": other, "arrival": p["arrival"], "cash": p["cash"],
            "three_month": p["three_month"], "distance_nm": route["distance_nm"],
            "sea_days": route["sea_days"], "land_days": route["land_days"],
            "passages": [PASSAGE_NAMES.get(x, x) for x in route["passages"].split(",") if x],
            "us_tariff": p["us_tariff"], "eu_free": c.ORIGINS[origin]["eu_free"]}
    return info, lines


def summary(nb):
    """The latest trade date with all fifteen netbacks, the one before it, and what they say:
    each origin's best destination and lead, the largest move, the nearest tipping point."""
    complete = nb.groupby("trade_date")["netback"].count() == len(ORIGINS) * len(DESTINATIONS)
    dates = complete[complete].index.sort_values()
    date, before = dates[-1], dates[-2]
    now = nb[nb["trade_date"] == date].pivot(index="origin", columns="destination",
                                            values="netback").loc[ORIGINS, DESTINATIONS]
    then = nb[nb["trade_date"] == before].pivot(index="origin", columns="destination",
                                               values="netback").loc[ORIGINS, DESTINATIONS]
    best, second, lead = {}, {}, {}
    for o in ORIGINS:
        ranked = now.loc[o].sort_values(ascending=False)
        best[o], second[o] = ranked.index[0], ranked.index[1]
        lead[o] = ranked.iloc[0] - ranked.iloc[1]
    move = (now - then).stack()
    largest = move.abs().idxmax()
    ladder = netback.tipping(nb, date)
    nearest = (ladder["midwest_quoted"] - ladder["midwest_tipping"]).abs().idxmin()
    best_then = then.idxmax(axis=1)
    alerts = [(o, best[o], best_then[o]) for o in ORIGINS if best[o] != best_then[o]]
    return {"date": date, "before": before, "now": now, "then": then, "best": best,
            "second": second, "lead": lead, "largest": largest, "move": move[largest],
            "ladder": ladder, "nearest": nearest, "alerts": alerts}


def page(nb, refreshed, failed=()):
    """The whole page as html, top to bottom. refreshed is when the data were last refreshed,
    failed the download sources that did not answer on that run."""
    t = summary(nb)
    date = t["date"]
    stamps = sql.query("SELECT file, MAX(ingested_at) AS t FROM raw_prices "
                       "GROUP BY file").set_index("file")["t"].to_dict()
    esc = html.escape

    # header
    warning = ""
    if failed:
        warning = (f'<p class="alert">Download failed on this refresh for: {", ".join(failed)}. '
                   f'Those inputs keep the data on file; their dates are under Sources and '
                   f'freshness.</p>')
    header = f"""<header>
  <div>
    <h1>Primary aluminium netbacks, {day(date)}</h1>
    <p class="meta">Netbacks in USD/t FOB at origin, over LME cash &nbsp;|&nbsp; Market data as
    of {day(date)}</p>
  </div>
  <div class="refreshed">
    <div>Data refreshed <b>{refreshed:%d %b %Y %H:%M} UTC</b></div>
    <div class="muted">To refresh: <code>python src/dashboard.py</code></div>
  </div>
</header>{warning}"""

    # sources and freshness
    obs = sql.query("SELECT series, MAX(obs_date) AS d FROM prices "
                    "GROUP BY 1").set_index("series")["d"]
    settled = sql.query("SELECT MAX(trade_date) AS d FROM futures")["d"].iloc[0]
    trade = sql.query("SELECT MAX(ingested_at) AS d FROM raw_flows")["d"].iloc[0]
    cbam = sql.query("SELECT quarter, published FROM cbam_price ORDER BY published").iloc[-1]
    tariff = sql.query("SELECT MAX(signed) AS d FROM tariffs")["d"].iloc[0]
    war = sql.query("SELECT MAX(effective) AS d FROM war_surcharges")["d"].iloc[0]
    share = data.traffic()
    anchor = data.to_utc(pd.Series([date]), c.ASOF).iloc[0]
    share = share[share["published_utc"] <= anchor].dropna(subset="share")
    share = share.sort_values("date").groupby("portname").last()
    traffic = {n: {"share": round(float(r["share"]), 3), "week_to": f"{r['date']:%Y-%m-%d}"}
               for n, r in share.iterrows()}
    week = max(v["week_to"] for v in traffic.values())

    def age(d, limit):
        days = (date - pd.Timestamp(d)).days
        return f' <span class="stale">{days} days old</span>' if days > limit else ""

    auto = [("LME cash and 3M official prices", "Westmetall",
             day(obs["cash"], True) + age(obs["cash"], STALE_DAYS["market"]),
             stamps.get("lme/aluminium.csv")),
            ("Premium futures AUP, EDP, AEP, MJP", "CME settlements via TradingView",
             day(settled, True) + age(settled, STALE_DAYS["market"]),
             max(v for k, v in stamps.items() if k.startswith("premiums/"))),
            ("Effective federal funds rate", "FRED EFFR",
             day(obs["rate"], True) + age(obs["rate"], STALE_DAYS["market"]),
             stamps.get("fred/effr.csv")),
            ("EUR/USD", "FRED DEXUSEU (Fed H.10, weekly release)",
             day(obs["eurusd"], True) + age(obs["eurusd"], STALE_DAYS["market"]),
             stamps.get("fred/eurusd.csv")),
            ("Imports of unwrought aluminium", "UN Comtrade, Eurostat Comext",
             f"{flows.releases()['period'].max():%b %Y}", trade)]
    manual = [("Section 232 tariffs", "data/policy/tariffs.csv",
               f"last change signed {day(tariff, True)}",
               committed(c.DATA / "policy" / "tariffs.csv")),
              ("CBAM certificate price", "data/policy/cbam_price.csv, European Commission",
               f"{cbam['quarter']}, published {day(cbam['published'], True)}"
               + age(cbam["published"], STALE_DAYS["cbam"]),
               committed(c.DATA / "policy" / "cbam_price.csv")),
              ("War-risk surcharges", "data/freight/war_surcharges.csv, carrier notices",
               f"last change {day(war, True)}",
               committed(c.DATA / "freight" / "war_surcharges.csv")),
              ("Chokepoint transits", "data/portwatch/daily_chokepoints.csv, IMF PortWatch",
               f"week to {day(week, True)}" + age(week, STALE_DAYS["portwatch"]),
               committed(c.DATA / "portwatch" / "daily_chokepoints.csv")),
              ("Sea freight calibration", "Drewry WCI Shanghai-Rotterdam, config.py",
               f"WCI of {day(c.WCI_DATE, True)}", "Model calibration"),
              ("Press premium checks", "data/press, not used in the netback", "",
               committed(c.DATA / "press" / "premiums.csv")),
              ("Funding spread, insurance, handling, inland freight, port days, speed",
               "config.py", "Fixed in model", "Model assumption")]
    rows = {}
    for group, items in (("auto", auto), ("manual", manual)):
        rows[group] = "".join(
            f"<tr><td>{esc(a)}</td><td class='src'>{esc(b)}</td><td>{x}</td>"
            f"<td>{u if isinstance(u, str) else day(u, True)}</td></tr>" for a, b, x, u in items)
    sources = f"""<details class="sources"><summary>Sources and freshness</summary>
<table><thead><tr><th>Input</th><th>Source</th><th>Latest observation</th><th>Last ingested</th>
</tr></thead><tbody>
<tr class="group"><td colspan="4">Downloaded by python src/dashboard.py</td></tr>{rows['auto']}
<tr class="group"><td colspan="4">Kept by hand (last change to the file)</td></tr>{rows['manual']}
</tbody></table></details>"""

    # summary
    best = "; ".join(f'{NAMES[o]} &rarr; <span class="d-{t["best"][o]}">{NAMES[t["best"][o]]}'
                     f'</span> ({num(t["lead"][o], sign=True)} USD/t)' for o in ORIGINS)
    o, d = t["largest"]
    n = t["nearest"]
    tip = t["ladder"].loc[n]
    if tip["best"] == "midwest":
        tipping = (f"{NAMES[n]} leaves the Midwest below {num(tip['midwest_tipping'], 1)} "
                   f"US¢/lb (quoted: {num(tip['midwest_quoted'], 1)} US¢/lb)")
    else:
        tipping = (f"{NAMES[n]} switches to the Midwest at {num(tip['midwest_tipping'], 1)} "
                   f"US¢/lb (quoted: {num(tip['midwest_quoted'], 1)} US¢/lb)")
    alerts = "".join(f'<p class="alert">{NAMES[a]} now favours {NAMES[new]} over {NAMES[old]}.'
                     f'</p>' for a, new, old in t["alerts"])
    lines = (f"<p><b>Today:</b> {best}.</p>"
             f"<p><b>Largest move since {t['before'].day} {t['before']:%B}:</b> {NAMES[o]} "
             f"&rarr; {NAMES[d]}, {num(t['move'], sign=True)} USD/t.</p>"
             f"<p><b>Nearest Midwest tipping point:</b> {tipping}.</p>")

    # matrix
    body = ""
    for o in ORIGINS:
        cells = ""
        for d in DESTINATIONS:
            value, change = t["now"].loc[o, d], t["now"].loc[o, d] - t["then"].loc[o, d]
            cls = "num" + (f" best best-{d}" if d == t["best"][o] else "")
            cls += " neg" if value < 0 else ""
            cells += (f'<td class="{cls}">{num(value)}<span class="chg">'
                      f'{num(change, sign=True)}</span></td>')
        body += (f"<tr><th>{NAMES[o]}</th>{cells}<td class='lead'><span class='d-{t['best'][o]}'>"
                 f"{NAMES[t['best'][o]]}</span> by {num(t['lead'][o])} over "
                 f"{NAMES[t['second'][o]]}</td></tr>")
    head = "".join(f'<th class="num d-{d}">{NAMES[d]}</th>' for d in DESTINATIONS)
    matrix = (f'<table class="matrix"><thead><tr><th>Origin</th>{head}<th>Best destination, '
              f'lead</th></tr></thead><tbody>{body}</tbody></table><p class="note">Small '
              f'figures: change since {day(t["before"], True)}. Highlighted: the best '
              f'destination of each origin.</p>')

    # build-ups
    buildups = ""
    for d in DESTINATIONS:
        routes = ""
        for o in ORIGINS:
            info, items = stack(o, d, date, stamps)
            assert abs(sum(x["usd"] for x in items) - info["netback"]) < 1e-6
            if d == t["best"][o]:
                tag = (f'<span class="tag best-tag">Best, +{num(t["lead"][o])} over '
                       f'{NAMES[t["second"][o]]}</span>')
            else:
                gap = info["netback"] - t["now"].loc[o, t["best"][o]]
                tag = f'<span class="tag">{num(gap, sign=True)} vs {NAMES[t["best"][o]]}</span>'
            if info["variant"] == "rail":
                how = f"Rail, {info['land_days']:.0f} days"
            else:
                if info["variant"] == "direct":
                    how = "Direct"
                elif "Panama Canal" in info["passages"]:
                    how = "Panama detour"
                else:
                    how = "Cape detour"
                how += f", {info['distance_nm']:,.0f} nm, {info['sea_days']:.0f} days at sea"
                how += f" + {info['land_days']:.0f} inland" if info["land_days"] else ""
            table = ""
            for x in items:
                if x["as_of"] is None:
                    as_of = '<span class="muted">Fixed in model</span>'
                elif x["kind"] == "proxy":
                    as_of = f"WCI of {day(x['as_of'], True)}"
                else:
                    as_of = day(x["as_of"], True)
                    days_old = (date - pd.Timestamp(x["as_of"])).days
                    if x["kind"] == "market" and days_old > 3:
                        as_of += f' <span class="stale">{days_old} days old</span>'
                updated = ('<span class="muted">Model assumption</span>' if x["updated"] is None
                           else day(x["updated"], True))
                table += (f'<tr><td>{esc(x["label"])}<div class="detail">{esc(x["detail"])}'
                          f'</div></td><td class="num">{num(x["usd"], 1, True)}</td>'
                          f'<td class="src">{esc(x["source"])}</td><td>{as_of}</td>'
                          f'<td>{updated}</td></tr>')
            table += (f'<tr class="total"><td>Netback at origin, FOB over LME cash</td>'
                      f'<td class="num {"neg" if info["netback"] < 0 else ""}">'
                      f'{num(info["netback"], 1, True)}</td><td class="src">Model calculation '
                      f'(src/netback.py)</td><td>{day(date, True)}</td><td></td></tr>')
            notes = [f"LME cash {num(info['cash'])} USD/t, 3M {num(info['three_month'])} USD/t "
                     f"(Westmetall, {day(date, True)}). Arrival {day(info['arrival'], True)}: "
                     f"priced on that month's contract."]
            if d == "rotterdam":
                sale = "duty-paid (EDP)" if info["duty_paid"] else "duty-unpaid (AEP)"
                other = "duty-unpaid" if info["duty_paid"] else "duty-paid"
                nets = ("cannot be priced yet" if info["alternative"] is None else
                        f"nets {num(info['alternative'], 1)} USD/t "
                        f"({num(info['alternative'] - info['netback'], 1, True)})")
                notes.append(f"Sale selected: {sale}. The {other} alternative {nets}.")
                if info["duty_paid"] and info["eu_free"]:
                    notes.append("No EU duty: " + ("EEA, and outside CBAM." if o == "iceland"
                                                   else "CETA preference."))
            if d == "midwest" and info["us_tariff"] == 0:
                notes.append("Section 232 rate 0% for this origin on this date.")
            if info["passages"]:
                notes.append("Passages: " + ", ".join(info["passages"]) + ".")
            notes = "".join(f"<p>{esc(x)}</p>" for x in notes)
            routes += (f'<details><summary><span class="route">{NAMES[o]} &rarr; {NAMES[d]}'
                       f'</span><span class="num nb {"neg" if info["netback"] < 0 else ""}">'
                       f'{num(info["netback"], 1, True)} USD/t</span>{tag}<span class="how">'
                       f'{how}</span></summary><table class="stack"><thead><tr><th>Component'
                       f'</th><th class="num">USD/t</th><th>Source</th><th>As of</th><th>Last '
                       f'ingested</th></tr></thead><tbody>{table}</tbody></table>'
                       f'<div class="notes">{notes}</div></details>')
        unit = {"midwest": "AUP, duty-paid delivered, quoted in US¢/lb",
                "rotterdam": "EDP duty-paid or AEP duty-unpaid, the better sale",
                "japan": "MJP, CIF main Japanese ports"}[d]
        buildups += (f'<div class="dest"><h3 class="d-{d}">{NAMES[d]} <span class="muted">'
                     f'{unit}</span></h3>{routes}</div>')

    # map
    routes = sql.query("SELECT * FROM routes").merge(sql.query(
        f"SELECT origin, destination, variant FROM netbacks "
        f"WHERE trade_date = TIMESTAMP '{date:%Y-%m-%d}'"))
    features = []
    for _, r in routes.iterrows():
        o, d = r["origin"], r["destination"]
        value = t["now"].loc[o, d]
        props = {"o": o, "dest": d, "origin": NAMES[o], "destination": NAMES[d],
                 "netback": round(float(value), 1), "best": bool(d == t["best"][o]),
                 "best_name": NAMES[t["best"][o]],
                 "lead": round(float(t["lead"][o]), 1) if d == t["best"][o] else None,
                 "gap": None if d == t["best"][o] else
                 round(float(value - t["now"].loc[o, t["best"][o]]), 1)}
        if r["variant"] == "rail":  # schematic
            props |= {"variant": "Rail", "days": float(r["land_days"]), "passages": [],
                      "schematic": True, "leg": "rail"}
            features.append({"type": "Feature", "properties": props, "geometry": {
                "type": "LineString", "coordinates": [c.ORIGINS[o]["port"], c.MIDWEST_POINT]}})
            continue
        names = [PASSAGE_NAMES.get(x, x) for x in r["passages"].split(",") if x]
        # split at the antimeridian
        line = [[(lon + 180) % 360 - 180, lat]
                for lon, lat in json.loads(r["geometry"])["coordinates"]]
        parts, part = [], [line[0]]
        for lon, lat in line[1:]:
            lon0, lat0 = part[-1]
            if abs(lon - lon0) > 180:
                edge = 180 if lon0 > 0 else -180
                across = lon + 360 if lon0 > 0 else lon - 360
                lat_edge = lat0 + (edge - lon0) / (across - lon0) * (lat - lat0)
                parts.append(part + [[edge, lat_edge]])
                part = [[-edge, lat_edge]]
            part.append([lon, lat])
        parts.append(part)
        if r["variant"] == "direct":
            variant = "Direct"
        elif "Panama Canal" in names:
            variant = "Panama detour"
        else:
            variant = "Cape detour"
        props |= {"variant": variant, "distance_nm": round(float(r["distance_nm"])),
                  "sea_days": round(float(r["sea_days"]), 1), "land_days": float(r["land_days"]),
                  "passages": names, "port_from": r["port_from"], "port_to": r["port_to"],
                  "traffic": {x: traffic[x] for x in names if x in traffic},
                  "red_sea": traffic.get(c.PASSAGES["babalmandab"]) if r["variant"] == "detour"
                  else None, "schematic": False, "leg": "sea"}
        features.append({"type": "Feature", "properties": props,
                         "geometry": {"type": "MultiLineString", "coordinates": parts}})
        if d == "midwest":  # schematic
            features.append({"type": "Feature",
                             "properties": {**props, "schematic": True, "leg": "inland"},
                             "geometry": {"type": "LineString",
                                          "coordinates": [line[-1], list(c.MIDWEST_POINT)]}})
    ports = [{"name": NAMES[o], "kind": "origin", "lon": v["port"][0], "lat": v["port"][1],
              "port": routes.loc[routes["origin"] == o, "port_from"].dropna().iloc[0],
              "best": NAMES[t["best"][o]], "dest": t["best"][o]} for o, v in c.ORIGINS.items()]
    ports += [{"name": "Baltimore", "kind": "port", "lon": -76.596, "lat": 39.281,
               "dest": "midwest"},
              {"name": "New Orleans", "kind": "port", "lon": -90.063, "lat": 29.950,
               "dest": "midwest"},
              {"name": "US Midwest (delivered)", "kind": "destination",
               "lon": c.MIDWEST_POINT[0], "lat": c.MIDWEST_POINT[1], "dest": "midwest"},
              {"name": "Rotterdam", "kind": "destination", "lon": 4.442, "lat": 51.904,
               "dest": "rotterdam"},
              {"name": "Yokohama (Japan)", "kind": "destination", "lon": 139.635,
               "lat": 35.458, "dest": "japan"}]
    passages = [{"name": x, "lat": lat, "lon": lon, "traffic": traffic.get(x)}
                for x, (lat, lon) in PASSAGE_POINTS.items()]
    mapdata = json.dumps({"routes": {"type": "FeatureCollection", "features": features},
                          "ports": ports, "passages": passages,
                          "threshold": c.CAPE_THRESHOLD}, separators=(",", ":"))
    mapdata = mapdata.replace("</", "<\\/")
    checkboxes = "".join(f'<label><input type="checkbox" data-dest="{d}" checked> '
                         f'<span class="d-{d}">{NAMES[d]}</span></label>' for d in DESTINATIONS)
    options = "".join(f'<option value="{o}">{NAMES[o]}</option>' for o in ORIGINS)
    swatches = "".join(f'<span><i class="sw {d}"></i>{NAMES[d]}</span>' for d in DESTINATIONS)

    # flows
    agree = flows.agreement(netbacks=nb.copy())
    overall = {k: (int(agree[f"agree_{k}"].sum()), int(agree[f"agree_{k}"].count()))
               for k in (1, 2, 3)}
    by_origin = {o: {k: (int(g[f"agree_{k}"].sum()), int(g[f"agree_{k}"].count()))
                     for k in (1, 2, 3)} for o, g in agree.groupby("origin")}
    rate = {k: 100 * a / n for k, (a, n) in overall.items()}
    w, h, left, bottom = 470, 190, 40, 30
    scale = (h - 14 - bottom) / 60
    svg = (f'<svg viewBox="0 0 {w} {h}" class="bars" role="img" aria-label="Agreement rate by '
           f'lag against the 33.3% random benchmark">')
    for pct in (0, 20, 40, 60):
        y = h - bottom - pct * scale
        svg += (f'<line x1="{left}" x2="{w - 10}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                f'<text x="{left - 6}" y="{y + 4:.1f}" class="axis" text-anchor="end">{pct}%'
                f'</text>')
    for i, k in enumerate((1, 2, 3)):
        x, y = left + 20 + i * 110, h - bottom - rate[k] * scale
        svg += (f'<rect x="{x}" y="{y:.1f}" width="64" height="{rate[k] * scale:.1f}" '
                f'class="bar"/><text x="{x + 32}" y="{y - 5:.1f}" text-anchor="middle" '
                f'class="val">{rate[k]:.1f}%</text><text x="{x + 32}" y="{h - 10}" '
                f'text-anchor="middle" class="axis">{k} month{"s" if k > 1 else ""} later</text>')
    y = h - bottom - 100 / 3 * scale
    svg += (f'<line x1="{left}" x2="{w - 10}" y1="{y:.1f}" y2="{y:.1f}" class="chance"/>'
            f'<text x="{w - 8}" y="{y - 5:.1f}" text-anchor="end" class="chance-label">'
            f'random 33.3%</text></svg>')
    flow_rows = ""
    for o in ORIGINS:
        flow_rows += f"<tr><th>{NAMES[o]}</th>" + "".join(
            f"<td class='num'>{100 * a / n:.0f}% <span class='muted'>({a}/{n})</span></td>"
            for a, n in (by_origin[o][k] for k in (1, 2, 3))) + "</tr>"
    flow_rows += "<tr class='total'><th>All origins</th>" + "".join(
        f"<td class='num'><b>{rate[k]:.1f}%</b> <span class='muted'>({a}/{n})</span></td>"
        for k, (a, n) in overall.items()) + "</tr>"
    edge = rate[3] - 100 / 3
    if edge <= 0:
        strength = "no better than"
    elif edge < 5:
        strength = "barely above"
    elif edge < 15:
        strength = "modestly above"
    else:
        strength = "well above"
    strong, weak = [], []
    for o in ORIGINS:
        agreed, months = by_origin[o][3]
        if months == 0:
            continue
        if 100 * agreed / months >= 45:
            strong.append(NAMES[o])
        if 100 * agreed / months <= 100 / 3:
            weak.append(NAMES[o])
    takeaway = (f"The best-netback destination took the largest gain in share {rate[1]:.1f}%, "
                f"{rate[2]:.1f}% and {rate[3]:.1f}% of the time one, two and three months "
                f"later: {strength} the 33.3% of a random pick ({edge:+.1f} points at three "
                f"months, {overall[3][1]} origin-months).")
    if strong:
        takeaway += f" The signal holds best for {' and '.join(strong)} (45% or more at three "
        takeaway += "months)" + ("" if weak else ".")
    if weak:
        names = ", ".join(weak[:-1]) + " and " + weak[-1] if len(weak) > 1 else weak[0]
        takeaway += (" and is" if strong else " It is") + f" no better than chance for {names}."
    latest = flows.releases().groupby("destination").agg(period=("period", "max"),
                                                         published=("published", "max"))
    statistics = "; ".join(f"{NAMES[d]} to {latest.loc[d, 'period']:%b %Y} (published "
                           f"{day(latest.loc[d, 'published'], True)})" for d in DESTINATIONS)
    scored = agree.dropna(subset="agree_3")["period"].max()
    tonnes = f"""<div class="flows"><div>{svg}</div><div><table class="flowtab"><thead><tr>
<th>Agreement</th><th class="num">1 month</th><th class="num">2 months</th>
<th class="num">3 months</th></tr></thead><tbody>{flow_rows}</tbody></table></div></div>
<p class="takeaway">{takeaway}</p>
<ul class="method">
<li>Each month, the destination with the highest mean netback for an origin is set against the
destination whose share of that origin's declared imports rose the most one, two and three
months later (src/flows.py).</li>
<li>Sample: signals from {agree['period'].min():%b %Y} to {agree['period'].max():%b %Y}, scored to
{scored:%b %Y} at three months. Latest statistics: {statistics}.</li>
<li>Importers' declarations (UN Comtrade for the US and Japan, Eurostat Comext for the EU-27),
mirror data for the origins, latest vintage on file; published with a lag of six weeks to three
months and revised. A check of historical agreement, not a test of causality.</li></ul>"""

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Primary aluminium netbacks</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
  integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="">
<link rel="stylesheet" href="assets/dashboard.css">
</head><body>
{header}
{sources}
<section class="summary">{alerts}{lines}</section>

<section><h2>Netback by origin and destination</h2>
<p class="sub">USD/t FOB at origin, over LME cash, {day(date)}</p>{matrix}</section>

<section><h2>Route economics and netback build-up</h2>
<p class="sub">Open a route for its full stack. Revenue positive, costs negative; the lines add up
to the netback. <i>As of</i> is the date of the number used, <i>last ingested</i> when its file
last reached the repository.</p>{buildups}</section>

<section><h2>Global aluminium trade routes</h2>
<p class="sub">The fifteen routes the model prices today, by the variant its rule selects. Hover or
tap a route. Passages coloured by container transits against 2019 (IMF PortWatch).</p>
<div class="filters">{checkboxes}<select id="origin-filter"><option value="">All origins</option>
{options}</select><label><input type="checkbox" id="best-only"> Best destination only</label></div>
<div id="map"></div>
<div class="legend">{swatches}
  <span><i class="ln best"></i>Best destination of the origin</span>
  <span><i class="ln other"></i>Other destination</span>
  <span><i class="ln dash"></i>Land leg, schematic</span>
  <span><i class="dot ok"></i>Passage at 90%+ of 2019</span>
  <span><i class="dot mid"></i>50-90%</span>
  <span><i class="dot low"></i>Under 50%: Cape rule</span><span><i class="dot na"></i>No data</span>
</div></section>

<section><h2>Do the tonnes follow the netback?</h2>{tonnes}</section>

<footer>LME official prices (Westmetall); CME premium futures settlements (TradingView); EFFR and
EUR/USD (FRED); section 232 proclamations; CBAM certificate prices (European Commission); IMF
PortWatch; UN Comtrade; Eurostat Comext. Every number as readable at the New York close of the
trade date. Freight is a proxy calibrated on Drewry's WCI and held flat. Premium futures are
settlement marks, not traded prices. Basemap: Esri Light Gray Canvas (Esri, HERE, Garmin,
&copy; OpenStreetMap contributors).</footer>
<script id="map-data" type="application/json">{mapdata}</script>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
  integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script src="assets/dashboard.js"></script>
</body></html>
"""


if __name__ == "__main__":
    from src import download

    # 1. download; a failed source keeps its files
    failed = []
    for folder in ("lme", "fred", "premiums", "flows"):
        (c.DATA / folder).mkdir(parents=True, exist_ok=True)
    for name, fetch in download.SOURCES.items():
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
    print(f"docs/index.html written: market data as of {nb['trade_date'].max():%d %b %Y}, "
          f"refreshed {refreshed:%d %b %Y %H:%M} UTC"
          + (f"; download failed for {', '.join(failed)}" if failed else ""))
