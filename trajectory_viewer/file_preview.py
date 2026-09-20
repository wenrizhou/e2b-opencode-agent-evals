"""Dependency-free preview extraction for common workspace files."""

from __future__ import annotations

import csv
import io
import mimetypes
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from xml.etree import ElementTree


TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".csv", ".tsv", ".py", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".css", ".html", ".htm", ".xml", ".sql", ".sh",
    ".zsh", ".bash", ".java", ".go", ".rs", ".c", ".h", ".cpp", ".hpp",
    ".rb", ".php", ".swift", ".kt", ".r", ".log", ".diff", ".patch", ".svg",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
FORMAT_LABELS = {
    ".doc": "Word 文档",
    ".docx": "Word 文档",
    ".xls": "Excel 工作簿",
    ".xlsx": "Excel 工作簿",
    ".ppt": "PowerPoint 演示文稿",
    ".pptx": "PowerPoint 演示文稿",
    ".pdf": "PDF 文档",
    ".png": "PNG 图片",
    ".jpg": "JPEG 图片",
    ".jpeg": "JPEG 图片",
    ".gif": "GIF 图片",
    ".webp": "WebP 图片",
    ".bmp": "BMP 图片",
}


@dataclass(frozen=True)
class TextExtraction:
    text: str | None
    format_warning: str | None = None


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _decode_if_plain_text(data: bytes) -> str | None:
    if not data:
        return ""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    else:
        if b"\x00" in data:
            return None
        text = None
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            return None

    controls = sum(
        1
        for char in text
        if unicodedata.category(char) == "Cc" and char not in "\n\r\t\f"
    )
    if controls and controls / max(1, len(text)) > 0.01:
        return None
    return text


def _has_binary_signature(data: bytes) -> bool:
    signatures = (
        b"PK\x03\x04",
        b"PK\x05\x06",
        b"PK\x07\x08",
        b"\x89PNG\r\n\x1a\n",
        b"\xff\xd8\xff",
        b"GIF87a",
        b"GIF89a",
        b"BM",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        b"\x1f\x8b",
        b"7z\xbc\xaf\x27\x1c",
        b"Rar!\x1a\x07",
    )
    if data.startswith(signatures):
        return True
    return b"%PDF-" in data[:1024]


def _format_warning(extension: str) -> str:
    label = FORMAT_LABELS.get(extension, f"{extension} 格式文件")
    return f"文件扩展名为 {extension}，但内容不是有效的 {label}；以上内容已按纯文本展示。"


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_name = next(
            (
                name
                for name in archive.namelist()
                if name.replace("\\", "/") == "word/document.xml"
            ),
            None,
        )
        if document_name is None:
            raise KeyError("word/document.xml")
        root = ElementTree.fromstring(archive.read(document_name))
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    for paragraph in root.iter(namespace + "p"):
        text = "".join(node.text or "" for node in paragraph.iter(namespace + "t")).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _xlsx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        if "xl/workbook.xml" not in names:
            raise KeyError("xl/workbook.xml")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(node.text or "" for node in item.iter() if node.tag.endswith("}t")) for item in root]
        sheet_names = sorted(name for name in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name))
        output: list[str] = []
        for index, name in enumerate(sheet_names, 1):
            output.append(f"=== Sheet {index} ===")
            root = ElementTree.fromstring(archive.read(name))
            for row in (node for node in root.iter() if node.tag.endswith("}row")):
                cells: list[str] = []
                for cell in (node for node in row if node.tag.endswith("}c")):
                    cell_type = cell.attrib.get("t")
                    value_node = next((node for node in cell if node.tag.endswith("}v")), None)
                    value = value_node.text if value_node is not None and value_node.text else ""
                    if cell_type == "s" and value.isdigit() and int(value) < len(shared):
                        value = shared[int(value)]
                    cells.append(value)
                output.append("\t".join(cells))
        return "\n".join(output)


def extract_text_details(path: str, data: bytes) -> TextExtraction:
    extension = PurePosixPath(path).suffix.lower()
    try:
        if extension == ".docx":
            return TextExtraction(_docx_text(data))
        if extension == ".xlsx":
            return TextExtraction(_xlsx_text(data))
    except (KeyError, OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError):
        pass
    if extension in TEXT_EXTENSIONS:
        return TextExtraction(_decode(data))
    if _has_binary_signature(data):
        return TextExtraction(None)
    text = _decode_if_plain_text(data)
    if text is None:
        return TextExtraction(None)
    warning = _format_warning(extension) if extension else None
    return TextExtraction(text, warning)


def preview_payload(path: str, data: bytes, *, offset: int = 0, limit: int = 120_000) -> dict[str, Any]:
    extension = PurePosixPath(path).suffix.lower()
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    extraction = extract_text_details(path, data)
    text = extraction.text
    if text is not None:
        offset = max(0, min(offset, len(text)))
        limit = max(1, min(limit, 500_000))
        end = min(len(text), offset + limit)
        return {
            "kind": "text",
            "mime_type": mime,
            "text": text[offset:end],
            "offset": offset,
            "next_offset": end if end < len(text) else None,
            "total_chars": len(text),
            "complete": end >= len(text),
            "format_warning": extraction.format_warning,
        }
    if extension == ".pdf":
        return {"kind": "pdf", "mime_type": "application/pdf", "bytes": len(data)}
    if extension in IMAGE_EXTENSIONS:
        return {"kind": "image", "mime_type": mime, "bytes": len(data)}
    return {"kind": "binary", "mime_type": mime, "bytes": len(data)}

