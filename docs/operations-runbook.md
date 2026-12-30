# Marjaan operations runbook

How day-to-day data fixes are done on the live system: who connects to what,
the step-by-step procedures, the rules the owner has set, and a log of every
request handled. Written 2026-11-06. Pair it with `CLAUDE.md` (architecture)
and `docs/handoff/HANDOFF.md` (session hand-offs).

---

## 1. The systems and how they connect

```
 Staff phones / PCs                    Owner / admin
 ┌──────────────────┐                  ┌──────────────────────┐
 │ Ops app (PWA)    │                  │ Odoo backend + POS   │
 │ register pieces, │                  │ odoo.marjaanjewellery│
 │ photos, requests │                  │ .com                 │
 └────────┬─────────┘                  └──────────┬───────────┘
          │ HTTPS                                 │
 ┌────────▼─────────────────┐   XML-RPC  ┌────────▼────────────────────┐
 │ marjaan-operations-server │ ─────────► │ Odoo 19 Enterprise (EC2)    │
 │ Node/Express on Vercel    │ ◄───────── │ DB `marjaan` (Postgres)     │
 │ serves web/dist (React)   │ sold sync  │ modules: jewellery_evaluator│
 └──┬───────────────┬────────┘            │  + inventory_management,    │
    │               │                     │  website, payment_kashier   │
 ┌──▼─────┐   ┌─────▼──────────────────┐  └─────────────────────────────┘
 │ Neon   │   │ S3 marjaan-products-   │
 │ Postgres│  │ photos  products/<SKU> │
 │ products│  │ .jpg                   │
 └────────┘   └────────────────────────┘
          ▲
          │ polls /api/print-queue, acks /api/print-ack
 ┌────────┴────────┐
 │ Label printer   │  prints every row with printed = false
 │ agent (shop PC) │
 └─────────────────┘
```

- **A piece exists in three places:** Neon `products` (the ops app's record),
  Odoo `product.template` (pricing, stock, sales), and its photo in S3
  `products/<SKU>.jpg`. Neon `odoo_id` links to the Odoo template id.
- **Ops → Odoo:** on registration `syncItemToOdoo` creates the template and
  `ensureStock` sets on-hand to 1 at the chosen warehouse (the only inventory
  write the sync ever makes). See CLAUDE.md "Inventory invariant".
- **Odoo → Ops:** Odoo pushes the sold state back (`sold`, `sold_at`, `sold_ref`).
- **Labels:** the print queue is simply Neon rows with `printed = false`; the
  ticket shows SKU, weight and stones, not the branch.

### Connection details (no secrets in this file)

| What | How |
|---|---|
| Odoo server | `ssh -i ~/Documents/Marjaan/marjaan-odoo-19.pem ubuntu@odoo.marjaanjewellery.com` |
| Odoo shell | `sudo -u odoo bash -c "/opt/odoo/ee-odoo-bin shell -c /etc/odoo.conf -d marjaan --no-http < script.py"` (script copied to `/opt/odoo/tmp/` first; the `odoo` user cannot read `/tmp` files of ubuntu reliably) |
| Odoo SQL | `sudo -u postgres psql marjaan` |
| Neon + S3 | credentials in `~/Projects/marjaan/marjaan-operations-server/.env` (`DATABASE_URL`, AWS keys); load with `process.loadEnvFile(...)` |
| Ops app deploy | push to `origin/main` of marjaan-operations-server = live on Vercel. Never `vercel deploy` by hand. |
| Odoo deploy | push to `main` here runs CI then `remote-deploy.sh`; manual fallback in CLAUDE.md |

Warehouses: **SM** Sway Mall (Vault CSH1), **IR** Ismail Ramzy (VIR), **BC** Black
Closet (VBC), **AS** Abbassi Sagha (VAS), **OW** Owners (no vault; holding stock).
Payment journals: **CSH1** Sway Mall Vault (cash), **IPAY** InstaPay (id 15), **CIB** bank.

---

## 2. Ground rules (owner decisions)

1. **Dry run first, always.** Every script rolls back unless `COMMIT=1`.
2. **Hard delete only after the owner names the SKU.** Never on suspicion.
3. **Sold pieces are not hard-deleted** with the normal procedure; their sale
   must be erased first (section 4.6) or the owner must decide.
4. **Never close Sway Mall/00018** (open since 16 Jul); the owner will split it.
5. **No taxes**, anywhere.
6. **Never `vercel deploy` by hand**; never paste credentials in chat.
7. **An empty mini count is deleted** (owner, 2026-11-06).
8. **The physical day book is the source of truth**; past sales are entered
   with their real date (backdated), not today's.
9. Restarting systems is pre-approved when a change needs it.
10. Commits carry no AI attribution lines.

---

## 3. Reusable scripts (`scripts/ops/`)

| Script | Does |
|---|---|
| `run_odoo.sh <script> KEY=VAL...` | copies a script to the server and runs it in the production Odoo shell |
| `hard_delete.py` (`SKUS=A,B`) | deletes pieces + stock history + count lines; deletes counts left empty; refuses pieces with any sale/purchase document |
| `backdated_sale.py` (`SALE=<base64 json>`) | manual invoice on the sale date, payments on the sale date, cash kept out of open shifts, count lines removed |
| `past_pos_sale.py` (`SALE=<base64 json>`) | past sale as a register order in the branch's open shift, dated on its real day; for bars/coins (stock may go negative); non-cash only |
| `set_bullion_count.py` (`COUNT=<base64 json>`) | overwrite one branch's bars/coins on-hand with a physical count; SKUs not counted become 0, sales after the count time are taken off, value change to Owners' Capital |
| `move_pieces.py` (`SKUS=… TO=SM [DROP_COUNT=1]`) | internal move to a warehouse's Stock location |
| `flip_transfer.py` (`PICKINGS=… [FIX=1 HOME_LOC=SM/Stock]`) | reverse a DONE transfer entered the wrong way round (picking, moves, lines, quants), then set each piece to 1 at its real location |
| `erase_pos_orders.py` (`REFS=262-2-000001,…`) | hard delete POS orders entered by mistake in an OPEN session: orders, lines, payments, payment entries, invoices, deliveries; stock put back |
| `reprice_pos_invoice.py` (`INVOICE= SKU= OLD= NEW= [PRINT=1]`) | change line prices on a paid POS invoice in an OPEN session: invoice, order lines/totals, payment and payment entry; PRINT=1 requeues the A5 |
| `split_invoice.py` (`INVOICE=MJ-… SKUS=…`) | move pieces off a posted, paid invoice onto their own invoice (same customer/date/price); the payment is split across both; stock untouched; works while the POS session is open |
| `remove_pos_line.py` (`INVOICE=MJ-… SKU=… [CANCEL=MJ-…]`) | take a piece rung up by mistake off an invoiced POS order in an OPEN session: line, payment, payment entry and delivery corrected; invoice re-reconciled |
| `employee_attribution.py` (data block from Neon) | archived Odoo user per employee + re-points piece/PO creation and edit history at them (4.11) |
| `neon.js delete\|sold\|warehouse\|reprint\|show` | the ops-app (Neon) and photo (S3) half of each procedure |
| `scripts/whatsapp/render_invoice_pdf.py` (`INV=MJ-…`), `send_document.py`, `set_profile_photo.py` | WhatsApp: render an invoice PDF on the box, send a file with a caption, set the profile photo. See [docs/whatsapp.md](whatsapp.md) |

`neon.js` needs `pg` and `@aws-sdk/client-s3`: `npm i pg @aws-sdk/client-s3` in a
scratch folder and run with `NODE_PATH=<that>/node_modules`.

---

## 4. Procedures

### 4.1 Hard delete a piece

Use when the owner says a piece never existed (duplicate registration, test, mistake).

```bash
scripts/ops/run_odoo.sh scripts/ops/hard_delete.py SKUS=GRF8-0124            # read the dry run
scripts/ops/run_odoo.sh scripts/ops/hard_delete.py SKUS=GRF8-0124 COMMIT=1
NODE_PATH=... node scripts/ops/neon.js delete GRF8-0124
```

- Odoo: stock move lines, moves and quants are deleted by SQL (Odoo refuses to
  unlink a product with done moves), then the template; count lines cascade.
- The nightly valuation closing books the stock drop to the karat's revaluation
  account (500151/2/3; diamonds/silver: `500102`); nothing else to post.
- If the piece was **scanned as found** in an old count, a label with that SKU
  may still be on a real piece: tell the owner (it happened with GEF8-0068,
  GEF8-0088, GRF8-0107, GRF8-0115).

### 4.2 Record a past sale (from the day book)

```bash
SALE=$(printf '%s' '{"date":"2026-06-26","customer":"Mohamed Adel Tawfik",
  "lines":[["GCF8-0024",17519],["GEF8-0036",4690]],
  "payments":[["IPAY",12209],["CSH1",10000]]}' | base64)
scripts/ops/run_odoo.sh scripts/ops/backdated_sale.py SALE=$SALE
scripts/ops/run_odoo.sh scripts/ops/backdated_sale.py SALE=$SALE COMMIT=1
NODE_PATH=... node scripts/ops/neon.js sold GCF8-0024 GEF8-0036
```

- One price for a group of pieces is **split by their list prices** (say so to the owner).
- Customer is found by exact name or created. Walk-in sales use **"Walk-In
  Customer"** (not "Walk-in Customer (Buy-back)", which is the buy-back vendor).
- Salesman without an Odoo user (e.g. Wael Samir, an `hr.employee`) goes in the
  invoice reference `Salesman: <name>`.
- Posting the invoice deducts on-hand automatically (`account_move._post`, the
  cashier-invoice path); COGS and making fee post by karat.
- **Why the create_date backdate:** the Vault sync attributes cash to the open
  POS shift by the move's `create_date`. Cash for a June sale entered today
  would otherwise inflate open shift 00018's expected cash.
- InstaPay payments leave the invoice "in payment" until the bank line is matched.
- Lines in **closed** counts are left as history; open counts lose the line.

### 4.3 Record a past purchase (loose / scrap gold)

Done once by hand (P00031, 5 g at 22,000 cash). Steps:
1. `product.template.create_purchase_receipt([{'sku': 'SCRAP-GOLD-18K', 'qty': grams,
   'price': per_gram}], warehouse_code='SM', origin='LOOSE-GOLD-<date>',
   vendor_ref='jewellery_evaluator.partner_bought_from_customer')`.
2. Backdate by SQL: `purchase_order.date_order/date_approve`, `stock_picking.date_done/scheduled_date`, `stock_move.date`, `stock_move_line.date`.
3. `po.action_create_invoice()`, set `invoice_date`/`date`, post; pay from CSH1 on the
   date via `account.payment.register`; backdate the payment move's `create_date`.
4. Move the scrap quant where it belongs (`move_pieces.py` does not cover scrap
   SKUs; use `stock.quant.move_quants`).

Scrap products are per karat (`SCRAP-GOLD-18K/21K/24K`, qty = grams). Pick the
karat from the owner; if not given, compare the per-gram price with that day's
21K price in `ir_logging` (gold cron messages) and say which was assumed.

### 4.4 Move pieces between branches / to OW

```bash
scripts/ops/run_odoo.sh scripts/ops/move_pieces.py SKUS=DS-0059,DS-0060 TO=SM COMMIT=1
NODE_PATH=... node scripts/ops/neon.js warehouse SM DS-0059 DS-0060
NODE_PATH=... node scripts/ops/neon.js reprint DS-0059 DS-0060     # only if labels are wanted again
```

An internal move has no accounting effect. Add `DROP_COUNT=1` when the piece
leaves the place an open count is checking.

### 4.5 Copy a piece under a new SKU

Used for GIF8-0011 (a second identical piercing of sold GIF8-0009):
1. Odoo: `src.copy({'name': NEW, 'default_code': NEW, 'barcode': NEW,
   'available_in_pos': True, 'is_storable': True})`, copy `stone_ids` if any,
   then `new.init_jewellery_stock('<WH>', 1)`.
2. S3: copy `products/<SRC>.jpg` to `products/<NEW>.jpg`.
3. Neon: `INSERT ... SELECT` from the source row with the new sku, `odoo_id`,
   warehouse, `printed=false`, `sold=false`, `stocked=true`.
4. The gold cron reprices it within a minute.

Next free SKU = highest existing number for the prefix + 1 (check both Neon and Odoo).

### 4.6 Erase a recorded sale (sale was a mistake)

Not scripted; it touches posted accounting. Pattern used for MJ-1305, MJ-1479
(open session) and MJ-1105 (closed session):
- unreconcile; delete the POS order's picking moves, payments, lines and order
  by SQL; `button_draft` + unlink the invoice and payment entries;
- `init_jewellery_stock(wh, 1)` to put the piece back; count line to found; Neon `sold=false`;
- for a **closed** session also fix the session closing entry and the CSH1
  statement lines (`check_move_validity=False`, `skip_account_move_synchronization=True`)
  and re-reconcile.

### 4.7 Stock-count fixes

- **"Remove from the count as if never scanned":** delete the extra lines, set
  expected lines back to `to_find`.
- **Empty mini count:** delete it (rule 7); then `take._check_done()`.
- Counts read **Found / Missing / Total**; an extra scan counts as Found.
- Full count ST/0004 closes itself when its last mini count is approved.

### 4.8 Find duplicate registrations

1. **Identical photo bytes:** list S3 objects, group by ETag + size. Strongest signal.
2. **Same specs:** group Neon rows by type, category, karat, weight, net gold, stones.
   Plain gold at common weights collides a lot, so this alone proves nothing.
3. **Photo look-alike:** 8x8 difference hash of each photo inside a spec group
   (sharp). Too coarse alone: real twins and same-design pieces score alike.
4. **Count evidence:** a piece Missing while its twin was **sold** is the classic
   duplicate (the sale took the real piece, the double stayed in stock).
5. Check Odoo history before calling it a phantom: GBF8-0130 looked like a
   double of sold GBF8-0131 but was itself sold (MJ-1067) and returned
   (RINV/2026/00003), so it is a real piece.
6. Build a side-by-side photo sheet and let the owner decide.

### 4.9 Ops app front-end change

`web/dist` is **committed** and served as-is; Vercel does not build it.
Edit `web/src`, then `cd web && npm ci && npm run build`, check with
`grep -l "<new text>" web/dist/assets/*.js`, commit `web/dist` with the change,
push to `main`. (Cushion and the Restart button sat unshipped for two days
because this step was missed; fixed in ops `8f37c0b`.)

### 4.10 Adding a diamond shape

Odoo: `STONE_SHAPE_SELECTION` (jewellery_stone.py) + `STONE_SHAPE_CODES`
(utils.py) + `tests/test_invoice_format.py`; non-Round shapes use the fancy Rap
grid automatically. Ops: `server.js` shape list, `web/src/features/register/types.ts`
`SHAPE_OPTIONS`, the scripts' shape lists, then rebuild `web/dist` (4.9).

### 4.11 Who created / edited a piece (employee attribution)

The ops app syncs to Odoo as ONE user (id 2), so Odoo used to show that user as the
creator of every piece and buy-back PO. Every employee now has an **archived** Odoo
user (cannot log in, takes no seat; login `first.last@marjaanjewellery.com`, its own
archived contact, so the employee's work contact stays active). `hr.employee.user_id`
was set by SQL so hr does not swap the work contact/photo. Archived users do not
change the POS: orders keep the session user, manager rights come from the
register's advanced-employee list.

`employee_attribution.py` takes the truth from Neon: `products.registered_by`
→ creator, approved `edit` change_requests → editor (the requester). It sets
`create_uid` on product.template/product.product/jewellery.stone, the "created"
chatter note + creation-sync tracking (≤10 min), buy-back POs (origin = SKU:
create/write uid + Buyer + chatter), and tracking within 5 min of an edit approval
+ `write_uid`. Bulk re-syncs (13/15/25 Jun) stay on the sync user. Ops username →
employee map is `OPS_TO_EMP` in the script; add new staff there. Re-runnable
(only touches rows still on the sync user). Regenerate the data block: dump
`{reg: {sku: registered_by}, edits: [[sku, requested_by, decided_at]]}` from Neon
and substitute `__ATTRIB__`. Pieces registered after a run show the sync user
again until the next run (or until the sync passes the registrant).

**Live attribution (since 2026-11-08, Odoo `product_template_actor.py` + ops 11578d1):**
the ops server passes `context={'jewellery_actor': <ops login>}` on every Odoo call
it makes for a person: the registrant on create (+ stock init / buy-back PO), the
requester on an approved edit, the uploader on a photo change. Odoo maps the login
through `res.users.jewellery_ops_login` (shown on the user form under the phone)
and, just before that call commits, re-stamps only the rows/chatter stamped with
the sync user in THAT transaction. Reconcile and admin re-syncs pass no actor.
Unknown login = no-op. **New staff:** create the Odoo user (archive it), put their
ops username in "Operations app login"; nothing else. Users are ids 19–29
(employees 3–13); user 2 = mohamed-a-abdallah.

---

## 5. Request log (2026-11-04 to 2026-11-06)

| Request | Result |
|---|---|
| Add Cushion diamond shape | Odoo d263655 (fancy grid, invoice code C); ops e2c552d, live only after dist rebuild 8f37c0b |
| Restart button in ops header | ops 34d9cd3, live with 8f37c0b |
| Stock counts: precise Found / Missing, extras count as found, weight matrix, one vocabulary | 05421c3 |
| Remove the Scan-together banner, refine count forms | d4ddadb (one summary block) |
| Hard delete DS-0054, DS-0055, DS-0056 | done, removed from SC/0023 |
| Erase sales MJ-1305, MJ-1479 | pieces back on hand at SM, lines found |
| 19 SKUs "added by mistake" to counts | 13 extra lines deleted, 3 reset to missing |
| Hard delete 16 pieces (GBF8/GNF8/GRF8 list) | done; GBF8-0001 kept (sold, INV/2026/00017) |
| GEF8-0001: erase sale, move to OW, off count | MJ-1105 erased in closed session 00016 |
| What is IR up to | 290 pieces, ~33/hr as a team |
| Sell DS-0012 31 Aug, 45,000 InstaPay, عماد الشريف | MJ-1569; below cost 52,200, owner confirmed |
| Hard delete GBL8-0003 | done |
| Hard delete GEF8-0071, GEF8-0068, GEF8-0070 (duplicates of 0067/0070) | done; dup scan run, sheet `SUSPECTED_DUPLICATES_2.jpg` |
| Sale 26 Jun, 4 pieces, Mohamed Adel Tawfik, 28,700 IPAY + 27,000 cash | MJ-1570 |
| Sale 26 Jun, 3 pieces, walk-in, 58,500 cash | MJ-1572 |
| Purchase 26 Jun, 5 g loose gold, 22,000 cash, to OW | P00031, SCRAP-GOLD-18K (karat assumed) |
| Walk-in purchases not counted → OW | 20 pieces moved SM → OW |
| Delete empty mini counts | SC/0025, 0027, 0030, 0032, 0033 (later 0035, 0038) |
| Hard delete GRL8-0006, GDL8-0002, GNL8-0003, GRF8-0084, GRF8-0087, GRF8-0124, GNF8-0122, GNF8-0125, GRF8-0107, GRF8-0126, GRF8-0115, GNF8-0078, GCF8-0014, GEF8-0088 | done |
| Sale 6 Jul GRF8-0094, sara elmkawy, 25,400 cash, salesman Wael Samir | MJ-1573 |
| One more GIF8-0009 under a new code, to OW | GIF8-0011 (Odoo 3120) |
| Cushion missing in ops app | dist rebuilt, 8f37c0b |
| Add Triangle diamond shape (2026-11-07) | Odoo caa688b (fancy grid, invoice code T); ops cd76baa (lists + dist rebuilt) |
| Archived Odoo account per employee; history points at them (2026-11-08) | users 19–29; 2,142 pieces (+7 on re-run), 199 stones, 2,146 creation notes, 21 buy-back POs (+42 notes), 15 edited pieces re-attributed |
| Sync sends the real creator from now on | Odoo 61251ad + ops 11578d1; ziad-zaza = Ziad Mohamed |
| ahmed-tarek pieces registered at IR by mistake → SM, reprint | DS-0059 … DS-0065 moved; already printed since |
| Hard delete GEF8-0034; copy sold GEF8-0139 at 1.06 g to OW (2026-11-08) | GEF8-0034 gone (off SC/0011, SC/0031); GEF8-0228 (Odoo 3578) in OW/Stock, 6,600, label queued |
| Hard delete GBF8-0095, GBF8-0082, GBF8-0002 (2026-11-08) | done; were missing in SC/0024 |
| Sale 26 Jun GCF8-0005/0008/0011, حنان العناني, 45,500 IPAY | MJ-1581 (split by list price 15,073 / 15,495 / 14,932); off SC/0026 |
| Hard delete GNF8-0052 (2026-11-08) | done; was missing in SC/0034 |
| Hard delete GBF8-0114 (2026-11-08) | done; was missing in SC/0024 |
| Add Baguette diamond shape (2026-11-10) | Odoo 6dd61ba (fancy grid, invoice code B); ops 557eaf2 (lists + dist rebuilt) |
| WhatsApp production (2026-11-15) | +20 10 1148 0480 live on the Cloud API (Marjaan portfolio, app "Marjaan Messaging" published), logo set, test reply and invoice MJ-1617 sent to the owner's phone. Everything is in [docs/whatsapp.md](whatsapp.md) |
| SM/INT/00020 is SM→OW, SM/INT/00021 is OW→SM (2026-11-14); all 46 pieces are in SM | both flipped (`flip_transfer.py`); 00017/00018 (9 Nov) had also been entered OW→SM for pieces already in SM, so on-hand read SM 3 / OW −2; now every piece is 1 in SM (GRF8-0143 sold); DNL8-0032 and DNL8-0033 set by adjustment; draft 00019 left as is |
| Recheck against full count ST/0005 (SM, from 13 Nov) | 41 of the 46 scanned found in SM; GCF8-0117 (SC/0048) and GRF8-0057/0139/0142 (SC/0054) not scanned yet; sold GRF8-0143 removed from SC/0054 (listed only because of the wrong-way transfers) |
| MJ-1617: GDF8-0003 to its own invoice (2026-11-15) | MJ-1617 now GNF8-0174 + GBF8-0350 = 108,400; MJ-1618 GDF8-0003 = 13,500, same customer (ريهام شريف); the one InstaPay payment (121,900) covers both; POS order Sway Mall-000031 unchanged |
| Center Stone pricing: raw Rap less 10/20/40 % by size, 50 % cashier floor (2026-11-15) | b9d0ee5; 62 DS repriced 6,504,150 -> 4,877,050 EGP (-25 %); DS-0042 1,812,250 -> 1,087,350; cost follows (owner chose), nightly close books the drop to 500102 |
| Center Stone cashier limit 30 % (floor 70 %) instead of 50 % (2026-11-15) | constant CENTER_STONE_MIN_SALE_PCT 0.7; all 62 floors rewritten (DS-0042 floor 761,145) |
| Correction (same evening): Sway had already rung GDF8-0003 again as Sway Mall-000224 / MJ-1619 for نهال توفيق (13,500 InstaPay). Owner: InstaPay received was 108,400 (ريهام) + 13,500 (نهال) | GDF8-0003 removed from order 000031 (now 108,400 InstaPay, matches MJ-1617), its first delivery undone (on hand 0, sold once), MJ-1618 cancelled (cannot be deleted, MJ-1619 follows it) |
| POS Transfer helper (2026-11-16): send/receive with owners (OW/*), branches, On Memo (name required); scan with photo; confirm weights | Odoo 46e3a46, ops 7c15cfa (`/api/odoo/warehouse`); record = picking tab "Register Transfer" + chatter table; tested end to end on a restored copy (SM/INT/00022 there, not on prod) |
| Hard delete SM/INT/00022 + 00023 (test transfers, out to OW/Anas and back) and the 0 EGP test sales 2622-1-000228/229/230 (GBAR-BTC-0001, invoices MJ-1623/1624/1625) (2026-11-17) | transfers net zero, the 4 pieces stay in SM; orders, deliveries and invoices removed by SQL (GBAR not stock-tracked); register transfers now show "by <cashier>" in Source and the cashier's user as Responsible |
| Hard delete SM/INT/00024 + 00025 (test: GNF8-0038 out to OW/Anas and back, by Ahmed Tarek) (2026-11-17) | net zero, GNF8-0038 stays in SM |
| Reset sequences after the test deletions (2026-11-17) | SM/INT next = 00022; Sway Mall order_seq_id next = 626; invoices need nothing (Odoo continues from the last posted number, MJ-1622 -> MJ-1623). The receipt number "Sway Mall - 000228" is kept in the TILL's browser (localStorage key `<access_token>-unique_device_identifier`, `next_number`), so it is reset on the till itself |
| Hard delete GBL8-0047 (2026-11-18) | done; 1.47 g, SM, registered the same evening, unsold, in no count |
| Hard delete IR sales 262-2-000001/2/3 with their invoices (2026-11-18) | erased (`erase_pos_orders.py`): two 0 EGP GBAR-BTC-0001 tests (MJ-1624, MJ-1627) and 33,450 to Ahmed Fathy (GCL8-0029 + SB-SAM-250G, 23,450 cash + 10,000 InstaPay, MJ-1626, POSS/2026/11/0082-0083); GCL8-0029 back to 1 in IR/Stock and unsold in the ops app, SB-SAM-250G -1 -> 0; IR PoS delivery prefix SWAY/POS/ renamed IR/POS/ |
| MJ-1651 5 g bars 33,100 -> 33,230; MJ-1652 one 2 g coin 11,750 -> 11,770 (2026-11-19) | MJ-1651 504,230 -> 505,140 (7 lines, cash IR); MJ-1652 23,520 -> 23,540 (InstaPay); orders, payments, entries updated; A5 reprints queued at IR (jobs 44, 45) |
| MJ-1651 10.35 g bar 68,500 -> 68,785 (2026-11-19) | 505,140 -> 505,425 (cash IR); A5 reprinted at IR |
| Website: studio photos only (2026-11-23) | edec457; 118 photos from 5 sheets of Marjaan Shopify Products.xlsx (New, Old, MARJAAN 11-2025, MARJAAN BILLBOARDS, 2026) attached to 115 pieces as shop photos; shop now 112 live (was ~2,036 with ops snapshots); add more: shop_photos_prepare.py + import_shop_photos.py |
| Website live on marjaanjewellery.com (2026-11-24) | Cloudflare: apex A 23.227.38.32 (Shopify, proxied) -> 44.207.94.139 DNS only; www CNAME shops.myshopify.com -> marjaanjewellery.com; Zoho MX/TXT untouched. nginx serves odoo./apex/www (one cert, certbot --expand), old Shopify /products /collections -> 301 /shop. Odoo website domain https://marjaanjewellery.com (www redirects), robots opened. Rollback = restore the two old DNS values. |
| Ismail Ramzy as a website pickup branch (2026-11-24) | IR warehouse added to the "Pick up in store" carrier; its contact set to 27 Ismail Ramzy St., Heliopolis (geolocated 30.0985, 31.3258) |
| Website polish + capacity (2026-11-24) | Lucide thin-line icons for FA/OI glyphs (scripts/website/build_icons.py); self-hosted fonts (Archivo baked at wdth 125 = Nimbus Sans Extended stand-in, aliased as 'Geist'/'Nimbus Sans Extd'; Cormorant Garamond), Google Fonts removed from the head; shop photos re-encoded (17.4 -> 9.3 MB) and resized copies at q80 (1024 tile 73 -> 41 kB); add to cart goes to cart; Egypt zip optional; no company/VAT, no Quick reorder; studio thumbnails in cart. Capacity (t3.small, 3 workers): shop 4.5 req/s, product 6.4 req/s, ~80 concurrent visitors sustained / ~150 peak. Test cart S00008 cancelled, test contact archived. |
| Visual audit desktop + mobile (2026-11-24) | Fixed: contact page Odoo demo block -> real branches/phone/WhatsApp/email; product page "30-day money-back / 2-3 days" -> 14-day returns + free delivery/pickup; mobile hero buttons stacked; slimmer mobile cookie bar. Open: gevent (websocket) worker hits its 768 MB limit and restarts; twin rings titled "Ring A/B"; footer has no address/phone; Pay on site icon purple. |
| Footer, similar pieces, Pay on site icon (2026-11-24) | The site footer was empty (designer's footer lived inside the homepage only, and their head CSS hides footer#bottom): new site-wide footer `footer_marjaan` with both branches, phone, WhatsApp, email, shop links; newsletter form replaced by a WhatsApp prompt (it posted to mass_mailing, not installed); social icons show only for profiles set in Website settings (none set). Product page ends with "You may also like" (8 pieces, `rank_similar`: shared categories, type, nearest price; 2 per row on phones). Pay on site icon recoloured navy + gold (`data/payment_method.xml`). |
| POS shifts split per day (2026-11-24) | Backup `/var/backups/marjaan/keep/pre-split-all-20261124-1113.dump`. `split_pos_session.py` with every day at counted 0/0 (owner gives real balances later): Sway Mall/00018 (open since 16 Jul, 523 orders) -> 118 closed day shifts 00018-00135, new open shift 00136; Ismail Ramzy/00020 -> 5 day shifts 00020-00024, open 00025. Counted 0 = all cash booked as Cash Difference Loss until balances arrive (Vault 105001 -607,725). Dry runs burn the shared `pos.session` sequence, so names were renumbered and the sequence reset to 137. A first commit hit a serialization failure (live POS) and rolled back; the retry went through. |
| SM shifts split again (2026-12-05) | Backup `/var/backups/marjaan/keep/pre-split-sm-20261205-1521.dump`. Sway Mall/00136 (24 Nov - 4 Dec, 59 orders) -> 11 closed day shifts 00136-00146 at counted 0/0, open shift 00147 (today's order). Renumbered after the commit (the dry run burns the shared sequence). IR not touched. |
| IR full count ST/0006 reset by mistake, restored (2026-12-08) | A "restart" request was run as reset + start, wiping the 25 minis (1,287 lines, 1,124 scanned). Restored from `/var/backups/marjaan/db/marjaan-20261208-012328.dump`: the three `jewellery_stock_*` tables restored into scratch DB recover_sc, take 10's counts + lines re-inserted with their original ids in one transaction (the fresh minis deleted first). No scans after 6 Dec 15:25 UTC existed, so nothing was lost. Rule: never reset a count with scans without asking. |
| IR full count ST/0006 refreshed (2026-12-08) | "Restart a count" = bring it to today's stock, keep scans: `scripts/ops/refresh_stock_take.py TAKE=10`. +3 new GEF8 pieces, -30 unscanned and -32 scanned lines of pieces that left IR. Now 25 minis, 1,228 lines, 1,092 scanned. Backup of the three tables first: `/var/backups/marjaan/keep/st0006-before-refresh-20261208.dump`. |
| SM full count ST/0008 refreshed (2026-12-08) | `refresh_stock_take.py TAKE=12`: +33 new pieces, -32 that left SM (none scanned yet). Now 16 minis, 775 lines. Backup `/var/backups/marjaan/keep/st0008-before-refresh-20261208.dump`. |
| Hard delete GRF8-0183 (2026-12-08) | done (Odoo, ops app, S3 photo). Was on hand at IR, Missing in SC/0077 (ST/0006), never scanned. ST/0006 re-checked against stock: nothing else to change (1,227 lines, 1,100 scanned). |
| Hard delete GNF8-0233 (2026-12-08) | done (Odoo, ops app, S3 photo). On hand at IR, Missing in SC/0071 (ST/0006), never scanned. ST/0006 re-checked: 1,226 lines, 1,103 scanned. |
| Hard delete GBL4-0002, GBL4-0001 (2026-12-08) | done (Odoo, ops app, S3). Both on hand at IR, unscanned, the only pieces of mini SC/0063, which was deleted (empty). ST/0006: 24 minis, 1,224 lines. |
| POS sale for سارة سيد at IR (2026-12-08) | Created from the backend in session Ismail Ramzy/00007, cashier Ahmed Fathy: GBL8-0036 56,475 + GBL8-0034 57,025 (113,500 split by list price), InstaPay, invoice MJ-1835 paid, delivery IR/POS/00073, A5 queued at IR (job 250). Receipt 260-2-000001 (backend series; till devices use 263-/264-). Ops app marked sold. |
| MJ-1835 backdated to 18 Nov (2026-12-08) | Owner: sale date 18 Nov 2026. By SQL (posted, so no ORM): invoice MJ-1835 date/invoice_date/due + line dates, payment entry POSS/2026/12/0069 date (name keeps /12/), partial reconcile max_date, pos.order date_order + pos.payment date (12:00 Cairo), delivery IR/POS/00073 date_done + move/move-line dates. Order stays in open session Ismail Ramzy/00007 (InstaPay, no Vault cash, so no shift effect). COGS unchanged (cost at 8 Dec metal price). |
| Hard delete GBF8-0365 (2026-12-08) | done (Odoo, ops app, S3). Was in abandoned website cart S00021 (draft, public user): cart line removed first (it blocked the delete). On hand at IR and SCANNED as found in SC/0061, so a label with this SKU may be on a real piece: owner told. ST/0006 refreshed. |
| Move GBF8-0191 to IR + reprint (2026-12-08) | Odoo already had it in IR/Stock (SM/INT/00009, 2 Aug); the ops app still said SM: warehouse set to IR, label queued. Still Missing in SC/0061 (ST/0006). |
| Hard delete 13 pieces (2026-12-08) | GNF8-0245, GNF8-0199 deleted (Odoo, ops app, S3; both IR, unscanned, SC/0071). The other 11 (GRF8-0154, GNF8-0033, GNF8-0018, GNF8-0268, GNF8-0243, GNF8-0191, GNF8-0242, GBF8-0370, GBF8-0457, GBF8-0369, GBF8-0368) exist in neither Odoo (incl. archived) nor Neon: nothing to delete. ST/0006: 1,220 lines, 1,179 scanned. |
| 9 past IR POS sales (Nov 2026, 2026-12-09) | Created from backend in open session Ismail Ramzy/00007 (receipts 260-2-000002..000010, deliveries IR/POS/00085..00093, no A5 print), all InstaPay (no Vault cash impact), backdated by SQL to real dates (5–19 Nov, 12:00 Cairo): MJ-1842 (5 Nov, Ahmed Fathy, محمد اسامه 01114041252, GBF8-0388 67,887 + GBF8-0458 63,825 + GRF8-0152 25,388 = 157,100), MJ-1843 (8 Nov, Mohamed Ashraf, Walk-In, GBF8-0433 14,000), MJ-1844 (8 Nov, Mohamed Ashraf, Walk-In, GPL8-0009 12,800), MJ-1845 (10 Nov, Mohamed Ashraf, Walk-In, GNL8-0011 57,500), MJ-1846 (14 Nov, Ahmed Fathy, محمد اسامه, GBF8-0416 16,500), MJ-1847 (18 Nov, Ahmed Fathy, زياد محمد, GRL8-0090 7,266 + GRL8-0013 7,757 + GRL8-0077 5,400 + GRL8-0099 6,627 = 27,050), MJ-1848 (18 Nov, Ahmed Fathy, Walk-In, GRL8-0054 25,750, override), MJ-1849 (18 Nov, Ahmed Fathy, Walk-In, GRL8-0062 16,900, override), MJ-1850 (19 Nov, Ahmed Fathy, محمود حامد, GCF8-0074 41,500, override). Total 369,100 EGP across 14 SKUs; all 14 marked sold in Neon and removed from ST/0006 (now 1,178/1,206, 28 missing, 98.580 g). Note: GRL8-0013 had been scanned found in SC/0079 on 30 Nov — verify no physical piece still carries that tag. |
| POS shifts split per day — IR + SM (2026-12-11) | Backup `/var/backups/marjaan/keep/pre-split-all-20261211-1228.dump` (18,312 TOC entries). Aligned 10 backdated Nov POSS payment moves (`POSS/2026/12/0069`, `0076..0084`) to `POSS/2026/11/0285..0294`. Split at 0/0 counted cash (Pulse suppressed): **Ismail Ramzy/00007** (61 orders: 6 backdated Nov 5–19 InstaPay days + 16 operating days Nov 24–Dec 10) → 22 closed shifts `00007–00028` (`POSS/2026/11/0295..0307`, `POSS/2026/12/0092..0100`), open shift now **`Ismail Ramzy/00029`** (0 orders, start 11 Dec 00:00 Cairo); **Sway Mall/00147** (19 orders, Dec 5–10) → 6 closed shifts `00147–00152` (`POSS/2026/12/0101..0106`), open shift now **`Sway Mall/00153`** (0 orders, start 11 Dec 00:00 Cairo). Open POS receivable lines: 0 (`0.00`). Vault GLs unchanged (`VIR 105010 = 0.00`, `CSH1 105001 = -607,725.00`). |
| Pearl stones released (2026-12-11) | Odoo f6e21da (stone_kind/weight_g/pearl_color, loose_pearl type, pearl_weight_g + stones_weight_g; tested on a restored copy: 1,176 stones stayed diamond, diamond prices/weights unchanged) then ops dff783d (Diamond/Pearl switch per stone line, Loose Pearl category PS-NNNN, labels print `n PRL x.xg`). Pearls priced 0; loose pearl list price 0, no till floor, not on the website. |
| Hard delete 28 pieces (GBF8/GEF8/GCF8/GRF8/GDF8/GPF8/GNF8 list, 2026-11-24) | 27 done (Odoo + Neon + S3); **GCF8-0012 kept**: sold 18 Oct (Sway Mall - 000128, MJ-1486, 19,650), owner to decide. 16 SM pieces had been scanned as found in old counts: check no label with those SKUs is on a real piece |
| Finish ST/0004: the 10 undecided as lost, approve by Mohamed A. Abdallah (2026-11-24) | done with `scripts/ops/finish_stock_take.py`; SC/0024/0026/0031/0034 approved, ST/0004 16/16. Approver = the admin login's employee (id 1), renamed from "Marjaan Jewellery". Totals: 11 lost (46.45 g, 223,005 to 400071), 15 sold without invoice (80.88 g, 360,473 to 400213), 11 to another location |
| CRM clean-up (2026-11-26): merge duplicate contacts, names in Arabic, numbers as 010 | 55 groups merged (68 duplicates gone, sales/invoices moved, Odoo merge wizard in batches of 3), 78 Latin names written in Arabic (hand-checked), 9 numbers fixed; 52 numbers shared by different names (families) and 18 invalid numbers left; plan sheet CRM_CLEANUP_PLAN.xlsx (not in git); matching in scripts/ops/crm/; new/edited contacts now save Egyptian numbers as 010 automatically (utils.local_eg_phone) |
| Print MJ-1710/1711/1712 at the IR A5 printer, not SM (2026-12-22) | Sway Mall orders, so the till button would send them to SM; rendered in the Odoo shell and posted to the ops `/invoice-print` queue with `warehouse: IR`. Jobs 323-325, acknowledged by the IR client within 5 s |
| Merge the owner's two contacts (2026-12-23) | `res.partner` 95 (blank duplicate, no documents) merged into 6 with Odoo's merge wizard; 6 keeps its phone and all 5 entries |
| Past sale 16 Dec 2026, Sway Mall (2026-12-23) | 8 x GB-BTC-10G at 67,100 = 536,800, partner 127, Wael Samir, InstaPay: MJ-1917, order Sway Mall - 000002 (id 1154) in open shift Sway Mall/00153, payment POSS/2026/12/0170, delivery WH/POS/00822, all dated 16 Dec with `past_pos_sale.py`. SM on-hand -8 (settled nightly); COGS at 23 Dec metal price. A5 job 337 at SM |
| Physical count of SM bars/coins, 23 Dec 2026 20:08, overwrite all (2026-12-24) | `set_bullion_count.py`: 82 pieces on hand at SM/Stock (counted 83, less GC-BTC-2G sold on MJ-1916 at 20:23), old minus stock (10G -8, 20G -5, 1G -1) replaced. STJ/2026/12/0030: 3,526,553.57 Dr 132111/132112, Cr 300001. New SKU GB-ANDRIA-5G (id 11454, copy of GB-SUISSE-5G); GC-BTC-2G/4G/8G switched to stock-tracked. IR not touched. Seen: nightly cost job last ran 21 Dec, missed 22 and 23 Dec, cause not found |
| Correct the customer on MJ-1910 and reprint (2026-12-25) | contact 851 (only used by MJ-1910) renamed to Habiba ali with the new phone, old values in its chatter. The stored invoice PDF (attachment 20682) was detached from `invoice_pdf_report_file` and kept, otherwise a reprint reuses the old name. A5 job 341 printed at SM |
| Hard delete DRL8-0335, DBL8-0057, DBL8-0008, DRL8-0079, DRL8-0089, DRL8-0103, DRL8-0085 (2026-12-30) | done (Odoo, ops app, S3). All on hand at SM, no sales or purchases; list 691,250, cost 392,280. DRL8-0335 had been scanned as found in ST/0009 (SC/0174, 26 Dec), so its label is probably on a real ring: owner told before confirming. The other six were last scanned 13-14 Nov (ST/0005). Lines also removed from ST/0004, ST/0005, ST/0008, ST/0009 |
| Reprice GNF8-0205 on MJ-1938, 9,950 to 9,650 (2026-12-30) | done with `reprice_pos_invoice.py`: invoice, order Ismail Ramzy - 000061, cash payment POSS/2026/12/0193 all 9,650, still paid. IR expected cash in open shift Ismail Ramzy/00029 drops by 300. Not reprinted |

## 6. Open items

- **Scrap karat** for P00031: booked 18K (4,400/g vs 21K 5,745/g that day); owner to confirm.
- **Labels possibly on the shelf** for deleted or sold SKUs that had been scanned
  as found: GEF8-0067, GEF8-0068, GEF8-0088, GRF8-0107, GRF8-0115.
- **GBF8-0001** (sold, INV/2026/00017): owner to decide.
- **GBF8-0113**: missing in SC/0024, photo does not match GBF8-0105; likely lost, not a duplicate.
- **IR count** not started; same-design pairs there (e.g. GRL8-0113/0115) settle at count time.
- Remind the owner about the "Moved in" counter on the scan screen.
- `correcting_entries.py` re-runs would now see the added/erased sales; review before running.
