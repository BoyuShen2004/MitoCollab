"""Gzip only JSON API responses.

The editor's label payloads (``label-ids`` run-length JSON, ``labels-summary``)
are sent on every slice step and compress several-fold, while the other large
responses are already compressed (JPEG/PNG slices) or are binary chunks the
client decodes itself. Django's stock ``GZipMiddleware`` would spend CPU on all
of them, so this subclass keeps its behaviour (including the BREACH length
randomisation, ``Vary: Accept-Encoding`` and ETag weakening) but returns
non-JSON responses untouched.
"""

from __future__ import annotations

from django.middleware.gzip import GZipMiddleware

JSON_CONTENT_TYPES = ("application/json",)


class JsonGZipMiddleware(GZipMiddleware):
    def process_response(self, request, response):
        content_type = response.get("Content-Type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type not in JSON_CONTENT_TYPES:
            return response
        return super().process_response(request, response)
