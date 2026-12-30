"""
blocks/gigr/backflush.py - Blok: clear_backflush (CO02 > Components)

Komponen yang Backflush-nya tercentang ikut dikeluarkan lagi saat konfirmasi (GI kedua), jadi
centangnya dilepas SEBELUM GI/GR:
  1. CO03: baca komponen. Tidak ada yang tercentang -> selesai, CO02 tidak dibuka.
  2. CO02: lepas centang, baca ulang semua baris, Save SEKALI.
  3. CO03: baca ulang. Masih tercentang -> berhenti.
Komponen yang sudah Deleted tidak dihitung. Popup tidak diklik: program berhenti.

Blok ini MENGUBAH PRO, jadi default dry-run (hanya menampilkan daftarnya).

Tes sendiri (dari folder project):
  python -m blocks.gigr.backflush --pro-number 1100021844             # lihat daftar
  python -m blocks.gigr.backflush --pro-number 1100021844 --execute   # lepas centang + Save
"""
import argparse
import json
import time

from blocks.gigr.check_stock import (BTN_COMPONENTS, COMPONENT_COLS, FLAG_COLS, TBL_COMPONENTS,
                                     TXT_ENTRY_COUNT, TXT_ORDER_SHOWN, is_flag_on, read_components)
from blocks.gigr.co02 import check_pro_number, discard_changes, open_order
from sap_core import (SapError, check_success, find, get_session, get_table_column_index, has_popup,
                      log, press, read_popup, vkey)

TCODE = "CO02"
BLOCKED_SYSTEMS = ("S4P",)                        # produksi: tidak boleh diubah
VERIFY_TRIES, VERIFY_PAUSE = 4, 2                 # SAP kadang telat memperbarui PRO setelah Save


def ticked_components(rows):
    """Komponen aktif yang Backflush-nya tercentang (rows dari read_components)."""
    return [r for r in rows if r["backflush"] and not r["deleted"]]


def describe(rows):
    return "\n".join(f"- item {r['item']}: {r['material']}" for r in rows)


def stop_on_popup(s, context):
    if has_popup(s):
        popup = read_popup(s)
        raise SapError(f"{TCODE}: popup {context}: '{popup['title']}' {' '.join(popup['texts'])}. Tidak diklik.")


def scan_rows(s, untick):
    """Telusuri semua komponen di CO02 sambil scroll. untick=True -> lepas centang Backflush.
    Return list {item, material} yang tadinya tercentang (sebelum dilepas)."""
    expected = find(s, TXT_ENTRY_COUNT).Text.strip()
    if not expected.isdigit():
        raise SapError(f"{TCODE}: jumlah komponen di layar tidak terbaca ('{expected}')")
    expected = int(expected)
    table = find(s, TBL_COMPONENTS)
    cols = {"item": COMPONENT_COLS["item"], "material": COMPONENT_COLS["material"],
            "deleted": FLAG_COLS["deleted"], "backflush": FLAG_COLS["backflush"]}
    index = {k: get_table_column_index(table, f) for k, f in cols.items()}
    total, seen, count, ticked, start = table.RowCount, set(), 0, [], 0
    while start < total and count < expected:
        find(s, TBL_COMPONENTS).verticalScrollbar.position = start
        stop_on_popup(s, "saat scroll komponen")
        table = find(s, TBL_COMPONENTS)           # wajib ambil ulang setelah scroll
        actual, visible = table.verticalScrollbar.position, table.VisibleRowCount
        for r in range(visible):
            if actual + r >= total or actual + r in seen:
                continue
            seen.add(actual + r)
            try:
                material = table.GetCell(r, index["material"]).Text.strip()
            except Exception:
                continue                          # baris di bawah tabel
            if not material:                      # CO02 punya banyak baris kosong untuk input
                continue
            count += 1
            cell = table.GetCell(r, index["backflush"])
            if not is_flag_on(cell) or is_flag_on(table.GetCell(r, index["deleted"])):
                continue
            row = {"item": table.GetCell(r, index["item"]).Text.strip(), "material": material}
            ticked.append(row)
            if untick:
                try:
                    cell.selected = False
                except Exception as e:
                    raise SapError(f"{TCODE}: Backflush item {row['item']} ({material}) tidak bisa dilepas: {e}")
        if actual + visible <= start:             # tidak bisa maju lagi
            break
        start = actual + visible
    if count != expected:
        raise SapError(f"{TCODE}: terbaca {count} komponen, layar menulis {expected}")
    return ticked


def untick_and_save(s, pro_number):
    """CO02: lepas semua centang Backflush, cek, Save sekali."""
    try:
        open_order(s, pro_number)
        press(s, BTN_COMPONENTS)
        stop_on_popup(s, "saat buka Components")
        check_success(s, f"{TCODE} komponen PRO {pro_number}")
        shown = find(s, TXT_ORDER_SHOWN).Text.strip()
        if shown.lstrip("0") != pro_number.lstrip("0"):
            raise SapError(f"{TCODE} menampilkan PRO {shown}, bukan {pro_number}")
        scan_rows(s, untick=True)
        left = scan_rows(s, untick=False)
        if left:
            raise SapError(f"{TCODE}: Backflush masih tercentang setelah dilepas, tidak di-Save:\n{describe(left)}")
    except Exception as e:                        # termasuk error COM: jangan tinggalkan PRO terkunci
        discard_changes(s)
        raise e if isinstance(e, SapError) else SapError(f"{TCODE}: gagal melepas Backflush: {e}")
    vkey(s, 11)
    stop_on_popup(s, "saat Save")
    check_success(s, f"{TCODE} Save")


def clear_backflush(s, pro_number, dry_run=True):
    """Pastikan tidak ada Backflush tercentang. Return {pro_number, ticked, cleared, dry_run}."""
    pro_number = check_pro_number(pro_number)
    system = str(s.Info.SystemName).strip().upper()
    if system in BLOCKED_SYSTEMS:
        raise SapError(f"{TCODE}: sistem {system} diblokir. Hanya untuk QA/DEV.")
    ticked = ticked_components(read_components(s, pro_number)[1])
    result = {"pro_number": pro_number, "ticked": [{"item": r["item"], "material": r["material"]} for r in ticked],
              "cleared": False, "dry_run": dry_run}
    if not ticked:
        log.info(f"PRO {pro_number}: tidak ada Backflush yang tercentang")
        return result
    if dry_run:
        log.info(f"[DRY-RUN] PRO {pro_number}: Backflush akan dilepas:\n{describe(ticked)}")
        return result
    untick_and_save(s, pro_number)
    for attempt in range(1, VERIFY_TRIES + 1):    # hanya membaca ulang, Save tidak diulang
        left = ticked_components(read_components(s, pro_number)[1])
        if not left:
            break
        if attempt == VERIFY_TRIES:
            raise SapError(f"PRO {pro_number}: Backflush masih tercentang di CO03 setelah Save:\n{describe(left)}")
        time.sleep(VERIFY_PAUSE)
    result["cleared"] = True
    log.info(f"PRO {pro_number}: Backflush dilepas dari {len(ticked)} komponen")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro-number", required=True)
    ap.add_argument("--execute", action="store_true", help="lepas centang + Save (default: lihat daftar saja)")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        s = get_session(args.sysid, args.client)
        print(json.dumps(clear_backflush(s, args.pro_number, dry_run=not args.execute), indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()