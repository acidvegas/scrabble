# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# boards.py

import collections
import math
import random


TILE_DISTRIBUTION = {
	'A':9,'B':2,'C':2,'D':4,'E':12,'F':2,'G':3,'H':2,'I':9,'J':1,
	'K':1,'L':4,'M':2,'N':6,'O':8,'P':2,'Q':1,'R':6,'S':4,'T':6,
	'U':4,'V':2,'W':2,'X':1,'Y':2,'Z':1,'_':2,
}
QUICK_TILES = {
	'A':5,'B':1,'C':1,'D':2,'E':6,'F':1,'G':1,'H':1,'I':4,'J':1,
	'K':1,'L':2,'M':1,'N':3,'O':4,'P':1,'Q':1,'R':3,'S':2,'T':3,
	'U':2,'V':1,'W':1,'X':1,'Y':1,'Z':1,'_':2,
}
TILE_SETS = {11: QUICK_TILES, 15: TILE_DISTRIBUTION, 21: {letter: 2 * count for letter, count in TILE_DISTRIBUTION.items()}}
BONUS_BOARD = [
	['TW','','','DL','','','','TW','','','','DL','','','TW'],
	['','DW','','','','TL','','','','TL','','','','DW',''],
	['','','DW','','','','DL','','DL','','','','DW','',''],
	['DL','','','DW','','','','DL','','','','DW','','','DL'],
	['','','','','DW','','','','','','DW','','','',''],
	['','TL','','','','TL','','','','TL','','','','TL',''],
	['','','DL','','','','DL','','DL','','','','DL','',''],
	['TW','','','DL','','','','ST','','','','DL','','','TW'],
	['','','DL','','','','DL','','DL','','','','DL','',''],
	['','TL','','','','TL','','','','TL','','','','TL',''],
	['','','','','DW','','','','','','DW','','','',''],
	['DL','','','DW','','','','DL','','','','DW','','','DL'],
	['','','DW','','','','DL','','DL','','','','DW','',''],
	['','DW','','','','TL','','','','TL','','','','DW',''],
	['TW','','','DL','','','','TW','','','','DL','','','TW'],
]
QUICK_CORNER = [ # top left quarter of the 11x11 board, center included
	['TW','','','DL','',''],
	['','DW','','','','TL'],
	['','','DW','','DL',''],
	['DL','','','TL','',''],
	['','','DL','','DL',''],
	['','TL','','','','ST'],
]
LARGE_EDGE = [ # left half of the 3 rows the 21x21 board adds around the 15x15 one
	['TW','','','DL','','','','DL','','','DL'],
	['','DW','','','','TL','','','','TL',''],
	['','','DW','','','','DL','','','','DL'],
]


def mirror(corner):
	"""Unfold the top left quarter of a board, center row and column included, into the whole board."""
	rows = [row + row[-2::-1] for row in corner]
	return rows + [row[:] for row in rows[-2::-1]]


BOARD_SIZE = 15
CLASSIC_BOARDS = {
	11: mirror(QUICK_CORNER),
	15: BONUS_BOARD,
	21: mirror([[LARGE_EDGE[min(r, c)][max(r, c)] if min(r, c) < 3 else BONUS_BOARD[r - 3][c - 3] for c in range(11)] for r in range(11)]),
}


def fourfold(r, c, n):
	return {(r, c), (r, n - 1 - c), (n - 1 - r, c), (n - 1 - r, n - 1 - c)}


def eightfold(r, c, n):
	return fourfold(r, c, n) | fourfold(c, r, n)


def in_bounds(rc, n):
	r, c = rc
	return 0 <= r < n and 0 <= c < n


def safe_zone(n):
	"""The 3x3 center, never blocked."""
	mid = n // 2
	return {(r, c) for r in range(mid - 1, mid + 2) for c in range(mid - 1, mid + 2)}


def dead_diamond(n):
	mid = n // 2
	k = random.randint(3, mid - 1)
	return {(r, c) for r in range(n) for c in range(n) if abs(r - mid) + abs(c - mid) == k} - safe_zone(n)


def dead_x_cross(n):
	w = random.randint(0, 1)
	return {(r, c) for r in range(n) for c in range(n)
			if abs(r - c) <= w or abs(r + c - n + 1) <= w} - safe_zone(n)


def dead_plus_cross(n):
	mid = n // 2
	w = random.randint(0, 1)
	return {(r, c) for r in range(n) for c in range(n)
			if abs(r - mid) <= w or abs(c - mid) <= w} - safe_zone(n)


def dead_box_frame(n):
	mid = n // 2
	k = random.randint(3, mid - 1)
	return {(r, c) for r in range(n) for c in range(n)
			if max(abs(r - mid), abs(c - mid)) == k} - safe_zone(n)


def dead_corner_cuts(n):
	size = random.randint(2, 4)
	cells = set()
	for r in range(size):
		for c in range(size):
			if r + c < size:
				for tr, tc in fourfold(r, c, n):
					cells.add((tr, tc))
	return cells - safe_zone(n)


def dead_random_clusters(n):
	cells = set()
	safe = safe_zone(n)
	for _ in range(random.randint(2, 5)):
		start = None
		for _ in range(30):
			cand = (random.randrange(n), random.randrange(n))
			if cand not in safe and cand not in cells:
				start = cand
				break
		if not start:
			continue
		cluster = [start]
		cells.add(start)
		target = random.randint(2, 7)
		while len(cluster) < target:
			nr, nc = cluster[-1]
			stepped = False
			for _ in range(8):
				dr, dc = random.choice([(-1, 0), (1, 0), (0, -1), (0, 1)])
				tr, tc = nr + dr, nc + dc
				if in_bounds((tr, tc), n) and (tr, tc) not in cells and (tr, tc) not in safe:
					cluster.append((tr, tc))
					cells.add((tr, tc))
					stepped = True
					break
			if not stepped:
				break
	return cells


def dead_symmetric_random(n):
	cells = set()
	for _ in range(random.randint(3, 8)):
		r, c = random.randint(0, n // 2), random.randint(0, n // 2)
		cells |= eightfold(r, c, n)
	return cells - safe_zone(n)


def dead_sparse_dots(n):
	cells = set()
	for _ in range(random.randint(4, 9)):
		r, c = random.randrange(n // 2), random.randrange(n // 2)
		cells |= fourfold(r, c, n)
	return cells - safe_zone(n)


def dead_rings(n):
	mid = n // 2
	cells = set()
	for _ in range(random.randint(1, 3)):
		k = random.randint(2, mid - 1)
		for r in range(n):
			for c in range(n):
				if abs(r - mid) + abs(c - mid) == k:
					cells.add((r, c))
	return cells - safe_zone(n)


def dead_wave(n):
	freq = 0.4 + random.random() * 0.6
	phase = random.random() * math.tau
	threshold = 0.7 + random.random() * 0.2
	cells = set()
	for r in range(n):
		for c in range(n):
			if math.sin((r + c) * freq + phase) > threshold:
				cells.add((r, c))
	return cells - safe_zone(n)


def dead_checker_region(n):
	cx, cy = random.randint(2, n - 3), random.randint(2, n - 3)
	radius = random.randint(2, 4)
	cells = set()
	for r in range(max(0, cy - radius), min(n, cy + radius + 1)):
		for c in range(max(0, cx - radius), min(n, cx + radius + 1)):
			if (r + c) % 2 == 0:
				cells.add((r, c))
	return cells - safe_zone(n)


def dead_spiral(n):
	cells = set()
	safe = safe_zone(n)
	steps = random.randint(20, 60)
	r, c = random.choice([(0, 0), (0, n - 1), (n - 1, 0), (n - 1, n - 1)])
	direction = 0
	dirs = [(0, 1), (1, 0), (0, -1), (-1, 0)]
	step_size = 1
	side = 0
	for _ in range(steps):
		if in_bounds((r, c), n) and (r, c) not in safe:
			cells.add((r, c))
		dr, dc = dirs[direction]
		r += dr
		c += dc
		side += 1
		if side >= step_size:
			direction = (direction + 1) % 4
			side = 0
			if direction % 2 == 0:
				step_size += 1
	return cells


DEAD_GENERATORS = [
	dead_diamond, dead_x_cross, dead_plus_cross, dead_box_frame, dead_corner_cuts,
	dead_random_clusters, dead_symmetric_random, dead_sparse_dots, dead_rings,
	dead_wave, dead_checker_region, dead_spiral, lambda n: set(),
]


def find_components(playable):
	components = []
	visited = set()
	for cell in playable:
		if cell in visited:
			continue
		comp = set()
		stack = [cell]
		while stack:
			cur = stack.pop()
			if cur in comp:
				continue
			comp.add(cur)
			r, c = cur
			for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
				nb = (r + dr, c + dc)
				if nb in playable and nb not in comp:
					stack.append(nb)
		visited |= comp
		components.append(comp)
	return components


def ensure_connectivity(dead_cells, n):
	"""Unblock the shortest way from the biggest open area to every area cut off from it."""
	dead_cells = set(dead_cells)
	while True:
		components = find_components({(r, c) for r in range(n) for c in range(n)} - dead_cells)
		if len(components) <= 1:
			return dead_cells
		main = max(components, key=len)
		came_from = dict.fromkeys(main)
		queue = collections.deque(main)
		while queue:
			cell = queue.popleft()
			if cell not in main and cell not in dead_cells:
				break
			for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
				nb = (cell[0] + dr, cell[1] + dc)
				if in_bounds(nb, n) and nb not in came_from:
					came_from[nb] = cell
					queue.append(nb)
		while cell:
			dead_cells.discard(cell)
			cell = came_from[cell]


def add_random_stars(board, dead_cells):
	n = len(board)
	center = (n // 2, n // 2)
	if random.random() > 1.0 / 3.0:
		return
	extra = random.randint(1, 2)
	candidates = [(r, c) for r in range(n) for c in range(n)
				  if (r, c) not in dead_cells and board[r][c] in ('', 'DL', 'DW', 'TL', 'TW')]
	random.shuffle(candidates)
	placed = []
	for r, c in candidates:
		if len(placed) >= extra:
			break
		if (r, c) == center:
			continue
		too_close = False
		for tr, tc in placed + [center]:
			if abs(tr - r) + abs(tc - c) < 4:
				too_close = True
				break
		if too_close:
			continue
		board[r][c] = 'ST'
		placed.append((r, c))


def place_bonuses(dead_cells, pattern, n):
	mid = n // 2
	scale = n * n / 225 # the counts below are for the 15x15 board
	board = [['' for _ in range(n)] for _ in range(n)]
	board[mid][mid] = 'ST'
	placed = {(mid, mid)} | set(dead_cells)
	specs = [
		('TW', round(random.randint(5, 10) * scale)),
		('DW', round(random.randint(12, 18) * scale)),
		('TL', round(random.randint(8, 14) * scale)),
		('DL', round(random.randint(18, 26) * scale)),
	]

	def try_random(kind, count, attempts_per=30):
		for _ in range(count):
			for _ in range(attempts_per):
				r, c = random.randrange(n), random.randrange(n)
				if (r, c) not in placed:
					board[r][c] = kind
					placed.add((r, c))
					break

	def try_symmetric(kind, target_groups, fold_fn):
		groups_placed = 0
		for _ in range(target_groups * 4):
			if groups_placed >= target_groups:
				break
			r, c = random.randint(0, mid), random.randint(0, mid)
			syms = fold_fn(r, c, n)
			if all(s not in placed for s in syms):
				for s in syms:
					board[s[0]][s[1]] = kind
					placed.add(s)
				groups_placed += 1

	if pattern == 'mirror_4':
		for kind, count in specs:
			try_symmetric(kind, max(1, count // 4), fourfold)
			try_random(kind, max(0, count - sum(row.count(kind) for row in board)))
	elif pattern == 'mirror_8':
		for kind, count in specs:
			try_symmetric(kind, max(1, count // 8), eightfold)
			try_random(kind, max(0, count - sum(row.count(kind) for row in board)))
	elif pattern == 'rings':
		ring_map = {}
		for kind in ['TW', 'DW', 'TL', 'DL']:
			ring_map[random.randint(2, mid)] = kind
		for r in range(n):
			for c in range(n):
				d = abs(r - mid) + abs(c - mid)
				if d in ring_map and (r, c) not in placed and random.random() < 0.55:
					board[r][c] = ring_map[d]
					placed.add((r, c))
		for kind, count in specs:
			existing = sum(row.count(kind) for row in board)
			try_random(kind, max(0, count - existing))
	elif pattern == 'clusters':
		hot_zones = [(random.randint(2, n - 3), random.randint(2, n - 3)) for _ in range(random.randint(2, 4))]
		for kind, count in specs:
			for _ in range(count):
				for _ in range(30):
					if hot_zones and random.random() < 0.5:
						hz = random.choice(hot_zones)
						r = max(0, min(n - 1, hz[0] + random.randint(-2, 2)))
						c = max(0, min(n - 1, hz[1] + random.randint(-2, 2)))
					else:
						r, c = random.randrange(n), random.randrange(n)
					if (r, c) not in placed:
						board[r][c] = kind
						placed.add((r, c))
						break
	else:
		for kind, count in specs:
			try_random(kind, count, attempts_per=50)
	return board


def generate_random_bonus_board(n):
	dead = random.choice(DEAD_GENERATORS)(n)
	most = n * n // 5
	if len(dead) > most:
		dead = set(random.sample(list(dead), most))
	dead = ensure_connectivity(dead, n)
	pattern = random.choice(['mirror_4', 'mirror_8', 'rings', 'clusters', 'random'])
	board = place_bonuses(dead, pattern, n)
	for r, c in dead:
		board[r][c] = 'XX'
	add_random_stars(board, dead)
	if random.random() < 0.1:
		add_zero_letter_tiles(board, dead)
	return board


def add_zero_letter_tiles(board, dead_cells):
	n = len(board)
	safe = safe_zone(n)
	candidates = [(r, c) for r in range(n) for c in range(n)
				  if (r, c) not in dead_cells
				  and (r, c) not in safe
				  and board[r][c] not in ('ST', 'XX', 'ZL')]
	random.shuffle(candidates)
	for r, c in candidates[:random.randint(1, 3)]:
		board[r][c] = 'ZL'


def make_bonus_board(mode, size=BOARD_SIZE):
	if mode == 'random':
		return generate_random_bonus_board(size)
	return [row[:] for row in CLASSIC_BOARDS[size]]
