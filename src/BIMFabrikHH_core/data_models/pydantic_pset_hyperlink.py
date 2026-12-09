import re
from typing import ClassVar, Optional

from ifcfactory import PropertySetTemplate
from pydantic import AliasChoices, ConfigDict, Field, model_serializer, model_validator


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
