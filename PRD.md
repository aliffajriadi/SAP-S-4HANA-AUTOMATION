# PRD: SAP PRO Chain Automation

> Ditulis dari kode per 2026-12-29. Dibaca oleh AI dan developer sebelum mengubah project ini.
> Kalau PRD dan kode berbeda: jangan tebak. Kode = perilaku sekarang, PRD = perilaku yang diinginkan. Tanyakan ke pemilik project.
> Bagian bertanda **[ASUMSI]** belum dikonfirmasi pemilik project.

## 1. Ringkasan

Tool Windows (Python / `.exe`) yang menjalankan alur Production Order (PRO) di SAP S/4HANA lewat SAP GUI Scripting: cari material, siapkan BOM, buat PRO, lalu GI/GR.

- **Masalah:** membuat data uji PRO secara manual melewati banyak T-code, lama, dan mudah salah. **[ASUMSI]**
- **Pengguna:** tim QA / IT SAP di lingkungan DEV dan QA. **[ASUMSI]**
- **Tujuan:** satu kali jalan menghasilkan PRO yang sudah GI/GR, dengan nomor dokumen tercatat dan tanpa posting dobel.

### Di luar cakupan
- Sistem produksi (`S4P`): selalu diblokir.
- Upload ulang atau pembatalan dokumen secara otomatis.
- Beberapa PRO dalam satu run fase PRO (sekarang selalu 1 PRO per run).

## 2. Istilah

| Istilah | Arti |
|---|---|
| PRO | Production Order |
| GI / GR | Goods Issue komponen (261) / Goods Receipt barang jadi (101) |
| Header | Material induk di BOM |
| Kandidat | Header yang lolos syarat dan boleh dicoba |
| Mode Xiaomi | Plant SM11 dengan customer header `1000000013`, material `SMC*` |
| Skip list | Material yang pernah ditolak SAP (`logs/skipped_materials.json`) |

## 3. Alur

```
PRO     : bom -> [mm03 -> planned_order -> cs02 -> pp04_file -> upload_pro]
                  ^ kurung siku diulang dengan kandidat lain kalau material ditolak
GI/GR   : cek PRO -> cek stok -> MIGO 561 kalau kurang -> cek ulang -> CO02 -> PP03 -> upload TEST -> upload sungguhan -> cek Delivered
Confirm : BELUM ADA
```

Kombinasi yang boleh: `pro`, `gigr`, `confirm`, `pro,gigr`, `gigr,confirm`, `pro,gigr,confirm`. PRO + Confirm tanpa GI/GR ditolak. Selama `GROUP_READY["confirm"] = False`, kombinasi apa pun yang berisi Confirm ditolak sebelum ada yang dijalankan.

### Perbedaan per plant

| | DG11 / plant lain | MI11 | SM11 biasa | SM11 Xiaomi |
|---|---|---|---|---|
| Cek tipe komponen | Ya | Ya | Ya | Tidak |
| Cek routing (SE16N/MAPL) | Tidak | Tidak | Tidak | Ya |
| MM03 + planned order | Tidak | Ya | Tidak | Ya |
| MB52 + MIGO | Ya | Tidak | Ya | Ya |
| Batch komponen | Batch stok | Nomor PRO | Batch stok | Batch stok |
| Upload TEST GI/GR | S atau W | Hanya S | S atau W | S atau W |

## 4. Kebutuhan fungsional

ID dipakai sebagai acuan di prompt, commit, dan test.

### Umum
- **FR-01** Fase dipilih lewat dialog atau `--run`. Urutan selalu PRO, GI/GR, Confirm.
- **FR-02** `--dry-run` tidak mengubah data SAP dan tidak mem-POST API.
- **FR-03** Hasil tiap fase disimpan ke `logs/context.json`.
- **FR-04** Error muncul di log dan dialog. `--no-dialog` mematikan dialog error dan info (input yang belum diisi lewat argumen tetap ditanyakan).
- **FR-05** Penolakan SAP atas material: catat ke skip list, ganti kandidat, maksimal `--max-skips` (3). Error teknis menghentikan run dan tidak masuk skip list.

### Fase PRO
- **FR-10 Cari BOM (`YPP_BOM_ALL`)**: baca dari atas, berhenti setelah `--candidates` (5) header. Header lolos kalau:
  - usage = `1` (kolom kosong atau tidak ada: tidak dicek);
  - tidak ditandai hapus;
  - punya `ZCSF` DAN salah satu dari `ZCRM` / `ZCSM` (kecuali mode Xiaomi);
  - Qualify semua komponen `Y` atau kosong.
- **FR-11 Routing**: hanya SM11 Xiaomi. Harus ada entri MAPL tipe `N`. Maksimal 3 putaran pencarian.
- **FR-12 MM03**: ambil `MARA-ZMATNR` (xm_code), `MARA-ZPRJT` (project), `MARA-ZKUNNR` (customer). Ketiganya wajib terisi.
- **FR-13 Planned order (API pp021)**: client `1xx` ke DEV, `2xx` ke QA. Nomor `NAT000{project}{tahun}{minggu}N{01-05}`; sudah terpakai = coba urutan berikutnya. Login maksimal 3 kali.
- **FR-14 CS02**: item lebih dari `--max-items` (18) = hapus item ke-19 dst menurut nomor item. Jumlah item harus sama dengan `YPP_BOM_ALL`, dan sisa item diverifikasi sebelum Save.
- **FR-15 File PP04**: salinan template, baris 1-5 tidak diubah, data mulai baris 6. `AUFNR` harus kosong (kalau terisi, SAP mengubah PRO lama). Order type `ZPRD`, qty default 1000. MI11/MI12 juga mengisi `ZPLANNING_STAT = N` dan `ZFACTORY_CODE` = plant.
- **FR-16 ID unik**: `DDMMYYYY` + plant + 8 digit, maksimal 20 karakter. `CUST_WO` = ID. Counter PP03 dan PP04 dipakai bersama.
- **FR-17 Upload PRO (`ZPP_UPLOAD_PRO`)**: sukses = jumlah baris cocok, semua `S`/`W`, dan `AUFNR_OUT` terisi.

- **FR-18 File upload bernama tetap**: SAP selalu menerima `output/PP004_upload.xlsx` atau `output/PP003_upload.xlsx` (ditimpa tiap run), supaya izin SAP GUI Security bisa diingat. Salinan bertanggal disimpan di `output/` sebagai riwayat.

### Fase GI/GR
- **FR-20** Lewati PRO yang sudah Delivered / `DLV`, berstatus `CMP` / `TECO`, atau komponennya sudah pernah dikeluarkan. Catat di `logs/gigr_skipped.json`.
- **FR-21 Stok**: satu batch harus mencukupi seluruh sisa kebutuhan; batch tidak digabung. Beberapa cukup = nomor batch terkecil. Stok yang sudah dijatah PRO lain di run yang sama ikut dikurangi.
- **FR-22 Cek manual**: komponen bulk, phantom, tanpa SLoc, atau beda satuan menghentikan proses sebelum ada perubahan.
- **FR-23 MIGO 561**: tambah sebesar kebutuhan ke batch dengan stok terbesar; belum ada stok = batch baru `YYMMDD` + 4 digit acak. Semua baris dibaca ulang sebelum Save. Maksimal 20 baris per dokumen.
- **FR-24 CO02**: release, lalu status `PREP`, `ISSU`, `MFG` berurutan. Dilewati kalau sudah `MFG`.
- **FR-25 Syarat sebelum upload**: `REL`, `MFG`, dan Delivered 0.
- **FR-26 File PP03**: satu file per PRO, komponen (261) lalu satu baris barang jadi (101) di akhir. Batch barang jadi = nomor PRO.
- **FR-27 Upload (`ZPP_UPLOAD_GI_GR_PRO`)**: TEST harus lolos dulu, lalu sungguhan. Sukses = `S`/`W` DAN nomor dokumen terisi, dicocokkan lewat `UNIQUE_ID`.
- **FR-28** Setelah posting, Delivered di CO03 harus sama dengan qty GR.

### Fase Confirm (belum dibuat)
- **FR-30** Target `ZPP_UPLOAD_CONF`, memakai `ctx["gigr"]["done"]`. Kolom file, aturan qty, dan syarat sukses belum ditentukan. Perlu rekaman VBS dan contoh template dari pemilik project; jangan dikarang.

## 5. Aturan keamanan (tidak boleh dilanggar)

1. Blokir `S4P` tidak boleh dilonggarkan.
2. Tidak ada upload atau posting ulang otomatis. Status tidak pasti = berhenti dan minta user cek MB51 / CO03.
3. Verifikasi isi layar sebelum Save. Tidak cocok = keluar tanpa Save.
4. Username dan password hanya di memori: tidak ke file, log, `ctx`, atau argumen.
5. Popup tak dikenal tidak boleh ditutup buta.
6. Blok yang mengubah SAP punya dry-run. Kalau dijalankan sendiri, default-nya dry-run dengan `--execute`. Pengecualian saat ini: `cs02.py` dan `planned_order.py` langsung mengeksekusi kecuali diberi `--dry-run`.

## 6. Struktur kode

| File | Isi |
|---|---|
| `main.py` | Pintu masuk, urutan fase, `ctx`, penanganan penolakan |
| `sap_core.py` | Helper SAP GUI, ALV, table control, class error. Tanpa aturan bisnis |
| `dialogs.py` | Semua dialog (PowerShell WinForms + cadangan) |
| `app_paths.py` | Lokasi `output/`, `logs/`, template |
| `skiplist.py` | Baca/tulis skip list |
| `blocks/bom/` | `search`, `routing`, `mm03`, `planned_order`, `cs02`, `pp04`, `upload_pro` |
| `blocks/gigr/` | `run_gigr` (pengatur), `order_info`, `check_stock`, `migo`, `co02`, `pp03`, `upload_gi_gr` |
| `blocks/confirmation/` | Masih kosong |
| `templates/` | `PP003.xlsx` (GI/GR), `PP004.xlsx` (Create PRO) |
| `tools/capture_screen.py` | Ambil ID elemen layar SAP untuk membuat blok baru |

### Konvensi
- Satu blok = satu T-code / satu tugas, bisa dijalankan sendiri: `python -m blocks.<grup>.<nama>`.
- Pakai helper `sap_core.py` (`run_tcode`, `find`, `set_text`, `vkey`, `check_success`, `read_table`, `iter_alv`), jangan `findById` langsung.
- Error memakai `SapError` atau turunannya, dengan pesan yang bisa ditindaklanjuti user.
- Cari kolom dan field lewat nama teknis, bukan posisi; susunannya beda per sistem dan user.
- ID layar harus berasal dari rekaman VBS atau `capture_screen`, tidak boleh ditebak.
- Komentar, log, dan dialog dalam Bahasa Indonesia; nama fungsi dan variabel dalam Bahasa Inggris.

### Menambah fase baru
1. Buat blok di `blocks/`.
2. Buat `step_xxx(s, ctx)` di `main.py`.
3. Daftarkan di list fase yang sesuai, dan ubah `GROUP_READY` kalau grupnya sudah siap.
4. Tambahkan template ke `datas` di `sap_pro_chain.spec` dan ke perintah build di docstring `main.py`.

### Isi utama `ctx`

| Key | Isi |
|---|---|
| `plant`, `xiaomi`, `dry_run`, `start_date`, `pro_qty` | Parameter run |
| `material`, `alt_bom`, `item_count` | Kandidat yang sedang dicoba |
| `bom.candidates` | Daftar kandidat |
| `tried_materials`, `skipped_materials` | Sudah dicoba / ditolak SAP |
| `pro_numbers` | List nomor PRO, input GI/GR dan Confirm |
| `gigr.stock`, `.migo`, `.co02`, `.done`, `.skipped` | Hasil GI/GR |
| `current_phase`, `failed_phase`, `error` | Posisi dan penyebab gagal |

## 7. Lingkungan

- Windows, SAP GUI login dengan scripting aktif, dan akses ke host API.
- Python dengan `pywin32` dan `openpyxl`. Build memakai PyInstaller.
- Popup "SAP GUI Security": centang "Remember My Decision" lalu Allow, sekali per file upload.
- Di Linux hanya logika murni yang bisa diuji, dengan `win32com` tiruan.

## 8. Masalah yang diketahui

Semua masih terbuka. Hapus barisnya setelah diperbaiki.

| ID | Prioritas | Masalah | Perilaku yang diinginkan |
|---|---|---|---|
| BUG-01 | Tinggi | Popup CS02 tidak dihitung ke `--max-skips`; planned order terus dibuat (`main.py`, `handle_rejection`) | Ikut dihitung ke batas, tetap tidak masuk skip list |
| BUG-02 | Tinggi | N01-N05 habis dianggap penolakan material dan masuk skip list; kata `exist` juga cocok dengan "does not exist" (`planned_order.py`) | Nomor habis = `SapError` biasa; deteksi duplikat lebih tepat |
| BUG-03 | Tinggi | Tanggal hari Minggu / di luar minggu planned order baru ditolak di PP04, setelah SAP berubah | Validasi tanggal sebelum menyentuh SAP |
| BUG-04 | Tinggi | `sap_pro_chain.spec` tidak membungkus `PP003.xlsx`; GI/GR gagal di exe | Kedua template ikut terbungkus |
| BUG-05 | Sedang | Setelah MIGO, PRO lain bisa memakai batch yang baru ditambah sehingga stok tetap kurang (`check_stock.compare`) | Penjatahan awal dipertahankan saat cek ulang |
| BUG-06 | Sedang | Angka tanpa pemisah membuat desimal dianggap titik (`detect_decimal`) | Tanda desimal dipastikan dari data yang jelas, atau berhenti |
| BUG-07 | Sedang | Timeout baca respons API tidak ditangani (`post_json`) | Pesan jelas bahwa planned order mungkin sudah terbentuk |
| BUG-08 | Rendah | Session S4P yang terbaca lebih dulu menggagalkan `--sysid` lain, dan dialognya muncul walau `--no-dialog` | Hanya session yang dipilih yang dicek; S4P tetap ditolak |
| BUG-09 | Rendah | Gagal login menimpa `context.json` tanpa nomor PRO terakhir | Nomor PRO terakhir tetap tersimpan |
| BUG-10 | Rendah | Log harian mengikuti folder kerja terminal, bukan folder aplikasi | Semua log di `logs_dir()` |

## 9. Kriteria selesai

Untuk setiap perubahan:
- [ ] Dry-run tidak mengubah SAP.
- [ ] Logika baru yang tidak sepele punya satu test kecil yang bisa jalan tanpa SAP.
- [ ] Aturan di bagian 5 tetap berlaku.
- [ ] Dicoba di client DEV/QA. Kalau belum, tulis jelas "belum diuji di SAP".
- [ ] PRD ini diperbarui kalau aturan bisnis berubah.

Untuk alur PRO + GI/GR:
- [ ] Nomor PRO, dokumen GI, dan dokumen GR tercatat di `context.json`.
- [ ] Delivered = qty GR.
- [ ] Menjalankan ulang GI/GR untuk PRO yang sudah selesai tidak memposting apa pun.

## 10. Pertanyaan terbuka

1. Apakah `btn[25]` di CO02 benar Release? Di kode masih ditandai "DUGAAN".
2. Apakah customer `3000000021` memang Xiaomi? Di kode masih ditandai asumsi.
3. Apa spesifikasi fase Confirm (FR-30)?
4. Format tanggal PP03 (`DD.MM.YYYY`) dan PP04 (`YYYYMMDD`) berbeda, padahal kedua template menulis `DATE` panjang 8. Apakah memang disengaja?
5. Template PP04 menandai `GMEIN` Mandatory tapi keterangannya boleh kosong, dan kode tidak mengisinya. Apakah aman?
6. Apakah pengguna dan masalah di bagian 1 sudah benar?
