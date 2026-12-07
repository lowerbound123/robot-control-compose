"""History-only slot interface used by the RC image adapter."""
from dataclasses import dataclass
from enum import Enum
from lerobot.policies.sagevla_a2.tokenization_sagevla_a2 import CTX_TOKEN_START, CTX_TOKEN_END
from lerobot.policies.sagevla_a2.transform_sagevla_a2 import parse_language_segment

CTX_VIDEO_TOKEN_END = CTX_TOKEN_END


class ContextSource(str, Enum):
    HIST = "hist"


@dataclass(frozen=True)
class ContextSlot:
    images: tuple
    source: ContextSource
    frame_index: int

    @property
    def image(self):
        return self.images[0]
