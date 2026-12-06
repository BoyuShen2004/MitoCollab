"""Single-plane inference with the μSAM ViT-B EM organelles checkpoint."""
from collections import OrderedDict
from pathlib import Path
import threading

import numpy as np


class MicroSamImageModel:
    def __init__(self, checkpoint, device):
        import torch
        from segment_anything import sam_model_registry

        if not checkpoint or not Path(checkpoint).is_file():
            raise RuntimeError("Set MITO_MICROSAM_CHECKPOINT to the ViT-B EM organelles weights")
        if not torch.cuda.is_available():
            raise RuntimeError("μSAM requires a CUDA device in this deployment")
        self.model = sam_model_registry["vit_b"]()
        self.model.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True))
        self.model.eval().to(device)
        self._lock = threading.RLock()
        # Predictors share weights, but own the geometry and embedding of one ROI.
        # Separate in-memory cache: SAM 2 embeddings are incompatible.
        self._planes = OrderedDict()

    def _plane(self, image, key):
        from segment_anything import SamPredictor

        if key is not None and key in self._planes:
            self._planes.move_to_end(key)
            return self._planes[key]
        predictor = SamPredictor(self.model)
        rgb = np.repeat(image[..., None], 3, axis=-1) if image.ndim == 2 else image
        predictor.set_image(np.ascontiguousarray(rgb))
        if key is not None:
            self._planes[key] = predictor
            if len(self._planes) > 8:
                self._planes.popitem(last=False)
        return predictor

    def predict_single_frame(self, image, *, points=None, point_labels=None,
                             box=None, cache_key=None, candidates=False):
        with self._lock:
            predictor = self._plane(image, cache_key)
            masks, scores, _ = predictor.predict(
                point_coords=None if points is None else np.asarray(points, dtype=np.float32),
                point_labels=None if point_labels is None else np.asarray(point_labels, dtype=np.int32),
                box=None if box is None else np.asarray(box, dtype=np.float32),
                multimask_output=candidates,
            )
        return (masks, scores) if candidates else masks[0]

    def is_slice_warm(self, key):
        with self._lock:
            return key in self._planes

    def warm_slice(self, image, *, cache_key):
        if self._lock.acquire(blocking=False):
            try:
                self._plane(image, cache_key)
            finally:
                self._lock.release()
