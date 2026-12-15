"""Put the PDF reader's models (Docling page layout + table structure) inside the Docker image, then prove the reader works.

Run twice when building the image: "download" before the app code is copied in (so it is cached between builds), "check" after. The models go into DOCLING_ARTIFACTS_PATH (set in the Dockerfile), where Docling looks for
them at run time, so reading a PDF on the server never downloads anything. The check at the end reads a tiny one-page PDF
with downloads switched off: if it fails, the image build fails, instead of every uploaded paper failing later.
"""
import os
import sys
import tempfile
from pathlib import Path

dest = Path(os.environ.get("DOCLING_ARTIFACTS_PATH") or sys.exit("DOCLING_ARTIFACTS_PATH is not set (it is set in the Dockerfile)."))

step = sys.argv[1] if len(sys.argv) > 1 else ""
if step not in ("download", "check"):
    sys.exit("Usage: python scripts/fetch_pdf_models.py download   (then, once the app code is in place)   ... check")

if step == "download":
    from docling.utils.model_downloader import download_models
    download_models(output_dir=dest, with_layout=True, with_tableformer=True, with_code_formula=False,
                    with_picture_classifier=False, with_rapidocr=False, progress=False)
    print("PDF reader models in", dest, flush=True)
    sys.exit(0)

# --- check (needs the app code, so the Dockerfile runs it after copying it in), offline: a hand-written one-page PDF with a heading and a sentence
os.environ["HF_HUB_OFFLINE"] = "1"
content = b"BT /F1 18 Tf 72 720 Td (Abstract) Tj ET\nBT /F1 11 Tf 72 690 Td (Calpain 3 is a muscle protease studied in this test paper.) Tj ET\n"
objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
pdf, offsets = b"%PDF-1.4\n", []
for i, body in enumerate(objs, 1):
    offsets.append(len(pdf))
    pdf += b"%d 0 obj\n" % i + body + b"\nendobj\n"
xref = len(pdf)
pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest import parse_with_docling  # noqa: E402  (the exact code that reads uploaded papers)

with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / "selftest.pdf"
    p.write_bytes(pdf)
    parsed = parse_with_docling(p, True)
if "Calpain 3" not in parsed["markdown"]:
    sys.exit("PDF reader self-test FAILED: the test sentence was not read. Output was: " + parsed["markdown"][:300])
print("PDF reader self-test passed:", parsed["markdown"].replace("\n", " ")[:120], flush=True)
