"""Spotify Web API client with OAuth refresh token flow, search, and playlist management."""

from __future__ import annotations

import logging
import urllib.parse
from typing import Optional

import requests

from .models import SpotifyMatch

logger = logging.getLogger(__name__)

ACCOUNTS_BASE = "https://accounts.spotify.com"
API_BASE = "https://api.spotify.com/v1"
DEFAULT_SCOPES = "playlist-modify-public playlist-modify-private playlist-read-private"


def build_auth_url(client_id: str, redirect_uri: str, scopes: str = DEFAULT_SCOPES) -> str:
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scopes,
    }
    return f"{ACCOUNTS_BASE}/authorize?{urllib.parse.urlencode(params)}"


def exchange_code_for_tokens(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    resp = requests.post(
        f"{ACCOUNTS_BASE}/api/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
        auth=(client_id, client_secret),
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


class SpotifyClient:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._access_token: Optional[str] = None
        self._session = requests.Session()

    def _ensure_token(self) -> str:
        if self._access_token:
            return self._access_token
        resp = self._session.post(
            f"{ACCOUNTS_BASE}/api/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            },
            auth=(self.client_id, self.client_secret),
            timeout=15,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._access_token = payload["access_token"]
        return self._access_token

    def _request(self, method: str, path: str, **kwargs) -> dict:
        token = self._ensure_token()
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {token}"
        url = path if path.startswith("http") else f"{API_BASE}{path}"
        resp = self._session.request(method, url, headers=headers, timeout=20, **kwargs)
        resp.raise_for_status()
        if not resp.content:
            return {}
        return resp.json()

    def get_current_user_id(self) -> str:
        return self._request("GET", "/me")["id"]

    def ensure_playlist(self, playlist_id: str, name: str, description: str, public: bool = False) -> str:
        if playlist_id:
            return playlist_id
        user_id = self.get_current_user_id()
        created = self._request(
            "POST",
            f"/users/{user_id}/playlists",
            json={"name": name, "description": description, "public": public},
        )
        return created["id"]

    def get_playlist_track_ids(self, playlist_id: str) -> set[str]:
        ids: set[str] = set()
        next_url: Optional[str] = f"/playlists/{playlist_id}/tracks?fields=items(track(id)),next&limit=100"
        while next_url:
            data = self._request("GET", next_url)
            for item in data.get("items", []):
                track = item.get("track")
                if track and track.get("id"):
                    ids.add(track["id"])
            next_url = data.get("next")
        return ids

    def add_tracks(self, playlist_id: str, track_uris: list[str]) -> None:
        for i in range(0, len(track_uris), 100):
            chunk = track_uris[i : i + 100]
            self._request("POST", f"/playlists/{playlist_id}/tracks", json={"uris": chunk})

    def replace_tracks(self, playlist_id: str, track_uris: list[str]) -> None:
        first = track_uris[:100]
        self._request("PUT", f"/playlists/{playlist_id}/tracks", json={"uris": first})
        if len(track_uris) > 100:
            self.add_tracks(playlist_id, track_uris[100:])

    def search_release_track(
        self,
        artist: str,
        title: str,
        prefer_kind: str = "unknown",
    ) -> Optional[SpotifyMatch]:
        """Resolve an artist + release title to a single SpotifyMatch.

        For albums/EPs, pick the lead/most popular non-compilation track from the album.
        For singles/tracks, search tracks directly first.
        """
        if not artist or not title:
            return None

        if prefer_kind in ("album", "ep"):
            match = self._search_album_representative_track(artist, title)
            if match:
                return match
            return self._search_track(artist, title)

        match = self._search_track(artist, title)
        if match:
            return match
        return self._search_album_representative_track(artist, title)

    def _search_track(self, artist: str, title: str) -> Optional[SpotifyMatch]:
        query = f'track:"{title}" artist:"{artist}"'
        data = self._request("GET", "/search", params={"q": query, "type": "track", "limit": 5})
        items = data.get("tracks", {}).get("items", [])
        if not items:
            # Relaxed fallback without quotes
            data = self._request("GET", "/search", params={"q": f"{artist} {title}", "type": "track", "limit": 5})
            items = data.get("tracks", {}).get("items", [])
        if not items:
            return None

        # Prefer non-compilation tracks with matching artist substring
        artist_lower = artist.lower()
        items.sort(
            key=lambda t: (
                t.get("album", {}).get("album_type") != "compilation",
                any(artist_lower in a.get("name", "").lower() for a in t.get("artists", [])),
                t.get("popularity", 0),
            ),
            reverse=True,
        )
        t = items[0]
        album = t.get("album", {})
        return SpotifyMatch(
            track_id=t["id"],
            track_uri=t["uri"],
            track_name=t["name"],
            artist_names=[a["name"] for a in t.get("artists", [])],
            album_id=album.get("id", ""),
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=int(t.get("popularity", 0)),
            external_url=t.get("external_urls", {}).get("spotify", ""),
        )

    def _search_album_representative_track(self, artist: str, title: str) -> Optional[SpotifyMatch]:
        query = f'album:"{title}" artist:"{artist}"'
        data = self._request("GET", "/search", params={"q": query, "type": "album", "limit": 5})
        albums = data.get("albums", {}).get("items", [])
        if not albums:
            return None

        artist_lower = artist.lower()
        albums.sort(
            key=lambda al: (
                al.get("album_type") != "compilation",
                any(artist_lower in a.get("name", "").lower() for a in al.get("artists", [])),
                al.get("release_date", ""),
            ),
            reverse=True,
        )
        album = albums[0]
        tracks_data = self._request("GET", f"/albums/{album['id']}/tracks", params={"limit": 10})
        tracks = tracks_data.get("items", [])
        if not tracks:
            return None

        lead = tracks[0]
        return SpotifyMatch(
            track_id=lead["id"],
            track_uri=lead["uri"],
            track_name=lead["name"],
            artist_names=[a["name"] for a in lead.get("artists", [])],
            album_id=album.get("id", ""),
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=0,
            external_url=lead.get("external_urls", {}).get("spotify", ""),
        )

    def get_new_release_albums(self, limit: int = 50) -> list[dict]:
        """Fetch recent album releases from Spotify's browse/new-releases endpoint."""
        albums: list[dict] = []
        offset = 0
        while len(albums) < limit:
            page_size = min(50, limit - len(albums))
            try:
                data = self._request("GET", "/browse/new-releases", params={"limit": page_size, "offset": offset})
            except requests.RequestException as exc:
                logger.warning("Failed to fetch Spotify new releases: %s", exc)
                break
            items = data.get("albums", {}).get("items", [])
            if not items:
                break
            albums.extend(items)
            offset += len(items)
            if len(items) < page_size:
                break
        return albums

    def search_album(self, artist: str, title: str) -> Optional[dict]:
        """Search Spotify for a specific album by artist and title."""
        if not artist or not title:
            return None
        query = f'album:"{title}" artist:"{artist}"'
        data = self._request("GET", "/search", params={"q": query, "type": "album", "limit": 5})
        albums = data.get("albums", {}).get("items", [])
        if not albums:
            return None
        artist_lower = artist.lower()
        albums.sort(
            key=lambda al: (
                al.get("album_type") == "album",
                al.get("album_type") != "compilation",
                any(artist_lower in a.get("name", "").lower() for a in al.get("artists", [])),
                al.get("release_date", ""),
            ),
            reverse=True,
        )
        return albums[0]

    def get_most_popular_track_on_album(self, album: dict) -> Optional[SpotifyMatch]:
        """Return the single most-listened (highest popularity) track on an album.

        Spotify's /albums/{id}/tracks endpoint omits popularity, so we fetch full
        track objects in one batched /tracks?ids=... call per album.
        """
        album_id = album.get("id", "")
        if not album_id:
            return None
        tracks_data = self._request("GET", f"/albums/{album_id}/tracks", params={"limit": 50})
        simplified = tracks_data.get("items", [])
        if not simplified:
            return None

        track_ids = [t["id"] for t in simplified if t.get("id")][:50]
        full_tracks: list[dict] = []
        if track_ids:
            try:
                batch = self._request("GET", "/tracks", params={"ids": ",".join(track_ids)})
                full_tracks = [t for t in batch.get("tracks", []) if t]
            except requests.RequestException as exc:
                logger.warning("Failed to fetch batch track popularity for album %s: %s", album_id, exc)

        chosen = (
            max(full_tracks, key=lambda t: (int(t.get("popularity", 0)), -int(t.get("track_number", 99))))
            if full_tracks
            else simplified[0]
        )
        return SpotifyMatch(
            track_id=chosen["id"],
            track_uri=chosen["uri"],
            track_name=chosen["name"],
            artist_names=[a["name"] for a in chosen.get("artists", [])],
            album_id=album_id,
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=int(chosen.get("popularity", 0)),
            external_url=chosen.get("external_urls", {}).get("spotify", ""),
        )
