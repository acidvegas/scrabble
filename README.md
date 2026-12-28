<h1 align="center">
  <img src=".github/logo.png" alt="Scrabble" width="640">
</h1>

<p align="center"><b>Multiplayer Scrabble in the browser, built with Flask.</b></p>

<p align="center">
  <a href="https://scrabble.supernets.org"><img src="https://img.shields.io/badge/play-scrabble.supernets.org-4dd17a?style=for-the-badge" alt="Play now"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12+-3776ab?logo=python&logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/flask-3.1-000000?logo=flask&logoColor=white" alt="Flask 3.1">
  <img src="https://img.shields.io/badge/docker-ready-2496ed?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/words-NWL2023-f6dc98" alt="NWL2023">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-ISC-a98bff" alt="ISC License"></a>
</p>

<p align="center">
  <img src=".github/screenshots/classic.png" alt="A classic game between two players" width="860">
</p>

Players create a room and share its 4-character code. Words are checked against the NWL2023 word list, and each play shows the definitions of the words it formed.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src=".github/screenshots/random.png" alt="Random mode board"></td>
    <td width="50%"><img src=".github/screenshots/lobby.png" alt="Room setup"></td>
  </tr>
  <tr>
    <td align="center"><i>Random mode, with shuffled bonus squares and blocked cells</i></td>
    <td align="center"><i>Room setup</i></td>
  </tr>
</table>

<p align="center">
  <img src=".github/screenshots/mobile.png" alt="Playing on a phone" width="300"><br>
  <i>Playing on a phone</i>
</p>

## Features

- 2 to 4 players per room, plus spectators *(open `/<room>?watch=true`)*
- **Classic** mode uses the standard board. **Random** mode shuffles the bonus squares, blocks some cells, and can add extra star squares or zero-value letter squares.
- Three board sizes. Records and the tile styles for a single game need the normal board, since the others score differently:

| Board  | Squares | Tiles |
|--------|---------|-------|
| Quick  | 11x11   | 53    |
| Normal | 15x15   | 100   |
| Large  | 21x21   | 200   |

- Optional room rules:

| Rule        | What it does                                                                                           |
|-------------|--------------------------------------------------------------------------------------------------------|
| Speed       | 30, 60, 90 or 120 seconds per turn and 5, 10 or 20 turns each. 3 missed turns in a row forfeits        |
| Challenge   | Any word can be played. The next player can challenge, and invalid plays are taken back                |
| 2v2         | Two teams of 2 take turns, share a score, and can chat with just their partner. Not against the AI     |
| Transparent | Other players can see the tiles you are placing before you submit                                      |
| AI          | Play against the computer at difficulty 1-100, or as "Stacker", which goes for the most words per play |

- **Daily puzzle**: one play on the same board and rack as everyone else, scored as a percentage of the best play possible, which is shown afterward. Needs an account, and keeps a streak and a leaderboard. A new one starts at midnight UTC.
- **Score attack**: play a whole bag alone for the highest score, with weekly and all-time leaderboards
- Optional accounts *(username, password and a captcha)* track wins, streaks, best plays and most-played words
- Account names are reserved, so guests can't pose as a registered player
- Failed logins are limited per account and per IP, and the captcha is drawn as paths so its answer is not in the markup
- Signed-in players earn a hint token for every 5 wins, up to 5 tokens
- Signed-in players level up by finishing games and unlock 113 tile styles, each with its own challenge *(difficulty, streaks, modes, big plays, comebacks and more)*
- 13 board themes unlocked by level, 20 titles shown in games, and 24 badges, up to 3 of them on a public profile
- Games between people count for the first 3 a day against the same person, when both made at least 4 valid plays and are not on the same IP address
- Change the password or delete the account from the profile. Deleting removes its stats, unlocks and leaderboard records *(backups keep them for up to 7 days)*
- Per-room chat, move history with definitions for every word played, an unseen-tile tracker and rematches
- Drag tiles, or play from the keyboard: click a square and type, the arrows change direction, Backspace takes a tile back, Enter plays and Esc recalls
- Works on desktop and on phones held either way, and wide screens show scores, history, unseen tiles and chat next to the board
- Settings for sound, turn notifications, reduced effects and a colorblind board
- Global leaderboard for classic and random games
- Live updates over Server-Sent Events, with polling only when the connection drops

## Requirements

- Python 3.12+
- [Flask](https://pypi.org/project/Flask/)
- [gunicorn](https://pypi.org/project/gunicorn/) with the [gevent](https://pypi.org/project/gevent/) worker

## Running locally

```bash
pip install -r requirements.txt
cd scrabble
gunicorn --worker-class gevent --workers 1 --bind 0.0.0.0:1337 app:app
```

Game state lives in memory, so always run a single worker. Word searches *(computer turns, hints and the check for possible plays)* run in 3 processes the app starts itself, so a long search never holds up other players. `python3 app.py` also works for development, using Flask's built-in server.

The server listens on port `1337`. If `scrabble/words/nwl2023.txt` is missing, it is downloaded from the [scrabblewords](https://github.com/scrabblewords/scrabblewords) repository on startup.

## Running with Docker

```bash
./setup.sh
```

This builds the `scrabble` image and starts a container named `scrabble`, bound to `127.0.0.1:1337` with the `scrabble_data` volume mounted at `/data`. Put a reverse proxy in front of it to serve it publicly.

Behind a reverse proxy, set `SCRABBLE_TRUST_PROXY=1` when running `setup.sh` so the per-IP limits and the same-IP check on XP use each player's own address, and have the proxy set the `X-Forwarded-For` header *(nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`)*. Without it every player shares the proxy's address and its limits, and games between people earn no XP. Leave it off if players can reach the game directly, since they could then fake their address. It is always on with acid-arcade-db.

If the game is reachable on more than one domain, set `SCRABBLE_PUBLIC_URL` *(e.g. `https://scrabble.acid.vegas`)* to the main one. The canonical link, share cards, robots.txt and sitemap then point there instead of at whichever host the request used. `setup.sh` passes it to the container when it is set.

## Code layout

Everything the server runs lives in `scrabble/`:

| Path          | Contents                                                                    |
|---------------|-----------------------------------------------------------------------------|
| `app.py`      | Flask app, room state, live updates and all routes                          |
| `game.py`     | Game rules: new games, placement checks, turns, speed timer, computer turns |
| `search.py`   | Runs word searches in their own processes                                   |
| `move_gen.py` | Move finder, scoring and word extraction                                    |
| `boards.py`   | Classic boards, tile sets and the random board generator                    |
| `progress.py` | XP, levels, tile styles, board themes, titles and badges                    |
| `solo.py`     | Daily puzzle, score attack and their leaderboards                           |
| `storage.py`  | SQLite storage for rooms and stats, daily backups                           |
| `auth.py`     | Accounts, sessions and captcha                                              |
| `arcade.py`   | Client for the optional acid-arcade-db accounts                             |
| `words.py`    | Word list loading and definitions                                           |
| `static/`     | `script.js`, `style.css`, `tiles.css`, `themes.css` and the icons           |
| `templates/`  | `index.html`                                                                |
| `words/`      | The NWL2023 word list                                                       |

## Data

All data is written to the directory in `SCRABBLE_DATA_DIR`. It defaults to `data/` at the repo root, and the Docker image sets it to `/data`.

| File           | Contents                                              |
|----------------|-------------------------------------------------------|
| `metrics.db`   | Accounts, sessions, player stats and leaderboard data |
| `rooms.sqlite` | Active rooms, so games survive a restart              |
| `backups/`     | Daily copies of both databases, kept for 7 days       |

Rooms with no activity for 24 hours are removed, and finished solo games after an hour. The server holds at most 1000 rooms at a time. One IP address can have at most 5 unfinished rooms and 20 open event streams at once.

## acid-arcade-db

Scrabble can optionally use [acid-arcade-db](https://github.com/acidvegas/acid-arcade-db) for accounts, so one username and password works on every acid-arcade game. Without `ARCADE_URL` it keeps its own accounts and needs nothing else.

| Variable            | Purpose                                                                                                                                                                                                                                    |
|---------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `ARCADE_URL`        | Internal acid-arcade-db API *(e.g. `http://acid-arcade-db:20021`)*. Turns the mode on                                                                                                                                                      |
| `ARCADE_PUBLIC_URL` | Public acid-arcade-db site, used for profile pictures and the account settings link. `{domain}` is replaced with the player's parent domain *(default `https://arcade.{domain}`, so scrabble.supernets.org links to arcade.supernets.org)* |
| `ARCADE_GAME`       | This game's slug in acid-arcade-db, `scrabble`                                                                                                                                                                                             |
| `ARCADE_KEY`        | This game's key, needed when acid-arcade-db has `ARCADE_GAME_KEYS` set                                                                                                                                                                     |

In this mode login, signup and sessions go through acid-arcade-db, and the local `users` table only mirrors those accounts. Renames and account deletions are picked up every 60 seconds, and each player's wins and stats are sent to their arcade profile when a game ends. If acid-arcade-db is down, account requests answer `503`. Running `ARCADE_URL=http://acid-arcade-db:20021 ./setup.sh` joins the container to the `arcade` Docker network and passes these variables.

A finished game between one signed in player and the computer *(2-seat rooms only)* is reported to acid-arcade-db as an `ai_game` *(result, difficulty, style, the player's turns and both scores)*, which pays casino chips for wins. Rooms with more seats are never reported, so other seats can't feed the player. Games abandoned for a day are not reported, a forfeit only ever reports the player's own loss, and challenge mode *(the only undo)* is off against the computer.

## Tests

```bash
python3 -m unittest discover -s tests
```

Run it from the repo root. The tests use a throwaway data directory that is removed when they finish.

---

###### Mirrors: [SuperNETs](https://git.supernets.org/acidvegas/) • [GitHub](https://github.com/acidvegas/) • [GitLab](https://gitlab.com/acidvegas/) • [Codeberg](https://codeberg.org/acidvegas/)
