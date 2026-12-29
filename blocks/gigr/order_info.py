"""
blocks/gigr/order_info.py - Blok: read_order_info (CO03, layar header)

Baca status, Total Qty, Delivered (tab General), dan SLoc barang jadi (tab Goods Receipt).
Hanya MEMBACA, tidak mengubah data SAP.

Tes sendiri (dari folder project):
  python -m blocks.gigr.order_info --pro 1100143116
"""
import argparse
import json
import time

from blocks.gigr.check_stock import as_number, detect_decimal, parse_qty
from sap_core import SapError, check_success, find, get_session, has_popup, log, run_tcode, set_text, vkey

# --- ID dari capture CO03 ---------------------------------------------------
TCODE = "CO03"
FLD_ORDER = "wnd[0]/usr/ctxtCAUFVD-AUFNR"         # layar awal
TXT_ORDER = "wnd[0]/usr/txtPSFC_DISP-AUFNR"
TXT_MATERIAL = "wnd[0]/usr/ctxtCAUFVD-MATNR"
TXT_PLANT = "wnd[0]/usr/ctxtCAUFVD-WERKS"
TXT_SYSTEM_STATUS = "wnd[0]/usr/txtCAUFVD-STTXT"
TXT_USER_STATUS = "wnd[0]/usr/txtCAUFVD-ASTTX"
TAB_GENERAL = "wnd[0]/usr/tabsTABSTRIP_0115/tabpKOZE"
GENERAL = TAB_GENERAL + "/ssubSUBSCR_0115:SAPLCOKO1:0120"
TXT_TOTAL_QTY = GENERAL + "/txtCAUFVD-GAMNG"
TXT_UOM = GENERAL + "/ctxtCAUFVD-GMEIN"
TXT_SCRAP = GENERAL + "/txtCAUFVD-GASMG"          # hanya untuk mengenali tanda desimal
TXT_DELIVERED = GENERAL + "/txtCAUFVD-GWEMG"
TAB_RECEIPT = "wnd[0]/usr/tabsTABSTRIP_0115/tabpKOWE"
TXT_GR_SLOC = TAB_RECEIPT + "/ssubSUBSCR_0115:SAPLCOKO1:0190/ctxtAFPOD-LGORT"


def read_text(s, element_id):
    return (find(s, element_id).Text or "").strip()


def read_order_info(s, pro_number):
    """Data header PRO dari CO03."""
    pro_number = str(pro_number).strip()
    run_tcode(s, TCODE)
    set_text(s, FLD_ORDER, pro_number)
    vkey(s, 0)
    if has_popup(s):
        raise SapError(f"{TCODE}: popup saat buka PRO {pro_number}: '{find(s, 'wnd[1]').Text}'")
    check_success(s, f"buka PRO {pro_number}")
    if read_text(s, TXT_ORDER).lstrip("0") != pro_number.lstrip("0"):
        raise SapError(f"{TCODE} menampilkan PRO {read_text(s, TXT_ORDER)}, bukan {pro_number}")

    find(s, TAB_GENERAL).select()
    texts = [read_text(s, i) for i in (TXT_TOTAL_QTY, TXT_DELIVERED, TXT_SCRAP)]
    decimal = detect_decimal(texts)
    info = {"pro_number": pro_number, "material": read_text(s, TXT_MATERIAL),
            "plant": read_text(s, TXT_PLANT),
            "system_status": read_text(s, TXT_SYSTEM_STATUS).upper().split(),
            "user_status": read_text(s, TXT_USER_STATUS).upper().split(),
            "total_qty": as_number(parse_qty(texts[0], decimal)),
            "delivered": as_number(parse_qty(texts[1], decimal)), "uom": read_text(s, TXT_UOM)}
    find(s, TAB_RECEIPT).select()
    info["gr_sloc"] = read_text(s, TXT_GR_SLOC)
    log.info(f"{TCODE} PRO {pro_number}: {'/'.join(info['user_status'])}, "
             f"delivered {info['delivered']:,} dari {info['total_qty']:,} {info['uom']}")
    return info


def wait_order_info(s, pro_number, is_ready, tries=4, pause=2):
    """Baca ulang sampai is_ready(info) True (SAP kadang telat memperbarui PRO setelah posting).
    Return info terakhir, walaupun belum sesuai."""
    for attempt in range(1, tries + 1):
        info = read_order_info(s, pro_number)
        if is_ready(info) or attempt == tries:
            return info
        time.sleep(pause)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", required=True)
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        info = read_order_info(get_session(args.sysid, args.client), args.pro)
        print(json.dumps(info, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
