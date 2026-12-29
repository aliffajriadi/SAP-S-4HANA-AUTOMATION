"""
blocks/bom/cs02.py - Blok: trim_bom_items (CS02)

Aturan bisnis:
  Kalau jumlah item komponen BOM > max_items (default 18),
  hapus item ke-(max_items+1) dst. Urutan = nomor item (POSNR), kecil -> besar.
  Contoh max 18: item urutan ke-19, 20, ... dihapus (sekaligus), lalu Save.
  Kalau CS02 muncul popup saat buka BOM -> BomPopupError (main.py coba material lain).

Blok ini TIDAK memanggil blok lain. Alur lengkap ada di main.py.

Tes sendiri (dari folder utama):
  python -m blocks.bom.cs02 --material 47016390900400 --plant DG11 --alt-bom 1 --dry-run
"""
import argparse
import json

from sap_core import (SapError, check_success, close_popup, find, get_session, has_popup,
                      log, press, read_table, run_tcode, select_table_row,
                      set_text, status_bar, to_list, vkey)

# --- ID dari rekaman VBS ----------------------------------------------------
TCODE = "CS02"
FLD_MATERIAL = "wnd[0]/usr/ctxtRC29N-MATNR"
FLD_PLANT = "wnd[0]/usr/ctxtRC29N-WERKS"
FLD_USAGE = "wnd[0]/usr/ctxtRC29N-STLAN"
# Alt. BOM TIDAK ada di rekaman. Prefix (ctxt/txt) beda-beda -> dicari via nama field
FLD_ALT_BOM_NAME = "RC29N-STLAL"

TBL_ITEMS = "wnd[0]/usr/tabsTS_ITOV/tabpTCMA/ssubSUBPAGE:SAPLCSDI:0152/tblSAPLCSDITCMAT"
BTN_DELETE = "wnd[0]/tbar[1]/btn[14]"            # Delete item
BTN_CONFIRM_YES = "wnd[1]/usr/btnSPOP-OPTION1"   # popup konfirmasi: Yes

# Kolom table control (nama field)
COL_ITEM = "RC29P-POSNR"       # dari rekaman
COL_COMPONENT = "RC29P-IDNRK"  # Component. Baris kosong di bawah punya nomor item
                               # usulan (0050, 0060...) tapi component kosong -> dilewati
COL_ITEM_CAT = "RC29P-POSTP"   # ICt (L stok, T teks, N non-stock, ...)
FLD_ENTRY_TOTAL = "wnd[0]/usr/txtRC29P-ENTRY"   # "Entry 1 / 4" -> angka 4 = jumlah item

# --- Aturan bisnis ----------------------------------------------------------
MAX_ITEMS = 18


class BomPopupError(SapError):
    """CS02 menampilkan popup saat buka BOM -> material ini dilewati."""


def popup_text(s):
    """Ambil judul + isi teks popup wnd[1] (untuk log)."""
    if not has_popup(s):
        return ""
    popup = find(s, "wnd[1]")
    texts = []
    usr = find(s, "wnd[1]/usr", required=False)
    if usr is not None:
        for child in to_list(usr.Children):
            text = getattr(child, "Text", "").strip()
            if text:
                texts.append(text)
    return f"{popup.Text}: {' '.join(texts)}".strip()


def item_sort_key(row):
    """'0010' -> 10. Nomor aneh ditaruh paling akhir."""
    try:
        return int(row["item"])
    except ValueError:
        return 999999


def find_field_by_name(s, name, container="wnd[0]/usr"):
    """Cari field INPUT di layar berdasarkan nama (mis. 'RC29N-STLAL'), apa pun prefix-nya.
    Label (lbl...) dengan nama sama dilewati."""
    for child in to_list(find(s, container).Children):
        if child.Name == name and child.Type in ("GuiTextField", "GuiCTextField"):
            return child
    return None


def open_bom(s, material, plant, usage, alt_bom=None):
    """Buka CS02 sampai layar item overview."""
    run_tcode(s, TCODE)
    set_text(s, FLD_MATERIAL, material)
    set_text(s, FLD_PLANT, plant)
    set_text(s, FLD_USAGE, usage)
    if alt_bom:
        field = find_field_by_name(s, FLD_ALT_BOM_NAME)
        if field is None:
            raise SapError(f"Field Alt. BOM ({FLD_ALT_BOM_NAME}) tidak ada di layar awal CS02. "
                           f"Rekam ulang: isi Alternative BOM di CS02, kirim VBS-nya.")
        log.info(f"Alt. BOM field: {field.Id}")
        field.text = alt_bom
    vkey(s, 0)                                  # Enter

    # warning (W) di status bar -> Enter lagi untuk lanjut
    msg_type, msg_text = status_bar(s)
    if msg_type == "W":
        log.warning(f"CS02 warning: {msg_text} -> Enter")
        vkey(s, 0)
    check_success(s, f"{TCODE} buka BOM {material}")

    if has_popup(s):
        text = popup_text(s)
        close_popup(s)                           # tutup popup (Enter)
        raise BomPopupError(f"{material}: popup di CS02 -> {text}")
    if find(s, TBL_ITEMS, required=False) is None:
        raise SapError(f"Layar item BOM tidak muncul untuk {material} / {plant}")


def read_items(s):
    """Baca semua item BOM (scroll otomatis)."""
    # Baris kosong di bawah punya nomor item usulan tapi component & ICt kosong.
    # Item asli = component terisi ATAU item category terisi (mis. item teks 'T').
    rows = read_table(s, TBL_ITEMS, {"item": COL_ITEM, "component": COL_COMPONENT,
                                     "category": COL_ITEM_CAT}, key_col="item")
    rows = [r for r in rows if r["component"] or r["category"]]
    item_numbers = [r["item"] for r in rows]
    duplicates = sorted({i for i in item_numbers if item_numbers.count(i) > 1})
    if duplicates:
        raise SapError(f"Nomor item dobel terbaca: {duplicates}. Baca tabel tidak aman -> STOP.")
    return rows


def delete_items(s, rows_to_delete):
    """Centang SEMUA baris yang mau dihapus sekaligus -> Delete 1x -> Yes.
    (seperti rekaman: pilih baris 9,10,11 lalu Delete)"""
    table = find(s, TBL_ITEMS)
    first_row = min(r["_row"] for r in rows_to_delete)
    table.verticalScrollbar.position = first_row        # scroll ke baris pertama yg dihapus
    for r in rows_to_delete:
        table = find(s, TBL_ITEMS)                      # ambil ulang (aman setelah scroll)
        top = table.verticalScrollbar.position
        if not (top <= r["_row"] < top + table.VisibleRowCount):
            select_table_row(s, TBL_ITEMS, r["_row"])   # di luar layar -> scroll dulu
        else:
            table.getAbsoluteRow(r["_row"]).selected = True
    press(s, BTN_DELETE)                                # Delete item (Shift+F2)
    if find(s, BTN_CONFIRM_YES, required=False) is not None:
        press(s, BTN_CONFIRM_YES)                       # "Yes" hapus
    check_success(s, "hapus item")


def discard_changes(s):
    """Keluar CS02 TANPA save (dipakai kalau ada error setelah mulai hapus)."""
    try:
        set_text(s, "wnd[0]/tbar[0]/okcd", "/n")
        vkey(s, 0)
        if has_popup(s):
            log.warning(f"Popup saat keluar: '{find(s, 'wnd[1]').Text}' -> cek manual, JANGAN save")
        else:
            log.warning("Keluar CS02 tanpa save (perubahan dibuang)")
    except Exception as e:
        log.error(f"Gagal keluar otomatis: {e}. Keluar manual dengan /n, pilih No kalau ditanya save.")


def trim_bom_items(s, material, plant, usage="1", alt_bom=None,
                   max_items=MAX_ITEMS, dry_run=False, expected_count=None):
    """Hapus item ke-(max_items+1) dst kalau item > max_items."""
    material, plant = material.upper(), plant.upper()
    open_bom(s, material, plant, usage, alt_bom)

    rows = sorted(read_items(s), key=item_sort_key)
    item_count = len(rows)

    # cek silang dengan angka "Entry x / N" di layar CS02
    entry = find(s, FLD_ENTRY_TOTAL, required=False)
    if entry is not None and entry.Text.strip().isdigit():
        entry_total = int(entry.Text.strip())
        if entry_total != item_count:
            vkey(s, 3)
            raise SapError(f"Baca tabel {item_count} item, layar CS02 bilang {entry_total}. STOP.")

    # pengaman: jumlah item CS02 harus sama dengan YPP_BOM_ALL
    if expected_count is not None and item_count != expected_count:
        vkey(s, 3)                               # Back, belum ada perubahan
        raise SapError(
            f"{material}: CS02 baca {item_count} item, YPP_BOM_ALL {expected_count} item. "
            f"Beda -> STOP, tidak ada yang dihapus. Cek Alt BOM / tanggal validitas."
        )
    to_delete = rows[max_items:]                 # urutan ke-19 dst
    log.info(f"{material}: {item_count} item, batas {max_items}, "
             f"akan dihapus {len(to_delete)}")

    result = {
        "material": material,
        "plant": plant,
        "usage": usage,
        "alt_bom": alt_bom,
        "item_count_before": item_count,
        "max_items": max_items,
        "items_to_delete": [{"item": r["item"], "component": r.get("component", ""),
                             "category": r.get("category", "")}
                            for r in to_delete],
        "dry_run": dry_run,
    }

    if not to_delete:
        log.info("Item tidak lebih dari batas -> tidak ada yang dihapus")
        vkey(s, 3)                               # Back, tanpa perubahan
        result["message"] = "Tidak perlu hapus"
        return result

    if dry_run:
        log.info("DRY-RUN: tidak ada yang dihapus. Jalankan tanpa --dry-run untuk hapus.")
        vkey(s, 3)                               # Back, tanpa perubahan
        return result

    keep = {(r["item"], r["component"]) for r in rows[:max_items]}
    try:
        delete_items(s, to_delete)                      # hapus sekaligus
        after = read_items(s)
        after_set = {(r["item"], r["component"]) for r in after}
        # verifikasi: sisa = PERSIS item yang mau disimpan
        if after_set != keep:
            wrong = sorted(i for i, _ in after_set ^ keep)
            raise SapError(f"Hasil hapus tidak sesuai (item bermasalah: {wrong}).")
        remaining = len(after)
        log.info(f"Hapus {len(to_delete)} item: {[r['item'] for r in to_delete]} -> sisa {remaining}")
    except Exception:
        discard_changes(s)                       # error -> buang perubahan, TIDAK save
        raise

    vkey(s, 11)                                  # Save
    msg_type, msg_text = check_success(s, f"{TCODE} save")
    log.info(f"Save: [{msg_type}] {msg_text}")
    result.update({"item_count_after": remaining, "message": msg_text})
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--material", required=True)
    ap.add_argument("--plant", required=True)
    ap.add_argument("--usage", default="1")
    ap.add_argument("--alt-bom", help="opsional, Alt. BOM")
    ap.add_argument("--max-items", type=int, default=MAX_ITEMS)
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--dry-run", action="store_true", help="cek saja, jangan hapus/save")
    args = ap.parse_args()

    s = get_session(args.sysid, args.client)
    try:
        result = trim_bom_items(s, args.material, args.plant.upper(), args.usage, args.alt_bom,
                                args.max_items, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
