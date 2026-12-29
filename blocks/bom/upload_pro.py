"""
blocks/bom/upload_pro.py - Blok: upload_pro (ZPP_UPLOAD_PRO)
Aturan bisnis: upload file PP04 hasil blok pp04 -> SAP membuat Production Order.
  - Path file dari ctx["pp04"]["file"] (dibangun dari folder .exe), jadi jalan di PC mana pun.
    SAP GUI harus berjalan di PC yang sama dengan file (field P_FILE membaca file lokal).
  - Sukses = jumlah baris hasil sama dengan jumlah PRO, semua MSG_TYP "S" / "W",
    DAN nomor PRO terisi. W = PRO tetap terbentuk, hanya dicatat sebagai peringatan.
  - Nomor PRO ada di kolom AUFNR_OUT.
Pakai (dry-run default, tidak menekan execute):
  python -m blocks.bom.upload_pro --file "output\\PP04_MI11_20261217_081845.xlsx" --count 1
  python -m blocks.bom.upload_pro --file "output\\PP04_MI11_20261217_081845.xlsx" --count 1 --execute
"""
import argparse
import json
from pathlib import Path

from sap_core import (SapError, find, find_grid, get_session, has_popup, iter_alv,
                      log, run_tcode, set_text, status_bar, to_list, vkey)

# --- ID dari rekaman VBS ---
TCODE = "ZPP_UPLOAD_PRO"
FLD_FILE = "wnd[0]/usr/ctxtP_FILE"
GRID_ID = "wnd[0]/usr/cntlGRID1/shellcont/shell/shellcont[1]/shell"

# --- Kolom hasil ALV (nama teknis) ---
COL_ID = "ID"
COL_MATERIAL = "MATNR"
COL_ORDER = "AUFNR_OUT"        # nomor Production Order
COL_RESERVATION = "RSNUM"
COL_MSG_TYPE = "MSG_TYP"
COL_MESSAGE = "MESSAGE"
REQUIRED_COLS = [COL_ID, COL_ORDER, COL_MSG_TYPE, COL_MESSAGE]
OPTIONAL_COLS = [COL_MATERIAL, COL_RESERVATION]

SUCCESS_TYPES = ("S", "W")


class UploadRowError(SapError):
    """Baris hasil bertipe E / tanpa nomor PRO -> material itu ditolak.
    Beda dengan error teknis (popup, tabel tidak muncul, kolom hilang)."""
    def __init__(self, message, rows, errors):
        super().__init__(message)
        self.rows, self.errors = rows, errors
        self.msg_text = "; ".join(r["message"] or "tanpa nomor PRO" for r in errors)


def set_file_path(s, file_path):
    """Isi field file dengan path absolut, lalu baca balik. Path terpotong -> error."""
    path = str(Path(file_path).resolve())
    set_text(s, FLD_FILE, path)
    shown = (find(s, FLD_FILE).text or "").strip()
    if shown.lower() != path.lower():
        raise SapError(f"Path file di field tidak sama / terpotong (field SAP terbatas). "
                       f"Dikirim: {path} | Tampil: {shown}. "
                       f"Pindahkan folder aplikasi ke lokasi yang path-nya lebih pendek.")
    return path


def read_result(s):
    """Baca ALV hasil -> list dict (key Inggris)."""
    grid = find(s, GRID_ID, required=False) or find_grid(find(s, "wnd[0]/usr"))
    if grid is None:
        msg_type, msg_text = status_bar(s)
        raise SapError(f"{TCODE}: tabel hasil tidak muncul. [{msg_type}] {msg_text}")
    available = set(to_list(grid.ColumnOrder))
    missing = [c for c in REQUIRED_COLS if c not in available]
    if missing:
        raise SapError(f"Kolom hasil tidak ada di ALV: {missing}. Layout / versi program beda?")
    cols = REQUIRED_COLS + [c for c in OPTIONAL_COLS if c in available]
    rows = []
    for r in iter_alv(grid, cols):
        rows.append({
            "id": r[COL_ID], "material": r.get(COL_MATERIAL, ""),
            "order": r[COL_ORDER], "reservation": r.get(COL_RESERVATION, ""),
            "type": r[COL_MSG_TYPE], "message": r[COL_MESSAGE],
        })
    return rows


def upload_pro(s, file_path, expected_count, dry_run=True):
    """Upload file PP04 ke SAP. dry_run=True -> hanya cek file, tidak execute."""
    path = Path(file_path)
    if not path.exists():
        raise SapError(f"File PP04 tidak ditemukan: {path}")
    if dry_run:
        log.info(f"[DRY-RUN] akan upload {path} ({expected_count} PRO) lewat {TCODE}")
        return {"planned_action": f"upload {path.name}", "file": str(path.resolve()), "dry_run": True}

    run_tcode(s, TCODE)
    used_path = set_file_path(s, path)
    vkey(s, 8)                                  # Execute (F8)
    if has_popup(s):
        raise SapError(f"{TCODE}: muncul popup tak terduga setelah execute. Cek layar SAP.")

    rows = read_result(s)
    errors = [r for r in rows if r["type"] not in SUCCESS_TYPES or not r["order"].strip()]
    if len(rows) != expected_count or errors:
        detail = "\n".join(f"- {r['id']}: [{r['type']}] {r['message']}" for r in (errors or rows))
        text = (f"Upload PRO tidak sepenuhnya sukses "
                f"(baris hasil {len(rows)}, diharapkan {expected_count}, error {len(errors)}):\n{detail}")
        if errors:
            raise UploadRowError(text, rows, errors)      # SAP menolak -> material bisa di-skip
        raise SapError(text)                              # jumlah baris tidak cocok -> bukan salah material
    for r in rows:
        if r["type"] == "W":
            log.warning(f"PRO {r['order']} dibuat dengan peringatan: [W] {r['message']}")
    orders = [r["order"] for r in rows]
    log.info(f"Upload PRO sukses: {orders}")
    return {"file": used_path, "count": len(rows), "orders": orders,
            "reservations": [r["reservation"] for r in rows], "rows": rows,
            "message": rows[0]["message"], "dry_run": False}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True, help="path file PP04 hasil blok pp04")
    ap.add_argument("--count", type=int, default=1, help="jumlah PRO yang diharapkan")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--execute", action="store_true", help="upload sungguhan (default dry-run)")
    args = ap.parse_args()
    s = get_session(args.sysid, args.client)
    try:
        result = upload_pro(s, args.file, args.count, dry_run=not args.execute)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()