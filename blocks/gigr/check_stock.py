"""
blocks/gigr/check_stock.py - Blok: check_stock (CO03 + MB52)

Cek apakah komponen PRO bisa di-GI:
  1. CO03 : baca komponen PRO. Sisa butuh = Reqmt Qty - Quantity Withdrawn.
  2. MB52 : baca stok semua komponen (material ditempel lewat clipboard).
  3. Bandingkan. Aturan: harus ada SATU batch yang stok Unrestricted-nya >= sisa butuh.
     Beberapa cukup -> nomor batch terkecil. Batch TIDAK digabung (600 + 700 != cukup untuk 1000).

Khusus plant di ORDER_BATCH_PLANTS (MI11): MB52 dilewati, batch semua komponen = nomor PRO.

Hanya MEMBACA, tidak mengubah data SAP. Isi clipboard Windows tertimpa.

Hasil:
  components : aman, lengkap dengan batch terpilih (untuk GI)
  need_stock : tidak ada batch yang cukup (untuk MIGO nanti)
  to_check   : tidak bisa diputuskan program (satuan beda, SLoc kosong, bulk, phantom)
  skipped    : tidak perlu GI (deleted, atau sudah dikeluarkan semua)
  all_ok     : True kalau need_stock dan to_check kosong

Tes sendiri (dari folder utama):
  python -m blocks.gigr.check_stock --pro 1100143113
"""
import argparse
import json
import time
from decimal import Decimal, InvalidOperation

from sap_core import (SapError, check_success, find, find_grid, get_columns, get_session,
                      get_table_column_index, has_popup, log, press, read_alv, run_tcode,
                      set_text, status_bar, vkey)

# --- CO03: ID dari rekaman VBS + capture ------------------------------------
TCODE_ORDER = "CO03"
FLD_ORDER = "wnd[0]/usr/ctxtCAUFVD-AUFNR"
BTN_COMPONENTS = "wnd[0]/tbar[1]/btn[6]"
TBL_COMPONENTS = "wnd[0]/usr/tblSAPLCOMKTCTRL_0120"
TXT_ORDER_SHOWN = "wnd[0]/usr/subORD_HEADER:SAPLCOKO1:0800/txtPSFC_DISP-AUFNR"
TXT_MATERIAL_SHOWN = "wnd[0]/usr/subORD_HEADER:SAPLCOKO1:0800/ctxtCAUFVD-MATNR"
TXT_PLANT_SHOWN = "wnd[0]/usr/subORD_HEADER:SAPLCOKO1:0800/ctxtCAUFVD-WERKS"
TXT_ENTRY_COUNT = "wnd[0]/usr/txtRC27X-ENTRIES"
COMPONENT_COLS = {
    "item": "RESBD-POSNR", "material": "RESBD-MATNR", "description": "RESBD-MATXT",
    "required": "RESBD-MENGE", "withdrawn": "RESBD-DENMNG", "uom": "RESBD-EINHEIT",
    "plant": "RESBD-WERKS", "sloc": "RESBD-LGORT", "operation": "RESBD-VORNR",
    "reservation_item": "RESBD-RSPOS", "sort_string": "RESBD-SORTF",
}
FLAG_COLS = {                                     # kotak centang: dibaca lewat .Selected
    "deleted": "RESBD-XLOEK", "bulk": "RESBD-SCHGT", "phantom": "RESBD-DUMPS",
    "backflush": "RESBD-RGEKZ",
}

# --- MB52: ID dari rekaman VBS + capture ------------------------------------
TCODE_STOCK = "MB52"
FLD_MATERIAL_LOW = "wnd[0]/usr/ctxtMATNR-LOW"
BTN_MATERIAL_MULTI = "wnd[0]/usr/btn%_MATNR_%_APP_%-VALU_PUSH"
BTN_PASTE = "wnd[1]/tbar[0]/btn[24]"              # tempel dari clipboard
BTN_MULTI_OK = "wnd[1]/tbar[0]/btn[8]"
FLD_PLANT = "wnd[0]/usr/ctxtWERKS-LOW"
FLD_SLOC = "wnd[0]/usr/ctxtLGORT-LOW"
STOCK_COLS = ("MATNR", "WERKS", "LGORT", "CHARG", "MEINS", "LABST")   # LABST = Unrestricted

# Pesan MB52 "tidak ada stok" (login EN). Pesan lain dianggap error, supaya
# gangguan tidak terbaca sebagai stok kosong.
NO_STOCK_WORDS = ("no stock", "no data")

# --- Aturan bisnis ----------------------------------------------------------
ORDER_BATCH_PLANTS = {"MI11"}                     # tanpa MB52 & MIGO, batch = nomor PRO


# ============================================================================
# Angka
# ============================================================================
def detect_decimal(texts):
    """Tentukan tanda desimal user SAP ('.' atau ',') dari contoh angka di layar.
    Perlu, karena '1,000' bisa berarti 1000 atau 1. Tidak jelas -> error, bukan tebak."""
    unclear = False
    for raw in texts:
        text = raw.replace(" ", "").rstrip("-")
        dots, commas = text.count("."), text.count(",")
        if not dots and not commas:
            continue
        if dots and commas:
            return "." if text.rfind(".") > text.rfind(",") else ","
        sep, other = (".", ",") if dots else (",", ".")
        if max(dots, commas) > 1:
            return other                          # 1.000.000 -> titik = ribuan
        left, right = text.split(sep)
        if left in ("", "0") or len(left) > 3 or len(right) != 3:
            return sep                            # 0.000 / 1000.000 / 5.5
        unclear = True
    if unclear:
        raise SapError("Format angka SAP tidak jelas (titik/koma). Cek SU3 > Defaults > Decimal Notation.")
    return "."


def parse_qty(text, decimal):
    """'1,000.000' -> Decimal(1000). Minus di belakang (format SAP) didukung."""
    value = (text or "").replace(" ", "")
    if not value:
        return Decimal(0)
    negative = value.endswith("-")
    value = value.rstrip("-").replace("," if decimal == "." else ".", "").replace(decimal, ".")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise SapError(f"Angka tidak bisa dibaca: '{text}'")
    return -number if negative else number


def as_number(value):
    """Decimal -> int / float (supaya rapi di JSON)."""
    return int(value) if value == value.to_integral_value() else float(value)


# ============================================================================
# CO03 - komponen PRO
# ============================================================================
def is_flag_on(cell):
    """Kotak centang: .Selected. Selain itu: teks 'X'."""
    if "CheckBox" in getattr(cell, "Type", ""):
        return bool(cell.Selected)
    return (getattr(cell, "Text", "") or "").strip().upper() == "X"


def read_component_rows(s):
    """Baca semua baris komponen sambil scroll.
    Tidak pakai read_table karena read_table tidak bisa membaca kotak centang."""
    table = find(s, TBL_COMPONENTS)
    text_index = {k: get_table_column_index(table, f) for k, f in COMPONENT_COLS.items()}
    flag_index = {k: get_table_column_index(table, f) for k, f in FLAG_COLS.items()}
    total, rows, seen, start = table.RowCount, [], set(), 0
    while start < total:
        find(s, TBL_COMPONENTS).verticalScrollbar.position = start
        table = find(s, TBL_COMPONENTS)           # wajib ambil ulang setelah scroll
        actual, visible = table.verticalScrollbar.position, table.VisibleRowCount
        for r in range(visible):
            if actual + r >= total or actual + r in seen:
                continue
            seen.add(actual + r)
            try:
                material = table.GetCell(r, text_index["material"]).Text.strip()
            except Exception:
                continue                          # baris kosong di bawah tabel
            if not material:
                continue
            row = {k: table.GetCell(r, c).Text.strip() for k, c in text_index.items()}
            row.update({k: is_flag_on(table.GetCell(r, c)) for k, c in flag_index.items()})
            rows.append(row)
        if actual + visible <= start:             # tidak bisa maju lagi
            break
        start = actual + visible
    return rows


def read_components(s, pro_number):
    """Buka PRO di CO03, baca komponen. Return (material PRO, list komponen)."""
    run_tcode(s, TCODE_ORDER)
    set_text(s, FLD_ORDER, pro_number)
    vkey(s, 0)
    if has_popup(s):
        raise SapError(f"CO03: popup saat buka PRO {pro_number}: '{find(s, 'wnd[1]').Text}'")
    check_success(s, f"buka PRO {pro_number}")
    press(s, BTN_COMPONENTS)
    check_success(s, f"komponen PRO {pro_number}")

    shown = find(s, TXT_ORDER_SHOWN).Text.strip().lstrip("0")
    if shown != pro_number.lstrip("0"):
        raise SapError(f"CO03 menampilkan PRO {shown}, bukan {pro_number}")
    material = find(s, TXT_MATERIAL_SHOWN).Text.strip()

    rows = read_component_rows(s)
    count_text = find(s, TXT_ENTRY_COUNT).Text.strip()
    if count_text.isdigit() and int(count_text) != len(rows):
        raise SapError(f"CO03: terbaca {len(rows)} komponen, layar menulis {count_text}")
    if not rows:
        raise SapError(f"PRO {pro_number} tidak punya komponen")
    log.info(f"CO03 PRO {pro_number} ({material}): {len(rows)} komponen")
    return material, rows


def read_order_plant(s):
    """Plant PRO dari header layar komponen (dipanggil setelah read_components)."""
    return find(s, TXT_PLANT_SHOWN).Text.strip().upper()


# ============================================================================
# MB52 - stok
# ============================================================================
def copy_to_clipboard(lines):
    """Isi clipboard Windows, satu nilai per baris. Dicoba ulang kalau dipakai program lain."""
    import win32clipboard                         # bagian dari pywin32
    text, last_error = "\r\n".join(lines), None
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
        except Exception as e:
            last_error = e
            time.sleep(0.2)
            continue
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return
    raise SapError(f"Clipboard sedang dipakai program lain: {last_error}")


def read_stock(s, materials, plants, slocs):
    """MB52 untuk daftar material. Return list baris ALV (nilai masih teks).
    Plant / SLoc lebih dari satu -> field dikosongkan, disaring di Python."""
    run_tcode(s, TCODE_STOCK)
    set_text(s, FLD_MATERIAL_LOW, "")
    copy_to_clipboard(materials)
    press(s, BTN_MATERIAL_MULTI)
    if not has_popup(s):
        raise SapError("MB52: popup pilihan material tidak muncul")
    press(s, BTN_PASTE)
    press(s, BTN_MULTI_OK)
    if has_popup(s):
        raise SapError(f"MB52: popup belum tertutup: '{find(s, 'wnd[1]').Text}'")
    set_text(s, FLD_PLANT, plants[0] if len(plants) == 1 else "")
    set_text(s, FLD_SLOC, slocs[0] if len(slocs) == 1 else "")
    vkey(s, 0)
    check_success(s, "isi filter MB52")
    vkey(s, 8)

    grid = None if has_popup(s) else find_grid(find(s, "wnd[0]/usr"))
    if grid is None:
        msg_type, msg_text = status_bar(s)
        if any(w in msg_text.lower() for w in NO_STOCK_WORDS):
            log.warning(f"MB52: {msg_text}")
            return []
        raise SapError(f"MB52: hasil tidak muncul. Pesan SAP: [{msg_type}] {msg_text}")

    missing = [c for c in STOCK_COLS if c not in get_columns(grid)]
    if missing:
        raise SapError(f"MB52: kolom {missing} tidak ada di layout. Tampilkan kolom itu dulu.")
    rows = [r for r in read_alv(grid, list(STOCK_COLS)) if r["MATNR"]]    # buang baris total
    foreign = {r["MATNR"].upper() for r in rows} - set(materials)
    if foreign:                                   # tempel gagal -> MB52 menampilkan material lain
        raise SapError(f"MB52: ada material di luar daftar ({sorted(foreign)[:3]}...). "
                       f"Filter material tidak terpasang.")
    log.info(f"MB52: {len(rows)} baris stok untuk {len(materials)} material")
    return rows


# ============================================================================
# Bandingkan
# ============================================================================
def group_components(rows, decimal):
    """Gabung komponen yang sama (material + plant + SLoc), jumlahkan sisa butuh.
    Return (list kebutuhan, list yang dilewati)."""
    needs, skipped = {}, []
    for row in rows:
        remaining = parse_qty(row["required"], decimal) - parse_qty(row["withdrawn"], decimal)
        reason = "deleted" if row["deleted"] else "sudah dikeluarkan semua" if remaining <= 0 else ""
        if reason:
            skipped.append({"item": row["item"], "material": row["material"], "reason": reason})
            continue
        key = (row["material"].upper(), row["plant"].upper(), row["sloc"].upper())
        need = needs.setdefault(key, {
            "material": key[0], "plant": key[1], "sloc": key[2], "description": row["description"],
            "items": [], "lines": [], "need": Decimal(0), "uoms": set(), "flags": set(), "backflush": False})
        need["items"].append(row["item"])
        need["lines"].append({"item": row["item"], "qty": as_number(remaining),
                              "sort_string": row.get("sort_string", "")})     # untuk Excel PP03
        need["need"] += remaining
        need["uoms"].add(row["uom"].upper())
        need["flags"] |= {f for f in ("bulk", "phantom") if row[f]}
        need["backflush"] = need["backflush"] or row["backflush"]
    return list(needs.values()), skipped


def compare(needs, stock_rows, decimal, used=None, order_batch=""):
    """Pilih batch per kebutuhan. Return (components, need_stock, to_check).
    order_batch diisi -> semua komponen pakai batch itu, stok tidak dibandingkan.
    used = {(material, plant, sloc, batch): jumlah} yang sudah dijatah PRO lain; ikut diperbarui."""
    used = {} if used is None else used
    components, need_stock, to_check = [], [], []
    for n in needs:
        batches = [
            {"batch": r["CHARG"], "stock": parse_qty(r["LABST"], decimal), "uom": r["MEINS"].upper()}
            for r in stock_rows
            if (r["MATNR"].upper(), r["WERKS"].upper(), r["LGORT"].upper())
            == (n["material"], n["plant"], n["sloc"])]
        key = (n["material"], n["plant"], n["sloc"])
        for b in batches:                         # kurangi jatah PRO sebelumnya
            b["stock"] -= used.get((*key, b["batch"]), Decimal(0))
        out = {"items": n["items"], "lines": n["lines"], "material": n["material"], "description": n["description"],
               "plant": n["plant"], "sloc": n["sloc"], "uom": "/".join(sorted(n["uoms"])),
               "need": as_number(n["need"]), "backflush": n["backflush"]}
        reason = ""
        if n["flags"]:
            reason = f"komponen {'/'.join(sorted(n['flags']))}"
        elif not n["sloc"]:
            reason = "SLoc kosong di PRO"
        elif len(n["uoms"]) > 1 or any(b["uom"] not in n["uoms"] for b in batches):
            reason = f"satuan beda: PRO {sorted(n['uoms'])}, stok {sorted({b['uom'] for b in batches})}"
        if reason:
            to_check.append({**out, "reason": reason})
            continue
        if order_batch:
            components.append({**out, "batch": order_batch, "batch_stock": None})
            continue
        enough = sorted((b for b in batches if b["stock"] >= n["need"]), key=lambda b: b["batch"])
        if enough:
            batch_key = (*key, enough[0]["batch"])
            used[batch_key] = used.get(batch_key, Decimal(0)) + n["need"]
            components.append({**out, "batch": enough[0]["batch"],
                               "batch_stock": as_number(enough[0]["stock"])})
        else:
            largest = max(batches, key=lambda b: b["stock"], default={"batch": ""})
            need_stock.append({
                **out, "largest_batch_number": largest["batch"],      # tujuan tambah stok (MIGO)
                "largest_batch": as_number(max((b["stock"] for b in batches), default=Decimal(0))),
                "total_stock": as_number(sum((b["stock"] for b in batches), Decimal(0)))})
    return components, need_stock, to_check


def check_stock(s, pro_number, used=None):
    """Cek stok semua komponen satu PRO (CO03 + MB52). Tidak mengubah data.
    Beberapa PRO: pakai dict `used` yang sama, supaya satu batch tidak terhitung dua kali."""
    pro_number = str(pro_number).strip()
    if not pro_number.isdigit():
        raise SapError(f"Nomor PRO harus angka: '{pro_number}'")
    material, rows = read_components(s, pro_number)
    decimal = detect_decimal([r[k] for r in rows for k in ("required", "withdrawn")])
    needs, skipped = group_components(rows, decimal)
    order_batch = pro_number if read_order_plant(s) in ORDER_BATCH_PLANTS else ""
    stock_rows = []
    if order_batch:
        log.info(f"PRO {pro_number}: MB52 dan MIGO dilewati, batch = nomor PRO")
    elif needs:
        stock_rows = read_stock(s, sorted({n["material"] for n in needs}),
                                sorted({n["plant"] for n in needs}),
                                sorted({n["sloc"] for n in needs}))
    components, need_stock, to_check = compare(needs, stock_rows, decimal, used, order_batch)
    return {"pro_number": pro_number, "material": material,
            "decimal": decimal, "order_batch": bool(order_batch),
            "any_withdrawn": any(parse_qty(r["withdrawn"], decimal) for r in rows),
            "all_ok": not need_stock and not to_check,
            "components": components, "need_stock": need_stock,
            "to_check": to_check, "skipped": skipped}


def print_summary(result):
    """Tabel ringkas untuk manusia."""
    line = "{:<8} {:<20} {:>12} {:<4} {}"
    print(f"\nPRO {result['pro_number']} - material {result['material']}")
    print(line.format("STATUS", "KOMPONEN", "BUTUH", "SAT", "KETERANGAN"))
    for c in result["components"]:
        print(line.format("OK", c["material"], f"{c['need']:,}", c["uom"],
                          f"batch {c['batch'] or '-'} " + ("(stok tidak dicek)" if c["batch_stock"] is None
                                                            else f"(stok {c['batch_stock']:,})")))
    for c in result["need_stock"]:
        print(line.format("KURANG", c["material"], f"{c['need']:,}", c["uom"],
                          f"batch terbesar {c['largest_batch']:,}, total {c['total_stock']:,}"))
    for c in result["to_check"]:
        print(line.format("CEK", c["material"], f"{c['need']:,}", c["uom"], c["reason"]))
    for c in result["skipped"]:
        print(line.format("LEWAT", c["material"], "", "", c["reason"]))
    print(f"\nOK {len(result['components'])} | KURANG {len(result['need_stock'])} | "
          f"CEK {len(result['to_check'])} | LEWAT {len(result['skipped'])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pro", required=True, help="nomor PRO, mis. 1100143113")
    ap.add_argument("--json", action="store_true", help="tampilkan hasil lengkap (JSON)")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()
    try:
        s = get_session(args.sysid, args.client)
        result = check_stock(s, args.pro)
    except SapError as e:
        log.error(e)
        raise SystemExit(1)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print_summary(result)


if __name__ == "__main__":
    main()
