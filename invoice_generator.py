#!/usr/bin/env python3
"""
Shop Billing & Invoice Generator
================================
A professional command-line billing system for shops and small businesses.

Features
--------
* Product catalog with stock tracking (SQLite)
* Create invoices with discount and GST/tax, multiple payment methods
* Auto-numbered invoices (INV-2026-0001, ...)
* Branded PDF invoices (ReportLab)
* Invoice history, search, and PDF re-generation
* Sales report (daily / monthly) and CSV export

Run:  python invoice_generator.py
"""

import csv
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# --------------------------------------------------------------------------- #
# Configuration  (edit this section for your own business)
# --------------------------------------------------------------------------- #
BUSINESS = {
    "name": "SRI SAI SUPER MARKET",
    "tagline": "Quality Products at Fair Prices",
    "address": "Main Road, Your City - 500001",
    "phone": "+91 98765 43210",
    "email": "billing@yourshop.com",
    "gstin": "36ABCDE1234F1Z5",
}
CURRENCY = "Rs."          # ReportLab's built-in fonts have no rupee glyph
DEFAULT_TAX_PERCENT = Decimal("18")
PAYMENT_METHODS = ["Cash", "UPI", "Card", "Credit"]
TERMS = [
    "Goods once sold will not be taken back or exchanged.",
    "All disputes are subject to local jurisdiction.",
    "This is a computer-generated invoice.",
]
ACCENT = colors.HexColor("#1F3A68")
LIGHT = colors.HexColor("#EEF2F8")

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "billing.db"
INVOICE_DIR = BASE_DIR / "invoices"
EXPORT_DIR = BASE_DIR / "exports"

TWO_PLACES = Decimal("0.01")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def money(value) -> Decimal:
    """Round to 2 decimal places using commercial rounding."""
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def fmt(value) -> str:
    return f"{CURRENCY} {money(value):,.2f}"


def ask_text(prompt: str, required: bool = True, default: str = "") -> str:
    while True:
        suffix = f" [{default}]" if default else ""
        value = input(f"{prompt}{suffix}: ").strip() or default
        if value or not required:
            return value
        print("  ! This field is required.")


def ask_decimal(prompt: str, default=None, minimum=Decimal("0")) -> Decimal:
    while True:
        suffix = f" [{default}]" if default is not None else ""
        raw = input(f"{prompt}{suffix}: ").strip()
        if not raw and default is not None:
            return Decimal(str(default))
        try:
            value = Decimal(raw)
            if value < minimum:
                raise ValueError
            return value
        except (InvalidOperation, ValueError):
            print(f"  ! Enter a number >= {minimum}.")


def ask_int(prompt: str, default=None, minimum=1) -> int:
    while True:
        suffix = f" [{default}]" if default is not None else ""
        raw = input(f"{prompt}{suffix}: ").strip()
        if not raw and default is not None:
            return int(default)
        if raw.isdigit() and int(raw) >= minimum:
            return int(raw)
        print(f"  ! Enter a whole number >= {minimum}.")


def confirm(prompt: str) -> bool:
    return input(f"{prompt} (y/n): ").strip().lower().startswith("y")


# --------------------------------------------------------------------------- #
# Database layer
# --------------------------------------------------------------------------- #
SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL UNIQUE COLLATE NOCASE,
    price  TEXT NOT NULL,
    stock  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS invoices (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    number           TEXT NOT NULL UNIQUE,
    created_at       TEXT NOT NULL,
    customer_name    TEXT NOT NULL,
    customer_phone   TEXT,
    customer_address TEXT,
    payment_method   TEXT NOT NULL,
    subtotal         TEXT NOT NULL,
    discount_percent TEXT NOT NULL,
    discount_amount  TEXT NOT NULL,
    tax_percent      TEXT NOT NULL,
    tax_amount       TEXT NOT NULL,
    total            TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    unit_price  TEXT NOT NULL,
    line_total  TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with closing(connect()) as conn, conn:
        conn.executescript(SCHEMA)


def next_invoice_number(conn: sqlite3.Connection) -> str:
    year = datetime.now().year
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM invoices WHERE number LIKE ?", (f"INV-{year}-%",)
    ).fetchone()
    return f"INV-{year}-{row['c'] + 1:04d}"


# --------------------------------------------------------------------------- #
# Business logic
# --------------------------------------------------------------------------- #
def calculate_totals(items: list[dict], discount_percent: Decimal, tax_percent: Decimal) -> dict:
    """Discount is applied first, then tax on the discounted amount."""
    subtotal = money(sum((money(i["quantity"] * i["unit_price"]) for i in items), Decimal("0")))
    discount_amount = money(subtotal * discount_percent / 100)
    taxable = subtotal - discount_amount
    tax_amount = money(taxable * tax_percent / 100)
    return {
        "subtotal": subtotal,
        "discount_percent": discount_percent,
        "discount_amount": discount_amount,
        "tax_percent": tax_percent,
        "tax_amount": tax_amount,
        "total": money(taxable + tax_amount),
    }


def find_product(conn: sqlite3.Connection, name: str):
    return conn.execute("SELECT * FROM products WHERE name = ?", (name,)).fetchone()


def collect_items(conn: sqlite3.Connection) -> list[dict]:
    """Interactively collect line items. Catalog products auto-fill price/stock."""
    items: list[dict] = []
    print("\nAdd items (leave name empty to finish).")
    while True:
        name = ask_text(f"  Item #{len(items) + 1} name", required=False)
        if not name:
            if items:
                break
            print("  ! Add at least one item.")
            continue

        product = find_product(conn, name)
        if product:
            print(f"  Found: {product['name']} - {fmt(product['price'])} (stock {product['stock']})")
            qty = ask_int("  Quantity", default=1)
            if qty > product["stock"]:
                print(f"  ! Only {product['stock']} in stock.")
                if not confirm("  Sell anyway"):
                    continue
            items.append({
                "product_id": product["id"],
                "description": product["name"],
                "quantity": qty,
                "unit_price": Decimal(product["price"]),
            })
        else:
            price = ask_decimal("  Unit price", minimum=Decimal("0.01"))
            qty = ask_int("  Quantity", default=1)
            items.append({
                "product_id": None,
                "description": name,
                "quantity": qty,
                "unit_price": price,
            })
    return items


def save_invoice(conn, customer: dict, items: list[dict], totals: dict, payment: str) -> str:
    number = next_invoice_number(conn)
    cur = conn.execute(
        """INSERT INTO invoices (number, created_at, customer_name, customer_phone,
           customer_address, payment_method, subtotal, discount_percent, discount_amount,
           tax_percent, tax_amount, total) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            number, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            customer["name"], customer["phone"], customer["address"], payment,
            str(totals["subtotal"]), str(totals["discount_percent"]),
            str(totals["discount_amount"]), str(totals["tax_percent"]),
            str(totals["tax_amount"]), str(totals["total"]),
        ),
    )
    invoice_id = cur.lastrowid
    for it in items:
        conn.execute(
            """INSERT INTO invoice_items (invoice_id, description, quantity, unit_price, line_total)
               VALUES (?,?,?,?,?)""",
            (invoice_id, it["description"], it["quantity"], str(it["unit_price"]),
             str(money(it["quantity"] * it["unit_price"]))),
        )
        if it["product_id"]:
            conn.execute(
                "UPDATE products SET stock = MAX(stock - ?, 0) WHERE id = ?",
                (it["quantity"], it["product_id"]),
            )
    return number


# --------------------------------------------------------------------------- #
# PDF generation
# --------------------------------------------------------------------------- #
def build_pdf(invoice: sqlite3.Row, items: list[sqlite3.Row]) -> Path:
    INVOICE_DIR.mkdir(exist_ok=True)
    path = INVOICE_DIR / f"{invoice['number']}.pdf"

    styles = getSampleStyleSheet()
    shop_name = ParagraphStyle("shop", parent=styles["Title"], fontSize=22,
                               textColor=ACCENT, alignment=0, spaceAfter=2)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=9, leading=12,
                           textColor=colors.HexColor("#444444"))
    label = ParagraphStyle("label", parent=small, textColor=ACCENT, fontName="Helvetica-Bold")
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=10, leading=13)
    right = ParagraphStyle("right", parent=body, alignment=2)

    doc = SimpleDocTemplate(
        str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=15 * mm, bottomMargin=18 * mm,
        title=f"Invoice {invoice['number']}", author=BUSINESS["name"],
    )
    story = []

    # Header: business details (left) + INVOICE title (right)
    left = [
        Paragraph(escape(BUSINESS["name"]), shop_name),
        Paragraph(escape(BUSINESS["tagline"]), small),
        Paragraph(escape(BUSINESS["address"]), small),
        Paragraph(f"Phone: {escape(BUSINESS['phone'])} | {escape(BUSINESS['email'])}", small),
        Paragraph(f"GSTIN: {escape(BUSINESS['gstin'])}", small),
    ]
    title = [
        Paragraph("INVOICE", ParagraphStyle("t", parent=styles["Title"], fontSize=26,
                                            textColor=ACCENT, alignment=2)),
        Paragraph(f"<b>No:</b> {invoice['number']}", ParagraphStyle("r", parent=small, alignment=2)),
        Paragraph(f"<b>Date:</b> {invoice['created_at'][:10]}", ParagraphStyle("r2", parent=small, alignment=2)),
        Paragraph(f"<b>Time:</b> {invoice['created_at'][11:16]}", ParagraphStyle("r3", parent=small, alignment=2)),
    ]
    header = Table([[left, title]], colWidths=[105 * mm, 69 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LINEBELOW", (0, 0), (-1, 0), 1.5, ACCENT),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [header, Spacer(1, 8 * mm)]

    # Bill-to + payment
    bill_to = [
        Paragraph("BILL TO", label),
        Paragraph(f"<b>{escape(invoice['customer_name'])}</b>", body),
    ]
    if invoice["customer_phone"]:
        bill_to.append(Paragraph(f"Phone: {escape(invoice['customer_phone'])}", small))
    if invoice["customer_address"]:
        bill_to.append(Paragraph(escape(invoice["customer_address"]), small))
    pay = [Paragraph("PAYMENT METHOD", label), Paragraph(escape(invoice["payment_method"]), body)]
    info = Table([[bill_to, pay]], colWidths=[105 * mm, 69 * mm])
    info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), LIGHT),
                              ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#C9D3E3")),
                              ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 8),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [info, Spacer(1, 7 * mm)]

    # Items table
    data = [["#", "Description", "Qty", "Unit Price", "Amount"]]
    for n, it in enumerate(items, 1):
        data.append([str(n), Paragraph(escape(it["description"]), body), str(it["quantity"]),
                     fmt(it["unit_price"]), fmt(it["line_total"])])
    table = Table(data, colWidths=[10 * mm, 68 * mm, 18 * mm, 38 * mm, 40 * mm], repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"), ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, colors.HexColor("#D5DBE5")),
        ("BOX", (0, 0), (-1, -1), 0.5, ACCENT),
    ]
    for r in range(2, len(data), 2):
        style.append(("BACKGROUND", (0, r), (-1, r), LIGHT))
    table.setStyle(TableStyle(style))
    story += [table, Spacer(1, 5 * mm)]

    # Totals
    rows = [["Subtotal", fmt(invoice["subtotal"])]]
    if Decimal(invoice["discount_amount"]) > 0:
        rows.append([f"Discount ({Decimal(invoice['discount_percent']).normalize():f}%)",
                     "- " + fmt(invoice["discount_amount"])])
    if Decimal(invoice["tax_amount"]) > 0:
        half = Decimal(invoice["tax_percent"]) / 2
        cgst = money(Decimal(invoice["tax_amount"]) / 2)
        sgst = Decimal(invoice["tax_amount"]) - cgst
        rows += [[f"CGST ({half.normalize():f}%)", fmt(cgst)], [f"SGST ({half.normalize():f}%)", fmt(sgst)]]
    rows.append(["GRAND TOTAL", fmt(invoice["total"])])
    totals = Table(rows, colWidths=[40 * mm, 40 * mm], hAlign="RIGHT")
    totals.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("BACKGROUND", (0, -1), (-1, -1), ACCENT), ("TEXTCOLOR", (0, -1), (-1, -1), colors.white),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("FONTSIZE", (0, -1), (-1, -1), 11),
    ]))
    story += [totals, Spacer(1, 12 * mm)]

    # Terms + thanks
    story.append(Paragraph("TERMS &amp; CONDITIONS", label))
    for t in TERMS:
        story.append(Paragraph(f"&bull; {escape(t)}", small))
    story += [Spacer(1, 8 * mm),
              Paragraph("<b>Thank you for shopping with us!</b>",
                        ParagraphStyle("thanks", parent=body, alignment=1, textColor=ACCENT, fontSize=12))]

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(A4[0] / 2, 10 * mm,
                                 f"{BUSINESS['name']}  |  {invoice['number']}  |  Page {canvas.getPageNumber()}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return path


def load_invoice(conn, number: str):
    inv = conn.execute("SELECT * FROM invoices WHERE number = ? COLLATE NOCASE", (number,)).fetchone()
    if not inv:
        return None, []
    items = conn.execute("SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY id", (inv["id"],)).fetchall()
    return inv, items


# --------------------------------------------------------------------------- #
# Menu actions
# --------------------------------------------------------------------------- #
def action_new_invoice() -> None:
    print("\n=== NEW INVOICE ===")
    customer = {
        "name": ask_text("Customer name", default="Walk-in Customer"),
        "phone": ask_text("Phone (optional)", required=False),
        "address": ask_text("Address (optional)", required=False),
    }
    with closing(connect()) as conn:
        items = collect_items(conn)
        discount = ask_decimal("Discount % ", default=0)
        if discount > 100:
            discount = Decimal("100")
        tax = ask_decimal("GST/Tax % ", default=DEFAULT_TAX_PERCENT)
        print("Payment methods: " + ", ".join(f"{i}) {m}" for i, m in enumerate(PAYMENT_METHODS, 1)))
        choice = ask_int("Choose payment method", default=1)
        payment = PAYMENT_METHODS[min(choice, len(PAYMENT_METHODS)) - 1]

        totals = calculate_totals(items, discount, tax)
        print(f"\nSubtotal: {fmt(totals['subtotal'])} | Discount: {fmt(totals['discount_amount'])} | "
              f"Tax: {fmt(totals['tax_amount'])} | TOTAL: {fmt(totals['total'])}")
        if not confirm("Generate invoice"):
            print("Cancelled.")
            return
        with conn:
            number = save_invoice(conn, customer, items, totals, payment)
        inv, rows = load_invoice(conn, number)
        pdf = build_pdf(inv, rows)
    print(f"\n[OK] Invoice {number} saved. PDF: {pdf}")


def action_list_invoices() -> None:
    term = input("Search by invoice no. or customer (Enter = latest 20): ").strip()
    with closing(connect()) as conn:
        rows = conn.execute(
            """SELECT number, created_at, customer_name, payment_method, total FROM invoices
               WHERE number LIKE ? OR customer_name LIKE ? ORDER BY id DESC LIMIT 20""",
            (f"%{term}%", f"%{term}%"),
        ).fetchall()
    if not rows:
        print("No invoices found.")
        return
    print(f"\n{'Invoice':<15}{'Date':<12}{'Customer':<24}{'Payment':<9}{'Total':>14}")
    print("-" * 74)
    for r in rows:
        print(f"{r['number']:<15}{r['created_at'][:10]:<12}{r['customer_name'][:22]:<24}"
              f"{r['payment_method']:<9}{fmt(r['total']):>14}")


def action_regenerate_pdf() -> None:
    number = ask_text("Invoice number (e.g. INV-2026-0001)")
    with closing(connect()) as conn:
        inv, items = load_invoice(conn, number)
        if not inv:
            print("Invoice not found.")
            return
        print(f"[OK] PDF created: {build_pdf(inv, items)}")


def action_products() -> None:
    while True:
        print("\n--- PRODUCTS ---\n1) Add / update product\n2) List products\n3) Delete product\n0) Back")
        choice = input("Choice: ").strip()
        with closing(connect()) as conn, conn:
            if choice == "1":
                name = ask_text("Product name")
                price = ask_decimal("Unit price", minimum=Decimal("0.01"))
                stock = ask_int("Stock quantity", default=0, minimum=0)
                conn.execute(
                    """INSERT INTO products (name, price, stock) VALUES (?,?,?)
                       ON CONFLICT(name) DO UPDATE SET price = excluded.price, stock = excluded.stock""",
                    (name, str(money(price)), stock),
                )
                print("[OK] Product saved.")
            elif choice == "2":
                rows = conn.execute("SELECT * FROM products ORDER BY name").fetchall()
                if not rows:
                    print("No products yet.")
                for r in rows:
                    warn = "  <-- LOW" if r["stock"] <= 5 else ""
                    print(f"  {r['name']:<28}{fmt(r['price']):>14}   stock: {r['stock']}{warn}")
            elif choice == "3":
                name = ask_text("Product name to delete")
                cur = conn.execute("DELETE FROM products WHERE name = ?", (name,))
                print("[OK] Deleted." if cur.rowcount else "Product not found.")
            elif choice == "0":
                return


def action_report() -> None:
    month = ask_text("Month (YYYY-MM)", default=datetime.now().strftime("%Y-%m"))
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT created_at, payment_method, total FROM invoices WHERE created_at LIKE ?",
            (f"{month}%",),
        ).fetchall()
    if not rows:
        print("No sales for that month.")
        return
    by_day: dict[str, Decimal] = {}
    by_pay: dict[str, Decimal] = {}
    for r in rows:
        by_day[r["created_at"][:10]] = by_day.get(r["created_at"][:10], Decimal(0)) + Decimal(r["total"])
        by_pay[r["payment_method"]] = by_pay.get(r["payment_method"], Decimal(0)) + Decimal(r["total"])
    total = sum(by_day.values(), Decimal(0))
    print(f"\n=== SALES REPORT {month} ===")
    for day, amt in sorted(by_day.items()):
        print(f"  {day}   {fmt(amt):>16}")
    print("\nBy payment method:")
    for method, amt in sorted(by_pay.items()):
        print(f"  {method:<10}{fmt(amt):>16}")
    print(f"\nInvoices: {len(rows)} | Total sales: {fmt(total)} | Average bill: {fmt(total / len(rows))}")


def action_export_csv() -> None:
    EXPORT_DIR.mkdir(exist_ok=True)
    path = EXPORT_DIR / f"invoices_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM invoices ORDER BY id").fetchall()
    if not rows:
        print("Nothing to export.")
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(rows[0].keys())
        writer.writerows([tuple(r) for r in rows])
    print(f"[OK] Exported {len(rows)} invoices to {path}")


MENU = {
    "1": ("Create new invoice", action_new_invoice),
    "2": ("View / search invoices", action_list_invoices),
    "3": ("Re-generate invoice PDF", action_regenerate_pdf),
    "4": ("Manage products & stock", action_products),
    "5": ("Monthly sales report", action_report),
    "6": ("Export invoices to CSV", action_export_csv),
}


def main() -> None:
    init_db()
    while True:
        print(f"\n{'=' * 44}\n  {BUSINESS['name']} - BILLING SYSTEM\n{'=' * 44}")
        for key, (label_, _) in MENU.items():
            print(f"  {key}) {label_}")
        print("  0) Exit")
        choice = input("Select option: ").strip()
        if choice == "0":
            print("Goodbye!")
            return
        if choice in MENU:
            try:
                MENU[choice][1]()
            except (KeyboardInterrupt, EOFError):
                print("\nCancelled.")
            except Exception as exc:  # keep the app alive on unexpected errors
                print(f"[ERROR] {exc}")
        else:
            print("Invalid option.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit(0)
