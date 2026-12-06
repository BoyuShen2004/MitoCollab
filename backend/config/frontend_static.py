"""WhiteNoise settings for serving the built SPA (frontend/dist).

Kept out of settings.py so the exact production values can be tested against a
temporary dist directory (core/test_compression.py) without re-importing
settings.
"""

from __future__ import annotations

from pathlib import Path

# Vite emits /assets/<name>-<8-char hash>.<ext>; such a URL never changes
# content, so browsers may keep it for good.
VITE_HASHED_ASSET_PATTERN = r"^/assets/.+-[A-Za-z0-9_-]{8}\.[A-Za-z0-9]+$"


def frontend_static_settings(dist: Path) -> dict:
    """WhiteNoise settings for ``dist``, or nothing when there is no build.

    Vite's default absolute asset paths (/assets/...) are served from the URL
    root, which is what WHITENOISE_ROOT is for. Unhashed root files keep a zero
    max-age so a redeploy is picked up at once (index.html itself is served by
    the no-store SPA view); hashed /assets/* files are immutable for a year.
    Run ``python -m whitenoise.compress frontend/dist`` after a build to add the
    .gz/.br siblings WhiteNoise then serves automatically.
    """
    if not dist.exists():
        return {}
    return {
        "WHITENOISE_ROOT": dist,
        "WHITENOISE_MAX_AGE": 0,
        "WHITENOISE_IMMUTABLE_FILE_TEST": VITE_HASHED_ASSET_PATTERN,
    }
