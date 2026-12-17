# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

import importlib.util
import os

import pytest

_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "jewellery_evaluator", "utils.py")
)
_spec = importlib.util.spec_from_file_location("utils_sc_sync", _path)
utils = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(utils)
stock_count_channel = utils.stock_count_channel
stock_count_recalibrate_plan = utils.stock_count_recalibrate_plan


def test_stock_count_channel():
    assert stock_count_channel("take", 10) == "jewellery_sc_take_10"
    assert stock_count_channel("count", 55) == "jewellery_sc_count_55"
    with pytest.raises(ValueError):
        stock_count_channel("other", 1)


def test_recalibrate_removes_gone_adds_new_keeps_scans():
    live = [(101, "GBF8"), (103, "GBF8"), (201, "GRL8")]
    open_counts = [{"id": 1, "prefix": "GBF8"}, {"id": 2, "prefix": "GCF8"}]
    open_lines = [
        {
            "id": 10,
            "count_id": 1,
            "prefix": "GBF8",
            "product_id": 101,
            "status": "found",
            "reason": "",
        },
        {
            "id": 11,
            "count_id": 1,
            "prefix": "GBF8",
            "product_id": 102,
            "status": "to_find",
            "reason": "",
        },
        {
            "id": 12,
            "count_id": 2,
            "prefix": "GCF8",
            "product_id": 301,
            "status": "found",
            "reason": "",
        },
    ]
    plan = stock_count_recalibrate_plan(live, open_lines, open_counts=open_counts)
    assert plan["remove_line_ids"] == [11, 12]
    assert plan["promote_line_ids"] == []
    assert plan["add_by_prefix"] == {"GBF8": [103], "GRL8": [201]}
    assert plan["empty_count_ids"] == [2]


def test_recalibrate_promotes_on_hand_not_in_this_count_extras():
    live = [(101, "GNF8"), (102, "GNF8")]
    open_counts = [{"id": 1, "prefix": "GNF8"}]
    open_lines = [
        {
            "id": 20,
            "count_id": 1,
            "prefix": "GNF8",
            "product_id": 101,
            "status": "unexpected",
            "reason": "not in this count",
        },
        {
            "id": 21,
            "count_id": 1,
            "prefix": "GNF8",
            "product_id": 102,
            "status": "unexpected",
            "reason": "wrong prefix",
        },
        {
            "id": 22,
            "count_id": 1,
            "prefix": "GNF8",
            "product_id": 999,
            "status": "unexpected",
            "reason": "sold / no stock in Odoo",
        },
    ]
    plan = stock_count_recalibrate_plan(live, open_lines, open_counts=open_counts)
    assert plan["promote_line_ids"] == [20]
    assert plan["remove_line_ids"] == []
    assert plan["add_by_prefix"] == {}
    assert plan["empty_count_ids"] == []


def test_recalibrate_skips_done_mini_products():
    live = [(101, "GBF8"), (201, "DBL8")]
    open_counts = [{"id": 1, "prefix": "GBF8"}]
    open_lines = [
        {
            "id": 10,
            "count_id": 1,
            "prefix": "GBF8",
            "product_id": 101,
            "status": "to_find",
            "reason": "",
        },
    ]
    plan = stock_count_recalibrate_plan(
        live, open_lines, open_counts=open_counts, done_product_ids={201}
    )
    assert plan["add_by_prefix"] == {}
    assert plan["remove_line_ids"] == []
    assert plan["empty_count_ids"] == []
