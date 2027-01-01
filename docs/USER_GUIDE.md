# Kwargana Biz Enterprise — Plain-Language User Guide

## Part 1: Guide for the Owner & Managers

### 1. Signing In & Two-Factor Security (Owner)
1. Open the **Admin** link and sign in with your email and password.
2. Go to **Settings & 2FA** → click **Set Up Authenticator App (2FA)**.
3. Scan the QR code with Google Authenticator or Authy and enter the 6-digit code.
4. **Write down or safely save your recovery codes** — they are shown only once and let you regain access if you lose your phone.

### 2. Switching Between All Businesses & One Business
- Use the **Business Unit Switcher** dropdown in the top-right bar on any page.
- Select **All businesses** to view combined totals across Paint Shop, Poultry, Crop Farm, and any future unit.
- Select a single unit (e.g., **Paint Shop**) to filter the Dashboard, Catalog, Inventory, Orders, Expenses, and Reports to that unit alone.

### 3. Adding a New Business Unit (No Developer Needed)
1. Go to **Settings & 2FA**.
2. Under **Add New Business Unit**, enter the name (e.g., *Fish Farm*), a short receipt prefix (e.g., *FSH*), choose whether it sells online, and optionally switch on Poultry or Crops tracking.
3. Click **Add Business Unit**. It immediately appears in the unit switcher, catalog, POS, and reports.

### 4. Adding Products, Receiving Stock & Reconciling Inventory
- **Catalog & CSV**: Create categories, products, and container/pack sizes (e.g., `1L`, `4L`, `20L`, `1 Crate`). Set buying cost, retail price, wholesale price, minimum wholesale quantity, and low-stock alert level. Use **CSV Preview & Import** to bulk-upload safely with row-by-row error checks.
- **Purchasing**: Record a supplier purchase and click **Receive**. Stock increases automatically and weighted average cost updates — **do not also log stock purchases as Expenses** (doing so would double-count costs).
- **Inventory & Ledger**: See **On Hand**, **Reserved** (held for unconfirmed website orders), and **Available** quantities. Use **Run Reconciliation Check** anytime to verify `On Hand == sum of all stock movements`. Acknowledge low-stock alerts and resolve any offline POS oversell conflicts here.

### 5. Managing Website Orders (Kanban Board)
1. Open **Orders (Kanban)**. New website orders appear in **New** with stock automatically reserved.
2. When the customer messages on WhatsApp, verify delivery fee (edit if "To be confirmed"), record payment (**Cash**, **Bank transfer**, or **Card terminal**), and move the order through **Confirmed → Packed → Out for delivery → Delivered** (drag the card or use the keyboard **Move to...** dropdown).
3. Stock is deducted permanently when moved to **Packed**. Unconfirmed orders automatically release reserved stock after 24 hours (configurable in Settings).
4. **Refunds**: Never delete a sale. Click **Refund** on the order and explicitly choose for each line whether the item is returned to sellable stock.

### 6. Poultry & Crop Farm Tracking
- **Poultry**: Create a flock batch and enter daily deaths, feed used (automatically deducts feed stock), good eggs collected (automatically adds to egg stock), broken eggs, and medication notes.
- **Crop Farm**: Create fields and planting cycles, log inputs used (deducts input stock), labour/direct costs, and harvests (adds net saleable produce to stock).

### 7. Expenses, Dashboard & Daily PDF Reports
- **Expenses**: Log operating overheads (rent, generator fuel, utilities, admin salaries) with optional receipt photos.
- **Dashboard & Reports**: Filter by Today, Week, Month, Year, or Custom dates and export any report to **CSV** or **PDF**.
- **Daily PDF Report**: Generated automatically every evening at **21:00 WAT** and emailed to your configured recipients. Download past reports, resend an email, or click **Regenerate** if a late offline POS sale synced after cut-off.

### 8. Managing Staff & Cashier Discount Limits
- Go to **Staff & Customers** to add Managers, Cashiers, or Farm Staff, assign them to specific business units, and set each cashier's maximum allowed discount percentage.
- Cashiers and Farm Staff can never view buying costs, profit margins, or units they are not assigned to.

---

## Part 2: Guide for Cashiers (Counter POS & Offline Mode)

### 1. Starting Your Shift (Requires Internet Once)
1. Sign in to Admin on your tablet, phone, or shop computer and tap **Open POS** (or install it to your home screen as an app).
2. Confirm the top bar shows **Online** — this downloads the latest product catalog and prices for your business unit.
3. Enter your **Opening Cash** amount and tap **Open Shift**.

### 2. Making a Sale
- **Scan a barcode** or search by product name/SKU and tap the product tile to add it.
- Wholesale prices apply automatically when the customer buys at least the minimum wholesale quantity.
- Apply a discount (up to the percentage cap set by your manager), select **Cash**, **Bank transfer**, or **Card terminal**, and tap **Complete Sale**.
- Use **Hold Sale** if a customer steps aside, and **Recall** when they return.

### 3. Printing Thermal Receipts (58mm / 80mm)
- After completing a sale, choose **58mm** or **80mm** to match your thermal printer and tap **Print Receipt**.
- Any reprint automatically prints **`*** COPY ***`** at the top. Never delete a finished sale; ask a Manager to record a refund or void if a mistake was made.

### 4. Selling When the Internet Drops (Offline Mode)
- If your connection drops, the top bar switches to **Offline Mode**.
- You can continue searching products, selling, and printing receipts normally — even if you reopen the POS app with no internet.
- Each offline sale is saved safely on the device with a unique receipt number and increments **Pending sync**.
- When internet returns, the POS automatically syncs every waiting sale once (or tap **Sync Now**). Wait until **Pending sync: 0** before closing your shift.

### 5. Closing Your Shift
- Count the physical cash in your drawer, enter it under **Counted Cash**, and tap **Close Shift**. The system records your expected cash vs. counted cash and any difference.
