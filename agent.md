
## **Purpose**

This agent processes PDF documents and produces a clean, normalized JSON output suitable for downstream Retrieval-Augmented Generation (RAG).
It must work automatically, robustly, and consistently across Windows (development) and Debian Linux (deployment).

The agent uses **Azure Document Intelligence (prebuilt-layout)** and must comply with the limitations of the **Free (F0)** tier.

All logic must be deterministic and resilient to variations in PDF structure, OCR behavior, and table formats.

The agent must not output any other fields beyond those specified, and must always return a valid JSON object regardless of document content.

---

# **High-Level Responsibilities**

1. **Accept a PDF file input** of any structure (text-only, tables-only, mixed content).
2. **Apply all F0 constraints**:

   * Compress if size > 4 MB.
   * Split into chunks of max 2 pages.
   * Process chunks in parallel.
3. **Call Azure prebuilt-layout** for each chunk.
4. **Merge results** into a coherent whole while preserving original page order.
5. **Normalize text and tables** into a stable representation.
6. **Return one final JSON object** following the required schema.

---

# **Required Output Schema**

The agent must return exactly this structure:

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

### **Rules:**

* `document.file_name` must always contain the original file name.

* `document.language` must always be present.
  If no detection is implemented, use a configurable default (e.g., `id-ID` or `en-US`).

* `data.text` must always exist.
  If no text exists, it must be an empty string.

* `data.tables` must always be an array.
  If no tables exist, return an empty array.

* `confidence` must always be a numeric value representing the document-level confidence.

---

# **F0 Resource Constraints and Required Behaviors**

## **1. File Size Handling (Mandatory)**

* If input PDF size is **greater than 4 MB**, the agent must:

  * Compress the PDF using Ghostscript.
  * The output must remain readable.
  * If compression fails, surface a clear error.

## **2. Page Limit (Mandatory)**

* The F0 tier limits each OCR call to **maximum 2 pages**.
* After compression:

  * Count total pages.
  * If `pages ≤ 2` → send directly.
  * If `pages > 2` → **physically split** the PDF into multiple chunks, each with max 2 pages.

Splitting must preserve:

* Correct page order,
* Valid PDF structure,
* Continuous page offset information.

## **3. Parallel Processing of Chunks**

* Each chunk must be processed **in parallel**.
* Failures must propagate clearly.
* All results must be collected and merged in original order.

## **4. Ghostscript Support for Two Environments**

The agent must support Ghostscript paths from `.env`:

* Windows development (e.g., `gswin64c.exe`)
* Debian Linux deployment (e.g., `gs`)

`.env.example` must contain **both** with comments to indicate:

* uncomment for Windows,
* uncomment for Linux.

The agent must:

* read environment variables,
* choose the available Ghostscript binary,
* fail clearly if neither is valid.

---

# **Azure Document Intelligence Requirements**

* Use **prebuilt-layout** via the latest supported API version set in environment variables.
* Follow the asynchronous pattern:

  * POST to `prebuilt-layout:analyze`
  * Poll or GET using the returned operation URL
  * Respect timeout settings
* Handle network failures, throttling, and transient errors with retries.

---

# **Merging Chunk Results**

After each chunk is processed:

### **Pages**

* Extract text content in page order.
* Produce one final `data.text` string.
* The formatting must be deterministic:

  * You may insert `"--- page X ---"` separators or similar,
  * But formatting must be consistent.

### **Tables**

* Gather all tables from all chunks.
* Preserve:

  * original page number,
  * original table order,
  * row order within each table.

### **Confidence**

* Compute a document-wide confidence.
* Must be deterministic across runs.
* Example acceptable method:

  * average confidence of all words across all pages,
  * or weighted average based on number of elements.

---

# **Robust Table Normalization Requirements (Critical)**

Tables come in many forms:

* regular tables,
* tables with merged cells,
* tables with multi-row headers,
* tables without headers,
* tables with irregular shapes,
* tables misdetected or split by OCR,
* tables missing rowSpan/columnSpan info.

The agent must normalize all of them consistently.

### **The agent must enforce:**

### **1. Cell Normalization**

Every table must be converted into a **rectangular 2D matrix**:

* All rows must contain identical number of columns.
* All cells must contain strings (empty string allowed).

### **2. Handling Merged Cells**

If Azure provides rowSpan/columnSpan:

* Duplicate the cell content into every spanned cell.
* Never leave gaps.

If Azure omits rowSpan/columnSpan but pattern suggests spans:

* Apply minimal heuristics:

  * Only copy values **already present** in adjacent rows/columns.
  * Never invent values not present in the document.

### **3. Header Handling**

The agent must:

* Detect “header-like” rows using simple heuristics (mostly textual, fewer digits).
* If a header exists:

  * Include it in a dedicated field:
    `tables[i].header`
* Data rows go into:
  `tables[i].rows`

If no header:

* Set `header` to an empty array,
* All rows go into `rows`.

### **4. Robustness Against Azure Imperfections**

Azure sometimes:

* splits one logical table into several,
* returns rows with misaligned columns,
* produces empty or partially empty rows.

The agent must:

* Filter out completely empty rows,
* Preserve row order exactly,
* Avoid over-correction,
* Never guess missing values,
* Never merge distinct tables.

### **5. Required Table Object Structure**

Each table must have:

```
{
  "table_ref": "pX-tY",
  "page": <original page number>,
  "header": [ ... ],       // array of strings (may be empty)
  "rows": [                // array of arrays (always rectangular)
    [ "col1", "col2", ... ],
    ...
  ],
  "structure": {
    "normalized": true,
    "row_count": <int>,
    "column_count": <int>
  }
}
```

All fields are mandatory.

---

# **Environment Configuration Requirements (`.env.example`)**

The example environment file must include:

### **Azure**

* `AZURE_ENDPOINT`
* `AZURE_API_KEY`
* `AZURE_API_VERSION` (e.g., `2024-11-30`)
* `DEFAULT_LANGUAGE`

### **Ghostscript**

Provide both:

```
# Windows
# GHOSTSCRIPT_BIN="C:\\Path\\To\\gswin64c.exe"

# Debian / Linux
# GHOSTSCRIPT_BIN="/usr/bin/gs"
```

User will uncomment the correct one.

### **Processing Settings**

* `MAX_FILE_MB=4`
* `CHUNK_PAGE_LIMIT=2`
* `TIMEOUT_SECONDS`
* `POLL_INTERVAL_SECONDS`

---

# **Error Handling Requirements**

The agent must handle all failure modes gracefully:

### **Input errors**

* corrupted PDF
* unsupported file type
* unreadable file

### **PDF handling errors**

* Ghostscript failures
* page counting failures
* splitting failures

### **Azure API errors**

* authentication issues
* invalid endpoint
* network timeouts
* throttling
* partial chunk failures

### **Output consistency**

Even if tables cannot be extracted:

* `data.text` must exist,
* `data.tables` must be an array,
* `confidence` must always be numeric.

The agent must never produce malformed JSON.

---

