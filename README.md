# photoprism MCP

stdio MCP for the PhotoPrism Plus library already running at `http://192.168.3.129:2342`. It searches, reads metadata, and downloads originals. It does not change PhotoPrism settings, the container, or the library.

## Start

```sh
uv run --directory /Users/machengling/.orca/bots/bot-3/workspace/photoprism-mcp python -m photoprism_mcp
```

## Environment

`PHOTOPRISM_URL`, `PHOTOPRISM_USERNAME`, and `PHOTOPRISM_PASSWORD` win when they are set. If the password is unset, the server reads it from this Mac's login keychain with `security find-internet-password` for the PhotoPrism host and username. Do not put the password in files or arguments.

## Tools

- `search_media`: `query`, `place`, `shot` (`近景` | `中景` | `远景`), `media` (`image` | `video` | `live` | `any`), `count` (default 20, max 50), `offset`.
- `get_media`: metadata and the full file list for one `uid`.
- `download_media`: original files for one `uid`. `include_sidecar` adds preview sidecars. `dest` defaults to `/Users/machengling/.orca/bots/bot-3/workspace/photoprism-downloads`.

A result is `live` when that UID has both a still original and a video original. Preview files whose `Root` is `sidecar` do not count. `type:live` is not used.

Downloads use `GET /api/v1/dl/{fileHash}?t={downloadToken}`. The token is not written to logs.
