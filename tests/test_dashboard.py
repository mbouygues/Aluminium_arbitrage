"""The page's numbers checked against the model, on the database as it stands.

    python -m pytest tests          # or: python tests/test_dashboard.py

The netbacks shown are the ones src/netback.py computes; each build-up adds up to its netback;
the best destination, its lead, the move since the previous trade date and the tipping point
are the model's; Rotterdam takes the better of its two sales; every dated input is dated by its
own observation, with ingestion kept apart; the map carries the routes the rule picked; the
flows section shows flows.agreement's counts.
"""

import json
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import config as c, dashboard, flows, netback, sql  # noqa: E402

NB = sql.query("SELECT * FROM netbacks")
T = dashboard.summary(NB)
PAIRS = [(o, d) for o in c.ORIGINS for d in c.DESTINATIONS]
STAMPS = sql.query("SELECT file, MAX(ingested_at) AS t FROM raw_prices "
                   "GROUP BY file").set_index("file")["t"].to_dict()


def test_stored_netbacks_are_the_model_s():
    fresh = netback.table()
    stored = NB[fresh.columns]
    fresh["duty_paid"] = fresh["duty_paid"].astype("boolean")
    pd.testing.assert_frame_equal(fresh.reset_index(drop=True), stored.reset_index(drop=True),
                                  check_exact=True)


def test_fifteen_netbacks_of_the_latest_trade_date():
    assert T["date"] == NB["trade_date"].max()
    assert T["now"].shape == (5, 3) and T["now"].notna().all().all()
    stored = NB[NB["trade_date"] == T["date"]].set_index(["origin", "destination"])["netback"]
    for o, d in PAIRS:
        assert T["now"].loc[o, d] == stored[(o, d)]


def test_build_ups_add_up_to_the_netback():
    for o, d in PAIRS:
        info, lines = dashboard.stack(o, d, T["date"], STAMPS)
        assert abs(sum(x["usd"] for x in lines) - T["now"].loc[o, d]) < 1e-6
        assert lines[0]["key"] == "premium" and lines[0]["usd"] > 0
        assert all(x["usd"] <= 0 for x in lines[1:] if x["key"] != "curve")
        assert all(x["usd"] != 0 for x in lines if x["key"] != "curve")


def test_best_destination_and_lead():
    for o in c.ORIGINS:
        row = T["now"].loc[o].sort_values(ascending=False)
        assert T["best"][o] == row.index[0] and T["second"][o] == row.index[1]
        assert abs(T["lead"][o] - (row.iloc[0] - row.iloc[1])) < 1e-9


def test_largest_move_is_against_the_previous_trade_date():
    complete = NB.groupby("trade_date")["netback"].count() == 15
    assert T["before"] == complete[complete].index.sort_values()[-2]
    change = (T["now"] - T["then"]).stack()
    assert T["move"] == change[change.abs().idxmax()]


def test_tipping_point_is_the_model_s():
    ladder = netback.tipping(NB, T["date"])
    pd.testing.assert_frame_equal(T["ladder"], ladder)
    assert T["nearest"] == (ladder["midwest_quoted"] - ladder["midwest_tipping"]).abs().idxmin()


def test_tipping_point_reads_the_premium_the_netback_used():
    stored = NB[NB["trade_date"] == T["date"]].set_index(["origin", "destination"])["premium"]
    for o in c.ORIGINS:
        assert abs(T["ladder"].loc[o, "midwest_quoted"] * c.LB_PER_T / 100
                   - stored[(o, "midwest")]) < 1e-6
        assert abs(T["ladder"].loc[o, "japan_quoted"] - stored[(o, "japan")]) < 1e-9


def test_the_eea_pays_no_cbam():
    iceland = NB[(NB["origin"] == "iceland") & (NB["destination"] == "rotterdam")]
    assert (iceland["cbam"] == 0).all()
    assert iceland["duty_paid_netback"].notna().all()


def test_rotterdam_takes_the_better_sale():
    rot = NB[(NB["destination"] == "rotterdam") & (NB["trade_date"] == T["date"])]
    for _, r in rot.iterrows():
        best = max(x for x in (r["duty_paid_netback"], r["duty_unpaid_netback"]) if pd.notna(x))
        assert abs(r["netback"] - best) < 1e-9


def test_observation_and_ingestion_dates_kept_apart():
    for o, d in PAIRS:
        _, lines = dashboard.stack(o, d, T["date"], STAMPS)
        for x in lines:
            assert x["source"]
            if x["kind"] == "assumption":
                assert x["as_of"] is None and x["updated"] is None
            if x["kind"] in ("market", "policy"):
                assert x["as_of"] is not None and pd.Timestamp(x["as_of"]) <= T["date"]
            if x["kind"] == "market":
                assert x["updated"] in STAMPS.values()
        contract = lines[0]["detail"].split()[0]
        assert lines[0]["updated"] == STAMPS[f"premiums/{contract}.csv"]

HTML = dashboard.page(NB, pd.Timestamp("2026-11-24T08:00:00Z"))
MAP = json.loads(re.search(r'<script id="map-data" type="application/json">(.*?)</script>',
                           HTML, re.S).group(1).replace("<\\/", "</"))


def test_map_carries_the_routes_the_rule_picked():
    main = [f for f in MAP["routes"]["features"] if f["properties"]["leg"] in ("sea", "rail")]
    assert len(main) == 15
    picked = NB[NB["trade_date"] == T["date"]].set_index(["origin", "destination"])["variant"]
    for f in main:
        p = f["properties"]
        variant = picked[(p["o"], p["dest"])]
        assert p["variant"] == {"rail": "Rail", "direct": "Direct"}.get(variant, p["variant"])
        assert variant != "detour" or p["variant"] in ("Cape detour", "Panama detour")
        assert abs(p["netback"] - T["now"].loc[p["o"], p["dest"]]) < 0.05
        assert p["best"] == (p["dest"] == T["best"][p["o"]])
        if (p["o"], p["dest"]) == ("quebec", "midwest"):
            assert p["leg"] == "rail" and p["schematic"]
        g = f["geometry"]
        parts = g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]]
        for part in parts:
            assert all(-180 <= lon <= 180 for lon, _ in part)
            assert all(abs(a[0] - b[0]) < 180 for a, b in zip(part, part[1:]))


def test_flows_section_shows_the_agreement_counts():
    table = flows.agreement(netbacks=NB.copy())
    for k in (1, 2, 3):
        agree, n = int(table[f"agree_{k}"].sum()), int(table[f"agree_{k}"].count())
        assert f"<b>{100 * agree / n:.1f}%</b> <span class='muted'>({agree}/{n})</span>" in HTML
    assert "random 33.3%" in HTML


def test_page_order_and_refresh_note():
    titles = ["Netback by origin and destination", "Route economics and netback build-up",
              "Global aluminium trade routes", "Do the tonnes follow the netback?"]
    places = [HTML.index(f"<h2>{x}</h2>") for x in titles]
    assert places == sorted(places) and HTML.index('class="summary"') < places[0]
    assert f"Primary aluminium netbacks, {dashboard.day(T['date'])}" in HTML
    assert "Data refreshed <b>24 Nov 2026 08:00 UTC</b>" in HTML
    assert "python src/dashboard.py" in HTML and "<button" not in HTML


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
