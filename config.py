from pathlib import Path
import os
import sys


if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    DEFAULT_INSTANCE_DIR = BASE_DIR / "instance.assembly"
else:
    BASE_DIR = Path(__file__).resolve().parent
    DEFAULT_INSTANCE_DIR = BASE_DIR / "instance"

INSTANCE_DIR = Path(os.environ.get("ASSEMBLY_ASSIGNMENT_DATA_DIR") or os.environ.get("INTJR_DATA_DIR") or DEFAULT_INSTANCE_DIR)
DATABASE_PATH = INSTANCE_DIR / "intjr.db"
BACKUP_DIR = INSTANCE_DIR / "backups"


class Config:
    SECRET_KEY = os.environ.get("ASSEMBLY_ASSIGNMENT_SECRET_KEY") or os.environ.get("INTJR_SECRET_KEY", "intjr-local-development-key")
    INITIAL_ACCESS_PASSWORD = "TJR"
    DATABASE = str(DATABASE_PATH)
    BACKUP_DIRECTORY = str(BACKUP_DIR)
    # Accept connections from trusted computers on the local network.
    HOST = os.environ.get("ASSEMBLY_ASSIGNMENT_HOST", "0.0.0.0")
    BROWSER_HOST = os.environ.get("ASSEMBLY_ASSIGNMENT_BROWSER_HOST", "127.0.0.1")
    PORT = int(os.environ.get("ASSEMBLY_ASSIGNMENT_PORT", "5001"))

