"""
Pure-Python ISO/IEC 18004 QR Code Generator (Zero External Dependencies).

Supports Byte-mode encoding across Versions 1-10 at Error Correction Level M
(up to 213 UTF-8 bytes), including:
  - GF(256) (0x11d) Reed-Solomon parity generation & syndrome verification
  - Full ISO/IEC 18004 EC-M codeword & multi-block interleaving tables
  - Finder patterns, separators, alignment patterns (V2-V10), timing patterns, dark module
  - BCH(15,5) format information (XOR 0x5412) and V7-V10 BCH(18,6) version information
  - All 8 data masks with ISO/IEC 18004 penalty scoring
  - Crisp SVG output (#FFFFFF background + #000000 modules, shape-rendering="crispEdges")
"""

import base64
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# GF(256) Arithmetic with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
# ---------------------------------------------------------------------------

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        # Multiply poly by (x - alpha^i), where subtraction == XOR in GF(2^8)
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for idx, coeff in enumerate(poly):
            next_poly[idx] ^= coeff
            next_poly[idx + 1] ^= _gf_mul(coeff, root)
        poly = next_poly
    return poly


def _rs_compute_parity(data_cw: List[int], ec_count: int) -> List[int]:
    gen = _rs_generator_poly(ec_count)
    rem = list(data_cw) + [0] * ec_count
    for i in range(len(data_cw)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data_cw):]


def _rs_block_syndromes_zero(block_codewords: List[int], ec_count: int) -> bool:
    """Evaluates C(alpha^i) == 0 for i in 0..ec_count-1 over GF(256)."""
    for i in range(ec_count):
        root = _GF_EXP[i]
        acc = 0
        for cw in block_codewords:
            acc = _gf_mul(acc, root) ^ cw
        if acc != 0:
            return False
    return True


# ---------------------------------------------------------------------------
# ISO/IEC 18004 Tables for Versions 1-10, Error Correction Level M
# ---------------------------------------------------------------------------
# Format: version -> (total_cw, ec_cw_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw, rem_bits)
_EC_M_TABLE: Dict[int, Tuple[int, int, int, int, int, int, int]] = {
    1: (26, 10, 1, 16, 0, 0, 0),
    2: (44, 16, 1, 28, 0, 0, 7),
    3: (70, 26, 1, 44, 0, 0, 7),
    4: (100, 18, 2, 32, 0, 0, 7),
    5: (134, 24, 2, 43, 0, 0, 7),
    6: (172, 16, 4, 27, 0, 0, 7),
    7: (196, 18, 4, 31, 0, 0, 0),
    8: (242, 22, 2, 38, 2, 39, 0),
    9: (292, 22, 3, 36, 2, 37, 0),
    10: (346, 26, 4, 43, 1, 44, 0),
}

_ALIGNMENT_COORDS: Dict[int, List[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}


def _select_version_for_byte_length(byte_len: int) -> int:
    if byte_len < 0:
        raise ValueError("Payload length cannot be negative.")
    for ver in range(1, 11):
        total_cw, ec_per_blk, g1_b, g1_d, g2_b, g2_d, _ = _EC_M_TABLE[ver]
        total_data_cw = g1_b * g1_d + g2_b * g2_d
        cci_bits = 8 if ver <= 9 else 16
        capacity_bytes = (total_data_cw * 8 - 4 - cci_bits) // 8
        if byte_len <= capacity_bytes:
            return ver
    raise ValueError(
        f"Data length ({byte_len} bytes) exceeds Version 10-M Byte-mode capacity (213 bytes)."
    )


def _encode_data_codewords(payload: bytes, version: int) -> List[int]:
    _, _, g1_b, g1_d, g2_b, g2_d, _ = _EC_M_TABLE[version]
    total_data_cw = g1_b * g1_d + g2_b * g2_d
    total_data_bits = total_data_cw * 8
    cci_bits = 8 if version <= 9 else 16

    bits: List[int] = []

    def _append_bits(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Mode indicator: 0100 (Byte mode)
    _append_bits(0b0100, 4)
    # Character count indicator
    _append_bits(len(payload), cci_bits)
    # Data bytes
    for b in payload:
        _append_bits(b, 8)

    # Terminator (up to 4 zero bits)
    rem = total_data_bits - len(bits)
    if rem > 0:
        _append_bits(0, min(4, rem))

    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    # Convert to bytes
    data_cw: List[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[i : i + 8]:
            byte_val = (byte_val << 1) | b
        data_cw.append(byte_val)

    # Pad codewords alternating 0xEC, 0x11
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx])
        pad_idx ^= 1

    return data_cw


def _split_and_encode_blocks(
    data_cw: List[int], version: int
) -> Tuple[List[List[int]], List[List[int]]]:
    _, ec_per_blk, g1_b, g1_d, g2_b, g2_d, _ = _EC_M_TABLE[version]
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    offset = 0

    for _ in range(g1_b):
        blk = data_cw[offset : offset + g1_d]
        offset += g1_d
        data_blocks.append(blk)
        ec_blocks.append(_rs_compute_parity(blk, ec_per_blk))

    for _ in range(g2_b):
        blk = data_cw[offset : offset + g2_d]
        offset += g2_d
        data_blocks.append(blk)
        ec_blocks.append(_rs_compute_parity(blk, ec_per_blk))

    return data_blocks, ec_blocks


def _interleave_blocks(
    data_blocks: List[List[int]], ec_blocks: List[List[int]], rem_bits: int
) -> List[int]:
    interleaved: List[int] = []
    max_data_len = max((len(b) for b in data_blocks), default=0)
    for col in range(max_data_len):
        for blk in data_blocks:
            if col < len(blk):
                interleaved.append(blk[col])

    max_ec_len = max((len(b) for b in ec_blocks), default=0)
    for col in range(max_ec_len):
        for blk in ec_blocks:
            if col < len(blk):
                interleaved.append(blk[col])

    bitstream: List[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            bitstream.append((cw >> shift) & 1)
    bitstream.extend([0] * rem_bits)
    return bitstream


# ---------------------------------------------------------------------------
# BCH Format & Version Information
# ---------------------------------------------------------------------------

def _compute_format_bits(mask_id: int) -> int:
    # EC Level M = 00
    data = (0b00 << 3) | (mask_id & 0b111)
    rem = data << 10
    gen = 0b10100110111  # x^10 + x^8 + x^5 + x^4 + x^2 + x + 1
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= gen << shift
    return ((data << 10) | rem) ^ 0x5412


def _compute_version_bits(version: int) -> int:
    rem = version << 12
    gen = 0b1111100100101  # x^12 + x^11 + x^10 + x^9 + x^8 + x^5 + x^2 + 1
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= gen << shift
    return (version << 12) | rem


# ---------------------------------------------------------------------------
# Matrix Construction, Placement, Masking & Penalty Scoring
# ---------------------------------------------------------------------------

def _new_matrix(size: int) -> Tuple[List[List[int]], List[List[bool]]]:
    grid = [[0] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]
    return grid, is_func


def _set_func(grid: List[List[int]], is_func: List[List[bool]], r: int, c: int, val: int) -> None:
    grid[r][c] = 1 if val else 0
    is_func[r][c] = True


def _place_finder_and_separator(
    grid: List[List[int]], is_func: List[List[bool]], top: int, left: int, size: int
) -> None:
    for dr in range(-1, 8):
        r = top + dr
        if not (0 <= r < size):
            continue
        for dc in range(-1, 8):
            c = left + dc
            if not (0 <= c < size):
                continue
            if dr in (-1, 7) or dc in (-1, 7):
                _set_func(grid, is_func, r, c, 0)
            elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                _set_func(grid, is_func, r, c, 1)
            else:
                _set_func(grid, is_func, r, c, 0)


def _place_alignment_pattern(
    grid: List[List[int]], is_func: List[List[bool]], cr: int, cc: int
) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = cr + dr, cc + dc
            if is_func[r][c]:
                # Skip if overlapping a finder pattern
                continue
            val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
            _set_func(grid, is_func, r, c, val)


def _place_function_patterns(version: int) -> Tuple[List[List[int]], List[List[bool]]]:
    size = 4 * version + 17
    grid, is_func = _new_matrix(size)

    # Finder patterns + 1-module separators
    _place_finder_and_separator(grid, is_func, 0, 0, size)
    _place_finder_and_separator(grid, is_func, 0, size - 7, size)
    _place_finder_and_separator(grid, is_func, size - 7, 0, size)

    # Alignment patterns (V2-V10)
    coords = _ALIGNMENT_COORDS[version]
    for r_c in coords:
        for c_c in coords:
            # Skip positions overlapping the 3 finder patterns
            if (r_c <= 8 and c_c <= 8) or (r_c <= 8 and c_c >= size - 9) or (r_c >= size - 9 and c_c <= 8):
                continue
            _place_alignment_pattern(grid, is_func, r_c, c_c)

    # Timing patterns (row 6 and col 6)
    for i in range(8, size - 8):
        bit = 1 if (i % 2 == 0) else 0
        if not is_func[6][i]:
            _set_func(grid, is_func, 6, i, bit)
        if not is_func[i][6]:
            _set_func(grid, is_func, i, 6, bit)

    # Dark module at (4 * version + 9, 8)
    _set_func(grid, is_func, 4 * version + 9, 8, 1)

    # Reserve format info cells (will be filled per mask)
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(size - 8, size):
        is_func[8][i] = True
    for i in range(size - 7, size):
        is_func[i][8] = True

    # Version info for V7-V10
    if version >= 7:
        vbits = _compute_version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = size - 11 + (i % 3)
            b = i // 3
            _set_func(grid, is_func, a, b, bit)
            _set_func(grid, is_func, b, a, bit)

    return grid, is_func


def _write_format_info(grid: List[List[int]], size: int, mask_id: int) -> None:
    fbits = _compute_format_bits(mask_id)
    # Top-left strip & mirrored bottom-left / top-right strips
    # Bit 14 (MSB) -> Bit 0 (LSB)
    for idx in range(15):
        bit = (fbits >> (14 - idx)) & 1
        # First copy around top-left finder
        if idx < 6:
            grid[8][idx] = bit
        elif idx == 6:
            grid[8][7] = bit
        elif idx == 7:
            grid[8][8] = bit
        elif idx == 8:
            grid[7][8] = bit
        else:
            grid[14 - idx][8] = bit

        # Second copy on bottom-left (col 8) and top-right (row 8)
        if idx < 7:
            grid[size - 1 - idx][8] = bit
        else:
            grid[8][size - 15 + idx] = bit


def _place_data_bits(grid: List[List[int]], is_func: List[List[bool]], bitstream: List[int]) -> None:
    size = len(grid)
    bit_idx = 0
    total_bits = len(bitstream)
    upward = True
    col = size - 1

    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    if bit_idx < total_bits:
                        grid[r][c] = bitstream[bit_idx]
                        bit_idx += 1
                    else:
                        grid[r][c] = 0
        upward = not upward
        col -= 2


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    if mask_id == 7:
        return (((r + c) % 2 + (r * c) % 3) % 2) == 0
    raise ValueError(f"Unsupported mask_id: {mask_id}")


def _apply_mask(
    base_grid: List[List[int]], is_func: List[List[bool]], mask_id: int
) -> List[List[int]]:
    size = len(base_grid)
    masked = [row[:] for row in base_grid]
    for r in range(size):
        for c in range(size):
            if not is_func[r][c] and _mask_condition(mask_id, r, c):
                masked[r][c] ^= 1
    _write_format_info(masked, size, mask_id)
    return masked


def _compute_penalty_score(grid: List[List[int]]) -> int:
    size = len(grid)
    penalty = 0

    # N1: 5+ consecutive same-color modules in rows and columns
    for r in range(size):
        run_color = grid[r][0]
        run_len = 1
        for c in range(1, size):
            if grid[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = grid[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    for c in range(size):
        run_color = grid[0][c]
        run_len = 1
        for r in range(1, size):
            if grid[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = grid[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    # N2: 2x2 same-color blocks
    for r in range(size - 1):
        row0 = grid[r]
        row1 = grid[r + 1]
        for c in range(size - 1):
            v = row0[c]
            if v == row0[c + 1] and v == row1[c] and v == row1[c + 1]:
                penalty += 3

    # N3: finder-like 1:1:3:1:1 patterns with 4 light modules on either side
    pat_a = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    pat_b = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg == pat_a or seg == pat_b:
                penalty += 40
    for c in range(size):
        col_vals = [grid[r][c] for r in range(size)]
        for r in range(size - 10):
            seg = tuple(col_vals[r : r + 11])
            if seg == pat_a or seg == pat_b:
                penalty += 40

    # N4: dark module balance around 50%
    dark_count = sum(sum(row) for row in grid)
    total_modules = size * size
    pct = (dark_count * 100) / total_modules
    prev5 = int(pct // 5) * 5
    next5 = prev5 + 5
    k = min(abs(prev5 - 50) // 5, abs(next5 - 50) // 5)
    penalty += k * 10

    return penalty


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_qr_matrix(data: str) -> List[List[int]]:
    """Generates a QR Code matrix (0=light, 1=dark) for `data` (Versions 1-10, EC-M)."""
    payload = (data if isinstance(data, str) else str(data or "")).encode("utf-8")
    version = _select_version_for_byte_length(len(payload))
    _, _, _, _, _, _, rem_bits = _EC_M_TABLE[version]
    data_cw = _encode_data_codewords(payload, version)
    data_blocks, ec_blocks = _split_and_encode_blocks(data_cw, version)
    bitstream = _interleave_blocks(data_blocks, ec_blocks, rem_bits)

    base_grid, is_func = _place_function_patterns(version)
    _place_data_bits(base_grid, is_func, bitstream)

    best_grid: Optional[List[List[int]]] = None
    best_score: Optional[int] = None
    for mask_id in range(8):
        cand = _apply_mask(base_grid, is_func, mask_id)
        score = _compute_penalty_score(cand)
        if best_score is None or score < best_score:
            best_score = score
            best_grid = cand

    return best_grid if best_grid is not None else base_grid


def generate_qr_svg(data: str, module_size: int = 8, quiet_zone: int = 4) -> str:
    """Renders a crisp pure-white/black SVG QR code with shape-rendering="crispEdges"."""
    matrix = generate_qr_matrix(data)
    n = len(matrix)
    m_sz = max(1, int(module_size))
    qz = max(0, int(quiet_zone))
    total_px = (n + 2 * qz) * m_sz

    path_cmds: List[str] = []
    for r in range(n):
        row = matrix[r]
        y = (r + qz) * m_sz
        c = 0
        while c < n:
            if row[c]:
                start_c = c
                while c < n and row[c]:
                    c += 1
                run_w = (c - start_c) * m_sz
                x = (start_c + qz) * m_sz
                path_cmds.append(f"M{x} {y}h{run_w}v{m_sz}h-{run_w}z")
            else:
                c += 1

    path_d = "".join(path_cmds)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {total_px} {total_px}" '
        f'width="{total_px}" height="{total_px}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="{total_px}" height="{total_px}" fill="#FFFFFF"/>'
        f'<path d="{path_d}" fill="#000000"/>'
        f'</svg>'
    )


def generate_qr_data_uri(data: str, module_size: int = 8, quiet_zone: int = 4) -> str:
    """Returns a base64 `data:image/svg+xml;base64,...` URI for the QR code."""
    svg = generate_qr_svg(data, module_size=module_size, quiet_zone=quiet_zone)
    b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def verify_qr_rs_syndromes(data: str) -> bool:
    """Mathematically verifies that every Reed-Solomon block syndrome evaluates to 0."""
    payload = (data if isinstance(data, str) else str(data or "")).encode("utf-8")
    version = _select_version_for_byte_length(len(payload))
    _, ec_per_blk, _, _, _, _, _ = _EC_M_TABLE[version]
    data_cw = _encode_data_codewords(payload, version)
    data_blocks, ec_blocks = _split_and_encode_blocks(data_cw, version)
    for d_blk, e_blk in zip(data_blocks, ec_blocks):
        if not _rs_block_syndromes_zero(d_blk + e_blk, ec_per_blk):
            return False
    return True
