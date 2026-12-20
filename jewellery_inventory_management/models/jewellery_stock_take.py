# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

import logging
import time

from markupsafe import escape
from odoo import api, fields, models
from odoo.addons.jewellery_evaluator.jewellery_evaluator.utils import (
    stock_count_channel,
    stock_count_recalibrate_plan,
)
from odoo.exceptions import UserError

from .jewellery_stock_count import summary_table_html

_logger = logging.getLogger(__name__)
_BOOT_RECAL_LOCK_ID = 774209
_BOOT_RECAL_PARAM = "jewellery_inventory.last_boot_recalibrate_ts"


class JewelleryStockTake(models.Model):
    """A full stock count of a warehouse (or one of its locations).

    Starting it creates one mini count (``jewellery.stock.count``) per SKU
    prefix that has pieces on hand in the scope. Staff scan inside each mini
    count, several at once on different prefixes; a piece scanned in the
    wrong mini is filed into its own prefix's mini. Each mini is approved
    with an admin badge on its own; the full count is done when every mini is.

    Optionally, "Scan together" opens one scan screen over several mini
    counts at once (any subset of the open ones): every scan is filed into
    its own prefix's mini, the lists and totals are combined, and one admin
    badge approves all the selected minis.
    """

    _name = "jewellery.stock.take"
    _description = "Full Stock Count"
    _order = "create_date desc, id desc"

    name = fields.Char(default="New", required=True, copy=False, readonly=True)
    active = fields.Boolean(
        default=True, help="Archive an old full count to hide it and its mini counts."
    )
    warehouse_id = fields.Many2one(
        "stock.warehouse",
        string="Warehouse",
        required=True,
        default=lambda self: self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        ),
    )
    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        domain="[('usage', '=', 'internal'), ('warehouse_id', '=', warehouse_id)]",
        help="Count only this location. Leave empty to count the whole warehouse.",
    )
    state = fields.Selection(
        [("draft", "Draft"), ("in_progress", "In Progress"), ("done", "Done")],
        default="draft",
        required=True,
        copy=False,
    )
    user_id = fields.Many2one("res.users", string="Started By", default=lambda self: self.env.user)
    start_date = fields.Datetime(readonly=True, copy=False)
    end_date = fields.Datetime(readonly=True, copy=False)
    sync_seq = fields.Integer(default=0, copy=False)
    last_recalibrated_at = fields.Datetime(readonly=True, copy=False)
    note = fields.Text()

    count_ids = fields.One2many(
        "jewellery.stock.count", "take_id", string="Mini Counts", copy=False
    )

    mini_total = fields.Integer(compute="_compute_stats", string="Mini Counts")
    mini_done = fields.Integer(compute="_compute_stats", string="Approved")
    expected_count = fields.Integer(compute="_compute_stats", string="Total")
    found_count = fields.Integer(compute="_compute_stats", string="Found")
    missing_count = fields.Integer(compute="_compute_stats", string="Missing")
    unexpected_count = fields.Integer(compute="_compute_stats", string="Extra")
    summary_html = fields.Html(compute="_compute_stats", sanitize=False)
    progress = fields.Float(compute="_compute_stats", digits=(5, 1))
    missing_net_gold_g = fields.Float(
        compute="_compute_stats", digits=(16, 3), string="Missing net gold (g)"
    )

    @api.depends("count_ids.state", "count_ids.line_ids.status")
    def _compute_stats(self):
        for take in self:
            counts = take.count_ids
            take.mini_total = len(counts)
            take.mini_done = len(counts.filtered(lambda c: c.state == "done"))
            take.expected_count = sum(counts.mapped("expected_count"))
            take.found_count = sum(counts.mapped("found_count"))
            take.missing_count = sum(counts.mapped("missing_count"))
            take.unexpected_count = sum(counts.mapped("unexpected_count"))
            take.progress = (
                round(100.0 * take.found_count / take.expected_count, 1)
                if take.expected_count
                else 0.0
            )
            take.missing_net_gold_g = sum(counts.mapped("missing_net_gold_g"))
            take.summary_html = summary_table_html(take._sum_stats(counts), take._meta_html())

    @api.onchange("warehouse_id")
    def _onchange_warehouse_id(self):
        self.location_id = False

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("jewellery.stock.take") or "New"
        return super().create(vals_list)

    def write(self, vals):
        res = super().write(vals)
        if "active" in vals:
            # Archiving a full count hides its mini counts with it (and back).
            self.with_context(active_test=False).count_ids.write({"active": vals["active"]})
        return res

    def _scope_locations(self):
        self.ensure_one()
        if self.location_id:
            return self.location_id
        return self.env["stock.location"].search(
            [("usage", "=", "internal"), ("id", "child_of", self.warehouse_id.view_location_id.id)]
        )

    def _prefixes_in_scope(self):
        """SKU prefixes with pieces on hand in the scope, with how many."""
        self.ensure_one()
        locations = self._scope_locations()
        if not locations:
            return []
        self.env.cr.execute(
            """
            SELECT upper(split_part(pp.default_code, '-', 1)) AS prefix, count(DISTINCT pp.id)
              FROM stock_quant q
              JOIN product_product pp ON pp.id = q.product_id
             WHERE q.quantity > 0 AND q.location_id IN %s AND pp.default_code LIKE '%%-%%'
             GROUP BY 1 ORDER BY 1
        """,
            (tuple(locations.ids),),
        )
        return self.env.cr.fetchall()

    def action_start(self):
        self.ensure_one()
        if self.state != "draft":
            raise UserError("This count has already started.")
        prefixes = self._prefixes_in_scope()
        if not prefixes:
            raise UserError("No pieces on hand here to count.")
        Count = self.env["jewellery.stock.count"]
        for prefix, _n in prefixes:
            mini = Count.create(
                {
                    "take_id": self.id,
                    "sku_prefix": prefix,
                    "warehouse_id": self.warehouse_id.id,
                    "location_id": self.location_id.id or False,
                }
            )
            mini.action_start()
        self.write({"state": "in_progress", "start_date": fields.Datetime.now()})
        return True

    def _check_done(self):
        """Close the full count once every mini count is approved."""
        for take in self.filtered(lambda t: t.state == "in_progress"):
            if take.count_ids and all(c.state == "done" for c in take.count_ids):
                take.write({"state": "done", "end_date": fields.Datetime.now()})

    def action_reset_to_draft(self):
        self.ensure_one()
        if self.count_ids.filtered(lambda c: c.state == "done"):
            raise UserError(
                "Some mini counts are already approved and have changed stock; this count cannot be reset."
            )
        self.count_ids.unlink()
        self.write({"state": "draft", "start_date": False, "end_date": False})

    # --- fast SQL recalibration + post-restart hook ---------------------------

    def _register_hook(self):
        res = super()._register_hook()
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s)", (_BOOT_RECAL_LOCK_ID,))
                if self.env.cr.fetchone()[0]:
                    icp = self.env["ir.config_parameter"].sudo()
                    now = time.time()
                    try:
                        last = float(icp.get_param(_BOOT_RECAL_PARAM) or 0)
                    except (TypeError, ValueError):
                        last = 0.0
                    if now - last >= 60.0:
                        icp.set_param(_BOOT_RECAL_PARAM, str(now))
                        open_takes = self.sudo().search([("state", "=", "in_progress")])
                        for take in open_takes:
                            info = take._recalibrate_fast()
                            _logger.info(
                                "[stock-count] boot recalibrate %s: +%d -%d promoted=%d empty=%d",
                                take.name,
                                info["added"],
                                info["removed"],
                                info["promoted"],
                                info["empty_deleted"],
                            )
        except Exception:
            _logger.warning("[stock-count] post-restart recalibration skipped", exc_info=True)
        return res

    def _recalibrate_fast(self):
        """Set-based SQL recalibration of an open full count (keeps every scan).

        2 SQL queries instead of 24 ORM loops (~30 ms for 1,200 pieces).
        Broadcasts a single reload event over bus.bus if anything changed.
        """
        self.ensure_one()
        if self.state != "in_progress":
            raise UserError("Only an in-progress full count can be recalibrated.")
        cr = self.env.cr
        locations = self._scope_locations()
        live = []
        if locations:
            cr.execute(
                """
                SELECT DISTINCT pp.id, upper(split_part(pp.default_code, '-', 1))
                  FROM stock_quant q
                  JOIN product_product pp ON pp.id = q.product_id
                 WHERE q.quantity > 0 AND q.location_id IN %s AND pp.default_code LIKE '%%-%%'
            """,
                (tuple(locations.ids),),
            )
            live = cr.fetchall()

        cr.execute(
            """
            SELECT id, COALESCE(sku_prefix, ''), state
              FROM jewellery_stock_count
             WHERE take_id = %s AND active = true
        """,
            (self.id,),
        )
        all_minis = cr.fetchall()
        open_counts = [
            {"id": cid, "prefix": pref} for cid, pref, st in all_minis if st == "in_progress"
        ]
        done_count_ids = [cid for cid, _pref, st in all_minis if st == "done"]
        prefix_to_open_cid = {
            c["prefix"].strip().upper(): c["id"] for c in open_counts if c["prefix"]
        }

        open_lines = []
        if open_counts:
            cr.execute(
                """
                SELECT l.id, l.count_id, COALESCE(c.sku_prefix, ''), l.product_id,
                       l.status, COALESCE(l.reason, '')
                  FROM jewellery_stock_count_line l
                  JOIN jewellery_stock_count c ON c.id = l.count_id
                 WHERE l.count_id IN %s
            """,
                (tuple(c["id"] for c in open_counts),),
            )
            open_lines = [
                {
                    "id": lid,
                    "count_id": cid,
                    "prefix": pref,
                    "product_id": pid,
                    "status": st,
                    "reason": rsn,
                }
                for lid, cid, pref, pid, st, rsn in cr.fetchall()
            ]

        done_pids = set()
        if done_count_ids:
            cr.execute(
                "SELECT DISTINCT product_id FROM jewellery_stock_count_line WHERE count_id IN %s",
                (tuple(done_count_ids),),
            )
            done_pids = {row[0] for row in cr.fetchall()}

        plan = stock_count_recalibrate_plan(
            live, open_lines, open_counts=open_counts, done_product_ids=done_pids
        )

        Line = self.env["jewellery.stock.count.line"].sudo()
        Count = self.env["jewellery.stock.count"].sudo()
        removed = len(plan["remove_line_ids"])
        promoted = len(plan["promote_line_ids"])
        added = 0
        empty_deleted = len(plan["empty_count_ids"])

        if plan["remove_line_ids"]:
            Line.browse(plan["remove_line_ids"]).unlink()
        if plan["promote_line_ids"]:
            Line.browse(plan["promote_line_ids"]).write({"status": "found", "reason": False})

        new_line_vals = []
        for pref, pids in sorted(plan["add_by_prefix"].items()):
            cid = prefix_to_open_cid.get(pref)
            if not cid:
                mini = Count.create(
                    {
                        "take_id": self.id,
                        "sku_prefix": pref,
                        "warehouse_id": self.warehouse_id.id,
                        "location_id": self.location_id.id or False,
                        "state": "in_progress",
                        "start_date": fields.Datetime.now(),
                    }
                )
                cid = mini.id
                prefix_to_open_cid[pref] = cid
            for pid in pids:
                new_line_vals.append({"count_id": cid, "product_id": pid, "status": "to_find"})
        if new_line_vals:
            Line.create(new_line_vals)
            added = len(new_line_vals)

        if plan["empty_count_ids"]:
            Count.browse(plan["empty_count_ids"]).unlink()

        now = fields.Datetime.now()
        self.write({"last_recalibrated_at": now})
        if removed or promoted or added or empty_deleted:
            cr.execute(
                "UPDATE jewellery_stock_take SET sync_seq = COALESCE(sync_seq, 0) + 1 "
                "WHERE id = %s RETURNING sync_seq",
                (self.id,),
            )
            new_seq = cr.fetchone()[0]
            self.invalidate_recordset(["sync_seq"])
            self.env["jewellery.stock.count.tombstone"].sudo().create(
                {
                    "take_id": self.id,
                    "count_id": False,
                    "line_id": 0,
                    "seq": new_seq,
                    "is_reload": True,
                }
            )
            bus = self.env["bus.bus"].sudo()
            bus._sendone(
                stock_count_channel("take", self.id),
                "jewellery_sc_event",
                {
                    "type": "reload",
                    "take_id": self.id,
                    "seq": new_seq,
                    "by": self.env.user.name or "",
                },
            )
            for c in self._open_minis():
                cr.execute(
                    "UPDATE jewellery_stock_count SET sync_seq = COALESCE(sync_seq, 0) + 1 "
                    "WHERE id = %s RETURNING sync_seq",
                    (c.id,),
                )
                c_seq = cr.fetchone()[0]
                bus._sendone(
                    stock_count_channel("count", c.id),
                    "jewellery_sc_event",
                    {
                        "type": "reload",
                        "count_id": c.id,
                        "seq": c_seq,
                        "by": self.env.user.name or "",
                    },
                )
        self._check_done()
        return {
            "added": added,
            "removed": removed,
            "promoted": promoted,
            "empty_deleted": empty_deleted,
        }

    def action_recalibrate(self):
        """Form button: fast recalibration without losing scans."""
        self.ensure_one()
        info = self._recalibrate_fast()
        msg = (
            f"+{info['added']} added, -{info['removed']} removed, "
            f"{info['promoted']} extra promoted"
            + (f", {info['empty_deleted']} empty mini deleted" if info["empty_deleted"] else "")
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": f"{self.name} recalibrated",
                "message": msg,
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def group_recalibrate(self, count_ids=None):
        """Scanner toolbar button: recalibrate and return fresh fast state."""
        self.ensure_one()
        info = self._recalibrate_fast()
        out = self._group_state(count_ids)
        out["recalibrated"] = info
        return out

    # --- scanning several mini counts at once ---------------------------------

    def action_open_group_scanner(self):
        self.ensure_one()
        if self.state != "in_progress":
            raise UserError("Start the full count first.")
        return {
            "type": "ir.actions.client",
            "tag": "jewellery_stock_take_scanner",
            "name": f"{self.name} · scan together",
            "params": {"take_id": self.id},
            "context": {
                "take_id": self.id,
                "active_id": self.id,
                "active_model": "jewellery.stock.take",
            },
        }

    def _open_minis(self):
        return self.count_ids.filtered(lambda c: c.state == "in_progress")

    def _selected(self, count_ids):
        """The open minis being scanned together: the chosen ones, or all."""
        self.ensure_one()
        minis = self._open_minis()
        if count_ids:
            minis = minis.filtered(lambda c: c.id in set(count_ids))
        return minis

    def _mini_for(self, product):
        """The mini count of this full count that owns the piece's prefix."""
        prefix = self.env["jewellery.stock.count"]._code_prefix(product.default_code)
        return self.count_ids.filtered(lambda c: c._prefix() == prefix)[:1]

    def _meta_html(self):
        """One line under the title: where, by whom, when, mini counts approved."""
        self.ensure_one()
        parts = [escape(self.location_id.complete_name or self.warehouse_id.name or "")]
        if self.user_id:
            parts.append(f"by {escape(self.user_id.name)}")
        if self.start_date:
            parts.append(
                f"started {fields.Datetime.context_timestamp(self, self.start_date):%d %b, %H:%M}"
            )
        if self.count_ids:
            done = len(self.count_ids.filtered(lambda c: c.state == "done"))
            parts.append(f"<b>{done} of {len(self.count_ids)}</b> mini counts approved")
        return " · ".join(p for p in parts if p)

    @staticmethod
    def _sum_stats(counts):
        """The mini counts' _stats_dict added up."""
        keys = ("total", "expected", "found", "missing", "extra", "unexpected", "unresolved")
        stats = dict.fromkeys(keys, 0)
        weights = {
            side: {"net_gold": 0.0, "stones": 0.0, "jewellery": 0.0, "readings": 0.0}
            for side in ("found", "missing", "total")
        }
        for mini in counts:
            st = mini._stats_dict()
            for key in keys:
                stats[key] += st[key]
            for side, ws in weights.items():
                for w in ws:
                    ws[w] = round(ws[w] + st["weights"][side][w], 3)
        stats["progress"] = (
            round(100.0 * stats["found"] / stats["total"], 1) if stats["total"] else 0.0
        )
        stats["weights"] = weights
        return stats

    def _minis_summary_sql(self, selected_ids):
        """Per-mini chip summary in ONE SQL query (no ORM loops)."""
        self.ensure_one()
        self.env.cr.execute(
            """
            SELECT c.id, c.name, COALESCE(c.sku_prefix, ''), c.state,
                   COUNT(l.id) FILTER (WHERE l.status IN ('found', 'unexpected')) AS found_cnt,
                   COUNT(l.id) AS total_cnt
              FROM jewellery_stock_count c
         LEFT JOIN jewellery_stock_count_line l ON l.count_id = c.id
             WHERE c.take_id = %s AND c.active = true
             GROUP BY c.id, c.name, c.sku_prefix, c.state
             ORDER BY COALESCE(c.sku_prefix, ''), c.id
        """,
            (self.id,),
        )
        sel = set(selected_ids)
        return [
            {
                "id": cid,
                "name": cname,
                "prefix": pref,
                "state": st,
                "found": int(found_cnt or 0),
                "expected": int(total_cnt or 0),
                "selected": cid in sel,
            }
            for cid, cname, pref, st, found_cnt, total_cnt in self.env.cr.fetchall()
        ]

    def _group_state(self, count_ids):
        """Full take state in 2 SQL queries (~10 ms for 1,200+ pieces)."""
        self.ensure_one()
        selected = self._selected(count_ids)
        Count = self.env["jewellery.stock.count"]
        lines = Count._fast_lines_sql(selected.ids)
        stats = Count._stats_from_lines(lines)
        scope = self.location_id.display_name or self.warehouse_id.display_name or ""
        return {
            "id": self.id,
            "name": self.name,
            "scope": scope,
            "state": "in_progress" if selected else "done",
            "sync_seq": self.sync_seq,
            "channel": stock_count_channel("take", self.id),
            "stats": stats,
            "lines": lines,
            "minis": self._minis_summary_sql(selected.ids),
            "selected_ids": selected.ids,
        }

    def get_group_scan_state(self, count_ids=None):
        return self._group_state(count_ids)

    def group_sync_since(self, count_ids=None, last_seq=0):
        """Lightweight catch-up for stale/reconnected "scan together" tabs."""
        self.ensure_one()
        last_seq = int(last_seq or 0)
        cur = self.sync_seq
        if cur <= last_seq:
            return {"mode": "ok", "seq": cur}
        if cur - last_seq > 100:
            return {"mode": "full", "state": self._group_state(count_ids)}
        Tombstone = self.env["jewellery.stock.count.tombstone"].sudo()
        tombs = Tombstone.search([("take_id", "=", self.id), ("seq", ">", last_seq)])
        if any(t.is_reload for t in tombs):
            return {"mode": "full", "state": self._group_state(count_ids)}
        selected = self._selected(count_ids)
        upsert = self.env["jewellery.stock.count"]._fast_lines_sql(selected.ids, since_seq=last_seq)
        remove = [t.line_id for t in tombs if t.line_id]
        return {
            "mode": "delta",
            "seq": cur,
            "upsert": upsert,
            "remove": remove,
            "minis": self._minis_summary_sql(selected.ids),
            "state": "in_progress" if selected else "done",
        }

    def group_process_scan(self, count_ids, barcode):
        """One scan on the together screen in O(1) — returns delta only."""
        self.ensure_one()
        code = (barcode or "").strip()
        if not code:
            return {
                "result": "empty",
                "sku": "",
                "piece": False,
                "message": "Empty scan",
                "seq": self.sync_seq,
                "delta": {"upsert": [], "remove": []},
            }
        product = self.env["product.product"].search(
            ["|", ("barcode", "=", code), ("default_code", "=", code)], limit=1
        )
        if not product:
            return {
                "result": "unknown",
                "sku": code,
                "piece": False,
                "message": "Unknown barcode",
                "seq": self.sync_seq,
                "delta": {"upsert": [], "remove": []},
            }
        sku = product.default_code or product.display_name
        mini = self._mini_for(product)
        if mini and mini.state == "in_progress":
            one = mini.process_scan(code)
            note = f" — {mini.sku_prefix} ({mini.name})"
            if mini not in self._selected(count_ids):
                note += ", which is not in this scan"
            return {
                "result": one["result"],
                "sku": one["sku"],
                "piece": one["piece"],
                "message": one["message"] + note,
                "seq": one.get("take_seq") or self.sync_seq,
                "delta": one.get("delta") or {"upsert": [], "remove": []},
            }
        any_mini = mini or self._selected(count_ids)[:1] or self.count_ids[:1]
        why = (
            f"{mini.name} ({mini.sku_prefix}) is already approved"
            if mini
            else "no mini count for this prefix in this full count"
        )
        return {
            "result": "unexpected",
            "sku": sku,
            "piece": any_mini.get_piece(product.id) if any_mini else False,
            "message": f"Not recorded: {why}",
            "seq": self.sync_seq,
            "delta": {"upsert": [], "remove": []},
        }

    def group_get_piece(self, count_ids, product_id):
        self.ensure_one()
        product = self.env["product.product"].browse(int(product_id)).exists()
        mini = (
            (self._mini_for(product) if product else False)
            or self._selected(count_ids)[:1]
            or self.count_ids[:1]
        )
        return mini.get_piece(product_id)

    def _line_mini(self, line_id):
        line = self.env["jewellery.stock.count.line"].browse(int(line_id)).exists()
        if not line or line.count_id.take_id != self:
            raise UserError("Line not found in this full count.")
        return line.count_id

    def group_set_resolution(self, count_ids, line_id, resolution, location_id=False):
        self.ensure_one()
        res = self._line_mini(line_id).set_resolution(line_id, resolution, location_id)
        return {
            "seq": res.get("take_seq") or self.sync_seq,
            "delta": res.get("delta") or {"upsert": [], "remove": []},
        }

    def group_other_locations(self, count_ids=None):
        self.ensure_one()
        mini = self._selected(count_ids)[:1] or self.count_ids[:1]
        return mini.other_locations() if mini else []

    def group_approve(self, count_ids, badge):
        """Approve every selected open mini with one admin badge. All or
        nothing: if any mini still has undecided missing pieces, none closes."""
        self.ensure_one()
        selected = self._selected(count_ids)
        if not selected:
            raise UserError("No open mini count selected.")
        Count = self.env["jewellery.stock.count"]
        employee = Count._badge_admin(badge)
        if not employee:
            raise UserError("That badge does not belong to an admin.")
        undecided = selected.line_ids.filtered(
            lambda line: line.status == "to_find" and not line.resolution
        )
        if undecided:
            raise UserError(
                f"{len(undecided)} missing piece(s) still need a decision: "
                + ", ".join(undecided[:10].mapped("default_code"))
            )
        for mini in selected:
            mini.action_approve(badge)
        out = self._group_state(count_ids)
        out["approved_by"] = employee.name
        out["approved"] = selected.mapped("name")
        return out
