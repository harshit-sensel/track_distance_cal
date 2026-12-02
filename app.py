from typing import List
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from railway_tracker import get_railway_distance, get_railway_route
from road_tracker import get_road_distance, get_road_route

app = FastAPI(
    title="Unified Indian Rail & Road Map-Matching API",
    description="High-precision PostGIS Map-Matching and Dijkstra Routing engine for both Railways and Road networks.",
    version="2.0.0"
)

# Enable CORS so web applications can call the API directly
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RailPoint(BaseModel):
    lat: float = Field(..., description="Latitude of GPS coordinate")
    lon: float = Field(..., description="Longitude of GPS coordinate")


class RailTripRequest(BaseModel):
    points: List[RailPoint] = Field(..., min_length=2, description="Ordered list of 2 or more GPS coordinates")


def _handle_rail_result(result):
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result)
    return result


@app.post("/api/v1/distance/rail")
def calculate_railway_distance(payload: RailTripRequest):
    """
    Calculates the exact railway track distance in meters across an ordered list of 2 or more GPS coordinates.
    """
    result = get_railway_distance(
        points=[{"lat": p.lat, "lon": p.lon} for p in payload.points]
    )
    return _handle_rail_result(result)

@app.get("/api/v1/distance/road")
def calculate_road_distance(
    lat1: float = Query(..., description="Latitude of start GPS coordinate"),
    lon1: float = Query(..., description="Longitude of start GPS coordinate"),
    lat2: float = Query(..., description="Latitude of end GPS coordinate"),
    lon2: float = Query(..., description="Longitude of end GPS coordinate"),
    radius: float = Query(None, description="Snap search radius in meters (defaults to env)"),
    hops: int = Query(None, description="Max topological routing hops (defaults to env)")
):
    """
    Calculates the exact road grid distance in meters between two GPS coordinates,
    respecting one-way restrictions, vehicle bearing, and snapping parameters.
    """
    result = get_road_distance(
        lat1=lat1,
        lon1=lon1,
        lat2=lat2,
        lon2=lon2,
        search_radius=radius,
        max_hops=hops
    )
    
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result)
        
    return result

@app.post("/api/v1/route/rail")
def calculate_railway_route(payload: RailTripRequest):
    """
    Calculates the continuous railway track route and returns ordered segments and coordinates across 2 or more GPS points.
    """
    result = get_railway_route(
        points=[{"lat": p.lat, "lon": p.lon} for p in payload.points]
    )
    return _handle_rail_result(result)

@app.get("/api/v1/route/road")
def calculate_road_route(
    lat1: float = Query(..., description="Latitude of start GPS coordinate"),
    lon1: float = Query(..., description="Longitude of start GPS coordinate"),
    lat2: float = Query(..., description="Latitude of end GPS coordinate"),
    lon2: float = Query(..., description="Longitude of end GPS coordinate"),
    radius: float = Query(None, description="Snap search radius in meters (defaults to env)"),
    hops: int = Query(None, description="Max topological routing hops (defaults to env)")
):
    """
    Calculates the exact road route and returns ordered coordinates and segment details.
    """
    result = get_road_route(
        lat1=lat1,
        lon1=lon1,
        lat2=lat2,
        lon2=lon2,
        search_radius=radius,
        max_hops=hops
    )
    
    if result["status"] == "error":
        raise HTTPException(status_code=400, detail=result)
        
    return result

@app.get("/health")
def health_check():
    """Simple API health check endpoint."""
    return {"status": "healthy", "service": "unified-rail-road-distance-calculator"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=5432)
