"""
main.py - PINTU MASUK UTAMA. Menyambung blok jadi 1 alur (test case PRO).

Tiap FASE = 1 fungsi step_xxx(s, ctx). Semua hasil disimpan di `ctx`
(dict) dan ditulis ke logs/context.json setelah tiap fase.
Fase baru (CO01, release, GI, konfirmasi, GR, ...) cukup:
  1. bikin blok baru di blocks/  (mis. blocks/co01.py)
  2. bikin fungsi step_co01(s, ctx) di sini
  3. tambahkan ke daftar PHASES

Pakai (dari folder AUTOMATION CREATE PRO):
  python main.py --max-items 18                  # dialog awal: pilih fase (PRO / GI/GR / Confirm ...)
  python main.py --run pro                       # hanya PRO (tanpa dialog pilih fase)
  python main.py --run pro,gigr                  # 1 alur: PRO baru langsung diproses GI/GR
  python main.py --run pro,gigr,confirm          # 1 alur sampai konfirmasi + TECO
  python main.py --run confirm --pro-numbers 1100290147   # PRO yang sudah GR
  python main.py --run gigr --pro-numbers 1100290147,1100290148
                                                 # GI/GR untuk PRO yang sudah ada
  (kombinasi: pro | gigr | confirm | pro,gigr | gigr,confirm | pro,gigr,confirm;
   pro + confirm tanpa gigr ditolak. Urutan otomatis.)
  python main.py --max-items 18 --dry-run        # CS02 cek saja
  python main.py --until bom                     # berhenti setelah fase bom
  python main.py --plant SM11 --xiaomi
  python main.py --no-dialog                     # error cukup di log, tanpa dialog
  python main.py --max-skips 3                   # SAP tolak material -> skip + kandidat lain
  python main.py --ignore-skiplist               # coba lagi material yang pernah ditolak

Folder kerja (logs\\, output\\) = folder .exe (atau folder project saat python).

Build exe (jalankan dari folder project, templates\\PP04.xlsx harus ada):
  python -m PyInstaller --onefile --console --name sap_pro_chain --paths . ^
      --add-data "templates\\PP004.xlsx;." --add-data "templates\\PP003.xlsx;." ^
      --add-data "templates\\PP006.xlsx;." ^
      --hidden-import openpyxl ^
      --hidden-import win32com.client --hidden-import pythoncom --hidden-import pywintypes ^
      --hidden-import dialogs --hidden-import app_paths --hidden-import sap_core ^
      --hidden-import skiplist ^
      --hidden-import blocks.bom.search --hidden-import blocks.bom.cs02 ^
      --hidden-import blocks.bom.mm03 --hidden-import blocks.bom.planned_order ^
      --hidden-import blocks.bom.pp04 --hidden-import blocks.bom.upload_pro ^
      --hidden-import blocks.bom.routing --hidden-import blocks.gigr.run_gigr ^
      --hidden-import blocks.gigr.check_stock --hidden-import blocks.gigr.co02 ^
      --hidden-import blocks.gigr.migo --hidden-import blocks.gigr.order_info ^
      --hidden-import blocks.gigr.pp03 --hidden-import blocks.gigr.upload_gi_gr ^
      --hidden-import blocks.confirmation.pp06 --hidden-import blocks.confirmation.upload_conf ^
      --hidden-import blocks.confirmation.run_confirm --hidden-import blocks.confirmation.teco ^
      --hidden-import win32clipboard main.py
  (blok fase baru, mis. blocks.gigr.xxx, ditambah sebagai --hidden-import juga)
"""
import argparse
import json
import re
import sys
import traceback
from datetime import date, datetime

from app_paths import check_not_locked, ensure_output_file, logs_dir, upload_path
from blocks.bom.search import (XIAOMI_CUSTOMER, XIAOMI_MATERIAL_PATTERN,
                        choose_plant_and_mode, find_bom_header)
from blocks.bom.cs02 import BomPopupError, trim_bom_items
from blocks.bom.mm03 import read_material_info
from blocks.bom.planned_order import (DEFAULT_QTY, PlannedOrderRejected, create_planned_order,
                                  week_info)
from blocks.bom.pp04 import create_pp04_file
from blocks.bom.upload_pro import UploadRowError, upload_pro
from blocks.bom.routing import check_routing
from blocks.confirmation.run_confirm import check_files as check_confirm_files, run_confirm
from blocks.gigr.run_gigr import run_gigr
from sap_core import SapError, SapNoData, get_session, log
from skiplist import add_skipped, load_skipped, system_key

CONTEXT_FILE = logs_dir() / "context.json"     # sejajar .exe (bukan folder kerja terminal)
ERROR_FILE = logs_dir() / "error.log"          # detail error tak terduga
SHOW_DIALOG = True                             # False kalau --no-dialog
BOM_USAGE = "1"            # BOM usage produksi
MAX_CANDIDATES = 5         # material cadangan kalau kena popup di CS02
ROUTING_CHECK_PLANTS = {"SM11"}   # plant yang kandidatnya dicek routing (hanya mode Xiaomi)
ROUTING_ROUNDS = 3         # maks putaran cari kandidat baru kalau tidak ada yang punya routing
MAX_SKIPS = 3              # maks material yang boleh ditolak SAP (lalu diganti) dalam 1 run


class CandidateFailed(SapError):
    """Material gagal di CS02 (popup). Ganti kandidat, tapi TIDAK masuk skip list / --max-skips."""
    record = False
    msg_text = ""


REJECTIONS = (PlannedOrderRejected, UploadRowError, CandidateFailed)   # -> kandidat lain
ATTEMPT_KEYS = ("mm03", "planned_order", "needs_planned_order", "pp04", "upload_pro",
                "pro_numbers", "cs02")             # hasil 1 percobaan material (dibersihkan saat skip)

# Planned order (API pp021) dibutuhkan untuk material Xiaomi:
PLANNED_ORDER_PLANTS = {"MI11"}                  # plant Xiaomi: selalu
XIAOMI_CUSTOMERS = {"1000000013", "3000000021"}  # SM11: customer header Xiaomi
                                                 # (3000000021 masih asumsi dokumen)


# ============================================================================
# FASE
# ============================================================================
def needs_routing_check(ctx):
    """Cek routing (SE16N/MAPL) hanya untuk SM11 mode Xiaomi. Plant lain: tidak berubah."""
    return (ctx["plant"] in ROUTING_CHECK_PLANTS and ctx["xiaomi"]
            and not ctx.get("no_routing_check"))


def find_bom_with_routing(s, ctx, search_args):
    """Cari kandidat -> cek routing. Tidak ada yang punya routing -> cari kandidat BARU
    (material yang sudah dicek dilewati), maksimal `routing_rounds` putaran."""
    plant, rounds = ctx["plant"], ctx["routing_rounds"]
    search_args = dict(search_args)
    excluded = list(search_args.pop("exclude_materials", None) or [])   # sudah ditolak / dicoba
    no_routing = []
    ctx["routing"] = {"rounds": 0, "no_routing": no_routing}
    for round_no in range(1, rounds + 1):
        log.info(f"Cari kandidat putaran {round_no}/{rounds}")
        try:
            # apply_filter=False: setelah ini langsung pindah ke CS02, filter ALV tidak perlu
            bom = find_bom_header(s, plant, apply_filter=False,
                                  exclude_materials=list(excluded), **search_args)
        except SapNoData:
            if round_no == 1:
                raise
            raise SapError(f"Tidak ada kandidat baru di {plant} setelah {len(excluded)} material "
                           f"dicek tanpa routing: {no_routing}")
        ctx["routing"]["rounds"] = round_no
        result = check_routing(s, bom["candidates"], plant)
        no_routing.extend(result["no_routing"])
        excluded.extend(c["material"] for c in bom["candidates"])
        if result["valid"]:
            first_original = bom["candidates"][0]["material"]
            bom["candidates"] = result["valid"]
            bom.update(result["valid"][0])             # material/alt_bom/item_count kandidat terpilih
            if bom["material"] != first_original:      # data header lama sudah tidak berlaku
                for key in ("base_qty", "base_uom", "components"):
                    bom.pop(key, None)
            return bom
        log.warning(f"Putaran {round_no}: {len(bom['candidates'])} kandidat, "
                    f"tidak ada yang punya routing")
    raise SapError(f"Setelah {rounds} putaran tidak ada kandidat yang punya routing di {plant}. "
                   f"Dicek tanpa routing: {no_routing}. "
                   f"Naikkan --routing-rounds atau --candidates.")


def step_bom(s, ctx):
    """Fase 1 - YPP_BOM_ALL: cari kandidat material.
    SM11 mode Xiaomi: kandidat juga dicek routing-nya (SE16N, tabel MAPL)."""
    xiaomi = ctx["xiaomi"]
    search_args = dict(
        max_items=ctx["max_items"], max_candidates=ctx["candidates"],
        usage=BOM_USAGE,
        customer=XIAOMI_CUSTOMER if xiaomi else None,
        material_pattern=XIAOMI_MATERIAL_PATTERN if xiaomi else None,
        check_types=not xiaomi,
    )
    # material yang sudah dicoba di run ini + yang pernah ditolak SAP (skip list) dilewati
    exclude = set(ctx.get("tried_materials", []))
    if not ctx.get("ignore_skiplist"):
        exclude |= load_skipped(system_key(s), ctx["plant"])
    if exclude:
        log.info(f"Dilewati (sudah dicoba / skip list): {sorted(exclude)}")
        search_args["exclude_materials"] = sorted(exclude)
    if needs_routing_check(ctx):
        bom = find_bom_with_routing(s, ctx, search_args)
    else:
        bom = find_bom_header(s, ctx["plant"], **search_args)    # tanpa exclude = alur lama
    ctx["bom"] = {k: v for k, v in bom.items() if k != "components"}
    # material terpilih sementara = kandidat pertama (dipilih ulang di fase MM03)
    ctx["material"], ctx["alt_bom"] = bom["material"], bom["alt_bom"]


def pick_candidate(ctx):
    """Pilih kandidat pertama yang belum dicoba -> material untuk percobaan ini.
    Dipanggil di awal fase MM03 (sebelum planned order dan CS02)."""
    tried = set(ctx.get("tried_materials", []))
    for cand in ctx["bom"]["candidates"]:
        if cand["material"] not in tried:
            ctx["material"], ctx["alt_bom"] = cand["material"], cand["alt_bom"]
            ctx["item_count"] = cand["item_count"]
            return
    raise SapError("Tidak ada kandidat yang belum dicoba.")


def step_cs02(s, ctx):
    """Fase 3 - CS02: hapus item > batas pada material terpilih.
    Jalan SETELAH planned order, supaya material yang ditolak API tidak ikut diubah BOM-nya.
    Kena popup -> CandidateFailed (ganti kandidat)."""
    max_items, material = ctx["max_items"], ctx["material"]
    alt_bom, count = ctx["alt_bom"], ctx["item_count"]
    log.info(f"CS02: {material} (alt {alt_bom}), {count} item")
    if count <= max_items:
        log.info(f"{count} item <= batas {max_items} -> CS02 dilewati")
        ctx["cs02"] = {"message": "Tidak perlu hapus", "item_count": count}
        return
    try:
        result = trim_bom_items(s, material, ctx["plant"], BOM_USAGE, alt_bom,
                                max_items, dry_run=ctx["dry_run"], expected_count=count)
    except BomPopupError as e:
        log.warning(f"{e} -> coba material berikutnya")
        raise CandidateFailed(str(e))
    ctx["cs02"] = {**result, "skipped": []}


def needs_planned_order(ctx):
    """MI11 -> selalu. SM11 -> hanya mode Xiaomi. Plant lain -> tidak."""
    return ctx["plant"] in PLANNED_ORDER_PLANTS or ctx["xiaomi"]


def step_mm03(s, ctx):
    """Fase 1 - MM03: ambil Material Cust. Code + Project Code (untuk planned order).
    Hanya untuk material Xiaomi (MI11, atau SM11 mode Xiaomi).
    Di awal fase ini kandidat dipilih (pick_candidate)."""
    pick_candidate(ctx)
    log.info(f"Material percobaan ini: {ctx['material']}")
    if not needs_planned_order(ctx):
        log.info(f"Plant {ctx['plant']} non-Xiaomi -> MM03 / planned order dilewati")
        ctx["needs_planned_order"] = False
        return
    info = read_material_info(s, ctx["material"])
    if ctx["xiaomi"] and info["customer"] not in XIAOMI_CUSTOMERS:
        raise SapError(f"{ctx['material']}: customer di MM03 = {info['customer']}, "
                       f"bukan Xiaomi {sorted(XIAOMI_CUSTOMERS)}")
    ctx["needs_planned_order"] = True
    ctx["mm03"] = info


def step_planned_order(s, ctx):
    """Fase 4 - API pp021: buat planned order (hanya material Xiaomi)."""
    if not ctx.get("needs_planned_order"):
        log.info("Planned order tidak perlu -> dilewati")
        return
    client = s.Info.Client                      # client SAP yang sedang login
    mm03 = ctx["mm03"]
    result = create_planned_order(
        client, ctx["material"], ctx["plant"], mm03["project"], mm03["xm_code"],
        start_date=date.fromisoformat(ctx["start_date"]), qty=ctx["pro_qty"],
        user=s.Info.User, dry_run=ctx["dry_run"],
    )
    ctx["planned_order"] = result               # tanpa password


def step_pp04_file(s, ctx):
    """Fase 5 - Siapkan file PP04 (Excel) untuk upload Create PRO. Tidak menyentuh SAP.
    Plant dengan planned order: tanggal harus di minggu ISO yang sama, qty <= qty planned order."""
    planned_week = plan_amount = None
    if ctx.get("needs_planned_order"):
        w = week_info(date.fromisoformat(ctx["start_date"]))
        planned_week = (w["week_start_date"], w["week_end_date"])
        plan_amount = ctx["pro_qty"]               # qty planned order = qty PRO
    ctx["pp04"] = create_pp04_file(
        ctx["plant"], ctx["material"], ctx["pro_qty"],
        start_date=ctx["start_date"], finish_date=ctx.get("finish_date"),
        count=1, planned_week=planned_week, plan_amount=plan_amount,
        dry_run=ctx["dry_run"],
    )


def show_message(title, text):
    """Dialog info. Gagal tampil -> cukup log."""
    if not SHOW_DIALOG:
        return
    try:
        from dialogs import show_info
        show_info(title, text)
    except Exception as e:
        log.warning(f"Dialog info gagal tampil: {e}")


def created_orders_text(result, skipped=None):
    """Daftar Production Order yang berhasil dibuat (AUFNR_OUT).
    skipped = material yang ditolak SAP lalu diganti (kalau ada)."""
    lines = [f"{r['order']}    (material {r['material']}, ID {r['id']})" for r in result["rows"]]
    text = f"{result['count']} Production Order berhasil dibuat:\n\n" + "\n".join(lines)
    if skipped:
        text += "\n\nDilewati (ditolak SAP):\n" + "\n".join(
            f"- {x['material']} ({x['phase']}): {x['message']}" for x in skipped)
    return text


def finish_group(ctx, group, title, text):
    """Fase selesai. Masih ada fase berikutnya -> cukup log (jangan berhenti menunggu klik OK).
    Fase terakhir -> satu dialog berisi hasil semua fase yang jalan."""
    ctx.setdefault("summary", []).append([GROUP_TITLE[group], text])
    if ctx.get("last_group", group) != group:
        log.info(f"Fase {GROUP_TITLE[group]} selesai -> lanjut fase berikutnya\n{text}")
        return
    parts = ctx["summary"]
    if len(parts) > 1:
        title = " + ".join(name for name, _ in parts) + " selesai"
        text = "\n\n".join(f"--- {name} ---\n{part}" for name, part in parts)
    show_message(title, text)


def step_upload_pro(s, ctx):
    """Fase 6 - ZPP_UPLOAD_PRO: upload file PP04 -> PRO terbentuk. Sukses -> dialog nomor PRO."""
    pp04 = ctx.get("pp04") or {}
    if ctx["dry_run"] or not pp04.get("file"):
        log.info("Upload PRO dilewati (dry-run / file PP04 belum ditulis)")
        return
    result = upload_pro(s, pp04["file"], pp04["count"], dry_run=False)
    ctx["upload_pro"] = result                  # orders (AUFNR_OUT) dipakai fase GI/GR nanti
    ctx["pro_numbers"] = result["orders"]
    finish_group(ctx, "pro", "Upload PRO sukses",
                 created_orders_text(result, ctx.get("skipped_materials")))


def step_gigr(s, ctx):
    """Fase GI/GR - cek stok, MIGO kalau kurang, CO02, isi PP03, upload GI/GR. Isinya di blocks/gigr/run_gigr.py."""
    text = run_gigr(s, ctx, save=lambda: save_context(ctx))
    finish_group(ctx, "gigr", "Fase GI/GR selesai", text)


def step_confirm(s, ctx):
    """Fase Confirm - isi PP06, ZPP_UPLOAD_CONF, TECO. Isinya di blocks/confirmation/run_confirm.py."""
    text = run_confirm(s, ctx, save=lambda: save_context(ctx))
    finish_group(ctx, "confirm", "Fase Confirm selesai", text)


# Urutan fase. Fase baru tinggal ditambah di sini.
# PRE_PHASES jalan sekali. MATERIAL_PHASES dijalankan per material: kalau SAP MENOLAK material
# (planned order / upload), material dicatat ke skip list lalu diulang dengan kandidat lain.
PRE_PHASES = [
    ("bom", step_bom),
]
MATERIAL_PHASES = [
    ("mm03", step_mm03),                       # + pilih kandidat
    ("planned_order", step_planned_order),    # sebelum CS02: ditolak API -> BOM belum diubah
    ("cs02", step_cs02),
    ("pp04_file", step_pp04_file),
    ("upload_pro", step_upload_pro),
]
GIGR_PHASES = [("gigr", step_gigr)]            # isi: blocks/gigr/run_gigr.py
CONFIRM_PHASES = [("confirm", step_confirm)]   # isi: blocks/confirmation/run_confirm.py
PHASES = PRE_PHASES + MATERIAL_PHASES + GIGR_PHASES + CONFIRM_PHASES   # pilihan --until

# ---- Pilihan fase yang dijalankan (dialog awal / --run) ----
# Urutan selalu PRO -> GI/GR -> Confirm. Hanya kombinasi ini yang boleh (dialog ceklis & --run)
# (PRO + Confirm tanpa GI/GR sengaja tidak ada).
RUN_GROUPS = ("pro", "gigr", "confirm")
RUN_COMBOS = (                                     # kombinasi yang boleh
    ("pro",), ("gigr",), ("confirm",),
    ("pro", "gigr"), ("gigr", "confirm"), ("pro", "gigr", "confirm"),
)
GROUP_TITLE = {"pro": "PRO", "gigr": "GI/GR", "confirm": "Confirm"}
GROUP_ALIASES = {"gi/gr": "gigr", "gi": "gigr", "gr": "gigr", "gi_gr": "gigr",
                 "confirmation": "confirm", "conf": "confirm", "konfirmasi": "confirm"}
GROUP_READY = {"pro": True, "gigr": True, "confirm": True}    # ubah ke True saat bloknya jadi


# ============================================================================
def save_context(ctx):
    CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTEXT_FILE.write_text(json.dumps(ctx, indent=2, ensure_ascii=False), encoding="utf-8")


def handle_rejection(s, ctx, error):
    """SAP menolak material -> catat ke skip list, siapkan percobaan berikutnya.
    Error teknis (login, jaringan, popup) TIDAK lewat sini. SapError kalau batas --max-skips
    tercapai atau tidak ada kandidat lagi."""
    material, phase = ctx.get("material", "?"), ctx.get("current_phase", "?")
    text = getattr(error, "msg_text", "") or str(error)
    log.warning(f"Material {material} ditolak SAP di fase {phase}: {text}")
    record = getattr(error, "record", True)      # False = cuma ganti kandidat (popup CS02)
    if record:
        add_skipped(system_key(s), ctx["plant"], material, phase, text,
                    (ctx.get("pp04") or {}).get("ids"))
        ctx.setdefault("skipped_materials", []).append(
            {"material": material, "phase": phase, "message": text})
    ctx.setdefault("tried_materials", []).append(material)
    save_context(ctx)

    skipped = ctx.setdefault("skipped_materials", [])
    summary = "\n".join(f"- {x['material']} ({x['phase']}): {x['message']}" for x in skipped)
    if len(skipped) >= ctx["max_skips"]:
        raise SapError(f"Batas --max-skips ({ctx['max_skips']}) tercapai. "
                       f"Material ditolak SAP:\n{summary}")
    for key in ATTEMPT_KEYS:                          # hasil percobaan gagal dibuang
        ctx.pop(key, None)
    tried = set(ctx["tried_materials"])
    remaining = [c for c in ctx["bom"]["candidates"] if c["material"] not in tried]
    if remaining:
        log.info(f"Lanjut ke kandidat berikutnya: {remaining[0]['material']}")
        return
    log.info("Kandidat habis -> cari kandidat baru")
    ctx["current_phase"] = "bom"
    try:
        step_bom(s, ctx)                              # material yang sudah dicoba dilewati
    except SapNoData:
        raise SapError(f"Tidak ada kandidat baru. Material ditolak SAP:\n{summary}")
    save_context(ctx)


def run_one(s, ctx, name, step):
    ctx["current_phase"] = name
    log.info(f"===== FASE {name.upper()} =====")
    step(s, ctx)
    save_context(ctx)


def run_pro_phases(s, ctx, until=None):
    """Fase PRO: BOM sekali, lalu fase per material (skip + kandidat lain kalau ditolak SAP).
    Return True kalau berhenti karena --until."""
    for name, step in PRE_PHASES:
        run_one(s, ctx, name, step)
        if name == until:
            return True
    while True:
        try:
            for name, step in MATERIAL_PHASES:
                run_one(s, ctx, name, step)
                if name == until:
                    return True
            return False
        except REJECTIONS as e:
            handle_rejection(s, ctx, e)


def run_pipeline(s, ctx, until=None, groups=("pro",)):
    """Jalankan fase yang dipilih, urutan tetap: PRO -> GI/GR -> Confirm."""
    if "pro" in groups and run_pro_phases(s, ctx, until):
        return
    for group, phases in (("gigr", GIGR_PHASES), ("confirm", CONFIRM_PHASES)):
        if group not in groups:
            continue
        if not ctx.get("pro_numbers"):
            if ctx.get("dry_run"):
                log.info(f"Dry-run: fase {GROUP_TITLE[group]} dilewati (belum ada nomor PRO)")
                continue
            raise SapError(f"Fase {GROUP_TITLE[group]}: nomor PRO belum ada.")
        for name, step in phases:
            run_one(s, ctx, name, step)
            if name == until:
                return


# ============================================================================
# Pilihan fase + nomor PRO untuk GI/GR / Confirm
# ============================================================================
def parse_run(text):
    """'pro,gigr' / 'gi/gr+confirm' -> tuple fase berurutan. SapError kalau kombinasi tidak boleh."""
    names = [x.strip().lower() for x in re.split(r"[,+\s]+", text or "") if x.strip()]
    groups = set()
    for name in names:
        name = GROUP_ALIASES.get(name, name)
        if name not in RUN_GROUPS:
            raise SapError(f"Fase '{name}' tidak dikenal. Pilihan: pro, gigr, confirm.")
        groups.add(name)
    chosen = tuple(g for g in RUN_GROUPS if g in groups)
    if not chosen:
        raise SapError("Tidak ada fase yang dipilih.")
    if chosen not in RUN_COMBOS:
        if "pro" in chosen and "confirm" in chosen:
            raise SapError("Confirm harus lewat GI/GR. Pilih PRO + GI/GR + Confirm.")
        raise SapError("Kombinasi fase tidak diizinkan.")
    return chosen


def last_group(groups, until=None):
    """Grup terakhir yang benar-benar jalan (--until bisa menghentikan lebih awal)."""
    if "pro" in groups and until in [n for n, _ in PRE_PHASES + MATERIAL_PHASES]:
        return "pro"
    return until if until in groups else groups[-1]


def resume_note(ctx, group):
    """Petunjuk melanjutkan kalau gagal di tengah rantai fase. Kosong kalau gagal di fase pertama."""
    groups = ctx["run"]
    if group not in groups[1:]:
        return ""
    if any("error" in (d.get("teco") or {}) for d in (ctx.get("confirm") or {}).get("done", [])):
        return ""                                  # sudah dikonfirmasi: petunjuk TECO ada di pesan error
    i = groups.index(group)
    return (f"\n\nSudah selesai: {', '.join(GROUP_TITLE[g] for g in groups[:i])} "
            f"(PRO {', '.join(ctx.get('pro_numbers') or [])}). Setelah masalahnya beres, jalankan lagi "
            f"dengan centang {' + '.join(GROUP_TITLE[g] for g in groups[i:])} saja.")


def choose_run(run_arg=None):
    """--run diisi -> dipakai. Kosong -> dialog ceklis (diulang kalau kombinasi tidak boleh).
    Return tuple fase, atau None kalau Batal."""
    if run_arg:
        return parse_run(run_arg)
    from dialogs import ask_checklist, show_error
    checked = {"pro"}                                  # default: PRO tercentang
    while True:
        picked = ask_checklist(
            "Pilih Fase", "Centang fase yang dijalankan (urutan otomatis: PRO, GI/GR, Confirm):",
            [(GROUP_TITLE[g], g in checked) for g in RUN_GROUPS])
        if picked is None:
            return None
        checked = {g for g in RUN_GROUPS if GROUP_TITLE[g] in picked}
        try:
            return parse_run(",".join(sorted(checked)))
        except SapError as e:
            msg = "Pilih minimal satu fase." if not checked else str(e)
            show_error("Pilihan fase tidak valid", msg)


def parse_pro_numbers(text):
    """'1100290147, 1100290148' -> list nomor (angka saja, tanpa duplikat, urutan terjaga)."""
    items = re.findall(r"\S+", (text or "").replace(",", " ").replace(";", " "))
    bad = [x for x in items if not x.isdigit()]
    if bad:
        raise SapError(f"Nomor PRO harus angka. Tidak valid: {bad}")
    numbers = list(dict.fromkeys(items))
    if not numbers:
        raise SapError("Nomor PRO kosong.")
    return numbers


def load_context():
    """Context run terakhir (kosong kalau belum ada / rusak). Dibaca SEBELUM ditimpa."""
    try:
        return json.loads(CONTEXT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def resolve_pro_numbers(ctx, previous, cli_value=None):
    """Nomor PRO untuk GI/GR / Confirm kalau fase PRO tidak dijalankan.
    --pro-numbers diisi -> dipakai. Kosong -> satu dialog isian, terisi nomor run terakhir
    (kalau ada dan sistemnya sama)."""
    if cli_value:
        ctx["pro_numbers"], ctx["pro_source"] = parse_pro_numbers(cli_value), "cli"
        return
    last = previous.get("pro_numbers") or []
    usable = bool(last) and previous.get("system") in (None, ctx.get("system"))
    if not SHOW_DIALOG:
        if not usable:
            raise SapError("Nomor PRO belum ada. Isi lewat --pro-numbers.")
        ctx["pro_numbers"], ctx["pro_source"] = list(last), "run_terakhir"
        return
    from dialogs import ask_text, show_error
    text = "\n".join(last) if usable else ""     # terisi nomor run terakhir, bisa diganti
    prompt = ("Nomor PRO dari run terakhir sudah terisi. OK untuk pakai, atau ganti:" if usable
              else "Isi nomor PRO:") + "\n(lebih dari satu: pisah koma, spasi, atau baris baru)"
    while True:
        text = ask_text("Nomor PRO", prompt, text)
        if not text:
            raise SapError("Nomor PRO tidak diisi.")
        try:
            numbers = parse_pro_numbers(text)
            break
        except SapError as e:                    # salah ketik -> isi lagi, ketikan tidak hilang
            show_error("Nomor PRO tidak valid", str(e))
    ctx["pro_numbers"] = numbers
    ctx["pro_source"] = "run_terakhir" if usable and numbers == list(last) else "manual"


def report_error(title, message):
    """Tulis ke log + tampilkan dialog (di depan layar). Tidak boleh ikut error."""
    log.error(message)
    if not SHOW_DIALOG:
        return
    try:
        from dialogs import show_error
        show_error(title, message)
    except Exception as e:                      # dialog gagal -> cukup log
        log.warning(f"Dialog error gagal tampil: {e}")


def unexpected_error_hook(exc_type, exc, tb):
    """Error tak terduga (bug) -> simpan detail ke logs\\error.log + dialog ringkas.
    Penting untuk .exe: jendela console bisa langsung tertutup."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    detail = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        ERROR_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(ERROR_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} ===\n{detail}")
    except OSError:
        pass
    print(detail, file=sys.stderr)
    report_error("Error tak terduga",
                 f"{exc_type.__name__}: {exc}\n\nDetail ada di:\n{ERROR_FILE}")


def main():
    names = [n for n, _ in PHASES]
    ap = argparse.ArgumentParser()
    ap.add_argument("--plant", help="kosong = pilih lewat dialog")
    ap.add_argument("--xiaomi", action=argparse.BooleanOptionalAction, default=None,
                    help="SM11: --xiaomi / --no-xiaomi (kosong = tanya lewat dialog)")
    ap.add_argument("--max-items", type=int, default=18)
    ap.add_argument("--candidates", type=int, default=MAX_CANDIDATES)
    ap.add_argument("--dry-run", action="store_true",
                    help="tidak ada hapus/save, API tidak di-POST")
    ap.add_argument("--start-date", help="tanggal start PRO YYYY-MM-DD (default hari ini)")
    ap.add_argument("--finish-date", help="tanggal finish PRO YYYY-MM-DD (default = start)")
    ap.add_argument("--pro-qty", type=int, default=DEFAULT_QTY, help="qty PRO (default 1000)")
    ap.add_argument("--run", help="fase yang dijalankan: pro, gigr, confirm (boleh gabungan, mis. "
                    "pro,gigr). Kosong = pilih lewat dialog. PRO + Confirm tanpa gigr tidak boleh")
    ap.add_argument("--pro-numbers", help="nomor PRO untuk gigr / confirm kalau pro tidak dijalankan, "
                    "mis. 1100290147,1100290148 (kosong = dari run terakhir / dialog)")
    ap.add_argument("--until", choices=names, help="berhenti setelah fase ini")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    ap.add_argument("--routing-rounds", type=int, default=ROUTING_ROUNDS,
                    help="SM11 Xiaomi: maks putaran cari kandidat baru bila tanpa routing")
    ap.add_argument("--no-routing-check", action="store_true",
                    help="matikan cek routing (SE16N) untuk SM11 Xiaomi")
    ap.add_argument("--max-skips", type=int, default=MAX_SKIPS,
                    help="maks material ditolak SAP (lalu diganti kandidat lain) sebelum berhenti")
    ap.add_argument("--ignore-skiplist", action="store_true",
                    help="abaikan logs\\skipped_materials.json (coba lagi material yang pernah ditolak)")
    ap.add_argument("--no-dialog", action="store_true",
                    help="error hanya ditulis di log (tanpa dialog), mis. untuk batch")
    args = ap.parse_args()

    global SHOW_DIALOG
    SHOW_DIALOG = not args.no_dialog
    sys.excepthook = unexpected_error_hook      # error tak terduga ikut jadi dialog

    try:
        groups = choose_run(args.run)
    except SapError as e:
        report_error("Pilihan fase tidak valid", str(e))
        raise SystemExit(1)
    if not groups:
        log.info("Dibatalkan user")
        return
    not_ready = [GROUP_TITLE[g] for g in groups if not GROUP_READY[g]]
    if not_ready:                                # jangan jalankan separuh rantai
        report_error("Fase belum tersedia",
                     f"Blok {', '.join(not_ready)} belum dibuat. Tidak ada yang dijalankan.")
        raise SystemExit(1)
    log.info("Fase dijalankan: " + " -> ".join(GROUP_TITLE[g] for g in groups))
    previous = load_context()                    # nomor PRO run terakhir, sebelum ditimpa

    plant, xiaomi = None, False
    if "pro" in groups:
        plant, xiaomi = choose_plant_and_mode(args.plant, args.xiaomi)
        if not plant:
            log.info("Dibatalkan user")
            return

    ctx = {
        "started": datetime.now().isoformat(timespec="seconds"),
        "run": list(groups),
        "last_group": last_group(groups, args.until),   # fase yang menampilkan dialog selesai
        "plant": plant, "xiaomi": xiaomi, "max_items": args.max_items,
        "candidates": args.candidates, "dry_run": args.dry_run,
        "start_date": args.start_date or date.today().isoformat(),
        "pro_qty": args.pro_qty, "finish_date": args.finish_date,
        "routing_rounds": args.routing_rounds, "no_routing_check": args.no_routing_check,
        "max_skips": args.max_skips, "ignore_skiplist": args.ignore_skiplist,
    }
    if plant:
        log.info(f"Plant {plant}" + (" (mode Xiaomi)" if xiaomi else ""))
    try:
        if "pro" in groups:
            # siapkan output\PP04.xlsx dulu (copy dari template kalau belum ada),
            # supaya masalah file ketahuan sebelum menyentuh SAP
            pp04 = ensure_output_file()
            check_not_locked(pp04)
            upload_path(pp04.name)                 # file upload masih terbuka di Excel -> error
            ctx["pp04_file"] = str(pp04)
        if "confirm" in groups:
            check_confirm_files()                  # template PP006 bermasalah -> sebelum fase mana pun
        s = get_session(args.sysid, args.client)   # termasuk cek BLOCKED_CLIENTS
        ctx["system"] = system_key(s)
        if "pro" not in groups:
            resolve_pro_numbers(ctx, previous, args.pro_numbers)
            log.info(f"Nomor PRO ({ctx['pro_source']}): {ctx['pro_numbers']}")
    except SapError as e:
        ctx["failed_phase"], ctx["error"] = "login", str(e)
        save_context(ctx)
        report_error("Tidak bisa lanjut", str(e))
        raise SystemExit(1)

    try:
        run_pipeline(s, ctx, args.until, groups)
    except SapError as e:
        name = ctx.get("current_phase", "?")
        ctx["failed_phase"], ctx["error"] = name, str(e)
        save_context(ctx)
        report_error(f"Fase {name} gagal", f"{e}{resume_note(ctx, name)}\n\nLog: {logs_dir()}")
        raise SystemExit(1)

    log.info(f"Selesai ({' -> '.join(GROUP_TITLE[g] for g in groups)}). "
             f"Material: {ctx.get('material')}. Context: {CONTEXT_FILE}")
    print(json.dumps(ctx, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
