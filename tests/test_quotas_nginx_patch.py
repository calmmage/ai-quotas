"""The http://quotas/ vhost needs an /api/ proxy. The patch must not touch other servers."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "patch-quotas-nginx.py"

SAMPLE = """\
    server {
        listen 80;
        server_name home;
        location /quotas/api/ {
            proxy_pass http://127.0.0.1:8876/api/;
        }
    }

    server {
        listen 80;
        server_name quotas;

        location / {
            try_files $uri $uri/ /live.html;
        }
    }
"""


def _load():
    spec = importlib.util.spec_from_file_location("patch_quotas_nginx", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_patch_inserts_api_proxy_only_in_the_quotas_server():
    mod = _load()
    patched = mod.patch_text(SAMPLE)
    # home uses location /quotas/api/. Only the quotas server gains location /api/.
    assert patched.count("location /api/") == 1
    home = patched.split("server_name quotas;", 1)[0]
    assert "location /quotas/api/" in home
    assert "location /api/" not in home
    quotas = patched.split("server_name quotas;", 1)[1]
    assert "proxy_pass http://127.0.0.1:8876/api/;" in quotas
    assert quotas.index("location /api/") < quotas.index("location / {")
    assert mod.patch_text(patched) == patched
    restored = mod.restore_text(patched)
    assert "server_name quotas;" in restored
    assert restored.split("server_name quotas;", 1)[1].count("location /api/") == 0
    assert "server_name home" in restored
    assert restored.split("server_name home", 1)[1].split("server_name quotas", 1)[0].count("location /quotas/api/") == 1


def test_patch_script_writes_a_copy(tmp_path):
    mod = _load()
    path = tmp_path / "nginx.conf"
    path.write_text(SAMPLE, encoding="utf-8")
    assert mod.main([str(path)]) == 0
    assert "server_name quotas;" in path.read_text(encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    assert text.split("server_name quotas;", 1)[1].count("proxy_pass http://127.0.0.1:8876/api/;") == 1
    assert mod.main([str(path)]) == 0
    assert mod.main(["--restore", str(path)]) == 0
    assert path.read_text(encoding="utf-8").split("server_name quotas;", 1)[1].count("location /api/") == 0
