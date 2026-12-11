# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

from odoo import api, fields, models

from ..utils import format_invoice_weight, invoice_print_units

# Same selections as product.template for display on invoice
GOLD_PURITY_SELECTION = [
    ('24K', '24K'),
    ('21K', '21K'),
    ('18K', '18K'),
    ('14K', '14K'),
    ('10K', '10K'),
]
GOLD_TYPE_SELECTION = [
    ('jewellery_local', 'Jewellery - Local'),
    ('jewellery_foreign', 'Jewellery - Foreign'),
    ('bars', 'Bars'),
]
JEWELLERY_TYPE_SELECTION = [
    ('gold_local', 'Gold - Local'),
    ('gold_foreign', 'Gold - Foreign'),
    ('gold_bars', 'Gold Bars'),
    ('diamond_jewellery', 'Diamond Jewellery'),
    ('center_stone', 'Center Stone'),
    ('loose_pearl', 'Loose Pearl'),
    ('silver', 'Silver'),
]
SILVER_PURITY_SELECTION = [
    ('999.0', '999.0'),
    ('999.9', '999.9'),
]


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    jewellery_serial_number = fields.Char(
        string='Serial Number',
        copy=False,
        help='Serial number for this item (printed under the description on the invoice).',
    )
    jewellery_type = fields.Selection(
        selection=JEWELLERY_TYPE_SELECTION,
        string='Jewellery Type',
        help='Jewellery type for this invoice line.',
    )
    jewellery_weight_g = fields.Float(
        string='Jewellery Weight (g)',
        digits=(16, 2),
        help='Jewellery weight in grams for this line.',
    )
    silver_purity = fields.Selection(
        selection=SILVER_PURITY_SELECTION,
        string='Silver Purity',
        help='Silver purity for this line.',
    )
    karat_display = fields.Char(
        string='Karat',
        compute='_compute_jewellery_display_fields',
        inverse='_inverse_karat_display',
        help='Unified karat display (gold purity, diamond karat, or silver purity).',
    )
    weight_display = fields.Char(
        string='Weight (g)',
        compute='_compute_jewellery_display_fields',
        inverse='_inverse_weight_display',
        help='Unified weight display in grams. Text, not a number, so a Center '
             'Stone (a loose diamond with no gold) can show a genuinely blank '
             'cell instead of 0.00.',
    )

    # One printed row per physical piece, so an invoice never shows a merged
    # quantity — see utils.invoice_print_units. Used by report_invoice_gold.
    jewellery_print_units = fields.Integer(compute='_compute_jewellery_print_units')

    @api.depends('display_type', 'quantity')
    def _compute_jewellery_print_units(self):
        for line in self:
            line.jewellery_print_units = invoice_print_units(line.display_type, line.quantity)

    gold_purity = fields.Selection(
        selection=GOLD_PURITY_SELECTION,
        string='Gold Purity',
        help='Gold purity (Karat) for this invoice line.',
    )
    gold_weight_g = fields.Float(
        string='Gold Weight (g)',
        digits=(16, 2),
        help='Gold weight in grams for this line.',
    )
    gold_type = fields.Selection(
        selection=GOLD_TYPE_SELECTION,
        string='Gold Type',
        help='Gold type for this line.',
    )
    gold_price_per_gram = fields.Float(
        string='Gold Price per Gram',
        digits=(16, 4),
        help='Gold price per gram at sale time.',
    )
    making_fee = fields.Float(
        string='Making Fee',
        digits=(16, 2),
        default=0.0,
        help='Making fee for this line.',
    )

    @api.depends('gold_purity', 'silver_purity', 'jewellery_weight_g', 'gold_weight_g',
                 'product_id')
    def _compute_jewellery_display_fields(self):
        """Compute unified invoice-display fields for Karat and Weight.

        Line-level values (stamped by the POS sale flow) win; when they are
        empty — every manually created invoice — fall back to the LINKED
        PRODUCT, mirroring exactly what the printed PDF does
        (report_invoice_gold.xml td_karat/td_weight). Without the fallback the
        backend form/list showed 0.00 for manual invoices while the PDF showed
        the real values. Non-stored compute, so the fallback applies to every
        existing invoice retroactively, draft and posted alike.
        """
        for line in self:
            tmpl = line.product_id.product_tmpl_id if line.product_id else None
            line.karat_display = (
                line.gold_purity
                or line.silver_purity
                or (tmpl and (tmpl.gold_purity or tmpl.silver_purity))
                or False
            )
            weight = line.jewellery_weight_g or line.gold_weight_g
            if not weight and tmpl:
                # Diamond pieces are quoted GROSS (gold + stones); everything
                # else uses the plain jewellery weight.
                if tmpl.jewellery_type in ('diamond_jewellery', 'center_stone', 'loose_pearl'):
                    weight = tmpl.gross_jewellery_weight_g
                else:
                    weight = tmpl.jewellery_weight_g
            # A Center Stone has no gold, so its cell is blank — the single
            # source of truth for that rule, shared with the printed invoice.
            line.weight_display = format_invoice_weight(
                tmpl.jewellery_type if tmpl else False, weight
            )

    def _inverse_karat_display(self):
        """
        Persist editable unified karat into the proper underlying field.

        Rules:
        - 24K/21K/18K -> gold_purity
        - 999.0/999.9 -> silver_purity
        """
        gold_allowed = {'24K', '21K', '18K'}
        silver_allowed = {'999.0', '999.9'}
        for line in self:
            value = (line.karat_display or '').strip()
            if not value:
                line.gold_purity = False
                line.silver_purity = False
                continue
            if value in gold_allowed:
                line.gold_purity = value
                line.silver_purity = False
            elif value in silver_allowed:
                line.gold_purity = False
                line.silver_purity = value
            else:
                line.gold_purity = False
                line.silver_purity = False

    def _inverse_weight_display(self):
        """Persist the typed weight to both the new and legacy weight fields.

        Blank (or anything unparseable) clears them, which is also how a Center
        Stone stays weightless if someone edits the line.
        """
        for line in self:
            try:
                value = float((line.weight_display or '').strip() or 0.0)
            except ValueError:
                value = 0.0
            line.jewellery_weight_g = value
            line.gold_weight_g = value
