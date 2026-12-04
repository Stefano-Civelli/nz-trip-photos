"""Add lat/lon to every place in config/itinerary.json using OpenStreetMap Nominatim.

Usage: python tools/geocode.py            # fill in places that have no coordinates yet
       python tools/geocode.py --report   # just list places still missing coordinates

Results are cached in config/places.json (query -> coordinates) so reruns are free
and you can fix a wrong pin by editing that file by hand. Respects Nominatim's usage
policy: one request per second, identifying User-Agent, results cached.
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITIN = ROOT / "config" / "itinerary.json"
CACHE = ROOT / "config" / "places.json"
UA = "nz-trip-photos/1.0 (personal photo-site build script)"
# Roughly the South Island; keeps generic queries ("dump station ...") from matching elsewhere.
VIEWBOX = "166.0,-40.4,174.6,-47.4"


def search(q: str):
    params = urllib.parse.urlencode({
        "q": q, "format": "jsonv2", "limit": 1, "countrycodes": "nz",
        "viewbox": VIEWBOX, "bounded": 1,
    })
    req = urllib.request.Request(f"https://nominatim.openstreetmap.org/search?{params}", headers={"User-Agent": UA})
    time.sleep(1.1)
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.load(r)
    return res[0] if res else None


def variants(q: str):
    """Progressively looser versions of a query: full, drop leading words, keep the part after commas."""
    yield q
    parts = [p.strip() for p in q.split(",")]
    if len(parts) > 1:
        yield parts[0]
        yield ", ".join(parts[1:])
    words = parts[0].split()
    for i in range(1, len(words) - 1):
        yield " ".join(words[i:])


def main(report_only: bool) -> None:
    itin = json.loads(ITIN.read_text())
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    places = [p for d in itin["days"] for s in d["steps"] for p in s["places"]]
    places += [d["tonight"] for d in itin["days"] if d["tonight"].get("query")]
    missing = []
    for p in places:
        q = p["query"]
        if q not in cache and not report_only:
            for v in variants(q):
                hit = search(v)
                if hit:
                    cache[q] = {"lat": round(float(hit["lat"]), 5), "lon": round(float(hit["lon"]), 5),
                                "matched": v, "osm_name": hit.get("display_name", "")[:120]}
                    print(f"ok    {q!r:60} <- {v!r}")
                    break
            else:
                cache[q] = None
                print(f"MISS  {q!r}")
            CACHE.write_text(json.dumps(cache, indent=2, ensure_ascii=False) + "\n")
        hit = cache.get(q)
        if hit:
            p["lat"], p["lon"] = hit["lat"], hit["lon"]
        else:
            missing.append(q)
    ITIN.write_text(json.dumps(itin, indent=2, ensure_ascii=False) + "\n")
    print(f"{len(places) - len(missing)}/{len(places)} places have coordinates")
    for q in sorted(set(missing)):
        print("  missing:", q)


if __name__ == "__main__":
    main("--report" in sys.argv)
