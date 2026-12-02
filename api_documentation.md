# API Documentation: Indian Railway & Road Distance Calculator

This document provides the complete REST API reference for the **Unified Indian Rail & Road Map-Matching API** (`v2.0.0`), powered by PostGIS spatial matching and topological routing.

---

## 1. Railway Distance API

Calculates the exact continuous railway track distance in meters across **2 or more ordered GPS coordinates**. Internally applies a stationary anchor filter (`1000 m`), multi-candidate track snapping (`1000 m` search radius, `25 m` parallel-track margin, auto-skipping off-rail spikes on `> 2`-point trips), Viterbi global map-matching with bounded Dijkstra routing, flyover layer-crossing protection, and exact segment slicing.

### Endpoint
`POST http://railapi.sensel.in/api/v1/distance/rail`

### Headers
- `Content-Type: application/json`

### Request Body (`RailTripRequest`)

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `points` | `array<RailPoint>` | Yes | Ordered array of **2 or more** GPS points (`min_length=2`). Each item requires `lat` (`float`, `-90..90`) and `lon` (`float`, `-180..180`). |

### Sample Request (cURL)

```bash
curl -X POST "http://railapi.sensel.in/api/v1/distance/rail" \
  -H "Content-Type: application/json" \
  -d '{
    "points": [
      { "lat": 27.73813, "lon": 75.77665 },
      { "lat": 28.61255, "lon": 77.11452 }
    ]
  }'
```

### Sample Response (JSON)

```json
{
  "status": "success",
  "track_distance_meters": 171778.05484668873,
  "straight_line_distance_meters": 163251.3246309,
  "input_points_count": 2,
  "points_count": 2,
  "skipped_stationary_count": 0,
  "skipped_off_rail_count": 0,
  "skipped_off_rail_points": [],
  "legs_count": 1,
  "route_segments_count": 47,
  "route_osm_ids": [
    230035296,
    230035295,
    1180744347,
    1180744348
  ]
}
```

### Output Parameters

| Name | Description |
| :--- | :--- |
| `status` | Response status flag (`success`, `warning`, or `error`). Errors return HTTP `400` with `detail` containing `error_code` (`INVALID_COORDINATES`, `NO_NEARBY_RAILWAY`, `DATABASE_CONNECTION_ERROR`, `UNEXPECTED_ERROR`). Disconnected paths return `status: "warning"` with `error_code: "DISCONNECTED_RAILWAYS"`. |
| `track_distance_meters` | Total sliced distance traveled along the matched railway track network in meters. |
| `straight_line_distance_meters` | Sum of geodesic straight-line distances in meters across consecutive kept points. |
| `input_points_count` | Total number of GPS points submitted in the request `points` array. |
| `points_count` | Number of valid points kept and routed after stationary (`< 1000 m`) and off-rail (`> 1000 m`) filtering. |
| `skipped_stationary_count` | Number of consecutive points skipped by the `1000 m` stationary anchor filter. |
| `skipped_off_rail_count` | Number of points automatically skipped on multi-point trips (`> 2` input points) because no railway track existed within `1000 m`. |
| `skipped_off_rail_points` | List of skipped off-rail points (`{"index": int, "lat": float, "lon": float}` using the 0-based input array index). |
| `legs_count` | Number of routed legs between kept points (`points_count - 1`). |
| `route_segments_count` | Total count of railway segments traversed along the matched route. |
| `route_osm_ids` | Ordered array of OpenStreetMap railway segment IDs (`int`) forming the full path. |

---

## 2. Railway Route API

Calculates the continuous railway route across **2 or more ordered GPS coordinates** and returns the point-filtering summary plus the chronological polyline coordinates for map rendering.

### Endpoint
`POST http://railapi.sensel.in/api/v1/route/rail`

### Headers
- `Content-Type: application/json`

### Request Body (`RailTripRequest`)

| Field | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `points` | `array<RailPoint>` | Yes | Ordered array of **2 or more** GPS points (`min_length=2`). Each item requires `lat` (`float`) and `lon` (`float`). |

### Sample Request (cURL)

```bash
curl -X POST "http://railapi.sensel.in/api/v1/route/rail" \
  -H "Content-Type: application/json" \
  -d '{
    "points": [
      { "lat": 18.744537, "lon": 73.428730 },
      { "lat": 18.758108, "lon": 73.383112 }
    ]
  }'
```

### Sample Response (JSON)

```json
{
  "status": "success",
  "input_points_count": 2,
  "points_count": 2,
  "skipped_stationary_count": 0,
  "skipped_off_rail_count": 0,
  "skipped_off_rail_points": [],
  "coordinates": [
    {
      "lat": 18.7447627,
      "lon": 73.4286915
    },
    {
      "lat": 18.7447925,
      "lon": 73.4284163
    },
    {
      "lat": 18.758026624,
      "lon": 73.383189237
    }
  ]
}
```

### Output Parameters

| Name | Description |
| :--- | :--- |
| `status` | Response status flag (`success`, `warning`, or `error`). HTTP `400` on `error`. |
| `input_points_count` | Total number of GPS points submitted in the request `points` array. |
| `points_count` | Number of valid points kept and routed after stationary (`< 1000 m`) and off-rail (`> 1000 m`) filtering. |
| `skipped_stationary_count` | Number of consecutive points skipped by the `1000 m` stationary anchor filter. |
| `skipped_off_rail_count` | Number of points automatically skipped on multi-point trips (`> 2` input points) because no railway track existed within `1000 m`. |
| `skipped_off_rail_points` | List of skipped off-rail points (`{"index": int, "lat": float, "lon": float}` using the 0-based input array index). |
| `coordinates` | Chronologically ordered array of `{"lat": float, "lon": float}` points tracing the continuous sliced railway route. |

---

## 3. Road Distance API

Calculates the exact road network distance in meters between two GPS coordinates, using PostGIS road snapping, one-way detection, and bounded Dijkstra pathfinding.

### Endpoint
`GET http://railapi.sensel.in/api/v1/distance/road?lat1={lat1}&lon1={lon1}&lat2={lat2}&lon2={lon2}`

### Query Parameters

| Name | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `lat1` | `float` | Yes | Latitude of starting GPS coordinate. Example: `12.9716` |
| `lon1` | `float` | Yes | Longitude of starting GPS coordinate. Example: `77.5946` |
| `lat2` | `float` | Yes | Latitude of destination GPS coordinate. Example: `12.9352` |
| `lon2` | `float` | Yes | Longitude of destination GPS coordinate. Example: `77.6245` |
| `radius` | `float` | No | Optional snap search radius in meters (defaults to `.env` `SNAP_SEARCH_RADIUS`). |
| `hops` | `int` | No | Optional max topological routing hops (defaults to `.env` `MAX_ROUTING_HOPS`). |

### Sample Response (JSON)

```json
{
  "status": "success",
  "track_distance_meters": 7076.286479377518,
  "straight_line_distance_meters": 5171.23574574,
  "road_segments_count": 33,
  "road_osm_ids": [
    23029710,
    45308260,
    1302194007
  ],
  "oneway_violation": true,
  "snap_details": {
    "start": {
      "raw": {
        "lat": 12.9716,
        "lon": 77.5946
      },
      "snapped": {
        "lat": 12.971848199676257,
        "lon": 77.59469739999999
      },
      "osm_id": 23029710,
      "name": "Vittal Mallya Road",
      "highway": "tertiary",
      "oneway": "yes",
      "snap_distance_meters": 29.42172044
    },
    "end": {
      "raw": {
        "lat": 12.9352,
        "lon": 77.6245
      },
      "snapped": {
        "lat": 12.935222407971487,
        "lon": 77.62448084738938
      },
      "osm_id": 1302194007,
      "name": "Mahayogi Vemana Road",
      "highway": "primary",
      "oneway": "yes",
      "snap_distance_meters": 3.23493831
    }
  }
}
```

### Output Parameters

| Name | Description |
| :--- | :--- |
| `status` | Response status flag (`success`, `warning`, or `error`). Errors return HTTP `400`. |
| `track_distance_meters` | Total distance traveled along the road network grid in meters. |
| `straight_line_distance_meters` | Geodesic straight-line distance in meters between start and end coordinates. |
| `road_segments_count` | Total count of distinct road segments included in the calculated route. |
| `road_osm_ids` | Array of OpenStreetMap road segment IDs (`int`) forming the complete route path. |
| `oneway_violation` | Boolean indicating whether start or end travel bearing opposes a tagged `oneway` road direction. |
| `snap_details` | Object detailing `raw`, `snapped`, `osm_id`, `name`, `highway`, `oneway`, and `snap_distance_meters` for start and end points. |

---

## 4. Road Route API

Retrieves ordered road segment details and continuous route polyline coordinates between two GPS coordinates.

### Endpoint
`GET http://railapi.sensel.in/api/v1/route/road?lat1={lat1}&lon1={lon1}&lat2={lat2}&lon2={lon2}`

### Query Parameters

| Name | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `lat1` | `float` | Yes | Latitude of starting GPS coordinate. |
| `lon1` | `float` | Yes | Longitude of starting GPS coordinate. |
| `lat2` | `float` | Yes | Latitude of destination GPS coordinate. |
| `lon2` | `float` | Yes | Longitude of destination GPS coordinate. |
| `radius` | `float` | No | Optional snap search radius in meters (defaults to `.env` `SNAP_SEARCH_RADIUS`). |
| `hops` | `int` | No | Optional max topological routing hops (defaults to `.env` `MAX_ROUTING_HOPS`). |

### Sample Response (JSON)

```json
{
  "status": "success",
  "route": [
    {
      "osm_id": 23029710,
      "name": "Vittal Mallya Road"
    }
  ],
  "coordinates": [
    {
      "lat": 12.9718482,
      "lon": 77.5946974
    },
    {
      "lat": 12.9352224,
      "lon": 77.6244808
    }
  ]
}
```

### Output Parameters

| Name | Description |
| :--- | :--- |
| `status` | Response status flag (`success`, `warning`, or `error`). HTTP `400` on `error`. |
| `route` | List of road segment objects containing `osm_id` (`int`) and road `name` (`string`). |
| `coordinates` | Chronologically ordered array of `{"lat": float, "lon": float}` points mapping out the complete physical road route. |

---

## 5. Health Check API

Verifies API service operational status and identity.

### Endpoint
`GET http://railapi.sensel.in/health`

### Input Parameters
*No input parameters required.*

### Sample Response (JSON)

```json
{
  "status": "healthy",
  "service": "unified-rail-road-distance-calculator"
}
```

### Output Parameters

| Name | Description |
| :--- | :--- |
| `status` | Health state of the API service (`healthy`). |
| `service` | Name identifier of the API service (`unified-rail-road-distance-calculator`). |
