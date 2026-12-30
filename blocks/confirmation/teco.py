"""
blocks/confirmation/teco.py - Blok: run_teco (ZPP_AUTO_TECO_PRO)

TECO satu PRO yang sudah dikonfirmasi.
  1. CO03  : system status CNF, belum TECO / CLSD (USER status TECO tidak dipakai).
  2. Layar : isi PRO + plant, opsi TECO terpilih, dibaca ulang sebelum F8.
  3. Tabel : wajib 1 baris, nomor PRO cocok, Action = TECO. Dry-run berhenti di sini.
  4. Centang Select -> tombol TECO ditekan SEKALI -> status harus S.
  5. CO03  : system status harus TECO.
Gagal = berhenti, tidak pernah diulang otomatis. Popup dicatat, tidak diklik.

Tes sendiri (dari folder project):
  python -m blocks.confirmation.teco --pro-number 1100143139             # sampai tabel (tetap F8)
  python -m blocks.confirmation.teco --pro-number 1100143139 --execute   # TECO sungguhan
"""
import argparse
import json
import re

from blocks.gigr.co02 import check_pro_number
from blocks.gigr.order_info import read_order_info, wait_order_info
from sap_core import (SapError, check_success, find, get_columns, get_session, has_popup, iter_elements,
                      log, press, read_popup, run_tcode, set_text, short_id, status_bar, vkey, wait)

TCODE = "ZPP_AUTO_TECO_PRO"
# --- ID dari rekaman VBS ----------------------------------------------------
FLD_ORDER = "wnd[0]/usr/ctxtS_AUFNR-LOW"
FLD_ORDER_HIGH = "wnd[0]/usr/ctxtS_AUFNR-HIGH"
FLD_PLANT = "wnd[0]/usr/ctxtS_WERKS-LOW"
GRID_ID = "wnd[0]/usr/cntlGRID1/shellcont/shell"
BTN_TECO = "wnd[0]/tbar[1]/btn[20]"
# --- Nama teknis kolom, dari capture layar hasil ----------------------------
# Judul "Status" ada dua: ICON_STAT (ikon) dan STATUS_TYP (S / E). Yang dipakai STATUS_TYP.
COLUMNS = {"select": "CHBOX", "order": "AUFNR", "action": "ACTION", "status": "STATUS_TYP", "remarks": "MESSAGE"}
TECO = "TECO"
CANCEL_WORDS = re.compile(r"CANCEL|REVERSE|REVOKE|UNDO|BATAL|\bUN-?TECO", re.I)   # opsi pembatalan TECO
BLOCKED_SYSTEMS = ("S4P",)                        # produksi: tidak boleh diubah
CHECK_FIRST = "JANGAN ulangi TECO sebelum cek system status PRO di CO03."


def skip_reason(info):
    """Alasan PRO tidak di-TECO. Kosong = boleh lanjut."""
    status = info["system_status"]
    finished = {TECO, "CLSD"} & set(status)
    if finished:
        return f"system status sudah {'/'.join(sorted(finished))}"
    if "CNF" not in status:
        return f"system status belum CNF ({' '.join(status)})"
    return ""


def stop_on_popup(s, context):
    if has_popup(s):
        popup = read_popup(s)
        raise SapError(f"{TCODE}: popup {context}: '{popup['title']}' {popup['texts']}. Belum ada yang di-TECO.")


def read_options(s):
    """Semua radio button / checkbox di layar awal."""
    return [{"id": short_id(el.Id), "type": el.Type, "text": (el.Text or "").strip(),
             "selected": bool(el.Selected)}
            for el, _ in iter_elements(find(s, "wnd[0]/usr")) if el.Type in ("GuiRadioButton", "GuiCheckBox")]


def find_teco_option(options):
    """Opsi TECO: teks persis 'TECO', kalau tidak ada teks yang memuat kata TECO. Harus tepat satu."""
    exact = [o for o in options if o["text"].upper() == TECO]
    found = exact or [o for o in options if re.search(r"\bTECO\b", o["text"], re.I)
                      and not CANCEL_WORDS.search(o["text"])]
    if len(found) != 1:
        lines = "\n".join(f"- {o['id']} | {o['text'] or '(tanpa teks)'}" for o in options) or "- (tidak ada opsi)"
        raise SapError(f"{TCODE}: opsi TECO tidak bisa dipastikan ({len(found)} cocok). Isi layar:\n{lines}")
    return found[0]


def fill_screen(s, number, plant):
    """Isi layar awal, lalu baca ulang semuanya. Return opsi TECO yang terpilih."""
    set_text(s, FLD_ORDER, number)
    set_text(s, FLD_ORDER_HIGH, "")
    set_text(s, FLD_PLANT, plant)
    option = find_teco_option(read_options(s))
    if not option["selected"]:
        element = find(s, option["id"])
        if option["type"] == "GuiRadioButton":
            element.select()
        else:
            element.selected = True
        wait(s)
        stop_on_popup(s, "saat memilih opsi TECO")
    option = find_teco_option(read_options(s))
    order, high, plant_now = ((find(s, i).Text or "").strip() for i in (FLD_ORDER, FLD_ORDER_HIGH, FLD_PLANT))
    # nomor PRO kosong = semua PRO di plant ikut terpilih -> tidak boleh F8
    if order.lstrip("0") != number.lstrip("0") or high or plant_now.upper() != plant or not option["selected"]:
        raise SapError(f"{TCODE}: isi layar tidak sesuai (PRO '{order}' s/d '{high}', plant '{plant_now}', "
                       f"opsi TECO terpilih: {option['selected']}). F8 tidak ditekan.")
    log.info(f"{TCODE}: opsi TECO = {option['id']} ({option['text']})")
    return option


def find_columns(grid):
    """{key: nama teknis}. Kolom yang tidak ada di tabel -> berhenti."""
    columns = get_columns(grid)
    missing = [c for c in COLUMNS.values() if c not in columns]
    if missing:
        raise SapError(f"{TCODE}: kolom {missing} tidak ada di tabel. Kolom yang ada: {columns}")
    return dict(COLUMNS)


def read_row(s, columns, number):
    """Baris hasil. Tabel wajib 1 baris dan nomor PRO cocok."""
    grid = find(s, GRID_ID, required=False)
    if grid is None:
        msg_type, msg_text = status_bar(s)
        raise SapError(f"{TCODE}: tabel tidak muncul. [{msg_type}] {msg_text}")
    if grid.RowCount != 1:
        raise SapError(f"{TCODE}: tabel berisi {grid.RowCount} baris, harus tepat 1.")
    columns = columns or find_columns(grid)
    row = {k: (grid.GetCellValue(0, columns[k]) or "").strip() for k in ("order", "action", "status", "remarks")}
    if row["order"].lstrip("0") != number.lstrip("0"):
        raise SapError(f"{TCODE}: tabel menampilkan PRO '{row['order']}', bukan {number}.")
    return grid, columns, row


def is_ticked(grid, column):
    if grid.GetCellType(0, column) == "Checkbox":
        return bool(grid.GetCellCheckBoxChecked(0, column))
    return (grid.GetCellValue(0, column) or "").strip().upper() == "X"


def tick_row(s, grid, columns, number):
    """Centang Select. Sudah tercentang -> jangan diklik (klik malah melepas centang)."""
    if not is_ticked(grid, columns["select"]):
        grid.setCurrentCell(0, columns["select"])
        grid.clickCurrentCell()
        wait(s)
        stop_on_popup(s, "saat mencentang Select")
        grid, _, _ = read_row(s, columns, number)
    if not is_ticked(grid, columns["select"]):
        raise SapError(f"{TCODE}: kolom Select tidak tercentang. Belum ada yang di-TECO.")


def describe_popup(s):
    """Judul, teks, dan tombol popup (untuk dicatat)."""
    popup = read_popup(s)
    popup["buttons"] = [{"id": short_id(el.Id), "text": (el.Text or el.Tooltip or "").strip()}
                        for el, _ in iter_elements(find(s, "wnd[1]")) if el.Type == "GuiButton"]
    return popup


def press_teco(s, columns, number, result):
    """Tekan tombol TECO satu kali, lalu baca statusnya."""
    try:                                          # mulai sini status PRO bisa tidak pasti
        press(s, BTN_TECO)
        if has_popup(s):
            result["popup"] = popup = describe_popup(s)
            log.warning(f"{TCODE}: popup {popup}")
            raise SapError(f"muncul popup '{popup['title']}'\nTeks: {' '.join(popup['texts']) or '-'}\n"
                           f"Tombol: {', '.join(b['text'] or b['id'] for b in popup['buttons']) or '-'}\n"
                           f"Popup dibiarkan terbuka, belum diklik.")
        _, _, row = read_row(s, columns, number)
    except Exception as e:
        raise SapError(f"Hasil TECO tidak pasti. {CHECK_FIRST}\n{e}")
    result.update(status=row["status"], remarks=row["remarks"])
    if row["status"].upper() != "S":
        raise SapError(f"TECO tidak sukses: [{row['status'] or '-'}] {row['remarks'] or 'tanpa Remarks'}. {CHECK_FIRST}")


def run_teco(s, pro_number, dry_run=True, result=None):
    """TECO satu PRO. `result` (dict) diisi bertahap, jadi tetap tercatat kalau berhenti di tengah."""
    result = {} if result is None else result
    number = check_pro_number(pro_number)         # kosong / bukan angka -> error sebelum SAP dibuka
    result.update(pro_number=number, dry_run=dry_run, checked=False)
    system = str(s.Info.SystemName).strip().upper()
    if system in BLOCKED_SYSTEMS:
        raise SapError(f"{TCODE}: sistem {system} diblokir. Hanya untuk QA/DEV.")
    info = read_order_info(s, number)
    reason = skip_reason(info)
    if reason:
        raise SapError(f"PRO {number} tidak di-TECO: {reason}")
    plant = info["plant"].strip().upper()
    if not plant:
        raise SapError(f"PRO {number}: plant kosong di CO03.")

    run_tcode(s, TCODE)
    option = fill_screen(s, number, plant)
    vkey(s, 8)                                    # hanya menampilkan daftar
    stop_on_popup(s, "setelah F8")
    check_success(s, f"{TCODE}: F8")
    grid, columns, row = read_row(s, None, number)
    result.update(plant=plant, option=option["id"], columns=columns)
    if row["action"].upper() != TECO:
        raise SapError(f"{TCODE}: Action = '{row['action']}', bukan TECO. Remarks: {row['remarks'] or '-'}")
    if dry_run:
        log.info(f"[DRY-RUN] PRO {number} siap di-TECO")
        return result

    tick_row(s, grid, columns, number)
    log.info(f"{TCODE}: TECO SUNGGUHAN untuk PRO {number}")
    press_teco(s, columns, number, result)
    after = wait_order_info(s, number, lambda i: TECO in i["system_status"])
    result["system_status"] = after["system_status"]
    if TECO not in after["system_status"]:
        raise SapError(f"{TCODE} melaporkan sukses, tapi system status PRO {number} belum TECO "
                       f"({' '.join(after['system_status'])}). {CHECK_FIRST}")
    result["checked"] = True
    log.info(f"PRO {number}: TECO selesai")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro-number", required=True)
    ap.add_argument("--execute", action="store_true", help="TECO sungguhan (default: berhenti di tabel)")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        number = check_pro_number(args.pro_number)
        s = get_session(args.sysid, args.client)
        print(json.dumps(run_teco(s, number, dry_run=not args.execute), indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()