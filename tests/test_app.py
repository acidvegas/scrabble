#!/usr/bin/env python3
# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# tests/test_app.py

import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ['SCRABBLE_DATA_DIR'] = tempfile.mkdtemp(prefix='scrabble_test_')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scrabble'))

import app as server
import arcade
import auth
import boards
import game
import move_gen
import progress
import search
import solo
import storage
import words

TRIE = move_gen.build_trie(words.DICTIONARY)


def tearDownModule():
	'''Remove the throwaway data directory.'''

	server.rooms.clear() # nothing left for the exit hook to save into the removed directory
	shutil.rmtree(os.environ['SCRABBLE_DATA_DIR'], ignore_errors=True)


def wait_called(fn: mock.Mock, timeout: float = 5):
	'''Wait for a mock to be called from a background thread.'''

	end = time.time() + timeout
	while not fn.called and time.time() < end:
		time.sleep(0.02)


def wait_until(done, timeout: float = 20):
	'''Wait for something a background thread does.'''

	end = time.time() + timeout
	while not done() and time.time() < end:
		time.sleep(0.02)


class TestApp(unittest.TestCase):
	'''HTTP API tests against an in-process app with a throwaway database.'''

	def setUp(self):
		'''Create a test client.'''

		self.client = server.app.test_client()
		auth.ATTEMPTS.clear()


	def call(self, path: str, body: dict = None, auth_token: str = '', player_token: str = '') -> tuple:
		'''Make a GET or POST request and return (JSON reply, status).'''

		headers = {'X-Auth-Token': auth_token, 'X-Player-Token': player_token}
		resp    = self.client.get(path, headers=headers) if body is None else self.client.post(path, json=body, headers=headers)
		return resp.get_json(), resp.status_code


	def tearDown(self):
		'''Drop the rooms, so open ones don't count against the per IP limit in later tests.'''

		server.rooms.clear()


	def pair(self, max_players: int = 2, **options) -> tuple:
		'''Create a full room and return (room, one {room_id, player_token} per seat).'''

		server.rooms.clear()
		first, _ = self.call('/create_room', {'name': 'X', 'max_players': max_players, **options})
		seats    = [first] + [self.call('/join_room', {'room_id': first['room_id'], 'name': 'Y'})[0] for _ in range(max_players - 1)]
		return server.rooms[first['room_id']], *[{'room_id': s['room_id'], 'player_token': s['player_token']} for s in seats]


	def state(self, seat: dict) -> dict:
		'''Fetch /state for a seat.'''

		return self.client.get(f'/state?room_id={seat["room_id"]}', headers={'X-Player-Token': seat['player_token']}).get_json()


	def test_define(self):
		'''Only words played in the room can be looked up, and a challenge game holds definitions back until it ends.'''

		room, a, _b = self.pair()
		game.record_history(room, 0, 'play', words=['TIGER'], score=6)
		def look(word: str) -> tuple:
			return self.call(f'/define?room_id={a["room_id"]}&word={word}', player_token=a['player_token'])
		self.assertTrue(look('tiger')[0]['entry']['definition'])
		self.assertEqual(look('LION')[1], 404)
		room['game']['challenge_mode'] = True
		self.assertEqual(look('TIGER')[1], 403)
		room['game']['game_over'] = True
		self.assertEqual(look('TIGER')[1], 200)


	def test_move_search_budget(self):
		'''A full move search stops at SEARCH_SECONDS with the moves found so far, and the quick "any move?" check is not cut short.'''

		room = game.new_room()
		g    = room['game']
		for i, ch in enumerate('RETAINS'):
			g['board'][7][4 + i] = ch
		args = (g['board'], list('__ESRAT'), g['bonus_board'], g['blanks'], TRIE, words.DICTIONARY)
		with mock.patch.object(move_gen, 'SEARCH_SECONDS', 0.2):
			start = time.monotonic()
			moves = move_gen.generate_moves(*args)
			self.assertLess(time.monotonic() - start, 0.5)
			self.assertTrue(moves)
			self.assertTrue(move_gen.tiles_can_play(g['board'], list('__ESRAT'), g['bonus_board'], TRIE, words.DICTIONARY))


	def test_spectator_chat_and_pending_caps(self):
		'''Watchers per room and per IP are capped, chat is limited per IP across tokens, and pending tiles are capped at 7 squares.'''

		a, _ = self.call('/create_room', {'name': 'X', 'transparent_mode': True})
		rid  = a['room_id']
		self.call('/join_room', {'room_id': rid, 'name': 'Y'})
		flood = [self.client.post('/watch_room', json={'room_id': rid}, environ_base={'REMOTE_ADDR': '10.5.0.1'}).get_json()['player_token'] for _ in range(15)]
		for i in range(60):
			self.client.post('/watch_room', json={'room_id': rid}, environ_base={'REMOTE_ADDR': f'10.6.0.{i}'})
		room = server.rooms[rid]
		self.assertEqual(len(room['spectators']), server.MAX_SPECTATORS)
		self.assertNotIn(flood[0], room['spectators'])
		tokens = [self.client.post('/watch_room', json={'room_id': rid}, environ_base={'REMOTE_ADDR': '10.5.0.2'}).get_json()['player_token'] for _ in range(3)]
		codes  = [self.client.post('/chat', json={'room_id': rid, 'player_token': t, 'text': 'hi'}, environ_base={'REMOTE_ADDR': '10.5.0.2'}).status_code for t in tokens]
		self.assertEqual(codes, [200, 200, 429])
		self.assertEqual(self.call('/share_pending', {'room_id': rid, 'player_token': a['player_token'], 'placements': [{'row': 7, 'col': c % 15, 'letter': 'A'} for c in range(50)] + ['junk']})[1], 200)
		self.assertEqual(len(room['game']['pending_views']['0']), 7)
		self.assertEqual(self.client.post('/chat', data='x' * 70_000, content_type='application/json').status_code, 413)


	def test_bad_requests(self):
		'''Malformed bodies get a 400 instead of failing.'''

		room, a, _b = self.pair()
		for path, body in (('/join_room', [1]), ('/swap', [1]), ('/join_room', {'room_id': 5}), ('/chat', {**a, 'player_token': ['x']}), ('/chat', {**a, 'text': 5}), ('/auth/login', {'username': 5, 'password': 'x'}), ('/auth/login', {'username': '\ud800', 'password': 'x'}), ('/submit', {**a, 'placements': [{'row': float('inf'), 'col': 0, 'letter': 'A'}]})):
			self.assertEqual(self.call(path, body)[1], 400, (path, body))
		self.assertEqual(self.call('/create_room', {'name': 'X', 'max_players': float('inf')})[0]['max_players'], 2)


	def test_bluffs_skip_records(self):
		'''A challenge mode play with an invalid word scores in the game but is not sent to the records.'''

		for word, counted in (('ZQX', False), ('CAT', True)):
			room = game.new_room(challenge_mode=True)
			room['game']['racks'][0] = list(word) + ['E'] * (7 - len(word))
			with mock.patch.object(game, 'record_play_metrics') as metrics:
				score, _ = game.apply_play(room, 0, [{'row': 7, 'col': 6 + i, 'letter': ch} for i, ch in enumerate(word)])
				game.record_held_play(room['game'])
			self.assertGreater(score, 0)
			self.assertEqual(metrics.called, counted, word)


	def test_bluffs_stay_hidden(self):
		'''In challenge mode neither /state nor public stats show whether the last play was a bluff, and a valid play is recorded once the next player moves on.'''

		room, a, b = self.pair(challenge_mode=True)
		g = room['game']
		g['racks'][0] = list('CATQZXJ')
		with mock.patch.object(game, 'record_play_metrics') as record:
			self.assertEqual(self.call('/submit', {**a, 'placements': [{'row': 7, 'col': 7 + i, 'letter': l} for i, l in enumerate('CAT')]})[1], 200)
			self.assertFalse(record.called)
			self.assertNotIn('bluffs', self.state(b))
			self.assertEqual(self.call('/pass', b)[1], 200)
			self.assertEqual(record.call_args.kwargs['words'], ['CAT'])
			g['racks'][0] = list('QZXJVKW')
			self.assertEqual(self.call('/submit', {**a, 'placements': [{'row': 8, 'col': 7, 'letter': 'Q'}]})[1], 200)
			self.assertEqual(self.call('/challenge', b)[0]['result'], 'won')
			self.assertEqual(record.call_count, 1)


	def test_final_play_is_checked(self):
		'''A challenge mode play that would end the game (last tiles, or the last Speed turn) must use real words.'''

		bluff = {'placements': [{'row': 7, 'col': 7, 'letter': 'Q'}, {'row': 7, 'col': 8, 'letter': 'Z'}]}
		room, a, _b = self.pair(challenge_mode=True)
		room['game'].update({'bag': [], 'racks': [['Q', 'Z'], ['A']]})
		self.assertEqual(self.call('/validate', {**a, **bluff})[0]['status'], 'invalid')
		self.assertEqual(self.call('/submit', {**a, **bluff}), ({'error': '"QZ" is not a valid word'}, 400))
		self.assertFalse(room['game']['game_over'])
		room, a, _b = self.pair(challenge_mode=True, speed=True)
		room['game'].update({'moves': [4, 5]})
		room['game']['racks'][0] = list('QZAEIOU')
		self.assertEqual(self.call('/submit', {**a, **bluff})[1], 400)
		room['game']['moves'] = [3, 4]
		self.assertEqual(self.call('/submit', {**a, **bluff})[1], 200)


	def test_no_moves_needs_low_bag(self):
		'''Nobody having a play only ends the game once the bag is too low to swap.'''

		room, a, _b = self.pair()
		g = room['game']
		g.update({'first_move': False, 'racks': [['V'] * 7, ['C'] * 7], 'bonus_board': [[''] * 15 for _ in range(15)]})
		g['board'][0][0] = g['board'][0][1] = 'A'
		s = self.state(a)
		self.assertEqual((s['no_moves'], s['game_over']), (True, False))
		g['bag'] = g['bag'][:6]
		s = self.state(a)
		self.assertEqual((s['game_over'], s['final_summary']['reason']), (True, 'no_moves'))


	def test_passes_end_after_two_rounds(self):
		'''The game ends once every player still in it passes twice in a row.'''

		for n in (2, 4):
			room, *seats = self.pair(max_players=n)
			for i in range(2 * n):
				self.assertFalse(room['game']['game_over'], (n, i))
				self.assertEqual(self.call('/pass', seats[i % n])[1], 200)
			self.assertEqual(room['game']['final_summary']['reason'], 'passes')


	def test_dead_board_ends_with_tiles_in_bag(self):
		'''With enough tiles in the bag to swap, the game ends only when none of the tiles left could make a play.'''

		for bag, over in ((list('QQQQQQQQQQ'), True), (list('QQQQQQQQQS'), False)):
			room, a, _b = self.pair()
			g = room['game']
			for i, letter in enumerate('CAT'):
				g['board'][7][7 + i] = letter
			g.update({'first_move': False, 'current': 0, 'bag': bag, 'racks': [list('QQQQQQQ'), list('QQQQQQQ')]})
			s = self.state(a)
			self.assertEqual(s['game_over'], over, bag)
			if over:
				self.assertEqual(s['final_summary']['reason'], 'no_moves')


	def test_finds_plays_before_an_anchor(self):
		'''A play that puts several tiles before the first one touching a word still counts as a move.'''

		board = [[''] * 15 for _ in range(15)]
		board[7][7], board[8][6] = 'A', 'E'
		bonus = [['XX'] * 15 for _ in range(15)]
		for c in range(4, 8):
			bonus[7][c] = ''
		self.assertFalse(move_gen.tiles_can_play(board, list('IXU'), bonus, TRIE, words.DICTIONARY))
		board[8][6] = ''
		self.assertTrue(move_gen.tiles_can_play(board, list('IXUI'), bonus, TRIE, words.DICTIONARY))
		blanks = [[False] * 15 for _ in range(15)]
		for rack, blank in (('IXUI', None), ('_XUI', 0), ('I_UI', 1)):
			moves = move_gen.generate_moves(board, list(rack), bonus, blanks, TRIE, words.DICTIONARY)
			placed = [{'row': 7, 'col': 4 + i, 'letter': letter, 'blank': i == blank} for i, letter in enumerate('IXI')]
			self.assertIn(placed, [m['placements'] for m in moves], rack)


	def test_swaps_end_after_three_rounds(self):
		'''Swapping can't keep a game going forever: it ends after three turns each without a word, and a word starts the count over.'''

		room, *seats = self.pair()
		def turn(i: int):
			g = room['game']
			self.assertFalse(g['game_over'], i)
			path, body = ('/swap', {'tiles': g['racks'][1][:1]}) if i % 2 else ('/pass', {})
			self.assertEqual(self.call(path, {**seats[i % 2], **body})[1], 200)
		for i in range(4):
			turn(i)
		room['game']['racks'][0] = list('CATSEEE')
		game.apply_play(room, 0, [{'row': 7, 'col': 7 + i, 'letter': letter, 'blank': False} for i, letter in enumerate('CAT')])
		for i in range(1, 7):
			turn(i)
		self.assertEqual(room['game']['final_summary']['reason'], 'passes')


	def test_computer_swaps_end_the_game(self):
		'''A player who passes against a computer that keeps swapping still reaches the end of the game.'''

		a, _ = self.call('/create_room', {'name': 'X', 'vs_computer': True})
		room = server.rooms[a['room_id']]
		seat = {'room_id': a['room_id'], 'player_token': a['player_token']}
		for i in range(3):
			self.assertFalse(room['game']['game_over'], i)
			self.assertEqual(self.call('/pass', seat)[1], 200)
			game.ai_take_turn(room, None)
		self.assertEqual([h['action'] for h in room['game']['history']], ['pass', 'swap'] * 3)
		self.assertEqual(room['game']['final_summary']['reason'], 'passes')


	def test_spectator_counts_hide_racks(self):
		'''A spectator's unseen letters cover the bag and every rack, so they can't be compared with a player's to find the opponent's rack.'''

		room, a, _b = self.pair()
		w, _  = self.call('/watch_room', {'room_id': a['room_id']})
		total = {}
		for letter in room['game']['bag'] + room['game']['racks'][0] + room['game']['racks'][1]:
			total[letter] = total.get(letter, 0) + 1
		self.assertEqual(self.state(w)['unseen_letters'], total)


	def test_speed_forfeit_resets_timer(self):
		'''After a forfeit on their turn, the next player gets a full Speed turn.'''

		room, a, _b, _c = self.pair(max_players=3, speed=True)
		room['game']['turn_deadline'] = time.time() + 2
		self.call('/forfeit', a)
		self.assertEqual((room['game']['current'], room['game']['game_over']), (1, False))
		self.assertGreater(room['game']['turn_deadline'] - time.time(), 55)


	def test_board_sizes(self):
		'''Each size has a symmetric classic board, its own tile set and connected random boards, plays reach its edge, and a rematch keeps the size.'''

		for size, tiles in ((11, 53), (15, 100), (21, 200)):
			board = boards.make_bonus_board('classic', size)
			self.assertEqual((len(board), board[size // 2][size // 2], sum(boards.TILE_SETS[size].values())), (size, 'ST', tiles))
			self.assertTrue(board == board[::-1] == [list(col) for col in zip(*board)])
			for _ in range(50):
				made = boards.make_bonus_board('random', size)
				self.assertEqual({len(row) for row in made}, {size})
				self.assertEqual(len(boards.find_components({(r, c) for r in range(size) for c in range(size) if made[r][c] != 'XX'})), 1)
			room, a, b = self.pair(size=size)
			g = room['game']
			self.assertEqual(len(g['bag']), tiles - 14)
			g['first_move'] = False
			g['board'][size - 1][size - 3] = 'C'
			g['racks'][0] = list('ATQZXJV')
			self.assertEqual(self.call('/submit', {**a, 'placements': [{'row': size - 1, 'col': size, 'letter': 'A'}]})[1], 400)
			self.assertEqual(self.call('/submit', {**a, 'placements': [{'row': size - 1, 'col': size - 2 + i, 'letter': ch} for i, ch in enumerate('AT')]})[0]['words'], ['CAT'])
			game.finalize_game(room, 'passes')
			for seat in (a, b):
				self.call('/rematch', seat)
			self.assertEqual((len(room['game']['board']), room['game']['game_over']), (size, False))
		self.assertEqual([len(self.pair(size=bad)[0]['game']['board']) for bad in (11.0, 16, '21', [11], None)], [11, 15, 15, 15, 15])


	def team_room(self, **options) -> tuple:
		'''Create a full 2v2 room and return (room, one seat per player in turn order).'''

		server.rooms.clear()
		first, _ = self.call('/create_room', {'name': 'A', 'teams': True, **options})
		seats    = [first] + [self.call('/join_room', {'room_id': first['room_id'], 'name': name, 'team': team})[0] for name, team in (('B', 1), ('C', 0), ('D', 1))]
		return server.rooms[first['room_id']], *[{'room_id': s['room_id'], 'player_token': s['player_token']} for s in seats]


	def test_team_seats(self):
		'''Players pick a team while both have space, get the last seats without asking, and leaving before the start frees the seat.'''

		first, _ = self.call('/create_room', {'name': 'A', 'teams': True, 'max_players': 2})
		rid      = first['room_id']
		join     = lambda name, **kw: self.call('/join_room', {'room_id': rid, 'name': name, **kw})[0]
		self.assertEqual(first['max_players'], 4)
		self.assertEqual(join('B'), {'teams': [{'names': ['A'], 'full': False}, {'names': [], 'full': False}]})
		b = join('B', team=0)
		self.assertEqual(b['player_slot'], 2)
		self.assertEqual(join('C', team=0), {'teams': [{'names': ['A', 'B'], 'full': True}, {'names': [], 'full': False}]})
		self.call('/forfeit', {'room_id': rid, 'player_token': b['player_token']})
		game_ = server.rooms[rid]['game']
		self.assertEqual((game_['game_over'], game_['forfeited_slots'], server.rooms[rid]['names'][2]), (False, [], ''))
		self.assertEqual([join('C', team=1)['player_slot'], join('D', team=1)['player_slot'], join('E')['player_slot']], [1, 3, 2])
		self.assertFalse(self.call('/create_room', {'name': 'A', 'teams': True, 'vs_computer': True})[0]['max_players'] == 4)


	def test_team_results(self):
		'''Partners win and lose together on their combined score, and one of them leaving gives the game to the other team.'''

		room, *seats = self.team_room()
		room['user_ids'] = [9301, 9302, 9303, 9304]
		room['game'].update({'scores': [10, 90, 100, 15], 'moves': [5, 5, 5, 5]})
		with mock.patch.object(storage, '_record_user_game_end') as record:
			game.finalize_game(room, 'passes')
		self.assertEqual([c.args for c in record.call_args_list], [(9301, 'win'), (9302, 'loss'), (9303, 'win'), (9304, 'loss')])
		self.assertEqual((room['game']['final_summary']['winner'], room['game']['final_summary']['winners']), (0, [0, 2]))
		for seat in seats:
			self.call('/rematch', seat)
		self.assertTrue(room['game']['teams'] and not room['game']['game_over'])
		room['game'].update({'scores': [50, 50, 60, 60]})
		game.finalize_game(room, 'passes')
		self.assertEqual((room['game']['game_result'], room['game']['final_summary']['winners']), ('draw', []))
		room, _a, _b, c, _d = self.team_room()
		room['game']['scores'] = [300, 0, 0, 5]
		self.call('/forfeit', c)
		self.assertEqual((room['game']['game_over'], room['game']['final_summary']['winners']), (True, [1, 3]))


	def test_team_chat(self):
		'''Team messages reach only the two partners, and nobody else can send one.'''

		room, a, b, c, d = self.team_room()
		w, _ = self.call('/watch_room', {'room_id': a['room_id'], 'name': 'W'})
		self.assertEqual(self.call('/chat', {**a, 'text': 'secret', 'team': True})[1], 200)
		self.assertEqual(self.call('/chat', {**a, 'text': 'hello'})[1], 200)
		seen = [[m['text'] for m in self.state(seat)['chat']] for seat in (a, b, c, d, w)]
		self.assertEqual(seen, [['secret', 'hello'], ['hello'], ['secret', 'hello'], ['hello'], ['hello']])
		self.assertEqual(self.call('/chat', {'room_id': a['room_id'], 'player_token': w['player_token'], 'text': 'x', 'team': True})[1], 400)
		_room, a, _b = self.pair()
		self.assertEqual(self.call('/chat', {**a, 'text': 'x', 'team': True})[1], 400)


	def test_speed_options(self):
		'''A Speed room uses the clock and the number of turns it was made with, and falls back to 60 seconds and 5 turns.'''

		room, a, b = self.pair(speed=True, turn_seconds=120, max_turns=10)
		self.assertAlmostEqual(room['game']['turn_deadline'] - time.time(), 120, delta=2)
		self.call('/pass', a)
		self.assertAlmostEqual(room['game']['turn_deadline'] - time.time(), 120, delta=2)
		room['game'].update({'moves': [9, 9], 'consecutive_passes': 0})
		self.call('/pass', b)
		self.assertFalse(room['game']['game_over'])
		room['game']['consecutive_passes'] = 0
		self.call('/pass', a)
		self.assertEqual(room['game']['final_summary']['reason'], 'turn_limit')
		view = self.state(self.pair(speed=True, turn_seconds=1, max_turns=999)[1])
		self.assertEqual((view['turn_seconds'], view['max_turns']), (60, 5))


	def test_room_limit_per_ip(self):
		'''One IP may have 5 open rooms, a 6th is refused, another IP still works, and a finished room frees a spot.'''

		ip    = {'REMOTE_ADDR': '198.51.100.1'}
		made  = [self.client.post('/create_room', json={'name': 'X'}, environ_base=ip) for _ in range(5)]
		self.assertTrue(all(r.status_code == 200 for r in made))
		resp  = self.client.post('/create_room', json={'name': 'X'}, environ_base=ip)
		self.assertEqual((resp.status_code, resp.get_json()), (429, {'error': 'you already have 5 open rooms, finish or leave one first'}))
		self.assertEqual(self.client.post('/create_room', json={'name': 'X'}, environ_base={'REMOTE_ADDR': '198.51.100.2'}).status_code, 200)
		self.assertEqual(self.client.post('/join_room', json={'room_id': made[0].get_json()['room_id'], 'name': 'Y'}, environ_base=ip).status_code, 200)
		server.rooms[made[0].get_json()['room_id']]['game']['game_over'] = True
		self.assertEqual(self.client.post('/create_room', json={'name': 'X'}, environ_base=ip).status_code, 200)


	def persisted(self, rid: str) -> bool:
		'''Return whether a room is still saved in rooms.sqlite.'''

		with sqlite3.connect(storage.ROOMS_DB_PATH) as c:
			return c.execute('SELECT 1 FROM rooms WHERE id=?', (rid,)).fetchone() is not None


	def test_leave_unstarted_room(self):
		'''Leaving a room nobody else joined and nobody played in deletes it and records nothing, for a lobby and a computer game alike.'''

		for body in ({'name': 'X'}, {'name': 'X', 'vs_computer': True}):
			a, _ = self.call('/create_room', body)
			with mock.patch.object(game, 'record_game_end') as record:
				self.assertEqual(self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']}), ({'ok': True}, 200))
			record.assert_not_called()
			self.assertNotIn(a['room_id'], server.rooms)
			self.assertFalse(self.persisted(a['room_id']))
		a, _ = self.call('/create_room', {'name': 'X'})
		self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'})
		self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']})
		self.assertTrue(server.rooms[a['room_id']]['game']['game_over'])


	def test_leave_finished_computer_room(self):
		'''Leaving a finished game against the computer deletes the room, since the computer's seat does not count as a player.'''

		a, _ = self.call('/create_room', {'name': 'X', 'vs_computer': True})
		rid  = a['room_id']
		game.finalize_game(server.rooms[rid], 'no_moves')
		self.call('/forfeit', {'room_id': rid, 'player_token': a['player_token']})
		self.assertNotIn(rid, server.rooms)
		self.assertFalse(self.persisted(rid))


	def test_rematch_after_forfeit(self):
		'''Once anyone forfeits, /rematch is refused and the state shows the forfeit so the page hides the button.'''

		a, _ = self.call('/create_room', {'name': 'X'})
		b, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'})
		self.call('/forfeit', {'room_id': b['room_id'], 'player_token': b['player_token']})
		self.assertEqual(self.call('/rematch', {'room_id': a['room_id'], 'player_token': a['player_token']}), ({'error': 'Rematch unavailable, a player forfeited'}, 400))
		s, _ = self.call(f'/state?room_id={a["room_id"]}', player_token=a["player_token"])
		self.assertEqual((s['game_over'], s['forfeited_slots'], s['rematch']), (True, [1], [False, False]))


	def test_swap_validation(self):
		'''/swap refuses tiles that are not a list of at most 7 strings with a 400 instead of failing.'''

		a, _ = self.call('/create_room', {'name': 'X'})
		self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'})
		for tiles in (5, 'AB', {'A': 1}, [1], ['A'] * 8):
			self.assertEqual(self.call('/swap', {'room_id': a['room_id'], 'player_token': a['player_token'], 'tiles': tiles}), ({'error': 'Invalid tiles'}, 400), tiles)
		rack = server.rooms[a['room_id']]['game']['racks'][0]
		self.assertEqual(self.call('/swap', {'room_id': a['room_id'], 'player_token': a['player_token'], 'tiles': rack[:2]}), ({'ok': True}, 200))


	def test_seo_urls(self):
		'''Canonical, og:url, JSON-LD, robots and sitemap use SCRABBLE_PUBLIC_URL when set and the request host when not.'''

		for public, expect in (('', 'https://scrabble.supernets.org/'), ('https://scrabble.acid.vegas', 'https://scrabble.acid.vegas/')):
			with mock.patch.object(server, 'PUBLIC_URL', public):
				html = self.client.get('/', base_url='https://scrabble.supernets.org').get_data(as_text=True)
				self.assertIn(f'<link rel="canonical" href="{expect}">', html)
				self.assertIn(f'<meta property="og:url" content="{expect}">', html)
				self.assertIn(f'<meta property="og:image" content="{expect}static/og.png">', html)
				data = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', html).group(1))
				self.assertEqual((data['url'], data['image'], data['@type']), (expect, f'{expect}static/og.png', ['VideoGame', 'WebApplication']))
				self.assertIn(f'Sitemap: {expect}sitemap.xml', self.client.get('/robots.txt', base_url='https://scrabble.supernets.org').get_data(as_text=True))
				self.assertIn(f'<loc>{expect}</loc>', self.client.get('/sitemap.xml', base_url='https://scrabble.supernets.org').get_data(as_text=True))
		room = self.client.get('/abcd').get_data(as_text=True)
		self.assertIn('<meta name="robots" content="noindex">', room)
		self.assertNotIn('rel="canonical"', room)


	def test_standalone_auth(self):
		'''Local signup, login, me and logout work without acid-arcade-db.'''

		self.assertFalse(arcade.enabled())
		cap, _ = self.call('/auth/captcha')
		data, status = self.call('/auth/signup', {'username': 'alice', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': 'WRONG'})
		self.assertEqual((data['error'], status), ('Captcha incorrect or expired', 400))
		cap, _ = self.call('/auth/captcha')
		text   = auth.CAPTCHAS[cap['captcha_id']][0]
		data, status = self.call('/auth/signup', {'username': 'alice', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': text.lower()})
		self.assertEqual((status, data['username']), (200, 'alice'))
		self.assertEqual(self.call('/auth/me', auth_token=data['auth_token'])[0]['user']['username'], 'alice')
		self.assertEqual(self.call('/auth/stats', auth_token=data['auth_token'])[0]['games_played'], 0)
		cap, _ = self.call('/auth/captcha')
		text   = auth.CAPTCHAS[cap['captcha_id']][0]
		self.assertEqual(self.call('/auth/signup', {'username': 'alice', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': text})[1], 409)
		self.assertEqual(self.call('/auth/login', {'username': 'alice', 'password': 'nope'})[1], 401)
		data, status = self.call('/auth/login', {'username': 'alice', 'password': 'hunter22x'})
		self.assertEqual(status, 200)
		self.call('/auth/logout', {'auth_token': data['auth_token']})
		self.assertIsNone(self.call('/auth/me', auth_token=data['auth_token'])[0]['user'])
		self.assertIn('data-arcade-public-url=""', self.client.get('/').get_data(as_text=True))


	def test_password_and_delete(self):
		'''Changing the password signs out other sessions, and deleting the account removes its rows, records and seats.'''

		cap, _ = self.call('/auth/captcha')
		first  = self.call('/auth/signup', {'username': 'leaver', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': auth.CAPTCHAS[cap['captcha_id']][0]})[0]['auth_token']
		uid    = self.call('/auth/me', auth_token=first)[0]['user']['user_id']
		self.assertEqual(self.call('/auth/password', {'password': 'hunter22x', 'new_password': 'another33y'})[1], 401)
		self.assertEqual(self.call('/auth/password', {'password': 'nope', 'new_password': 'another33y'}, first)[1], 403)
		self.assertEqual(self.call('/auth/password', {'password': 'hunter22x', 'new_password': 'short'}, first)[1], 400)
		data, status = self.call('/auth/password', {'password': 'hunter22x', 'new_password': 'another33y'}, first)
		self.assertEqual(status, 200)
		self.assertIsNone(self.call('/auth/me', auth_token=first)[0]['user'])
		tok  = data['auth_token']
		seat = self.call('/create_room', {'name': 'X'}, tok)[0]
		self.assertEqual(self.state(seat)['names'][0], 'leaver')
		storage.meta_set('top_play_random', {'words': ['QI'], 'player': 'leaver', 'user_id': uid, 'score': 11, 'room_id': 'x', 'at': 0})
		self.assertEqual(self.call('/auth/delete', {'password': 'hunter22x'}, tok)[1], 403)
		self.assertEqual(self.call('/auth/delete', {'password': 'another33y'}, tok)[1], 200)
		self.assertIsNone(self.call('/auth/me', auth_token=tok)[0]['user'])
		self.assertEqual(self.call('/auth/stats?username=leaver')[1], 404)
		self.assertIsNone(self.call('/leaderboard')[0]['random']['top_play'])
		view = self.state(seat)
		self.assertEqual((view['names'][0], view['user_ids'][0]), ('P1', None))


	def test_standalone_captcha_limits(self):
		'''The captcha SVG has no text, the store keeps at most CAPTCHA_MAX, and the 31st captcha a minute from one IP is refused.'''

		self.assertTrue(set(auth.CAPTCHA_CHARS) <= set(auth.GLYPHS))
		self.assertNotIn('<text', self.call('/auth/captcha')[0]['svg'])
		with mock.patch.object(auth, 'CAPTCHA_MAX', 3):
			ids = [auth.captcha_create()['captcha_id'] for _ in range(5)]
			self.assertEqual(list(auth.CAPTCHAS), ids[2:])
		ip    = {'REMOTE_ADDR': '198.51.100.6'}
		codes = [self.client.get('/auth/captcha', environ_base=ip).status_code for _ in range(31)]
		self.assertEqual((codes[:30].count(200), codes[30]), (30, 429))
		self.assertEqual(self.client.get('/auth/captcha', environ_base={'REMOTE_ADDR': '198.51.100.7'}).status_code, 200)


	def test_standalone_login_limits(self):
		'''The 11th failed login for one account from one IP is refused even with the right password, while another account or another IP still signs in, up to 100 failures from everywhere.'''

		for name in ('erin', 'frank'):
			cap  = self.call('/auth/captcha')[0]
			text = auth.CAPTCHAS[cap['captcha_id']][0]
			self.assertEqual(self.call('/auth/signup', {'username': name, 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': text})[1], 200)
		codes = [self.call('/auth/login', {'username': 'Erin' if i % 2 else 'erin', 'password': 'nope'})[1] for i in range(10)]
		self.assertEqual(codes, [401] * 10)
		self.assertEqual(self.call('/auth/login', {'username': 'erin', 'password': 'hunter22x'}), ({'error': 'Too many failed logins, try again in 15 minutes'}, 429))
		self.assertEqual(self.call('/auth/login', {'username': 'frank', 'password': 'hunter22x'})[1], 200)
		self.assertEqual(self.client.post('/auth/login', json={'username': 'erin', 'password': 'hunter22x'}, environ_base={'REMOTE_ADDR': '198.51.100.8'}).status_code, 200)
		auth.ATTEMPTS['account:erin'] = [time.time()] * 100
		self.assertEqual(self.client.post('/auth/login', json={'username': 'erin', 'password': 'hunter22x'}, environ_base={'REMOTE_ADDR': '198.51.100.8'}).status_code, 429)


	def test_standalone_no_cookie(self):
		'''Standalone mode never sets the shared sign-in cookie and has no /auth/sso.'''

		cap  = self.call('/auth/captcha')[0]
		text = auth.CAPTCHAS[cap['captcha_id']][0]
		resp = self.client.post('/auth/signup', json={'username': 'dave', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': text})
		replies = [resp, self.client.post('/auth/login', json={'username': 'dave', 'password': 'hunter22x'}), self.client.get('/auth/me', headers={'X-Auth-Token': resp.get_json()['auth_token']}), self.client.post('/auth/logout', json={'auth_token': resp.get_json()['auth_token']})]
		for r in replies:
			self.assertEqual(r.headers.getlist('Set-Cookie'), [])
		self.assertEqual(self.client.get('/auth/sso').status_code, 404)


	def test_standalone_names(self):
		'''Account names can't be used by guests or signed up again in another case, and a signed in player's name can't be changed.'''

		def signup(name):
			cap = self.call('/auth/captcha')[0]
			return self.call('/auth/signup', {'username': name, 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': auth.CAPTCHAS[cap['captcha_id']][0]})
		token = signup('Grace')[0]['auth_token']
		self.assertEqual(signup('GRACE')[1], 409)
		_room, a, b = self.pair()
		taken = ({'error': server.NAME_TAKEN}, 409)
		self.assertEqual(self.call('/set_name', {**a, 'name': 'grace'}), taken)
		self.assertEqual(self.call('/create_room', {'name': 'Grace'}), taken)
		self.assertEqual(self.call('/watch_room', {'room_id': a['room_id'], 'name': 'Grace'}), taken)
		self.assertEqual(self.call('/set_name', {**b, 'name': 'BOB'})[1], 200)
		mine, _ = self.call('/create_room', {'name': 'whatever', 'auth_token': token})
		self.assertEqual(self.state(mine)['names'][0], 'Grace')
		self.assertEqual(self.call('/join_room', {'room_id': mine['room_id'], 'name': 'GRACE'}), taken)
		self.assertEqual(self.call('/set_name', {'room_id': mine['room_id'], 'player_token': mine['player_token'], 'name': 'BOB'})[1], 403)


	def test_standalone_sends_nothing(self):
		'''Standalone mode never sends events, stats, presence or activity to acid-arcade-db.'''

		with mock.patch.object(arcade, 'event') as event, mock.patch.object(arcade, 'push_stats') as push_stats, mock.patch.object(arcade, 'call') as call:
			storage.record_play_metrics(['QUIXOTIC'], 'dave', 120, 'x', 'random', user_id=1)
			room = game.new_room(vs_computer=True)
			room.update({'_rid': 'abcd', 'user_ids': [1, None]})
			room['game']['moves'] = [9, 9]
			game.finalize_game(room, 'tiles_out')
			storage.push_arcade_event(1, 'win', 'won a Scrabble game with 1 points')
			storage.push_arcade_stats(1)
			time.sleep(0.1)
			self.assertFalse(event.called or push_stats.called or call.called)
		self.assertFalse(any(getattr(t, '_target', None) is server.presence_loop for t in threading.enumerate()))


	def test_room_code_guessing(self):
		'''After 20 wrong room codes in a minute an IP can't look up, join or watch rooms, and others still can.'''

		room, a, _b = self.pair(max_players=3)[:3]
		ip = {'REMOTE_ADDR': '198.51.100.9'}
		for _ in range(20):
			self.assertEqual(self.client.get('/room_exists/zzzz', environ_base=ip).status_code, 200)
		for resp in (self.client.get(f'/room_exists/{a["room_id"]}', environ_base=ip), *[self.client.post(path, json={'room_id': a['room_id'], 'name': 'Z'}, environ_base=ip) for path in ('/join_room', '/watch_room')]):
			self.assertEqual(resp.status_code, 429)
		self.assertTrue(self.call(f'/room_exists/{a["room_id"]}')[0]['exists'])


	def test_timers(self):
		'''Speed turns run out and the computer plays without anyone asking for /state.'''

		room, a, b = self.pair(speed=True)
		room['game']['turn_deadline'] = time.time() - 1
		with mock.patch.object(server, 'notify_room') as notify:
			server.run_timers()
			notify.assert_any_call(a['room_id'])
		self.assertEqual((room['game']['current'], room['game']['missed_turns']), (1, [1, 0]))
		self.assertGreater(room['game']['turn_deadline'], time.time() + 50)
		solo, _ = self.call('/create_room', {'name': 'X', 'vs_computer': True})
		game    = server.rooms[solo['room_id']]['game']
		self.call('/pass', solo)
		self.assertEqual(game['current'], 1)
		game['ai_play_after'] = 0
		server.run_timers()
		wait_until(lambda: game['current'] == 0)
		self.assertEqual(game['current'], 0)


	def computer_room(self) -> tuple:
		'''A computer game where it is the computer's turn and its think delay is over. Returns (room, seat).'''

		seat, _ = self.call('/create_room', {'name': 'X', 'vs_computer': True})
		room    = server.rooms[seat['room_id']]
		self.call('/pass', seat)
		room['game']['ai_play_after'] = 0
		return room, {'room_id': seat['room_id'], 'player_token': seat['player_token']}


	def test_games_do_not_wait_for_each_other(self):
		'''A game that is busy holds up its own requests, never those of other games or the timers.'''

		_room, a, _b = self.pair()
		busy, _ = self.call('/create_room', {'name': 'Z'})
		held, release = threading.Event(), threading.Event()
		def hold():
			with server.rooms[busy['room_id']].lock:
				held.set()
				release.wait(20)
		late = []
		threads = [threading.Thread(target=hold), threading.Thread(target=lambda: late.append(server.app.test_client().post('/chat', json={**busy, 'text': 'hi'}).status_code))]
		threads[0].start()
		held.wait()
		threads[1].start()
		start = time.monotonic()
		self.assertEqual(self.call('/pass', a)[1], 200)
		self.assertEqual(self.call('/chat', {**a, 'text': 'hi'})[1], 200)
		self.state(a)
		self.assertEqual(self.call('/create_room', {'name': 'W'})[1], 200)
		server.run_timers()
		self.assertLess(time.monotonic() - start, 5)
		self.assertEqual(late, [])
		release.set()
		for t in threads:
			t.join()
		self.assertEqual(late, [200])


	def test_slow_computer_holds_nobody_up(self):
		'''While the computer thinks, its own game and others can be used, and only one search runs for its turn.'''

		other, _ = self.call('/create_room', {'name': 'Z', 'vs_computer': True})
		thinking, release = threading.Event(), threading.Event()
		def slow(*_args):
			thinking.set()
			release.wait(20)
			return None
		with mock.patch.object(search, 'pick', side_effect=slow) as pick:
			room, seat = self.computer_room()
			server.run_timers()
			self.assertTrue(thinking.wait(5))
			server.run_timers()
			self.assertEqual(self.call('/chat', {**seat, 'text': 'hi'})[1], 200)
			view = self.state(seat)
			self.assertEqual((view['current'], view['ai_thinking']), (1, True))
			self.assertEqual(pick.call_count, 1)
			self.assertEqual(self.call('/pass', other)[1], 200)
			release.set()
			wait_until(lambda: room['game']['current'] == 0)
		self.assertEqual(room['game']['history'][-1]['action'], 'swap')
		self.assertFalse(self.state(seat)['ai_thinking'])


	def test_late_computer_play_is_dropped(self):
		'''A play found for a game that has ended, restarted or closed since is thrown away.'''

		def restart(room, seat):
			game.finalize_game(room, 'passes')
			self.assertEqual(self.call('/rematch', seat)[1], 200)
			room['game']['current'] = 1 # the computer's turn again, but in another game
			room['game']['ai_play_after'] = time.time() + 60
		for change in (restart, lambda _room, seat: self.call('/forfeit', seat), lambda _room, seat: server.rooms.pop(seat['room_id'])):
			thinking, release = threading.Event(), threading.Event()
			def slow(*_args):
				thinking.set()
				release.wait(20)
				return None
			with mock.patch.object(search, 'pick', side_effect=slow): # before the room exists, or the server's own timer could start a real search
				room, seat = self.computer_room()
				server.run_timers()
				self.assertTrue(thinking.wait(5))
				change(room, seat)
				before = json.dumps(room['game'])
				release.set()
				wait_until(lambda: not room.thinking)
				with room.lock:
					self.assertEqual(json.dumps(room['game']), before)


	def test_computer_search_failure_is_retried(self):
		'''A failed search leaves the computer's turn open and the timers try it again.'''

		with mock.patch.object(search, 'pick', side_effect=search.SearchFailed('no')):
			room, _seat = self.computer_room()
			server.run_timers()
			wait_until(lambda: room['game']['ai_play_after'])
		self.assertEqual(room['game']['current'], 1)
		self.assertGreater(room['game']['ai_play_after'], time.time())
		room['game']['ai_play_after'] = 0
		server.run_timers()
		wait_until(lambda: room['game']['current'] == 0)
		self.assertEqual(room['game']['current'], 0)


	def test_search_processes(self):
		'''They see no environment, are replaced when they die or get stuck.'''

		workers = [search.IDLE.get(timeout=20) for _ in range(search.WORKERS)]
		for w in workers:
			self.addCleanup(search.IDLE.put, w)
		self.assertTrue(search.IDLE.empty())
		fresh    = game.new_game()
		position = game.position_of(fresh, 'CATSERO')
		job      = {'op': 'pick', 'position': position, 'blanks': fresh['blanks'], 'difficulty': 100, 'style': 'score'}
		worker   = workers[0]
		best     = worker.ask(job)
		self.assertEqual(best['score'], max(m['score'] for m in move_gen.generate_moves(fresh['board'], list('CATSERO'), fresh['bonus_board'], fresh['blanks'], TRIE, words.DICTIONARY, first_move=True)))
		with open(f'/proc/{worker.proc.pid}/environ') as f:
			self.assertNotIn('SCRABBLE', f.read())
		old = worker.proc.pid
		worker.proc.kill()
		worker.proc.wait()
		self.assertEqual(worker.ask(job)['score'], best['score'])
		self.assertNotEqual(worker.proc.pid, old)
		ours, theirs = socket.socketpair()
		theirs.setblocking(False) # how gevent leaves it in production
		with ours, theirs, mock.patch.object(search.socket, 'socketpair', return_value=(ours, theirs)):
			spare = search.Worker()
			self.assertEqual(spare.ask(job)['score'], best['score'])
			spare.proc.kill()
			spare.proc.wait()
		worker.sock.settimeout(0.001)
		with self.assertRaises(search.SearchFailed):
			worker.ask({**job, 'position': game.position_of(fresh, '__ESRAT')})
		self.assertEqual(worker.ask(job)['score'], best['score'])


	def test_long_searches_leave_one_process_free(self):
		'''Full searches take all processes but one, so /state never waits behind them.'''

		for _ in range(search.WORKERS - 1):
			self.assertTrue(search.LONG.acquire(timeout=20))
			self.addCleanup(search.LONG.release)
		self.assertFalse(search.LONG.acquire(blocking=False))
		self.assertTrue(search.can_play(game.position_of(game.new_game(), 'CATSERO')))


	def test_failed_check_never_ends_a_game(self):
		'''If the check for possible plays fails, /state still answers and the game goes on.'''

		room, a, _b = self.pair()
		g = room['game']
		g['board'][7][7:10] = 'CAT'
		g.update({'first_move': False, 'current': 0, 'bag': [], 'racks': [list('QQ'), list('QQ')]})
		with mock.patch.object(search, 'run', side_effect=search.SearchFailed('no')):
			s = self.state(a)
		self.assertEqual((s['game_over'], s['no_moves']), (False, False))
		self.assertTrue(self.state(a)['game_over'])


	def test_same_check_runs_once(self):
		'''Requests for a position that is already being checked share the answer.'''

		position = game.position_of(game.new_game(), 'EEEEEEE')
		search.CHECKS.pop(position, None)
		def slow(_job):
			time.sleep(0.3)
			return False
		answers = []
		with mock.patch.object(search, 'run', side_effect=slow) as run:
			threads = [threading.Thread(target=lambda: answers.append(search.can_play(position))) for _ in range(8)]
			for t in threads:
				t.start()
			for t in threads:
				t.join()
		self.assertEqual((answers, run.call_count), ([False] * 8, 1))
		del search.CHECKS[position]


	def test_requests_to_one_game_do_not_interleave(self):
		'''Many requests at once leave the game with every tile and one turn per accepted pass or swap.'''

		room, a, b = self.pair()
		tiles   = sorted(room['game']['bag'] + room['game']['racks'][0] + room['game']['racks'][1])
		done    = []
		def play(seat, slot):
			client = server.app.test_client()
			for _ in range(40):
				rack = list(room['game']['racks'][slot])
				done.append(client.post('/swap', json={**seat, 'tiles': rack[:3]}).status_code)
				room['game']['scoreless_turns'] = 0
		threads = [threading.Thread(target=play, args=args) for args in ((a, 0), (b, 1), (a, 0), (b, 1))]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		g = room['game']
		self.assertEqual(sorted(g['bag'] + g['racks'][0] + g['racks'][1]), tiles)
		self.assertEqual([len(r) for r in g['racks']], [7, 7])
		self.assertEqual((sum(g['moves']), len(g['history'])), (done.count(200), done.count(200)))
		self.assertGreater(done.count(200), 1)


	def test_static_cache(self):
		'''Only static files asked for with the current version are cached, pages never are.'''

		self.assertIn('immutable', self.client.get(f'/static/script.js?v={server.CACHE_VERSION}', buffered=True).headers['Cache-Control'])
		for path in ('/static/script.js', '/static/script.js?v=1', '/', '/abcd'):
			self.assertIn('no-store', self.client.get(path, buffered=True).headers['Cache-Control'], path)


	def test_security_headers(self):
		'''Every reply carries the security headers, and the policy has no avatar host in standalone mode.'''

		for path in ('/', '/static/script.js', '/healthz', '/nope/nope'):
			with self.client.get(path) as resp:
				h = resp.headers
			self.assertEqual((h['X-Frame-Options'], h['X-Content-Type-Options']), ('DENY', 'nosniff'))
			self.assertIn("script-src 'self';", h['Content-Security-Policy'])
			self.assertNotIn('http', h['Content-Security-Policy'])


	def test_session_tokens_hashed(self):
		'''Session tokens are stored hashed, and ones an older version stored unhashed are converted and keep working.'''

		with storage.db_connect() as c:
			uid = c.execute("INSERT INTO users(username, password_hash, created_at) VALUES('heidi', '', 0)").lastrowid
			c.execute('INSERT INTO sessions VALUES(?, ?, 0, ?)', ('o' * 43, uid, int(time.time()) + 999))
			c.commit()
		storage.init_db()
		storage.init_db()
		new = auth.create_session(uid)
		self.assertEqual((auth.get_user_id_from_token('o' * 43), auth.get_user_id_from_token(new)), (uid, uid))
		with storage.db_connect() as c:
			self.assertEqual({len(r[0]) for r in c.execute('SELECT token FROM sessions')}, {64})


	def test_stream_limit_per_ip(self):
		'''One IP may hold 20 event streams, the 21st is refused, and closing a stream frees its slot.'''

		ip      = {'REMOTE_ADDR': '198.51.100.3'}
		a       = self.client.post('/create_room', json={'name': 'X'}, environ_base={'REMOTE_ADDR': '198.51.100.4'}).get_json()
		url     = f'/events?room_id={a["room_id"]}'
		hdr     = {'X-Player-Token': a['player_token']}
		self.assertEqual(self.client.get(f'{url}&player_token={a["player_token"]}', environ_base=ip).status_code, 404) # never read from the URL, where proxies would log it
		streams = [self.client.get(url, headers=hdr, buffered=False, environ_base=ip) for _ in range(20)]
		self.assertTrue(all(r.status_code == 200 for r in streams))
		self.assertEqual(self.client.get(url, headers=hdr, buffered=False, environ_base=ip).status_code, 429)
		other   = self.client.get(url, headers=hdr, buffered=False, environ_base={'REMOTE_ADDR': '198.51.100.5'})
		self.assertEqual(other.status_code, 200)
		other.close()
		next(streams[0].response)
		streams[0].close()
		streams[1].close()
		streams = streams[2:] + [self.client.get(url, headers=hdr, buffered=False, environ_base=ip) for _ in range(2)]
		self.assertTrue(all(r.status_code == 200 for r in streams))
		self.assertEqual(self.client.get(url, headers=hdr, buffered=False, environ_base=ip).status_code, 429)
		for r in streams:
			r.close()
		self.assertNotIn('198.51.100.3', server.STREAM_IPS)


class TestArcade(unittest.TestCase):
	'''acid-arcade-db mode with the arcade client functions mocked out.'''

	USERS = {'tok-a': {'user_id': 1001, 'username': 'arcadeann', 'admin': False}, 'tok-b': {'user_id': 1002, 'username': 'arcadebob', 'admin': False}, 'tok-c': {'user_id': 1003, 'username': 'arcadecat', 'admin': False}, 'tok-d': {'user_id': 1004, 'username': 'arcadedan', 'admin': False}, 'tok-e': {'user_id': 1005, 'username': 'arcadeeve', 'admin': False}}

	def setUp(self):
		'''Turn arcade mode on and fake its session lookup.'''

		self.client  = server.app.test_client()
		self.patches = [mock.patch.object(arcade, 'enabled', return_value=True), mock.patch.object(arcade, 'ARCADE_PUBLIC', 'https://arcade.{domain}'), mock.patch.object(arcade, 'session', side_effect=lambda t: self.USERS.get(t)), mock.patch.object(arcade, 'push_stats'), mock.patch.object(arcade, 'event'), mock.patch.object(arcade, 'activity', return_value={'granted': 0, 'reason': None, 'dup': False})]
		for p in self.patches:
			p.start()


	def tearDown(self):
		'''Turn arcade mode back off.'''

		for p in self.patches:
			p.stop()


	def call(self, path: str, body: dict = None, auth_token: str = '', player_token: str = '') -> tuple:
		'''Make a GET or POST request and return (JSON reply, status).'''

		headers = {'X-Auth-Token': auth_token, 'X-Player-Token': player_token}
		resp    = self.client.get(path, headers=headers) if body is None else self.client.post(path, json=body, headers=headers)
		return resp.get_json(), resp.status_code


	def user_row(self, user_id: int):
		'''Return a mirror users row or None.'''

		with storage.db_connect() as c:
			return c.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()


	def acts(self, count: int) -> list:
		'''Wait for activity reports and return their (user_id, kind, ref, ip, data) arguments.'''

		end = time.time() + 5
		while arcade.activity.call_count < count and time.time() < end:
			time.sleep(0.02)
		time.sleep(0.05)
		self.assertEqual(arcade.activity.call_count, count)
		return [c[0] for c in arcade.activity.call_args_list]


	def test_ai_game_activity(self):
		'''A finished 1-on-1 game against the computer is reported with the player's turns and both scores, except abandoned games, guests, rooms with more seats and a forfeit by the computer.'''

		def ended(reason: str, scores: list, user_id: int = 7001, seats: int = 2, forfeited: list = None, vs_computer: bool = True) -> dict:
			room = game.new_room(max_players=seats, vs_computer=vs_computer, ai_difficulty=60)
			room.update({'_rid': 'abcd', 'creator_ip': '203.0.113.9', 'user_ids': [user_id] + [None] * (seats - 1)})
			room['game'].update({'scores': scores, 'moves': [9] + [8] * (seats - 1), 'forfeited_slots': forfeited or []})
			game.finalize_game(room, reason)
			return room

		room = ended('tiles_out', [320, 280])
		self.assertEqual(self.acts(1)[0], (7001, 'ai_game', f'abcd-{int(room["game"]["ended_at"] * 1000)}', '203.0.113.9', {'result': 'win', 'difficulty': 60, 'style': 'score', 'turns': 9, 'score': 320, 'ai_score': 280}))
		ended('passes', [200, 280])
		ended('no_moves', [250, 250])
		ended('forfeit', [400, 100], forfeited=[0])
		self.assertEqual([a[4]['result'] for a in self.acts(4)[1:]], ['loss', 'draw', 'loss'])
		for reason, kwargs in (('timeout', {}), ('tiles_out', {'user_id': None}), ('tiles_out', {'seats': 4, 'scores': [400, 1, 1, 1]}), ('forfeit', {'forfeited': [1]}), ('tiles_out', {'vs_computer': False})):
			ended(reason, kwargs.pop('scores', [400, 100]), **kwargs)
		self.acts(4)


	def test_ai_game_activity_room(self):
		'''Through the routes: a signed in player who quits a started computer game reports a loss from their address, quitting before any turn reports nothing.'''

		a, _ = self.call('/create_room', {'name': 'X', 'vs_computer': True, 'ai_style': 'stacker'}, 'tok-e')
		self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']})
		a, _   = self.call('/create_room', {'name': 'X', 'vs_computer': True, 'ai_difficulty': 30}, 'tok-e')
		room   = server.rooms[a['room_id']]
		self.assertEqual(self.call('/pass', {'room_id': a['room_id'], 'player_token': a['player_token']})[1], 200)
		room['game']['ai_play_after'] = 0
		server.run_timers()
		wait_until(lambda: room['game']['current'] == 0)
		s, _ = self.call(f'/state?room_id={a["room_id"]}', player_token=a["player_token"])
		self.assertEqual(s['current'], 0)
		self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']})
		act = self.acts(1)[0]
		self.assertEqual(act[:2] + act[3:], (1005, 'ai_game', '127.0.0.1', {'result': 'loss', 'difficulty': 30, 'style': 'score', 'turns': 1, 'score': 0, 'ai_score': room['game']['scores'][1]}))
		self.assertTrue(act[2].startswith(a['room_id'] + '-'))


	def test_auth_proxy(self):
		'''Auth routes proxy to acid-arcade-db and keep the reply shapes.'''

		with mock.patch.object(arcade, 'captcha', return_value={'captcha_id': 'c1', 'svg': '<svg/>'}):
			self.assertEqual(self.call('/auth/captcha')[0], {'captcha_id': 'c1', 'svg': '<svg/>'})
		with mock.patch.object(arcade, 'signup', return_value={'token': 'tok-a', 'user_id': 1001, 'username': 'arcadeann'}) as signup:
			data, _ = self.call('/auth/signup', {'username': 'arcadeann', 'password': 'pw123456', 'captcha_id': 'c1', 'captcha_answer': 'ABCDE'})
			signup.assert_called_once_with('arcadeann', 'pw123456', 'c1', 'ABCDE', '127.0.0.1')
			self.assertEqual((data['auth_token'], data['username']), ('tok-a', 'arcadeann'))
		with mock.patch.object(arcade, 'login', side_effect=arcade.ArcadeError('wrong username or password', 401)):
			self.assertEqual(self.call('/auth/login', {'username': 'x', 'password': 'y'}), ({'error': 'wrong username or password'}, 401))
		with mock.patch.object(arcade, 'login', return_value={'token': 'tok-a', 'user_id': 1001, 'username': 'arcadeann'}):
			self.assertEqual(self.call('/auth/login', {'username': 'arcadeann', 'password': 'pw123456'})[0]['auth_token'], 'tok-a')
		with mock.patch.object(arcade, 'logout') as logout:
			self.call('/auth/logout', {'auth_token': 'tok-a'})
			logout.assert_called_once_with('tok-a')
		with mock.patch.object(arcade, 'session', side_effect=arcade.ArcadeDown('refused')):
			self.assertEqual(self.call('/auth/me', auth_token='tok-a'), ({'error': 'account server is down'}, 503))
			self.assertEqual(self.call('/create_room', {'name': 'X'}, 'tok-a')[1], 503)
		self.assertIsNone(self.call('/auth/me', auth_token='bogus')[0]['user'])
		self.assertIn('data-arcade-public-url="https://arcade.localhost"', self.client.get('/').get_data(as_text=True))


	def test_state_hides_opponent_rack(self):
		'''A player's /state never carries the bag on its own, which would reveal the opponent's rack next to the unseen tiles.'''

		a, _ = self.call('/create_room', {'name': 'X'})
		b, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'})
		s, _ = self.call(f'/state?room_id={a["room_id"]}', player_token=a["player_token"])
		self.assertNotIn('bag_letters', s)
		self.assertEqual(sum(s['unseen_letters'].values()), s['bag_count'] + 7)


	def pushed(self, user_id: int) -> tuple:
		'''Wait for a stats push for a user and return its (user_id, main, stats) arguments.'''

		end = time.time() + 5
		while time.time() < end:
			calls = [c[0] for c in arcade.push_stats.call_args_list if c[0][0] == user_id]
			if calls:
				return calls[-1]
			time.sleep(0.02)
		self.fail(f'no stats push for {user_id}')


	def take_turns(self, *players: dict):
		'''Have every player pass once, in turn order.'''

		slots = {self.call(f'/state?room_id={p["room_id"]}', player_token=p["player_token"])[0]['my_slot']: p for p in players}
		for _ in players:
			s, _ = self.call(f'/state?room_id={players[0]["room_id"]}', player_token=players[0]["player_token"])
			current = slots[s['current']]
			self.assertEqual(self.call('/pass', {'room_id': current['room_id'], 'player_token': current['player_token']})[1], 200)


	def test_forfeit_results(self):
		'''Forfeiting before everyone took a turn records nothing, and after that the player who quits gets the loss.'''

		a, _ = self.call('/create_room', {'name': 'X'}, 'tok-c')
		b, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'}, 'tok-d')
		self.call('/forfeit', {'room_id': b['room_id'], 'player_token': b['player_token']})
		time.sleep(0.2)
		arcade.push_stats.assert_not_called()
		a, _ = self.call('/create_room', {'name': 'X'}, 'tok-c')
		b, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'}, 'tok-d')
		self.take_turns(a, b)
		self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']})
		self.assertEqual((self.pushed(1003)[2]['Wins'], self.pushed(1003)[2]['Losses']), (0, 1))
		self.assertEqual((self.pushed(1004)[2]['Wins'], self.pushed(1004)[2]['Losses']), (1, 0))


	def test_account_lookup_outside_lock(self):
		'''A slow account lookup holds up only the request that made it, never the rooms of other players.'''

		free = []
		def session(_token):
			t = threading.Thread(target=lambda: free.append(server.ROOMS_LOCK.acquire(timeout=1) and (server.ROOMS_LOCK.release() or True)))
			t.start()
			t.join()
		with mock.patch.object(arcade, 'session', side_effect=session):
			self.call('/create_room', {'name': 'X'}, 'tok-a')
			self.call('/join_room', {'room_id': 'zzzz', 'name': 'X'}, 'tok-a')
			self.call('/auth/active_rooms', auth_token='tok-a')
			self.call('/auth/style', {'style': 'mint'}, 'tok-a')
		self.assertEqual(free, [True] * 4)


	def test_game_end_push_and_sync(self):
		'''Mirror rows appear on first use, game end pushes stats, and renames and deletes are applied.'''

		a, _ = self.call('/create_room', {'name': 'X'}, 'tok-a')
		self.assertEqual(self.user_row(1001)['password_hash'], '')
		with storage.db_connect() as c:
			self.assertIsNotNone(c.execute('SELECT * FROM user_stats WHERE user_id=1001').fetchone())
		b, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'Y'}, 'tok-b')
		s, _ = self.call(f'/state?room_id={a["room_id"]}', player_token=b["player_token"])
		self.assertEqual((s['user_ids'], s['names']), ([1001, 1002], ['arcadeann', 'arcadebob']))
		self.take_turns(a, b)
		self.call('/forfeit', {'room_id': a['room_id'], 'player_token': a['player_token']})
		pushed = self.pushed(1002)
		self.assertEqual((pushed[1], pushed[2]['Games'], pushed[2]['Wins'], pushed[2]['Losses']), (1, 1, 1, 0))
		wait_called(arcade.event)
		arcade.event.assert_called_once_with(1002, 'win', 'won a Scrabble game with 0 points')
		storage.meta_set('top_play_classic', {'words': ['QI'], 'player': 'arcadebob', 'user_id': 1002, 'score': 11, 'room_id': 'x', 'at': 0})
		with mock.patch.object(arcade, 'changes', return_value={'now': 50.0, 'changed': [{'user_id': 1002, 'username': 'arcadeann'}, {'user_id': 1001, 'username': 'annie'}], 'deleted': []}):
			self.assertEqual(auth.arcade_sync(0), 50.0)
		self.assertEqual((self.user_row(1001)['username'], self.user_row(1002)['username']), ('annie', 'arcadeann'))
		top = self.call('/leaderboard')[0]['classic']['top_play']
		self.assertEqual((top['player'], top['user_id']), ('arcadeann', 1002))
		with storage.db_connect() as c:
			c.execute("INSERT OR REPLACE INTO user_progress VALUES(1002, 500, 'classic', '{}')")
			c.execute("INSERT INTO user_ai_words VALUES(1002, 'QI')")
			c.commit()
		with mock.patch.object(arcade, 'changes', return_value={'now': 60.0, 'changed': [], 'deleted': [1002]}):
			auth.arcade_sync(50.0)
		self.assertIsNone(self.user_row(1002))
		with storage.db_connect() as c:
			for table in ('user_stats', 'user_progress', 'user_ai_words'):
				self.assertIsNone(c.execute(f'SELECT * FROM {table} WHERE user_id=1002').fetchone(), table)
		self.assertIsNone(self.call('/leaderboard')[0]['classic']['top_play'])


	def test_play_record_event(self):
		'''A play of 80+ points by an account posts one record event, smaller plays and guests post none.'''

		storage.record_play_metrics(['ZA'], 'arcadeann', 79, 'x', 'random', user_id=1001)
		storage.record_play_metrics(['QUIXOTIC', 'XI'], 'guest', 120, 'x', 'random')
		storage.record_play_metrics(['XI', 'QUIXOTIC'], 'arcadeann', 120, 'x', 'random', user_id=1001)
		wait_called(arcade.event)
		time.sleep(0.1)
		arcade.event.assert_called_once_with(1001, 'record', 'played QUIXOTIC for 120 points')


	def test_player_ip_and_domain(self):
		'''Login and signup forward the player's IP from X-Forwarded-For, a 429 passes through, and the arcade URL follows the request host.'''

		xff = {'X-Forwarded-For': '203.0.113.7'}
		with mock.patch.object(server.app.wsgi_app, 'x_for', 1):
			with mock.patch.object(arcade, 'login', return_value={'token': 'tok-a', 'user_id': 1001, 'username': 'arcadeann'}) as login:
				self.client.post('/auth/login', json={'username': 'arcadeann', 'password': 'pw123456'}, headers=xff)
				login.assert_called_once_with('arcadeann', 'pw123456', '203.0.113.7')
			with mock.patch.object(arcade, 'signup', return_value={'token': 'tok-a', 'user_id': 1001, 'username': 'arcadeann'}) as signup:
				self.client.post('/auth/signup', json={'username': 'arcadeann', 'password': 'pw123456', 'captcha_id': 'c1', 'captcha_answer': 'ABCDE'}, headers=xff)
				signup.assert_called_once_with('arcadeann', 'pw123456', 'c1', 'ABCDE', '203.0.113.7')
		with mock.patch.object(arcade, 'login', side_effect=arcade.ArcadeError('too many failed logins, try again later', 429)):
			self.assertEqual(self.call('/auth/login', {'username': 'x', 'password': 'y'}), ({'error': 'too many failed logins, try again later'}, 429))
		with mock.patch.object(arcade, 'signup', side_effect=arcade.ArcadeError('too many new accounts, try again later', 429)):
			self.assertEqual(self.call('/auth/signup', {'username': 'x', 'password': 'y', 'captcha_id': 'c1', 'captcha_answer': 'A'})[1], 429)
		for host, url in (('scrabble.supernets.org', 'https://arcade.supernets.org'), ('scrabble.acid.vegas', 'https://arcade.acid.vegas')):
			self.assertIn(f'data-arcade-public-url="{url}"', self.client.get('/', base_url=f'https://{host}').get_data(as_text=True))


	def test_presence(self):
		'''Presence reports the signed in players with an event stream open, and an empty list when there are none.'''

		a, _ = self.call('/create_room', {'name': 'X'}, 'tok-a')
		g, _ = self.call('/join_room', {'room_id': a['room_id'], 'name': 'GUEST'})
		with mock.patch.object(arcade, 'presence') as presence:
			server.report_presence()
			presence.assert_called_with([])
			streams = [self.client.get(f'/events?room_id={a["room_id"]}', headers={'X-Player-Token': t}, buffered=False) for t in (a['player_token'], g['player_token'])]
			server.report_presence()
			presence.assert_called_with([1001])
			for r in streams:
				next(r.response)
				r.close()
			server.report_presence()
			presence.assert_called_with([])


	def test_sso_cookies(self):
		'''Login sets the shared cookie, /auth/sso swaps it for a session, logout clears it and /auth/me shares an existing session.'''

		with mock.patch.object(arcade, 'login', return_value={'token': 'tok-a', 'user_id': 1001, 'username': 'arcadeann'}):
			resp = self.client.post('/auth/login', json={'username': 'arcadeann', 'password': 'pw123456'})
		self.assertTrue(any(c.startswith(f'{arcade.COOKIE}=tok-a;') for c in resp.headers.getlist('Set-Cookie')))
		with mock.patch.object(arcade, 'sso', side_effect=lambda t: {'token': 'tok-new', 'user_id': 1001, 'username': 'arcadeann'} if t == 'tok-a' else None) as sso:
			data = self.client.get('/auth/sso').get_json()
			self.assertEqual(data, {'auth_token': 'tok-new', 'username': 'arcadeann', 'user_id': 1001})
			sso.assert_called_with('tok-a')
			self.client.delete_cookie(arcade.COOKIE)
			resp = self.client.get('/auth/sso')
			self.assertEqual(resp.status_code, 401)
			self.assertTrue(any(c.startswith(f'{arcade.COOKIE}=;') for c in resp.headers.getlist('Set-Cookie')))
		resp = self.client.get('/auth/me', headers={'X-Auth-Token': 'tok-a'})
		self.assertEqual(resp.get_json()['user']['username'], 'arcadeann')
		self.assertTrue(any(c.startswith(f'{arcade.COOKIE}=tok-a;') for c in resp.headers.getlist('Set-Cookie')))
		resp = self.client.get('/auth/me', headers={'X-Auth-Token': 'tok-a'})
		self.assertEqual(resp.headers.getlist('Set-Cookie'), [])
		with mock.patch.object(arcade, 'logout') as logout:
			resp = self.client.post('/auth/logout', json={'auth_token': 'tok-a'})
			logout.assert_called_once_with('tok-a')
		self.assertTrue(any(c.startswith(f'{arcade.COOKIE}=;') for c in resp.headers.getlist('Set-Cookie')))
		with mock.patch.object(arcade, 'sso', side_effect=arcade.ArcadeDown('refused')):
			self.client.set_cookie(arcade.COOKIE, 'tok-a')
			self.assertEqual(self.client.get('/auth/sso').status_code, 503)



class TestProgress(unittest.TestCase):
	'''Levels, XP and tile style unlocks from games against the computer.'''

	def setUp(self):
		'''Create a test client.'''

		self.client = server.app.test_client()
		auth.ATTEMPTS.clear()


	def ended(self, uid: int, reason: str, scores: list, difficulty: int = 60, vs_computer: bool = True, plays: list = None, **room_kw) -> dict:
		'''Finish a 1-on-1 game for uid in seat 0, after recording plays [(placements, words, score)] for that seat.'''

		room = game.new_room(vs_computer=vs_computer, ai_difficulty=difficulty, **room_kw)
		room.update({'_rid': 'prog', 'user_ids': [uid] + [None] * (room['game']['max_players'] - 1)})
		g = room['game']
		for placements, word_list, score in plays or []:
			g['scores'][0] += score
			progress.note_play(g, 0, placements, word_list, score, True)
		g.update({'scores': scores, 'moves': [9, 9]})
		game.finalize_game(room, reason)
		return room


	def test_levels_and_xp(self):
		'''Level N needs 100 * N^1.6 XP, and XP scales with difficulty, winning and bonuses.'''

		self.assertEqual((progress.level_for(0), progress.level_for(302), progress.level_for(303)), (1, 1, 2))
		self.assertEqual(progress.level_for(progress.xp_for(100)), 100)
		base = {'stacker': False, 'raw_diff': 100, 'score': 400, 'won': True, 'bingos': 1, 'plays50': 2, 'sprint': True, 'random': False}
		self.assertEqual(progress.game_xp(base), round(50 * 2.0 * 2 + 25 + 20 + 5))
		self.assertEqual(progress.game_xp({**base, 'raw_diff': 1, 'won': False, 'bingos': 0, 'plays50': 0, 'sprint': False}), 5)


	def test_unlocks_and_streaks(self):
		'''A win unlocks its styles once, a forfeit gives no XP and ends streaks, and abandoned games and games with guests on an unknown IP count for nothing.'''

		bingo = ([{'row': 7, 'col': c, 'letter': ch, 'blank': False} for c, ch in enumerate('QUIZZED')], [('QUIZZED', [(7, c, ch, True) for c, ch in enumerate('QUIZZED')])], 120)
		room = self.ended(9101, 'tiles_out', [420, 300], plays=[bingo])
		res  = room['game']['progress']['0']
		self.assertGreater(res['xp'], 0)
		self.assertTrue({'mint', 'cardboard', 'marble', 'moss', 'storm', 'bubblegum', 'sticky-note', 'ember'} <= set(res['unlocked']))
		self.assertNotIn('granite', res['unlocked'])
		self.assertEqual(room['levels'][0], res['level'])
		view = progress.player_view(9101)
		self.assertEqual(view['xp'], res['total_xp'])
		self.assertEqual([s['name'] for s in view['styles'] if s['id'] == 'royal'], ['???'])
		self.assertEqual(next(s for s in view['styles'] if s['id'] == 'ruby')['progress'], [1, 3])
		res = self.ended(9101, 'tiles_out', [420, 300])['game']['progress']['0']
		self.assertNotIn('marble', res['unlocked'])
		self.assertEqual(next(s for s in progress.player_view(9101)['styles'] if s['id'] == 'ruby')['progress'], [2, 3])
		res = self.ended(9101, 'forfeit', [100, 300])['game']['progress']['0']
		self.assertEqual((res['xp'], res['unlocked']), (0, []))
		self.assertEqual(next(s for s in progress.player_view(9101)['styles'] if s['id'] == 'ruby')['progress'], [0, 3])
		for reason, kw in (('timeout', {}), ('tiles_out', {'vs_computer': False}), ('tiles_out', {'max_players': 3})):
			self.assertNotIn('progress', self.ended(9102, reason, [400, 100] + ([0] if kw.get('max_players') else []), **kw)['game'])
		self.assertEqual(progress.player_view(9102)['xp'], 0)


	def test_speed_styles(self):
		'''A Speed win against the computer unlocks the Speed styles, but not the ones for low scores or few turns that a 5-turn game makes easy.'''

		play = ([{'row': 7, 'col': 7 + i, 'letter': ch} for i, ch in enumerate('CAT')], [('CAT', [(7, 7 + i, ch, True) for i, ch in enumerate('CAT')])], 25)
		easy = {'velvet', 'static', 'void', 'cryo', 'snow-globe', 'glacier'}
		got  = set(self.ended(9103, 'turn_limit', [150, 140], difficulty=80, plays=[play], speed=True)['game']['progress']['0']['unlocked'])
		self.assertTrue({'neon-pink', 'neon-blue'} <= got)
		self.assertEqual(got & easy, set())
		self.assertTrue(easy <= set(self.ended(9104, 'tiles_out', [150, 140], difficulty=80, plays=[play])['game']['progress']['0']['unlocked']))


	def test_other_rules_skip_styles(self):
		'''Other board sizes count toward the lifetime counters but unlock no style for a single game, and a slower or longer Speed game does not count as one.'''

		play = ([{'row': 7, 'col': 7 + i, 'letter': ch} for i, ch in enumerate('CAT')], [('CAT', [(7, 7 + i, ch, True) for i, ch in enumerate('CAT')])], 125)
		got  = set(self.ended(9105, 'tiles_out', [700, 200], difficulty=80, plays=[play], size=21)['game']['progress']['0']['unlocked'])
		self.assertEqual(got & {'marble', 'granite', 'storm', 'black-hole', 'lava'}, set())
		self.assertTrue({'mint', 'cardboard'} <= got)
		for options in ({'turn_seconds': 120}, {'max_turns': 20}):
			self.assertNotIn('neon-pink', self.ended(9106, 'turn_limit', [150, 140], difficulty=80, plays=[play], speed=True, **options)['game']['progress']['0']['unlocked'])
		with mock.patch.object(storage, 'meta_set') as record:
			storage.record_play_metrics(['CAT'], 'X', 999, 'r', user_id=9105, standard=False)
			self.assertFalse(record.called)


	def test_style_routes(self):
		'''Locked styles are refused, an unlocked one shows in the rooms the player sits in, and Speed works against the computer.'''

		cap    = self.client.get('/auth/captcha').get_json()
		text   = auth.CAPTCHAS[cap['captcha_id']][0]
		tok    = self.client.post('/auth/signup', json={'username': 'stylist', 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': text}).get_json()['auth_token']
		hdr    = {'X-Auth-Token': tok}
		uid    = self.client.get('/auth/me', headers=hdr).get_json()['user']['user_id']
		a      = self.client.post('/create_room', json={'name': 'X', 'vs_computer': True, 'speed': True}, headers=hdr).get_json()
		s      = self.client.get(f'/state?room_id={a["room_id"]}', headers={'X-Player-Token': a["player_token"]}).get_json()
		self.assertTrue(s['speed_mode'] and s['turn_deadline'])
		self.assertEqual((s['styles'][0], s['levels'][0]), ('classic', 1))
		self.assertEqual(self.client.post('/auth/style', json={'style': 'mint'}, headers=hdr).status_code, 403)
		self.assertEqual(self.client.post('/auth/style', json={'style': 'nope'}, headers=hdr).status_code, 403)
		self.ended(uid, 'tiles_out', [300, 200])
		self.assertEqual(self.client.post('/auth/style', json={'style': 'mint'}, headers=hdr).status_code, 200)
		s = self.client.get(f'/state?room_id={a["room_id"]}', headers={'X-Player-Token': a["player_token"]}).get_json()
		self.assertEqual(s['styles'][0], 'mint')
		view = self.client.get('/auth/progress', headers=hdr).get_json()
		self.assertEqual((view['style'], view['total']), ('mint', 113))
		self.assertIn(uid, [r['user_id'] for r in self.client.get('/leaderboard').get_json()['top_levels']])

	def signed_up(self, name: str) -> dict:
		'''Create an account and return its request headers.'''

		cap = self.client.get('/auth/captcha').get_json()
		tok = self.client.post('/auth/signup', json={'username': name, 'password': 'hunter22x', 'captcha_id': cap['captcha_id'], 'captcha_answer': auth.CAPTCHAS[cap['captcha_id']][0]}).get_json()['auth_token']
		return {'X-Auth-Token': tok}


	def test_daily_puzzle(self):
		'''Everyone gets the same puzzle and one play, scored against the best play, which stays hidden until then.'''

		server.rooms.clear()
		hdr, other = self.signed_up('puzzler'), self.signed_up('puzzler2')
		self.assertEqual(self.client.post('/solo/daily', json={}).status_code, 401)
		self.assertEqual(self.client.post('/solo/nope', json={}, headers=hdr).status_code, 404)
		seat  = self.client.post('/solo/daily', json={}, headers=hdr).get_json()
		again = self.client.post('/solo/daily', json={}, headers=hdr).get_json()
		self.assertEqual(seat['room_id'], again['room_id'])
		rival = self.client.post('/solo/daily', json={}, headers=other).get_json()
		get   = lambda s: self.client.get(f'/state?room_id={s["room_id"]}', headers={'X-Player-Token': s['player_token']}).get_json()
		view  = get(seat)
		self.assertEqual((view['board'], view['rack']), (get(rival)['board'], get(rival)['rack']))
		self.assertEqual((view['solo'], view['max_players'], view['game_over'], view['no_moves']), ('daily', 1, False, False))
		self.assertNotIn('played', self.client.get('/solo/daily', headers=hdr).get_json())
		self.assertEqual(self.client.post('/watch_room', json={'room_id': seat['room_id'], 'name': 'W'}).status_code, 403)
		for path in ('/pass', '/swap', '/hint'):
			self.assertEqual(self.client.post(path, json={**seat, 'tiles': ['A']}).status_code, 403, path)
		best  = solo.puzzle(solo.today())['best']
		reply = self.client.post('/submit', json={**seat, 'placements': best['placements']})
		self.assertEqual((reply.status_code, reply.get_json()['score']), (200, best['score']))
		done  = get(seat)['final_summary']['solo']
		self.assertEqual((done['percent'], done['streak'], done['best']['words']), (100, 1, best['words']))
		self.assertEqual(self.client.post('/rematch', json=seat).status_code, 403)
		self.assertEqual(self.client.post('/solo/daily', json={}, headers=hdr).status_code, 409)
		board = self.client.get('/solo/daily', headers=other).get_json()
		self.assertEqual((board['top'][0]['player'], board['top'][0]['percent'], board['count'], board['streak']), ('puzzler', 100, 1, 0))
		self.assertNotIn('played', board)
		stats = self.client.get('/auth/stats', headers=hdr).get_json()
		self.assertEqual((stats['games_played'], stats['total_plays']), (0, 0))


	def test_hints(self):
		'''A hint costs a token and shows where the best play goes. The token comes back when there is no play or the search fails.'''

		server.rooms.clear()
		hdr     = self.signed_up('hinter')
		seat    = self.client.post('/create_room', json={'name': 'X'}, headers=hdr).get_json()
		self.client.post('/join_room', json={'room_id': seat['room_id'], 'name': 'Y'})
		ask     = lambda: self.client.post('/hint', json=seat)
		g   = server.rooms[seat['room_id']]['game']
		uid = server.rooms[seat['room_id']]['user_ids'][0]
		g['racks'][0] = list('CATSERO')
		def tokens(n: int = None) -> int:
			with storage.db_connect() as c:
				if n is not None:
					c.execute('UPDATE user_stats SET hint_tokens=? WHERE user_id=?', (n, uid))
			return storage.get_hint_tokens(uid)
		self.assertEqual(ask().get_json(), {'error': 'No hint tokens available'})
		tokens(2)
		reply = ask().get_json()
		self.assertEqual((reply['tokens_remaining'], tokens(), g['track'][0]['hints']), (1, 1, 1))
		best = max(move_gen.generate_moves(g['board'], g['racks'][0], g['bonus_board'], g['blanks'], TRIE, words.DICTIONARY, first_move=True), key=lambda m: m['score'])
		self.assertEqual(len(reply['cells']), len(best['placements']))
		with mock.patch.object(search, 'pick', side_effect=search.SearchFailed('no')):
			self.assertEqual(ask().status_code, 503)
		self.assertEqual((tokens(), g['track'][0]['hints']), (1, 1))
		g['racks'][0] = list('QQQQQQQ')
		self.assertTrue(ask().get_json()['refunded'])
		self.assertEqual((tokens(), g['track'][0]['hints']), (1, 1))
		g['first_move'] = False
		g['board'][7][7:10] = 'CAT'
		self.assertTrue(self.client.get(f'/state?room_id={seat["room_id"]}', headers={'X-Player-Token': seat['player_token']}).get_json()['no_moves'])
		with mock.patch.object(search, 'pick') as pick:
			self.assertTrue(ask().get_json()['refunded'])
			pick.assert_not_called()


	def test_score_attack(self):
		'''Two passes in a row end a run, guests are not ranked, and only a higher score replaces a player's best.'''

		server.rooms.clear()
		hdr = self.signed_up('attacker')
		self.assertEqual(self.client.post('/solo/attack', json={'name': 'ATTACKER'}).status_code, 409)
		for who, score, best in (({}, 900, None), (hdr, 300, 300), (hdr, 200, 300), (hdr, 400, 400)):
			seat = self.client.post('/solo/attack', json={'name': 'GUESTX'}, headers=who).get_json()
			room = server.rooms[seat['room_id']]
			room['game']['scores'][0] = score
			for _ in range(2):
				self.assertEqual(self.client.post('/pass', json=seat).status_code, 200)
			self.assertEqual((room['game']['final_summary']['reason'], room['game']['final_summary']['solo']['best']), ('passes', best))
		view = self.client.get('/solo/attack', headers=hdr).get_json()
		self.assertEqual(([(r['player'], r['score']) for r in view['week']], view['week'], view['best']), ([('attacker', 400)], view['all'], 400))
		self.assertEqual(self.client.post('/rematch', json=seat).status_code, 200)
		self.assertEqual((server.rooms[seat['room_id']]['game']['solo'], len(server.rooms[seat['room_id']]['game']['bag'])), ('attack', 93))


	def human_game(self, uids: list, ips: list, plays: int = 4, reason: str = 'tiles_out', **game_kw) -> list:
		'''Finish a game between two people after so many plays each. Returns the XP each seat earned, None when it did not count.'''

		room = game.new_room()
		room.update({'_rid': 'prog', 'user_ids': uids, 'seat_ips': ips})
		g = room['game']
		for slot in (0, 1):
			for _ in range(plays):
				g['scores'][slot] += 20 + slot
				progress.note_play(g, slot, [{'row': 7, 'col': 7, 'letter': 'A'}], [('AA', [(7, 7, 'A', True)])], 20 + slot, True)
		g['moves'] = [plays, plays]
		g.update(game_kw)
		game.finalize_game(room, reason)
		return [(g.get('progress', {}).get(str(slot)) or {}).get('xp') for slot in (0, 1)]


	def test_human_games(self):
		'''Games between people pay XP, except on one IP, past 3 a day with the same person, when too short, or for whoever quit.'''

		self.assertEqual(self.human_game([9201, 9202], ['1.1.1.1', '1.1.1.1']), [None, None])
		self.assertEqual(self.human_game([9201, 9202], ['1.1.1.1', '2.2.2.2'], plays=3), [None, None])
		for _ in range(3):
			a, b = self.human_game([9201, 9202], ['1.1.1.1', '2.2.2.2'])
			self.assertTrue(0 < a < b)
		self.assertEqual(self.human_game([9201, 9202], ['1.1.1.1', '2.2.2.2']), [None, None])
		self.assertEqual(self.human_game([9201, None], ['1.1.1.1', '2.2.2.2']), [None, None]) # signing out does not reset the limit
		a, b = self.human_game([9203, 9202], ['3.3.3.3', '2.2.2.2'], reason='forfeit', forfeited_slots=[1])
		self.assertTrue(a and b is None)
		view = progress.player_view(9202)
		self.assertEqual(next(t for t in view['titles'] if t['id'] == 'rival')['progress'], [3, 5])


	def test_bluffs_count_nothing(self):
		'''An invalid play leaves no trace in the unlock tracking.'''

		room = game.new_room()
		progress.note_play(room['game'], 0, [{'row': 7, 'col': 7, 'letter': 'Z'}], [('ZZZ', [(7, 7, 'Z', True)])], 90, False)
		self.assertEqual(progress.track(room['game'], 0), {})


	def test_looks(self):
		'''Only unlocked themes, titles and up to 3 badges can be picked.'''

		with storage.db_connect() as c:
			c.execute('INSERT INTO user_progress(user_id, xp, data) VALUES(9301, ?, ?)', (progress.xp_for(6), '{"words": 1000, "bingos": 10}'))
			c.commit()
		for kind, value, ok in (('theme', 'forest', True), ('theme', 'gold', False), ('theme', ['forest'], False), ('title', 'novice', True), ('title', 'champion', False),
			('badges', ['words-bronze', 'words-silver', 'bingos-bronze'], True), ('badges', ['words-gold'], False), ('badges', ['words-bronze'] * 4, False), ('badges', 'words-bronze', False)):
			self.assertEqual(progress.set_look(9301, kind, value), ok, (kind, value))
		self.assertEqual(progress.theme_of(9301), 'forest')
		view = progress.public_view(9301)
		self.assertEqual((view['level'], view['title'], len(view['badges'])), (6, 'Novice', 3))
		self.assertTrue(progress.set_look(9301, 'title', None))
		self.assertIsNone(progress.public_view(9301)['title'])



if __name__ == '__main__':
	unittest.main()
