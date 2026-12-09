import datetime
import re
from typing import ClassVar, Optional

from ifcfactory import PropertySetTemplate
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_serializer, model_validator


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


class Pset_Hyperlink(PropertySetTemplate):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    pset_name: ClassVar[str] = "Pset_Hyperlink"
    hyperlink_001: Optional[str] = Field(
        default="www.bim.hamburg.de",
        validation_alias=AliasChoices("hyperlink_001", "_Hyperlink_001", "hyperlink1"),
        serialization_alias="_Hyperlink_001",
    )
    hyperlink_001_bemerkung: Optional[str] = Field(
        default="Link zur Homepage von BIM.Hamburg",
        validation_alias=AliasChoices(
            "hyperlink_001_bemerkung", "_Hyperlink_001_Bemerkung", "_Hyperlink_001_bemerkung", "hyperlink1bem"
        ),
        serialization_alias="_Hyperlink_001_Bemerkung",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_dynamic_hyperlinks(cls, data):
        if not isinstance(data, dict):
            return data

        normalized = dict(data)
        normalized.pop("pset_name", None)

        for key in list(normalized):
            match = re.fullmatch(r"_?Hyperlink_(\d{3})(?:_(Bemerkung|bemerkung))?", key, re.IGNORECASE)
            if not match:
                match = re.fullmatch(r"hyperlink(\d{3})(bem)?", key, re.IGNORECASE)
            if match:
                number = match.group(1)
                is_remark = match.group(2) is not None
                suffix = "_bemerkung" if is_remark else ""
                canonical = f"hyperlink_{number}{suffix}"
                normalized[canonical] = normalized.pop(key)

        return normalized

    @model_validator(mode="after")
    def validate_dynamic_hyperlinks(self):
        if self.model_extra:
            invalid = [
                key
                for key in self.model_extra
                if not re.fullmatch(r"hyperlink_\d{3}(?:_bemerkung)?", key, re.IGNORECASE)
            ]
            if invalid:
                raise ValueError(f"Invalid Pset_Hyperlink extra fields: {', '.join(invalid)}")
        return self

    @model_serializer(mode="wrap")
    def serialize_hyperlinks(self, handler):
        data = handler(self)

        for key in list(data):
            if re.fullmatch(r"hyperlink_\d{3}(?:_bemerkung)?", key, re.IGNORECASE):
                data.pop(key)

        for key, value in (self.model_extra or {}).items():
            match = re.fullmatch(r"hyperlink_(\d{3})(?:_(bemerkung))?", key, re.IGNORECASE)
            if not match:
                continue
            number = match.group(1)
            alias = f"_Hyperlink_{number}_Bemerkung" if match.group(2) else f"_Hyperlink_{number}"
            if value is not None:
                data[alias] = value

        return data


def default_bim_hamburg_hyperlink() -> Pset_Hyperlink:
    """Return the canonical BIM.Hamburg ``Pset_Hyperlink``."""
    return Pset_Hyperlink(
        hyperlink_001="www.bim.hamburg.de",
        hyperlink_001_bemerkung="Link zur Homepage von BIM.Hamburg",
    )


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
