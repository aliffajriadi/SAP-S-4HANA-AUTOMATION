"""
blocks/confirmation/run_confirm.py - Isi fase Confirm. Dipanggil dari main.py (step_confirm).

Per PRO (yang tidak memenuhi syarat dilewati dan dicatat di logs\\confirm_skipped.json):
  1. CO03  : Delivered = Total Qty, dan system status belum CNF / PCNF / TECO / CLSD.
             USER status TECO itu normal setelah GR, jadi tidak dipakai sebagai syarat.
  1b. CO03 : tidak boleh ada Backflush tercentang (konfirmasi akan mengeluarkan komponen lagi) -> berhenti.
             Operations: satu-satunya operasi yang bukan QM.
  2. PP06  : satu baris, yield = Delivered, VORNR = operasi itu.
  3. Upload: sekali (tidak ada mode test).
  4. CO03  : system status CNF, Delivered dan komponen yang keluar TIDAK berubah
             (kalau berubah, konfirmasi ikut memposting GR / GI kedua) -> berhenti.
  5. TECO  : ZPP_AUTO_TECO_PRO (blok teco). Ada peringatan apa pun dari konfirmasi (termasuk COGI)
             -> TECO dilewati dan dicatat, PRO tetap terhitung sudah dikonfirmasi.
"""
from app_paths import upload_path
from blocks.confirmation.operations import read_production_operation
from blocks.confirmation.pp06 import TEMPLATE_NAME, create_pp06_file, open_template
from blocks.confirmation.teco import run_teco
from blocks.confirmation.upload_conf import upload_conf
from blocks.gigr.backflush import describe, ticked_components
from blocks.gigr.check_stock import detect_decimal, parse_qty, read_components
from blocks.gigr.order_info import read_order_info, wait_order_info
from blocks.gigr.run_gigr import limit_lines, skip_order
from sap_core import SapError, log

CONFIRMED = "CNF"
PARTIAL = "PCNF"
FINISHED = {CONFIRMED, PARTIAL, "TECO", "CLSD"}   # SYSTEM status: tidak dikonfirmasi lagi


def check_files():
    """Template / file upload bermasalah -> ketahuan sebelum SAP diubah."""
    open_template()
    upload_path(TEMPLATE_NAME)


def skip_reason(info):
    """Alasan PRO tidak dikonfirmasi. Kosong = boleh lanjut."""
    finished = FINISHED & set(info["system_status"])
    if finished:
        return f"system status sudah {'/'.join(sorted(finished))}"
    if not info["delivered"]:
        return "belum GR (Delivered 0)"
    if info["delivered"] != info["total_qty"]:
        return f"Delivered {info['delivered']:,} tidak sama dengan Total Qty {info['total_qty']:,}"
    return ""


def withdrawn_by_item(rows):
    """{nomor item: qty yang sudah keluar} dari komponen CO03."""
    decimal = detect_decimal([r[k] for r in rows for k in ("required", "withdrawn")])
    return {r["item"]: parse_qty(r["withdrawn"], decimal) for r in rows}


def check_before_confirm(s, number):
    """Cek terakhir sebelum konfirmasi. Return (qty keluar per item, nomor operasi)."""
    _, rows = read_components(s, number)
    ticked = ticked_components(rows)
    if ticked:
        raise SapError(f"PRO {number}: Backflush masih tercentang, konfirmasi akan mengeluarkan komponen lagi. "
                       f"Belum dikonfirmasi.\n{describe(ticked)}\n"
                       f"Lepas dulu: python -m blocks.gigr.backflush --pro-number {number} --execute")
    return withdrawn_by_item(rows), read_production_operation(s, number)


def confirm_order(s, ctx, info, save):
    """Isi PP06 + upload + cek CO03 untuk satu PRO yang memenuhi syarat."""
    number = info["pro_number"]
    issued, operation = check_before_confirm(s, number)
    excel = create_pp06_file(number, info["plant"], info["delivered"], operation)
    row = upload_conf(s, excel["file"], dry_run=False)["rows"][0]
    done = {"pro_number": number, "material": info["material"], "yield": info["delivered"],
            "uom": info["uom"], "operation": row["operation"], "confirmation": row["confirmation"],
            "message": row["message"], "file": excel["history_file"], "warnings": [], "checked": False}
    if row["type"] == "W":
        done["warnings"].append(row["message"])
    ctx["confirm"]["done"].append(done)
    save()                                        # sudah terposting: catat sebelum cek berikutnya

    posted = f"PRO {number} SUDAH dikonfirmasi ({row['confirmation'] or row['message']})"
    if row["operation"].zfill(4) != operation:
        raise SapError(f"{posted}, tapi operasinya '{row['operation']}', bukan {operation}. Jangan upload ulang.")
    after = wait_order_info(s, number, lambda i: CONFIRMED in i["system_status"])
    if after["delivered"] != info["delivered"]:
        raise SapError(f"{posted}, tapi Delivered berubah {info['delivered']:,} -> {after['delivered']:,}. "
                       f"Konfirmasi mungkin membuat GR kedua. Cek MB51.")
    if withdrawn_by_item(read_components(s, number)[1]) != issued:
        raise SapError(f"{posted}, tapi jumlah komponen yang keluar berubah. "
                       f"Konfirmasi mungkin membuat GI kedua. Cek MB51.")
    if PARTIAL in after["system_status"]:
        done["warnings"].append("status baru PCNF: masih ada operasi yang belum dikonfirmasi")
    elif CONFIRMED not in after["system_status"]:
        raise SapError(f"{posted}, tapi system status belum CNF ({' '.join(after['system_status'])}). "
                       f"Jangan upload ulang.")
    done["checked"] = True
    save()


def teco_order(s, ctx, done, save):
    """TECO untuk PRO yang baru selesai dikonfirmasi. Hasil di done["teco"]."""
    number = done["pro_number"]
    done["teco"] = result = {}
    if done["warnings"]:
        result["skipped"] = "konfirmasi punya peringatan, cek COGI dulu: " + "; ".join(done["warnings"])
        skip_order(ctx, number, f"TECO dilewati, {result['skipped']}", group="confirm")
        save()
        return
    try:
        run_teco(s, number, dry_run=False, result=result)
    except Exception as e:                        # termasuk error COM: konfirmasi sudah terposting
        result["error"] = str(e)
        raise SapError(f"PRO {number} SUDAH dikonfirmasi ({done['confirmation'] or done['message']}), "
                       f"tapi TECO gagal: {e}\n\nJangan jalankan Confirm lagi untuk PRO ini. Setelah dicek di CO03, "
                       f"TECO saja: python -m blocks.confirmation.teco --pro-number {number} --execute")
    finally:
        save()


def teco_text(done):
    teco = done.get("teco") or {}
    return "TECO" if teco.get("checked") else "belum TECO"


def summary_text(ctx):
    """Teks untuk dialog selesai."""
    result, lines = ctx["confirm"], []
    for d in result["done"]:
        lines.append(f"PRO {d['pro_number']}: yield {d['yield']:,} {d['uom']}, "
                     f"operasi {d['operation']}, konfirmasi {d['confirmation'] or '-'}, {teco_text(d)}")
        lines += [f"  Peringatan: {w}" for w in d["warnings"]]
    lines += [f"PRO {n}: siap dikonfirmasi" for n in result["ready"] if ctx["dry_run"]]
    confirmed = {d["pro_number"] for d in result["done"]}   # yang TECO-nya dilewati sudah ada di atas
    skipped = [x for x in result["skipped"] if x["pro_number"] not in confirmed]
    if skipped:
        lines += ["", "Dilewati:"] + [f"  PRO {x['pro_number']}: {x['reason']}" for x in skipped]
    return ("DRY-RUN, tidak ada yang diubah\n\n" if ctx["dry_run"] else "") + "\n".join(limit_lines(lines))


def run_confirm(s, ctx, save=lambda: None):
    """Jalankan fase Confirm untuk semua ctx["pro_numbers"]. Hasil di ctx["confirm"].
    save = fungsi simpan context. Return teks ringkasan untuk dialog."""
    result = ctx["confirm"] = {"ready": [], "done": [], "skipped": []}
    check_files()
    infos = []
    for number in ctx["pro_numbers"]:
        info = read_order_info(s, number)
        reason = skip_reason(info)
        if reason:
            skip_order(ctx, number, reason, group="confirm")
        else:
            infos.append(info)
    result["ready"] = [i["pro_number"] for i in infos]
    if ctx["dry_run"]:
        for info in infos:
            _, operation = check_before_confirm(s, info["pro_number"])
            create_pp06_file(info["pro_number"], info["plant"], info["delivered"], operation, dry_run=True)
        return summary_text(ctx)
    if not infos:
        raise SapError("Tidak ada PRO yang bisa dikonfirmasi.\n\n" + "\n".join(
            limit_lines([f"PRO {x['pro_number']}: {x['reason']}" for x in result["skipped"]])))
    for info in infos:
        try:
            confirm_order(s, ctx, info, save)
            log.info(f"PRO {info['pro_number']}: konfirmasi selesai")
            teco_order(s, ctx, result["done"][-1], save)
        except SapError as e:
            done = [f"{d['pro_number']} ({teco_text(d)})" for d in result["done"] if d["checked"]]
            raise SapError(f"Fase Confirm berhenti di PRO {info['pro_number']}: {e}\n\n"
                           f"PRO yang sudah dikonfirmasi: {', '.join(done) or '-'}")
    return summary_text(ctx)