"""Regenerates demo-files/. Development tool; needs reportlab, openpyxl and Pillow. All content is invented."""
import csv
import io
import sys
from pathlib import Path

from openpyxl import Workbook
from PIL import Image, ImageDraw
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as PdfImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

out = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parents[1] / "demo-files")
out.mkdir(exist_ok=True)
styles = getSampleStyleSheet()


def pdf(name, parts):
    SimpleDocTemplate(str(out / name), pagesize=A4, title=name, author="Synthetic demo", invariant=1).build(parts)


def grid(rows):
    t = Table([[Paragraph(str(c), styles["BodyText"]) for c in r] for r in rows], colWidths=[95, 65, 90, 60, 55, 60, 75])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
    return t


pdf("ganga-weave-catalogue.pdf", [
    Paragraph("Ganga Weave Exports - Catalogue (synthetic)", styles["Title"]), Paragraph("Invented products for the TradePilot demo.", styles["BodyText"]), Spacer(1, 12),
    grid([["Product", "Material", "Size", "Unit price", "Currency", "MOQ", "Certification"], ["Cotton kitchen towel", "Cotton", "50 x 70 cm", "1.60", "USD", "500", "OEKO-TEX"],
          ["Woven bed linen set", "Cotton", "140 x 200 cm", "11.50", "USD", "300", "-"], ["Table linen, damask", "Cotton", "150 x 250 cm", "on request", "", "unknown", "-"]])])
pdf("ganga-quote.pdf", [Paragraph("Ganga Weave Exports - Quotation (synthetic)", styles["Title"]), *[Paragraph(x, styles["BodyText"]) for x in (
    "Product: Cotton kitchen towel", "Material: Cotton", "Size: 50 x 70 cm", "Unit price: USD 1.60 / piece", "Quantity: 2000", "MOQ: 500 pieces", "FOB Mumbai", "Lead time: 40 days", "Payment terms: 30% advance, 70% against documents", "Packing: 50 pieces per carton", "Origin: India", "Valid until: 2030-12-31")]])
img = Image.new("RGB", (900, 500), "white")
ImageDraw.Draw(img).text((60, 200), "Scanned page without a text layer (synthetic)", fill="black")
buf = io.BytesIO()
img.save(buf, "PNG")
buf.seek(0)
pdf("scanned-catalogue.pdf", [PdfImage(buf, 450, 250)])

wb = Workbook()
ws = wb.active
ws.title = "Products"
for r in (["Product name", "Category", "Material", "Dimensions", "Unit price", "Currency", "Unit", "MOQ", "Lead time (days)", "Certification", "Origin"],
          ["Printed jute tote bag", "Jute bags", "Jute", "38 x 42 cm", 0.95, "USD", "piece", 1000, 35, "GOTS", "India"], ["Hessian sack 50 kg", "Hessian", "Jute", "60 x 100 cm", 0.7, "USD", "piece", 5000, 30, None, "India"],
          ["Cotton tote bag", "Cotton bag", "Cotton", "38 x 42 cm", 1.1, "USD", "piece", "TBD", None, None, "India"], [None, "Jute bags", "Jute", "20 x 30 cm", 0.5, "USD", "piece", 1000, 30, None, "India"],
          ["=HYPERLINK(\"http://evil.example.invalid\",\"Jute pouch\")", "Jute bags", "Jute", "10 x 15 cm", -4, "USD", "piece", 2000, 30, None, "India"]):
    ws.append(r)
ws.cell(6, 1).data_type = "s"
wb.save(out / "bengal-jute-catalogue.xlsx")

with open(out / "existing-network.csv", "w", newline="", encoding="utf-8") as f:
    csv.writer(f).writerows([["Company", "Website", "Country", "Type", "Products", "Email", "Notes"], ["Bright Loom Trading Kft", "https://brightloom.example.invalid", "Hungary", "Buyer", "Home textiles", "", "Met at a fictional fair"],
                             ["Tisza Casa Kft", "https://tiszacasa.example.invalid", "Hungary", "Buyer", "Bed linen", "beszerzes@tiszacasa.example.invalid", "Fictional existing contact"], ["", "https://noname.example.invalid", "Hungary", "Buyer", "", "", "Row without a name"],
                             ["=2+5+cmd|' /C calc'!A0", "", "Austria", "Buyer", "Jute bags", "not-an-email", "Hostile cell, stored as text"], ["Tisza Casa Kft", "https://tiszacasa.example.invalid", "HU", "Buyer", "Bed linen", "", "Repeated row"], ["Ocean Example Ltd", "", "Atlantis", "Supplier", "Leather", "", "Unknown country"]])
(out / "bengal-quote.txt").write_text("Bengal Jute Works - Quotation (synthetic)\nProduct: Cotton kitchen towel\nMaterial: Cotton\nSize: 50 x 70 cm\nUnit price: INR 1,740.00 per dozen\nMOQ: 100 dozen\nCIF Koper\nLead time: 7 weeks\nPayment terms: at sight\n")
