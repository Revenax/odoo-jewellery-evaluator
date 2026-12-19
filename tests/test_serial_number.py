# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

import importlib.util
import os

_path = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "jewellery_evaluator", "utils.py")
)
_spec = importlib.util.spec_from_file_location("utils_serial", _path)
utils = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(utils)


def test_format_serial_number():
    assert utils.format_serial_number(None) == ""
    assert utils.format_serial_number("") == ""
    assert utils.format_serial_number("   \t\n ") == ""
    assert utils.format_serial_number("  BTC-004921  ") == "BTC-004921"
    assert utils.format_serial_number("SN  1234\t5678") == "SN 1234 5678"
