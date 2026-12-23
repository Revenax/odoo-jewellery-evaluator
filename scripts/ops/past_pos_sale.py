# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
#
# Odoo-shell script: record a PAST sale as a register order in the branch's open
# shift, dated on its real day (12:00 Cairo). Use it for bars/coins, whose stock
# is bought outside Odoo: the delivery runs (on-hand may go negative, settled
# nightly) and books the gold cost, which backdated_sale.py cannot do at zero stock.
# Pass the sale as base64 JSON (see backdated_sale.py):
#   {"register":"Sway Mall","date":"2026-12-16","partner_id":127,"employee_id":5,
#    "method":"InstaPay","lines":[["GB-BTC-10G",67100], ...one entry per piece]}
# Cash is refused: it would land in the open shift's drawer count.
# Cost of gold = today's metal price, not the sale day's.
# scripts/ops/run_odoo.sh scripts/ops/past_pos_sale.py SALE=$SALE [COMMIT=1]
import base64
import json
import os

from odoo.addons.jewellery_evaluator.jewellery_evaluator import pulse

COMMIT = os.environ.get('COMMIT') == '1'
pulse.notify_in_background = lambda *a, **k: None  # a past sale is not news
S = json.loads(base64.b64decode(os.environ['SALE']))
D, DT = S['date'], S['date'] + ' 10:00:00'
cr = env.cr
config = env['pos.config'].sudo().search([('name', '=', S['register'])])
assert len(config) == 1, 'register'
session = config.current_session_id
assert session.state == 'opened', 'no open shift'
partner = env['res.partner'].sudo().browse(S['partner_id'])
emp = env['hr.employee'].sudo().browse(S['employee_id'])
method = config.payment_method_ids.filtered(lambda m: m.name == S['method'])
assert len(method) == 1 and not method.is_cash_count, 'payment method missing or cash'
total = sum(p for _, p in S['lines'])
assert not env['pos.order'].sudo().search_count(
    [('partner_id', '=', partner.id), ('amount_total', '=', total), ('date_order', '>=', D)]), 'already recorded'
vals = []
for sku, price in S['lines']:
    p = env['product.product'].sudo().search([('default_code', '=', sku)])
    assert len(p) == 1, sku
    vals.append((0, 0, {'product_id': p.id, 'full_product_name': p.display_name, 'qty': 1, 'price_unit': price,
                        'price_subtotal': price, 'price_subtotal_incl': price, 'discount': 0,
                        'tax_ids': [(6, 0, [])]}))
o = env['pos.order'].sudo().create({
    'session_id': session.id, 'partner_id': partner.id, 'employee_id': emp.id,
    'user_id': env.ref('base.user_admin').id, 'pricelist_id': config.pricelist_id.id, 'to_invoice': True,
    'amount_total': total, 'amount_tax': 0, 'amount_paid': 0, 'amount_return': 0, 'lines': vals})
o.add_payment({'pos_order_id': o.id, 'amount': total, 'payment_method_id': method.id, 'name': method.name})
o.action_pos_order_paid()
o._create_order_picking()
o.action_pos_order_invoice()
env.flush_all()
inv, pk = o.account_move, o.picking_ids
pays = o.payment_ids.account_move_id
ids = tuple((inv | pays).ids)
cr.execute("UPDATE account_move SET date=%s WHERE id IN %s", (D, ids))
cr.execute("UPDATE account_move SET invoice_date=%s, invoice_date_due=%s WHERE id=%s", (D, D, inv.id))
cr.execute("UPDATE account_move_line SET date=%s WHERE move_id IN %s", (D, ids))
cr.execute("UPDATE account_move_line SET date_maturity=%s WHERE move_id=%s AND date_maturity IS NOT NULL", (D, inv.id))
cr.execute("""UPDATE account_partial_reconcile SET max_date=%s
    WHERE debit_move_id IN (SELECT id FROM account_move_line WHERE move_id IN %s)
      AND credit_move_id IN (SELECT id FROM account_move_line WHERE move_id IN %s)""", (D, ids, ids))
cr.execute("UPDATE pos_order SET date_order=%s WHERE id=%s", (DT, o.id))
cr.execute("UPDATE pos_payment SET payment_date=%s WHERE pos_order_id=%s", (DT, o.id))
cr.execute("UPDATE stock_picking SET date_done=%s, scheduled_date=%s WHERE id IN %s", (DT, DT, tuple(pk.ids)))
cr.execute("UPDATE stock_move SET date=%s WHERE picking_id IN %s", (DT, tuple(pk.ids)))
cr.execute("UPDATE stock_move_line SET date=%s WHERE picking_id IN %s", (DT, tuple(pk.ids)))
env.invalidate_all()
print(session.name, o.name, o.state, o.date_order, o.partner_id.name, o.employee_id.name, o.amount_total,
      o.payment_ids.mapped('payment_method_id.name'))
for m in inv | pays:
    print(m.name, m.date, m.invoice_date, m.state, m.payment_state,
          'balanced', abs(sum(m.line_ids.mapped('balance'))) < 0.01)
tot = {}
for ln in inv.line_ids:
    tot[ln.account_id.code] = tot.get(ln.account_id.code, 0) + ln.balance
print('by account', {k: round(v, 2) for k, v in tot.items()})
print('delivery', [(p.name, p.state, p.date_done) for p in pk])
for p in o.lines.product_id:
    print(p.default_code, [(q.location_id.complete_name, q.quantity) for q in env['stock.quant'].sudo().search(
        [('product_id', '=', p.id), ('location_id.usage', '=', 'internal')])])
if COMMIT:
    cr.commit(); print('COMMITTED order', o.id, 'invoice', inv.id)
else:
    cr.rollback(); print('DRY RUN (add COMMIT=1)')
