from __future__ import annotations

from typing import List, Tuple

from azure.ai.documentintelligence.models import DocumentTable, DocumentTableCell


def _build_matrix(table: DocumentTable) -> list[list[str]]:
    cells: list[DocumentTableCell] = list(table.cells or [])
    if not cells:
        return []

    max_row = 0
    max_col = 0
    for cell in cells:
        row_span = getattr(cell, "row_span", None) or 1
        col_span = getattr(cell, "column_span", None) or 1
        row_end = cell.row_index + row_span
        col_end = cell.column_index + col_span
        max_row = max(max_row, row_end)
        max_col = max(max_col, col_end)

    matrix: list[list[str]] = [["" for _ in range(max_col)] for _ in range(max_row)]

    for cell in cells:
        row_span = getattr(cell, "row_span", None) or 1
        col_span = getattr(cell, "column_span", None) or 1
        content = (cell.content or "").strip()
        for r in range(cell.row_index, cell.row_index + row_span):
            for c in range(cell.column_index, cell.column_index + col_span):
                if 0 <= r < max_row and 0 <= c < max_col and not matrix[r][c]:
                    matrix[r][c] = content

    return matrix


def _apply_span_heuristics(matrix: list[list[str]]) -> None:
    """
    Minimal heuristics when Azure omits row/column spans.

    If a row is almost identical to the previous row except for some empty cells,
    we copy the corresponding values from the previous row.
    This never invents new values – it only duplicates existing ones.
    """
    if not matrix:
        return

    # Keep a copy of the original matrix for later column-level analysis.
    original = [row[:] for row in matrix]

    for r in range(1, len(matrix)):
        row = matrix[r]
        prev = matrix[r - 1]
        if not any(row) or not any(prev):
            continue

        differences = 0
        for c, (cur_val, prev_val) in enumerate(zip(row, prev)):
            if cur_val and cur_val != prev_val:
                differences += 1
        if differences > 1:
            continue

        for c, (cur_val, prev_val) in enumerate(zip(row, prev)):
            if not cur_val and prev_val:
                row[c] = prev_val

    row_count = len(matrix)
    col_count = len(matrix[0])

    # First, simple fill-down for empty cells in a column when other cells
    # in the same row have content.
    for c in range(col_count):
        last_value = ""
        for r in range(row_count):
            value = matrix[r][c].strip()
            if value:
                last_value = value
            else:
                if last_value and any(cell.strip() for idx, cell in enumerate(matrix[r]) if idx != c):
                    matrix[r][c] = last_value

    # Precompute columns that are constant across all non-empty rows.
    constant_columns: set[int] = set()
    for c in range(col_count):
        values = {matrix[r][c].strip() for r in range(row_count) if matrix[r][c].strip()}
        if len(values) == 1:
            constant_columns.add(c)

    # Descriptor-column heuristic (token-based):
    # For columns whose values are made up of a small, shared set of tokens
    # (e.g. "Max.", "60 bulan") and which co-exist with at least one other
    # constant column (like "10%"), normalize all rows to the canonical
    # phrase constructed from the distinct tokens in order of first appearance.
    for c in range(col_count):
        col_vals = [matrix[r][c].strip() for r in range(row_count)]
        non_empty_vals = [v for v in col_vals if v]
        if len(non_empty_vals) <= 1:
            continue

        # Build ordered list of unique tokens.
        tokens_global: list[str] = []
        for v in non_empty_vals:
            for tok in v.split():
                if tok not in tokens_global:
                    tokens_global.append(tok)

        if len(tokens_global) <= 1 or len(tokens_global) > 6:
            continue

        # Require some variability in values (at least 2 distinct strings),
        # and at least one row that already contains multiple tokens so we
        # don't turn simple categorical columns into phrases.
        distinct_vals = list(dict.fromkeys(non_empty_vals))
        if len(distinct_vals) < 2:
            continue

        has_multi_token_value = any(len(v.split()) >= 2 for v in non_empty_vals)
        if not has_multi_token_value:
            continue

        # Require at least one other constant column as a "partner" signal,
        # to avoid applying this heuristic in generic tables.
        has_constant_partner = any((cc != c) for cc in constant_columns)
        if not has_constant_partner:
            continue

        canonical = " ".join(tokens_global).strip()
        if not canonical:
            continue

        for r in range(row_count):
            if not col_vals[r]:
                # Fill only if row has other data.
                if any(matrix[r][cc].strip() for cc in range(col_count) if cc != c):
                    matrix[r][c] = canonical
            else:
                # If value uses only known tokens, normalize it as well.
                tokens = col_vals[r].split()
                if all(tok in tokens_global for tok in tokens):
                    matrix[r][c] = canonical


def _is_header_like(row: list[str]) -> bool:
    if not row or not any(cell.strip() for cell in row):
        return False

    text_cells = 0
    digit_cells = 0
    for cell in row:
        stripped = cell.strip()
        if not stripped:
            continue
        has_alpha = any(ch.isalpha() for ch in stripped)
        has_digit = any(ch.isdigit() for ch in stripped)
        if has_alpha:
            text_cells += 1
        if has_digit:
            digit_cells += 1

    if text_cells == 0:
        return False

    return text_cells >= digit_cells


def _split_header_rows(matrix: list[list[str]]) -> Tuple[list[str], list[list[str]]]:
    if not matrix:
        return [], []

    first_non_empty_index = None
    for idx, row in enumerate(matrix):
        if any(cell.strip() for cell in row):
            first_non_empty_index = idx
            break

    if first_non_empty_index is None:
        return [], []

    header_row = matrix[first_non_empty_index]
    if _is_header_like(header_row):
        header = [cell.strip() for cell in header_row]
        data_rows = [r[:] for r in matrix[first_non_empty_index + 1 :]]
    else:
        header = []
        data_rows = [r[:] for r in matrix[first_non_empty_index:]]

    # Filter out completely empty rows.
    data_rows = [row for row in data_rows if any(cell.strip() for cell in row)]
    return header, data_rows


def normalize_table(
    table: DocumentTable,
    *,
    table_ref: str,
    page_number: int,
) -> dict:
    """
    Normalize a DocumentTable into the required JSON structure.
    """
    matrix = _build_matrix(table)
    if matrix:
        _apply_span_heuristics(matrix)

    header, rows = _split_header_rows(matrix)

    row_count = len(rows)
    col_count = max((len(r) for r in rows), default=0)

    # Ensure rectangular shape for data rows.
    normalized_rows: List[List[str]] = []
    for row in rows:
        padded = row + [""] * (col_count - len(row))
        normalized_rows.append([cell.strip() for cell in padded])

    normalized_header = [cell.strip() for cell in header] if header else []

    return {
        "table_ref": table_ref,
        "page": page_number,
        "header": normalized_header,
        "rows": normalized_rows,
        "structure": {
            "normalized": True,
            "row_count": row_count,
            "column_count": col_count,
        },
    }
