"""Guided setup: Spotify login with a local callback (no copy-pasting codes), .env, GitHub secrets."""

from __future__ import annotations

import http.server
import re
import shutil
import subprocess
import threading
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Optional

from .spotify import build_auth_url, exchange_code_for_tokens


def update_env_file(path: Path, values: dict[str, str]) -> None:
    """Set keys in a .env file, keeping every other line (and comments) as they were."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen: set[str] = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    path.chmod(0o600)


def code_from_callback(path: str) -> tuple[Optional[str], Optional[str]]:
    """(code, error) from a redirect path like /callback?code=...&state=..."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    return (q.get("code") or [None])[0], (q.get("error") or [None])[0]


def wait_for_code(redirect_uri: str, timeout: int = 300) -> Optional[str]:
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return None  # can't listen there; caller falls back to pasting
    box: dict[str, Optional[str]] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            code, err = code_from_callback(self.path)
            box["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Spotify connected. You can close this tab." if code else f"Login failed: {err}").encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer((parsed.hostname, parsed.port or 80), Handler)
    server.timeout = timeout
    t = threading.Thread(target=server.handle_request, daemon=True)
    t.start()
    t.join(timeout)
    server.server_close()
    return box.get("code")


def origin_repo() -> str:
    """owner/name of the origin remote. gh's own default can point at an upstream (even a deleted one)."""
    url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def set_github_secrets(values: dict[str, str]) -> list[str]:
    """Set repo secrets with gh, passing values on stdin so they never appear in argv. Returns names set."""
    repo = origin_repo()
    if not shutil.which("gh") or not repo:
        return []
    done = []
    for name, value in values.items():
        res = subprocess.run(["gh", "secret", "set", name, "-R", repo], input=value, text=True, capture_output=True)
        if value and res.returncode == 0:
            done.append(name)
        elif value:
            print(f"Couldn't set {name} on {repo}: {res.stderr.strip()}")
    return done


def share_repo(topic: str) -> list[str]:
    """Turn on Pages (built by the workflow), tag the repo so other radars' galleries list it, set PUBLISH_SITE.

    Only for the user's own repo, only when they pass --share. Returns what was done.
    """
    if not shutil.which("gh"):
        return []

    def gh(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["gh", *args], capture_output=True, text=True)

    repo = origin_repo()
    if not repo:
        return []
    done = []
    gh("api", "-X", "POST", f"repos/{repo}/pages", "-f", "build_type=workflow")  # fails harmlessly if already on
    url = gh("api", f"repos/{repo}/pages", "-q", ".html_url").stdout.strip()
    if url:
        done.append(f"Pages at {url}")
    if gh("repo", "edit", repo, "--add-topic", topic, *(["--homepage", url] if url else [])).returncode == 0:
        done.append(f"topic {topic}")
    if gh("variable", "set", "PUBLISH_SITE", "--body", "true", "-R", repo).returncode == 0:
        done.append("PUBLISH_SITE=true")
    return done


def push_secrets(settings) -> int:
    """Upload credentials already saved locally (no new Spotify login)."""
    values = {"SPOTIFY_CLIENT_ID": settings.spotify_client_id, "SPOTIFY_CLIENT_SECRET": settings.spotify_client_secret,
              "SPOTIFY_REFRESH_TOKEN": settings.spotify_refresh_token}
    if not all(values.values()):
        print("No saved credentials; run music-radar setup first.")
        return 1
    names = set_github_secrets(values)
    print(f"GitHub secrets set on {origin_repo()}:", ", ".join(names) if names else "none")
    return 0 if len(names) == 3 else 1


def run_setup(env_path: Path, client_id: str, client_secret: str, redirect_uri: str, github: bool,
              share: bool = False, topic: str = "music-radar-spotify") -> int:
    client_id = client_id or input("Spotify Client ID: ").strip()
    client_secret = client_secret or input("Spotify Client Secret: ").strip()
    if not client_id or not client_secret:
        print("Create an app at https://developer.spotify.com/dashboard with redirect URI", redirect_uri)
        return 1
    url = build_auth_url(client_id, redirect_uri)
    print("Opening Spotify to approve access. If no browser opens, visit:\n", url)
    webbrowser.open(url)
    code = wait_for_code(redirect_uri) or input("Paste the ?code= value from the redirect URL: ").strip()
    tokens = exchange_code_for_tokens(client_id, client_secret, code, redirect_uri)
    values = {
        "SPOTIFY_CLIENT_ID": client_id,
        "SPOTIFY_CLIENT_SECRET": client_secret,
        "SPOTIFY_REFRESH_TOKEN": tokens["refresh_token"],
        "SPOTIFY_REDIRECT_URI": redirect_uri,
    }
    update_env_file(env_path, values)
    print(f"Saved credentials to {env_path} (mode 600). Granted scopes: {tokens.get('scope', '')}")
    if github:
        names = set_github_secrets({k: v for k, v in values.items() if k != "SPOTIFY_REDIRECT_URI"})
        print("GitHub secrets set:", ", ".join(names) if names else "none (is gh installed and logged in?)")
    if share:
        done = share_repo(topic)
        print("Sharing:", "; ".join(done) if done else "skipped (is gh installed and logged in?)")
        print('Mark radars to show on the site with "publish": true in config/my-profile.json.')
    print("Next: music-radar doctor, then music-radar run daily --dry-run")
    return 0
