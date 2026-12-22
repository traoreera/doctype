"""Les conditions écrites par le constructeur du Desk, face au VRAI analyseur (`core/expr.py`).

`ui/src/lib/conditions.ts` montre une condition en lignes et la récrit : une erreur d'échappement ou de priorité changerait en silence
QUAND une règle se déclenche. `tests/vectors/condition_rows.json` est partagé avec `ui/tests/conditions.spec.ts` : là-bas on vérifie que le
Desk relit et récrit exactement ces textes, ici que chacun veut dire, pour le serveur, ce que les lignes affichent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from xcore_doctype.core.expr import ExprError, compile_expr

DOC = json.loads((Path(__file__).resolve().parents[1] / "vectors" / "condition_rows.json").read_text())
FIELDS = DOC["fields"]


def _ast(row: dict) -> dict:
    """L'arbre qu'une ligne DOIT donner, écrit ici sans passer par l'analyseur."""
    field, op, value = {"t": "field", "name": row["field"]}, row["op"], row["value"]
    if op == "set":
        return field
    if op == "unset":
        return {"t": "not", "x": field}
    if op in ("null", "notnull"):
        return {"t": "cmp", "op": "==" if op == "null" else "!=", "l": field, "r": {"t": "lit", "v": None}}
    if op in ("in", "not in"):
        return {"t": "in", "neg": op == "not in", "l": field, "r": {"t": "list", "items": [{"t": "lit", "v": v} for v in value]}}
    return {"t": "cmp", "op": op, "l": field, "r": {"t": "lit", "v": value}}


def _canonical(ast: dict) -> str:
    return json.dumps(ast, sort_keys=True)  # distingue `true` de `1`, que l'égalité de Python confond


@pytest.mark.parametrize("case", DOC["cases"], ids=lambda c: c["text"][:60])
def test_the_server_reads_what_the_rows_show(case):
    rows = [_ast(r) for r in case["rows"]]
    expected = rows[0] if len(rows) == 1 else {"t": "and" if case["mode"] == "all" else "or", "items": rows}
    for text in (case["text"], case.get("written", case["text"])):
        assert _canonical(compile_expr(text, FIELDS)) == _canonical(expected), text


@pytest.mark.parametrize("case", DOC["by_hand"], ids=lambda c: c["text"][:60])
def test_what_stays_by_hand_is_judged_by_the_server_alone(case):
    if case["valid"]:
        compile_expr(case["text"], FIELDS)
    else:
        with pytest.raises(ExprError):
            compile_expr(case["text"], FIELDS)
