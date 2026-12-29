import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from reportlab.pdfgen.canvas import Canvas

from knowledge_importer.converter import DoclingConverter, convert_file, validate_request
from knowledge_importer.models import (
    ConversionRequest,
    InputValidationError,
    OutputExistsError,
)


class FakeDocument:
    def export_to_markdown(self) -> str:
        return "# Sample\n"


class FakeBackend:
    def __init__(self) -> None:
        self.source: Path | None = None

    def convert(self, source: Path) -> SimpleNamespace:
        self.source = source
        return SimpleNamespace(document=FakeDocument())


class StubConverter:
    def __init__(self) -> None:
        self.inputs: list[Path] = []

    def convert(self, input_path: Path) -> str:
        self.inputs.append(input_path)
        return "# Local fixture\n"


def _docx_bytes() -> bytes:
    content_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    )
    relationship = (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    )
    entries = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{content_type}"/></Types>'
        ),
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{relationship}" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Synthetic body</w:t></w:r></w:p></w:body></w:document>"
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _pdf_bytes() -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    canvas.drawString(72, 720, "Synthetic body")
    canvas.save()
    return buffer.getvalue()


NON_PDF_CONTENTS = {
    "html": b"<!DOCTYPE html><html><body>synthetic</body></html>",
    "png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 32,
    "docx": _docx_bytes(),
    "empty": b"",
    "signature-after-1024-bytes": b" " * 1024 + b"%PDF-1.4\n",
    "signature-crossing-1024-bytes": b" " * 1020 + b"%PDF-1.4\n",
    "signature-without-hyphen": b"%PDF 1.4\n",
}


def test_docling_converter_delegates_and_exports_markdown(tmp_path: Path) -> None:
    source = tmp_path / "sample.pdf"
    backend = FakeBackend()

    markdown = DoclingConverter(backend=backend).convert(source)

    assert backend.source == source
    assert markdown == "# Sample\n"


def test_docling_backend_allows_only_pdf() -> None:
    from docling.datamodel.base_models import InputFormat

    backend = DoclingConverter._build_backend()

    assert backend.allowed_formats == [InputFormat.PDF]
    assert set(backend.format_to_options) == {InputFormat.PDF}


def test_docling_backend_rejects_other_format_named_pdf(tmp_path: Path) -> None:
    from docling.exceptions import ConversionError

    source = tmp_path / "sample.pdf"
    source.write_bytes(_docx_bytes())

    with pytest.raises(ConversionError, match="not allowed"):
        DoclingConverter().convert(source)


def test_docling_backend_disables_remote_ocr_and_table_models() -> None:
    from docling.datamodel.base_models import InputFormat

    backend = DoclingConverter._build_backend()
    options = backend.format_to_options[InputFormat.PDF].pipeline_options

    assert options.do_ocr is False
    assert options.do_table_structure is False
    assert options.force_backend_text is True
    assert options.enable_remote_services is False


def test_docling_backend_can_enable_only_table_structure_model() -> None:
    from docling.datamodel.base_models import InputFormat

    backend = DoclingConverter._build_backend(do_table_structure=True)
    options = backend.format_to_options[InputFormat.PDF].pipeline_options

    assert options.do_ocr is False
    assert options.do_table_structure is True
    assert options.force_backend_text is True
    assert options.enable_remote_services is False


def test_docling_backend_uses_explicit_local_artifacts_path(tmp_path: Path) -> None:
    from docling.datamodel.base_models import InputFormat

    backend = DoclingConverter._build_backend(artifacts_path=tmp_path)
    options = backend.format_to_options[InputFormat.PDF].pipeline_options

    assert options.artifacts_path == tmp_path
    assert options.do_ocr is False
    assert options.enable_remote_services is False


@pytest.mark.parametrize("name", ["missing.pdf", "sample.txt"])
def test_validate_request_rejects_invalid_input(tmp_path: Path, name: str) -> None:
    source = tmp_path / name
    if name.endswith(".txt"):
        source.write_text("synthetic", encoding="utf-8")

    with pytest.raises(InputValidationError):
        validate_request(ConversionRequest(source, tmp_path / "result.md"))


def test_validate_request_rejects_directory_named_pdf(tmp_path: Path) -> None:
    source = tmp_path / "directory.pdf"
    source.mkdir()

    with pytest.raises(InputValidationError, match="ファイルではありません"):
        validate_request(ConversionRequest(source, tmp_path / "result.md"))


@pytest.mark.parametrize("content", NON_PDF_CONTENTS.values(), ids=NON_PDF_CONTENTS.keys())
@pytest.mark.parametrize("name", ["sample.pdf", "sample.PDF"])
def test_convert_file_rejects_non_pdf_content_before_conversion(
    tmp_path: Path, name: str, content: bytes
) -> None:
    source = tmp_path / name
    source.write_bytes(content)
    output = tmp_path / "result.md"
    converter = StubConverter()

    with pytest.raises(InputValidationError, match="内容がPDFではありません"):
        convert_file(ConversionRequest(source, output), converter)

    assert converter.inputs == []
    assert not output.exists()


@pytest.mark.parametrize(
    "prefix",
    [b"", b"\xef\xbb\xbf", b"junk\r\n", b" " * 1019],
    ids=["none", "bom", "junk", "ends-at-1024-bytes"],
)
@pytest.mark.parametrize("name", ["sample.pdf", "sample.PDF"])
def test_convert_file_accepts_pdf_content(tmp_path: Path, name: str, prefix: bytes) -> None:
    source = tmp_path / name
    source.write_bytes(prefix + _pdf_bytes())
    output = tmp_path / "result.md"
    converter = StubConverter()

    convert_file(ConversionRequest(source, output), converter)

    assert converter.inputs == [source]
    assert output.is_file()


def test_validate_request_reports_unreadable_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"%PDF-1.4\n")

    def fail_open(*args: object, **kwargs: object) -> None:
        raise PermissionError("synthetic")

    monkeypatch.setattr(Path, "open", fail_open)

    with pytest.raises(InputValidationError, match="読み取れません"):
        validate_request(ConversionRequest(source, tmp_path / "result.md"))


def test_convert_file_creates_parent_and_writes_utf8(tmp_path: Path) -> None:
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"%PDF-1.4\n% synthetic fixture\n")
    output = tmp_path / "nested" / "result.md"

    convert_file(ConversionRequest(source, output), StubConverter())

    assert output.read_text(encoding="utf-8") == "# Local fixture\n"


def test_convert_file_does_not_overwrite_without_force(tmp_path: Path) -> None:
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    output = tmp_path / "result.md"
    output.write_text("keep", encoding="utf-8")

    with pytest.raises(OutputExistsError):
        convert_file(ConversionRequest(source, output), StubConverter())

    assert output.read_text(encoding="utf-8") == "keep"


def test_convert_file_overwrites_with_force(tmp_path: Path) -> None:
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    output = tmp_path / "result.md"
    output.write_text("old", encoding="utf-8")

    convert_file(ConversionRequest(source, output, force=True), StubConverter())

    assert output.read_text(encoding="utf-8") == "# Local fixture\n"
