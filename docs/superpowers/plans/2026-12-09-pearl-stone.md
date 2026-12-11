# Pearl Stone Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pearls can be registered in the ops app (inside diamond pieces, and as a loose pearl item), stored in Neon, synced to Odoo, and shown everywhere a stone is shown, with no price for now.

**Architecture:** A stone gets a `kind` (`diamond` default | `pearl`). A pearl line is `qty` + total `weight_g` (grams) + `color`; it has no carat/cut/clarity/shape and prices at 0. Pearl grams are subtracted from the scale weight exactly like diamond grams, so gold is never priced on pearl weight. A loose pearl is a new category `Loose Pearl` (material Diamond, SKU `PS-NNNN`) that maps to a new Odoo `jewellery_type = 'loose_pearl'` with no price and no POS floor. Old stones carry no `kind` and are read as diamonds, so nothing existing changes.

**Tech Stack:** Odoo 19 (Python, `utils.py` + pytest), ops app (Express `server.js` + Neon Postgres JSONB, React/Vite/vitest in `web/`).

## Owner decisions (2026-12-09)

- Pearls appear in: **diamond pieces** (mixed with diamonds) and as a **loose pearl item**. Not in gold or silver pieces.
- Measured in **grams** (total grams for the line) + quantity.
- Pearl weight **is subtracted** from the scale weight before gold is priced.
- Detail recorded: **colour** only.
- Price: **none for now** (stone price 0; loose pearl list price 0, cashier types the price).

## Defaults chosen in this plan (confirm before Task 1, cheap to change)

- Loose pearl SKU prefix **`PS`** (Pearl Stone, like `DS` for Center Stone): `PS-0001`.
- Pearl colours: **White, Cream, Pink, Golden, Black, Grey, Multicolour**.
- Loose pearl books to the **Diamond category accounts** (product category `Diamond / Loose Pearl`), cost 0. A real Pearl account set can come later with pricing.
- Loose pearl has **no POS floor** (any price allowed) because it has no price to take a share of.
- Website: a loose pearl has price 0, so the catalogue sync never publishes it (existing rule: published only with a price). Diamond pieces with pearls publish as today.

## Global Constraints

- Odoo deploys FIRST. The ops app sends `stone_kind`/`weight_g`/`pearl_color` to Odoo; an Odoo without those fields rejects the create (`Invalid field`), so the ops change must not reach `main` until Odoo is upgraded.
- Every Odoo file keeps the `# -*- coding: utf-8 -*-` + copyright header. Pricing math goes in `jewellery_evaluator/utils.py` with a pytest test. `make check` must pass.
- Inventory invariant: nothing here touches stock beyond the existing create-time init.
- Ops `main` auto-deploys on push. Work on branch `feat/pearl-stone`; `web/dist` must be rebuilt and committed (no Vercel build step). Never `vercel deploy` by hand.
- No DB DDL is needed in Neon: `products.stones` is JSONB, and old rows without `kind` read as diamonds. Do not add a migration.
- `jewellery.stone` cost prices must never become visible to website visitors (existing sudo rule).
- Commits carry no AI attribution.

## File map

**Odoo repo (`odoo-gold-pricing-engine`)**
- `jewellery_evaluator/utils.py`: `STONE_KIND_*`, `PEARL_COLORS`, `split_stone_weights`, `format_pearl_note`, `format_invoice_weight` (loose pearl), `inventory_cost_egp` (loose pearl = no cost).
- `jewellery_evaluator/models/jewellery_stone.py`: `stone_kind`, `weight_g`, `pearl_color`; carat optional for pearls; pearl price 0.
- `jewellery_evaluator/models/product_template.py` (+ selection copies in `pos_order.py`, `account_move_line.py`): `loose_pearl` type, `pearl_weight_g`, weights, invoice note.
- `jewellery_evaluator/views/product_template_views.xml`, `jewellery_evaluator/views/jewellery_stone_views.xml` (or wherever the stone list is declared; find with grep), `report/report_invoice_gold.xml`.
- Display surfaces: `pos_product_info.py`, `pos_transfer.py`, `jewellery_inventory_management/models/jewellery_stock_count.py`, `jewellery_ledger.py`, `jewellery_website/website_utils.py`, `jewellery_website/views/templates.xml`.
- Tests: `tests/test_pearl.py` (new), `tests/test_website_catalog.py`.
- Docs: `CLAUDE.md` (pricing conventions + stones), `docs/operations-runbook.md`.

**Ops repo (`marjaan/marjaan-operations-server`)**
- `lib/stones.js` (new): stone parsing/weights/Odoo mapping pulled out of `server.js` so it can be tested.
- `lib/stones.test.js` (new, `node --test`).
- `server.js`: use `lib/stones.js`; register endpoint for `Loose Pearl`; `skuPrefixFrom`; `itemToOdooVals`; `MATERIAL_BY_JTYPE`.
- `web/src/api/types.ts`, `web/src/features/register/{types,logic,payload,useWizard}.ts`, `components/{StoneSteps,ConfirmStep,SelectionSteps}.tsx`, `index.tsx`, `web/src/lib/sku.ts`, `web/src/features/inventory/{edit.ts,ItemDetail.tsx}`, `web/src/features/edit-products/logic.ts` + their tests.

---

## Phase A: Odoo (deploy first)

### Task 1: Pearl helpers in utils

**Files:**
- Modify: `jewellery_evaluator/utils.py`
- Test: `tests/test_pearl.py`

**Interfaces:**
- Produces: `STONE_KIND_DIAMOND = 'diamond'`, `STONE_KIND_PEARL = 'pearl'`, `PEARL_COLORS: tuple[str, ...]`, `split_stone_weights(stones: list[dict]) -> tuple[float, float]` returning `(diamond_g, pearl_g)` where each dict has `kind`, `carat`, `quantity`, `weight_g`; `format_pearl_note(stones: list[dict]) -> str`; `format_invoice_weight('loose_pearl', g)` returns the grams; `inventory_cost_egp('loose_pearl', ...) is None`.

- [ ] **Step 1: Write the failing tests**

```python
# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Pearl stones: weights, invoice note, loose pearl weight/cost (utils only)."""

import importlib.util
import os

_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "jewellery_evaluator", "utils.py"))
_spec = importlib.util.spec_from_file_location("utils", _path)
u = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(u)


def test_split_weights_diamonds_and_pearls():
    stones = [
        {'kind': 'diamond', 'carat': 0.05, 'quantity': 10, 'weight_g': 0},
        {'kind': 'pearl', 'carat': 0, 'quantity': 3, 'weight_g': 4.2},
    ]
    assert u.split_stone_weights(stones) == (0.1, 4.2)


def test_missing_kind_is_diamond():
    assert u.split_stone_weights([{'carat': 1.0, 'quantity': 1}]) == (0.2, 0.0)


def test_pearl_carat_is_ignored():
    assert u.split_stone_weights([{'kind': 'pearl', 'carat': 5, 'quantity': 1, 'weight_g': 1.5}]) == (0.0, 1.5)


def test_pearl_note():
    stones = [{'kind': 'pearl', 'quantity': 3, 'weight_g': 4.2, 'color': 'White'},
              {'kind': 'diamond', 'carat': 0.1, 'quantity': 1}]
    assert u.format_pearl_note(stones) == '3 Pearls 4.20G'


def test_pearl_note_single():
    assert u.format_pearl_note([{'kind': 'pearl', 'quantity': 1, 'weight_g': 1.5}]) == '1 Pearl 1.50G'


def test_diamond_note_skips_pearls():
    stones = [{'kind': 'pearl', 'quantity': 3, 'weight_g': 4.2, 'shape': ''},
              {'kind': 'diamond', 'carat': 0.1, 'quantity': 1, 'shape': 'Round'}]
    assert u.format_diamond_note(stones) == '1 DR 0.10CT'


def test_loose_pearl_invoice_weight_shows_grams():
    assert u.format_invoice_weight('loose_pearl', 4.2) == '4.20'


def test_loose_pearl_has_no_cost():
    assert u.inventory_cost_egp('loose_pearl') is None


def test_pearl_colours():
    assert u.PEARL_COLORS == ('White', 'Cream', 'Pink', 'Golden', 'Black', 'Grey', 'Multicolour')
```

- [ ] **Step 2: Run, expect FAIL** (`AttributeError: module 'utils' has no attribute 'split_stone_weights'`)

Run: `pytest tests/test_pearl.py -v`

- [ ] **Step 3: Implement in `utils.py`**

Add near `compute_diamond_weight_g`:

```python
STONE_KIND_DIAMOND = 'diamond'
STONE_KIND_PEARL = 'pearl'
PEARL_COLORS = ('White', 'Cream', 'Pink', 'Golden', 'Black', 'Grey', 'Multicolour')


def split_stone_weights(stones: list[dict]) -> tuple[float, float]:
    """(diamond grams, pearl grams) of a piece's stone rows.

    A diamond row weighs carat x qty x 0.2 g. A pearl row carries its own line
    total in grams (``weight_g``) and its carat is ignored. A row without a
    ``kind`` is a diamond: every stone registered before pearls existed.
    """
    diamonds = [(s.get('carat') or 0, s.get('quantity') or 1)
                for s in stones if (s.get('kind') or STONE_KIND_DIAMOND) != STONE_KIND_PEARL]
    pearl = sum((Decimal(str(s.get('weight_g') or 0))
                 for s in stones if s.get('kind') == STONE_KIND_PEARL), Decimal('0'))
    pearl_g = float(pearl.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))
    return compute_diamond_weight_g(diamonds), pearl_g


def format_pearl_note(stones: list[dict]) -> str:
    """Invoice note for the pearl rows: ``3 Pearls 4.20G`` (qty, total grams)."""
    parts = []
    for s in stones:
        if s.get('kind') != STONE_KIND_PEARL:
            continue
        qty = int(s.get('quantity') or 1)
        grams = Decimal(str(s.get('weight_g') or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        parts.append(f"{qty} {'Pearl' if qty == 1 else 'Pearls'} {grams}G")
    return ' + '.join(parts)
```

In `format_diamond_note`, skip pearl rows at the top of the loop:

```python
    for stone in stones:
        if stone.get('kind') == STONE_KIND_PEARL:
            continue
```

`format_invoice_weight` needs no change for `loose_pearl` (it already prints any positive weight); the model passes the pearl grams (Task 3). `inventory_cost_egp` already returns `None` for an unknown type: keep it that way and leave a comment on the `if jewellery_type not in (...)` line: `# loose_pearl: no price yet, so no cost (keeps 0)`.

- [ ] **Step 4: Run, expect PASS**: `pytest tests/test_pearl.py -v`, then `make check`.
- [ ] **Step 5: Commit**: `git add jewellery_evaluator/utils.py tests/test_pearl.py && git commit -m "Pearl stones: weight split and invoice note helpers"`

### Task 2: `jewellery.stone` learns pearls

**Files:**
- Modify: `jewellery_evaluator/models/jewellery_stone.py`
- Modify: the stone list/form view (find: `grep -rn "jewellery.stone" jewellery_evaluator/views`)
- Test: `jewellery_evaluator/tests/test_pearl_stone.py` (Odoo framework; runs only in a real Odoo)

**Interfaces:**
- Consumes: `STONE_KIND_PEARL`, `PEARL_COLORS`, `format_pearl_note` (Task 1).
- Produces: fields `stone_kind` (selection `diamond`/`pearl`, default `diamond`, required), `weight_g` (Float 16,3), `pearl_color` (selection from `PEARL_COLORS`). `carat` no longer `required` (constraint enforces it for diamonds). Pearl `unit_price_usd = total_price_usd = 0`, `total_carat = 0`.

- [ ] **Step 1: Write the Odoo test**

```python
# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase


class TestPearlStone(TransactionCase):
    def _piece(self, jtype='diamond_jewellery'):
        return self.env['product.template'].create({
            'name': 'PEARL-TEST', 'jewellery_type': jtype, 'gold_purity': '18K', 'jewellery_weight_g': 5.0})

    def test_pearl_has_no_price_and_no_carat(self):
        p = self._piece()
        s = self.env['jewellery.stone'].create({
            'product_tmpl_id': p.id, 'stone_kind': 'pearl', 'quantity': 3, 'weight_g': 4.2, 'pearl_color': 'White'})
        self.assertEqual(s.total_price_usd, 0)
        self.assertEqual(s.total_carat, 0)
        self.assertEqual(s.invoice_display, '3 Pearls 4.20G')

    def test_pearl_needs_weight(self):
        p = self._piece()
        with self.assertRaises(ValidationError):
            self.env['jewellery.stone'].create({
                'product_tmpl_id': p.id, 'stone_kind': 'pearl', 'quantity': 1, 'weight_g': 0})

    def test_diamond_still_needs_carat(self):
        p = self._piece()
        with self.assertRaises(ValidationError):
            self.env['jewellery.stone'].create({'product_tmpl_id': p.id, 'quantity': 1, 'carat': 0})
```

- [ ] **Step 2: Implement**

Imports: add `PEARL_COLORS, STONE_KIND_PEARL, format_pearl_note` from `..utils`.

```python
STONE_KIND_SELECTION = [('diamond', 'Diamond'), ('pearl', 'Pearl')]
PEARL_COLOR_SELECTION = [(c, c) for c in PEARL_COLORS]
```

Fields (in the class, after `sequence`):

```python
    stone_kind = fields.Selection(
        STONE_KIND_SELECTION, string='Kind', required=True, default='diamond',
        help='Diamond: carat x qty, priced. Pearl: total grams + qty, no price yet.')
    weight_g = fields.Float(
        string='Pearl Weight (g)', digits=(16, 3),
        help='Pearls only: total grams of every pearl in this line.')
    pearl_color = fields.Selection(PEARL_COLOR_SELECTION, string='Pearl Colour')
```

`carat`: remove `required=True` (Odoo drops the NOT NULL on upgrade). Replace `_check_carat_range`:

```python
    @api.constrains('carat', 'stone_kind', 'weight_g')
    def _check_carat_range(self):
        for stone in self:
            if stone.stone_kind == STONE_KIND_PEARL:
                if (stone.weight_g or 0) <= 0:
                    raise ValidationError('A pearl line needs its total weight in grams.')
                continue
            if not (CARAT_MIN <= (stone.carat or 0) <= CARAT_MAX):
                raise ValidationError(...)  # keep the existing message unchanged
```

Computes:

```python
    @api.depends('carat', 'quantity', 'stone_kind')
    def _compute_total_carat(self):
        for stone in self:
            stone.total_carat = 0.0 if stone.stone_kind == STONE_KIND_PEARL else total_carat_for(stone.carat, stone.quantity)

    @api.depends('carat', 'quantity', 'shape', 'stone_kind', 'weight_g')
    def _compute_invoice_display(self):
        for stone in self:
            if stone.stone_kind == STONE_KIND_PEARL:
                stone.invoice_display = format_pearl_note(
                    [{'kind': 'pearl', 'quantity': stone.quantity, 'weight_g': stone.weight_g}])
            else:
                stone.invoice_display = format_diamond_note(
                    [{'carat': stone.carat, 'quantity': stone.quantity, 'shape': stone.shape}])
```

In `_compute_unit_price_usd` add `'stone_kind'` to depends and at the top of the loop:

```python
            if stone.stone_kind == STONE_KIND_PEARL:
                stone.unit_price_usd = stone.total_price_usd = 0.0
                continue
```

View: in the stone list add `stone_kind` first; `weight_g` and `pearl_color` with `column_invisible`-free `invisible="stone_kind != 'pearl'"`; `carat`, `cut`, `shape`, `color`, `clarity` with `invisible="stone_kind == 'pearl'"`.

- [ ] **Step 3: `make check`** (pytest + ruff). The Odoo test runs in Task 5.
- [ ] **Step 4: Commit**: `git commit -m "jewellery.stone: pearl kind (grams, colour, no price)"`

### Task 3: Product: `loose_pearl` type and pearl weight

**Files:**
- Modify: `jewellery_evaluator/models/product_template.py` (selection at line ~49, weights ~514, invoice display ~390)
- Modify: `jewellery_evaluator/models/pos_order.py:29`, `jewellery_evaluator/models/account_move_line.py:28` and `:131` (the two other copies of the type list, and the invoice weight choice)
- Modify: `jewellery_evaluator/views/product_template_views.xml` (lines 17, 33, 59, 61)
- Test: extend `jewellery_evaluator/tests/test_pearl_stone.py`

**Interfaces:**
- Consumes: `split_stone_weights`, `format_pearl_note` (Task 1); stone fields (Task 2).
- Produces: `jewellery_type` value `loose_pearl` ("Loose Pearl"); stored `pearl_weight_g`; `gross_jewellery_weight_g = net gold + diamonds + pearls`; `invoice_diamond_note` includes the pearl note.

- [ ] **Step 1: Add Odoo tests**

```python
    def test_gross_includes_pearls(self):
        p = self._piece()
        self.env['jewellery.stone'].create([
            {'product_tmpl_id': p.id, 'carat': 0.05, 'quantity': 10},
            {'product_tmpl_id': p.id, 'stone_kind': 'pearl', 'quantity': 3, 'weight_g': 4.2}])
        self.assertAlmostEqual(p.diamond_weight_g, 0.1)
        self.assertAlmostEqual(p.pearl_weight_g, 4.2)
        self.assertAlmostEqual(p.gross_jewellery_weight_g, 9.3)
        self.assertEqual(p.invoice_diamond_note, '10 DR 0.50CT + 3 Pearls 4.20G')

    def test_loose_pearl(self):
        p = self.env['product.template'].create({'name': 'PS-TEST', 'jewellery_type': 'loose_pearl'})
        self.env['jewellery.stone'].create(
            {'product_tmpl_id': p.id, 'stone_kind': 'pearl', 'quantity': 1, 'weight_g': 1.5})
        self.assertAlmostEqual(p.gross_jewellery_weight_g, 1.5)
        self.assertFalse(p.is_diamond_jewellery_product)
        self.assertFalse(p.is_gold_product)
        self.assertEqual(p.diamond_min_sale_price, 0)
```

(If the diamond-note test's shape code differs, adjust the expected string to what `format_diamond_note` gives for a Round 10 x 0.05 line; the pearl half must read `3 Pearls 4.20G`.)

- [ ] **Step 2: Implement**

Add `('loose_pearl', 'Loose Pearl')` after `('center_stone', 'Center Stone')` in all three selection copies.

New field next to `diamond_weight_g`:

```python
    pearl_weight_g = fields.Float(
        string='Pearl Weight (g)', digits=(16, 3), compute='_compute_jewellery_weights',
        store=True, readonly=True, help='Total grams of the pearl lines.')
```

`_compute_jewellery_weights`:

```python
    @api.depends('jewellery_weight_g', 'stone_ids.carat', 'stone_ids.quantity',
                 'stone_ids.stone_kind', 'stone_ids.weight_g')
    def _compute_jewellery_weights(self):
        ticket_weight = get_ticket_weight_g(self.env)
        for record in self:
            diamond_g, pearl_g = split_stone_weights([
                {'kind': s.stone_kind, 'carat': s.carat, 'quantity': s.quantity, 'weight_g': s.weight_g}
                for s in record.stone_ids])
            net_gold = record.jewellery_weight_g or 0.0
            gross = net_gold + diamond_g + pearl_g
            record.diamond_weight_g = diamond_g
            record.pearl_weight_g = pearl_g
            record.net_gold_weight_g = net_gold
            record.gross_jewellery_weight_g = gross
            record.weight_reading_g = compute_weight_reading_g(gross, ticket_weight)
```

`_compute_invoice_display`: depends add `'stone_ids.stone_kind', 'stone_ids.weight_g'`; condition becomes `record.jewellery_type in ('diamond_jewellery', 'center_stone', 'loose_pearl') and record.stone_ids`; note:

```python
                rows = [{'kind': s.stone_kind, 'carat': s.carat, 'quantity': s.quantity,
                         'shape': s.shape, 'weight_g': s.weight_g} for s in record.stone_ids]
                record.invoice_diamond_note = ' + '.join(
                    n for n in (format_diamond_note(rows), format_pearl_note(rows)) if n)
```

`account_move_line.py:131`: `if tmpl.jewellery_type in ('diamond_jewellery', 'center_stone', 'loose_pearl'):` (gross weight on the invoice line = the pearl grams for a loose pearl).

Views: every `jewellery_type not in ('diamond_jewellery', 'center_stone')` that shows the Stones block becomes `not in ('diamond_jewellery', 'center_stone', 'loose_pearl')`; line 17's "hide karat/weight" `in (...)` list gets `'loose_pearl'` too. Add `pearl_weight_g` read-only next to `diamond_weight_g` in the weight group.

`is_diamond_jewellery_product`, gold/silver flags and the price crons stay unchanged: a loose pearl is none of them, so it is never repriced, has list price 0 and no POS floor (`jewelleryFloor` returns 0 for it).

- [ ] **Step 3: `make check`**
- [ ] **Step 4: Commit**: `git commit -m "Loose pearl jewellery type; pearl grams in gross weight and invoice note"`

### Task 4: Pearls on every stone display

**Files:**
- Modify: `jewellery_evaluator/report/report_invoice_gold.xml:175` (type list + pearl rows print `invoice_display`, which Task 2 already formats)
- Modify: `jewellery_evaluator/models/pos_product_info.py:36,67` (add `"kind"`, `"weight_g"`, `"pearl_color"` per stone; treat `loose_pearl` like diamond for showing stones) and the POS popup template that renders `info.productInfo.jewellery.stones` (find: `grep -rn "jewellery.stones\|stones" static/src/xml`): pearl row shows `qty Pearl · 4.20 g · White`.
- Modify: `jewellery_evaluator/models/pos_transfer.py:162` and `jewellery_inventory_management/models/jewellery_stock_count.py:510` side panels: same three keys; their OWL templates show the pearl row the same way.
- Modify: `jewellery_evaluator/models/jewellery_ledger.py:87`: add `'loose_pearl'` to the type tuple.
- Modify: `jewellery_website/website_utils.py:119` `website_title`: `jewellery_type == 'loose_pearl'` returns `Loose Pearl · 1.5 g`; `jewellery_website/views/templates.xml:37,42`: hide karat/gold weight for `loose_pearl`; the specs list shows pearl lines (`stone_kind == 'pearl'`: qty, grams, colour) and never carat/clarity for them.
- Test: `tests/test_website_catalog.py`

- [ ] **Step 1: Failing website test**

```python
    def test_loose_pearl_title(self):
        assert wu.website_title("Diamond / Loose Pearl", "loose_pearl", "", 1.5, 0) == "Loose Pearl · 1.5 g"
```

- [ ] **Step 2: Implement** in `website_title`, before the center stone branch:

```python
    if jewellery_type == 'loose_pearl' or kind == 'Loose Pearl':
        parts = ['Loose Pearl']
        if weight > 0:
            parts.append(f'{_fmt_weight(weight)} g')
```

(use the module's existing gram formatter; if it is named differently, use that one; the call site must pass `gross_jewellery_weight_g` for loose pearls so `weight` is the pearl grams.)

- [ ] **Step 3: Implement the other surfaces** as listed above. Each dict gains:

```python
            'kind': s.stone_kind, 'weight_g': s.weight_g, 'pearl_color': s.pearl_color or '',
```

and each template branches on `stone.kind === 'pearl'`.

- [ ] **Step 4: `make check`**, commit: `git commit -m "Show pearl lines on invoice, POS, transfer, stock count, ledger, website"`

### Task 5: Verify on a copy, then deploy Odoo

- [ ] **Step 1:** Restore last night's dump into a scratch DB on the box and run the Odoo tests there (per CLAUDE.md "Testing on a copy"):

```bash
sudo -u odoo /opt/odoo-e/usr/bin/odoo -c /etc/odoo.conf -d pearl_test --db-filter=pearl_test \
  -u jewellery_evaluator,jewellery_inventory_management,jewellery_website \
  --test-tags /jewellery_evaluator:TestPearlStone --stop-after-init --no-http --workers=0 --max-cron-threads=0
```

Expected: tests pass; upgrade log shows `stone_kind` added and every existing stone = `diamond`. Check: `SELECT stone_kind, count(*) FROM jewellery_stone GROUP BY 1;` returns only `diamond`. Check a diamond piece's price is unchanged before/after (`diamond_sale_price_egp` for 5 random SKUs).
- [ ] **Step 2:** Drop the scratch DB. Update `CLAUDE.md` (stones: kinds, pearl grams subtracted, loose pearl type, no price) and add a runbook row.
- [ ] **Step 3:** Push to `main` (deploys + `-u`). Confirm in prod: the stone list shows Kind, a manual pearl line on a test-free read (`env['jewellery.stone']._fields['stone_kind']`) exists. Do NOT create test products in prod.

---

## Phase B: Ops app (only after Phase A is live)

Branch first: `git checkout -b feat/pearl-stone` in `marjaan-operations-server`.

### Task 6: `lib/stones.js` (server stone logic, tested)

**Files:**
- Create: `lib/stones.js`, `lib/stones.test.js`
- Modify: `server.js:594-650` (remove the moved functions, `require('./lib/stones')`), `server.js:926-1040` (stone mapping moves too)
- Modify: `package.json` scripts: `"test": "node --test lib/"`

**Interfaces:**
- Produces: `normalizeStone(s)`, `parseStones(v)`, `isPearl(s)`, `diamondWeightG(stones)`, `pearlWeightG(stones)`, `netGoldWeight(gross, stones)`, `stoneToOdoo(s) -> object`, constants `PEARL_COLORS`, `ODOO_STONE_SHAPES`, `ODOO_STONE_COLORS`, `ODOO_STONE_CLARITIES`.

- [ ] **Step 1: Failing tests** (`lib/stones.test.js`)

```js
const test = require("node:test");
const assert = require("node:assert");
const s = require("./stones");

test("old stone without kind is a diamond", () => {
  const [st] = s.parseStones([{ carat: 0.05, qty: 10 }]);
  assert.strictEqual(s.isPearl(st), false);
  assert.ok(Math.abs(s.diamondWeightG([st]) - 0.1) < 1e-9);
});

test("pearl keeps grams, has no carat", () => {
  const [st] = s.parseStones([{ kind: "pearl", qty: 3, weightG: 4.2, color: "White" }]);
  assert.deepStrictEqual(
    { kind: st.kind, qty: st.qty, weightG: st.weightG, color: st.color, cps: st.cps, tc: st.tc },
    { kind: "pearl", qty: 3, weightG: 4.2, color: "White", cps: 0, tc: 0 },
  );
});

test("net gold subtracts diamonds and pearls", () => {
  const stones = [{ carat: 0.05, qty: 10 }, { kind: "pearl", qty: 3, weightG: 4.2 }];
  assert.ok(Math.abs(s.netGoldWeight(9.3, stones) - 5.0) < 1e-9);
});

test("pearl to Odoo", () => {
  assert.deepStrictEqual(
    s.stoneToOdoo({ kind: "pearl", qty: 3, weightG: 4.2, color: "White" }),
    { stone_kind: "pearl", quantity: 3, weight_g: 4.2, pearl_color: "White" },
  );
});

test("unknown pearl colour is dropped", () => {
  assert.deepStrictEqual(
    s.stoneToOdoo({ kind: "pearl", qty: 1, weightG: 1, color: "Blue" }),
    { stone_kind: "pearl", quantity: 1, weight_g: 1 },
  );
});

test("diamond to Odoo unchanged", () => {
  assert.deepStrictEqual(
    s.stoneToOdoo({ cps: 0.05, qty: 10, shape: "round", color: "g", clarity: "vs1", cut: "Very Good" }),
    { carat: 0.05, quantity: 10, shape: "Round", color: "G", clarity: "VS1", cut: "Very Good" },
  );
});
```

- [ ] **Step 2: Run, expect FAIL**: `node --test lib/` (`Cannot find module './stones'`).

- [ ] **Step 3: Implement `lib/stones.js`**

Move `normalizeStone`, `parseStones`, `diamondWeightG`, `netGoldWeight`, `round6`, `CARAT_TO_GRAMS` and the three `ODOO_STONE_*` sets verbatim from `server.js`, then change:

```js
const PEARL_COLORS = new Set(["White", "Cream", "Pink", "Golden", "Black", "Grey", "Multicolour"]);

const isPearl = (s) => String(s?.kind || "").toLowerCase() === "pearl";

function normalizeStone(stone) {
  const qty = parseInt(stone.qty ?? stone.count ?? stone.COUNT ?? 1, 10) || 1;
  if (isPearl(stone)) {
    // A pearl is weighed in grams for the whole line; it has no carat.
    return { ...stone, kind: "pearl", qty, weightG: round6(Number(stone.weightG) || 0), cps: 0, tc: 0, carat: 0 };
  }
  // ... existing diamond body unchanged ...
}

function diamondWeightG(stones) {
  return parseStones(stones).filter((s) => !isPearl(s))
    .reduce((t, s) => t + (Number(s.tc) || 0) * CARAT_TO_GRAMS, 0);
}

function pearlWeightG(stones) {
  return parseStones(stones).filter(isPearl).reduce((t, s) => t + (Number(s.weightG) || 0), 0);
}

function netGoldWeight(grossWeight, stones) {
  const net = (parseFloat(grossWeight) || 0) - diamondWeightG(stones) - pearlWeightG(stones);
  return net > 0 ? net : 0;
}

function stoneToOdoo(s) {
  const quantity = parseInt(s.qty ?? s.count ?? s.COUNT ?? 1, 10) || 1;
  if (isPearl(s)) {
    const out = { stone_kind: "pearl", quantity, weight_g: Number(s.weightG) || 0 };
    if (PEARL_COLORS.has(String(s.color || "").trim())) out.pearl_color = String(s.color).trim();
    return out;
  }
  // existing diamond body from itemToOdooVals' stones.map, returning the plain object
}

module.exports = { PEARL_COLORS, ODOO_STONE_SHAPES, ODOO_STONE_COLORS, ODOO_STONE_CLARITIES,
  isPearl, normalizeStone, parseStones, diamondWeightG, pearlWeightG, netGoldWeight, stoneToOdoo };
```

In `server.js` `itemToOdooVals`: `vals.stone_ids = stones.map((s) => [0, 0, stoneToOdoo(s)]);` and the type gate becomes `(jewellery_type === "diamond_jewellery" || jewellery_type === "center_stone" || jewellery_type === "loose_pearl")`.

- [ ] **Step 4: Run, expect PASS**: `node --test lib/`. Also `node -e "require('./server.js')"` must not throw at require time (stop it with Ctrl-C if it starts listening; or check with `node --check server.js`).
- [ ] **Step 5: Commit**: `git commit -m "Move stone logic to lib/stones.js; pearls weigh in grams"`

### Task 7: Loose pearl in the server (register, SKU, Odoo type)

**Files:**
- Modify: `server.js` `skuPrefixFrom` (~666), register endpoint (~1330-1370), `itemToOdooVals` (~950), `MATERIAL_BY_JTYPE` (~915)
- Test: `lib/stones.test.js` gets the pure parts only if moved; otherwise verified in Task 10.

- [ ] **Step 1: `skuPrefixFrom`**: before the center-stone branch:

```js
  // Loose Pearl = a pearl sold alone: no gold, no karat. "PS-0001".
  if (String(jewelryType).trim().toLowerCase() === "loose pearl") {
    return "PS";
  }
```

- [ ] **Step 2: `itemToOdooVals`**:

```js
  if (type === "diamond" && category === "loose pearl") {
    jewellery_type = "loose_pearl";
  } else if (type === "diamond" && category === "center stone") {
```

`jewellery_weight_g`: `jewellery_type === "center_stone" || jewellery_type === "loose_pearl" ? 0 : netGoldWeight(...)`. `MATERIAL_BY_JTYPE.loose_pearl = "Diamond"` (category `Diamond / Loose Pearl`, diamond accounts). Skip `gold_purity`/`gold_type` for `loose_pearl` (same `else` block guard: `if (jewellery_type === "silver") {...} else if (jewellery_type !== "loose_pearl") {...}`).

- [ ] **Step 3: Register endpoint**:

```js
    const isLoosePearl =
      String(type || "").trim().toLowerCase() === "diamond" &&
      String(category || "").trim().toLowerCase() === "loose pearl";
    const noGold = isCenterStone || isLoosePearl;
    if (!type || !category || (!noGold && (!weight || !karat))) { ...same 400, message uses noGold... }
    const parsed = parseStones(stones);
    const stonesToSave = isCenterStone ? parsed.slice(0, 1)
      : isLoosePearl ? parsed.filter(isPearl).slice(0, 1)
      : parsed;
    if (isLoosePearl && !stonesToSave.length) return res.status(400).json({ error: "pearl weight required" });
    const stoneCountToSave = noGold ? Math.min(parseInt(stoneCount, 10) || 1, 1) : parseInt(stoneCount, 10) || 0;
    const weightToSave = isCenterStone ? 0 : isLoosePearl ? pearlWeightG(stonesToSave) : parseFloat(weight);
    const karatToSave = noGold ? null : karat;
```

and the `net_gold_weight` insert value: `noGold ? 0 : netGoldWeight(weight, stones)`.

Also find the item EDIT path (`grep -n "isCenterStone\|center stone" server.js`) and apply the same `noGold`/`isLoosePearl` rule there.

- [ ] **Step 4:** `node --check server.js`, `node --test lib/`. Commit: `git commit -m "Loose pearl: PS SKU, register/edit rules, loose_pearl Odoo type"`

### Task 8: Web types and logic (tested)

**Files:**
- Modify: `web/src/api/types.ts` (Stone: `kind?: 'diamond' | 'pearl'`, `weightG?: string | number`)
- Modify: `web/src/features/register/types.ts`: `CATEGORIES` add `{ value: 'Loose Pearl' }`; `PEARL_COLOR_OPTIONS = ['White','Cream','Pink','Golden','Black','Grey','Multicolour'] as const`; `WizardStone` add `kind: 'diamond' | 'pearl'`, `weightG: string | number`; `blankStone()` adds `kind: 'diamond', weightG: ''`; new `blankPearl()` = `{ ...blankStone(), kind: 'pearl', qty: '', color: 'White' }`; `stoneCountMaxFor` returns 1 for `'Loose Pearl'` too.
- Modify: `web/src/features/register/logic.ts`: `validateStones`, `splitStoneCarats`, `isStepValid` (steps 3/4 and `6diamond` treat Loose Pearl like Center Stone).
- Modify: `web/src/lib/sku.ts`: Loose Pearl returns `'PS'`.
- Modify: `web/src/features/register/useWizard.ts`: `StoneField` adds `'kind' | 'weightG'`; `setStoneField` parses `weightG` like `carat`; choosing category `Loose Pearl` sets one stone `blankPearl()` with `qty: 1`.
- Tests: `web/src/features/register/logic.test.ts`, `web/src/lib/sku.test.ts`

- [ ] **Step 1: Failing tests**

```ts
// logic.test.ts
import { blankPearl, blankStone } from './types'
it('pearl row needs grams and qty, not carat', () => {
  expect(validateStones([{ ...blankPearl(), weightG: 4.2, qty: 3 }], 1)).toBe(true)
  expect(validateStones([{ ...blankPearl(), weightG: '', qty: 3 }], 1)).toBe(false)
  expect(validateStones([{ ...blankPearl(), weightG: 1.5, qty: 0 }], 1)).toBe(false)
})
it('diamond rule unchanged', () => {
  expect(validateStones([{ ...blankStone(), carat: 0.5, qty: 2 }], 1)).toBe(true)
})
it('pearls are not carat-split', () => {
  const p = { ...blankPearl(), weightG: 4.2, qty: 3 }
  expect(splitStoneCarats([p])[0]).toEqual(p)
})
it('loose pearl skips karat and weight steps', () => {
  const st = { ...blankState('SM'), type: 'Diamond' as const, category: 'Loose Pearl' }
  expect(isStepValid(3, st)).toBe(true)
  expect(isStepValid(4, st)).toBe(true)
})

// sku.test.ts
it('loose pearl prefix', () => {
  expect(skuPrefixFrom({ materialType: 'Diamond', category: 'Loose Pearl' })).toBe('PS')
})
```

- [ ] **Step 2:** `cd web && npx vitest run src/features/register/logic.test.ts src/lib/sku.test.ts`: FAIL.

- [ ] **Step 3: Implement**

```ts
const isPearl = (s: WizardStone) => s.kind === 'pearl'

export function validateStones(stones: ReadonlyArray<WizardStone>, count: number, isCenterStone = false): boolean {
  for (let i = 0; i < count; i++) {
    const s = stones[i]
    if (!s) return false
    const qtyOk = isFinite(parseInt(String(s.qty), 10)) && parseInt(String(s.qty), 10) >= 1
    if (isPearl(s)) {
      const g = parseFloat(String(s.weightG))
      if (!isFinite(g) || g <= 0 || !qtyOk) return false
      continue
    }
    if (!isFinite(parseFloat(String(s.carat))) || parseFloat(String(s.carat)) <= 0) return false
    if (!isCenterStone && !qtyOk) return false
  }
  return true
}
```

In `splitStoneCarats`: `if (!s || typeof s !== 'object' || s.divided || s.kind === 'pearl') return s`.

In `isStepValid`: `const noGold = state.category === 'Center Stone' || state.category === 'Loose Pearl'` and use `noGold` wherever `isCenterStone` skips karat/weight/stone-count (cases 3, 4, `6diamond`, `6diamondb`); keep `isCenterStone` for the carat/qty rule passed to `validateStones`.

`sku.ts`: before the center-stone branch: `if (String(jewelryType).trim().toLowerCase() === 'loose pearl') return 'PS'`.

- [ ] **Step 4:** vitest PASS, `npm run typecheck` clean. Commit: `git commit -m "Wizard: pearl stone rows and Loose Pearl category logic"`

### Task 9: Web UI

**Files:**
- Modify: `web/src/features/register/components/StoneSteps.tsx`
- Modify: `web/src/features/register/components/ConfirmStep.tsx`, `index.tsx:155,309,534,812`, `payload.ts:15`
- Modify: `web/src/features/inventory/ItemDetail.tsx`, `web/src/features/inventory/edit.ts:35`, `web/src/features/edit-products/logic.ts:64` (+ the stone editor component it drives)
- Test: `web/src/features/register/components/steps.render.test.tsx`

- [ ] **Step 1: Failing render test**

```tsx
it('pearl row shows grams and colour, not carat or clarity', () => {
  // render StoneDetailsStep with one stone { ...blankPearl() } (reuse the file's existing wizard test harness)
  expect(screen.getByText('Pearl Weight')).toBeInTheDocument()
  expect(screen.getByText('Pearl Colour')).toBeInTheDocument()
  expect(screen.queryByText('Clarity')).not.toBeInTheDocument()
})
```

- [ ] **Step 2: Implement `StoneDetailsStep`**: in each card, first a kind toggle (hidden when category is Center Stone or Loose Pearl, which are fixed):

```tsx
{!fixedKind && (
  <PillGroup options={['Diamond', 'Pearl'] as const}
    value={s.kind === 'pearl' ? 'Pearl' : 'Diamond'}
    onSelect={(v) => set('kind', v === 'Pearl' ? 'pearl' : 'diamond')} />
)}
{s.kind === 'pearl' ? (
  <>
    <label className="mb-1 mt-3 block text-xs font-semibold text-muted">
      Pearl Weight <span className="font-normal opacity-60">(all pearls in this line)</span>
    </label>
    <NumberField value={s.weightG} onValue={(v) => set('weightG', v)} suffix="g" placeholder="e.g. 4.20" step="0.01" min="0.01" />
    {!fixedKind && (<>
      <label className="mb-1 mt-3 block text-xs font-semibold text-muted">Quantity</label>
      <NumberField value={s.qty} onValue={(v) => set('qty', v)} placeholder="e.g. 3" min="1" inputMode="numeric" />
    </>)}
    <label className="mb-1.5 mt-3 block text-xs font-semibold text-muted">Pearl Colour</label>
    <PillGroup options={PEARL_COLOR_OPTIONS} value={s.color} onSelect={(v) => set('color', v)} />
  </>
) : ( /* the existing diamond fields, unchanged */ )}
```

with `const fixedKind = isCenterStone || wizard.state.category === 'Loose Pearl'`. `set('kind', 'pearl')` in `useWizard` swaps the row to `blankPearl()` keeping `qty`; `'diamond'` swaps back to `blankStone()`. The `set` field union adds `'kind' | 'weightG'`. Heading text reads "Stone Details" for both. The card badge reads "Pearl #n" for pearl rows.

`SelectionSteps`/`index.tsx:309`: `Loose Pearl` offered only when material is Diamond (same filter as Center Stone). `index.tsx:155/534/812` and `payload.ts:15`: treat Loose Pearl like Center Stone for hiding gold fields; panel text `1 Loose Pearl`; the payload sends `weight: 0` and `stones: [pearl]` for it (server computes weight from the pearl).

`ConfirmStep`: pearl rows render `Pearl #n — 3 × 4.20 g · White`; Loose Pearl shows `Loose Pearl — 1.50 g · White`.

Inventory `ItemDetail` and the edit-products stone editor: pearl rows display and edit as above; `edit.ts` `isCenterStone`-style helper gets a sibling `isLoosePearl(item)` used wherever gold weight/karat inputs are hidden.

- [ ] **Step 3:** `npx vitest run`, `npm run typecheck`, `npm run build`. Commit source + rebuilt `web/dist`: `git commit -m "Wizard and inventory UI for pearls and loose pearls"`

### Task 10: End-to-end check and release

- [ ] **Step 1:** Run the ops server locally against Neon? No: local runs hit production Neon and Odoo. Instead verify the mapping offline:

```bash
node -e '
const { stoneToOdoo, netGoldWeight } = require("./lib/stones");
console.log(stoneToOdoo({kind:"pearl",qty:3,weightG:4.2,color:"White"}), netGoldWeight(9.3,[{carat:0.05,qty:10},{kind:"pearl",qty:3,weightG:4.2}]));'
```

Expected: `{ stone_kind: 'pearl', quantity: 3, weight_g: 4.2, pearl_color: 'White' } 5`.
- [ ] **Step 2:** Run the web dev server (`cd web && npm run dev`) with the API calls mocked by the existing test fixtures, or simply click through the wizard to the Confirm step without submitting: Diamond → Ring → stone types 2 → one diamond + one pearl → Confirm shows both lines; Diamond → Loose Pearl → one pearl → Confirm shows `Loose Pearl — … g`.
- [ ] **Step 3:** Confirm Phase A is live in Odoo (Task 5 Step 3). Merge `feat/pearl-stone` to `main` and push (this IS the release).
- [ ] **Step 4:** The owner registers the first real pearl piece. Check in Odoo: the piece's Stones tab shows Kind = Pearl with grams and colour, `pearl_weight_g` set, `jewellery_weight_g` = scale weight − diamonds − pearls, diamond price unchanged by the pearl, invoice note includes `n Pearls x.xxG`. For a loose pearl: SKU `PS-0001`, type Loose Pearl, list price 0, on hand 1.
- [ ] **Step 5:** Runbook row (both repos' docs where they log releases); ops `CLAUDE.md`/README stone section updated.

---

## Out of scope (later, when the owner sets pearl prices)

- Pearl pricing (per gram or per piece, by colour) and a loose-pearl floor.
- Separate Pearl inventory/sales/COGS accounts.
- Publishing loose pearls on the website (needs a price).
- Pearls in gold or silver pieces.
- Acquisition Orders' stone rows (`jewellery.acquisition.stone`) stay USD diamonds.
