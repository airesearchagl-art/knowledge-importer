from pathlib import Path
from typing import Any, Protocol

from knowledge_importer.models import (
    ConversionRequest,
    InputValidationError,
    OutputExistsError,
)

_PDF_SIGNATURE = b"%PDF-"
_PDF_SIGNATURE_SEARCH_BYTES = 1024


class Converter(Protocol):
    """Interface implemented by PDF-to-Markdown conversion engines."""

    def convert(self, input_path: Path) -> str:
        """Convert one PDF and return Markdown text."""
        ...


class DocumentConverterBackend(Protocol):
    """Small adapter surface used to isolate Docling in unit tests."""

    def convert(self, source: Path) -> Any: ...


class DoclingConverter:
    """Docling engine configured for PDFs that already have a text layer."""

    def __init__(
        self,
        backend: DocumentConverterBackend | None = None,
        *,
        do_table_structure: bool = False,
        artifacts_path: Path | None = None,
    ) -> None:
        self._backend = backend or self._build_backend(
            do_table_structure=do_table_structure,
            artifacts_path=artifacts_path,
        )

    @staticmethod
    def _build_backend(
        *,
        do_table_structure: bool = False,
        artifacts_path: Path | None = None,
    ) -> DocumentConverterBackend:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        pipeline_options = PdfPipelineOptions(
            do_ocr=False,
            do_table_structure=do_table_structure,
            force_backend_text=True,
            enable_remote_services=False,
            artifacts_path=artifacts_path,
        )
        return DocumentConverter(
            allowed_formats=[InputFormat.PDF],
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
            },
        )

    def convert(self, input_path: Path) -> str:
        result = self._backend.convert(input_path)
        return result.document.export_to_markdown()


def build_docling_converter(
    do_table_structure: bool = False,
    artifacts_path: Path | None = None,
) -> Converter:
    """Build the local Docling converter with optional table inference."""
    return DoclingConverter(
        do_table_structure=do_table_structure,
        artifacts_path=artifacts_path,
    )


def _has_pdf_signature(path: Path) -> bool:
    """Look for the PDF header near the start, tolerating leading junk like PDF readers do."""
    with path.open("rb") as input_file:
        return _PDF_SIGNATURE in input_file.read(_PDF_SIGNATURE_SEARCH_BYTES)


def validate_request(request: ConversionRequest) -> None:
    input_path = request.input_path
    if not input_path.exists():
        raise InputValidationError(f"入力ファイルが存在しません: {input_path}")
    if not input_path.is_file():
        raise InputValidationError(f"入力パスはファイルではありません: {input_path}")
    if input_path.suffix.lower() != ".pdf":
        raise InputValidationError(f"入力ファイルはPDFではありません: {input_path}")
    try:
        has_pdf_signature = _has_pdf_signature(input_path)
    except OSError as exc:
        raise InputValidationError(f"入力ファイルを読み取れません: {input_path}") from exc
    if not has_pdf_signature:
        raise InputValidationError(f"入力ファイルの内容がPDFではありません: {input_path}")
    if request.output_path.exists() and not request.force:
        raise OutputExistsError(
            f"出力ファイルは既に存在します。上書きする場合は --force を指定してください: "
            f"{request.output_path}"
        )


def convert_file(request: ConversionRequest, converter: Converter) -> None:
    """Validate, convert, then save Markdown as UTF-8."""
    validate_request(request)
    markdown = converter.convert(request.input_path)
    request.output_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if request.force else "x"
    try:
        with request.output_path.open(mode, encoding="utf-8", newline="\n") as output_file:
            output_file.write(markdown)
    except FileExistsError as exc:
        raise OutputExistsError(
            f"出力ファイルは既に存在します。上書きする場合は --force を指定してください: "
            f"{request.output_path}"
        ) from exc
