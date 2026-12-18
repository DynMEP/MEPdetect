"""
Model Registry
Manages trained models and versioning
"""

from pathlib import Path
from typing import List, Dict, Optional
import os
import shutil
import threading
from autolearn.registry import sha256
import json
from datetime import datetime


class ModelRegistry:
    """Registry for trained models"""
    
    def __init__(self):
        """Initialize model registry"""
        self.models_dir = Path(os.getenv("MODELS_DIR", "/app/models"))
        self.candidates = Path(os.getenv("TRAINING_DIR", "/app/training")) / "candidates"
        self.candidates.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file = self.models_dir / "registry.json"
        self.models = {}
        
        # Load existing registry
        if self.registry_file.exists():
            with open(self.registry_file, 'r') as f:
                self.models = json.load(f)
    
    
    async def save_model(
        self,
        training_job_id: str,
        model_path: Path,
        dataset_name: str,
        classes: List[str],
        metrics: Dict[str, float],
        dataset_id: Optional[str] = None
    ) -> str:
        """
        Save trained model to registry
        
        Args:
            training_job_id: Training job ID
            model_path: Path to trained model
            dataset_name: Name of dataset used
            classes: List of classes
            metrics: Training metrics
            
        Returns:
            Model ID
        """
        
        model_id = training_job_id  # Use job ID as model ID
        
        # Copy model to registry
        dest_path = self._copy_candidate(model_path, model_id)
        
        # Save metadata
        model_info = {
            "model_id": model_id,
            "name": f"{dataset_name}_model",
            "dataset_name": dataset_name,
            "dataset_id": dataset_id,
            "classes": classes,
            "num_classes": len(classes),
            "metrics": metrics,
            "created_at": datetime.now().isoformat(),
            "size_mb": dest_path.stat().st_size / (1024 * 1024),
            "path": str(dest_path)
        }
        
        self._record(model_info)
        return model_id
    
    
    async def list_models(self) -> List[Dict]:
        """List all models in registry"""
        
        return list(self.models.values())
    
    
    async def get_model(self, model_id: str) -> Optional[Dict]:
        """Get model information"""
        
        return self.models.get(model_id)
    
    
    async def get_model_path(self, model_id: str) -> Optional[Path]:
        """Get path to model file"""
        
        if model_id not in self.models:
            return None
        
        model_path = Path(self.models[model_id]['path'])
        
        if not model_path.exists():
            return None
        
        return model_path
    
    
    async def delete_model(self, model_id: str) -> bool:
        """Delete model from registry"""
        
        if model_id not in self.models:
            return False
        
        model_path = Path(self.models[model_id]["path"])
        if model_path.resolve().parent != self.candidates.resolve() or (self.models_dir / (model_id + ".pt")).exists():
            raise ValueError("Global and historical checkpoints are protected")
        with self.lock:
            del self.models[model_id]
            self._save_registry()
            model_path.unlink(missing_ok=True)
        return True

    async def load_models(self):
        """Load models from registry file"""
        
        if not self.registry_file.exists():
            return
        
        try:
            with open(self.registry_file, 'r') as f:
                self.models = json.load(f)
            
            # Verify model files exist
            missing = []
            for model_id, model_info in self.models.items():
                model_path = Path(model_info['path'])
                if not model_path.exists():
                    missing.append(model_id)
            
            # Missing mounts are not evidence of deletion. Leave the index intact.
            for model_id in missing:
                print(f"Unavailable checkpoint {model_id}")
        except (OSError, ValueError) as error:
            raise RuntimeError("Cannot read registry") from error

    def _copy_candidate(self, source, model_id):
        destination = self.candidates / (model_id + ".pt")
        with self.lock:
            if destination.exists():
                if sha256(source) == sha256(destination):
                    return destination
                raise ValueError("Refusing to replace a checkpoint")
            staged = destination.with_suffix(".tmp")
            try:
                shutil.copyfile(source, staged)
                os.link(staged, destination)
            finally:
                staged.unlink(missing_ok=True)
        return destination

    def _record(self, model):
        with self.lock:
            model["sha256"] = sha256(model["path"])
            self.models[model["model_id"]] = model
            self._save_registry()

    def _save_registry(self):
        """Commit metadata atomically. Unapproved candidates remain outside /app/models."""
        with self.lock:
            temp = self.registry_file.with_suffix(".tmp")
            temp.write_text(json.dumps(self.models, indent=2, allow_nan=False), encoding="utf-8")
            temp.replace(self.registry_file)

    def checkpoints(self, dataset_id, classes):
        """Use the best same-dataset fit and trusted legacy global detectors."""
        from training_deployment import current_default

        with self.lock:
            ranked = sorted(self.models.values(),
                            key=lambda m: m.get("metrics", {}).get("mAP50-95", -1),
                            reverse=True)
        preferred = []
        legacy = []
        for record in ranked:
            if record["classes"] != classes:
                continue
            path = Path(record["path"])
            if not path.is_file():
                continue
            if record.get("sha256") and sha256(path) != record["sha256"]:
                raise ValueError("Registry checkpoint checksum mismatch")
            if record.get("dataset_id") == dataset_id:
                preferred.append(path)
            elif path.resolve().parent == self.models_dir.resolve():
                legacy.append(path)
        if os.getenv("DATABASE_URL"):
            active = current_default()
            if active["deployed"] and active["deployed_model"]["classes"] == classes:
                path = Path(active["deployment_path"])
                if (path.resolve().parent != self.models_dir.resolve() or path.is_symlink()
                        or path.suffix.lower() != ".pt"):
                    raise ValueError("Active checkpoint must be local to the model directory")
                preferred.insert(0, path)
        return list(dict.fromkeys(preferred + legacy + [self.models_dir / "best.pt"]))

    async def get_best_model(self, metric: str = 'mAP50') -> Optional[Dict]:
        """Get best model by metric"""
        
        if not self.models:
            return None
        
        best_model = max(
            self.models.values(),
            key=lambda m: m['metrics'].get(metric, 0)
        )
        
        return best_model
    
    
    async def export_model_info(self, model_id: str) -> Dict:
        """Export model information for deployment"""
        
        if model_id not in self.models:
            return {}
        
        model_info = self.models[model_id]
        
        return {
            "model_id": model_id,
            "classes": model_info['classes'],
            "num_classes": model_info['num_classes'],
            "metrics": model_info['metrics'],
            "download_url": f"/api/models/{model_id}/download",
            "deployment_command": f"curl -O https://train.mepdetect.com/api/models/{model_id}/download"
        }
    
    
    async def upload_model(
        self,
        model_file: Path,
        name: str,
        classes: List[str],
        description: str = "",
        model_type: str = "yolo11"
    ) -> str:
        """
        Upload pre-trained model to registry
        
        Args:
            model_file: Path to uploaded .pt file
            name: Model name
            classes: List of class names
            description: Optional description
            model_type: Type of model (yolo11, yolo8, etc.)
            
        Returns:
            Model ID
        """
        
        import uuid
        
        # Validate model file
        validation = await self.validate_model_file(model_file)
        if not validation['valid']:
            raise ValueError(f"Invalid model file: {validation['error']}")
        
        # Generate model ID
        model_id = str(uuid.uuid4())
        
        # Copy model to registry
        if validation["model_info"]["classes"] != classes:
            raise ValueError("Declared classes must match the detector in canonical order")
        dest_path = self._copy_candidate(model_file, model_id)
        metrics = {}  # Uploaded checkpoints have no measured evaluation yet.

        # Add model info from validation
        if 'model_info' in validation:
            model_type = validation['model_info'].get('model_type', model_type)
        
        # Save metadata
        model_info = {
            "model_id": model_id,
            "name": name,
            "description": description,
            "dataset_name": "uploaded",
            "classes": classes,
            "num_classes": len(classes),
            "metrics": metrics,
            "created_at": datetime.now().isoformat(),
            "size_mb": dest_path.stat().st_size / (1024 * 1024),
            "path": str(dest_path),
            "source": "upload",
            "model_type": model_type
        }
        
        self._record(model_info)
        return model_id
    
    
    async def validate_model_file(self, model_path: Path) -> Dict:
        """
        Validate that file is a valid YOLO model
        
        Args:
            model_path: Path to model file
            
        Returns:
            Validation result dict
        """
        
        result = {
            "valid": False,
            "error": None,
            "model_info": {}
        }
        
        # Check file exists
        if not model_path.exists():
            result['error'] = "File not found"
            return result
        
        # Check file extension
        if model_path.suffix.lower() != '.pt':
            result['error'] = "File must be a .pt file"
            return result
        
        # Check file size (not empty, not too large)
        size_mb = model_path.stat().st_size / (1024 * 1024)
        
        if size_mb == 0:
            result['error'] = "File is empty"
            return result
        
        if size_mb > 500:  # 500MB limit
            result['error'] = f"File too large: {size_mb:.1f} MB (max 500 MB)"
            return result
        
        # YOLO checkpoints contain pickled objects. An API key alone cannot
        # authorize deserializing arbitrary uploads on the training worker.
        trusted = {value.strip().lower() for value in
                   os.getenv("TRAINING_TRUSTED_UPLOAD_SHA256", "").split(",")}
        if sha256(model_path) not in trusted:
            result["error"] = "Checkpoint hash is not in TRAINING_TRUSTED_UPLOAD_SHA256"
            return result
        from training_engine import YOLO
        model = YOLO(str(model_path))
        if model.task != "detect":
            result["error"] = "Expected a detection checkpoint"
            return result
        result["model_info"]["classes"] = [model.names[i] for i in range(len(model.names))]
        result["valid"] = True
        return result

    async def update_model_info(
        self,
        model_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        classes: Optional[List[str]] = None
    ) -> bool:
        """
        Update model metadata
        
        Args:
            model_id: Model ID
            name: New name (optional)
            description: New description (optional)
            classes: New classes list (optional)
            
        Returns:
            Success boolean
        """
        
        if model_id not in self.models:
            return False
        
        if classes and classes != self.models[model_id]["classes"]:
            raise ValueError("Canonical class IDs are immutable")

        # Update fields
        if name:
            self.models[model_id]['name'] = name
        
        if description:
            self.models[model_id]['description'] = description
        
        # Save registry
        self._save_registry()
        
        print(f"✏️  Updated model: {model_id}")
        
        return True
