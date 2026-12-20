"""MCP server so personal assistants (Claude, ChatGPT, others) can steer your radars in plain language.

Run: music-radar mcp   (stdio). Needs the optional extra: pip install 'music-radar[mcp]'
"""

from __future__ import annotations

from typing import Optional

from .control import Radar

INSTRUCTIONS = """Music Radar builds Spotify playlists ("radars") from what music outlets cover, shaped by the user's likes and removals.
Each radar has three dials, 0-100: discovery (familiar -> new names), variety (focused -> spread across outlets and genres),
freshness (older/back catalog -> just released). Prefer preview_radar before run_radar, and say what changed.
Liking a track in Spotify keeps it and teaches the radar; removing it from the playlist rejects it."""


def build_server(radar: Optional[Radar] = None):
    from mcp.server.mcpserver import MCPServer

    r = radar or Radar()
    from . import __version__

    server = MCPServer("music-radar", instructions=INSTRUCTIONS, version=__version__)

    @server.tool()
    def list_radars() -> dict:
        """All radars with their dials, playlist links, genre lanes and last run time, plus the lanes available."""
        return {"radars": r.radars(), "available_lanes": r.lanes()}

    @server.tool()
    def set_dials(radar: str, discovery: Optional[int] = None, variety: Optional[int] = None,
                  freshness: Optional[int] = None) -> dict:
        """Change a radar's dials (each 0-100; omit to keep). Takes effect on the next run."""
        return r.set_dials(radar, discovery=discovery, variety=variety, freshness=freshness)

    @server.tool()
    def preview_radar(radar: str) -> dict:
        """Dry run: what the radar would put on its playlist now, with a reason per track. Writes nothing."""
        return r.preview(radar)

    @server.tool()
    def run_radar(radar: str) -> dict:
        """Update the radar's Spotify playlist now. Changes the user's playlist; preview first."""
        return r.run(radar)

    @server.tool()
    def why_track(query: str) -> list[dict]:
        """Why a track or artist was picked, which radar added it, and whether it was liked or removed."""
        return r.why(query)

    @server.tool()
    def ban(kind: str, value: str, days: Optional[int] = None) -> str:
        """Keep an artist (kind='artist', name) or track (kind='track', Spotify id) out of every radar. days=None is forever."""
        if kind not in ("artist", "track"):
            raise ValueError("kind must be 'artist' or 'track'")
        return r.ban(kind, value, days)

    @server.tool()
    def unban(kind: str, value: str) -> str:
        """Lift a ban."""
        return "removed" if r.unban(kind, value) else "no such ban"

    @server.tool()
    def create_radar(name: str, title: str, lanes: Optional[list[str]] = None, seed_artists: Optional[list[str]] = None,
                     seed_playlists: Optional[list[str]] = None, max_tracks: int = 20, weekday: str = "fri",
                     hour: int = 9, tz: str = "UTC") -> dict:
        """New weekly radar. lanes limits genres (see list_radars); seed_artists follows their collaborators;
        seed_playlists (Spotify playlist ids) pulls new releases from those playlists. Its playlist is created on first run."""
        return r.create_radar(name, title, lanes, seed_artists, seed_playlists, max_tracks, weekday, hour, tz)

    @server.tool()
    def taste_digest(days: int = 7) -> str:
        """Markdown summary: what was added, kept, liked and removed, top outlets, learned weights, dead feeds."""
        return r.digest(days)

    return server


def main() -> None:
    build_server().run("stdio")
