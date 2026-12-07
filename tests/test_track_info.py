"""Title, artist, album and cover for tracks played over UPnP."""
from __future__ import annotations

from pathlib import Path
import struct
from unittest.mock import AsyncMock, MagicMock, patch

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3
from mutagen.mp4 import MP4, MP4Cover
import pytest

from custom_components.devialet.track_info import (
    COVER_URL,
    DEFAULT_TITLE,
    TrackInfo,
    async_get_track_info,
)
from homeassistant.components import media_source
from homeassistant.core import HomeAssistant

from .test_init import PLAYER, _setup
from .test_play_media import _play

PNG = b"\x89PNG\r\n\x1a\nfake"


def _flac(path: Path, cover: bool = False, **tags: str) -> Path:
    """Write a FLAC file with no audio and the given tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream_info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    stream_info += ((44100 << 44) | (1 << 41) | (15 << 36)).to_bytes(8, "big")
    stream_info += b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + stream_info)
    audio = FLAC(path)
    for key, value in tags.items():
        audio[key] = value
    if cover:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/png"
        picture.data = PNG
        audio.add_picture(picture)
    audio.save()
    return path


@pytest.fixture
def media_dir(hass: HomeAssistant, tmp_path: Path) -> Path:
    hass.config.media_dirs = {"local": str(tmp_path)}
    return tmp_path


async def test_tags_from_local_file(hass: HomeAssistant, media_dir: Path) -> None:
    _flac(
        media_dir / "Coldplay" / "06 - Fun.flac",
        title="Fun (feat. Tove Lo)",
        artist="Coldplay",
        album="A Head Full Of Dreams",
    )

    info = await async_get_track_info(
        hass, "/media/local/Coldplay/06%20-%20Fun.flac?authSig=x", {}
    )

    assert info == TrackInfo("Fun (feat. Tove Lo)", "Coldplay", "A Head Full Of Dreams")
    assert info.didl() == {
        "artist": "Coldplay",
        "creator": "Coldplay",
        "album": "A Head Full Of Dreams",
    }


async def test_album_artist_when_no_artist(hass: HomeAssistant, media_dir: Path) -> None:
    _flac(media_dir / "a.flac", albumartist="Various")
    info = await async_get_track_info(hass, "/media/local/a.flac", {})
    assert info.artist == "Various"
    assert info.title == "a"


async def test_file_without_tags_uses_file_name(
    hass: HomeAssistant, media_dir: Path
) -> None:
    (media_dir / "Song name.mp3").write_bytes(b"not audio")
    info = await async_get_track_info(hass, "/media/local/Song%20name.mp3", {})
    assert info == TrackInfo("Song name")


async def test_missing_file_uses_file_name(hass: HomeAssistant, media_dir: Path) -> None:
    info = await async_get_track_info(hass, "/media/local/gone.flac", {})
    assert info == TrackInfo("gone")


@pytest.mark.parametrize(
    "path",
    [
        "/media/other/a.flac",
        "/media/local",
        "/api/tts_proxy/a.mp3",
        "/media/local/../secret.flac",
        "http://example.invalid/a.flac",
    ],
)
async def test_paths_outside_media_dirs_are_not_read(
    hass: HomeAssistant, media_dir: Path, path: str
) -> None:
    with patch("custom_components.devialet.track_info._read_file") as read:
        info = await async_get_track_info(hass, path, {})
    read.assert_not_called()
    assert info == TrackInfo(DEFAULT_TITLE)


async def test_extra_wins_over_tags(hass: HomeAssistant, media_dir: Path) -> None:
    _flac(media_dir / "a.flac", title="Tag title", artist="Tag artist", album="Tag album")
    info = await async_get_track_info(
        hass,
        "/media/local/a.flac",
        {
            "metadata": {
                "title": "Meta title",
                "artist": "Meta artist",
                "images": [{"url": "http://img.invalid/c.jpg"}],
            },
            "title": "Extra title",
        },
    )
    assert info == TrackInfo(
        "Extra title", "Meta artist", "Tag album", "http://img.invalid/c.jpg"
    )


async def test_extra_without_media_path(hass: HomeAssistant) -> None:
    info = await async_get_track_info(
        hass,
        None,
        {"metadata": {"title": "T", "albumName": "Album"}, "thumb": "http://t.invalid/x.png"},
    )
    assert info == TrackInfo("T", None, "Album", "http://t.invalid/x.png")
    assert info.didl() == {"album": "Album", "album_art_uri": "http://t.invalid/x.png"}


@pytest.mark.parametrize(
    "extra",
    [{}, {"metadata": "nonsense"}, {"metadata": {"images": ["x"]}}, {"title": "  "}],
)
async def test_bad_extra_is_ignored(hass: HomeAssistant, extra: dict) -> None:
    assert await async_get_track_info(hass, None, extra) == TrackInfo(DEFAULT_TITLE)


async def test_embedded_cover_is_served(
    hass: HomeAssistant, media_dir: Path, hass_client_no_auth
) -> None:
    await _setup_http(hass)
    _flac(media_dir / "Album" / "01 a.flac", cover=True, title="A")

    info = await async_get_track_info(hass, "/media/local/Album/01%20a.flac", {})

    assert info.image_url is not None
    assert f"{COVER_URL}/local/Album/01%20a.flac?authSig=" in info.image_url
    client = await hass_client_no_auth()
    response = await client.get(info.image_url.split("8123", 1)[-1])
    assert response.status == 200
    assert response.content_type == "image/png"
    assert await response.read() == PNG


async def test_folder_cover_wins(
    hass: HomeAssistant, media_dir: Path, hass_client
) -> None:
    await _setup_http(hass)
    _flac(media_dir / "Album" / "a.flac", cover=True)
    (media_dir / "Album" / "Folder.JPG").write_bytes(b"jpeg")

    info = await async_get_track_info(hass, "/media/local/Album/a.flac", {})
    assert info.image_url

    client = await hass_client()
    response = await client.get(f"{COVER_URL}/local/Album/a.flac")
    assert response.status == 200
    assert await response.read() == b"jpeg"


async def test_no_cover(hass: HomeAssistant, media_dir: Path, hass_client) -> None:
    await _setup_http(hass)
    _flac(media_dir / "a.flac", title="A")

    info = await async_get_track_info(hass, "/media/local/a.flac", {})
    assert info.image_url is None

    client = await hass_client()
    assert (await client.get(f"{COVER_URL}/local/a.flac")).status == 404
    assert (await client.get(f"{COVER_URL}/other/a.flac")).status == 404


def _mp3(path: Path, cover: bytes | None = None) -> Path:
    """Write an MP3 of silent frames with an ID3 tag."""
    frame = b"\xff\xfb\x90\x64" + b"\x00" * 413
    path.write_bytes(frame * 10)
    tags = ID3()
    if cover:
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=cover))
    tags.save(path)
    return path


async def test_mp3_cover_is_served(
    hass: HomeAssistant, media_dir: Path, hass_client
) -> None:
    await _setup_http(hass)
    _mp3(media_dir / "a.mp3", cover=PNG)

    assert (await async_get_track_info(hass, "/media/local/a.mp3", {})).image_url

    client = await hass_client()
    response = await client.get(f"{COVER_URL}/local/a.mp3")
    assert response.content_type == "image/png"
    assert await response.read() == PNG


async def test_mp3_without_cover(hass: HomeAssistant, media_dir: Path) -> None:
    _mp3(media_dir / "a.mp3")
    assert (await async_get_track_info(hass, "/media/local/a.mp3", {})).image_url is None


@pytest.mark.parametrize(
    ("image_format", "content_type"),
    [(MP4Cover.FORMAT_PNG, "image/png"), (MP4Cover.FORMAT_JPEG, "image/jpeg")],
)
async def test_mp4_cover_is_served(
    hass: HomeAssistant,
    media_dir: Path,
    hass_client,
    image_format: int,
    content_type: str,
) -> None:
    await _setup_http(hass)
    (media_dir / "a.m4a").write_bytes(b"")
    audio = MagicMock(spec=MP4)
    audio.tags = {"covr": [MP4Cover(b"img", image_format)]}
    with patch("custom_components.devialet.track_info.mutagen.File", return_value=audio):
        client = await hass_client()
        response = await client.get(f"{COVER_URL}/local/a.m4a")
    assert response.content_type == content_type
    assert await response.read() == b"img"


async def test_cover_of_missing_file(
    hass: HomeAssistant, media_dir: Path, hass_client
) -> None:
    await _setup_http(hass)
    client = await hass_client()
    assert (await client.get(f"{COVER_URL}/local/gone/a.flac")).status == 404


async def test_cover_needs_auth(
    hass: HomeAssistant, media_dir: Path, hass_client_no_auth
) -> None:
    await _setup_http(hass)
    _flac(media_dir / "a.flac", cover=True)
    client = await hass_client_no_auth()
    assert (await client.get(f"{COVER_URL}/local/a.flac")).status == 401


async def test_play_media_sends_track_info(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    renderer,
    media_dir: Path,
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _flac(media_dir / "a.flac", title="Fun", artist="Coldplay", album="AHFOD")
    resolved = media_source.PlayMedia("/media/local/a.flac?authSig=x", "audio/flac")
    with (
        patch.object(media_source, "is_media_source_id", return_value=True),
        patch.object(
            media_source, "async_resolve_media", AsyncMock(return_value=resolved)
        ),
    ):
        await _play(hass, "media-source://media_source/local/a.flac")

    assert renderer.plays[0][1:] == ("Fun", "audio/flac")
    assert renderer.didls == [
        {"artist": "Coldplay", "creator": "Coldplay", "album": "AHFOD"}
    ]
    assert hass.states.get(PLAYER)


async def _setup_http(hass: HomeAssistant) -> None:
    """Load http and register the cover view, as the integration does."""
    from custom_components.devialet.track_info import DevialetCoverView
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    hass.http.register_view(DevialetCoverView())


RADIO_ID = "media-source://radio_browser/9617a958-0601-11e8-ae97-52543be04c81"


@pytest.fixture
def station(hass: HomeAssistant):
    """A loaded Radio Browser entry; set what its client's station() returns."""
    client = MagicMock()
    client.station = AsyncMock(
        return_value=MagicMock(favicon="https://nrk.no/p3.png")
    )
    client.station.return_value.name = "NRK P3"
    entry = MagicMock(runtime_data=client)
    with patch.object(
        hass.config_entries,
        "async_loaded_entries",
        side_effect=lambda domain: [entry] if domain == "radio_browser" else [],
    ):
        yield client.station


async def test_radio_station_name_and_logo(hass: HomeAssistant, station) -> None:
    info = await async_get_track_info(hass, None, {}, RADIO_ID)
    station.assert_awaited_once_with(uuid="9617a958-0601-11e8-ae97-52543be04c81")
    assert info == TrackInfo("NRK P3", image_url="https://nrk.no/p3.png")


async def test_extra_title_wins_over_station(hass: HomeAssistant, station) -> None:
    info = await async_get_track_info(hass, None, {"title": "Mine"}, RADIO_ID)
    assert info == TrackInfo("Mine", image_url="https://nrk.no/p3.png")


async def test_station_lookup_failure_falls_back(hass: HomeAssistant, station) -> None:
    station.side_effect = OSError("down")
    info = await async_get_track_info(hass, None, {}, RADIO_ID)
    assert info == TrackInfo(DEFAULT_TITLE)


async def test_no_radio_browser_entry(hass: HomeAssistant) -> None:
    info = await async_get_track_info(hass, None, {}, RADIO_ID)
    assert info == TrackInfo(DEFAULT_TITLE)
