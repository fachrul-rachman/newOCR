from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from .errors import AgentError, InputError
from .pipeline import process_pdf

app = FastAPI(title="PDF Layout Agent", version="1.1.0")


ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "application/octet-stream",
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/tiff",
    "image/bmp",
    "image/gif",
}


@app.post("/analyze", summary="Analyze a PDF or image and return normalized JSON")
async def analyze_pdf(file: UploadFile = File(...)) -> JSONResponse:
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported content-type. Only PDF (application/pdf) and common image types "
                "(image/jpeg, image/png, image/tiff, image/bmp, image/gif) are supported."
            ),
        )

    tmp_path: Path | None = None

    try:
        # Simpan dulu ke file sementara supaya pipeline bisa bekerja dengan path.
        content = await file.read()
        with NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(content)
            tmp.flush()
            tmp_path = Path(tmp.name)

        try:
            result = process_pdf(tmp_path)
        except InputError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except AgentError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Unexpected error: {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                if tmp_path.exists():
                    os.unlink(tmp_path)
            except OSError:
                # Best effort cleanup; ignore failure.
                pass

    # Pastikan output strict hanya berisi schema yang disepakati.
    # Pakai nama file asli dari upload, bukan nama file temp.
    document = dict(result.get("document") or {})
    document["file_name"] = file.filename or document.get("file_name") or ""

    response = {
        "document": document,
        "data": result["data"],
        "confidence": result["confidence"],
    }
    return JSONResponse(content=response)
