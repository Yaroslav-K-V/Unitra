import logging
import os
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

_LOG_DIR = os.path.join(os.path.dirname(__file__), "data")
_LOG_FILE = os.path.join(_LOG_DIR, "unitra.log")

_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

_console_handler = logging.StreamHandler(sys.stdout)
_console_handler.setFormatter(_fmt)

_file_handler = RotatingFileHandler(
    _LOG_FILE,
    maxBytes=2 * 1024 * 1024,  # 2 MB per file
    backupCount=3,
    encoding="utf-8",
)
_file_handler.setFormatter(_fmt)

logging.basicConfig(
    level=logging.INFO,
    handlers=[_console_handler, _file_handler],
)
log = logging.getLogger(__name__)

if sys.platform.startswith("linux"):
    try:
        import gi  # noqa: F401
    except ImportError:
        log.info("Installing required GTK packages for Linux...")
        subprocess.run(
            [
                "sudo",
                "apt-get",
                "install",
                "-y",
                "python3-gi",
                "python3-gi-cairo",
                "gir1.2-gtk-3.0",
                "gir1.2-webkit2-4.0",
            ],
            check=True,
        )

from flask import Flask
from routes._security import csrf_guard
from routes._limiter import limiter
from routes._errors import register_error_handlers, is_debug_mode, set_debug_mode
from routes._observability import register_observability
from routes.pages import pages_bp
from routes.desktop import desktop_bp
from routes.generate import generate_bp
from routes.runner import runner_bp
from routes.workspace import workspace_bp
from routes.flow_history import flow_history_bp
from routes.flow_library import flow_library_bp
from routes.ai_diagnostics import ai_diagnostics_bp
from routes.onboarding import onboarding_bp
from src.api import Api
from src.config import load_config
import webview


def create_app() -> Flask:
    flask_app = Flask(__name__)
    register_observability(flask_app)  # X-Request-ID must be first so other handlers can log it
    flask_app.before_request(csrf_guard)
    limiter.init_app(flask_app)
    register_error_handlers(flask_app)
    flask_app.register_blueprint(pages_bp)
    flask_app.register_blueprint(desktop_bp)
    flask_app.register_blueprint(generate_bp)
    flask_app.register_blueprint(runner_bp)
    flask_app.register_blueprint(workspace_bp)
    flask_app.register_blueprint(flow_history_bp)
    flask_app.register_blueprint(flow_library_bp)
    flask_app.register_blueprint(ai_diagnostics_bp)
    flask_app.register_blueprint(onboarding_bp)
    _restore_debug_mode()
    return flask_app


def _restore_debug_mode() -> None:
    """Seed debug mode from persisted settings at boot.

    Debug is stored in settings.json; without this, a user who enabled Debug in
    Settings would silently lose it after a restart until they re-saved. The
    ``UNITRA_DEBUG`` env var still forces debug on regardless of the setting.
    """
    from src.container import get_container

    try:
        persisted = bool(get_container().settings.load_settings().debug)
    except Exception:  # pragma: no cover - never block boot on a settings read
        persisted = False
    set_debug_mode(is_debug_mode() or persisted)


app = create_app()


if __name__ == "__main__":
    import urllib.request

    config = load_config(root_path=os.path.dirname(__file__))
    api = Api()

    flask_thread = threading.Thread(target=lambda: app.run(port=config.flask_port, use_reloader=False))
    flask_thread.daemon = True
    flask_thread.start()

    gsap_js = open(os.path.join(os.path.dirname(__file__), "static", "scripts", "gsap.min.js"), encoding="utf-8").read()
    loading_html = open(os.path.join(os.path.dirname(__file__), "templates", "loading.html"), encoding="utf-8").read()
    loading_html = loading_html.replace(
        '<script src="/static/scripts/gsap.min.js"></script>', f"<script>{gsap_js}</script>"
    )

    window = webview.create_window(
        "Unitra",
        html=loading_html,
        js_api=api,
        width=config.window_width,
        height=config.window_height,
        min_size=(config.window_min_width, config.window_min_height),
        resizable=True,
        fullscreen=False,
        maximized=False,
        background_color="#08111f",
    )

    def on_loading_shown():
        window.events.loaded -= on_loading_shown
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{config.flask_port}/health")  # nosec B310 — loopback only
                break
            except Exception:
                time.sleep(0.1)
        time.sleep(1.0)
        window.load_url(f"http://127.0.0.1:{config.flask_port}")

    window.events.loaded += on_loading_shown
    icon_name = "favicon.ico" if sys.platform == "win32" else "favicon-32x32.png"
    webview.start(icon=os.path.join(os.path.dirname(__file__), "static", "favicon", icon_name))
