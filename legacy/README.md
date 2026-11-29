# AirTrace - Complete Software Development Plan

## Overview
AirTrace is a comprehensive Wi-Fi sensing and mapping platform that enables wireless coverage mapping, AI/ML prediction, dead-zone detection, security analysis, and presence/motion analytics. The platform is designed to be built first with simulation/CSV data, then incrementally integrated with real hardware (Raspberry Pi, Wi-Fi scanners, CSI readers) without requiring a redesign.

## Project Structure
```
AIRTRACE/
├── backend/          # FastAPI backend
│   ├── main.py       # Entry point
│   ├── api/          # API routes
│   ├── models/       # SQLAlchemy models
│   ├── schemas/      # Pydantic schemas
│   ├── services/     # Business logic
│   ├── requirements.txt
│   └── ...
├── frontend/         # React + Vite frontend
│   ├── src/
│   ├── package.json
│   └── vite.config.js
├── data/             # Data directories
│   ├── raw/          # Raw measurement data
│   ├── processed/    # Processed data
│   └── datasets/     # Dataset files
├── ml_models/        # Trained ML models
├── tests/            # Unit and integration tests
├── docs/             # Documentation
└── README.md
```

## 8-Week Development Timeline

| Week | Deliverables |
|------|-------------|
| 1 | Project setup, Git, Python environment, FastAPI skeleton and SQLite |
| 2 | Database models, schemas, simulation engine and CSV import |
| 3 | Wireless mapping, IDW baseline, heatmap and dead-zone detection |
| 4 | KNN/Random Forest prediction and MAE/RMSE evaluation |
| 5 | Authorized registry, security comparison and explainable alerts |
| 6 | AirTrace Sense simulation, feature pipeline and initial classifier |
| 7 | React dashboard and full API integration |
| 8 | Real-time updates, testing, bug fixes, documentation and demo prep |

## Phase Summary

### Phase 1-2: Project & Database
- Python FastAPI backend with SQLite
- SQLAlchemy models for: wifi_measurements, authorized_networks, security_alerts, sensing_data, system_sessions
- Pydantic schemas for input/output validation

### Phase 3: Data Ingestion
- **Simulation Collector**: Generate realistic Wi-Fi measurements with coordinates, RSSI, timestamps
- **CSV Collector**: Upload and validate Wi-Fi measurement CSV files
- **Common Interface**: Plug-in architecture for future collectors

### Phase 4: Wireless Mapping
- Inverse Distance Weighting (IDW) baseline interpolation
- K-Nearest Neighbors (KNN) regression
- Random Forest regression
- MAE/RMSE evaluation with train/validation/test split
- Interactive heatmap visualization

### Phase 5: Dead-Zone Detection
- Configurable RSSI thresholds (Strong/Moderate/Weak/Dead Zone)
- Grid-based analysis of coverage quality
- Configurable threshold settings

### Phase 6: AI/ML Pipelines
- **Coverage Prediction**: X,Y coordinates → predicted RSSI using IDW, KNN, Random Forest
- **Presence/Motion**: Variance/mean change/amplitude features → EMPTY/PRESENT/MOVEMENT classification

### Phase 7: Security Engine
- Authorized network registry (SSID/BSSID/Security/Channel)
- Network comparison and risk scoring (0-100)
- Explainable alerts showing why alerts were generated
- LOW/MEDIUM/HIGH risk levels

### Phase 8: AirTrace Sense
- Presence detection (EMPTY/PRESENT/MOVEMENT)
- Movement level (NONE/LOW/MEDIUM/HIGH)
- Confidence scoring (0-100)
- Data source labeling (SIMULATION/CSV/LIVE/CSI)
- APIs: GET /api/sense/status, GET /api/sense/history, POST /api/sense/simulate, POST /api/sense/import

### Phase 9-12: API & Frontend
- Complete FastAPI REST API with all endpoints
- React dashboard with:
  - Wireless coverage map
  - Network list and management
  - AI prediction results
  - Security alerts and registry
  - AirTrace Sense status
  - Real-time updates
  - Settings panel

## Getting Started

### Prerequisites
- Python 3.10+
- Node.js 18+
- Git

### Installation

#### Backend
```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload
```

#### Frontend
```bash
cd frontend
npm install
npm run dev
```

### Database Initialization
```bash
cd backend
python -m alembic init migrations  # Optional: for migrations
# Or create tables directly:
python -c "from models.database import Base, engine; Base.metadata.create_all(bind=engine)"
```

## API Endpoints

### Dashboard
- `GET /api/dashboard/overview` - Summary dashboard data
- `GET /api/dashboard/networks` - Wi-Fi measurements
- `GET /api/dashboard/security/alerts` - Security alerts
- `GET /api/dashboard/sense/status` - AirTrace Sense status

### Mapping
- `GET /api/mapping/heatmap` - RSSI heatmap data
- `GET /api/mapping/deadzones` - Dead zone analysis
- `POST /api/mapping/predict/idw` - IDW prediction
- `POST /api/mapping/predict/knn` - KNN prediction

### Prediction
- `GET /api/prediction/results?x=1.0&y=2.0&method=idw` - RSSI prediction at coordinate
- `POST /api/prediction/train` - Train ML model
- `GET /api/prediction/compare` - Compare methods

### Security
- `GET /api/security/alerts` - Security alerts
- `POST /api/security/analyze` - Analyze network security
- `GET /api/security/registry` - Authorized networks

### AirTrace Sense
- `GET /api/sense/status` - Current presence/movement status
- `GET /api/sense/history` - Sensing history
- `POST /api/sense/simulate` - Simulate presence/movement
- `POST /api/sense/import` - Import sensing data

### Networks
- `GET /api/networks` - List networks
- `POST /api/networks/import` - Import CSV data

## Data Model Key Tables

| Table | Key Fields |
|-------|-----------|
| `wifi_measurements` | timestamp, room_id, x, y, ssid, bssid, rssi, channel, band, security, source |
| `authorized_networks` | ssid, bssid, security, expected_channel, is_active |
| `security_alerts` | risk_score, alert_type, reason, status |
| `sensing_data` | presence, movement_level, confidence, features |
| `system_sessions` | name, start_time, end_time, description |

## Hardware Integration Roadmap

After the software phase completes, hardware integration replaces data collectors:

1. **Raspberry Pi Wi-Fi Scanner** → replaces `SimulationCollector`
2. **Compatible CSI Readers** → replaces with `WiFiScannerCollector` / `CSICollector`
3. **Advanced Sensing Hardware** → integrates via `Sense` module's source labeling

The database, AI, security engine and dashboard should not need redesign when replacing collectors.

## Testing
- Unit tests for interpolation, RSSI classification and risk calculation
- API tests for validation and error handling
- CSV tests for invalid columns and missing values
- ML tests for reproducible splits and metric calculations
- Frontend tests for loading, empty and error states

## Current full-stack demo

The implementation in this repository now provides a RuView-inspired operator dashboard while keeping AirTrace's mapping, prediction, defensive-security, and sensing scope. It seeds a clearly labelled simulated survey on first startup so the system can be demonstrated without hardware.

Start the API from `AIRTRACE/backend`:

```powershell
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload --port 8000
```

Then start the React operator dashboard from `AIRTRACE/frontend`:

```powershell
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. The frontend reads `VITE_API_URL` when supplied; otherwise it uses `http://127.0.0.1:8000/api`.

The main live API routes are:

- `GET /api/dashboard/overview`, `GET /api/networks`, `POST /api/networks/simulate`
- `GET /api/mapping/heatmap`, `GET /api/mapping/deadzones`
- `POST /api/prediction/train`, `GET /api/prediction/results`
- `GET /api/security/alerts`, `GET /api/security/registry`
- `GET /api/sense/status`, `GET /api/sense/history`, `POST /api/sense/simulate`

## Trained AI/ML models

The project serves the five artifacts in `AirTrace_Complete_Models_v2/models` (the folder next to this repository). The backend loads each one lazily on first use, validates its declared feature contract, and caches it for the process lifetime.

| Model id | Artifact | Task | Input | Output | Reported metric |
|---|---|---|---|---|---|
| `activity` | `rf_activity/airtrace_activity_model.joblib` | Classification | 416 CSI features (30-sample window) | 10 activities (standing, squatting, jumping jack, …) | Accuracy 0.9558 · weighted F1 0.9557 |
| `presence` | `person_presence/airtrace_presence_model.joblib` | Classification | 1536 CSI features (25-sample window) | empty / moving / present / unlabeled | — |
| `lofi_localization` | `lofi_localization/airtrace_lofi_localization.joblib` | Regression | 64-value fingerprint | x, y in metres | Mean error 0.0126 m · R² 0.997 |
| `lab3d_localization` | `lab3d/airtrace_localization_models.joblib` | Regression | 520 WAP RSSIs (UJIIndoorLoc, +100 = missing) | latitude, longitude, floor | Mean error 12.1487 m · floor accuracy 0.7803 |
| `rssi_regression` | `lab3d/airtrace_rssi_model.joblib` | Regression | 2 features | 3 unlabeled outputs | Inspection artifact only |

The artifacts were trained with scikit-learn 1.6.1 and the two voting classifiers reference `sklearn._loss`, which newer releases removed — `requirements.txt` pins `scikit-learn==1.6.1` so the pickles load.

Set `AIRTRACE_MODELS_DIR` if the bundle lives somewhere else (the default is `../AirTrace_Complete_Models_v2/models` relative to this repository).

```powershell
$env:AIRTRACE_MODELS_DIR = "E:\path\to\AirTrace_Complete_Models_v2\models"
```

### Model API

- `GET /api/models` — registry: feature contract, classes, reported metrics, availability
- `GET /api/models/{id}` — one model's detail
- `GET /api/models/{id}/sample?seed=7` — example vector drawn from the model's training statistics
- `POST /api/models/{id}/predict` — `{"features": [...]}` or `{"instances": [[...], [...]]}`
- `POST /api/models/{id}/predict/csv` — upload a CSV, one feature vector per row (header optional)

The dashboard's **AI models** page lists the registry, loads a sample vector, runs single or batch predictions, shows class probabilities, and accepts a CSV for batch scoring.

The models are dataset-specific: the classifiers expect CSI-derived feature windows and the Lab3D models use UJIIndoorLoc fingerprints. They are exposed for evaluation and demos; live RSSI readings are not silently reshaped into CSI features.

## Demo Scenarios
- Normal environment: Networks displayed without unjustified high-risk alerts
- Weak coverage area: Dead-zone classification works correctly
- Unrecognized configuration: Explainable security alerts generated
- Coverage prediction: Model comparison with MAE/RMSE results
- Presence simulation: EMPTY/PRESENT and movement state displayed
