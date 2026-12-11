/** @odoo-module **/
/**
 * Copyright 2026 Revenax Digital Services
 * Author: Mohamed A. Abdallah
 * Website: https://www.revenax.com
 */

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, useState, useRef, onMounted, onWillUnmount } from "@odoo/owl";
import { scanBarcode } from "@web/core/barcode/barcode_dialog";
import { isBarcodeScannerSupported } from "@web/core/barcode/barcode_video_scanner";

const MODEL = "jewellery.stock.count";
const TAKE = "jewellery.stock.take";
const FOUND_PAGE_SIZE = 50;
const STALE_BG_MS = 30 * 1000;

/** Mini-count method -> its "scan together" twin on the full count. */
const GROUP_METHOD = {
    get_scan_state: "get_group_scan_state",
    sync_since: "group_sync_since",
    process_scan: "group_process_scan",
    get_piece: "group_get_piece",
    set_resolution: "group_set_resolution",
    other_locations: "group_other_locations",
    action_approve: "group_approve",
    action_recalibrate: "group_recalibrate",
};

const BANNER = {
    found: { cls: "o_jsc_ok", icon: "fa-check-circle" },
    moved: { cls: "o_jsc_ok", icon: "fa-exchange" },
    routed: { cls: "o_jsc_note", icon: "fa-share" },
    already: { cls: "o_jsc_note", icon: "fa-refresh" },
    unexpected: { cls: "o_jsc_warn", icon: "fa-exclamation-triangle" },
    unknown: { cls: "o_jsc_err", icon: "fa-times-circle" },
    empty: { cls: "o_jsc_note", icon: "fa-info-circle" },
};

export const RESOLUTIONS = {
    lost: { label: "Lost", cls: "text-bg-danger", icon: "fa-ban" },
    sold_no_invoice: { label: "Sold without invoice", cls: "text-bg-secondary", icon: "fa-shopping-bag" },
    other_location: { label: "In another location", cls: "text-bg-info", icon: "fa-map-marker" },
    keep: { label: "Leave in stock", cls: "text-bg-light", icon: "fa-archive" },
    transfer_here: { label: "Transfer to this location", cls: "text-bg-primary", icon: "fa-exchange" },
};

let audio = null;
export function buzz() {
    try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        if (audio.state === "suspended") {
            audio.resume();
        }
        const now = audio.currentTime;
        const gain = audio.createGain();
        gain.gain.setValueAtTime(0.25, now);
        gain.gain.setValueAtTime(0.25, now + 0.42);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.5);
        gain.connect(audio.destination);
        for (const freq of [140, 147]) {
            const osc = audio.createOscillator();
            osc.type = "square";
            osc.frequency.setValueAtTime(freq, now);
            osc.connect(gain);
            osc.start(now);
            osc.stop(now + 0.5);
        }
    } catch {
        // No audio on this device; the coloured banner still shows.
    }
}

export const MISSING_DECISIONS = ["lost", "sold_no_invoice", "other_location", "keep"];

function isEditableTarget(el) {
    if (!el || el.nodeType !== 1) {
        return false;
    }
    const tag = el.tagName;
    return (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        Boolean(el.isContentEditable)
    );
}

/** Compute stats + weight sums from a Map<lineId, line> in one O(N) pass (< 1 ms). */
function computeStatsFromMap(lineMap) {
    let found = 0;
    let missing = 0;
    let extra = 0;
    let unresolved = 0;
    const fw = [0, 0, 0, 0];
    const mw = [0, 0, 0, 0];
    for (const l of lineMap.values()) {
        const w = l.w || [0, 0, 0, 0];
        if (l.status === "found" || l.status === "unexpected") {
            found++;
            if (l.status === "unexpected") {
                extra++;
            }
            fw[0] += w[0];
            fw[1] += w[1];
            fw[2] += w[2];
            fw[3] += w[3];
        } else {
            missing++;
            if (!l.resolution) {
                unresolved++;
            }
            mw[0] += w[0];
            mw[1] += w[1];
            mw[2] += w[2];
            mw[3] += w[3];
        }
    }
    const total = found + missing;
    const r3 = (x) => Math.round(x * 1000) / 1000;
    return {
        total,
        expected: total,
        found,
        missing,
        extra,
        unexpected: extra,
        progress: total ? Math.round((1000 * found) / total) / 10 : 0,
        unresolved,
        weights: {
            found: { net_gold: r3(fw[0]), stones: r3(fw[1]), jewellery: r3(fw[2]), readings: r3(fw[3]) },
            missing: { net_gold: r3(mw[0]), stones: r3(mw[1]), jewellery: r3(mw[2]), readings: r3(mw[3]) },
            total: {
                net_gold: r3(fw[0] + mw[0]),
                stones: r3(fw[1] + mw[1]),
                jewellery: r3(fw[2] + mw[2]),
                readings: r3(fw[3] + mw[3]),
            },
        },
    };
}

export class StockCountScanner extends Component {
    static template = "jewellery_inventory_management.StockCountScanner";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.busService = useService("bus_service");
        this.scanRef = useRef("scan");
        this.badgeRef = useRef("badge");

        // Reload-safe target resolution: dedicated tag for full takes, plus active_id/res_id fallback.
        const act = this.props.action || {};
        const params = act.params || {};
        const ctx = act.context || {};
        const isTake =
            act.tag === "jewellery_stock_take_scanner" ||
            ctx.active_model === TAKE ||
            Boolean(params.take_id || ctx.take_id);
        this.takeId = isTake
            ? params.take_id || ctx.take_id || params.active_id || ctx.active_id || act.res_id || false
            : false;
        this.countId = this.takeId
            ? false
            : params.count_id || ctx.count_id || params.active_id || ctx.active_id || act.res_id || false;

        this.resolutions = RESOLUTIONS;
        this.missingDecisions = MISSING_DECISIONS;
        this.cameraSupported = isBarcodeScannerSupported();

        // Non-reactive fast index of lines (rebuilt into reactive buckets on change)
        this.lineMap = new Map();
        this.lastSeq = 0;
        this.channel = null;
        this.hiddenAt = null;
        this._syncing = false;
        this._unmounted = false;

        this.state = useState({
            loaded: false,
            loadError: "",
            name: "",
            prefix: "",
            scope: "",
            countState: "in_progress",
            approvedBy: "",
            take: false,
            stats: { total: 0, expected: 0, found: 0, missing: 0, extra: 0, unexpected: 0, progress: 0, unresolved: 0 },
            toFind: [],
            found: [],
            foundLimit: FOUND_PAGE_SIZE,
            search: "",
            last: null,
            piece: null,
            pieceLoading: false,
            locations: null,
            pickLocation: false,
            locationId: "",
            approving: false,
            approveError: "",
            busy: false,
            recalibrating: false,
            syncStatus: "live", // live | syncing | offline
            minis: [],
            selectedIds: this._loadSavedSelection(),
        });

        this._onBusEvent = this._handleBusEvent.bind(this);
        this._onVisibility = this._handleVisibility.bind(this);
        this._onGlobalKeydown = this._handleGlobalKeydown.bind(this);
        this._onOnline = () => this._catchUp();
        this._onOffline = () => {
            this.state.syncStatus = "offline";
        };

        onMounted(() => {
            document.addEventListener("visibilitychange", this._onVisibility);
            window.addEventListener("keydown", this._onGlobalKeydown, true);
            window.addEventListener("online", this._onOnline);
            window.addEventListener("offline", this._onOffline);
            this.load();
        });

        onWillUnmount(() => {
            this._unmounted = true;
            document.removeEventListener("visibilitychange", this._onVisibility);
            window.removeEventListener("keydown", this._onGlobalKeydown, true);
            window.removeEventListener("online", this._onOnline);
            window.removeEventListener("offline", this._onOffline);
            if (this.channel) {
                try {
                    this.busService.unsubscribe("jewellery_sc_event", this._onBusEvent);
                    this.busService.deleteChannel(this.channel);
                } catch {
                    // ignore cleanup errors on teardown
                }
            }
        });
    }

    get together() {
        return Boolean(this.takeId);
    }

    _selStorageKey() {
        return this.takeId ? `jsc_selected_minis_${this.takeId}` : "";
    }

    _loadSavedSelection() {
        const key = this._selStorageKey();
        if (!key) {
            return [];
        }
        try {
            const raw = sessionStorage.getItem(key);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed.filter((x) => Number.isInteger(x)) : [];
        } catch {
            return [];
        }
    }

    _saveSelection(ids) {
        const key = this._selStorageKey();
        if (!key) {
            return;
        }
        try {
            sessionStorage.setItem(key, JSON.stringify(ids || []));
        } catch {
            // storage blocked
        }
    }

    /** Call a mini-count method, or its full-count twin on the together screen. */
    call(method, ...args) {
        if (this.together) {
            return this.orm.call(TAKE, GROUP_METHOD[method], [[this.takeId], this.state.selectedIds, ...args]);
        }
        return this.orm.call(MODEL, method, [[this.countId], ...args]);
    }

    get openMinis() {
        return this.state.minis.filter((m) => m.state === "in_progress");
    }
    get doneMinis() {
        return this.state.minis.filter((m) => m.state !== "in_progress");
    }

    async toggleMini(mini) {
        const ids = this.state.selectedIds.includes(mini.id)
            ? this.state.selectedIds.filter((id) => id !== mini.id)
            : [...this.state.selectedIds, mini.id];
        if (!ids.length) {
            this.notification.add("Keep at least one mini count in the scan.", { type: "warning" });
            return;
        }
        this.state.selectedIds = ids;
        this._saveSelection(ids);
        this.state.foundLimit = FOUND_PAGE_SIZE;
        this._applyFull(await this.call("get_scan_state"));
        this.focus();
    }

    async selectAllMinis() {
        const ids = this.openMinis.map((m) => m.id);
        this.state.selectedIds = ids;
        this._saveSelection(ids);
        this.state.foundLimit = FOUND_PAGE_SIZE;
        this._applyFull(await this.call("get_scan_state"));
        this.focus();
    }

    get open() {
        return this.state.countState === "in_progress";
    }

    async load() {
        if (!this.takeId && !this.countId) {
            this.state.loadError = "Stock count ID missing. Open it from Full Stock Counts or Mini Counts.";
            this.state.loaded = true;
            return;
        }
        try {
            const data = await this.call("get_scan_state");
            this._applyFull(data);
            this.state.name = data.name;
            this.state.prefix = data.sku_prefix || "";
            this.state.scope = data.scope;
            this.state.loadError = "";
            this.state.loaded = true;
            if (data.channel && data.channel !== this.channel) {
                this.channel = data.channel;
                this.busService.addChannel(this.channel);
                this.busService.subscribe("jewellery_sc_event", this._onBusEvent);
            }
            this.focus();
        } catch (err) {
            this.state.loadError =
                (err && err.data && err.data.message) || "Could not load this stock count.";
            this.state.loaded = true;
        }
    }

    /** Rebuild lineMap + reactive buckets from a full fast-SQL snapshot. */
    _applyFull(data) {
        this.lineMap.clear();
        for (const line of data.lines || []) {
            this.lineMap.set(line.id, line);
        }
        if (typeof data.sync_seq === "number") {
            this.lastSeq = data.sync_seq;
        }
        if (data.minis) {
            this.state.minis = data.minis;
            this.state.selectedIds = data.selected_ids || [];
            this._saveSelection(this.state.selectedIds);
        }
        if (data.state) {
            this.state.countState = data.state;
            this.state.approvedBy = data.approved_by || "";
            this.state.take = data.take || false;
        }
        this._rebuildViewFromMap(data.stats);
        this.state.syncStatus = navigator.onLine ? "live" : "offline";
    }

    /** Apply an O(1) delta (from own scan RPC or peer WebSocket broadcast). */
    _applyDelta(delta, seq, minisSummary = null) {
        if (!delta) {
            return;
        }
        const selectedSet = this.together ? new Set(this.state.selectedIds) : null;
        let touched = false;

        // Track mini count counter adjustments when server didn't send full minis summary
        const miniAdjust = new Map();
        const adj = (cid, dFound, dTotal) => {
            if (!cid) return;
            const cur = miniAdjust.get(cid) || { f: 0, t: 0 };
            cur.f += dFound;
            cur.t += dTotal;
            miniAdjust.set(cid, cur);
        };

        for (const lid of delta.remove || []) {
            const old = this.lineMap.get(lid);
            if (old) {
                this.lineMap.delete(lid);
                const wasFound = old.status === "found" || old.status === "unexpected" ? 1 : 0;
                adj(old.count_id, -wasFound, -1);
                touched = true;
                if (this.state.piece && this.state.piece.line && this.state.piece.line.id === lid) {
                    this.state.piece = { ...this.state.piece, line: false };
                }
            }
        }

        for (const line of delta.upsert || []) {
            const old = this.lineMap.get(line.id);
            const wasFound = old ? (old.status === "found" || old.status === "unexpected" ? 1 : 0) : 0;
            const nowFound = line.status === "found" || line.status === "unexpected" ? 1 : 0;
            const inView = !selectedSet || selectedSet.has(line.count_id);
            if (inView) {
                this.lineMap.set(line.id, line);
                touched = true;
            }
            if (old) {
                adj(line.count_id, nowFound - wasFound, 0);
            } else {
                adj(line.count_id, nowFound, 1);
            }
            if (this.state.piece && this.state.piece.product_id === line.product_id) {
                this.state.piece = {
                    ...this.state.piece,
                    line: {
                        id: line.id,
                        status: line.status,
                        reason: line.reason || "",
                        resolution: line.resolution || "",
                        resolution_location: line.resolution_location || "",
                        scanned_at: line.scanned_at || "",
                    },
                };
            }
        }

        if (minisSummary) {
            this.state.minis = minisSummary;
        } else if (miniAdjust.size && this.state.minis.length) {
            this.state.minis = this.state.minis.map((m) => {
                const d = miniAdjust.get(m.id);
                if (!d) return m;
                return {
                    ...m,
                    found: Math.max(0, (m.found || 0) + d.f),
                    expected: Math.max(0, (m.expected || 0) + d.t),
                };
            });
        }

        if (typeof seq === "number" && seq > this.lastSeq) {
            this.lastSeq = seq;
        }
        if (touched) {
            this._rebuildViewFromMap();
        }
    }

    _rebuildViewFromMap(serverStats = null) {
        const toFind = [];
        const found = [];
        for (const l of this.lineMap.values()) {
            if (l.status === "to_find") {
                toFind.push(l);
            } else {
                found.push(l);
            }
        }
        toFind.sort((a, b) => (a.sku < b.sku ? -1 : a.sku > b.sku ? 1 : 0));
        found.sort((a, b) => {
            const ta = a.scanned_ts || a.scanned_at || "";
            const tb = b.scanned_ts || b.scanned_at || "";
            return ta < tb ? 1 : ta > tb ? -1 : b.id - a.id;
        });
        this.state.toFind = toFind;
        this.state.found = found;
        this.state.stats = serverStats || computeStatsFromMap(this.lineMap);
    }

    // --- WebSocket & stale-page recovery -------------------------------------

    _handleBusEvent(payload) {
        if (this._unmounted || !payload) {
            return;
        }
        if (this.together && payload.take_id !== this.takeId) {
            return;
        }
        if (!this.together && payload.count_id !== this.countId) {
            return;
        }
        const seq = payload.seq || 0;
        if (seq && seq <= this.lastSeq) {
            return; // own scan or already applied
        }
        if (payload.type === "reload" || (seq && this.lastSeq && seq > this.lastSeq + 1)) {
            this._catchUp();
            return;
        }
        this._applyDelta({ upsert: payload.upsert || [], remove: payload.remove || [] }, seq);
    }

    _handleVisibility() {
        if (document.visibilityState === "hidden") {
            this.hiddenAt = Date.now();
        } else if (document.visibilityState === "visible") {
            const awayMs = this.hiddenAt ? Date.now() - this.hiddenAt : 0;
            this.hiddenAt = null;
            if (awayMs >= STALE_BG_MS || this.state.syncStatus !== "live") {
                this._catchUp();
            }
        }
    }

    async _catchUp() {
        if (this._syncing || this._unmounted || !this.state.loaded) {
            return;
        }
        this._syncing = true;
        this.state.syncStatus = "syncing";
        try {
            const res = await this.call("sync_since", this.lastSeq);
            if (this._unmounted) return;
            if (res.mode === "full" && res.state) {
                this._applyFull(res.state);
            } else if (res.mode === "delta") {
                if (res.state) {
                    this.state.countState = res.state;
                }
                this._applyDelta({ upsert: res.upsert || [], remove: res.remove || [] }, res.seq, res.minis || null);
                this.state.syncStatus = "live";
            } else {
                if (typeof res.seq === "number" && res.seq > this.lastSeq) {
                    this.lastSeq = res.seq;
                }
                this.state.syncStatus = "live";
            }
        } catch {
            this.state.syncStatus = navigator.onLine ? "live" : "offline";
        } finally {
            this._syncing = false;
        }
    }

    async recalibrate() {
        if (this.state.recalibrating) {
            return;
        }
        this.state.recalibrating = true;
        this.state.syncStatus = "syncing";
        try {
            const data = await this.call("action_recalibrate");
            this._applyFull(data);
            const info = data.recalibrated;
            const msg = info
                ? `Recalibrated: +${info.added} added, -${info.removed} removed, ${info.promoted} extra promoted.`
                : "Count recalibrated with live stock.";
            this.notification.add(msg, { type: "success" });
        } catch (err) {
            this.notification.add(
                (err && err.data && err.data.message) || "Recalibration failed.",
                { type: "danger" }
            );
        } finally {
            this.state.recalibrating = false;
            this.focus();
        }
    }

    focus() {
        Promise.resolve().then(() => this.scanRef.el && this.scanRef.el.focus({ preventScroll: true }));
    }

    /**
     * Capture barcode scanner bursts and manual typing anywhere on the screen
     * even when the scan input (or admin badge input) does not have focus.
     */
    _handleGlobalKeydown(ev) {
        if (this._unmounted || !this.state.loaded || !this.open) {
            return;
        }
        if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.isComposing) {
            return;
        }
        if (isEditableTarget(ev.target) || isEditableTarget(document.activeElement)) {
            return;
        }
        if (document.querySelector(".modal.show, .o_dialog")) {
            return;
        }
        const target = this.state.approving ? this.badgeRef.el : this.scanRef.el;
        if (!target) {
            return;
        }
        if (ev.key.length === 1) {
            ev.preventDefault();
            ev.stopPropagation();
            target.focus({ preventScroll: true });
            target.value += ev.key;
        } else if (ev.key === "Backspace" && target.value.length > 0) {
            ev.preventDefault();
            ev.stopPropagation();
            target.focus({ preventScroll: true });
            target.value = target.value.slice(0, -1);
        } else if (ev.key === "Enter" && target.value.trim().length > 0) {
            ev.preventDefault();
            ev.stopPropagation();
            target.focus({ preventScroll: true });
            if (this.state.approving) {
                this.approve();
            } else {
                const code = target.value.trim();
                target.value = "";
                this.submitScan(code);
            }
        }
    }

    get _query() {
        return (this.state.search || "").trim().toUpperCase();
    }

    get toFind() {
        const q = this._query;
        return q ? this.state.toFind.filter((l) => l.sku.toUpperCase().includes(q)) : this.state.toFind;
    }

    get foundFiltered() {
        const q = this._query;
        return q ? this.state.found.filter((l) => l.sku.toUpperCase().includes(q)) : this.state.found;
    }

    /** Windowed Found list so OWL patches <= 50 rows instead of 1,200 on every scan. */
    get foundVisible() {
        return this.foundFiltered.slice(0, this.state.foundLimit);
    }

    get foundMoreCount() {
        return Math.max(0, this.foundFiltered.length - this.state.foundLimit);
    }

    showMoreFound() {
        this.state.foundLimit += FOUND_PAGE_SIZE;
    }

    get weightRows() {
        const st = this.state.stats;
        const w = st.weights || {};
        const zero = { net_gold: 0, stones: 0, jewellery: 0, readings: 0 };
        return [
            { key: "found", label: "Found", pieces: st.found, w: w.found || zero, cls: "text-success" },
            { key: "missing", label: "Missing", pieces: st.missing, w: w.missing || zero, cls: "text-warning-emphasis" },
            { key: "total", label: "Total", pieces: st.total, w: w.total || zero, cls: "fw-bold o_jsc_wtotal" },
        ];
    }

    get banner() {
        return (this.state.last && BANNER[this.state.last.result]) || BANNER.empty;
    }

    async onKeydown(ev) {
        if (ev.key !== "Enter") {
            return;
        }
        const code = (this.scanRef.el.value || "").trim();
        this.scanRef.el.value = "";
        await this.submitScan(code);
    }

    async _camera() {
        try {
            return ((await scanBarcode(this.env)) || "").trim();
        } catch (err) {
            if (err && err.message) {
                this.notification.add(err.message, { type: "danger" });
            }
            return "";
        }
    }

    async scanWithCamera() {
        const code = await this._camera();
        if (code) {
            await this.submitScan(code);
        }
    }

    async submitScan(code) {
        if (!code) {
            return;
        }
        const res = await this.call("process_scan", code);
        if (res.result !== "found") {
            buzz();
        }
        this.state.last = res;
        this._applyDelta(res.delta, res.seq);
        this.state.piece = res.piece || null;
        this.state.pickLocation = false;
        this.focus();
    }

    async showLine(line) {
        this.state.pieceLoading = true;
        this.state.pickLocation = false;
        try {
            this.state.piece = await this.call("get_piece", line.product_id);
        } finally {
            this.state.pieceLoading = false;
        }
    }

    async _refreshPiece() {
        if (this.state.piece) {
            this.state.piece = await this.call("get_piece", this.state.piece.product_id);
        }
    }

    async resolve(resolution) {
        const line = this.state.piece && this.state.piece.line;
        if (!line) {
            return;
        }
        if (resolution === "other_location") {
            if (!this.state.locations) {
                this.state.locations = await this.call("other_locations");
            }
            this.state.pickLocation = true;
            this.state.locationId = "";
            return;
        }
        await this._setResolution(line.id, resolution, false);
    }

    async confirmLocation() {
        const line = this.state.piece && this.state.piece.line;
        if (!line || !this.state.locationId) {
            return;
        }
        await this._setResolution(line.id, "other_location", parseInt(this.state.locationId, 10));
        this.state.pickLocation = false;
    }

    async _setResolution(lineId, resolution, locationId) {
        this.state.busy = true;
        try {
            const data = await this.call("set_resolution", lineId, resolution, locationId);
            if (data.delta) {
                this._applyDelta(data.delta, data.seq);
            } else if (data.lines) {
                this._applyFull(data);
            }
            await this._refreshPiece();
        } finally {
            this.state.busy = false;
            this.focus();
        }
    }

    // --- closing with an admin badge -----------------------------------------

    startApprove() {
        if (this.state.stats.unresolved) {
            this.notification.add(
                `${this.state.stats.unresolved} missing piece(s) still need a decision. Click each one under "Still to find".`,
                { type: "warning" }
            );
            return;
        }
        this.state.approving = true;
        this.state.approveError = "";
        Promise.resolve().then(() => this.badgeRef.el && this.badgeRef.el.focus());
    }

    get approvalSummary() {
        const toFind = this.state.toFind;
        const n = (key) => toFind.filter((l) => l.resolution === key).length;
        return [
            { key: "found", label: "Found", value: this.state.stats.found, icon: "fa-check", cls: "text-success" },
            { key: "extra", label: "of which extra (stock unchanged)", value: this.state.stats.extra, icon: "fa-exclamation-triangle", cls: "text-danger" },
            { key: "lost", label: "Lost (off stock, Inventory Loss)", value: n("lost"), icon: "fa-ban", cls: "text-danger" },
            { key: "sold", label: "Sold without invoice (off stock)", value: n("sold_no_invoice"), icon: "fa-shopping-bag", cls: "text-secondary" },
            { key: "other", label: "Moved to another location", value: n("other_location"), icon: "fa-map-marker", cls: "text-info" },
            { key: "keep", label: "Left in stock", value: n("keep"), icon: "fa-archive", cls: "text-muted" },
        ].filter((row) => row.value);
    }

    async badgeWithCamera() {
        const code = await this._camera();
        if (code && this.badgeRef.el) {
            this.badgeRef.el.value = code;
            await this.approve();
        }
    }

    cancelApprove() {
        this.state.approving = false;
        this.focus();
    }

    async onBadgeKeydown(ev) {
        if (ev.key === "Enter") {
            await this.approve();
        }
    }

    async approve() {
        const badge = ((this.badgeRef.el && this.badgeRef.el.value) || "").trim();
        if (!badge) {
            return;
        }
        this.state.busy = true;
        try {
            const data = await this.call("action_approve", badge);
            this._applyFull(data);
            this.state.approving = false;
            const what = data.approved ? data.approved.join(", ") : "Count";
            this.notification.add(`${what} approved by ${data.approved_by}. Stock updated.`, { type: "success" });
        } catch (err) {
            buzz();
            this.state.approveError =
                (err && err.data && err.data.message) || "Could not approve the count.";
            if (this.badgeRef.el) {
                this.badgeRef.el.value = "";
                this.badgeRef.el.focus();
            }
        } finally {
            this.state.busy = false;
        }
    }

    openTake() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "jewellery.stock.take",
            res_id: this.state.take.id,
            views: [[false, "form"]],
            target: "main",
        });
    }

    openForm() {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: this.together ? TAKE : MODEL,
            res_id: this.together ? this.takeId : this.countId,
            views: [[false, "form"]],
            target: "main",
        });
    }

    fmt(value, digits = 2) {
        return (value || 0).toFixed(digits);
    }
}

registry.category("actions").add("jewellery_stock_count_scanner", StockCountScanner);
registry.category("actions").add("jewellery_stock_take_scanner", StockCountScanner);
