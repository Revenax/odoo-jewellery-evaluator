/** @odoo-module **/
/**
 * Copyright 2026 Revenax Digital Services
 * Author: Mohamed A. Abdallah
 * Website: https://www.revenax.com
 *
 * POS per-line serial numbers + no-Qty / one-item-per-line mode:
 *  1. Never merge identical products into one cart line (PosOrderline.canBeMergedWith
 *     always returns false), so even identical gold bars are separate qty=1 lines.
 *  2. Remove the Qty button from the POS numpad and replace it with a 1-tap Remove
 *     (trash) button; lock numpadMode away from "quantity". Hide "1" qty on normal
 *     cart lines (refunds with qty=-1 still display -1).
 *  3. Double-clicking any cart line (on an open order) opens SerialNumberPopup to
 *     type or barcode-scan a serial number (saved on pos.order.line.jewellery_serial_number,
 *     copied to account.move.line, and printed as "S/N: ..." under the item on invoices).
 */
import { Component, onMounted, useRef, useState } from "@odoo/owl";
import { Orderline } from "@point_of_sale/app/components/orderline/orderline";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { HelperDialog } from "./pos_helpers";

export class SerialNumberPopup extends Component {
    static template = "jewellery_evaluator.SerialNumberPopup";
    static components = { HelperDialog };
    static props = ["line", "close"];

    setup() {
        this.inputRef = useRef("serialInput");
        this.state = useState({
            value: this.props.line?.jewellery_serial_number || "",
        });
        onMounted(() => {
            const el = this.inputRef.el;
            if (el) {
                el.focus();
                el.select();
            }
        });
    }

    get itemTitle() {
        const line = this.props.line;
        return line?.full_product_name || line?.product_id?.display_name || _t("Item");
    }

    onKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.save();
        }
    }

    clear() {
        this.state.value = "";
        this.save();
    }

    save() {
        const clean = (this.state.value || "").trim().replace(/\s+/g, " ");
        this.props.line.jewellery_serial_number = clean || false;
        this.props.close();
    }
}

patch(PosOrderline.prototype, {
    setup(vals) {
        super.setup(vals);
        if (!this.jewellery_serial_number && this.refunded_orderline_id?.jewellery_serial_number) {
            this.jewellery_serial_number = this.refunded_orderline_id.jewellery_serial_number;
        }
    },
    /** Never merge identical items: every piece / bar is its own qty=1 line. */
    canBeMergedWith() {
        return false;
    },
});

patch(Orderline.prototype, {
    get canEditJewellerySerial() {
        const line = this.props.line;
        return this.props.mode === "display" && Boolean(line && line.order_id && !line.order_id.finalized);
    },
    openJewellerySerialPopup(ev) {
        if (ev) {
            ev.stopPropagation();
        }
        if (!this.canEditJewellerySerial) {
            return;
        }
        const dialog = this.env.services?.dialog;
        if (!dialog) {
            return;
        }
        dialog.add(SerialNumberPopup, { line: this.props.line });
    },
});

patch(ProductScreen.prototype, {
    getNumpadButtons() {
        const buttons = super.getNumpadButtons(...arguments);
        const hasLine = Boolean(this.pos.getOrder()?.getSelectedOrderline());
        return buttons.map((btn) => {
            if (btn.value === "quantity") {
                return {
                    value: "remove_line",
                    text: _t("Remove"),
                    disabled: !hasLine,
                    class: "o_mj_numpad_remove text-danger rounded-0",
                };
            }
            return btn;
        });
    },
    onNumpadClick(buttonValue) {
        if (buttonValue === "quantity") {
            return;
        }
        if (buttonValue === "remove_line") {
            const order = this.pos.getOrder();
            const line = order?.getSelectedOrderline();
            if (line) {
                order.removeOrderline(line);
                this.numberBuffer.reset();
            }
            return;
        }
        return super.onNumpadClick(buttonValue);
    },
});
