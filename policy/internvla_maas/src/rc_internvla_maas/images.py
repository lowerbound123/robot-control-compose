"""MaaS wire images: aspect-preserving RGB resize with centered black padding."""
import numpy as np
from PIL import Image

IMAGE_SIZE = 224


def resize_rgb(frame, size=(IMAGE_SIZE, IMAGE_SIZE)):
    """Letterbox validated RGB uint8 input without modifying the source frame."""
    height, width = frame.shape[:2]
    target_height, target_width = size
    if (height, width) == (target_height, target_width):
        return frame
    scale = min(target_height / height, target_width / width)
    # Pillow's generic contain/pad may round a very thin image down to zero.
    resized_width = max(1, round(width * scale))
    resized_height = max(1, round(height * scale))
    resized = Image.fromarray(frame).resize(
        (resized_width, resized_height), resample=Image.Resampling.BILINEAR)
    result = np.zeros((target_height, target_width, 3), dtype=np.uint8)
    top = (target_height - resized_height) // 2
    left = (target_width - resized_width) // 2
    result[top:top + resized_height, left:left + resized_width] = np.asarray(resized)
    return result
