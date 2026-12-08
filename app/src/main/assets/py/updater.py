"""Android stand-in for the desktop updater module.

downloader.py only needs get_local_appdata_dir() from it. App and engine updates on
Android are handled by the Kotlin side (youtubedl-android), not here.
"""
import os

APP_VERSION = os.environ.get("HX_APP_VERSION", "1.0.0")


def get_local_appdata_dir():
    path = os.environ.get("HX_DATA_DIR") or os.path.join(os.path.expanduser("~"), "husnexa")
    os.makedirs(path, exist_ok=True)
    return path
