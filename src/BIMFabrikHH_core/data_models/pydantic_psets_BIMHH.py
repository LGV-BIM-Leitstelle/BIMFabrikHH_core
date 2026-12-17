import datetime
import re
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from ifcfactory import PropertySetTemplate
from pydantic import AliasChoices, BaseModel, Field, SerializationInfo, model_serializer, model_validator


class Pset_Objektinformation(PropertySetTemplate):
    pset_name: ClassVar[str] = "Pset_Objektinformation"
    idebene1: str = Field(validation_alias=AliasChoices("idebene1", "_IDEbene1"), serialization_alias="_IDEbene1")
    idebene2: str = Field(validation_alias=AliasChoices("idebene2", "_IDEbene2"), serialization_alias="_IDEbene2")
    idebene3: str = Field(validation_alias=AliasChoices("idebene3", "_IDEbene3"), serialization_alias="_IDEbene3")


class Pset_Modellinformation(PropertySetTemplate):
    pset_name: ClassVar[str] = "Pset_Modellinformation"
    artfachmodell: str = Field(
        validation_alias=AliasChoices("artfachmodell", "_ArtFachmodell"),
        serialization_alias="_ArtFachmodell",
    )
    artteilmodell: str = Field(
        validation_alias=AliasChoices("artteilmodell", "_ArtTeilmodell"),
        serialization_alias="_ArtTeilmodell",
    )
    auftraggeber: str = Field(
        validation_alias=AliasChoices("auftraggeber", "_Auftraggeber"),
        serialization_alias="_Auftraggeber",
    )
    ersteller: str = Field(
        validation_alias=AliasChoices("ersteller", "_Ersteller"),
        serialization_alias="_Ersteller",
    )
    erstelldatum: datetime.date = Field(
        validation_alias=AliasChoices("erstelldatum", "_Erstelldatum"),
        serialization_alias="_Erstelldatum",
        default_factory=datetime.date.today,
    )

    gemobjektkatalog: str = Field(
        validation_alias=AliasChoices("gemobjektkatalog", "_GemObjektkatalog"),
        serialization_alias="_GemObjektkatalog",
    )
    projektname: str = Field(
        validation_alias=AliasChoices("projektname", "_Projektname"),
        serialization_alias="_Projektname",
    )
    projektnummer: str = Field(
        validation_alias=AliasChoices("projektnummer", "_Projektnummer"),
        serialization_alias="_Projektnummer",
    )


class Pset_Georeferenzierung(PropertySetTemplate):
    pset_name: ClassVar[str] = "Pset_Georeferenzierung"
    hoehenstatus: str = Field(
        validation_alias=AliasChoices("hoehenstatus", "_Hoehenstatus"),
        serialization_alias="_Hoehenstatus",
    )
    hoehensystem: str = Field(
        validation_alias=AliasChoices("hoehensystem", "_Hoehensystem"),
        serialization_alias="_Hoehensystem",
    )
    koordinatensystem: str = Field(
        validation_alias=AliasChoices("koordinatensystem", "_Koordinatensystem"),
        serialization_alias="_Koordinatensystem",
    )
    lagestatus: str = Field(
        validation_alias=AliasChoices("lagestatus", "_Lagestatus"),
        serialization_alias="_Lagestatus",
    )


BIM_HAMBURG_URL = "www.bim.hamburg.de"
BIM_HAMBURG_BEMERKUNG = "Link zur Homepage von BIM.Hamburg"

# Flat property names as sent by the portal or written to the IFC: ``_Hyperlink_001``, ``hyperlink_001``,
# ``_Hyperlink_001_Bemerkung`` and the short component keys ``hyperlink1`` / ``hyperlink1bem``.
_FLAT_HYPERLINK_KEY = re.compile(r"_?hyperlink_?(\d+)(_bemerkung|bem)?", re.IGNORECASE)


class Hyperlink(BaseModel):
    """One link of a ``Pset_Hyperlink``."""

    url: Optional[str] = ""
    bemerkung: Optional[str] = ""


class Pset_Hyperlink(PropertySetTemplate):
    """Any number of links, written as ``_Hyperlink_001``, ``_Hyperlink_001_Bemerkung``, ``_Hyperlink_002``, …

    Build it with :meth:`from_links`; the number of each link is its position in ``links``.
    """

    pset_name: ClassVar[str] = "Pset_Hyperlink"
    links: List[Hyperlink] = Field(
        default_factory=lambda: [Hyperlink(url=BIM_HAMBURG_URL, bemerkung=BIM_HAMBURG_BEMERKUNG)]
    )

    @classmethod
    def from_links(cls, *links: Tuple[Optional[str], Optional[str]]) -> "Pset_Hyperlink":
        """``Pset_Hyperlink.from_links((url, bemerkung), (url, bemerkung), ...)``."""
        return cls(links=[Hyperlink(url=url, bemerkung=bemerkung) for url, bemerkung in links])

    @model_validator(mode="before")
    @classmethod
    def _links_from_flat_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "links" in data:
            return data

        found: Dict[int, Dict[str, Any]] = {}
        for key, value in data.items():
            match = _FLAT_HYPERLINK_KEY.fullmatch(key)
            if match:
                part = "bemerkung" if match.group(2) else "url"
                found.setdefault(int(match.group(1)), {})[part] = value
        if not found:
            return {}

        # Link 1 keeps the BIM.Hamburg default for a part that was not sent.
        links = [
            {"url": BIM_HAMBURG_URL, "bemerkung": BIM_HAMBURG_BEMERKUNG} if number == 1 else {}
            for number in range(1, max(found) + 1)
        ]
        for number, parts in found.items():
            links[number - 1].update(parts)
        return {"links": links}

    @model_serializer(mode="plain")
    def _flat_properties(self, info: SerializationInfo) -> Dict[str, Optional[str]]:
        prefix, remark = ("_Hyperlink_", "_Bemerkung") if info.by_alias else ("hyperlink_", "_bemerkung")
        data: Dict[str, Optional[str]] = {}
        for number, link in enumerate(self.links, start=1):
            data[f"{prefix}{number:03d}"] = link.url
            data[f"{prefix}{number:03d}{remark}"] = link.bemerkung
        return data

    @property
    def hyperlink_001(self) -> Optional[str]:
        return self.links[0].url if self.links else None

    @property
    def hyperlink_001_bemerkung(self) -> Optional[str]:
        return self.links[0].bemerkung if self.links else None


def default_bim_hamburg_hyperlink() -> Pset_Hyperlink:
    """Return the canonical BIM.Hamburg ``Pset_Hyperlink``."""
    return Pset_Hyperlink.from_links((BIM_HAMBURG_URL, BIM_HAMBURG_BEMERKUNG))


class Nullpunktobjekt(BaseModel):
    """Psets of the Nullpunktobjekt; Objektinformation and Hyperlink are fixed."""

    pset_objektinformation: Pset_Objektinformation = Field(
        default_factory=lambda: Pset_Objektinformation(
            idebene1="Nullpunktobjekt", idebene2="Nullpunktobjekt", idebene3="Nullpunktobjekt"
        )
    )
    pset_modellinformation: Optional[Pset_Modellinformation] = None
    pset_georeferenzierung: Optional[Pset_Georeferenzierung] = None
    pset_hyperlink: Pset_Hyperlink = Field(default_factory=default_bim_hamburg_hyperlink)

    def psets(self) -> list[PropertySetTemplate]:
        """The set psets in the order they are written to the IFC."""
        return [
            pset
            for pset in (
                self.pset_objektinformation,
                self.pset_modellinformation,
                self.pset_georeferenzierung,
                self.pset_hyperlink,
            )
            if pset is not None
        ]
