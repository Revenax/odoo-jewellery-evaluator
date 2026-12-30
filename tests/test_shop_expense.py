# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Register Expense window: which accounts it may use and which amounts it takes."""

import importlib.util
import os

import pytest

_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "jewellery_evaluator", "utils.py")
)
_spec = importlib.util.spec_from_file_location("utils_expense", _path)
utils = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(utils)


@pytest.mark.parametrize("code", ["400016", "400028", "400044", "400047"])
def test_running_costs_are_allowed(code):
    assert utils.is_shop_expense_account(code, "expense")


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("400071", "expense"),  # inventory loss
        ("400112", "expense"),  # manufacturing loss
        ("400123", "expense"),  # purity difference
        ("999001", "expense"),  # cash difference
        ("400211", "expense_direct_cost"),
        ("400064", "expense_depreciation"),
        ("105001", "asset_cash"),
        (False, "expense"),
        (None, None),
    ],
)
def test_other_accounts_are_refused(code, kind):
    assert not utils.is_shop_expense_account(code, kind)


@pytest.mark.parametrize(("typed", "amount"), [(150, 150.0), ("99.999", 100.0), (0.01, 0.01)])
def test_amount(typed, amount):
    assert utils.expense_amount(typed) == amount


@pytest.mark.parametrize("bad", [0, -5, 0.001, None, "", "abc", float("nan"), float("inf")])
def test_bad_amount_is_refused(bad):
    with pytest.raises(ValueError):
        utils.expense_amount(bad)
