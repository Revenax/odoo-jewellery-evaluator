# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com

import hashlib
import json
import math
import re
from datetime import date as _date
from decimal import ROUND_HALF_UP, Decimal

# Bar markup tiers: (weight_g, config_param_suffix). Weight 1000 means 1000g+.
BAR_TIER_WEIGHTS = [1, 2.5, 5, 10, 20, 31, 50, 100, 250, 500, 1000]
BAR_TIER_PARAM_SUFFIXES = [
    "1g",
    "2_5g",
    "5g",
    "10g",
    "20g",
    "31g",
    "50g",
    "100g",
    "250g",
    "500g",
    "1000g",
]
# Fallback EGP/gram when config param is missing or zero (same order as tiers above).
BAR_TIER_DEFAULT_MARKUP = [200.0, 200.0, 125.0, 120.0, 120.0, 115.0, 100.0, 100.0, 80.0, 80.0, 80.0]

# 1 (metric) carat = 0.2 grams.
CARAT_TO_GRAM = Decimal("0.2")

# Top-level material names used to build a printed line description
# ("Gold / Coin" -> "Gold Coin"). Anything else is not ours to describe.
JEWELLERY_MATERIALS = ("Gold", "Diamond", "Silver")

# Carat precision: 6 decimals (0.000001 .. 9.999999 per stone). Melee carat is
# entered as a TOTAL and divided by the stone count upstream, so the per-stone
# value is usually a repeating decimal (0.5 / 85) — 3 decimals used to round it
# hard enough to distort line totals, and to reject a legitimate 0.00045 ct stone.
CARAT_DECIMALS = 6
CARAT_MIN = 0.000001
CARAT_MAX = 9.999999
_CARAT_QUANT = Decimal("0.000001")

# Gold purity factors, relative to 21K — which is what the price API quotes, so
# 21K is the identity. 24K = 24/21 = 8/7 of 21K; 18K = 18/21 = 6/7 of 21K
# (it was 7/8 until 2026-11-01, which is 21/24 and overpriced 18K by 2.1 %). Single source of
# truth: the gold, diamond and dashboard price paths all read this, so the
# factors cannot drift apart.
GOLD_PURITY_FACTORS = {
    "24K": Decimal("8") / Decimal("7"),
    "21K": Decimal("1"),
    "18K": Decimal("6") / Decimal("7"),
}

# A "unique jewellery piece" carries a serial SKU: PREFIX-NNNN with an optional
# twin-pair letter (A/B), e.g. GRL1-0001, DS-0001, DRL8-0030A. Fungible weight
# SKUs (GB-BTC-1G, GB-KANZI-10.35G) and scrap (SCRAP-GOLD-24K) never match — the
# twin suffix is deliberately restricted to A/B so a 4-digit gram weight
# (…-1000G) can't be mistaken for a serial. Used to scope the POS 0/1-inventory
# rules (hide-when-sold, block re-sale, on-hand invariant) to unique pieces only.
_SERIAL_SKU_RE = re.compile(r"-[0-9]{4}[AB]?$")

# The same pattern as a Postgres regex, for the partial UNIQUE index that stops
# two concurrent syncs from both creating the same unique piece (see
# ProductTemplate.init). Kept beside _SERIAL_SKU_RE so the two cannot drift.
SERIAL_SKU_SQL_REGEX = "-[0-9]{4}[AB]?$"


# Day names for NOTIFICATIONS. The POS day book renders Arabic (it mirrors the
# paper ledger), but anything Pulse sends stays ASCII: a lock screen, an inbox
# and a browser toast give no guarantee of correct RTL rendering or ordering.
_EN_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def english_day_name(value) -> str:
    """English weekday for a date or ISO string. '' for anything unusable.

    Returns empty rather than raising because this feeds a notification, and a
    notification must never be the reason something fails.
    """
    try:
        if isinstance(value, str):
            value = _date.fromisoformat(value.strip()[:10])
        return _EN_DAYS[value.weekday()]
    except (AttributeError, IndexError, TypeError, ValueError):
        return ""


def format_payment_summary(payments) -> str:
    """How a sale was paid, for a notification body.

    ``payments`` is an iterable of ``(method_name, amount)``. One method renders
    as just its name — the amount would only repeat the order total already in
    the message. A SPLIT renders each amount, because there the split is the
    information: which part actually hit the cash drawer.

    Amounts are absolute: a refund carries negative payments, and "-5,000"
    beside a refund total already stated positively reads as a mistake.
    """
    if not payments:
        return ""
    totals: dict[str, float] = {}
    for entry in payments:
        try:
            name, amount = entry
        except (TypeError, ValueError):
            continue
        name = (name or "").strip()
        if not name:
            continue
        try:
            totals[name] = totals.get(name, 0.0) + abs(float(amount or 0.0))
        except (TypeError, ValueError):
            totals.setdefault(name, 0.0)
    if not totals:
        return ""
    if len(totals) == 1:
        return next(iter(totals))
    # Largest first: the dominant tender is what a reader wants up front.
    ordered = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    return " + ".join(f"{name} {amount:,.0f}" for name, amount in ordered)


def invoice_print_units(display_type, quantity) -> int:
    """How many rows an invoice line prints as: one per physical piece.

    Marjaan never shows a quantity on an invoice. When the register rings up
    three identical 1 g bars as ONE line (qty 3), printing it once read as
    "1.00g ... 21,810 EGP" — one bar at three bars' price (MJ-1442). So a
    product line with a whole quantity above 1 prints that many identical rows,
    each with the unit value.

    Anything else prints once: a fractional quantity is a weight (sold by the
    gram), not a count of pieces, and section/note lines carry no product.
    """
    if display_type != "product":
        return 1
    try:
        q = float(quantity or 0)
    except (TypeError, ValueError):
        return 1
    if q > 1 and q == int(q):
        return int(q)
    return 1


def format_invoice_weight(jewellery_type, weight_g) -> str:
    """The Weight cell of an invoice line, as text so it can be genuinely empty.

    A **Center Stone** is a loose diamond with no gold at all, so it has no
    weight to quote and the cell must be BLANK — printing "0.00" there reads as
    a broken invoice. Everything else shows 2 decimals; a zero or unparseable
    weight is likewise blank rather than a bogus "0.00".

    Returns text (not a float) precisely because a Float field always renders
    0.00 and can never express "nothing to say here".
    """
    if jewellery_type == "center_stone":
        return ""
    try:
        weight = float(weight_g or 0.0)
    except (TypeError, ValueError):
        return ""
    if weight <= 0:
        return ""
    return f"{weight:.2f}"


def jewellery_line_description(category_complete_name) -> str | None:
    """Customer-facing line description from a product category: "Gold Coin".

    Returns None when the category is not a jewellery one, so the caller can
    fall back to the normal Odoo line name.

    Works off ``complete_name`` deliberately. Prod categories are FLAT — a
    single record literally named "Gold / Coin" with ``parent_id`` unset — while
    a conventional Odoo setup would nest "Coin" under "Gold". ``complete_name``
    is "Gold / Coin" in BOTH shapes, so splitting it handles either, whereas
    walking ``parent_id`` silently fails on the flat one and leaks the raw
    "[SKU] SKU" line name onto a printed invoice.
    """
    if not category_complete_name or not isinstance(category_complete_name, str):
        return None
    parts = [p.strip() for p in category_complete_name.split("/") if p.strip()]
    if len(parts) < 2:
        return None
    material, shape = parts[-2], parts[-1]
    if material not in JEWELLERY_MATERIALS:
        return None
    return f"{material} {shape}"


def total_carat_for(carat_per_stone, quantity) -> float:
    """Total carat for a stone line = per-stone carat x quantity, to 6 dp.

    Rounding matters here: the per-stone value is a division result (the
    operator enters a total and it is split by the stone count), so the naive
    product carries float noise — 0.5/85 x 85 = 0.49999999999999994, which must
    read back as the 0.5 that was typed. Returns 0.0 for unusable input rather
    than raising, since this only ever feeds a display/rollup field.
    """
    try:
        cps = Decimal(str(carat_per_stone))
        qty = int(quantity)
    except (TypeError, ValueError, ArithmeticError):
        return 0.0
    if cps <= 0 or qty <= 0:
        return 0.0
    total = (cps * Decimal(qty)).quantize(_CARAT_QUANT, rounding=ROUND_HALF_UP)
    return float(total)


def gold_price_for_purity(base_gold_price_21k: float, purity: str) -> float:
    """Price per gram (EGP) for a purity, from the 21K base the API quotes.

    Display helper for the dashboard KPIs — it converts a base price, it does
    NOT price a product (no weight, no making fee). Returns 0.0 rather than
    raising for an unusable base or an unknown purity, so a broken gold source
    surfaces as an obvious 0 on screen instead of an error page.
    """
    factor = GOLD_PURITY_FACTORS.get((purity or "").strip().upper(), Decimal("0"))
    if factor <= 0 or base_gold_price_21k <= 0:
        return 0.0
    price = Decimal(str(base_gold_price_21k)) * factor
    return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def is_serial_sku(code) -> bool:
    """True when ``code`` is a unique-piece SKU (PREFIX-NNNN, optional A/B twin
    suffix). Empty/None/non-str/weight/scrap SKUs return False."""
    if not isinstance(code, str) or not code:
        return False
    return bool(_SERIAL_SKU_RE.search(code))


def _get_markup_bars_by_weight(env, weight_g: float) -> float:
    """
    Resolve bars markup per gram from weight using tier table (closest neighbor).
    Weights >= 1000 use the 1000g tier. Tie-break: use lower weight tier.
    Uses BAR_TIER_DEFAULT_MARKUP when the config param is missing or zero.
    """
    if weight_g <= 0:
        return 0.0
    ICP = env["ir.config_parameter"].sudo()
    if weight_g >= 1000:
        raw = ICP.get_param("jewellery_evaluator.markup_bars_1000g", "0.0")
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = 0.0
        return val if val > 0 else BAR_TIER_DEFAULT_MARKUP[-1]
    # Closest tier by distance; tie -> lower weight
    best_weight = BAR_TIER_WEIGHTS[0]
    best_dist = abs(weight_g - best_weight)
    for w in BAR_TIER_WEIGHTS:
        if w >= 1000:
            continue
        d = abs(weight_g - w)
        if d < best_dist:
            best_dist = d
            best_weight = w
    idx = BAR_TIER_WEIGHTS.index(best_weight)
    param_key = f"jewellery_evaluator.markup_bars_{BAR_TIER_PARAM_SUFFIXES[idx]}"
    raw_value = ICP.get_param(param_key, "0.0")
    try:
        val = float(raw_value)
    except (TypeError, ValueError):
        val = 0.0
    return val if val > 0 else BAR_TIER_DEFAULT_MARKUP[idx]


def get_silver_markup_per_gram(env) -> float:
    """Read silver markup per gram from system parameters."""
    raw = (
        env["ir.config_parameter"]
        .sudo()
        .get_param("jewellery_evaluator.silver_markup_per_gram", "0.0")
    )
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def get_silver_min_markup_per_gram(env) -> float:
    """Read the silver *minimum* making fee per gram (the price-floor fee).

    0 (the default) means 'auto' — the floor falls back to 70% of the making fee.
    """
    raw = (
        env["ir.config_parameter"]
        .sudo()
        .get_param("jewellery_evaluator.silver_markup_per_gram_min", "0.0")
    )
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 0.0


def get_min_markup_per_gram(env, gold_type: str) -> float:
    """Read the *minimum* making fee per gram for a gold jewellery type — the
    fee used for the price floor (cost + min_fee × weight).

    Only local/foreign jewellery have their own minimum making fee; bars return
    0. 0 (the default) means 'auto' — the floor falls back to 70% of the making
    fee, so behaviour is unchanged until a minimum is configured.
    """
    if gold_type in ("jewellery_local", "jewellery_foreign"):
        raw = (
            env["ir.config_parameter"]
            .sudo()
            .get_param(f"jewellery_evaluator.markup_{gold_type}_min", "0.0")
        )
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def get_markup_per_gram(env, gold_type: str, weight_g=None) -> float:
    """
    Read markup per gram from system parameters.

    For jewellery_local / jewellery_foreign, weight_g is ignored.
    For bars, weight_g is required; markup is resolved by weight tier (closest neighbor).

    Args:
        env: Odoo environment
        gold_type: Gold type key (jewellery_local, jewellery_foreign, bars)
        weight_g: Required when gold_type is 'bars'; used for tier lookup

    Returns:
        float: Markup per gram, 0.0 if not configured or invalid
    """
    if not gold_type:
        return 0.0

    if gold_type == "bars":
        if weight_g is None or weight_g <= 0:
            return 0.0
        return _get_markup_bars_by_weight(env, weight_g)

    param_key = f"jewellery_evaluator.markup_{gold_type}"
    raw_value = env["ir.config_parameter"].sudo().get_param(param_key, "0.0")
    try:
        return float(raw_value)
    except (TypeError, ValueError):
        return 0.0


def parse_gold_price_with_regex(text: str, pattern: str) -> float:
    """
    Extract 21K gold price from text using a configurable regex pattern.

    The pattern is applied to the text. If it has a capturing group, the first
    group is used as the price string; otherwise the full match is used. The
    result is parsed as a float (supports integers and decimals).

    Args:
        text: HTML or plain text response (e.g. from Gold API endpoint).
        pattern: Regular expression that matches the price. Prefer one capturing
            group containing the number (e.g. r'(\\d+(?:\\.\\d+)?)').

    Returns:
        float: Extracted 21K gold price per gram.

    Raises:
        ValueError: If pattern is invalid, no match, or parsed value is not a
            valid positive number.
    """
    if not pattern or not pattern.strip():
        raise ValueError("Gold 21K regex formula is empty.")

    try:
        compiled = re.compile(pattern)
    except re.error as e:
        raise ValueError(f"Invalid Gold 21K regex formula: {e}") from e

    match = compiled.search(text)
    if not match:
        raise ValueError("Price not found in API response (regex did not match).")

    if match.groups():
        extracted = match.group(1).strip()
    else:
        extracted = match.group(0).strip()

    if not extracted:
        raise ValueError("Price not found in API response (empty match).")

    # Allow digits and one decimal point; strip other characters for localization
    normalized = re.sub(r"[^\d.]", "", extracted)
    if not normalized:
        raise ValueError(f"Extracted value is not a valid number: {extracted!r}")

    try:
        price = float(normalized)
    except ValueError as e:
        raise ValueError(f"Extracted value is not a valid number: {extracted!r}") from e

    if price <= 0:
        raise ValueError(f"Invalid price extracted: {price} (must be greater than 0).")

    return price


def parse_silver_price_text(text: str) -> float:
    """
    Extract the first numeric value from the rendered text of a silver-price cell.

    Used after a headless browser has resolved the configured XPath selector for
    the silver 999 page; the cell typically contains text like '53.20 EGP'.

    Returns:
        float: Parsed price per gram.

    Raises:
        ValueError: When the text is empty or no positive number can be parsed.
    """
    if not text or not text.strip():
        raise ValueError("Silver price cell is empty.")
    cleaned = text.strip().replace(",", "")
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not match:
        raise ValueError(f"No numeric value found in silver price cell: {text!r}")
    try:
        price = float(match.group(0))
    except ValueError as e:
        raise ValueError(f"Silver price cell did not parse as a number: {text!r}") from e
    if price <= 0:
        raise ValueError(f"Invalid silver price: {price} (must be greater than 0).")
    return price


def compute_gold_product_price(
    base_gold_price_21k: float,
    purity: str,
    weight_g: float,
    markup_per_gram: float,
    min_markup_per_gram: float = 0.0,
) -> tuple[float, float, float]:
    """
    Compute gold product prices from base price, purity, weight, and markup.

    Args:
        base_gold_price_21k: Base 21K gold price per gram (from API)
        purity: Gold purity ('24K', '21K', '18K')
        weight_g: Weight of gold in grams
        markup_per_gram: Markup (making fee) per gram (from settings)
        min_markup_per_gram: Minimum making fee per gram for the price floor.
            When > 0 the floor is cost + (this × weight); when 0 (the default)
            it falls back to cost + 70% of the making fee.

    Returns:
        tuple: (cost_price, sale_price, min_sale_price)
            - cost_price: Cost price (base × purity_factor × weight)
            - sale_price: Sale price (cost + markup), rounded to nearest 50
            - min_sale_price: Minimum sale price (the floor), rounded to nearest 50
    """
    purity_factor = GOLD_PURITY_FACTORS.get(purity, Decimal("0"))
    if purity_factor <= 0:
        raise ValueError(f"Invalid purity: {purity}")

    # Validate inputs
    if weight_g <= 0:
        raise ValueError(f"Weight must be greater than 0, got: {weight_g}")
    if base_gold_price_21k <= 0:
        raise ValueError(f"Base gold price must be greater than 0, got: {base_gold_price_21k}")
    if markup_per_gram < 0:
        raise ValueError(f"Markup cannot be negative, got: {markup_per_gram}")

    # Use Decimal for precise calculations
    weight = Decimal(str(weight_g))
    base_price = Decimal(str(base_gold_price_21k))
    markup = Decimal(str(markup_per_gram))

    # Calculate cost: (21K price from API) × purity_factor × weight
    adjusted_gold_price = base_price * purity_factor
    cost = (adjusted_gold_price * weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Calculate markup total: markup × weight
    markup_total = (markup * weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Calculate sale price: cost + markup_total
    sale_price = (cost + markup_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Minimum sale price (the floor). If a minimum making fee per gram is
    # configured (> 0), the floor is cost + (min_making_fee × weight); otherwise
    # fall back to the legacy 70%-of-making-fee rule.
    if min_markup_per_gram and min_markup_per_gram > 0:
        min_markup_total = (Decimal(str(min_markup_per_gram)) * weight).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        min_markup_total = markup_total * Decimal("0.7")
    min_sale_price = (cost + min_markup_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Round ONLY the sale price to the nearest 50. Cost and the minimum sale
    # price keep their exact (0.01) values — never rounded to 50.
    round_to_50 = Decimal("50")
    sale_price = (sale_price / round_to_50).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    ) * round_to_50

    return (float(cost), float(sale_price), float(min_sale_price))


def _get_diamond_config_float(env, param_suffix: str, default: float) -> float:
    """Read a single float config parameter for diamond jewellery, falling back to *default*."""
    raw = (
        env["ir.config_parameter"]
        .sudo()
        .get_param(f"jewellery_evaluator.{param_suffix}", str(default))
    )
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


# Stone carat tiers: (min_carat_inclusive, max_carat_inclusive, config_param_suffix, hardcoded_default_usd_per_carat)
# All prices are per 1.00 carat; actual stone price = tier_price_per_carat × carat_weight
# Tier 5 applies to all stones >= 0.200 ct (unlimited)
_STONE_TIERS = [
    # Tier 1: 0.001–0.089 ct @ $800/ct
    (0.001, 0.089, "diamond_stone_tier_1_usd", 800.0),
    # Tier 2: 0.090–0.109 ct @ $950/ct
    (0.090, 0.109, "diamond_stone_tier_2_usd", 950.0),
    # Tier 3: 0.110–0.149 ct @ $1100/ct
    (0.110, 0.149, "diamond_stone_tier_3_usd", 1100.0),
    # Tier 4: 0.150–0.199 ct @ $1250/ct
    (0.150, 0.199, "diamond_stone_tier_4_usd", 1250.0),
    # Tier 5: 0.200 ct and above @ $1350/ct (unlimited)
    (0.200, 7.0, "diamond_stone_tier_5_usd", 1350.0),
]


def get_stone_tier_price(env, carat: float) -> float:
    """
    Return the USD price for a stone of the given carat weight.

    Tiers 1–5 cover 0.001+ ct. Prices are stored per-carat (e.g., tier 1 = $800/ct),
    so actual stone price = tier_price_per_carat × carat_weight.
    Tier 5 ($1350/ct) applies to all stones >= 0.200 ct (unlimited).

    Example:
        For a 0.05 ct stone in Tier 1 (default $800/ct): price = $800 × 0.05 = $40.
        For a 5.0 ct stone in Tier 5 (default $1350/ct): price = $1350 × 5.0 = $6750.

    Args:
        env: Odoo environment.
        carat: Stone weight in carats.

    Returns:
        float: Calculated stone price in USD (tier_price_per_carat × carat_weight).
    """
    for lo, hi, param, default in _STONE_TIERS:
        if lo <= carat <= hi:
            price_per_carat = _get_diamond_config_float(env, param, default)
            # Multiply per-carat price by actual carat weight
            adjusted_price = (Decimal(str(price_per_carat)) * Decimal(str(carat))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            return float(adjusted_price)
    # Should never reach here with valid carat (constraints ensure 0.001–7.0)
    return 0.0


# ── Rapaport grid pricing (stones >= 0.25 ct) ────────────────────────────────
# The Rap price list is stored as two JSON grids (config params
# jewellery_evaluator.diamond_rap_round / _fancy), each { bucket: { rowKey: {
# colKey: cell } } } where cell is the PDF number in *hundreds of USD per carat*
# (e.g. 54 -> $5,400/ct). Stones < 0.25 ct keep the 5-tier pricing above.
RAP_MIN_CARAT = 0.25

# (lo_inclusive, hi_inclusive, bucket_key, grouped_format)
_RAP_BUCKETS = [
    (0.230, 0.299, "0.23-0.29", True),
    (0.300, 0.399, "0.30-0.39", False),
    (0.400, 0.499, "0.40-0.49", False),
    (0.500, 0.699, "0.50-0.69", False),
    (0.700, 0.899, "0.70-0.89", False),
    (0.900, 0.999, "0.90-0.99", False),
    (1.000, 1.499, "1.00-1.49", False),
    (1.500, 1.999, "1.50-1.99", False),
    (2.000, 2.999, "2.00-2.99", False),
    (3.000, 3.999, "3.00-3.99", False),
    (4.000, 4.999, "4.00-4.99", False),
    (5.000, 9.999, "5.00-5.99", False),  # 6.00-9.99 ct fall into the 5-5.99 sheet
    (10.000, 99.0, "10.00-10.99", False),
]

# Stone clarity (LC/P1-P3) -> Rap column. Full (>= 0.30) vs grouped (0.23-0.29).
_RAP_CLARITY_FULL = {
    "LC": "IF",
    "VVS1": "VVS1",
    "VVS2": "VVS2",
    "VS1": "VS1",
    "VS2": "VS2",
    "SI1": "SI1",
    "SI2": "SI2",
    "SI3": "SI3",
    "P1": "I1",
    "P2": "I2",
    "P3": "I3",
    "I1": "I1",
    "I2": "I2",
    "I3": "I3",
}
_RAP_CLARITY_GROUP = {
    "LC": "IF-VVS",
    "VVS1": "IF-VVS",
    "VVS2": "IF-VVS",
    "VS1": "VS",
    "VS2": "VS",
    "SI1": "SI1",
    "SI2": "SI2",
    "SI3": "SI3",
    "P1": "I1",
    "P2": "I2",
    "P3": "I3",
    "I1": "I1",
    "I2": "I2",
    "I3": "I3",
}
# Stone colour -> grouped row (full uses the colour letter itself, N -> M).
_RAP_COLOUR_GROUP = {
    "D": "DF",
    "E": "DF",
    "F": "DF",
    "G": "GH",
    "H": "GH",
    "I": "IJ",
    "J": "IJ",
    "K": "KL",
    "L": "KL",
    "M": "MN",
    "N": "MN",
}
# A tuple (not a string) so membership is exact: '' / 'N' are NOT in it and fall
# to the 'M' row, whereas '' in 'DEFGHIJKLM' (substring) is wrongly True.
_RAP_FULL_COLOURS = ("D", "E", "F", "G", "H", "I", "J", "K", "L", "M")


def rap_bucket_for_carat(carat: float):
    """(bucket_key, grouped) for a carat, or (None, False) if below the grid."""
    for lo, hi, key, grouped in _RAP_BUCKETS:
        if lo <= carat <= hi:
            return key, grouped
    return None, False


def rap_keys(colour: str, clarity: str, grouped: bool):
    """Map a stone's colour + clarity to the (rowKey, colKey) for a bucket.

    MISSING metadata (blank/unknown colour or clarity) defaults to the BEST grade
    — the top-left, maximum-price cell (D / IF) — so an ungraded stone is never
    undervalued. (It used to default to the worst grade M / I3 = the minimum cell.)
    Real, gradable values keep their true mapping: colour 'N' -> 'M' row, 'N'/'P3'
    stay at the bottom; only a value that isn't a real grade takes the max default.
    """
    colour = (colour or "").upper()
    clarity = (clarity or "").upper()
    if grouped:
        return (
            _RAP_COLOUR_GROUP.get(colour, "DF"),  # missing colour -> best (max) row
            _RAP_CLARITY_GROUP.get(clarity, "IF-VVS"),  # missing clarity -> best (max) col
        )
    if colour in _RAP_FULL_COLOURS:
        row = colour
    elif colour == "N":
        row = "M"  # 'N' is a real low grade -> M row
    else:
        row = "D"  # missing colour -> best (max) row
    return row, _RAP_CLARITY_FULL.get(clarity, "IF")  # missing clarity -> best (max) col


def _rap_grid(env, sheet: str) -> dict:
    return _rap_json(env, f"jewellery_evaluator.diamond_rap_{sheet}")


def _rap_disc_grid(env, sheet: str) -> dict:
    """Per-cell discount grid (percent 0..100), parallel to the list grid."""
    return _rap_json(env, f"jewellery_evaluator.diamond_rap_{sheet}_disc")


def _rap_json(env, param: str) -> dict:
    raw = env["ir.config_parameter"].sudo().get_param(param)
    try:
        grid = json.loads(raw or "{}")
        return grid if isinstance(grid, dict) else {}
    except (TypeError, ValueError):
        return {}


def rap_stone_price_usd(
    env,
    shape: str,
    carat: float,
    colour: str,
    clarity: str,
    discount_pct: float | None = None,
) -> float | None:
    """Per-stone (one unit) NET USD from the Rap grid, or None if no usable cell.

    net = list(hundreds USD/ct) x 100 x carat x (1 - disc%/100), where `list` is the
    Rapaport LIST cell and `disc` is the per-cell discount percent (0..100, default
    0 = full list). Round shape -> round grid; every other (fancy) shape ->
    fancy grid. ``discount_pct`` (0..100), when given, replaces the per-cell
    discount (Center Stones price from the raw list with their own size bands).
    """
    sheet = "round" if shape == "Round" else "fancy"
    bucket, grouped = rap_bucket_for_carat(carat)
    if not bucket:
        return None
    row, col = rap_keys(colour, clarity, grouped)
    cell = (_rap_grid(env, sheet).get(bucket) or {}).get(row, {}).get(col)
    try:
        cell = float(cell)
    except (TypeError, ValueError):
        return None
    if cell <= 0:
        return None
    disc_cell = (
        discount_pct
        if discount_pct is not None
        else (_rap_disc_grid(env, sheet).get(bucket) or {}).get(row, {}).get(col)
    )
    try:
        disc = max(0.0, min(100.0, float(disc_cell)))
    except (TypeError, ValueError):
        disc = 0.0
    price = (
        Decimal(str(cell))
        * Decimal("100")
        * Decimal(str(carat))
        * (Decimal("1") - Decimal(str(disc)) / Decimal("100"))
    )
    return float(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# Center Stone (loose diamond) discount off the RAW Rap list, by per-stone carat
# (owner decision 2026-11-15). Bands are (from_carat_inclusive, discount %),
# checked from the largest down: 0.25-0.29 ct -10 %, 0.30-1.99 ct -20 %,
# 2.00 ct and up -40 %. The Rap editor's per-cell discounts do NOT apply to
# center stones; they keep pricing diamond jewellery.
CENTER_STONE_RAP_DISCOUNT_BANDS = ((2.0, 40.0), (0.30, 20.0), (RAP_MIN_CARAT, 10.0))
# POS floor for a Center Stone: the cashier may discount up to 30 % (floor 70 % of the price)
# without a manager override (diamond jewellery keeps diamond_min_sale_pct).
CENTER_STONE_MIN_SALE_PCT = 0.7


def center_stone_rap_discount_pct(carat: float) -> float | None:
    """Discount % off the raw Rap list for a center stone of ``carat`` per stone,
    or None below the Rap grid (< 0.25 ct, priced by the tiers)."""
    for lo, pct in CENTER_STONE_RAP_DISCOUNT_BANDS:
        if carat >= lo:
            return pct
    return None


def get_stone_price_usd(
    env,
    shape: str,
    carat: float,
    colour: str,
    clarity: str,
    center_stone: bool = False,
) -> float:
    """Per-stone (one unit) USD. Routes: < 0.25 ct -> 5 tiers; >= 0.25 ct -> Rap
    grid, falling back to the tier price when the grid has no cell (never zero).
    For a Center Stone the Rap price is the raw list less its size band
    (``center_stone_rap_discount_pct``), not the editor's per-cell discount."""
    if carat < RAP_MIN_CARAT:
        return get_stone_tier_price(env, carat)
    band = center_stone_rap_discount_pct(carat) if center_stone else None
    rap = rap_stone_price_usd(env, shape, carat, colour, clarity, discount_pct=band)
    if rap is not None:
        return rap
    return get_stone_tier_price(env, carat)


def compute_diamond_jewellery_price(
    base_gold_price_21k_egp: float,
    gold_purity: str,
    weight_g: float,
    stone_prices_usd: list[float],
    exchange_rate_usd: float,
    fee_per_gram_usd: float,
    ticket_multiplier: float,
    ticket_discount: float,
    min_sale_pct: float = 0.0,
) -> dict:
    """
    Compute all pricing outputs for a diamond jewellery product.

    Formula
    -------
    Gold price per gram (USD) = (base_gold_price_21k_egp × purity_factor) / exchange_rate_usd
    Total gold cost (USD)     = (gold_price_per_gram + fee_per_gram_usd) × weight_g
    Total stones cost (USD)   = sum of all valid stone prices
    Ticket price (USD)        = (gold_cost + stones_cost) × ticket_multiplier
    Sale price (USD)          = ticket_price × (1 - ticket_discount)
    Sale price (EGP)          = sale_price_usd × exchange_rate_usd

    Args:
        base_gold_price_21k_egp: 21K gold price per gram in EGP (from gold.price.service).
        gold_purity:             '24K', '21K', or '18K'.
        weight_g:                Gold weight in grams.
        stone_prices_usd:        List of stone total prices (unit_price × quantity) in USD.
        exchange_rate_usd:       How many EGP = 1 USD.
        fee_per_gram_usd:        Fixed USD making fee per gram of gold.
        ticket_multiplier:       Multiply (gold + stones) to get ticket price.
        ticket_discount:         Fraction discounted off the ticket (e.g. 0.20 = 20% off).

    Returns:
        dict with keys: total_gold_cost_usd, total_stones_cost_usd,
        ticket_price_usd, sale_price_usd, sale_price_egp.
    """
    purity_factor = GOLD_PURITY_FACTORS.get(gold_purity, Decimal("0"))
    if purity_factor <= 0:
        raise ValueError(f"Unsupported gold purity: {gold_purity!r}")
    if exchange_rate_usd <= 0:
        raise ValueError("Exchange rate must be greater than 0.")

    base = Decimal(str(base_gold_price_21k_egp))
    rate = Decimal(str(exchange_rate_usd))
    fee = Decimal(str(fee_per_gram_usd))
    wt = Decimal(str(weight_g))

    gold_price_per_gram_usd = (base * purity_factor) / rate
    total_gold_cost_usd = (gold_price_per_gram_usd + fee) * wt

    total_stones_cost_usd = sum((Decimal(str(p)) for p in stone_prices_usd), Decimal("0"))

    multiplier = Decimal(str(ticket_multiplier))
    discount = Decimal(str(ticket_discount))

    ticket_price_usd = (total_gold_cost_usd + total_stones_cost_usd) * multiplier
    sale_price_usd = ticket_price_usd * (Decimal("1") - discount)
    sale_price_egp = sale_price_usd * rate

    two_dp = Decimal("0.01")
    round_to_50 = Decimal("50")
    sale_price_egp = (sale_price_egp / round_to_50).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    ) * round_to_50

    # Minimum sale price (the POS floor) = a configurable share of the sale
    # price. When pct is 0 this returns 0; the POS enforcement then applies its
    # own 80%-of-price fallback (like gold/silver), so 0 does NOT remove the
    # floor. Kept exact (0.01), not rounded to 50 — matching the gold/silver
    # min-sale-price convention.
    min_pct = Decimal(str(min_sale_pct))
    if min_pct > 0:
        min_sale_price_egp = (sale_price_egp * min_pct).quantize(two_dp, rounding=ROUND_HALF_UP)
    else:
        min_sale_price_egp = Decimal("0")

    return {
        "total_gold_cost_usd": float(total_gold_cost_usd.quantize(two_dp, rounding=ROUND_HALF_UP)),
        "total_stones_cost_usd": float(
            total_stones_cost_usd.quantize(two_dp, rounding=ROUND_HALF_UP)
        ),
        "ticket_price_usd": float(ticket_price_usd.quantize(two_dp, rounding=ROUND_HALF_UP)),
        "sale_price_usd": float(sale_price_usd.quantize(two_dp, rounding=ROUND_HALF_UP)),
        "sale_price_egp": float(sale_price_egp),
        "min_sale_price_egp": float(min_sale_price_egp),
    }


def compute_silver_product_price(
    base_silver_999_per_gram: float,
    weight_g: float,
    markup_per_gram: float,
    min_markup_per_gram: float = 0.0,
) -> tuple[float, float, float]:
    """
    Compute silver product prices from 999 price per gram, weight, and markup.

    Silver purity 999.0/999.9 are both treated as factor 1.0 (pure silver).

    Args:
        base_silver_999_per_gram: Silver 999 price per gram (EGP).
        weight_g: Weight in grams.
        markup_per_gram: Markup (making fee) per gram (from settings).
        min_markup_per_gram: Minimum making fee per gram for the price floor.
            When > 0 the floor is cost + (this × weight); when 0 (the default)
            it falls back to cost + 70% of the making fee.

    Returns:
        tuple: (cost_price, sale_price, min_sale_price)
            - cost_price: base_silver_999_per_gram * weight_g
            - sale_price: cost + markup_total, rounded to nearest 50
            - min_sale_price: the floor, rounded to nearest 50
    """
    if weight_g <= 0:
        raise ValueError(f"Weight must be greater than 0, got: {weight_g}")
    if base_silver_999_per_gram <= 0:
        raise ValueError(
            "Base silver 999 price per gram must be greater than 0, "
            f"got: {base_silver_999_per_gram}"
        )
    if markup_per_gram < 0:
        raise ValueError(f"Markup cannot be negative, got: {markup_per_gram}")

    weight = Decimal(str(weight_g))
    base_price = Decimal(str(base_silver_999_per_gram))
    markup = Decimal(str(markup_per_gram))

    cost = (base_price * weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    markup_total = (markup * weight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sale_price = (cost + markup_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if min_markup_per_gram and min_markup_per_gram > 0:
        min_markup_total = (Decimal(str(min_markup_per_gram)) * weight).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        min_markup_total = markup_total * Decimal("0.7")
    min_sale_price = (cost + min_markup_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Round ONLY the sale price to the nearest 50; cost and the minimum sale
    # price keep their exact (0.01) values.
    round_to_50 = Decimal("50")
    sale_price = (sale_price / round_to_50).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    ) * round_to_50

    return (float(cost), float(sale_price), float(min_sale_price))


STONE_KIND_DIAMOND = "diamond"
STONE_KIND_PEARL = "pearl"
PEARL_COLORS = ("White", "Cream", "Pink", "Golden", "Black", "Grey", "Multicolour")


def split_stone_weights(stones: list[dict]) -> tuple[float, float]:
    """(diamond grams, pearl grams) of a piece's stone rows.

    A diamond row weighs carat x qty x 0.2 g. A pearl row carries its own line
    total in grams (``weight_g``) and its carat is ignored. A row without a
    ``kind`` is a diamond: every stone registered before pearls existed.
    """
    diamonds = [
        (s.get("carat") or 0, s.get("quantity") or 1)
        for s in stones
        if (s.get("kind") or STONE_KIND_DIAMOND) != STONE_KIND_PEARL
    ]
    pearl = sum(
        (Decimal(str(s.get("weight_g") or 0)) for s in stones if s.get("kind") == STONE_KIND_PEARL),
        Decimal("0"),
    )
    pearl_g = float(pearl.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
    return compute_diamond_weight_g(diamonds), pearl_g


def format_pearl_note(stones: list[dict]) -> str:
    """Invoice note for the pearl rows: ``3 Pearls 4.20G`` (qty, total grams)."""
    parts = []
    for s in stones:
        if s.get("kind") != STONE_KIND_PEARL:
            continue
        qty = int(s.get("quantity") or 1)
        grams = Decimal(str(s.get("weight_g") or 0)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        parts.append(f"{qty} {'Pearl' if qty == 1 else 'Pearls'} {grams}G")
    return " + ".join(parts)


def compute_diamond_weight_g(stone_carat_qty: list[tuple[float, int]]) -> float:
    """
    Total stone weight in grams for a piece.

    diamond_weight_g = sum over stones of (carat × quantity) × 0.2

    Diamond rows only: callers pass pearls separately (split_stone_weights). The
    carat→gram factor is the fixed metric carat (0.2 g).

    Args:
        stone_carat_qty: list of (carat, quantity) pairs, one per stone line.

    Returns:
        float: total stone weight in grams, rounded to 3 decimal places.
    """
    total_carats = sum(
        (Decimal(str(carat)) * Decimal(str(qty)) for carat, qty in stone_carat_qty),
        Decimal("0"),
    )
    grams = (total_carats * CARAT_TO_GRAM).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return float(grams)


def compute_weight_reading_g(gross_weight_g: float, ticket_weight_g: float) -> float:
    """
    Scale reading of the finished, labelled piece.

    weight_reading_g = gross_weight_g + ticket_weight_g

    Args:
        gross_weight_g: gold weight + diamond weight (grams).
        ticket_weight_g: fixed per-piece ticket/label weight (grams).

    Returns:
        float: weight reading in grams, rounded to 3 decimal places.
    """
    reading = (Decimal(str(gross_weight_g)) + Decimal(str(ticket_weight_g))).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )
    return float(reading)


def compute_sku_prefix(default_code: str | None) -> str:
    """
    Extract the SKU prefix: the text before the first '-' in default_code.

    'RING-18K-001' → 'RING'; 'PLAIN' → 'PLAIN'; '' / None → ''; '-X' → ''.

    Args:
        default_code: the product's internal reference (may be empty/None).

    Returns:
        str: the prefix, or '' when default_code is empty.
    """
    if not default_code:
        return ""
    return default_code.split("-", 1)[0]


def get_ticket_weight_g(env) -> float:
    """Read the per-piece ticket weight (grams) from system parameters."""
    raw = env["ir.config_parameter"].sudo().get_param("jewellery_evaluator.ticket_weight_g", "0.06")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.06


def sha1_hex(text: str | None) -> str:
    """
    SHA-1 hex digest of a string — the same scheme Odoo POS uses (``Sha1.hash``).

    Used to hash the fallback master override PIN so only its digest, never the
    plaintext, is shipped to the register; the frontend reproduces it with the
    POS ``Sha1.hash()`` global. This matches how pos_hr hashes employee PIN/badge
    values, so the register can compare employee PIN, employee badge, and the
    master PIN with a single hash function.

    Args:
        text: the raw value (may be None/empty/whitespace).

    Returns:
        str: lowercase hex sha1 of the trimmed value, or '' when empty.
    """
    normalized = (text or "").strip()
    if not normalized:
        return ""
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


def format_weight_g(value: float) -> str:
    """Weight in grams — 2 decimals (like the invoice's gold column), trailing
    zeros trimmed: 2.70 -> '2.7', 0.200 -> '0.2', 0.076 -> '0.08', 3.0 -> '3'."""
    d = Decimal(str(value or 0)).quantize(Decimal("0.01")).normalize()
    if d == 0:
        return "0"
    return f"{d:f}"


def format_carat(value: float) -> str:
    """Carat — 3 decimals, trailing zeros trimmed: 1.010 -> '1.01', 0.362 ->
    '0.362', 0.024 -> '0.024'.

    Melee can be far below 0.001 ct (a divided total, e.g. 0.01 ct across 22
    stones), and 3 decimals would render such a stone as a bare '0'. When that
    happens, fall back to the full 6-decimal carat precision so a real stone is
    never displayed as zero, while ordinary sizes keep the short form.
    """
    raw = Decimal(str(value or 0))
    d = raw.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP).normalize()
    if d == 0:
        if raw == 0:
            return "0"
        d = raw.quantize(_CARAT_QUANT, rounding=ROUND_HALF_UP).normalize()
        if d == 0:
            return "0"
    return f"{d:f}"


# Shape letter for the invoice stone line. Single letters, because the note is
# read at a glance on a printed invoice — except where one would be ambiguous:
# Princess would collide with Pear and Radiant with Round, and Pear/Princess
# BOTH occur in live data, so those two take a second letter.
STONE_SHAPE_CODES = {
    "Round": "R",
    "Oval": "O",
    "Marquise": "M",
    "Pear": "P",
    "Heart": "H",
    "Emerald": "E",
    "Princess": "PR",
    "Radiant": "RA",
    "Cushion": "C",
    "Triangle": "T",
    "Baguette": "B",
}


def format_diamond_note(stones: list[dict]) -> str:
    """Auto invoice note for a diamond piece, from its stone rows.

    ``<qty> D<shape> <total>CT`` — D for diamond, then the shape letter, then
    the carat weight of the WHOLE line. Groups join with ' + '.
    Example: 17 round stones of 0.017059 ct -> ``'17 DR 0.29CT'``.

    The carat is the line total on purpose. The previous note printed the
    per-stone weight ("15 DR. 0.362"), so a fifteen-stone line read as though
    the piece held 0.362 ct when it actually held 5.43.
    """
    parts: list[str] = []
    for stone in stones:
        if stone.get("kind") == STONE_KIND_PEARL:
            continue
        qty = int(stone.get("quantity") or 1)
        total = total_carat_for(stone.get("carat", 0), qty)
        code = STONE_SHAPE_CODES.get((stone.get("shape") or "").strip(), "")
        parts.append(f"{qty} D{code} {format_carat(total)}CT")
    return " + ".join(parts)


# Local price feed (price_feed/edahab_feed.py, served on 127.0.0.1:8075).
DEFAULT_PRICE_FEED_URL = "http://127.0.0.1:8075/prices"
FEED_MAX_AGE_SECONDS = 1800  # older than this, the feed is down: use the stored price


def price_from_feed(
    snapshot: dict, key: str, side: str = "ask", max_age_seconds: float = FEED_MAX_AGE_SECONDS
) -> float:
    """Read one price from a price-feed snapshot.

    ``key`` is a metal block (``gold_21k``, ``silver_999`` …) read at ``side``
    ('ask' = the shop's selling price, 'bid' = buying), or ``usd_egp`` (read
    from ``global_market``). Raises ValueError on a missing, non-positive or
    stale value, so callers fall back to the last good price instead of
    pricing the catalogue from a dead feed.
    """
    if not isinstance(snapshot, dict):
        raise ValueError("Price feed returned no snapshot")
    age = snapshot.get("age_seconds")
    if age is None or float(age) > max_age_seconds:
        raise ValueError(f"Price feed is stale (age {age}s, max {int(max_age_seconds)}s)")
    if key == "usd_egp":
        raw = (snapshot.get("global_market") or {}).get("usd_egp")
    else:
        if side not in ("ask", "bid"):
            raise ValueError(f"Unknown price side {side!r}")
        raw = (snapshot.get(key) or {}).get(side)
    if raw is None:
        raise ValueError(f"Price feed has no {key} {side}")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Price feed has no {key} {side}") from None
    if value <= 0:
        raise ValueError(f"Price feed {key} {side} is not positive: {value}")
    return value


def apply_usd_markup(rate: float, markup: float) -> float:
    """The shop's USD/EGP: the feed rate raised by ``markup`` (0.02 = +2 %).

    Owner decision 2026-11-01: diamonds, stone costs and the POS price board
    use the eDahab rate plus 2 %. A negative markup is treated as 0.
    """
    value = Decimal(str(rate)) * (Decimal("1") + Decimal(str(max(markup, 0.0))))
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def usd_rate_is_plausible(rate: float, last_good: float, max_jump: float) -> bool:
    """Whether a fetched USD/EGP rate may replace the last good one.

    The rate prices every diamond (and the stones' cost), so a garbage value
    from the feed (its bid side reads 0.001) must never be stored. Rejects a
    move of more than ``max_jump`` (a fraction) off ``last_good``. With no
    last good rate, or ``max_jump`` 0 (guard off), any positive rate passes.
    """
    if rate <= 0:
        return False
    if last_good <= 0 or max_jump <= 0:
        return True
    return abs(rate - last_good) / last_good <= max_jump


def fold_sold_state(movements: list) -> dict:
    """Whether a unique piece is sold, from its sale and return lines.

    ``movements`` is ``[(qty, when, ref), ...]``: a POS line or customer
    invoice line (qty > 0 sells, qty < 0 returns). The piece is sold while
    more was sold than returned. ``sold_at``/``sold_ref`` are those of the
    latest sale, and are None when the piece is not sold. ``when`` values only
    need to be comparable with each other.
    """
    net = 0.0
    last_sale = None
    for qty, when, ref in movements:
        qty = float(qty or 0)
        net += qty
        if qty > 0 and (last_sale is None or (when is not None and when >= last_sale[0])):
            last_sale = (when, ref)
    if net > 0 and last_sale is not None:
        return {"sold": True, "sold_at": last_sale[0], "sold_ref": last_sale[1]}
    return {"sold": False, "sold_at": None, "sold_ref": None}


GOLD_JEWELLERY_TYPES = ("gold_local", "gold_foreign", "gold_bars")


def inventory_cost_egp(
    jewellery_type: str | None,
    metal_cost_egp: float = 0.0,
    base_gold_price_21k: float = 0.0,
    gold_purity: str | None = None,
    gold_weight_g: float = 0.0,
    stones_cost_usd: float = 0.0,
    usd_rate: float = 0.0,
) -> float | None:
    """Inventory cost (EGP) of one piece: its metal at today's price, plus stones.

    This is what the books carry a piece at and what a sale posts as cost of
    goods sold. No making fee or markup is included.

    - gold and silver pieces: ``metal_cost_egp`` (the stored cost price, which
      is weight x today's price for the purity);
    - diamond jewellery: gold weight x today's price for its purity, plus the
      stones (USD) x ``usd_rate``;
    - center stone (loose diamond): the stone only.

    Returns None when the cost cannot be known (unknown type, or a zero gold
    price or USD rate where one is needed), so the caller keeps the old cost
    rather than writing a wrong 0.
    """
    two_dp = Decimal("0.01")
    if jewellery_type in GOLD_JEWELLERY_TYPES or jewellery_type == "silver":
        cost = Decimal(str(metal_cost_egp or 0))
        return float(cost.quantize(two_dp, rounding=ROUND_HALF_UP)) if cost > 0 else None
    # loose_pearl: no price yet, so no cost (keeps 0).
    if jewellery_type not in ("diamond_jewellery", "center_stone"):
        return None
    rate = Decimal(str(usd_rate or 0))
    stones = Decimal(str(stones_cost_usd or 0))
    if stones > 0 and rate <= 0:
        return None
    total = stones * rate
    if jewellery_type == "diamond_jewellery" and (gold_weight_g or 0) > 0:
        per_gram = gold_price_for_purity(base_gold_price_21k, gold_purity or "")
        if per_gram <= 0:
            return None
        total += Decimal(str(per_gram)) * Decimal(str(gold_weight_g))
    if total <= 0:
        return None
    return float(total.quantize(two_dp, rounding=ROUND_HALF_UP))


# Gulf currencies pegged to the US dollar: units of the currency per 1 USD.
USD_PEGS = {"USD": Decimal("1"), "SAR": Decimal("3.75"), "AED": Decimal("3.6725")}


def pegged_currency_rates(usd_egp: float) -> dict:
    """Odoo currency rates (units of currency per 1 EGP) from the USD/EGP price.

    Odoo stores a rate as how many units of the currency one unit of the
    company currency (EGP) buys. SAR and AED are fixed to the dollar, so all
    three follow from one USD/EGP quote. Raises on a non-positive quote.
    """
    usd = Decimal(str(usd_egp or 0))
    if usd <= 0:
        raise ValueError(f"USD/EGP must be positive, got: {usd_egp}")
    return {code: float(peg / usd) for code, peg in USD_PEGS.items()}


# Metal "currencies": one gram of each karat (and of silver 999) as an Odoo
# currency, so gold and silver can be held and owed in grams (customer gold,
# workshop gold) with amount_currency in grams and the EGP value following the
# market. ISO codes are 3 letters, so these are private codes.
GOLD_GRAM_CURRENCIES = {"G24": "24K", "G21": "21K", "G18": "18K"}
SILVER_GRAM_CURRENCY = "S99"


def metal_currency_rates(
    base_21k_egp: float | None = None, silver_999_egp: float | None = None
) -> dict:
    """Odoo rates (grams per 1 EGP) for the metal currencies.

    Gold grams follow the 21K base the pricing uses, times the karat's purity
    factor; silver 999 is its own per-gram price. A missing or non-positive
    price is left out, so its rate is not touched.
    """
    rates = {}
    base = Decimal(str(base_21k_egp or 0))
    if base > 0:
        for code, purity in GOLD_GRAM_CURRENCIES.items():
            rates[code] = float(1 / (base * GOLD_PURITY_FACTORS[purity]))
    silver = Decimal(str(silver_999_egp or 0))
    if silver > 0:
        rates[SILVER_GRAM_CURRENCY] = float(1 / silver)
    return rates


# Chart of accounts by karat (codes created by scripts/accounting/configure_accounting.py).
# Gold metal is tracked per karat whatever the piece is (jewellery, bar or
# coin): inventory ("gold in stock"), metal sales and cost of gold sold. What
# the customer pays above the metal value is the making fee (the premium, for
# bullion), kept apart per kind so its margin is visible on its own.
GOLD_KARAT_ACCOUNTS = {
    "24K": {"stock": "132111", "income": "500111", "expense": "400211"},
    "21K": {"stock": "132112", "income": "500112", "expense": "400212"},
    "18K": {"stock": "132113", "income": "500113", "expense": "400213"},
}
SILVER_ACCOUNTS = {"stock": "132103", "income": "500105", "expense": "400203"}
# Making fee per karat (2026-11-16): gold jewellery and the bullion premium.
GOLD_MAKING_FEE_ACCOUNTS = {
    "24K": {"jewellery": "500124", "bullion": "500127"},
    "21K": {"jewellery": "500125", "bullion": "500128"},
    "18K": {"jewellery": "500126", "bullion": "500129"},
}
SILVER_MAKING_FEE_ACCOUNT = "500123"
# Before the karat split every gold making fee went to these two; they keep
# their history and receive nothing new.
LEGACY_MAKING_FEE_ACCOUNTS = {"jewellery": "500121", "bullion": "500122"}
ALL_MAKING_FEE_ACCOUNTS = (
    {c for fees in GOLD_MAKING_FEE_ACCOUNTS.values() for c in fees.values()}
    | {SILVER_MAKING_FEE_ACCOUNT}
    | set(LEGACY_MAKING_FEE_ACCOUNTS.values())
)
# Every other gold account, one per karat. revaluation = where the nightly
# re-mark of that karat's stock lands (its inventory account's stock
# variation account; diamonds and silver keep 500102). The workshop and
# customer-gold accounts are kept in grams (currency G24/G21/G18).
GOLD_KARAT_OTHER_ACCOUNTS = {
    "24K": {
        "revaluation": "500151",
        "workshop_manufacturing": "132121",
        "workshop_repair": "132131",
        "owed_to_customers": "201041",
        "manufacturing_loss": "400111",
        "purity_difference": "400121",
    },
    "21K": {
        "revaluation": "500152",
        "workshop_manufacturing": "132122",
        "workshop_repair": "132132",
        "owed_to_customers": "201042",
        "manufacturing_loss": "400112",
        "purity_difference": "400122",
    },
    "18K": {
        "revaluation": "500153",
        "workshop_manufacturing": "132123",
        "workshop_repair": "132133",
        "owed_to_customers": "201043",
        "manufacturing_loss": "400113",
        "purity_difference": "400123",
    },
}
GOLD_KARAT_CURRENCY = {"24K": "G24", "21K": "G21", "18K": "G18"}


# Expense accounts that are never a shop paying a bill: stock and workshop
# losses, exchange differences and discounts are booked by other flows.
NON_SHOP_EXPENSE_CODES = {"400036", "400053", "400071", "400079"} | {
    codes[kind]
    for codes in GOLD_KARAT_OTHER_ACCOUNTS.values()
    for kind in ("manufacturing_loss", "purity_difference")
}


def is_shop_expense_account(code: str | None, account_type: str | None) -> bool:
    """True when the register's Expense window may book to this account.

    Operating expenses only (400xxx, type "expense"): cost of sales and
    depreciation have their own types, 999xxx is the cash difference.
    """
    code = code or ""
    return (
        account_type == "expense" and code.startswith("400") and code not in NON_SHOP_EXPENSE_CODES
    )


def expense_amount(value) -> float:
    """The amount typed at the register, to the piastre. ValueError if unusable."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ValueError("not a number") from None
    if not math.isfinite(amount):
        raise ValueError("not a number")
    amount = round(amount, 2)
    if amount <= 0:
        raise ValueError("must be above zero")
    return amount


def jewellery_account_codes(jewellery_type: str | None, gold_purity: str | None) -> dict | None:
    """Account codes for a piece: stock, income (metal), expense (cost), making_fee.

    None when the piece is not booked by karat (diamonds, center stones,
    non-jewellery, or a gold piece whose karat has no accounts): the product
    category's accounts apply then.
    """
    if jewellery_type == "silver":
        codes = dict(SILVER_ACCOUNTS)
        codes["making_fee"] = SILVER_MAKING_FEE_ACCOUNT
    elif jewellery_type in GOLD_JEWELLERY_TYPES and gold_purity in GOLD_KARAT_ACCOUNTS:
        codes = dict(GOLD_KARAT_ACCOUNTS[gold_purity])
        kind = "bullion" if jewellery_type == "gold_bars" else "jewellery"
        codes["making_fee"] = GOLD_MAKING_FEE_ACCOUNTS[gold_purity][kind]
    else:
        return None
    return codes


def making_fee_split(revenue: float, metal_cost: float) -> tuple[float, float]:
    """Split a sale line's revenue into (metal value, making fee).

    The metal value is what the piece's metal costs on the day of sale (its
    cost of goods sold), the making fee is the rest; a sale below the metal
    value gives a negative making fee. Refunds carry negative amounts. With no
    known metal cost nothing is split: the whole revenue stays metal value.
    """
    rev = Decimal(str(revenue or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    cost = Decimal(str(metal_cost or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if cost == 0:
        return float(rev), 0.0
    return float(cost), float(rev - cost)


def price_board(snapshot, sell: dict) -> dict:
    """Sell and buy price of every POS banner tile.

    ``sell`` holds the prices the till charges (gold_24k, gold_21k, gold_18k,
    silver_999, usd_egp). Buy prices come from the feed's bid side, so they are
    None when the feed is off, stale or has no bid. USD is the exception: the
    feed's USD bid is garbage (0.001), so its buy is the feed's own USD ask and
    its sell the shop's rate (ask + markup).
    """
    board = {}
    for key, value in sell.items():
        try:
            if key == "usd_egp":
                buy = price_from_feed(snapshot, "usd_egp")
            else:
                buy = price_from_feed(snapshot, key, side="bid")
        except ValueError:
            buy = None
        board[key] = {"sell": value or None, "buy": buy}
    return board


_EG_MOBILE = re.compile(r"1[0125]\d{8}")


def whatsapp_mobile(phone) -> str:
    """An Egyptian mobile number in WhatsApp form (``201XXXXXXXXX``), or ``''``.

    Accepts the usual ways staff type it: ``01063864994``, ``+20 106 386 4994``,
    ``0020106...``, ``20106...``. Landlines (``02...``) and malformed numbers
    (wrong length, unknown operator prefix) return ``''`` so no message is attempted.
    """
    digits = re.sub(r"\D", "", str(phone or ""))
    for prefix in ("0020", "20", "0"):
        if digits.startswith(prefix) and _EG_MOBILE.fullmatch(digits[len(prefix) :]):
            return "20" + digits[len(prefix) :]
    return "20" + digits if _EG_MOBILE.fullmatch(digits) else ""


_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def local_eg_phone(phone) -> str:
    """An Egyptian number in local form (``01XXXXXXXXX`` / ``02XXXXXXXX``).

    Accepts ``+20 106 386 4994``, ``0020106...``, ``20106...``, ``106...`` and
    Arabic-Indic digits. Anything that is not a valid Egyptian mobile or
    landline (foreign numbers, wrong length) is returned unchanged, so a number
    is never damaged by being "fixed".
    """
    raw = str(phone or "")
    digits = re.sub(r"\D", "", raw.translate(_ARABIC_DIGITS))
    if not digits:
        return raw
    for prefix in ("0020", "20", "0", ""):
        if digits.startswith(prefix):
            rest = digits[len(prefix) :]
            if _EG_MOBILE.fullmatch(rest):
                return "0" + rest
            if (
                prefix in ("0020", "20", "0")
                and re.fullmatch(r"[2-9]\d{7,8}", rest)
                and not rest.startswith("1")
            ):
                return "0" + rest
    return raw


def format_egp_amount(amount) -> str:
    """Thousands-separated EGP amount for customer messages: 13500 -> '13,500', 99.5 -> '99.50'."""
    value = Decimal(str(amount or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if value == value.to_integral_value():
        return f"{int(value):,}"
    return f"{value:,.2f}"


# --- POS internal transfer ----------------------------------------------------


def transfer_route(direction: str, here_id: int, party_id: int) -> tuple[int, int]:
    """(source, destination) location ids of a register transfer.

    ``send`` moves pieces from the register's own stock to the other party;
    ``receive`` brings them from the other party into the register's stock.
    """
    if direction == "send":
        return here_id, party_id
    if direction == "receive":
        return party_id, here_id
    raise ValueError(f"unknown transfer direction: {direction!r}")


def transfer_totals(pieces: list[dict]) -> dict:
    """Pieces, units and weight totals (grams, 3 dp) of a transfer.

    Each piece: ``{qty, jewellery, net_gold, stones, reading}``; weights are per
    unit, so a bulk line of qty 3 counts three times.
    """
    totals = {
        "pieces": len(pieces),
        "units": 0.0,
        "jewellery": 0.0,
        "net_gold": 0.0,
        "stones": 0.0,
        "reading": 0.0,
    }
    for piece in pieces:
        qty = float(piece.get("qty") or 0)
        totals["units"] += qty
        for key in ("jewellery", "net_gold", "stones", "reading"):
            totals[key] += qty * float(piece.get(key) or 0)
    for key in ("units", "jewellery", "net_gold", "stones", "reading"):
        totals[key] = round(totals[key], 3)
    return totals


def acquisition_totals(
    lines: list[dict],
    stones: list[dict] | None = None,
    gold_price_21k: float = 0.0,
    usd_rate: float = 0.0,
) -> dict:
    """Totals of an Acquisition Order (AO).

    ``lines``: ``{karat, qty, grams, fee_per_gram}`` (one row per category /
    karat / origin). ``stones``: ``{qty, carats, price_per_carat_usd}``.

    Returns pieces, grams per karat, 21K-equivalent grams (24K x 8/7, 18K x 6/7,
    the pricing factors), the making fee (grams x fee per gram, EGP), the metal
    value at ``gold_price_21k`` (21K-equivalent grams x price), stones (carats,
    USD, EGP at ``usd_rate``) and the grand total in EGP. Money is rounded to
    2 dp, grams to 3 dp, carats to 3 dp.
    """
    grams = {"24K": Decimal("0"), "21K": Decimal("0"), "18K": Decimal("0")}
    pieces = 0
    fee = Decimal("0")
    eq21 = Decimal("0")
    for line in lines:
        karat = (line.get("karat") or "").strip().upper()
        g = Decimal(str(line.get("grams") or 0))
        if g < 0 or Decimal(str(line.get("fee_per_gram") or 0)) < 0:
            raise ValueError("grams and making fee must not be negative")
        pieces += int(line.get("qty") or 0)
        fee += g * Decimal(str(line.get("fee_per_gram") or 0))
        if karat in grams:
            grams[karat] += g
            eq21 += g * GOLD_PURITY_FACTORS[karat]
    carats = Decimal("0")
    stones_usd = Decimal("0")
    stone_count = 0
    for stone in stones or []:
        c = Decimal(str(stone.get("carats") or 0))
        carats += c
        stone_count += int(stone.get("qty") or 0)
        stones_usd += c * Decimal(str(stone.get("price_per_carat_usd") or 0))
    price = Decimal(str(gold_price_21k or 0))
    rate = Decimal(str(usd_rate or 0))
    metal = eq21 * price
    stones_egp = stones_usd * rate
    two, three = Decimal("0.01"), Decimal("0.001")
    return {
        "pieces": pieces,
        "grams": {k: float(v.quantize(three, ROUND_HALF_UP)) for k, v in grams.items()},
        "grams_21k_eq": float(eq21.quantize(three, ROUND_HALF_UP)),
        "making_fee": float(fee.quantize(two, ROUND_HALF_UP)),
        "metal_value": float(metal.quantize(two, ROUND_HALF_UP)),
        "stone_count": stone_count,
        "carats": float(carats.quantize(three, ROUND_HALF_UP)),
        "stones_usd": float(stones_usd.quantize(two, ROUND_HALF_UP)),
        "stones_egp": float(stones_egp.quantize(two, ROUND_HALF_UP)),
        "total_egp": float((metal + fee + stones_egp).quantize(two, ROUND_HALF_UP)),
    }


def acquisition_progress(lines: list[dict], pieces: list[dict]) -> dict:
    """Registration progress of an AO: which registered pieces fill which row.

    ``lines``: ``{key, qty, grams}`` where ``key`` = (category id, karat, origin).
    ``pieces``: ``{category, karat, origin, grams}``; origin is ``None`` when the
    piece has none (diamond pieces), which then matches a row on category and
    karat alone. Rows with the same key are pooled.

    Returns ``rows`` (one per distinct key, in line order: expected and
    registered qty/grams, what is left, and ``over`` when more came than
    bought), ``unmatched`` (pieces that fit no row, by index) and overall totals.
    """
    rows: dict = {}
    for line in lines:
        key = tuple(line["key"])
        row = rows.setdefault(
            key, {"key": key, "qty": 0, "grams": 0.0, "reg_qty": 0, "reg_grams": 0.0}
        )
        row["qty"] += int(line.get("qty") or 0)
        row["grams"] += float(line.get("grams") or 0)
    unmatched = []
    for i, piece in enumerate(pieces):
        cat, karat, origin = piece.get("category"), piece.get("karat"), piece.get("origin")
        row = rows.get((cat, karat, origin)) if origin else None
        if row is None:
            row = next((r for k, r in rows.items() if k[0] == cat and k[1] == karat), None)
        if row is None:
            unmatched.append(i)
            continue
        row["reg_qty"] += 1
        row["reg_grams"] += float(piece.get("grams") or 0)
    out = []
    for row in rows.values():
        row["grams"] = round(row["grams"], 3)
        row["reg_grams"] = round(row["reg_grams"], 3)
        row["left_qty"] = max(row["qty"] - row["reg_qty"], 0)
        row["left_grams"] = round(max(row["grams"] - row["reg_grams"], 0.0), 3)
        row["over"] = row["reg_qty"] > row["qty"] or row["reg_grams"] > row["grams"] + 0.0005
        out.append(row)
    return {
        "rows": out,
        "unmatched": unmatched,
        "qty": sum(r["qty"] for r in out),
        "reg_qty": len(pieces),
        "left_qty": sum(r["left_qty"] for r in out),
        "grams": round(sum(r["grams"] for r in out), 3),
        "reg_grams": round(sum(float(p.get("grams") or 0) for p in pieces), 3),
        "left_grams": round(sum(r["left_grams"] for r in out), 3),
    }


def acquisition_payment(
    grams_21k: float = 0.0, gold_price_21k: float = 0.0, money: float = 0.0
) -> dict:
    """One payment on an Acquisition Order.

    The vendor is owed metal in grams (21K equivalent) and money (making fee +
    stones). A payment settles ``grams_21k`` of metal valued at
    ``gold_price_21k`` per gram (any positive price: the system only suggests
    it) and ``money`` EGP. Returns the metal amount, the money and the cash
    total, rounded to 2 dp; grams to 3 dp. Raises ValueError on a negative
    value, metal without a positive price, or an empty payment.
    """
    g = Decimal(str(grams_21k or 0))
    price = Decimal(str(gold_price_21k or 0))
    cash = Decimal(str(money or 0))
    if g < 0 or price < 0 or cash < 0:
        raise ValueError("grams, price and money must not be negative")
    if g > 0 and price <= 0:
        raise ValueError("a metal payment needs a positive gold price")
    two, three = Decimal("0.01"), Decimal("0.001")
    g = g.quantize(three, ROUND_HALF_UP)
    metal = (g * price).quantize(two, ROUND_HALF_UP)
    cash = cash.quantize(two, ROUND_HALF_UP)
    if metal + cash <= 0:
        raise ValueError("a payment must settle some grams or some money")
    return {
        "grams_21k": float(g),
        "metal_amount": float(metal),
        "money": float(cash),
        "amount": float(metal + cash),
    }


def acquisition_balance(grams_due: float, money_due: float, payments: list[dict]) -> dict:
    """What is still owed on an Acquisition Order.

    ``grams_due`` = the order's 21K-equivalent grams, ``money_due`` = making fee
    + stones (EGP); ``payments``: ``{grams_21k, money}``. Left amounts can go
    negative (paid ahead); ``settled`` is True once nothing is left within
    1 mg / 1 EGP.
    """
    three, two = Decimal("0.001"), Decimal("0.01")
    paid_g = sum((Decimal(str(p.get("grams_21k") or 0)) for p in payments), Decimal("0"))
    paid_m = sum((Decimal(str(p.get("money") or 0)) for p in payments), Decimal("0"))
    left_g = (Decimal(str(grams_due or 0)) - paid_g).quantize(three, ROUND_HALF_UP)
    left_m = (Decimal(str(money_due or 0)) - paid_m).quantize(two, ROUND_HALF_UP)
    return {
        "grams_paid": float(paid_g.quantize(three, ROUND_HALF_UP)),
        "money_paid": float(paid_m.quantize(two, ROUND_HALF_UP)),
        "grams_left": float(left_g),
        "money_left": float(left_m),
        "settled": left_g <= Decimal("0.001") and left_m <= Decimal("1"),
    }


def gold_price_from_metal_rate(rate: float) -> float:
    """EGP per gram from a metal currency rate (grams per EGP); 0 when unset."""
    r = Decimal(str(rate or 0))
    if r <= 0:
        return 0.0
    return float((Decimal("1") / r).quantize(Decimal("0.01"), ROUND_HALF_UP))


def allocate_amount(total: float, shares: dict) -> dict:
    """Split ``total`` (EGP) across keys in proportion to ``shares``, rounded to
    2 dp, the rounding remainder on the largest share so the parts add up
    exactly. Zero/negative shares get nothing; no positive share -> {}.
    """
    positive = {k: Decimal(str(v)) for k, v in shares.items() if Decimal(str(v or 0)) > 0}
    if not positive:
        return {}
    two = Decimal("0.01")
    amount = Decimal(str(total or 0)).quantize(two, ROUND_HALF_UP)
    weight = sum(positive.values(), Decimal("0"))
    out = {k: (amount * v / weight).quantize(two, ROUND_HALF_UP) for k, v in positive.items()}
    biggest = max(positive, key=lambda k: positive[k])
    out[biggest] += amount - sum(out.values(), Decimal("0"))
    return {k: float(v) for k, v in out.items()}


def next_session_number(names: list[str], branch: str) -> str:
    """Next POS shift name for a branch: "<branch>/NNNNN", counting per branch.

    Odoo numbers shifts from one counter shared by every register, so a new
    branch started at 00019. Only names "<branch>/<digits>" count.
    """
    prefix = branch + "/"
    numbers = [
        int(n[len(prefix) :])
        for n in names
        if n and n.startswith(prefix) and n[len(prefix) :].isdigit()
    ]
    return f"{prefix}{max(numbers, default=0) + 1:05d}"


# Badges (hr.employee.barcode) must be 1-18 letters/digits in Odoo. A badge
# that encodes anything else (a QR with a link, 2026-11-24) is stored as this
# key, and every place a badge is entered tries the raw text and its key.
# static/src/js/pos_discount_override.js computes the same key (badgeKey).
_BADGE_PLAIN = re.compile(r"[A-Za-z0-9]{1,18}")


def badge_key(raw: str | None) -> str:
    """The stored badge ID for a scanned badge text.

    Plain IDs are kept as they are. Anything else is normalised (trimmed,
    lower case, without scheme, "www." or trailing slashes) so the usual
    scanner variations of one link give one key, then hashed: "U" + the first
    17 hex digits of its SHA-1, upper case (18 characters).
    """
    text = (raw or "").strip()
    if _BADGE_PLAIN.fullmatch(text):
        return text
    norm = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text.lower())
    if norm.startswith("www."):
        norm = norm[4:]
    norm = norm.rstrip("/")
    if not norm:
        return ""
    return "U" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:17].upper()


def stock_count_channel(kind: str, record_id: int) -> str:
    """Bus channel name for live stock-count updates ('take' or 'count')."""
    if kind not in ("take", "count"):
        raise ValueError(f"Unknown stock count channel kind: {kind!r}")
    return f"jewellery_sc_{kind}_{int(record_id)}"


def stock_count_recalibrate_plan(
    live_stock: list[tuple[int, str]],
    open_lines: list[dict],
    open_counts: list[dict] | None = None,
    done_product_ids: set[int] | None = None,
) -> dict:
    """Compute the exact set-based diff to recalibrate an open stock take/count.

    ``live_stock``: ``[(product_id, PREFIX), ...]`` currently on hand in scope.
    ``open_lines``: ``[{id, count_id, prefix, product_id, status, reason}, ...]``
    in open (``in_progress``) mini counts.
    ``open_counts``: ``[{id, prefix}, ...]`` of all open mini counts (used to
    detect minis left completely empty after removals).
    ``done_product_ids``: product IDs already covered by approved (``done``) minis.

    Rules:
      - Lines whose product is no longer in ``live_stock`` are removed (whether
        scanned or unscanned), UNLESS status == 'unexpected' and reason !=
        'not in this count' (e.g. a sold/wrong-prefix piece kept for review).
      - ``unexpected`` lines with reason ``'not in this count'`` whose product IS
        now in ``live_stock`` with matching prefix are promoted to ``found``.
      - Products in ``live_stock`` not present in surviving open lines and not in
        ``done_product_ids`` are added as ``to_find`` under their prefix.
      - Open counts left with 0 lines are returned in ``empty_count_ids``.
    """
    live_map: dict[int, str] = {}
    for pid, pref in live_stock:
        if pid and pref:
            live_map[int(pid)] = pref.strip().upper()
    done_pids = set(done_product_ids or ())

    remove_line_ids: list[int] = []
    promote_line_ids: list[int] = []
    surviving_pids: set[int] = set()
    surviving_per_count: dict[int, int] = {int(c["id"]): 0 for c in (open_counts or [])}
    prefix_to_count: dict[str, int] = {
        (c.get("prefix") or "").strip().upper(): int(c["id"])
        for c in (open_counts or [])
        if c.get("prefix")
    }

    for line in open_lines:
        lid = int(line["id"])
        cid = int(line["count_id"])
        pid = int(line["product_id"])
        status = line.get("status") or ""
        reason = (line.get("reason") or "").strip()
        line_prefix = (line.get("prefix") or "").strip().upper()
        live_prefix = live_map.get(pid)

        if live_prefix is None:
            # No longer on hand in scope: remove (except deliberate extra notes like sold/wrong prefix)
            if status == "unexpected" and reason and reason != "not in this count":
                surviving_pids.add(pid)
                surviving_per_count[cid] = surviving_per_count.get(cid, 0) + 1
            else:
                remove_line_ids.append(lid)
            continue

        surviving_pids.add(pid)
        surviving_per_count[cid] = surviving_per_count.get(cid, 0) + 1
        if status == "unexpected" and reason == "not in this count" and live_prefix == line_prefix:
            promote_line_ids.append(lid)

    add_by_prefix: dict[str, list[int]] = {}
    for pid, pref in sorted(live_map.items()):
        if pid in surviving_pids or pid in done_pids:
            continue
        add_by_prefix.setdefault(pref, []).append(pid)
        if pref in prefix_to_count:
            cid = prefix_to_count[pref]
            surviving_per_count[cid] = surviving_per_count.get(cid, 0) + 1

    empty_count_ids = sorted(cid for cid, cnt in surviving_per_count.items() if cnt == 0)
    return {
        "remove_line_ids": remove_line_ids,
        "promote_line_ids": promote_line_ids,
        "add_by_prefix": add_by_prefix,
        "empty_count_ids": empty_count_ids,
    }


def format_serial_number(raw: str | None) -> str:
    """Normalise a POS/invoice item serial number (trim + collapse whitespace)."""
    return " ".join((raw or "").split())
