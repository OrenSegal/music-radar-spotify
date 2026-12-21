# Notice

Music Radar started from `nimrodgold/music-radar-spotify`, written by nimrodgold. That repository isn't public now, and its code came without a license.

So this repository holds two kinds of code:

- **The original code**, by nimrodgold. It has no license and stays under its author's copyright. The MIT license here does not cover it.
- **The changes made since**, by Oren Segal. These are under the MIT license in [LICENSE](LICENSE).

GitHub labels the whole repository MIT because it finds that file. The label is right for the changes only. Permission to reuse the original code can only come from its author, and that also goes for copies made with "Use this template".

## Where the original code is

These files still contain original code, most of them mixed with changes:

- `.env.example`, `.gitignore`, `README.md`, `requirements.txt`, `requirements-dev.txt`
- `.github/workflows/radar.yml`
- `config/feeds.json`, `config/filters.json`
- `src/music_radar/`: `__init__.py`, `cli.py`, `config.py`, `fetcher.py`, `filters.py`, `models.py`, `musicbrainz.py`, `parser.py`, `pipeline.py`, `scorer.py`, `spotify.py`, `storage.py`
- `tests/`: `test_anticipated.py`, `test_filters.py`, `test_musicbrainz.py`, `test_parser.py`, `test_scorer.py`

Some newer files also hold a few lines that moved out of these. In a clone of this repository, `git blame -C -C -C <file>` shows which lines are nimrodgold's.
