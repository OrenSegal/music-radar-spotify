"""Spotify Web API client with OAuth refresh token flow, search, and playlist management."""

from __future__ import annotations

import logging
import time
from dataclasses import asdict
import urllib.parse
import zlib
from typing import Optional

import requests

from .models import SpotifyMatch

logger = logging.getLogger(__name__)

ACCOUNTS_BASE = "https://accounts.spotify.com"
API_BASE = "https://api.spotify.com/v1"
# user-top-read / user-library-read are only used when profile "familiarity" is enabled.
DEFAULT_SCOPES = (
    "playlist-modify-public playlist-modify-private playlist-read-private "
    "user-top-read user-library-read user-library-modify ugc-image-upload"
)
# Which features need which extra scopes (checked by 'cli doctor').
FEATURE_SCOPES = {
    "familiarity": {"user-top-read", "user-library-read"},
    "learn_from_likes": {"user-library-read"},
    "triage_like": {"user-library-modify"},
    "covers": {"ugc-image-upload"},
}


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


MIN_GAP_SECONDS = 0.15
RATE_LIMIT_BACKOFF = (5, 15, 30, 60)  # Spotify often sends 429 without Retry-After


class SpotifyRateLimited(Exception):
    """Not a RequestException on purpose: per-candidate handlers must not swallow it. The run stops, the playlist
    stays as it was, and the scheduler waits out retry_after seconds before trying again."""

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = retry_after


class SpotifyClient:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str, max_retries: int = 4) -> None:
        self.max_retries = max_retries
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._access_token: Optional[str] = None
        self.granted_scopes: set[str] = set()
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
        self.granted_scopes = set((payload.get("scope") or "").split())
        return self._access_token

    def _request(self, method: str, path: str, **kwargs) -> dict:
        headers = kwargs.pop("headers", {})
        url = path if path.startswith("http") else f"{API_BASE}{path}"
        for attempt in range(self.max_retries + 1):
            gap = MIN_GAP_SECONDS - (time.monotonic() - getattr(self, "_last_call", 0.0))
            if gap > 0:
                time.sleep(gap)  # pace bursts: Spotify limits per rolling 30 s window
            self._last_call = time.monotonic()
            headers["Authorization"] = f"Bearer {self._ensure_token()}"
            resp = self._session.request(method, url, headers=headers, timeout=20, **kwargs)
            last = attempt >= self.max_retries
            if resp.status_code == 401 and not last:
                self._access_token = None  # expired mid-run
                continue
            # 429 means "not processed", safe to retry any method; 5xx only for reads (a POST may have landed).
            if resp.status_code == 429 and "QUOTA_EXCEEDED" in (getattr(resp, "text", "") or "") and not resp.headers.get("Retry-After"):
                raise SpotifyRateLimited("daily quota exceeded", retry_after=6 * 3600)  # waiting seconds won't help
            if resp.status_code == 429 and last:
                raise SpotifyRateLimited(f"still rate limited after {attempt} retries on {path}", retry_after=600)
            if not last and (resp.status_code == 429 or (resp.status_code >= 500 and method == "GET")):
                backoff = RATE_LIMIT_BACKOFF[min(attempt, len(RATE_LIMIT_BACKOFF) - 1)] if resp.status_code == 429 else 2**attempt
                delay = float(resp.headers.get("Retry-After") or backoff)
                if delay > 120:
                    raise SpotifyRateLimited(f"Spotify asked to wait {delay:.0f}s", retry_after=delay)  # fail now instead of stalling the job
                logger.warning("Spotify %s on %s %s; retrying in %.0fs", resp.status_code, method, path, delay)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp.json() if resp.content else {}  # may be a list (e.g. /me/library/contains)
        return {}

    def get_current_user_id(self) -> str:
        return self._request("GET", "/me")["id"]

    def ensure_playlist(self, playlist_id: str, name: str, description: str, public: bool = False) -> str:
        if playlist_id:
            return playlist_id
        # POST /users/{id}/playlists was removed in Feb 2026; /me/playlists replaces it.
        created = self._request(
            "POST",
            "/me/playlists",
            json={"name": name, "description": description, "public": public},
        )
        return created["id"]

    def get_playlist_tracks(self, playlist_id: str) -> list[dict]:
        """Full track objects in order. Uses /items (the /tracks endpoints were removed in Feb 2026)."""
        out: list[dict] = []
        next_url: Optional[str] = f"/playlists/{playlist_id}/items?limit=50"
        while next_url:
            data = self._request("GET", next_url)
            for entry in data.get("items", []):
                track = entry.get("item") or entry.get("track")  # 'track' is the deprecated name
                if track and track.get("id") and track.get("uri") and track.get("type", "track") == "track":
                    out.append(track)
            next_url = data.get("next")
        return out

    def get_playlist_items(self, playlist_id: str) -> list[tuple[str, str]]:
        return [(t["id"], t["uri"]) for t in self.get_playlist_tracks(playlist_id)]

    def library_contains(self, uris: list[str]) -> set[str]:
        """URIs from the list that are in the user's Liked Songs (needs user-library-read)."""
        liked: set[str] = set()
        for i in range(0, len(uris), 40):
            chunk = uris[i : i + 40]
            flags = self._request("GET", "/me/library/contains", params={"uris": ",".join(chunk)})
            if isinstance(flags, list):
                liked.update(u for u, f in zip(chunk, flags) if f)
        return liked

    def save_to_library(self, uris: list[str]) -> None:
        for i in range(0, len(uris), 40):
            self._request("PUT", "/me/library", params={"uris": ",".join(uris[i : i + 40])})

    def get_snapshot_id(self, playlist_id: str) -> str:
        return self._request("GET", f"/playlists/{playlist_id}", params={"fields": "snapshot_id"}).get("snapshot_id", "")

    def search_artist_tracks(self, artist: str, limit: int = 10) -> list[dict]:
        data = self._request("GET", "/search", params={"q": f'artist:"{artist}"', "type": "track", "limit": min(limit, 10)})
        return data.get("tracks", {}).get("items", [])

    def get_deep_cut(self, artist_id: str, min_age_days: int, salt: str) -> Optional[SpotifyMatch]:
        """An older catalog track by this artist; `salt` (e.g. the ISO week) rotates which one."""
        from datetime import date as _date

        data = self._request(
            "GET", f"/artists/{artist_id}/albums", params={"include_groups": "album,single", "limit": 20}
        )
        today = _date.today()
        old = []
        for al in data.get("items", []):
            rd = (al.get("release_date") or "")[:10]
            try:
                y, m, d = (rd.split("-") + ["07", "01"])[:3] if len(rd) >= 4 else ("", "", "")
                age = (today - _date(int(y), int(m or 7), int(d or 1))).days
            except ValueError:
                continue
            if age >= min_age_days and al.get("album_type") != "compilation":
                old.append(al)
        if not old:
            return None
        pick = old[zlib.crc32(f"{artist_id}:{salt}".encode()) % len(old)]  # stable across runs, unlike hash()
        tracks = self._request("GET", f"/albums/{pick['id']}/tracks", params={"limit": 20}).get("items", [])
        if not tracks:
            return None
        t = tracks[zlib.crc32(f"{salt}:{pick['id']}".encode()) % len(tracks)]
        return match_from_track({**t, "album": pick})

    def get_track(self, track_id: str):
        return match_from_track(self._request("GET", f"/tracks/{track_id}"))

    def upload_cover(self, playlist_id: str, jpeg: bytes) -> None:
        import base64

        self._request("PUT", f"/playlists/{playlist_id}/images", data=base64.b64encode(jpeg),
                      headers={"Content-Type": "image/jpeg"})

    def update_playlist_details(self, playlist_id: str, description: str) -> None:
        self._request("PUT", f"/playlists/{playlist_id}", json={"description": description[:300]})

    def get_playlist_track_ids(self, playlist_id: str) -> set[str]:
        return {tid for tid, _ in self.get_playlist_items(playlist_id)}

    def get_known_artists(self, time_ranges: list[str]) -> set[str]:
        """Artist names from the user's top artists and recent saved tracks; empty if the scope is missing."""
        names: set[str] = set()
        try:
            for tr in time_ranges:
                data = self._request("GET", "/me/top/artists", params={"time_range": tr, "limit": 50})
                names.update(a.get("name", "") for a in data.get("items", []))
            saved = self._request("GET", "/me/tracks", params={"limit": 50})
            for it in saved.get("items", []):
                names.update(a.get("name", "") for a in (it.get("track") or {}).get("artists", []))
        except requests.RequestException as exc:
            logger.warning("Familiarity lookup failed (re-auth with user-top-read/user-library-read?): %s", exc)
        names.discard("")
        return names

    def add_tracks(self, playlist_id: str, track_uris: list[str]) -> None:
        for i in range(0, len(track_uris), 100):
            chunk = track_uris[i : i + 100]
            self._request("POST", f"/playlists/{playlist_id}/items", json={"uris": chunk})

    def replace_tracks(self, playlist_id: str, track_uris: list[str]) -> None:
        first = track_uris[:100]
        self._request("PUT", f"/playlists/{playlist_id}/items", json={"uris": first})
        if len(track_uris) > 100:
            self.add_tracks(playlist_id, track_uris[100:])

    def search_release_track(self, artist: str, title: str, prefer_kind: str = "unknown") -> Optional[SpotifyMatch]:
        """Cached front for _search_release_track: radars share candidates, so one lookup serves them all.

        Hits are kept 14 days; misses 2 days (a release may reach Spotify late). self.cache is a StateStore or None.
        """
        cache = getattr(self, "cache", None)
        key = f"sp:{prefer_kind}:{artist.lower()}|{title.lower()}"
        if cache is not None:
            hit = cache.cached_tags(key, 14)
            if hit == []:
                hit = cache.cached_tags(key, 2)
            if hit is not None:
                return SpotifyMatch(**hit[0]) if hit else None
        match = self._search_release_track(artist, title, prefer_kind)
        if cache is not None:
            cache.cache_tags(key, [asdict(match)] if match else [])
        return match

    def _search_release_track(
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
            artist_ids=[a.get("id", "") for a in t.get("artists", [])],
            album_id=album.get("id", ""),
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=int(t.get("popularity", 0)),
            external_url=t.get("external_urls", {}).get("spotify", ""),
            explicit=bool(t.get("explicit", False)),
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
            artist_ids=[a.get("id", "") for a in lead.get("artists", [])],
            album_id=album.get("id", ""),
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=0,
            external_url=lead.get("external_urls", {}).get("spotify", ""),
            explicit=bool(lead.get("explicit", False)),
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
            artist_ids=[a.get("id", "") for a in chosen.get("artists", [])],
            album_id=album_id,
            album_name=album.get("name", ""),
            album_type=album.get("album_type", "unknown"),
            release_date=album.get("release_date", ""),
            release_date_precision=album.get("release_date_precision", "day"),
            popularity=int(chosen.get("popularity", 0)),
            external_url=chosen.get("external_urls", {}).get("spotify", ""),
            explicit=bool(chosen.get("explicit", False)),
        )


def match_from_track(t: dict) -> SpotifyMatch:
    album = t.get("album", {}) or {}
    return SpotifyMatch(
        track_id=t["id"],
        track_uri=t["uri"],
        track_name=t.get("name", ""),
        artist_names=[a["name"] for a in t.get("artists", [])],
        artist_ids=[a.get("id", "") for a in t.get("artists", [])],
        album_id=album.get("id", ""),
        album_name=album.get("name", ""),
        album_type=album.get("album_type", "unknown"),
        release_date=album.get("release_date", ""),
        release_date_precision=album.get("release_date_precision", "day"),
        popularity=int(t.get("popularity", 0) or 0),
        external_url=t.get("external_urls", {}).get("spotify", ""),
        explicit=bool(t.get("explicit", False)),
    )
