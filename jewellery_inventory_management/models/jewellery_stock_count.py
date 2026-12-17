# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

import logging

from markupsafe import escape
from odoo import api, fields, models
from odoo.addons.jewellery_evaluator.jewellery_evaluator.utils import (
    badge_key,
    stock_count_channel,
    stock_count_recalibrate_plan,
)
from odoo.exceptions import UserError
from psycopg2 import IntegrityError

_logger = logging.getLogger(__name__)

# Lost pieces are expensed here (scripts/accounting/configure_accounting.py).
INVENTORY_LOSS_ACCOUNT_CODE = "400071"

RESOLUTIONS = [
    ("lost", "Lost"),
    ("sold_no_invoice", "Sold without invoice"),
    ("other_location", "In another location"),
    ("keep", "Leave in stock"),
    # For an unexpected scan of a piece Odoo has in another location.
    ("transfer_here", "Transfer to this location"),
]
MISSING_RESOLUTIONS = ("lost", "sold_no_invoice", "other_location", "keep")


def _g(value):
    return f"{value:,.2f}" if value else "—"


def summary_table_html(stats, meta=""):
    """Found / Missing / Total and their weights, for the count and full-count
    forms (styles: .o_jsum in stock_count_scanner.scss). Found includes Extra
    (pieces Odoo did not list here)."""
    w = stats["weights"]
    extra = stats.get("extra", 0)
    unresolved = stats.get("unresolved", 0)
    tiles = (
        (
            "found",
            "Found",
            stats["found"],
            f'<span class="o_jsum_tag">{extra} extra</span>' if extra else "",
        ),
        (
            "missing",
            "Missing",
            stats["missing"],
            f'<span class="o_jsum_tag">{unresolved} undecided</span>' if unresolved else "",
        ),
        ("total", "Total", stats["total"], ""),
    )
    cards = "".join(
        f'<div class="o_jsum_card o_jsum_{key}">'
        f'<div class="o_jsum_label"><i class="o_jsum_dot"></i>{label}{tag}</div>'
        f'<div class="o_jsum_num">{value:,}<small>pcs</small></div>'
        f'<div class="o_jsum_gold">{_g(w[key]["net_gold"])} <small>g net gold</small></div>'
        "</div>"
        for key, label, value, tag in tiles
    )
    pct = stats["progress"]
    bar = (
        '<div class="o_jsum_bar">'
        f'<div class="o_jsum_bar_track"><div class="o_jsum_bar_fill" style="width:{pct}%"></div></div>'
        f'<div class="o_jsum_bar_txt"><b>{pct:g}%</b> found</div></div>'
    )
    rows = "".join(
        f'<tr class="o_jsum_{key}"><th><i class="o_jsum_dot"></i>{label}</th>'
        f"<td>{pieces:,}</td>"
        + "".join(
            f"<td>{_g(w[key][k])}</td>" for k in ("net_gold", "stones", "jewellery", "readings")
        )
        + "</tr>"
        for key, label, pieces in (
            ("found", "Found", stats["found"]),
            ("missing", "Missing", stats["missing"]),
            ("total", "Total", stats["total"]),
        )
    )
    table = (
        '<div class="o_jsum_tablewrap"><table class="o_jsum_table">'
        "<thead><tr><th>Weights (g)</th><th>Pieces</th><th>Net gold</th><th>Stones</th>"
        "<th>Jewellery</th><th>Reading</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )
    meta_html = f'<div class="o_jsum_meta">{meta}</div>' if meta else ""
    return (
        f'<div class="o_jsum">{meta_html}<div class="o_jsum_cards">{cards}</div>{bar}{table}</div>'
    )


class JewelleryStockCount(models.Model):
    """A physical stock-count *operation*: pick a SKU prefix and a scope
    (a single location, or a whole warehouse), generate the set of pieces that
    should be on hand, then scan each one with a barcode scanner. What never
    gets scanned is 'missing'; a scan that wasn't expected is 'unexpected'.

    Every missing piece must be resolved (lost, sold without invoice, in
    another location, or left in stock) before the count can close, and
    closing needs an admin's badge. Only then is stock changed:

    * lost: off on-hand, its cost to Inventory Loss (400071);
    * sold without invoice: off on-hand, its cost to its cost-of-sales
      account (no revenue or cash is recorded);
    * in another location: moved there;
    * left in stock: nothing changes.

    A scanned piece that Odoo has in another location is moved here at once,
    with a note on its line (an internal move, no accounting effect). Other
    unexpected scans are reported only."""

    _name = "jewellery.stock.count"
    _description = "Jewellery Stock Count Operation"
    _order = "create_date desc, id desc"

    name = fields.Char(default="New", required=True, copy=False, readonly=True)
    active = fields.Boolean(default=True)
    take_id = fields.Many2one(
        "jewellery.stock.take",
        string="Full Count",
        ondelete="cascade",
        index=True,
        copy=False,
        help="The full warehouse count this mini count belongs to, if any.",
    )
    prefix_choice = fields.Selection(
        selection="_prefix_options",
        string="Pieces to count",
        store=False,
        help="SKU prefixes with pieces in stock, and how many.",
    )
    sku_prefix = fields.Char(
        string="SKU Prefix",
        required=True,
        help="Count every in-stock piece whose internal reference starts with "
        'this prefix, e.g. "GBF8".',
    )
    warehouse_id = fields.Many2one(
        "stock.warehouse",
        string="Warehouse",
        default=lambda self: self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        ),
        help="Count all internal locations of this warehouse. Ignored when a "
        "specific location is set below.",
    )
    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        domain="[('usage', '=', 'internal'), ('warehouse_id', '=', warehouse_id)]",
        default=lambda self: (
            self.env["stock.warehouse"]
            .search([("company_id", "=", self.env.company.id)], limit=1)
            .lot_stock_id
        ),
        help="Count only this location. Leave empty to count the whole warehouse above.",
    )
    state = fields.Selection(
        [("draft", "Draft"), ("in_progress", "In Progress"), ("done", "Done")],
        default="draft",
        required=True,
        copy=False,
    )
    approved_by_employee_id = fields.Many2one(
        "hr.employee", string="Approved By", readonly=True, copy=False
    )
    approved_at = fields.Datetime(readonly=True, copy=False)
    adjustment_move_ids = fields.Many2many(
        "account.move", string="Stock Count Entries", readonly=True, copy=False
    )
    user_id = fields.Many2one("res.users", string="Counted By", default=lambda self: self.env.user)
    start_date = fields.Datetime(readonly=True, copy=False)
    end_date = fields.Datetime(readonly=True, copy=False)
    sync_seq = fields.Integer(default=0, copy=False)
    last_recalibrated_at = fields.Datetime(readonly=True, copy=False)
    note = fields.Text()

    line_ids = fields.One2many("jewellery.stock.count.line", "count_id", string="Lines", copy=False)

    # Found = every piece scanned (Extra included), Missing = not scanned yet,
    # Total = Found + Missing. See _stats_dict.
    expected_count = fields.Integer(compute="_compute_stats", string="Total")
    found_count = fields.Integer(compute="_compute_stats", string="Found")
    missing_count = fields.Integer(compute="_compute_stats", string="Missing")
    unexpected_count = fields.Integer(
        compute="_compute_stats",
        string="Extra",
        help="Found here although Odoo did not list them (sold, other prefix, other place). Included in Found.",
    )
    summary_html = fields.Html(compute="_compute_weights", sanitize=False)
    progress = fields.Float(compute="_compute_stats", digits=(5, 1))

    # Weights accounted for (found) vs not yet found (missing), in grams.
    found_net_gold_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    missing_net_gold_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    found_stones_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    missing_stones_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    found_jewellery_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    missing_jewellery_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    found_reading_g = fields.Float(compute="_compute_weights", digits=(16, 3))
    missing_reading_g = fields.Float(compute="_compute_weights", digits=(16, 3))

    @api.depends("line_ids.status")
    def _compute_stats(self):
        for count in self:
            stats = count._stats_dict()
            count.found_count = stats["found"]
            count.missing_count = stats["missing"]
            count.unexpected_count = stats["unexpected"]
            count.expected_count = stats["expected"]
            count.progress = stats["progress"]

    @api.depends(
        "line_ids.status",
        "line_ids.net_gold_weight_g",
        "state",
        "approved_by_employee_id",
        "line_ids.stones_weight_g",
        "line_ids.jewellery_weight_g",
        "line_ids.weight_reading_g",
    )
    def _compute_weights(self):
        for count in self:
            found = count.line_ids.filtered(lambda line: line.status in ("found", "unexpected"))
            missing = count.line_ids.filtered(lambda line: line.status == "to_find")
            count.summary_html = count._summary_html()
            count.found_net_gold_g = sum(found.mapped("net_gold_weight_g"))
            count.missing_net_gold_g = sum(missing.mapped("net_gold_weight_g"))
            count.found_stones_g = sum(found.mapped("stones_weight_g"))
            count.missing_stones_g = sum(missing.mapped("stones_weight_g"))
            count.found_jewellery_g = sum(found.mapped("jewellery_weight_g"))
            count.missing_jewellery_g = sum(missing.mapped("jewellery_weight_g"))
            count.found_reading_g = sum(found.mapped("weight_reading_g"))
            count.missing_reading_g = sum(missing.mapped("weight_reading_g"))

    @api.model
    def _prefix_options(self):
        """SKU prefixes with pieces in stock anywhere, with how many."""
        self.env.cr.execute("""
            SELECT upper(split_part(pp.default_code, '-', 1)) AS prefix, count(DISTINCT pp.id)
              FROM stock_quant q
              JOIN stock_location l ON l.id = q.location_id AND l.usage = 'internal'
              JOIN product_product pp ON pp.id = q.product_id
             WHERE q.quantity > 0 AND pp.default_code LIKE '%%-%%'
             GROUP BY 1 ORDER BY 1
        """)
        return [(prefix, f"{prefix} · {n} in stock") for prefix, n in self.env.cr.fetchall()]

    @api.onchange("prefix_choice")
    def _onchange_prefix_choice(self):
        if self.prefix_choice:
            self.sku_prefix = self.prefix_choice

    @api.onchange("warehouse_id")
    def _onchange_warehouse_id(self):
        # The warehouse's main stock location by default; clear it to count the
        # whole warehouse.
        self.location_id = self.warehouse_id.lot_stock_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = (
                    self.env["ir.sequence"].next_by_code("jewellery.stock.count") or "New"
                )
        return super().create(vals_list)

    # --- scope / expected set ------------------------------------------------

    def _scope_locations(self):
        """Internal locations this count covers: the specific location if set,
        otherwise every internal location under the chosen warehouse."""
        self.ensure_one()
        if self.location_id:
            return self.location_id
        if self.warehouse_id:
            return self.env["stock.location"].search(
                [
                    ("usage", "=", "internal"),
                    ("id", "child_of", self.warehouse_id.view_location_id.id),
                ]
            )
        return self.env["stock.location"]

    def _home_location(self):
        """Where 'transfer to this location' puts a piece."""
        self.ensure_one()
        return self.location_id or self.warehouse_id.lot_stock_id

    def _prefix(self):
        return (self.sku_prefix or "").strip().upper()

    @staticmethod
    def _code_prefix(code):
        return (code or "").strip().split("-")[0].upper()

    def _expected_products(self, locations):
        """product.product with our prefix and positive on-hand in the scope."""
        quants = (
            self.env["stock.quant"]
            .sudo()
            .search(
                [
                    ("location_id", "in", locations.ids),
                    ("quantity", ">", 0),
                ]
            )
        )
        prefix = self._prefix()
        return quants.product_id.filtered(lambda p: self._code_prefix(p.default_code) == prefix)

    # --- actions -------------------------------------------------------------

    def action_start(self):
        self.ensure_one()
        if not self._prefix():
            raise UserError("Please set a SKU prefix to count.")
        locations = self._scope_locations()
        if not locations:
            raise UserError("Please choose a warehouse or a location to count.")
        self.line_ids.unlink()
        products = self._expected_products(locations)
        self.write(
            {
                "state": "in_progress",
                "start_date": fields.Datetime.now(),
                "line_ids": [(0, 0, {"product_id": p.id, "status": "to_find"}) for p in products],
            }
        )
        return self.action_open_scanner()

    def action_open_scanner(self):
        self.ensure_one()
        if self.state == "draft":
            return self.action_start()
        return {
            "type": "ir.actions.client",
            "tag": "jewellery_stock_count_scanner",
            "name": self.name,
            "params": {"count_id": self.id},
            "context": {"active_id": self.id, "count_id": self.id},
        }

    def action_finish(self):
        """Closing needs an admin badge, which the scan screen asks for."""
        return self.action_open_scanner()

    def action_reset_to_draft(self):
        self.ensure_one()
        if self.state == "done":
            raise UserError("An approved count has already changed stock and cannot be reset.")
        self.line_ids.unlink()
        self.write({"state": "draft", "start_date": False, "end_date": False})

    # --- fast SQL payload + bus.bus delta sync --------------------------------

    @api.model
    def _fast_lines_sql(self, count_ids, since_seq=None, line_ids=None):
        """Fetch compact line DTOs in ONE SQL query (no ORM hydration)."""
        if not count_ids and not line_ids:
            return []
        where = []
        params = []
        if count_ids:
            where.append("l.count_id IN %s")
            params.append(tuple(int(i) for i in count_ids))
        if line_ids:
            where.append("l.id IN %s")
            params.append(tuple(int(i) for i in line_ids))
        if since_seq is not None:
            where.append("l.line_seq > %s")
            params.append(int(since_seq))
        self.env.cr.execute(
            f"""
            SELECT l.id, l.count_id, c.name, COALESCE(c.sku_prefix, ''),
                   l.product_id, COALESCE(l.default_code, ''),
                   l.status, COALESCE(l.reason, ''),
                   COALESCE(l.resolution, ''), COALESCE(loc.complete_name, ''),
                   l.scanned_at,
                   COALESCE(l.net_gold_weight_g, 0),
                   COALESCE(l.stones_weight_g, 0),
                   COALESCE(l.jewellery_weight_g, 0),
                   COALESCE(l.weight_reading_g, 0)
              FROM jewellery_stock_count_line l
              JOIN jewellery_stock_count c ON c.id = l.count_id
         LEFT JOIN stock_location loc ON loc.id = l.resolution_location_id
             WHERE {" AND ".join(where)}
             ORDER BY l.status, l.default_code, l.id
        """,
            tuple(params),
        )
        out = []
        for (
            lid,
            cid,
            cname,
            pref,
            pid,
            sku,
            status,
            reason,
            res,
            res_loc,
            scanned_at,
            ng,
            st,
            jw,
            rd,
        ) in self.env.cr.fetchall():
            scanned = fields.Datetime.to_string(scanned_at) if scanned_at else ""
            out.append(
                {
                    "id": lid,
                    "count_id": cid,
                    "count_name": cname,
                    "prefix": pref,
                    "product_id": pid,
                    "sku": sku,
                    "status": status,
                    "reason": reason,
                    "resolution": res,
                    "resolution_location": res_loc,
                    "scanned_at": scanned[11:19] if scanned else "",
                    "scanned_ts": scanned,
                    "w": [
                        round(float(ng), 3),
                        round(float(st), 3),
                        round(float(jw), 3),
                        round(float(rd), 3),
                    ],
                }
            )
        return out

    @staticmethod
    def _stats_from_lines(lines):
        """Compute stats + weights from fast SQL line DTOs in a single pass."""
        found = missing = extra = unresolved = 0
        fw = [0.0, 0.0, 0.0, 0.0]
        mw = [0.0, 0.0, 0.0, 0.0]
        for line in lines:
            w = line["w"]
            if line["status"] in ("found", "unexpected"):
                found += 1
                if line["status"] == "unexpected":
                    extra += 1
                for i in range(4):
                    fw[i] += w[i]
            else:
                missing += 1
                if not line["resolution"]:
                    unresolved += 1
                for i in range(4):
                    mw[i] += w[i]
        total = found + missing
        return {
            "total": total,
            "expected": total,
            "found": found,
            "missing": missing,
            "extra": extra,
            "unexpected": extra,
            "progress": round(100.0 * found / total, 1) if total else 0.0,
            "unresolved": unresolved,
            "weights": {
                "found": {
                    "net_gold": round(fw[0], 3),
                    "stones": round(fw[1], 3),
                    "jewellery": round(fw[2], 3),
                    "readings": round(fw[3], 3),
                },
                "missing": {
                    "net_gold": round(mw[0], 3),
                    "stones": round(mw[1], 3),
                    "jewellery": round(mw[2], 3),
                    "readings": round(mw[3], 3),
                },
                "total": {
                    "net_gold": round(fw[0] + mw[0], 3),
                    "stones": round(fw[1] + mw[1], 3),
                    "jewellery": round(fw[2] + mw[2], 3),
                    "readings": round(fw[3] + mw[3], 3),
                },
            },
        }

    def _bump_sync_seq(self):
        """Atomically increment sync_seq on this count and its parent take."""
        self.ensure_one()
        cr = self.env.cr
        cr.execute(
            "UPDATE jewellery_stock_count SET sync_seq = COALESCE(sync_seq, 0) + 1 "
            "WHERE id = %s RETURNING sync_seq",
            (self.id,),
        )
        count_seq = cr.fetchone()[0]
        take_seq = 0
        if self.take_id:
            cr.execute(
                "UPDATE jewellery_stock_take SET sync_seq = COALESCE(sync_seq, 0) + 1 "
                "WHERE id = %s RETURNING sync_seq",
                (self.take_id.id,),
            )
            take_seq = cr.fetchone()[0]
        self.invalidate_recordset(["sync_seq"])
        if self.take_id:
            self.take_id.invalidate_recordset(["sync_seq"])
        return count_seq, take_seq

    def _broadcast_delta(
        self,
        upsert_lines=None,
        remove_ids=None,
        reload_all=False,
        mini_states=None,
        actor_name=None,
    ):
        """Stamp line_seq / tombstones and push a tiny delta over bus.bus."""
        self.ensure_one()
        cr = self.env.cr
        count_seq, take_seq = self._bump_sync_seq()
        upsert_ids = upsert_lines.ids if upsert_lines else []
        rem_ids = [int(i) for i in (remove_ids or [])]
        eff_seq = take_seq if self.take_id else count_seq

        if upsert_ids:
            cr.execute(
                "UPDATE jewellery_stock_count_line SET line_seq = %s WHERE id IN %s",
                (eff_seq, tuple(upsert_ids)),
            )
            upsert_lines.invalidate_recordset(["line_seq"])

        Tombstone = self.env["jewellery.stock.count.tombstone"].sudo()
        if reload_all:
            Tombstone.create(
                {
                    "take_id": self.take_id.id if self.take_id else False,
                    "count_id": self.id,
                    "line_id": 0,
                    "seq": eff_seq,
                    "is_reload": True,
                }
            )
        elif rem_ids:
            Tombstone.create(
                [
                    {
                        "take_id": self.take_id.id if self.take_id else False,
                        "count_id": self.id,
                        "line_id": lid,
                        "seq": eff_seq,
                        "is_reload": False,
                    }
                    for lid in rem_ids
                ]
            )

        # Keep tombstone table tiny (last 500 events per take/count)
        if eff_seq > 500:
            if self.take_id:
                cr.execute(
                    "DELETE FROM jewellery_stock_count_tombstone WHERE take_id = %s AND seq < %s",
                    (self.take_id.id, eff_seq - 500),
                )
            else:
                cr.execute(
                    "DELETE FROM jewellery_stock_count_tombstone WHERE count_id = %s AND seq < %s",
                    (self.id, eff_seq - 500),
                )

        upsert_dtos = self._fast_lines_sql(None, line_ids=upsert_ids) if upsert_ids else []
        bus = self.env["bus.bus"].sudo()
        base_payload = {
            "type": "reload" if reload_all else "delta",
            "count_id": self.id,
            "take_id": self.take_id.id if self.take_id else False,
            "upsert": upsert_dtos,
            "remove": rem_ids,
            "mini_states": mini_states or {},
            "by": actor_name or self.env.user.name or "",
        }
        bus._sendone(
            stock_count_channel("count", self.id),
            "jewellery_sc_event",
            dict(base_payload, seq=count_seq),
        )
        if self.take_id:
            bus._sendone(
                stock_count_channel("take", self.take_id.id),
                "jewellery_sc_event",
                dict(base_payload, seq=take_seq),
            )
        return count_seq, take_seq, upsert_dtos

    @api.model
    def _drop_product_from_other_open_counts(
        self, products, exclude_take=None, exclude_count=None, source_location=None
    ):
        """Remove products from other open counts and broadcast delta removals."""
        if not products:
            return
        domain = [
            ("product_id", "in", products.ids),
            ("count_id.state", "=", "in_progress"),
        ]
        if exclude_count:
            domain.append(("count_id", "!=", exclude_count.id))
        if exclude_take:
            domain.append(("count_id.take_id", "!=", exclude_take.id))
        lines = self.env["jewellery.stock.count.line"].sudo().search(domain)
        if not lines:
            return
        by_count = {}
        for line in lines:
            count = line.count_id
            if source_location:
                scope = count.location_id or count.warehouse_id.view_location_id
                if not scope or not (source_location.parent_path or "").startswith(
                    scope.parent_path or "~"
                ):
                    continue
            by_count.setdefault(count, []).append(line)
        for count, count_lines in by_count.items():
            line_rec = self.env["jewellery.stock.count.line"].sudo().union(*count_lines)
            rem_ids = line_rec.ids
            line_rec.unlink()
            count._broadcast_delta(remove_ids=rem_ids)

    def _find_line_for_update(self, product_id):
        """Indexed, concurrency-safe lookup of one line in this count."""
        self.ensure_one()
        self.env.cr.execute(
            "SELECT id FROM jewellery_stock_count_line "
            "WHERE count_id = %s AND product_id = %s FOR UPDATE",
            (self.id, int(product_id)),
        )
        row = self.env.cr.fetchone()
        return (
            self.env["jewellery.stock.count.line"].browse(row[0])
            if row
            else self.env["jewellery.stock.count.line"]
        )

    def _create_line_safe(self, vals):
        """Insert a count line safely under concurrent scans of the same SKU."""
        try:
            with self.env.cr.savepoint():
                return self.env["jewellery.stock.count.line"].create(vals), True
        except IntegrityError:
            return self._find_line_for_update(vals["product_id"]), False

    # --- scanning ------------------------------------------------------------

    def process_scan(self, barcode):
        """Resolve one scanned barcode in O(1), broadcast delta over bus.bus,
        and return a compact delta response (no full-list serialization)."""
        self.ensure_one()
        code = (barcode or "").strip()
        if not code:
            return self._scan_delta_result("empty", "", "Empty scan")

        product = self.env["product.product"].search(
            ["|", ("barcode", "=", code), ("default_code", "=", code)], limit=1
        )
        if not product:
            return self._scan_delta_result("unknown", code, "Unknown barcode")

        sku = product.default_code or product.display_name
        line = self._find_line_for_update(product.id)

        # Part of a full count: a piece of another prefix belongs to that
        # prefix's mini count. File it there and say so.
        sibling = self._sibling_for(product) if not line else self.env["jewellery.stock.count"]
        if sibling:
            res = sibling.process_scan(code)
            result = "routed" if res["result"] in ("found", "moved", "already") else "unexpected"
            return self._scan_delta_result(
                result,
                sku,
                f"{res['message']} — filed in {sibling.sku_prefix} ({sibling.name})",
                product=product,
                delta=res.get("delta"),
                seq=res.get("seq"),
                take_seq=res.get("take_seq"),
            )

        if line and line.status == "found":
            return self._scan_delta_result("already", sku, "Already found", product=product)
        if line and line.status == "to_find":
            line.write(
                {
                    "status": "found",
                    "scanned_at": fields.Datetime.now(),
                    "resolution": False,
                    "resolution_location_id": False,
                }
            )
            c_seq, t_seq, upserts = self._broadcast_delta(upsert_lines=line)
            return self._scan_delta_result(
                "found",
                sku,
                "Found",
                product=product,
                delta={"upsert": upserts, "remove": []},
                seq=c_seq,
                take_seq=t_seq,
            )

        if line and line.status == "unexpected":
            return self._scan_delta_result(
                "already", sku, f"Already scanned ({line.reason})", product=product
            )

        # Odoo has it in another location but it is physically here: move it
        # here now, remove it from any other branch's open stock count, sync
        # the new warehouse to the Ops app, and carry on scanning.
        elsewhere = self._elsewhere_quants(product)
        in_scope = (
            self.env["stock.quant"]
            .sudo()
            .search_count(
                [
                    ("product_id", "=", product.id),
                    ("location_id", "in", self._scope_locations().ids),
                    ("quantity", ">", 0),
                ]
            )
        )
        home = self._home_location()
        if elsewhere and not in_scope and home and self.state == "in_progress":
            origin = ", ".join(elsewhere.location_id.mapped("complete_name"))
            elsewhere.move_quants(
                location_dest_id=home, message=f"{self.name}: {sku} scanned in {home.complete_name}"
            )
            # Remove from any other branch's open stock count & broadcast live
            self._drop_product_from_other_open_counts(
                product, exclude_take=self.take_id, exclude_count=self
            )
            # Push new branch to Ops app (after commit, non-blocking)
            if hasattr(self.env["stock.picking"], "_jewellery_push_ops_warehouse"):
                self.env["stock.picking"]._jewellery_push_ops_warehouse(product, home)
            note = f"moved here from {origin}"
            ours = self._code_prefix(product.default_code) == self._prefix()
            new_line, created = self._create_line_safe(
                {
                    "count_id": self.id,
                    "product_id": product.id,
                    "status": "found" if ours else "unexpected",
                    "reason": note if ours else f"wrong prefix; {note}",
                    "scanned_at": fields.Datetime.now(),
                }
            )
            if not created:
                return self._scan_delta_result("already", sku, "Already scanned", product=product)
            c_seq, t_seq, upserts = self._broadcast_delta(upsert_lines=new_line)
            return self._scan_delta_result(
                "moved",
                sku,
                f"Found, {note}" if ours else f"Wrong prefix; {note}",
                product=product,
                delta={"upsert": upserts, "remove": []},
                seq=c_seq,
                take_seq=t_seq,
            )

        reason = self._unexpected_reason(product)
        new_line, created = self._create_line_safe(
            {
                "count_id": self.id,
                "product_id": product.id,
                "status": "unexpected",
                "reason": reason,
                "scanned_at": fields.Datetime.now(),
            }
        )
        if not created:
            return self._scan_delta_result(
                "already", sku, f"Already scanned ({new_line.reason or reason})", product=product
            )
        c_seq, t_seq, upserts = self._broadcast_delta(upsert_lines=new_line)
        return self._scan_delta_result(
            "unexpected",
            sku,
            f"Found · extra: {reason}",
            product=product,
            delta={"upsert": upserts, "remove": []},
            seq=c_seq,
            take_seq=t_seq,
        )

    def _sibling_for(self, product):
        """The open mini count of the same full count that owns this piece's
        prefix, when it isn't this one."""
        prefix = self._code_prefix(product.default_code)
        if not self.take_id or not prefix or prefix == self._prefix():
            return self.env["jewellery.stock.count"]
        return self.take_id.count_ids.filtered(
            lambda c: c.state == "in_progress" and c._prefix() == prefix
        )[:1]

    def _unexpected_reason(self, product):
        if self._code_prefix(product.default_code) != self._prefix():
            return "wrong prefix"
        quants = (
            self.env["stock.quant"]
            .sudo()
            .search(
                [
                    ("product_id", "=", product.id),
                    ("location_id.usage", "=", "internal"),
                    ("quantity", ">", 0),
                ]
            )
        )
        scope = self._scope_locations()
        here = quants.filtered(lambda q: q.location_id in scope)
        if here:
            return "not in this count"
        if quants:
            return "in " + ", ".join(quants.location_id.mapped("complete_name"))
        return "sold / no stock in Odoo"

    def _elsewhere_quants(self, product):
        """On-hand of this piece in internal locations outside this count."""
        return (
            self.env["stock.quant"]
            .sudo()
            .search(
                [
                    ("product_id", "=", product.id),
                    ("location_id.usage", "=", "internal"),
                    ("location_id", "not in", self._scope_locations().ids),
                    ("quantity", ">", 0),
                ]
            )
        )

    # --- resolving missing pieces ---------------------------------------------

    def _check_open(self):
        if self.state != "in_progress":
            raise UserError("This count is not in progress.")

    def set_resolution(self, line_id, resolution, location_id=False):
        """Mark a missing piece (from the scan screen). ``resolution`` False
        clears it. Nothing changes in stock until the count is approved."""
        self.ensure_one()
        self._check_open()
        line = self.line_ids.filtered(lambda line: line.id == line_id)
        if not line or line.status == "found":
            raise UserError("This piece was found; there is nothing to decide.")
        if resolution and resolution not in dict(RESOLUTIONS):
            raise UserError("Unknown resolution.")
        if line.status == "unexpected" and resolution not in (False, "transfer_here"):
            raise UserError("An unexpected piece can only be transferred to this location.")
        if line.status == "to_find" and resolution and resolution not in MISSING_RESOLUTIONS:
            raise UserError("Choose what happened to the missing piece.")
        if resolution == "transfer_here" and not self._elsewhere_quants(line.product_id):
            raise UserError("Odoo has no stock of this piece in another location to transfer.")
        location = self.env["stock.location"]
        if resolution == "other_location":
            location = self.env["stock.location"].browse(int(location_id or 0)).exists()
            if not location or location.usage != "internal":
                raise UserError("Choose the location where the piece is.")
            if location in self._scope_locations():
                raise UserError("That location is part of this count; scan the piece instead.")
        line.write(
            {
                "resolution": resolution or False,
                "resolution_location_id": location.id or False,
                "resolved_by_id": self.env.user.id if resolution else False,
                "resolved_at": fields.Datetime.now() if resolution else False,
            }
        )
        c_seq, t_seq, upserts = self._broadcast_delta(upsert_lines=line)
        return {
            "seq": c_seq,
            "take_seq": t_seq,
            "delta": {"upsert": upserts, "remove": []},
        }

    def other_locations(self):
        """Internal locations outside this count, for 'in another location'."""
        self.ensure_one()
        scope = self._scope_locations()
        locations = self.env["stock.location"].search(
            [("usage", "=", "internal"), ("id", "not in", scope.ids)], order="complete_name"
        )
        return [{"id": loc.id, "name": loc.complete_name} for loc in locations]

    # --- approval (admin badge) ------------------------------------------------

    def _badge_admin(self, badge):
        """The employee whose badge this is, when they are an admin: a manager
        on any POS register (Employees with advanced rights), or a user in the
        POS manager group — the same people who approve below-minimum sales."""
        badge = (badge or "").strip()
        if not badge:
            return self.env["hr.employee"]
        # A badge that is not a plain ID (a QR with a link) is stored as its key.
        employee = (
            self.env["hr.employee"]
            .sudo()
            .search([("barcode", "in", list({badge, badge_key(badge)} - {""}))], limit=1)
        )
        if not employee:
            return employee
        configs = self.env["pos.config"].sudo().search([])
        if "advanced_employee_ids" in configs._fields and employee in configs.advanced_employee_ids:
            return employee
        group = self.env.ref("point_of_sale.group_pos_manager", raise_if_not_found=False)
        if group and employee.user_id and group in employee.user_id.all_group_ids:
            return employee
        return self.env["hr.employee"]

    def action_approve(self, badge):
        """Close the count with an admin's badge and apply every resolution."""
        self.ensure_one()
        self._check_open()
        employee = self._badge_admin(badge)
        if not employee:
            raise UserError("That badge does not belong to an admin.")
        unresolved = self.line_ids.filtered(
            lambda line: line.status == "to_find" and not line.resolution
        )
        if unresolved:
            raise UserError(
                f"{len(unresolved)} missing piece(s) still need a decision: "
                + ", ".join(unresolved[:10].mapped("default_code"))
            )
        moves = self.env["account.move"]
        for line in self.line_ids.filtered(
            lambda line: (
                (line.status == "to_find" and line.resolution != "keep")
                or (line.status == "unexpected" and line.resolution == "transfer_here")
            )
        ):
            moves |= line._apply_resolution()
        self.write(
            {
                "state": "done",
                "end_date": fields.Datetime.now(),
                "approved_by_employee_id": employee.id,
                "approved_at": fields.Datetime.now(),
                "adjustment_move_ids": [(6, 0, moves.ids)],
            }
        )
        self.take_id._check_done()
        self._broadcast_delta(reload_all=True, mini_states={self.id: "done"})
        return self.get_scan_state()

    # --- piece details for the side panel ------------------------------------

    def get_piece(self, product_id):
        self.ensure_one()
        product = self.env["product.product"].browse(int(product_id)).exists()
        if not product:
            raise UserError("Piece not found.")
        tmpl = product.product_tmpl_id
        line = self.line_ids.filtered(lambda line: line.product_id == product)[:1]
        quants = (
            self.env["stock.quant"]
            .sudo()
            .search(
                [
                    ("product_id", "=", product.id),
                    ("location_id.usage", "=", "internal"),
                    ("quantity", "!=", 0),
                ]
            )
        )
        type_labels = (
            dict(tmpl._fields["jewellery_type"].selection)
            if "jewellery_type" in tmpl._fields
            else {}
        )
        stones = tmpl.stone_ids if "stone_ids" in tmpl._fields else []
        return {
            "product_id": product.id,
            "sku": product.default_code or "",
            "name": (
                tmpl.website_title
                if "website_title" in tmpl._fields and tmpl.website_title
                else product.display_name
            ),
            "category": tmpl.categ_id.complete_name or "",
            "type": type_labels.get(tmpl.jewellery_type, "") if type_labels else "",
            "karat": (tmpl.gold_purity or "") if "gold_purity" in tmpl._fields else "",
            "weights": {
                "jewellery": tmpl.gross_jewellery_weight_g,
                "net_gold": tmpl.net_gold_weight_g,
                "stones": tmpl.stones_weight_g,
                "reading": tmpl.weight_reading_g,
            },
            "stones": [
                {
                    "qty": st.quantity,
                    "shape": st.shape or "",
                    "carat": st.total_carat,
                    "color": st.color or "",
                    "clarity": st.clarity or "",
                    "kind": st.stone_kind,
                    "weight_g": st.weight_g,
                    "pearl_color": st.pearl_color or "",
                }
                for st in stones
            ],
            "price": tmpl.list_price,
            "image": f"/web/image/product.product/{product.id}/image_512"
            if product.image_128
            else "",
            "on_hand": [
                {"location": q.location_id.complete_name, "qty": q.quantity} for q in quants
            ],
            "elsewhere": [q.location_id.complete_name for q in self._elsewhere_quants(product)],
            "home": self._home_location().complete_name or "",
            "line": line
            and {
                "id": line.id,
                "status": line.status,
                "reason": line.reason or "",
                "resolution": line.resolution or "",
                "resolution_location": line.resolution_location_id.complete_name or "",
                "scanned_at": fields.Datetime.to_string(line.scanned_at)[11:19]
                if line.scanned_at
                else "",
            }
            or False,
        }

    def get_piece_by_line(self, line_id):
        self.ensure_one()
        line = self.line_ids.filtered(lambda line: line.id == line_id)
        if not line:
            raise UserError("Line not found.")
        return self.get_piece(line.product_id.id)

    # --- payloads for the OWL scan screen ------------------------------------

    @staticmethod
    def _wsum(lines):
        return {
            "net_gold": round(sum(lines.mapped("net_gold_weight_g")), 3),
            "stones": round(sum(lines.mapped("stones_weight_g")), 3),
            "jewellery": round(sum(lines.mapped("jewellery_weight_g")), 3),
            "readings": round(sum(lines.mapped("weight_reading_g")), 3),
        }

    def _summary_html(self):
        return summary_table_html(self._stats_dict(), self._meta_html())

    def _meta_html(self):
        """One line under the title: what is counted, where, by whom, when."""
        self.ensure_one()
        parts = [f"<b>{escape(self.sku_prefix or '')}</b>"] if self.sku_prefix else []
        place = self.location_id.complete_name or self.warehouse_id.name
        if place:
            parts.append(escape(place))
        if self.user_id:
            parts.append(f"by {escape(self.user_id.name)}")
        if self.start_date:
            parts.append(
                f"started {fields.Datetime.context_timestamp(self, self.start_date):%d %b, %H:%M}"
            )
        if self.state == "done" and self.approved_by_employee_id:
            parts.append(f"approved by {escape(self.approved_by_employee_id.name)}")
        return " · ".join(parts)

    def _stats_dict(self):
        """Found = every piece scanned here (on Odoo's list or not), Missing =
        listed pieces not scanned yet, Total = Found + Missing. Extra = the
        found pieces Odoo did not list here (already warned at scan)."""
        self.ensure_one()
        found_lines = self.line_ids.filtered(lambda line: line.status in ("found", "unexpected"))
        missing_lines = self.line_ids.filtered(lambda line: line.status == "to_find")
        found = len(found_lines)
        missing = len(missing_lines)
        total = found + missing
        return {
            "total": total,
            "expected": total,
            "found": found,
            "missing": missing,
            "extra": len(found_lines.filtered(lambda line: line.status == "unexpected")),
            "unexpected": len(found_lines.filtered(lambda line: line.status == "unexpected")),
            "progress": round(100.0 * found / total, 1) if total else 0.0,
            "unresolved": len(missing_lines.filtered(lambda line: not line.resolution)),
            "weights": {
                "found": self._wsum(found_lines),
                "missing": self._wsum(missing_lines),
                "total": self._wsum(found_lines | missing_lines),
            },
        }

    def _lines_payload(self):
        self.ensure_one()
        out = []
        for line in self.line_ids:
            scanned = fields.Datetime.to_string(line.scanned_at) if line.scanned_at else ""
            out.append(
                {
                    "id": line.id,
                    "product_id": line.product_id.id,
                    "sku": line.default_code or "",
                    "resolution": line.resolution or "",
                    "resolution_location": line.resolution_location_id.complete_name or "",
                    "status": line.status,
                    "reason": line.reason or "",
                    "scanned_at": scanned[11:19] if scanned else "",
                }
            )
        return out

    def _scan_delta_result(
        self, result, sku, message, product=None, delta=None, seq=None, take_seq=None
    ):
        self.ensure_one()
        if product is None and sku:
            product = self.env["product.product"].search(
                ["|", ("barcode", "=", sku), ("default_code", "=", sku)], limit=1
            )
        return {
            "result": result,
            "sku": sku,
            "piece": self.get_piece(product.id) if product else False,
            "message": message,
            "seq": seq if seq is not None else self.sync_seq,
            "take_seq": take_seq
            if take_seq is not None
            else (self.take_id.sync_seq if self.take_id else 0),
            "delta": delta or {"upsert": [], "remove": []},
        }

    def get_scan_state(self):
        """Full state for the scan screen on load — single SQL query (~5 ms)."""
        self.ensure_one()
        scope = self.location_id.display_name or (
            self.warehouse_id.display_name if self.warehouse_id else ""
        )
        lines = self._fast_lines_sql([self.id])
        return {
            "id": self.id,
            "name": self.name,
            "sku_prefix": self.sku_prefix or "",
            "scope": scope,
            "state": self.state,
            "approved_by": self.approved_by_employee_id.name or "",
            "take": self.take_id and {"id": self.take_id.id, "name": self.take_id.name} or False,
            "sync_seq": self.sync_seq,
            "channel": stock_count_channel("count", self.id),
            "stats": self._stats_from_lines(lines),
            "lines": lines,
        }

    def sync_since(self, last_seq=0):
        """Lightweight catch-up for stale/reconnected tabs."""
        self.ensure_one()
        last_seq = int(last_seq or 0)
        cur = self.sync_seq
        if cur <= last_seq:
            return {"mode": "ok", "seq": cur}
        if cur - last_seq > 100:
            return {"mode": "full", "state": self.get_scan_state()}
        Tombstone = self.env["jewellery.stock.count.tombstone"].sudo()
        tombs = Tombstone.search([("count_id", "=", self.id), ("seq", ">", last_seq)])
        if any(t.is_reload for t in tombs):
            return {"mode": "full", "state": self.get_scan_state()}
        upsert = self._fast_lines_sql([self.id], since_seq=last_seq)
        remove = [t.line_id for t in tombs if t.line_id]
        return {
            "mode": "delta",
            "seq": cur,
            "upsert": upsert,
            "remove": remove,
            "state": self.state,
        }

    def action_recalibrate(self):
        """Fast SQL recalibration of a single open mini count (keeps scans)."""
        self.ensure_one()
        if self.state != "in_progress":
            raise UserError("Only an in-progress stock count can be recalibrated.")
        locations = self._scope_locations()
        prefix = self._prefix()
        live = []
        if locations and prefix:
            self.env.cr.execute(
                """
                SELECT DISTINCT pp.id, upper(split_part(pp.default_code, '-', 1))
                  FROM stock_quant q
                  JOIN product_product pp ON pp.id = q.product_id
                 WHERE q.quantity > 0 AND q.location_id IN %s
                   AND upper(split_part(pp.default_code, '-', 1)) = %s
            """,
                (tuple(locations.ids), prefix),
            )
            live = self.env.cr.fetchall()
        self.env.cr.execute(
            """
            SELECT id, count_id, product_id, status, COALESCE(reason, '')
              FROM jewellery_stock_count_line
             WHERE count_id = %s
        """,
            (self.id,),
        )
        open_lines = [
            {
                "id": lid,
                "count_id": cid,
                "prefix": prefix,
                "product_id": pid,
                "status": st,
                "reason": rsn,
            }
            for lid, cid, pid, st, rsn in self.env.cr.fetchall()
        ]
        plan = stock_count_recalibrate_plan(
            live, open_lines, open_counts=[{"id": self.id, "prefix": prefix}]
        )
        Line = self.env["jewellery.stock.count.line"].sudo()
        if plan["remove_line_ids"]:
            Line.browse(plan["remove_line_ids"]).unlink()
        if plan["promote_line_ids"]:
            Line.browse(plan["promote_line_ids"]).write({"status": "found", "reason": False})
        new_pids = plan["add_by_prefix"].get(prefix, [])
        if new_pids:
            Line.create(
                [{"count_id": self.id, "product_id": pid, "status": "to_find"} for pid in new_pids]
            )
        self.write({"last_recalibrated_at": fields.Datetime.now()})
        self._broadcast_delta(reload_all=True)
        return self.get_scan_state()


class JewelleryStockCountLine(models.Model):
    _name = "jewellery.stock.count.line"
    _description = "Jewellery Stock Count Line"
    _order = "status, default_code"

    count_id = fields.Many2one(
        "jewellery.stock.count", required=True, ondelete="cascade", index=True
    )
    product_id = fields.Many2one("product.product", required=True, ondelete="cascade", index=True)
    default_code = fields.Char(related="product_id.default_code", string="SKU", store=True)
    status = fields.Selection(
        [("to_find", "Missing"), ("found", "Found"), ("unexpected", "Found · extra")],
        default="to_find",
        required=True,
        index=True,
    )
    reason = fields.Char(string="Note")
    scanned_at = fields.Datetime()
    line_seq = fields.Integer(default=0, index=True, copy=False)
    resolution = fields.Selection(RESOLUTIONS, string="Decision", copy=False)
    resolution_location_id = fields.Many2one(
        "stock.location", string="Found In", domain="[('usage', '=', 'internal')]", copy=False
    )
    resolved_by_id = fields.Many2one("res.users", string="Decided By", copy=False)
    resolved_at = fields.Datetime(copy=False)

    # Per-piece weights, pulled from the product template (see the Weight
    # Inventory report). Stored so they aggregate per count without re-reading
    # the product each time.
    net_gold_weight_g = fields.Float(
        related="product_id.product_tmpl_id.net_gold_weight_g",
        string="Net Gold (g)",
        store=True,
        digits=(16, 3),
    )
    stones_weight_g = fields.Float(
        related="product_id.product_tmpl_id.stones_weight_g",
        string="Stones (g)",
        store=True,
        digits=(16, 3),
    )
    jewellery_weight_g = fields.Float(
        related="product_id.product_tmpl_id.gross_jewellery_weight_g",
        string="Jewellery (g)",
        store=True,
        digits=(16, 3),
    )
    weight_reading_g = fields.Float(
        related="product_id.product_tmpl_id.weight_reading_g",
        string="Reading (g)",
        store=True,
        digits=(16, 3),
    )

    def _apply_resolution(self):
        """Apply this missing piece's decision (on approval). Returns the
        journal entry it posted, if any."""
        self.ensure_one()
        count = self.count_id
        product = self.product_id
        quants = (
            self.env["stock.quant"]
            .sudo()
            .search(
                [
                    ("product_id", "=", product.id),
                    ("location_id", "in", count._scope_locations().ids),
                    ("quantity", ">", 0),
                ]
            )
        )
        label = f"{count.name}: {product.default_code or product.display_name}"
        if self.resolution == "transfer_here":
            elsewhere = count._elsewhere_quants(product)
            if elsewhere and count._home_location():
                elsewhere.move_quants(
                    location_dest_id=count._home_location(),
                    message=f"{label} found here in the count",
                )
            return self.env["account.move"]
        if self.resolution == "other_location":
            if quants:
                quants.move_quants(
                    location_dest_id=self.resolution_location_id,
                    message=f"{label} found in {self.resolution_location_id.complete_name}",
                )
            return self.env["account.move"]

        qty = sum(quants.mapped("quantity"))
        if not qty:
            return self.env["account.move"]
        cost = qty * product.standard_price
        for quant in quants:
            qc = quant.with_context(inventory_mode=True, inventory_name=label)
            qc.inventory_quantity = 0
            qc.action_apply_inventory()
        company = count.env.company
        if company.currency_id.is_zero(cost):
            return self.env["account.move"]
        accounts = product.product_tmpl_id.get_product_accounts()
        stock_account = accounts.get("stock_valuation")
        if self.resolution == "lost":
            debit_account = (
                self.env["account.account"]
                .sudo()
                .search(
                    [("code", "=", INVENTORY_LOSS_ACCOUNT_CODE), ("company_ids", "in", company.id)],
                    limit=1,
                )
            )
            if not debit_account:
                raise UserError(
                    f"Account {INVENTORY_LOSS_ACCOUNT_CODE} Inventory Loss is missing; "
                    "run scripts/accounting/configure_accounting.py."
                )
            what = "Lost"
        else:
            debit_account = accounts.get("expense")
            what = "Sold without invoice"
        if not stock_account or not debit_account:
            _logger.warning("[stock-count] %s: no accounts to book %s", label, cost)
            return self.env["account.move"]
        move = (
            self.env["account.move"]
            .sudo()
            .create(
                {
                    "journal_id": company.account_stock_journal_id.id,
                    "ref": f"{label} ({what})",
                    "line_ids": [
                        (
                            0,
                            0,
                            {
                                "account_id": debit_account.id,
                                "name": f"{label} ({what})",
                                "product_id": product.id,
                                "debit": company.currency_id.round(cost),
                            },
                        ),
                        (
                            0,
                            0,
                            {
                                "account_id": stock_account.id,
                                "name": f"{label} ({what})",
                                "product_id": product.id,
                                "credit": company.currency_id.round(cost),
                            },
                        ),
                    ],
                }
            )
        )
        move._post()
        return move

    _count_product_uniq = models.Constraint(
        "unique(count_id, product_id)",
        "This piece is already listed in this stock count.",
    )


class JewelleryStockCountTombstone(models.Model):
    """Lightweight log of removed line IDs / full-reload markers per sync_seq
    so stale or reconnected scanners can catch up via delta without reloading."""

    _name = "jewellery.stock.count.tombstone"
    _description = "Stock Count Sync Tombstone"
    _order = "seq desc, id desc"

    take_id = fields.Many2one("jewellery.stock.take", ondelete="cascade", index=True)
    count_id = fields.Many2one("jewellery.stock.count", ondelete="cascade", index=True)
    line_id = fields.Integer(required=True)
    seq = fields.Integer(required=True, index=True)
    is_reload = fields.Boolean(default=False)
