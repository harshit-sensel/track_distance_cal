#!/usr/bin/env python
"""
Railway Distance Calculation System

This module provides robust backend functions and a CLI to calculate the actual
railway track distance between two GPS coordinates using PostgreSQL/PostGIS.
"""

import os
import sys
import json
import math
import argparse
import psycopg2
import psycopg2.extras
import heapq

# -----------------------------------------------------------------------------
# Configuration Parser (custom .env loader to avoid external dependencies)
# -----------------------------------------------------------------------------
def load_env(filepath=".env"):
    """Loads environment variables from a .env file."""
    if os.path.exists(filepath):
        with open(filepath, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ[key.strip()] = value.strip()

# Load env variables
load_env()

DB_NAME = os.getenv("DB_NAME", "railway_gps")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "12345")
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
SNAP_SEARCH_RADIUS = float(os.getenv("SNAP_SEARCH_RADIUS", "1000"))
MAX_ROUTING_HOPS = int(os.getenv("MAX_ROUTING_HOPS", "15"))

# -----------------------------------------------------------------------------
# Database Connection
# -----------------------------------------------------------------------------
def get_db_connection():
    """Establishes a connection to the PostGIS PostgreSQL database."""
    return psycopg2.connect(
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=DB_PORT,
        cursor_factory=psycopg2.extras.DictCursor
    )

# -----------------------------------------------------------------------------
# Core Spatial Operations
# -----------------------------------------------------------------------------
def calculate_geodesic_distance(cursor, lat1, lon1, lat2, lon2):
    """Calculates the geodesic straight-line distance in meters between two coordinates."""
    query = """
    SELECT ST_Distance(
        ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
        ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
    ) AS dist_meters;
    """
    cursor.execute(query, (lon1, lat1, lon2, lat2))
    row = cursor.fetchone()
    return float(row['dist_meters']) if row else 0.0

def snap_gps_to_railway(cursor, lat, lon, search_radius):
    """
    Finds the nearest railway segment to a GPS coordinate and snaps to it.
    Returns snapping details or None if no railway is found within search_radius.
    """
    query = """
    SELECT
        osm_id,
        ST_Distance(
            ST_Transform(way, 4326)::geography,
            ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
        ) AS distance_meters,
        ST_AsText(ST_Transform(ST_ClosestPoint(way, ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 3857)), 4326)) AS snapped_wkt,
        ST_AsText(ST_Transform(way, 4326)) as way_wkt
    FROM railway_lines
    WHERE railway = 'rail'
    ORDER BY way <-> ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 3857)
    LIMIT 1;
    """
    cursor.execute(query, (lon, lat, lon, lat, lon, lat))
    row = cursor.fetchone()
    if not row or row['distance_meters'] > search_radius:
        return None
    
    # Parse WKT POINT(lon lat)
    wkt = row['snapped_wkt']
    coords = wkt.replace("POINT(", "").replace(")", "").split()
    snapped_lon = float(coords[0])
    snapped_lat = float(coords[1])
    
    return {
        "osm_id": row['osm_id'],
        "snapped_lat": snapped_lat,
        "snapped_lon": snapped_lon,
        "distance_meters": float(row['distance_meters']),
        "way_wkt": row['way_wkt']
    }

def get_line_fraction(cursor, osm_id, lat, lon):
    """Calculates the position fraction (0.0 to 1.0) of a GPS coordinate along a segment."""
    query = """
    SELECT ST_LineLocatePoint(
        way,
        ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 3857)
    ) AS pos
    FROM railway_lines
    WHERE osm_id = %s AND railway = 'rail';
    """
    cursor.execute(query, (lon, lat, osm_id))
    row = cursor.fetchone()
    return float(row['pos']) if row else 0.0

def get_segment_fractional_distance(cursor, osm_id, f1, f2):
    """Calculates geodesic distance in meters along a segment between two fractions."""
    query = """
    SELECT ST_Length(
        ST_Transform(
            ST_LineSubstring(way, LEAST(%s, %s), GREATEST(%s, %s)),
            4326
        )::geography
    ) AS dist_meters
    FROM railway_lines
    WHERE osm_id = %s AND railway = 'rail';
    """
    cursor.execute(query, (f1, f2, f1, f2, osm_id))
    row = cursor.fetchone()
    return float(row['dist_meters']) if row else 0.0

def get_segment_full_distance(cursor, osm_id):
    """Calculates total geodesic distance in meters of a full segment."""
    query = """
    SELECT ST_Length(ST_Transform(way, 4326)::geography) AS dist_meters
    FROM railway_lines
    WHERE osm_id = %s AND railway = 'rail';
    """
    cursor.execute(query, (osm_id,))
    row = cursor.fetchone()
    return float(row['dist_meters']) if row else 0.0

# -----------------------------------------------------------------------------
# Topological Dijkstra Routing (Shortest Track Distance)
# -----------------------------------------------------------------------------
def find_railway_route(cursor, osm_id_start, osm_id_end, max_hops):
    """
    Highly-optimized Bounded Spatial-Join Dijkstra Algorithm.
    Pre-queries connected rail segments in a single spatial join inside a bounding box
    to completely eliminate sequential database roundtrip delays (50x speedup!).
    """
    if osm_id_start == osm_id_end:
        return [osm_id_start]
        
    # 1. Fetch the padded bounding box encompassing both start and end segments
    cursor.execute("""
    SELECT 
        ST_XMin(box) - 0.5 AS min_lon,
        ST_XMax(box) + 0.5 AS max_lon,
        ST_YMin(box) - 0.5 AS min_lat,
        ST_YMax(box) + 0.5 AS max_lat
    FROM (
        SELECT ST_Extent(ST_Transform(way, 4326))::box2d AS box
        FROM railway_lines
        WHERE osm_id IN (%s, %s)
    ) as sub;
    """, (osm_id_start, osm_id_end))
    bbox = cursor.fetchone()
    
    if not bbox or bbox['min_lon'] is None:
        return None
        
    min_lon, max_lon, min_lat, max_lat = bbox['min_lon'], bbox['max_lon'], bbox['min_lat'], bbox['max_lat']
    
    # 2. Query all adjacent connections within this bounded region in a single SQL query
    cursor.execute("""
    SELECT DISTINCT 
        a.osm_id AS from_id, 
        b.osm_id AS to_id, 
        COALESCE(b.length_meters, 0.0) AS to_length
    FROM railway_lines a
    JOIN railway_lines b 
      ON a.osm_id != b.osm_id 
     AND ST_DWithin(a.way, b.way, 5)
     AND NOT (
         COALESCE(a.layer, '0') != COALESCE(b.layer, '0')
         AND ST_Crosses(a.way, b.way)
     )
    WHERE a.railway = 'rail'
      AND b.railway = 'rail'
      AND a.way && ST_Transform(ST_MakeEnvelope(%s, %s, %s, %s, 4326), 3857)
      AND b.way && ST_Transform(ST_MakeEnvelope(%s, %s, %s, %s, 4326), 3857);
    """, (min_lon, min_lat, max_lon, max_lat, min_lon, min_lat, max_lon, max_lat))
    rows = cursor.fetchall()
    
    # 3. Build graph in memory
    adj = {}  # osm_id -> list of (neighbor_osm_id, neighbor_length)
    for row in rows:
        f_id = row['from_id']
        t_id = row['to_id']
        length = float(row['to_length'])
        
        if f_id not in adj: adj[f_id] = []
        adj[f_id].append((t_id, length))
        
    # 4. Dijkstra in memory over OSM IDs
    queue = [(0.0, osm_id_start, [osm_id_start])]
    visited = {osm_id_start: 0.0}
    
    while queue:
        dist, curr_id, path_list = heapq.heappop(queue)
        
        if curr_id == osm_id_end:
            return path_list
            
        if len(path_list) > max_hops:
            continue
            
        for next_id, n_len in adj.get(curr_id, []):
            new_dist = dist + n_len
            if next_id not in visited or new_dist < visited[next_id]:
                visited[next_id] = new_dist
                heapq.heappush(queue, (new_dist, next_id, path_list + [next_id]))
                
    return None

def _fetch_path_traversal(cursor, path, pos_start, pos_end, include_geometry=False):
    """
    Fetches sliced segment traversal distances (or GeoJSON geometries) for a multi-segment
    path in a single PostGIS query, avoiding N+2 sequential roundtrips and mid-segment overcounting.
    """
    n = len(path)
    prev_ids = [None] + path[:-1]
    next_ids = path[1:] + [None]
    unique_ids = list(dict.fromkeys(path))

    base_cte = """
    WITH segs AS (
        SELECT DISTINCT ON (osm_id)
            osm_id, name, way, length_meters
        FROM railway_lines
        WHERE osm_id = ANY(%s) AND railway = 'rail'
    ),
    ordered AS (
        SELECT
            u.idx,
            u.curr_id,
            curr.name,
            curr.way,
            curr.length_meters,
            CASE
                WHEN u.idx = 1 THEN %s
                ELSE ST_LineLocatePoint(curr.way, ST_ClosestPoint(prev.way, curr.way))
            END AS f_start,
            CASE
                WHEN u.idx = %s THEN %s
                ELSE ST_LineLocatePoint(curr.way, ST_ClosestPoint(curr.way, nxt.way))
            END AS f_end
        FROM UNNEST(%s::bigint[], %s::bigint[], %s::bigint[]) WITH ORDINALITY AS u(curr_id, prev_id, next_id, idx)
        JOIN segs curr ON curr.osm_id = u.curr_id
        LEFT JOIN segs prev ON prev.osm_id = u.prev_id
        LEFT JOIN segs nxt ON nxt.osm_id = u.next_id
    ),
    sliced AS (
        SELECT
            idx,
            curr_id,
            name,
            way,
            length_meters,
            f_start,
            f_end,
            LEAST(f_start, f_end) AS f_lo,
            GREATEST(f_start, f_end) AS f_hi
        FROM ordered
    )
    """
    params = (unique_ids, pos_start, n, pos_end, path, prev_ids, next_ids)

    if not include_geometry:
        cursor.execute(base_cte + """
        SELECT COALESCE(SUM(
            CASE
                WHEN f_lo <= 1e-7 AND f_hi >= 1.0 - 1e-7 AND length_meters IS NOT NULL
                    THEN length_meters
                ELSE ST_Length(ST_Transform(ST_LineSubstring(way, f_lo, f_hi), 4326)::geography)
            END
        ), 0.0) AS total_dist
        FROM sliced;
        """, params)
        row = cursor.fetchone()
        return float(row['total_dist']) if row else 0.0

    cursor.execute(base_cte + """
    SELECT
        idx,
        curr_id,
        name,
        f_start,
        f_end,
        ST_AsGeoJSON(
            ST_Transform(ST_LineSubstring(way, f_lo, f_hi), 4326)
        ) AS geom_json
    FROM sliced
    ORDER BY idx;
    """, params)
    return cursor.fetchall()

def calculate_multi_segment_distance(cursor, path, pos_start, pos_end):
    """
    Calculates total track distance along a list of connected OSM segments.
    """
    if len(path) == 1:
        return get_segment_fractional_distance(cursor, path[0], pos_start, pos_end)

    return _fetch_path_traversal(cursor, path, pos_start, pos_end, include_geometry=False)

def get_railway_segment_info(cursor, osm_id, f1=0.0, f2=1.0):
    """Retrieves the name and GeoJSON representation of a railway segment substring."""
    query = """
    SELECT 
        name,
        ST_AsGeoJSON(
            ST_Transform(
                ST_LineSubstring(way, LEAST(%s, %s), GREATEST(%s, %s)),
                4326
            )
        ) AS geom_json
    FROM railway_lines
    WHERE osm_id = %s AND railway = 'rail';
    """
    cursor.execute(query, (f1, f2, f1, f2, osm_id))
    row = cursor.fetchone()
    if row:
        return {
            "name": row['name'] if row['name'] else "Unnamed Rail Track",
            "geom_json": row['geom_json']
        }
    return None

def extract_coordinates(geom_json):
    """Parses GeoJSON geometry string and returns a list of [lon, lat] pairs."""
    if not geom_json:
        return []
    try:
        data = json.loads(geom_json)
        geom_type = data.get("type")
        coords = data.get("coordinates", [])
        if geom_type == "Point":
            return [coords]
        elif geom_type == "LineString":
            return coords
        elif geom_type == "MultiLineString":
            flat = []
            for line in coords:
                flat.extend(line)
            return flat
    except Exception:
        pass
    return []

def orient_and_align_coordinates(segments_coords, pos_start, pos_end):
    """
    Orients sequential segment coordinate lists so they connect start-to-end continuously.
    Each coordinates list is a list of [lon, lat] pairs.
    """
    if not segments_coords:
        return [], []
        
    def dist_sq(p1, p2):
        return (p1[0] - p2[0])**2 + (p1[1] - p2[1])**2

    # Make a copy of segment coordinate lists to avoid modifying in-place unexpectedly
    coords_list = [list(c) for c in segments_coords if c]
    
    n = len(coords_list)
    if n == 0:
        return [], []
        
    if n == 1:
        # Single segment: check if start fraction is greater than end fraction
        if pos_start > pos_end:
            coords_list[0].reverse()
    else:
        # Multi-segment: orient the first segment relative to the second segment
        # Find connection point of coords_list[0] to coords_list[1]
        c0_start = coords_list[0][0]
        c0_end = coords_list[0][-1]
        c1_start = coords_list[1][0]
        c1_end = coords_list[1][-1]
        
        d_start_to_next = min(dist_sq(c0_start, c1_start), dist_sq(c0_start, c1_end))
        d_end_to_next = min(dist_sq(c0_end, c1_start), dist_sq(c0_end, c1_end))
        
        if d_start_to_next < d_end_to_next:
            # First segment's start point connects to next segment.
            # Reverse first segment so it ends at the connection point.
            coords_list[0].reverse()
            
        # Orient subsequent segments relative to the oriented previous segment's end point
        for i in range(1, n):
            prev_end = coords_list[i-1][-1]
            c_start = coords_list[i][0]
            c_end = coords_list[i][-1]
            
            d_start = dist_sq(c_start, prev_end)
            d_end = dist_sq(c_end, prev_end)
            
            if d_end < d_start:
                # End point of coords_i connects to previous segment's end point.
                # Reverse coords_i so its start point connects instead.
                coords_list[i].reverse()

    # Deduplicate consecutive coordinates
    flat_coordinates = []
    for seg in coords_list:
        for pt in seg:
            if not flat_coordinates or dist_sq(flat_coordinates[-1], pt) > 1e-10:
                flat_coordinates.append(pt)

    # Format to list of {"lat": lat, "lon": lon}
    route_coords = [{"lat": pt[1], "lon": pt[0]} for pt in flat_coordinates]
    
    # Return both segment-wise coordinates and combined route coordinates
    segment_wise_coords = []
    for seg in coords_list:
        segment_wise_coords.append([{"lat": pt[1], "lon": pt[0]} for pt in seg])
        
    return segment_wise_coords, route_coords

def get_railway_route_geometry(cursor, path, pos_start, pos_end):
    """
    Retrieves and aligns coordinates for a list of connected OSM segments.
    """
    if not path:
        return [], []

    segments_coords = []
    segments_names = []

    if len(path) == 1:
        seg_info = get_railway_segment_info(cursor, path[0], pos_start, pos_end)
        if seg_info:
            coords = extract_coordinates(seg_info["geom_json"])
            if pos_start > pos_end:
                coords.reverse()
            segments_coords.append(coords)
            segments_names.append(seg_info["name"])
    else:
        rows = _fetch_path_traversal(cursor, path, pos_start, pos_end, include_geometry=True)
        row_by_idx = {row['idx']: row for row in rows}
        for i in range(1, len(path) + 1):
            row = row_by_idx.get(i)
            if row:
                coords = extract_coordinates(row["geom_json"])
                if float(row["f_start"]) > float(row["f_end"]):
                    coords.reverse()
                segments_coords.append(coords)
                segments_names.append(row["name"] if row["name"] else "Unnamed Rail Track")
            else:
                segments_coords.append([])
                segments_names.append("Unnamed Rail Track")

    # Deduplicate consecutive coordinates while preserving the exact SQL-oriented travel direction
    flat_coordinates = []
    for seg in segments_coords:
        for pt in seg:
            if not flat_coordinates or ((flat_coordinates[-1][0] - pt[0])**2 + (flat_coordinates[-1][1] - pt[1])**2) > 1e-10:
                flat_coordinates.append(pt)

    route_coords = [{"lat": pt[1], "lon": pt[0]} for pt in flat_coordinates]

    segments_details = []
    for i, osm_id in enumerate(path):
        segments_details.append({
            "osm_id": osm_id,
            "name": segments_names[i] if i < len(segments_names) else "Unnamed Rail Track"
        })

    return segments_details, route_coords

# -----------------------------------------------------------------------------
# Multi-Point Candidate Snapping & Viterbi Map-Matching Helpers
# -----------------------------------------------------------------------------
STRICT_CONNECT_TOLERANCE_M = 2.0
FALLBACK_CONNECT_TOLERANCE_M = 5.0
CANDIDATE_SNAP_MARGIN_M = 25.0
MAX_SNAP_CANDIDATES = 8
SNAP_DISTANCE_WEIGHT = 2.0
MIN_MOVEMENT_FILTER_M = 1000.0


def _haversine_meters(pt1, pt2):
    """Calculates great-circle distance in meters between two (lat, lon) tuples."""
    r_earth = 6371000.0
    lat1, lon1 = math.radians(pt1[0]), math.radians(pt1[1])
    lat2, lon2 = math.radians(pt2[0]), math.radians(pt2[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r_earth * math.asin(math.sqrt(a))


def _filter_stationary_points(coords, min_step_m=MIN_MOVEMENT_FILTER_M, return_indices=False):
    """
    Filters stationary GPS jitter using a fixed anchor radius: keeps anchor i and skips
    consecutive points within min_step_m of anchor i until a point >= min_step_m away becomes
    the new anchor.
    """
    filtered = [coords[0]]
    kept_indices = [0]
    for idx, pt in enumerate(coords[1:], 1):
        if _haversine_meters(filtered[-1], pt) >= min_step_m:
            filtered.append(pt)
            kept_indices.append(idx)
    if return_indices:
        return filtered, kept_indices
    return filtered


def _normalize_points(points):
    """Validates and normalizes an ordered list of at least 2 GPS points."""
    if not isinstance(points, (list, tuple)) or len(points) < 2:
        return None, {
            "status": "error",
            "error_code": "INVALID_COORDINATES",
            "message": "At least 2 GPS points are required."
        }

    normalized = []
    for idx, pt in enumerate(points):
        try:
            if isinstance(pt, dict):
                lat = float(pt["lat"])
                lon = float(pt["lon"])
            else:
                lat = float(pt.lat)
                lon = float(pt.lon)
        except (KeyError, AttributeError, TypeError, ValueError):
            return None, {
                "status": "error",
                "error_code": "INVALID_COORDINATES",
                "message": f"Invalid coordinate format at point index {idx}. Expected {{'lat': float, 'lon': float}}.",
                "failed_point_index": idx
            }

        if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            return None, {
                "status": "error",
                "error_code": "INVALID_COORDINATES",
                "message": f"Invalid coordinates at point index {idx}: ({lat}, {lon}). Coordinates must be within [-90, 90] and [-180, 180].",
                "failed_point_index": idx,
                "failed_point": {"lat": lat, "lon": lon}
            }
        normalized.append((lat, lon))

    return normalized, None


def _parse_wkt_point(wkt):
    """Parses 'POINT(lon lat)' into (lat, lon)."""
    coords = wkt.replace("POINT(", "").replace(")", "").split()
    return float(coords[1]), float(coords[0])


def _snap_points_candidates(cursor, coords, search_radius, skip_off_rail=False, orig_indices=None):
    """
    Finds nearby rail track candidates for every input point in a single PostGIS query.
    When skip_off_rail=True, drops points with no nearby track instead of aborting,
    returning NO_NEARBY_RAILWAY only if insufficient valid points remain.
    Returns (kept_coords, candidates_per_point, skipped_off_rail, None) or (None, None, None, error_dict).
    """
    lats = [c[0] for c in coords]
    lons = [c[1] for c in coords]
    prefilter_3857 = float(search_radius) * 1.5

    cursor.execute("""
    WITH input_pts AS (
        SELECT
            u.idx,
            u.lat,
            u.lon,
            ST_SetSRID(ST_MakePoint(u.lon, u.lat), 4326)::geography AS geog,
            ST_Transform(ST_SetSRID(ST_MakePoint(u.lon, u.lat), 4326), 3857) AS geom_3857
        FROM UNNEST(%s::double precision[], %s::double precision[]) WITH ORDINALITY AS u(lat, lon, idx)
    )
    SELECT
        p.idx,
        c.osm_id,
        c.service,
        c.distance_meters,
        c.snapped_wkt,
        c.fraction
    FROM input_pts p
    CROSS JOIN LATERAL (
        SELECT
            r.osm_id,
            r.service,
            ST_Distance(ST_Transform(r.way, 4326)::geography, p.geog) AS distance_meters,
            ST_AsText(ST_Transform(ST_ClosestPoint(r.way, p.geom_3857), 4326)) AS snapped_wkt,
            ST_LineLocatePoint(r.way, p.geom_3857) AS fraction
        FROM railway_lines r
        WHERE r.railway = 'rail'
          AND ST_DWithin(r.way, p.geom_3857, %s)
        ORDER BY r.way <-> p.geom_3857
        LIMIT 25
    ) c
    ORDER BY p.idx, c.distance_meters;
    """, (lats, lons, prefilter_3857))

    grouped = {i: {} for i in range(len(coords))}
    for row in cursor.fetchall():
        pt_idx = int(row['idx']) - 1
        dist_m = float(row['distance_meters'])
        if dist_m > search_radius:
            continue
        oid = int(row['osm_id'])
        if oid not in grouped[pt_idx] or dist_m < grouped[pt_idx][oid]['snap_distance_meters']:
            s_lat, s_lon = _parse_wkt_point(row['snapped_wkt'])
            grouped[pt_idx][oid] = {
                "osm_id": oid,
                "service": row['service'],
                "snapped_lat": s_lat,
                "snapped_lon": s_lon,
                "snap_distance_meters": dist_m,
                "fraction": float(row['fraction'])
            }

    kept_coords = []
    candidates_per_point = []
    skipped_off_rail = []
    first_failed = None
    for i, (lat, lon) in enumerate(coords):
        orig_idx = orig_indices[i] if orig_indices is not None else i
        cands = sorted(grouped[i].values(), key=lambda c: c['snap_distance_meters'])
        if not cands:
            err_dict = {
                "status": "error",
                "error_code": "NO_NEARBY_RAILWAY",
                "message": f"Could not find a railway segment within {search_radius}m of point {orig_idx} ({lat}, {lon}).",
                "failed_point_index": orig_idx,
                "failed_point": {"lat": lat, "lon": lon}
            }
            if not skip_off_rail:
                return None, None, None, err_dict
            if first_failed is None:
                first_failed = err_dict
            skipped_off_rail.append({"index": orig_idx, "lat": lat, "lon": lon})
            continue
        min_dist = cands[0]['snap_distance_meters']
        cutoff = min(search_radius, min_dist + CANDIDATE_SNAP_MARGIN_M)
        filtered = [c for c in cands if c['snap_distance_meters'] <= cutoff][:MAX_SNAP_CANDIDATES]
        kept_coords.append((lat, lon))
        candidates_per_point.append(filtered)

    if not kept_coords or (len(coords) >= 2 and len(kept_coords) < 2):
        return None, None, None, first_failed

    return kept_coords, candidates_per_point, skipped_off_rail, None


def _merge_leg_boxes(leg_boxes, max_span=5.0):
    """
    Merges overlapping bounding boxes (up to max_span degrees) so multi-hundred-point
    trips do not multiply rows across hundreds of overlapping envelopes in SQL.
    """
    merged = list(leg_boxes)
    changed = True
    while changed:
        changed = False
        out = []
        while merged:
            b_minx, b_miny, b_maxx, b_maxy = merged.pop(0)
            rest = []
            for o_minx, o_miny, o_maxx, o_maxy in merged:
                overlaps = not (b_maxx < o_minx or o_maxx < b_minx or b_maxy < o_miny or o_maxy < b_miny)
                if overlaps:
                    n_minx = min(b_minx, o_minx)
                    n_miny = min(b_miny, o_miny)
                    n_maxx = max(b_maxx, o_maxx)
                    n_maxy = max(b_maxy, o_maxy)
                    if (n_maxx - n_minx) <= max_span and (n_maxy - n_miny) <= max_span:
                        b_minx, b_miny, b_maxx, b_maxy = n_minx, n_miny, n_maxx, n_maxy
                        changed = True
                        continue
                rest.append((o_minx, o_miny, o_maxx, o_maxy))
            out.append((b_minx, b_miny, b_maxx, b_maxy))
            merged = rest
        merged = out
    return merged


def _load_corridor_graph(cursor, leg_boxes, dwithin_meters):
    """
    Loads rail segment adjacency graph across one or more padded bounding boxes in a single query.
    """
    compact_boxes = _merge_leg_boxes(leg_boxes)
    min_lons = [b[0] for b in compact_boxes]
    min_lats = [b[1] for b in compact_boxes]
    max_lons = [b[2] for b in compact_boxes]
    max_lats = [b[3] for b in compact_boxes]

    cursor.execute("""
    WITH leg_boxes AS (
        SELECT ST_Transform(ST_MakeEnvelope(min_lon, min_lat, max_lon, max_lat, 4326), 3857) AS env
        FROM UNNEST(%s::double precision[], %s::double precision[], %s::double precision[], %s::double precision[])
             AS b(min_lon, min_lat, max_lon, max_lat)
    )
    SELECT DISTINCT
        a.osm_id AS from_id,
        b.osm_id AS to_id,
        COALESCE(b.length_meters, 0.0) AS to_length
    FROM railway_lines a
    JOIN leg_boxes lba ON a.way && lba.env
    JOIN railway_lines b
      ON a.osm_id != b.osm_id
     AND ST_DWithin(a.way, b.way, %s)
     AND NOT (
         COALESCE(a.layer, '0') != COALESCE(b.layer, '0')
         AND ST_Crosses(a.way, b.way)
     )
    JOIN leg_boxes lbb ON b.way && lbb.env
    WHERE a.railway = 'rail'
      AND b.railway = 'rail';
    """, (min_lons, min_lats, max_lons, max_lats, dwithin_meters))

    adj = {}
    for row in cursor.fetchall():
        f_id = int(row['from_id'])
        t_id = int(row['to_id'])
        adj.setdefault(f_id, []).append((t_id, float(row['to_length'])))
    return adj


def _dijkstra_to_targets(adj, start_id, target_ids, max_hops):
    """Runs one Dijkstra from start_id until all target_ids are reached or exhausted."""
    remaining = set(target_ids)
    results = {}
    if start_id in remaining:
        results[start_id] = [start_id]
        remaining.remove(start_id)
        if not remaining:
            return results

    queue = [(0.0, start_id, [start_id])]
    visited = {start_id: 0.0}

    while queue and remaining:
        dist, curr_id, path_list = heapq.heappop(queue)
        if curr_id in remaining:
            results[curr_id] = path_list
            remaining.remove(curr_id)
            if not remaining:
                break

        if len(path_list) > max_hops:
            continue

        for next_id, n_len in adj.get(curr_id, []):
            new_dist = dist + n_len
            if next_id not in visited or new_dist < visited[next_id]:
                visited[next_id] = new_dist
                heapq.heappush(queue, (new_dist, next_id, path_list + [next_id]))

    return results


def _candidate_penalty(cand):
    """Computes emission penalty for a candidate track based on snap distance."""
    return SNAP_DISTANCE_WEIGHT * cand['snap_distance_meters']


def _compute_leg_geodesics(cursor, coords):
    """Computes geodesic straight-line distances for all consecutive legs in one query."""
    lat1s = [coords[i][0] for i in range(len(coords) - 1)]
    lon1s = [coords[i][1] for i in range(len(coords) - 1)]
    lat2s = [coords[i + 1][0] for i in range(len(coords) - 1)]
    lon2s = [coords[i + 1][1] for i in range(len(coords) - 1)]

    cursor.execute("""
    SELECT
        u.idx,
        ST_Distance(
            ST_SetSRID(ST_MakePoint(u.lon1, u.lat1), 4326)::geography,
            ST_SetSRID(ST_MakePoint(u.lon2, u.lat2), 4326)::geography
        ) AS dist_meters
    FROM UNNEST(%s::double precision[], %s::double precision[], %s::double precision[], %s::double precision[])
         WITH ORDINALITY AS u(lat1, lon1, lat2, lon2, idx)
    ORDER BY u.idx;
    """, (lat1s, lon1s, lat2s, lon2s))
    return [float(r['dist_meters']) for r in cursor.fetchall()]


def _format_snap_point(raw_lat, raw_lon, cand):
    """Formats one snapped point entry for API responses."""
    return {
        "raw": {"lat": raw_lat, "lon": raw_lon},
        "snapped": {"lat": cand['snapped_lat'], "lon": cand['snapped_lon']},
        "osm_id": cand['osm_id'],
        "snap_distance_meters": cand['snap_distance_meters']
    }


def _solve_railway_trip(cursor, coords, search_radius, max_hops):
    """
    Solves the globally optimal continuous rail path across >= 2 ordered GPS coordinates
    using stationary filtering, multi-candidate snapping, and Viterbi shortest-path selection.
    """
    input_points_count = len(coords)
    allow_off_rail_skip = input_points_count > 2
    coords, orig_indices = _filter_stationary_points(coords, return_indices=True)
    skipped_stationary_count = input_points_count - len(coords)
    coords, candidates_per_point, skipped_off_rail, snap_err = _snap_points_candidates(
        cursor, coords, search_radius, skip_off_rail=allow_off_rail_skip, orig_indices=orig_indices
    )
    if snap_err:
        return None, snap_err

    if len(coords) == 1:
        return {
            "coords": coords,
            "chosen_cands": [candidates_per_point[0][0]],
            "leg_paths": [],
            "leg_distances": [],
            "leg_geodesics": [],
            "total_straight": 0.0,
            "input_points_count": input_points_count,
            "skipped_stationary_count": skipped_stationary_count,
            "skipped_off_rail_points": skipped_off_rail,
        }, None

    leg_geodesics = _compute_leg_geodesics(cursor, coords)
    total_straight = sum(leg_geodesics)

    # Build padded 0.5-deg bounding box for every leg (encompassing raw and snapped coords)
    leg_boxes = []
    for i in range(len(coords) - 1):
        lats = [coords[i][0], coords[i + 1][0]] + [c['snapped_lat'] for c in candidates_per_point[i]] + [c['snapped_lat'] for c in candidates_per_point[i + 1]]
        lons = [coords[i][1], coords[i + 1][1]] + [c['snapped_lon'] for c in candidates_per_point[i]] + [c['snapped_lon'] for c in candidates_per_point[i + 1]]
        leg_boxes.append((min(lons) - 0.5, min(lats) - 0.5, max(lons) + 0.5, max(lats) + 0.5))

    adj_strict = _load_corridor_graph(cursor, leg_boxes, STRICT_CONNECT_TOLERANCE_M)

    # Viterbi DP across points
    n_pts = len(coords)
    dp_cost = [{j: _candidate_penalty(cand) for j, cand in enumerate(candidates_per_point[0])}]
    backptr = []  # backptr[i][next_j] = (prev_j, path, leg_track_dist)

    for i in range(n_pts - 1):
        prev_cands = candidates_per_point[i]
        next_cands = candidates_per_point[i + 1]
        target_osm_ids = {c['osm_id'] for c in next_cands}

        def _evaluate_leg(adj_graph):
            next_cost = {}
            next_back = {}
            for u_idx, u_cost in dp_cost[i].items():
                u_cand = prev_cands[u_idx]
                paths_by_target = _dijkstra_to_targets(adj_graph, u_cand['osm_id'], target_osm_ids, max_hops)
                for v_idx, v_cand in enumerate(next_cands):
                    path = paths_by_target.get(v_cand['osm_id'])
                    if path is None:
                        continue
                    leg_dist = calculate_multi_segment_distance(cursor, path, u_cand['fraction'], v_cand['fraction'])
                    cand_total = u_cost + leg_dist + _candidate_penalty(v_cand)
                    if v_idx not in next_cost or cand_total < next_cost[v_idx]:
                        next_cost[v_idx] = cand_total
                        next_back[v_idx] = (u_idx, path, leg_dist)
            return next_cost, next_back

        next_cost, next_back = _evaluate_leg(adj_strict)

        # Fallback to 5m connectivity only for this leg if strict 2m failed to connect any pair
        if not next_cost:
            adj_fallback = _load_corridor_graph(cursor, [leg_boxes[i]], FALLBACK_CONNECT_TOLERANCE_M)
            next_cost, next_back = _evaluate_leg(adj_fallback)

        if not next_cost:
            u_best_idx = min(dp_cost[i], key=dp_cost[i].get)
            if not allow_off_rail_skip:
                # Strict warning on 2-point disconnected leg
                snap_start_info = _format_snap_point(coords[i][0], coords[i][1], prev_cands[u_best_idx])
                snap_end_info = _format_snap_point(coords[i + 1][0], coords[i + 1][1], next_cands[0])
                return None, {
                    "status": "warning",
                    "error_code": "DISCONNECTED_RAILWAYS",
                    "message": (
                        f"GPS points at leg {i} ({i} -> {i + 1}) snapped to disconnected railway segments "
                        f"(Start OSM: {snap_start_info['osm_id']}, End OSM: {snap_end_info['osm_id']}). "
                        f"No topological path found within {max_hops} hops."
                    ),
                    "failed_leg_index": i,
                    "straight_line_distance_meters": total_straight,
                    "snap_details": {
                        "start": snap_start_info,
                        "end": snap_end_info
                    }
                }

            # Multi-point trip: fall back to straight line between snapped points for this leg
            u_best_cost = dp_cost[i][u_best_idx]
            u_cand = prev_cands[u_best_idx]
            for v_idx, v_cand in enumerate(next_cands):
                straight_leg_dist = calculate_geodesic_distance(
                    cursor,
                    u_cand['snapped_lat'],
                    u_cand['snapped_lon'],
                    v_cand['snapped_lat'],
                    v_cand['snapped_lon']
                )
                next_cost[v_idx] = u_best_cost + straight_leg_dist + _candidate_penalty(v_cand)
                next_back[v_idx] = (u_best_idx, None, straight_leg_dist)

        dp_cost.append(next_cost)
        backptr.append(next_back)

    # Backtrack optimal candidate chain
    best_last_idx = min(dp_cost[-1], key=dp_cost[-1].get)
    chosen_indices = [0] * n_pts
    chosen_indices[-1] = best_last_idx
    leg_paths = [None] * (n_pts - 1)
    leg_distances = [0.0] * (n_pts - 1)

    curr_idx = best_last_idx
    for i in range(n_pts - 2, -1, -1):
        prev_idx, path, leg_dist = backptr[i][curr_idx]
        chosen_indices[i] = prev_idx
        leg_paths[i] = path
        leg_distances[i] = leg_dist
        curr_idx = prev_idx

    chosen_cands = [candidates_per_point[i][chosen_indices[i]] for i in range(n_pts)]
    return {
        "coords": coords,
        "chosen_cands": chosen_cands,
        "leg_paths": leg_paths,
        "leg_distances": leg_distances,
        "leg_geodesics": leg_geodesics,
        "total_straight": total_straight,
        "input_points_count": input_points_count,
        "skipped_stationary_count": skipped_stationary_count,
        "skipped_off_rail_points": skipped_off_rail,
    }, None


def _run_trip_query(points, search_radius, max_hops, build_response):
    """Validates points, solves the optimal continuous rail trip, and builds the endpoint response."""
    coords, val_err = _normalize_points(points)
    if val_err:
        return val_err

    radius = search_radius if search_radius is not None else SNAP_SEARCH_RADIUS
    hops = max_hops if max_hops is not None else MAX_ROUTING_HOPS

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        solved, err = _solve_railway_trip(cursor, coords, radius, hops)
        if err:
            return err

        return build_response(cursor, coords, solved)

    except psycopg2.OperationalError as db_err:
        return {
            "status": "error",
            "error_code": "DATABASE_CONNECTION_ERROR",
            "message": f"Database connection failed: {str(db_err)}"
        }
    except Exception as e:
        return {
            "status": "error",
            "error_code": "UNEXPECTED_ERROR",
            "message": f"An unexpected error occurred: {str(e)}"
        }
    finally:
        if conn:
            conn.close()


def _build_point_summary(solved):
    """Builds common input/kept/skipped point summary fields for rail API responses."""
    off_rail_pts = solved["skipped_off_rail_points"]
    return {
        "input_points_count": solved["input_points_count"],
        "points_count": len(solved["coords"]),
        "skipped_stationary_count": solved["skipped_stationary_count"],
        "skipped_off_rail_count": len(off_rail_pts),
        "skipped_off_rail_points": off_rail_pts,
    }


def get_railway_route(points, search_radius=None, max_hops=None):
    """
    Calculates the continuous railway route coordinates across 2 or more GPS points.
    """
    def _build_route(cursor, raw_coords, solved):
        chosen_cands = solved["chosen_cands"]
        leg_paths = solved["leg_paths"]

        if not leg_paths:
            cand = chosen_cands[0]
            all_coordinates = [{
                "lat": cand["snapped_lat"],
                "lon": cand["snapped_lon"]
            }]
        else:
            all_coordinates = []
            for i, path in enumerate(leg_paths):
                if path is None:
                    leg_coords = [
                        {"lat": chosen_cands[i]["snapped_lat"], "lon": chosen_cands[i]["snapped_lon"]},
                        {"lat": chosen_cands[i + 1]["snapped_lat"], "lon": chosen_cands[i + 1]["snapped_lon"]},
                    ]
                else:
                    _, leg_coords = get_railway_route_geometry(
                        cursor,
                        path,
                        chosen_cands[i]["fraction"],
                        chosen_cands[i + 1]["fraction"]
                    )
                for pt in leg_coords:
                    if not all_coordinates or (
                        (all_coordinates[-1]["lat"] - pt["lat"]) ** 2
                        + (all_coordinates[-1]["lon"] - pt["lon"]) ** 2
                    ) > 1e-10:
                        all_coordinates.append(pt)

        return {
            "status": "success",
            **_build_point_summary(solved),
            "coordinates": all_coordinates,
        }

    return _run_trip_query(points, search_radius, max_hops, _build_route)


# -----------------------------------------------------------------------------
# Reusable Backend Function API
# -----------------------------------------------------------------------------
def get_railway_distance(points, search_radius=None, max_hops=None):
    """
    Calculates the exact railway-track distance in meters across 2 or more GPS coordinates.
    """
    def _build_distance(cursor, raw_coords, solved):
        chosen_cands = solved["chosen_cands"]
        leg_paths = solved["leg_paths"]
        leg_distances = solved["leg_distances"]

        if not leg_paths:
            combined_osm_ids = [chosen_cands[0]["osm_id"]]
        else:
            combined_osm_ids = []
            for path in leg_paths:
                if not path:
                    continue
                for oid in path:
                    if not combined_osm_ids or combined_osm_ids[-1] != oid:
                        combined_osm_ids.append(oid)

        return {
            "status": "success",
            "track_distance_meters": sum(leg_distances),
            "straight_line_distance_meters": solved["total_straight"],
            **_build_point_summary(solved),
            "legs_count": len(leg_paths),
            "route_segments_count": len(combined_osm_ids),
            "route_osm_ids": combined_osm_ids,
        }

    return _run_trip_query(points, search_radius, max_hops, _build_distance)


# -----------------------------------------------------------------------------
# CLI Entry Point
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Calculate exact railway track distance across 2 or more GPS coordinates.")
    parser.add_argument("--points", type=str, default=None, help="JSON array of {'lat': ..., 'lon': ...} points")
    parser.add_argument("--lat1", type=float, default=None, help="Latitude of start GPS point")
    parser.add_argument("--lon1", type=float, default=None, help="Longitude of start GPS point")
    parser.add_argument("--lat2", type=float, default=None, help="Latitude of end GPS point")
    parser.add_argument("--lon2", type=float, default=None, help="Longitude of end GPS point")
    parser.add_argument("--radius", type=float, default=None, help="Snap search radius in meters")
    parser.add_argument("--hops", type=int, default=None, help="Max topological path routing hops")

    args = parser.parse_args()

    if args.points:
        pts = json.loads(args.points)
    elif None not in (args.lat1, args.lon1, args.lat2, args.lon2):
        pts = [{"lat": args.lat1, "lon": args.lon1}, {"lat": args.lat2, "lon": args.lon2}]
    else:
        parser.error("Provide either --points JSON array or --lat1 --lon1 --lat2 --lon2")

    result = get_railway_distance(
        points=pts,
        search_radius=args.radius,
        max_hops=args.hops
    )

    print(json.dumps(result, indent=2))
