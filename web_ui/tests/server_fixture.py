"""Load the web server with an isolated data directory before it reads the scan cache."""

import atexit
import importlib.util
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

WEB_UI = Path(__file__).resolve().parents[1]


def load_test_server():
    workspace = TemporaryDirectory(prefix="tradingagents-test-")
    atexit.register(workspace.cleanup)
    source = Path(workspace.name) / "web_ui" / "server.py"
    source.parent.mkdir()
    shutil.copyfile(WEB_UI / "server.py", source)
    spec = importlib.util.spec_from_file_location("test_server", source)
    module = importlib.util.module_from_spec(spec)
    with patch("dotenv.load_dotenv"), patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    module.DIST_DIR = WEB_UI / "dist"
    return module


server = load_test_server()
