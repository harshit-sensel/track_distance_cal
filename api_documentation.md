# Developer API Reference: Railway Distance Calculation Service

This document provides a clean, concise API reference for integration. It documents the HTTP request format, parameter definitions, and all possible JSON response states (Success, Warning, and Error).

---

## Endpoint Specification

* **HTTP Method**: `GET`
* **Path**: `/api/v1/distance`
* **Content-Type**: `application/json`

---

## Query Parameters

| Parameter | Type | Required | Description | Example |
| :--- | :---: | :---: | :--- | :--- |
| **`lat1`** | `float` | **Yes** | Latitude of starting GPS point | `27.73813` |
| **`lon1`** | `float` | **Yes** | Longitude of starting GPS point | `75.77665` |
| **`lat2`** | `float` | **Yes** | Latitude of ending GPS point | `28.61255` |
| **`lon2`** | `float` | **Yes** | Longitude of ending GPS point | `77.11452` |
| **`radius`** | `float` | No | Overrides search snapping radius in meters (defaults to env) | `3000` |
| **`hops`** | `int` | No | Overrides maximum routing segments limit (defaults to env) | `150` |

---

## HTTP Responses & JSON Outputs

### 1. Success Response (HTTP 200)
Returned when a contiguous railway route is successfully found between the snapped GPS coordinates.

* **Sample Request**:
  `GET http://<your-server-ip>:8000/api/v1/distance?lat1=27.73813&lon1=75.77665&lat2=28.61255&lon2=77.11452`
  
* **JSON Response**:
  ```json
  {
    "status": "success",
    "track_distance_meters": 174059.53,
    "straight_line_distance_meters": 163251.32,
    "route_segments_count": 48,
    "route_osm_ids": [
      230035296,
      230035295,
      1180744347,
      77856037
    ],
    "snap_details": {
      "start": {
        "raw": {"lat": 27.73813, "lon": 75.77665},
        "snapped": {"lat": 27.737998, "lon": 75.776903},
        "osm_id": 230035296,
        "snap_distance_meters": 28.91
      },
      "end": {
        "raw": {"lat": 28.61255, "lon": 77.11452},
        "snapped": {"lat": 28.612327, "lon": 77.114855},
        "osm_id": 77856037,
        "snap_distance_meters": 41.02
      }
    }
  }
  ```

---

### 2. Warning Response (Disconnected Networks - HTTP 200)
Returned when coordinates snap to valid railway tracks, but those tracks are geographically disconnected (e.g. separated by different states with no topological rail path). The system falls back to the geodesic straight-line distance.

* **Sample Request**:
  `GET http://<your-server-ip>:8000/api/v1/distance?lat1=12.9784&lon1=77.5946&lat2=28.6430&lon2=77.2223&radius=3000&hops=5`

* **JSON Response**:
  ```json
  {
    "status": "warning",
    "error_code": "DISCONNECTED_RAILWAYS",
    "message": "GPS points snapped to disconnected railway segments (Start OSM: 1195581190, End OSM: 818377319). No topological path found within 5 hops.",
    "straight_line_distance_meters": 1734812.51,
    "snap_details": {
      "start": {
        "raw": {"lat": 12.9784, "lon": 77.5946},
        "snapped": {"lat": 12.992282, "lon": 77.600659},
        "osm_id": 1195581190,
        "snap_distance_meters": 1670.57
      },
      "end": {
        "raw": {"lat": 28.6430, "lon": 77.2223},
        "snapped": {"lat": 28.643792, "lon": 77.221841},
        "osm_id": 818377319,
        "snap_distance_meters": 95.86
      }
    }
  }
  ```

---

### 3. Error Responses (HTTP 400)

#### Case A: No Nearby Railway
Returned when the GPS coordinates are located far from the railway grid (exceeding the search radius).

* **JSON Response**:
  ```json
  {
    "status": "error",
    "error_code": "NO_NEARBY_RAILWAY",
    "message": "Could not find a railway segment within 1000m of the start point.",
    "straight_line_distance_meters": 12345.67
  }
  ```

#### Case B: Invalid Coordinates
Returned when coordinates are outside the mathematically valid geographic ranges (latitude `[-90, 90]` or longitude `[-180, 180]`).

* **JSON Response**:
  ```json
  {
    "status": "error",
    "error_code": "INVALID_COORDINATES",
    "message": "Invalid start coordinates: (100.0, 77.5946). Coordinates must be within [-90, 90] and [-180, 180]."
  }
  ```

---

## Curl Integration Sample
```bash
curl -X GET "http://localhost:8000/api/v1/distance?lat1=27.73813&lon1=75.77665&lat2=28.61255&lon2=77.11452"
```
