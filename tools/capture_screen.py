"""
tools/capture_screen.py - Capture isi layar SAP sekarang, untuk dikirim ke AI.

Cara pakai:
  1. Buka SAP, masuk ke layar yang mau di-capture (hasil report, popup, dll).
  2. Jalankan dari folder sap-auto:
       python -m tools.capture_screen
       python -m tools.capture_screen --rows 50 --name hasil_ypp_bom_all
  3. Buka folder captures/<waktu>_<tcode>/ lalu kirim capture.md
     (dan screenshot .png kalau perlu) ke AI.

Yang ditangkap:
  - Info layar (sistem, client, T-code, program, nomor layar)
  - Status bar
  - Semua field / tombol / checkbox / dropdown / tab beserta ID-nya
  - Tabel ALV: nama teknis + judul kolom + N baris pertama
  - Table control: nama field + judul kolom + baris yang terlihat
  - Popup (wnd[1], wnd[2], ...)
  - Report list klasik (teks per baris)
  - Screenshot tiap window

PERHATIAN: cek isi capture sebelum dikirim. Hapus data sensitif kalau ada.
Nilai field password TIDAK pernah ditangkap.
"""
import argparse
import json
import time
from pathlib import Path

from sap_core import (SapError, get_columns, get_screen_info, get_session,
                      iter_elements, log, read_alv, read_list, short_id,
                      status_bar, take_screenshot, to_list)

SKIP_TYPES = {"GuiMenubar", "GuiMenu", "GuiTitlebar", "GuiStatusbar", "GuiUserArea",
              "GuiSimpleContainer", "GuiScrollContainer", "GuiContainerShell",
              "GuiCustomControl", "GuiToolbar", "GuiStatusPane"}
MAX_LABELS_AS_ELEMENTS = 150     # lebih dari ini = dianggap report list klasik


def prop(el, name, default=None):
    try:
        return getattr(el, name)
    except Exception:
        return default


def describe_field(el):
    """Info satu elemen GUI biasa."""
    t = el.Type
    d = {"id": short_id(el.Id), "type": t, "name": prop(el, "Name", "")}
    if t == "GuiPasswordField":
        d["text"] = "***"
        return d
    text = (prop(el, "Text", "") or "").strip()
    if text:
        d["text"] = text
    tooltip = (prop(el, "Tooltip", "") or "").strip()
    if tooltip:
        d["tooltip"] = tooltip
    if t in ("GuiTextField", "GuiCTextField"):
        d["changeable"] = prop(el, "Changeable")
    if t in ("GuiCheckBox", "GuiRadioButton"):
        d["selected"] = prop(el, "Selected")
    if t == "GuiComboBox":
        d["key"] = prop(el, "Key")
        d["value"] = prop(el, "Value")
        try:
            d["entries"] = [{"key": e.Key, "value": e.Value} for e in to_list(el.Entries)][:50]
        except Exception:
            pass
    return d


def describe_grid(el, max_rows):
    cols = get_columns(el)
    return {
        "id": short_id(el.Id),
        "kind": "ALV grid",
        "row_count": el.RowCount,
        "columns": [{"name": n, "title": t} for n, t in cols.items()],
        "rows": read_alv(el, max_rows=max_rows),
    }


def describe_table(el, max_rows):
    columns = [{"name": c.Name, "title": prop(c, "Title", "")} for c in to_list(el.Columns)]
    rows = []
    for r in range(min(el.VisibleRowCount, max_rows)):
        row = {}
        for i, c in enumerate(columns):
            try:
                row[c["name"]] = el.GetCell(r, i).Text.strip()
            except Exception:
                row[c["name"]] = ""
        if any(row.values()):
            rows.append(row)
    return {
        "id": short_id(el.Id),
        "kind": "table control",
        "row_count": el.RowCount,
        "visible_rows": el.VisibleRowCount,
        "columns": columns,
        "rows_visible": rows,
    }


def capture_window(s, win_id, max_rows, out_dir):
    win = s.findById(win_id)
    data = {"window": win_id, "title": win.Text, "fields": [], "grids": [],
            "tables": [], "other_shells": [], "labels": [], "list_lines": []}

    labels = []
    for el, _ in iter_elements(win):
        t = el.Type
        if t == "GuiShell":
            sub = prop(el, "SubType", "")
            if sub == "GridView":
                data["grids"].append(describe_grid(el, max_rows))
            else:
                data["other_shells"].append({"id": short_id(el.Id), "subtype": sub})
        elif t == "GuiTableControl":
            data["tables"].append(describe_table(el, max_rows))
        elif t == "GuiLabel":
            labels.append({"id": short_id(el.Id), "text": (prop(el, "Text", "") or "").strip()})
        elif t in SKIP_TYPES:
            continue
        elif t == "GuiButton" and not (prop(el, "Text") or prop(el, "Tooltip")):
            continue
        else:
            data["fields"].append(describe_field(el))

    if len(labels) > MAX_LABELS_AS_ELEMENTS:
        data["list_lines"] = read_list(s, win_id)       # report list klasik
    else:
        data["labels"] = [lb for lb in labels if lb["text"]]

    shot = take_screenshot(s, out_dir / f"{win_id.replace('[', '').replace(']', '')}.png", win_id)
    data["screenshot"] = Path(shot).name if shot else None
    return data


def to_markdown(cap):
    out = []
    info = cap["screen"]
    out.append(f"# SAP screen capture – {info['transaction']}")
    out.append(f"- System/Client: {info['system']}/{info['client']}  Lang: {info['language']}")
    out.append(f"- Program/Screen: {info['program']} / {info['screen']}")
    out.append(f"- Status bar: [{cap['status_bar']['type']}] {cap['status_bar']['text']}")
    out.append(f"- Captured: {cap['captured_at']}")

    for w in cap["windows"]:
        out.append(f"\n## {w['window']} – {w['title']}")
        if w.get("screenshot"):
            out.append(f"Screenshot: {w['screenshot']}")

        if w["fields"]:
            out.append("\n### Fields / buttons")
            out.append("| id | type | text | extra |")
            out.append("|---|---|---|---|")
            for f in w["fields"]:
                extra = {k: v for k, v in f.items() if k not in ("id", "type", "text", "name")}
                out.append(f"| `{f['id']}` | {f['type']} | {f.get('text', '')} | "
                           f"{json.dumps(extra, ensure_ascii=False) if extra else ''} |")

        if w["labels"]:
            out.append("\n### Labels")
            for lb in w["labels"]:
                out.append(f"- `{lb['id']}`: {lb['text']}")

        for g in w["grids"]:
            out.append(f"\n### ALV grid `{g['id']}` ({g['row_count']} rows)")
            out.append("Columns (technical name → title):")
            for c in g["columns"]:
                out.append(f"- `{c['name']}` → {c['title']}")
            if g["rows"]:
                names = [c["name"] for c in g["columns"]]
                out.append(f"\nFirst {len(g['rows'])} rows:")
                out.append("| " + " | ".join(names) + " |")
                out.append("|" + "---|" * len(names))
                for r in g["rows"]:
                    out.append("| " + " | ".join(r.get(n, "") for n in names) + " |")

        for t in w["tables"]:
            out.append(f"\n### Table control `{t['id']}` "
                       f"({t['row_count']} rows, {t['visible_rows']} visible)")
            out.append("Columns (field name → title):")
            for i, c in enumerate(t["columns"]):
                out.append(f"- [{i}] `{c['name']}` → {c['title']}")
            if t["rows_visible"]:
                names = [c["name"] for c in t["columns"]]
                out.append("\nVisible rows:")
                out.append("| " + " | ".join(names) + " |")
                out.append("|" + "---|" * len(names))
                for r in t["rows_visible"]:
                    out.append("| " + " | ".join(r.get(n, "") for n in names) + " |")

        for sh in w["other_shells"]:
            out.append(f"\n### Shell `{sh['id']}` (subtype: {sh['subtype']}) – not read")

        if w["list_lines"]:
            out.append("\n### Report list")
            out.append("```")
            out.extend(w["list_lines"])
            out.append("```")

    return "\n".join(out) + "\n"


def capture(s, max_rows=20, name=None, base_dir="captures"):
    info = get_screen_info(s)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(base_dir) / f"{stamp}_{name or info['transaction'] or 'screen'}"
    out_dir.mkdir(parents=True, exist_ok=True)

    msg_type, msg_text = status_bar(s)
    cap = {
        "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "screen": info,
        "status_bar": {"type": msg_type, "text": msg_text},
        "windows": [],
    }
    for i in range(s.Children.Count):        # wnd[0], wnd[1] (popup), ...
        cap["windows"].append(capture_window(s, f"wnd[{i}]", max_rows, out_dir))

    (out_dir / "capture.json").write_text(json.dumps(cap, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "capture.md").write_text(to_markdown(cap), encoding="utf-8")
    log.info(f"Capture tersimpan: {out_dir.resolve()}")
    return out_dir


def main():
    ap = argparse.ArgumentParser(description="Capture layar SAP sekarang untuk dikirim ke AI")
    ap.add_argument("--rows", type=int, default=20, help="jumlah baris tabel yang diambil (default 20)")
    ap.add_argument("--name", help="nama tambahan untuk folder hasil")
    ap.add_argument("--sysid")
    ap.add_argument("--client")
    args = ap.parse_args()

    s = get_session(args.sysid, args.client, maximize=False)
    try:
        out_dir = capture(s, args.rows, args.name)
        print(f"\nSelesai. Kirim file ini ke AI:\n  {(out_dir / 'capture.md').resolve()}")
    except SapError as e:
        log.error(e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
