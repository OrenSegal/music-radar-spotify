"""Static public site: one page per published radar, RSS feeds and share cards.

Only radars with "publish": true are included. Everything from feeds or Spotify is HTML-escaped.
Spotify's Developer Policy asks for attribution and a link back for every track shown; both are built in.
"""

from __future__ import annotations

import html
import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Optional

from .profile import radar_settings
from .storage import StateStore

logger = logging.getLogger(__name__)
e = html.escape

CSS = """
:root{color-scheme:light dark;--bg:#fafaf7;--fg:#1b1b1b;--muted:#666;--card:#fff;--accent:#1db954;--line:#e5e5e0}
@media (prefers-color-scheme:dark){:root{--bg:#111;--fg:#eee;--muted:#9a9a9a;--card:#1a1a1a;--line:#2a2a2a}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:860px;margin:0 auto;padding:32px 20px 64px}h1{font-size:2rem;margin:0 0 4px}h2{margin:40px 0 8px}
a{color:inherit}a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}.muted{color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px;margin:20px 0}
.btn{display:inline-block;padding:8px 14px;border-radius:999px;background:var(--accent);color:#000;text-decoration:none;font-weight:600;margin-right:8px}
.btn.alt{background:transparent;border:1px solid var(--line);color:var(--fg)}button.btn{font:inherit;cursor:pointer}
ol{padding-left:1.4em}li{margin:8px 0}.why{display:block;font-size:.9rem;color:var(--muted)}
iframe{border:0;border-radius:12px;width:100%;height:352px;margin:12px 0}footer{margin-top:48px;font-size:.85rem}
"""


def _page(title: str, body: str, site: dict, og: dict) -> str:
    base = site.get("url", "").rstrip("/")
    meta = "".join(
        f'<meta property="og:{k}" content="{e(v)}">' for k, v in og.items() if v
    )
    tw = '<meta name="twitter:card" content="summary_large_image">' if og.get("image") else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>
<meta name="description" content="{e(og.get('description', ''))}">{meta}{tw}
<link rel="alternate" type="application/rss+xml" href="{e(base)}/feed.xml"><style>{CSS}</style></head>
<body><main>{body}
<footer class="muted">Track data, artwork links and playback from <a href="https://www.spotify.com">Spotify</a>. Picks are chosen from coverage by independent music outlets, credited on each track.
{f'<br><a href="{e(site["template_url"])}">Make your own radar</a>' if site.get("template_url") else ""}</footer>
</main></body></html>"""


def _track_li(r: dict) -> str:
    url = f"https://open.spotify.com/track/{e(r['track_id'])}"
    label = f"{e(r['artist'] or 'Unknown')} - {e(r['track_name'] or 'Untitled')}"
    why = f'<span class="why">{e(r["why"])}</span>' if r.get("why") else ""
    return f'<li><a href="{url}">{label}</a>{why}</li>'


def _drops(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["added_at"][:10]].append(r)
    return sorted(by_day.items(), reverse=True)


def _rss(radar_name: str, link: str, rows: list[dict]) -> str:
    items = []
    for r in rows[:100]:
        when = datetime.fromisoformat(r["added_at"])
        url = f"https://open.spotify.com/track/{r['track_id']}"
        items.append(
            f"<item><title>{e(r['artist'])} - {e(r['track_name'])}</title><link>{e(url)}</link>"
            f"<guid isPermaLink=\"false\">{e(r['radar'])}:{e(r['track_id'])}:{e(r['added_at'])}</guid>"
            f"<pubDate>{format_datetime(when)}</pubDate><description>{e(r['why'] or '')}</description></item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>{e(radar_name)}</title><link>{e(link)}</link><description>{e(radar_name)} picks</description>"
        + "".join(items) + "</channel></rss>"
    )


def share_card(path: Path, title: str, subtitle: str, lines: list[str]) -> bool:
    """1200x630 PNG for link previews. Needs Pillow; returns False without it."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.info("Pillow not installed; skipping share card")
        return False

    def font(size: int):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:  # Pillow < 10.1
            return ImageFont.load_default()

    img = Image.new("RGB", (1200, 630), (17, 17, 17))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 18, 630], fill=(29, 185, 84))
    d.text((64, 54), title[:40], font=font(64), fill=(255, 255, 255))
    d.text((64, 134), subtitle[:70], font=font(30), fill=(160, 160, 160))
    y = 210
    for i, line in enumerate(lines[:6], 1):
        d.text((64, y), f"{i}. {line}"[:58], font=font(36), fill=(235, 235, 235))
        y += 62
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return True


def cover_jpeg(title: str, subtitle: str, art: list[bytes] | None = None) -> bytes | None:
    """640x640 playlist cover (Spotify caps uploads at 256 KB): a 2x2 mosaic of the picks' album art under a dark
    fade, the radar's name in large type and a colour band of its own. Plain gradient when no art. None without Pillow."""
    try:
        import hashlib
        from io import BytesIO

        from PIL import Image, ImageDraw, ImageFilter, ImageFont
    except ImportError:
        return None

    def font(size: int):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()

    S = 640
    h = int(hashlib.sha1(title.encode()).hexdigest()[:6], 16)  # stable accent colour per radar name
    accent = tuple(60 + (h >> s & 0xFF) * 195 // 255 for s in (16, 8, 0))
    tiles = []
    for raw in (art or [])[:4]:
        try:
            tiles.append(Image.open(BytesIO(raw)).convert("RGB").resize((S // 2, S // 2)))
        except Exception:  # a broken image just drops out of the mosaic
            continue
    if len(tiles) >= 4:
        img = Image.new("RGB", (S, S))
        for i, t in enumerate(tiles[:4]):
            img.paste(t, ((i % 2) * S // 2, (i // 2) * S // 2))
    elif tiles:
        img = tiles[0].resize((S, S))
    else:
        img = Image.new("RGB", (S, S), (16, 16, 16))
        from PIL import ImageOps

        glow = ImageOps.invert(Image.radial_gradient("L").resize((2 * S, 2 * S)).crop((0, S, S, 2 * S)))  # top-right glow
        img = Image.composite(Image.new("RGB", (S, S), accent), img, glow.point(lambda v: int(v * 0.75)))
    if tiles:
        img = img.filter(ImageFilter.GaussianBlur(1.2))
    # Dark fade over the lower part keeps the title readable on any artwork.
    fade = Image.linear_gradient("L").resize((S, S)).point(lambda v: min(235, max(0, (v - 40) * 255 // 150)))
    img = Image.composite(Image.new("RGB", (S, S), (8, 8, 8)), img, fade)
    d = ImageDraw.Draw(img)
    words = title.replace("Music Radar:", "").strip() or title
    lines, cur = [], ""
    for w in words.split():  # wrap into at most three lines
        if len(cur) + len(w) + 1 > 13 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    lines = lines[:3]
    size = 96 if max(len(x) for x in lines) <= 9 else 76
    y = S - 70 - size * len(lines)
    d.rectangle([40, y - 34, 112, y - 24], fill=accent)
    d.text((40, y - 74), "MUSIC RADAR", font=font(30), fill=(235, 235, 235))
    for line in lines:
        d.text((40, y), line, font=font(size), fill=(255, 255, 255))
        y += size
    d.text((40, S - 52), subtitle[:40], font=font(24), fill=(190, 190, 190))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=86)
    if buf.tell() > 250_000:
        buf = BytesIO()
        img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def album_art(tracks: list[dict], session=None, limit: int = 4) -> list[bytes]:
    """Distinct album images (about 300 px) for the first tracks; failed downloads are skipped."""
    import requests

    session = session or requests.Session()
    seen, out = set(), []
    for t in tracks:
        imgs = sorted((t.get("album") or {}).get("images") or [], key=lambda i: abs((i.get("width") or 300) - 300))
        url = imgs[0]["url"] if imgs else ""
        if not url.startswith("https://") or url in seen:
            continue
        seen.add(url)
        try:
            r = session.get(url, timeout=10)
            if r.ok:
                out.append(r.content)
        except requests.RequestException:
            continue
        if len(out) >= limit:
            break
    return out


GALLERY_JS = """<script>
(async () => {
  const box = document.getElementById("gallery"), topic = box.dataset.topic, me = location.origin + location.pathname;
  try {
    const r = await fetch("https://api.github.com/search/repositories?q=topic:" + encodeURIComponent(topic) + "+fork:true&sort=updated&per_page=30");
    const items = ((await r.json()).items || []).filter(x => /^https:\\/\\//.test(x.homepage || "") && !me.startsWith(x.homepage.replace(/\\/$/, "")));
    if (!items.length) { box.textContent = "No other public radars yet. Make one and it shows up here."; return; }
    const ul = document.createElement("ul");
    for (const x of items) { const li = document.createElement("li"), a = document.createElement("a");
      a.href = x.homepage; a.textContent = x.description || x.full_name; a.rel = "noopener"; li.append(a); ul.append(li); }
    box.replaceChildren(ul);
  } catch { box.textContent = "Couldn't load the list right now."; }
})();
function shareRadar(btn) {
  const data = {title: document.title, url: location.href};
  if (navigator.share) navigator.share(data).catch(() => {});
  else navigator.clipboard.writeText(location.href).then(() => { btn.textContent = "Link copied"; });
}
</script>"""


def _share_bits(site: dict) -> str:
    """Share button, make-your-own button and the gallery of other people's public radars (GitHub topic search)."""
    make = (f'<a class="btn" href="{e(site["template_url"].rstrip("/"))}/generate">Make your own radar, free</a>'
            if site.get("template_url") else "")
    return (f'<p><button class="btn alt" onclick="shareRadar(this)">Share</button>{make}</p>'
            f'<h2>Other people\'s radars</h2><div id="gallery" class="muted" data-topic="{e(site.get("topic", "music-radar-spotify"))}">'
            f'Loading...</div>{GALLERY_JS}')


def build_site(store: StateStore, profile: dict, out: Path, playlist_ids: dict[str, str]) -> list[str]:
    """Write the site to `out`. Returns the published radar names."""
    import os

    site = dict(profile.get("site", {}))
    site["url"] = site.get("url") or os.getenv("SITE_URL", "")  # the Pages workflow passes its URL
    base = site.get("url", "").rstrip("/")
    published = [n for n in profile["radars"] if radar_settings(profile, n).get("publish")]
    out.mkdir(parents=True, exist_ok=True)
    (out / ".nojekyll").write_text("")
    cards, all_rows = [], []
    for name in published:
        r = radar_settings(profile, name)
        rows = [x for x in store.export_rows(name) if x["why"] != "adopted from existing playlist"]
        all_rows += rows
        current = [x for x in rows if not x["removed_at"]]
        pid = playlist_ids.get(name, "")
        follow = f'<a class="btn" href="https://open.spotify.com/playlist/{e(pid)}">Follow on Spotify</a>' if pid else ""
        embed = f'<iframe title="{e(r["name"])} on Spotify" loading="lazy" src="https://open.spotify.com/embed/playlist/{e(pid)}"></iframe>' if pid else ""
        rdir = out / name
        has_card = share_card(rdir / "card.png", r["name"], site.get("title", "Music Radar"),
                              [f"{x['artist']} - {x['track_name']}" for x in current])
        og = {"title": r["name"], "description": r.get("description") or f"{r['name']}: new music picked from what outlets are covering.",
              "url": f"{base}/{name}/", "image": f"{base}/{name}/card.png" if has_card and base else "", "type": "music.playlist"}
        archive = "".join(
            f"<details><summary>{e(day)} ({len(items)} tracks)</summary><ol>{''.join(_track_li(x) for x in items)}</ol></details>"
            for day, items in _drops(rows)[:12]
        )
        body = (
            f'<p><a href="../">{e(site.get("title", "Music Radar"))}</a></p><h1>{e(r["name"])}</h1>'
            f'<p class="muted">{e(og["description"])}</p>{follow}'
            f'<a class="btn alt" href="feed.xml">RSS</a>{embed}'
            f"<h2>On the playlist now</h2><ol>{''.join(_track_li(x) for x in current[:50])}</ol>"
            f"<h2>Past drops</h2>{archive or '<p class=muted>None yet.</p>'}"
            + _share_bits(site)
        )
        (rdir / "index.html").write_text(_page(r["name"], body, site, og), encoding="utf-8")
        (rdir / "feed.xml").write_text(_rss(r["name"], f"{base}/{name}/", rows), encoding="utf-8")
        cards.append(
            f'<section class="card"><h2 style="margin-top:0"><a href="{e(name)}/">{e(r["name"])}</a></h2>'
            f'<p class="muted">{e(og["description"])}</p>{follow}<a class="btn alt" href="{e(name)}/">See picks</a>'
            f"<ol>{''.join(_track_li(x) for x in current[:5])}</ol></section>"
        )
    intro = e(site.get("description", "Playlists built from what independent music outlets are covering, every week."))
    index = f"<h1>{e(site.get('title', 'Music Radar'))}</h1><p class=muted>{intro}</p>{''.join(cards) or '<p>No published radars yet.</p>'}{_share_bits(site)}"
    (out / "index.html").write_text(_page(site.get("title", "Music Radar"), index, site, {"title": site.get("title", "Music Radar"), "description": intro, "url": base or None}), encoding="utf-8")
    all_rows.sort(key=lambda x: x["added_at"], reverse=True)
    (out / "feed.xml").write_text(_rss(site.get("title", "Music Radar"), base or "/", all_rows), encoding="utf-8")
    # Other radars' "radar of radars" read this: current tracks per published radar (ids, artist, title only).
    (out / "radars.json").write_text(json.dumps({
        n: {"name": radar_settings(profile, n)["name"], "playlist": playlist_ids.get(n, ""),
            "tracks": [{"id": x["track_id"], "artist": x["artist"], "title": x["track_name"]}
                       for x in store.export_rows(n) if not x["removed_at"] and x["why"] != "adopted from existing playlist"][:100]}
        for n in published}, indent=2))
    return published
