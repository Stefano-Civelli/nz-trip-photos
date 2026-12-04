"""Fetch road-following routes for each day from the public OSRM router -> config/routes.json.

Usage: python tools/routes.py

Run once (routes don't change). Each day's waypoints are: last night's stop, the day's stops in
time order, tonight's stop. Days on the water (Doubtful Sound) keep straight lines.
"""
import json
import math
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITIN = ROOT / "config" / "itinerary.json"
OUT = ROOT / "config" / "routes.json"
UA = "nz-trip-photos/1.0 (personal photo-site build script)"
SKIP = {"nov23"}  # boat + coach over Wilmot Pass: OSRM can't route it


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def simplify(pts, tol_km=0.15):
    """Drop points closer than tol to the previous kept point; enough for a 2-3px line on screen."""
    out = [pts[0]]
    for p in pts[1:-1]:
        if km(out[-1], p) >= tol_km:
            out.append(p)
    out.append(pts[-1])
    return out


def main():
    itin = json.loads(ITIN.read_text())
    routes = {}
    prev_night = None
    for day in itin["days"]:
        wps = [prev_night] if prev_night else []
        for s in day["steps"]:
            wps += [[p["lat"], p["lon"]] for p in s["places"] if "lat" in p]
        n = day["tonight"]
        if "lat" in n:
            wps.append([n["lat"], n["lon"]])
            prev_night = [n["lat"], n["lon"]]
        dedup = [wps[0]] if wps else []
        for w in wps[1:]:
            if km(dedup[-1], w) > 0.5:
                dedup.append(w)
        if len(dedup) < 2:
            continue
        if day["id"] in SKIP:
            routes[day["id"]] = dedup
            print(f"{day['id']}: straight ({len(dedup)} pts)")
            continue
        coords = ";".join(f"{lon},{lat}" for lat, lon in dedup)
        url = f"https://router.project-osrm.org/route/v1/driving/{coords}?overview=full&geometries=geojson"
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.load(r)
        time.sleep(1.5)
        if res.get("code") != "Ok":
            print(f"{day['id']}: OSRM said {res.get('code')}, keeping straight lines")
            routes[day["id"]] = dedup
            continue
        line = [[round(lat, 5), round(lon, 5)] for lon, lat in res["routes"][0]["geometry"]["coordinates"]]
        routes[day["id"]] = simplify(line)
        print(f"{day['id']}: {res['routes'][0]['distance'] / 1000:.0f} km, {len(routes[day['id']])} pts")
    OUT.write_text(json.dumps(routes, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
