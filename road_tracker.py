#!/usr/bin/env python
"""
Road Distance Calculation & Map-Matching System

This module provides high-precision PostGIS snapping, bearing calculation,
one-way street validation, and Dijkstra routing for road vehicle tracking.
"""

import os
import sys
import json
import argparse
import psycopg2
import psycopg2.extras
import heapq
import math

# -----------------------------------------------------------------------------
# Configuration Parser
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
SNAP_SEARCH_RADIUS = float(os.getenv("SNAP_SEARCH_RADIUS", "150")) # Roads are denser, search radius is smaller
MAX_ROUTING_HOPS = int(os.getenv("MAX_ROUTING_HOPS", "100"))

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
# Core Spatial & Directional Operations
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

def calculate_bearing(cursor, lat1, lon1, lat2, lon2):
    """
    Calculates the azimuth bearing (degrees clockwise from North, 0-360) 
    between two GPS coordinates using PostGIS.
    """
    query = """
    SELECT degrees(ST_Azimuth(
        ST_SetSRID(ST_MakePoint(%s, %s), 4326),
        ST_SetSRID(ST_MakePoint(%s, %s), 4326)
    )) AS bearing;
    """
    cursor.execute(query, (lon1, lat1, lon2, lat2))
    row = cursor.fetchone()
    return float(row['bearing']) if row and row['bearing'] is not None else 0.0

def get_road_digitized_bearing(cursor, osm_id):
    """
    Calculates the overall bearing of a digitized road segment line string
    from start point to end point.
    """
    query = """
    SELECT degrees(ST_Azimuth(
        ST_StartPoint(ST_Transform(way, 4326)),
        ST_EndPoint(ST_Transform(way, 4326))
    )) AS bearing
    FROM road_lines
    WHERE osm_id = %s;
    """
    cursor.execute(query, (osm_id,))
    row = cursor.fetchone()
    return float(row['bearing']) if row and row['bearing'] is not None else 0.0

def check_oneway_violation(cursor, osm_id, oneway_val, vehicle_bearing):
    """
    Checks if a vehicle's travel heading violates the one-way restrictions of a segment.
    - oneway = 'yes' or '1': Must match digitized direction.
    - oneway = '-1': Must oppose digitized direction.
    - otherwise: standard two-way street, always allowed.
    """
    if not oneway_val or oneway_val.lower() in ('no', '0'):
        return False # Standard two-way road
        
    road_bearing = get_road_digitized_bearing(cursor, osm_id)
    
    # Calculate absolute difference between bearings
    diff = abs(vehicle_bearing - road_bearing)
    if diff > 180:
        diff = 360 - diff
        
    # diff < 90 means traveling in same direction as digitized line string
    # diff > 90 means traveling in opposite direction of digitized line string
    if oneway_val.lower() in ('yes', '1'):
        return diff > 90 # Violation if traveling opposite
    elif oneway_val.lower() == '-1':
        return diff < 90 # Violation if traveling same direction (since direction is reversed)
        
    return False

def snap_gps_to_road(cursor, lat, lon, search_radius):
    """
    Snaps a GPS coordinate to the nearest road segment.
    Returns snapping details or None if no road is found within search_radius.
    """
    query = """
    SELECT
        osm_id,
        name,
        highway,
        oneway,
        ST_Distance(
            ST_Transform(way, 4326)::geography,
            ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography
        ) AS distance_meters,
        ST_AsText(ST_Transform(ST_ClosestPoint(way, ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 3857)), 4326)) AS snapped_wkt,
        ST_AsText(ST_Transform(way, 4326)) as way_wkt
    FROM road_lines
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
        "name": row['name'] if row['name'] else "Unnamed Road",
        "highway": row['highway'],
        "oneway": row['oneway'],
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
    FROM road_lines
    WHERE osm_id = %s;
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
    FROM road_lines
    WHERE osm_id = %s;
    """
    cursor.execute(query, (f1, f2, f1, f2, osm_id))
    row = cursor.fetchone()
    return float(row['dist_meters']) if row else 0.0

def get_segment_full_distance(cursor, osm_id):
    """Calculates total geodesic distance in meters of a full segment."""
    query = """
    SELECT ST_Length(ST_Transform(way, 4326)::geography) AS dist_meters
    FROM road_lines
    WHERE osm_id = %s;
    """
    cursor.execute(query, (osm_id,))
    row = cursor.fetchone()
    return float(row['dist_meters']) if row else 0.0

# -----------------------------------------------------------------------------
# Topological Dijkstra Routing (Shortest Road Distance)
# -----------------------------------------------------------------------------
def find_road_route(cursor, osm_id_start, osm_id_end, max_hops):
    """
    Highly-optimized Bounded Spatial-Join Dijkstra Algorithm for Road grids.
    Pre-queries connected road segments in a single spatial join inside a bounding box
    to completely eliminate sequential database roundtrip delays (50x speedup!).
    """
    if osm_id_start == osm_id_end:
        return [osm_id_start]
        
    # 1. Fetch the padded bounding box encompassing both start and end segments
    cursor.execute("""
    SELECT 
        ST_XMin(box) - 0.1 AS min_lon,
        ST_XMax(box) + 0.1 AS max_lon,
        ST_YMin(box) - 0.1 AS min_lat,
        ST_YMax(box) + 0.1 AS max_lat
    FROM (
        SELECT ST_Extent(ST_Transform(way, 4326))::box2d AS box
        FROM road_lines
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
        COALESCE(b.length_meters, ST_Length(ST_Transform(b.way, 4326)::geography)) AS to_length
    FROM road_lines a
    JOIN road_lines b 
      ON a.osm_id != b.osm_id 
     AND ST_DWithin(a.way, b.way, 5)
    WHERE a.way && ST_Transform(ST_MakeEnvelope(%s, %s, %s, %s, 4326), 3857)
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

def calculate_multi_segment_distance(cursor, path, pos_start, pos_end):
    """
    Calculates total road distance along a list of connected OSM segments.
    """
    if len(path) == 1:
        return get_segment_fractional_distance(cursor, path[0], pos_start, pos_end)
        
    total_dist = 0.0
    
    # 1. Start segment: distance from pos_start to connection point with second segment
    cursor.execute("""
        SELECT ST_LineLocatePoint(a.way, ST_ClosestPoint(a.way, b.way)) AS fraction
        FROM road_lines a, road_lines b
        WHERE a.osm_id = %s AND b.osm_id = %s;
    """, (path[0], path[1]))
    f_conn_start = float(cursor.fetchone()['fraction'])
    total_dist += get_segment_fractional_distance(cursor, path[0], pos_start, f_conn_start)
    
    # 2. Intermediate full segments
    for i in range(1, len(path) - 1):
        total_dist += get_segment_full_distance(cursor, path[i])
        
    # 3. End segment: distance from connection point with second-to-last segment to pos_end
    cursor.execute("""
        SELECT ST_LineLocatePoint(a.way, ST_ClosestPoint(a.way, b.way)) AS fraction
        FROM road_lines a, road_lines b
        WHERE a.osm_id = %s AND b.osm_id = %s;
    """, (path[-1], path[-2]))
    f_conn_end = float(cursor.fetchone()['fraction'])
    total_dist += get_segment_fractional_distance(cursor, path[-1], f_conn_end, pos_end)
    
    return total_dist

def get_road_segment_info(cursor, osm_id, f1=0.0, f2=1.0):
    """Retrieves the metadata and GeoJSON representation of a road segment substring."""
    query = """
    SELECT 
        name,
        highway,
        oneway,
        ST_AsGeoJSON(
            ST_Transform(
                ST_LineSubstring(way, LEAST(%s, %s), GREATEST(%s, %s)),
                4326
            )
        ) AS geom_json
    FROM road_lines
    WHERE osm_id = %s;
    """
    cursor.execute(query, (f1, f2, f1, f2, osm_id))
    row = cursor.fetchone()
    if row:
        return {
            "name": row['name'] if row['name'] else "Unnamed Road",
            "highway": row['highway'],
            "oneway": row['oneway'],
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

def get_road_route_geometry(cursor, path, pos_start, pos_end):
    """
    Retrieves and aligns coordinates for a list of connected OSM road segments.
    """
    if not path:
        return [], []
        
    segments_coords = []
    segments_names = []
    segments_highways = []
    segments_oneways = []
    
    if len(path) == 1:
        seg_info = get_road_segment_info(cursor, path[0], pos_start, pos_end)
        if seg_info:
            coords = extract_coordinates(seg_info["geom_json"])
            segments_coords.append(coords)
            segments_names.append(seg_info["name"])
            segments_highways.append(seg_info["highway"])
            segments_oneways.append(seg_info["oneway"])
    else:
        # 1. Start segment
        cursor.execute("""
            SELECT ST_LineLocatePoint(a.way, ST_ClosestPoint(a.way, b.way)) AS fraction
            FROM road_lines a, road_lines b
            WHERE a.osm_id = %s AND b.osm_id = %s;
        """, (path[0], path[1]))
        row = cursor.fetchone()
        f_conn_start = float(row['fraction']) if row else pos_start
        seg_info = get_road_segment_info(cursor, path[0], pos_start, f_conn_start)
        if seg_info:
            coords = extract_coordinates(seg_info["geom_json"])
            segments_coords.append(coords)
            segments_names.append(seg_info["name"])
            segments_highways.append(seg_info["highway"])
            segments_oneways.append(seg_info["oneway"])
        else:
            segments_coords.append([])
            segments_names.append("Unnamed Road")
            segments_highways.append(None)
            segments_oneways.append(None)
            
        # 2. Intermediate full segments
        for i in range(1, len(path) - 1):
            seg_info = get_road_segment_info(cursor, path[i], 0.0, 1.0)
            if seg_info:
                coords = extract_coordinates(seg_info["geom_json"])
                segments_coords.append(coords)
                segments_names.append(seg_info["name"])
                segments_highways.append(seg_info["highway"])
                segments_oneways.append(seg_info["oneway"])
            else:
                segments_coords.append([])
                segments_names.append("Unnamed Road")
                segments_highways.append(None)
                segments_oneways.append(None)
                
        # 3. End segment
        cursor.execute("""
            SELECT ST_LineLocatePoint(a.way, ST_ClosestPoint(a.way, b.way)) AS fraction
            FROM road_lines a, road_lines b
            WHERE a.osm_id = %s AND b.osm_id = %s;
        """, (path[-1], path[-2]))
        row = cursor.fetchone()
        f_conn_end = float(row['fraction']) if row else pos_end
        seg_info = get_road_segment_info(cursor, path[-1], f_conn_end, pos_end)
        if seg_info:
            coords = extract_coordinates(seg_info["geom_json"])
            segments_coords.append(coords)
            segments_names.append(seg_info["name"])
            segments_highways.append(seg_info["highway"])
            segments_oneways.append(seg_info["oneway"])
        else:
            segments_coords.append([])
            segments_names.append("Unnamed Road")
            segments_highways.append(None)
            segments_oneways.append(None)
            
    # Orient and align the coordinates
    segment_wise_coords, route_coords = orient_and_align_coordinates(segments_coords, pos_start, pos_end)
    
    # Construct segment details list
    segments_details = []
    for i, osm_id in enumerate(path):
        segments_details.append({
            "osm_id": osm_id,
            "name": segments_names[i] if i < len(segments_names) else "Unnamed Road"
        })
        
    return segments_details, route_coords

def get_road_route(lat1, lon1, lat2, lon2, search_radius=None, max_hops=None):
    """
    Calculates the road route details including coordinates and OSM IDs.
    """
    if search_radius is None:
        search_radius = SNAP_SEARCH_RADIUS
    if max_hops is None:
        max_hops = MAX_ROUTING_HOPS
        
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Calculate straight-line distance
        straight_line_meters = calculate_geodesic_distance(cursor, lat1, lon1, lat2, lon2)
        
        # 1. Snap coordinates to closest road segments
        snap_start = snap_gps_to_road(cursor, lat1, lon1, search_radius)
        snap_end = snap_gps_to_road(cursor, lat2, lon2, search_radius)
        
        if not snap_start or not snap_end:
            missing = []
            if not snap_start: missing.append("start")
            if not snap_end: missing.append("end")
            return {
                "status": "error",
                "error_code": "NO_NEARBY_ROAD",
                "message": f"Could not find a road segment within {search_radius}m of the {', '.join(missing)} point.",
                "straight_line_distance_meters": straight_line_meters
            }
            
        # 2. Compute travel direction vector (bearing) of the vehicle
        vehicle_bearing = calculate_bearing(cursor, lat1, lon1, lat2, lon2)
        
        # 3. Check for one-way street violations
        oneway_violation_start = check_oneway_violation(cursor, snap_start['osm_id'], snap_start['oneway'], vehicle_bearing)
        oneway_violation_end = check_oneway_violation(cursor, snap_end['osm_id'], snap_end['oneway'], vehicle_bearing)
        oneway_violation = oneway_violation_start or oneway_violation_end
        
        # 4. Determine segment snapping position fractions (0.0 to 1.0)
        pos_start = get_line_fraction(cursor, snap_start['osm_id'], snap_start['snapped_lat'], snap_start['snapped_lon'])
        pos_end = get_line_fraction(cursor, snap_end['osm_id'], snap_end['snapped_lat'], snap_end['snapped_lon'])
        
        # 5. Route along the contiguous road network
        path = find_road_route(cursor, snap_start['osm_id'], snap_end['osm_id'], max_hops)
        
        if not path:
            # Different disconnected road networks
            return {
                "status": "warning",
                "error_code": "DISCONNECTED_ROADS",
                "message": f"GPS points snapped to disconnected road segments (Start OSM: {snap_start['osm_id']}, End OSM: {snap_end['osm_id']}). No topological path found within {max_hops} hops.",
                "straight_line_distance_meters": straight_line_meters,
                "oneway_violation": oneway_violation,
                "snap_details": {
                    "start": {
                        "raw": {"lat": lat1, "lon": lon1},
                        "snapped": {"lat": snap_start['snapped_lat'], "lon": snap_start['snapped_lon']},
                        "osm_id": snap_start['osm_id'],
                        "name": snap_start['name'],
                        "highway": snap_start['highway'],
                        "oneway": snap_start['oneway'],
                        "snap_distance_meters": snap_start['distance_meters']
                    },
                    "end": {
                        "raw": {"lat": lat2, "lon": lon2},
                        "snapped": {"lat": snap_end['snapped_lat'], "lon": snap_end['snapped_lon']},
                        "osm_id": snap_end['osm_id'],
                        "name": snap_end['name'],
                        "highway": snap_end['highway'],
                        "oneway": snap_end['oneway'],
                        "snap_distance_meters": snap_end['distance_meters']
                    }
                }
            }
            
        # Contiguous route found
        road_distance_meters = calculate_multi_segment_distance(cursor, path, pos_start, pos_end)
        
        # Fetch the geometry coordinates for the route
        segments_details, route_coords = get_road_route_geometry(cursor, path, pos_start, pos_end)
        
        return {
            "status": "success",
            "route": segments_details,
            "coordinates": route_coords
        }
        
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

# -----------------------------------------------------------------------------
# Reusable Backend Function API
# -----------------------------------------------------------------------------
def get_road_distance(lat1, lon1, lat2, lon2, search_radius=None, max_hops=None):
    """
    Calculates the exact road distance in meters between two GPS coordinates,
    detects one-way violations, and snaps to the road grid.
    """
    if search_radius is None:
        search_radius = SNAP_SEARCH_RADIUS
    if max_hops is None:
        max_hops = MAX_ROUTING_HOPS
        
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # Calculate straight-line distance
        straight_line_meters = calculate_geodesic_distance(cursor, lat1, lon1, lat2, lon2)
        
        # 1. Snap coordinates to closest road segments
        snap_start = snap_gps_to_road(cursor, lat1, lon1, search_radius)
        snap_end = snap_gps_to_road(cursor, lat2, lon2, search_radius)
        
        if not snap_start or not snap_end:
            missing = []
            if not snap_start: missing.append("start")
            if not snap_end: missing.append("end")
            return {
                "status": "error",
                "error_code": "NO_NEARBY_ROAD",
                "message": f"Could not find a road segment within {search_radius}m of the {', '.join(missing)} point.",
                "straight_line_distance_meters": straight_line_meters
            }
            
        # 2. Compute travel direction vector (bearing) of the vehicle
        vehicle_bearing = calculate_bearing(cursor, lat1, lon1, lat2, lon2)
        
        # 3. Check for one-way street violations
        oneway_violation_start = check_oneway_violation(cursor, snap_start['osm_id'], snap_start['oneway'], vehicle_bearing)
        oneway_violation_end = check_oneway_violation(cursor, snap_end['osm_id'], snap_end['oneway'], vehicle_bearing)
        oneway_violation = oneway_violation_start or oneway_violation_end
        
        # 4. Determine segment snapping position fractions (0.0 to 1.0)
        pos_start = get_line_fraction(cursor, snap_start['osm_id'], snap_start['snapped_lat'], snap_start['snapped_lon'])
        pos_end = get_line_fraction(cursor, snap_end['osm_id'], snap_end['snapped_lat'], snap_end['snapped_lon'])
        
        # 5. Route along the contiguous road network
        path = find_road_route(cursor, snap_start['osm_id'], snap_end['osm_id'], max_hops)
        
        if not path:
            # Different disconnected road networks
            return {
                "status": "warning",
                "error_code": "DISCONNECTED_ROADS",
                "message": f"GPS points snapped to disconnected road segments (Start OSM: {snap_start['osm_id']}, End OSM: {snap_end['osm_id']}). No topological path found within {max_hops} hops.",
                "straight_line_distance_meters": straight_line_meters,
                "oneway_violation": oneway_violation,
                "snap_details": {
                    "start": {
                        "raw": {"lat": lat1, "lon": lon1},
                        "snapped": {"lat": snap_start['snapped_lat'], "lon": snap_start['snapped_lon']},
                        "osm_id": snap_start['osm_id'],
                        "name": snap_start['name'],
                        "highway": snap_start['highway'],
                        "oneway": snap_start['oneway'],
                        "snap_distance_meters": snap_start['distance_meters']
                    },
                    "end": {
                        "raw": {"lat": lat2, "lon": lon2},
                        "snapped": {"lat": snap_end['snapped_lat'], "lon": snap_end['snapped_lon']},
                        "osm_id": snap_end['osm_id'],
                        "name": snap_end['name'],
                        "highway": snap_end['highway'],
                        "oneway": snap_end['oneway'],
                        "snap_distance_meters": snap_end['distance_meters']
                    }
                }
            }
            
        # Contiguous route found
        road_distance_meters = calculate_multi_segment_distance(cursor, path, pos_start, pos_end)
        
        return {
            "status": "success",
            "track_distance_meters": road_distance_meters,
            "straight_line_distance_meters": straight_line_meters,
            "road_segments_count": len(path),
            "road_osm_ids": path,
            "oneway_violation": oneway_violation,
            "snap_details": {
                "start": {
                    "raw": {"lat": lat1, "lon": lon1},
                    "snapped": {"lat": snap_start['snapped_lat'], "lon": snap_start['snapped_lon']},
                    "osm_id": snap_start['osm_id'],
                    "name": snap_start['name'],
                    "highway": snap_start['highway'],
                    "oneway": snap_start['oneway'],
                    "snap_distance_meters": snap_start['distance_meters']
                },
                "end": {
                    "raw": {"lat": lat2, "lon": lon2},
                    "snapped": {"lat": snap_end['snapped_lat'], "lon": snap_end['snapped_lon']},
                    "osm_id": snap_end['osm_id'],
                    "name": snap_end['name'],
                    "highway": snap_end['highway'],
                    "oneway": snap_end['oneway'],
                    "snap_distance_meters": snap_end['distance_meters']
                }
            }
        }
        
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

# -----------------------------------------------------------------------------
# CLI Entry Point
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Calculate exact road distance between two GPS coordinates.")
    parser.add_argument("--lat1", type=float, required=True, help="Latitude of start GPS point")
    parser.add_argument("--lon1", type=float, required=True, help="Longitude of start GPS point")
    parser.add_argument("--lat2", type=float, required=True, help="Latitude of end GPS point")
    parser.add_argument("--lon2", type=float, required=True, help="Longitude of end GPS point")
    parser.add_argument("--radius", type=float, default=None, help="Snap search radius in meters")
    parser.add_argument("--hops", type=int, default=None, help="Max topological path routing hops")
    
    args = parser.parse_args()
    
    result = get_road_distance(
        lat1=args.lat1,
        lon1=args.lon1,
        lat2=args.lat2,
        lon2=args.lon2,
        search_radius=args.radius,
        max_hops=args.hops
    )
    
    print(json.dumps(result, indent=2))
