# Fieldwatch — Crop Stress Screening with Sentinel-2

Fieldwatch finds Sentinel-2 Level-2A imagery in the Copernicus Data Space catalogue. Copernicus Sentinel Hub extracts only the selected field and date's requested bands; the Python app downloads those small, clipped rasters and performs cloud masking, index calculations, stress comparisons, statistics, and charts locally. It does not use Google Earth Engine. FastAPI serves the website and API; the interface uses HTML, CSS, JavaScript, and Leaflet.

## Features

- Draw and save a field boundary on the map.
- Create an approximate square field from a place-name search or latitude/longitude and chosen area, while keeping the interactive drawing map.
- Search Copernicus Sentinel-2 scenes by field boundary, date range, and scene cloud cover, then chart mean field NDVI and scene cloud cover by acquisition date.
- Request only field-sized red, near-infrared, red-edge, short-wave infrared, and scene-classification bands as a multi-band GeoTIFF; do not download complete satellite band files.
- Mask cloudy, shadowed, snow, and invalid pixels locally.
- Calculate 20 m NDVI, NDRE, and NDMI; compare NDVI with same-season imagery from prior years and map possible stress pixels.
- Chart each acquisition date's mean indices, scene cloud cover, and valid-pixel coverage, and retain scene and band metadata.
- Switch the NDVI map between individual acquisition dates; review nearby NASA POWER rainfall and temperature clues.
- Record field observations and suspected causes against a saved analysis for later validation.
- Archive full analyses locally, search and reopen their saved charts, maps, metrics, metadata, and field notes without repeating satellite processing; download CSV and PDF reports.

Potential stress remains an NDVI decline relative to a historical seasonal baseline. NDRE and NDMI add red-edge and vegetation-moisture signals to the chart and map; they do not independently diagnose a crop problem. The cause panel combines these signals and regional weather into cautious inspection clues only. Sentinel-2 has no thermal band, so this app does not provide thermal imagery or crop-temperature measurements. For the selected date window, the app processes every available acquisition date returned by the Copernicus catalogue, keeping the least-cloudy overlapping item for duplicate dates. It uses one historical scene per requested baseline year. Longer windows and larger fields require more downloads, storage, and processing time.

Weather clues come from NASA POWER daily point data near the field centroid and summarize the 30 days before each selected image date. This is a coarse regional estimate. The low-rainfall and high-temperature flags are simple screening hints, not causal proof or field-level weather measurements. Field-check entries are saved with the analysis in the local SQLite database; collecting them does not by itself establish model accuracy.

## Set up Copernicus access

Create a Copernicus Data Space account and a Sentinel Hub OAuth client in the Copernicus dashboard's user settings. The project uses OAuth client credentials for the Sentinel Hub Process API, which returns only the requested field area and time window. See the official [authentication guide](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Overview/Authentication.html) and [Process API guide](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Process.html).

1. If `.env` does not exist yet, copy `.env.example` and name the copy `.env` in this folder. If `.env` already exists, keep it and add the next two entries to it.
2. Set `SH_CLIENT_ID` and `SH_CLIENT_SECRET` to the values from your OAuth client.
3. Keep `.env` private. The project ignores it in Git.

Keep the client secret private. Do not paste credentials into chat or commit them to the project. These are Sentinel Hub OAuth credentials, not the older Copernicus S3 keys.

## Run in VS Code on Windows

1. Open the folder containing `app.py`, `requirements.txt`, and `run.py` in VS Code.
2. In **Terminal → New Terminal**, create the environment if this is a fresh project copy, then install the packages:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   If `.venv` already exists, skip the first command.

3. Start the website:

   ```powershell
   .\.venv\Scripts\python.exe run.py
   ```

   The launcher opens a browser tab when this server is ready. It uses port 8000 when available, or the next free port through 8019 if an older server is already using it. Keep the terminal open while using the site; press **Ctrl+C** there to stop it. The terminal prints the exact address to open if the browser does not open automatically.

The first analysis requests field-sized multi-band rasters for each selected acquisition date and baseline scene. Those smaller files are cached in `cache/clipped_scenes` and reused for repeat analyses of the same geometry and date. Existing files in the old `cache/sentinel2` folder are left untouched; this version no longer reads or creates full-band downloads there. Saved analysis results, charts' source observations, metadata, and map layers are stored in `fieldwatch.sqlite3` and `cache/timeline_maps`; reopening a saved result does not contact Copernicus or rerun processing. You can delete `cache/clipped_scenes` to free space, knowing a later analysis will fetch those clipped rasters again. Copernicus still charges/limits processing through account processing units, so very long date ranges or large fields can take longer; start with a small field and short date window.

## Processing method

- Catalogue: Copernicus Data Space STAC API, collection `sentinel-2-l2a`, filtered by the field polygon, dates, and `eo:cloud_cover`.
- Retrieval: Sentinel Hub Process API takes the polygon, one selected acquisition date, and requested bands, then returns a 20 m field-sized GeoTIFF. Repeated requests are cached by field geometry, acquisition, bands, and resolution.
- Input bands: B04 red, B08 near infrared, B05 red edge, B8A narrow near infrared, B11 short-wave infrared, and SCL scene classification. Historical baseline scenes request only B04, B08, and SCL.
- Cloud and invalid-pixel mask: SCL classes 0, 1, 3, 7, 8, 9, 10, and 11 are excluded.
- Indices: NDVI = `(B08 - B04) / (B08 + B04)`; NDRE = `(B8A - B05) / (B8A + B05)`; NDMI = `(B08 - B11) / (B08 + B11)`.
- Baseline: median NDVI from the same seasonal date windows in previous years.
- Potential anomaly: current median NDVI is at least the chosen threshold below the baseline median.
- Field statistics: calculated from valid pixels within the drawn boundary.

The local processor is intended as a project prototype. It does not provide a validated crop-disease diagnosis. A defensible accuracy claim requires independent field observations and validation. Larger areas and longer periods need more storage, bandwidth, and processing capacity.

## Configuration

- `SH_CLIENT_ID`: Copernicus Sentinel Hub OAuth client ID, stored locally in `.env`.
- `SH_CLIENT_SECRET`: matching OAuth client secret, stored locally in `.env`.
- `FIELDWATCH_GEOCODER_URL`: optional Nominatim-compatible place-search endpoint; defaults to OpenStreetMap Nominatim. Searches are user-triggered, cached locally, and limited to one request per second. Place queries are sent to the selected geocoding service; do not enter confidential information.
- `FIELDWATCH_DB`: optional SQLite database path (defaults to `fieldwatch.sqlite3` in this folder).
