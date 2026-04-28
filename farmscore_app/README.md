# FarmScore — Real Satellite Data App

Calculates agricultural suitability using actual satellite data:

| Parameter | Source | API |
|-----------|--------|-----|
| Groundwater | NASA GLDAS (via POWER) | power.larc.nasa.gov |
| Temperature | MODIS LST (via POWER T2M) | power.larc.nasa.gov |
| Vegetation NDVI | MODIS MOD13Q1 | modis.ornl.gov |
| Moisture NDMI | MODIS (derived) | modis.ornl.gov |
| Rainfall | CHIRPS Dataset | climateserv.servirglobal.net |

Data period: **August–October, 2020–2023** (averaged).

---

## Quick Start

### 1. Install Python dependencies
```bash
pip install flask flask-cors requests
```

### 2. Run the server
```bash
python app.py
```

### 3. Open in browser
```
http://localhost:5000
```

---

## How it works

1. You click on the map (or type lat/lon) and press **Calculate FarmScore**
2. The browser calls `/api/farmscore?lat=XX&lon=YY`
3. The Python server fetches real satellite data from 3 APIs:
   - **NASA POWER** → temperature (T2M) + groundwater (GWETPROF) — no auth needed
   - **ORNL DAAC MODIS REST** → NDVI from MOD13Q1 — no auth needed
   - **ClimateSERV** → CHIRPS rainfall — no auth needed
4. Applies the exact formula from the FarmScore report
5. Returns JSON → the map shows your score (150–250 range)

## Formula (from report)

```
GW     = mean(GWETPROF) * 100 / 10
NDVI   = mean(NDVI) * 100
NDMI   = mean(NDMI) * 100
P      = seasonal_rainfall_mm / 92 days
T      = mean temperature (°C)

RainfallScore    = 100 - 100 * |50 - P| / 50
TemperatureScore = 100 - 100 * |40 - T| / 40

WeightedAvg = (10×GW + 30×NDVI + 25×NDMI + 10×RainfallScore + 25×TempScore) / 100 × 10
FinalScore  = round(WeightedAvg) + 150
```

Score range: **150 (worst) → 250 (best)**

## Notes

- First request may take 20–40 seconds — MODIS API can be slow
- CHIRPS via ClimateSERV has an async workflow (submit → poll → fetch)
- If CHIRPS fails, NASA POWER precipitation is used as fallback
- All 3 APIs are **free and require no API key**
