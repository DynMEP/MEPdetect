"""
MEPdetect Training API
Train custom YOLO11 models on your symbols
"""

from fastapi import FastAPI, File, UploadFile, HTTPException, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Dict, Optional
import uvicorn
import asyncio
import os
import shutil
import secrets
from datetime import datetime
import uuid
from pathlib import Path
import psycopg2

# Import training modules
from training_engine import TrainingEngine, TrainingStopped
from training_deployment import current_default, deploy_global
from job_queue import JobQueue
from autolearn.api import router as learning_router
from dataset_manager import DatasetManager
from model_registry import ModelRegistry

app = FastAPI(
    title="MEPdetect Training API",
    description="Train custom YOLO11 models on your MEP symbols",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc"
)

app.include_router(learning_router)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Only health and descriptive root endpoints are public.
from starlette.requests import Request as _Request


@app.middleware("http")
async def _require_api_key(request: _Request, call_next):
    if request.url.path not in ("/", "/health"):
        if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
            return await call_next(request)
        key = os.getenv("TRAINING_API_KEY")
        if not key:
            return JSONResponse(status_code=503, content={"detail": "Training API access is disabled"})
        supplied = request.headers.get("x-api-key", "")
        if not secrets.compare_digest(supplied.encode(), key.encode()):
            return JSONResponse(status_code=401, content={"detail": "API key required"})
    return await call_next(request)

# Initialize components
training_engine = TrainingEngine()
dataset_manager = DatasetManager()
model_registry = ModelRegistry()

# Storage directories
DATASETS_DIR = dataset_manager.datasets_dir
MODELS_DIR = model_registry.models_dir
TRAINING_DIR = Path(os.getenv("TRAINING_DIR", "/app/training"))
training_jobs = JobQueue(TRAINING_DIR)
datasets = {}


# ============================================================================
# Request/Response Models
# ============================================================================

class DatasetCreate(BaseModel):
    """Dataset creation request"""
    name: str
    description: str = ""
    classes: List[str]


class TrainingConfig(BaseModel):
    """Training configuration"""
    model_config = {"protected_namespaces": ()}
    dataset_id: str
    model_size: str = Field(default="s", pattern="^(n|s|m|l|x)$")
    epochs: int = Field(default=100, ge=1, le=1000)
    batch_size: int = Field(default=4, ge=1, le=64)
    max_seconds: int = Field(default=3600, ge=1, le=86400)
    optimizer: str = Field(default="AdamW", pattern="^(AdamW|Adam|SGD)$")
    freeze: int = Field(default=0, ge=0, le=16)
    augmentation_strength: float = Field(default=0.5, ge=0, le=1)
    image_size: int = Field(default=640, ge=320, le=1536)
    learning_rate: float = Field(default=0.01, ge=0.0001, le=0.1)
    patience: int = Field(default=50, ge=1, le=200)
    save_period: int = Field(default=10, ge=1, le=100)
    augment: bool = True


class TrainingResponse(BaseModel):
    """Training job response"""
    model_config = {"protected_namespaces": ()}
    job_id: str
    status: str
    progress: int
    epoch: int
    total_epochs: int
    metrics: Dict[str, float]
    message: str


class ModelInfo(BaseModel):
    """Model information"""
    model_config = {"protected_namespaces": ()}
    model_id: str
    name: str
    dataset_name: str
    classes: List[str]
    metrics: Dict[str, float]
    created_at: str
    size_mb: float


# ============================================================================
# Health & Status Endpoints
# ============================================================================

@app.get("/")
async def root():
    """API root"""
    return {
        "name": "MEPdetect Training API",
        "version": "1.0.0",
        "status": "operational",
        "features": [
            "Custom model training",
            "Dataset management",
            "Model versioning",
            "Training monitoring"
        ]
    }


@app.get("/health")
async def health_check():
    """Health check"""
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "active_trainings": sum(j['status'] == 'training' for j in training_jobs.active()),
        "total_datasets": len(datasets),
        "total_models": len(list(MODELS_DIR.glob("*.pt")))
    }


# ============================================================================
# Dataset Management Endpoints
# ============================================================================

def require_mutable(dataset_id):
    if any(job["dataset_id"] == dataset_id for job in training_jobs.active()):
        raise HTTPException(409, "A queued, active or paused job uses this dataset")


def class_names(value):
    names = [c.strip() for c in value.split(",")]
    if not all(names) or len(set(names)) != len(names) or any(len(c.splitlines()) != 1 for c in names):
        raise HTTPException(422, "Each canonical class must have a unique nonempty name")
    return names


async def save_upload(upload, path, limit_mb):
    with path.open("xb") as out:
        while block := await upload.read(1024 * 1024):
            if out.tell() + len(block) > limit_mb * 1024**2:
                raise ValueError("Upload exceeds configured limit")
            out.write(block)


@app.put("/api/datasets/{dataset_id}/source-groups")
async def set_source_groups(dataset_id: str, groups: Dict[str, str]):
    if dataset_id not in datasets:
        raise HTTPException(404, "Dataset not found")
    require_mutable(dataset_id)
    try:
        await dataset_manager.set_groups(dataset_id, groups)
        report = await dataset_manager.validate_dataset(dataset_id)
        datasets[dataset_id]["status"] = "ready" if report["valid"] else "invalid"
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"images": len(groups)}


@app.post("/api/datasets")
async def create_dataset(
    name: str = Form(...),
    description: str = Form(""),
    classes: str = Form(...),  # Comma-separated
):
    """
    Create a new dataset
    
    **Parameters:**
    - name: Dataset name
    - description: Optional description
    - classes: Comma-separated class names (e.g., "outlet,switch,light")
    """
    
    dataset_id = str(uuid.uuid4())
    class_list = class_names(classes)
    
    # Create dataset directory structure
    dataset_path = await dataset_manager.create_dataset(
        dataset_id,
        name,
        class_list,
        description
    )
    
    datasets[dataset_id] = {
        "dataset_id": dataset_id,
        "name": name,
        "description": description,
        "classes": class_list,
        "created_at": datetime.now().isoformat(),
        "path": str(dataset_path),
        "image_count": 0,
        "status": "empty"
    }
    
    return datasets[dataset_id]


@app.post("/api/datasets/{dataset_id}/upload")
async def upload_dataset_images(
    dataset_id: str,
    files: List[UploadFile] = File(...),
    split: str = Form("train")  # train, val, or test
):
    """
    Upload images to dataset
    
    **Parameters:**
    - dataset_id: Dataset identifier
    - files: Image files to upload
    - split: Dataset split (train, val, test)
    """
    
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    if split not in ['train', 'val', 'test']:
        raise HTTPException(status_code=400, detail="Split must be train, val, or test")
    
    require_mutable(dataset_id)
    uploaded = await dataset_manager.upload_images(
        dataset_id,
        files,
        split
    )
    
    # Update dataset info
    datasets[dataset_id]['image_count'] += len(uploaded)
    datasets[dataset_id]['status'] = 'has_images'
    
    return {
        "uploaded": len(uploaded),
        "split": split,
        "total_images": datasets[dataset_id]['image_count']
    }


@app.post("/api/datasets/{dataset_id}/labels")
async def upload_labels(
    dataset_id: str,
    files: List[UploadFile] = File(...),
    split: str = Form("train")
):
    """
    Upload YOLO format labels
    
    **Format:** .txt files with same name as images
    **Content:** class_id center_x center_y width height (normalized 0-1)
    """
    
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    require_mutable(dataset_id)
    if split not in ("train", "val", "test"):
        raise HTTPException(422, "Unknown split")
    uploaded = await dataset_manager.upload_labels(
        dataset_id,
        files,
        split
    )
    
    datasets[dataset_id]['status'] = 'labeled'
    
    return {
        "uploaded": len(uploaded),
        "split": split,
        "status": "labeled"
    }


@app.get("/api/datasets")
async def list_datasets():
    """List all datasets"""
    return {"datasets": list(datasets.values())}


@app.get("/api/datasets/{dataset_id}")
async def get_dataset(dataset_id: str):
    """Get dataset details"""
    
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    # Get statistics
    stats = await dataset_manager.get_statistics(dataset_id)
    
    return {
        **datasets[dataset_id],
        "statistics": stats
    }


@app.delete("/api/datasets/{dataset_id}")
async def delete_dataset(dataset_id: str):
    """Delete dataset"""
    
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    require_mutable(dataset_id)
    dataset_path = Path(datasets[dataset_id]['path'])
    if dataset_path.exists():
        shutil.rmtree(dataset_path)
    
    del datasets[dataset_id]
    
    return {"status": "deleted", "dataset_id": dataset_id}



@app.post("/api/datasets/upload-zip")
async def upload_dataset_zip(
    file: UploadFile = File(...),
    dataset_name: str = Form(...),
    classes: str = Form(...),
    description: str = Form(""),
    auto_split: bool = Form(True),
    merge_into: Optional[str] = Form(None)
):
    """
    Upload complete dataset as ZIP file
    
    **Supports two structures:**
    1. Split structure: images/train/, images/val/, labels/train/, labels/val/
    2. Flat structure: all images and labels in root (auto-split available)
    
    **Parameters:**
    - file: ZIP file containing dataset
    - dataset_name: Name for the dataset
    - classes: Comma-separated class names
    - description: Optional description
    - auto_split: Auto-split if flat structure (70/20/10 train/val/test)
    - merge_into: Optional dataset ID to merge into
    """
    
    # Validate file type
    if not file.filename.endswith('.zip'):
        raise HTTPException(status_code=400, detail="File must be a ZIP archive")
    
    # Create dataset ID
    if merge_into:
        if merge_into not in datasets:
            raise HTTPException(404, "Target dataset not found")
        require_mutable(merge_into)
    dataset_id = str(uuid.uuid4())
    
    class_list = class_names(classes)
    # Save uploaded ZIP temporarily
    temp_dir = TRAINING_DIR / "temp"
    temp_dir.mkdir(exist_ok=True)
    
    zip_path = temp_dir / f"{dataset_id}.zip"
    
    try:
        # Save ZIP file
        await save_upload(file, zip_path, int(os.getenv("MAX_DATASET_SIZE", "1000")))
        
        # Create dataset directory structure
        await dataset_manager.create_dataset(
            dataset_id=dataset_id,
            name=dataset_name,
            classes=class_list,
            description=description
        )
        
        # Extract and organize ZIP
        result = await dataset_manager.upload_and_extract_zip(
            dataset_id=dataset_id,
            zip_file=zip_path,
            auto_split=auto_split
        )
        
        # Get statistics
        stats = await dataset_manager.get_statistics(dataset_id)
        
        # Add to datasets dict
        dataset_path = dataset_manager.datasets_dir / dataset_id
        datasets[dataset_id] = {
            "dataset_id": dataset_id,
            "name": dataset_name,
            "description": description,
            "classes": class_list,
            "created_at": datetime.now().isoformat(),
            "path": str(dataset_path),
            "image_count": stats['total_images'],
            "status": "ready" if result['validation']['valid'] else "invalid"
        }
        
        # Merge if requested
        if merge_into and merge_into in datasets:
            require_mutable(merge_into)
            merge_result = await dataset_manager.merge_datasets(
                source_id=dataset_id,
                target_id=merge_into
            )
            result['merge'] = merge_result
            datasets[merge_into]["image_count"] = (await dataset_manager.get_statistics(merge_into))["total_images"]
            datasets[merge_into]["status"] = "labeled"
        
        # Cleanup ZIP
        zip_path.unlink()
        
        return {
            "status": "success",
            "dataset_id": dataset_id,
            "name": dataset_name,
            "extraction": result,
            "statistics": stats
        }
    
    except Exception as e:
        # Cleanup on error
        if zip_path.exists():
            zip_path.unlink()
        
        # Remove created dataset if exists
        dataset_path = dataset_manager.datasets_dir / dataset_id
        if dataset_path.exists():
            shutil.rmtree(dataset_path)
        
        if dataset_id in datasets:
            del datasets[dataset_id]
        
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(422, "Dataset import failed: " + str(e)) from e


@app.get("/api/datasets/{dataset_id}/validate")
async def validate_dataset(dataset_id: str):
    """
    Validate dataset structure and labels
    
    Returns validation report with errors and warnings
    """
    
    if dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    try:
        validation = await dataset_manager.validate_dataset(dataset_id)
        return validation
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Validation failed: {str(e)}")


@app.post("/api/datasets/{source_id}/merge/{target_id}")
async def merge_datasets_endpoint(source_id: str, target_id: str):
    """
    Merge source dataset into target dataset
    
    Copies all images and labels from source to target
    """
    
    if source_id not in datasets:
        raise HTTPException(status_code=404, detail=f"Source dataset not found: {source_id}")
    
    if target_id not in datasets:
        raise HTTPException(status_code=404, detail=f"Target dataset not found: {target_id}")
    
    require_mutable(target_id)
    try:
        result = await dataset_manager.merge_datasets(
            source_id=source_id,
            target_id=target_id
        )
        
        # Update target dataset statistics
        stats = await dataset_manager.get_statistics(target_id)
        datasets[target_id]['image_count'] = stats['total_images']
        datasets[target_id]["status"] = "labeled"
        
        return result
    
    except Exception as e:
        raise HTTPException(422, "Dataset merge failed: " + str(e)) from e



# ============================================================================
# Training Endpoints
# ============================================================================

@app.post("/api/train", response_model=TrainingResponse)
async def start_training(config: TrainingConfig):
    """
    Start training a custom model
    
    **Parameters:**
    - dataset_id: Dataset to train on
    - model_size: YOLO model size (n, s, m, l, x)
    - epochs: Training epochs
    - batch_size: Batch size
    - image_size: Input image size
    - learning_rate: Learning rate
    - patience: Early stopping patience
    - augment: Use data augmentation
    """
    
    # Validate dataset
    if config.dataset_id not in datasets:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    dataset = datasets[config.dataset_id]
    if dataset["status"] not in {"labeled", "ready"}:
        raise HTTPException(400, "Dataset must have labels")
    if config.max_seconds > int(os.getenv("TRAINING_MAX_SECONDS", "86400")):
        raise HTTPException(422, "Training exceeds configured time budget")
    report = await dataset_manager.validate_dataset(config.dataset_id)
    if not report["valid"]:
        raise HTTPException(422, report["errors"][:10])

    # Create training job
    job_id = str(uuid.uuid4())
    
    job = {
        "job_id": job_id,
        "status": "queued",
        "progress": 0,
        "epoch": 0,
        "total_epochs": config.epochs,
        "metrics": {},
        "message": "Training queued",
        "created_at": datetime.now().isoformat(),
        "dataset_id": config.dataset_id,
        "config": config.model_dump(),
        "dataset_digest": report["stats"]["digest"],
    }
    training_jobs.enqueue(job)
    return TrainingResponse(**job)


@app.get("/api/training/{job_id}", response_model=TrainingResponse)
async def get_training_status(job_id: str):
    job = training_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Training job not found")
    return TrainingResponse(**job)


@app.get("/api/training")
async def list_training_jobs():
    """List all training jobs"""
    return {"jobs": list(training_jobs.values())}


@app.post("/api/training/{job_id}/{action}")
async def control_training(job_id: str, action: str):
    if action == "cancel":
        action = "stop"
    if action not in {"stop", "pause", "resume"} or not training_jobs.get(job_id):
        raise HTTPException(404, "Unknown job or operation")
    try:
        status = training_jobs.control(job_id, action)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"status": status, "job_id": job_id}


# ============================================================================
# Model Management Endpoints
# ============================================================================

@app.get("/api/models")
async def list_models():
    """List all trained models"""
    
    models = await model_registry.list_models()
    
    return {"models": models}


@app.get("/api/models/{model_id}")
async def get_model(model_id: str):
    """Get model details"""
    
    model_info = await model_registry.get_model(model_id)
    
    if not model_info:
        raise HTTPException(status_code=404, detail="Model not found")
    
    return model_info


@app.get("/api/models/{model_id}/download")
async def download_model(model_id: str):
    """Download trained model"""
    
    model_path = await model_registry.get_model_path(model_id)
    
    if not model_path or not model_path.exists():
        raise HTTPException(status_code=404, detail="Model file not found")
    
    return FileResponse(
        path=model_path,
        filename=f"{model_id}.pt",
        media_type='application/octet-stream'
    )


@app.delete("/api/models/{model_id}")
async def delete_model(model_id: str):
    """Delete model"""
    
    try:
        success = await model_registry.delete_model(model_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    
    if not success:
        raise HTTPException(status_code=404, detail="Model not found")
    
    return {"status": "deleted", "model_id": model_id}


# ============================================================================
# Model Deployment Endpoints (Detection Integration)
# ============================================================================



@app.post("/api/models/upload")
async def upload_model(
    file: UploadFile = File(...),
    name: str = Form(...),
    classes: str = Form(...),
    description: str = Form(""),
    detector_type: str = Form("yolo11", alias="model_type")
):
    """
    Upload pre-trained model (.pt file)
    
    **Parameters:**
    - file: YOLO model file (.pt)
    - name: Model name
    - classes: Comma-separated class names
    - description: Optional description
    - model_type: Model type (yolo11, yolo8, etc.)
    """
    
    # Validate file type
    if not file.filename.endswith('.pt'):
        raise HTTPException(status_code=400, detail="File must be a .pt file")
    
    # Save uploaded file temporarily
    temp_dir = TRAINING_DIR / "temp"
    temp_dir.mkdir(exist_ok=True)
    
    temp_path = temp_dir / (str(uuid.uuid4()) + ".pt")
    class_list = class_names(classes)
    
    try:
        # Save file
        await save_upload(file, temp_path, 500)
        
        # Upload to registry
        model_id = await model_registry.upload_model(
            model_file=temp_path,
            name=name,
            classes=class_list,
            description=description,
            model_type=detector_type
        )
        
        # Get model info
        model_info = await model_registry.get_model(model_id)
        
        return {
            "status": "success",
            "model_id": model_id,
            "name": name,
            "model_info": model_info
        }
    
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        temp_path.unlink(missing_ok=True)


@app.put("/api/models/{model_id}")
async def update_model(
    model_id: str,
    name: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    classes: Optional[str] = Form(None)
):
    """
    Update model metadata
    
    **Parameters:**
    - name: New model name (optional)
    - description: New description (optional)
    - classes: New comma-separated class names (optional)
    """
    
    if not await model_registry.get_model(model_id):
        raise HTTPException(status_code=404, detail="Model not found")
    
    # Parse classes if provided
    class_list = None
    if classes:
        class_list = class_names(classes)
    
    if class_list and class_list != (await model_registry.get_model(model_id))["classes"]:
        raise HTTPException(409, "Canonical class IDs are immutable")

    # Update model
    success = await model_registry.update_model_info(
        model_id=model_id,
        name=name,
        description=description,
        classes=class_list
    )
    
    if not success:
        raise HTTPException(status_code=500, detail="Update failed")
    
    # Get updated info
    model_info = await model_registry.get_model(model_id)
    
    return {
        "status": "updated",
        "model_id": model_id,
        "model_info": model_info
    }


@app.post("/api/models/{model_id}/deploy")
@app.post("/api/models/{model_id}/set-as-best")
async def deploy_model_to_detection(model_id: str):
    model = await model_registry.get_model(model_id)
    try:
        return await asyncio.to_thread(deploy_global, model_id, model, MODELS_DIR)
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise HTTPException(409, "Independent validation or checkpoint verification failed") from error
    except LookupError as error:
        raise HTTPException(404, "Model not found") from error
    except (RuntimeError, psycopg2.Error) as error:
        raise HTTPException(503, "PostgreSQL model registry unavailable") from error


@app.get("/api/deployment/status")
async def get_deployment_status():
    try:
        return await asyncio.to_thread(current_default)
    except (RuntimeError, ValueError, psycopg2.Error) as error:
        raise HTTPException(503, "PostgreSQL default model is unavailable or ambiguous") from error


# ============================================================================
# Annotation Helper Endpoints
# ============================================================================

@app.get("/api/annotation-tools")
async def get_annotation_tools():
    """Get information about annotation tools"""
    
    return {
        "tools": [
            {
                "name": "Roboflow",
                "url": "https://roboflow.com",
                "description": "Web-based annotation with AI assistance",
                "features": ["Smart polygon", "Auto-labeling", "Export to YOLO"],
                "pricing": "Free tier available"
            },
            {
                "name": "LabelImg",
                "url": "https://github.com/heartexlabs/labelImg",
                "description": "Desktop annotation tool",
                "features": ["YOLO format", "Bounding boxes", "Keyboard shortcuts"],
                "pricing": "Free and open-source"
            },
            {
                "name": "CVAT",
                "url": "https://cvat.ai",
                "description": "Computer Vision Annotation Tool",
                "features": ["Team collaboration", "Video support", "AI models"],
                "pricing": "Free and open-source"
            }
        ],
        "tutorial_url": "https://docs.ultralytics.com/datasets/",
        "format_info": {
            "description": "YOLO format uses .txt files with same name as images",
            "format": "class_id center_x center_y width height",
            "example": "0 0.5 0.5 0.2 0.3",
            "note": "All values normalized to 0-1"
        }
    }


# ============================================================================
# Background Processing
# ============================================================================

def run_training(job):
    """Run in a durable queue worker so the API remains responsive."""
    asyncio.run(_training_job(job))


async def _training_job(job):
    config = TrainingConfig(**job["config"])
    job_id = job["job_id"]
    dataset = datasets[config.dataset_id]
    report = await dataset_manager.validate_dataset(config.dataset_id)
    if not report["valid"] or job["dataset_digest"] != report["stats"]["digest"]:
        raise ValueError("Dataset has changed since queueing")
    classes = report["stats"]["classes"]

    def progress(update):
        training_jobs.update(job_id, {"training", "pausing", "stopping"}, **update)

    def stop_requested():
        return training_jobs.shutdown.is_set() or training_jobs.get(job_id)["status"] != "training"

    try:
        result = job.get("pending")
        if not result:
            with dataset_manager.training_view(config.dataset_id, TRAINING_DIR, stop_requested) as view:
                result = await training_engine.train(
                    job_id, view, config, progress,
                    checkpoints=model_registry.checkpoints(config.dataset_id, classes),
                    resume=job.get("resume", False), should_stop=stop_requested,
                )
        # Persist completion before registration so interrupted saves can replay.
        result["model_path"] = str(result["model_path"])
        if not training_jobs.update(job_id, {"training"}, status="saving", pending=result):
            raise TrainingStopped()
    except TrainingStopped:
        training_jobs.update(job_id, {"pausing"}, status="paused", message="Paused")
        training_jobs.update(job_id, {"stopping"}, status="stopped", message="Stopped")
        if training_jobs.shutdown.is_set():
            training_jobs.update(job_id, {"training"}, status="queued", resume=True,
                                 message="Interrupted by shutdown")
        return

    model_id = await model_registry.save_model(
        training_job_id=job_id, model_path=Path(result["model_path"]),
        dataset_name=dataset["name"], dataset_id=config.dataset_id,
        classes=classes, metrics=result["metrics"],
    )
    training_jobs.update(job_id, {"saving"}, status="completed", progress=100,
                         metrics=result["metrics"], model_id=model_id, pending=None,
                         initialization=result["initialization"], message="Training completed")


# ============================================================================
# Startup/Shutdown Events
# ============================================================================

@app.on_event("startup")
async def startup_event():
    """Initialize on startup"""
    print("🚀 MEPdetect Training API starting...")
    print(f"📁 Datasets directory: {DATASETS_DIR}")
    print(f"📁 Models directory: {MODELS_DIR}")
    print(f"📁 Training directory: {TRAINING_DIR}")
    
    # Load existing datasets
    await dataset_manager.load_datasets(datasets)
    
    # Load existing models
    await model_registry.load_models()
    if os.getenv("TRAINING_API_KEY") and os.getenv("TRAINING_CONCURRENCY", "1") != "0":
        training_jobs.start(run_training, int(os.getenv("TRAINING_CONCURRENCY", "1")))
    
    print(f"✅ Loaded {len(datasets)} datasets")
    print(f"✅ Loaded {len(await model_registry.list_models())} models")
    print("✅ Training API ready!")


@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""
    training_jobs.close()
    print("👋 MEPdetect Training API shutting down...")


if __name__ == "__main__":
    uvicorn.run(
        "train_main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )
