# PDF Layout Agent (Azure Document Intelligence)

Agent ini memproses dokumen **PDF** maupun **gambar** (image) menggunakan Azure Document Intelligence
model `prebuilt-layout`, lalu menormalkan hasilnya menjadi JSON yang stabil dan siap dipakai untuk
Retrieval-Augmented Generation (RAG).

Fitur ini dirancang untuk penggunaan **production**: deterministic, defensif terhadap error, dan
mematuhi batasan tier **Free (F0)** (ukuran file dan batas halaman per call) untuk PDF.

---

## Fitur Utama

- Terima **1 file per call**:
  - PDF (text-based atau scan image di dalam PDF)
  - Gambar tunggal: JPEG, PNG, TIFF, BMP, GIF (dan variasi umum seperti `image/jpg`)
- Untuk PDF:
  - Jika ukuran > `MAX_FILE_MB`, otomatis dikompres dengan Ghostscript.
  - PDF di-split menjadi chunk dengan maksimal `CHUNK_PAGE_LIMIT` halaman (default 2).
  - Chunk diproses paralel ke Azure untuk efisiensi dan memenuhi batas F0.
- Untuk gambar:
  - Diproses sebagai dokumen satu halaman tanpa splitting.
  - Jika ukuran gambar > `MAX_FILE_MB`, request ditolak dengan error yang jelas
    (tidak ada kompresi image otomatis).
- Normalisasi teks dan tabel ke struktur JSON stabil:
  - `data.text` berisi teks non-tabel yang digabung per halaman.
  - `data.tables` berisi tabel-tabel yang sudah di-normalisasi ke bentuk matriks.
- Output **selalu** mengikuti schema yang disepakati dan berusaha mengembalikan JSON valid
  bahkan ketika terjadi error internal tertentu.

---

## Schema Output

Agent selalu mengembalikan struktur berikut:

```json
{
  "document": {
    "file_name": "...",
    "language": "..."
  },
  "data": {
    "text": "...",
    "tables": [ ... ]
  },
  "confidence": ...
}
```

### Aturan:

- `document.file_name`:
  - Harus selalu berisi nama file asli (untuk HTTP, diisi dari `UploadFile.filename`).
- `document.language`:
  - Harus selalu ada.
  - Jika Azure tidak mendeteksi bahasa, fallback ke `DEFAULT_LANGUAGE` (default `id-ID`).
- `data.text`:
  - Selalu ada, berupa string (bisa string kosong).
- `data.tables`:
  - Selalu ada, berupa array (bisa array kosong).
- `confidence`:
  - Selalu numeric (float), mewakili confidence pada level dokumen.

---

## Normalisasi Tabel

Normalisasi tabel diimplementasikan di `src/doc_agent/table_normalizer.py` dan bekerja sama
dengan Azure `DocumentTable` untuk menghasilkan struktur berikut per tabel:

```json
{
  "table_ref": "pX-tY",
  "page": <original page number>,
  "header": [ "...", "..." ],
  "rows": [
    [ "col1", "col2", "..." ],
    [ "col1", "col2", "..." ]
  ],
  "structure": {
    "normalized": true,
    "row_count": <int>,
    "column_count": <int>
  }
}
```

Karakteristik penting:

- Tabel selalu dikonversi menjadi **matriks 2D rectangular**:
  - Semua baris memiliki jumlah kolom yang sama.
  - Setiap sel berisi string (boleh string kosong).
- Cell merge (`row_span`/`column_span`) dari Azure:
  - Nilai cell di-*spread* ke seluruh area span (tidak ada “gap” kosong).
- Heuristik tambahan jika Azure tidak memberikan span dengan rapi:
  - Isi nilai kosong dari baris sebelumnya jika pola hampir identik.
  - Fill-down di dalam kolom jika baris mengandung data di kolom lain.
  - Heuristik deskriptif khusus untuk kolom dengan token-token berulang
    (misalnya “Max. 60 bulan”) supaya konsisten.
- Header vs rows:
  - Baris header dideteksi dengan heuristik “lebih banyak huruf daripada digit”.
  - Jika terdeteksi, disimpan di `header` dan sisanya di `rows`.
  - Jika tidak ada header, `header` akan berupa array kosong dan semua baris di `rows`.
- Robust terhadap imperfection Azure:
  - Baris kosong dibuang.
  - Urutan baris dan tabel dipertahankan.
  - Tidak melakukan penggabungan tabel yang berbeda, dan tidak “menebak” nilai baru.

---

## Arsitektur & Alur Proses

Lokasi utama kode: `src/doc_agent/`.

Komponen penting:

- `config.py`
  - `load_settings()` membaca konfigurasi dari environment (.env)
    dan menghasilkan `Settings` (Azure, Ghostscript, batas ukuran/halaman, dll).
- `azure_client.py`
  - `AzureLayoutClient` adalah wrapper tipis untuk `DocumentIntelligenceClient`.
  - Mengatur:
    - `endpoint`, `api_key`, `api_version`
    - `polling_interval`
  - `analyze_layout(path, ...)`:
    - Membuka file (PDF atau image) dalam mode biner.
    - Memanggil `begin_analyze_document` dengan model `prebuilt-layout`.
    - Menerapkan retry untuk error HTTP transient (408, 429, 5xx).
- `pdf_processing.py`
  - Menangani **khusus PDF**:
    - `_maybe_compress_pdf()`:
      - Jika ukuran > `MAX_FILE_MB`, kompres dengan Ghostscript (binary dari `GHOSTSCRIPT_BIN`).
    - `count_pages()` untuk hitung halaman.
    - `split_pdf()`:
      - Melakukan kompres (jika perlu), lalu baca PDF.
      - Split menjadi beberapa chunk `PdfChunk` yang masing-masing berisi
        maksimum `CHUNK_PAGE_LIMIT` halaman.
- `pipeline.py`
  - Pusat orkestrasi untuk PDF dan image, dengan fungsi utama:
    - `_validate_input_path(path)`:
      - Memastikan path ada dan benar-benar file.
      - Tidak lagi membatasi hanya `.pdf`, karena tipe file sekarang dideteksi via magic bytes.
    - `_detect_file_type(path)`:
      - Membaca beberapa byte pertama file untuk mendeteksi:
        - PDF: header `%PDF`
        - Image: JPEG/PNG/GIF/BMP/TIFF berdasarkan signature.
      - Akan melempar `InputError` jika bukan PDF dan bukan salah satu image umum.
    - `_process_chunk(chunk, settings, client)`:
      - Memanggil Azure untuk satu chunk (PDF chunk atau image tunggal).
      - Mengumpulkan:
        - `page_texts`: teks per halaman global (dengan menghilangkan teks di area tabel).
        - `tables`: hasil normalisasi tabel per halaman.
        - Statistik confidence kata & deteksi bahasa.
    - `_merge_results(per_chunk_results, ...)`:
      - Menggabungkan hasil dari semua chunk menjadi satu JSON final.
      - `data.text`: gabungan teks non-tabel dari semua halaman (urut).
      - `data.tables`: daftar seluruh tabel dengan `table_ref` seperti `p<page>-t<seq>`.
      - `confidence`: rata-rata confidence semua kata (atau 0.0 jika tidak ada).
      - `document.language`: bahasa dengan skor tertinggi atau `DEFAULT_LANGUAGE`.
    - `process_pdf(path)`:
      - Entry point utama untuk service/API.
      - Alur:
        1. Validasi path fisik.
        2. Deteksi tipe file (`pdf` atau `image`).
        3. Muat konfigurasi (`Settings`) dan `AzureLayoutClient`.
        4. Jika **image**:
           - Cek ukuran file:
             - Jika `size_mb > MAX_FILE_MB` → lempar `InputError` eksplisit
               (tidak ada kompresi otomatis).
           - Buat satu `PdfChunk` virtual dengan `start_page=1`, `end_page=1`
             dan langsung diproses Azure.
        5. Jika **PDF**:
           - Gunakan `split_pdf()`:
             - Menangani kompresi dan splitting sesuai limit.
        6. Jika tidak ada chunk (PDF kosong):
           - Mengembalikan objek dengan `text=""`, `tables=[]`, `confidence=0.0`,
             dan `language` default.
        7. Jika ada chunk:
           - Proses paralel dengan `ThreadPoolExecutor`.
           - Gabungkan hasil dengan `_merge_results()`.
    - `process_pdf_safe(path)`:
      - Wrapper defensif untuk CLI:
        - Menangkap semua `AgentError` dan error tak dikenal, dan tetap
          mengembalikan JSON valid dengan nilai fallback.

---

## HTTP API (FastAPI)

Service HTTP didefinisikan di `src/doc_agent/service.py`.

- Aplikasi:
  - `app = FastAPI(title="PDF Layout Agent", version="1.1.0")`
- Endpoint utama:
  - `POST /analyze`
    - Deskripsi: *Analyze a PDF or image and return normalized JSON*.
    - Body: `multipart/form-data` dengan field:
      - `file`: `UploadFile`
    - `content-type` yang diperbolehkan (`ALLOWED_CONTENT_TYPES`):
      - `application/pdf`
      - `application/octet-stream`
      - `image/jpeg`, `image/jpg`
      - `image/png`
      - `image/tiff`
      - `image/bmp`
      - `image/gif`
    - Alur:
      1. Validasi `content_type` terhadap `ALLOWED_CONTENT_TYPES`.
      2. Simpan file ke file sementara (saat ini diberi suffix `.pdf` untuk kesederhanaan;
         tipe sebenarnya tetap dideteksi dari isi file oleh pipeline).
      3. Panggil `process_pdf(tmp_path)`.
      4. Mapping error:
         - `InputError` → HTTP 400 dengan pesan detail.
         - `AgentError` lain → HTTP 502 (kesalahan di sisi agent/Azure).
         - Error tak terduga → HTTP 500 dengan pesan umum.
      5. Hapus file sementara (best effort) di blok `finally`.
      6. Override `document.file_name` dengan nama file asli dari upload.

### Contoh Request (cURL)

```bash
curl -X POST "http://localhost:8000/analyze" \
  -H "accept: application/json" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@/path/to/input.pdf"
```

Untuk gambar:

```bash
curl -X POST "http://localhost:8000/analyze" \
  -H "accept: application/json" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@/path/to/image.jpg"
```

---

## CLI Usage

CLI entrypoint: `src/doc_agent/__main__.py`.

Jalankan agent dari root project (dengan virtualenv aktif) menggunakan:

```bash
python -m doc_agent /path/to/input_file > output.json
```

Di mana `input_file` dapat berupa:

- PDF (`.pdf`)
- Gambar (JPEG/PNG/TIFF/BMP/GIF)

Perilaku CLI:

- Menggunakan `process_pdf_safe()` sehingga:
  - Output ke `stdout` selalu JSON valid, meskipun terjadi error.
  - Error fatal akan dicetak ke `stderr`.

---

## Konfigurasi Environment

Contoh konfigurasi ada di `.env.example`. Salin ke `.env` dan sesuaikan:

- **Azure**:
  - `AZURE_ENDPOINT="https://<your-document-intelligence-endpoint>.cognitiveservices.azure.com/"`
  - `AZURE_API_KEY="<your-api-key>"`
  - `AZURE_API_VERSION="2024-11-30"` (default sudah di-set di kode)
  - `DEFAULT_LANGUAGE="id-ID"` (atau bahasa default lain yang diinginkan)
- **Ghostscript** (hanya untuk PDF besar):
  - Windows:
    - `# GHOSTSCRIPT_BIN="C:\\Path\\To\\gswin64c.exe"`
  - Debian / Linux:
    - `# GHOSTSCRIPT_BIN="/usr/bin/gs"`
  - Uncomment salah satu sesuai environment.
- **Processing settings**:
  - `MAX_FILE_MB=4`
  - `CHUNK_PAGE_LIMIT=2`
  - `TIMEOUT_SECONDS=120`
  - `POLL_INTERVAL_SECONDS=1`

Konfigurasi dibaca melalui `load_settings()` di `config.py` menggunakan `python-dotenv`
kalau tersedia, sehingga mudah dikontrol di environment development maupun production.

---

## Menjalankan Secara Lokal

1. Buat dan aktifkan virtualenv (opsional tapi direkomendasikan).
2. Install dependency:

   ```bash
   pip install -r requirements.txt
   ```

3. Siapkan `.env` berdasarkan `.env.example` dan isi konfigurasi Azure & Ghostscript.
4. Jalankan service FastAPI:

   ```bash
   uvicorn doc_agent.service:app --reload
   ```

5. Coba kirim PDF atau gambar ke `/analyze` menggunakan cURL atau HTTP client lain.

Untuk CLI, cukup jalankan:

```bash
python -m doc_agent /path/to/input.pdf > output.json
python -m doc_agent /path/to/image.png > output.json
```

---

## Catatan Production

- **Satu request = satu file**:
  - Desain saat ini tidak mendukung upload banyak file sekaligus (misalnya array file).
  - Jika butuh, disarankan melakukan beberapa call terpisah dan mengelola agregasinya di layer di atas.
- **Ukuran file**:
  - PDF > `MAX_FILE_MB` akan dicoba dikompres dengan Ghostscript.
  - Image > `MAX_FILE_MB` akan ditolak lebih awal dengan `InputError` yang jelas,
    agar tidak memicu error 413/limit di Azure.
- **Deteksi tipe file robust**:
  - Tipe file tidak ditentukan dari ekstensi, tetapi dari magic bytes.
  - Artinya file dengan ekstensi salah tapi isi benar (mis. `file.bin` yang sebenarnya PDF)
    tetap bisa diproses.
- **Error handling**:
  - Lapisan pipeline melempar `AgentError` (dan turunannya) untuk error yang dikenal.
  - Service HTTP memetakan error ini ke kode HTTP yang tepat.
  - CLI memastikan tidak pernah mengeluarkan JSON yang tidak valid.

---

## Ringkasan Perubahan Fitur Image

Penambahan dukungan image dilakukan dengan prinsip **“extend, don’t break”**:

- Alur PDF yang sudah ada (kompresi + splitting + parallel processing) tidak diubah.
- Pipeline sekarang:
  - Mendeteksi tipe file (PDF vs image) berdasarkan isi file.
  - Menangani image sebagai dokumen satu halaman tanpa menyentuh logika `split_pdf()`.
- Service FastAPI:
  - Mengizinkan `content-type` image umum.
  - Pesan error HTTP 400 menjelaskan tipe yang didukung.
- CLI:
  - Help text dan usage sekarang menyebutkan PDF *atau* image.

Dengan ini, aplikasi siap dipakai untuk production baik untuk PDF maupun untuk gambar
yang berisi dokumen/nota/scan lain yang ingin di-OCR dan dinormalisasi.

