"""
blocks/bom/planned_order.py - Blok: create_planned_order (API pp021, HTTP POST)

Untuk material Xiaomi (MI11, atau SM11 customer Xiaomi): planned order WAJIB
ada sebelum upload PRO (kalau tidak: "No planned order exist, create PRO is failed").

Input:  data MM03 (xm_code, project) + plant + material + tanggal start PRO + qty.
Output: dict berisi no. planned order (dari messagetext) + payload yang dikirim.

Keamanan: username/password TIDAK ditulis di kode/file. Diminta lewat dialog login
Windows saat jalan, hanya disimpan di memori selama program jalan.
Password salah -> dialog muncul lagi (maks 3x, supaya user SAP tidak terkunci).

Tes sendiri (dari folder utama):
  python -m blocks.bom.planned_order --material 950K11AJ0001 --plant MI11 \\
      --project K11A-ID --xm-code 950K11AJ0001 --dry-run
"""
import argparse
import base64
import json
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from sap_core import SapError, log

# --- Endpoint (pilih otomatis dari client SAP yang sedang login) -----------
HOST_BY_CLIENT_PREFIX = {
    "1": "http://snhad01.satnusa.com:8000",   # DEV: client 1xx (100, 110, ...)
    "2": "http://snhaq01.satnusa.com:8000",   # QA : client 2xx (210, 222, 230, ...)
}
API_PATH = "/sap/z_isc/pp021"
TIMEOUT = 60

# --- Aturan bisnis (dari dokumentasi) --------------------------------------
PLAN_PREFIX = "NAT000"
PLAN_TYPE = "N"
DEFAULT_QTY = 1000
MAX_SEQUENCE = 5             # coba N01..N05 kalau nomor sudah terpakai
MAX_LOGIN_TRIES = 3          # password salah -> minta ulang, maksimal 3x (hindari user terkunci)
DUPLICATE_WORDS = ("exist", "already", "duplicate", "sudah")   # tanda nomor sudah ada
PROCESS_BY_PLANT = {"SM11": "SMT"}
PROCESS_BY_PREFIX = {"95": "PA", "90": "FA", "57": "CG"}

_credentials = {}            # cache user/password selama program jalan (memori saja)


class PlannedOrderRejected(SapError):
    """API membalas PENOLAKAN bisnis (messagetype bukan S), mis. material belum released.
    Beda dengan error teknis (login/HTTP/jaringan): yang ini berarti material itu tidak bisa dipakai."""
    def __init__(self, message, msg_type="E", msg_text=""):
        super().__init__(message)
        self.msg_type, self.msg_text = msg_type, msg_text


class AuthError(SapError):
    """HTTP 401: username/password salah."""


# ============================================================================
# Hitung field
# ============================================================================
def api_url(client):
    """URL pp021 sesuai client: 1xx -> DEV, 2xx -> QA."""
    client = str(client).strip()
    host = HOST_BY_CLIENT_PREFIX.get(client[:1])
    if host is None:
        raise SapError(f"Client {client}: tidak tahu host API (hanya 1xx=DEV, 2xx=QA)")
    return f"{host}{API_PATH}?sap-client={client}"


def get_process(plant, material):
    """SM11 -> SMT. Selain itu dari 2 digit awal material header (95 PA, 90 FA, 57 CG)."""
    if plant in PROCESS_BY_PLANT:
        return PROCESS_BY_PLANT[plant]
    process = PROCESS_BY_PREFIX.get(material[:2])
    if process is None:
        raise SapError(f"Material {material}: process tidak dikenal "
                       f"(awalan {material[:2]}, aturan: {PROCESS_BY_PREFIX})")
    return process


def week_info(start_date):
    """Minggu ISO dari tanggal start PRO. Senin = awal, Sabtu = akhir."""
    iso_year, iso_week, iso_day = start_date.isocalendar()
    monday = start_date - timedelta(days=iso_day - 1)
    saturday = monday + timedelta(days=5)
    return {
        "year": iso_year,
        "week_no": iso_week,
        "week": f"{iso_year}WK{iso_week:02d}",
        "week_start_date": monday.isoformat(),
        "week_end_date": saturday.isoformat(),
    }


def build_payload(material, plant, project, xm_code, start_date=None, qty=DEFAULT_QTY, sequence=1):
    """Susun JSON request (dokumentasi bagian 5)."""
    start_date = start_date or date.today()
    w = week_info(start_date)
    plan_number = f"{PLAN_PREFIX}{project}{w['year']}{w['week_no']:02d}{PLAN_TYPE}{sequence:02d}"
    return {
        "plan_number": plan_number,
        "plan_type": PLAN_TYPE,
        "project": project,
        "week": w["week"],
        "week_start_date": w["week_start_date"],
        "week_end_date": w["week_end_date"],
        "audit_time": w["week_end_date"],
        "detail_list": [{
            "process": get_process(plant, material),
            "xm_code": xm_code,
            "plan_amount": qty,
            "subtract_unfinish_amount": 0,
            "build_amount": 0,
            "remain_amount": qty,
        }],
    }


# ============================================================================
# HTTP
# ============================================================================
def ask_credentials(default_user="", attempt=1):
    """Minta user/password lewat dialog Windows. Disimpan di memori sampai program selesai."""
    if not _credentials:
        from dialogs import ask_credentials as login_dialog
        message = "Login SAP untuk API planned order (pp021)"
        if attempt > 1:
            message = (f"Username/password SALAH. Coba lagi "
                       f"({attempt}/{MAX_LOGIN_TRIES}). Hati-hati: salah terus bisa mengunci user SAP.")
        answer = login_dialog("Login SAP", message, default_user)
        if not answer or not answer[0] or not answer[1]:
            raise SapError("Login dibatalkan user")
        _credentials.update(user=answer[0], password=answer[1])
    return _credentials["user"], _credentials["password"]


def post_json(url, payload, user, password):
    """POST JSON dengan Basic Auth. Return dict response."""
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"},
    )
    log.info(f"Request body: {json.dumps(payload, ensure_ascii=False)}")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            status = resp.status
            body = resp.read().decode("utf-8", errors="replace")
        log.info(f"Response HTTP {status}: {body}")       # response lengkap ke log
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        log.error(f"Response HTTP {e.code}: {detail[:1000]}")
        hint = {401: "username/password salah", 403: "tidak ada otorisasi / butuh CSRF token",
                400: "JSON / field salah", 500: "error di program SAP"}.get(e.code, "")
        if e.code == 401:
            _credentials.clear()                   # supaya bisa diminta ulang
            raise AuthError("API pp021 HTTP 401: username/password salah")
        raise SapError(f"API pp021 HTTP {e.code} ({hint}): {detail[:300]}")
    except urllib.error.URLError as e:
        raise SapError(f"API pp021 tidak bisa dihubungi ({url}): {e.reason}")
    try:
        return json.loads(body)
    except ValueError:
        raise SapError(f"Response bukan JSON: {body[:300]}")


def read_message(response):
    """Ambil (messagetype, messagetext) dari response."""
    try:
        msg = response["json"][0]
        return msg.get("messagetype", ""), msg.get("messagetext", "")
    except (KeyError, IndexError, TypeError):
        raise SapError(f"Format response tidak dikenal: {str(response)[:300]}")


def create_planned_order(client, material, plant, project, xm_code, start_date=None,
                         qty=DEFAULT_QTY, user=None, password=None, dry_run=False):
    """Buat planned order lewat API. Nomor N01 sudah terpakai -> coba N02, dst."""
    url = api_url(client)
    if dry_run:
        payload = build_payload(material, plant, project, xm_code, start_date, qty)
        log.info(f"DRY-RUN: tidak POST. URL {url}")
        return {"dry_run": True, "url": url, "payload": payload}

    default_user = user or ""
    fixed_login = bool(user and password)          # user+password dari parameter -> tanpa dialog

    for seq in range(1, MAX_SEQUENCE + 1):
        payload = build_payload(material, plant, project, xm_code, start_date, qty, seq)
        log.info(f"POST pp021 {payload['plan_number']} ({payload['week']}, qty {qty})")
        for attempt in range(1, MAX_LOGIN_TRIES + 1):
            if not fixed_login:
                user, password = ask_credentials(default_user, attempt)
            try:
                response = post_json(url, payload, user, password)
                break
            except AuthError:
                log.warning(f"Login salah ({attempt}/{MAX_LOGIN_TRIES})")
                if fixed_login or attempt == MAX_LOGIN_TRIES:
                    raise SapError(f"Login gagal {attempt}x. Berhenti supaya user SAP tidak terkunci.")
        msg_type, msg_text = read_message(response)
        log.info(f"Response: [{msg_type}] {msg_text}")

        if msg_type == "S":
            number = re.search(r"\d+", msg_text)
            return {
                "planned_order": number.group(0) if number else "",
                "message": msg_text,
                "url": url,
                "payload": payload,
                "response": response,          # response lengkap dari API
            }
        if any(w in msg_text.lower() for w in DUPLICATE_WORDS) and seq < MAX_SEQUENCE:
            log.warning(f"{payload['plan_number']} sudah ada -> coba urutan berikutnya")
            continue
        raise PlannedOrderRejected(f"Planned order gagal: [{msg_type}] {msg_text} | response: "
                                   f"{json.dumps(response, ensure_ascii=False)}", msg_type, msg_text)
    raise SapError(f"Planned order gagal: N01..N{MAX_SEQUENCE:02d} sudah terpakai semua")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--material", required=True)
    ap.add_argument("--plant", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--xm-code", required=True)
    ap.add_argument("--client", required=True, help="client SAP, mis. 222 atau 110")
    ap.add_argument("--start-date", help="YYYY-MM-DD, default hari ini")
    ap.add_argument("--qty", type=int, default=DEFAULT_QTY)
    ap.add_argument("--user")
    ap.add_argument("--dry-run", action="store_true", help="tampilkan JSON saja, tidak POST")
    args = ap.parse_args()
    start = datetime.strptime(args.start_date, "%Y-%m-%d").date() if args.start_date else None
    try:
        result = create_planned_order(args.client, args.material.upper(), args.plant.upper(),
                                      args.project, args.xm_code, start, args.qty,
                                      user=args.user, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
