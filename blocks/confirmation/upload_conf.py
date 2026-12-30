"""
blocks/confirmation/upload_conf.py - Blok: upload_conf (ZPP_UPLOAD_CONF)

Upload file PP06 -> konfirmasi PRO.
  - Rekaman layar ini TIDAK punya mode test: F8 langsung posting. Upload hanya SEKALI,
    tidak pernah diulang otomatis.
  - Sukses = tipe S, atau W yang pesannya memuat nomor konfirmasi (sudah terbentuk).
    Contoh: "Success Create Confirmation 0000299360 00000001".
  - Hasil dicocokkan lewat ID.

Popup "SAP GUI Security": centang Remember My Decision + Allow sekali (path file tetap).

Tes sendiri (dari folder project):
  python -m blocks.confirmation.upload_conf --file "output\\PP006_upload.xlsx"             # cek file saja
  python -m blocks.confirmation.upload_conf --file "output\\PP006_upload.xlsx" --execute   # POSTING
"""
import argparse
import json
import re
from pathlib import Path

from blocks.bom.upload_pro import set_file_path   # field P_FILE & cek path sama dengan upload PP04
from blocks.gigr.upload_gi_gr import read_file_ids   # ID di kolom A mulai baris 6, sama dengan PP03
from sap_core import (SapError, check_success, find, find_grid, get_session, has_popup, iter_alv,
                      log, run_tcode, status_bar, to_list, vkey)

TCODE = "ZPP_UPLOAD_CONF"
GRID_ID = "wnd[0]/usr/cntlGRID1/shellcont/shell/shellcont[1]/shell"
RESULT_COLS = {"id": "ID", "order": "ORDERID", "operation": "VORNR", "yield": "LMNGA",
               "batch": "CHARGE_O", "type": "STATUS_TYP", "message": "STATUS"}
CONFIRMATION = re.compile(r"\b(\d{10})\s+(\d{8})\b")   # nomor konfirmasi + counter di pesan
BLOCKED_SYSTEMS = ("S4P",)                        # produksi: tidak boleh posting data dummy
CHECK_FIRST = "JANGAN upload ulang sebelum cek konfirmasi PRO di CO03."


def read_result(s):
    """Tabel hasil -> list dict. `confirmation` = nomor + counter dari pesan (kosong kalau tidak ada)."""
    grid = find(s, GRID_ID, required=False) or find_grid(find(s, "wnd[0]/usr"))
    if grid is None:
        msg_type, msg_text = status_bar(s)
        raise SapError(f"tabel hasil tidak muncul. [{msg_type}] {msg_text}")
    missing = [c for c in RESULT_COLS.values() if c not in set(to_list(grid.ColumnOrder))]
    if missing:
        raise SapError(f"kolom hasil tidak ada di tabel: {missing}. Tampilkan lewat Change Layout.")
    rows = [{k: r[c] for k, c in RESULT_COLS.items()} for r in iter_alv(grid, list(RESULT_COLS.values()))]
    for row in rows:
        match = CONFIRMATION.search(row["message"])
        row["confirmation"] = " ".join(match.groups()) if match else ""
    return [r for r in rows if r["id"]]


def is_confirmed(row):
    return row["type"] == "S" or (row["type"] == "W" and bool(row["confirmation"]))


def upload_conf(s, file_path, dry_run=True):
    """Upload file PP06 satu kali. dry_run=True -> hanya cek file, SAP tidak disentuh."""
    path = Path(file_path)
    if not path.exists():
        raise SapError(f"File PP06 tidak ditemukan: {path}")
    ids = read_file_ids(path)
    result = {"file": str(path.resolve()), "count": len(ids), "dry_run": dry_run}
    if dry_run:
        log.info(f"[DRY-RUN] akan upload {path.name} ({len(ids)} baris) lewat {TCODE}")
        return result
    system = str(s.Info.SystemName).strip().upper()
    if system in BLOCKED_SYSTEMS:
        raise SapError(f"{TCODE}: sistem {system} diblokir. Hanya untuk QA/DEV.")

    run_tcode(s, TCODE)
    set_file_path(s, path)
    vkey(s, 0)
    check_success(s, f"{TCODE}: isi layar")
    if has_popup(s):
        raise SapError(f"{TCODE}: popup sebelum execute: '{find(s, 'wnd[1]').Text}'. Belum ada yang diposting.")
    log.info(f"{TCODE}: upload SUNGGUHAN. Kalau muncul popup SAP GUI Security, "
             f"centang Remember My Decision lalu Allow.")
    try:                                          # mulai sini status posting bisa tidak pasti
        vkey(s, 8)
        if has_popup(s):
            raise SapError(f"popup setelah execute: '{find(s, 'wnd[1]').Text}'")
        rows = read_result(s)
    except Exception as e:
        raise SapError(f"Hasil konfirmasi tidak pasti, mungkin sudah terposting. {CHECK_FIRST}\n{e}")

    problems = [f"- PRO {r['order']}: [{r['type'] or '-'}] {r['message'] or 'tanpa pesan'}"
                for r in rows if not is_confirmed(r)]
    if sorted(r["id"] for r in rows) != sorted(ids):
        problems.append(f"- jumlah / ID baris hasil ({len(rows)}) tidak sama dengan file ({len(ids)})")
    if problems:
        raise SapError(f"Konfirmasi tidak sukses. {CHECK_FIRST}\n" + "\n".join(problems))
    for r in rows:
        (log.warning if r["type"] == "W" else log.info)(f"PRO {r['order']}: [{r['type']}] {r['message']}")
    return {**result, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="file hasil blok pp06")
    ap.add_argument("--execute", action="store_true", help="POSTING sungguhan (default: cek file saja)")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        s = get_session(args.sysid, args.client) if args.execute else None
        print(json.dumps(upload_conf(s, args.file, dry_run=not args.execute), indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
