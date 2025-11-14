import os
from datetime import datetime
from typing import Optional
from pathlib import Path

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# ---------- Load .env from backend folder ----------
BACKEND_DIR = Path(__file__).resolve().parent
load_dotenv(BACKEND_DIR / ".env")

AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
S3_BUCKET = os.getenv("S3_BUCKET")
UPLOAD_PREFIX = os.getenv("UPLOAD_PREFIX", "uploads/")

if not S3_BUCKET:
    raise RuntimeError("Missing S3_BUCKET in .env")

# ---------- S3 client (uses env creds; never exposed to frontend) ----------
s3 = boto3.client("s3", region_name=AWS_REGION)

# ---------- FastAPI app ----------
app = FastAPI(title="S3 Upload App")

# Keep CORS permissive for dev; you can restrict later
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- API ROUTES (all under /api) ----------

@app.get("/api/health")
def api_health():
    return {"ok": True, "bucket": S3_BUCKET, "region": AWS_REGION}

# A) Upload multiple files: browser -> FastAPI -> S3
@app.post("/api/upload")
async def upload_multiple_files(files: list[UploadFile] = File(...)):
    """Endpoint to handle multiple file uploads."""
    uploaded_files = []  # List to hold the keys of successfully uploaded files
    
    # Iterate over the files and upload each to S3
    for file in files:
        try:
            # Generate a unique key for each file using timestamp and filename
            ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            key = f"{UPLOAD_PREFIX}{ts}_{file.filename}"
            
            # Upload each file to S3
            s3.upload_fileobj(
                file.file,
                S3_BUCKET,
                key,
                ExtraArgs={"ContentType": file.content_type or "application/octet-stream"}
            )
            
            # Append the file's key to the uploaded_files list
            uploaded_files.append(key)
        except ClientError as e:
            # If any error occurs, respond with a failure message
            return HTTPException(status_code=500, detail=f"S3 upload error: {str(e)}")

    # Return the list of uploaded files' keys if all uploads are successful
    return {"ok": True, "uploaded_files": uploaded_files}

# B) Pre-signed PUT: FastAPI signs; browser uploads direct to S3
@app.get("/api/presign-put")
def get_presigned_put_url(
    filename: str = Query(..., description="Original filename"),
    content_type: Optional[str] = Query(None, description="MIME type"),
    expires_sec: int = Query(300, ge=60, le=3600),
):
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    key = f"{UPLOAD_PREFIX}{ts}_{filename}"
    try:
        url = s3.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": S3_BUCKET,
                "Key": key,
                "ContentType": content_type or "application/octet-stream",
            },
            ExpiresIn=expires_sec,
        )
        return {"ok": True, "key": key, "put_url": url}
    except ClientError as e:
        msg = e.response.get("Error", {}).get("Message", str(e))
        raise HTTPException(status_code=500, detail=f"Presign error: {msg}")

# C) List files under UPLOAD_PREFIX
@app.get("/api/list")
def list_objects(limit: int = 50):
    try:
        resp = s3.list_objects_v2(Bucket=S3_BUCKET, Prefix=UPLOAD_PREFIX, MaxKeys=limit)
        items = [
            {"key": o["Key"], "size": o["Size"], "last_modified": o["LastModified"].isoformat()}
            for o in resp.get("Contents", [])
        ]
        return {"ok": True, "count": len(items), "items": items}
    except ClientError as e:
        msg = e.response.get("Error", {}).get("Message", str(e))
        raise HTTPException(status_code=500, detail=f"S3 list error: {msg}")

# D) Pre-signed GET: time-limited download link
@app.get("/api/presign-get")
def get_presigned_get_url(key: str, expires_sec: int = 300):
    try:
        url = s3.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": S3_BUCKET, "Key": key},
            ExpiresIn=expires_sec,
        )
        return {"ok": True, "get_url": url}
    except ClientError as e:
        msg = e.response.get("Error", {}).get("Message", str(e))
        raise HTTPException(status_code=500, detail=f"Presign GET error: {msg}")

# ---------- Serve the separate frontend at "/" ----------
# This mounts your sibling `frontend/` folder (../frontend) at root.
FRONTEND_DIR = (BACKEND_DIR.parent / "frontend").resolve()
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
s