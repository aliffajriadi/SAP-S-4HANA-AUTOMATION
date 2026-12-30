"""
blocks/confirmation/operations.py - Blok: read_production_operation (CO03 > Operations)

Cari operasi yang dikonfirmasi: control key BUKAN QM (0010 ZP03 dipakai, 9000 QM01 dilewati).
Hasilnya harus tepat satu, selain itu berhenti dan daftarnya ditampilkan.
Hanya MEMBACA, tidak mengubah data SAP.

Tes sendiri (dari folder project):
  python -m blocks.confirmation.operations --pro-number 1100021844
"""
import argparse
import json

from blocks.gigr.co02 import check_pro_number
from sap_core import (SapError, check_success, find, get_session, has_popup, log, press, read_table,
                      run_tcode, set_text, vkey)

# --- ID dari rekaman VBS + capture ------------------------------------------
TCODE = "CO03"
FLD_ORDER = "wnd[0]/usr/ctxtCAUFVD-AUFNR"
BTN_OPERATIONS = "wnd[0]/tbar[1]/btn[5]"
TXT_ORDER_SHOWN = "wnd[0]/usr/subORD_HEADER:SAPLCOVG:0801/txtPSFC_DISP-AUFNR"
TBL_OPERATIONS = "wnd[0]/usr/tblSAPLCOVGTCTRL_0100"
OPERATION_COLS = {"operation": "AFVGD-VORNR", "control_key": "AFVGD-STEUS", "description": "AFVGD-LTXA1"}

# --- Aturan bisnis ----------------------------------------------------------
QM_PREFIX = "QM"                                  # control key inspeksi: tidak dikonfirmasi


def read_operations(s, pro_number):
    """Semua operasi PRO: list {operation, control_key, description}."""
    run_tcode(s, TCODE)
    set_text(s, FLD_ORDER, pro_number)
    vkey(s, 0)
    if has_popup(s):
        raise SapError(f"{TCODE}: popup saat buka PRO {pro_number}: '{find(s, 'wnd[1]').Text}'")
    check_success(s, f"buka PRO {pro_number}")
    press(s, BTN_OPERATIONS)
    if has_popup(s):
        raise SapError(f"{TCODE}: popup saat buka Operations: '{find(s, 'wnd[1]').Text}'")
    check_success(s, f"operasi PRO {pro_number}")
    shown = find(s, TXT_ORDER_SHOWN).Text.strip()
    if shown.lstrip("0") != pro_number.lstrip("0"):
        raise SapError(f"{TCODE} menampilkan PRO {shown}, bukan {pro_number}")
    return [{k: row[k] for k in OPERATION_COLS} for row in read_table(s, TBL_OPERATIONS, OPERATION_COLS)]


def pick_operation(rows, pro_number):
    """Satu-satunya operasi yang bukan QM. Return teks 4 digit, mis. '0010'."""
    listing = "\n".join(f"- {r['operation']} {r['control_key'] or '(control key kosong)'} {r['description']}"
                        for r in rows) or "- (tidak ada operasi)"
    if any(not r["control_key"] for r in rows):
        raise SapError(f"PRO {pro_number}: ada operasi yang control key-nya tidak terbaca:\n{listing}")
    found = [r for r in rows if not r["control_key"].upper().startswith(QM_PREFIX)]
    if len(found) != 1:
        raise SapError(f"PRO {pro_number}: operasi bukan {QM_PREFIX} ada {len(found)}, harus tepat 1:\n{listing}")
    return found[0]["operation"].zfill(4)


def read_production_operation(s, pro_number):
    """Nomor operasi untuk PP006 kolom VORNR."""
    pro_number = check_pro_number(pro_number)
    operation = pick_operation(read_operations(s, pro_number), pro_number)
    log.info(f"{TCODE} PRO {pro_number}: operasi {operation}")
    return operation


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro-number", required=True)
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        operation = read_production_operation(get_session(args.sysid, args.client), args.pro_number)
        print(json.dumps({"pro_number": args.pro_number, "operation": operation}, indent=2))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()