import math
import torch
import torch.nn.functional as F


def make_bool_mask(*dims: int) -> torch.BoolTensor:
    """Make a boolean mask for the given dimensions.

    Example:
        _make_bool_mask(2, -2, 2) == (True, True, False, False, True, True)
        _make_bool_mask(2, 0, 2) == (True, True, True, True)

    Args:
        dims: The dimensions to make the mask for.

    Returns:
        A tensor of booleans.
    """
    lens = [abs(d) for d in dims]
    flags = [d > 0 for d in dims]
    parts = [torch.full((l,), f, dtype=torch.bool) for l, f in zip(lens, flags)]
    return torch.cat(parts) if parts else torch.empty(0, dtype=torch.bool)


def resize_with_pad(
    image: torch.Tensor,
    target_h: int,
    target_w: int,
    mode: str = "bilinear",
) -> torch.Tensor:
    """
    Resize a tensor to target size while keeping aspect ratio.
    Supports both [3, H, W] and [B, 3, H, W] inputs.
    Vectorized over the batch dimension (no Python loop).

    Args:
        image: torch.Tensor, shape [3, H, W] or [B, 3, H, W], values in [0, 1].
        target_h: target height.
        target_w: target width.
        mode: interpolation mode ('bilinear', 'nearest', etc.).
    Returns:
        torch.Tensor of shape [3, target_h, target_w] or [B, 3, target_h, target_w].
    """
    if image.ndim == 3:
        # [3, H, W] -> [1, 3, H, W]
        image = image.unsqueeze(0)
        squeeze_back = True
    elif image.ndim == 4:
        squeeze_back = False
    else:
        raise ValueError(f"Expected tensor of shape [3,H,W] or [B,3,H,W], got {image.shape}")

    B, C, H, W = image.shape

    if H == target_h and W == target_w:
        return image.squeeze(0) if squeeze_back else image

    scale = min(target_h / H, target_w / W)
    new_h, new_w = int(round(H * scale)), int(round(W * scale))

    image_resized = F.interpolate(
        image,
        size=(new_h, new_w),
        mode=mode,
        align_corners=False if mode == "bilinear" else None,
    )  # [B, 3, new_h, new_w]

    pad_top = (target_h - new_h) // 2
    pad_bottom = target_h - new_h - pad_top
    pad_left = (target_w - new_w) // 2
    pad_right = target_w - new_w - pad_left

    image_padded = F.pad(image_resized, (pad_left, pad_right, pad_top, pad_bottom), value=0.0)
    image_padded = image_padded.clamp(0.0, 1.0)

    # sanity check
    assert image_padded.shape[-2:] == (target_h, target_w)

    return image_padded.squeeze(0) if squeeze_back else image_padded
