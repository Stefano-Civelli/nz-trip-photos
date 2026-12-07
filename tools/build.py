"""Build the photo site's data: previews + site/data/photos.json.

    python tools/build.py --drive FOLDER_ID       # CI: service-account key in $GDRIVE_SA_KEY (JSON text)
    python tools/build.py --local path/to/photos  # local testing without Drive

Two phases:
  1. Ingest (slow, incremental): for every image not yet processed (or whose checksum changed),
     download it, write a thumbnail + a large WebP preview, and record its EXIF in build-cache.json.
     Images that disappeared from the source are dropped.
  2. Place (fast, every run): turn camera clocks into NZ time (config/cameras.yaml), find each
     photo's location (manual override > own GPS > a phone photo taken around the same time >
     the itinerary), and write site/data/photos.json + site/data/trip.json.
"""
from __future__ import annotations

import argparse
import base64
import bisect
import hashlib
import io
import json
import math
import os
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from PIL import Image, ImageCms, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:  # HEIC support is optional for local runs
    pass

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
PREVIEWS = SITE / "p"
CACHE_FILE = ROOT / "build-cache.json"
CONFIG = ROOT / "config"
NZ = ZoneInfo("Pacific/Auckland")

THUMB_EDGE, THUMB_Q = 640, 72  # grid tiles; ~40-70 KB
LARGE_EDGE, LARGE_Q = 2048, 80  # lightbox; ~300-600 KB
WORKERS = 4                     # photos processed in parallel (GitHub runners have 4 cores)
IMAGE_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".webp", ".tif", ".tiff"}
DAY_STARTS_AT = 4  # photos before 4am belong to the previous day (stargazing!)
NEARBY_MINUTES = 30  # how close in time a GPS photo must be to lend its position


# ---------------------------------------------------------------- sources

class LocalSource:
    def __init__(self, folder: str):
        self.folder = Path(folder).expanduser().resolve()

    def list(self):
        for p in sorted(self.folder.rglob("*")):
            if p.is_file() and p.suffix.lower() in IMAGE_EXT:
                rel = p.relative_to(self.folder).as_posix()
                yield {"key": f"local:{rel}", "name": p.name, "folder": p.parent.relative_to(self.folder).as_posix(),
                       "checksum": f"{p.stat().st_size}-{int(p.stat().st_mtime)}", "size": p.stat().st_size,
                       "original": None, "_path": p}

    def read(self, item) -> bytes:
        return item["_path"].read_bytes()


class DriveSource:
    API = "https://www.googleapis.com/drive/v3/files"

    def __init__(self, folder_id: str):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account

        raw = os.environ.get("GDRIVE_SA_KEY") or sys.exit("GDRIVE_SA_KEY is not set")
        info = json.loads(Path(raw).read_text() if not raw.lstrip().startswith("{") else raw)
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive.readonly"])
        self.http = AuthorizedSession(creds)
        self.root = folder_id
        r = self.http.get(f"{self.API}/{folder_id}", params={"fields": "name, mimeType", "supportsAllDrives": True})
        if r.status_code == 404:
            sys.exit(f"Drive folder {folder_id} is not visible to {info['client_email']}. "
                     "Share the folder with that address (Viewer).")
        r.raise_for_status()
        print(f"Drive folder: {r.json()['name']!r} (as {info['client_email']})")

    def _children(self, folder_id):
        token = None
        while True:
            r = self.http.get(self.API, params={
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken, files(id, name, mimeType, md5Checksum, size)",
                "pageSize": 1000, "pageToken": token,
                "supportsAllDrives": True, "includeItemsFromAllDrives": True,
            })
            r.raise_for_status()
            data = r.json()
            yield from data["files"]
            token = data.get("nextPageToken")
            if not token:
                return

    def list(self, folder_id=None, path=""):
        for f in self._children(folder_id or self.root):
            if f["mimeType"] == "application/vnd.google-apps.folder":
                yield from self.list(f["id"], f"{path}{f['name']}/")
            elif Path(f["name"]).suffix.lower() in IMAGE_EXT:
                yield {"key": f"drive:{f['id']}", "name": f["name"], "folder": path.rstrip("/"),
                       "checksum": f.get("md5Checksum", ""), "size": int(f.get("size", 0)),
                       "original": f"https://drive.google.com/uc?export=download&id={f['id']}",
                       "_id": f["id"]}
            else:
                print(f"  skip (not a photo): {path}{f['name']}")

    def read(self, item) -> bytes:
        r = self.http.get(f"{self.API}/{item['_id']}", params={"alt": "media", "supportsAllDrives": True})
        r.raise_for_status()
        return r.content


# ---------------------------------------------------------------- ingest

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _gps(gps: dict):
    def deg(vals, ref):
        if not vals:
            return None
        d, m, s = (_num(x) for x in vals)
        if d is None:
            return None
        v = d + (m or 0) / 60 + (s or 0) / 3600
        return -v if ref in ("S", "W") else v

    lat, lon = deg(gps.get(2), gps.get(1)), deg(gps.get(4), gps.get(3))
    if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
        return None
    return [round(lat, 6), round(lon, 6)]


def read_exif(img: Image.Image) -> dict:
    exif = img.getexif()
    sub = exif.get_ifd(0x8769)
    gps = exif.get_ifd(0x8825)
    s = lambda v: str(v).strip("\x00 ").strip() if v else None
    make, model = s(exif.get(0x010F)), s(exif.get(0x0110))
    if make and model and model.lower().startswith(make.split()[0].lower()):
        make = None  # "Canon" + "Canon EOS R6" -> "Canon EOS R6"
    return {
        "taken": s(sub.get(0x9003) or exif.get(0x0132)),  # "YYYY:MM:DD HH:MM:SS", camera clock
        "offset": s(sub.get(0x9011)),  # "+13:00" when the device knows its timezone (phones)
        "camera": " ".join(x for x in (make, model) if x) or "unknown",
        "serial": s(sub.get(0xA431)),
        "lens": s(sub.get(0xA434)),
        "f": _num(sub.get(0x829D)),
        "exposure": _num(sub.get(0x829A)),
        "iso": _num(sub.get(0x8827)),
        "focal": _num(sub.get(0x920A)),
        "gps": _gps(gps),
    }


SRGB = ImageCms.createProfile("sRGB")


def to_srgb(img: Image.Image) -> Image.Image:
    """Previews are saved without a colour profile, so browsers read them as sRGB. Convert wide-gamut
    photos (Display P3 from iPhones and Lightroom renditions) first, or they look washed out."""
    icc = img.info.get("icc_profile")
    if icc:
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            if "srgb" not in ImageCms.getProfileDescription(src).lower():
                return ImageCms.profileToProfile(img, src, SRGB, outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError):
            pass  # unreadable profile: fall back to the pixels as they are
    return img.convert("RGB")


def make_previews(data: bytes, pid: str) -> dict:
    img = Image.open(io.BytesIO(data))
    meta = read_exif(img)
    img = to_srgb(ImageOps.exif_transpose(img))
    w, h = img.size
    PREVIEWS.mkdir(parents=True, exist_ok=True)
    for name, edge, q in (("l", LARGE_EDGE, LARGE_Q), ("t", THUMB_EDGE, THUMB_Q)):
        out = img.copy()
        out.thumbnail((edge, edge), Image.LANCZOS)
        out.save(PREVIEWS / f"{pid}-{name}.webp", "WEBP", quality=q, method=6)
        if name == "l":
            large_size = out.size
    tiny = img.copy()
    tiny.thumbnail((20, 20))
    buf = io.BytesIO()
    tiny.save(buf, "WEBP", quality=40)
    meta.update(w=w, h=h, lw=large_size[0], lh=large_size[1],
                ph="data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode())
    return meta


def ingest(source, cache: dict) -> dict:
    items = list(source.list())
    seen = set()
    # A file uploaded again (or moved between folders) gets a new Drive ID but keeps its checksum:
    # reuse its previews instead of downloading it again.
    keys = {it["key"] for it in items}
    gone = {v["checksum"]: k for k, v in cache.items() if k not in keys and v.get("checksum")}
    for it in items:
        old = gone.pop(it["checksum"], None) if it["key"] not in cache and it["checksum"] else None
        if old:
            cache[it["key"]] = {**cache.pop(old), "name": it["name"], "folder": it["folder"],
                                "size": it["size"], "original": it["original"]}
    todo = [it for it in items if cache.get(it["key"], {}).get("checksum") != it["checksum"]]
    print(f"source: {len(items)} photos, {len(todo)} new or changed", flush=True)

    def work(it):
        pid = hashlib.sha1(it["key"].encode()).hexdigest()[:12]
        return pid, make_previews(source.read(it), pid)

    # Download and encode a few at a time: Drive I/O and Pillow's resize/encode both release the GIL.
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(work, it): it for it in todo}
        for i, fut in enumerate(as_completed(futures), 1):
            it = futures[fut]
            try:
                pid, meta = fut.result()
            except Exception as e:  # one bad file must not kill the build
                print(f"  [{i}/{len(todo)}] {it['folder']}/{it['name']}  ! failed: {e}", flush=True)
                continue
            print(f"  [{i}/{len(todo)}] {it['folder']}/{it['name']}", flush=True)
            cache[it["key"]] = {"id": pid, "name": it["name"], "folder": it["folder"], "checksum": it["checksum"],
                                "size": it["size"], "original": it["original"], **meta}
    for it in items:
        seen.add(it["key"])
    for key in [k for k in cache if k not in seen]:
        pid = cache.pop(key)["id"]
        for name in ("l", "t"):
            (PREVIEWS / f"{pid}-{name}.webp").unlink(missing_ok=True)
        print(f"  removed {key}")
    return cache


# ---------------------------------------------------------------- time

def parse_offset(s: str):
    sign = -1 if s.startswith("-") else 1
    hh, mm = s.lstrip("+-").split(":")[:2]
    return timezone(sign * timedelta(hours=int(hh), minutes=int(mm)))


def clock_tz(spec: str):
    return parse_offset(spec) if spec and spec[0] in "+-" else ZoneInfo(spec or "Pacific/Auckland")


def camera_key(meta: dict) -> str:
    return meta["camera"]


def person_of(meta: dict) -> str:
    return (meta.get("folder") or "").split("/")[0]


def clock_for(meta: dict, clocks: dict):
    """Which timezone a photo's clock was on, plus a fixed correction and where the setting came from.
    Order: an explicit camera entry > the device's own timezone tag (phones) > the person's entry > NZ."""
    cam = clocks["cameras"].get(camera_key(meta)) or {}
    if cam.get("clock"):
        return clock_tz(cam["clock"]), cam.get("adjust_minutes", 0), f"camera setting {cam['clock']}"
    if meta.get("offset"):
        return parse_offset(meta["offset"]), cam.get("adjust_minutes", 0), "device timezone"
    who = person_of(meta).lower()
    per = next((v for k, v in clocks["people"].items() if k.lower() == who), None) or {}
    if per.get("clock"):
        return clock_tz(per["clock"]), per.get("adjust_minutes", 0), f"{person_of(meta)}'s setting {per['clock']}"
    return NZ, cam.get("adjust_minutes", 0), "default Pacific/Auckland"


def nz_time(meta: dict, clocks: dict):
    """Return the NZ local time a photo was taken, or None."""
    if not meta.get("taken"):
        return None
    try:
        naive = datetime.strptime(meta["taken"][:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    tz, adjust, _ = clock_for(meta, clocks)
    return naive.replace(tzinfo=tz).astimezone(NZ) + timedelta(minutes=adjust)


def suggest_clocks(photos, trip_days, clocks):
    """For each person's camera, check that the clock setting puts its photos (a) at plausible hours on
    trip days and (b) next to phone photos, whose clocks are reliable. Suggests a fix when it doesn't."""
    groups = defaultdict(list)
    for p in photos:
        if p["meta"].get("taken"):
            groups[(person_of(p["meta"]), camera_key(p["meta"]))].append(p)
    reliable = sorted(p["t"] for p in photos if p["t"] and p["meta"].get("offset"))
    first, last = trip_days[0], trip_days[-1]
    near = timedelta(minutes=15)

    def naive(m):
        return datetime.strptime(m["taken"][:19], "%Y:%m:%d %H:%M:%S")

    def score(times):
        plausible = paired = 0
        for t in times:
            plausible += first <= trip_day(t) <= last and 5 <= t.hour <= 23
            i = bisect.bisect_left(reliable, t - near)
            paired += i < len(reliable) and reliable[i] <= t + near
        return plausible / len(times), paired / len(times)

    print("\ncamera clocks:")
    for (who, cam), ps in sorted(groups.items()):
        _, _, source = clock_for(ps[0]["meta"], clocks)
        label = f"{who or '(no folder)'} / {cam}: {len(ps)} photos"
        if source == "device timezone":
            print(f"  {label}, device records its timezone")
            continue
        cur = score([p["t"] for p in ps if p["t"]] or [datetime.min.replace(tzinfo=NZ)])
        cands = {h: score([naive(p["meta"]).replace(tzinfo=timezone(timedelta(hours=h))).astimezone(NZ) for p in ps])
                 for h in range(-12, 15)}
        best = max(cands, key=lambda h: (cands[h][1] + cands[h][0], -abs(h - 13)))
        print(f"  {label}, using {source}: {cur[0]:.0%} at plausible trip times, "
              f"{cur[1]:.0%} within 15 min of a phone photo")
        b = cands[best]
        if sum(b) > sum(cur) + 0.15:
            print(f"    -> clock looks set to UTC{best:+d} ({b[0]:.0%} plausible, {b[1]:.0%} next to phone photos). "
                  f"Add to config/cameras.yaml under cameras:\n         \"{cam}\": {{clock: \"{best:+03d}:00\"}}")


# ---------------------------------------------------------------- place

def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def trip_day(t: datetime):
    return (t - timedelta(hours=DAY_STARTS_AT)).date()


def build_anchors(itin):
    """Per day: a time-ordered list of (datetime, [lat, lon], place name) the plan says we were at."""
    anchors = {}
    prev_night = None
    for day in itin["days"]:
        d = datetime.fromisoformat(day["date"]).date()
        pts = []
        if prev_night:
            pts.append((datetime.combine(d, datetime.min.time(), NZ), prev_night[0], prev_night[1]))
        steps = [s for s in day["steps"] if s.get("time")]
        for i, s in enumerate(steps):
            places = [p for p in s["places"] if "lat" in p]
            if not places:
                continue
            start = datetime.combine(d, datetime.strptime(s["time"], "%H:%M").time(), NZ)
            nxt = steps[i + 1]["time"] if i + 1 < len(steps) else None
            end = datetime.combine(d, datetime.strptime(nxt, "%H:%M").time(), NZ) if nxt else start + timedelta(hours=1)
            span = (end - start) / len(places)
            for j, p in enumerate(places):
                pts.append((start + span * j, [p["lat"], p["lon"]], p["name"]))
        n = day["tonight"]
        if "lat" in n:
            night = ([n["lat"], n["lon"]], n["name"])
            pts.append((datetime.combine(d, datetime.max.time(), NZ), *night))
            prev_night = night
        anchors[day["id"]] = sorted(pts, key=lambda x: x[0])
    return anchors


def day_for(t, itin):
    d = trip_day(t)
    for day in itin["days"]:
        start = datetime.fromisoformat(day["date"]).date()
        end = datetime.fromisoformat(day.get("end_date", day["date"])).date()
        if start <= d <= end:
            return day
    return None


def nearest_anchor(t, pts):
    """The plan anchor that best explains time t: the stop we were at, or the closer end of a drive."""
    times = [p[0] for p in pts]
    i = bisect.bisect_right(times, t) - 1
    if i < 0:
        return pts[0]
    if i + 1 < len(pts) and (pts[i + 1][0] - t) < (t - pts[i][0]) / 2:
        return pts[i + 1]  # well on the way to the next stop
    return pts[i]


def resolve_periods(periods, itin):
    """overrides.yaml `periods`: [{from, to, place, lat?, lon?}]. Without lat/lon, `place` must name an
    itinerary stop (or a query in config/places.json)."""
    known = {}
    for d in itin["days"]:
        for p in [pl for s in d["steps"] for pl in s["places"]] + [d["tonight"]]:
            if "lat" in p:
                for k in (p.get("name"), p.get("query")):
                    if k:
                        known[k.lower()] = [p["lat"], p["lon"]]
    out = []
    for x in periods or []:
        pos = [x["lat"], x["lon"]] if "lat" in x and "lon" in x else known.get(str(x.get("place", "")).lower())
        if not pos:
            print(f"  ! period {x} has no lat/lon and its place isn't an itinerary stop; ignored")
            continue
        out.append((datetime.fromisoformat(str(x["from"])).replace(tzinfo=NZ),
                    datetime.fromisoformat(str(x["to"])).replace(tzinfo=NZ), pos, x.get("place")))
    return out


def place_photos(photos, itin, overrides, periods=()):
    anchors = build_anchors(itin)
    gps_track = sorted((p["t"], p["meta"]["gps"]) for p in photos if p["t"] and p["meta"].get("gps"))
    gps_times = [g[0] for g in gps_track]
    all_anchor_pts = [a for pts in anchors.values() for a in pts]

    def label_for(pos):
        best = min(all_anchor_pts, key=lambda a: km(pos, a[1]), default=None)
        return best[2] if best and km(pos, best[1]) < 15 else None

    for p in photos:
        o = overrides.get(p["meta"]["name"], {})
        t = p["t"]
        day = day_for(t, itin) if t else None
        p["day"] = day["id"] if day else None
        if "lat" in o and "lon" in o:
            p["pos"], p["loc"], p["place"] = [o["lat"], o["lon"]], "manual", o.get("place") or label_for([o["lat"], o["lon"]])
            continue
        if p["meta"].get("gps"):
            p["pos"], p["loc"], p["place"] = p["meta"]["gps"], "gps", label_for(p["meta"]["gps"])
            continue
        per = next((x for x in periods if t and x[0] <= t <= x[1]), None)
        if per:
            p["pos"], p["loc"], p["place"] = per[2], "manual", per[3] or label_for(per[2])
            continue
        if t and gps_track:
            i = bisect.bisect_left(gps_times, t)
            before = gps_track[i - 1] if i > 0 else None
            after = gps_track[i] if i < len(gps_track) else None
            lim = timedelta(minutes=NEARBY_MINUTES)
            if before and after and t - before[0] <= lim and after[0] - t <= lim:
                span = (after[0] - before[0]).total_seconds() or 1
                f = (t - before[0]).total_seconds() / span
                pos = [before[1][k] + (after[1][k] - before[1][k]) * f for k in (0, 1)]
                if km(before[1], after[1]) < 20:  # don't interpolate across a long drive
                    p["pos"], p["loc"], p["place"] = pos, "nearby", label_for(pos)
                    continue
            close = [g for g in (before, after) if g and abs(g[0] - t) <= lim]
            if close:
                g = min(close, key=lambda g: abs(g[0] - t))
                p["pos"], p["loc"], p["place"] = g[1], "nearby", label_for(g[1])
                continue
        if day and anchors.get(day["id"]):
            a = nearest_anchor(t, anchors[day["id"]])
            p["pos"], p["loc"], p["place"] = a[1], "plan", a[2]
            continue
        p["pos"], p["loc"], p["place"] = None, None, None


# ---------------------------------------------------------------- output

def load_yaml(name):
    f = CONFIG / name
    return (yaml.safe_load(f.read_text()) or {}) if f.exists() else {}


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--drive", metavar="FOLDER_ID")
    src.add_argument("--local", metavar="DIR")
    args = ap.parse_args()

    cache = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}
    if args.drive or args.local:
        source = DriveSource(args.drive) if args.drive else LocalSource(args.local)
        cache = ingest(source, cache)
        CACHE_FILE.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n")
    else:
        print("no source given: re-placing cached photos only")

    itin = json.loads((CONFIG / "itinerary.json").read_text())
    clock_cfg = load_yaml("cameras.yaml")
    clocks = {"cameras": clock_cfg.get("cameras") or {}, "people": clock_cfg.get("people") or {}}
    ov = load_yaml("overrides.yaml")
    overrides = ov.get("photos") or {}
    periods = resolve_periods(ov.get("periods"), itin)

    photos = []
    for meta in cache.values():
        o = overrides.get(meta["name"], {})
        if o.get("hide"):
            continue
        t = (datetime.fromisoformat(o["time"]).replace(tzinfo=NZ) if o.get("time") else nz_time(meta, clocks))
        photos.append({"meta": meta, "t": t})
    trip_days = [datetime.fromisoformat(d["date"]).date() for d in itin["days"]]
    suggest_clocks(photos, trip_days, clocks)
    place_photos(photos, itin, overrides, periods)

    photos.sort(key=lambda p: (p["t"] is None, p["t"] or datetime.min.replace(tzinfo=NZ), p["meta"]["name"]))
    out = []
    for p in photos:
        m = p["meta"]
        out.append({k: v for k, v in {
            "id": m["id"], "name": m["name"], "by": m["folder"].split("/")[0] or None,
            "t": p["t"].isoformat(timespec="seconds") if p["t"] else None,
            "day": p["day"], "pos": [round(x, 5) for x in p["pos"]] if p["pos"] else None,
            "loc": p["loc"], "place": p["place"],
            "w": m["lw"], "h": m["lh"], "ow": m["w"], "oh": m["h"], "ph": m["ph"],
            "cam": m["camera"] if m["camera"] != "unknown" else None,
            "exif": {k: m[k] for k in ("lens", "f", "exposure", "iso", "focal") if m.get(k)} or None,
            "orig": m["original"], "size": m["size"],
        }.items() if v is not None})

    (SITE / "data").mkdir(parents=True, exist_ok=True)
    (SITE / "data" / "photos.json").write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
    write_trip(itin)

    stats = Counter(p.get("loc") or "none" for p in out)
    per_day = Counter(p.get("day") or "outside trip" for p in out)
    print(f"\n{len(out)} photos  | location: " + ", ".join(f"{k} {v}" for k, v in stats.most_common()))
    print("per day: " + ", ".join(f"{k} {v}" for k, v in sorted(per_day.items(), key=lambda x: str(x[0]))))


def write_trip(itin):
    """The slice of the itinerary the frontend needs: day titles, stops and the route."""
    routes = json.loads((CONFIG / "routes.json").read_text()) if (CONFIG / "routes.json").exists() else {}
    days = []
    for d in itin["days"]:
        stops, seen = [], set()
        for s in d["steps"]:
            for p in s["places"]:
                if "lat" in p and p["name"] not in seen:
                    seen.add(p["name"])
                    stops.append({"name": p["name"], "pos": [p["lat"], p["lon"]], "time": s.get("time")})
        days.append({"id": d["id"], "date": d["date"], "end_date": d.get("end_date"), "title": d["title"], "tonight": d["tonight"].get("name"),
                     "stops": stops, "route": routes.get(d["id"])})
    (SITE / "data" / "trip.json").write_text(json.dumps({"days": days}, separators=(",", ":"), ensure_ascii=False))


if __name__ == "__main__":
    main()
