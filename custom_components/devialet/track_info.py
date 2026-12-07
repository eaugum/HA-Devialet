"""What to show for a track played over UPnP: title, artist, album and cover.

The speaker shows only what the DIDL metadata sent with the URL says, so it's
gathered here: from the action's extra data, and for a file in one of Home
Assistant's media folders, from its tags and cover art.
"""
from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
import logging
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlparse

from aiohttp import web
import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4, MP4Cover

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

DEFAULT_TITLE = "Home Assistant"

COVER_URL = "/api/devialet/cover"

RADIO_BROWSER = "radio_browser"
RADIO_BROWSER_PREFIX = f"media-source://{RADIO_BROWSER}/"

# Image files next to the track that are taken as its cover, in this order
COVER_FILES = ("cover", "folder", "front", "album", "albumart")
COVER_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")


@dataclass
class TrackInfo:
    """What the speaker shows for a track."""

    title: str = DEFAULT_TITLE
    artist: str | None = None
    album: str | None = None
    image_url: str | None = None

    def didl(self) -> dict[str, str]:
        """Return the DIDL properties besides the title."""
        properties: dict[str, str] = {}
        if self.artist:
            properties["artist"] = self.artist
            properties["creator"] = self.artist
        if self.album:
            properties["album"] = self.album
        if self.image_url:
            properties["album_art_uri"] = self.image_url
        return properties


async def async_get_track_info(
    hass: HomeAssistant,
    media_path: str | None,
    extra: dict[str, Any],
    media_source_id: str | None = None,
) -> TrackInfo:
    """Gather what to show for a track.

    media_path is the path a media source item resolved to, e.g.
    /media/local/Album/01.flac. media_source_id is the item played, e.g.
    media-source://radio_browser/<station uuid>. What extra gives wins over
    the file's tags and the station.
    """
    info = _from_extra(extra)
    if media_source_id and (station := await _async_station(hass, media_source_id)):
        name, favicon = station
        info.title = info.title or name
        info.image_url = info.image_url or favicon
    if media_path and (found := _local_file(hass, media_path)):
        media_dir, relative = found
        tags = await hass.async_add_executor_job(
            _read_file, Path(hass.config.media_dirs[media_dir]) / relative
        )
        if tags:
            title, artist, album, has_cover = tags
            info.title = info.title or title
            info.artist = info.artist or artist
            info.album = info.album or album
            if not info.image_url and has_cover:
                info.image_url = _cover_url(hass, media_dir, relative)
        if not info.title:
            info.title = PurePosixPath(relative).stem
    info.title = info.title or DEFAULT_TITLE
    return info


def _from_extra(extra: dict[str, Any]) -> TrackInfo:
    """Read the track from the action's extra data.

    Takes the title and thumb keys, and a metadata dict like the one Cast and
    DLNA players take (title, artist, albumName and images).
    """
    metadata = extra.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    images = metadata.get("images")
    image = images[0].get("url") if isinstance(images, list) and images and isinstance(images[0], dict) else None
    return TrackInfo(
        title=_text(extra.get("title")) or _text(metadata.get("title")) or "",
        artist=_text(metadata.get("artist")),
        album=_text(metadata.get("albumName")) or _text(metadata.get("album")),
        image_url=_text(extra.get("thumb")) or _text(image),
    )


async def _async_station(
    hass: HomeAssistant, media_source_id: str
) -> tuple[str | None, str | None] | None:
    """Return (name, logo) of a Radio Browser station, or None.

    Resolving a station gives only its stream URL, so the name is looked up
    through the Radio Browser integration's client.
    """
    if not media_source_id.startswith(RADIO_BROWSER_PREFIX):
        return None
    uuid = media_source_id.removeprefix(RADIO_BROWSER_PREFIX).strip("/")
    entries = hass.config_entries.async_loaded_entries(RADIO_BROWSER)
    if not uuid or not entries:
        return None
    try:
        station = await entries[0].runtime_data.station(uuid=uuid)
    except Exception:  # noqa: BLE001 - the title is only nice to have
        _LOGGER.debug("Could not look up radio station %s", uuid, exc_info=True)
        return None
    if not station:
        return None
    return _text(station.name), _text(station.favicon)


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _local_file(hass: HomeAssistant, media_path: str) -> tuple[str, str] | None:
    """Return (media dir, path inside it) for a path under /media/, if safe."""
    parts = PurePosixPath(unquote(urlparse(media_path).path)).parts
    if len(parts) < 4 or parts[:2] != ("/", "media"):
        return None
    media_dir, relative = parts[2], "/".join(parts[3:])
    if media_dir not in hass.config.media_dirs or ".." in parts:
        return None
    return media_dir, relative


def _read_file(path: Path) -> tuple[str | None, str | None, str | None, bool] | None:
    """Return (title, artist, album, has a cover) for a file, or None."""
    try:
        audio = mutagen.File(path, easy=True)
    except (OSError, mutagen.MutagenError) as err:
        _LOGGER.debug("Can't read tags from %s: %s", path, err)
        return None
    tags = (audio.tags if audio is not None else None) or {}

    def first(key: str) -> str | None:
        values = tags.get(key) or []
        return _text(str(values[0])) if values else None

    has_cover = _folder_cover(path) is not None or _embedded_cover(path) is not None
    return (
        first("title"),
        first("artist") or first("albumartist"),
        first("album"),
        has_cover,
    )


def _embedded_cover(path: Path) -> tuple[bytes, str] | None:
    """Return (image, content type) of the cover in a file's tags."""
    try:
        audio = mutagen.File(path)
    except (OSError, mutagen.MutagenError):
        return None
    if isinstance(audio, FLAC) and audio.pictures:
        picture = min(audio.pictures, key=lambda p: p.type != 3)  # 3: front cover
        return picture.data, picture.mime or "image/jpeg"
    if audio is not None and isinstance(audio.tags, ID3):
        if frames := audio.tags.getall("APIC"):
            frame = min(frames, key=lambda f: f.type != 3)
            return frame.data, frame.mime or "image/jpeg"
    if isinstance(audio, MP4) and audio.tags and (covers := audio.tags.get("covr")):
        cover = covers[0]
        png = cover.imageformat == MP4Cover.FORMAT_PNG
        return bytes(cover), "image/png" if png else "image/jpeg"
    return None


def _folder_cover(path: Path) -> Path | None:
    """Return the cover image next to a file, if there is one."""
    try:
        images = {
            child.name.lower(): child
            for child in path.parent.iterdir()
            if child.suffix.lower() in COVER_EXTENSIONS
        }
    except OSError:
        return None
    for name in COVER_FILES:
        for extension in COVER_EXTENSIONS:
            if image := images.get(name + extension):
                return image
    return None


def _cover_url(hass: HomeAssistant, media_dir: str, relative: str) -> str:
    """Return a signed URL the speaker can fetch the cover from."""
    return async_process_play_media_url(
        hass, f"{COVER_URL}/{quote(media_dir)}/{quote(relative)}"
    )


class DevialetCoverView(HomeAssistantView):
    """Serves the cover of a file in a media folder."""

    url = COVER_URL + "/{media_dir}/{location:.*}"
    name = "api:devialet:cover"

    async def get(
        self, request: web.Request, media_dir: str, location: str
    ) -> web.StreamResponse:
        """Return the cover: the image next to the file, else the one in its tags."""
        hass: HomeAssistant = request.app["hass"]
        found = _local_file(hass, f"/media/{media_dir}/{location}")
        if found is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        path = Path(hass.config.media_dirs[found[0]]) / found[1]
        if image := await hass.async_add_executor_job(_folder_cover, path):
            return web.FileResponse(image)
        if embedded := await hass.async_add_executor_job(_embedded_cover, path):
            data, content_type = embedded
            return web.Response(body=data, content_type=content_type)
        return web.Response(status=HTTPStatus.NOT_FOUND)
