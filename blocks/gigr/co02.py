"""
blocks/gigr/co02.py - Blok: prepare_pro (CO02)

Persiapan PRO sebelum GI/GR, dari rekaman CO02:
  1. Buka PRO di CO02.
  2. Tekan tombol toolbar btn[25] (dugaan: Release), lalu Save.
  3. Ubah status 3 kali, urut: PREP (Prepared), ISSU (Issued), MFG (Manufacturing).
     Tiap kali: tombol STATUSINFO -> tab ANWS -> pilih radio di baris status itu ->
     Enter -> Back -> Save. Baris dicari lewat KODE status (bukan posisi di layar).

Blok ini MENGUBAH data PRO, jadi default dry-run.
  dry-run : buka PRO + buka layar status, tampilkan daftar status dan baris tujuan,
            lalu keluar TANPA save. Tidak ada yang diubah.
  --execute: jalankan sungguhan.

Satu PRO per panggilan. Blok ini tidak memanggil blok lain.

Tes sendiri (dari folder utama):
  python -m blocks.gigr.co02 --pro 1100143098                 # dry-run
  python -m blocks.gigr.co02 --pro 1100143098 --execute
  python -m blocks.gigr.co02 --pro 1100143098 --status PREP,ISSU,MFG --execute
"""
import argparse
import json
import re

from sap_core import (SapError, check_success, find, get_session, has_popup, log, press,
                      run_tcode, set_text, to_list, vkey, close_popup)

# --- ID dari rekaman VBS ----------------------------------------------------
TCODE = "CO02"
FLD_ORDER = "wnd[0]/usr/ctxtCAUFVD-AUFNR"
BTN_RELEASE = "wnd[0]/tbar[1]/btn[25]"            # DUGAAN: Release. Cek di SAP.
BTN_STATUS = "wnd[0]/usr/btnSTATUSINFO"
TBL_STATUS = ("wnd[0]/usr/tabsTABSTRIP_0300/tabpANWS/ssubSUBSCREEN:SAPLBSVA:0302/"
              "tblSAPLBSVATC_E")
RAD_STATUS = "radJ_STMAINT-ANWS"                  # dipakai sebagai {TBL_STATUS}/{RAD_STATUS}[0,baris]
RAD_COLUMN = 0
CELL_CODE = "txtJEST_BUF_E-ETX04"                 # kolom kode status (CRTD, REL, PREP, ...)
CELL_NAME = "txtJEST_BUF_E-ETX30"                 # kolom nama status (Created, Released, ...)

# --- Aturan bisnis ----------------------------------------------------------
# Status yang di-set, URUT (dari rekaman: baris 2, 3, 4 = PREP, ISSU, MFG).
# Bisa diubah lewat --status.
STATUS_CODES = ("PREP", "ISSU", "MFG")
MAX_POPUPS = 3                                    # maks popup berurutan yang ditutup otomatis


def check_pro_number(pro_number):
    """Nomor PRO harus angka saja."""
    text = str(pro_number).strip()
    if not text.isdigit():
        raise SapError(f"Nomor PRO harus angka: '{pro_number}'")
    return text


def check_status_codes(codes):
    """Kode status: huruf/angka, tanpa duplikat, minimal satu. Return tuple UPPER."""
    result = tuple(str(c).strip().upper() for c in codes if str(c).strip())
    if not result:
        raise SapError("Kode status kosong.")
    bad = [c for c in result if not c.isalnum()]
    if bad:
        raise SapError(f"Kode status tidak valid: {bad}")
    if len(set(result)) != len(result):
        raise SapError(f"Kode status dobel: {list(result)}")
    return result


def close_popups(s, context):
    """Tutup popup yang muncul (Enter), maks MAX_POPUPS. Masih ada -> error (jangan lanjut buta)."""
    for _ in range(MAX_POPUPS):
        if not has_popup(s):
            return
        close_popup(s)
    if has_popup(s):
        raise SapError(f"{context}: popup masih muncul setelah {MAX_POPUPS}x ditutup. Cek layar SAP.")


def open_order(s, pro_number):
    """Buka CO02 dan muat PRO."""
    run_tcode(s, TCODE)
    set_text(s, FLD_ORDER, pro_number)
    vkey(s, 0)
    close_popups(s, f"buka PRO {pro_number}")
    check_success(s, f"buka PRO {pro_number}")


def save_order(s, context):
    """Save, tutup popup, cek status bar. Enter sesudahnya mengikuti rekaman.
    Return pesan status bar setelah save."""
    vkey(s, 11)
    close_popups(s, context)
    result = check_success(s, context)
    vkey(s, 0)
    close_popups(s, context)
    return result


def open_status_screen(s):
    """Tombol STATUSINFO -> layar status (tab ANWS)."""
    press(s, BTN_STATUS)
    close_popups(s, "buka layar status")
    find(s, TBL_STATUS)                           # error jelas kalau layar status tidak muncul


def read_status_rows(s):
    """Baca tabel status: {kode: {"row": baris layar, "name": nama}} + urutan baris.
    Baris dicari lewat nama sel (kode & nama status), bukan lewat urutan di layar."""
    table = find(s, TBL_STATUS)
    codes, names = {}, {}
    for child in to_list(table.Children):
        cell = child.Id.split("/")[-1]
        m = re.search(r"^(.+)\[(\d+),(\d+)\]$", cell)
        if not m:
            continue
        field, row = m.group(1), int(m.group(3))
        text = (getattr(child, "Text", "") or "").strip()
        if field == CELL_CODE and text:
            codes[row] = text.upper()
        elif field == CELL_NAME and text:
            names[row] = text
    if not codes:
        raise SapError(f"Kolom kode status ({CELL_CODE}) tidak ditemukan di layar status. "
                       f"Cek tab ANWS / rekam ulang.")
    return {code: {"row": row, "name": names.get(row, "")} for row, code in sorted(codes.items())}


def find_status_targets(rows, codes):
    """Kode yang diminta -> baris di layar. Ada yang tidak ada -> error (belum ada yang diubah)."""
    missing = [c for c in codes if c not in rows]
    if missing:
        raise SapError(f"Status {missing} tidak ada di layar status. "
                       f"Yang ada: {list(rows)}")
    return [{"code": c, "row": rows[c]["row"], "name": rows[c]["name"]} for c in codes]


def select_status(s, code):
    """Cari baris untuk `code`, pilih radio, Enter, Back, lalu Save."""
    target = find_status_targets(read_status_rows(s), [code])[0]
    row = target["row"]
    radio = find(s, f"{TBL_STATUS}/{RAD_STATUS}[{RAD_COLUMN},{row}]")
    radio.selected = True
    vkey(s, 0)
    close_popups(s, f"status {code}")
    check_success(s, f"status {code}")
    vkey(s, 3)                                    # Back ke layar PRO
    return save_order(s, f"save status {code}")


def discard_changes(s):
    """Keluar CO02 TANPA save (dipakai kalau ada error setelah mulai)."""
    try:
        set_text(s, "wnd[0]/tbar[0]/okcd", "/n")
        vkey(s, 0)
        if has_popup(s):
            log.warning(f"Popup saat keluar: '{find(s, 'wnd[1]').Text}' -> cek manual, JANGAN save")
        else:
            log.warning("Keluar CO02 tanpa save")
    except Exception as e:
        log.error(f"Gagal keluar otomatis: {e}. Keluar manual dengan /n, pilih No kalau ditanya save.")


def prepare_pro(s, pro_number, status_codes=STATUS_CODES, dry_run=True):
    """Release + set status (urut) pada satu PRO. dry_run=True: tidak ada yang diubah."""
    pro_number = check_pro_number(pro_number)
    codes = check_status_codes(status_codes)
    steps = ["buka PRO", "tekan btn[25] + save"] + [f"status {c}" for c in codes]
    try:
        open_order(s, pro_number)
        # cek dulu SEMUA kode ada di layar status, sebelum ada yang diubah
        open_status_screen(s)
        rows = read_status_rows(s)
        targets = find_status_targets(rows, codes)
        vkey(s, 3)
        if dry_run:
            discard_changes(s)
            log.info(f"[DRY-RUN] PRO {pro_number}: akan dijalankan {steps}")
            return {"pro_number": pro_number, "dry_run": True, "planned_steps": steps,
                    "status_screen": [f"{v['row']}: {k} - {v['name']}" for k, v in rows.items()],
                    "targets": targets, "message": "dry-run: tidak ada yang diubah"}

        done = []
        press(s, BTN_RELEASE)
        msg_type, msg_text = save_order(s, "release PRO")
        done.append("tekan btn[25] + save")
        for code in codes:
            open_status_screen(s)
            msg_type, msg_text = select_status(s, code)
            done.append(f"status {code}")
            log.info(f"PRO {pro_number}: status {code} selesai")
        return {"pro_number": pro_number, "dry_run": False, "steps_done": done,
                "statuses": list(codes), "message": msg_text}
    except SapError:
        discard_changes(s)                        # jangan tinggalkan PRO terkunci / setengah jalan
        raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", required=True, help="nomor PRO, mis. 1100143098")
    ap.add_argument("--status", default=",".join(STATUS_CODES),
                    help="kode status yang di-set, urut, mis. PREP,ISSU,MFG")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--execute", action="store_true", help="jalankan sungguhan (default dry-run)")
    args = ap.parse_args()

    s = get_session(args.sysid, args.client)
    try:
        codes = check_status_codes(args.status.replace(";", ",").split(","))
        result = prepare_pro(s, args.pro, codes, dry_run=not args.execute)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
