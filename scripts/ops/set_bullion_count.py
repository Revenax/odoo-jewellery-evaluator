# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
#
# Odoo-shell script: overwrite ONE branch's bars/coins on-hand with a physical count.
#   COUNT = base64 JSON {"warehouse":"SM","label":"Physical count SM 23 Dec 2026 20:08",
#     "at":"2026-12-23 18:08:00" (UTC), "counted":{"GB-BTC-5G":21,...},
#     "copy_from":{"GB-ANDRIA-5G":"GB-SUISSE-5G"} (SKUs to create, like this one),
#     "ignore_orders":["MJ-1917"] (past sales typed in after the count)}
# Every bullion SKU of the branch NOT in the count becomes 0. Register sales made
# after `at` are taken off the counted figure. A SKU that is not stock-tracked is
# switched to tracked. The value change goes to Owners' Capital (bullion is bought
# outside Odoo), same as the nightly settlement of negative bullion.
# scripts/ops/run_odoo.sh scripts/ops/set_bullion_count.py COUNT=$COUNT [COMMIT=1]
import base64
import json
import os
from collections import defaultdict

from odoo.addons.jewellery_evaluator.jewellery_evaluator.models.inventory_costing import CAPITAL_ACCOUNT_CODE

C = json.loads(base64.b64decode(os.environ['COUNT']))
company = env.company
T = env['product.template'].sudo()
Quant = env['stock.quant'].sudo()
wh = env['stock.warehouse'].sudo().search([('code', '=', C['warehouse'])])
assert len(wh) == 1, 'warehouse'
stock = wh.lot_stock_id
for sku, like in C.get('copy_from', {}).items():
    assert not T.with_context(active_test=False).search_count([('default_code', '=', sku)]), sku
    src = T.search([('default_code', '=', like)]); assert len(src) == 1, like
    new = src.copy({'name': sku, 'default_code': sku, 'barcode': sku})
    new.write({'list_price': src.list_price})
    print('created', new.id, new.default_code, new.barcode, new.jewellery_type, new.gold_purity,
          new.jewellery_weight_g, new.list_price, new.gold_min_sale_price, 'pos', new.available_in_pos, new.categ_id.complete_name)
target = {}
for sku, qty in C['counted'].items():
    p = env['product.product'].sudo().search([('default_code', '=', sku)])
    assert len(p) == 1 and p.product_tmpl_id.jewellery_type == 'gold_bars', sku
    if not p.is_storable:
        p.product_tmpl_id.is_storable = True
        print('now stock-tracked', sku)
    target[p] = qty
env.flush_all()
for ln in env['pos.order.line'].sudo().search([('order_id.create_date', '>', C['at']),
                                              ('order_id.config_id.picking_type_id.warehouse_id', '=', wh.id),
                                              ('product_id.product_tmpl_id.jewellery_type', '=', 'gold_bars')]):
    name = ln.order_id.account_move.name or ln.order_id.name
    if name in C.get('ignore_orders', []):
        continue
    print('sold after the count:', name, ln.order_id.date_order, ln.product_id.default_code, ln.qty)
    if ln.product_id in target:
        target[ln.product_id] -= ln.qty
domain = [('location_id', 'child_of', wh.view_location_id.id), ('location_id.usage', '=', 'internal'),
          ('product_id.product_tmpl_id.jewellery_type', '=', 'gold_bars')]
old = defaultdict(float)
for q in Quant.search(domain):
    assert not q.reserved_quantity and not q.lot_id and q.location_id == stock, q.display_name
    old[q.product_id] += q.quantity
    target.setdefault(q.product_id, 0)
assert all(v >= 0 for v in target.values())
prods = env['product.product'].browse([p.id for p in target])
prods.product_tmpl_id._jewellery_mark_cost_safely()
env.flush_all(); env.invalidate_all()
value = defaultdict(float)
for p in prods:
    q = Quant.search([('product_id', '=', p.id), ('location_id', '=', stock.id)], limit=1) or Quant.create(
        {'product_id': p.id, 'location_id': stock.id})
    q = q.with_context(inventory_mode=True, inventory_name=C['label'])
    q.inventory_quantity = target[p]
    q.action_apply_inventory()
    assert p.standard_price > 0, p.default_code
    value[p.product_tmpl_id.get_product_accounts()['stock_valuation']] += (target[p] - old[p]) * p.standard_price
env.flush_all(); env.invalidate_all()
capital = env['account.account'].sudo().search([('code', '=', CAPITAL_ACCOUNT_CODE), ('company_ids', 'in', company.id)])
assert len(capital) == 1
cur = company.currency_id
lines = [(a, cur.round(v)) for a, v in value.items() if not cur.is_zero(v)]
net = cur.round(sum(v for _, v in lines))
if lines:
    def jl(a, v):
        return (0, 0, {'account_id': a.id, 'name': C['label'], 'debit': max(v, 0), 'credit': max(-v, 0)})
    move = env['account.move'].sudo().create({'journal_id': company.account_stock_journal_id.id, 'ref': C['label'],
                                             'line_ids': [jl(a, v) for a, v in lines] + [jl(capital, -net)]})
    move._post()
    print(move.name, move.state, [(l.account_id.code, l.debit, l.credit) for l in move.line_ids])
pcs = 0
for p in sorted(prods, key=lambda x: x.default_code):
    now = sum(Quant.search([('product_id', '=', p.id), ('location_id', 'child_of', wh.view_location_id.id)]).mapped('quantity'))
    assert now == target[p], (p.default_code, now)
    pcs += now
    print(f'{p.default_code:18} {old[p]:>5g} -> {now:>4g}  @ {p.standard_price}')
print('pieces', pcs, 'value', round(sum(target[p] * p.standard_price for p in prods), 2))
if os.environ.get('COMMIT') == '1':
    env.cr.commit(); print('COMMITTED')
else:
    env.cr.rollback(); print('DRY RUN (add COMMIT=1)')
