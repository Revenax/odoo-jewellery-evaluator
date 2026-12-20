# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Pearl stones: weights, invoice note, loose pearl weight/cost (utils only)."""

import importlib.util
import os

_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "jewellery_evaluator", "utils.py")
)
_spec = importlib.util.spec_from_file_location("utils", _path)
u = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(u)


def test_split_weights_diamonds_and_pearls():
    stones = [
        {"kind": "diamond", "carat": 0.05, "quantity": 10, "weight_g": 0},
        {"kind": "pearl", "carat": 0, "quantity": 3, "weight_g": 4.2},
    ]
    assert u.split_stone_weights(stones) == (0.1, 4.2)


def test_missing_kind_is_diamond():
    assert u.split_stone_weights([{"carat": 1.0, "quantity": 1}]) == (0.2, 0.0)


def test_pearl_carat_is_ignored():
    assert u.split_stone_weights(
        [{"kind": "pearl", "carat": 5, "quantity": 1, "weight_g": 1.5}]
    ) == (0.0, 1.5)


def test_pearl_note():
    stones = [
        {"kind": "pearl", "quantity": 3, "weight_g": 4.2, "color": "White"},
        {"kind": "diamond", "carat": 0.1, "quantity": 1},
    ]
    assert u.format_pearl_note(stones) == "3 Pearls 4.20G"


def test_pearl_note_single():
    assert (
        u.format_pearl_note([{"kind": "pearl", "quantity": 1, "weight_g": 1.5}]) == "1 Pearl 1.50G"
    )


def test_diamond_note_skips_pearls():
    stones = [
        {"kind": "pearl", "quantity": 3, "weight_g": 4.2, "shape": ""},
        {"kind": "diamond", "carat": 0.1, "quantity": 1, "shape": "Round"},
    ]
    assert u.format_diamond_note(stones) == "1 DR 0.1CT"


def test_loose_pearl_invoice_weight_shows_grams():
    assert u.format_invoice_weight("loose_pearl", 4.2) == "4.20"


def test_loose_pearl_has_no_cost():
    assert u.inventory_cost_egp("loose_pearl") is None


def test_pearl_colours():
    assert u.PEARL_COLORS == ("White", "Cream", "Pink", "Golden", "Black", "Grey", "Multicolour")
