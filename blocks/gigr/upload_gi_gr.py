"""
blocks/gigr/upload_gi_gr.py - Blok: upload_gi_gr (ZPP_UPLOAD_GI_GR_PRO)

Upload file PP03 -> GI komponen (261) + GR barang jadi (101):
  1. Upload TEST (CB_TEST tercentang). Semua baris harus S / W (strict_test: hanya S, untuk MI11).
  2. Upload SUNGGUHAN (CB_TEST kosong). Sukses = tipe S / W DAN nomor dokumen (MBLNR) terisi.
     W contoh: "Material document posted, but failed to update status to TECO" -> sudah terposting.
Hasil dicocokkan lewat UNIQUE_ID (baris 101 tampil paling atas di SAP).
Tidak pernah upload ulang otomatis, supaya tidak dobel posting.

Popup "SAP GUI Security": centang Remember My Decision + Allow sekali (path file tetap).
Selama popup terbuka, script menunggu.

Tes sendiri (dari folder project):
  python -m blocks.gigr.upload_gi_gr --file "output\\PP003_xxx.xlsx"               # cek file saja
  python -m blocks.gigr.upload_gi_gr --file "output\\PP003_xxx.xlsx" --test-only   # upload test
  python -m blocks.gigr.upload_gi_gr --file "output\\PP003_xxx.xlsx" --execute     # test + sungguhan
"""
import argparse
import json
from pathlib import Path

from openpyxl import load_workbook

from blocks.bom.upload_pro import set_file_path   # field P_FILE & cek path sama dengan upload PP04
from blocks.gigr.pp03 import COLUMNS, FIRST_DATA_ROW, MVT_RECEIPT
from sap_core import (SapError, check_success, find, find_grid, get_session, has_popup, iter_alv,
                      log, run_tcode, status_bar, to_list, vkey)

TCODE = "ZPP_UPLOAD_GI_GR_PRO"
CHK_TEST = "wnd[0]/usr/chkCB_TEST"
GRID_ID = "wnd[0]/usr/cntlGRID1/shellcont/shell/shellcont[1]/shell"
RESULT_COLS = {"id": "UNIQUE_ID", "order": "ORDERID", "material": "MATNR", "movement_type": "BWART",
               "batch": "CHARG", "document": "MBLNR", "year": "MJAHR", "type": "STATUS_TYP",
               "message": "STATUS"}
OK_TYPES = ("S", "W")
SIDE_MESSAGE = "error in other record"            # akibat baris lain, bukan penyebab
BLOCKED_SYSTEMS = ("S4P",)                        # produksi: tidak boleh posting data dummy


def read_file_ids(path):
    """ID semua baris di file (kolom A mulai baris 6)."""
    ws = load_workbook(path, read_only=True).worksheets[0]
    column = ws[f"{COLUMNS['id']}{FIRST_DATA_ROW}"].column
    ids = [str(r[0]) for r in ws.iter_rows(min_row=FIRST_DATA_ROW, min_col=column, max_col=column,
                                           values_only=True) if r[0]]
    if not ids or len(set(ids)) != len(ids):
        raise SapError(f"File {Path(path).name}: ID kosong atau dobel")
    return ids


def set_test_mode(s, test):
    find(s, CHK_TEST).selected = test


def read_result(s):
    """Tabel hasil -> list dict."""
    grid = find(s, GRID_ID, required=False) or find_grid(find(s, "wnd[0]/usr"))
    if grid is None:
        msg_type, msg_text = status_bar(s)
        raise SapError(f"tabel hasil tidak muncul. [{msg_type}] {msg_text}")
    available = set(to_list(grid.ColumnOrder))
    missing = [c for c in RESULT_COLS.values() if c not in available]
    if missing:
        raise SapError(f"kolom hasil tidak ada di tabel: {missing}. Tampilkan lewat Change Layout.")
    rows = [{k: r[c] for k, c in RESULT_COLS.items()} for r in iter_alv(grid, list(RESULT_COLS.values()))]
    return [r for r in rows if r["id"]]


def check_rows(rows, ids, test, ok_types=OK_TYPES):
    """Semua baris file harus ada di hasil dan sukses. Tidak -> SapError dengan pesan asli SAP."""
    bad = [r for r in rows if r["type"] not in ok_types or (not test and not r["document"])]
    causes = [r for r in bad if SIDE_MESSAGE not in r["message"].lower()] or bad
    problems = [f"- {r['movement_type']} {r['material']}: [{r['type'] or '-'}] {r['message'] or 'tanpa nomor dokumen'}"
                for r in causes]
    if sorted(r["id"] for r in rows) != sorted(ids):
        problems.append(f"- jumlah / ID baris hasil ({len(rows)}) tidak sama dengan file ({len(ids)})")
    if problems:
        raise SapError("\n".join(problems))


def run_upload(s, path, ids, test, ok_types=OK_TYPES):
    """Satu kali upload. Return baris hasil."""
    run_tcode(s, TCODE)
    set_test_mode(s, test)
    set_file_path(s, path)
    vkey(s, 0)
    check_success(s, f"{TCODE}: isi layar")
    if bool(find(s, CHK_TEST).selected) != test:   # jangan sampai "test" jadi posting sungguhan
        raise SapError(f"{TCODE}: centang CB_TEST tidak sesuai. Upload tidak dijalankan.")
    log.info(f"{TCODE}: upload {'TEST' if test else 'SUNGGUHAN'}. "
             f"Kalau muncul popup SAP GUI Security, centang Remember My Decision lalu Allow.")
    vkey(s, 8)
    if has_popup(s):
        raise SapError(f"popup setelah execute: '{find(s, 'wnd[1]').Text}'")
    rows = read_result(s)
    check_rows(rows, ids, test, ok_types)
    for r in rows:
        if r["type"] == "W":
            log.warning(f"{r['movement_type']} {r['material']}: [W] {r['message']}")
    return rows


def upload_gi_gr(s, file_path, dry_run=True, test_only=False, strict_test=False):
    """Upload test, lalu upload sungguhan. dry_run=True -> hanya cek file.
    strict_test=True -> baris W di upload TEST juga menghentikan (posting tidak dijalankan)."""
    path = Path(file_path)
    if not path.exists():
        raise SapError(f"File PP03 tidak ditemukan: {path}")
    ids = read_file_ids(path)
    result = {"file": str(path.resolve()), "count": len(ids), "dry_run": dry_run, "posted": False}
    if dry_run:
        log.info(f"[DRY-RUN] akan upload {path.name} ({len(ids)} baris) lewat {TCODE}")
        return result
    system = str(s.Info.SystemName).strip().upper()
    if system in BLOCKED_SYSTEMS:
        raise SapError(f"{TCODE}: sistem {system} diblokir. Hanya untuk QA/DEV.")

    try:
        test_rows = run_upload(s, path, ids, test=True, ok_types=("S",) if strict_test else OK_TYPES)
    except SapError as e:
        raise SapError(f"Upload TEST gagal. Belum ada yang diposting.\n{e}")
    posted = [r for r in test_rows if r["document"]]
    if posted:                                    # mode test seharusnya tidak membuat dokumen
        raise SapError(f"Upload TEST ternyata menghasilkan dokumen {posted[0]['document']}. "
                       f"Berhenti. Cek MB51.")
    log.info(f"Upload TEST lolos: {len(test_rows)} baris")
    if test_only:
        return {**result, "rows": test_rows}

    try:
        rows = run_upload(s, path, ids, test=False)
    except Exception as e:                        # termasuk timeout: status posting tidak pasti
        raise SapError(f"Upload SUNGGUHAN bermasalah, sebagian mungkin sudah terposting. "
                       f"JANGAN upload ulang sebelum cek MB51 / CO03.\n{e}")
    documents = {kind: sorted({r["document"] for r in rows if (r["movement_type"] == MVT_RECEIPT) == is_gr})
                 for kind, is_gr in (("gi_documents", False), ("gr_documents", True))}
    log.info(f"Upload GI/GR sukses: GI {documents['gi_documents']}, GR {documents['gr_documents']}")
    return {**result, **documents, "posted": True, "rows": rows,
            "warnings": [f"{r['material']}: {r['message']}" for r in rows if r["type"] == "W"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="file hasil blok pp03")
    ap.add_argument("--test-only", action="store_true", help="hanya upload TEST")
    ap.add_argument("--execute", action="store_true", help="upload TEST lalu sungguhan")
    ap.add_argument("--strict-test", action="store_true", help="TEST harus semua S (aturan MI11)")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    if args.test_only and args.execute:
        ap.error("pilih salah satu: --test-only atau --execute")
    try:
        dry_run = not (args.execute or args.test_only)
        s = None if dry_run else get_session(args.sysid, args.client)
        result = upload_gi_gr(s, args.file, dry_run=dry_run, test_only=args.test_only,
                              strict_test=args.strict_test)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
