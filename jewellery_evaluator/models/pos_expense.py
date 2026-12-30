# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Register "Expense" helper: record a shop expense and the account that paid it.

One expense = one journal entry, Dr expense account / Cr "Paid from". Paid from is
the register's Vault or an EGP bank journal (same whitelist as the Purchase
helper). A Vault expense lowers the shift's expected cash through the Vault sync
(pos_session.py) and shows in the Daily Ledger; never also enter it in Cash In/Out.
Idempotent per the window's key.
"""

from odoo import _, api, models
from odoo.exceptions import UserError

from .. import pulse
from ..utils import expense_amount, is_shop_expense_account

MAX_TEXT = 200


class PosSessionExpense(models.Model):
    _inherit = "pos.session"

    def _expense_accounts(self):
        self.ensure_one()
        accounts = (
            self.env["account.account"]
            .sudo()
            .with_company(self.company_id)
            .search([("company_ids", "in", self.company_id.ids), ("account_type", "=", "expense")])
        )
        return accounts.filtered(lambda a: is_shop_expense_account(a.code, a.account_type))

    def _expense_moves(self):
        """This session's expenses, newest first (a reversed one is left out)."""
        self.ensure_one()
        return (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("jewellery_expense_session_id", "=", self.id),
                    ("state", "=", "posted"),
                    ("reversal_move_ids", "=", False),
                ],
                order="id desc",
            )
        )

    @staticmethod
    def _expense_row(move):
        line = move.line_ids.filtered("debit")[:1]
        return {
            "id": move.id,
            "move": move.name,
            "category": line.account_id.name,
            "what": line.name or "",
            "amount": line.debit,
            "paid_from": move.jewellery_paid_from_journal_id.name or "",
        }

    @api.model
    def jewellery_expense_setup(self, session_id):
        """Categories, the accounts this register may pay from (its Vault first)
        and what was already recorded this session."""
        session = self.browse(int(session_id))
        session._cash_ops_check_session()
        return {
            "categories": sorted(
                ({"id": a.id, "name": a.name} for a in session._expense_accounts()),
                key=lambda c: c["name"].lower(),
            ),
            "journals": [
                {"id": j.id, "name": j.name, "vault": j == session.cash_journal_id}
                for j in session._ao_paid_from_journals()
                if j.default_account_id
            ],
            "recent": [self._expense_row(m) for m in session._expense_moves()],
        }

    @api.model
    def jewellery_expense_create(
        self,
        session_id,
        account_id,
        journal_id,
        amount,
        what,
        key,
        paid_to="",
        employee_id=None,
    ):
        """Post one expense. Everything from the window is checked again here."""
        session = self.browse(int(session_id))
        session._cash_ops_check_session()
        if not key:
            raise UserError(_("Missing request key. Close the window and try again."))
        existing = session._cash_ops_existing_move(key)
        if existing:
            return {**self._expense_row(existing), "duplicate": True}
        try:
            amount = expense_amount(amount)
        except ValueError:
            raise UserError(_("Enter an amount above zero.")) from None
        what = (what or "").strip()[:MAX_TEXT]
        paid_to = (paid_to or "").strip()[:MAX_TEXT]
        if not what:
            raise UserError(_("Write what the money was for."))
        account = session._expense_accounts().filtered(lambda a: a.id == int(account_id or 0))
        if not account:
            raise UserError(_("Pick an expense category."))
        if not journal_id:
            raise UserError(_("Pick the account the money came from."))
        journal = session._ao_journal(journal_id)
        paid_account = journal.default_account_id
        if not paid_account:
            raise UserError(_("Journal %s has no account.", journal.display_name))

        ref = _(
            "Expense: %(category)s, from %(source)s", category=account.name, source=journal.name
        )
        leg = session._cash_ops_leg
        result = session._cash_ops_post(
            key,
            f"{ref} | {what}",
            [
                leg(account, amount, True, what),
                leg(paid_account, amount, False, f"{ref} | {what}"),
            ],
        )
        move = session._cash_ops_existing_move(key)
        move.write(
            {
                "jewellery_expense_session_id": session.id,
                "jewellery_paid_from_journal_id": journal.id,
            }
        )
        cashier = session._ao_employee(employee_id).name or self.env.user.name
        note = _(
            "Expense recorded at %(register)s by %(cashier)s. Paid from: %(source)s.",
            register=session.config_id.name,
            cashier=cashier,
            source=journal.name,
        )
        if paid_to:
            note += " " + _("Paid to: %s", paid_to)
        move.message_post(body=note)

        pulse.notify_in_background(
            "payout-sent",
            "Expense paid",
            f"{amount:,.0f} EGP for {account.name} from {journal.name} "
            f"at {session.config_id.name} by {cashier}: {what}",
            {
                "category": account.name,
                "paidFrom": journal.name,
                "amount": amount,
                "register": session.config_id.name,
                "cashier": cashier,
                "paidTo": paid_to,
                "move": result["move"],
            },
            pulse.make_idempotency_key("expense", result["move"]),
            env=self.env,
        )
        return self._expense_row(move)
