"""
app_paths.py - Lokasi folder aplikasi + file template di folder output.

Aturan:
  - Jalan sebagai .exe  -> app_dir() = folder tempat .exe berada (sejajar .exe)
  - Jalan sebagai python -> app_dir() = folder project
  - File hasil/kerja ada di  <app_dir>\\output\\   (dibuat otomatis)
  - Template master ikut terbungkus di dalam exe (--add-data), lalu
    di-copy ke output\\ HANYA kalau file belum ada. Kalau sudah ada, dipakai apa adanya.

Build exe (template dari folder templates\\ di project):
  python -m PyInstaller --onefile --console --name sap_pro_chain --paths . ^
      --add-data "templates\\PP04.xlsx;." --hidden-import openpyxl main.py

Tes cepat:  python app_paths.py
"""
import shutil
import sys
from pathlib import Path

from sap_core import SapError, log

TEMPLATE_NAME = "PP004.xlsx"      # <- sesuaikan dengan nama file asli di folder templates\
SOURCE_DIR_DEV = "templates"     # sumber saat jalan sebagai python (bukan exe)


def is_frozen():
    """True kalau sedang jalan sebagai .exe (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """Folder aplikasi: sejajar .exe, atau folder project saat jalan sebagai python."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def output_dir():
    return app_dir() / "output"


def logs_dir():
    return app_dir() / "logs"


def bundled_template(name=TEMPLATE_NAME):
    """Lokasi template master (di dalam exe, atau folder templates\\ saat dev)."""
    if is_frozen():
        base = Path(getattr(sys, "_MEIPASS", app_dir()))   # folder ekstrak sementara
        return base / name
    return app_dir() / SOURCE_DIR_DEV / name

def ensure_output_file(name=TEMPLATE_NAME):
    """Pastikan output\\<name> ada. Belum ada -> buat folder + copy template master.
    Sudah ada -> dipakai apa adanya. Return Path file di output."""
    target = output_dir() / name
    if target.exists():
        log.info(f"Pakai file yang sudah ada: {target}")
        return target
    source = bundled_template(name)
    if not source.exists():
        where = "di dalam exe (lupa --add-data?)" if is_frozen() else f"di folder {SOURCE_DIR_DEV}\\"
        raise SapError(f"Template {name} tidak ditemukan {where}: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    log.info(f"Template disalin: {source} -> {target}")
    return target


def check_not_locked(path):
    """Error jelas kalau file masih terbuka di Excel (Windows mengunci file)."""
    try:
        with open(path, "ab"):
            pass
    except PermissionError:
        raise SapError(f"File {Path(path).name} masih terbuka. Tutup dulu di Excel, lalu jalankan ulang.")


def upload_path(template_name):
    """Path TETAP file yang di-upload ke SAP, mis. output\\PP004_upload.xlsx.
    Nama tidak boleh berubah: izin "Remember My Decision" di SAP GUI Security berlaku per path."""
    path = output_dir() / f"{Path(template_name).stem}_upload.xlsx"
    if path.exists():
        check_not_locked(path)
    return path


def copy_for_upload(source, template_name):
    """Timpa file upload dengan isi `source` (file riwayat bertanggal). Return path tetapnya."""
    return Path(shutil.copyfile(source, upload_path(template_name)))


if __name__ == "__main__":
    print("frozen    :", is_frozen())
    print("app_dir   :", app_dir())
    print("template  :", bundled_template())
    path = ensure_output_file()
    check_not_locked(path)
    print("output    :", path)