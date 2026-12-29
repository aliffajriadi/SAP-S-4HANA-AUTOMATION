"""
blocks/gigr/pp03.py - Blok: create_pp03_file (template upload GI/GR, ZPP_UPLOAD_GI_GR_PRO)

Tugas blok ini HANYA menyiapkan file Excel (tidak menyentuh SAP). Satu file per PRO:
  - 1 baris per komponen (movement type 261), lalu 1 baris terakhir barang jadi (101).
  - File hasil = salinan output\\PP003.xlsx (dari templates\\, sama seperti PP04).
    Baris 1-5 tidak diubah, data mulai baris 6. Disimpan bertanggal (riwayat), lalu disalin ke
    output\\PP003_upload.xlsx (nama tetap) untuk di-upload.
  - Batch barang jadi = nomor PRO.

Tes sendiri (dari folder project; komponen & batch dibaca dari SAP, tidak ada yang diubah):
  python -m blocks.gigr.pp03 --pro 1100143116 --gr-qty 1000 --gr-uom PC --gr-sloc P001
"""
import argparse
import json
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from app_paths import copy_for_upload, ensure_output_file, output_dir
from blocks.bom.pp04 import next_ids              # ID & counter sama dengan PP04 -> tidak bentrok
from sap_core import SapError, log

TEMPLATE_NAME = "PP003.xlsx"
HEADER_ROW = 1
FIRST_DATA_ROW = 6                                # baris 1-5 header, tidak boleh diubah
DATE_FORMAT = "%d.%m.%Y"
MVT_ISSUE = "261"
MVT_RECEIPT = "101"

# --- Kolom template (huruf Excel) ---
COLUMNS = {"id": "A", "order": "B", "posting_date": "C", "document_date": "D", "material": "E",
           "plant": "H", "movement_type": "I", "batch": "J", "sloc": "K", "qty": "L", "uom": "M",
           "sort_string": "V"}
REQUIRED = ("id", "order", "posting_date", "document_date", "material", "plant",
            "movement_type", "sloc", "qty", "uom")


def build_rows(stock, gr_qty, gr_uom, gr_sloc, run_dt):
    """Susun baris: komponen dulu (261), barang jadi terakhir (101). ID diisi belakangan."""
    order, plants = stock["pro_number"], {c["plant"] for c in stock["components"]}
    if not stock["all_ok"]:
        raise SapError(f"PRO {order}: stok belum beres, file PP03 tidak dibuat")
    if not plants:
        raise SapError(f"PRO {order}: tidak ada komponen yang perlu di-GI")
    if len(plants) > 1:
        raise SapError(f"PRO {order}: komponen dari beberapa plant {sorted(plants)}, plant GR tidak jelas")
    if not str(gr_sloc or "").strip():
        raise SapError(f"PRO {order}: SLoc di tab Goods Receipt kosong. Isi dulu di CO02.")
    day = run_dt.strftime(DATE_FORMAT)
    base = {"order": order, "posting_date": day, "document_date": day}
    issues = [(line["item"], {**base, "material": c["material"], "plant": c["plant"],
                              "movement_type": MVT_ISSUE, "batch": c["batch"], "sloc": c["sloc"],
                              "qty": line["qty"], "uom": c["uom"], "sort_string": line["sort_string"]})
              for c in stock["components"] for line in c["lines"] if line["qty"]]
    issues.sort(key=lambda x: x[0])               # urut nomor item, seperti di CO03
    receipt = {**base, "material": stock["material"], "plant": plants.pop(),
               "movement_type": MVT_RECEIPT, "batch": order, "sloc": str(gr_sloc).strip().upper(),
               "qty": gr_qty, "uom": str(gr_uom or "").strip().upper(), "sort_string": ""}
    return [row for _, row in issues] + [receipt]


def validate_rows(rows):
    """Cek sebelum simpan. Semua masalah ditampilkan sekaligus."""
    problems = []
    for i, row in enumerate(rows, start=FIRST_DATA_ROW):
        problems += [f"Baris {i} ({row['material']}): {k} kosong" for k in REQUIRED if row.get(k) in (None, "")]
        if not isinstance(row["qty"], (int, float)) or row["qty"] <= 0:
            problems.append(f"Baris {i} ({row['material']}): qty harus angka > 0 (isi: {row['qty']})")
        if not row["batch"]:
            log.warning(f"Baris {i} ({row['material']}): batch kosong")
    if problems:
        raise SapError("Validasi PP03 gagal:\n- " + "\n- ".join(problems))


def open_template():
    """Siapkan output\\PP003.xlsx + cek header kolom yang dipakai. Return workbook."""
    workbook = load_workbook(ensure_output_file(TEMPLATE_NAME))
    ws = workbook.worksheets[0]
    empty_headers = [c for c in COLUMNS.values() if ws[f"{c}{HEADER_ROW}"].value in (None, "")]
    if empty_headers:
        raise SapError(f"Template {TEMPLATE_NAME}: header kolom {empty_headers} kosong. Susunan kolom berubah?")
    return workbook


def write_rows(ws, rows):
    """Hapus isi baris 6 ke bawah, lalu tulis. qty = angka, selain itu teks."""
    for line in ws.iter_rows(min_row=FIRST_DATA_ROW):
        for cell in line:
            if cell.value is not None:
                cell.value = None
    for r, row in enumerate(rows, start=FIRST_DATA_ROW):
        for key, column in COLUMNS.items():
            value = row.get(key)
            if value in (None, ""):
                continue
            cell = ws[f"{column}{r}"]
            if key == "qty":
                cell.value, cell.number_format = value, "General"
            else:
                cell.value, cell.number_format = str(value), "@"


def create_pp03_file(stock, gr_qty, gr_uom, gr_sloc, run_dt=None, dry_run=False):
    """Buat file PP03 untuk satu PRO.
    stock = hasil check_stock; gr_* = qty, satuan, dan SLoc barang jadi dari CO03.
    dry_run=True -> validasi saja, file tidak ditulis, counter ID tidak disimpan."""
    run_dt = run_dt or datetime.now()
    rows = build_rows(stock, gr_qty, gr_uom, gr_sloc, run_dt)
    plant = rows[-1]["plant"]
    for row, uid in zip(rows, next_ids(plant, run_dt, len(rows), commit=not dry_run)):
        row["id"] = uid
    validate_rows(rows)
    workbook = open_template()
    write_rows(workbook.worksheets[0], rows)
    target = output_dir() / f"{Path(TEMPLATE_NAME).stem}_{stock['pro_number']}_{run_dt:%Y%m%d_%H%M%S}.xlsx"
    upload_file = None
    if dry_run:
        log.info(f"[DRY-RUN] {len(rows)} baris valid, file TIDAK ditulis ({target.name})")
    else:
        workbook.save(target)
        upload_file = str(copy_for_upload(target, TEMPLATE_NAME))
        log.info(f"File PP03 dibuat: {target} ({len(rows)} baris)")
    return {"file": upload_file, "history_file": None if dry_run else str(target), "pro_number": stock["pro_number"],
            "count": len(rows), "gr_batch": rows[-1]["batch"], "gr_qty": gr_qty,
            "gr_uom": rows[-1]["uom"], "gr_sloc": rows[-1]["sloc"], "rows": rows, "dry_run": dry_run}


def main():
    from blocks.gigr.check_stock import check_stock
    from sap_core import get_session
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", required=True)
    ap.add_argument("--gr-qty", type=float, required=True, help="Total Qty PRO")
    ap.add_argument("--gr-uom", default="PC")
    ap.add_argument("--gr-sloc", required=True, help="SLoc di tab Goods Receipt")
    ap.add_argument("--dry-run", action="store_true", help="validasi saja, file tidak ditulis")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        stock = check_stock(get_session(args.sysid, args.client), args.pro)
        qty = int(args.gr_qty) if args.gr_qty.is_integer() else args.gr_qty
        result = create_pp03_file(stock, qty, args.gr_uom, args.gr_sloc, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
