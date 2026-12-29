"""
sap_core.py - helper umum SAP GUI Scripting (tanpa aturan bisnis).

Isi:
  - Error      : SapError, SapTimeout, SapNoData
  - Log        : get_logger, log
  - Session    : get_session
  - GUI        : wait, find, run_tcode, set_text, press, vkey, status_bar,
                 check_success, has_popup, close_popup
  - Baca layar : iter_elements, short_id, get_text, get_screen_info,
                 read_popup, read_list, take_screenshot, extract_number
  - ALV grid   : find_grid, get_columns, find_column_by_title, read_alv
  - Table ctrl : get_table_column_index, read_table, select_table_row
  - Excel      : copy_template, fill_excel
"""
import logging
import shutil
import time
from pathlib import Path
from dialogs import show_error
import win32com.client

# ============================================================================
# Config default (bisa ditimpa saat panggil fungsi)
# ============================================================================
DEFAULT_TIMEOUT = 120      # detik
LOG_DIR = Path("logs")
BLOCKED_CLIENTS = ["S4P/*"]  # daftar client SAP yang tidak boleh dipakai (mis. DEV, TEST)


# ============================================================================
# Error
# ============================================================================
class SapError(Exception):
    """Error umum SAP (field tidak ada, status bar E/A, dll)."""


class SapTimeout(SapError):
    """SAP tidak merespon dalam batas waktu."""


class SapNoData(SapError):
    """Data tidak ditemukan / tabel kosong."""


# ============================================================================
# Log
# ============================================================================
def get_logger(name="sap", level=logging.INFO):
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(level)
    LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
    file_handler = logging.FileHandler(LOG_DIR / f"{time.strftime('%Y%m%d')}.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


log = get_logger()


# ============================================================================
# Util COM
# ============================================================================
def to_list(collection):
    """Ubah koleksi COM SAP jadi list Python."""
    try:
        return [collection.ElementAt(i) for i in range(collection.Count)]
    except Exception:
        return list(collection)


# ============================================================================
# Session
# ============================================================================
def check_client_allowed(session):
    """Raise SapError kalau client SAP ada di daftar BLOCKED_CLIENTS."""
    sysid, client = session.Info.SystemName, session.Info.Client
    for pattern in BLOCKED_CLIENTS:
        if pattern == f"{sysid}/{client}" or (pattern.endswith("/*") and sysid == pattern[:-2]):
            show_error("Client Blocked", f"Client {sysid}/{client} tidak boleh dipakai (blocked).")
            raise SapError(f"Client Blocked", f"Client {sysid}/{client} tidak boleh dipakai (blocked).")

        
def get_session(sysid=None, client=None, maximize=True):
    """Ambil session berdasarkan SYSID/client. None = ambil yang pertama."""
    try:
        app = win32com.client.GetObject("SAPGUI").GetScriptingEngine
    except Exception as e:
        raise SapError("SAP GUI tidak terbuka atau scripting belum aktif.") from e

    for conn in to_list(app.Children):
        for session in to_list(conn.Children):
            check_client_allowed(session)
            if (sysid is None or session.Info.SystemName == sysid) and \
               (client is None or session.Info.Client == client):
                if maximize:
                    session.findById("wnd[0]").maximize()
                log.info(f"Session: {session.Info.SystemName}/{session.Info.Client} "
                         f"user={session.Info.User}")
                return session
    raise SapError(f"Session {sysid}/{client} tidak ditemukan. Login SAP dulu.")


# ============================================================================
# GUI dasar
# ============================================================================
def wait(s, timeout=DEFAULT_TIMEOUT):
    """Tunggu sampai SAP selesai proses (tidak Busy)."""
    deadline = time.time() + timeout
    while s.Busy:
        if time.time() > deadline:
            raise SapTimeout(f"SAP tidak merespon > {timeout} detik")
        time.sleep(0.2)


def find(s, element_id, required=True):
    """findById dengan pesan error yang jelas."""
    try:
        return s.findById(element_id)
    except Exception:
        if required:
            raise SapError(f"Elemen tidak ditemukan: {element_id} "
                           f"(layar: {s.Info.Transaction})")
        return None

INPUT_TYPES = ("GuiTextField", "GuiCTextField", "GuiComboBox", "GuiCheckBox")


def find_by_name(s, name, container="wnd[0]/usr", types=INPUT_TYPES):
    """Cari elemen berdasarkan NAMA field (mis. 'MARA-ZKUNNR'), di semua subscreen/tab.
    Tidak tergantung ID panjang (ssubTABFRA1:SAPLMGMM:2004/...) yang bisa beda per layar.
    Label (lbl...) dilewati. Return elemen atau None."""
    def walk(obj):
        for child in to_list(obj.Children):
            if child.Name == name and (types is None or child.Type in types):
                return child
            try:
                is_container = child.ContainerType
            except Exception:
                is_container = False
            if is_container:
                found = walk(child)
                if found is not None:
                    return found
        return None
    return walk(find(s, container))

def run_tcode(s, tcode):
    """Buka T-code (/n + Enter)."""
    log.info(f"T-code {tcode}")
    find(s, "wnd[0]/tbar[0]/okcd").text = f"/n{tcode}"
    find(s, "wnd[0]").sendVKey(0)
    wait(s)
    msg_type, msg_text = status_bar(s)
    if msg_type in ("E", "A"):
        raise SapError(f"Gagal buka {tcode}: {msg_text}")


def set_text(s, element_id, value):
    """Isi field teks."""
    find(s, element_id).text = "" if value is None else str(value)


def press(s, element_id):
    """Klik tombol lalu tunggu."""
    find(s, element_id).press()
    wait(s)


def vkey(s, key, window="wnd[0]"):
    """Tekan key: 0=Enter, 3=Back, 8=Execute(F8), 11=Save."""
    find(s, window).sendVKey(key)
    wait(s)


def status_bar(s):
    """Return (msg_type, msg_text). msg_type: S sukses, W warning, E error, A abort."""
    bar = find(s, "wnd[0]/sbar", required=False)
    if bar is None:
        return "", ""
    return bar.MessageType, bar.Text


def check_success(s, context=""):
    """Raise SapError kalau status bar E/A. Return (msg_type, msg_text)."""
    msg_type, msg_text = status_bar(s)
    if msg_type in ("E", "A"):
        raise SapError(f"{context} gagal: {msg_text}")
    return msg_type, msg_text


def has_popup(s):
    """True kalau ada window popup (wnd[1])."""
    return s.Children.Count > 1


def close_popup(s, button_id=None, key=0):
    """Tutup popup wnd[1] kalau ada. Return judul popup (untuk log)."""
    if not has_popup(s):
        return None
    popup = find(s, "wnd[1]")
    title = popup.Text
    log.info(f"Popup: {title}")
    if button_id:
        press(s, button_id)
    else:
        vkey(s, key, "wnd[1]")
    return title


# ============================================================================
# Baca layar (capture hasil)
# ============================================================================
def iter_elements(obj, depth=0, max_depth=40):
    """Telusuri semua elemen di bawah obj. Yield (elemen, depth).
    Tidak masuk ke dalam GuiShell (ALV/tree) dan GuiTableControl."""
    try:
        children = to_list(obj.Children)
    except Exception:
        return
    for child in children:
        yield child, depth
        if child.Type not in ("GuiShell", "GuiTableControl", "GuiMenubar") and depth < max_depth:
            yield from iter_elements(child, depth + 1, max_depth)


def short_id(full_id):
    """'/app/con[0]/ses[0]/wnd[0]/usr/...' -> 'wnd[0]/usr/...'"""
    i = full_id.find("wnd[")
    return full_id[i:] if i >= 0 else full_id


def get_text(s, element_id, default=""):
    """Ambil .Text dari elemen. Kalau elemen tidak ada, return default."""
    el = find(s, element_id, required=False)
    if el is None:
        return default
    return (getattr(el, "Text", "") or "").strip()


def get_screen_info(s):
    """Info layar sekarang: sistem, client, user, T-code, program, nomor layar."""
    info = s.Info
    return {
        "system": info.SystemName,
        "client": info.Client,
        "user": info.User,
        "language": info.Language,
        "transaction": info.Transaction,
        "program": info.Program,
        "screen": info.ScreenNumber,
    }


def read_popup(s, window="wnd[1]"):
    """Baca popup: judul + semua teks di dalamnya. None kalau tidak ada popup."""
    popup = find(s, window, required=False)
    if popup is None:
        return None
    texts = []
    for el, _ in iter_elements(popup):
        if el.Type in ("GuiLabel", "GuiTextField", "GuiCTextField"):
            t = (getattr(el, "Text", "") or "").strip()
            if t:
                texts.append(t)
    return {"title": popup.Text, "texts": texts}


def read_list(s, window="wnd[0]"):
    """Baca report list klasik (lbl[x,y]) jadi list baris teks."""
    usr = find(s, f"{window}/usr", required=False)
    if usr is None:
        return []
    lines = {}
    for el, _ in iter_elements(usr):
        if el.Type == "GuiLabel":
            lines.setdefault(el.Top, []).append((el.Left, el.Text))
    return [" ".join(t for _, t in sorted(parts)).rstrip()
            for _, parts in sorted(lines.items())]


def take_screenshot(s, path, window="wnd[0]"):
    """Simpan screenshot window SAP. Return path file (atau None kalau gagal)."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    win = find(s, window)
    try:
        return win.HardCopy(str(path), 2)          # 2 = PNG
    except Exception:
        try:
            return win.HardCopy(str(path.with_suffix(".bmp")), 0)   # fallback BMP
        except Exception as e:
            log.warning(f"Screenshot gagal: {e}")
            return None


def extract_number(text, min_digits=6):
    """Ambil angka pertama (min N digit) dari teks, mis. nomor PRO dari status bar."""
    import re
    m = re.search(rf"\d{{{min_digits},}}", text or "")
    return m.group() if m else None


# ============================================================================
# ALV grid
# ============================================================================
def find_grid(obj):
    """Cari ALV grid (GuiShell/GridView) di bawah obj, tanpa hardcode ID."""
    try:
        children = obj.Children
    except Exception:
        return None
    for child in to_list(children):
        if child.Type == "GuiShell" and getattr(child, "SubType", "") == "GridView":
            return child
        grid = find_grid(child)
        if grid is not None:
            return grid
    return None


def get_columns(grid):
    """Return {nama_teknis: judul_tampil}."""
    return {col: grid.GetDisplayedColumnTitle(col) for col in to_list(grid.ColumnOrder)}


def find_column_by_title(columns, *words):
    """Cari nama teknis kolom yang judulnya mengandung semua kata."""
    for name, title in columns.items():
        title_lower = (title or "").lower()
        if all(w.lower() in title_lower for w in words):
            return name
    raise SapError(f"Kolom dengan judul {words} tidak ditemukan.")

def read_alv(grid, cols=None, max_rows=None):
    """Baca baris ALV jadi list dict. cols=None = semua kolom, max_rows=None = semua baris."""
    cols = cols or to_list(grid.ColumnOrder)
    rows = []
    step = max(grid.VisibleRowCount, 1)
    total = grid.RowCount if max_rows is None else min(grid.RowCount, max_rows)
    for r in range(total):
        if r % step == 0:
            grid.firstVisibleRow = r       # paksa baris termuat
        rows.append({c: grid.GetCellValue(r, c).strip() for c in cols})
    return rows

# Tambahkan ke sap_core.py, di bagian "ALV grid" (setelah read_alv).

def iter_alv(grid, cols=None):
    """Baca baris ALV SATU PER SATU (generator).
    Bisa berhenti di tengah (break/return) -> tidak perlu baca semua baris."""
    cols = cols or to_list(grid.ColumnOrder)
    step = max(grid.VisibleRowCount, 1)
    for r in range(grid.RowCount):
        if r % step == 0:
            grid.firstVisibleRow = r       # paksa baris termuat
        yield {c: grid.GetCellValue(r, c).strip() for c in cols}


# ============================================================================
# Table control (contoh: item CS02, komponen CO03)
# ============================================================================
def get_table_column_index(table, field_name):
    """Index kolom table control berdasarkan nama field (mis. 'RC29P-POSNR')."""
    for i, col in enumerate(to_list(table.Columns)):
        if col.Name.endswith(field_name):
            return i
    raise SapError(f"Kolom {field_name} tidak ada di table control")


# GANTI fungsi read_table di sap_core.py dengan versi ini.
# Bug lama: di halaman terakhir, scrollbar tidak bisa turun sejauh "start"
# (mentok di maksimum) -> baris yang sama terbaca 2x dan index baris salah
# -> select_table_row bisa memilih baris yang SALAH.

def read_table(s, table_id, columns, key_col=None):
    """
    Baca semua baris table control sambil scroll.
    columns : {alias: nama_field}, mis. {"item_no": "RC29P-POSNR"}
    key_col : alias kolom yang wajib terisi (baris kosong dilewati).
    Return list dict + "_row" (index baris absolut). Tidak ada baris dobel.
    """
    table = find(s, table_id)
    index = {alias: get_table_column_index(table, field) for alias, field in columns.items()}
    key_col = key_col or next(iter(columns))
    total = table.RowCount
    rows, seen, start = [], set(), 0
    while start < total:
        table = find(s, table_id)
        table.verticalScrollbar.position = start
        table = find(s, table_id)                    # wajib ambil ulang setelah scroll
        actual = table.verticalScrollbar.position    # posisi ASLI (bisa mentok < start)
        visible = table.VisibleRowCount
        for r in range(visible):
            abs_row = actual + r
            if abs_row >= total or abs_row in seen:
                continue
            seen.add(abs_row)
            row = {}
            for alias, c in index.items():
                try:
                    row[alias] = table.GetCell(r, c).Text.strip()
                except Exception:
                    row[alias] = ""
            if row.get(key_col):
                row["_row"] = abs_row
                rows.append(row)
        next_start = actual + visible
        if next_start <= start:                      # tidak bisa maju lagi -> selesai
            break
        start = next_start
    return rows


def select_table_row(s, table_id, row_index, selected=True):
    """Centang/uncentang baris table control (index absolut)."""
    table = find(s, table_id)
    table.verticalScrollbar.position = row_index
    find(s, table_id).getAbsoluteRow(row_index).selected = selected


# ============================================================================
# Excel (template upload)
# ============================================================================
def copy_template(template_path, target_path):
    """Copy master template ke file baru. Return path absolut."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(template_path, target)
    return target.resolve()


def fill_excel(path, rows, sheet=None, start_row=2):
    """
    rows : list dict {huruf_kolom: nilai}, mis. [{"A": "1", "C": "MAT01"}]
    Ditulis mulai start_row. File ditutup setelah simpan (aman untuk upload).
    """
    from openpyxl import load_workbook
    wb = load_workbook(path)
    ws = wb[sheet] if sheet else wb.active
    for i, data in enumerate(rows):
        for col, value in data.items():
            ws[f"{col}{start_row + i}"] = value
    wb.save(path)
    wb.close()
    return Path(path).resolve()
