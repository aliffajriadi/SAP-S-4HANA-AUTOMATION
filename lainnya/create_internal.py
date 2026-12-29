#!/usr/bin/env python3
"""
QA API Test - SAP MM Create Internal Order (n8n webhook)
Endpoint : POST /webhook/SAP/MM/create_internal_order
Env      : UAT

Install  : pip install requests rich
Run      : python test_create_internal_order.py
           python test_create_internal_order.py --only TC01,TC05
           python test_create_internal_order.py --list
           python test_create_internal_order.py --dry-run
Evidence : folder evidence/<timestamp>/ -> .txt, .html, .json
"""

import argparse
import copy
import json
import os
import sys
import time
from datetime import datetime

import requests
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

# ===================== CONFIG =====================
URL = "https://n8ndev.satnusa.com/webhook/SAP/MM/create_internal_order"
ENV_HEADER = "UAT"
TIMEOUT = 60
DESC_MAX = 40  # SAP KTEXT (AUFK) max 40 char. Ubah kalau spec beda.

# Kata yang tanda response gagal (n8n sering balas 200 + error di body)
ERROR_WORDS = ["error", "fail", "invalid", "not found", "exception",
               "required", "missing", "\"success\":false", "\"status\":\"e\""]

console = Console(record=True, width=120)

# ===================== TEST DATA =====================
SKIP = object()  # tanda: hapus field


def base_payload(odoo_id):
    return {
        "odoo_id": odoo_id,
        "controlling_area": "SN00",
        "company_code": "PTSN",
        "description": "TESTing new field asf",
        "currency": "USD",
    }


def default_headers():
    return {"Content-Type": "application/json", "environment": ENV_HEADER}


def build_cases(seed):
    """seed = odoo_id unik per run, biar tidak bentrok duplikat."""
    n = iter(range(seed, seed + 1000))
    C = []

    def add(tid, cat, title, expect, changes=None, headers=None,
            method="POST", raw_body=None, body_override=None, repeat=1):
        p = base_payload(next(n))
        for k, v in (changes or {}).items():
            if v is SKIP:
                p.pop(k, None)
            else:
                p[k] = v
        C.append(dict(id=tid, cat=cat, title=title, expect=expect,
                      payload=body_override if body_override is not None else p,
                      headers=headers if headers is not None else default_headers(),
                      method=method, raw=raw_body, repeat=repeat))

    # ---------- POSITIVE ----------
    add("TC01", "Positive", "Payload valid (baseline)", "OK")
    add("TC02", "Positive", "Currency IDR", "OK", {"currency": "IDR"})
    add("TC03", "Positive", "Currency SGD", "OK", {"currency": "SGD"})
    add("TC04", "Positive", f"Description pas {DESC_MAX} char", "OK",
        {"description": ("QA BOUNDARY " + "X" * DESC_MAX)[:DESC_MAX]})
    add("TC05", "Positive", "Description 1 char", "OK", {"description": "A"})
    add("TC06", "Positive", "Description angka & simbol umum", "OK",
        {"description": "QA-TEST/IO #001 (UAT) & co."})
    add("TC07", "Positive", "Ada field tambahan tak dikenal (diabaikan)", "OK",
        {"extra_field": "abc"})

    # ---------- MANDATORY FIELD ----------
    for i, f in enumerate(["odoo_id", "controlling_area", "company_code",
                           "description", "currency"]):
        add(f"TC{10+i}", "Mandatory", f"Field '{f}' tidak dikirim", "ERR", {f: SKIP})
    for i, f in enumerate(["controlling_area", "company_code",
                           "description", "currency"]):
        add(f"TC{15+i}", "Mandatory", f"Field '{f}' string kosong", "ERR", {f: ""})
    for i, f in enumerate(["odoo_id", "controlling_area", "company_code",
                           "description", "currency"]):
        add(f"TC{20+i}", "Mandatory", f"Field '{f}' = null", "ERR", {f: None})
    add("TC25", "Mandatory", "Description hanya spasi", "ERR", {"description": "   "})
    add("TC26", "Mandatory", "Body kosong {}", "ERR", body_override={})

    # ---------- INVALID VALUE ----------
    add("TC30", "Invalid", "Controlling area tidak ada (XXXX)", "ERR",
        {"controlling_area": "XXXX"})
    add("TC31", "Invalid", "Company code tidak ada (ZZZZ)", "ERR",
        {"company_code": "ZZZZ"})
    add("TC32", "Invalid", "Currency tidak ada (ABC)", "ERR", {"currency": "ABC"})
    add("TC33", "Invalid", "Currency huruf kecil (usd)", "REVIEW", {"currency": "usd"})
    add("TC34", "Invalid", "Controlling area huruf kecil (sn00)", "REVIEW",
        {"controlling_area": "sn00"})
    add("TC35", "Invalid", "Controlling area > 4 char", "ERR",
        {"controlling_area": "SN000"})
    add("TC36", "Invalid", "Company code > 4 char", "ERR", {"company_code": "PTSN1"})
    add("TC37", "Invalid", "Currency > 5 char", "ERR", {"currency": "USDOLLAR"})
    add("TC38", "Invalid", f"Description > {DESC_MAX} char", "ERR",
        {"description": "D" * (DESC_MAX + 10)})
    add("TC39", "Invalid", "Description 500 char", "ERR", {"description": "L" * 500})

    # ---------- DATA TYPE ----------
    add("TC40", "Type", "odoo_id berupa string angka", "REVIEW", {"odoo_id": "125343869"})
    add("TC41", "Type", "odoo_id berupa huruf", "ERR", {"odoo_id": "ABCDEF"})
    add("TC42", "Type", "odoo_id = 0", "ERR", {"odoo_id": 0})
    add("TC43", "Type", "odoo_id negatif", "ERR", {"odoo_id": -1})
    add("TC44", "Type", "odoo_id desimal", "ERR", {"odoo_id": 1253.45})
    add("TC45", "Type", "odoo_id sangat besar", "ERR", {"odoo_id": 99999999999999999999})
    add("TC46", "Type", "odoo_id boolean", "ERR", {"odoo_id": True})
    add("TC47", "Type", "description berupa angka", "REVIEW", {"description": 12345})
    add("TC48", "Type", "currency berupa array", "ERR", {"currency": ["USD"]})
    add("TC49", "Type", "company_code berupa object", "ERR", {"company_code": {"a": 1}})

    # ---------- SPECIAL CHAR / SECURITY ----------
    add("TC50", "Security", "Description unicode/emoji", "REVIEW",
        {"description": "Tést ünïcödé 😀"})
    add("TC51", "Security", "Description SQL injection", "ERR",
        {"description": "'; DROP TABLE AUFK;--"})
    add("TC52", "Security", "Description script/XSS", "ERR",
        {"description": "<script>alert(1)</script>"})
    add("TC53", "Security", "Description spasi depan/belakang", "REVIEW",
        {"description": "   QA trim test   "})
    add("TC54", "Security", "Description ada newline", "REVIEW",
        {"description": "baris1\nbaris2"})

    # ---------- DUPLICATE ----------
    add("TC60", "Duplicate", "Kirim odoo_id sama 2x (call ke-2 harus ditolak)",
        "DUP", repeat=2)

    # ---------- REQUEST / HEADER ----------
    h = default_headers(); h.pop("environment")
    add("TC70", "Header", "Tanpa header environment", "ERR", headers=h)
    h = default_headers(); h["environment"] = "XYZ"
    add("TC71", "Header", "Header environment tidak valid (XYZ)", "ERR", headers=h)
    h = default_headers(); h["Content-Type"] = "text/plain"
    add("TC72", "Header", "Content-Type text/plain", "ERR", headers=h)
    add("TC73", "Header", "Body JSON rusak", "ERR",
        raw_body='{"odoo_id": 1, "currency": "USD",')
    add("TC74", "Header", "Body berupa array", "ERR",
        body_override=[base_payload(next(n))])
    add("TC75", "Method", "Method GET", "ERR", method="GET")
    add("TC76", "Method", "Method PUT", "ERR", method="PUT")
    return C


# ===================== ENGINE =====================
def looks_error(status, text):
    if status is None or status >= 400:
        return True
    t = (text or "").lower().replace(" ", "")
    return any(w.replace(" ", "") in t for w in ERROR_WORDS)


def send(case):
    kw = dict(headers=case["headers"], timeout=TIMEOUT)
    if case["raw"] is not None:
        kw["data"] = case["raw"].encode()
    elif case["method"] != "GET":
        kw["data"] = json.dumps(case["payload"]).encode()
    t0 = time.perf_counter()
    try:
        r = requests.request(case["method"], URL, **kw)
        ms = (time.perf_counter() - t0) * 1000
        return r.status_code, r.text, ms, None
    except requests.RequestException as e:
        ms = (time.perf_counter() - t0) * 1000
        return None, "", ms, str(e)


def verdict(expect, results):
    """results = list of (status, text). Return PASS / FAIL / REVIEW."""
    st, tx = results[-1]
    err = looks_error(st, tx)
    if expect == "OK":
        return "PASS" if not err else "FAIL"
    if expect == "ERR":
        if st is not None and st >= 500:
            return "FAIL"  # server crash bukan validasi
        return "PASS" if err else "FAIL"
    if expect == "DUP":
        first_ok = not looks_error(*results[0])
        return "PASS" if first_ok and err else ("REVIEW" if not first_ok else "FAIL")
    return "REVIEW"


def pretty(text):
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except Exception:
        return text if text else "<empty>"


COLOR = {"PASS": "bold green", "FAIL": "bold red", "REVIEW": "bold yellow",
         "SKIP": "dim"}


def show_case(case, runs, v):
    head = Text.assemble((f"{case['id']} ", "bold cyan"),
                         (f"[{case['cat']}] ", "magenta"), case["title"])
    req = {"method": case["method"], "url": URL, "headers": case["headers"],
           "body": case["raw"] if case["raw"] is not None else case["payload"]}
    parts = [Text("REQUEST", style="bold"),
             Syntax(json.dumps(req, indent=2, ensure_ascii=False), "json",
                    theme="ansi_dark", word_wrap=True)]
    for i, (st, tx, ms, ex) in enumerate(runs, 1):
        label = f"RESPONSE{' #'+str(i) if len(runs) > 1 else ''}"
        stc = "green" if st and st < 300 else "red"
        parts.append(Text.assemble((f"{label}  ", "bold"),
                                   ("status=", ""), (str(st), stc),
                                   (f"  time={ms:.0f} ms", "dim")))
        body = ex if ex else pretty(tx)
        parts.append(Syntax(body[:3000], "json", theme="ansi_dark", word_wrap=True))
    exp = {"OK": "Sukses (2xx, tanpa error)", "ERR": "Ditolak (4xx / pesan error)",
           "DUP": "Call 1 sukses, call 2 ditolak", "REVIEW": "Cek manual"}[case["expect"]]
    parts.append(Text.assemble(("EXPECTED: ", "bold"), exp, ("   RESULT: ", "bold"),
                               (v, COLOR[v])))
    from rich.console import Group
    console.print(Panel(Group(*parts), title=head, title_align="left",
                        border_style=COLOR[v].split()[-1], box=box.ROUNDED))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="contoh: TC01,TC10,TC60")
    ap.add_argument("--cat", help="contoh: Positive,Mandatory")
    ap.add_argument("--odoo-seed", type=int, default=int(time.time()) % 10**8 + 10**8,
                    help="odoo_id awal (default unik dari waktu)")
    ap.add_argument("--list", action="store_true", help="tampil daftar TC saja")
    ap.add_argument("--dry-run", action="store_true", help="tidak kirim request")
    ap.add_argument("--delay", type=float, default=1.0, help="jeda antar TC (detik)")
    a = ap.parse_args()

    cases = build_cases(a.odoo_seed)
    if a.only:
        ids = {x.strip().upper() for x in a.only.split(",")}
        cases = [c for c in cases if c["id"] in ids]
    if a.cat:
        cats = {x.strip().lower() for x in a.cat.split(",")}
        cases = [c for c in cases if c["cat"].lower() in cats]

    if a.list:
        t = Table(title="Daftar Test Case", box=box.SIMPLE_HEAVY)
        for col in ("ID", "Kategori", "Skenario", "Expected"):
            t.add_column(col)
        for c in cases:
            t.add_row(c["id"], c["cat"], c["title"], c["expect"])
        console.print(t)
        return

    started = datetime.now()
    console.print(Panel.fit(
        f"[bold]QA API TEST - SAP MM Create Internal Order[/]\n"
        f"Endpoint : {URL}\nEnv      : {ENV_HEADER}\n"
        f"Start    : {started:%Y-%m-%d %H:%M:%S}\nTotal TC : {len(cases)}\n"
        f"odoo seed: {a.odoo_seed}", border_style="cyan"))

    summary, log = [], []
    for c in cases:
        runs = []
        if a.dry_run:
            v = "SKIP"
            console.print(f"[dim]{c['id']} {c['title']} (dry-run)[/]")
        else:
            for _ in range(c["repeat"]):
                runs.append(send(c))
                if c["repeat"] > 1:
                    time.sleep(a.delay)
            v = verdict(c["expect"], [(r[0], r[1]) for r in runs])
            show_case(c, runs, v)
            time.sleep(a.delay)
        summary.append((c, v, runs))
        log.append({"id": c["id"], "category": c["cat"], "title": c["title"],
                    "expected": c["expect"], "result": v,
                    "request": {"method": c["method"], "headers": c["headers"],
                                "body": c["raw"] if c["raw"] is not None else c["payload"]},
                    "responses": [{"status": r[0], "body": r[1], "ms": round(r[2]),
                                   "exception": r[3]} for r in runs]})

    # ---------- SUMMARY ----------
    t = Table(title="SUMMARY", box=box.HEAVY_HEAD, show_lines=False)
    for col, j in (("ID", "left"), ("Kategori", "left"), ("Skenario", "left"),
                   ("Exp", "center"), ("HTTP", "center"), ("ms", "right"),
                   ("Result", "center")):
        t.add_column(col, justify=j)
    for c, v, runs in summary:
        st = str(runs[-1][0]) if runs else "-"
        ms = f"{runs[-1][2]:.0f}" if runs else "-"
        t.add_row(c["id"], c["cat"], c["title"], c["expect"], st, ms,
                  Text(v, style=COLOR[v]))
    console.print(t)

    cnt = {k: sum(1 for _, v, _ in summary if v == k)
           for k in ("PASS", "FAIL", "REVIEW", "SKIP")}
    console.print(Panel.fit(
        f"[green]PASS {cnt['PASS']}[/]   [red]FAIL {cnt['FAIL']}[/]   "
        f"[yellow]REVIEW {cnt['REVIEW']}[/]   [dim]SKIP {cnt['SKIP']}[/]   "
        f"| Total {len(summary)} | Durasi {(datetime.now()-started).seconds}s",
        title="RESULT", border_style="cyan"))

    # ---------- EVIDENCE ----------
    out = os.path.join("evidence", started.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as f:
        json.dump({"endpoint": URL, "env": ENV_HEADER, "start": started.isoformat(),
                   "summary": cnt, "cases": log}, f, indent=2, ensure_ascii=False)
    console.save_html(os.path.join(out, "report.html"), clear=False)
    console.save_text(os.path.join(out, "report.txt"))
    print(f"\nEvidence saved -> {os.path.abspath(out)}")
    sys.exit(1 if cnt["FAIL"] else 0)


if __name__ == "__main__":
    main()