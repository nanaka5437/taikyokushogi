"""USI (Universal Shogi Interface) protocol handler for Taikyoku Shogi."""

import sys
from .board import TaikyokuBoard
from .movegen import generate_legal_moves, choose_random_move
from .search import search
from .tsfen import to_tsfen, from_tsfen
from .move import Move, parse_sq_name


ENGINE_NAME = "TaikyokuEngine"
ENGINE_AUTHOR = "Taikyoku Shogi Project"


class USIHandler:
    def __init__(self):
        self.board = TaikyokuBoard()
        self.board.setup_initial()
        self.debug = False
        self.default_depth = 1

    def run(self):
        """Main USI loop: read commands from stdin, write responses to stdout."""
        while True:
            try:
                line = input().strip()
            except EOFError:
                break

            if not line:
                continue

            parts = line.split()
            cmd = parts[0]

            if cmd == 'usi':
                self._cmd_usi()
            elif cmd == 'isready':
                self._cmd_isready()
            elif cmd == 'setoption':
                self._cmd_setoption(parts[1:])
            elif cmd == 'usinewgame':
                self._cmd_newgame()
            elif cmd == 'position':
                self._cmd_position(parts[1:])
            elif cmd == 'go':
                self._cmd_go(parts[1:])
            elif cmd == 'stop':
                pass  # Search stops are handled by time limits
            elif cmd == 'quit':
                break
            elif cmd == 'display' or cmd == 'd':
                self._cmd_display()
            elif cmd == 'moves':
                self._cmd_moves()
            elif cmd == 'tsfen':
                self._cmd_tsfen()
            elif cmd == 'perft':
                try:
                    depth = int(parts[1]) if len(parts) > 1 else 1
                except ValueError:
                    self._send("info string invalid perft depth")
                    continue
                self._cmd_perft(depth)

    def _send(self, msg):
        print(msg, flush=True)

    def _cmd_usi(self):
        self._send(f"id name {ENGINE_NAME}")
        self._send(f"id author {ENGINE_AUTHOR}")
        self._send("option name Depth type spin default 1 min 1 max 10")
        self._send("usiok")

    def _cmd_isready(self):
        self._send("readyok")

    def _cmd_setoption(self, args):
        # Format: setoption name <Name> [value <Value>]
        if 'name' not in args:
            return
        name_idx = args.index('name') + 1
        if 'value' in args[name_idx:]:
            val_idx = args.index('value', name_idx)
            opt_name = ' '.join(args[name_idx:val_idx]).strip().lower()
            opt_val = ' '.join(args[val_idx + 1:]).strip()
        else:
            opt_name = ' '.join(args[name_idx:]).strip().lower()
            opt_val = ''
        if opt_name == 'depth':
            try:
                d = int(opt_val)
                self.default_depth = max(1, min(10, d))
            except ValueError:
                self._send(f"info string invalid Depth value: {opt_val}")

    def _cmd_newgame(self):
        self.board = TaikyokuBoard()
        self.board.setup_initial()

    def _cmd_position(self, args):
        if not args:
            return

        if args[0] == 'startpos':
            self.board = TaikyokuBoard()
            self.board.setup_initial()
            moves_idx = 1
        elif args[0] in ('tsfen', 'sfen'):
            # Find the 'moves' keyword to split TSFEN from moves
            moves_idx = len(args)
            for i, a in enumerate(args[1:], 1):
                if a == 'moves':
                    moves_idx = i
                    break
            tsfen_str = ' '.join(args[1:moves_idx])
            try:
                self.board = from_tsfen(tsfen_str)
            except ValueError as exc:
                self._send(f"info string invalid tsfen: {exc}")
                return
        else:
            return

        # Apply moves
        if moves_idx < len(args) and args[moves_idx] == 'moves':
            for n, move_str in enumerate(args[moves_idx + 1:], 1):
                move = _parse_move_str(move_str, self.board)
                if move is None:
                    # Stop here: applying later moves to a different position
                    # would silently desynchronize the engine from the GUI.
                    self._send(f"info string illegal or unparsable move #{n}: {move_str}"
                               f" (ignored it and all later moves)")
                    break
                self.board.apply_move(move)

    def _cmd_go(self, args):
        depth = self.default_depth
        time_limit = 0  # ms
        btime = wtime = byoyomi = 0

        i = 0
        while i < len(args):
            tok = args[i]
            if tok == 'depth' and i + 1 < len(args):
                try:
                    depth = max(1, int(args[i + 1]))
                except ValueError:
                    pass
                i += 2
            elif tok == 'movetime' and i + 1 < len(args):
                try:
                    time_limit = max(0, int(args[i + 1]))
                except ValueError:
                    pass
                i += 2
            elif tok in ('btime', 'wtime', 'byoyomi') and i + 1 < len(args):
                try:
                    val = max(0, int(args[i + 1]))
                    if tok == 'btime':
                        btime = val
                    elif tok == 'wtime':
                        wtime = val
                    else:
                        byoyomi = val
                except ValueError:
                    pass
                i += 2
            elif tok == 'random':
                # Play random move
                move = choose_random_move(self.board)
                if move:
                    self._send(f"bestmove {move}")
                else:
                    self._send("bestmove resign")
                return
            else:
                i += 1

        if time_limit == 0 and (btime > 0 or wtime > 0 or byoyomi > 0):
            rem = btime if self.board.side_to_move == 0 else wtime
            if rem > 0:
                time_limit = max(100, rem // 40 + byoyomi)
            elif byoyomi > 0:
                time_limit = byoyomi

        result = search(self.board, depth=depth, time_limit_ms=time_limit)
        if result.best_move:
            info = f"info depth {result.depth} score cp {result.score} nodes {result.nodes} time {result.time_ms}"
            self._send(info)
            self._send(f"bestmove {result.best_move}")
        else:
            self._send("bestmove resign")

    def _cmd_display(self):
        self._send(self.board.display())
        side = "Black" if self.board.side_to_move == 0 else "White"
        self._send(f"Side to move: {side}")
        self._send(f"Move: {self.board.move_number}")
        b_count = len(self.board.piece_positions[0])
        w_count = len(self.board.piece_positions[1])
        self._send(f"Pieces: Black={b_count} White={w_count}")

    def _cmd_moves(self):
        moves = generate_legal_moves(self.board)
        self._send(f"Legal moves: {len(moves)}")
        for m in moves[:50]:  # Show first 50
            self._send(f"  {m}")
        if len(moves) > 50:
            self._send(f"  ... and {len(moves) - 50} more")

    def _cmd_tsfen(self):
        self._send(to_tsfen(self.board))

    def _cmd_perft(self, depth):
        count = _perft(self.board, depth)
        self._send(f"perft({depth}) = {count}")


def _perft(board, depth):
    """Count leaf nodes at given depth (for debugging move generation)."""
    if depth <= 0:
        return 1
    moves = generate_legal_moves(board)
    count = 0
    for move in moves:
        board.apply_move(move)
        count += _perft(board, depth - 1)
        board.undo_move()
    return count


def _parse_move_str(move_str, board):
    """Parse a move string into a Move object.

    Supported formats:
    - Standard: '<from><to>[+]' (e.g. '18a17a', '18a17a+')
    - Igui:     '<from>!<target>[+]' (e.g. '18a!18b', '18a!18b+')
    - 2-step:   '<from>,<mid>,<to>[+]' (e.g. '18a,18b,18c')
    """
    promo = move_str.endswith('+')
    if promo:
        move_str = move_str[:-1]

    is_igui = None
    mid_sq = None
    try:
        if '!' in move_str:
            parts = move_str.split('!')
            if len(parts) != 2:
                return None
            fr, fc = parse_sq_name(parts[0])
            mr, mc = parse_sq_name(parts[1])
            tr, tc = fr, fc
            is_igui = True
            mid_sq = (mr, mc)
        elif ',' in move_str:
            parts = move_str.split(',')
            if len(parts) != 3:
                return None
            fr, fc = parse_sq_name(parts[0])
            mr, mc = parse_sq_name(parts[1])
            tr, tc = parse_sq_name(parts[2])
            is_igui = False
            mid_sq = (mr, mc)
        else:
            i = 0
            while i < len(move_str) and move_str[i].isdigit():
                i += 1
            while i < len(move_str) and move_str[i].isalpha():
                i += 1
            from_str = move_str[:i]
            to_str = move_str[i:]
            fr, fc = parse_sq_name(from_str)
            tr, tc = parse_sq_name(to_str)
    except (ValueError, IndexError):
        return None

    if not (board.is_valid(fr, fc) and board.is_valid(tr, tc)):
        return None
    if mid_sq is not None and not board.is_valid(mid_sq[0], mid_sq[1]):
        return None

    # Find the matching legal move
    moves = generate_legal_moves(board)
    for m in moves:
        if m.from_sq == (fr, fc) and m.to_sq == (tr, tc) and m.promotion == promo:
            if is_igui is not None and m.is_igui != is_igui:
                continue
            if mid_sq is not None:
                if m.mid_sq != mid_sq:
                    continue
            elif is_igui is False and m.mid_sq is not None:
                continue
            return m

    return None
