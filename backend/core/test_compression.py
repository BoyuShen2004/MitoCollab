import gzip
import json
import re

from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, SimpleTestCase, override_settings

from core.compression import JsonGZipMiddleware


def _middleware(response):
    return JsonGZipMiddleware(lambda request: response)


class JsonGZipMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/api/tasks/1/label-ids/", HTTP_ACCEPT_ENCODING="gzip, br")
        self.payload = {"shape": [960, 1216], "runs": [[i, i + 3, 7] for i in range(2000)]}

    def test_json_is_gzipped_and_round_trips(self):
        original = JsonResponse(self.payload)
        raw_length = len(original.content)
        response = _middleware(original)(self.request)
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertIn("Accept-Encoding", response["Vary"])
        self.assertLess(len(response.content), raw_length)
        self.assertEqual(json.loads(gzip.decompress(response.content)), self.payload)

    def test_binary_and_image_responses_pass_through(self):
        for content_type in ("application/octet-stream", "image/jpeg", "image/png", "text/html; charset=utf-8"):
            body = b"x" * 5000
            response = _middleware(HttpResponse(body, content_type=content_type))(self.request)
            self.assertFalse(response.has_header("Content-Encoding"), content_type)
            self.assertEqual(response.content, body)

    def test_client_without_gzip_gets_plain_json(self):
        request = RequestFactory().get("/api/x/")
        response = _middleware(JsonResponse(self.payload))(request)
        self.assertFalse(response.has_header("Content-Encoding"))

    def test_middleware_is_installed(self):
        from django.conf import settings

        self.assertIn("core.compression.JsonGZipMiddleware", settings.MIDDLEWARE)


class FrontendStaticSettingsTests(SimpleTestCase):
    """Production WhiteNoise wiring for frontend/dist, exercised end to end."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from config.frontend_static import VITE_HASHED_ASSET_PATTERN

        self.pattern = VITE_HASHED_ASSET_PATTERN
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dist = Path(self._tmp.name) / "dist"
        (self.dist / "assets").mkdir(parents=True)
        self.source = b"console.info('x');" * 200
        (self.dist / "assets" / "index-CE55DuJ9.js").write_bytes(self.source)
        (self.dist / "assets" / "index-CE55DuJ9.js.gz").write_bytes(gzip.compress(self.source))
        (self.dist / "robots.txt").write_bytes(b"User-agent: *")

    def _execute_settings_in(self, repo_root, with_dist):
        """Run the real config/settings.py as if the checkout lived at
        ``repo_root``, so its FRONTEND_DIST wiring is what gets tested."""
        import importlib.util

        import config.settings as real_settings

        (repo_root / "backend" / "config").mkdir(parents=True)
        if with_dist:
            (repo_root / "frontend" / "dist" / "assets").mkdir(parents=True)
        spec = importlib.util.spec_from_file_location(
            "config._settings_wiring_probe", real_settings.__file__
        )
        module = importlib.util.module_from_spec(spec)
        module.__package__ = "config"
        module.__file__ = str(repo_root / "backend" / "config" / "settings.py")
        spec.loader.exec_module(module)
        return module

    def test_settings_py_wires_whitenoise_when_dist_exists(self):
        from pathlib import Path

        probe = self._execute_settings_in(Path(self._tmp.name) / "with", with_dist=True)
        self.assertEqual(probe.FRONTEND_DIST, Path(self._tmp.name) / "with" / "frontend" / "dist")
        self.assertEqual(probe.WHITENOISE_ROOT, probe.FRONTEND_DIST)
        self.assertEqual(probe.WHITENOISE_MAX_AGE, 0)
        self.assertEqual(probe.WHITENOISE_IMMUTABLE_FILE_TEST, self.pattern)
        self.assertIn("core.compression.JsonGZipMiddleware", probe.MIDDLEWARE)

        # Middleware built from exactly those initialised settings.
        from whitenoise.middleware import WhiteNoiseMiddleware

        source = b"x" * 4000
        (probe.FRONTEND_DIST / "assets" / "index-CE55DuJ9.js").write_bytes(source)
        with override_settings(
            WHITENOISE_ROOT=probe.WHITENOISE_ROOT,
            WHITENOISE_MAX_AGE=probe.WHITENOISE_MAX_AGE,
            WHITENOISE_IMMUTABLE_FILE_TEST=probe.WHITENOISE_IMMUTABLE_FILE_TEST,
        ):
            middleware = WhiteNoiseMiddleware(lambda request: HttpResponse(status=404))
        response = middleware(RequestFactory().get("/assets/index-CE55DuJ9.js"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("immutable", response["Cache-Control"])

    def test_settings_py_skips_whitenoise_root_without_dist(self):
        from pathlib import Path

        probe = self._execute_settings_in(Path(self._tmp.name) / "without", with_dist=False)
        self.assertFalse(hasattr(probe, "WHITENOISE_ROOT"))
        self.assertFalse(hasattr(probe, "WHITENOISE_IMMUTABLE_FILE_TEST"))

    def test_no_dist_means_no_whitenoise_root(self):
        from pathlib import Path

        from config.frontend_static import frontend_static_settings

        self.assertEqual(frontend_static_settings(Path(self._tmp.name) / "missing"), {})

    def test_hashed_vite_assets_match(self):
        for url in (
            "/assets/index-CE55DuJ9.js",
            "/assets/three-ChDAKrSx.js",
            "/assets/index-C5bNGfx0.css",
            "/assets/RegionOnlyButton-DmXJPlhr.js",
            "/assets/index-D-WNo7c-.js",
        ):
            self.assertRegex(url, self.pattern)

    def test_unhashed_files_do_not_match(self):
        for url in ("/index.html", "/favicon.ico", "/assets/logo.svg", "/assets/a-b.js"):
            self.assertIsNone(re.search(self.pattern, url), url)

    def _middleware(self):
        from config.frontend_static import frontend_static_settings
        from whitenoise.middleware import WhiteNoiseMiddleware

        with override_settings(**frontend_static_settings(self.dist)):
            return WhiteNoiseMiddleware(lambda request: HttpResponse(status=404))

    def test_hashed_asset_is_immutable_and_served_gzipped(self):
        middleware = self._middleware()
        request = RequestFactory().get("/assets/index-CE55DuJ9.js", HTTP_ACCEPT_ENCODING="gzip")
        response = middleware(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("immutable", response["Cache-Control"])
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertEqual(gzip.decompress(b"".join(response.streaming_content)), self.source)

    def test_hashed_asset_head_and_conditional_get(self):
        middleware = self._middleware()
        head = middleware(RequestFactory().head("/assets/index-CE55DuJ9.js"))
        self.assertEqual(head.status_code, 200)
        self.assertEqual(b"".join(head.streaming_content), b"")
        etag = head["ETag"]
        again = middleware(RequestFactory().get("/assets/index-CE55DuJ9.js", HTTP_IF_NONE_MATCH=etag))
        self.assertEqual(again.status_code, 304)

    def test_unhashed_root_file_revalidates(self):
        response = self._middleware()(RequestFactory().get("/robots.txt"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "max-age=0, public")
