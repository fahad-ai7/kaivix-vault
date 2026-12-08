"""Short-lived document text extraction worker."""
from pathlib import Path
import json
import sys
from zipfile import ZipFile
from defusedxml import ElementTree


def excerpt(path, suffix):
    limit = 12000
    if suffix in {".pdf", ".docx"} and path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Text preview supports documents up to 32 MiB. You can still open or restore this file.")
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted:
            raise ValueError("This PDF is password protected.")
        pages = []
        for page in reader.pages[:5]:
            pages.append((page.extract_text() or "")[:limit])
            if sum(map(len, pages)) >= limit:
                break
        return "\n".join(pages)[:limit].strip()
    if suffix == ".docx":
        with ZipFile(path) as doc:
            if doc.getinfo("word/document.xml").file_size > 8_000_000:
                raise ValueError("This document is too large for the text preview.")
            root = ElementTree.fromstring(doc.read("word/document.xml"), forbid_dtd=True)
        tag = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        return "\n".join("".join(t.text or "" for t in p.iter(tag+"t")) for p in root.iter(tag+"p"))[:limit]
    if suffix in {".txt", ".md", ".csv", ".json", ".log", ".py", ".html", ".xml", ".yaml", ".yml"}:
        with path.open("rb") as stream:
            data = stream.read(limit * 4)
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        return data.decode(encoding, errors="replace")[:limit]
    return ""


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    try:
        print(json.dumps({"text": excerpt(Path(sys.argv[1]), sys.argv[2])}))
    except Exception:
        print(json.dumps({"error": "Cannot preview this document. It may be protected, damaged or too large."}))
