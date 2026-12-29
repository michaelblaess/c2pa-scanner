#!/usr/bin/env bash
# Richtet die Dev-Umgebung ein (uv sync + dev-Tools).
# Hinter TLS-aufbrechenden Proxies nutzt uv den System-Truststore via --system-certs.
set -euo pipefail

unset SSL_CERT_FILE REQUESTS_CA_BUNDLE 2>/dev/null || true

echo "uv sync (--extra dev, --system-certs)..."
uv sync --extra dev --system-certs

echo "Playwright Chromium..."
uv run playwright install chromium

echo "Fertig. Start: ./run.sh scan <sitemap-url>"
