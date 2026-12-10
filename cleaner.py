"""Conservative, dependency-free OOXML inspection and removal.

Only selected XML nodes are changed. Every other ZIP member is copied byte for
byte, and namespace declarations are retained by minidom.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from copy import copy
from io import BytesIO
import posixpath
import re
from xml.dom import Node, minidom
from zipfile import BadZipFile, ZipFile

MAX_FILE = 32 * 1024 * 1024
MAX_EXPANDED = 160 * 1024 * 1024
MAX_XML = 12 * 1024 * 1024
W = {"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
     "http://purl.oclc.org/ooxml/wordprocessingml/main"}
V = "urn:schemas-microsoft-com:vml"
WP = {"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
      "http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing"}
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
BRANDING = re.compile(
    r"(?:generated|created|made|exported|powered|written|produced)\s+(?:by|with|using)\s+"
    r"(?:(?:the\s+)?(?:ai\s+)?(?:assistant\s+)?)?"
    r"(?:claude(?:\s+ai)?|chatgpt|openai|anthropic)"
    r"(?:\s*\((?:claude|chatgpt|openai|anthropic)\))?[.!]?", re.I)
CORE_LABELS = {
    "creator": "Author", "lastModifiedBy": "Last edited by", "created": "Created date",
    "modified": "Modified date", "lastPrinted": "Last printed", "revision": "Revision number",
    "title": "Document title", "subject": "Subject", "description": "Description",
    "keywords": "Keywords", "category": "Category", "contentStatus": "Content status",
    "identifier": "Identifier", "language": "Language", "version": "Version",
}
CORE_AUTO = {"creator", "lastModifiedBy", "created", "modified", "lastPrinted", "revision", "identifier"}
APP_LABELS = {"Application": "Creating application", "AppVersion": "Application version",
              "Company": "Company", "Manager": "Manager", "Template": "Template name",
              "TotalTime": "Editing time"}


class DocumentError(ValueError):
    """A problem that can be explained directly to the user."""


def elements(node):
    return (n for n in node.childNodes if n.nodeType == Node.ELEMENT_NODE)


def walk(node):
    for child in elements(node):
        yield child
        yield from walk(child)


def text(node):
    return "".join(n.data if n.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE)
                   else text(n) for n in node.childNodes)


def word_text(node):
    return "".join(text(n) for n in walk(node) if n.namespaceURI in W and n.localName == "t")


def attr_local(node, name):
    return next((a.value for a in node.attributes.values() if a.localName == name), "")


def parse_xml(raw, name):
    if len(raw) > MAX_XML:
        raise DocumentError(f"An XML part is too large to inspect: {name}.")
    # DOM does not fetch external entities. Reject declarations as an additional
    # limit against expansion, including UTF-16/32 encodings of declarations.
    normalized = raw.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in normalized or b"<!ENTITY" in normalized:
        raise DocumentError("This document contains unsupported XML declarations.")
    try:
        return minidom.parseString(raw)
    except Exception as exc:
        raise DocumentError(f"This document contains invalid XML in {name}.") from exc


@dataclass
class Candidate:
    id: str
    category: str
    title: str
    detail: str
    location: str
    selected: bool
    part: str
    node: object = field(repr=False)
    action: str = "remove"
    ordinary: bool = False
    image: str | None = None

    def public(self):
        return {k: getattr(self, k) for k in
                ("id", "category", "title", "detail", "location", "selected", "ordinary")} | {
                    "has_image": self.image is not None}


class Document:
    def __init__(self, data: bytes):
        if len(data) > MAX_FILE:
            raise DocumentError("Choose a document smaller than 32 MB.")
        self.data = data
        self.parts = {}
        self.candidates = []
        self._targets = set()
        try:
            with ZipFile(BytesIO(data)) as z:
                entries = z.infolist()
                names = [i.filename for i in entries]
                if len(entries) > 5000 or sum(i.file_size for i in entries) > MAX_EXPANDED:
                    raise DocumentError("This document expands beyond the local app's size limit.")
                if len(set(names)) != len(names):
                    raise DocumentError("This document contains duplicate archive entries.")
                if any(i.flag_bits & 1 for i in entries):
                    raise DocumentError("Password-protected documents must be unlocked in Word first.")
                if any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names):
                    raise DocumentError("This document contains invalid archive paths.")
                if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                    raise DocumentError("This is not a valid .docx Word document.")
                if any(n.lower().startswith("_xmlsignatures/") for n in names):
                    raise DocumentError("This document is digitally signed. Save an unsigned copy in Word first.")
                types = z.read("[Content_Types].xml")
                if b"macroenabled" in types.lower() or any(n.lower().endswith("vbaproject.bin") for n in names):
                    raise DocumentError("Macro-enabled documents are not supported. Save a .docx copy in Word first.")
                self.archive_comment = z.comment
                self.entries = entries
                self.raw = {i.filename: z.read(i) for i in entries}
        except DocumentError:
            raise
        except (BadZipFile, RuntimeError, OSError, NotImplementedError) as exc:
            raise DocumentError("This file could not be opened as .docx. It may be damaged, encrypted, or an older .doc file.") from exc
        # Validate the main part even when no visible candidates are found.
        self._xml("word/document.xml")
        self._inspect()

    def _xml(self, name):
        if name not in self.parts:
            self.parts[name] = parse_xml(self.raw[name], name)
        return self.parts[name]

    def _add(self, part, node, category, title, detail, selected=False,
             action="remove", ordinary=False, image=None):
        if id(node) in self._targets:
            return
        # An AlternateContent replacement can contain multiple representations.
        # Make it one selection and avoid separately editing its descendants.
        ancestor = node.parentNode
        while ancestor:
            if id(ancestor) in self._targets:
                return
            ancestor = ancestor.parentNode
        self._targets.add(id(node))
        location = "Document properties" if part.startswith("docProps/") else (
            "Header" if "/header" in part else "Footer" if "/footer" in part else "Document body")
        self.candidates.append(Candidate(f"item-{len(self.candidates) + 1}", category,
                                         title, detail[:500], location, selected,
                                         part, node, action, ordinary, image))

    def _alternate(self, node):
        current = node.parentNode
        while current and current.nodeType == Node.ELEMENT_NODE:
            if current.namespaceURI == MC and current.localName == "AlternateContent":
                return current
            current = current.parentNode
        return node

    def _image(self, part, node):
        ids = []
        for n in [node, *walk(node)]:
            if n.localName in {"blip", "imagedata"}:
                value = attr_local(n, "embed") or attr_local(n, "id")
                if value:
                    ids.append(value)
        rel = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
        if not ids or rel not in self.raw:
            return None
        for n in walk(self._xml(rel)):
            if n.localName != "Relationship" or n.getAttribute("Id") not in ids:
                continue
            if n.getAttribute("TargetMode").lower() == "external":
                continue
            target = n.getAttribute("Target")
            path = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                     else posixpath.join(posixpath.dirname(part), target))
            if path in self.raw and path.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                return path
        return None

    def _inspect(self):
        for part in sorted(self.raw):
            if re.fullmatch(r"word/(?:document|header\d+|footer\d+)\.xml", part):
                root = self._xml(part)
                for n in walk(root):
                    is_vml = n.namespaceURI == V and n.localName in {"shape", "rect", "oval", "roundrect", "group"}
                    is_drawing = n.namespaceURI in W and n.localName == "drawing"
                    if is_vml or is_drawing:
                        target = self._alternate(n)
                        descendants = [target, *walk(target)]
                        labels = " ".join(attr_local(x, a) for x in descendants
                                          for a in ("id", "name", "descr", "title", "alt"))
                        watermark = bool(re.search(r"water[\s_-]*mark", labels, re.I))
                        behind = any(x.namespaceURI in WP and x.localName == "anchor"
                                     and x.getAttribute("behindDoc") in {"1", "true"} for x in descendants)
                        behind = behind or any(re.search(r"z-index\s*:\s*-", x.getAttribute("style"), re.I)
                                               for x in descendants)
                        caption = " ".join(x.getAttribute("string") for x in descendants if x.localName == "textpath").strip()
                        caption = caption or word_text(target).strip()
                        header = "/header" in part or "/footer" in part
                        title = "Named watermark" if watermark else "Behind-text shape or image" if behind else "Header or footer object" if header else "Document image or shape"
                        detail = caption or next((attr_local(x, "descr") or attr_local(x, "name")
                                                  for x in descendants if x.localName == "docPr"), "")
                        detail = detail or ("Review this object before removing it." if not watermark else "Word labels this object as a watermark.")
                        self._add(part, target, "visible", title, detail, watermark,
                                  ordinary=not (watermark or behind or header), image=self._image(part, target))
                    elif n.namespaceURI in W and n.localName == "background":
                        if any(x.namespaceURI == V for x in walk(n)):
                            self._add(part, n, "visible", "Page background image", "Review before removing; this can be intentional page artwork.")
                    elif n.namespaceURI in W and n.localName == "p":
                        content = " ".join(word_text(n).split())
                        has_object = any(x.localName in {"drawing", "pict", "object", "fldChar", "fldSimple", "sdt"} for x in walk(n))
                        if BRANDING.fullmatch(content) and not has_object:
                            self._add(part, n, "visible", "Generator credit", content, True, "paragraph_text")
            elif part == "docProps/core.xml":
                for n in elements(self._xml(part).documentElement):
                    value = text(n).strip()
                    if value:
                        self._add(part, n, "metadata", CORE_LABELS.get(n.localName, n.localName), value,
                                  n.localName in CORE_AUTO)
            elif part == "docProps/app.xml":
                for n in elements(self._xml(part).documentElement):
                    if n.localName in APP_LABELS and text(n).strip():
                        self._add(part, n, "metadata", APP_LABELS[n.localName], text(n).strip(), True)
            elif part == "docProps/custom.xml":
                for n in elements(self._xml(part).documentElement):
                    if n.localName == "property":
                        self._add(part, n, "metadata", "Custom property: " + n.getAttribute("name"),
                                  text(n).strip() + " · May be used by document fields.", False)

    def clean(self, selected, revisions=None):
        if not isinstance(selected, list) or any(not isinstance(x, str) for x in selected):
            raise DocumentError("Select the items you want to remove.")
        chosen = set(selected)
        if chosen - {c.id for c in self.candidates}:
            raise DocumentError("The selection is out of date. Please inspect the document again.")
        if not chosen and not revisions:
            return self.data
        # A fresh DOM for each download keeps repeat operations independent.
        fresh = Document(self.data)
        changed = set()
        if revisions:
            from revision import apply_changes, paragraphs
            targets = {id(p["node"]) for p in paragraphs(fresh, nodes=True) if p["id"] in revisions}
            if any(c.id in chosen and id(c.node) in targets for c in fresh.candidates):
                raise DocumentError("A paragraph cannot be both revised and removed as a generator credit. Deselect one action.")
            changed |= apply_changes(fresh, revisions)
        for c in fresh.candidates:
            if c.id not in chosen:
                continue
            if c.action == "paragraph_text":
                # Keep the paragraph (and any section break, bookmarks or layout
                # properties) so removal never joins sections or destroys a header.
                for n in list(walk(c.node)):
                    if n.namespaceURI in W and n.localName == "t":
                        while n.firstChild:
                            n.removeChild(n.firstChild)
            elif c.node.parentNode:
                c.node.parentNode.removeChild(c.node)
            changed.add(c.part)
        out = BytesIO()
        with ZipFile(out, "w") as z:
            z.comment = self.archive_comment
            for entry in self.entries:
                raw = fresh.parts[entry.filename].toxml(encoding="UTF-8") if entry.filename in changed else self.raw[entry.filename]
                z.writestr(copy(entry), raw)
        return out.getvalue()
