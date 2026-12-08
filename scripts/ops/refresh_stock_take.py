# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Refresh an in-progress full stock count to today's stock, keeping every scan.

    scripts/ops/run_odoo.sh scripts/ops/refresh_stock_take.py TAKE=10 [COMMIT=1]

("Restart the count" in the owner's words.) Each open mini count gets the pieces now
on hand in its scope that it does not list (Missing), and loses the lines of pieces no
longer on hand there (sold, transferred...), scanned or not. Prefixes new to the
warehouse get a new mini. Approved minis are left alone.
"""
import os
take = env['jewellery.stock.take'].sudo().browse(int(os.environ.get('TAKE', 10)))
assert take.state == 'in_progress'
Count = env['jewellery.stock.count'].sudo()
added = removed_missing = removed_scanned = 0
removed_scanned_skus = []
open_minis = take.count_ids.filtered(lambda c: c.state == 'in_progress')
for mini in take.count_ids.sorted('sku_prefix'):
    expected = mini._expected_products(mini._scope_locations())
    have = mini.line_ids.product_id
    if mini.state != 'in_progress':
        continue
    new = expected - have
    gone = mini.line_ids.filtered(lambda l: l.product_id not in expected)
    gone_missing = gone.filtered(lambda l: l.status == 'to_find')
    gone_scanned = gone - gone_missing
    if new or gone:
        print(f'{mini.name} {mini.sku_prefix}: +{len(new)} new, -{len(gone_missing)} left (unscanned), -{len(gone_scanned)} left after scan {gone_scanned.product_id.mapped("default_code")}')
    mini.write({'line_ids': [(0, 0, {'product_id': p.id, 'status': 'to_find'}) for p in new]})
    removed_scanned_skus += gone_scanned.product_id.mapped('default_code')
    gone.unlink()
    added += len(new); removed_missing += len(gone_missing); removed_scanned += len(gone_scanned)
have_prefixes = set(take.count_ids.mapped('sku_prefix'))
for prefix, n in take._prefixes_in_scope():
    if prefix not in have_prefixes:
        mini = Count.create({'take_id': take.id, 'sku_prefix': prefix, 'warehouse_id': take.warehouse_id.id, 'location_id': take.location_id.id or False})
        mini.action_start()
        print(f'NEW mini {mini.name} {prefix}: {len(mini.line_ids)} pieces')
        added += len(mini.line_ids)
lines = take.count_ids.line_ids
print(f'TOTAL added {added}, removed unscanned {removed_missing}, removed scanned {removed_scanned}')
print(f'now {len(take.count_ids)} minis, {len(lines)} lines, {len(lines.filtered(lambda l: l.status != "to_find"))} scanned')
if os.environ.get('COMMIT') == '1': env.cr.commit(); print('COMMITTED')
else: env.cr.rollback(); print('DRY RUN')
