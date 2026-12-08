#!/usr/bin/env python3
"""Add or remove the http://quotas/ /api/ proxy. Does not reload nginx.

The ``server_name quotas`` vhost serves plots as files. Without ``location /api/``,
``/api/ping`` returns ``live.html`` with HTTP 200 and the idle dashboard never wakes.
``home`` already proxies ``/quotas/api/``. This makes ``http://quotas/api/`` match.
"""

from __future__ import annotations

import sys
from pathlib import Path

API_BLOCK = """\
        location /api/ {
            proxy_pass http://127.0.0.1:8876/api/;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            client_max_body_size 8k;
            add_header Cache-Control "no-store";
        }

"""
ANCHOR = "        location / {\n"


def _quotas_span(text: str) -> tuple[int, int]:
    name_at = text.find("server_name quotas;")
    if name_at < 0:
        raise ValueError("server_name quotas; not found")
    start = text.rfind("server {", 0, name_at)
    if start < 0:
        raise ValueError("quotas server block not found")
    end = text.find("\n    server {", name_at)
    if end < 0:
        end = len(text)
    return start, end


def patch_text(text: str) -> str:
    start, end = _quotas_span(text)
    block = text[start:end]
    if "proxy_pass http://127.0.0.1:8876/api/;" in block:
        return text
    at = block.find(ANCHOR)
    if at < 0:
        raise ValueError("quotas server has no location /")
    return text[:start] + block[:at] + API_BLOCK + block[at:] + text[end:]


def restore_text(text: str) -> str:
    start, end = _quotas_span(text)
    block = text[start:end]
    if API_BLOCK not in block:
        return text
    return text[:start] + block.replace(API_BLOCK, "", 1) + text[end:]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    restore = "--restore" in args
    paths = [a for a in args if a != "--restore"]
    if len(paths) != 1:
        print("usage: patch-quotas-nginx.py [--restore] NGINX_CONF", file=sys.stderr)
        return 2
    path = Path(paths[0])
    original = path.read_text(encoding="utf-8")
    try:
        updated = restore_text(original) if restore else patch_text(original)
    except ValueError as exc:
        print(f"patch-quotas-nginx: {exc}", file=sys.stderr)
        return 2
    if updated == original:
        print("unchanged")
        return 0
    path.write_text(updated, encoding="utf-8")
    print("restored" if restore else "patched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
