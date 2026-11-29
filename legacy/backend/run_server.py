import os
import subprocess
import sys

os.environ["AIRTRACE_REALTIME"] = "1"
os.environ["PYTHONUNBUFFERED"] = "1"

# Re-exec with uvicorn
sys.exit(subprocess.call([
    sys.executable, "-m", "uvicorn", "main:app",
    "--host", "0.0.0.0",
    "--port", os.environ.get("AIRTRACE_PORT", "8085"),
    "--log-level", "info",
]))
