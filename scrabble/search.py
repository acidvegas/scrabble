# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# search.py

# Word searches run in their own processes. They are pure calculation, so in the web process one long search would hold up every player.
# The app imports this file to send searches out, and each search process runs it as a script.

import gc
import json
import os
import queue
import random
import socket
import subprocess
import sys
import threading

import move_gen


WORKERS       = 3
REPLY_SECONDS = 60 # a search stops itself after move_gen.SEARCH_SECONDS, so a process that takes longer than this is stuck
CHECKS_KEPT   = 2048

CHECKS      = {} # position -> whether it has a legal play, oldest first
CHECKS_LOCK = threading.Lock()
IDLE        = queue.LifoQueue()
LONG        = threading.BoundedSemaphore(WORKERS - 1) # full searches always leave a process free for the quick checks /state waits on
RUNNING     = {} # position being checked -> event set when it is done


class SearchFailed(Exception):
	'''A search process died, got stuck or could not start.'''


class Unchecked(Exception):
	'''Raised while a room is locked to say which position has to be checked first, so the check can run after letting go of the room.'''

	def __init__(self, position: tuple):
		super().__init__()
		self.position = position


class Worker:
	'''One search process and the socket to it. Requests and replies are JSON lines.'''

	def __init__(self):
		self.proc = None
		self.start()


	def start(self):
		'''Start the process, replacing the last one. It gets no environment, so the arcade key stays in the web process.'''

		if self.proc:
			self.sock.close()
			self.proc.kill()
			self.proc.wait()
		self.sock, theirs = socket.socketpair()
		with theirs:
			self.proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), str(theirs.fileno())], pass_fds=[theirs.fileno()], env={}, stdin=subprocess.DEVNULL)
		self.sock.settimeout(REPLY_SECONDS)


	def ask(self, job: dict):
		'''Send a job and return its reply. A process that died is replaced and asked again, one that is stuck is only replaced.'''

		for last in (False, True):
			try:
				self.sock.sendall(json.dumps(job).encode() + b'\n')
				reply = b''
				while not reply.endswith(b'\n'):
					chunk = self.sock.recv(65536)
					if not chunk:
						raise ConnectionError('search process died')
					reply += chunk
				return json.loads(reply)
			except OSError as e:
				try:
					self.start()
				except OSError as error:
					raise SearchFailed(str(error)) from error # the next job tries to start it again
				if last or isinstance(e, TimeoutError):
					raise SearchFailed(str(e)) from e


def can_play(position: tuple) -> bool:
	'''Whether some of these tiles have a legal play. Remembers answers, and requests for a position already being checked wait for that check. A failed check counts as yes, so it can't end a game.'''

	with CHECKS_LOCK:
		if position in CHECKS:
			return CHECKS[position]
		running = RUNNING.get(position)
		if not running:
			done = RUNNING[position] = threading.Event()
	if running:
		running.wait()
		return CHECKS.get(position, True)
	try:
		answer = run({'op': 'check', 'position': position})
		with CHECKS_LOCK:
			CHECKS[position] = answer
			if len(CHECKS) > CHECKS_KEPT:
				del CHECKS[next(iter(CHECKS))]
		return answer
	except SearchFailed as e:
		print(f'move check failed: {e}')
		return True
	finally:
		with CHECKS_LOCK:
			del RUNNING[position]
		done.set()


def pick(position: tuple, blanks: list, difficulty: int = 100, style: str = 'score') -> dict:
	'''The play a computer of this difficulty and style makes, or None if there is no legal one. The default is the highest scoring play.'''

	with LONG:
		return run({'op': 'pick', 'position': position, 'blanks': blanks, 'difficulty': difficulty, 'style': style})


def run(job: dict):
	'''Have the next free process do a job.'''

	worker = IDLE.get()
	try:
		return worker.ask(job)
	finally:
		IDLE.put(worker)


def start():
	'''Start the search processes. They exit on their own when the web process does.'''

	for _ in range(WORKERS):
		IDLE.put(Worker())


def serve(fd: int):
	'''Answer jobs until the web process closes its end.'''

	from words import DEFINITIONS, DICTIONARY

	os.nice(10) # answering players comes before searching
	DEFINITIONS.clear()
	trie = move_gen.build_trie(DICTIONARY)
	gc.collect()
	gc.freeze() # as in words.py
	rng  = random.SystemRandom()
	sock = socket.socket(fileno=fd)
	sock.setblocking(True) # gevent hands it over non-blocking
	with sock, sock.makefile('rwb') as pipe:
		for line in pipe:
			job = json.loads(line)
			board, tiles, bonus, first_move = job['position']
			if job['op'] == 'check':
				reply = move_gen.tiles_can_play(board, tiles, bonus, trie, DICTIONARY, first_move=first_move)
			else:
				moves = move_gen.generate_moves(board, tiles, bonus, job['blanks'], trie, DICTIONARY, first_move=first_move)
				reply = move_gen.pick_stacker_move(moves) if job['style'] == 'stacker' else move_gen.pick_move_by_difficulty(moves, job['difficulty'], rng)
			pipe.write(json.dumps(reply).encode() + b'\n')
			pipe.flush()


if __name__ == '__main__':
	serve(int(sys.argv[1]))
