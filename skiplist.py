"""
skiplist.py - Daftar material yang DITOLAK SAP (dicatat di logs\\skipped_materials.json).

Satu entri = satu kombinasi sistem/client + plant + material. Dipakai supaya run berikutnya
tidak memilih material yang sudah terbukti ditolak. Isi bisa dibaca / diedit / dihapus manual.
Tanpa aturan bisnis: hanya baca / tulis catatan.
"""
import json
import os
from datetime import datetime

from app_paths import logs_dir
from sap_core import log

FILE_NAME = "skipped_materials.json"


def skiplist_path():
    return logs_dir() / FILE_NAME


def system_key(s):
    """Kunci sistem dari session SAP, mis. 'S4Q/222'."""
    try:
        return f"{str(s.Info.SystemName).strip().upper()}/{str(s.Info.Client).strip()}"
    except Exception:
        return "UNKNOWN"


def load_entries():
    """Baca semua entri. File rusak -> disimpan sebagai .bak, mulai dari kosong."""
    path = skiplist_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("isi bukan list")
        return data
    except (ValueError, OSError) as e:
        backup = path.with_suffix(".json.bak")
        try:
            os.replace(path, backup)
            log.warning(f"{FILE_NAME} rusak ({e}) -> dipindah ke {backup.name}, mulai baru")
        except OSError:
            log.warning(f"{FILE_NAME} rusak ({e}) dan tidak bisa dipindah, diabaikan")
        return []


def load_skipped(system, plant):
    """Set material (UPPER) yang pernah ditolak untuk sistem + plant ini."""
    plant = plant.upper()
    return {e["material"].upper() for e in load_entries()
            if e.get("system") == system and str(e.get("plant", "")).upper() == plant
            and e.get("material")}


def add_skipped(system, plant, material, phase, message, ids=None):
    """Catat penolakan. Entri yang sama (sistem+plant+material) -> count naik, pesan terbaru."""
    plant, material = plant.upper(), material.upper()
    now = datetime.now().isoformat(timespec="seconds")
    entries = load_entries()
    for e in entries:
        if (e.get("system") == system and str(e.get("plant", "")).upper() == plant
                and str(e.get("material", "")).upper() == material):
            e.update({"phase": phase, "message": message, "last_seen": now,
                      "count": int(e.get("count", 1)) + 1, "ids": ids or e.get("ids", [])})
            break
    else:
        entries.append({"system": system, "plant": plant, "material": material, "phase": phase,
                        "message": message, "ids": ids or [], "first_seen": now,
                        "last_seen": now, "count": 1})
    path = skiplist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)                       # tulis utuh: tidak ada file setengah jadi
    log.warning(f"Material {material} dicatat di {FILE_NAME} ({phase}): {message}")