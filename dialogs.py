"""
dialogs.py - Dialog Windows PowerShell + WinForms (tanpa tkinter, tanpa install apa-apa).
TANPA aturan bisnis: daftar pilihan & teks pertanyaan dikirim dari blok.

Semua dialog satu gaya, LANGSUNG MUNCUL DI DEPAN (TopMost, tengah layar, fokus siap ketik):
  ask_choice      -> dropdown pilihan (boleh ketik sendiri)
  ask_yes_no      -> Ya / Tidak
  ask_checklist   -> daftar ceklis (boleh centang beberapa)
  ask_text        -> kotak isian teks (boleh banyak baris), mis. daftar nomor PRO
  ask_credentials -> login: username + password (tersembunyi)
  show_error      -> pesan error (ikon merah)
  show_info       -> pesan informasi (ikon biru), mis. nomor PRO yang berhasil dibuat
Enter = OK, Esc = Batal. Jendela hitam PowerShell tidak muncul.

Kalau form PowerShell gagal (mis. diblokir IT) -> otomatis pakai dialog cadangan
(MessageBox / InputBox / Get-Credential). Bukan Windows -> tanya di terminal.
Password hanya lewat memori (pipe), tidak ditulis ke file / log.
"""
import base64
import ctypes
import getpass
import json
import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ============================================================================
# Template form PowerShell (1 template untuk semua dialog)
# ============================================================================
_PS_FORM = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$spec = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__SPEC__')) | ConvertFrom-Json

$accent = [Drawing.Color]::FromArgb(0, 120, 212)
$danger = [Drawing.Color]::FromArgb(196, 43, 28)
$font   = New-Object Drawing.Font('Segoe UI', 10)
$bold   = New-Object Drawing.Font('Segoe UI Semibold', 13)
$state = @{ ok = $false }      # hashtable = referensi, aman diubah dari event handler

$form = New-Object Windows.Forms.Form
$form.Text = $spec.title
$form.Font = $font
$form.BackColor = [Drawing.Color]::White
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.AutoSize = $true
$form.AutoSizeMode = 'GrowAndShrink'

$headColor = $accent
if ($spec.kind -eq 'error' -or $spec.danger) { $headColor = $danger }

# Susunan: header berwarna / isi / tombol. Dock Fill = selebar form
$root = New-Object Windows.Forms.TableLayoutPanel
$root.ColumnCount = 1
$root.AutoSize = $true
$root.AutoSizeMode = 'GrowAndShrink'
$form.Controls.Add($root)

$head = New-Object Windows.Forms.Label
$head.Text = $spec.title
$head.Font = $bold
$head.ForeColor = [Drawing.Color]::White
$head.BackColor = $headColor
$head.AutoSize = $true
$head.UseMnemonic = $false
$head.Dock = 'Fill'
$head.Margin = New-Object Windows.Forms.Padding(0)
$head.Padding = New-Object Windows.Forms.Padding(20, 14, 20, 14)
$head.MaximumSize = New-Object Drawing.Size(480, 0)
$root.Controls.Add($head)

$main = New-Object Windows.Forms.FlowLayoutPanel
$main.FlowDirection = 'TopDown'
$main.WrapContents = $false
$main.AutoSize = $true
$main.Margin = New-Object Windows.Forms.Padding(0)
$main.Padding = New-Object Windows.Forms.Padding(20, 16, 20, 8)
$main.MinimumSize = New-Object Drawing.Size(480, 0)
$root.Controls.Add($main)

function Add-Label($text, $f, $color) {
    $l = New-Object Windows.Forms.Label
    $l.Text = $text
    $l.AutoSize = $true
    $l.MaximumSize = New-Object Drawing.Size(440, 0)
    $l.Font = $f
    if ($color) { $l.ForeColor = $color }
    $l.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 10)
    $main.Controls.Add($l)
    return $l
}
function New-Btn($text, $primary) {
    $b = New-Object Windows.Forms.Button
    $b.Text = $text
    $b.FlatStyle = 'Flat'
    $b.Size = New-Object Drawing.Size(100, 34)
    $b.Cursor = 'Hand'
    if ($primary) {
        $b.BackColor = $headColor; $b.ForeColor = [Drawing.Color]::White
        $b.FlatAppearance.BorderSize = 0
    } else {
        $b.BackColor = [Drawing.Color]::White
        $b.FlatAppearance.BorderColor = [Drawing.Color]::FromArgb(200, 200, 200)
    }
    return $b
}
function Add-Input($label, $text, $password) {
    Add-Label $label $font $null | Out-Null
    $t = New-Object Windows.Forms.TextBox
    $t.Width = 436
    $t.Text = $text
    $t.UseSystemPasswordChar = [bool]$password
    $t.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 12)
    $main.Controls.Add($t)
    return $t
}

$focus = $null
switch ($spec.kind) {
    'choice' {
        Add-Label $spec.message $font $null | Out-Null
        $combo = New-Object Windows.Forms.ComboBox
        $combo.DropDownStyle = 'DropDown'
        $combo.Width = 436
        $combo.Font = New-Object Drawing.Font('Segoe UI', 11)
        foreach ($o in $spec.options) { [void]$combo.Items.Add($o) }
        $combo.Text = $spec.default
        $combo.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 12)
        $main.Controls.Add($combo)
        $focus = $combo
        $okText = 'OK'; $cancelText = 'Batal'
        $onOk = { $state.ok = $true; $state.value = $combo.Text.Trim() }
    }
    'yesno' {
        Add-Label $spec.message $font $null | Out-Null
        $okText = 'Ya'; $cancelText = 'Tidak'
        $onOk = { $state.ok = $true; $state.value = $true }
    }
    'login' {
        $msgColor = $null
        if ($spec.danger) { $msgColor = $danger }
        Add-Label $spec.message $font $msgColor | Out-Null
        $user = Add-Input 'Username' $spec.default $false
        $pass = Add-Input 'Password' '' $true
        if ($user.Text) { $focus = $pass } else { $focus = $user }
        $okText = 'Login'; $cancelText = 'Batal'
        $onOk = { $state.ok = $true; $state.user = $user.Text.Trim(); $state.password = $pass.Text }
    }
    'checklist' {
        Add-Label $spec.message $font $null | Out-Null
        $checks = @()
        foreach ($o in $spec.options) {
            $cb = New-Object Windows.Forms.CheckBox
            $cb.Text = $o.label
            $cb.Checked = [bool]$o.checked
            $cb.AutoSize = $true
            $cb.Font = New-Object Drawing.Font('Segoe UI', 11)
            $cb.Margin = New-Object Windows.Forms.Padding(8, 2, 0, 6)
            $main.Controls.Add($cb)
            $checks += $cb
        }
        $focus = $checks[0]
        $okText = 'OK'; $cancelText = 'Batal'
        $onOk = { $state.ok = $true; $state.values = @($checks | ForEach-Object { [bool]$_.Checked }) }
    }
    'text' {
        Add-Label $spec.message $font $null | Out-Null
        $tb = New-Object Windows.Forms.TextBox
        $tb.Multiline = $true
        $tb.AcceptsReturn = $true
        $tb.ScrollBars = 'Vertical'
        $tb.Width = 436
        $tb.Height = 90
        $tb.Text = ($spec.default -replace "`r?`n", "`r`n")
        $tb.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 12)
        $main.Controls.Add($tb)
        $focus = $tb
        $okText = 'OK'; $cancelText = 'Batal'
        $onOk = { $state.ok = $true; $state.value = $tb.Text.Trim() }
    }
    { $_ -in 'error', 'info' } {
        $row = New-Object Windows.Forms.FlowLayoutPanel
        $row.AutoSize = $true
        $row.WrapContents = $false
        $pic = New-Object Windows.Forms.PictureBox
        if ($spec.kind -eq 'info') { $icon = [Drawing.SystemIcons]::Information } else { $icon = [Drawing.SystemIcons]::Error }
        $pic.Image = $icon.ToBitmap()
        $pic.Size = New-Object Drawing.Size(36, 36)
        $pic.SizeMode = 'CenterImage'
        $row.Controls.Add($pic)
        $box = New-Object Windows.Forms.TextBox
        $box.Multiline = $true
        $box.ReadOnly = $true
        $box.BorderStyle = 'None'
        $box.BackColor = [Drawing.Color]::White
        $box.Text = ($spec.message -replace "`r?`n", "`r`n")
        # Tinggi ikut isi pesan; scrollbar hanya kalau pesan panjang
        $area = New-Object Drawing.Size(370, 9999)
        $h = [Windows.Forms.TextRenderer]::MeasureText($box.Text, $font, $area, 'WordBreak, TextBoxControl').Height + 10
        if ($h -gt 280) { $h = 280; $box.ScrollBars = 'Vertical' }
        $box.Size = New-Object Drawing.Size(390, [Math]::Max($h, 40))
        $row.Controls.Add($box)
        $row.Margin = New-Object Windows.Forms.Padding(0, 0, 0, 12)
        $main.Controls.Add($row)
        $okText = 'OK'; $cancelText = $null
        $onOk = { $state.ok = $true }
    }
}

# Tombol (kanan bawah)
$buttons = New-Object Windows.Forms.FlowLayoutPanel
$buttons.FlowDirection = 'RightToLeft'
$buttons.AutoSize = $true
$buttons.Dock = 'Fill'
$buttons.BackColor = [Drawing.Color]::FromArgb(243, 243, 243)
$buttons.Margin = New-Object Windows.Forms.Padding(0)
$buttons.Padding = New-Object Windows.Forms.Padding(16, 10, 16, 10)
$ok = New-Btn $okText $true
$ok.Add_Click({ & $onOk; $form.Close() })
$buttons.Controls.Add($ok)
$form.AcceptButton = $ok
if ($cancelText) {
    $cancel = New-Btn $cancelText $false
    $cancel.Add_Click({ $form.Close() })
    $buttons.Controls.Add($cancel)
    $form.CancelButton = $cancel
} else {
    $form.CancelButton = $ok
}
$root.Controls.Add($buttons)

# Langsung di depan + fokus siap ketik
$form.Add_Shown({
    [void]$form.Activate()
    [void]$form.BringToFront()
    if ($focus) { [void]$focus.Focus() } else { [void]$ok.Focus() }
})
[void]$form.ShowDialog()
$state | ConvertTo-Json -Compress
"""


def _run_form(spec):
    """Jalankan form PowerShell. Return dict hasil, atau None kalau PowerShell gagal
    (lalu dipakai dialog cadangan)."""
    if not IS_WINDOWS:
        return None
    spec_b64 = base64.b64encode(json.dumps(spec).encode("utf-8")).decode()
    # indentasi dibuang: command line Windows maks 32.767 karakter, sisanya untuk isi pesan
    script = "\n".join(ln.strip() for ln in _PS_FORM.splitlines()).replace("__SPEC__", spec_b64)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-STA",
             "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW,
        )
    except Exception:
        return None
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if proc.returncode != 0 or not lines:
        return None
    try:
        return json.loads(lines[-1].lstrip("\ufeff"))
    except ValueError:
        return None


# ============================================================================
# Dialog cadangan (kalau form PowerShell gagal)
# ============================================================================
def _ps_quote(text):
    """Escape teks untuk string PowerShell bertanda kutip tunggal."""
    return text.replace("'", "''")


def _message_box(title, text, flags):
    MB_TOPMOST = 0x40000
    return ctypes.windll.user32.MessageBoxW(0, text, title, flags | MB_TOPMOST)


def _fallback_input_box(title, prompt, default=""):
    script = (
        "Add-Type -AssemblyName Microsoft.VisualBasic; "
        f"[Microsoft.VisualBasic.Interaction]::InputBox('{_ps_quote(prompt)}', "
        f"'{_ps_quote(title)}', '{_ps_quote(default)}')"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, creationflags=NO_WINDOW)
    return proc.stdout.strip()


def _fallback_credentials(title, message, default_user):
    script = (
        f"$c = Get-Credential -UserName '{_ps_quote(default_user)}' "
        f"-Message '{_ps_quote(title + ' - ' + message)}'; "
        "if ($c) { $c.UserName; $c.GetNetworkCredential().Password }"
    )
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                          capture_output=True, text=True, creationflags=NO_WINDOW)
    lines = proc.stdout.splitlines()
    if len(lines) < 2:
        return None
    return lines[0].strip().lstrip("\\"), lines[1]


# ============================================================================
# Fungsi yang dipakai blok
# ============================================================================
def ask_choice(title, prompt, options, default=None):
    """Dropdown pilihan (boleh ketik sendiri / nomor).
    Return teks (UPPER) atau None kalau Batal / kosong."""
    default = default or (options[0] if options else "")
    result = _run_form({"kind": "choice", "title": title, "message": prompt,
                        "options": list(options), "default": default})
    if result is not None:
        answer = (result.get("value") or "") if result.get("ok") else ""
    elif IS_WINDOWS:
        lines = "\n".join(f"  {i}. {opt}" for i, opt in enumerate(options, 1))
        answer = _fallback_input_box(title, f"{prompt}\n\n{lines}\n\nKetik nomor atau nama:", default)
    else:
        lines = "\n".join(f"  {i}. {opt}" for i, opt in enumerate(options, 1))
        print(f"\n=== {title} ===\n{prompt}\n{lines}")
        answer = input("Pilih nomor / ketik: ").strip()

    answer = answer.strip()
    if not answer:
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1].upper()
    return answer.upper()


def ask_checklist(title, prompt, options):
    """Daftar ceklis. options = [(label, dicentang_awal), ...].
    Return list label yang dicentang (urutan sama dengan options; boleh kosong),
    atau None kalau Batal."""
    spec = {"kind": "checklist", "title": title, "message": prompt,
            "options": [{"label": lb, "checked": bool(on)} for lb, on in options]}
    result = _run_form(spec)
    if result is not None:
        if not result.get("ok"):
            return None
        values = result.get("values") or []
        if not isinstance(values, list):                 # PowerShell: 1 elemen bisa jadi bukan list
            values = [values]
        return [lb for (lb, _), v in zip(options, values) if v]
    # --- cadangan: ketik nomor, pisah koma ---
    marks = "\n".join(f"  {i}. {lb}{'  (default)' if on else ''}" for i, (lb, on) in enumerate(options, 1))
    default = ",".join(str(i) for i, (_, on) in enumerate(options, 1) if on)
    if IS_WINDOWS:
        answer = _fallback_input_box(title, f"{prompt}\n\n{marks}\n\nKetik nomor, pisah koma:", default)
    else:
        print(f"\n=== {title} ===\n{prompt}\n{marks}")
        answer = input(f"Nomor, pisah koma [{default}]: ").strip() or default
    if not (answer or "").strip():                       # kosong / Batal
        return None
    picked = {int(x) for x in answer.replace(";", ",").replace(" ", ",").split(",") if x.strip().isdigit()}
    return [lb for i, (lb, _) in enumerate(options, 1) if i in picked]


def ask_text(title, prompt, default=""):
    """Kotak isian teks (boleh banyak baris). Return teks, atau None kalau Batal / kosong."""
    result = _run_form({"kind": "text", "title": title, "message": prompt, "default": default})
    if result is not None:
        answer = (result.get("value") or "") if result.get("ok") else ""
    elif IS_WINDOWS:
        answer = _fallback_input_box(title, prompt, default)
    else:
        print(f"\n=== {title} ===\n{prompt}")
        answer = input("Isi: ").strip()
    answer = (answer or "").strip()
    return answer or None


def ask_yes_no(title, question):
    """Ya / Tidak. Return True / False."""
    result = _run_form({"kind": "yesno", "title": title, "message": question})
    if result is not None:
        return bool(result.get("ok"))
    if IS_WINDOWS:
        MB_YESNO, MB_ICONQUESTION, IDYES = 0x4, 0x20, 6
        return _message_box(title, question, MB_YESNO | MB_ICONQUESTION) == IDYES
    return input(f"{question} [y/n]: ").strip().lower() in ("y", "ya", "yes")


def ask_credentials(title, message, default_user=""):
    """Login: username + password (tersembunyi).
    Return (user, password) atau None kalau Batal."""
    danger = "salah" in message.lower()            # percobaan ulang -> pesan merah
    result = _run_form({"kind": "login", "title": title, "message": message,
                        "default": default_user, "danger": danger})
    if result is not None:
        if not result.get("ok") or not result.get("password"):
            return None
        return result.get("user") or default_user, result["password"]
    if IS_WINDOWS:
        return _fallback_credentials(title, message, default_user)
    print(f"\n=== {title} ===\n{message}")
    user = input(f"Username [{default_user}]: ").strip() or default_user
    password = getpass.getpass("Password: ")
    return (user, password) if password else None


def show_info(title, message):
    """Dialog informasi (ikon biru, tombol OK). Script menunggu sampai OK diklik."""
    result = _run_form({"kind": "info", "title": title, "message": message})
    if result is not None:
        return
    if IS_WINDOWS:
        MB_OK, MB_ICONINFORMATION = 0x0, 0x40
        _message_box(title, message, MB_OK | MB_ICONINFORMATION)
    else:
        print(f"\n[INFO] {title}: {message}")


def show_error(title, message):
    """Dialog error (ikon merah, tombol OK). Script menunggu sampai OK diklik."""
    result = _run_form({"kind": "error", "title": title, "message": message})
    if result is not None:
        return
    if IS_WINDOWS:
        MB_OK, MB_ICONERROR = 0x0, 0x10
        _message_box(title, message, MB_OK | MB_ICONERROR)
    else:
        print(f"\n[ERROR] {title}: {message}")