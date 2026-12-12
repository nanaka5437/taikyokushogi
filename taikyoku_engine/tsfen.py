"""TSFEN notation for Taikyoku Shogi positions.

Format: rank/rank/.../rank side move_number

Each rank lists pieces left to right. Empty squares use numbers (like FEN).
Piece format: Color prefix (uppercase=Black, lowercase=White) + abbreviation.
Multi-character abbreviations are wrapped: e.g., (CP) for Crown Prince.

Example fragment: L(TS)(RR)W... for Black's back rank.
"""

from .pieces import BOARD_SIZE, BLACK, WHITE, PIECE_NAME
from .board import TaikyokuBoard


def to_tsfen(board: TaikyokuBoard) -> str:
    """Convert board position to TSFEN string."""
    ranks = []
    for r in range(BOARD_SIZE):
        rank_str = _encode_rank(board, r)
        ranks.append(rank_str)

    side = 'b' if board.side_to_move == BLACK else 'w'
    return f"{'/'.join(ranks)} {side} {board.move_number}"


def from_tsfen(tsfen: str) -> TaikyokuBoard:
    """Parse TSFEN string into a TaikyokuBoard."""
    parts = tsfen.strip().split()
    if not parts:
        raise ValueError("Empty TSFEN string")
    rank_str = parts[0]
    side = parts[1] if len(parts) > 1 else 'b'
    if side not in ('b', 'w'):
        raise ValueError(f"Invalid side to move: {side!r}")
    if len(parts) > 2:
        try:
            move_num = int(parts[2])
        except ValueError as exc:
            raise ValueError(f"Invalid move number: {parts[2]!r}") from exc
        if move_num < 1:
            raise ValueError(f"Move number must be >= 1, got {move_num}")
    else:
        move_num = 1

    board = TaikyokuBoard()
    board.side_to_move = BLACK if side == 'b' else WHITE
    board.move_number = move_num

    ranks = rank_str.split('/')
    if len(ranks) != BOARD_SIZE:
        raise ValueError(f"Expected {BOARD_SIZE} ranks, got {len(ranks)}")

    for r, rank in enumerate(ranks):
        _decode_rank(board, r, rank)

    board._rebuild_indices()
    return board


def _encode_rank(board, row):
    """Encode a single rank as TSFEN."""
    parts = []
    empty_count = 0

    for c in range(BOARD_SIZE):
        cell = board.at(row, c)
        if cell is None:
            empty_count += 1
        else:
            if empty_count > 0:
                parts.append(str(empty_count))
                empty_count = 0
            piece, color = cell
            parts.append(_encode_piece(piece, color))

    if empty_count > 0:
        parts.append(str(empty_count))

    return ''.join(parts)


def _encode_piece(piece, color):
    """Encode a piece as TSFEN token.

    Black pieces: uppercase, White pieces: lowercase.
    Single-char abbreviations: just the char.
    Multi-char abbreviations: wrapped in parentheses.
    """
    if color == BLACK:
        s = piece.upper()
    else:
        s = piece.lower()

    if len(piece) == 1:
        return s
    else:
        return f"({s})"


def _decode_rank(board, row, rank_str):
    """Decode a TSFEN rank string and place pieces on the board."""
    col = 0
    i = 0
    n = len(rank_str)

    while i < n:
        if col >= BOARD_SIZE:
            raise ValueError(f"Rank {row} exceeds {BOARD_SIZE} squares")
        ch = rank_str[i]

        if ch.isdigit():
            # Empty squares
            num_str = ''
            while i < n and rank_str[i].isdigit():
                num_str += rank_str[i]
                i += 1
            count = int(num_str)
            if count <= 0 or col + count > BOARD_SIZE:
                raise ValueError(f"Invalid empty count {count} in rank {row}")
            col += count

        elif ch == '(':
            # Multi-character piece abbreviation
            i += 1  # skip '('
            abbrev = ''
            while i < n and rank_str[i] != ')':
                abbrev += rank_str[i]
                i += 1
            if i >= n:
                raise ValueError(f"Unclosed parenthesis in rank {row}")
            if not abbrev:
                raise ValueError(f"Empty piece token in rank {row}")
            i += 1  # skip ')'

            # Determine color from first alphabetic character
            first_alpha = next((c for c in abbrev if c.isalpha()), None)
            if first_alpha is None:
                raise ValueError(f"Invalid piece token {abbrev!r} in rank {row}")
            color = BLACK if first_alpha.isupper() else WHITE
            piece = abbrev.upper()
            if piece not in PIECE_NAME:
                raise ValueError(f"Unknown piece {piece!r} in rank {row}")

            board.set_piece(row, col, piece, color)
            col += 1

        elif ch.isalpha():
            # Single character piece
            color = BLACK if ch.isupper() else WHITE
            piece = ch.upper()
            if piece not in PIECE_NAME:
                raise ValueError(f"Unknown piece {piece!r} in rank {row}")

            board.set_piece(row, col, piece, color)
            col += 1
            i += 1

        else:
            raise ValueError(f"Unexpected character {ch!r} in rank {row}")

    if col != BOARD_SIZE:
        raise ValueError(f"Rank {row} has {col} squares, expected {BOARD_SIZE}")
