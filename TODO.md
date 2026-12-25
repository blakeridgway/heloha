# Project Heloha

A unified, multi-radar severe weather analysis and alerting platform for Oklahoma.

---

## Phase 0: Foundation & Setup ✅

- [x] Git repo, `.gitignore`, `README.md`
- [x] Python package (`src/heloha`), ported from Go in December 2026
- [x] FastAPI web server
- [x] `/healthz` endpoint
- [x] `Makefile` with `install`, `run`, `test`, `lint`

---

## Phase 1: Single Radar Ingestion & Display ✅

*Approach changed from AWS S3 → NWS public FTP (`tgftp.nws.noaa.gov`). No credentials required.*

- [x] Fetch latest Level 3 N0Q (Digital Base Reflectivity 0.5°) via HTTP from NWS FTP
- [x] Parse NEXRAD Level 3 files with MetPy
- [x] Web Mercator tile renderer with bilinear interpolation between radials and range bins
- [x] In-memory tile cache, keyed by the scans drawn so it never needs invalidating
- [x] Leaflet.js frontend centered on Oklahoma, OpenStreetMap basemap darkened with CSS
- [x] HUD with site label, scan time, UTC + CDT live clock
- [x] dBZ color legend
- [x] 20 dBZ minimum threshold + removal of echoes that are both tiny (< 5 km²) and weak (< 40 dBZ)

---

## Phase 2: Multi-Radar Fusion ✅

*Nearest-radar compositing done per-pixel at tile render time — no pre-built mosaic grid needed.*

- [x] 15 NEXRAD sites (OK, TX, KS, AR, MO, LA) ingested concurrently every 2 minutes
- [x] Per-site, per-product ring buffer (12 frames of history)
- [x] Composite tile endpoint: nearest radar per pixel within 230 km range
- [x] NWS active alerts overlay, including watches and others issued by zone
- [x] Range rings (100 / 200 km) and site markers with tooltips on all 15 sites
- [x] Loop animation: scrubber + play/pause, 500 ms/frame, builds up to 12 frames (~24 min)
- [x] REFL / VEL product toggle (velocity is `DS.p99v0` on the NWS server)
- [x] Loop frames matched by scan time; radars silent for 20 min dropped from the picture
- [x] Leaflet scale bar

---

## Phase 3: Advanced Analysis & Alerting

*Goal: Find the "so what?" — identify, track, and score dangerous storms.*

- [ ] **Storm Cell Identification (`heloha/analysis/segmentation.py`)**
  - [ ] Flood-fill or connected-components blob detection on composite reflectivity
  - [ ] Output: list of `StormCell` objects with bounding polygon, centroid, max dBZ
- [ ] **Storm Tracking (`heloha/analysis/tracking.py`)**
  - [ ] Frame-to-frame centroid correlation to assign persistent `TrackID`
  - [ ] Store per-track history: location, time, intensity, motion vector
- [ ] **Velocity Source**
  - [x] Level 3 base velocity from the NWS server
  - [ ] Super-resolution reflectivity and velocity (`DS.00n0b`, `DS.00n0g`; MetPy reads both)
  - [ ] ZDR and CC (`DS.159x0`, `DS.161c0`)
  - [ ] Level 2, if needed: the `unidata-nexrad-level2` S3 bucket allows anonymous access
- [ ] **NWS's own detections**, to use or to check ours against: tornado signatures (`DS.61tvs`),
  storm tracks (`DS.58sti`), hail (`DS.p59hi`), mesocyclones (`DS.141md`)
- [ ] **Signature Detection (`heloha/analysis/signatures.py`)**
  - [ ] TVS detector: strong inbound/outbound velocity couplet within a cell
  - [ ] Hail core detector: dBZ > 55 co-located with low CC and near-zero ZDR
- [ ] **Threat Engine (`heloha/analysis/threats.py`)**
  - [ ] `Threat` struct: TrackID, type, severity, predicted path GeoJSON
  - [ ] Rules engine: TVS + intensity threshold → tornado threat object
  - [ ] Extrapolate predicted path from recent motion vector

---

## Phase 4: Frontend Refinement

*Goal: Make the analysis actionable in the UI.*

- [ ] Storm list sidebar (HTMX, refreshes every 15 s)
- [ ] Storm detail panel on click (centroid, max dBZ, motion, TVS flag)
- [ ] Map overlay: GeoJSON storm polygons + predicted track line
- [ ] Pan/zoom to selected storm on sidebar click
- [ ] Address search bar with geocoding → drop pin on map
- [ ] Opacity slider for radar overlay
- [ ] Mobile-responsive layout

---

## Phase 5: SRE & Productionization

- [ ] `Dockerfile`
- [x] Tests and lint in CI (GitHub Actions)
- [ ] `docker-compose.yml` with Prometheus scraping `/metrics`
- [ ] Prometheus metrics: `radar_files_processed_total`, `data_latency_seconds`, `active_threats_gauge`
- [ ] Readiness probe: fail if no radar data ingested in last 10 min
- [ ] Alertmanager rules: `RadarFeedDown`, `HighProcessingLatency`, `AppDown`
- [ ] Config file (`config.yaml` or env vars) for site list, thresholds, ports

---

## Backlog / Future Ideas

- [ ] Oklahoma Mesonet integration (ground-level wind, pressure, temp)
- [ ] Database persistence for storm tracks (TimescaleDB or PostGIS)
- [ ] WebSocket push notifications for threats near a user's location
- [ ] ML model trained on historical radar + confirmed tornado reports
- [ ] Animate warning polygon borders (pulsing CSS) for active tornado warnings
- [ ] Multi-tilt display (0.5°, 1.5°, 2.5°) — currently fixed at 0.5°
