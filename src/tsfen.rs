//! TSFEN notation for Taikyoku Shogi positions.
//!
//! Format: `rank/rank/.../rank side move_number`
//!
//! - 36 ranks separated by `/`, from row 0 (top) to row 35 (bottom)
//! - Each rank lists pieces left to right; empty squares use numbers (like FEN)
//! - Black pieces: uppercase; White pieces: lowercase
//! - Single-char abbreviations: bare letter (e.g., `P`, `K`, `r`, `b`)
//! - Multi-char abbreviations: wrapped in parentheses (e.g., `(CP)`, `(dh)`)
//! - Side to move: `b` (Black) or `w` (White)
//! - Move number: integer starting at 1

use crate::types::*;
use crate::pieces;
use crate::board::Board;

/// Reject positions that exceed the board's fixed-size piece and royal lists,
/// which would otherwise be truncated silently.
fn check_capacity(board: &Board) -> Result<(), String> {
    let mut pieces_per_side = [0usize; 2];
    let mut royals_per_side = [0usize; 2];
    for &cell in board.cells.iter() {
        if cell == EMPTY_CELL { continue; }
        let c = cell_color(cell) as usize;
        pieces_per_side[c] += 1;
        if pieces::is_royal(cell_piece(cell)) {
            royals_per_side[c] += 1;
        }
    }
    for (c, name) in [(BLACK as usize, "Black"), (WHITE as usize, "White")] {
        if pieces_per_side[c] > MAX_PIECES_PER_SIDE {
            return Err(format!("{} has {} pieces, at most {} allowed",
                               name, pieces_per_side[c], MAX_PIECES_PER_SIDE));
        }
        if royals_per_side[c] > MAX_ROYALS {
            return Err(format!("{} has {} royal pieces, at most {} allowed",
                               name, royals_per_side[c], MAX_ROYALS));
        }
    }
    Ok(())
}

/// Encode a board position as a TSFEN string.
pub fn to_tsfen(board: &Board) -> String {
    let mut ranks = Vec::with_capacity(BOARD_SIZE);
    for r in 0..BOARD_SIZE {
        ranks.push(encode_rank(board, r));
    }
    let side = if board.side_to_move == BLACK { 'b' } else { 'w' };
    format!("{} {} {}", ranks.join("/"), side, board.move_number)
}

/// Parse a TSFEN string into a Board. Returns `Err` with a message on failure.
pub fn from_tsfen(tsfen: &str) -> Result<Board, String> {
    let parts: Vec<&str> = tsfen.split_whitespace().collect();
    let rank_str = parts.first().copied().ok_or_else(|| "empty TSFEN".to_string())?;
    let side = parts.get(1).copied().unwrap_or("b");
    let side_to_move = match side {
        "b" => BLACK,
        "w" => WHITE,
        other => return Err(format!("invalid side to move: '{}'", other)),
    };
    let move_num: u32 = match parts.get(2) {
        Some(s) => {
            let n: u32 = s.parse().map_err(|_| format!("invalid move number: '{}'", s))?;
            if n == 0 {
                return Err("move number must be >= 1".to_string());
            }
            n
        }
        None => 1,
    };

    let mut board = Board::new();
    board.side_to_move = side_to_move;
    board.move_number = move_num;

    let ranks: Vec<&str> = rank_str.split('/').collect();
    if ranks.len() != BOARD_SIZE {
        return Err(format!("expected {} ranks, got {}", BOARD_SIZE, ranks.len()));
    }

    for (r, rank) in ranks.iter().enumerate() {
        decode_rank(&mut board, r, rank)?;
    }

    check_capacity(&board)?;
    board.rebuild_lists_pub();
    Ok(board)
}

fn encode_rank(board: &Board, row: usize) -> String {
    let mut parts = String::new();
    let mut empty = 0u32;

    for c in 0..BOARD_SIZE {
        let cell = board.cells[row * BOARD_SIZE + c];
        if cell == EMPTY_CELL {
            empty += 1;
        } else {
            if empty > 0 {
                parts.push_str(&empty.to_string());
                empty = 0;
            }
            let pt = cell_piece(cell);
            let color = cell_color(cell);
            let abbrev = pieces::abbrev(pt);
            encode_piece(&mut parts, abbrev, color);
        }
    }
    if empty > 0 {
        parts.push_str(&empty.to_string());
    }
    parts
}

fn encode_piece(out: &mut String, abbrev: &str, color: u8) {
    // Black = uppercase, White = lowercase
    let s: String = if color == BLACK {
        abbrev.to_uppercase()
    } else {
        abbrev.to_lowercase()
    };

    if abbrev.len() == 1 {
        out.push_str(&s);
    } else {
        out.push('(');
        out.push_str(&s);
        out.push(')');
    }
}

fn decode_rank(board: &mut Board, row: usize, rank_str: &str) -> Result<(), String> {
    let bytes = rank_str.as_bytes();
    let n = bytes.len();
    let mut col = 0usize;
    let mut i = 0usize;

    while i < n {
        if col >= BOARD_SIZE {
            return Err(format!("rank {} exceeds {} squares", row, BOARD_SIZE));
        }
        let ch = bytes[i] as char;

        if ch.is_ascii_digit() {
            // Empty squares
            let start = i;
            while i < n && (bytes[i] as char).is_ascii_digit() {
                i += 1;
            }
            let count: usize = rank_str[start..i].parse()
                .map_err(|_| format!("invalid number in rank {}", row))?;
            if count == 0 {
                return Err(format!("zero empty count in rank {}", row));
            }
            col = col.checked_add(count)
                .filter(|&c| c <= BOARD_SIZE)
                .ok_or_else(|| format!("rank {} exceeds {} squares", row, BOARD_SIZE))?;
        } else if ch == '(' {
            // Multi-character abbreviation
            i += 1; // skip '('
            let start = i;
            while i < n && bytes[i] != b')' {
                i += 1;
            }
            if i >= n {
                return Err(format!("unclosed parenthesis in rank {}", row));
            }
            let abbrev_raw = &rank_str[start..i];
            if abbrev_raw.is_empty() {
                return Err(format!("empty piece token in rank {}", row));
            }
            i += 1; // skip ')'

            let (color, abbrev) = parse_piece_token(abbrev_raw);
            let pt = pieces::find_by_abbrev(&abbrev)
                .ok_or_else(|| format!("unknown piece '{}' in rank {}", abbrev, row))?;
            let sq = row * BOARD_SIZE + col;
            board.cells[sq] = make_cell(pt, color);
            col += 1;
        } else if ch.is_ascii_alphabetic() {
            // Single character piece
            let color = if ch.is_ascii_uppercase() { BLACK } else { WHITE };
            let abbrev = ch.to_ascii_uppercase().to_string();
            let pt = pieces::find_by_abbrev(&abbrev)
                .ok_or_else(|| format!("unknown piece '{}' in rank {}", abbrev, row))?;
            let sq = row * BOARD_SIZE + col;
            board.cells[sq] = make_cell(pt, color);
            col += 1;
            i += 1;
        } else {
            return Err(format!("unexpected character '{}' in rank {}", ch, row));
        }
    }
    if col != BOARD_SIZE {
        return Err(format!("rank {} has {} squares, expected {}", row, col, BOARD_SIZE));
    }
    Ok(())
}

/// Parse a piece token (from inside parens or single char) into (color, uppercase_abbrev).
fn parse_piece_token(token: &str) -> (u8, String) {
    let first_alpha = token.chars().find(|c| c.is_ascii_alphabetic());
    let color = match first_alpha {
        Some(c) if c.is_ascii_uppercase() => BLACK,
        _ => WHITE,
    };
    (color, token.to_ascii_uppercase())
}
