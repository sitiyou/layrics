from ._ass import (
    DEFAULT_PRIMARY,
    DEFAULT_SECONDARY,
    AssDialogueLine,
    AssHeader,
    AssStyle,
    build_ass,
)
from ._base import DefaultProvider
from ._gallery import GradientOutlineProvider
from ._protocol import (
    AssProvider,
    AssTrigger,
    Lyrics,
    match_provider,
    register_ass_provider,
)
from ._style import BottomStyle

register_ass_provider(GradientOutlineProvider)
register_ass_provider(DefaultProvider)

__all__ = [
    "DEFAULT_PRIMARY",
    "DEFAULT_SECONDARY",
    "AssDialogueLine",
    "AssHeader",
    "AssProvider",
    "AssStyle",
    "AssTrigger",
    "BottomStyle",
    "DefaultProvider",
    "GradientOutlineProvider",
    "Lyrics",
    "build_ass",
    "match_provider",
    "register_ass_provider",
]
