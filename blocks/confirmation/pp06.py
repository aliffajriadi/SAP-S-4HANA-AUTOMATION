"""
blocks/confirmation/pp06.py - Blok: create_pp06_file (template upload konfirmasi, ZPP_UPLOAD_CONF)

Tugas blok ini HANYA menyiapkan file Excel (tidak menyentuh SAP). Satu file per PRO, satu baris:
  ID, ORDERID (nomor PRO), VORNR (operasi, teks 4 digit), BUDAT (hari ini), LMNGA (yield = Delivered),
  CHARGE_O (nomor PRO).
Kolom lain sengaja kosong, sesuai keterangan di template:
  - ISM04 / ISM05 -> SAP memakai nilai standar
Baris 1-5 template tidak diubah, data di baris 6. Disimpan bertanggal (riwayat), lalu disalin ke
output\\PP006_upload.xlsx (nama tetap) untuk di-upload.

Tes sendiri (dari folder project, tidak menyentuh SAP):
  python -m blocks.confirmation.pp06 --pro 1100143135 --plant SM11 --qty 1000 --operation 0010 --dry-run
"""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from app_paths import copy_for_upload, ensure_output_file, output_dir
from blocks.bom.pp04 import next_ids              # ID & counter sama dengan PP03 / PP04 -> tidak bentrok
from sap_core import SapError, log

TEMPLATE_NAME = "PP006.xlsx"
HEADER_ROW = 1
FIRST_DATA_ROW = 6                                # baris 1-5 header, tidak boleh diubah
DATE_FORMAT = "%d.%m.%Y"                          # sama dengan PP03

# --- Kolom template (nama teknis di baris 1) ---
COLUMNS = {"id": "ID", "order": "ORDERID", "operation": "VORNR", "posting_date": "BUDAT",
           "yield": "LMNGA", "batch": "CHARGE_O"}


def open_template():
    """Siapkan output\\PP006.xlsx + cari kolom lewat nama teknis. Return (workbook, {key: nomor kolom})."""
    workbook = load_workbook(ensure_output_file(TEMPLATE_NAME))
    headers = {str(c.value).strip().upper(): c.column
               for c in workbook.worksheets[0][HEADER_ROW] if c.value not in (None, "")}
    missing = [name for name in COLUMNS.values() if name not in headers]
    if missing:
        raise SapError(f"Template {TEMPLATE_NAME}: kolom {missing} tidak ada di baris {HEADER_ROW}")
    return workbook, {key: headers[name] for key, name in COLUMNS.items()}


def create_pp06_file(pro_number, plant, qty, operation, run_dt=None, dry_run=False):
    """Buat file PP06 untuk satu PRO. qty = yield yang dikonfirmasi, operation = '0010'.
    dry_run=True -> validasi saja, file tidak ditulis, counter ID tidak disimpan."""
    run_dt, number = run_dt or datetime.now(), str(pro_number).strip()
    if not number.isdigit() or not str(plant or "").strip():
        raise SapError(f"PP06: nomor PRO '{pro_number}' / plant '{plant}' tidak valid")
    if isinstance(qty, bool) or not isinstance(qty, (int, float)) or qty <= 0:
        raise SapError(f"PP06 PRO {number}: yield harus angka > 0 (isi: {qty})")
    if not isinstance(operation, str) or not re.fullmatch(r"\d{4}", operation):
        raise SapError(f"PP06 PRO {number}: operation harus teks 4 digit, mis. '0010' (isi: {operation!r})")
    row = {"id": next_ids(plant, run_dt, 1, commit=not dry_run)[0], "order": number,
           "operation": operation, "posting_date": run_dt.strftime(DATE_FORMAT), "yield": qty, "batch": number}

    workbook, columns = open_template()
    ws = workbook.worksheets[0]
    for line in ws.iter_rows(min_row=FIRST_DATA_ROW):
        for cell in line:
            if cell.value is not None:
                cell.value = None
    for key, column in columns.items():           # yield = angka, selain itu teks
        cell = ws.cell(FIRST_DATA_ROW, column, row[key])
        cell.number_format = "General" if key == "yield" else "@"

    target = output_dir() / f"{Path(TEMPLATE_NAME).stem}_{number}_{run_dt:%Y%m%d_%H%M%S}.xlsx"
    upload_file = None
    if dry_run:
        log.info(f"[DRY-RUN] PP06 PRO {number} valid, file TIDAK ditulis ({target.name})")
    else:
        workbook.save(target)
        written = load_workbook(target).worksheets[0].cell(FIRST_DATA_ROW, columns["operation"]).value
        if written != operation:                  # nol di depan hilang -> SAP membaca operasi lain
            raise SapError(f"PP06 PRO {number}: operation di file {written!r}, seharusnya '{operation}'")
        upload_file = str(copy_for_upload(target, TEMPLATE_NAME))
        log.info(f"File PP06 dibuat: {target}")
    return {"file": upload_file, "history_file": None if dry_run else str(target),
            "pro_number": number, "row": row, "dry_run": dry_run}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", required=True)
    ap.add_argument("--plant", required=True)
    ap.add_argument("--qty", type=float, required=True, help="yield = Delivered di CO03")
    ap.add_argument("--operation", required=True, help="nomor operasi 4 digit, mis. 0010")
    ap.add_argument("--dry-run", action="store_true", help="validasi saja, file tidak ditulis")
    args = ap.parse_args()
    try:
        qty = int(args.qty) if args.qty.is_integer() else args.qty
        print(json.dumps(create_pp06_file(args.pro, args.plant, qty, args.operation, dry_run=args.dry_run),
                         indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()