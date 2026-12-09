# Shop Billing & Invoice Generator (Python)

A command-line billing system for shops and small businesses. Creates branded PDF invoices with GST, tracks stock, and reports sales.

## Features
- Product catalog with stock tracking and low-stock warning
- Invoices with discount %, CGST/SGST split, payment method
- Auto-numbered invoices (INV-YYYY-0001) stored in SQLite
- Professional PDF output (see SAMPLE_INVOICE.pdf)
- Search invoices, re-generate PDFs, monthly sales report, CSV export
- Money handled with `Decimal` (no floating-point errors)

## Setup
```bash
pip install -r requirements.txt
python invoice_generator.py
```

## Customize
Edit the `BUSINESS` dict, `DEFAULT_TAX_PERCENT`, `TERMS` and `ACCENT` color at the top of `invoice_generator.py`.

## Tech
Python 3.9+, SQLite (sqlite3), ReportLab, Decimal, pathlib.

## Ideas to extend
Tkinter/Streamlit GUI, logo image on invoice, email invoice via SMTP, barcode scanning, user login, Flask/FastAPI web version.
