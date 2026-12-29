"""
blocks/bom/routing.py - Blok: has_routing / check_routing (SE16N, tabel MAPL)
Aturan bisnis: material dianggap PUNYA routing kalau di tabel MAPL ada entri untuk
  material + plant + tipe task list (default N = routing).
  SE16N menjawab "No values found" (status bar E, tanpa tabel hasil) -> TIDAK punya routing.
Blok ini HANYA MEMBACA. Tidak mengubah data SAP.
Pakai:
  python -m blocks.bom.routing --material SMC5210050190000M1 --plant SM11
"""
import argparse
import json

from sap_core import (SapError, find, find_grid, get_session, get_table_column_index,
                      has_popup, log, run_tcode, set_text, status_bar, vkey)

# --- ID dari rekaman VBS / capture ---
TCODE = "SE16N"
TABLE_NAME = "MAPL"                                   # Assignment of Task Lists to Materials
FLD_TABLE = "wnd[0]/usr/ctxtGD-TAB"
TBL_SELECT = "wnd[0]/usr/tblSAPLSE16NSELFIELDS_TC"
COL_FIELD_NAME = "GS_SELFIELDS-FIELDNAME"             # kolom "Technical name"
COL_LOW = "GS_SELFIELDS-LOW"                          # kolom "Fr.Value" (posisinya beda per sistem)

FIELD_MATERIAL = "MATNR"
FIELD_PLANT = "WERKS"
FIELD_TASK_TYPE = "PLNTY"
DEFAULT_TASK_TYPE = "N"                               # N = routing

NO_DATA_TYPE = "E"                                    # tipe pesan "No values found"


def open_table(s):
    """Buka SE16N dan pastikan tabel MAPL yang tampil."""
    run_tcode(s, TCODE)
    field = find(s, FLD_TABLE, required=False)
    shown = (field.text or "").strip().upper() if field is not None else ""
    if shown != TABLE_NAME:
        try:
            set_text(s, FLD_TABLE, TABLE_NAME)
            vkey(s, 0)
        except Exception as e:
            raise SapError(f"{TCODE}: tidak bisa memilih tabel {TABLE_NAME}: {e}")
        field = find(s, FLD_TABLE, required=False)
        shown = (field.text or "").strip().upper() if field is not None else ""
        if shown != TABLE_NAME:
            raise SapError(f"{TCODE}: tabel yang tampil '{shown}', bukan {TABLE_NAME}.")


def find_criteria_rows(s):
    """Baris LAYAR tiap field di halaman pertama kriteria seleksi + indeks kolom
    Technical name dan Fr.Value. Urutan kolom beda per sistem/user (S4Q != S4D), jadi
    indeks dicari lewat NAMA kolom, bukan angka tetap.
    Tabel dipaksa ke posisi paling atas dan TIDAK digulir lagi, karena nomor baris
    sel (GetCell) memakai baris di layar, bukan baris absolut."""
    table = find(s, TBL_SELECT)
    try:
        table.verticalScrollbar.position = 0
    except Exception as e:
        raise SapError(f"{TCODE}: tidak bisa menggulir kriteria seleksi ke atas: {e}")
    table = find(s, TBL_SELECT)                      # ambil ulang setelah scroll
    name_col = get_table_column_index(table, COL_FIELD_NAME)
    low_col = get_table_column_index(table, COL_LOW)
    rows = {}
    for r in range(table.VisibleRowCount):
        name = (table.GetCell(r, name_col).Text or "").strip().upper()
        if name:
            rows[name] = r
    return rows, name_col, low_col


def fill_criteria(s, values):
    """Isi kriteria. Baris dicari dari nama teknis di halaman pertama (tanpa scroll).
    Sel diisi lewat GetCell(baris, kolom Fr.Value), lalu diperiksa: nama field di baris
    itu harus benar DAN nilainya terisi."""
    rows, name_col, low_col = find_criteria_rows(s)
    for name, value in values.items():
        if name not in rows:
            raise SapError(f"{TCODE}/{TABLE_NAME}: field {name} tidak ada di halaman pertama "
                           f"kriteria seleksi (terbaca: {sorted(rows)[:6]}...).")
        row = rows[name]
        table = find(s, TBL_SELECT)
        try:
            table.GetCell(row, low_col).Text = value
        except Exception as e:
            raise SapError(f"{TCODE}: tidak bisa mengisi {name} (baris layar {row}, "
                           f"kolom {low_col} = {COL_LOW}): {e}")
        table = find(s, TBL_SELECT)                  # ambil ulang, lalu baca balik
        shown_name = (table.GetCell(row, name_col).Text or "").strip().upper()
        shown_value = (table.GetCell(row, low_col).Text or "").strip().upper()
        if shown_name != name or shown_value != value.upper():
            raise SapError(f"{TCODE}: isian {name} salah tempat / tidak terisi "
                           f"(baris layar {row} = field '{shown_name}', nilai '{shown_value}', "
                           f"seharusnya {value}). Tabel mungkin bergeser.")


def has_routing(s, material, plant, task_list_type=DEFAULT_TASK_TYPE):
    """True = ada entri di MAPL. False = 'No values found'. Lainnya = error teknis."""
    material, plant = material.strip().upper(), plant.strip().upper()
    open_table(s)
    fill_criteria(s, {FIELD_MATERIAL: material, FIELD_PLANT: plant,
                      FIELD_TASK_TYPE: task_list_type.upper()})
    vkey(s, 8)                                        # Execute (F8)
    if has_popup(s):
        raise SapError(f"{TCODE}: muncul popup tak terduga saat cek routing {material}. Cek layar SAP.")
    if find_grid(find(s, "wnd[0]/usr")) is not None:
        return True                                   # tabel hasil tampil -> ada data
    msg_type, msg_text = status_bar(s)
    if msg_type == NO_DATA_TYPE:
        return False                                  # tidak ada tabel + pesan E -> tidak ada data
    raise SapError(f"{TCODE}: hasil cek routing {material} tidak jelas "
                   f"(tanpa tabel, pesan [{msg_type}] {msg_text}).")


def check_routing(s, candidates, plant, task_list_type=DEFAULT_TASK_TYPE):
    """Cek tiap kandidat (dict dengan key 'material'), urutan dipertahankan.
    Return {"valid": [kandidat...], "no_routing": [material...]}."""
    valid, no_routing = [], []
    for cand in candidates:
        material = cand["material"]
        if has_routing(s, material, plant, task_list_type):
            log.info(f"Routing OK: {material} ({plant}, tipe {task_list_type})")
            valid.append(cand)
        else:
            log.warning(f"Tanpa routing: {material} ({plant}, tipe {task_list_type}) -> dilewati")
            no_routing.append(material)
    return {"valid": valid, "no_routing": no_routing}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--material", required=True)
    ap.add_argument("--plant", required=True)
    ap.add_argument("--task-list-type", default=DEFAULT_TASK_TYPE)
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    s = get_session(args.sysid, args.client)
    try:
        found = has_routing(s, args.material, args.plant, args.task_list_type)
        print(json.dumps({"material": args.material.upper(), "plant": args.plant.upper(),
                          "task_list_type": args.task_list_type.upper(), "has_routing": found},
                         indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
