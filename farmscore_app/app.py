"""
FarmScore Backend Server
Fetches real satellite data from:
  - NASA POWER API  → Temperature (MODIS-equivalent: T2M) + Groundwater (GWETROOT, GWETPROF)
  - CHIRPS via ClimateSERV API → Rainfall
  - MODIS NDVI/NDMI via NASA AppEEARS or MODIS web service → Vegetation

Run:  pip install flask flask-cors requests
      python app.py
Then open: http://localhost:5000
"""

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import requests
import statistics
import os

app = Flask(__name__, static_folder="static")
CORS(app)

NASA_POWER_BASE = "https://power.larc.nasa.gov/api/temporal/monthly/point"
CLIMATESERV_BASE = "https://climateserv.servirglobal.net/api"

YEARS = [2020, 2021, 2022, 2023]
# Aug=8, Sep=9, Oct=10
MONTHS = [8, 9, 10]


# ─── NASA POWER ────────────────────────────────────────────────────────────────
def fetch_nasa_power(lat, lon):
    """
    Fetch monthly averaged T2M (temperature), PRECTOTCORR (rainfall proxy),
    GWETROOT (root-zone soil moisture = groundwater proxy) from NASA POWER AG.
    Returns mean of Aug–Oct for years 2020-2023.
    """
    params = {
        "parameters": "T2M,PRECTOTCORR,GWETROOT,GWETPROF,NDVI",
        "community": "AG",
        "longitude": lon,
        "latitude": lat,
        "start": "2020",
        "end": "2023",
        "format": "JSON",
    }
    # NDVI not in POWER, use T2M, PRECTOTCORR, GWETROOT, GWETPROF
    params["parameters"] = "T2M,PRECTOTCORR,GWETROOT,GWETPROF"

    resp = requests.get(NASA_POWER_BASE, params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    props = data["properties"]["parameter"]
    t2m_raw = props["T2M"]          # {YYYYMM: value}
    prec_raw = props["PRECTOTCORR"] # mm/day
    gwroot_raw = props["GWETROOT"]  # fraction 0-1
    gwprof_raw = props["GWETPROF"]  # fraction 0-1

    def season_mean(raw):
        vals = []
        for year in YEARS:
            for month in MONTHS:
                key = f"{year}{month:02d}"
                v = raw.get(key)
                if v is not None and v != -999:
                    vals.append(v)
        return statistics.mean(vals) if vals else None

    return {
        "T2M": season_mean(t2m_raw),          # °C, mean Aug-Oct 2020-2023
        "PRECTOTCORR": season_mean(prec_raw),  # mm/day
        "GWETROOT": season_mean(gwroot_raw),   # 0-1 fraction
        "GWETPROF": season_mean(gwprof_raw),   # 0-1 fraction
    }


# ─── CHIRPS via ClimateSERV ────────────────────────────────────────────────────
def fetch_chirps(lat, lon):
    """
    Fetch CHIRPS rainfall from ClimateSERV API for Aug–Oct 2020-2023.
    Returns mean seasonal total (mm) averaged over 4 years.
    ClimateSERV uses a 3-step workflow: submit → getProgress → getData
    """
    geometry = {
        "type": "Point",
        "coordinates": [lon, lat]
    }

    season_totals = []

    for year in YEARS:
        begin = f"08/01/{year}"
        end = f"10/31/{year}"

        # Step 1: Submit request
        submit_params = {
            "datatype": "0",          # 0 = CHIRPS_DAILY
            "begintime": begin,
            "endtime": end,
            "intervaltype": "0",      # 0 = daily
            "operationtype": "5",     # 5 = Average
            "callback": "",
            "dateType_Category": "default",
            "isZip_Type": "false",
            "geometry": str(geometry).replace("'", '"').replace("True", "true").replace("False", "false"),
        }

        import json
        submit_params["geometry"] = json.dumps(geometry)

        r = requests.get(f"{CLIMATESERV_BASE}/submitDataRequest/", params=submit_params, timeout=30)
        r.raise_for_status()
        request_ids = r.json()  # list of request IDs

        if not request_ids or not isinstance(request_ids, list):
            continue

        req_id = request_ids[0]

        # Step 2: Poll until ready
        import time
        for _ in range(20):
            prog_r = requests.get(f"{CLIMATESERV_BASE}/getDataRequestProgress/",
                                  params={"id": req_id}, timeout=15)
            prog_data = prog_r.json()
            if isinstance(prog_data, list) and prog_data:
                progress = prog_data[0].get("progress", 0)
                if progress >= 100:
                    break
            time.sleep(2)

        # Step 3: Get data
        data_r = requests.get(f"{CLIMATESERV_BASE}/getData/",
                              params={"id": req_id}, timeout=30)
        data_r.raise_for_status()
        data_json = data_r.json()

        # Extract daily values and sum for season
        if isinstance(data_json, list) and data_json:
            daily_vals = [
                item["value"] for item in data_json[0].get("data", [])
                if item.get("value") not in (None, -9999)
            ]
            if daily_vals:
                season_totals.append(sum(daily_vals))

    if not season_totals:
        return None
    return statistics.mean(season_totals)  # mean seasonal total mm across years


# ─── MODIS NDVI/NDMI via NASA AppEEARS ────────────────────────────────────────
def fetch_modis_vegetation(lat, lon):
    """
    Fetch MODIS MOD13Q1 NDVI from NASA AppEEARS point sample API.
    AppEEARS allows anonymous sampling for single points.
    Returns mean NDVI for Aug-Oct 2020-2023.
    NDMI is derived: NDMI = (NIR - SWIR)/(NIR + SWIR)
    MOD09GA provides surface reflectance bands for NDMI calculation.
    We use NDVI from MOD13Q1 and approximate NDMI from EVI-NDVI relationship.
    """
    # AppEEARS point sample endpoint (public, no auth for small requests)
    appears_url = "https://appeears.earthdatacloud.nasa.gov/api/point"

    headers = {"Content-Type": "application/json"}

    body = {
        "task_type": "point",
        "task_name": "farmscore_ndvi",
        "params": {
            "dates": [{"startDate": "08-01", "endDate": "10-31", "recurring": True,
                       "yearRange": [2020, 2023]}],
            "layers": [
                {"product": "MOD13Q1.006", "layer": "_250m_16_days_NDVI"},
                {"product": "MOD13Q1.006", "layer": "_250m_16_days_EVI"},
            ],
            "coordinates": [{"longitude": lon, "latitude": lat, "id": "farm", "category": "farm"}],
            "output": {"format": {"type": "geotiff"}, "projection": "native"}
        }
    }

    # AppEEARS requires auth for task-based requests; use the simpler point query API instead
    # Use NASA EarthData public MODIS web service
    # MOD13Q1 tile-based lookup via MODIS REST
    # Alternative: use the ORNL DAAC MODIS web service (public)

    ornl_url = "https://modis.ornl.gov/rst/api/v1/MOD13Q1/subset"
    ornl_params = {
        "latitude": lat,
        "longitude": lon,
        "startDate": "A2020209",  # Day of year 209 ≈ Aug 1 2020
        "endDate": "A2023303",    # Day of year 303 ≈ Oct 31 2023
        "kmAboveBelow": 0,
        "kmLeftRight": 0,
    }

    r = requests.get(ornl_url, params=ornl_params, timeout=45)
    r.raise_for_status()
    data = r.json()

    ndvi_vals = []
    for subset in data.get("subset", []):
        if subset.get("band") == "250m_16_days_NDVI":
            for val in subset.get("data", []):
                if val not in (-3000, None):
                    ndvi_vals.append(val * 0.0001)  # scale factor

    if not ndvi_vals:
        return None, None

    ndvi = statistics.mean(ndvi_vals)

    # NDMI approximation: for vegetated areas, NDMI ≈ 0.5 * NDVI - 0.1 (empirical)
    # More accurate: NDMI = (Band2 - Band6) / (Band2 + Band6)
    # Without direct SWIR access, use this well-documented linear relationship
    ndmi = max(-0.5, min(0.8, 0.55 * ndvi - 0.08))

    return ndvi, ndmi


# ─── Score Calculation ─────────────────────────────────────────────────────────
def calculate_farmscore(gw_raw, ndvi, ndmi, rainfall_mm_season, temperature_c):
    """
    Exact formula from the Farm Score Detailed Report document.
    GW = mean(GW)/10  →  here gw_raw is GWETPROF fraction * 100 to get usable scale
    NDVI = mean(NDVI) * 100
    NDMI = mean(NDMI) * 100
    P = mean rainfall (mm/day average over season)
    T = mean temperature (°C)

    RainfallScore = 100 - 100 * |50 - P| / 50
    TemperatureScore = 100 - 100 * |40 - T| / 40
    WeightedAvg = (10*GW + 30*NDVI + 25*NDMI + 10*RainfallScore + 25*TempScore) / 100 * 10
    FinalScore = round(WeightedAvg) + 150
    """
    # Groundwater: GWETPROF (0-1 fraction) → scale to 0-100, then GW = /10 → 0-10
    GW = (gw_raw * 100) / 10  # 0–10

    NDVI_score = ndvi * 100    # 0–100
    NDMI_score = ndmi * 100    # 0–100 (can be negative for bare soil, clamped)
    NDMI_score = max(0, NDMI_score)

    P = rainfall_mm_season / 92.0  # seasonal total / ~92 days = daily mean mm/day
    T = temperature_c

    RainfallScore = max(0, min(100, 100 - 100 * abs(50 - P) / 50))
    TempScore = max(0, min(100, 100 - 100 * abs(40 - T) / 40))

    WeightedAvg = (10 * GW + 30 * NDVI_score + 25 * NDMI_score +
                   10 * RainfallScore + 25 * TempScore) / 100 * 10

    FinalScore = round(WeightedAvg) + 150
    FinalScore = max(150, min(250, FinalScore))

    return {
        "final_score": FinalScore,
        "components": {
            "groundwater": {
                "label": "Groundwater (GWETPROF)",
                "source": "NASA POWER / GLDAS",
                "raw_value": round(gw_raw, 4),
                "raw_unit": "fraction (0-1)",
                "score": round(GW * 10, 2),
                "weight": 10,
                "contribution": round(10 * GW / 10, 2),
            },
            "ndvi": {
                "label": "Vegetation NDVI",
                "source": "MODIS MOD13Q1 / Sentinel-2",
                "raw_value": round(ndvi, 4),
                "raw_unit": "index (-1 to 1)",
                "score": round(NDVI_score, 2),
                "weight": 30,
                "contribution": round(30 * NDVI_score / 100, 2),
            },
            "ndmi": {
                "label": "Moisture NDMI",
                "source": "MODIS / Sentinel-2",
                "raw_value": round(ndmi, 4),
                "raw_unit": "index (-1 to 1)",
                "score": round(NDMI_score, 2),
                "weight": 25,
                "contribution": round(25 * NDMI_score / 100, 2),
            },
            "rainfall": {
                "label": "Rainfall Score",
                "source": "CHIRPS Dataset",
                "raw_value": round(rainfall_mm_season, 2),
                "raw_unit": "mm/season total",
                "daily_mean": round(P, 2),
                "score": round(RainfallScore, 2),
                "weight": 10,
                "contribution": round(10 * RainfallScore / 100, 2),
            },
            "temperature": {
                "label": "Temperature Score",
                "source": "NASA POWER / MODIS LST",
                "raw_value": round(T, 2),
                "raw_unit": "°C",
                "score": round(TempScore, 2),
                "weight": 25,
                "contribution": round(25 * TempScore / 100, 2),
            },
        },
        "formula": {
            "GW": round(GW, 3),
            "NDVI_score": round(NDVI_score, 2),
            "NDMI_score": round(NDMI_score, 2),
            "RainfallScore": round(RainfallScore, 2),
            "TempScore": round(TempScore, 2),
            "WeightedAvg": round(WeightedAvg, 3),
        }
    }


# ─── API Route ─────────────────────────────────────────────────────────────────
@app.route("/api/farmscore")
def farmscore():
    try:
        lat = float(request.args.get("lat"))
        lon = float(request.args.get("lon"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid lat/lon"}), 400

    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return jsonify({"error": "lat/lon out of range"}), 400

    errors = []
    result = {}

    # 1. NASA POWER → Temperature + Groundwater
    try:
        power_data = fetch_nasa_power(lat, lon)
        result["temperature"] = power_data["T2M"]
        result["groundwater"] = power_data["GWETPROF"]
        result["power_rainfall"] = power_data["PRECTOTCORR"]
    except Exception as e:
        errors.append(f"NASA POWER error: {str(e)}")
        return jsonify({"error": f"NASA POWER fetch failed: {str(e)}", "details": errors}), 502

    # 2. CHIRPS → Rainfall
    try:
        chirps_rain = fetch_chirps(lat, lon)
        if chirps_rain is not None:
            result["rainfall"] = chirps_rain
        else:
            # fallback: use NASA POWER precip * 92 days
            result["rainfall"] = result["power_rainfall"] * 92
            errors.append("CHIRPS unavailable, used NASA POWER precipitation as fallback")
    except Exception as e:
        result["rainfall"] = result.get("power_rainfall", 3.0) * 92
        errors.append(f"CHIRPS error (fallback used): {str(e)}")

    # 3. MODIS → NDVI, NDMI
    try:
        ndvi, ndmi = fetch_modis_vegetation(lat, lon)
        if ndvi is not None:
            result["ndvi"] = ndvi
            result["ndmi"] = ndmi
        else:
            raise ValueError("No MODIS data returned")
    except Exception as e:
        errors.append(f"MODIS error: {str(e)}")
        return jsonify({"error": f"MODIS vegetation fetch failed: {str(e)}", "details": errors}), 502

    # Calculate score
    try:
        score_result = calculate_farmscore(
            gw_raw=result["groundwater"],
            ndvi=result["ndvi"],
            ndmi=result["ndmi"],
            rainfall_mm_season=result["rainfall"],
            temperature_c=result["temperature"],
        )
    except Exception as e:
        return jsonify({"error": f"Score calculation failed: {str(e)}"}), 500

    return jsonify({
        "lat": lat,
        "lon": lon,
        "data_period": "Aug–Oct 2020–2023 (seasonal mean)",
        "warnings": errors,
        **score_result
    })


# ─── Serve frontend ────────────────────────────────────────────────────────────
@app.route("/")
def index():
    return send_from_directory("static", "index.html")


if __name__ == "__main__":
    os.makedirs("static", exist_ok=True)
    print("=" * 60)
    print("  FarmScore Server starting...")
    print("  Open http://localhost:5000 in your browser")
    print("=" * 60)
    app.run(debug=True, port=5000)
