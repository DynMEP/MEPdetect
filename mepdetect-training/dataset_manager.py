"""
Dataset Manager
Handles dataset creation, upload, and management
"""

import asyncio
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import List, Dict
import shutil
import os
import hashlib
import dataset_integrity as integrity
from fastapi import UploadFile
from PIL import Image
import json
from datetime import datetime


class DatasetManager:
    """Manage training datasets"""
    
    def __init__(self):
        """Initialize dataset manager"""
        self.datasets_dir = Path(os.getenv("DATASETS_DIR", "/app/datasets"))
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
    
    
    async def create_dataset(
        self,
        dataset_id: str,
        name: str,
        classes: List[str],
        description: str = ""
    ) -> Path:
        """
        Create dataset directory structure
        
        Args:
            dataset_id: Dataset identifier
            name: Dataset name
            classes: List of class names
            description: Dataset description
            
        Returns:
            Path to dataset directory
        """
        
        if not classes or any(not c.strip() for c in classes) or len(set(classes)) != len(classes):
            raise ValueError("Class names must be unique and nonempty")
        dataset_path = self.datasets_dir / dataset_id
        
        # Create directory structure
        for split in ['train', 'val', 'test']:
            (dataset_path / 'images' / split).mkdir(parents=True, exist_ok=True)
            (dataset_path / 'labels' / split).mkdir(parents=True, exist_ok=True)
        
        # Save classes
        with open(dataset_path / "classes.txt", "w", encoding="utf-8") as f:
            f.write('\n'.join(classes))
        
        # Save metadata
        metadata = {
            "dataset_id": dataset_id,
            "name": name,
            "description": description,
            "classes": classes,
            "created_at": datetime.now().isoformat()
        }
        
        with open(dataset_path / "metadata.json", 'w') as f:
            json.dump(metadata, f, indent=2)
        
        print(f"📁 Created dataset: {name} ({dataset_id})")
        print(f"📂 Classes: {', '.join(classes)}")
        
        return dataset_path
    
    
    async def upload_images(
        self,
        dataset_id: str,
        files: List[UploadFile],
        split: str
    ) -> List[str]:
        """
        Upload images to dataset
        
        Args:
            dataset_id: Dataset identifier
            files: Image files to upload
            split: Dataset split (train, val, test)
            
        Returns:
            List of uploaded filenames
        """
        
        dataset_path = self.datasets_dir / dataset_id
        if split not in integrity.SPLITS:
            raise ValueError("Invalid split")
        images_dir = dataset_path / 'images' / split
        
        uploaded = []
        
        for file in files:
            if Path(file.filename).name != file.filename or any(c in file.filename for c in "/\\:"):
                raise ValueError("Invalid upload filename")
            # Validate image
            if Path(file.filename).suffix.lower() not in integrity.EXTENSIONS:
                raise ValueError("Expected JPG, JPEG or PNG")
            try:
                image = Image.open(file.file)
                image.verify()
            except Exception as e:
                print(f"⚠️  Invalid image: {file.filename} - {e}")
                continue
            
            # Save image
            file_path = images_dir / file.filename
            
            with open(file_path, 'wb') as f:
                file.file.seek(0)  # Reset file pointer after verify
                shutil.copyfileobj(file.file, f)
            
            uploaded.append(file.filename)
        
        print(f"📸 Uploaded {len(uploaded)} images to {split} split")
        
        return uploaded
    
    
    async def upload_labels(
        self,
        dataset_id: str,
        files: List[UploadFile],
        split: str
    ) -> List[str]:
        """
        Upload YOLO format labels
        
        Args:
            dataset_id: Dataset identifier
            files: Label files to upload
            split: Dataset split (train, val, test)
            
        Returns:
            List of uploaded filenames
        """
        
        dataset_path = self.datasets_dir / dataset_id
        if split not in integrity.SPLITS:
            raise ValueError("Invalid split")
        labels_dir = dataset_path / 'labels' / split
        
        uploaded = []
        
        for file in files:
            if Path(file.filename).name != file.filename or any(c in file.filename for c in "/\\:"):
                raise ValueError("Invalid upload filename")
            # Validate .txt extension
            if not file.filename.endswith('.txt'):
                print(f"⚠️  Not a .txt file: {file.filename}")
                continue
            
            # Save label
            file_path = labels_dir / file.filename
            
            with open(file_path, 'wb') as f:
                shutil.copyfileobj(file.file, f)
            
            uploaded.append(file.filename)
        
        print(f"🏷️  Uploaded {len(uploaded)} labels to {split} split")
        
        return uploaded
    
    
    async def get_statistics(self, dataset_id: str) -> Dict:
        """
        Get dataset statistics
        
        Args:
            dataset_id: Dataset identifier
            
        Returns:
            Dataset statistics
        """
        
        dataset_path = self.datasets_dir / dataset_id
        
        stats = {
            "splits": {}
        }
        
        for split in ['train', 'val', 'test']:
            images_dir = dataset_path / 'images' / split
            labels_dir = dataset_path / 'labels' / split
            
            image_count = len(integrity.images(dataset_path, split))
            label_count = len(list(labels_dir.glob('*.txt'))) if labels_dir.exists() else 0
            
            stats['splits'][split] = {
                "images": image_count,
                "labels": label_count,
                "labeled_ratio": label_count / image_count if image_count > 0 else 0
            }
        
        # Total counts
        stats['total_images'] = sum(s['images'] for s in stats['splits'].values())
        stats['total_labels'] = sum(s['labels'] for s in stats['splits'].values())
        
        # Check if ready for training
        train_images = stats['splits']['train']['images']
        train_labels = stats['splits']['train']['labels']
        val_images = stats['splits']['val']['images']
        
        stats['ready_for_training'] = (
            train_images > 0 and
            train_labels > 0 and (dataset_path / "source_groups.json").exists() and
            val_images > 0 and
            all((dataset_path / "labels" / split / (image.stem + ".txt")).exists()
                for split in ("train", "val") for image in integrity.images(dataset_path, split))
        )
        
        return stats
    
    
    async def load_datasets(self, datasets_dict: Dict):
        """
        Load existing datasets from disk
        
        Args:
            datasets_dict: Dictionary to populate with datasets
        """
        
        for dataset_dir in self.datasets_dir.iterdir():
            if not dataset_dir.is_dir():
                continue
            
            metadata_file = dataset_dir / "metadata.json"
            
            if not metadata_file.exists():
                continue
            
            try:
                with open(metadata_file, 'r') as f:
                    metadata = json.load(f)
                
                dataset_id = metadata['dataset_id']
                if dataset_dir.name != dataset_id or dataset_dir.is_symlink():
                    raise ValueError("Dataset directory does not match metadata")
                
                # Get image count
                image_count = 0
                for split in ['train', 'val', 'test']:
                    images_dir = dataset_dir / 'images' / split
                    if images_dir.exists():
                        image_count += len(list(images_dir.glob('*')))
                
                # Determine status
                stats = await self.get_statistics(dataset_id)
                
                if stats['total_images'] == 0:
                    status = 'empty'
                elif stats['total_labels'] == 0:
                    status = 'has_images'
                else:
                    status = 'labeled'
                
                datasets_dict[dataset_id] = {
                    "dataset_id": dataset_id,
                    "name": metadata['name'],
                    "description": metadata.get('description', ''),
                    "classes": metadata['classes'],
                    "created_at": metadata['created_at'],
                    "path": str(dataset_dir),
                    "image_count": image_count,
                    "status": status
                }
                
            except Exception as e:
                print(f"⚠️  Error loading dataset {dataset_dir.name}: {e}")
    
    
    async def auto_split_dataset(self, dataset_id: str, train_ratio: float = 0.7, val_ratio: float = 0.2):
        """
        Automatically split dataset into train/val/test
        
        Args:
            dataset_id: Dataset identifier
            train_ratio: Ratio for training set (default 0.7)
            val_ratio: Ratio for validation set (default 0.2)
        """
        
        integrity.grouped_split(self.datasets_dir / dataset_id, train_ratio, val_ratio)

    async def upload_and_extract_zip(
        self,
        dataset_id: str,
        zip_file: Path,
        auto_split: bool = False
    ) -> Dict:
        """
        Upload and extract ZIP dataset
        
        Args:
            dataset_id: Dataset identifier
            zip_file: Path to ZIP file
            auto_split: Auto-split if flat structure
            
        Returns:
            Extraction results with validation info
        """
        
        import zipfile
        
        dataset_path = self.datasets_dir / dataset_id
        temp_extract = dataset_path / "temp_extract"
        temp_extract.mkdir(parents=True, exist_ok=True)
        
        print(f"📦 Extracting ZIP: {zip_file.name}")
        
        try:
            # Extract ZIP
            with zipfile.ZipFile(zip_file, 'r') as zip_ref:
                entries = zip_ref.infolist()
                if len(entries) > 300000 or sum(e.file_size for e in entries) > int(os.getenv("ZIP_MAX_BYTES", str(4 * 1024**3))):
                    raise ValueError("ZIP exceeds the configured extraction budget")
                for entry in entries:
                    name = entry.filename.replace("\\", "/")
                    if name.startswith("/") or ":" in name or ".." in name.split("/"):
                        raise ValueError("Invalid path in ZIP")
                zip_ref.extractall(temp_extract)
            
            # Detect structure
            structure = await self._detect_dataset_structure(temp_extract)
            
            source_root = structure.get("root") or structure["images_dir"].parent
            groups = source_root / "source_groups.json"
            if groups.exists():
                shutil.copyfile(groups, dataset_path / "source_groups.json")
            requested_classes = integrity.read_classes(dataset_path)
            integrity.check_archive_taxonomy(source_root, requested_classes)
            if structure['type'] == 'split':
                # Already has train/val/test structure (images/train, labels/train)
                print(f"✅ Processing standard split structure")
                await self._organize_split_dataset(temp_extract, dataset_path, structure)
            
            elif structure['type'] == 'roboflow_split':
                # Roboflow structure (train/images, train/labels, valid/images, valid/labels)
                print(f"✅ Processing Roboflow split structure")
                await self._organize_roboflow_dataset(temp_extract, dataset_path, structure)
            
            elif structure['type'] == 'flat':
                # Flat structure - needs splitting
                print(f"✅ Processing flat structure")
                
                if auto_split:
                    await self._organize_flat_dataset(temp_extract, dataset_path, structure)
                    await self.auto_split_dataset(dataset_id)
                else:
                    # Put all in train, user can split later
                    await self._organize_flat_dataset(temp_extract, dataset_path, structure, split=False)
            
            else:
                raise ValueError(f"Unknown dataset structure: {structure['type']}")
            
            # Cleanup temp
            shutil.rmtree(temp_extract)
            
            if requested_classes != integrity.read_classes(dataset_path):
                raise ValueError("Imported class order differs from the declared canonical taxonomy")
            # Validate
            validation = await self.validate_dataset(dataset_id)
            
            return {
                "status": "success",
                "structure": structure['type'],
                "validation": validation
            }
        
        except Exception as e:
            # Cleanup on error
            if temp_extract.exists():
                shutil.rmtree(temp_extract)
            raise ValueError(f"Failed to extract ZIP: {str(e)}") from e
    
    
    async def _detect_dataset_structure(self, extract_path: Path) -> Dict:
        """Detect if dataset has split structure or flat structure"""
        
        print(f"🔍 Detecting structure in: {extract_path}")
        
        # List contents for debugging
        contents = list(extract_path.iterdir())
        print(f"📂 Found {len(contents)} items: {[x.name for x in contents[:10]]}")
        
        # Check if there's a single nested directory (common in Roboflow exports)
        if len(contents) == 1 and contents[0].is_dir():
            print(f"📁 Found nested directory: {contents[0].name}")
            extract_path = contents[0]
            contents = list(extract_path.iterdir())
            print(f"📂 Inside nested dir: {[x.name for x in contents[:10]]}")
        
        # STRUCTURE 1: Standard split (images/train, labels/train)
        has_images_dir = (extract_path / "images").exists()
        has_labels_dir = (extract_path / "labels").exists()
        
        if has_images_dir and has_labels_dir:
            print("✅ Found images/ and labels/ directories")
            # Check for train/val subdirs
            has_train = (extract_path / "images" / "train").exists()
            has_val = (extract_path / "images" / "val").exists()
            
            if has_train or has_val:
                print("✅ Detected standard split structure (images/train)")
                return {
                    "type": "split",
                    "images_dir": extract_path / "images",
                    "labels_dir": extract_path / "labels",
                    "format": "standard"
                }
        
        # STRUCTURE 2: Roboflow split (train/images, train/labels, valid/images, valid/labels)
        has_train_dir = (extract_path / "train").exists()
        has_valid_dir = (extract_path / "valid").exists() or (extract_path / "val").exists()
        
        if has_train_dir:
            train_images = (extract_path / "train" / "images").exists()
            train_labels = (extract_path / "train" / "labels").exists()
            
            if train_images and train_labels:
                print("✅ Detected Roboflow split structure (train/images)")
                return {
                    "type": "roboflow_split",
                    "root": extract_path,
                    "has_valid": has_valid_dir,
                    "format": "roboflow"
                }
        
        # STRUCTURE 3: Flat structure (images and labels in same dir or root)
        image_files = [p for p in contents if p.is_file() and p.suffix.lower() in integrity.EXTENSIONS]
        label_files = list(extract_path.glob("*.txt"))
        
        if len(image_files) > 0:
            print(f"✅ Detected flat structure ({len(image_files)} images in root)")
            return {
                "type": "flat",
                "root": extract_path,
                "image_count": len(image_files),
                "label_count": len([f for f in label_files if f.stem != "classes"]),
                "format": "flat"
            }
        
        # STRUCTURE 4: Check subdirectories for flat structure
        for subdir in extract_path.iterdir():
            if subdir.is_dir():
                images = [p for p in subdir.iterdir() if p.is_file() and p.suffix.lower() in integrity.EXTENSIONS]
                if len(images) > 0:
                    print(f"✅ Detected flat structure in subdirectory: {subdir.name}")
                    return {
                        "type": "flat",
                        "root": subdir,
                        "image_count": len(images),
                        "format": "flat_subdir"
                    }
        
        # If we get here, structure not recognized
        print(f"❌ Could not detect structure. Contents: {[x.name for x in contents]}")
        raise ValueError("Could not detect dataset structure")
    
    
    async def _organize_split_dataset(
        self,
        source: Path,
        dest: Path,
        structure: Dict
    ):
        """Organize dataset that already has train/val/test splits"""
        
        images_src = structure['images_dir']
        labels_src = structure['labels_dir']
        
        for split in ['train', 'val', 'test']:
            # Copy images
            src_images = images_src / split
            if src_images.exists():
                dest_images = dest / 'images' / split
                dest_images.mkdir(parents=True, exist_ok=True)
                
                for img in src_images.glob('*'):
                    if img.suffix.lower() in ['.jpg', '.jpeg', '.png']:
                        shutil.copy2(img, dest_images / img.name)
            
            # Copy labels
            src_labels = labels_src / split
            if src_labels.exists():
                dest_labels = dest / 'labels' / split
                dest_labels.mkdir(parents=True, exist_ok=True)
                
                for label in src_labels.glob('*.txt'):
                    shutil.copy2(label, dest_labels / label.name)
        
        # Copy classes.txt if exists
        for loc in [images_src.parent, images_src, labels_src]:
            classes_file = loc / "classes.txt"
            if classes_file.exists():
                shutil.copy2(classes_file, dest / "classes.txt")
                break
        
        print(f"✅ Organized split dataset")
    

    
    async def _organize_roboflow_dataset(
        self,
        source: Path,
        dest: Path,
        structure: Dict
    ):
        """Organize Roboflow-style dataset (train/images, train/labels format)"""
        
        root = structure['root']
        
        # Roboflow structure: train/images, train/labels, valid/images, valid/labels
        # Convert to: images/train, labels/train, images/val, labels/val
        
        # Map Roboflow splits to standard splits
        split_mapping = {
            'train': 'train',
            'valid': 'val',
            'val': 'val',
            'test': 'test'
        }
        
        for robo_split in ['train', 'valid', 'val', 'test']:
            src_dir = root / robo_split
            
            if not src_dir.exists():
                continue
            
            std_split = split_mapping.get(robo_split, robo_split)
            
            # Copy images
            src_images = src_dir / "images"
            if src_images.exists():
                dest_images = dest / 'images' / std_split
                dest_images.mkdir(parents=True, exist_ok=True)
                
                for img in src_images.glob('*'):
                    if img.suffix.lower() in ['.jpg', '.jpeg', '.png']:
                        shutil.copy2(img, dest_images / img.name)
                        print(f"📸 Copied {img.name} to images/{std_split}/")
            
            # Copy labels
            src_labels = src_dir / "labels"
            if src_labels.exists():
                dest_labels = dest / 'labels' / std_split
                dest_labels.mkdir(parents=True, exist_ok=True)
                
                for label in src_labels.glob('*.txt'):
                    shutil.copy2(label, dest_labels / label.name)
        
        # Copy README if exists
        readme = root / "README.roboflow.txt"
        if readme.exists():
            shutil.copy2(readme, dest / "README.roboflow.txt")
        
        print(f"✅ Organized Roboflow dataset")

    
    async def _organize_flat_dataset(
        self,
        source: Path,
        dest: Path,
        structure: Dict,
        split: bool = True
    ):
        """Organize flat dataset (all files in one directory)"""
        
        root = structure['root']
        target_split = 'train' if not split else 'train'
        
        # Create directories
        dest_images = dest / 'images' / target_split
        dest_labels = dest / 'labels' / target_split
        dest_images.mkdir(parents=True, exist_ok=True)
        dest_labels.mkdir(parents=True, exist_ok=True)
        
        # Copy images and labels
        image_exts = ['.jpg', '.jpeg', '.png']
        
        for img in root.iterdir():
            if img.suffix.lower() in image_exts:
                # Copy image
                shutil.copy2(img, dest_images / img.name)
                
                # Copy corresponding label if exists
                label_file = root / f"{img.stem}.txt"
                if label_file.exists():
                    shutil.copy2(label_file, dest_labels / label_file.name)
        
        # Copy classes.txt
        classes_file = root / "classes.txt"
        if classes_file.exists():
            shutil.copy2(classes_file, dest / "classes.txt")
        
        print(f"✅ Organized flat dataset to {target_split}")
    
    
    async def set_groups(self, dataset_id: str, groups: Dict[str, str]):
        base = self.datasets_dir / dataset_id
        integrity.check_groups(base, groups)
        path = base / "source_groups.json"
        original = integrity.read_groups(base) if path.is_file() else {}
        if any(groups.get(k) != v for k, v in original.items()):
            raise ValueError("Cannot reassign a registered drawing family")
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps(groups), encoding="utf-8")
        staged.replace(path)

    async def validate_dataset(self, dataset_id: str) -> Dict:
        return await asyncio.to_thread(self._validate, dataset_id)

    def _validate(self, dataset_id: str) -> Dict:
        """Validate every image and label, binding queued runs to their exact content."""
        base = self.datasets_dir / dataset_id
        errors, warnings, stats = [], [], {}
        try:
            classes = integrity.read_classes(base)
            stats.update(classes=classes, num_classes=len(classes))
            metadata = json.loads((base / "metadata.json").read_text(encoding="utf-8"))
            if metadata["classes"] != classes:
                raise ValueError("Class IDs disagree with dataset metadata")
            groups = integrity.read_groups(base)
            integrity.check_groups(base, groups)
            snapshot = hashlib.sha256(json.dumps([classes, groups], sort_keys=True).encode())
            seen = {}
            for split in integrity.SPLITS:
                imgs = integrity.images(base, split)
                if split in {"train", "val"} and not imgs:
                    errors.append("Missing images for " + split)
                count = 0
                stems = set()
                for img in imgs:
                    if img.stem.casefold() in stems:
                        errors.append(f"Ambiguous label stem: {img.name}")
                    stems.add(img.stem.casefold())
                    with Image.open(img) as sample:
                        sample.verify()
                    digest = hashlib.sha256(img.read_bytes()).digest()
                    if digest in seen:
                        errors.append(f"Duplicate image in {seen[digest]} and {split}: {img.name}")
                    seen[digest] = split
                    label = base / "labels" / split / (img.stem + ".txt")
                    try:
                        integrity.labels(label, len(classes))
                        snapshot.update(json.dumps([split, img.name]).encode())
                        snapshot.update(digest)
                        snapshot.update(hashlib.sha256(label.read_bytes()).digest())
                        count += 1
                    except (ValueError, OSError) as error:
                        errors.append(str(error))
                stats[f"{split}_images"] = len(imgs)
                stats[f"{split}_labels"] = count
                if any(p.stem.casefold() not in stems for p in (base / "labels" / split).glob("*.txt")):
                    errors.append(f"Orphan labels in {split}")
            stats["digest"] = snapshot.hexdigest()
        except (OSError, ValueError, SyntaxError, KeyError, Image.DecompressionBombError) as error:
            errors.append(str(error))
        return {"valid": not errors, "errors": errors, "warnings": warnings, "stats": stats}

    @contextmanager
    def training_view(self, dataset_id, training_dir, should_stop):
        """Keep generated YOLO caches and JPEG repairs out of operator datasets."""
        from training_engine import TrainingStopped
        base = self.datasets_dir / dataset_id
        budget = min(int(os.getenv("AUTOLEARN_RUN_BYTES", str(4 * 1024**3))),
                     shutil.disk_usage(training_dir).free - 128 * 1024**2)
        with TemporaryDirectory(dir=training_dir, prefix="inputs-") as tmp:
            view = Path(tmp)
            shutil.copyfile(base / "classes.txt", view / "classes.txt")
            for split in ("train", "val"):
                for part in ("images", "labels"):
                    (view / part / split).mkdir(parents=True)
                for index, img in enumerate(integrity.images(base, split)):
                    if index % 128 == 0 and should_stop():
                        raise TrainingStopped()
                    label = base / "labels" / split / (img.stem + ".txt")
                    budget -= img.stat().st_size + label.stat().st_size
                    if budget < 0:
                        raise ValueError("Run byte budget exceeded")
                    for src in (img, label):
                        shutil.copyfile(src, view / src.relative_to(base))
            yield view

    async def merge_datasets(self, source_id, target_id):
        count = integrity.merge(self.datasets_dir / source_id, self.datasets_dir / target_id)
        return {"status": "success", "merged_images": count, "source": source_id, "target": target_id}
