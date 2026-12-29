"""
blocks/bom/search.py - Blok: find_bom_header (YPP_BOM_ALL)

Aturan bisnis:
  1. Baca tabel dari ATAS, baris per baris (tidak baca semua 1600+ baris).
  2. Kumpulkan komponen per header (MATNR + BOM + Alt. BOM + Usage).
     Usage (STLAN) tidak ada di S4D -> otomatis diabaikan.
  3. Header PERTAMA yang komponennya punya Z-SF (ZCSF) DAN
     (Z-RM (ZCRM) atau Z-SM (ZCSM)) -> langsung STOP, ambil itu.
  4. Filter ALV ke material itu (tampil di layar, bisa buat evidence),
     lalu hitung komponen. Kalau > 18 -> daftar item ke-19 dst untuk CS02.

Mode customer (mis. SM11 Xiaomi):
  filter ALV "Customer - header material" = 1000000013, lalu Material = SMC*,
  ambil material paling atas (usage 1), filter ke material itu.
  (cek tipe ZCSF/ZCRM dimatikan di mode ini)

Pakai (dari folder sap-auto):
  python -m blocks.bom.search --plant DG11
  python -m blocks.bom.search --plant DG11 --no-filter      # tanpa filter layar
  python -m blocks.bom.search --plant DG11 --columns        # cek nama kolom
"""
import argparse
import fnmatch
import json

from sap_core import (SapError, SapNoData, close_popup, find, find_grid,
                      get_session, has_popup, iter_alv, log, press, run_tcode,
                      set_text, status_bar, to_list, vkey, wait)

# --- ID dari rekaman VBS ----------------------------------------------------
TCODE = "YPP_BOM_ALL"
FLD_PLANT = "wnd[0]/usr/ctxtP_WRKAN-LOW"
GRID_ID = "wnd[0]/usr/cntlGRID1/shellcont/shell/shellcont[1]/shell"

# Popup filter ALV. Tombol OK sudah terekam. Field nilai BELUM terekam ->
# ini ID standar popup filter ALV, WAJIB dicek dengan rekam ulang.
FLD_FILTER_VALUE = "wnd[1]/usr/ssub%_SUBSCREEN_FREESEL:SAPLSSEL:1105/ctxt%%DYN001-LOW"
BTN_FILTER_OK = "wnd[1]/tbar[0]/btn[0]"
BTN_SET_FILTER = "wnd[0]/tbar[1]/btn[29]"   # dari capture: "Set Filter (Ctrl+F5)"

# --- Nama teknis kolom ALV (dari capture layar) -----------------------------
COL_HEADER = "MATNR"           # Material (header)
COL_ALT_BOM = "STLAL"          # Alt. BOM
COL_USAGE = "STLAN"            # Usage
COL_BOM_NO = "STLNR"           # BOM
COL_BASE_QTY = "BMENG"         # Base qty
COL_BASE_UOM = "BMEIN"         # Base UoM
COL_ITEM = "POSNR"             # Item
COL_COMPONENT = "IDNRK"        # Component
COL_COMP_MTYPE = "MTART_COMP"  # Material type komponen
COL_QTY = "MENGE"              # Quantity
COL_UNIT = "MEINS"             # Unit
COL_CUSTOMER_MAT = "ZKUNNR_MAT"  # Customer - header material
COL_DELETED_MAT = "LVORM_MAT"    # Deletion indicator header material (X = ditandai hapus)
COL_QUALIFY = "ZQUALIFY_STATUS"  # Qualify status komponen (opsional: tidak semua sistem punya)

# Status Qualify komponen yang BOLEH. Satu komponen di luar daftar ini -> header ditolak
# (SAP menolak PRO: "Component ... is single Source and Qualify status is 'N'").
ALLOWED_QUALIFY = {"Y", ""}

# Kolom WAJIB untuk aturan bisnis. Kolom lain = info tambahan (boleh tidak ada).
# (STLAN ada di S4Q, TIDAK ada di S4D -> dibuat opsional)
REQUIRED_COLS = [COL_HEADER, COL_ALT_BOM, COL_ITEM, COL_COMPONENT, COL_COMP_MTYPE]

READ_COLS = [COL_HEADER, COL_ALT_BOM, COL_USAGE, COL_BOM_NO, COL_BASE_QTY,
             COL_BASE_UOM, COL_ITEM, COL_COMPONENT, COL_COMP_MTYPE, COL_QTY,
             COL_UNIT, COL_CUSTOMER_MAT, COL_DELETED_MAT, COL_QUALIFY]

# --- Aturan bisnis (kode asli di SAP, bukan teks "Z-SF") --------------------
REQUIRED_TYPES = {"ZCSF"}            # Z-SF  -> wajib ada
ANY_OF_TYPES = {"ZCRM", "ZCSM"}      # Z-RM / Z-SM -> minimal salah satu
MAX_ITEMS = 18
REQUIRED_USAGE = "1"                 # BOM Usage 1 = Production (sama dengan CS02)

# --- Pilihan plant & mode Xiaomi (dipakai bom.py dan cs02.py) ---------------
PLANTS = ["DG11", "MI11", "SM11"]          # pilihan di dialog (boleh ketik plant lain)
XIAOMI_PLANTS = {"SM11"}                   # plant yang ditanya "cari customer Xiaomi?"
XIAOMI_CUSTOMER = "1000000013"             # Customer - header material (Xiaomi)
XIAOMI_MATERIAL_PATTERN = "SMC*"           # filter kolom Material


def open_report(s, plant):
    """Buka YPP_BOM_ALL, isi plant, execute. Return ALV grid."""
    run_tcode(s, TCODE)
    set_text(s, FLD_PLANT, plant)
    vkey(s, 0)          # Enter
    vkey(s, 8)          # Execute (F8)
    grid = find(s, GRID_ID, required=False) or find_grid(find(s, "wnd[0]/usr"))
    if grid is None:
        msg_type, msg_text = status_bar(s)
        raise SapNoData(f"{TCODE} plant {plant}: tabel tidak muncul. [{msg_type}] {msg_text}")
    return grid


def check_columns(grid):
    """Cek kolom yang ada di ALV (tiap sistem/layout bisa beda).
    Return daftar kolom yang bisa dibaca. Error kalau kolom wajib tidak ada."""
    available = set(to_list(grid.ColumnOrder))
    missing_required = [c for c in REQUIRED_COLS if c not in available]
    if missing_required:
        raise SapError(
            f"Kolom wajib tidak ada di ALV: {missing_required}. "
            f"Kemungkinan layout ALV beda / versi program beda di sistem ini. "
            f"Jalankan --columns untuk lihat kolom yang tersedia."
        )
    missing_optional = [c for c in READ_COLS if c not in available]
    if missing_optional:
        log.warning(f"Kolom info tidak ada (diisi kosong): {missing_optional}")
    if COL_QUALIFY not in available:
        log.warning(f"Kolom {COL_QUALIFY} tidak ada di sistem ini -> cek Qualify DILEWATI")
    return [c for c in READ_COLS if c in available]


def is_match(items, required_types, any_of_types, usage=REQUIRED_USAGE, check_types=True):
    """True kalau usage cocok DAN (kalau check_types) tipe komponen memenuhi aturan.
    Usage kosong (kolom STLAN tidak ada di sistem) -> tidak dicek."""
    item_usage = items[0][COL_USAGE]
    if usage and item_usage and item_usage != usage:
        return False                                  # mis. usage 5 (Sales) -> lewati
    if items[0][COL_DELETED_MAT]:
        return False                                  # material ditandai hapus -> lewati
    if check_types:
        types = {r[COL_COMP_MTYPE].upper() for r in items}
        if not (required_types <= types and bool(types & any_of_types)):
            return False
    # Cek Qualify (berlaku di semua mode). Kolom tidak ada di sistem -> nilai "" -> lolos.
    bad = qualify_problem(items)
    if bad:
        log.info(f"Header {items[0][COL_HEADER]} ditolak: komponen {bad[0]} "
                 f"Qualify '{bad[1]}' (boleh: {sorted(ALLOWED_QUALIFY)})")
        return False
    return True


def qualify_problem(items):
    """Komponen pertama dengan Qualify di luar ALLOWED_QUALIFY -> (komponen, status), else None."""
    for r in items:
        status = r.get(COL_QUALIFY, "").strip().upper()
        if status not in ALLOWED_QUALIFY:
            return r[COL_COMPONENT], status
    return None


def row_allowed(row, customer=None, material_pattern=None):
    """Pengaman di Python: baris harus sesuai filter customer / pola material.
    (kolom customer kosong / tidak ada -> tidak dicek)"""
    if customer and row[COL_CUSTOMER_MAT] and row[COL_CUSTOMER_MAT] != customer:
        return False
    if material_pattern and not fnmatch.fnmatchcase(row[COL_HEADER], material_pattern.upper()):
        return False
    return True


def scan_matches(grid, required_types, any_of_types, cols, limit=1, usage=REQUIRED_USAGE,
                 check_types=True, customer=None, material_pattern=None,
                 exclude_materials=None):
    """Baca baris dari atas. Kumpulkan header yang cocok, BERHENTI setelah
    dapat `limit` header (tidak baca semua baris).
    exclude_materials = material yang dilewati (mis. sudah dicek dan tidak punya routing).
    Anggapan: baris 1 header berurutan (tidak terpencar).
    Return (list_of_items_per_header, header_dicek, baris_dibaca)."""
    matches, current_key, items, checked, rows_read = [], None, [], 0, 0

    for row in iter_alv(grid, cols):
        row = {c: row.get(c, "") for c in READ_COLS}   # kolom hilang -> ""
        rows_read += 1
        if not row[COL_HEADER] or not row_allowed(row, customer, material_pattern):
            continue
        if exclude_materials and row[COL_HEADER].upper() in exclude_materials:
            continue                                   # sudah pernah dicek -> lewati
        key = (row[COL_HEADER], row[COL_BOM_NO], row[COL_ALT_BOM], row[COL_USAGE])
        if key != current_key:
            # header berganti -> header sebelumnya sudah lengkap, cek
            if items:
                checked += 1
                if is_match(items, required_types, any_of_types, usage, check_types):
                    matches.append(items)
                    if len(matches) >= limit:
                        return matches, checked, rows_read - 1
            current_key, items = key, []
        items.append(row)

    # header terakhir di tabel
    if items:
        checked += 1
        if is_match(items, required_types, any_of_types, usage, check_types):
            matches.append(items)
    if not matches:
        raise SapNoData(
            f"Tidak ada header usage {usage} dengan {sorted(required_types)} + salah satu "
            f"{sorted(any_of_types)} ({checked} header, {rows_read} baris dicek)"
        )
    return matches, checked, rows_read


def posnr(row):
    """'0010' -> 10 untuk urutan item."""
    try:
        return int(row[COL_ITEM])
    except ValueError:
        return 999999


def summarize(items, max_items):
    """Ringkasan 1 header (dipakai untuk daftar kandidat)."""
    first = items[0]
    extra = sorted(items, key=posnr)[max_items:]     # item ke-(max+1) dst, urut POSNR
    return {
        "material": first[COL_HEADER],
        "alt_bom": first[COL_ALT_BOM],
        "usage": first[COL_USAGE],
        "bom_number": first[COL_BOM_NO],
        "item_count": len(items),
        "over_limit": len(items) > max_items,
        "items_to_delete": [r[COL_ITEM] for r in extra],
    }


def collect_filter_fields(obj, found=None):
    """Kumpulkan semua field nilai filter (%%DYNnnn-LOW) + label-nya di popup.
    Return list (nomor, field, teks_label), urut nomor."""
    if found is None:
        found = {"fields": {}, "labels": {}}
    for child in to_list(obj.Children):
        name = child.Name
        if child.Type in ("GuiTextField", "GuiCTextField") and name.startswith("%%DYN") \
                and name.endswith("-LOW"):
            found["fields"][name[5:8]] = child                      # '%%DYN002-LOW' -> '002'
        elif name.startswith("%_%%DYN") and name.endswith("_%_APP_%-TEXT"):
            found["labels"][name[7:10]] = getattr(child, "Text", "")  # judul kolom
        try:
            if child.ContainerType:
                collect_filter_fields(child, found)
        except Exception:
            pass
    return sorted((no, fld, found["labels"].get(no, "")) for no, fld in found["fields"].items())


def column_titles(grid, column):
    """Semua judul kolom (pendek + tooltip) untuk dicocokkan dengan label popup."""
    titles = []
    for getter in ("GetDisplayedColumnTitle", "GetColumnTooltip"):
        try:
            text = getattr(grid, getter)(column).strip()
            if text:
                titles.append(text.lower())
        except Exception:
            pass
    return titles


def pick_filter_field(fields, titles):
    """Pilih field yang labelnya cocok dengan judul kolom.
    1 field saja -> pakai itu. Tidak ada yg cocok -> field TERAKHIR (kolom baru selalu ditambah di akhir)."""
    if len(fields) == 1:
        return fields[0][1]
    for _, fld, label in fields:                       # cocok persis
        if label.strip().lower() in titles:
            return fld
    for _, fld, label in fields:                       # cocok awalan (judul ALV terpotong)
        lab = label.strip().lower()
        if lab and any(lab.startswith(t) or t.startswith(lab) for t in titles):
            return fld
    return fields[-1][1]


def top_window(s):
    """Window paling atas (wnd[1], wnd[2], ...)."""
    return find(s, f"wnd[{s.Children.Count - 1}]")


def filter_column(s, grid, column, value):
    """Filter ALV: kolom `column` = `value` (boleh pakai *, mis. 'SMC*').
    Kolom dipilih dulu -> Set Filter -> popup nilai. Kalau sudah ada filter lain,
    popup berisi beberapa field (DYN001, DYN002, ...) -> dipilih lewat label.
    Return grid baru (sudah terfilter)."""
    grid.selectColumn(column)                # pilih 1 kolom
    find(s, BTN_SET_FILTER).press()          # Set Filter (Ctrl+F5)
    wait(s)

    if not has_popup(s):
        raise SapError(f"Popup filter tidak muncul untuk kolom {column}")
    popup = top_window(s)
    fields = collect_filter_fields(popup)
    if not fields:
        title = popup.Text
        close_popup(s, key=12)               # Cancel
        raise SapError(
            f"Popup '{title}' tidak berisi field nilai filter. Kemungkinan kolom {column} "
            f"tidak terpilih (muncul dialog pilih kolom). Rekam ulang & kirim VBS-nya."
        )
    field = pick_filter_field(fields, column_titles(grid, column))
    log.info(f"Filter {column}: field {field.Name} dari {[(n, l) for n, _, l in fields]}")
    field.text = value
    wnd = popup.Id.split("/")[-1]            # mis. 'wnd[1]' atau 'wnd[2]'
    press(s, f"{wnd}/tbar[0]/btn[0]")        # OK / Execute (dari rekaman)
    grid = find(s, GRID_ID, required=False) or find_grid(find(s, "wnd[0]/usr"))
    log.info(f"Filter {column} = {value}: {grid.RowCount} baris")
    return grid


def filter_material(s, grid, material):
    """Filter ALV kolom Material = material. Return jumlah baris hasil filter."""
    return filter_column(s, grid, COL_HEADER, material).RowCount


def find_bom_header(s, plant, required_types=None, any_of_types=None,
                    max_items=MAX_ITEMS, apply_filter=True, max_candidates=1,
                    usage=REQUIRED_USAGE, customer=None, material_pattern=None,
                    check_types=True, exclude_materials=None):
    """Cari header BOM yang cocok (berhenti setelah `max_candidates` ketemu),
    filter ALV ke kandidat pertama, hitung komponen.
    "candidates" = daftar cadangan kalau kandidat pertama gagal di langkah berikutnya.
    exclude_materials = material yang dilewati saat memindai (default: tidak ada)."""
    required_types = set(required_types or REQUIRED_TYPES)
    any_of_types = set(any_of_types or ANY_OF_TYPES)
    exclude_materials = {m.upper() for m in exclude_materials} if exclude_materials else None

    grid = open_report(s, plant)
    log.info(f"{TCODE} plant {plant}: total {grid.RowCount} baris di tabel")

    cols = check_columns(grid)

    # filter ALV dulu (cepat, dikerjakan SAP) -> baris yang dibaca jauh lebih sedikit
    if customer:
        if COL_CUSTOMER_MAT not in cols:
            raise SapError(f"Kolom {COL_CUSTOMER_MAT} (Customer - header material) tidak ada.")
        grid = filter_column(s, grid, COL_CUSTOMER_MAT, customer)
    if material_pattern:
        grid = filter_column(s, grid, COL_HEADER, material_pattern)
    if (customer or material_pattern) and grid.RowCount == 0:
        raise SapNoData(f"Plant {plant}: tidak ada data customer {customer} / material {material_pattern}")

    matches, checked, rows_read = scan_matches(
        grid, required_types, any_of_types, cols, limit=max_candidates, usage=usage,
        check_types=check_types, customer=customer, material_pattern=material_pattern,
        exclude_materials=exclude_materials)
    candidates = [summarize(items, max_items) for items in matches]
    for c in candidates:
        log.info(f"Kandidat: {c['material']} (alt {c['alt_bom']}), {c['item_count']} komponen")
    log.info(f"Dicek {checked} header / {rows_read} baris, dapat {len(candidates)} kandidat")

    items = matches[0]
    first = items[0]
    material = first[COL_HEADER]
    item_count = len(items)

    filtered_count = None
    if apply_filter:
        filtered_count = filter_material(s, grid, material)
        log.info(f"Filter {material}: {filtered_count} baris")
        if filtered_count != item_count:
            # beda -> biasanya ada Alt. BOM lain untuk material yang sama
            log.warning(f"Jumlah beda: scan {item_count}, filter {filtered_count} "
                        f"(mungkin ada Alt BOM lain).")

    return {
        "plant": plant,
        **candidates[0],
        "base_qty": first[COL_BASE_QTY],
        "base_uom": first[COL_BASE_UOM],
        "filtered_count": filtered_count,
        "max_items": max_items,
        "components": [{
            "item": r[COL_ITEM],
            "component": r[COL_COMPONENT],
            "mtype": r[COL_COMP_MTYPE],
            "qty": r[COL_QTY],
            "unit": r[COL_UNIT],
        } for r in sorted(items, key=posnr)],
        "candidates": candidates,
        "headers_checked": checked,
        "rows_read": rows_read,
    }


def choose_plant_and_mode(plant=None, xiaomi=None):
    """Plant kosong -> dialog pilih plant. Plant SM11 & xiaomi belum diisi -> dialog Ya/Tidak.
    Return (plant, xiaomi) atau (None, False) kalau user Batal."""
    plant = (plant or "").upper()
    need_dialog = not plant or (plant in XIAOMI_PLANTS and xiaomi is None)
    if need_dialog:
        from dialogs import ask_choice, ask_yes_no   # tkinter, hanya kalau perlu dialog
    if not plant:
        plant = ask_choice("Pilih Plant", "Plant untuk YPP_BOM_ALL:", PLANTS)
        if not plant:
            return None, False
    if plant not in XIAOMI_PLANTS:
        return plant, False
    if xiaomi is None:
        xiaomi = ask_yes_no("Customer Xiaomi",
                            f"Plant {plant}: cari customer Xiaomi ({XIAOMI_CUSTOMER})?")
    return plant, bool(xiaomi)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plant", help="kosong = pilih lewat dialog")
    ap.add_argument("--xiaomi", action=argparse.BooleanOptionalAction, default=None,
                    help="SM11: --xiaomi / --no-xiaomi (kosong = tanya lewat dialog)")
    ap.add_argument("--required", nargs="+", help="tipe wajib, default ZCSF")
    ap.add_argument("--any-of", nargs="+", help="minimal salah satu, default ZCRM ZCSM")
    ap.add_argument("--max-items", type=int, default=MAX_ITEMS)
    ap.add_argument("--no-filter", action="store_true", help="jangan filter ALV di layar")
    ap.add_argument("--candidates", type=int, default=1, help="jumlah kandidat yang dikumpulkan")
    ap.add_argument("--customer", help="filter Customer - header material, mis. 1000000013")
    ap.add_argument("--pattern", help="filter Material, mis. SMC*")
    ap.add_argument("--no-type-check", action="store_true", help="jangan cek ZCSF + ZCRM/ZCSM")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--columns", action="store_true", help="tampilkan nama kolom ALV lalu berhenti")
    args = ap.parse_args()

    plant, xiaomi = choose_plant_and_mode(args.plant, args.xiaomi)
    if not plant:
        log.info("Dibatalkan user")
        return
    args.plant = plant
    if xiaomi:
        args.customer = args.customer or XIAOMI_CUSTOMER
        args.pattern = args.pattern or XIAOMI_MATERIAL_PATTERN
        args.no_type_check = True
        log.info(f"Plant {plant}, mode Xiaomi ({args.customer}, {args.pattern})")

    s = get_session(args.sysid, args.client)
    try:
        if args.columns:
            grid = open_report(s, args.plant)
            print(f"Jumlah baris: {grid.RowCount}")
            available = to_list(grid.ColumnOrder)
            for col in available:
                print(f"{col:<20} {grid.GetDisplayedColumnTitle(col)}")
            missing = [c for c in READ_COLS if c not in available]
            print(f"\nKolom yang dipakai script tapi TIDAK ADA: {missing or '-'}")
            return
        result = find_bom_header(s, args.plant, args.required, args.any_of,
                                 args.max_items, apply_filter=not args.no_filter,
                                 max_candidates=args.candidates,
                                 customer=args.customer, material_pattern=args.pattern,
                                 check_types=not args.no_type_check)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
