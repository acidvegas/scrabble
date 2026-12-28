# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# move_gen.py

"""Scrabble move generator (trie + anchor search)."""

import time
from typing import Iterable

LETTER_VALUES = {
	'A':1,'B':3,'C':3,'D':2,'E':1,'F':4,'G':2,'H':4,'I':1,'J':8,
	'K':5,'L':1,'M':3,'N':1,'O':1,'P':3,'Q':10,'R':1,'S':1,'T':1,
	'U':1,'V':4,'W':4,'X':8,'Y':4,'Z':10,'_':0,
}

ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
SEARCH_SECONDS = 30.0 # longest a full move search runs (horizontal gets the first half); it keeps the moves found so far. Two blanks take a few seconds, so only a runaway search gets here


class _OutOfTime(Exception):
	"""Raised inside the search once its time is up."""


class TrieNode:
	__slots__ = ('children', 'is_word')

	def __init__(self):
		self.children = {}
		self.is_word = False


def build_trie(words: Iterable[str]) -> TrieNode:
	root = TrieNode()
	for w in words:
		node = root
		for ch in w.upper():
			if ch not in ALPHA:
				node = None
				break
			child = node.children.get(ch)
			if child is None:
				child = TrieNode()
				node.children[ch] = child
			node = child
		if node is not None:
			node.is_word = True
	return root


def _read_existing_word(board, r, c, dr, dc):
	"""Read a contiguous letter sequence from (r,c) extending in (dr,dc)."""
	letters = []
	rr, cc = r, c
	size = len(board)
	while 0 <= rr < size and 0 <= cc < size and board[rr][cc]:
		letters.append(board[rr][cc])
		rr += dr
		cc += dc
	return letters


def _compute_cross_checks(board, dictionary_set, horizontal):
	"""For each empty cell, compute set of letters that form a valid cross-word.

	For horizontal play, cross-words are vertical (and vice versa).
	Returns dict[(r,c)] -> allowed_set. Cells with no existing tile neighbors in
	the cross direction allow the full alphabet.
	"""
	cross = {}
	size = len(board)
	if horizontal:
		cross_dr, cross_dc = -1, 0
		other_dr, other_dc = 1, 0
	else:
		cross_dr, cross_dc = 0, -1
		other_dr, other_dc = 0, 1
	for r in range(size):
		for c in range(size):
			if board[r][c]:
				continue
			top = _read_existing_word(board, r + cross_dr, c + cross_dc, cross_dr, cross_dc)
			top.reverse()
			bottom = _read_existing_word(board, r + other_dr, c + other_dc, other_dr, other_dc)
			if not top and not bottom:
				cross[(r, c)] = set(ALPHA)
				continue
			allowed = set()
			top_s = ''.join(top)
			bottom_s = ''.join(bottom)
			for ch in ALPHA:
				if (top_s + ch + bottom_s) in dictionary_set:
					allowed.add(ch)
			cross[(r, c)] = allowed
	return cross


def _find_anchors(board, bonus_board, first_move):
	"""Anchors are empty cells from which the move-search may begin.

	A play is legal if it either (a) connects to an existing tile, or (b) covers
	an unused star square. So anchors include every empty cell that is adjacent
	to an existing tile PLUS every empty star ('ST') cell. On the first move,
	only the star squares qualify (there are no existing tiles yet).
	"""
	star_cells = []
	size = len(board)
	if bonus_board:
		for r in range(size):
			row = bonus_board[r]
			for c in range(size):
				if row[c] == 'ST' and not board[r][c]:
					star_cells.append((r, c))
	if first_move:
		return star_cells if star_cells else [(size // 2, size // 2)]
	seen = set()
	anchors = []
	for r in range(size):
		for c in range(size):
			if board[r][c]:
				continue
			for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
				nr, nc = r + dr, c + dc
				if 0 <= nr < size and 0 <= nc < size and board[nr][nc]:
					anchors.append((r, c))
					seen.add((r, c))
					break
	for sc in star_cells:
		if sc not in seen:
			anchors.append(sc)
	return anchors


def score_word(cells, new_blanks, blanks_board, bonus_board):
	"""Score one word. cells is a list of (r, c, letter, is_new); new_blanks holds the (r, c) of newly placed blanks."""
	word_mult = 1
	word_score = 0
	for r, c, letter, is_new in cells:
		is_blank = (r, c) in new_blanks if is_new else blanks_board[r][c]
		letter_val = 0 if is_blank else LETTER_VALUES.get(letter, 0)
		mult = 1
		if is_new:
			b = bonus_board[r][c]
			if b == 'ZL':
				letter_val = 0
			elif b == 'DL':
				mult = 2
			elif b == 'TL':
				mult = 3
			elif b in ('DW', 'ST'):
				word_mult *= 2
			elif b == 'TW':
				word_mult *= 3
		word_score += letter_val * mult
	return word_score * word_mult


def score_words(words, new_blanks, blanks_board, bonus_board, tiles_placed):
	"""Score every word from one play, plus the 50 point bonus for using all 7 tiles."""
	total = sum(score_word(cells, new_blanks, blanks_board, bonus_board) for _word, cells in words)
	if tiles_placed == 7:
		total += 50
	return total


def extract_words(board_after, placements, horizontal):
	"""After applying placements to a board, extract the main word + cross-words.
	placements only needs (row, col) at the front of each entry.
	Returns list of (word_string, [(r,c,letter,is_new), ...])."""
	placement_set = {(p[0], p[1]) for p in placements}
	out = []
	last = len(board_after) - 1

	if horizontal:
		r = placements[0][0]
		c_min = min(p[1] for p in placements)
		c_max = max(p[1] for p in placements)
		cc = c_min
		while cc > 0 and board_after[r][cc - 1]:
			cc -= 1
		end = c_max
		while end < last and board_after[r][end + 1]:
			end += 1
		cells = []
		word = []
		for c in range(cc, end + 1):
			letter = board_after[r][c]
			cells.append((r, c, letter, (r, c) in placement_set))
			word.append(letter)
		if len(word) >= 2:
			out.append((''.join(word), cells))
		for p in placements:
			r2, c2 = p[0], p[1]
			rr = r2
			while rr > 0 and board_after[rr - 1][c2]:
				rr -= 1
			end_r = r2
			while end_r < last and board_after[end_r + 1][c2]:
				end_r += 1
			if end_r > rr:
				cells2 = []
				word2 = []
				for ri in range(rr, end_r + 1):
					letter = board_after[ri][c2]
					cells2.append((ri, c2, letter, (ri, c2) in placement_set))
					word2.append(letter)
				out.append((''.join(word2), cells2))
	else:
		c = placements[0][1]
		r_min = min(p[0] for p in placements)
		r_max = max(p[0] for p in placements)
		rr = r_min
		while rr > 0 and board_after[rr - 1][c]:
			rr -= 1
		end = r_max
		while end < last and board_after[end + 1][c]:
			end += 1
		cells = []
		word = []
		for r in range(rr, end + 1):
			letter = board_after[r][c]
			cells.append((r, c, letter, (r, c) in placement_set))
			word.append(letter)
		if len(word) >= 2:
			out.append((''.join(word), cells))
		for p in placements:
			r2, c2 = p[0], p[1]
			cc = c2
			while cc > 0 and board_after[r2][cc - 1]:
				cc -= 1
			end_c = c2
			while end_c < last and board_after[r2][end_c + 1]:
				end_c += 1
			if end_c > cc:
				cells2 = []
				word2 = []
				for ci in range(cc, end_c + 1):
					letter = board_after[r2][ci]
					cells2.append((r2, ci, letter, (r2, ci) in placement_set))
					word2.append(letter)
				out.append((''.join(word2), cells2))
	return out


def _walk_plays(board, tiles, bonus_board, trie, dictionary_set, first_move, horizontal, found, every=False, deadline=float('inf')):
	"""Call found(placements) for each legal play in one direction, until it returns True. Returns whether it did.

	Walks the trie once per starting cell and skips starts that can't reach an anchor. The board holds the
	placed letters during each call. placements are (r, c, letter, blank). With every, a blank is also tried as
	the letters still in hand, which only matters for scores.
	"""
	size = len(board)
	dr, dc = (0, 1) if horizontal else (1, 0)
	left = {letter: tiles.count(letter) for letter in set(tiles)}
	anchors = set(_find_anchors(board, bonus_board, first_move))
	cross = _compute_cross_checks(board, dictionary_set, horizontal)
	allowed = {cell: letters if left.get('_') else letters & left.keys() for cell, letters in cross.items() if bonus_board[cell[0]][cell[1]] != 'XX'}
	placed = []

	def walk(r, c, node, anchored):
		if time.monotonic() > deadline:
			raise _OutOfTime
		on_board = r < size and c < size
		if on_board and board[r][c]:
			child = node.children.get(board[r][c])
			return child is not None and walk(r + dr, c + dc, child, anchored)
		if anchored and node.is_word and found(placed):
			return True
		if not on_board or len(placed) == 7 or (r, c) not in allowed:
			return False
		anchored = anchored or (r, c) in anchors
		letters = allowed[r, c]
		for letter, child in node.children.items():
			if letter not in letters:
				continue
			for tile in (letter, '_'):
				if not left.get(tile):
					continue
				left[tile] -= 1
				board[r][c] = letter
				placed.append((r, c, letter, tile == '_'))
				stop = walk(r + dr, c + dc, child, anchored)
				placed.pop()
				board[r][c] = ''
				left[tile] += 1
				if stop:
					return True
				if not every:
					break
		return False

	starts = []
	for r in range(size):
		for c in range(size):
			if r - dr >= 0 and c - dc >= 0 and board[r - dr][c - dc]:
				continue
			rr, cc, gap = r, c, 0
			while rr < size and cc < size and gap < 7 and (board[rr][cc] or allowed.get((rr, cc))):
				if (rr, cc) in anchors:
					starts.append((gap, r, c))
					break
				gap += not board[rr][cc]
				rr, cc = rr + dr, cc + dc
	return any(walk(r, c, trie, False) for _gap, r, c in sorted(starts))


def generate_moves(board, rack, bonus_board, blanks_board, trie, dictionary_set, first_move=False):
	"""Generate every legal move for the given rack on the given board.

	Returns a list of dicts with keys: placements, score, words, horizontal.
	Stops after SEARCH_SECONDS and returns what it found.
	"""
	moves = []
	start = time.monotonic()
	for horizontal, deadline in ((True, start + SEARCH_SECONDS / 2), (False, start + SEARCH_SECONDS)):
		filled = [list(row) for row in board]

		def record(placed):
			words = extract_words(filled, placed, horizontal)
			moves.append({
				'placements': [{'row': r, 'col': c, 'letter': letter, 'blank': blank} for r, c, letter, blank in placed],
				'score': score_words(words, {(r, c) for r, c, _letter, blank in placed if blank}, blanks_board, bonus_board, len(placed)),
				'words': [w for w, _cells in words],
				'horizontal': horizontal,
			})
		try:
			_walk_plays(filled, rack, bonus_board, trie, dictionary_set, first_move, horizontal, record, every=True, deadline=deadline)
		except _OutOfTime:
			pass
	return moves


def tiles_can_play(board, tiles, bonus_board, trie, dictionary_set, first_move=False):
	"""True if some rack of up to 7 of these tiles has a legal play."""
	board = [list(row) for row in board]
	return any(_walk_plays(board, tiles, bonus_board, trie, dictionary_set, first_move, horizontal, lambda _placed: True) for horizontal in (True, False))


def pick_stacker_move(moves):
	"""Choose the move that forms the most words in one play; tiebreak on score.

	This makes the AI prefer plays that create many simultaneous cross-words
	over plays that just score high, congesting the board with connections.
	"""
	if not moves:
		return None
	return max(moves, key=lambda m: (len(m.get('words', [])), m.get('score', 0)))


def pick_move_by_difficulty(moves, difficulty, rng=None):
	"""Pick a move from a list according to difficulty 1-100.
	100 = always best, 1 = near-worst. Returns None if no moves."""
	import random as _r
	if not moves:
		return None
	rng = rng or _r
	moves_sorted = sorted(moves, key=lambda m: -m['score'])
	n = len(moves_sorted)
	if difficulty >= 100:
		return moves_sorted[0]
	if n == 1:
		return moves_sorted[0]
	# Map difficulty 1..99 to a target rank in [0..n-1]; higher difficulty -> lower rank
	# Use a soft window around the target rank for some variation
	frac = (100 - difficulty) / 99.0  # 0..1
	target = int(round(frac * (n - 1)))
	window = max(1, n // 20)
	low = max(0, target - window)
	high = min(n - 1, target + window)
	return moves_sorted[rng.randint(low, high)]
