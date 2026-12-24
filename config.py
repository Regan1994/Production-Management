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
    # 更新發行版次時同步修改；格式為分支名稱（省略 Assembly- 前綴）+ MMDD。
    APP_VERSION = "Update9-CompactPages-1224"
    WORKFLOW_ACCESS_PASSWORD = os.environ.get("ASSEMBLY_ASSIGNMENT_WORKFLOW_PASSWORD", "12345")
    SECRET_KEY = os.environ.get("ASSEMBLY_ASSIGNMENT_SECRET_KEY") or os.environ.get("INTJR_SECRET_KEY", "intjr-local-development-key")
    PORTAL_SERVICE_KEY = os.environ.get("ASSEMBLY_PORTAL_SERVICE_KEY", "")
    DATABASE = str(DATABASE_PATH)
    BACKUP_DIRECTORY = str(BACKUP_DIR)
    # Accept connections from trusted computers on the local network.
    HOST = os.environ.get("ASSEMBLY_ASSIGNMENT_HOST", "0.0.0.0")
    BROWSER_HOST = os.environ.get("ASSEMBLY_ASSIGNMENT_BROWSER_HOST", "127.0.0.1")
    PORT = int(os.environ.get("ASSEMBLY_ASSIGNMENT_PORT", "5001"))

