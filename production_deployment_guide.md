# Production Deployment Guide: Unified Rail & Road Routing Engine

This guide provides step-by-step instructions to deploy the **Unified Rail & Road Map-Matching and Dijkstra Routing Engine** as a production-grade Web API service. 

---

## 1. System Architecture

The engine uses a high-performance, stateless FastAPI web server that talks to a PostGIS-enabled PostgreSQL instance containing optimized spatial indices.

```
                  ┌───────────────────────────────┐
                  │      Client Applications      │
                  │   (Rail GPS / Road GPS Logs)  │
                  └───────────────┬───────────────┘
                                  │
                              (HTTP GET)
                                  │
                                  ▼
                  ┌───────────────────────────────┐
                  │    FastAPI Gateway Server     │
                  │  (Port 8000, multi-worker Uvicorn)
                  └──────┬─────────────────┬──────┘
                         │                 │
                (Road Tracking)      (Rail Tracking)
                         ▼                 ▼
                [road_tracker.py]    [railway_tracker.py]
                         │                 │
                         └────────┬────────┘
                                  │
                             (SQL Queries)
                                  │
                                  ▼
                  ┌───────────────────────────────┐
                  │  PostgreSQL 17 / PostGIS 3.6  │
                  │  DB: senseldb / railway_gps   │
                  │  - railway_lines (Spatial)    │
                  │  - road_lines    (Spatial)    │
                  └───────────────────────────────┘
```

---

## 2. Production Database Setup & Migration

To keep the database fast, light, and easy to maintain, we isolate rail and road geometries into indexed, high-speed tables (`railway_lines` and `road_lines`). This completely avoids full-table spatial scans on the massive raw `planet_osm_line` table (5M+ rows).

### A. Railway Track Table Setup (Entire India)
If your production DB already has the rail lines, verify the indexes. If migrating from local:
1. **Dump local table:**
   ```bash
   pg_dump -h localhost -p 5432 -U postgres -d railway_gps -t railway_lines > railway_lines.sql
   ```
2. **Restore to Production:**
   ```bash
   psql -h 172.16.15.5 -U sensel -d senseldb -f railway_lines.sql
   ```

### B. Road Network Table Setup (Bengaluru/Regional Bounding Box)
For high-precision road tracking (GPS coordinates polled every 1-2 minutes), we use standard drivable roads. To ensure lightning-fast Dijkstra lookups, filter out irrelevant paths (private driveways, bike paths, footways) and limit them to your target operational region (e.g., Bengaluru metropolitan area).

Execute this SQL query on your production database to create and index the optimized `road_lines` table:

```sql
-- 1. Create the optimized road table filtering only drivable public roads in your target bounding box
CREATE TABLE road_lines AS
SELECT 
    osm_id,
    name,
    highway,
    oneway,
    way AS geometry,
    CAST(NULL AS double precision) AS length_meters
FROM planet_osm_line
WHERE highway IN (
    'motorway', 'motorway_link', 
    'trunk', 'trunk_link', 
    'primary', 'primary_link', 
    'secondary', 'secondary_link', 
    'tertiary', 'tertiary_link', 
    'residential', 'living_street', 'unclassified'
)
AND way && ST_MakeEnvelope(77.3, 12.8, 77.8, 13.1, 3857); -- Bounding box for Bengaluru region (EPSG:3857)

-- 2. Populate highly-accurate physical length in meters
UPDATE road_lines 
SET length_meters = ST_Length(ST_Transform(geometry, 4326)::geography);

-- 3. Create high-performance Spatial (GIST) and OsmID (B-Tree) indices
CREATE INDEX road_lines_way_idx ON road_lines USING gist (geometry);
CREATE INDEX road_lines_osm_id_idx ON road_lines (osm_id);

-- 4. Gather statistics for PostgreSQL query planner
VACUUM ANALYZE road_lines;
```

---

## 3. Server File Deployments

Upload the following files from your local environment to the directory on your production API server (e.g., `/opt/railway-road-engine/`):

1. `app.py` — The unified REST controller (FastAPI).
2. `railway_tracker.py` — High-performance rail map-matching and routing logic.
3. `road_tracker.py` — Directional bearing snapping, one-way checks, and road Dijkstra.
4. `.env` — Connection configurations.

### Production Environment Settings (`.env`)
Create/update the `.env` file on the server. When your database is whitelisted and public, use:

```env
# --- PRODUCTION DATABASE SERVER CONFIGURATION ---
DB_NAME=senseldb
DB_USER=sensel
DB_PASSWORD=Sensel12#
DB_HOST=172.16.15.5
DB_PORT=5432

# Snapping and Routing configurations
SNAP_SEARCH_RADIUS=3000
MAX_ROUTING_HOPS=3000
```

---

## 4. Production Service Launch

### 1. Install Dependencies
Connect to the server and install the production-grade requirements:
```bash
pip install fastapi uvicorn psycopg2-binary
```

### 2. Launch with multi-process Uvicorn
Uvicorn runs ASGI Python services at lightning speed. Start the API in production with 4 workers to support high concurrent load:
```bash
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 4
```

To run this in the background, wrap it in a systemd service file or run it via a process manager like **PM2**:
```bash
pm2 start "uvicorn app:app --host 0.0.0.0 --port 8000" --name "railway-road-api"
```

---

## 5. API Usage Reference

Once deployed, the following endpoints are available:

### A. Road Map-Matching & Routing
* **Endpoint:** `GET /api/v1/distance/road`
* **Parameters:** `lat1`, `lon1` (Start), `lat2`, `lon2` (End)
* **Sample URL:** `http://localhost:8000/api/v1/distance/road?lat1=12.9784&lon1=77.5946&lat2=12.9750&lon2=77.5946`
* **Sample JSON Response:**
```json
{
  "status": "success",
  "track_distance_meters": 1595.22,
  "straight_line_distance_meters": 376.14,
  "road_segments_count": 14,
  "road_osm_ids": [359626608, 912188448, 912188450, 4611463, 1146522858, 4611462],
  "oneway_violation": true,
  "snap_details": {
    "start": {
      "raw": { "lat": 12.9784, "lon": 77.5946 },
      "snapped": { "lat": 12.97818, "lon": 77.59487 },
      "osm_id": 359626608,
      "name": "Doctor B R Ambedkar Veedhi",
      "highway": "primary",
      "snap_distance_meters": 38.2
    },
    "end": {
      "raw": { "lat": 12.975, "lon": 77.5946 },
      "snapped": { "lat": 12.97512, "lon": 77.59451 },
      "osm_id": 4611462,
      "name": "Kasturba Road",
      "highway": "primary",
      "snap_distance_meters": 16.5
    }
  }
}
```

### B. Railway Map-Matching & Routing
* **Endpoint:** `GET /api/v1/distance/rail` (Backward compatible with `GET /api/v1/distance`)
* **Parameters:** `lat1`, `lon1` (Start), `lat2`, `lon2` (End)
* **Sample URL:** `http://localhost:8000/api/v1/distance/rail?lat1=27.7381&lon1=75.7766&lat2=28.6125&lon2=77.1145`

### C. Live Swagger Interactive UI
Open your browser and navigate to:
`http://<your-server-ip>:8000/docs`
This interactive panel automatically displays parameter schemas, data validation, and allows full end-to-end API trial calls right in your browser!

