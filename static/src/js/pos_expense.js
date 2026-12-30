/** @odoo-module **/
/**
 * Copyright 2026 Revenax Digital Services
 * Author: Mohamed A. Abdallah
 * Website: https://www.revenax.com
 *
 * "Expense" helper (Cash section): record a shop expense and which account paid it.
 * Backend: models/pos_expense.py, one entry Dr expense / Cr paid-from. The key is
 * made once per expense and reused on a retry, so a lost response never posts twice.
 */
import { Component, onWillStart, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import {
    HelperDialog,
    errMessage,
    fmtNumber,
    newIdempotencyKey,
    posHelpers,
} from "./pos_helpers";

export class ExpensePopup extends Component {
    static template = "jewellery_evaluator.ExpensePopup";
    static components = { HelperDialog };
    static props = ["pos", "close"];

    setup() {
        this.fmtNumber = fmtNumber;
        this.key = newIdempotencyKey();
        this.state = useState({
            status: "loading",
            statusText: "",
            categories: [],
            journals: [],
            recent: [],
            accountId: "",
            journalId: "",
            amount: "",
            what: "",
            paidTo: "",
            busy: false,
            error: "",
        });
        onWillStart(() => {
            this.load();
        });
    }
    async load() {
        try {
            const data = await this.props.pos.data.call("pos.session", "jewellery_expense_setup", [
                this.props.pos.session.id,
            ]);
            Object.assign(this.state, {
                categories: data.categories,
                journals: data.journals,
                recent: data.recent,
                journalId: String(data.journals[0]?.id || ""),
                status: "ready",
            });
        } catch (error) {
            this.state.statusText = errMessage(error, "");
            this.state.status = "error";
        }
    }
    get employeeId() {
        const pos = this.props.pos;
        return pos.config.module_pos_hr ? pos.cashier?.id || false : false;
    }
    get amount() {
        return parseFloat(this.state.amount);
    }
    get category() {
        return this.state.categories.find((c) => String(c.id) === String(this.state.accountId));
    }
    get journal() {
        return this.state.journals.find((j) => String(j.id) === String(this.state.journalId));
    }
    get summary() {
        if (!(this.amount > 0) || !this.journal) {
            return "";
        }
        const args = { money: fmtNumber(this.amount), source: this.journal.name };
        return this.journal.vault
            ? _t("%(money)s EGP comes out of %(source)s. The drawer count goes down by the same amount.", args)
            : _t("%(money)s EGP comes out of %(source)s. The drawer does not change.", args);
    }
    async confirm() {
        if (this.state.busy) {
            return;
        }
        if (!this.category || !this.journal || !(this.amount > 0) || !this.state.what.trim()) {
            this.state.error = _t("Pick a category, enter the amount and write what it was for.");
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            const res = await this.props.pos.data.call("pos.session", "jewellery_expense_create", [
                this.props.pos.session.id,
                this.category.id,
                this.journal.id,
                this.amount,
                this.state.what,
                this.key,
                this.state.paidTo,
                this.employeeId,
            ]);
            this.props.pos.notification.add(
                res.duplicate
                    ? _t("Already recorded, not posted twice.")
                    : _t("Expense recorded: %(money)s EGP from %(source)s.", {
                          money: fmtNumber(res.amount),
                          source: res.paid_from,
                      }),
                { type: "success" }
            );
            this.props.close();
        } catch (error) {
            this.state.busy = false;
            this.state.error = errMessage(error, _t("The expense was not saved. Try again."));
        }
    }
}

posHelpers.add("expense", {
    section: "cash",
    sequence: 12,
    icon: "fa-file-text-o",
    label: _t("Expense"),
    isVisible: (nav) => nav.jewelleryCanMoveCash,
    run(nav) {
        nav.pos.dialog.add(ExpensePopup, { pos: nav.pos });
    },
});
