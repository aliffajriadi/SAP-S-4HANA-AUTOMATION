"""
blocks/bom/mm03.py - Blok: read_material_info (MM03)

Ambil data dari MM03 -> Basic data 1 -> Additional Fields:
  Material Cust. Code (MARA-ZMATNR) -> xm_code  (untuk API planned order)
  Project Code        (MARA-ZPRJT)  -> project  (untuk API planned order)
  Customer            (MARA-ZKUNNR) -> customer (cek Xiaomi atau bukan)
  Model               (MARA-ZMODEL) -> model    (info)

Hanya MEMBACA, tidak mengubah data.

Tes sendiri (dari folder utama):
  python -m blocks.bom.mm03 --material 950K11AJ0001
"""
import argparse
import json

from sap_core import (SapError, check_success, find, find_by_name, get_session,
                      has_popup, log, press, run_tcode, set_text, vkey)

# --- ID dari rekaman VBS ----------------------------------------------------
TCODE = "MM03"
FLD_MATERIAL = "wnd[0]/usr/ctxtRMMG1-MATNR"
TBL_VIEWS = "wnd[1]/usr/tblSAPLMGMMTC_VIEW"      # popup pilih view
BTN_VIEWS_OK = "wnd[1]/tbar[0]/btn[0]"
VIEW_BASIC_DATA_1 = "basic data 1"               # dicari lewat teks, bukan nomor baris

# Nama field di Basic data 1 (dari capture; dicari lewat nama, bukan ID panjang)
FIELDS = {
    "xm_code": "MARA-ZMATNR",     # Material Cust. Code
    "project": "MARA-ZPRJT",      # Project Code
    "customer": "MARA-ZKUNNR",    # Customer
    "model": "MARA-ZMODEL",       # Model
    "description": "MAKT-MAKTX",  # Deskripsi material
}
REQUIRED = ("xm_code", "project", "customer")


def find_view_row(table, view_text):
    """Cari nomor baris view (mis. 'Basic data 1') di popup pilih view.
    Return index baris absolut, atau None."""
    for r in range(table.VisibleRowCount):
        for c in range(table.Columns.Count):
            try:
                text = table.GetCell(r, c).Text.strip().lower()
            except Exception:
                continue
            if text == view_text:
                return table.verticalScrollbar.position + r
    return None


def select_basic_data_1(s):
    """Popup pilih view -> centang Basic data 1 -> OK.
    Kalau popup tidak muncul (setting user langsung buka view) -> lanjut saja."""
    if not has_popup(s):
        return
    table = find(s, TBL_VIEWS, required=False)
    if table is None:
        raise SapError(f"Popup tidak terduga di MM03: '{find(s, 'wnd[1]').Text}'")
    row = find_view_row(table, VIEW_BASIC_DATA_1)
    if row is None:
        log.warning("Teks 'Basic data 1' tidak ketemu di popup view -> pakai baris 0 (rekaman)")
        row = 0
    table.getAbsoluteRow(row).selected = True
    press(s, BTN_VIEWS_OK)


def read_material_info(s, material):
    """Buka MM03 Basic data 1, baca field Additional Fields. Return dict."""
    material = material.upper()
    run_tcode(s, TCODE)
    set_text(s, FLD_MATERIAL, material)
    vkey(s, 0)                                   # Enter
    check_success(s, f"{TCODE} {material}")
    select_basic_data_1(s)
    check_success(s, f"{TCODE} {material} Basic data 1")

    info = {"material": material}
    for key, field_name in FIELDS.items():
        field = find_by_name(s, field_name)
        info[key] = field.Text.strip() if field is not None else ""

    missing = [k for k in REQUIRED if not info[k]]
    if missing:
        raise SapError(f"{TCODE} {material}: field kosong / tidak ketemu: {missing}")
    log.info(f"{TCODE} {material}: customer {info['customer']}, "
             f"project {info['project']}, xm_code {info['xm_code']}")
    vkey(s, 3)                                   # Back
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--material", required=True)
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    s = get_session(args.sysid, args.client)
    try:
        print(json.dumps(read_material_info(s, args.material), indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
