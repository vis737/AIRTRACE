"""AirTrace REST API composition."""

from fastapi import APIRouter

from .dashboard import router as dashboard_router
from .mapping import router as mapping_router
from .networks import router as networks_router
from .prediction import router as prediction_router
from .security import router as security_router
from .sense import router as sense_router
from .ruview import router as ruview_router
from .ingest import router as ingest_router
from .models_ai import router as models_router
from .esp32 import router as esp32_router
from .inference import router as inference_router


api_router = APIRouter()
api_router.include_router(dashboard_router)
api_router.include_router(networks_router)
api_router.include_router(mapping_router)
api_router.include_router(prediction_router)
api_router.include_router(security_router)
api_router.include_router(sense_router)
api_router.include_router(ruview_router)
api_router.include_router(ingest_router)
api_router.include_router(models_router)
api_router.include_router(esp32_router)
api_router.include_router(inference_router)
