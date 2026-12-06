"""stdio MCP for the PhotoPrism library already running on the local network."""

from __future__ import annotations

import logging
import sys
from typing import NoReturn

from mcp.server.mcpserver import MCPServer

from photoprism_mcp.client import DEFAULT_DEST, PhotoPrism, PhotoPrismError

mcp = MCPServer(
    "photoprism",
    instructions=(
        "Read photos and videos from the existing PhotoPrism library. "
        "Search, inspect, and download originals. Do not change the library."
    ),
    log_level="WARNING",
)
_client = PhotoPrism()


def _fail(exc: Exception) -> NoReturn:
    if isinstance(exc, PhotoPrismError):
        raise PhotoPrismError(_client.scrub(exc.safe_message), status_code=exc.status_code) from None
    raise RuntimeError(_client.scrub(str(exc))) from None


@mcp.tool(name="search_media")
def search_media(
    query: str = "",
    place: str = "",
    shot: str = "",
    media: str = "any",
    count: int = 20,
    offset: int = 0,
) -> dict:
    """Search the PhotoPrism library.

    place and shot are added to PhotoPrism q. Results are then kept only when
    the place label matches and the shot word appears in the Chinese caption.
    shot is 近景, 中景, or 远景. media is image, video, live, or any.
    live means the same UID has both a still original and a video original
    (Root is not sidecar). type:live is not used. count is 1 to 50, default 20.
    """
    try:
        return _client.search_media(
            query=query,
            place=place,
            shot=shot,
            media=media,
            count=count,
            offset=offset,
        )
    except Exception as exc:
        _fail(exc)
        raise


@mcp.tool(name="get_media")
def get_media(uid: str) -> dict:
    """Return caption, place, camera, labels, and every file for one photo UID."""
    try:
        return _client.get_media(uid)
    except Exception as exc:
        _fail(exc)
        raise


@mcp.tool(name="download_media")
def download_media(uid: str, dest: str = "", include_sidecar: bool = False) -> dict:
    """Download original files for one UID.

    Sidecar previews are skipped unless include_sidecar is true. A live photo
    always includes both the still original and the paired video. dest defaults
    to the local photoprism-downloads folder. File names stay as PhotoPrism
    stored them, with the directory removed. Each saved file reports its
    absolute path, byte size, and sha256.
    """
    try:
        return _client.download_media(uid, dest=dest or DEFAULT_DEST, include_sidecar=include_sidecar)
    except Exception as exc:
        _fail(exc)
        raise


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    mcp.run(transport="stdio")
