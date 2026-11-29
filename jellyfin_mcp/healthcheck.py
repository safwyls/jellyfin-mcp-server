"""Docker HEALTHCHECK: GET /health on this container, over HTTPS when MCP_TLS_CERT is set.

Exits 0 when healthy, 1 otherwise. Run as ``python -m jellyfin_mcp.healthcheck``.
"""

from __future__ import annotations

import os
import ssl
import sys
import urllib.request


def main() -> int:
    port = os.environ.get("MCP_PORT", "8000")
    tls = bool(os.environ.get("MCP_TLS_CERT"))
    context = None
    if tls:
        # The certificate is for the public name, not 127.0.0.1; this only checks liveness.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    url = f"{'https' if tls else 'http'}://127.0.0.1:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=4, context=context) as r:
            return 0 if r.status == 200 else 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
