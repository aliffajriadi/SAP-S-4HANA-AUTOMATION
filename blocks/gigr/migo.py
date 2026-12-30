"""
blocks/gigr/migo.py - Blok: add_stock (MIGO, movement type 561)

Tambah stok BANYAK komponen sekaligus dalam satu dokumen:
Goods Receipt (A01) - Other (R10) - 561 (Init. entry of stock balance).
  1. Set jenis transaksi, referensi, movement type (tidak ikut pilihan terakhir user).
  2. Isi semua baris (material, qty, satuan, SLoc, plant) -> Enter -> semua batch -> Enter.
  3. Baca ulang SEMUA baris. Satu tidak cocok -> berhenti SEBELUM Save.
  4. Save, ambil nomor material document.
Satu baris ditolak SAP -> seluruh dokumen tidak terbentuk (tidak setengah jalan).
Lebih dari MAX_ROWS baris -> dipecah jadi beberapa dokumen, supaya tabel tidak di-scroll.

Blok ini MEMBUAT DOKUMEN di SAP (dibatalkan hanya lewat dokumen pembatalan), jadi:
  - default dry-run (dry-run tidak menyentuh SAP),
  - sistem di BLOCKED_SYSTEMS selalu ditolak.

Tes sendiri (dari folder utama):
  python -m blocks.gigr.migo --material DG470163080013001 --qty 1000 --uom PC --plant DG11 --sloc P001 --batch 2309270001
  (tambah --execute untuk posting sungguhan)
"""
import argparse
import json
import re
from decimal import Decimal, InvalidOperation

from sap_core import (SapError, check_success, close_popup, find, find_by_name, get_session, has_popup, log,
                      run_tcode, set_text, status_bar, to_list, vkey, wait)

TCODE = "MIGO"
# --- Nama field (dari capture). Dicari lewat nama: ID panjang & posisi kolom bisa berubah ---
CMB_ACTION = "GODYNPRO-ACTION"
CMB_REFERENCE = "GODYNPRO-REFDOC"
FLD_MOVEMENT = "GODEFAULT_TV-BWART"
FLD_HEADER_TEXT = "GOHEAD-BKTXT"
BTN_HEADER_TOGGLE = "BUTTON_HEADER_TOGGLE"
BTN_CLOSE_DETAIL = "BUTTON_ITEMDETAIL"            # hanya ada kalau Detail Data terbuka ("Close Detail Data")
TBL_ITEMS = "SAPLMIGOTV_GOITEM"
COL_MATERIAL_INPUT = "GOITEM-MAKTX"               # material diketik di kolom ini (sesuai rekaman)
COL_QTY = "GOITEM-ERFMG"
COL_UOM = "GOITEM-ERFME"
COL_SLOC_INPUT = "GOITEM-LGOBE"
COL_PLANT_INPUT = "GOITEM-NAME1"
COL_BATCH = "GOITEM-CHARG"
COL_MOVEMENT = "GOITEM-BWART"
COL_MATERIAL, COL_PLANT, COL_SLOC = "GOITEM-MATNR", "GOITEM-WERKS", "GOITEM-LGORT"

# --- Aturan bisnis ----------------------------------------------------------
ACTION = "A01"                                    # Goods Receipt
REFERENCE = "R10"                                 # Other
MOVEMENT_TYPE = "561"                             # Init. entry of stock balance
HEADER_TEXT = "ADD STOCK TESTING"
MAX_ROWS = 20                                     # maks baris per dokumen
TIP_TITLE = "TIP"                                 # popup petunjuk MIGO (login EN), aman ditutup
MAX_TIPS = 3
BLOCKED_SYSTEMS = ("S4P",)                        # produksi: tidak boleh posting stok dummy


# ============================================================================
# Baca / isi layar
# ============================================================================
def get_field(s, name, types=None):
    """Elemen berdasarkan nama. Tidak ada -> error jelas."""
    field = find_by_name(s, name, types=types) if types else find_by_name(s, name)
    if field is None:
        raise SapError(f"{TCODE}: field {name} tidak ditemukan di layar")
    return field


def open_items(s):
    """Tabel item + posisi tiap kolom. Panggil ulang setelah tiap Enter (kolom bisa bergeser).
    Return fungsi cell(row, column)."""
    table = get_field(s, TBL_ITEMS, types=("GuiTableControl",))
    names = [c.Name for c in to_list(table.Columns)]
    positions, reasons = {}, {}

    def cell(row, column):
        if column not in positions:               # nama sel dicek, bukan hanya nama kolom
            likely = [i for i, n in enumerate(names) if n.endswith(column)]
            for i in likely + [i for i in range(len(names)) if i not in likely]:
                try:
                    if table.GetCell(0, i).Name.endswith(column):
                        positions[column] = i
                        break
                    reasons[i] = f"nama sel {table.GetCell(0, i).Name}"
                except Exception as e:
                    reasons[i] = f"sel tidak terbaca: {e}"
            else:
                detail = "; ".join(f"posisi {i}: {reasons.get(i)}" for i in likely) or "kolom tidak tampil di layout"
                raise SapError(f"{TCODE}: sel {column} tidak ditemukan di tabel item ({detail})")
        return table.GetCell(row, positions[column])
    return cell


def set_cell(cell, row, column, value):
    try:
        cell(row, column).Text = value
    except SapError:
        raise
    except Exception as e:
        raise SapError(f"{TCODE}: tidak bisa mengisi baris {row + 1}, {column} = {value}: {e}")


def find_checkbox(parent):
    """Centang pertama di dalam popup, atau None."""
    for child in to_list(parent.Children):
        if getattr(child, "Type", "") == "GuiCheckBox":
            return child
        if getattr(child, "ContainerType", False):
            found = find_checkbox(child)
            if found is not None:
                return found
    return None


def close_tips(s):
    """Tutup popup "Tip" (muncul untuk user yang baru pakai MIGO di client itu).
    Hanya kalau judulnya Tip DAN ada centang "Skip this in future"; popup lain dibiarkan."""
    for _ in range(MAX_TIPS):
        if not has_popup(s) or find(s, "wnd[1]").Text.strip().upper() != TIP_TITLE:
            return
        checkbox = find_checkbox(find(s, "wnd[1]/usr"))
        if checkbox is None:
            return
        checkbox.selected = True                  # tidak muncul lagi di run berikutnya
        close_popup(s)
        log.info(f"{TCODE}: popup Tip ditutup")


def stop_on_popup(s, context):
    """MIGO menampilkan log error di popup -> jangan ditutup buta, tampilkan isinya.
    Pengecualian: popup Tip ditutup otomatis."""
    close_tips(s)
    if not has_popup(s):
        return
    texts = [find(s, "wnd[1]").Text]
    area = find(s, "wnd[1]/usr", required=False)
    if area is not None:
        texts += [(getattr(c, "Text", "") or "").strip() for c in to_list(area.Children)]
    raise SapError(f"{TCODE}: popup saat {context}: {' | '.join(t for t in texts if t)}")


def enter(s, context):
    vkey(s, 0)
    stop_on_popup(s, context)
    check_success(s, f"{TCODE} {context}")


def discard_changes(s):
    """Keluar MIGO TANPA save."""
    try:
        set_text(s, "wnd[0]/tbar[0]/okcd", "/n")
        vkey(s, 0)
        if has_popup(s):
            log.warning(f"Popup saat keluar MIGO: '{find(s, 'wnd[1]').Text}' -> cek manual, JANGAN save")
        else:
            log.warning("Keluar MIGO tanpa save")
    except Exception as e:
        log.error(f"Gagal keluar otomatis: {e}. Keluar manual dengan /n, JANGAN save.")


# ============================================================================
# Angka
# ============================================================================
def format_qty(qty, decimal):
    """Decimal(0.5) -> '0.5' / '0,5' sesuai tanda desimal user SAP. Tanpa pemisah ribuan."""
    text = format(qty.normalize(), "f")
    return text.replace(".", decimal)


def read_qty(text, decimal):
    """'1,000.000' -> Decimal(1000)."""
    value = text.replace(" ", "").replace("," if decimal == "." else ".", "").replace(decimal, ".")
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


# ============================================================================
# Langkah
# ============================================================================
def set_transaction(s):
    """A01 / R10 / 561. Dibaca ulang, karena salah jenis = salah posting."""
    for name, key in ((CMB_ACTION, ACTION), (CMB_REFERENCE, REFERENCE)):
        if get_field(s, name).key != key:
            get_field(s, name).key = key
            stop_on_popup(s, f"pilih {key}")
    current = get_field(s, FLD_MOVEMENT).Text.strip()
    if current != MOVEMENT_TYPE:                  # default beda per client / user
        log.info(f"{TCODE}: movement type '{current}' -> {MOVEMENT_TYPE}")
        get_field(s, FLD_MOVEMENT).Text = MOVEMENT_TYPE
        enter(s, f"isi movement type {MOVEMENT_TYPE}")
    actual = (get_field(s, CMB_ACTION).key, get_field(s, CMB_REFERENCE).key,
              get_field(s, FLD_MOVEMENT).Text.strip())
    if actual != (ACTION, REFERENCE, MOVEMENT_TYPE):
        raise SapError(f"{TCODE}: jenis transaksi {actual}, seharusnya "
                       f"{(ACTION, REFERENCE, MOVEMENT_TYPE)}. Tidak ada yang diposting.")


def close_detail(s):
    """Tutup Detail Data di bawah tabel (posisi terakhir diingat SAP per user / client).
    Kalau terbuka, tabel hanya tampil beberapa baris dan selnya bisa tidak terbaca."""
    button = find_by_name(s, BTN_CLOSE_DETAIL, types=("GuiButton",))
    if button is None:
        return
    button.press()
    wait(s)
    stop_on_popup(s, "tutup Detail Data")
    if find_by_name(s, BTN_CLOSE_DETAIL, types=("GuiButton",)) is not None:
        raise SapError(f"{TCODE}: Detail Data tidak bisa ditutup. Tutup manual, lalu jalankan lagi.")
    log.info(f"{TCODE}: Detail Data ditutup")


def set_header_text(s):
    if find_by_name(s, FLD_HEADER_TEXT) is None:  # header sedang tertutup -> buka
        get_field(s, BTN_HEADER_TOGGLE, types=("GuiButton",)).press()
        stop_on_popup(s, "buka header")
    get_field(s, FLD_HEADER_TEXT).Text = HEADER_TEXT


def fix_row_movement(cell, row):
    """Default movement type beda per client -> baris yang bukan 561 diubah ke 561.
    Sel terkunci -> tidak error di sini; verify_items yang menghentikan sebelum Save."""
    try:
        current = (cell(row, COL_MOVEMENT).Text or "").strip()
    except Exception as e:                        # baris masih kosong: ikut 561 dari header, dicek verify_items
        log.warning(f"{TCODE}: movement type baris {row + 1} belum terbaca: {e}")
        return
    if current == MOVEMENT_TYPE:
        return
    try:
        cell(row, COL_MOVEMENT).Text = MOVEMENT_TYPE
        log.info(f"{TCODE}: movement type baris {row + 1} diubah '{current}' -> {MOVEMENT_TYPE}")
    except Exception as e:
        log.warning(f"{TCODE}: movement type baris {row + 1} ('{current}') tidak bisa diubah: {e}")


def fill_items(s, items, decimal):
    """Isi semua baris -> Enter -> isi semua batch -> Enter."""
    cell = open_items(s)
    for row, item in enumerate(items):
        fix_row_movement(cell, row)
        set_cell(cell, row, COL_MATERIAL_INPUT, item["material"])
        set_cell(cell, row, COL_QTY, format_qty(item["qty"], decimal))
        set_cell(cell, row, COL_UOM, item["uom"])
        set_cell(cell, row, COL_SLOC_INPUT, item["sloc"])
        set_cell(cell, row, COL_PLANT_INPUT, item["plant"])
    enter(s, f"isi {len(items)} material")
    if any(item["batch"] for item in items):
        cell = open_items(s)
        for row, item in enumerate(items):
            if item["batch"]:
                set_cell(cell, row, COL_BATCH, item["batch"])
        enter(s, "isi batch")


def verify_items(s, items, decimal):
    """Semua baris di layar harus sama dengan yang diminta. Beda -> error sebelum Save."""
    cell = open_items(s)
    problems = []
    for row, item in enumerate(items):
        def text(column):
            return (cell(row, column).Text or "").strip().upper()
        wrong = []
        if text(COL_MOVEMENT) != MOVEMENT_TYPE:
            wrong.append(f"movement type '{text(COL_MOVEMENT)}'")
        if read_qty(text(COL_QTY), decimal) != item["qty"]:
            wrong.append(f"qty '{text(COL_QTY)}' (seharusnya {item['qty']})")
        if text(COL_UOM) != item["uom"]:
            wrong.append(f"satuan '{text(COL_UOM)}' (seharusnya {item['uom']})")
        if item["batch"] and text(COL_BATCH) != item["batch"]:
            wrong.append(f"batch '{text(COL_BATCH)}' (seharusnya {item['batch']})")
        for column, key in ((COL_MATERIAL, "material"), (COL_PLANT, "plant"), (COL_SLOC, "sloc")):
            shown = text(column)
            if shown and shown != item[key]:      # kosong = SAP tidak menampilkan, bukan salah
                wrong.append(f"{key} '{shown}' (seharusnya {item[key]})")
        if wrong:
            problems.append(f"baris {row + 1} {item['material']}: {', '.join(wrong)}")
    if problems:
        raise SapError(f"{TCODE}: isi baris tidak cocok. Tidak ada yang diposting.\n" + "\n".join(problems))


def post(s):
    """Save -> nomor material document."""
    vkey(s, 11)
    try:
        stop_on_popup(s, "Save")
        check_success(s, f"{TCODE} Save")
        msg_type, msg_text = status_bar(s)
        number = re.search(r"\b\d{10}\b", msg_text)
        if msg_type != "S" or not number:
            raise SapError(f"{TCODE}: nomor dokumen tidak terbaca. Pesan: [{msg_type}] {msg_text}")
    except SapError as e:                         # layar dibiarkan, supaya user bisa melihatnya
        raise SapError(f"{e}\nCek MB51 dulu sebelum menjalankan ulang.")
    return number.group(0), msg_text


def merge_items(items):
    """Rapikan + cek data. Material, plant, SLoc, dan batch sama -> satu baris, qty dijumlah."""
    merged = {}
    for raw in items:
        item = {k: str(raw.get(k) or "").strip().upper()
                for k in ("material", "uom", "plant", "sloc", "batch")}
        try:
            qty = Decimal(str(raw["qty"]))
        except InvalidOperation:
            raise SapError(f"{TCODE} {item['material']}: qty tidak valid: '{raw['qty']}'")
        empty = [k for k in ("material", "uom", "plant", "sloc") if not item[k]]
        if empty or not qty.is_finite() or qty <= 0:
            raise SapError(f"{TCODE} {item['material']}: data tidak lengkap: {empty or 'qty harus > 0'}")
        key = tuple(item.values())
        merged.setdefault(key, {**item, "qty": Decimal(0)})["qty"] += qty
    return list(merged.values())


def add_stock(s, items, decimal=".", dry_run=True, on_posted=None):
    """Tambah stok banyak material (561), satu dokumen per MAX_ROWS baris.
    items   : list {material, qty, uom, plant, sloc, batch}. batch kosong hanya untuk
              material tanpa batch management (selain itu SAP menolak: "Enter Batch").
    on_posted(documents) dipanggil tiap dokumen terbentuk (untuk langsung disimpan).
    dry_run=True: tidak menyentuh SAP. Return list dokumen."""
    system = str(s.Info.SystemName).strip().upper()
    if system in BLOCKED_SYSTEMS:
        raise SapError(f"{TCODE}: sistem {system} diblokir. Tambah stok dummy hanya untuk QA/DEV.")
    waiting, documents = merge_items(items), []
    while waiting:
        capacity = MAX_ROWS
        if not dry_run:
            run_tcode(s, TCODE)
            try:
                stop_on_popup(s, "buka MIGO")
                set_transaction(s)
                set_header_text(s)
                close_detail(s)
                table = get_field(s, TBL_ITEMS, types=("GuiTableControl",))
                capacity = min(MAX_ROWS, table.VisibleRowCount)
                if capacity < 1:
                    raise SapError(f"{TCODE}: tabel item tidak terlihat di layar")
                fill_items(s, waiting[:capacity], decimal)
                verify_items(s, waiting[:capacity], decimal)
            except SapError:
                discard_changes(s)
                raise
        rows, waiting = waiting[:capacity], waiting[capacity:]
        number, message = ("", "dry-run: tidak diposting") if dry_run else post(s)
        for r in rows:
            log.info(f"{'[DRY-RUN] ' if dry_run else ''}{TCODE} 561: {r['material']} +{r['qty']} "
                     f"{r['uom']}, batch {r['batch'] or '(kosong)'}")
        if number:
            log.info(f"{TCODE}: dokumen {number}, {len(rows)} baris")
        documents.append({"document": number, "message": message, "movement_type": MOVEMENT_TYPE,
                          "dry_run": dry_run, "items": [{**r, "qty": float(r["qty"])} for r in rows]})
        if on_posted:
            on_posted(documents)
    return documents


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--material", required=True)
    ap.add_argument("--qty", required=True)
    ap.add_argument("--uom", default="PC")
    ap.add_argument("--plant", required=True)
    ap.add_argument("--sloc", required=True)
    ap.add_argument("--batch", default="", help="wajib untuk material yang pakai batch")
    ap.add_argument("--decimal", choices=[".", ","], default=".", help="tanda desimal user SAP")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--execute", action="store_true", help="posting sungguhan (default dry-run)")
    args = ap.parse_args()
    try:
        s = get_session(args.sysid, args.client)
        item = {"material": args.material, "qty": args.qty, "uom": args.uom, "plant": args.plant,
                "sloc": args.sloc, "batch": args.batch}
        result = add_stock(s, [item], args.decimal, dry_run=not args.execute)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()