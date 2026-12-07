# South Island photos

Photos from our Nov 2026 South Island camper trip, shown day by day next to a map of where we were.

- **Originals** live in a Google Drive folder. Add photos there with the Drive app; subfolders name the photographer (`Stefano/`, …).
- **Or a Lightroom shared album**: list its public share link in `config/lightroom.yaml` under the photographer's name, then just add photos to that album in Lightroom. The build uses Lightroom's 2048 px rendition (edits included) and reads time, camera and GPS from the album, so keep metadata and location showing in the link's settings. Lightroom photos have no "Original" download.
- **A GitHub Action** (hourly, on push, or with the *Run workflow* button) pulls new photos from Drive with a read-only service account, makes WebP previews, works out when and where each was taken, commits the results and deploys `site/` to GitHub Pages.
- **The site** (`site/`) is plain HTML/JS: a justified photo grid per day, a Leaflet map that follows the day you're scrolling, and a PhotoSwipe lightbox with a link to the full-size original on Drive.

## Where a photo lands on the map

1. `config/overrides.yaml`: a manual pin for that photo, if there is one.
2. The photo's own GPS (phones).
3. A `periods` entry in `config/overrides.yaml` ("11:00–14:00 on Nov 22 we were actually at X").
4. A phone photo taken within 30 minutes (cameras without GPS).
5. The itinerary: where the plan says we were at that time (`config/itinerary.json`).

Camera clocks matter for 3–5. The build log lists every camera and suggests a setting for `config/cameras.yaml` when a clock looks shifted (e.g. left on Italian time).

## Files

| Path | What |
|---|---|
| `config/itinerary.json` | Days, timed stops and coordinates, extracted from the trip planner. Edit by hand. |
| `config/places.json` | Geocoder cache. Fix a wrong pin here, then run `tools/geocode.py`. |
| `config/routes.json` | Road routes per day (from OSRM, fetched once by `tools/routes.py`). |
| `config/cameras.yaml` | Camera clock settings. |
| `config/overrides.yaml` | Fixes: time ranges spent off-plan, and per-photo position, time, hide. |
| `config/lightroom.yaml` | Lightroom shared albums to pull photos from, by photographer. |
| `build-cache.json` | What has been processed (checksums + EXIF). Generated. |
| `site/p/` | Previews (`<id>-t.webp` thumbnails, `<id>-l.webp` 2048px). Generated. |

## One-time setup

1. Google Cloud: create a project, enable the **Google Drive API**, create a **service account** and a JSON key for it.
2. Share the Drive folder with the service account's email (Viewer) and set the folder to *Anyone with the link: Viewer*, so visitors can download originals.
3. `gh secret set GDRIVE_SA_KEY < key.json`, then delete `key.json`.
4. `gh variable set GDRIVE_FOLDER_ID --body <folder id>`
5. Repo Settings → Pages → Source: **GitHub Actions**.

## Running locally

```sh
uv venv .venv && uv pip install -p .venv -r requirements.txt
.venv/bin/python tools/build.py --local ~/Pictures/nz   # or --drive <id> with GDRIVE_SA_KEY set; add --lightroom for the albums
python3 -m http.server -d site 8000
```
