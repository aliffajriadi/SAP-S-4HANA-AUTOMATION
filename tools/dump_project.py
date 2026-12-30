"""Isi project untuk ditempel ke chat. Hanya MEMBACA file.
  python tools/dump_project.py                        -> SEMUA kode lengkap + PRD.md + header template
  python tools/dump_project.py main.py blocks/gigr    -> hanya file / folder yang disebut
  python tools/dump_project.py --ringkas              -> hanya nama fungsi dan konstanta
Hasil: output/project_dump.md"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {".git", "__pycache__", "build", "dist", "logs", "output", ".venv", "venv", ".vscode"}
SECRET = re.compile(r"""((?:password|passwd|pwd|token|secret|api_?key)\w*["']?\s*[:=]\s*)(["'])(?!\2).+?\2""", re.I)


def read(path):
    return SECRET.sub(r"\1\2***\2", path.read_text(encoding="utf-8", errors="replace"))


def files():
    return sorted(p for p in ROOT.rglob("*")
                  if p.is_file() and not SKIP & set(p.relative_to(ROOT).parts))


def outline(path):
    """Konstanta dan fungsi (dengan baris pertama docstring)."""
    out, text = [], read(path)
    for node in ast.parse(text.lstrip("\ufeff")).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            doc = (ast.get_docstring(node) or "").split("\n")[0]
            args = f"({ast.unparse(node.args)})" if isinstance(node, ast.FunctionDef) else ""
            out.append(f"  {node.name}{args}" + (f"  # {doc}" if doc else ""))
        elif isinstance(node, ast.Assign):
            out.append("  " + ast.unparse(node)[:160])
    return out


def template_rows(path):
    from openpyxl import load_workbook
    ws = load_workbook(path, data_only=True).worksheets[0]
    return [f"  {c.coordinate}: {c.value!r}" for r in ws.iter_rows(max_row=7) for c in r if c.value is not None]


TEXT_TYPES = {".py", ".md", ".spec"}


def full(names):
    """Isi lengkap file teks. names kosong = semua file. Folder boleh."""
    chosen = []
    for name in names:
        path = ROOT / name
        if not path.exists():
            raise SystemExit(f"Tidak ada: {name}")
        chosen += [path] if path.is_file() else [p for p in files() if path in p.parents]
    out = []
    for p in chosen or files():
        name = p.relative_to(ROOT).as_posix()
        if p.suffix in TEXT_TYPES and p.name != Path(__file__).name:
            out += ["", f"=== {name} ===", read(p)]
        elif p.suffix == ".xlsx" and not p.name.startswith("~$"):
            out += ["", f"=== {name} (baris 1-7) ==="] + template_rows(p)
    return out


def summary():
    out = ["=== FILE ==="] + [f"{p.relative_to(ROOT).as_posix()} ({p.stat().st_size})" for p in files()]
    if (ROOT / "PRD.md").exists():
        out += ["", "=== PRD.md ===", read(ROOT / "PRD.md")]
    for p in files():
        name = p.relative_to(ROOT).as_posix()
        try:
            if p.suffix == ".py":
                out += ["", f"=== {name} ==="] + outline(p)
            elif p.name.upper().startswith("PP006") and p.suffix == ".xlsx":
                out += ["", f"=== {name} (baris 1-7) ==="] + template_rows(p)
        except Exception as e:
            out.append(f"  GAGAL DIBACA: {e}")
    return out


def to_markdown(lines):
    """Judul '=== x ===' jadi heading, isi selain PRD.md jadi blok kode."""
    out, fenced = ["# Dump project"], False
    for line in "\n".join(lines).split("\n"):
        title = re.fullmatch(r"=== (.+) ===", line)
        if title:
            out += (["~~~~"] if fenced else []) + ["", f"## {title.group(1)}", ""]
            fenced = title.group(1) != "PRD.md"
            out += ["~~~~"] if fenced else []
        else:
            out.append(line)
    return "\n".join(out + (["~~~~"] if fenced else [])) + "\n"


def main():
    args = sys.argv[1:]
    lines = summary() if args == ["--ringkas"] else full(args)
    target = ROOT / "output" / "project_dump.md"
    target.parent.mkdir(exist_ok=True)
    target.write_text(to_markdown(lines), encoding="utf-8")
    print(f"Selesai: {target} ({target.stat().st_size:,} byte)")


if __name__ == "__main__":
    main()