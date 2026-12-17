"""Build the Microsoft Teams app package (manifest.json + icons, zipped) from environment settings.

Nothing is hardcoded: every id and URL comes from the environment, and the script stops if one is missing.
  TEAMS_APP_ID          the Teams app's id (a GUID you create once)
  TEAMS_BOT_APP_ID      the Azure Bot's Microsoft app id (also checked by /api/teams/invoke)
  MICROSOFT_CLIENT_ID   the Entra app registration used for sign-in
  PUBLIC_APP_URL        https URL where Cosmo is served
  TEAMS_DEVELOPER_NAME  publisher name shown in Teams
  TEAMS_APP_VERSION     optional, default 1.0.0
    python scripts/package_teams_app.py [--out state/teams/cosmo-teams-app.zip]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _png(size: int, rgba: tuple[int, int, int, int], ring: bool = False) -> bytes:
    """A plain square icon (outline: white ring on transparent), no image library needed."""
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            if ring:
                d = ((x - size / 2 + .5) ** 2 + (y - size / 2 + .5) ** 2) ** .5
                px = (255, 255, 255, 255) if size * .30 <= d <= size * .42 else (0, 0, 0, 0)
            else:
                d = ((x - size / 2 + .5) ** 2 + (y - size / 2 + .5) ** 2) ** .5
                px = (255, 255, 255, 255) if size * .22 <= d <= size * .30 else rgba
            row += bytes(px)
        rows.append(bytes(row))
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def values(env: dict[str, str]) -> dict[str, str]:
    need = ["TEAMS_APP_ID", "TEAMS_BOT_APP_ID", "MICROSOFT_CLIENT_ID", "PUBLIC_APP_URL", "TEAMS_DEVELOPER_NAME"]
    missing = [k for k in need if not (env.get(k) or "").strip()]
    if missing:
        raise SystemExit("Set these first: " + ", ".join(missing))
    v = {k: env[k].strip() for k in need}
    for k in ("TEAMS_APP_ID", "TEAMS_BOT_APP_ID", "MICROSOFT_CLIENT_ID"):
        if not _GUID.match(v[k]):
            raise SystemExit(f"{k} must be a GUID.")
    url = urlparse(v["PUBLIC_APP_URL"])
    if url.scheme != "https" or not url.hostname:
        raise SystemExit("PUBLIC_APP_URL must be an https URL.")
    v["PUBLIC_APP_URL"] = v["PUBLIC_APP_URL"].rstrip("/")
    v["PUBLIC_APP_HOST"] = url.hostname
    v["TEAMS_APP_VERSION"] = (env.get("TEAMS_APP_VERSION") or "1.0.0").strip()
    return v


def manifest(v: dict[str, str]) -> dict:
    raw = (ROOT / "teams" / "manifest.template.json").read_text("utf-8")
    out = re.sub(r"\$\{(\w+)\}", lambda m: json.dumps(v[m.group(1)])[1:-1], raw)
    left = re.findall(r"\$\{\w+\}", out)
    if left:
        raise SystemExit("Unfilled values: " + ", ".join(sorted(set(left))))
    return json.loads(out)


def build(out: Path, env: dict[str, str]) -> Path:
    m = manifest(values(env))
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(m, indent=2))
        z.writestr("color.png", _png(192, (59, 91, 219, 255)))
        z.writestr("outline.png", _png(32, (0, 0, 0, 0), ring=True))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "state" / "teams" / "cosmo-teams-app.zip"))
    path = build(Path(ap.parse_args().out), dict(os.environ))
    print(f"Teams app package: {path}")
    sys.exit(0)
