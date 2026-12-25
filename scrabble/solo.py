# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# solo.py

# One-player modes: the daily puzzle (same board and rack for everyone, one play) and score attack (a whole bag alone).

import datetime
import json
import random
import threading
import time

import move_gen
from boards import TILE_DISTRIBUTION, make_bonus_board
from storage import DB_LOCK, db_connect
from words import DICTIONARY, WORD_TRIE


KINDS       = ('daily', 'attack')
PUZZLE_LOCK = threading.Lock()
RNG         = random.SystemRandom() # nobody can work out tomorrow's puzzle


def best_score(user_id: int) -> int:
	'''A player's highest score attack score.'''

	with db_connect() as c:
		return c.execute('SELECT MAX(score) FROM attack_scores WHERE user_id=?', (user_id,)).fetchone()[0] or 0


def daily_game(day: str) -> dict:
	'''The game fields that turn a new one-player game into a day's puzzle.'''

	p = puzzle(day)
	return {'day': day, 'board': p['board'], 'racks': [p['rack']], 'bag': [], 'first_move': False}


def info(kind: str, user_id: int) -> dict:
	'''Boards for a mode, plus the player's own results when signed in.'''

	day = today()
	with db_connect() as c:
		if kind == 'attack':
			top = 'SELECT s.user_id, u.username AS player, MAX(s.score) AS score FROM attack_scores s JOIN users u ON u.id=s.user_id WHERE s.week >= ? GROUP BY s.user_id ORDER BY score DESC, MIN(s.at) LIMIT 10'
			return {'week': [dict(r) for r in c.execute(top, (week(),))], 'all': [dict(r) for r in c.execute(top, ('',))], 'best': best_score(user_id) if user_id else 0}
		top    = [dict(r) for r in c.execute('SELECT s.user_id, u.username AS player, s.percent FROM daily_scores s JOIN users u ON u.id=s.user_id WHERE s.day=? ORDER BY s.score DESC, s.at LIMIT 10', (day,))]
		count  = c.execute('SELECT COUNT(*) FROM daily_scores WHERE day=?', (day,)).fetchone()[0]
		played = c.execute('SELECT score, percent FROM daily_scores WHERE day=? AND user_id=?', (day, user_id)).fetchone()
	out = {'top': top, 'count': count, 'next_in': 86400 - int(time.time()) % 86400, 'streak': streak(user_id)}
	if played:
		out['played'] = {**dict(played), 'best': puzzle(day)['best']}
	return out


def init_db():
	'''Create the solo tables.'''

	with db_connect() as c:
		c.execute('CREATE TABLE IF NOT EXISTS daily_puzzles (day TEXT PRIMARY KEY, data TEXT NOT NULL)')
		c.execute('CREATE TABLE IF NOT EXISTS daily_scores (day TEXT NOT NULL, user_id INTEGER NOT NULL, score INTEGER NOT NULL, percent INTEGER NOT NULL, at INTEGER NOT NULL, PRIMARY KEY (day, user_id))')
		c.execute('CREATE TABLE IF NOT EXISTS attack_scores (user_id INTEGER NOT NULL, week TEXT NOT NULL, score INTEGER NOT NULL, at INTEGER NOT NULL, PRIMARY KEY (user_id, week))')
		c.commit()


def make_puzzle() -> dict:
	'''Let the computer play a few turns against itself, then deal the rack with the highest play out of five. No blanks, so the search for the best play stays short.'''

	bonus  = make_bonus_board('classic')
	board  = [['' for _ in range(15)] for _ in range(15)]
	blanks = [[False for _ in range(15)] for _ in range(15)]
	bag    = [letter for letter, count in TILE_DISTRIBUTION.items() if letter != '_' for _ in range(count)]
	RNG.shuffle(bag)
	rack   = [bag.pop() for _ in range(7)]
	first  = True
	for _ in range(RNG.randint(6, 10)):
		moves = move_gen.generate_moves(board, rack, bonus, blanks, WORD_TRIE, DICTIONARY, first_move=first)
		move  = move_gen.pick_move_by_difficulty(moves, 60, RNG)
		for p in move['placements'] if move else []:
			board[p['row']][p['col']] = p['letter']
			rack.remove(p['letter'])
			first = False
		if not move:
			bag, rack = rack + bag, []
		rack += [bag.pop() for _ in range(7 - len(rack))]
		time.sleep(0) # let other requests run between searches
	deals = []
	for i in range(5):
		rack  = bag[i * 7:i * 7 + 7]
		moves = move_gen.generate_moves(board, rack, bonus, blanks, WORD_TRIE, DICTIONARY, first_move=first, seconds=60)
		if moves:
			best = max(moves, key=lambda m: m['score'])
			deals.append((best['score'], i, {'board': board, 'rack': rack, 'best': {'words': best['words'], 'score': best['score'], 'placements': best['placements']}}))
		time.sleep(0)
	return max(deals)[2] if deals and not first else make_puzzle()


def played_daily(user_id: int, day: str) -> bool:
	'''Whether a player already used their one play on a day's puzzle.'''

	with db_connect() as c:
		return c.execute('SELECT 1 FROM daily_scores WHERE day=? AND user_id=?', (day, user_id)).fetchone() is not None


def puzzle(day: str) -> dict:
	'''A day's puzzle, made the first time someone asks for it.'''

	with PUZZLE_LOCK:
		with db_connect() as c:
			row = c.execute('SELECT data FROM daily_puzzles WHERE day=?', (day,)).fetchone()
		if row:
			return json.loads(row['data'])
		data = make_puzzle()
		with DB_LOCK:
			with db_connect() as c:
				c.execute('INSERT INTO daily_puzzles(day, data) VALUES(?, ?)', (day, json.dumps(data)))
				c.commit()
	return data


def record(room: dict) -> dict:
	'''Save the score of a finished solo game for a signed in player. Returns what its game over screen shows.'''

	game  = room['game']
	uid   = (room.get('user_ids') or [None])[0] or (room.get('quit_user_ids') or {}).get('0')
	score = game['scores'][0]
	now   = int(time.time())
	if game['solo'] == 'attack':
		before = best_score(uid) if uid else 0
		if uid and score:
			with DB_LOCK:
				with db_connect() as c:
					c.execute('INSERT INTO attack_scores(user_id, week, score, at) VALUES(?, ?, ?, ?) ON CONFLICT(user_id, week) DO UPDATE SET score=excluded.score, at=excluded.at WHERE excluded.score > score', (uid, week(), score, now))
					c.commit()
		return {'best': max(before, score) if uid else None, 'new_best': bool(uid) and score > before}
	if not game['moves'][0]:
		return {} # never played
	best    = puzzle(game['day'])['best']
	percent = 100 * score // best['score']
	if uid:
		with DB_LOCK:
			with db_connect() as c:
				c.execute('INSERT OR IGNORE INTO daily_scores(day, user_id, score, percent, at) VALUES(?, ?, ?, ?, ?)', (game['day'], uid, score, percent, now))
				c.commit()
	return {'percent': percent, 'best': best, 'streak': streak(uid)}


def streak(user_id: int) -> int:
	'''Days in a row a player did the daily puzzle, up to today or yesterday.'''

	with db_connect() as c:
		days = {r['day'] for r in c.execute('SELECT day FROM daily_scores WHERE user_id=?', (user_id,))}
	day = datetime.date.fromisoformat(today())
	if str(day) not in days:
		day -= datetime.timedelta(days=1)
	count = 0
	while str(day) in days:
		count += 1
		day -= datetime.timedelta(days=1)
	return count


def today() -> str:
	'''The current puzzle day. Days change at midnight UTC.'''

	return time.strftime('%Y-%m-%d', time.gmtime())


def week() -> str:
	'''The Monday the current week started on.'''

	day = datetime.date.fromisoformat(today())
	return str(day - datetime.timedelta(days=day.weekday()))
