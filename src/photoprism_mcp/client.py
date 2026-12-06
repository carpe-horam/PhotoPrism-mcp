"""Read-only PhotoPrism client. Never logs the password or session tokens."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_URL = "http://192.168.3.129:2342"
DEFAULT_DEST = "/Users/machengling/.orca/bots/bot-3/workspace/photoprism-downloads"
SHOTS = ("近景", "中景", "远景")
MEDIA = ("image", "video", "live", "any")
IMAGE_TYPES = {"jpg", "jpeg", "heic", "png", "gif", "webp", "tif", "tiff", "avif", "dng"}
VIDEO_TYPES = {"mov", "mp4", "m4v", "avi", "mkv", "webm"}
SCAN_CAP = 400
PAGE_SIZE = 50


class PhotoPrismError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.status_code = status_code
        self.safe_message = message
        suffix = f" (HTTP {status_code})" if status_code else ""
        super().__init__(f"{message}{suffix}")


def _basename(name: str) -> str:
    return (name or "").replace("\\", "/").split("/")[-1]


def safe_filename(name: str) -> str:
    base = _basename(name).replace("\x00", "")
    if not base or base in {".", ".."} or not base.isprintable():
        raise PhotoPrismError("PhotoPrism returned an unsafe file name")
    if any(sep in base for sep in ("/", "\\")):
        raise PhotoPrismError("PhotoPrism returned an unsafe file name")
    return base


def is_original(file_info: dict[str, Any]) -> bool:
    return str(file_info.get("Root") or "").strip().casefold() != "sidecar"


def file_kind(file_info: dict[str, Any]) -> str | None:
    """Kind of an original file. Sidecars are ignored so previews do not count."""
    if not is_original(file_info):
        return None
    mime = str(file_info.get("Mime") or "").split(";", 1)[0].strip().casefold()
    file_type = str(file_info.get("FileType") or "").strip().casefold()
    if mime.startswith("image/") or file_type in IMAGE_TYPES:
        return "image"
    if mime.startswith("video/") or file_type in VIDEO_TYPES:
        return "video"
    return None


def classify_media(files: list[dict[str, Any]], api_type: str | None) -> str:
    """A UID is live when it has both a still original and a video original.

    PhotoPrism's type:live filter is not used. List Type is often video for these.
    """
    kinds = {kind for kind in (file_kind(item) for item in files) if kind}
    if "image" in kinds and "video" in kinds:
        return "live"
    if "video" in kinds:
        return "video"
    if "image" in kinds:
        return "image"
    fallback = str(api_type or "").strip().casefold()
    if fallback in {"image", "video", "live"}:
        return fallback
    return fallback or "unknown"


def place_matches(wanted: str, label: str | None) -> bool:
    wanted = wanted.strip()
    if not wanted:
        return True
    text = label or ""
    folded = wanted.casefold()
    # 京都 and Kyoto are the same place; PhotoPrism labels use either form.
    if "京都" in wanted or "kyoto" in folded:
        return ("京都" in text) or ("kyoto" in text.casefold())
    return folded in text.casefold()


def shot_matches(shot: str, caption: str | None, title: str | None) -> bool:
    if not shot:
        return True
    return shot in f"{caption or ''}\n{title or ''}"


def query_matches(query: str, *fields: str | None) -> bool:
    query = query.strip()
    if not query or ":" in query:
        return True
    blob = " ".join(field or "" for field in fields).casefold()
    return all(part.casefold() in blob for part in query.split())


def duration_parts(value: Any) -> tuple[int | None, float | None]:
    if value is None or value == "":
        return None, None
    try:
        raw = int(value)
    except (TypeError, ValueError):
        return None, None
    # PhotoPrism stores time.Duration as nanoseconds.
    return raw, raw / 1_000_000_000


def summarize_caption(caption: str | None, limit: int = 180) -> str:
    text = " ".join((caption or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def build_query(query: str, place: str, shot: str) -> str:
    parts = [part.strip() for part in (query, place, shot) if part and part.strip()]
    return " ".join(parts)


def _looks_like_html(header: str, sample: bytes) -> bool:
    ctype = header.split(";", 1)[0].strip().casefold()
    if ctype in {"text/html", "application/xhtml+xml"} or ctype.startswith("text/"):
        return True
    if "html" in ctype:
        return True
    sniff = sample.lstrip()[:32].lower()
    return sniff.startswith(b"<!doctype") or sniff.startswith(b"<html") or sniff.startswith(b"<head")


class PhotoPrism:
    def __init__(self) -> None:
        self.base = os.environ.get("PHOTOPRISM_URL", DEFAULT_URL).rstrip("/")
        self.username = os.environ.get("PHOTOPRISM_USERNAME", "admin")
        self._password: str | None = None
        self._token: str | None = None
        self._download_token: str | None = None
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"PhotoPrism(base={self.base!r}, username={self.username!r})"

    def scrub(self, text: str) -> str:
        redacted = text
        for secret in (self._password, self._token, self._download_token):
            if secret:
                redacted = redacted.replace(secret, "[redacted]")
        return redacted

    def _password_value(self) -> str:
        if self._password is not None:
            return self._password
        from_env = os.environ.get("PHOTOPRISM_PASSWORD")
        if from_env:
            self._password = from_env
            return self._password
        host = urllib.parse.urlparse(self.base).hostname or "192.168.3.129"
        try:
            completed = subprocess.run(
                ["security", "find-internet-password", "-s", host, "-a", self.username, "-w"],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            raise PhotoPrismError("Could not run security to read the login keychain") from exc
        if completed.returncode != 0 or not completed.stdout.strip():
            raise PhotoPrismError(
                f"PhotoPrism password is not set and the keychain lookup failed (exit {completed.returncode})"
            )
        self._password = completed.stdout.strip()
        return self._password

    def _login(self) -> None:
        payload = json.dumps({"username": self.username, "password": self._password_value()}).encode()
        request = urllib.request.Request(
            f"{self.base}/api/v1/session",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            raise PhotoPrismError("PhotoPrism login failed", status_code=exc.code) from None
        except urllib.error.URLError as exc:
            raise PhotoPrismError(f"Could not reach PhotoPrism: {exc.reason}") from None
        token = body.get("id")
        download = ((body.get("config") or {}).get("downloadToken"))
        if not token or not download:
            raise PhotoPrismError("PhotoPrism login response did not include a session")
        self._token = str(token)
        self._download_token = str(download)

    def _ensure_login(self) -> None:
        if self._token and self._download_token:
            return
        with self._lock:
            if not self._token or not self._download_token:
                self._login()

    def _request_json(self, path: str, *, retry: bool = True) -> Any:
        self._ensure_login()
        request = urllib.request.Request(
            f"{self.base}{path}",
            headers={"X-Auth-Token": self._token or "", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and retry:
                with self._lock:
                    self._token = None
                    self._login()
                return self._request_json(path, retry=False)
            raise PhotoPrismError("PhotoPrism request failed", status_code=exc.code) from None
        except urllib.error.URLError as exc:
            raise PhotoPrismError(f"Could not reach PhotoPrism: {exc.reason}") from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode())
        except json.JSONDecodeError:
            raise PhotoPrismError("PhotoPrism returned a non-JSON response", status_code=status) from None

    def search_page(self, q: str, count: int, offset: int) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode({"count": str(count), "offset": str(offset), "q": q})
        payload = self._request_json(f"/api/v1/photos?{params}")
        if payload is None:
            return []
        if isinstance(payload, dict):
            payload = payload.get("photos") or payload.get("results") or []
        if not isinstance(payload, list):
            raise PhotoPrismError("PhotoPrism search returned an unexpected payload")
        return [item for item in payload if isinstance(item, dict)]

    def photo(self, uid: str) -> dict[str, Any]:
        self._check_uid(uid)
        payload = self._request_json(f"/api/v1/photos/{urllib.parse.quote(uid)}")
        if not isinstance(payload, dict) or not payload.get("UID"):
            raise PhotoPrismError(f"PhotoPrism has no photo {uid}")
        return payload

    def search_media(
        self,
        *,
        query: str = "",
        place: str = "",
        shot: str = "",
        media: str = "any",
        count: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        shot = (shot or "").strip()
        media = (media or "any").strip().casefold()
        query = query or ""
        place = place or ""
        if shot and shot not in SHOTS:
            raise PhotoPrismError("shot must be 近景, 中景, 远景, or empty")
        if media not in MEDIA:
            raise PhotoPrismError("media must be image, video, live, or any")
        if count < 1 or count > 50:
            raise PhotoPrismError("count must be from 1 to 50")
        if offset < 0:
            raise PhotoPrismError("offset must be zero or greater")

        q = build_query(query, place, shot)
        needed = offset + count
        matches: list[dict[str, Any]] = []
        seen: set[str] = set()
        api_offset = 0
        truncated = False
        while len(matches) < needed and len(seen) < SCAN_CAP:
            batch = self.search_page(q, PAGE_SIZE, api_offset)
            if not batch:
                break
            fresh = 0
            for item in batch:
                uid = str(item.get("UID") or "")
                if not uid or uid in seen:
                    continue
                seen.add(uid)
                fresh += 1
                if not place_matches(place, item.get("PlaceLabel")):
                    continue
                if not shot_matches(shot, item.get("Caption"), item.get("Title")):
                    continue
                if not query_matches(query, item.get("Title"), item.get("Caption"), item.get("PlaceLabel"), item.get("FileName")):
                    continue
                detail = self.photo(uid)
                summary = media_summary(detail)
                if media != "any" and summary["type"] != media:
                    continue
                matches.append(summary)
                if len(matches) >= needed:
                    break
            if fresh == 0:
                break
            api_offset += len(batch)
            if len(seen) >= SCAN_CAP and len(matches) < needed:
                truncated = True
                break
        page = matches[offset : offset + count]
        return {
            "q": q,
            "returned": len(page),
            "offset": offset,
            "scanned_unique": len(seen),
            "truncated": truncated,
            "items": page,
        }

    def get_media(self, uid: str) -> dict[str, Any]:
        return media_detail(self.photo(uid))

    def download_media(self, uid: str, dest: str | None = None, include_sidecar: bool = False) -> dict[str, Any]:
        detail = self.photo(uid)
        files = [item for item in (detail.get("Files") or []) if isinstance(item, dict)]
        selected = [item for item in files if is_original(item) or include_sidecar]
        if not selected:
            raise PhotoPrismError(f"Photo {uid} has no files to download")
        kind = classify_media(files, detail.get("Type"))
        if kind == "live":
            original_kinds = {file_kind(item) for item in selected}
            if "image" not in original_kinds or "video" not in original_kinds:
                raise PhotoPrismError(f"Live photo {uid} is missing a still or video original")
        directory = Path(dest or DEFAULT_DEST).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        saved: list[dict[str, Any]] = []
        try:
            for item in selected:
                saved.append(self._download_file(uid, item, directory))
        except Exception:
            for entry in saved:
                Path(entry["path"]).unlink(missing_ok=True)
            raise
        return {"uid": uid, "type": kind, "dest": str(directory), "files": saved}

    def _download_file(self, uid: str, file_info: dict[str, Any], directory: Path) -> dict[str, Any]:
        file_hash = str(file_info.get("Hash") or "")
        if not file_hash or any(char not in "0123456789abcdef" for char in file_hash.casefold()):
            raise PhotoPrismError("PhotoPrism file is missing a hash")
        expected = int(file_info.get("Size") or 0)
        if expected <= 0:
            raise PhotoPrismError("PhotoPrism file size is missing")
        filename = safe_filename(str(file_info.get("Name") or file_hash))
        target = _allocate_path(directory, filename, uid)
        self._ensure_login()
        query = urllib.parse.urlencode({"t": self._download_token or ""})
        url = f"{self.base}/api/v1/dl/{file_hash}?{query}"
        partial_holder: dict[str, str] = {}
        try:
            return self._stream_download(url, target, file_info, expected, file_hash, partial_holder)
        except urllib.error.HTTPError as exc:
            raise PhotoPrismError("PhotoPrism download failed", status_code=exc.code) from None
        except urllib.error.URLError as exc:
            raise PhotoPrismError(f"Could not reach PhotoPrism: {exc.reason}") from None
        finally:
            partial = partial_holder.get("path")
            if partial and os.path.exists(partial) and not target.exists():
                _cleanup_partial(partial)

    def _stream_download(
        self,
        url: str,
        target: Path,
        file_info: dict[str, Any],
        expected: int,
        file_hash: str,
        partial_holder: dict[str, str],
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            headers={"X-Auth-Token": self._token or "", "Accept": "*/*"},
        )
        try:
            response_cm = urllib.request.urlopen(request, timeout=180)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                with self._lock:
                    self._token = None
                    self._login()
                query = urllib.parse.urlencode({"t": self._download_token or ""})
                url = f"{self.base}/api/v1/dl/{file_hash}?{query}"
                request = urllib.request.Request(
                    url,
                    headers={"X-Auth-Token": self._token or "", "Accept": "*/*"},
                )
                response_cm = urllib.request.urlopen(request, timeout=180)
            else:
                raise
        with response_cm as response:
            status = getattr(response, "status", 200)
            content_type = response.headers.get("Content-Type", "")
            content_length = response.headers.get("Content-Length")
            if _looks_like_html(content_type, b""):
                raise PhotoPrismError("PhotoPrism download returned an HTML error page", status_code=status)
            if content_length is not None and int(content_length) != expected:
                raise PhotoPrismError(
                    f"PhotoPrism Content-Length {content_length} does not match file size {expected}",
                    status_code=status,
                )
            descriptor, raw_partial = tempfile.mkstemp(prefix=".partial-", dir=directory_of(target))
            partial_holder["path"] = raw_partial
            digest = hashlib.sha256()
            written = 0
            checked_head = False
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        if not checked_head:
                            checked_head = True
                            if _looks_like_html(content_type, chunk):
                                raise PhotoPrismError(
                                    "PhotoPrism download returned an HTML error page",
                                    status_code=status,
                                )
                        handle.write(chunk)
                        digest.update(chunk)
                        written += len(chunk)
            except Exception:
                _cleanup_partial(raw_partial)
                partial_holder.pop("path", None)
                raise
            if written != expected:
                _cleanup_partial(raw_partial)
                partial_holder.pop("path", None)
                raise PhotoPrismError(
                    f"Downloaded {written} bytes but PhotoPrism records {expected}",
                    status_code=status,
                )
            os.replace(raw_partial, target)
            partial_holder.pop("path", None)
        local_size = target.stat().st_size
        if local_size != expected:
            target.unlink(missing_ok=True)
            raise PhotoPrismError(f"Saved file is {local_size} bytes but PhotoPrism records {expected}")
        return {
            "path": str(target),
            "bytes": local_size,
            "sha256": digest.hexdigest(),
            "name": target.name,
            "hash": file_hash,
            "mime": file_info.get("Mime"),
            "content_type": content_type,
            "api_size": expected,
            "root": file_info.get("Root"),
            "original": is_original(file_info),
            "status_code": status,
        }

    @staticmethod
    def _check_uid(uid: str) -> None:
        if not uid or any(not char.isalnum() for char in uid):
            raise PhotoPrismError("uid must be an alphanumeric PhotoPrism id")


def directory_of(path: Path) -> Path:
    return path.parent


def _cleanup_partial(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def _allocate_path(directory: Path, filename: str, uid: str) -> Path:
    directory = directory.resolve()
    candidate = (directory / filename).resolve()
    candidate.relative_to(directory)
    if candidate.exists():
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        candidate = (directory / f"{stem}__{uid}{suffix}").resolve()
        candidate.relative_to(directory)
    if candidate.exists():
        raise PhotoPrismError(f"Refusing to overwrite {candidate.name}")
    return candidate


def _file_record(file_info: dict[str, Any]) -> dict[str, Any]:
    duration_ns, duration_seconds = duration_parts(file_info.get("Duration"))
    name = str(file_info.get("Name") or "")
    return {
        "name": _basename(name) or name,
        "hash": file_info.get("Hash"),
        "mime": file_info.get("Mime"),
        "size": file_info.get("Size"),
        "width": file_info.get("Width"),
        "height": file_info.get("Height"),
        "duration_ns": duration_ns,
        "duration_seconds": duration_seconds,
        "root": file_info.get("Root"),
        "original": is_original(file_info),
    }


def media_summary(detail: dict[str, Any]) -> dict[str, Any]:
    files = [item for item in (detail.get("Files") or []) if isinstance(item, dict)]
    originals = [_basename(str(item.get("Name") or "")) for item in files if is_original(item)]
    place = detail.get("Place") if isinstance(detail.get("Place"), dict) else {}
    return {
        "uid": detail.get("UID"),
        "type": classify_media(files, detail.get("Type")),
        "title": detail.get("Title") or "",
        "caption_summary": summarize_caption(detail.get("Caption")),
        "place": (place or {}).get("Label") or "",
        "taken_at": detail.get("TakenAtLocal") or detail.get("TakenAt") or "",
        "filenames": [name for name in originals if name],
    }


def media_detail(detail: dict[str, Any]) -> dict[str, Any]:
    files = [item for item in (detail.get("Files") or []) if isinstance(item, dict)]
    place = detail.get("Place") if isinstance(detail.get("Place"), dict) else {}
    camera = detail.get("Camera") if isinstance(detail.get("Camera"), dict) else {}
    labels: list[str] = []
    for row in detail.get("Labels") or []:
        if not isinstance(row, dict):
            continue
        label = row.get("Label")
        if isinstance(label, dict) and label.get("Name"):
            labels.append(str(label["Name"]))
    summary = media_summary(detail)
    return {
        "uid": summary["uid"],
        "type": summary["type"],
        "title": summary["title"],
        "caption": detail.get("Caption") or "",
        "place": {
            "label": (place or {}).get("Label") or "",
            "city": (place or {}).get("City") or "",
            "state": (place or {}).get("State") or "",
            "country": (place or {}).get("Country") or "",
        },
        "camera": {
            "name": (camera or {}).get("Name") or "",
            "make": (camera or {}).get("Make") or "",
            "model": (camera or {}).get("Model") or "",
            "iso": detail.get("Iso"),
            "focal_length": detail.get("FocalLength"),
            "f_number": detail.get("FNumber"),
            "exposure": detail.get("Exposure"),
        },
        "labels": labels,
        "taken_at": summary["taken_at"],
        "files": [_file_record(item) for item in files],
    }
