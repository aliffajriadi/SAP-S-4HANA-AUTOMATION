"""
blocks/gigr/run_gigr.py - Isi fase GI/GR. Dipanggil dari main.py (step_gigr).

Urutan (PRO yang tidak memenuhi syarat dilewati dan dicatat di logs\\gigr_skipped.json):
  1. order_info  : PRO sudah Delivered / status sudah lewat MFG -> lewati.
  2. check_stock : cek stok komponen (CO03 + MB52). Sudah pernah GI -> lewati.
  2b. backflush : centang Backflush dilepas di CO02 (kalau tidak, Confirm mengeluarkan komponen lagi).
  3. add_stock   : yang kurang ditambah lewat MIGO 561, lalu stok dicek SEKALI lagi.
  4. prepare_pro : CO02 (release, PREP, ISSU, MFG). PRO yang sudah MFG tidak diulang.
  5. per PRO     : syarat REL + MFG + Delivered 0 -> isi PP03 -> upload test -> upload sungguhan
                   -> CO03: Delivered harus = qty GR.
Khusus MI11: langkah MB52 dan MIGO dilewati, batch semua baris = nomor PRO, upload test harus semua S.
Hasil untuk fase Confirm: ctx["gigr"]["done"] (nomor PRO, batch GR, qty GR).
"""
import json
import random
from datetime import date, datetime

from app_paths import logs_dir, upload_path
from blocks.gigr.backflush import clear_backflush
from blocks.gigr.check_stock import check_stock, print_summary
from blocks.gigr.co02 import prepare_pro
from blocks.gigr.migo import add_stock
from blocks.gigr.order_info import read_order_info, wait_order_info
from blocks.gigr.pp03 import TEMPLATE_NAME, create_pp03_file, open_template
from blocks.gigr.upload_gi_gr import upload_gi_gr
from sap_core import SapError, log

READY_STATUS = "MFG"                              # user status sebelum GI/GR
FINISHED_STATUSES = {"CMP", "TECO"}               # user status yang sudah lewat MFG
MAX_LINES = 20                                    # baris maksimum di dialog (sisanya di log)


def limit_lines(lines):
    """Potong daftar panjang supaya dialog tetap muat di layar."""
    if len(lines) <= MAX_LINES:
        return lines
    return lines[:MAX_LINES] + [f"... dan {len(lines) - MAX_LINES} lagi (lihat log)"]


def shortage_lines(stock_results):
    """Teks komponen yang stoknya kurang."""
    return [f"PRO {r['pro_number']}: {c['material']} butuh {c['need']:,} {c['uom']}, "
            f"batch terbesar {c['largest_batch']:,}"
            for r in stock_results for c in r["need_stock"]]


def to_check_lines(stock_results):
    """Teks komponen yang tidak bisa diputuskan program."""
    return [f"PRO {r['pro_number']}: {c['material']} ({c['reason']})"
            for r in stock_results for c in r["to_check"]]


def skip_order(ctx, number, reason, group="gigr"):
    """Lewati PRO: catat di log, ctx[group], dan logs\\<group>_skipped.json (gigr / confirm)."""
    log.warning(f"PRO {number} dilewati: {reason}")
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "system": ctx.get("system"),
             "pro_number": number, "reason": reason}
    ctx[group]["skipped"].append(entry)
    path = logs_dir() / f"{group}_skipped.json"
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        entries = []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries + [entry], indent=2, ensure_ascii=False), encoding="utf-8")


def finished_reason(info):
    """Alasan PRO tidak perlu diproses lagi. Kosong = boleh lanjut."""
    if info["delivered"] or "DLV" in info["system_status"]:
        return f"sudah Delivered {info['delivered']:,} {info['uom']}"
    if FINISHED_STATUSES & set(info["user_status"]):
        return f"user status sudah {'/'.join(info['user_status'])}"
    return ""


def not_ready_reason(info):
    """Syarat sebelum isi PP03: REL + MFG + Delivered 0. Kosong = siap."""
    if "REL" not in info["system_status"]:
        return f"system status bukan REL ({' '.join(info['system_status'])})"
    if READY_STATUS not in info["user_status"]:
        return f"user status bukan {READY_STATUS} ({'/'.join(info['user_status']) or 'kosong'})"
    return finished_reason(info)


def check_all(s, ctx, numbers):
    """Cek stok semua PRO. `used` = stok yang sudah dijatah PRO sebelumnya di run ini.
    PRO yang komponennya sudah pernah keluar -> dilewati (GI mungkin sudah diposting)."""
    used, results = {}, []
    for number in numbers:
        trial = dict(used)
        stock = check_stock(s, number, trial)
        if stock["any_withdrawn"]:
            skip_order(ctx, number, "ada komponen yang sudah dikeluarkan (Withdrawn > 0) tapi Delivered 0. Cek MB51")
            continue
        used = trial
        print_summary(stock)
        results.append(stock)
    return results


def new_batch_number():
    """Nomor batch baru: YYMMDD hari ini + 4 angka acak (pola batch yang ada: 2309270001)."""
    return f"{date.today():%y%m%d}{random.randint(1, 9999):04d}"


def add_missing_stock(s, result, dry_run, save):
    """MIGO sekaligus untuk semua komponen yang kurang: sebesar kebutuhan, ke batch yang
    stoknya terbesar. Belum ada stok sama sekali -> batch baru (MIGO wajib isi batch)."""
    items, new_batches = [], {}
    for stock in result["stock"]:
        for c in stock["need_stock"]:
            batch = c["largest_batch_number"]
            if not batch and not c["total_stock"]:
                key = (c["material"], c["plant"], c["sloc"])      # PRO lain, material sama -> batch sama
                batch = new_batches.setdefault(key, new_batch_number())
            items.append({"material": c["material"], "qty": c["need"], "uom": c["uom"],
                          "plant": c["plant"], "sloc": c["sloc"], "batch": batch})
    for (material, _, _), batch in new_batches.items():
        log.info(f"{material}: belum ada stok, pakai batch baru {batch}")

    def on_posted(documents):                     # nomor dokumen langsung tercatat
        result["migo"] = list(documents)
        save()

    try:
        add_stock(s, items, result["stock"][0]["decimal"], dry_run=dry_run, on_posted=on_posted)
    except SapError as e:
        done = [d["document"] for d in result["migo"]]
        raise SapError(f"Tambah stok gagal: {e}\n\nCO02 belum dijalankan. "
                       f"Dokumen MIGO yang sudah terbentuk: {', '.join(done) or '-'}")


def post_order(s, ctx, stock, save):
    """Isi PP03 + upload + cek Delivered untuk satu PRO yang sudah MFG."""
    number, result = stock["pro_number"], ctx["gigr"]
    info = wait_order_info(s, number, lambda i: not not_ready_reason(i))
    reason = not_ready_reason(info)
    if reason:
        skip_order(ctx, number, reason)
        return
    excel = create_pp03_file(stock, info["total_qty"], info["uom"], info["gr_sloc"])
    posted = upload_gi_gr(s, excel["file"], dry_run=False, strict_test=stock["order_batch"])
    done = {"pro_number": number, "material": stock["material"], "gr_batch": excel["gr_batch"],
            "gr_qty": excel["gr_qty"], "gr_uom": excel["gr_uom"], "gr_sloc": excel["gr_sloc"],
            "gi_documents": posted["gi_documents"], "gr_documents": posted["gr_documents"],
            "warnings": posted["warnings"], "file": excel["history_file"], "delivered_ok": False}
    result["done"].append(done)
    save()                                        # sudah terposting: catat sebelum cek berikutnya
    after = wait_order_info(s, number, lambda i: i["delivered"] == done["gr_qty"])
    if after["delivered"] != done["gr_qty"]:
        raise SapError(f"PRO {number} SUDAH terposting (GR {', '.join(done['gr_documents'])}), tapi Delivered "
                       f"{after['delivered']:,} tidak sama dengan qty GR {done['gr_qty']:,}. Jangan upload ulang.")
    done["delivered_ok"] = True
    save()


def summary_text(ctx):
    """Teks untuk dialog selesai."""
    result, dry_run, lines = ctx["gigr"], ctx["dry_run"], []
    for d in result["done"]:
        lines.append(f"PRO {d['pro_number']}: GR {d['gr_qty']:,} {d['gr_uom']}, batch {d['gr_batch']}")
        lines.append(f"  Dok. GI {', '.join(d['gi_documents'])} | GR {', '.join(d['gr_documents'])}")
        lines += [f"  Peringatan: {w}" for w in d["warnings"]]
    if dry_run:
        lines += [f"PRO {x['pro_number']}: siap diproses" for x in result["stock"]]
    if result["skipped"]:
        lines += ["", "Dilewati:"] + [f"  PRO {x['pro_number']}: {x['reason']}" for x in result["skipped"]]
    if result["backflush"]:
        lines += ["", "Backflush yang akan dilepas:" if dry_run else "Backflush dilepas:"]
        lines += [f"  PRO {b['pro_number']}: {', '.join(t['material'] for t in b['ticked'])}" for b in result["backflush"]]
    if result["migo"]:
        lines += ["", "Stok yang akan ditambah (MIGO 561):" if dry_run else "Stok ditambah (MIGO 561):"]
        for doc in result["migo"]:
            if doc["document"]:
                lines.append(f"Dokumen {doc['document']}:")
            for m in doc["items"]:
                qty = f"{m['qty']:,.3f}".rstrip("0").rstrip(".")
                lines.append(f"  {m['material']}: {qty} {m['uom']}, batch {m['batch'] or '-'}")
    return ("DRY-RUN, tidak ada yang diubah\n\n" if dry_run else "") + "\n".join(limit_lines(lines))


def run_gigr(s, ctx, save=lambda: None):
    """Jalankan fase GI/GR untuk semua ctx["pro_numbers"]. Hasil di ctx["gigr"].
    save = fungsi simpan context. Return teks ringkasan untuk dialog."""
    dry_run = ctx["dry_run"]
    result = ctx["gigr"] = {"stock": [], "backflush": [], "migo": [], "co02": [], "done": [], "skipped": []}
    open_template()                               # template bermasalah -> ketahuan sebelum SAP diubah
    upload_path(TEMPLATE_NAME)                    # file upload masih terbuka di Excel -> sama

    # 1. PRO yang sudah selesai dilewati
    infos = {}
    for number in ctx["pro_numbers"]:
        info = read_order_info(s, number)
        reason = finished_reason(info)
        if reason:
            skip_order(ctx, number, reason)
        elif not info["gr_sloc"]:
            raise SapError(f"PRO {number}: SLoc di tab Goods Receipt kosong. Isi dulu di CO02. "
                           f"Tidak ada yang diubah.")
        else:
            infos[number] = info

    # 2. cek stok
    result["stock"] = check_all(s, ctx, list(infos))
    numbers = [x["pro_number"] for x in result["stock"]]
    if not numbers:
        raise SapError("Tidak ada PRO yang bisa diproses.\n\n" + "\n".join(
            limit_lines([f"PRO {x['pro_number']}: {x['reason']}" for x in result["skipped"]])))
    unclear = to_check_lines(result["stock"])
    if unclear:
        raise SapError("Ada komponen yang perlu dicek manual. Tidak ada yang diubah.\n\n"
                       + "\n".join(limit_lines(unclear)))

    # 2b. lepas Backflush: sebelum MIGO dan release, jadi kalau gagal belum ada yang diposting
    for number in numbers:
        try:
            cleared = clear_backflush(s, number, dry_run=dry_run)
        except SapError as e:
            raise SapError(f"Cek Backflush gagal di PRO {number}: {e}\n\nMIGO dan GI/GR belum dijalankan.")
        if cleared["ticked"]:
            result["backflush"].append(cleared)
            save()

    # 3. tambah stok yang kurang, cek sekali lagi
    shortages = shortage_lines(result["stock"])
    if shortages:
        for line in shortages:
            log.warning(f"Stok kurang: {line}")
        add_missing_stock(s, result, dry_run, save)
        if not dry_run:
            result["stock"] = check_all(s, ctx, numbers)
            left = shortage_lines(result["stock"]) + to_check_lines(result["stock"])
            if left:
                raise SapError("Stok masih kurang setelah ditambah lewat MIGO. CO02 belum dijalankan.\n\n"
                               + "\n".join(limit_lines(left)))

    # 4. CO02, hanya PRO yang belum MFG
    for number in numbers:
        if READY_STATUS in infos[number]["user_status"]:
            log.info(f"PRO {number}: sudah {READY_STATUS}, CO02 dilewati")
            continue
        try:
            result["co02"].append(prepare_pro(s, number, dry_run=dry_run))
            save()
        except SapError as e:
            done = [r["pro_number"] for r in result["co02"]]
            raise SapError(f"CO02 gagal di PRO {number}: {e}\n\n"
                           f"CO02 sudah selesai sebelum ini: {', '.join(done) or '-'}")

    # 5. isi PP03 + upload, satu PRO satu file
    for stock in result["stock"]:
        number = stock["pro_number"]
        try:
            if not dry_run:
                post_order(s, ctx, stock, save)
            elif stock["all_ok"]:                 # stok belum ditambah -> batch belum lengkap
                info = infos[number]
                create_pp03_file(stock, info["total_qty"], info["uom"], info["gr_sloc"], dry_run=True)
        except SapError as e:
            done = [d["pro_number"] for d in result["done"] if d["delivered_ok"]]
            raise SapError(f"GI/GR gagal di PRO {number}: {e}\n\n"
                           f"PRO yang sudah selesai GI/GR: {', '.join(done) or '-'}")
    return summary_text(ctx)