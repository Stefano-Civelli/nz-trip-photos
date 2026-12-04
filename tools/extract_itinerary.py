"""One-off: turn the trip-planning page into config/itinerary.json.

Usage: python tools/extract_itinerary.py path/to/index.html

Pulls, for each day: date, title, where we slept, and the timed plan steps with
the places they link to. Coordinates are added afterwards by geocode.py.
The output is meant to be hand-edited later (fix times, add stops, etc.).
"""
import html
import json
import re
import sys
import urllib.parse
from pathlib import Path

YEAR = 2026
MONTHS = {"Nov": 11, "Dec": 12}
OUT = Path(__file__).resolve().parent.parent / "config" / "itinerary.json"


def text(fragment: str) -> str:
    fragment = re.sub(r"<svg.*?</svg>", "", fragment, flags=re.S)
    fragment = re.sub(r"<span class=\"(drv|sign|new)\">.*?</span>", "", fragment, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", fragment))).strip()


def queries(fragment: str) -> list[dict]:
    out = []
    for href, label in re.findall(r'<a class="pl" href="([^"]+)"[^>]*>(.*?)</a>', fragment, flags=re.S):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(href)).query).get("query", [""])[0]
        out.append({"name": text(label), "query": q})
    return out


# Rough clock times for plan steps that only have a label.
LABEL_TIMES = {"Morning": "09:00", "Afternoon": "14:30", "Evening": "19:00", "Night": "20:30"}

# Places the page mentions only in prose; added so photos from those hours land right.
# (day id, step time) -> list of geocoder queries
EXTRA_PLACES = {
    ("nov23", "12:00"): ["Wilmot Pass", "Doubtful Sound"],
    ("nov23", "14:30"): ["Doubtful Sound"],
    ("nov23", "20:30"): ["Doubtful Sound"],
    ("nov24", "12:00"): ["Manapouri"],
    ("nov25", "06:00"): ["Roys Peak Track"],
    ("nov25", "08:45"): ["Roys Peak"],
    ("nov27", "23:00"): ["White Horse Hill Campground, Aoraki Mount Cook"],
    ("nov26", "23:00"): ["White Horse Hill Campground, Aoraki Mount Cook"],
}

# Days whose first plan time is already afternoon (the page omits am/pm).
AFTERNOON_START = {"nov18"}


def parse_times(raw_times: list[str], afternoon_start: bool = False) -> list[str]:
    """Plan times are 12-hour without am/pm; they only go forward within a day."""
    result, prev = [], (12 * 60 if afternoon_start else -1)
    for t in raw_times:
        m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
        if not m or (m[2] is None and m[3] is None):
            result.append(LABEL_TIMES.get(t.strip()))
            continue
        h, mins = int(m[1]), int(m[2] or 0)
        if m[3]:
            minutes = (h % 12 + (12 if m[3] == "pm" else 0)) * 60 + mins
        else:
            minutes = (h if h == 12 else h % 12) * 60 + mins
            while minutes < prev:
                minutes += 12 * 60
        prev = minutes
        result.append(f"{minutes // 60:02d}:{minutes % 60:02d}")
    return result


def main(src: str) -> None:
    page = Path(src).read_text()
    sections = re.findall(r'<section class="day" id="(\w+)".*?</section>', page, flags=re.S)
    bodies = re.split(r'<section class="day" id="\w+"', page)[1:]
    days = []
    for sid, body in zip(sections, bodies):
        body = body.split("</section>")[0]
        d = re.search(r'<span class="n">(\d+)(?:–(\d+))?</span><span class="m">(\w+)', body)
        title = text(re.search(r"<h2[^>]*>(.*?)</h2>", body, flags=re.S)[1])
        tonight = re.search(r'<div class="tonight[^"]*">(.*?)</div>', body, flags=re.S)
        town = re.search(r'<span class="town">(.*?)</span>', tonight[1]) if tonight else None
        tl = re.search(r'<ol class="tl">(.*?)</ol>', body, flags=re.S)
        items = re.findall(r"<li([^>]*)><time>(.*?)</time><div>(.*?)</div></li>", tl[1], flags=re.S) if tl else []
        times = parse_times([t for _, t, _ in items], sid in AFTERNOON_START)
        steps = []
        for (attrs, raw_t, content), t in zip(items, times):
            steps.append({
                "time": t,
                "label": raw_t if t is None else None,
                "drive": "drive" in attrs,
                "text": text(content),
                "places": queries(content),
            })
        tonight_q = queries(tonight[1])[0]["query"] if tonight and queries(tonight[1]) else None
        for s in steps:
            # "To Te Anau via Kingston" links the destination first; visit order puts it last.
            if s["drive"] and len(s["places"]) > 1 and s["places"][0]["query"] == tonight_q:
                s["places"].append(s["places"].pop(0))
            for q in EXTRA_PLACES.get((sid, s["time"]), []):
                s["places"].append({"name": q.split(",")[0], "query": q})
            if s["label"] is None:
                del s["label"]
        days.append({
            "id": sid,
            "date": f"{YEAR}-{MONTHS[d[3]]:02d}-{int(d[1]):02d}",
            **({"end_date": f"{YEAR}-{MONTHS[d[3]]:02d}-{int(d[2]):02d}"} if d[2] else {}),
            "title": title,
            "tonight": {"name": text(town[1]) if town else None,
                        "query": queries(tonight[1])[0]["query"] if tonight and queries(tonight[1])
                        else f"{text(town[1])}, New Zealand"},
            "steps": steps,
        })
    OUT.write_text(json.dumps({"timezone": "Pacific/Auckland", "days": days}, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT} with {len(days)} days, {sum(len(d['steps']) for d in days)} steps")


if __name__ == "__main__":
    main(sys.argv[1])
