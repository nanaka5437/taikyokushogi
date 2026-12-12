#!/usr/bin/env python3
"""Taikyoku Shogi Web GUI - play in browser against random player or watch random vs random."""

import argparse
import json
import sys
import os
import threading
import time as _time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Try Rust backend first, fall back to pure Python
try:
    import taikyokushogi
    USE_RUST = True
    print("Using Rust backend (taikyokushogi)")
except ImportError:
    USE_RUST = False
    print("Rust backend not found, using pure Python")

if not USE_RUST:
    from taikyoku_engine.board import TaikyokuBoard
    from taikyoku_engine.pieces import (
        BOARD_SIZE, BLACK, WHITE, PIECE_NAME, PIECE_VALUE, PROMOTES_TO, MOVEMENTS,
    )
    from taikyoku_engine.movegen import generate_legal_moves, choose_random_move
    from taikyoku_engine.move import Move
else:
    BOARD_SIZE = taikyokushogi.BOARD_SIZE
    BLACK = taikyokushogi.BLACK
    WHITE = taikyokushogi.WHITE

# ============================================================
# Game State (global, protected by lock)
# ============================================================
game_lock = threading.Lock()


class GameState:
    def __init__(self):
        if USE_RUST:
            self.board = taikyokushogi.PyBoard()
        else:
            self.board = TaikyokuBoard()
        self.board.setup_initial()
        self.mode = 'human_vs_random'
        self.human_color = BLACK
        self.move_log = []
        self.score_history = [self._score()]
        self.half_move = 0
        self.game_over = False
        # Game record
        self.record = []          # list of {move_num, side, piece, from, to, promo, time_s, score}
        self.last_move_time = _time.monotonic()
        self.game_start_time = _time.strftime('%Y-%m-%d %H:%M:%S')

    def reset(self, mode='human_vs_random', human_color=BLACK):
        if USE_RUST:
            self.board = taikyokushogi.PyBoard()
        else:
            self.board = TaikyokuBoard()
        self.board.setup_initial()
        self.mode = mode
        self.human_color = human_color
        self.move_log = []
        self.score_history = [self._score()]
        self.half_move = 0
        self.game_over = False
        self.record = []
        self.last_move_time = _time.monotonic()
        self.game_start_time = _time.strftime('%Y-%m-%d %H:%M:%S')

    def record_move(self, side, piece_abbrev, fr, fc, tr, tc, promotion, score):
        now = _time.monotonic()
        elapsed = round(now - self.last_move_time, 2)
        self.last_move_time = now
        self.record.append({
            'n': self.half_move,
            'side': side,
            'piece': piece_abbrev,
            'from': (fr, fc),
            'to': (tr, tc),
            'promo': promotion,
            'time': elapsed,
            'score': score,
        })

    def _score(self):
        if USE_RUST:
            return self.board.score()
        score = 0
        for (r, c), piece in self.board.piece_positions[BLACK].items():
            score += PIECE_VALUE.get(piece, 1000)
        for (r, c), piece in self.board.piece_positions[WHITE].items():
            score -= PIECE_VALUE.get(piece, 1000)
        return score

    def _game_result(self):
        return self.board.game_result() if USE_RUST else self.board.get_game_result()

    def _undo_one_ply(self):
        # Strip trailing status-only banners (game over / stalemate) first
        while self.move_log and (
            self.move_log[-1].startswith('** Game over:')
            or self.move_log[-1] == 'No legal moves - stalemate'
        ):
            self.move_log.pop()
        if USE_RUST:
            ok = self.board.undo()
        else:
            ok = bool(self.board.move_history)
            if ok:
                self.board.undo_move()
        if not ok:
            return False
        if self.move_log:
            self.move_log.pop()
        if self.record:
            self.record.pop()
        if len(self.score_history) > 1:
            self.score_history.pop()
        if self.half_move > 0:
            self.half_move -= 1
        self.game_over = False
        return True


game = GameState()


def board_to_json(board):
    """Serialize board state to JSON-compatible dict."""
    if USE_RUST:
        cells = []
        for r in range(BOARD_SIZE):
            row = []
            for c in range(BOARD_SIZE):
                cell = board.at(r, c)
                if cell is None:
                    row.append(None)
                else:
                    piece, color = cell
                    row.append({'piece': piece, 'color': color,
                                'name': taikyokushogi.piece_name_py(piece)})
            cells.append(row)
        result = board.game_result()
        return {
            'board': cells,
            'side_to_move': board.side_to_move,
            'move_number': board.move_number,
            'game_result': result,
            'black_pieces': board.black_piece_count(),
            'white_pieces': board.white_piece_count(),
        }
    else:
        cells = []
        for r in range(BOARD_SIZE):
            row = []
            for c in range(BOARD_SIZE):
                cell = board.at(r, c)
                if cell is None:
                    row.append(None)
                else:
                    piece, color = cell
                    row.append({'piece': piece, 'color': color,
                                'name': PIECE_NAME.get(piece, piece)})
            cells.append(row)
        result = board.get_game_result()
        return {
            'board': cells,
            'side_to_move': board.side_to_move,
            'move_number': board.move_number,
            'game_result': result,
            'black_pieces': len(board.piece_positions[BLACK]),
            'white_pieces': len(board.piece_positions[WHITE]),
        }


def moves_for_square(board, r, c):
    if USE_RUST:
        return board.moves_from_py(r, c)
    cell = board.at(r, c)
    if cell is None: return []
    piece, color = cell
    if color != board.side_to_move: return []
    all_moves = generate_legal_moves(board)
    result = []
    seen = set()
    for m in all_moves:
        if m.from_sq == (r, c):
            key = (m.to_sq, m.promotion, m.is_igui, m.mid_sq)
            if key not in seen:
                seen.add(key)
                cap_name = PIECE_NAME.get(m.captured, m.captured) if m.captured else None
                result.append({
                    'to': list(m.to_sq),
                    'promotion': m.promotion,
                    'is_igui': m.is_igui,
                    'mid': list(m.mid_sq) if m.mid_sq is not None else None,
                    'captured': cap_name,
                })
    return result


def find_matching_move(board, fr, fc, tr, tc, promotion=False, is_igui=None, mid_sq=None):
    if USE_RUST:
        mr, mc = (mid_sq[0], mid_sq[1]) if mid_sq is not None else (None, None)
        return board.apply_move_py(fr, fc, tr, tc, promotion, is_igui, mr, mc)
    all_moves = generate_legal_moves(board)
    for m in all_moves:
        if m.from_sq == (fr, fc) and m.to_sq == (tr, tc) and m.promotion == promotion:
            if is_igui is not None and m.is_igui != is_igui:
                continue
            if mid_sq is not None:
                if m.mid_sq != tuple(mid_sq):
                    continue
            elif is_igui is False and m.mid_sq is not None:
                continue
            return m
    return None


# ============================================================
# HTTP Handler
# ============================================================
_LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')


def _is_local_origin(origin):
    """True only for http(s)://localhost, 127.0.0.1 or [::1] (any port).

    Compares the parsed hostname exactly, so look-alikes such as
    http://localhost.evil.example are rejected.
    """
    if not origin:
        return False
    try:
        parsed = urlparse(origin)
        parsed.port  # raises ValueError on a malformed port
    except ValueError:
        return False
    return parsed.scheme in ('http', 'https') and parsed.hostname in _LOCAL_HOSTS


class GameHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Suppress request logging

    def _send_cors_if_local(self):
        origin = self.headers.get('Origin', '')
        if _is_local_origin(origin):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')

    def _send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(body))
        self._send_cors_if_local()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        try:
            length = int(self.headers.get('Content-Length', 0))
        except ValueError:
            return None
        if length < 0 or length > 1_048_576:
            return None
        if length == 0:
            return {}
        try:
            parsed = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            return None
        return parsed if isinstance(parsed, dict) else None

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == '/' or path == '/index.html':
            self._send_html(HTML_PAGE)

        elif path == '/api/state':
            with game_lock:
                data = board_to_json(game.board)
                data['mode'] = game.mode
                data['human_color'] = game.human_color
                data['move_count'] = len(game.move_log)
                data['move_log'] = game.move_log[-50:]
                data['move_log_offset'] = max(0, len(game.move_log) - 50)
                data['score_history'] = list(game.score_history)
                data['game_over'] = game.game_over
            self._send_json(data)

        elif path == '/api/moves':
            try:
                r = int(params.get('r', ['-1'])[0])
                c = int(params.get('c', ['-1'])[0])
            except ValueError:
                self._send_json({'ok': False, 'error': 'Invalid coordinates', 'moves': []}, status=400)
                return
            if not (0 <= r < BOARD_SIZE and 0 <= c < BOARD_SIZE):
                self._send_json({'moves': [], 'from': [r, c]})
                return
            with game_lock:
                moves = moves_for_square(game.board, r, c)
            self._send_json({'moves': moves, 'from': [r, c]})

        elif path == '/api/piece-info':
            abbrev = params.get('abbrev', [''])[0]
            if USE_RUST:
                self._send_json(taikyokushogi.piece_info_py(abbrev))
            else:
                name = PIECE_NAME.get(abbrev, abbrev)
                value = PIECE_VALUE.get(abbrev, 0)
                promo = PROMOTES_TO.get(abbrev)
                promo_name = PIECE_NAME.get(promo, promo) if promo else None
                mov = MOVEMENTS.get(abbrev, {})
                slide_count = len(mov.get('slides', []))
                jump_count = len(mov.get('jumps', []))
                specials = []
                if mov.get('hook'): specials.append(f"hook ({mov['hook']})")
                if mov.get('area'): specials.append(f"area ({mov['area']})")
                if mov.get('range_capture'): specials.append("range capture")
                if mov.get('igui'): specials.append("igui")
                self._send_json({
                    'abbrev': abbrev, 'name': name, 'value': value,
                    'promotes_to': promo_name,
                    'slide_directions': slide_count,
                    'jump_destinations': jump_count,
                    'specials': specials,
                })

        elif path == '/api/record':
            with game_lock:
                text = _build_game_record()
            body = text.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename="taikyoku_game.tsv"')
            self.send_header('Content-Length', len(body))
            self.end_headers()
            self.wfile.write(body)

        else:
            self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_body()
        if body is None:
            self._send_json({'ok': False, 'error': 'Invalid JSON body'}, status=400)
            return

        if path == '/api/new-game':
            mode = body.get('mode', 'human_vs_random')
            if mode not in ('human_vs_ai', 'human_vs_random', 'random_vs_random', 'ai_vs_ai'):
                mode = 'human_vs_random'
            human_color = WHITE if body.get('human_color', BLACK) == WHITE else BLACK
            with game_lock:
                game.reset(mode=mode, human_color=human_color)
            self._send_json({'ok': True})

        elif path == '/api/move':
            from_sq = body.get('from')
            to_sq = body.get('to')
            if (not isinstance(from_sq, list) or len(from_sq) != 2
                    or not isinstance(to_sq, list) or len(to_sq) != 2):
                self._send_json({'ok': False, 'error': 'Invalid move coordinates'}, status=400)
                return
            try:
                fr, fc = int(from_sq[0]), int(from_sq[1])
                tr, tc = int(to_sq[0]), int(to_sq[1])
            except (TypeError, ValueError):
                self._send_json({'ok': False, 'error': 'Invalid move coordinates'}, status=400)
                return
            if not (0 <= fr < BOARD_SIZE and 0 <= fc < BOARD_SIZE
                    and 0 <= tr < BOARD_SIZE and 0 <= tc < BOARD_SIZE):
                self._send_json({'ok': False, 'error': 'Coordinates out of range'}, status=400)
                return
            promotion = bool(body.get('promotion', False))
            is_igui = body.get('is_igui', None)
            if is_igui is not None and not isinstance(is_igui, bool):
                self._send_json({'ok': False, 'error': 'is_igui must be a boolean'}, status=400)
                return
            mid = body.get('mid', None)
            mr = mc = None
            if mid is not None:
                if not isinstance(mid, list) or len(mid) != 2:
                    self._send_json({'ok': False, 'error': 'Invalid mid coordinates'}, status=400)
                    return
                try:
                    mr, mc = int(mid[0]), int(mid[1])
                except (TypeError, ValueError):
                    self._send_json({'ok': False, 'error': 'Invalid mid coordinates'}, status=400)
                    return
                if not (0 <= mr < BOARD_SIZE and 0 <= mc < BOARD_SIZE):
                    self._send_json({'ok': False, 'error': 'Mid coordinates out of range'}, status=400)
                    return
            with game_lock:
                if game.game_over:
                    self._send_json({'ok': False, 'error': 'Game is over'})
                    return
                game.half_move += 1
                side = 'Black' if game.board.side_to_move == BLACK else 'White'
                piece = game.board.at(fr, fc)
                pname = piece[0] if piece else '?'
                promo_s = "+" if promotion else ""
                if USE_RUST:
                    ok = game.board.apply_move_py(fr, fc, tr, tc, promotion, is_igui, mr, mc)
                    if not ok:
                        game.half_move -= 1
                        self._send_json({'ok': False, 'error': 'Illegal move'})
                        return
                else:
                    m = find_matching_move(game.board, fr, fc, tr, tc, promotion,
                                           is_igui=is_igui,
                                           mid_sq=(mr, mc) if mr is not None else None)
                    if m is None:
                        game.half_move -= 1
                        self._send_json({'ok': False, 'error': 'Illegal move'})
                        return
                    game.board.apply_move(m)
                score = game._score()
                game.score_history.append(score)
                game.record_move(side, pname, fr, fc, tr, tc, promotion, score)
                entry = f"{game.half_move}. {side}: {pname} {_sq(fr,fc)}-{_sq(tr,tc)}{promo_s}"
                game.move_log.append(entry)
                result = game._game_result()
                if result:
                    game.game_over = True
                    game.move_log.append(f"** Game over: {result} **")
                data = board_to_json(game.board)
                data['move_log'] = game.move_log[-50:]
                data['move_log_offset'] = max(0, len(game.move_log) - 50)
                data['score_history'] = list(game.score_history)
                data['game_over'] = game.game_over
            self._send_json({'ok': True, **data})

        elif path == '/api/ai-move':
            try:
                depth = max(0, min(10, int(body.get('depth', 0))))
                time_limit = max(0, int(body.get('time_limit', 30000)))
            except (TypeError, ValueError):
                self._send_json({'ok': False, 'error': 'Invalid depth or time_limit'}, status=400)
                return
            with game_lock:
                if game.game_over:
                    self._send_json({'ok': False, 'error': 'Game is over'})
                    return
                game.half_move += 1
                side = 'Black' if game.board.side_to_move == BLACK else 'White'
                search_ms = 0
                search_nodes = 0
                mv_is_igui = None
                mv_mid = None
                if depth == 0:
                    # Random move
                    if USE_RUST:
                        rm = game.board.random_move_info_py()
                    else:
                        m = choose_random_move(game.board)
                        rm = ({'from': list(m.from_sq), 'to': list(m.to_sq), 'promotion': m.promotion,
                               'is_igui': m.is_igui, 'mid': list(m.mid_sq) if m.mid_sq else None}
                              if m else None)
                    if rm is None:
                        game.half_move -= 1
                        game.game_over = True
                        game.move_log.append("No legal moves - stalemate")
                        self._send_json({'ok': False, 'error': 'No legal moves'})
                        return
                    fr, fc = rm['from']
                    tr, tc = rm['to']
                    promotion = rm['promotion']
                    mv_is_igui = rm.get('is_igui', False)
                    mv_mid = rm.get('mid', None)
                else:
                    # AI search
                    if USE_RUST:
                        result = game.board.search_info_py(depth, time_limit)
                        mv = result['move']
                        search_nodes = result['nodes']
                        search_ms = result['time_ms']
                    else:
                        from taikyoku_engine.search import search as py_search
                        result = py_search(game.board, depth=depth, time_limit_ms=time_limit)
                        bm = result.best_move
                        mv = ({'from': list(bm.from_sq), 'to': list(bm.to_sq), 'promotion': bm.promotion,
                               'is_igui': bm.is_igui, 'mid': list(bm.mid_sq) if bm.mid_sq else None}
                              if bm else None)
                        search_nodes = result.nodes
                        search_ms = result.time_ms
                    if mv is None:
                        game.half_move -= 1
                        game.game_over = True
                        game.move_log.append("No legal moves - stalemate")
                        self._send_json({'ok': False, 'error': 'No legal moves'})
                        return
                    fr, fc = mv['from']
                    tr, tc = mv['to']
                    promotion = mv['promotion']
                    mv_is_igui = mv.get('is_igui', False)
                    mv_mid = mv.get('mid', None)
                piece = game.board.at(fr, fc)
                pname = piece[0] if piece else '?'
                mr, mc = (mv_mid[0], mv_mid[1]) if mv_mid else (None, None)
                if USE_RUST:
                    ok = game.board.apply_move_py(fr, fc, tr, tc, promotion, mv_is_igui, mr, mc)
                    if not ok:
                        game.half_move -= 1
                        self._send_json({'ok': False, 'error': 'Failed to apply AI move'})
                        return
                else:
                    mm = find_matching_move(game.board, fr, fc, tr, tc, promotion,
                                            is_igui=mv_is_igui,
                                            mid_sq=(mr, mc) if mr is not None else None)
                    if mm is None:
                        game.half_move -= 1
                        self._send_json({'ok': False, 'error': 'Failed to apply AI move'})
                        return
                    game.board.apply_move(mm)
                promo_s = "+" if promotion else ""
                score = game._score()
                game.score_history.append(score)
                game.record_move(side, pname, fr, fc, tr, tc, promotion, score)
                depth_s = f" d{depth}" if depth > 0 else ""
                time_s = f" {search_ms}ms" if search_ms else ""
                entry = f"{game.half_move}. {side}: {pname} {_sq(fr,fc)}-{_sq(tr,tc)}{promo_s}{depth_s}{time_s}"
                game.move_log.append(entry)
                result = game._game_result()
                if result:
                    game.game_over = True
                    game.move_log.append(f"** Game over: {result} **")
                data = board_to_json(game.board)
                data['move_log'] = game.move_log[-50:]
                data['move_log_offset'] = max(0, len(game.move_log) - 50)
                data['score_history'] = list(game.score_history)
                data['game_over'] = game.game_over
                data['last_move'] = {'from': [fr, fc], 'to': [tr, tc]}
            self._send_json({'ok': True, **data})

        elif path == '/api/undo':
            with game_lock:
                # In human vs AI/random modes, undo 2 plies when returning to the human's turn
                plies_to_undo = 1
                if game.mode in ('human_vs_random', 'human_vs_ai'):
                    if game.board.side_to_move == game.human_color and game.half_move >= 2:
                        plies_to_undo = 2
                undone = 0
                for _ in range(plies_to_undo):
                    if game._undo_one_ply():
                        undone += 1
                    else:
                        break
                if undone > 0:
                    self._send_json({'ok': True, 'undone': undone})
                else:
                    self._send_json({'ok': False, 'error': 'Nothing to undo'})

        else:
            self.send_error(404)

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_if_local()
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()


def _sq(r, c):
    """Format square coordinate."""
    return f"({r},{c})"


def _build_game_record():
    """Build a game record as a tab-separated text file."""
    lines = []
    lines.append(f"# Taikyoku Shogi Game Record")
    lines.append(f"# Date: {game.game_start_time}")
    lines.append(f"# Mode: {game.mode}")
    result = game._game_result()
    lines.append(f"# Result: {result or 'in progress'}")
    lines.append(f"# Moves: {game.half_move}")
    lines.append(f"# Final score (Black perspective): {game._score()}")
    lines.append(f"#")
    lines.append(f"# move\tside\tpiece\tfrom_r\tfrom_c\tto_r\tto_c\tpromo\ttime_s\tscore")

    for rec in game.record:
        fr, fc = rec['from']
        tr, tc = rec['to']
        promo = '+' if rec['promo'] else ''
        lines.append(f"{rec['n']}\t{rec['side']}\t{rec['piece']}\t{fr}\t{fc}\t{tr}\t{tc}\t{promo}\t{rec['time']}\t{rec['score']}")

    lines.append('')
    return '\n'.join(lines)


# ============================================================
# HTML Frontend (embedded)
# ============================================================
HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Taikyoku Shogi</title>
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body {
    font-family: 'Segoe UI', system-ui, sans-serif;
    background: #1a1a2e;
    color: #e0e0e0;
    min-height: 100vh;
}
.header {
    background: #16213e;
    padding: 8px 20px;
    display: flex;
    align-items: center;
    gap: 16px;
    border-bottom: 2px solid #0f3460;
    flex-wrap: wrap;
}
.header h1 {
    font-size: 18px;
    color: #e94560;
    white-space: nowrap;
}
.controls {
    display: flex;
    gap: 8px;
    align-items: center;
    flex-wrap: wrap;
}
.controls select, .controls button {
    padding: 4px 10px;
    border-radius: 4px;
    border: 1px solid #0f3460;
    background: #1a1a2e;
    color: #e0e0e0;
    font-size: 12px;
    cursor: pointer;
}
.controls button { background: #0f3460; }
.controls button:hover { background: #e94560; }
.controls button.active { background: #e94560; }
.controls label { font-size: 12px; color: #aaa; }
.status-bar {
    font-size: 12px;
    color: #aaa;
    margin-left: auto;
    text-align: right;
    min-width: 200px;
}
.main {
    display: flex;
    gap: 12px;
    padding: 10px;
    justify-content: center;
    align-items: flex-start;
}
/* Board */
.board-wrap {
    overflow: auto;
    max-height: calc(100vh - 60px);
    border: 2px solid #0f3460;
    background: #0a0a1a;
    flex-shrink: 0;
}
.board {
    display: grid;
    grid-template-columns: 20px repeat(36, var(--cell));
    grid-template-rows: 20px repeat(36, var(--cell)) 20px;
    gap: 0;
    --cell: 28px;
    font-size: 8px;
}
.coord {
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 7px;
    color: #666;
    user-select: none;
}
.cell {
    width: var(--cell);
    height: var(--cell);
    display: flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    user-select: none;
    font-weight: 600;
    position: relative;
    transition: background 0.1s;
    line-height: 1;
    letter-spacing: -0.5px;
}
.cell.light { background: #c8b07a; }
.cell.dark { background: #a68a5b; }
.cell.black-piece { color: #1a0505; }
.cell.white-piece { color: #f5f5ff; }
.cell.white-piece::after {
    content: '';
    position: absolute;
    bottom: 1px;
    left: 50%;
    transform: translateX(-50%);
    width: 60%;
    height: 2px;
    background: #ccccff;
    border-radius: 1px;
}
/* Royal pieces (King and Crown Prince) */
.cell.royal {
    font-weight: 900;
    text-shadow: 0 0 3px rgba(255, 215, 0, 0.8);
}
.cell.royal.black-piece {
    background: linear-gradient(135deg, #e8c84a, #c8a030) !important;
    color: #2a0a0a;
}
.cell.royal.white-piece {
    background: linear-gradient(135deg, #4a6ae8, #3050c8) !important;
    color: #fff;
}
.cell.royal.white-piece::after {
    background: #aaccff;
}
.cell.selected { background: #ffd700 !important; }
.cell.legal-target { background: #5cb85c !important; cursor: crosshair; }
.cell.legal-target.has-enemy { background: #d9534f !important; }
.cell.last-from { box-shadow: inset 0 0 0 2px #4a90d9; }
.cell.last-to { box-shadow: inset 0 0 0 2px #4a90d9; }
.cell:hover { filter: brightness(1.2); }
.cell .promo-dot {
    position: absolute;
    top: 1px;
    right: 1px;
    width: 3px;
    height: 3px;
    background: #e94560;
    border-radius: 50%;
}
/* Sidebar */
.sidebar {
    width: 260px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    flex-shrink: 0;
    max-height: calc(100vh - 60px);
}
.panel {
    background: #16213e;
    border: 1px solid #0f3460;
    border-radius: 6px;
    padding: 10px;
}
.panel h3 {
    font-size: 12px;
    color: #e94560;
    margin-bottom: 6px;
    border-bottom: 1px solid #0f3460;
    padding-bottom: 4px;
}
.panel .info-row {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    padding: 2px 0;
}
.panel .info-row .label { color: #888; }
.move-log {
    flex: 1;
    overflow-y: auto;
    max-height: 400px;
}
.move-log .entry {
    font-size: 10px;
    padding: 1px 4px;
    font-family: monospace;
    border-bottom: 1px solid #0a0a1a;
}
.move-log .entry:nth-child(odd) { background: rgba(255,255,255,0.02); }
.move-log .entry .move-num { color: #666; margin-right: 2px; }
/* Score graph */
.score-graph-wrap {
    position: relative;
    background: #0d1b2a;
    border-radius: 4px;
    overflow: hidden;
    margin-top: 6px;
}
.score-graph-wrap canvas {
    display: block;
    width: 100%;
}
.score-label {
    font-size: 9px;
    color: #666;
    display: flex;
    justify-content: space-between;
    padding: 0 2px;
}
.score-current {
    font-size: 12px;
    font-weight: 700;
    text-align: center;
    padding: 4px 0 2px;
}
.score-current.positive { color: #5cb85c; }
.score-current.negative { color: #d9534f; }
.score-current.zero { color: #888; }
.piece-info {
    font-size: 11px;
    min-height: 80px;
}
.piece-info .piece-name { font-size: 14px; font-weight: 700; color: #fff; }
.piece-info .piece-detail { color: #aaa; margin-top: 4px; }
/* Promotion dialog */
.promo-dialog {
    display: none;
    position: fixed;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    background: #16213e;
    border: 2px solid #e94560;
    border-radius: 8px;
    padding: 20px;
    z-index: 1000;
    text-align: center;
}
.promo-dialog.show { display: block; }
.promo-dialog h3 { margin-bottom: 12px; color: #e94560; }
.promo-dialog button {
    padding: 8px 24px;
    margin: 4px;
    border-radius: 4px;
    border: 1px solid #0f3460;
    background: #0f3460;
    color: #e0e0e0;
    cursor: pointer;
    font-size: 14px;
}
.promo-dialog button:hover { background: #e94560; }
.overlay {
    display: none;
    position: fixed;
    top: 0; left: 0; right: 0; bottom: 0;
    background: rgba(0,0,0,0.5);
    z-index: 999;
}
.overlay.show { display: block; }
/* Speed selector */
.speed-control { display: flex; align-items: center; gap: 4px; }
.speed-control input[type=range] { width: 80px; }
</style>
</head>
<body>

<div class="header">
    <h1>Taikyoku Shogi</h1>
    <div class="controls">
        <label>Mode:</label>
        <select id="mode-select">
            <option value="human_vs_ai">Human vs AI</option>
            <option value="human_vs_random">Human vs Random</option>
            <option value="random_vs_random">Random vs Random</option>
            <option value="ai_vs_ai">AI vs AI</option>
        </select>
        <label>Play as:</label>
        <select id="color-select">
            <option value="0">Black (first)</option>
            <option value="1">White (second)</option>
        </select>
        <label>AI:</label>
        <select id="ai-depth">
            <option value="0">Random</option>
            <option value="1">Depth 1</option>
            <option value="2" selected>Depth 2</option>
            <option value="3">Depth 3</option>
            <option value="4">Depth 4 (slow)</option>
            <option value="5">Depth 5 (very slow)</option>
        </select>
        <button onclick="newGame()">New Game</button>
        <button onclick="undoMove()">Undo</button>
        <button id="auto-btn" onclick="toggleAuto()">Auto Play</button>
        <button onclick="downloadRecord()">Save Record</button>
        <div class="speed-control">
            <label>Speed:</label>
            <input type="range" id="speed" min="100" max="3000" value="800" step="100">
            <span id="speed-label">800ms</span>
        </div>
    </div>
    <div class="status-bar" id="status">Loading...</div>
</div>

<div class="main">
    <div class="board-wrap">
        <div class="board" id="board"></div>
    </div>
    <div class="sidebar">
        <div class="panel">
            <h3>Game Info</h3>
            <div class="info-row"><span class="label">Turn:</span><span id="info-turn">Black</span></div>
            <div class="info-row"><span class="label">Move #:</span><span id="info-move">1</span></div>
            <div class="info-row"><span class="label">Black pieces:</span><span id="info-black">402</span></div>
            <div class="info-row"><span class="label">White pieces:</span><span id="info-white">402</span></div>
            <div class="info-row"><span class="label">Result:</span><span id="info-result">-</span></div>
        </div>
        <div class="panel piece-info" id="piece-info-panel">
            <h3>Piece Info</h3>
            <div id="piece-info-content">Click a piece to see details</div>
        </div>
        <div class="panel" style="flex:1; display:flex; flex-direction:column; min-height:0;">
            <h3>Move Log</h3>
            <div class="move-log" id="move-log"></div>
        </div>
        <div class="panel">
            <h3>Score (Black's Perspective)</h3>
            <div class="score-current" id="score-current">0</div>
            <div class="score-graph-wrap">
                <canvas id="score-canvas" width="238" height="100"></canvas>
            </div>
            <div class="score-label">
                <span>Move 0</span>
                <span id="score-x-end">-</span>
            </div>
        </div>
    </div>
</div>

<div class="overlay" id="overlay"></div>
<div class="promo-dialog" id="promo-dialog">
    <h3>Promote this piece?</h3>
    <p id="promo-text"></p>
    <button onclick="doPromo(true)">Yes, Promote</button>
    <button onclick="doPromo(false)">No, Keep</button>
</div>
<div class="promo-dialog" id="choice-dialog">
    <h3>Choose move</h3>
    <p id="choice-text"></p>
    <div id="choice-buttons" style="display:flex; flex-direction:column; gap:6px; margin-top:8px;"></div>
    <button onclick="closeChoiceDialog()" style="margin-top:10px; background:#555;">Cancel</button>
</div>

<script>
const SIZE = 36;
let boardState = null;
let selectedSq = null;
let legalMoves = [];
let lastMove = null;
let autoPlay = false;
let autoTimer = null;
let pendingPromo = null; // {from, to}
let gameMode = 'human_vs_random';
let humanColor = 0;

// Build the board grid
function buildBoard() {
    const el = document.getElementById('board');
    el.innerHTML = '';
    // Column headers
    el.appendChild(makeCoord(''));
    for (let c = 0; c < SIZE; c++) {
        const d = makeCoord(SIZE - c);
        el.appendChild(d);
    }
    // Rows
    for (let r = 0; r < SIZE; r++) {
        // Row label
        el.appendChild(makeCoord(SIZE - r));
        for (let c = 0; c < SIZE; c++) {
            const cell = document.createElement('div');
            cell.className = 'cell ' + ((r + c) % 2 === 0 ? 'light' : 'dark');
            cell.dataset.r = r;
            cell.dataset.c = c;
            cell.id = `cell-${r}-${c}`;
            cell.addEventListener('click', () => onCellClick(r, c));
            cell.addEventListener('mouseenter', () => onCellHover(r, c));
            el.appendChild(cell);
        }
    }
    // Bottom row label
    el.appendChild(makeCoord(''));
    for (let c = 0; c < SIZE; c++) {
        el.appendChild(makeCoord(SIZE - c));
    }
}

function makeCoord(text) {
    const d = document.createElement('div');
    d.className = 'coord';
    d.textContent = text;
    return d;
}

function renderBoard(state) {
    boardState = state;
    for (let r = 0; r < SIZE; r++) {
        for (let c = 0; c < SIZE; c++) {
            const cell = document.getElementById(`cell-${r}-${c}`);
            if (!cell) continue;
            // Reset classes
            cell.className = 'cell ' + ((r + c) % 2 === 0 ? 'light' : 'dark');
            cell.innerHTML = '';
            const piece = state.board[r][c];
            if (piece) {
                cell.textContent = piece.piece;
                if (piece.color === 0) {
                    cell.classList.add('black-piece');
                } else {
                    cell.classList.add('white-piece');
                }
                if (piece.piece === 'K' || piece.piece === 'CP') {
                    cell.classList.add('royal');
                }
            }
            // Highlight selected
            if (selectedSq && selectedSq[0] === r && selectedSq[1] === c) {
                cell.classList.add('selected');
            }
            // Highlight legal targets
            const lm = legalMoves.find(m => m.to[0] === r && m.to[1] === c);
            if (lm) {
                cell.classList.add('legal-target');
                if (lm.captured) cell.classList.add('has-enemy');
            }
            // Highlight last move
            if (lastMove) {
                if (lastMove.from[0] === r && lastMove.from[1] === c) cell.classList.add('last-from');
                if (lastMove.to[0] === r && lastMove.to[1] === c) cell.classList.add('last-to');
            }
        }
    }
    // Update info panel
    document.getElementById('info-turn').textContent = state.side_to_move === 0 ? 'Black' : 'White';
    document.getElementById('info-move').textContent = state.move_number;
    document.getElementById('info-black').textContent = state.black_pieces;
    document.getElementById('info-white').textContent = state.white_pieces;
    document.getElementById('info-result').textContent = state.game_result || '-';
    // Move log (safe DOM creation, no innerHTML)
    const logEl = document.getElementById('move-log');
    if (state.move_log) {
        logEl.textContent = '';
        for (const e of state.move_log) {
            const div = document.createElement('div');
            div.className = 'entry';
            div.textContent = e;
            logEl.appendChild(div);
        }
        logEl.scrollTop = logEl.scrollHeight;
    }
    // Status
    let statusText = `${state.black_pieces} vs ${state.white_pieces} pieces`;
    if (state.game_result) {
        statusText = state.game_result.replace('_', ' ');
        stopAuto();
    }
    document.getElementById('status').textContent = statusText;
    // Score graph
    if (state.score_history) {
        drawScoreGraph(state.score_history);
    }
}

function drawScoreGraph(scores) {
    const canvas = document.getElementById('score-canvas');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const W = canvas.width;
    const H = canvas.height;
    ctx.clearRect(0, 0, W, H);

    if (scores.length < 1) return;

    const current = scores[scores.length - 1];
    const curEl = document.getElementById('score-current');
    const sign = current > 0 ? '+' : '';
    curEl.textContent = `${sign}${current}`;
    curEl.className = 'score-current ' + (current > 0 ? 'positive' : current < 0 ? 'negative' : 'zero');

    document.getElementById('score-x-end').textContent = `Move ${scores.length - 1}`;

    // Compute Y range
    let minS = Math.min(...scores);
    let maxS = Math.max(...scores);
    if (minS === maxS) { minS -= 1000; maxS += 1000; }
    const pad = (maxS - minS) * 0.1;
    minS -= pad;
    maxS += pad;

    const n = scores.length;
    const xStep = n > 1 ? W / (n - 1) : W;

    // Draw zero line
    const zeroY = H - ((0 - minS) / (maxS - minS)) * H;
    ctx.strokeStyle = '#334';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(0, zeroY);
    ctx.lineTo(W, zeroY);
    ctx.stroke();
    ctx.setLineDash([]);

    // Fill areas
    if (n > 1) {
        // Positive area (green)
        ctx.beginPath();
        ctx.moveTo(0, zeroY);
        for (let i = 0; i < n; i++) {
            const x = i * xStep;
            const y = H - ((scores[i] - minS) / (maxS - minS)) * H;
            const clampY = Math.min(y, zeroY);
            ctx.lineTo(x, clampY);
        }
        ctx.lineTo((n - 1) * xStep, zeroY);
        ctx.closePath();
        ctx.fillStyle = 'rgba(92, 184, 92, 0.2)';
        ctx.fill();

        // Negative area (red)
        ctx.beginPath();
        ctx.moveTo(0, zeroY);
        for (let i = 0; i < n; i++) {
            const x = i * xStep;
            const y = H - ((scores[i] - minS) / (maxS - minS)) * H;
            const clampY = Math.max(y, zeroY);
            ctx.lineTo(x, clampY);
        }
        ctx.lineTo((n - 1) * xStep, zeroY);
        ctx.closePath();
        ctx.fillStyle = 'rgba(217, 83, 79, 0.2)';
        ctx.fill();
    }

    // Draw score line
    ctx.strokeStyle = '#e0e0e0';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
        const x = i * xStep;
        const y = H - ((scores[i] - minS) / (maxS - minS)) * H;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // Draw current score dot
    if (n > 0) {
        const lastX = (n - 1) * xStep;
        const lastY = H - ((scores[n - 1] - minS) / (maxS - minS)) * H;
        ctx.fillStyle = current >= 0 ? '#5cb85c' : '#d9534f';
        ctx.beginPath();
        ctx.arc(lastX, lastY, 3, 0, Math.PI * 2);
        ctx.fill();
    }
}

let isBusy = false;
let pendingAiTimer = null;
const pieceInfoCache = new Map();
let pieceInfoSeq = 0;

function cancelPendingAi() {
    if (pendingAiTimer) {
        clearTimeout(pendingAiTimer);
        pendingAiTimer = null;
    }
}

function closePromoDialog() {
    pendingPromo = null;
    document.getElementById('promo-dialog').classList.remove('show');
    document.getElementById('choice-dialog').classList.remove('show');
    document.getElementById('overlay').classList.remove('show');
}

async function fetchState() {
    const res = await fetch('/api/state');
    const data = await res.json();
    gameMode = data.mode;
    humanColor = data.human_color;
    const modeEl = document.getElementById('mode-select');
    const colorEl = document.getElementById('color-select');
    if (modeEl && data.mode) modeEl.value = data.mode;
    if (colorEl && data.human_color !== undefined) colorEl.value = String(data.human_color);
    renderBoard(data);
}

async function onCellClick(r, c) {
    if (!boardState || isBusy) return;
    if (boardState.game_result || boardState.game_over) return;

    // In non-human modes, clicks do nothing
    if (gameMode === 'random_vs_random' || gameMode === 'ai_vs_ai') return;

    // Only allow clicks when it's human's turn
    if (boardState.side_to_move !== humanColor) return;

    // Check if clicking a legal target (including igui target square in m.mid)
    // Igui moves have to == from, so match them only by their target (mid) square;
    // otherwise clicking the selected piece itself would trigger an igui capture.
    const matching = selectedSq ? legalMoves.filter(m => m.is_igui
        ? (m.mid && m.mid[0] === r && m.mid[1] === c)
        : (m.to[0] === r && m.to[1] === c)
    ) : [];
    if (matching.length > 0 && selectedSq) {
        // If multiple moves differ by is_igui or mid_sq, show disambiguation dialog
        const hasSpecialDisambig = matching.length > 1 && (
            matching.some(m => m.is_igui || m.mid)
        );
        if (hasSpecialDisambig) {
            openChoiceDialog(selectedSq, matching);
            return;
        }
        // Standard promote vs keep check
        const promoOption = matching.find(m => m.promotion);
        const noPromoOption = matching.find(m => !m.promotion);
        if (promoOption && noPromoOption) {
            pendingPromo = {
                from: selectedSq,
                to: promoOption.to,
                is_igui: promoOption.is_igui,
                mid: promoOption.mid || null,
            };
            const piece = boardState.board[selectedSq[0]][selectedSq[1]];
            document.getElementById('promo-text').textContent =
                `${piece.name} (${piece.piece}) can promote.`;
            document.getElementById('promo-dialog').classList.add('show');
            document.getElementById('overlay').classList.add('show');
            return;
        }
        const t = matching[0];
        await makeMove(selectedSq[0], selectedSq[1], t.to[0], t.to[1], t.promotion, t.is_igui, t.mid || null);
        return;
    }

    // Select a piece
    const piece = boardState.board[r][c];
    if (piece && piece.color === humanColor) {
        selectedSq = [r, c];
        // Fetch legal moves for this piece
        const res = await fetch(`/api/moves?r=${r}&c=${c}`);
        const data = await res.json();
        legalMoves = data.moves || [];
        renderBoard(boardState);
        // Show piece info
        showPieceInfo(piece.piece);
    } else {
        selectedSq = null;
        legalMoves = [];
        renderBoard(boardState);
    }
}

async function onCellHover(r, c) {
    if (!boardState) return;
    const piece = boardState.board[r][c];
    if (piece) {
        showPieceInfo(piece.piece);
    }
}

async function showPieceInfo(abbrev) {
    const seq = ++pieceInfoSeq;
    let info = pieceInfoCache.get(abbrev);
    if (!info) {
        const res = await fetch(`/api/piece-info?abbrev=${encodeURIComponent(abbrev)}`);
        info = await res.json();
        pieceInfoCache.set(abbrev, info);
    }
    if (seq !== pieceInfoSeq) return;
    const container = document.getElementById('piece-info-content');
    container.textContent = '';
    const addLine = (cls, text) => {
        const d = document.createElement('div');
        d.className = cls;
        d.textContent = text;
        container.appendChild(d);
    };
    addLine('piece-name', info.name);
    addLine('piece-detail', `Abbrev: ${info.abbrev}`);
    addLine('piece-detail', `Value: ${info.value}`);
    if (info.promotes_to) addLine('piece-detail', `Promotes to: ${info.promotes_to}`);
    addLine('piece-detail', `Slides: ${info.slide_directions} dirs, Jumps: ${info.jump_destinations}`);
    if (info.specials && info.specials.length > 0) {
        addLine('piece-detail', `Special: ${info.specials.join(', ')}`);
    }
}

function openChoiceDialog(fromSq, options) {
    const piece = boardState.board[fromSq[0]][fromSq[1]];
    document.getElementById('choice-text').textContent =
        `${piece.name} (${piece.piece}) has multiple legal moves for this square:`;
    const container = document.getElementById('choice-buttons');
    container.textContent = '';
    for (const opt of options) {
        const btn = document.createElement('button');
        let label;
        if (opt.is_igui) {
            const m = opt.mid ? `(${opt.mid[0]},${opt.mid[1]})` : '';
            label = `Igui: capture ${opt.captured || 'piece'} at ${m} in place`;
        } else if (opt.mid) {
            label = `2-step via (${opt.mid[0]},${opt.mid[1]}) to (${opt.to[0]},${opt.to[1]})`;
        } else {
            label = `Move to (${opt.to[0]},${opt.to[1]})`;
        }
        if (opt.promotion) label += ' [Promote]';
        btn.textContent = label;
        btn.onclick = async () => {
            closeChoiceDialog();
            await makeMove(fromSq[0], fromSq[1], opt.to[0], opt.to[1],
                           opt.promotion, opt.is_igui, opt.mid || null);
        };
        container.appendChild(btn);
    }
    document.getElementById('choice-dialog').classList.add('show');
    document.getElementById('overlay').classList.add('show');
}

function closeChoiceDialog() {
    document.getElementById('choice-dialog').classList.remove('show');
    document.getElementById('overlay').classList.remove('show');
}

async function doPromo(yes) {
    document.getElementById('promo-dialog').classList.remove('show');
    document.getElementById('overlay').classList.remove('show');
    if (pendingPromo) {
        await makeMove(pendingPromo.from[0], pendingPromo.from[1],
                       pendingPromo.to[0], pendingPromo.to[1], yes,
                       pendingPromo.is_igui ?? false, pendingPromo.mid ?? null);
        pendingPromo = null;
    }
}

function getAiDepth() {
    return parseInt(document.getElementById('ai-depth').value);
}

function isHumanMode() {
    return gameMode === 'human_vs_random' || gameMode === 'human_vs_ai';
}

async function makeMove(fr, fc, tr, tc, promotion, is_igui = false, mid = null) {
    if (isBusy) return;
    isBusy = true;
    try {
        const payload = {from: [fr, fc], to: [tr, tc], promotion, is_igui: !!is_igui};
        if (mid) payload.mid = mid;
        const res = await fetch('/api/move', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (data.ok) {
            lastMove = {from: [fr, fc], to: [tr, tc]};
            selectedSq = null;
            legalMoves = [];
            renderBoard(data);
            // Trigger AI/random response after short delay
            if (!data.game_result && !data.game_over && isHumanMode()) {
                document.getElementById('status').textContent = 'Thinking...';
                cancelPendingAi();
                pendingAiTimer = setTimeout(() => {
                    pendingAiTimer = null;
                    aiMove();
                }, 100);
            }
        } else if (data.error) {
            document.getElementById('status').textContent = data.error;
        }
    } finally {
        isBusy = false;
    }
}

async function aiMove() {
    if (isBusy) return;
    if (boardState && (boardState.game_result || boardState.game_over)) return;
    isBusy = true;
    try {
        let depth = 0;
        if (gameMode === 'human_vs_ai' || gameMode === 'ai_vs_ai') {
            depth = getAiDepth();
        }
        // Time limit: 30s for depth <= 3, 60s for depth 4-5
        const timeLimit = depth >= 4 ? 60000 : 30000;
        document.getElementById('status').textContent = depth > 0
            ? `Searching depth ${depth}...` : 'Thinking...';
        const res = await fetch('/api/ai-move', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({depth, time_limit: timeLimit})
        });
        const data = await res.json();
        if (data.ok && data.last_move) {
            lastMove = data.last_move;
            selectedSq = null;
            legalMoves = [];
            renderBoard(data);
        } else {
            stopAuto();
            document.getElementById('status').textContent = data.error || 'AI move failed';
            await fetchState();
        }
    } finally {
        isBusy = false;
    }
}

async function newGame() {
    const mode = document.getElementById('mode-select').value;
    const color = parseInt(document.getElementById('color-select').value);
    stopAuto();
    cancelPendingAi();
    closePromoDialog();
    lastMove = null;
    selectedSq = null;
    legalMoves = [];
    await fetch('/api/new-game', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({mode, human_color: color})
    });
    await fetchState();

    // If human plays White, trigger opponent's first move
    if (isHumanMode() && color === 1) {
        pendingAiTimer = setTimeout(() => {
            pendingAiTimer = null;
            aiMove();
        }, 300);
    }
}

async function undoMove() {
    stopAuto();
    cancelPendingAi();
    closePromoDialog();
    await fetch('/api/undo', {method: 'POST'});
    lastMove = null;
    selectedSq = null;
    legalMoves = [];
    await fetchState();
}

async function downloadRecord() {
    const res = await fetch('/api/record');
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'taikyoku_game.tsv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function toggleAuto() {
    if (autoPlay) {
        stopAuto();
    } else {
        startAuto();
    }
}

function startAuto() {
    autoPlay = true;
    document.getElementById('auto-btn').classList.add('active');
    document.getElementById('auto-btn').textContent = 'Stop';
    autoTick();
}

function stopAuto() {
    autoPlay = false;
    if (autoTimer) clearTimeout(autoTimer);
    autoTimer = null;
    document.getElementById('auto-btn').classList.remove('active');
    document.getElementById('auto-btn').textContent = 'Auto Play';
}

async function autoTick() {
    if (!autoPlay) return;
    if (boardState && (boardState.game_result || boardState.game_over)) { stopAuto(); return; }

    if (gameMode === 'random_vs_random' || gameMode === 'ai_vs_ai') {
        await aiMove();
    } else if (gameMode === 'human_vs_random' || gameMode === 'human_vs_ai') {
        // Only auto-move if it's AI's turn
        if (boardState && boardState.side_to_move !== humanColor) {
            await aiMove();
        }
    }

    if (!autoPlay || (boardState && (boardState.game_result || boardState.game_over))) {
        stopAuto();
        return;
    }
    const speed = parseInt(document.getElementById('speed').value);
    document.getElementById('speed-label').textContent = speed + 'ms';
    autoTimer = setTimeout(autoTick, speed);
}

// Speed slider update
document.getElementById('speed').addEventListener('input', () => {
    document.getElementById('speed-label').textContent =
        document.getElementById('speed').value + 'ms';
});

// Initialize
buildBoard();
fetchState();
</script>

</body>
</html>
"""


# ============================================================
# Main
# ============================================================
def main():
    parser = argparse.ArgumentParser(description="Taikyoku Shogi Web GUI")
    parser.add_argument("port", nargs="?", type=int, default=int(os.environ.get("PORT", 3939)),
                        help="Port to listen on (default: 3939 or $PORT)")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                        help="Bind address (default: 127.0.0.1; use 0.0.0.0 for LAN access)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), GameHandler)
    server.daemon_threads = True
    display_host = "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    print(f"Taikyoku Shogi Web GUI")
    print(f"Listening on {args.host}:{args.port} — open http://{display_host}:{args.port} in your browser")
    print(f"Press Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.shutdown()


if __name__ == '__main__':
    main()
