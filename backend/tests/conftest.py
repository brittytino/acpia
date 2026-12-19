"""
Hermetic test setup: no database server, no network, no model calls.
Importing the app creates (lazy) database engines, so the settings must be valid first.
"""
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ["ENVIRONMENT"] = "development"
os.environ["SECRET_KEY"] = "unit-test-secret-key-at-least-32-bytes-long"
os.environ["SMTP_ENABLED"] = "false"
