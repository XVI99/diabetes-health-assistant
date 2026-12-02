"""Document result contract; tuple iteration keeps existing parser clients compatible."""

from dataclasses import dataclass, field

from diabetes_platform.core.errors import AppError


class PDFCheckError(AppError):
    def __init__(self, code, message, report=None, status=422):
        super().__init__(message, status)
        self.code, self.details = code, report or {}


@dataclass
class ParsedDocument:
    pages: list[dict]
    images: list[dict] = field(default_factory=list)
    inspection: dict = field(default_factory=dict)
    tables: list[dict] = field(default_factory=list)
    artifacts: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)

    def __iter__(self):
        yield self.pages
        yield self.images


def parsed_document(value):
    return value if isinstance(value, ParsedDocument) else ParsedDocument(*value)
