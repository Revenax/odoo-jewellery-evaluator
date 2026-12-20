# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPearlStone(TransactionCase):
    def _piece(self, jtype="diamond_jewellery"):
        return self.env["product.template"].create(
            {
                "name": "PEARL-TEST",
                "jewellery_type": jtype,
                "gold_purity": "18K",
                "jewellery_weight_g": 5.0,
            }
        )

    def test_pearl_has_no_price_and_no_carat(self):
        p = self._piece()
        s = self.env["jewellery.stone"].create(
            {
                "product_tmpl_id": p.id,
                "stone_kind": "pearl",
                "quantity": 3,
                "weight_g": 4.2,
                "pearl_color": "White",
            }
        )
        self.assertEqual(s.total_price_usd, 0)
        self.assertEqual(s.total_carat, 0)
        self.assertEqual(s.invoice_display, "3 Pearls 4.20G")

    def test_pearl_needs_weight(self):
        p = self._piece()
        with self.assertRaises(ValidationError):
            self.env["jewellery.stone"].create(
                {"product_tmpl_id": p.id, "stone_kind": "pearl", "quantity": 1, "weight_g": 0}
            )

    def test_diamond_still_needs_carat(self):
        p = self._piece()
        with self.assertRaises(ValidationError):
            self.env["jewellery.stone"].create({"product_tmpl_id": p.id, "quantity": 1, "carat": 0})

    def test_gross_includes_pearls(self):
        p = self._piece()
        self.env["jewellery.stone"].create(
            [
                {"product_tmpl_id": p.id, "carat": 0.05, "quantity": 10, "shape": "Round"},
                {"product_tmpl_id": p.id, "stone_kind": "pearl", "quantity": 3, "weight_g": 4.2},
            ]
        )
        self.assertAlmostEqual(p.diamond_weight_g, 0.1)
        self.assertAlmostEqual(p.pearl_weight_g, 4.2)
        self.assertAlmostEqual(p.gross_jewellery_weight_g, 9.3)
        self.assertEqual(p.invoice_diamond_note, "10 DR 0.5CT + 3 Pearls 4.20G")

    def test_loose_pearl(self):
        p = self.env["product.template"].create(
            {"name": "PS-TEST", "jewellery_type": "loose_pearl"}
        )
        self.env["jewellery.stone"].create(
            {"product_tmpl_id": p.id, "stone_kind": "pearl", "quantity": 1, "weight_g": 1.5}
        )
        self.assertAlmostEqual(p.gross_jewellery_weight_g, 1.5)
        self.assertFalse(p.is_diamond_jewellery_product)
        self.assertFalse(p.is_gold_product)
        self.assertEqual(p.diamond_min_sale_price, 0)
