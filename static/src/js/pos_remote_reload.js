/** @odoo-module **/
/**
 * Copyright 2026 Revenax Digital Services
 * Author: Mohamed A. Abdallah
 * Website: https://www.revenax.com
 *
 * Remote POS reload & automatic gold-price drift reload:
 *  1. Listens on Odoo's POS WebSocket for FORCE_RELOAD_DATA ({ full: bool })
 *     pushed from pos.config.action_force_reload_pos / action_force_reload_all_open_pos
 *     to trigger either Limited Reload (reloadData(false)) or Full Reload (reloadData(true)).
 *  2. Polls pos.session.get_jewellery_gold_price every 10 seconds; if the 21K
 *     gold price differs from the last known price by more than 20 EGP, triggers
 *     a Limited Reload, but only while no open order has lines (an unpaid cart
 *     is never lost); otherwise it retries on the next tick.
 */
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";

const GOLD_POLL_MS = 10 * 1000;
const GOLD_DRIFT_THRESHOLD = 20;

patch(PosStore.prototype, {
    async setup() {
        await super.setup(...arguments);
        this._jewelleryReloading = false;
        this._jewelleryLastGoldPrice = null;

        // 1. Remote Limited / Full Reload via bus.bus WebSocket
        this.data.connectWebSocket("FORCE_RELOAD_DATA", (payload) => {
            const full = Boolean(payload?.full);
            const msg = full
                ? _t("Full reload triggered remotely.")
                : _t("Limited reload triggered remotely.");
            this._jewelleryTriggerReload(full, msg);
        });

        // 2. 10-second gold-price drift poller (> 20 EGP, empty cart -> Limited Reload)
        this._jewelleryPollGoldPrice();
        this._jewelleryGoldPollTimer = setInterval(
            () => this._jewelleryPollGoldPrice(),
            GOLD_POLL_MS
        );
    },

    async _jewelleryPollGoldPrice() {
        if (this._jewelleryReloading || this.data?.network?.offline) {
            return;
        }
        try {
            const price = await this.data.call("pos.session", "get_jewellery_gold_price", []);
            if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) {
                return;
            }
            if (this._jewelleryLastGoldPrice === null) {
                this._jewelleryLastGoldPrice = price;
                return;
            }
            if (Math.abs(price - this._jewelleryLastGoldPrice) > GOLD_DRIFT_THRESHOLD) {
                if (this._jewelleryCartBusy()) {
                    return; // keep the old price: retry once every cart is empty
                }
                const prev = this._jewelleryLastGoldPrice;
                this._jewelleryLastGoldPrice = price;
                await this._jewelleryTriggerReload(
                    false,
                    _t("Gold price changed (%(prev)s → %(curr)s EGP). Reloading POS…", {
                        prev: Math.round(prev).toLocaleString("en-US"),
                        curr: Math.round(price).toLocaleString("en-US"),
                    })
                );
            }
        } catch {
            // Network hiccup — ignore and retry on the next 10s tick.
        }
    },

    /** True while any open (unpaid) order has lines. */
    _jewelleryCartBusy() {
        const orders = this.models?.["pos.order"]?.getAll?.() || [];
        return orders.some((o) => !o.finalized && o.lines?.length > 0);
    },

    async _jewelleryTriggerReload(full, message) {
        if (this._jewelleryReloading) {
            return;
        }
        this._jewelleryReloading = true;
        try {
            if (this.notification && message) {
                this.notification.add(message, { type: "info" });
            }
            await this.reloadData(Boolean(full));
        } catch (err) {
            console.error("[jewellery] POS reload failed:", err);
        } finally {
            this._jewelleryReloading = false;
        }
    },
});
