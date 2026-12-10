import json

import pandas as pd
import searoute as sr

from src import config as c, sql


def leg(start, end, restrictions=c.OPEN_SEA):
    """Ports searoute snaps two points to, distance in nautical miles, passages crossed, line."""
    # two calls: searoute 1.6 fails when asked for the ports and the passages at once
    ports = sr.searoute([start["lon"], start["lat"]], [end["lon"], end["lat"]], units="naut",
                        include_ports=True, restrictions=restrictions)["properties"]
    port_from = ports["port_origin"]
    port_to = ports["port_dest"]
    path = sr.searoute([port_from["x"], port_from["y"]], [port_to["x"], port_to["y"]], units="naut",
                       return_passages=True, restrictions=restrictions)
    return {"port_from": port_from["name"], "locode_from": port_from["port"],
            "port_to": port_to["name"], "locode_to": port_to["port"],
            "distance_nm": path["properties"]["length"],
            "passages": ",".join(path["properties"]["traversed_passages"]),
            "geometry": json.dumps(path["geometry"])}


def build():
    """Every voyage, with its days at sea, its freight and its land leg."""
    # WCI per mile, measured round the Cape where the container lines sail
    lane = leg(c.PORTS[c.WCI_FROM], c.PORTS[c.WCI_TO], c.CAPE_RESTRICTIONS)
    per_tonne_mile = c.WCI_USD_PER_BOX / c.TONNES_PER_BOX / lane["distance_nm"]

    rows = []
    for origin in c.ORIGINS:
        o = c.ORIGINS[origin]
        for destination in c.DESTINATIONS:
            if origin == "quebec" and destination == "midwest":
                rows.append({"origin": origin, "destination": destination, "variant": "rail",
                             "distance_nm": 0.0, "passages": "", "land_usd": c.QUEBEC_LAND_USD,
                             "land_days": c.QUEBEC_LAND_DAYS})
                continue
            # nearer of Baltimore and New Orleans
            end = None
            for name in c.DESTINATIONS[destination]:
                port = c.PORTS[name]
                if end is None or leg(o, port)["distance_nm"] < leg(o, end)["distance_nm"]:
                    end = port
            if destination == "midwest":
                land_usd = c.US_PORT_LAND_USD
                land_days = c.US_PORT_LAND_DAYS
            else:
                land_usd = 0
                land_days = 0
            voyage = leg(o, end)
            row = {"origin": origin, "destination": destination, "land_usd": land_usd,
                   "land_days": land_days, "variant": "direct"}
            row.update(voyage)
            rows.append(row)
            if "babalmandab" in voyage["passages"]:
                row = {"origin": origin, "destination": destination, "land_usd": land_usd,
                       "land_days": land_days, "variant": "detour"}
                row.update(leg(o, end, c.CAPE_RESTRICTIONS))
                rows.append(row)

    df = pd.DataFrame(rows)
    df["sea_days"] = df["distance_nm"] / c.SPEED_KNOTS / 24
    df["freight_sea"] = df["distance_nm"] * per_tonne_mile
    return df


if __name__ == "__main__":
    routes = build()
    sql.write("routes", routes)
    print(routes.drop(columns="geometry").round(1).to_string())
