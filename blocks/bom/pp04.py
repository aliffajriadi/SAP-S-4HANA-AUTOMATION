"""
blocks/bom/pp04.py - Blok: create_pp04_file (template upload Create PRO, ZPP_UPLOAD_PRO)

Tugas blok ini HANYA menyiapkan file Excel (tidak menyentuh SAP):
  1 baris = 1 PRO, tanpa komponen (komponen diambil SAP dari BOM standar).
  File hasil = salinan dari output\\PP004.xlsx, data mulai baris 6. Disimpan bertanggal (riwayat),
  lalu disalin ke output\\PP004_upload.xlsx (nama tetap) untuk di-upload.
  Baris 1-5 (header + keterangan) TIDAK diubah. Kolom dicari dari nama teknis di baris 1.

Aturan penting:
  - AUFNR tidak pernah diisi. Kalau AUFNR/CUST_WO berisi nomor yang sudah ada,
    SAP menjalankan CHANGE PRO, bukan create.
  - ID unik = DDMMYYYY + plant + 8 digit (HHMMSS + 2 digit urutan), max 20 karakter.
    CUST_WO = sama dengan ID.
  - MI11 / MI12: ZPLANNING_STAT = N, ZFACTORY_CODE = kode plant.
  - Plant dengan planned order: tanggal harus di dalam minggu ISO (Senin-Sabtu),
    qty tidak boleh lebih dari qty planned order.

Pakai (dari folder project):
  python -m blocks.bom.pp04 --plant DG11 --material 950K11AJ0001
  python -m blocks.bom.pp04 --plant MI11 --material 950K11AJ0001 --qty 1000 --count 3 --dry-run
"""
import argparse
import json
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from app_paths import TEMPLATE_NAME, copy_for_upload, ensure_output_file, logs_dir, output_dir
from sap_core import SapError, log

# --- Layout template ---
SHEET_NAME = None            # None = sheet pertama
HEADER_ROW = 1               # baris nama teknis
FIRST_DATA_ROW = 6           # data mulai baris 6 (baris 1-5 tidak boleh diubah)

# --- Nama teknis kolom ---
COL_ID = "ID"
COL_AUFNR = "AUFNR"
COL_MATERIAL = "MATNR"
COL_PLANT = "WERKS"
COL_ORDER_TYPE = "DAUAT"
COL_SCHEDULING = "TERKZ"
COL_FINISH = "GLTRP"
COL_START = "GSTRP"
COL_QTY = "GAMNG"
COL_CUST_WO = "CUST_WO"
COL_PLANNING_STAT = "ZPLANNING_STAT"
COL_FACTORY_CODE = "ZFACTORY_CODE"

# kolom yang harus ada di template, dan harus terisi di tiap baris
REQUIRED_COLUMNS = [COL_ID, COL_MATERIAL, COL_PLANT, COL_ORDER_TYPE, COL_SCHEDULING,
                    COL_FINISH, COL_START, COL_QTY, COL_CUST_WO]

# --- Nilai bawaan & aturan ---
ORDER_TYPE = "ZPRD"
SCHEDULING_TYPE = "3"            # 1 = forward, 2 = backward, 3 = hanya kapasitas
DEFAULT_QTY = 1000
MAX_ID_LEN = 20
FACTORY_PLANTS = {"MI11", "MI12"}   # plant yang butuh AV/AW
PLANNING_STAT = "N"

# Format tanggal di sel J/K. Ganti di sini kalau SAP minta format lain:
#   "%Y%m%d"   -> 20261217 (teks)       "%d.%m.%Y" -> 17.12.2026 (teks)
#   None       -> tipe date Excel asli
DATE_FORMAT = "%Y%m%d"
EXCEL_DATE_FORMAT = "DD.MM.YYYY"     # tampilan kalau DATE_FORMAT = None

COUNTER_FILE_NAME = "pp04_counter.json"


# ============================================================================
# Util kecil
# ============================================================================
def to_date(value):
    """Terima date / 'YYYY-MM-DD' / None -> date."""
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def format_date(value):
    """Nilai tanggal untuk sel Excel sesuai DATE_FORMAT."""
    return value if DATE_FORMAT is None else value.strftime(DATE_FORMAT)


def read_headers(ws):
    """Baca baris 1 -> {nama_teknis: nomor_kolom}. Kolom wajib tidak ada -> error."""
    headers = {}
    for cell in ws[HEADER_ROW]:
        name = str(cell.value).strip().upper() if cell.value is not None else ""
        if name and name not in headers:
            headers[name] = cell.column
    missing = [c for c in REQUIRED_COLUMNS if c not in headers]
    if missing:
        raise SapError(f"Template tidak punya kolom wajib di baris {HEADER_ROW}: {missing}")
    return headers


# ============================================================================
# Unique ID + counter
# ============================================================================
def counter_path():
    return logs_dir() / COUNTER_FILE_NAME


def next_ids(plant, run_dt, count, commit=True):
    """Buat `count` ID unik: DDMMYYYY + plant + 8 digit.
    8 digit = HHMMSS + 2 digit urutan -> aman antar user di waktu berbeda.
    Counter per tanggal+plant disimpan, jadi run kedua di detik yang sama tidak bentrok."""
    plant = plant.upper()
    key = f"{run_dt:%d%m%Y}|{plant}"
    path = counter_path()
    counter = {}
    if path.exists():
        try:
            counter = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            log.warning(f"{path.name} rusak -> counter dimulai ulang")
    last = int(counter.get(key, 0))
    first = max(int(f"{run_dt:%H%M%S}00"), last + 1)
    last_new = first + count - 1
    if last_new > 99999999:
        raise SapError("Running number ID melebihi 8 digit. Coba lagi besok / kurangi --count.")
    if commit:
        counter[key] = last_new
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(counter, indent=2), encoding="utf-8")
    return [f"{run_dt:%d%m%Y}{plant}{n:08d}" for n in range(first, last_new + 1)]


# ============================================================================
# Bangun baris + validasi
# ============================================================================
def build_row(plant, material, qty, start_date, finish_date, unique_id):
    """Susun 1 baris PP04 = dict {nama_teknis: nilai}. AUFNR sengaja tidak ada."""
    plant = plant.strip().upper()
    row = {
        COL_ID: unique_id,
        COL_MATERIAL: material.strip().upper(),
        COL_PLANT: plant,
        COL_ORDER_TYPE: ORDER_TYPE,
        COL_SCHEDULING: SCHEDULING_TYPE,
        COL_FINISH: format_date(finish_date),
        COL_START: format_date(start_date),
        COL_QTY: int(qty),
        COL_CUST_WO: unique_id,            # Cust WO = Unique ID
    }
    if plant in FACTORY_PLANTS:
        row[COL_PLANNING_STAT] = PLANNING_STAT
        row[COL_FACTORY_CODE] = plant
    return row


def validate_rows(rows, headers, start_date, finish_date, planned_week=None, plan_amount=None):
    """Cek sebelum simpan. Error -> SapError dengan pesan jelas (semua masalah sekaligus)."""
    problems = []
    seen_ids, seen_wo = set(), set()
    if finish_date < start_date:
        problems.append(f"Tanggal finish {finish_date} lebih awal dari start {start_date}")
    if planned_week:
        week_start, week_end = (to_date(x) for x in planned_week)
        for label, d in (("start", start_date), ("finish", finish_date)):
            if not (week_start <= d <= week_end):
                problems.append(f"Tanggal {label} {d} di luar minggu planned order "
                                f"{week_start} s/d {week_end}")
    for i, row in enumerate(rows, start=1):
        tag = f"Baris {i}"
        for col in REQUIRED_COLUMNS:
            if row.get(col) in (None, ""):
                problems.append(f"{tag}: kolom {col} kosong")
        for col in (COL_ID, COL_CUST_WO):
            if len(str(row.get(col, ""))) > MAX_ID_LEN:
                problems.append(f"{tag}: {col} lebih dari {MAX_ID_LEN} karakter "
                                f"({row.get(col)})")
        if row.get(COL_ID) in seen_ids:
            problems.append(f"{tag}: ID dobel {row.get(COL_ID)}")
        if row.get(COL_CUST_WO) in seen_wo:
            problems.append(f"{tag}: CUST_WO dobel {row.get(COL_CUST_WO)}")
        seen_ids.add(row.get(COL_ID))
        seen_wo.add(row.get(COL_CUST_WO))
        if COL_AUFNR in row:
            problems.append(f"{tag}: AUFNR tidak boleh diisi (akan jadi change PRO)")
        qty = row.get(COL_QTY)
        if not isinstance(qty, int) or qty <= 0:
            problems.append(f"{tag}: qty harus angka > 0 (isi: {qty})")
        elif plan_amount is not None and qty > plan_amount:
            problems.append(f"{tag}: qty {qty} lebih besar dari qty planned order {plan_amount}")
        # kolom aturan plant harus ada di template
        if row.get(COL_PLANT) in FACTORY_PLANTS:
            for col in (COL_PLANNING_STAT, COL_FACTORY_CODE):
                if col not in headers:
                    problems.append(f"{tag}: template tidak punya kolom {col}")
    if problems:
        raise SapError("Validasi PP04 gagal:\n- " + "\n- ".join(problems))


# ============================================================================
# Tulis file
# ============================================================================
def write_pp04(rows, headers, ws, wb, target):
    """Tulis baris ke sheet mulai FIRST_DATA_ROW lalu simpan ke `target`.
    Baris 1-5 tidak disentuh. Sisa data lama di baris 6+ dibersihkan dulu."""
    leftover = 0
    for r in range(FIRST_DATA_ROW, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            if cell.value not in (None, ""):
                leftover += 1
                cell.value = None
    if leftover:
        log.warning(f"Template punya {leftover} sel berisi di baris {FIRST_DATA_ROW}+ -> dikosongkan")
    for i, row in enumerate(rows):
        r = FIRST_DATA_ROW + i
        for name, value in row.items():
            if name not in headers:
                continue                      # kolom opsional tidak ada di template
            cell = ws.cell(row=r, column=headers[name])
            cell.value = value
            if isinstance(value, str):
                cell.number_format = "@"      # teks: jangan jadi angka / scientific
            elif hasattr(value, "year"):
                cell.number_format = EXCEL_DATE_FORMAT
    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)


def create_pp04_file(plant, material, qty=DEFAULT_QTY, start_date=None, finish_date=None,
                     count=1, planned_week=None, plan_amount=None, template=None,
                     run_dt=None, dry_run=False):
    """Buat file PP04 hasil untuk `count` PRO (1 baris = 1 PRO).
    planned_week = (senin, sabtu) kalau plant memakai planned order; plan_amount = qty planned order.
    dry_run=True -> hanya validasi, file tidak ditulis, counter tidak disimpan."""
    run_dt = run_dt or datetime.now()
    start_date = to_date(start_date) or run_dt.date()
    finish_date = to_date(finish_date) or start_date      # default: finish = start
    plant = plant.strip().upper()
    if count < 1:
        raise SapError("count minimal 1")

    template = Path(template) if template else ensure_output_file()
    wb = load_workbook(template)
    ws = wb[SHEET_NAME] if SHEET_NAME else wb.worksheets[0]
    headers = read_headers(ws)

    ids = next_ids(plant, run_dt, count, commit=not dry_run)
    rows = [build_row(plant, material, qty, start_date, finish_date, uid) for uid in ids]
    validate_rows(rows, headers, start_date, finish_date, planned_week, plan_amount)

    stem = Path(TEMPLATE_NAME).stem
    target = output_dir() / f"{stem}_{plant}_{run_dt:%Y%m%d_%H%M%S}.xlsx"
    upload_file = None
    if dry_run:
        log.info(f"[DRY-RUN] {count} baris valid, file TIDAK ditulis ({target.name})")
    else:
        write_pp04(rows, headers, ws, wb, target)
        upload_file = str(copy_for_upload(target, TEMPLATE_NAME))
        log.info(f"File PP04 dibuat: {target} ({count} baris, mulai baris {FIRST_DATA_ROW})")

    return {
        "file": upload_file, "history_file": None if dry_run else str(target), "plant": plant, "material": rows[0][COL_MATERIAL],
        "count": count, "ids": ids, "qty": int(qty),
        "start_date": start_date.isoformat(), "finish_date": finish_date.isoformat(),
        "dry_run": dry_run,
    }


# ============================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plant", required=True)
    ap.add_argument("--material", required=True)
    ap.add_argument("--qty", type=int, default=DEFAULT_QTY)
    ap.add_argument("--count", type=int, default=1, help="jumlah PRO (baris)")
    ap.add_argument("--start-date", help="YYYY-MM-DD (default hari ini)")
    ap.add_argument("--finish-date", help="YYYY-MM-DD (default = start)")
    ap.add_argument("--dry-run", action="store_true", help="validasi saja, file tidak ditulis")
    args = ap.parse_args()
    try:
        result = create_pp04_file(args.plant, args.material, args.qty, args.start_date,
                                  args.finish_date, args.count, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
