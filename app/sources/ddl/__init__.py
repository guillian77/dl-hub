"""Parseurs DDL français.

Chaque site retenu vit dans son propre module et expose une sous-classe de
:class:`DdlSource`. Un parseur en échec est isolé par :class:`BaseSource`.
"""

from app.sources.ddl.annuaire_telechargement import AnnuaireTelechargementSource
from app.sources.ddl.extreme_down import ExtremeDownSource
from app.sources.ddl.wawacity import WawacitySource
from app.sources.ddl.zone_annuaire import ZoneAnnuaireSource
from app.sources.ddl.zone_telechargement import ZoneTelechargementSource

DDL_SOURCES = (
    ZoneTelechargementSource,
    ExtremeDownSource,
    AnnuaireTelechargementSource,
    WawacitySource,
    ZoneAnnuaireSource,
)

__all__ = [
    "AnnuaireTelechargementSource",
    "DDL_SOURCES",
    "ExtremeDownSource",
    "WawacitySource",
    "ZoneAnnuaireSource",
    "ZoneTelechargementSource",
]
