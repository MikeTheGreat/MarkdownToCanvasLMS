"""Import a Canvas course from a local .imscc file into a Markdown repo."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pypandoc
import tomlkit

from . import checkpoints as checkpoints_lib
from . import date_placeholders, toml_write
from .relative_dates import (
    CLAMP_HELP, CUTOFF_HELP, DEFAULT_TIMES, DEFAULT_TIMES_HELP, POST_TIME_HELP,
)
from .canvas_api import NUMERIC_TAB_IDS, TOOL_TAB_PREFIX
from .convert import COURSE_REFERENCE_COMMENT, apply_outside_fences
from .markdown_cleanup import filter_pandoc_attrs, keep_id_and_style, repair_prose
from .repo_format import FORMAT_VERSION, tool_version



# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class TempEntry:
    """One item from the IMSCC, classified and mapped to its output path."""
    imscc_id: str
    category: str          # page | assignment | discussion | announcement | asset | quiz | external_url | lti | course_settings | syllabus
    imscc_path: str        # path within the imscc directory
    local_path: str        # output path relative to output_dir
    title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ImportContext:
    """Values shared by every content converter, built once in `run_import`.

    Replaces the repeated `(entry, imscc_dir, temp_manifest, output_dir,
    course_id, base_url[, due_dates_collector])` parameter list — each converter
    now takes just `(ctx, entry)`.
    """
    imscc_dir: Path
    temp_manifest: dict[str, TempEntry]
    output_dir: Path
    course_id: int | str | None = None
    base_url: str | None = None
    due_dates_collector: list[dict[str, Any]] | None = None
    assignment_group_titles: dict[str, str] = field(default_factory=dict)
    rubric_titles: dict[str, str] = field(default_factory=dict)
    # Set by convert_page when a wiki page carries <meta name="front_page"
    # content="true"/>; create_course_settings writes it out as front_page.
    front_page: str | None = None
    # Group set/group category names used by imported discussions and
    # assignments, in first-seen order; written to course_settings.toml.
    group_categories: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Group 0: Input normalization
# ---------------------------------------------------------------------------

def open_imscc(path: Path) -> tuple[Path, tempfile.TemporaryDirectory | None]:
    """Return (imscc_dir, tmp) where imscc_dir is a usable directory.

    If path is a zip / .imscc file, extract it into a temp dir and return
    (temp_dir_path, tmp_object).  Caller must keep tmp alive and call
    tmp.cleanup() when done.  If path is already a directory, returns
    (path, None).
    """
    if path.is_dir():
        return path, None
    if zipfile.is_zipfile(path):
        tmp = tempfile.TemporaryDirectory()
        with zipfile.ZipFile(path) as zf:
            zf.extractall(tmp.name)
        return Path(tmp.name), tmp
    raise ValueError(f"Not a directory or zip file: {path}")


# ---------------------------------------------------------------------------
# Group 1: Temp manifest — parse imsmanifest.xml
# ---------------------------------------------------------------------------

def _slugify(text: str) -> str:
    """Convert a title to a filename-safe slug."""
    text = text.lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-{2,}", "-", text)
    return text.strip("-")


def _dedup_question_slugs(questions: list[dict[str, Any]]) -> None:
    """Append -1, -2, etc. to duplicate question slugs and titles (modifies in place)."""
    seen: dict[str, int] = {}
    for q in questions:
        slug = q["slug"]
        if slug in seen:
            seen[slug] += 1
            n = seen[slug]
            q["slug"] = f"{slug}-{n}"
            q["title"] = f"{q['title']} {n}"
        else:
            seen[slug] = 0


def _title_from_html_file(html_path: Path) -> str:
    """Extract <title> text from an HTML file, falling back to the stem."""
    try:
        content = html_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"<title[^>]*>([^<]+)</title>", content, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return html_path.stem


def _title_from_xml_element(xml_path: Path, tag: str) -> str:
    """Return the text of the first <tag> element in an XML file."""
    try:
        tree = ET.parse(xml_path)
        # try with and without namespace
        el = tree.find(f".//{tag}")
        if el is None:
            for ns in _iter_namespaces(tree.getroot()):
                el = tree.find(f".//{{{ns}}}{tag}")
                if el is not None:
                    break
        if el is not None and el.text:
            return el.text.strip()
    except (OSError, ET.ParseError):
        pass
    return xml_path.stem


def _iter_namespaces(element: ET.Element) -> list[str]:
    """Return all namespace URIs found in the element tree."""
    namespaces: set[str] = set()
    for el in element.iter():
        if el.tag.startswith("{"):
            ns = el.tag.split("}")[0][1:]
            namespaces.add(ns)
    return list(namespaces)


def _strip_ns(tag: str) -> str:
    """Remove {namespace} prefix from an XML tag."""
    if tag.startswith("{"):
        return tag.split("}", 1)[1]
    return tag


def _topic_type(meta_path: Path) -> str:
    """Return the <type> element text of a discussion/announcement topicMeta.

    Canvas marks announcements with ``<type>announcement</type>`` (regular
    discussions use ``<type>topic</type>``).  Returns '' if the file is missing
    or unreadable, in which case the caller treats the topic as a discussion.
    """
    try:
        root = ET.parse(meta_path).getroot()
        return _el_text(root, "type", _xml_ns(root))
    except (OSError, ET.ParseError):
        return ""


def _classify_syllabus(
    res: ET.Element, identifier: str, res_type: str, href: str, intended_use: str
) -> TempEntry | None:
    """Classify resource as syllabus (special case of associatedcontent)."""
    if intended_use == "syllabus":
        return TempEntry(
            imscc_id=identifier,
            category="syllabus",
            imscc_path=href,
            local_path="course_settings/syllabus.md",
            title="Syllabus",
        )
    return None


def _classify_question_bank(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path
) -> TempEntry | None:
    """Classify resource as question bank (QTI objectbank)."""
    if not (res_type.startswith("associatedcontent/") and href.startswith("non_cc_assessments/")):
        return None
    bank_title = ""
    is_objectbank = False
    try:
        ob_tree = ET.parse(imscc_dir / href)
        ob_root = ob_tree.getroot()
        first_child = next(
            (c for c in ob_root if _strip_ns(c.tag) in ("objectbank", "assessment")),
            None,
        )
        if first_child is not None and _strip_ns(first_child.tag) == "objectbank":
            is_objectbank = True
            for field_el in first_child.iter():
                if _strip_ns(field_el.tag) != "qtimetadatafield":
                    continue
                lbl = next((c for c in field_el if _strip_ns(c.tag) == "fieldlabel"), None)
                ent = next((c for c in field_el if _strip_ns(c.tag) == "fieldentry"), None)
                if lbl is not None and ent is not None:
                    if (lbl.text or "").strip() == "bank_title":
                        bank_title = (ent.text or "").strip()
                        break
    except (OSError, ET.ParseError):
        pass
    if is_objectbank:
        slug = _slugify(bank_title) if bank_title else _slugify(identifier)
        return TempEntry(
            imscc_id=identifier,
            category="question_bank",
            imscc_path=href,
            local_path=f"question_banks/{slug}/{slug}.toml",
            title=bank_title or identifier,
        )
    return None


def _classify_course_settings(
    res: ET.Element, identifier: str, res_type: str, href: str
) -> TempEntry | None:
    """Classify resource as course settings (associatedcontent root)."""
    if res_type.startswith("associatedcontent/") and not href.endswith(".html") and not href.endswith(".xml"):
        return TempEntry(
            imscc_id=identifier,
            category="course_settings",
            imscc_path=href,
            local_path="course_settings/course_settings.toml",
            title="Course Settings",
        )
    return None


def _classify_page(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path
) -> TempEntry | None:
    """Classify resource as page (webcontent + wiki_content/)."""
    if res_type == "webcontent" and href.startswith("wiki_content/"):
        html_path = imscc_dir / href
        title = _title_from_html_file(html_path)
        stem = Path(href).stem
        return TempEntry(
            imscc_id=identifier,
            category="page",
            imscc_path=href,
            local_path=f"pages/{stem}.md",
            title=title,
        )
    return None


def _classify_asset(
    res: ET.Element, identifier: str, res_type: str, href: str
) -> TempEntry | None:
    """Classify resource as asset (webcontent + web_resources/)."""
    if res_type == "webcontent" and href.startswith("web_resources/"):
        rel = href[len("web_resources/") :]
        return TempEntry(
            imscc_id=identifier,
            category="asset",
            imscc_path=href,
            local_path=f"assets/{rel}",
            title=Path(href).name,
        )
    return None


def _classify_discussion(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path, resource_map: dict
) -> TempEntry | None:
    """Classify resource as discussion (imsdt_xmlv1p1)."""
    if res_type != "imsdt_xmlv1p1":
        return None
    if not href:
        href = next(
            (f_el.get("href", "") for f_el in res
             if _strip_ns(f_el.tag) == "file" and f_el.get("href", "")),
            "",
        )
    if not href:
        print(f"  WARNING: Discussion resource {identifier!r} has no href — skipping")
        return None

    meta_id = None
    for dep in res:
        if _strip_ns(dep.tag) == "dependency":
            meta_id = dep.get("identifierref")
            break
    meta_path = None
    if meta_id and meta_id in resource_map:
        meta_path = resource_map[meta_id].get("href", "")

    title = ""
    if meta_path:
        title = _title_from_xml_element(imscc_dir / meta_path, "title")
    if not title:
        title = _title_from_xml_element(imscc_dir / href, "title")
    if not title:
        title = identifier

    # Announcements are discussion topics flagged with <type>announcement</type>
    # in their topicMeta; route them to announcements/ instead of discussions/.
    if meta_path and _topic_type(imscc_dir / meta_path) == "announcement":
        category, folder = "announcement", "announcements"
    else:
        category, folder = "discussion", "discussions"

    return TempEntry(
        imscc_id=identifier,
        category=category,
        imscc_path=href,
        local_path=f"{folder}/{_slugify(title)}.md",
        title=title,
        metadata={"meta_path": meta_path or ""},
    )


def _classify_assignment(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path
) -> TempEntry | None:
    """Classify resource as assignment (associatedcontent + href into gXXX/ with HTML)."""
    if res_type.startswith("associatedcontent/") and href.endswith(".html"):
        settings_path = imscc_dir / Path(href).parent / "assignment_settings.xml"
        if settings_path.exists():
            title = _title_from_xml_element(settings_path, "title")
            stem = Path(href).stem
            return TempEntry(
                imscc_id=identifier,
                category="assignment",
                imscc_path=href,
                local_path=f"assignments/{stem}.md",
                title=title,
                metadata={"settings_path": str(settings_path.relative_to(imscc_dir))},
            )
    return None


def _classify_quiz(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path, resource_map: dict
) -> TempEntry | None:
    """Classify resource as quiz (imsqti_xmlv1p2/)."""
    if not res_type.startswith("imsqti_xmlv1p2/"):
        return None
    file_hrefs = [
        f_el.get("href", "")
        for f_el in res
        if _strip_ns(f_el.tag) == "file"
    ]
    meta_href = href

    if not meta_href:
        for dep_el in res:
            if _strip_ns(dep_el.tag) == "dependency":
                dep_id = dep_el.get("identifierref", "")
                dep_res = resource_map.get(dep_id)
                if dep_res is not None:
                    dep_href = dep_res.get("href", "")
                    if dep_href.endswith("assessment_meta.xml"):
                        meta_href = dep_href
                        for f_el in dep_res:
                            if _strip_ns(f_el.tag) == "file":
                                f_href = f_el.get("href", "")
                                if f_href and f_href not in file_hrefs:
                                    file_hrefs.append(f_href)
                        break

    title = _title_from_xml_element(imscc_dir / meta_href, "title") if meta_href else identifier
    slug = _slugify(title) if title else identifier

    qti_path = next((h for h in file_hrefs if h.endswith(".xml.qti")), None)
    if qti_path is None:
        qti_path = next(
            (h for h in file_hrefs if h != meta_href and h.endswith(".xml")),
            "",
        )

    return TempEntry(
        imscc_id=identifier,
        category="quiz",
        imscc_path=meta_href,
        local_path=f"quizzes/{slug}/{slug}.md",
        title=title,
        metadata={"meta_path": meta_href, "qti_path": qti_path},
    )


def _classify_external_url(
    res: ET.Element, identifier: str, res_type: str, href: str, imscc_dir: Path
) -> TempEntry | None:
    """Classify resource as external URL (imswl_xmlv1p1)."""
    if res_type != "imswl_xmlv1p1":
        return None
    title = _title_from_xml_element(imscc_dir / href, "title") if href else identifier
    url = ""
    target = ""
    window_features = ""
    try:
        wl_tree = ET.parse(imscc_dir / href)
        for el in wl_tree.getroot().iter():
            if _strip_ns(el.tag) == "url":
                url = el.get("href", "")
                target = el.get("target", "")
                window_features = el.get("windowFeatures", "")
                break
    except (OSError, ET.ParseError):
        pass
    meta: dict[str, Any] = {"url": url}
    if target:
        meta["target"] = target
    if window_features:
        meta["window_features"] = window_features
    return TempEntry(
        imscc_id=identifier,
        category="external_url",
        imscc_path=href,
        local_path="",
        title=title,
        metadata=meta,
    )


def _classify_lti(
    res: ET.Element, identifier: str, res_type: str, href: str
) -> TempEntry | None:
    """Classify resource as LTI tool (imsbasiclti_)."""
    if not res_type.startswith("imsbasiclti_"):
        return None
    file_hrefs = [
        f_el.get("href", "")
        for f_el in res
        if _strip_ns(f_el.tag) == "file"
    ]
    return TempEntry(
        imscc_id=identifier,
        category="lti",
        imscc_path=file_hrefs[0] if file_hrefs else href,
        local_path="",
        title=identifier,
    )


def parse_imsmanifest(imscc_dir: Path) -> dict[str, TempEntry]:
    """Parse imsmanifest.xml and return a temp manifest dict.

    Keys are IMSCC resource identifiers.  Only primary content items are
    included (dependencies like topicMeta are excluded from the top-level
    dict but their paths are stored in the metadata of their parent).
    """
    manifest_path = imscc_dir / "imsmanifest.xml"
    tree = ET.parse(manifest_path)
    root = tree.getroot()

    # Find all identifiers that appear only as <dependency> targets — these
    # are secondary resources (e.g. topicMeta) and should not be top-level.
    dependency_ids: set[str] = set()
    for dep in root.iter():
        if _strip_ns(dep.tag) == "dependency":
            ref = dep.get("identifierref")
            if ref:
                dependency_ids.add(ref)

    # Build a quick lookup: identifier → resource element
    resource_map: dict[str, ET.Element] = {}
    for el in root.iter():
        if _strip_ns(el.tag) == "resource":
            rid = el.get("identifier", "")
            if rid:
                resource_map[rid] = el

    result: dict[str, TempEntry] = {}

    for identifier, res in resource_map.items():
        res_type = res.get("type", "")
        href = res.get("href", "")
        intended_use = res.get("intendeduse", "")

        entry: TempEntry | None = None
        entry = entry or _classify_syllabus(res, identifier, res_type, href, intended_use)
        entry = entry or _classify_question_bank(res, identifier, res_type, href, imscc_dir)
        entry = entry or _classify_course_settings(res, identifier, res_type, href)
        entry = entry or _classify_page(res, identifier, res_type, href, imscc_dir)
        entry = entry or _classify_asset(res, identifier, res_type, href)
        entry = entry or _classify_discussion(res, identifier, res_type, href, imscc_dir, resource_map)
        entry = entry or _classify_assignment(res, identifier, res_type, href, imscc_dir)
        entry = entry or _classify_quiz(res, identifier, res_type, href, imscc_dir, resource_map)
        entry = entry or _classify_external_url(res, identifier, res_type, href, imscc_dir)
        entry = entry or _classify_lti(res, identifier, res_type, href)

        if entry is not None:
            result[identifier] = entry
        elif identifier not in dependency_ids and res_type:
            print(f"  WARNING: Unknown resource type '{res_type}' for {identifier!r} — skipping")

    _register_assignment_aliases(result, imscc_dir)
    return result


def _embedded_assignment_id(meta_path: Path) -> str:
    """Return the identifier of the <assignment> embedded in a quiz/topic meta file.

    Graded quizzes (assessment_meta.xml) and graded discussions (topicMeta)
    carry their own Canvas assignment, with an IMSCC identifier distinct from
    the quiz/topic resource.  Canvas's RCE links to them as
    ``$CANVAS_OBJECT_REFERENCE$/assignments/<that id>``.  Returns '' if the
    file has no such element or cannot be read.
    """
    try:
        root = ET.parse(meta_path).getroot()
    except (OSError, ET.ParseError):
        return ""
    for child in root:
        if _strip_ns(child.tag) == "assignment":
            return child.get("identifier", "")
    return ""


def _register_assignment_aliases(result: dict[str, TempEntry], imscc_dir: Path) -> None:
    """Add 'assignment_alias' entries so links to a quiz's/discussion's assignment resolve.

    The alias shares its target's local_path.  Its category is not one any
    converter phase selects, so the target is still converted only once.
    """
    aliases: dict[str, TempEntry] = {}
    for entry in result.values():
        if entry.category not in ("quiz", "discussion"):
            continue
        meta_path = entry.metadata.get("meta_path", "")
        if not meta_path:
            continue
        alias_id = _embedded_assignment_id(imscc_dir / meta_path)
        if alias_id and alias_id not in result:
            aliases[alias_id] = TempEntry(
                imscc_id=alias_id,
                category="assignment_alias",
                imscc_path=entry.imscc_path,
                local_path=entry.local_path,
                title=entry.title,
            )
    result.update(aliases)


# ---------------------------------------------------------------------------
# Group 2: Asset copier
# ---------------------------------------------------------------------------

def copy_assets(imscc_dir: Path, output_dir: Path) -> None:
    """Copy web_resources/ → assets/, preserving subdirectory structure."""
    src_root = imscc_dir / "web_resources"
    if not src_root.exists():
        return
    dst_root = output_dir / "assets"
    for src in sorted(src_root.rglob("*")):
        if src.is_file():
            rel = src.relative_to(src_root)
            dst = dst_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            print(f"Copying asset: assets/{rel}")


# ---------------------------------------------------------------------------
# Group 3: IMSCC link rewriter
# ---------------------------------------------------------------------------

# Matches $CANVAS_OBJECT_REFERENCE$/type/identifier, $WIKI_REFERENCE$/pages/id,
# or $IMS-CC-FILEBASE$/path
_CANVAS_REF_RE = re.compile(
    r'\$(?:CANVAS_OBJECT_REFERENCE|WIKI_REFERENCE)\$/([^/]+)/([^"\'?\s]+?)(?:\?[^"\']*)?(?=["\'\s])',
)
_FILEBASE_RE = re.compile(
    r'\$IMS-CC-FILEBASE\$/([^"\'?\s]+?)(?:\?[^"\']*)?(?=["\'\s])',
)
# Sentinel substituted for a $CANVAS_OBJECT_REFERENCE$ whose id is not in the
# export, so the enclosing <a> can be found and unwrapped afterwards.
_UNRESOLVED_HREF = "MD2CANVAS_UNRESOLVED_REF"
_UNRESOLVED_ANCHOR_RE = re.compile(
    rf"<a\b[^>]*?\bhref=([\"']){_UNRESOLVED_HREF}\1[^>]*>(.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
# Canvas placeholder tokens used in navigation link hrefs
_CANVAS_COURSE_ID_TOKEN_RE = re.compile(r'\$CANVAS_COURSE_ID\$')
_CANVAS_COURSE_REFERENCE_TOKEN_RE = re.compile(r'\$CANVAS_COURSE_REFERENCE\$')


def rewrite_imscc_links(
    html: str,
    temp_manifest: dict[str, TempEntry],
    output_local_path: str,
    course_id: int | str | None = None,
    base_url: str | None = None,
) -> str:
    """Rewrite $CANVAS_OBJECT_REFERENCE$, $IMS-CC-FILEBASE$, and Canvas course tokens.

    output_local_path is the relative output path of the file being converted
    (e.g. 'pages/my-page.md').  Used to compute relative '../' prefix.

    Canvas embeds two placeholder tokens in navigation link hrefs during IMSCC export:
    - $CANVAS_COURSE_REFERENCE$ — the full course base URL; replaced with base_url.
    - $CANVAS_COURSE_ID$        — the numeric course ID; replaced with course_id.

    After replacement the resulting full URLs are matched by
    _replace_canvas_course_url_in_md_files which converts them to snippet references.
    """
    # $CANVAS_COURSE_REFERENCE$ → full base URL (replace first so $CANVAS_COURSE_ID$
    # inside the replacement can be handled on the same pass if needed)
    if base_url is not None:
        html = _CANVAS_COURSE_REFERENCE_TOKEN_RE.sub(base_url, html)
    # $CANVAS_COURSE_ID$ → bare numeric course ID
    if course_id is not None:
        html = _CANVAS_COURSE_ID_TOKEN_RE.sub(str(course_id), html)

    depth = len(Path(output_local_path).parts) - 1
    prefix = "../" * depth  # e.g. '../' for files one dir deep

    def _replace_canvas_ref(m: re.Match) -> str:
        imscc_id = m.group(2)       # e.g. "g_assignment_1"

        entry = temp_manifest.get(imscc_id)
        if entry is None and m.group(1) == "pages":
            # Older RCE links name the page by its URL slug instead of its
            # IMSCC id; the slug is the wiki_content/ file's stem.
            entry = next(
                (e for e in temp_manifest.values()
                 if e.category == "page" and Path(e.imscc_path).stem == imscc_id),
                None,
            )
        if entry is None:
            return _UNRESOLVED_HREF
        return f"{prefix}{entry.local_path}"

    def _unlink(m: re.Match) -> str:
        text = m.group(2)
        plain = re.sub(r"<[^>]+>", "", text).strip()
        print(
            f"  WARNING: {output_local_path}: link {plain!r} points at a Canvas object "
            "that is not in this export — keeping the text, removing the link"
        )
        return text

    def _replace_filebase(m: re.Match) -> str:
        rel_path = unquote(m.group(1))
        return f"{prefix}assets/{rel_path}"

    html = _CANVAS_REF_RE.sub(_replace_canvas_ref, html)
    # Unwrap anchors whose target couldn't be resolved.  Leaving an empty href
    # would make pandoc emit `[text]( "title")`, which `update` then reads as a
    # link to the file's own directory.
    html = _UNRESOLVED_ANCHOR_RE.sub(_unlink, html)
    html = html.replace(_UNRESOLVED_HREF, "")
    html = _FILEBASE_RE.sub(_replace_filebase, html)
    return html


# ---------------------------------------------------------------------------
# Group 4: Page converter
# ---------------------------------------------------------------------------

# Attributes Canvas's RCE injects on <img> tags that have no meaning outside Canvas
_IMG_TAG_RE = re.compile(r"<img\b[^>]*?/?>", re.IGNORECASE | re.DOTALL)
_CANVAS_IMG_ATTRS_RE = re.compile(
    r'\s+(?:api-endpoint|api-returntype|loading|data-api-endpoint|data-api-returntype)'
    r'(?:="[^"]*"|=\'[^\']*\')?',
    re.IGNORECASE,
)


def _strip_canvas_img_attrs(html: str) -> str:
    """Remove Canvas-internal img attributes before Pandoc sees the HTML."""
    def _clean(m: re.Match) -> str:
        return _CANVAS_IMG_ATTRS_RE.sub("", m.group(0))
    return _IMG_TAG_RE.sub(_clean, html)


def _extract_html_body(html: str) -> str:
    """Return the contents of <body>...</body>, or the full string if no body tag."""
    m = re.search(r"<body[^>]*>(.*)</body>", html, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else html.strip()


def _html_meta(html: str, name: str) -> str | None:
    """Return the ``content`` of the named <meta> tag in a wiki_content page.

    Canvas records per-page settings (front_page, workflow_state, ...) as meta
    tags in the page's <head>, not in any of the course_settings XML files.
    """
    head = html.split("</head>", 1)[0]
    m = re.search(
        rf"""<meta\s+name=["']{re.escape(name)}["']\s+content=["']([^"']*)["']""",
        head,
        re.IGNORECASE,
    )
    return m.group(1) if m else None


_IFRAME_RE = re.compile(r"<iframe\b[^>]*>.*?</iframe>", re.IGNORECASE | re.DOTALL)


def _extract_iframes(html: str) -> tuple[str, list[str]]:
    """Replace <iframe> elements with placeholders, returning (html, iframes).

    Pandoc strips iframes during HTML→Markdown conversion.  We pull them out
    first, let Pandoc convert the rest, then re-insert them as raw HTML blocks.
    """
    iframes: list[str] = []

    def _replace(m: re.Match) -> str:
        idx = len(iframes)
        iframes.append(m.group(0))
        return f"IFRAME_PLACEHOLDER_{idx}"

    return _IFRAME_RE.sub(_replace, html), iframes


def _restore_iframes(markdown: str, iframes: list[str]) -> str:
    """Replace IFRAME_PLACEHOLDER_N tokens with raw HTML blocks."""
    for idx, iframe in enumerate(iframes):
        placeholder = f"IFRAME_PLACEHOLDER_{idx}"
        markdown = markdown.replace(placeholder, f"\n\n{iframe}\n\n")
    return markdown


def _simplify_pandoc_attrs(markdown: str) -> str:
    """Strip pandoc's curly-brace attributes down to just id + style.

    Pandoc's markdown writer attaches `{#id .class key="val"}`-style attribute
    blocks after headings, links/images, spans, code, and fenced divs (`:::`).
    Classes and other key=value attributes (Canvas RCE and Word cruft, not
    meaningful outside Canvas) are dropped; `id` is kept since in-document
    anchor links may target it, and `style` is kept since it's user-authored
    formatting. A span or fenced div stripped down to nothing is unwrapped, so
    no bare `[text]` (which renders its brackets) or empty container is left.
    See markdown_cleanup.filter_pandoc_attrs().
    """
    markdown = filter_pandoc_attrs(
        markdown, keep_id_and_style, skip_code_blocks=False, drop_white_text=True
    )
    return re.sub(r"[ \t]+$", "", markdown, flags=re.MULTILINE)


_INLINE_CODE_RE = re.compile(r"(`+)(?:.|\n)+?\1")
_BRACKET_RUN_RE = re.compile(r"\[{2,}")
# A bracket pair still means something when one of these follows its close:
# "(" a link, "[" a reference link, "{" an attribute block that survived
# _simplify_pandoc_attrs().
_MEANINGFUL_AFTER = "({["


def _protected_ranges(text: str) -> list[tuple[int, int]]:
    """Index ranges holding inline code, which must never be rewritten."""
    return [(m.start(), m.end()) for m in _INLINE_CODE_RE.finditer(text)]


def _in_ranges(idx: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= idx < end for start, end in ranges)


def _match_bracket_run(
    text: str, opens: list[int], protected: list[tuple[int, int]]
) -> list[int] | None:
    """Find the closing bracket for each open in a contiguous run.

    Returns closes aligned with `opens` (outermost first), or None if the run
    is not balanced — in which case the caller leaves it alone rather than
    guessing.
    """
    depth = len(opens)
    closes: dict[int, int] = {}
    i = opens[-1] + 1
    while i < len(text):
        ch = text[i]
        if ch not in "[]" or _in_ranges(i, protected) or text[i - 1] == "\\":
            i += 1
            continue
        if ch == "[":
            depth += 1
        else:
            depth -= 1
            if depth < len(opens):
                closes[opens[depth]] = i
            if depth == 0:
                break
        i += 1
    if len(closes) != len(opens):
        return None
    return [closes[o] for o in opens]


def _collapse_redundant_spans(markdown: str) -> str:
    """Collapse bracket nesting left behind when span attributes are stripped.

    Pandoc writes an HTML `<span>`/`<div>` as ``[content]{#id .class}``. Canvas
    wraps exported content in several such elements, so once
    `_simplify_pandoc_attrs()` drops the meaningless ``{.class}`` blocks what
    is left is a run of bare nested brackets carrying no formatting at all::

        [[[[[[[[[text]]]]]]]{#module_sequence_footer_container}]]

    Beyond being noise, this is a performance trap: pandoc parses nested
    bracketed spans by backtracking exponentially — measured at roughly 3x per
    level, so nine levels takes minutes on a file of a few hundred bytes, every
    time anything converts it. This keeps only the pairs that still mean
    something, giving::

        [text]{#module_sequence_footer_container}

    Only *contiguous* runs of two or more ``[`` are considered. Ordinary prose
    (``the value at position [0]``) and a lone leftover ``[text]`` are left
    alone: a single pair is indistinguishable from content the author wrote,
    and it costs nothing to parse. Fenced code blocks and inline code spans are
    skipped outright, since ``a[i][j]`` is real content in a programming course.
    """

    def _collapse(segment: str) -> str:
        protected = _protected_ranges(segment)
        drop: set[int] = set()
        pos = 0
        while True:
            m = _BRACKET_RUN_RE.search(segment, pos)
            if m is None:
                break
            pos = m.end()
            start = m.start()
            if _in_ranges(start, protected) or (start and segment[start - 1] == "\\"):
                continue
            opens = list(range(start, m.end()))
            closes = _match_bracket_run(segment, opens, protected)
            if closes is None:
                continue
            for open_idx, close_idx in zip(opens, closes):
                after = close_idx + 1
                if after < len(segment) and segment[after] in _MEANINGFUL_AFTER:
                    continue
                drop.add(open_idx)
                drop.add(close_idx)
        if not drop:
            return segment
        return "".join(c for i, c in enumerate(segment) if i not in drop)

    return apply_outside_fences(markdown, _collapse)


_OPEN_DIV_RE = re.compile(r"<div(?:\s[^>]*)?>", re.IGNORECASE)
_DIV_TAG_RE = re.compile(r"</?div(?:\s[^>]*)?>", re.IGNORECASE)


def _inner_divs_balanced(html: str) -> bool:
    """Return True if <div> tags in *html* are properly nested (depth never goes negative)."""
    depth = 0
    for m in _DIV_TAG_RE.finditer(html):
        if m.group().startswith("</"):
            depth -= 1
            if depth < 0:
                return False
        else:
            depth += 1
    return depth == 0


def _unwrap_outer_divs(html: str) -> str:
    """Strip meaningless outer <div> wrappers that Canvas adds around content."""
    while True:
        stripped = html.strip()
        m_open = _OPEN_DIV_RE.match(stripped)
        if not m_open:
            break
        if not stripped.endswith("</div>"):
            break
        inner = stripped[m_open.end():-len("</div>")]
        if not _inner_divs_balanced(inner):
            break
        html = inner
    return html


#: Pandoc's Markdown writer with every table format except pipe tables turned
#: off. Grid, simple and multiline tables pad each cell to a fixed width, and
#: _simplify_pandoc_attrs() then shortens cell text by deleting `{...}` blocks
#: and unwrapping `[...]{style}` spans, so the `|` separators stop lining up
#: with the borders and pandoc reads each row as one merged cell. Pipe tables
#: don't depend on alignment. A table a pipe table can't express (a cell with
#: several paragraphs, a list or a heading; a merged cell) comes out as a raw
#: HTML <table> instead, which can't be misaligned either.
_PANDOC_TO_MARKDOWN = "markdown-grid_tables-simple_tables-multiline_tables"


def _html_to_markdown(html: str) -> str:
    html = _strip_canvas_img_attrs(html)
    html = _unwrap_outer_divs(html)
    html, iframes = _extract_iframes(html)
    md = pypandoc.convert_text(
        html,
        to=_PANDOC_TO_MARKDOWN,
        format="html",
        extra_args=["--wrap=none"],
    )
    md = _simplify_pandoc_attrs(md)
    md = _collapse_redundant_spans(md)
    md = repair_prose(md)
    if iframes:
        md = _restore_iframes(md, iframes)
    return md


_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s", re.MULTILINE)
_ATX_H1_RE = re.compile(r"^#\s", re.MULTILINE)


def _shift_headings_down(markdown: str, context: str = "") -> str:
    """Increase every ATX heading level by one, but only when an H1 is present.

    Canvas LMS silently converts H1 to a styled paragraph (which breaks screen
    readers), so imported content must not start at H1.  Canvas itself already
    prevents H1s in its exported content, so in the common case there is nothing
    to do and headings keep their original levels (an H2 stays an H2).  Only when
    an H1 *does* slip through do we shift the whole document down by one level so
    the H1 becomes an H2.

    When shifting, existing H6 headings cannot be shifted further; a warning is
    printed and they are left at H6.
    """
    if not _ATX_H1_RE.search(markdown):
        return markdown

    has_h6 = False

    def _bump(m: re.Match) -> str:
        nonlocal has_h6
        hashes = m.group(1)
        if len(hashes) >= 6:
            has_h6 = True
            return m.group(0)
        return "#" + hashes + " "

    result = _ATX_HEADING_RE.sub(_bump, markdown)
    if has_h6:
        label = f" in {context}" if context else ""
        print(f"  WARNING: H6 heading found{label}; cannot shift deeper — left at H6")
    return result


def convert_page(ctx: ImportContext, entry: TempEntry) -> None:
    """Convert a wiki_content page HTML file to pages/{stem}.md."""
    html_path = ctx.imscc_dir / entry.imscc_path
    raw_html = html_path.read_text(encoding="utf-8", errors="replace")

    if (_html_meta(raw_html, "front_page") or "").lower() == "true":
        if ctx.front_page and ctx.front_page != entry.local_path:
            print(
                f"  WARNING: more than one page is marked front_page; keeping "
                f"{ctx.front_page}, ignoring {entry.local_path}"
            )
        else:
            ctx.front_page = entry.local_path

    body_html = _extract_html_body(raw_html)
    body_html = rewrite_imscc_links(body_html, ctx.temp_manifest, entry.local_path, ctx.course_id, ctx.base_url)
    markdown = _html_to_markdown(body_html)
    markdown = _shift_headings_down(markdown, entry.local_path)

    frontmatter = _build_frontmatter({"title": entry.title, "published": True})
    out_path = ctx.output_dir / entry.local_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(frontmatter + "\n" + markdown + "\n", encoding="utf-8")
    print(f"Converting page: {entry.local_path}")


# ---------------------------------------------------------------------------
# Group 5: Assignment converter
# ---------------------------------------------------------------------------

def parse_assignment_settings(xml_path: Path) -> dict[str, Any]:
    """Extract frontmatter fields from assignment_settings.xml."""
    tree = ET.parse(xml_path)
    root = tree.getroot()

    def _ns(el: ET.Element) -> str:
        if el.tag.startswith("{"):
            return el.tag.split("}")[0][1:]
        return ""

    def _text(tag: str) -> str:
        ns_uri = _ns(root)
        el = root.find(f".//{{{ns_uri}}}{tag}") if ns_uri else None
        if el is None:
            el = root.find(f".//{tag}")
        return (el.text or "").strip() if el is not None else ""

    def _bool(tag: str) -> bool | None:
        raw = _text(tag)
        if raw.lower() == "true":
            return True
        if raw.lower() == "false":
            return False
        return None

    def _int(tag: str) -> int | None:
        raw = _text(tag)
        try:
            return int(raw) if raw else None
        except ValueError:
            return None

    title = _text("title")
    points_raw = _text("points_possible")
    due_at = _text("due_at") or None
    lock_at = _text("lock_at") or None
    unlock_at = _text("unlock_at") or None
    submission_types_raw = _text("submission_types")
    grading_type = _text("grading_type") or None
    workflow = _text("workflow_state")

    points: float | None = None
    if points_raw:
        try:
            points = float(points_raw)
        except ValueError:
            pass

    submission_types: list[str] = (
        [s.strip() for s in submission_types_raw.split(",") if s.strip()]
        if submission_types_raw
        else []
    )

    result: dict[str, Any] = {
        "title": title,
        "published": workflow == "published",
        "points_possible": points,
        "due_at": due_at,
        "lock_at": lock_at,
        "unlock_at": unlock_at,
        "submission_types": submission_types,
        "grading_type": grading_type,
    }

    # Assignment group + rubric association (resolved from IMSCC identifierrefs
    # to Canvas titles by convert_assignment(), which has access to the maps)
    group_ref = _text("assignment_group_identifierref") or None
    if group_ref:
        result["assignment_group_identifierref"] = group_ref
    rubric_ref = _text("rubric_identifierref") or None
    if rubric_ref:
        result["rubric_identifierref"] = rubric_ref
        use_for_grading = _bool("rubric_use_for_grading")
        if use_for_grading is not None:
            result["use_for_grading"] = use_for_grading

    # Group assignment. Canvas exports the group set/group category by name
    # (<group_category>), never by ID; sync resolves the name per course.
    if _bool("has_group_category"):
        group_cat = _text("group_category")
        if group_cat:
            result["group_category_id"] = group_cat
    for bool_tag in ("grade_group_students_individually", "omit_from_final_grade"):
        val = _bool(bool_tag)
        if val:
            result[bool_tag] = val

    # Anonymous / moderated grading
    for bool_tag in ("anonymous_grading", "moderated_grading",
                     "grader_comments_visible_to_graders",
                     "graders_anonymous_to_graders",
                     "grader_names_visible_to_final_grader"):
        val = _bool(bool_tag)
        if val:
            result[bool_tag] = val
    grader_count = _int("grader_count")
    if grader_count:
        result["grader_count"] = grader_count
    final_grader = _int("final_grader_id")
    if final_grader:
        result["final_grader_id"] = final_grader

    # Peer reviews
    for bool_tag in ("peer_reviews", "automatic_peer_reviews",
                     "anonymous_peer_reviews", "intra_group_peer_reviews"):
        val = _bool(bool_tag)
        if val:
            result[bool_tag] = val
    peer_count = _int("peer_review_count")
    if peer_count:
        result["peer_review_count"] = peer_count
    peer_assign_at = _text("peer_reviews_assign_at") or None
    if peer_assign_at:
        result["peer_reviews_assign_at"] = peer_assign_at

    return result


_DATE_KEYS = ("unlock_at", "due_at", "lock_at")
#: A checkpointed discussion's due_dates keys, in the order they are written.
_CHECKPOINT_DATE_KEYS = checkpoints_lib.SYMBOLIC_KEYS


def _extract_date_fields(fm_fields: dict[str, Any]) -> dict[str, Any]:
    """Pop date fields from fm_fields and return them separately."""
    return {k: fm_fields.pop(k) for k in _DATE_KEYS if k in fm_fields}


def _collect_due_date(
    collector: list[dict[str, Any]] | None,
    title: str,
    content_type: str,
    date_fields: dict[str, Any],
    keys: tuple[str, ...] = _DATE_KEYS,
) -> None:
    """Append a due_dates entry to *collector* if any date field has a value.

    ``keys`` are the entry's date keys: ``_DATE_KEYS``, or
    ``_CHECKPOINT_DATE_KEYS`` for a checkpointed discussion.
    """
    if collector is None:
        return
    if not any(date_fields.get(k) for k in keys):
        return
    entry: dict[str, Any] = {"name": title, "type": content_type}
    for k in keys:
        entry[k] = date_fields.get(k) or ""
    collector.append(entry)


def _resolve_assignment_group_and_rubric(
    ctx: ImportContext, fm_fields: dict[str, Any], local_path: str
) -> None:
    """Resolve assignment_group_identifierref/rubric_identifierref to Canvas
    titles (in-place on *fm_fields*), matching the `assignment_group_id` /
    `rubric` / `use_for_grading` frontmatter keys `sync.py` expects."""
    group_ref = fm_fields.pop("assignment_group_identifierref", None)
    if group_ref:
        group_title = ctx.assignment_group_titles.get(group_ref)
        if group_title:
            fm_fields["assignment_group_id"] = group_title
        else:
            print(
                f"  WARNING: {local_path}: assignment group ref '{group_ref}' "
                "not found in assignment_groups.xml"
            )

    rubric_ref = fm_fields.pop("rubric_identifierref", None)
    use_for_grading = fm_fields.pop("use_for_grading", None)
    if rubric_ref:
        rubric_title = ctx.rubric_titles.get(rubric_ref)
        if rubric_title:
            fm_fields["rubric"] = rubric_title
            if use_for_grading is not None:
                fm_fields["use_for_grading"] = use_for_grading
        else:
            print(
                f"  WARNING: {local_path}: rubric ref '{rubric_ref}' "
                "not found in rubrics.xml"
            )


def _note_group_category(ctx: ImportContext, fm_fields: dict[str, Any]) -> None:
    """Remember the group set/group category an imported item uses."""
    name = fm_fields.get("group_category_id")
    if isinstance(name, str) and name not in ctx.group_categories:
        ctx.group_categories.append(name)


def convert_assignment(ctx: ImportContext, entry: TempEntry) -> None:
    """Convert an assignment HTML + settings XML to assignments/{stem}.md."""
    settings_path = ctx.imscc_dir / entry.metadata["settings_path"]
    fm_fields = parse_assignment_settings(settings_path)
    _resolve_assignment_group_and_rubric(ctx, fm_fields, entry.local_path)
    _note_group_category(ctx, fm_fields)

    date_fields = _extract_date_fields(fm_fields)
    _collect_due_date(ctx.due_dates_collector, fm_fields.get("title", ""), "assignment", date_fields)

    html_path = ctx.imscc_dir / entry.imscc_path
    raw_html = html_path.read_text(encoding="utf-8", errors="replace")
    body_html = _extract_html_body(raw_html)
    body_html = rewrite_imscc_links(body_html, ctx.temp_manifest, entry.local_path, ctx.course_id, ctx.base_url)
    markdown = _html_to_markdown(body_html)
    markdown = _shift_headings_down(markdown, entry.local_path)

    frontmatter = _build_frontmatter(
        fm_fields,
        commented_fields=date_fields if date_fields else None,
        comment_note="Due dates are managed centrally in course_settings/course_settings.toml",
    )
    out_path = ctx.output_dir / entry.local_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(frontmatter + "\n" + markdown + "\n", encoding="utf-8")
    print(f"Converting assignment: {entry.local_path}")


# ---------------------------------------------------------------------------
# Group 6: Discussion converter
# ---------------------------------------------------------------------------

def parse_topic_meta(xml_path: Path) -> dict[str, Any]:
    """Extract frontmatter fields from a topicMeta XML file."""
    tree = ET.parse(xml_path)
    root = tree.getroot()
    ns = _xml_ns(root)

    title = _el_text(root, "title", ns)
    workflow = _el_text(root, "workflow_state", ns)
    topic_type = _el_text(root, "type", ns)
    require_initial = _el_text(root, "require_initial_post", ns)

    result: dict[str, Any] = {
        "title": title,
        "published": workflow == "active",
        "is_announcement": topic_type == "announcement",
        "require_initial_post": require_initial.lower() == "true" if require_initial else False,
    }

    # Group discussion: the topic-level elements (a graded discussion's nested
    # <assignment> carries its own has_group_category, which is not the one
    # Canvas uses for the topic). Exported by name, never by ID.
    if _el_text(root, "has_group_category", ns).lower() == "true":
        group_cat = _el_text(root, "group_category", ns)
        if group_cat:
            result["group_category_id"] = group_cat

    # graded discussion — pick up points/due_at from embedded <assignment>
    assignment_el = (
        root.find(f"{{{ns}}}assignment") if ns else root.find("assignment")
    )
    if assignment_el is not None:
        pts_raw = _el_text(assignment_el, "points_possible", ns)
        result["points_possible"] = float(pts_raw) if pts_raw else None
        result["due_at"] = _el_text(assignment_el, "due_at", ns) or None
        result["lock_at"] = _el_text(assignment_el, "lock_at", ns) or None
        result["unlock_at"] = _el_text(assignment_el, "unlock_at", ns) or None
        if _el_text(assignment_el, "omit_from_final_grade", ns).lower() == "true":
            result["omit_from_final_grade"] = True
        group_ref = _el_text(assignment_el, "assignment_group_identifierref", ns) or None
        if group_ref:
            result["assignment_group_identifierref"] = group_ref
        rubric_ref = _el_text(assignment_el, "rubric_identifierref", ns) or None
        if rubric_ref:
            result["rubric_identifierref"] = rubric_ref
            use_for_grading_raw = _el_text(assignment_el, "rubric_use_for_grading", ns)
            if use_for_grading_raw:
                result["use_for_grading"] = use_for_grading_raw.lower() == "true"
        block = _parse_checkpoints(root, assignment_el, ns)
        if block is not None:
            # A checkpointed discussion: the parent's points are the sum and
            # it has no due date of its own (see checkpoints.py).
            result.pop("points_possible", None)
            result.pop("due_at", None)
            result[checkpoints_lib.KEY] = block

    return result


def _parse_checkpoints(
    root: ET.Element, assignment_el: ET.Element, ns: str
) -> dict[str, Any] | None:
    """The ``checkpoints`` frontmatter block of a checkpointed discussion, or None.

    Canvas exports the two checkpoints as ``<sub_assignment tag=...>`` elements
    (each a full set of assignment fields) inside ``<sub_assignments>`` in the
    topic's ``<assignment>``, and the number of required replies as the
    topic-level ``<reply_to_entry_required_count>``. Each checkpoint's
    ``due_at`` is returned under ``_due_at``; the caller moves it to due_dates.
    """
    container = assignment_el.find(f"{{{ns}}}sub_assignments" if ns else "sub_assignments")
    if container is None:
        return None
    by_tag: dict[str, ET.Element] = {}
    for sub in container.findall(f"{{{ns}}}sub_assignment" if ns else "sub_assignment"):
        by_tag.setdefault(sub.get("tag", ""), sub)
    names = {tag: name for name, tag in checkpoints_lib.CANVAS_TAGS.items()}
    if set(names) - set(by_tag):
        return None
    block: dict[str, Any] = {}
    for tag, name in sorted(names.items(), key=lambda kv: kv[1] != checkpoints_lib.REPLY_TO_TOPIC):
        sub = by_tag[tag]
        pts_raw = _el_text(sub, "points_possible", ns)
        entry: dict[str, Any] = {"points_possible": float(pts_raw) if pts_raw else 0.0}
        if name == checkpoints_lib.REPLY_TO_OTHERS:
            count_raw = _el_text(root, "reply_to_entry_required_count", ns)
            entry["replies_required"] = int(count_raw) if count_raw.isdigit() and int(count_raw) > 0 else 1
        entry["_due_at"] = _el_text(sub, "due_at", ns) or None
        block[name] = entry
    return block


def _xml_ns(element: ET.Element) -> str:
    """Return the namespace URI of the root element, or empty string."""
    if element.tag.startswith("{"):
        return element.tag.split("}")[0][1:]
    return ""


def _read_topic_body(ctx: ImportContext, entry: TempEntry) -> str:
    """Read an imsdt topic <text> body → Markdown, appending any attachments.

    Shared by discussions and announcements: decodes the HTML body, rewrites
    internal IMSCC links, converts to Markdown, shifts headings, and — if the
    topic carries an ``<attachments>`` block (spec §4.7) — appends a
    ``## Attachments`` section linking each file under ``assets/``.
    """
    topic_tree = ET.parse(ctx.imscc_dir / entry.imscc_path)
    topic_root = topic_tree.getroot()
    ns = _xml_ns(topic_root)
    text_el = (
        topic_root.find(f"{{{ns}}}text") if ns else topic_root.find("text")
    )
    body_html = (text_el.text or "") if text_el is not None else ""

    body_html = rewrite_imscc_links(body_html, ctx.temp_manifest, entry.local_path, ctx.course_id, ctx.base_url)
    markdown = _html_to_markdown(body_html)
    markdown = _shift_headings_down(markdown, entry.local_path)

    # Extract attachments (spec §4.7)
    attach_el = (
        topic_root.find(f"{{{ns}}}attachments") if ns else topic_root.find("attachments")
    )
    if attach_el is not None:
        attach_tag = f"{{{ns}}}attachment" if ns else "attachment"
        hrefs = [a.get("href", "") for a in attach_el.findall(attach_tag) if a.get("href")]
        if hrefs:
            depth = len(Path(entry.local_path).parts) - 1
            rel_prefix = "../" * depth
            lines = [markdown.rstrip(), "", "## Attachments", ""]
            for href in hrefs:
                filename = Path(href).name
                lines.append(f"- [{filename}]({rel_prefix}assets/{href})")
            markdown = "\n".join(lines)

    return markdown


def convert_discussion(ctx: ImportContext, entry: TempEntry) -> None:
    """Convert a discussion topic + topicMeta to discussions/{slug}.md."""
    meta_path_str = entry.metadata.get("meta_path", "")
    if not meta_path_str:
        print(f"  WARNING: No topicMeta found for discussion {entry.imscc_id!r} — skipping")
        return

    fm_fields = parse_topic_meta(ctx.imscc_dir / meta_path_str)

    if fm_fields.pop("is_announcement", False):
        print(f"  WARNING: Skipping announcement: {entry.title!r}")
        return

    _resolve_assignment_group_and_rubric(ctx, fm_fields, entry.local_path)
    _note_group_category(ctx, fm_fields)

    date_fields = _extract_date_fields(fm_fields)
    date_keys = _DATE_KEYS
    block = fm_fields.get(checkpoints_lib.KEY)
    if isinstance(block, dict):
        # Checkpoint due dates go to due_dates like due_at does, and stay in
        # the block as commented-out lines.
        date_keys = _CHECKPOINT_DATE_KEYS
        for name, key in (
            (checkpoints_lib.REPLY_TO_TOPIC, checkpoints_lib.REPLY_TO_TOPIC_DUE),
            (checkpoints_lib.REPLY_TO_OTHERS, checkpoints_lib.REPLY_TO_OTHERS_DUE),
        ):
            due = block[name].pop("_due_at", None)
            if due:
                date_fields[key] = due
                block[name]["#due_at"] = due
    _collect_due_date(
        ctx.due_dates_collector, fm_fields.get("title", ""), "discussion", date_fields, date_keys
    )

    markdown = _read_topic_body(ctx, entry)

    commented = {k: v for k, v in date_fields.items() if k in _DATE_KEYS}
    frontmatter = _build_frontmatter(
        fm_fields,
        commented_fields=commented if date_fields else None,
        comment_note="Due dates are managed centrally in course_settings/course_settings.toml",
    )
    out_path = ctx.output_dir / entry.local_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(frontmatter + "\n" + markdown + "\n", encoding="utf-8")
    print(f"Converting discussion: {entry.local_path}")


# ---------------------------------------------------------------------------
# Group 6a: Announcement converter
# ---------------------------------------------------------------------------

# topicMeta tags that never appear in the generated frontmatter: `title` is
# promoted to an active field, and `position` is dropped entirely — Canvas orders
# announcements by post date, not position, so surfacing it would falsely imply
# announcement ordering is controllable from the repo.  `published` is
# intentionally not sourced from workflow_state — imported announcements are
# always created unpublished so they can be published by hand when the time is right.
_ANNOUNCEMENT_OMIT_TAGS = ("title", "position")


def parse_announcement_meta(xml_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Parse an announcement topicMeta into (active, commented) frontmatter dicts.

    Active fields: ``title`` and ``published`` (forced to ``False`` on import).
    Every other leaf element in the topicMeta (``type``, ``workflow_state``,
    ``discussion_type``, ``delayed_post_at``, ``posted_at``, …) is returned as a
    commented field: the original export values are preserved for reference, and
    the ones Canvas actually accepts (see ``ANNOUNCEMENT_SETTABLE_FIELDS``) take
    effect if the user uncomments them.  ``position`` is dropped entirely.
    """
    root = ET.parse(xml_path).getroot()
    ns = _xml_ns(root)

    active: dict[str, Any] = {"title": _el_text(root, "title", ns), "published": False}

    commented: dict[str, Any] = {}
    for child in root:
        tag = _strip_ns(child.tag)
        # Skip omitted tags and non-leaf containers (e.g. a nested <assignment>).
        if tag in _ANNOUNCEMENT_OMIT_TAGS or len(child) > 0:
            continue
        text = (child.text or "").strip()
        if text:
            commented[tag] = text
    return active, commented


def convert_announcement(ctx: ImportContext, entry: TempEntry) -> None:
    """Convert an announcement topic + topicMeta to announcements/{slug}.md.

    Only the announcement body itself is imported — any student replies, likes,
    or comments are never part of an IMSCC export, so there is nothing to drop.
    The announcement is written with ``published: false`` so `update` creates it
    in Canvas unpublished until it is manually published later.
    """
    meta_path_str = entry.metadata.get("meta_path", "")
    if not meta_path_str:
        print(f"  WARNING: No topicMeta found for announcement {entry.imscc_id!r} — skipping")
        return

    active, commented = parse_announcement_meta(ctx.imscc_dir / meta_path_str)
    markdown = _read_topic_body(ctx, entry)

    frontmatter = _build_frontmatter(
        active,
        commented_fields=commented or None,
        comment_note=(
            "Original Canvas export metadata (commented out). Uncomment a supported "
            "announcement setting — delayed_post_at, lock_at, locked, discussion_type, "
            "require_initial_post, allow_rating, only_graders_can_rate, sort_by_rating, "
            "podcast_enabled, pinned — to apply it on upload; the rest are reference-only."
        ),
    )
    out_path = ctx.output_dir / entry.local_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(frontmatter + "\n" + markdown + "\n", encoding="utf-8")
    print(f"Converting announcement: {entry.local_path}")


# ---------------------------------------------------------------------------
# Group 6b: Quiz converter
# ---------------------------------------------------------------------------

def parse_quiz_meta(meta_path: Path) -> tuple[dict[str, Any], str]:
    """Extract frontmatter fields from assessment_meta.xml."""
    if not meta_path.exists():
        return {}, ""
    try:
        tree = ET.parse(meta_path)
        root = tree.getroot()
        ns = _xml_ns(root)

        title = _el_text(root, "title", ns)
        workflow = _el_text(root, "workflow_state", ns)
        quiz_type = _el_text(root, "quiz_type", ns) or "assignment"
        pts_raw = _el_text(root, "points_possible", ns)
        time_raw = _el_text(root, "time_limit", ns)
        attempts_raw = _el_text(root, "allowed_attempts", ns)
        shuffle_raw = _el_text(root, "shuffle_answers", ns)
        show_correct_raw = _el_text(root, "show_correct_answers", ns)
        desc_raw = _el_text(root, "description", ns)

        result: dict[str, Any] = {
            "title": title,
            "published": workflow == "published",
            "quiz_type": quiz_type,
        }
        if pts_raw:
            try:
                result["points_possible"] = float(pts_raw)
            except ValueError:
                pass
        if time_raw:
            try:
                result["time_limit"] = int(time_raw)
            except ValueError:
                pass
        if attempts_raw:
            try:
                result["allowed_attempts"] = int(attempts_raw)
            except ValueError:
                pass
        if shuffle_raw:
            result["shuffle_answers"] = shuffle_raw.lower() == "true"
        if show_correct_raw:
            result["show_correct_answers"] = show_correct_raw.lower() == "true"
        if _el_text(root, "omit_from_final_grade", ns).lower() == "true":
            result["omit_from_final_grade"] = True
        group_ref = _el_text(root, "assignment_group_identifierref", ns) or None
        if group_ref:
            result["assignment_group_identifierref"] = group_ref
        for date_key in _DATE_KEYS:
            val = _el_text(root, date_key, ns)
            if val:
                result[date_key] = val
        return result, (desc_raw or "")
    except (OSError, ET.ParseError):
        return {}, ""


def _qti_text(el: ET.Element) -> str:
    """Get text content from a QTI mattext element, stripping the namespace."""
    for mat in el.iter():
        if _strip_ns(mat.tag) == "mattext" and mat.text:
            return mat.text.strip()
    return ""


_CC_PROFILE_MAP: dict[str, str] = {
    "cc.multiple_choice.v0p1": "multiple_choice_question",
    "cc.true_false.v0p1": "true_false_question",
    "cc.essay.v0p1": "essay_question",
    "cc.multiple_response.v0p1": "multiple_answers_question",
    "cc.fib.v0p1": "fill_in_blank_question",
    "cc.pattern_match.v0p1": "pattern_match_question",
}

_SUPPORTED_QUESTION_TYPES = frozenset({
    "multiple_choice_question",
    "true_false_question",
    "essay_question",
    "multiple_answers_question",
    "fill_in_blank_question",
    "pattern_match_question",
})


def _choice_labels(item_el: ET.Element) -> list[tuple[str, str]]:
    """(ident, text) of every response_label in the item's render_choice."""
    answers: list[tuple[str, str]] = []
    for rl_el in item_el.iter():
        if _strip_ns(rl_el.tag) == "render_choice":
            for label_el in rl_el:
                if _strip_ns(label_el.tag) == "response_label":
                    ident = label_el.get("ident", "")
                    text = _qti_text(label_el)
                    answers.append((ident, text))
    return answers


def _extract_choice_answers(item_el: ET.Element) -> tuple[list[tuple[str, str]], str]:
    """Extract answers and correct identifier for multiple choice and true/false."""
    answers = _choice_labels(item_el)
    correct_ident: str = ""
    for cond_el in item_el.iter():
        if _strip_ns(cond_el.tag) == "varequal":
            correct_ident = (cond_el.text or "").strip()
            break
    return answers, correct_ident


def _extract_multiple_answers(item_el: ET.Element) -> tuple[list[tuple[str, str]], list[str]]:
    """Extract answers and correct identifiers for multiple answers."""
    answers = _choice_labels(item_el)
    correct_idents: list[str] = []
    for cond_el in item_el.iter():
        if _strip_ns(cond_el.tag) == "and":
            for child in cond_el:
                if _strip_ns(child.tag) == "varequal":
                    ident = (child.text or "").strip()
                    if ident:
                        correct_idents.append(ident)
            break
    return answers, correct_idents


def _extract_fib_answers(item_el: ET.Element) -> list[str]:
    """Extract answers for fill-in-the-blank question."""
    fib_answers: list[str] = []
    for cond_el in item_el.iter():
        if _strip_ns(cond_el.tag) == "varequal":
            ans = (cond_el.text or "").strip()
            if ans:
                fib_answers.append(ans)
    return fib_answers


def _extract_pattern_answers(item_el: ET.Element) -> list[str]:
    """Extract pattern answers for pattern match question."""
    pattern_answers: list[str] = []
    for cond_el in item_el.iter():
        if _strip_ns(cond_el.tag) == "varsubstring":
            pat = (cond_el.text or "").strip()
            if pat:
                pattern_answers.append(pat)
    return pattern_answers


def _extract_feedback(item_el: ET.Element) -> tuple[dict[str, str], str]:
    """Extract feedback and sample solution from itemfeedback elements."""
    feedback: dict[str, str] = {}
    solution: str = ""
    for fb_el in item_el:
        if _strip_ns(fb_el.tag) != "itemfeedback":
            continue
        fb_ident = fb_el.get("ident", "")
        if not fb_ident:
            continue
        if fb_ident == "solution":
            fb_text = _qti_text(fb_el)
            if fb_text:
                solution = fb_text
        else:
            fb_text = _qti_text(fb_el)
            if fb_text:
                feedback[fb_ident] = fb_text
    return feedback, solution


def _parse_qti_items(root_el: ET.Element) -> list[dict[str, Any]]:
    """Parse all <item> elements under root_el and return question dicts.

    Handles multiple_choice, true_false, essay, multiple_answers,
    fill_in_blank, pattern_match question types; extracts itemfeedback,
    sample solutions, and original_answer_ids.
    """
    questions: list[dict[str, Any]] = []

    for item_el in root_el.iter():
        if _strip_ns(item_el.tag) != "item":
            continue

        title = item_el.get("title", "")

        question_type = "essay_question"
        points: float = 0.0
        original_answer_ids: list[int] = []

        for field_el in item_el.iter():
            if _strip_ns(field_el.tag) != "qtimetadatafield":
                continue
            label_el = next(
                (c for c in field_el if _strip_ns(c.tag) == "fieldlabel"), None
            )
            entry_el = next(
                (c for c in field_el if _strip_ns(c.tag) == "fieldentry"), None
            )
            if label_el is None or entry_el is None:
                continue
            label = (label_el.text or "").strip()
            entry = (entry_el.text or "").strip()
            if label == "question_type":
                question_type = entry
            elif label == "cc_profile":
                question_type = _CC_PROFILE_MAP.get(entry, question_type)
            elif label == "points_possible":
                try:
                    points = float(entry)
                except ValueError:
                    pass
            elif label == "original_answer_ids" and entry:
                for id_str in entry.split(","):
                    try:
                        original_answer_ids.append(int(id_str.strip()))
                    except ValueError:
                        pass

        if question_type not in _SUPPORTED_QUESTION_TYPES:
            print(f"  WARNING: Skipping unsupported question type {question_type!r}: {title!r}")
            continue

        # Question text (from <presentation><material>)
        question_text = ""
        for pres_el in item_el:
            if _strip_ns(pres_el.tag) != "presentation":
                continue
            for mat_el in pres_el:
                if _strip_ns(mat_el.tag) == "material":
                    question_text = _qti_text(mat_el)
                    break
            break

        # Type-specific answer extraction
        answers: list[tuple[str, str]] = []
        correct_ident: str = ""
        correct_idents: list[str] = []
        fib_answers: list[str] = []
        match_type: str = ""

        if question_type in ("multiple_choice_question", "true_false_question"):
            answers, correct_ident = _extract_choice_answers(item_el)
        elif question_type == "multiple_answers_question":
            answers, correct_idents = _extract_multiple_answers(item_el)
        elif question_type == "fill_in_blank_question":
            fib_answers = _extract_fib_answers(item_el)
        elif question_type == "pattern_match_question":
            match_type = "substring"
            fib_answers = _extract_pattern_answers(item_el)

        feedback, solution = _extract_feedback(item_el)

        q_slug = _slugify(title) if title else f"question-{len(questions) + 1}"

        questions.append({
            "title": title,
            "question_type": question_type,
            "points_possible": points,
            "question_text": question_text,
            "answers": answers,
            "correct_ident": correct_ident,
            "correct_idents": correct_idents,
            "fib_answers": fib_answers,
            "match_type": match_type,
            "original_answer_ids": original_answer_ids,
            "feedback": feedback,
            "solution": solution,
            "slug": q_slug,
        })

    return questions


def parse_qti_questions(qti_path: Path) -> list[dict[str, Any]]:
    """Parse a QTI 1.2 XML file and return a list of question dicts."""
    if not qti_path.exists():
        return []
    try:
        tree = ET.parse(qti_path)
        root = tree.getroot()
    except (OSError, ET.ParseError) as e:
        print(f"  WARNING: Could not parse QTI file {qti_path}: {e}")
        return []
    return _parse_qti_items(root)


def _write_true_false_body(
    q: dict[str, Any], fm_fields: dict[str, Any], answers: list[tuple[str, str]], body_lines: list[str]
) -> None:
    """Add true/false question-specific fields to frontmatter."""
    correct_ident: str = q.get("correct_ident", "")
    correct_val: Any = None
    for ident, text in answers:
        if ident == correct_ident:
            correct_val = text.lower() == "true"
            break
    if correct_val is None and correct_ident:
        correct_val = True
    fm_fields["correct"] = correct_val


def _write_multiple_choice_body(
    q: dict[str, Any], fm_fields: dict[str, Any], answers: list[tuple[str, str]], body_lines: list[str]
) -> None:
    """Add multiple choice question-specific fields and answers to body."""
    correct_ident: str = q.get("correct_ident", "")
    correct_idx: int | None = None
    for i, (ident, _) in enumerate(answers, start=1):
        if ident == correct_ident:
            correct_idx = i
            break
    fm_fields["correct"] = correct_idx
    body_lines.append("# Answers")
    body_lines.append("")
    for _, text in answers:
        answer_md = _html_to_markdown(text).strip() if text else ""
        body_lines.append(f"1. {answer_md}")


def _write_multiple_answers_body(
    q: dict[str, Any], fm_fields: dict[str, Any], answers: list[tuple[str, str]], body_lines: list[str]
) -> None:
    """Add multiple answers question-specific fields and answers to body."""
    correct_idents_set = set(q.get("correct_idents", []))
    correct_indices = [
        i for i, (ident, _) in enumerate(answers, start=1)
        if ident in correct_idents_set
    ]
    fm_fields["correct"] = correct_indices
    body_lines.append("# Answers")
    body_lines.append("")
    for _, text in answers:
        answer_md = _html_to_markdown(text).strip() if text else ""
        body_lines.append(f"1. {answer_md}")


def _write_fib_body(q: dict[str, Any], fm_fields: dict[str, Any]) -> None:
    """Add fill-in-the-blank question-specific fields."""
    fm_fields["answers"] = q.get("fib_answers", [])


def _write_pattern_body(q: dict[str, Any], fm_fields: dict[str, Any]) -> None:
    """Add pattern match question-specific fields."""
    fm_fields["answers"] = q.get("fib_answers", [])
    fm_fields["match_type"] = "substring"


def _write_feedback_section(
    feedback: dict[str, str], answers: list[tuple[str, str]], body_lines: list[str]
) -> None:
    """Add feedback section to question body."""
    if not feedback:
        return
    body_lines.extend(["", "# Feedback", ""])
    if "general_fb" in feedback:
        fb_md = _html_to_markdown(feedback["general_fb"]).strip()
        body_lines.extend(["## General", "", fb_md, ""])
    if "correct_fb" in feedback:
        fb_md = _html_to_markdown(feedback["correct_fb"]).strip()
        body_lines.extend(["## Correct", "", fb_md, ""])
    if "general_incorrect_fb" in feedback:
        fb_md = _html_to_markdown(feedback["general_incorrect_fb"]).strip()
        body_lines.extend(["## Incorrect", "", fb_md, ""])
    per_answer = {
        k: v for k, v in feedback.items()
        if k not in ("general_fb", "correct_fb", "general_incorrect_fb")
    }
    if per_answer and answers:
        body_lines.append("## Per-answer")
        body_lines.append("")
        for i, (ident, _) in enumerate(answers, start=1):
            fb_key = f"{ident}_fb"
            if fb_key in per_answer:
                fb_md = _html_to_markdown(per_answer[fb_key]).strip()
                body_lines.append(f"- answer {i}: {fb_md}")


def _write_question_file(q: dict[str, Any], q_path: Path) -> None:
    """Write a single question Markdown file."""
    q_path.parent.mkdir(parents=True, exist_ok=True)
    qt = q["question_type"]
    answers: list[tuple[str, str]] = q.get("answers", [])
    feedback: dict[str, str] = q.get("feedback", {})
    solution: str = q.get("solution", "")

    fm_fields: dict[str, Any] = {
        "title": q["title"],
        "question_type": qt,
        "points_possible": q["points_possible"],
    }

    orig_ids = q.get("original_answer_ids")
    commented_fields = {"original_answer_ids": orig_ids} if orig_ids else None

    question_md = _html_to_markdown(q["question_text"]).strip() if q.get("question_text") else ""

    body_lines: list[str] = []

    if qt == "true_false_question":
        _write_true_false_body(q, fm_fields, answers, body_lines)
    elif qt == "multiple_choice_question":
        _write_multiple_choice_body(q, fm_fields, answers, body_lines)
    elif qt == "multiple_answers_question":
        _write_multiple_answers_body(q, fm_fields, answers, body_lines)
    elif qt == "fill_in_blank_question":
        _write_fib_body(q, fm_fields)
    elif qt == "pattern_match_question":
        _write_pattern_body(q, fm_fields)

    _write_feedback_section(feedback, answers, body_lines)

    # Sample solution for essay questions (spec §4.10.11.2)
    if solution:
        solution_md = _html_to_markdown(solution).strip()
        body_lines.extend(["", "# Sample Solution", "", solution_md])

    # Question text goes last under its own heading
    if question_md:
        body_lines.extend(["", "# Question", "", question_md])

    fm = _build_frontmatter(fm_fields, commented_fields=commented_fields)
    body = "\n".join(body_lines).strip()
    q_path.write_text(fm + "\n\n" + body + "\n", encoding="utf-8")


def convert_quiz(ctx: ImportContext, entry: TempEntry) -> None:
    """Convert assessment_meta.xml + QTI questions file to quizzes/{slug}/ folder."""
    meta_path_str = entry.metadata.get("meta_path", "")
    qti_path_str = entry.metadata.get("qti_path", "")

    meta_path = ctx.imscc_dir / meta_path_str if meta_path_str else None
    qti_path = ctx.imscc_dir / qti_path_str if qti_path_str else None

    fm_fields, description = parse_quiz_meta(meta_path) if meta_path else ({}, "")
    if not fm_fields:
        fm_fields = {"title": entry.title, "published": False, "quiz_type": "assignment"}
    _resolve_assignment_group_and_rubric(ctx, fm_fields, entry.local_path)

    date_fields = _extract_date_fields(fm_fields)
    _collect_due_date(ctx.due_dates_collector, fm_fields.get("title", ""), "quiz", date_fields)

    questions = parse_qti_questions(qti_path) if qti_path else []
    _dedup_question_slugs(questions)

    # Derive slug from the local_path (e.g. "quizzes/a-quiz/a-quiz.md" → "a-quiz")
    slug = Path(entry.local_path).stem

    quiz_dir = ctx.output_dir / "quizzes" / slug
    quiz_dir.mkdir(parents=True, exist_ok=True)

    # Write question files
    q_links: list[str] = []
    for i, q in enumerate(questions, start=1):
        q_filename = q["slug"] + ".md"
        q_path = quiz_dir / "questions" / q_filename
        _write_question_file(q, q_path)
        q_links.append(f"{i}. [{q['title']}](questions/{q_filename})")
        print(f"  Converting question: quizzes/{slug}/questions/{q_filename}")

    # Rewrite Canvas placeholder links and convert description to Markdown
    if description.strip():
        description = rewrite_imscc_links(
            description, ctx.temp_manifest, entry.local_path, ctx.course_id, ctx.base_url,
        )
        description = _html_to_markdown(description).strip()

    # Write quiz-level file
    quiz_md_path = quiz_dir / f"{slug}.md"
    desc_block = (description + "\n\n") if description else ""
    body = desc_block + "\n".join(q_links) + "\n"
    fm = _build_frontmatter(
        fm_fields,
        commented_fields=date_fields if date_fields else None,
        comment_note="Due dates are managed centrally in course_settings/course_settings.toml",
    )
    quiz_md_path.write_text(fm + "\n\n" + body, encoding="utf-8")
    print(f"Converting quiz: {entry.local_path}")


# ---------------------------------------------------------------------------
# Group 6c: Question bank converter
# ---------------------------------------------------------------------------

def convert_question_bank(
    entry: TempEntry,
    imscc_dir: Path,
    output_dir: Path,
) -> None:
    """Convert a QTI objectbank file to question_banks/{slug}/ folder."""
    qti_path = imscc_dir / entry.imscc_path
    try:
        tree = ET.parse(qti_path)
        root_el = tree.getroot()
    except (OSError, ET.ParseError) as e:
        print(f"  WARNING: Could not parse question bank {qti_path}: {e}")
        return

    bank_el = next(
        (c for c in root_el if _strip_ns(c.tag) == "objectbank"), None
    )
    if bank_el is None:
        return

    # Parse bank metadata from <qtimetadata>
    bank_meta: dict[str, Any] = {}
    meta_el = next((c for c in bank_el if _strip_ns(c.tag) == "qtimetadata"), None)
    if meta_el is not None:
        for mf_el in meta_el:
            if _strip_ns(mf_el.tag) != "qtimetadatafield":
                continue
            lbl = next((c for c in mf_el if _strip_ns(c.tag) == "fieldlabel"), None)
            ent = next((c for c in mf_el if _strip_ns(c.tag) == "fieldentry"), None)
            if lbl is not None and ent is not None:
                key = (lbl.text or "").strip()
                val = (ent.text or "").strip()
                if key in ("bank_title", "bank_context_uuid", "bank_state") and val:
                    bank_meta[key] = val

    questions = _parse_qti_items(bank_el)
    _dedup_question_slugs(questions)

    slug = Path(entry.local_path).stem
    bank_dir = output_dir / "question_banks" / slug
    bank_dir.mkdir(parents=True, exist_ok=True)

    (bank_dir / f"{slug}.toml").write_text(
        toml_write.dumps(bank_meta), encoding="utf-8"
    )

    for q in questions:
        q_filename = q["slug"] + ".md"
        q_path = bank_dir / "questions" / q_filename
        _write_question_file(q, q_path)
        print(f"  Converting question: question_banks/{slug}/questions/{q_filename}")

    print(f"Converting question bank: question_banks/{slug}/{slug}.toml")


# ---------------------------------------------------------------------------
# Group 7: Module file generator
# ---------------------------------------------------------------------------

@dataclass
class ModuleItem:
    content_type: str
    title: str
    identifier: str        # module item identifier
    identifierref: str     # content resource identifier
    url: str = ""          # for ExternalUrl items
    position: int = 0
    indent: int = 0
    published: bool = True


@dataclass
class ModuleData:
    identifier: str
    title: str
    published: bool
    require_sequential_progress: bool
    unlock_at: str | None
    position: int
    items: list[ModuleItem]


def parse_module_meta(imscc_dir: Path) -> list[ModuleData]:
    """Parse course_settings/module_meta.xml into a list of ModuleData."""
    meta_path = imscc_dir / "course_settings" / "module_meta.xml"
    if not meta_path.exists():
        return []

    tree = ET.parse(meta_path)
    root = tree.getroot()
    ns = _xml_ns(root)

    modules: list[ModuleData] = []
    mod_tag = f"{{{ns}}}module" if ns else "module"
    item_tag = f"{{{ns}}}item" if ns else "item"

    for mod_el in root.findall(mod_tag):
        identifier = mod_el.get("identifier", "")
        title = _el_text(mod_el, "title", ns)
        workflow = _el_text(mod_el, "workflow_state", ns)
        position_raw = _el_text(mod_el, "position", ns)
        seq_raw = _el_text(mod_el, "require_sequential_progress", ns)
        unlock_at = _el_text(mod_el, "unlock_at", ns) or None

        items_el = mod_el.find(f"{{{ns}}}items") if ns else mod_el.find("items")
        items: list[ModuleItem] = []
        if items_el is not None:
            for item_el in items_el.findall(item_tag):
                i_id = item_el.get("identifier", "")
                i_type = _el_text(item_el, "content_type", ns)
                i_title = _el_text(item_el, "title", ns)
                i_ref = _el_text(item_el, "identifierref", ns)
                i_url = _el_text(item_el, "url", ns)
                i_pos_raw = _el_text(item_el, "position", ns)
                i_indent_raw = _el_text(item_el, "indent", ns)
                i_workflow = _el_text(item_el, "workflow_state", ns)
                items.append(ModuleItem(
                    content_type=i_type,
                    title=i_title,
                    identifier=i_id,
                    identifierref=i_ref,
                    url=i_url,
                    position=int(i_pos_raw) if i_pos_raw.isdigit() else 0,
                    indent=int(i_indent_raw) if i_indent_raw.isdigit() else 0,
                    published=i_workflow == "active",
                ))

        items.sort(key=lambda i: i.position)
        modules.append(ModuleData(
            identifier=identifier,
            title=title,
            published=workflow == "active",
            require_sequential_progress=seq_raw.lower() == "true",
            unlock_at=unlock_at,
            position=int(position_raw) if position_raw.isdigit() else 0,
            items=items,
        ))

    modules.sort(key=lambda m: m.position)
    return modules


def generate_module_file(
    module: ModuleData,
    temp_manifest: dict[str, TempEntry],
    output_dir: Path,
) -> None:
    """Write a module .md file with frontmatter and item list."""
    fm: dict[str, Any] = {
        "title": module.title,
        "published": module.published,
        "require_sequential_progress": module.require_sequential_progress,
    }
    if module.unlock_at:
        fm["unlock_at"] = module.unlock_at

    lines: list[str] = []
    for item in module.items:
        ct = item.content_type
        prefix = "  " * item.indent

        if ct == "ContextModuleSubHeader":
            if item.indent >= 1:
                spaces = "  " * (item.indent - 1)
                lines.append(f"{spaces}- {item.title}")
            else:
                lines.append(f"## {item.title}")
                lines.append("")
            continue

        if ct in ("ExternalUrl", "ContextExternalTool"):
            url = item.url or "#"
            attr_parts: list[str] = []
            if ct == "ExternalUrl":
                entry = temp_manifest.get(item.identifierref)
                if entry is not None and entry.category == "external_url":
                    if entry.metadata.get("target"):
                        attr_parts.append(f'target="{entry.metadata["target"]}"')
                    if entry.metadata.get("window_features"):
                        attr_parts.append(f'windowFeatures="{entry.metadata["window_features"]}"')
            if not item.published:
                attr_parts.append('published="false"')
            extra = (" <!-- " + " ".join(attr_parts) + " -->") if attr_parts else ""
            lines.append(f"{prefix}- [{item.title}]({url}){extra}")
            continue

        unpub = ' <!-- published="false" -->' if not item.published else ""

        if ct == "Attachment":
            entry = temp_manifest.get(item.identifierref)
            if entry is None:
                print(
                    f"  WARNING: Attachment {item.title!r} references unknown "
                    f"id {item.identifierref!r} in module {module.title!r} — skipping"
                )
                continue
            lines.append(f"{prefix}- [{item.title}](../{entry.local_path}){unpub}")
            continue

        if ct in ("WikiPage", "Assignment", "Discussion", "DiscussionTopic", "Quizzes::Quiz"):
            entry = temp_manifest.get(item.identifierref)
            if entry is None:
                print(
                    f"  WARNING: Module item {item.title!r} references unknown "
                    f"id {item.identifierref!r} — skipping"
                )
                continue
            lines.append(f"{prefix}- [{item.title}](../{entry.local_path}){unpub}")
            continue

        # Unknown content type — warn and skip
        print(f"  WARNING: Unknown module item type {ct!r}: {item.title!r} — skipping")

    slug = _slugify(module.title)
    out_path = output_dir / "modules" / f"{slug}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        _build_frontmatter(fm) + "\n" + "\n".join(lines) + "\n",
        encoding="utf-8",
    )
    print(f"Generating module: modules/{slug}.md")


# ---------------------------------------------------------------------------
# Group 8: Course settings folder
# ---------------------------------------------------------------------------

_NS_LOMIMSCC = "http://ltsc.ieee.org/xsd/imsccv1p1/LOM/manifest"


def _el_text(parent: ET.Element, tag: str, ns: str = "") -> str:
    """Get text of a direct child element, with optional namespace."""
    el = parent.find(f"{{{ns}}}{tag}") if ns else parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _parse_manifest_metadata(manifest_path: Path) -> dict[str, str]:
    """Extract last_modified and copyright info from imsmanifest.xml lom metadata."""
    result: dict[str, str] = {}
    try:
        tree = ET.parse(manifest_path)
        root = tree.getroot()
        ns = _NS_LOMIMSCC

        dt_el = root.find(f".//{{{ns}}}dateTime")
        if dt_el is not None and dt_el.text:
            result["last_modified"] = dt_el.text.strip()

        cr_el = root.find(f".//{{{ns}}}copyrightAndOtherRestrictions/{{{ns}}}value")
        if cr_el is not None and cr_el.text:
            result["copyright_restrictions"] = cr_el.text.strip()

        desc_el = root.find(f".//{{{ns}}}rights/{{{ns}}}description/{{{ns}}}string")
        if desc_el is not None and desc_el.text:
            result["copyright_description"] = desc_el.text.strip()
    except (OSError, ET.ParseError):
        pass
    return result


def _coerce_xml_value(text: str) -> Any:
    """Convert an XML text value to bool, int, float, or str."""
    if not text:
        return None
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


# Fields dropped rather than round-tripped, because the imported value is an
# artifact of the *source* course that would be wrong (or dangerous) in the
# target one.
_COURSE_SETTINGS_DROP = {
    # A Canvas grading-standard id, valid only where it was exported from.
    # `update` resolves the real id by matching [[grading_standards]] titles
    # against the target course and its account chain, so this key had no
    # legitimate use — and when present it would override that resolution on a
    # metadata-only run, silently swapping the course's grading scheme.
    "grading_standard_id",
}


def _parse_course_settings_full(xml_path: Path) -> dict[str, Any]:
    """Extract all fields from course_settings.xml."""
    if not xml_path.exists():
        return {}
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()

        result: dict[str, Any] = {}
        for child in root:
            tag = _strip_ns(child.tag)
            if tag in _COURSE_SETTINGS_DROP:
                continue

            if tag == "default_post_policy":
                sub: dict[str, Any] = {}
                for sub_child in child:
                    sub_tag = _strip_ns(sub_child.tag)
                    val = _coerce_xml_value((sub_child.text or "").strip())
                    if val is not None:
                        sub[sub_tag] = val
                if sub:
                    result[tag] = sub
                continue

            text = (child.text or "").strip()
            val = _coerce_xml_value(text)
            if val is not None:
                result[tag] = val

        return result
    except (OSError, ET.ParseError):
        return {}


def _parse_grading_standards(xml_path: Path) -> list[dict[str, Any]]:
    """Parse grading_standards.xml into a list of grading standard dicts."""
    if not xml_path.exists():
        return []
    standards: list[dict[str, Any]] = []
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
        ns = _xml_ns(root)
        gs_tag = f"{{{ns}}}gradingStandard" if ns else "gradingStandard"

        for gs_el in root.findall(gs_tag):
            title = _el_text(gs_el, "title", ns)
            data_raw = _el_text(gs_el, "data", ns)
            points_based_raw = _el_text(gs_el, "points_based", ns)
            scaling_raw = _el_text(gs_el, "scaling_factor", ns)

            gs: dict[str, Any] = {"title": title}
            if data_raw:
                try:
                    gs["data"] = json.loads(data_raw)
                except json.JSONDecodeError:
                    gs["data"] = data_raw
            if points_based_raw:
                gs["points_based"] = points_based_raw.lower() == "true"
            if scaling_raw:
                try:
                    gs["scaling_factor"] = float(scaling_raw)
                except ValueError:
                    pass
            standards.append(gs)
    except (OSError, ET.ParseError):
        pass
    return standards


def _parse_assignment_groups(xml_path: Path) -> list[dict[str, Any]]:
    """Parse assignment_groups.xml into a list of assignment group dicts."""
    if not xml_path.exists():
        return []
    groups: list[dict[str, Any]] = []
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
        ns = _xml_ns(root)
        ag_tag = f"{{{ns}}}assignmentGroup" if ns else "assignmentGroup"

        for ag_el in root.findall(ag_tag):
            g: dict[str, Any] = {"title": _el_text(ag_el, "title", ns)}
            identifier = ag_el.get("identifier", "")
            if identifier:
                g["identifier"] = identifier
            pos_raw = _el_text(ag_el, "position", ns)
            if pos_raw.isdigit():
                g["position"] = int(pos_raw)
            wt_raw = _el_text(ag_el, "group_weight", ns)
            if wt_raw:
                try:
                    g["group_weight"] = float(wt_raw)
                except ValueError:
                    pass

            rules_el = ag_el.find(f"{{{ns}}}rules") if ns else ag_el.find("rules")
            if rules_el is not None:
                rules: list[dict[str, Any]] = []
                rule_tag = f"{{{ns}}}rule" if ns else "rule"
                for rule_el in rules_el.findall(rule_tag):
                    rule: dict[str, Any] = {}
                    dt = _el_text(rule_el, "drop_type", ns)
                    if dt:
                        rule["drop_type"] = dt
                    dc_raw = _el_text(rule_el, "drop_count", ns)
                    if dc_raw.isdigit():
                        rule["drop_count"] = int(dc_raw)
                    if rule:
                        rules.append(rule)
                if rules:
                    g["rules"] = rules

            groups.append(g)
    except (OSError, ET.ParseError):
        pass
    return groups


def _parse_late_policy(xml_path: Path) -> dict[str, Any]:
    """Parse late_policy.xml into a flat dict."""
    if not xml_path.exists():
        return {}
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()

        result: dict[str, Any] = {}
        for child in root:
            tag = _strip_ns(child.tag)
            text = (child.text or "").strip()
            if not text:
                continue
            val = _coerce_xml_value(text)
            if val is not None:
                result[tag] = val
        return result
    except (OSError, ET.ParseError):
        return {}


def _parse_context(xml_path: Path) -> dict[str, Any]:
    """Parse context.xml into a dict (canvas_domain, course_id, etc.)."""
    if not xml_path.exists():
        return {}
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()

        result: dict[str, Any] = {}
        for child in root:
            tag = _strip_ns(child.tag)
            text = (child.text or "").strip()
            if text:
                try:
                    result[tag] = int(text)
                except ValueError:
                    result[tag] = text
        return result
    except (OSError, ET.ParseError):
        return {}


def _parse_rubrics(xml_path: Path) -> list[dict[str, Any]]:
    """Parse rubrics.xml into a list of rubric dicts (with nested criteria and ratings)."""
    if not xml_path.exists():
        return []
    rubrics: list[dict[str, Any]] = []
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
        ns = _xml_ns(root)
        r_tag = f"{{{ns}}}rubric" if ns else "rubric"

        for r_el in root.findall(r_tag):
            r: dict[str, Any] = {}
            identifier = r_el.get("identifier", "")
            if identifier:
                r["identifier"] = identifier
            for field in (
                "title", "read_only", "reusable", "public", "points_possible",
                "hide_score_total", "free_form_criterion_comments", "rating_order",
            ):
                text = _el_text(r_el, field, ns)
                if text:
                    r[field] = _coerce_xml_value(text)

            criteria_el = r_el.find(f"{{{ns}}}criteria") if ns else r_el.find("criteria")
            criteria: list[dict[str, Any]] = []
            if criteria_el is not None:
                crit_tag = f"{{{ns}}}criterion" if ns else "criterion"
                for crit_el in criteria_el.findall(crit_tag):
                    c: dict[str, Any] = {}
                    for field in ("criterion_id", "description", "long_description"):
                        text = _el_text(crit_el, field, ns)
                        if text:
                            c[field] = text
                    pts_text = _el_text(crit_el, "points", ns)
                    if pts_text:
                        c["points"] = _coerce_xml_value(pts_text)

                    ratings_el = crit_el.find(f"{{{ns}}}ratings") if ns else crit_el.find("ratings")
                    ratings: list[dict[str, Any]] = []
                    if ratings_el is not None:
                        rating_tag = f"{{{ns}}}rating" if ns else "rating"
                        for rating_el in ratings_el.findall(rating_tag):
                            rat: dict[str, Any] = {}
                            for field in ("id", "description", "long_description"):
                                text = _el_text(rating_el, field, ns)
                                if text:
                                    rat[field] = text
                            rpts_text = _el_text(rating_el, "points", ns)
                            if rpts_text:
                                rat["points"] = _coerce_xml_value(rpts_text)
                            if rat:
                                ratings.append(rat)
                    if ratings:
                        c["ratings"] = ratings
                    criteria.append(c)
            if criteria:
                r["criteria"] = criteria
            rubrics.append(r)
    except (OSError, ET.ParseError):
        pass
    return rubrics


def _parse_files_meta(xml_path: Path) -> dict[str, Any]:
    """Parse files_meta.xml into a dict with 'folders' and 'files' lists."""
    if not xml_path.exists():
        return {}
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
        ns = _xml_ns(root)

        result: dict[str, Any] = {}

        folders_el = root.find(f"{{{ns}}}folders") if ns else root.find("folders")
        folders: list[dict[str, Any]] = []
        if folders_el is not None:
            folder_tag = f"{{{ns}}}folder" if ns else "folder"
            for folder_el in folders_el.findall(folder_tag):
                f: dict[str, Any] = {"path": folder_el.get("path", "")}
                hidden_text = _el_text(folder_el, "hidden", ns)
                if hidden_text:
                    f["hidden"] = hidden_text.lower() == "true"
                folders.append(f)
        if folders:
            result["folders"] = folders

        files_el = root.find(f"{{{ns}}}files") if ns else root.find("files")
        files: list[dict[str, Any]] = []
        if files_el is not None:
            file_tag = f"{{{ns}}}file" if ns else "file"
            for file_el in files_el.findall(file_tag):
                fi: dict[str, Any] = {"identifier": file_el.get("identifier", "")}
                for field in ("locked", "hidden", "display_name", "unlock_at"):
                    text = _el_text(file_el, field, ns)
                    if text:
                        fi[field] = _coerce_xml_value(text)
                files.append(fi)
        if files:
            result["files"] = files

        return result
    except (OSError, ET.ParseError):
        return {}


def _parse_events(xml_path: Path) -> list[dict[str, Any]]:
    """Parse events.xml into a list of event dicts."""
    if not xml_path.exists():
        return []
    events: list[dict[str, Any]] = []
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
        ns = _xml_ns(root)
        ev_tag = f"{{{ns}}}event" if ns else "event"

        for ev_el in root.findall(ev_tag):
            all_day_raw = _el_text(ev_el, "all_day", ns)
            all_day_date = _el_text(ev_el, "all_day_date", ns)
            ev: dict[str, Any] = {
                "title": _el_text(ev_el, "title", ns),
                "description": _el_text(ev_el, "description", ns),
                "start_at": _el_text(ev_el, "start_at", ns),
                "end_at": _el_text(ev_el, "end_at", ns),
                "all_day": all_day_raw.lower() == "true",
            }
            if all_day_date:
                ev["all_day_date"] = all_day_date
            events.append(ev)
    except (OSError, ET.ParseError):
        pass
    return events


# Rubric fields `import` writes for fidelity but `update` never uploads.
# sync_rubrics() sends only title/criteria/reusable/read_only, and each
# criterion carries only description/points/long_description (plus ratings).
# Rubrics are matched by title, so the identifiers are safe to comment out.
_RUBRIC_IMPORT_ONLY_KEYS = (
    # rubric level
    "identifier", "public", "points_possible", "hide_score_total",
    "free_form_criterion_comments", "rating_order",
    # criterion level
    "criterion_id",
)
# Rating-level `id` is import-only as well, but ratings are written as inline
# tables, so it cannot be commented out without deleting the whole rating. It is
# called out in _RUBRICS_TOML_HEADER instead.

_RUBRICS_TOML_HEADER = (
    "# Commented-out keys below are import-only: kept for round-trip fidelity\n"
    "# with the original cartridge, but never uploaded to Canvas. Rubrics are\n"
    "# matched to Canvas by title, not by identifier.\n"
    "#\n"
    "# The `id` inside each inline `ratings` entry is import-only too, but it\n"
    "# sits in an inline table and so cannot be commented out on its own.\n\n"
)

_FILES_META_TOML_HEADER = (
    "# course_settings/files_meta.toml — import-only.\n"
    "#\n"
    "# Every setting in this file is recorded for round-trip fidelity with the\n"
    "# original cartridge. markdown-to-canvas does not upload any of it, so\n"
    "# editing this file has no effect on Canvas.\n\n"
)


def _write_rubrics_toml(rubrics: list[dict[str, Any]], output_dir: Path) -> None:
    """Write course_settings/rubrics.toml from a list of rubric dicts."""
    for r in rubrics:
        r["read_only"] = False
        r["reusable"] = True
    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)
    (cs_dir / "rubrics.toml").write_text(
        toml_write.dumps(
            {"rubrics": rubrics},
            header=_RUBRICS_TOML_HEADER,
            commented=frozenset(_RUBRIC_IMPORT_ONLY_KEYS),
        ),
        encoding="utf-8",
    )
    print("Writing: course_settings/rubrics.toml")


def _write_files_meta_toml(files_meta: dict[str, Any], output_dir: Path) -> None:
    """Write course_settings/files_meta.toml from parsed files_meta data."""
    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)
    (cs_dir / "files_meta.toml").write_text(
        toml_write.dumps(files_meta, header=_FILES_META_TOML_HEADER), encoding="utf-8"
    )
    print("Writing: course_settings/files_meta.toml")


def _convert_tab_configuration(
    raw: Any, tool_titles: dict[str, str]
) -> list[dict[str, Any]]:
    """Convert Canvas's `tab_configuration` JSON string into a human-readable list.

    Canvas exports an escaped JSON string of ``{"id": <int|str>, "hidden": <bool>}``
    entries, where built-in tabs use internal numeric ids and external tools use
    ``context_external_tool_<imscc-resource-id>``.  We rewrite this into an ordered
    list of dicts suitable for the ``[[tab_configuration]]`` array-of-tables:

    - built-in tabs become ``{"id": "assignments"}`` (the live Tabs API string id);
    - external tools become ``{"label": "Zoom", "id": "context_external_tool_g…"}``
      where the label is resolved from the cartridge's BLTI title (``tool_titles``,
      keyed by resource id) and the id is retained for provenance;
    - ``hidden = true`` is emitted only for hidden tabs (omitted otherwise);
    - display order is preserved.

    Canvas does **not** export the names of external tools that are only used in
    course navigation (it ships no BLTI resource for them), so most real cartridges
    can't resolve a label.  Those tabs are written with an empty ``label = ""`` slot
    for the user to fill in by hand, and a single summary warning is printed.
    """
    if isinstance(raw, str):
        try:
            entries = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            print("  WARNING: course tab_configuration is not valid JSON; dropping it")
            return []
    elif isinstance(raw, list):
        entries = raw
    else:
        return []

    result: list[dict[str, Any]] = []
    unresolved: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        out: dict[str, Any] = {}

        if isinstance(raw_id, bool):
            continue
        if isinstance(raw_id, int):
            api_id = NUMERIC_TAB_IDS.get(raw_id)
            if api_id is None:
                print(
                    f"  WARNING: unknown course-navigation tab id {raw_id!r}; "
                    "keeping the numeric id"
                )
                out["id"] = raw_id
            else:
                out["id"] = api_id
        elif isinstance(raw_id, str) and raw_id.startswith(TOOL_TAB_PREFIX):
            resource_id = raw_id[len(TOOL_TAB_PREFIX):]
            label = tool_titles.get(resource_id)
            out["label"] = label if label else ""
            out["id"] = raw_id
            if not label:
                unresolved.append(raw_id)
        elif isinstance(raw_id, str) and raw_id:
            out["id"] = raw_id
        else:
            continue

        if entry.get("hidden"):
            out["hidden"] = True
        result.append(out)

    if unresolved:
        print(
            f"  WARNING: {len(unresolved)} external-tool navigation tab(s) in "
            "course_settings/course_settings.toml have no name — Canvas does not export "
            "the names of tools used only in course navigation. Each was written with an "
            'empty label = "" in [[tab_configuration]]. Fill in the tool\'s name as it '
            "appears in the destination course to position or hide it; otherwise sync "
            "leaves that tab untouched."
        )
    return result


def _resolve_tool_titles(
    imscc_dir: Path, temp_manifest: dict[str, TempEntry]
) -> dict[str, str]:
    """Map each LTI resource id to its human-readable BLTI title."""
    titles: dict[str, str] = {}
    for ident, entry in temp_manifest.items():
        if entry.category == "lti" and entry.imscc_path:
            titles[ident] = _title_from_xml_element(imscc_dir / entry.imscc_path, "title")
    return titles


def _due_dates_rows(due_dates: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The `due_dates` entries as written: name, optional type, then the date keys."""
    rows = []
    for entry in due_dates:
        row = {"name": entry["name"]}
        if entry.get("type"):
            row["type"] = entry["type"]
        keys = (
            _CHECKPOINT_DATE_KEYS if checkpoints_lib.REPLY_TO_OTHERS_DUE in entry else _DATE_KEYS
        )
        for k in keys:
            row[k] = entry.get(k, "")
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Import-only settings
# ---------------------------------------------------------------------------
# `import` copies course_settings.xml through wholesale, but `update` uploads
# only an allowlist (canvas_api._COURSE_METADATA_KEYS).  The keys below are
# written to course_settings.toml commented out, so the file itself shows which
# settings are live and which exist purely for round-trip fidelity.

# Settings `update` *would* upload, but that `import` leaves commented out
# because the institution normally populates them per section and its values are
# the useful ones. Uncommenting makes markdown-to-canvas own the field instead.
_COMMENTED_BY_DEFAULT = (
    "title",
    "course_code",
)

# Because `title` ships commented out, `publish` would otherwise fall back to
# the repo directory name for the website's title. `import` therefore also
# writes the cartridge's title under this key, live. It is a markdown-to-canvas
# key, not a Canvas one: nothing uploads it, so editing it cannot affect the
# course. See publish.load_site_name().
_PUBLISH_TITLE_KEY = "title_for_publish_to_website"

# Settings `update` would upload, but that Canvas commonly reserves to admins:
# visibility, the course's own date window, enrollment, and usage rights. Which
# ones a teacher may set depends on the school's role configuration, and Canvas
# rejects the *whole* course.update() call — with a bare 403 naming no field —
# when the body contains one the account may not touch. They are also settings
# the institution normally owns per section, like title/course_code above, so
# import writes them commented out rather than making every sync probe them.
_COMMENTED_ADMIN_ONLY = (
    "start_at",
    "conclude_at",
    "restrict_enrollments_to_course_dates",
    "is_public",
    "is_public_to_auth_users",
    "open_enrollment",
    "self_enrollment",
    "usage_rights_required",
)

# Canvas will not accept these: derived cartridge metadata or read-only fields.
_IMPORT_ONLY_READ_ONLY = (
    "last_modified",
    "root_account_uuid",
)

# markdown-to-canvas simply does not upload these (yet).  Several are plausible
# course.update() / course.update_settings() parameters that nobody has wired
# up — see TODO.md.  Uncommenting one has no effect today.
_IMPORT_ONLY_NOT_UPLOADED = (
    "copyright_restrictions",
    "copyright_description",
    "storage_quota",
    "conditional_release",
    "content_library",
    "homeroom_course",
    "horizon_course",
    "career_learning_library_only",
    "default_wiki_editing_roles",
    "allow_student_organized_groups",
    "show_total_grade_as_points",
    "filter_speed_grader_by_student_group",
    "indexed",
)


_RELATIVE_DUE_DATES_HELP = """\
# --- Relative due dates, used by `generate-due-dates` ---
# Describe due dates as offsets from the start of the term. `generate-due-dates
# --term TERM_FILE` turns them into absolute dates in the due_dates table, once per
# term; after that you edit due_dates by hand. course_settings/term_dates.toml
# shows the term file. Items are matched to content by title, like due_dates.
#
# Settings shared by every table (a table may set its own to override them;
# default_unlock_time and default_lock_time are set below the help):
# days_of_week = ["Mon", "Wed"]            # any of Mon Tue Wed Thu Fri Sat Sun
# class_on_noninstructional_days = false   # true or false
# unlock_relative_default = "NONE"         # an offset, a list of offsets, or "NONE"
# lock_relative_default = "+7 CALENDAR_DAY"
#
""" + CUTOFF_HELP + """\
#
""" + CLAMP_HELP + """\
#
""" + POST_TIME_HELP + """\
#
# Offsets: "+N CALENDAR_DAY", "-N CALENDAR_DAY", "+N CLASS_DAY", "-N CLASS_DAY",
#   "Fri NEAREST_CALENDAR_DAY" (any weekday), "23:59 ABS_TIME" (any HH:MM).
#
# A table is [relative_due_dates.tables.NAME]; the term file (or --table) picks one.
# Its `items` are rows like this one, and it may have ignore = ["Title", ...] for
# content that does not exist this term:
#   { name = "Week 1 Problem Set",                      # title, as in due_dates
#     type = "assignment",                              # optional: assignment, discussion or quiz
#     relative_to = { type = "START_OF_QUARTER" },      # or FIRST_CLASS_OF_QUARTER, NO_DUE_DATE,
#                                                       # or { type = "ASSIGNMENT", assignment_name = "Other item" }
#                                                       # or { type = "ABSOLUTE_DATE", date = "2026-09-28" }
#     offsets = ["+1 CLASS_DAY", "23:59 ABS_TIME"],
#     unlock_offset = "NONE",                           # optional: an offset, a list, or "NONE"
#     lock_offset = "+7 CALENDAR_DAY" }                 # optional
#
# An item with type = "announcement" (the type is required) schedules when the
# announcement of that title posts. offsets give the posting date, which may be
# before first_day. lock_offset is optional and counts from the posting date
# (lock_relative_default does not apply). No unlock_offset, virtual or
# NO_DUE_DATE. It may share its name with a graded item:
#   { name = "Midterm Reminder", type = "announcement",
#     relative_to = { type = "ASSIGNMENT", assignment_name = "Midterm" },
#     offsets = ["-7 CALENDAR_DAY"] }
# It is written to due_dates as { name, type = "announcement", delayed_post_at,
# lock_at }.
#
# An item with virtual = true names a date instead of content, for other items
# to be relative to. Its date is computed (and must fall in the term) and
# written to due_dates as { name, virtual = true, due_at }, which date
# placeholders can quote and update never sends to Canvas. It may not have
# type, unlock_offset or lock_offset, or be relative to NO_DUE_DATE, and its
# name may not be a content title:
#   { name = "Start_of_week_3", virtual = true,
#     relative_to = { type = "START_OF_QUARTER" }, offsets = ["+14 CALENDAR_DAY"] }
#   { name = "Lab 3",                                   # 2nd class day of week 3
#     relative_to = { type = "ASSIGNMENT", assignment_name = "Start_of_week_3" },
#     offsets = ["-1 CALENDAR_DAY", "+2 CLASS_DAY"] }
#
# relative_to says where counting starts:
#   { type = "START_OF_QUARTER" }        the term's first_day
#   { type = "FIRST_CLASS_OF_QUARTER" }  the first class day on or after first_day
#   { type = "NO_DUE_DATE" }             the item gets no due date (due_at = "NONE")
#   { type = "ASSIGNMENT", assignment_name = "Other item" }
#       the due date of another item in the same table (that item must have a
#       due date). Counting starts from its date; the time of day resets to
#       default_due_time.
#   { type = "ABSOLUTE_DATE", date = "2026-09-28" }
#       a fixed date, at default_due_time; offsets then count from it.
#
# offsets is a list, applied in order to the date from relative_to (at default_due_time):
#   "+N CALENDAR_DAY", "-N CALENDAR_DAY"  move N calendar days
#   "+N CLASS_DAY", "-N CLASS_DAY"        move N class days (days_of_week, minus
#                                         non-instructional days)
#   "Fri NEAREST_CALENDAR_DAY"            move to the closest Fri, earlier or later
#                                         (Mon Tue Wed Thu Fri Sat Sun)
#   "23:59 ABS_TIME"                      set the time of day, keep the date
# unlock_offset and lock_offset take the same offsets, or "NONE".
"""


def _relative_due_dates_section() -> tomlkit.items.Table:
    """The ``[relative_due_dates]`` scaffolding: help comments and an empty default table."""
    section = tomlkit.table()
    toml_write.add_comment_text(section, _RELATIVE_DUE_DATES_HELP)
    section.add(tomlkit.nl())
    toml_write.add_comment_text(section, DEFAULT_TIMES_HELP)
    for key, value in DEFAULT_TIMES.items():
        section.add(key, value)
    tables = tomlkit.table(is_super_table=True)
    default = tomlkit.table()
    default.add("items", tomlkit.array())
    tables.add("default", default)
    section.add("tables", tables)
    return section


TERM_EXAMPLE_NAME = "term_dates.toml"

_TERM_EXAMPLE = """\
# Term file for `generate-due-dates`: the dates that change every term.
# Everything here is commented out. Remove the leading "# " from each line you
# want, fill in your term's values, and run:
#
#   markdown-to-canvas generate-due-dates --term course_settings/term_dates.toml
#
# Nothing else reads this file, so it may live anywhere.

# First and last day of the term (YYYY-MM-DD).
# first_day = 2026-09-30
# last_day = 2026-12-18

# An IANA time zone name, e.g. America/New_York or America/Los_Angeles. Due
# dates keep the same local time all term, and get the right UTC offset on each
# side of a daylight-saving change.
# time_zone = "America/Los_Angeles"

# The time of day items are due unless an offset such as "17:00 ABS_TIME" says otherwise.
# default_due_time = "23:59"

# Days with no class. "+N CLASS_DAY" offsets skip them unless
# class_on_noninstructional_days is true in course_settings.toml.
# noninstructional_days = [
#   { title = "Veterans Day", date = 2026-11-11 },
#   { title = "Thanksgiving", date = 2026-11-26 },
# ]
"""


def _write_term_example(output_dir: Path) -> None:
    """Write the commented-out example term file, unless one is already there."""
    path = output_dir / "course_settings" / TERM_EXAMPLE_NAME
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TERM_EXAMPLE, encoding="utf-8")
    print(f"Writing: course_settings/{TERM_EXAMPLE_NAME}")



def _write_course_settings_toml(
    course_settings: dict[str, Any],
    manifest_meta: dict[str, str],
    grading_standards: list[dict[str, Any]],
    assignment_groups: list[dict[str, Any]],
    late_policy: dict[str, Any],
    output_dir: Path,
    due_dates: list[dict[str, Any]] | None = None,
    group_categories: list[str] | None = None,
) -> None:
    """Write course_settings/course_settings.toml with all course-level settings."""
    data: dict[str, Any] = {}

    # Identity and key settings first (deterministic ordering)
    for key in ("title", "course_code", "default_view", "front_page", "license", "dashboard_image", "start_at", "conclude_at"):
        if key in course_settings:
            data[key] = course_settings[key]

    # Manifest metadata (last_modified, copyright info)
    for key, val in manifest_meta.items():
        data[key] = val

    # Remaining flat course settings, excluding nested sections handled below
    skip = {"title", "course_code", "default_view", "license", "start_at", "conclude_at",
            "default_post_policy", "tab_configuration", "image_identifier_ref"}
    for key, val in course_settings.items():
        if key not in data and key not in skip:
            data[key] = val

    # Split the commented-out keys out of the live ones, so the file itself
    # shows what `update` will and will not upload.
    overridable = {k: data.pop(k) for k in _COMMENTED_BY_DEFAULT if k in data}
    publish_title = overridable.get("title")
    admin_only = {k: data.pop(k) for k in _COMMENTED_ADMIN_ONLY if k in data}
    read_only = {k: data.pop(k) for k in _IMPORT_ONLY_READ_ONLY if k in data}
    not_uploaded = {k: data.pop(k) for k in _IMPORT_ONLY_NOT_UPLOADED if k in data}

    # The repo's format version and provenance come first, before every other
    # key and comment (see repo_format), then the flat live keys — all of which
    # must come before any [section] / [[section]] header. Items are added in
    # their final order because tomlkit appends.
    doc = tomlkit.document()
    doc.add("format_version", FORMAT_VERSION)
    doc.add("created_by", tool_version())
    if data:
        doc.add(tomlkit.nl())
        toml_write.fill_table(doc, data)

    # A live flat key, so it must still land before any section header.
    if publish_title:
        doc.add(tomlkit.nl())
        toml_write.add_comment_text(
            doc,
            "# Website title used by `publish`. Not uploaded to Canvas; it exists\n"
            "# because `title` below is commented out.\n",
        )
        toml_write.fill_table(doc, {_PUBLISH_TITLE_KEY: publish_title})

    # Commented keys go with the other flat keys: a user who uncomments one must
    # not end up with a key nested under a later section.
    if overridable:
        doc.add(tomlkit.nl())
        toml_write.add_comment_text(
            doc, "# --- Optional overrides; uncomment to replace what your school set ---\n"
        )
        toml_write.add_commented(doc, overridable)

    if admin_only:
        doc.add(tomlkit.nl())
        toml_write.add_comment_text(
            doc,
            "# --- Usually admin-only; uncomment only if your Canvas role may set them ---\n"
            "# Canvas reserves these to admins at many schools. If your account isn't\n"
            "# allowed to change one, Canvas rejects it and `update` reports which.\n",
        )
        toml_write.add_commented(doc, admin_only)

    if read_only or not_uploaded:
        doc.add(tomlkit.nl())
        toml_write.add_comment_text(
            doc, "# --- Import-only settings, kept for round-trip fidelity ---\n"
        )
        if read_only:
            toml_write.add_comment_text(doc, "# Read-only in Canvas; these cannot be changed.\n")
            toml_write.add_commented(doc, read_only)
        if read_only and not_uploaded:
            toml_write.add_comment_text(doc, "#\n")
        if not_uploaded:
            toml_write.add_comment_text(
                doc, "# Not uploaded by markdown-to-canvas; editing these has no effect.\n"
            )
            toml_write.add_commented(doc, not_uploaded)

    # due_dates and tab_configuration are top-level keys (inline arrays), so they
    # must come before any table header, including [late_policy] below. Their
    # layout is fixed by key (toml_write), so a long row can never turn either
    # into a [[table]] block that would capture the keys after it.
    # The date format for replace_date_with placeholders, a live flat key with
    # its one-line comment directly above it, just before due_dates.
    doc.add(tomlkit.nl())
    toml_write.add_comment_text(doc, date_placeholders.FORMAT_COMMENT + "\n")
    toml_write.fill_table(doc, {date_placeholders.FORMAT_KEY: date_placeholders.DEFAULT_FORMAT})

    live_arrays: dict[str, Any] = {}
    if due_dates:
        live_arrays["due_dates"] = _due_dates_rows(due_dates)
    tab_configuration = course_settings.get("tab_configuration")
    if tab_configuration:
        live_arrays["tab_configuration"] = tab_configuration
    # Always written (empty when unused), like an upgraded repo's.
    live_arrays["group_categories"] = list(group_categories or [])
    doc.add(tomlkit.nl())
    toml_write.fill_table(doc, live_arrays)

    # Sections last: inline-nested tables, then the block arrays.
    sections: dict[str, Any] = {}
    if late_policy:
        sections["late_policy"] = late_policy
    if "default_post_policy" in course_settings:
        sections["default_post_policy"] = course_settings["default_post_policy"]
    if grading_standards:
        sections["grading_standards"] = grading_standards
    if assignment_groups:
        sections["assignment_groups"] = [
            {k: v for k, v in g.items() if k != "identifier"} for g in assignment_groups
        ]
    if sections:
        toml_write.fill_table(doc, sections)

    # Last, so a key the user uncomments here stays inside its own section.
    doc.add(tomlkit.nl())
    doc.add("relative_due_dates", _relative_due_dates_section())

    content = tomlkit.dumps(doc)

    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)
    (cs_dir / "course_settings.toml").write_text(content, encoding="utf-8")
    print("Writing: course_settings/course_settings.toml")
    _write_term_example(output_dir)


def _module_order_doc(entries: list[str]) -> tomlkit.TOMLDocument:
    """A module_order.toml document: `order`, one module file per line."""
    doc = tomlkit.document()
    doc.add("order", toml_write.scalar_array(entries, multiline=True))
    return doc


def _write_canvas_toml(context: dict[str, Any], output_dir: Path) -> None:
    """Write canvas.toml, using canvas_domain and course_id from context.xml when available."""
    canvas_domain = context.get("canvas_domain", "")
    course_id = context.get("course_id")

    base_url = f"https://{canvas_domain}" if canvas_domain else "https://yourschool.instructure.com"
    course_id_line = (
        f"course_id = {course_id}\n" if course_id
        else "course_id = 0  # TODO: set your course ID\n"
    )

    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)
    (cs_dir / "canvas.toml").write_text(
        f'base_url = "{base_url}"\n'
        + course_id_line
        + "\n"
        "# [auth]\n"
        "# Prefer env var CANVAS_API_TOKEN; this is a fallback for local use only\n"
        '# api_token = ""\n',
        encoding="utf-8",
    )
    print("Writing: course_settings/canvas.toml")


def _write_events_md(
    events: list[dict[str, Any]],
    temp_manifest: dict[str, TempEntry],
    output_dir: Path,
    course_id: int | str | None = None,
    base_url: str | None = None,
) -> None:
    """Write course_settings/events.md from parsed course calendar events."""
    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)

    fm = _build_frontmatter({"title": "Course Events"})
    lines: list[str] = [fm, ""]

    for event in events:
        title = event.get("title", "Untitled Event")
        start_at = event.get("start_at", "")
        all_day = event.get("all_day", False)
        all_day_date = event.get("all_day_date", "")
        description_html = event.get("description", "")

        lines.append(f"## {title}")
        lines.append("")
        if all_day and all_day_date:
            lines.append(f"**Date:** {all_day_date} (all day)")
        elif start_at:
            lines.append(f"**Date:** {start_at}")
        lines.append("")

        if description_html:
            body_html = rewrite_imscc_links(
                description_html, temp_manifest, "course_settings/events.md", course_id, base_url
            )
            md = _shift_headings_down(_html_to_markdown(body_html), "course_settings/events.md").strip()
            if md:
                lines.append(md)
                lines.append("")

    (cs_dir / "events.md").write_text("\n".join(lines), encoding="utf-8")
    print("Writing: course_settings/events.md")


def create_course_settings(
    imscc_dir: Path,
    temp_manifest: dict[str, TempEntry],
    output_dir: Path,
    course_id: int | str | None = None,
    base_url: str | None = None,
    due_dates: list[dict[str, Any]] | None = None,
    front_page: str | None = None,
    group_categories: list[str] | None = None,
) -> None:
    """Write course_settings/{course_settings.toml, syllabus.md, events.md, canvas.toml}."""
    cs_dir = output_dir / "course_settings"
    cs_dir.mkdir(parents=True, exist_ok=True)

    # syllabus.html → course_settings/syllabus.md
    syllabus_src = imscc_dir / "course_settings" / "syllabus.html"
    if syllabus_src.exists():
        raw_html = syllabus_src.read_text(encoding="utf-8", errors="replace")
        body_html = _extract_html_body(raw_html)
        body_html = rewrite_imscc_links(body_html, temp_manifest, "course_settings/syllabus.md", course_id, base_url)
        markdown = _html_to_markdown(body_html)
        markdown = _shift_headings_down(markdown, "course_settings/syllabus.md")
        fm = _build_frontmatter({"title": "Syllabus", "published": True})
        (cs_dir / "syllabus.md").write_text(fm + "\n" + markdown + "\n", encoding="utf-8")
        print("Converting page: course_settings/syllabus.md")

    imscc_cs_dir = imscc_dir / "course_settings"
    manifest_meta = _parse_manifest_metadata(imscc_dir / "imsmanifest.xml")
    course_settings = _parse_course_settings_full(imscc_cs_dir / "course_settings.xml")
    if "tab_configuration" in course_settings:
        tool_titles = _resolve_tool_titles(imscc_dir, temp_manifest)
        course_settings["tab_configuration"] = _convert_tab_configuration(
            course_settings["tab_configuration"], tool_titles
        )
    grading_standards = _parse_grading_standards(imscc_cs_dir / "grading_standards.xml")
    assignment_groups = _parse_assignment_groups(imscc_cs_dir / "assignment_groups.xml")
    late_policy = _parse_late_policy(imscc_cs_dir / "late_policy.xml")
    context = _parse_context(imscc_cs_dir / "context.xml")
    events = _parse_events(imscc_cs_dir / "events.xml")
    rubrics = _parse_rubrics(imscc_cs_dir / "rubrics.xml")
    files_meta = _parse_files_meta(imscc_cs_dir / "files_meta.xml")

    # Dashboard image: resolve image_identifier_ref → copy image → set dashboard_image
    image_ref = course_settings.pop("image_identifier_ref", None)
    if isinstance(image_ref, str) and image_ref:
        entry = temp_manifest.get(image_ref)
        if entry and entry.imscc_path:
            src = imscc_dir / entry.imscc_path
            if src.exists():
                ext = src.suffix or ".png"
                dest_name = f"dashboard_image{ext}"
                dest = output_dir / "course_settings" / dest_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                course_settings["dashboard_image"] = f"course_settings/{dest_name}"
                print(f"Copying dashboard image: course_settings/{dest_name}")
            else:
                print(f"  WARNING: dashboard image file not found in IMSCC: {entry.imscc_path}")
        else:
            print(f"  WARNING: image_identifier_ref '{image_ref}' not found in IMSCC manifest")

    # Front page: Canvas marks it on the page itself (a <meta> tag in
    # wiki_content/*.html), not in course_settings.xml, so it arrives here from
    # the page phase.  Without it the repo would say default_view = "wiki"
    # without naming a page, and find-local-orphans would see the home page as
    # unreferenced.
    if front_page:
        course_settings["front_page"] = front_page
        print(f"Setting front page: {front_page}")
    elif course_settings.get("default_view") == "wiki":
        print("  WARNING: default_view is 'wiki' but no page is marked front_page; "
              "set front_page in course_settings.toml by hand")

    _write_course_settings_toml(
        course_settings, manifest_meta, grading_standards, assignment_groups, late_policy,
        output_dir,
        due_dates=due_dates,
        group_categories=group_categories,
    )

    if events:
        _write_events_md(events, temp_manifest, output_dir, course_id, base_url)

    if rubrics:
        _write_rubrics_toml(rubrics, output_dir)

    if files_meta:
        _write_files_meta_toml(files_meta, output_dir)

    _write_canvas_toml(context, output_dir)


# ---------------------------------------------------------------------------
# Canvas course reference snippet helpers
# ---------------------------------------------------------------------------

def _write_canvas_course_reference_snippet(base_url: str, output_dir: Path) -> None:
    """Write snippets/inline/CANVAS_COURSE_REFERENCE.md: the course base URL
    without its course ID, then a comment explaining the file.

    The base URL is ``https://<canvas_domain>/courses/<course_id>``; the
    snippet's first line is ``https://<canvas_domain>/courses/``, and the
    course_id from canvas.toml is appended when it is expanded (format 8).
    """
    snippet_dir = output_dir / "snippets" / "inline"
    snippet_dir.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r"\d+$", "", base_url)
    (snippet_dir / "CANVAS_COURSE_REFERENCE.md").write_text(
        f"{prefix}\n{COURSE_REFERENCE_COMMENT}", encoding="utf-8"
    )
    print("Writing: snippets/inline/CANVAS_COURSE_REFERENCE.md")


def _replace_canvas_course_url_in_md_files(output_dir: Path, base_url: str) -> None:
    """Replace Canvas course links in all .md files with a CANVAS_COURSE_REFERENCE snippet ref.

    Converts Markdown links of the form::

        [link text](https://domain/courses/ID/path)

    to::

        [link text]($depth_prefix/snippets/inline/CANVAS_COURSE_REFERENCE.md$/path "link text")

    The link text is repeated as a Markdown link title so the destination remains
    human-readable in editors where the snippet ref is not expanded.

    As a safety net, any bare ``$CANVAS_COURSE_REFERENCE$`` placeholder token that
    survived into the Markdown (e.g. if Pandoc mangled the in-HTML substitution) is
    converted the same way, so the sync/update step never sees an unresolved token.
    """
    # Full resolved URL form: [text](https://domain/courses/ID/path "title")
    url_pattern = re.compile(
        r"\[([^\]]+)\]\(" + re.escape(base_url) + r"(/[^\s)\"]*|)(?:\s+\"[^\"]*\")?\)"
    )
    # Bare placeholder token form: [text]($CANVAS_COURSE_REFERENCE$/path "title")
    token_pattern = re.compile(
        r"\[([^\]]+)\]\(\$CANVAS_COURSE_REFERENCE\$(/[^\s)\"]*|)(?:\s+\"[^\"]*\")?\)"
    )
    count = 0
    for md_file in sorted(output_dir.rglob("*.md")):
        text = md_file.read_text(encoding="utf-8")
        if base_url not in text and "$CANVAS_COURSE_REFERENCE$" not in text:
            continue
        rel = md_file.relative_to(output_dir)
        depth = len(rel.parts) - 1
        snippet_path = f"{'../' * depth}snippets/inline/CANVAS_COURSE_REFERENCE.md"

        def _sub(m: re.Match, _sp: str = snippet_path) -> str:
            link_text = m.group(1)
            path_suffix = m.group(2)
            title = link_text.replace('"', '\\"')
            return f'[{link_text}](${_sp}${path_suffix} "{title}")'

        new_text = url_pattern.sub(_sub, text)
        new_text = token_pattern.sub(_sub, new_text)
        md_file.write_text(new_text, encoding="utf-8")
        count += 1
    if count:
        print(f"Parameterized Canvas course URL in {count} file(s) via CANVAS_COURSE_REFERENCE snippet")


# ---------------------------------------------------------------------------
# Frontmatter helper
# ---------------------------------------------------------------------------

def _yaml_quote(s: str) -> str:
    """Double-quote a YAML scalar string, escaping backslashes and quotes."""
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_scalar(value: Any) -> str:
    """Render a single frontmatter value (bool/str/list/number) as YAML.

    Strings are always double-quoted (backslashes/quotes escaped) so Canvas
    titles or names containing YAML-special characters (colons, quotes, #,
    etc.) can never corrupt the frontmatter block.
    """
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        items = ", ".join(
            _yaml_quote(v) if isinstance(v, str) else str(v) for v in value
        )
        return f"[{items}]"
    if isinstance(value, str):
        return _yaml_quote(value)
    return str(value)


#: Comment lines written directly above a nested frontmatter key.
_NESTED_KEY_COMMENTS = {
    checkpoints_lib.REPLY_TO_OTHERS: (
        "reply_to_others: each student's replies to other students' posts "
        "(Canvas's \"Required Replies\" checkpoint)"
    ),
}


def _render_mapping(lines: list[str], mapping: dict[str, Any], indent: str) -> None:
    """Append a nested YAML mapping. A key starting with ``#`` is written as a
    commented-out line (``# due_at: ...``)."""
    for key, value in mapping.items():
        if value is None:
            continue
        if key.startswith("#"):
            lines.append(f"{indent}# {key[1:]}: {_format_scalar(value)}")
            continue
        if key in _NESTED_KEY_COMMENTS:
            lines.append(f"{indent}# {_NESTED_KEY_COMMENTS[key]}")
        if isinstance(value, dict):
            lines.append(f"{indent}{key}:")
            _render_mapping(lines, value, indent + "    ")
        else:
            lines.append(f"{indent}{key}: {_format_scalar(value)}")


def _build_frontmatter(
    fields: dict[str, Any],
    commented_fields: dict[str, Any] | None = None,
    comment_note: str | None = None,
) -> str:
    """Render a YAML frontmatter block, omitting None values.

    If *commented_fields* is provided, those key/value pairs are written as
    ``    # key: value`` lines at the end (before the closing ``---``),
    preceded by *comment_note* if given. The leading four spaces keep editors
    such as VSCode from parsing a frontmatter ``#`` line as a Markdown H1.
    """
    lines = ["---"]
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, dict):
            lines.append(f"{key}:")
            _render_mapping(lines, value, "    ")
            continue
        lines.append(f"{key}: {_format_scalar(value)}")
    # An empty dict (rather than None) still writes the note: a checkpointed
    # discussion's due dates are commented out inside its checkpoints block.
    if commented_fields is not None and (commented_fields or comment_note):
        if comment_note:
            lines.append(f"    # {comment_note}")
        for key, value in commented_fields.items():
            if value is None:
                continue
            lines.append(f"    # {key}: {_format_scalar(value)}")
    lines.append("---")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Group 9: Orchestrator
# ---------------------------------------------------------------------------

# Every top-level folder the tool recognizes (see README "How it works" and
# ARCHITECTURE.md's `sync`/`prune` folder tables), created even when the
# imported course has nothing to put in them so the repo layout is obvious
# and future content has an unambiguous place to go.
TOP_LEVEL_FOLDERS = (
    "pages",
    "assignments",
    "discussions",
    "announcements",
    "quizzes",
    "question_banks",
    "modules",
    "snippets",
    "assets",
    "course_settings",
)

_DEFAULT_GITIGNORE = """\
# OS junk
.DS_Store
Thumbs.db
desktop.ini

# Editor / IDE junk
*.swp
*.swo
*~
.~lock.*#
.vscode/
.idea/

# Secrets: only relevant if you put Canvas API tokens in course_settings/canvas.toml
# instead of an environment variable / --token. Uncomment if you do this.
# course_settings/canvas.toml

# Per-course-target sync manifests (e.g. .manifest-canvas.toml, .manifest-canvas-ol3.toml)
.manifest-*.toml

# Copied from .gitignore #####################################################
#
# Created by https://www.toptal.com/developers/gitignore/api/libreoffice,microsoftoffice
# Edit at https://www.toptal.com/developers/gitignore?templates=libreoffice,microsoftoffice

### LibreOffice ###
# LibreOffice locks (see top of file)

### MicrosoftOffice ###
*.tmp
# Word temporary
~$*.doc*
# Word Auto Backup File
Backup of *.doc*
# Excel temporary
~$*.xls*
# Excel Backup File
*.xlk
# PowerPoint temporary
~$*.ppt*
# Visio autosave temporary files
*.~vsd*

# End of https://www.toptal.com/developers/gitignore/api/libreoffice,microsoftoffice

# Course-specific examples (uncomment / adapt as needed):
# *FEEDBACK.md*
"""

_DEFAULT_CANVASIGNORE = """\
# Patterns here are excluded from Canvas uploads only (see .gitignore for what's
# excluded from git). Uses git's wildmatch syntax. Add patterns as your course
# grows draft/local-only material.

# OS junk
.DS_Store
Thumbs.db

# Editor / IDE junk
*.swp
*~

# Internal course-planning notes, not Canvas content
course_definition/**

# Question banks can't be uploaded: Canvas's API has no way to create or update
# them. The imported copies are kept for reference only.
question_banks/**

# Course-specific examples (uncomment / adapt as needed):
# **/not_uploaded_to_canvas/**
# *FEEDBACK.md*
# announcements/specific-to-this-quarter/**
# assets/lecture-related/**/*-notes.md
"""


def run_import(imscc_path: Path, output_dir: Path) -> None:
    """Run the full import pipeline from an IMSCC file or directory."""
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError(f"Output directory is not empty: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)

    for folder in TOP_LEVEL_FOLDERS:
        (output_dir / folder).mkdir(parents=True, exist_ok=True)

    (output_dir / ".gitignore").write_text(_DEFAULT_GITIGNORE, encoding="utf-8")
    (output_dir / ".canvasignore").write_text(_DEFAULT_CANVASIGNORE, encoding="utf-8")
    print("Writing default .gitignore and .canvasignore")

    imscc_dir, tmp = open_imscc(imscc_path)
    try:
        if tmp is not None:
            print(f"Extracting: {imscc_path.name} → {imscc_dir}")

        # Extract domain + course ID early so we can parameterize URLs after all files are written
        context = _parse_context(imscc_dir / "course_settings" / "context.xml")
        canvas_domain = context.get("canvas_domain", "")
        course_id = context.get("course_id")
        base_url = f"https://{canvas_domain}/courses/{course_id}" if canvas_domain and course_id else None

        print("Parsing IMSCC manifest...")
        temp_manifest = parse_imsmanifest(imscc_dir)

        # Pre-phase: register modules in temp_manifest so content-phase
        # link rewriting can resolve $CANVAS_OBJECT_REFERENCE$/modules/…
        modules = parse_module_meta(imscc_dir)
        for mod in modules:
            temp_manifest[mod.identifier] = TempEntry(
                imscc_id=mod.identifier,
                category="module",
                imscc_path="",
                local_path=f"modules/{_slugify(mod.title)}.md",
                title=mod.title,
            )

        # Phase 2: assets
        copy_assets(imscc_dir, output_dir)

        due_dates: list[dict[str, Any]] = []

        # Assignment group / rubric identifier -> title maps, so assignments
        # can resolve their assignment_group_identifierref/rubric_identifierref
        # to the names sync.py matches against (see _resolve_assignment_group_and_rubric)
        imscc_cs_dir = imscc_dir / "course_settings"
        assignment_group_titles = {
            g["identifier"]: g["title"]
            for g in _parse_assignment_groups(imscc_cs_dir / "assignment_groups.xml")
            if g.get("identifier") and g.get("title")
        }
        rubric_titles = {
            r["identifier"]: r["title"]
            for r in _parse_rubrics(imscc_cs_dir / "rubrics.xml")
            if r.get("identifier") and r.get("title")
        }

        ctx = ImportContext(
            imscc_dir=imscc_dir,
            temp_manifest=temp_manifest,
            output_dir=output_dir,
            course_id=course_id,
            base_url=base_url,
            due_dates_collector=due_dates,
            assignment_group_titles=assignment_group_titles,
            rubric_titles=rubric_titles,
        )

        # Phase 3: pages
        for entry in temp_manifest.values():
            if entry.category == "page":
                convert_page(ctx, entry)

        # Phase 4: assignments
        for entry in temp_manifest.values():
            if entry.category == "assignment":
                convert_assignment(ctx, entry)

        # Phase 5: discussions
        for entry in temp_manifest.values():
            if entry.category == "discussion":
                convert_discussion(ctx, entry)

        # Phase 5a: announcements
        for entry in temp_manifest.values():
            if entry.category == "announcement":
                convert_announcement(ctx, entry)

        # Phase 5b: quizzes
        for entry in temp_manifest.values():
            if entry.category == "quiz":
                convert_quiz(ctx, entry)

        # Phase 5c: question banks
        bank_count = 0
        for entry in temp_manifest.values():
            if entry.category == "question_bank":
                convert_question_bank(entry, imscc_dir, output_dir)
                bank_count += 1
        if bank_count:
            print(
                f"  WARNING: Imported {bank_count} question bank(s) into question_banks/. "
                "These cannot be re-uploaded to Canvas (Canvas's API has no way to "
                "create or update question banks); the default .canvasignore "
                "excludes question_banks/**."
            )

        # Phase 6: modules (parsed earlier for link rewriting)
        for module in modules:
            generate_module_file(module, temp_manifest, output_dir)
        if modules:
            order_toml = tomlkit.dumps(
                _module_order_doc([f"{_slugify(m.title)}.md" for m in modules])
            )
            cs_dir = output_dir / "course_settings"
            cs_dir.mkdir(parents=True, exist_ok=True)
            (cs_dir / "module_order.toml").write_text(order_toml, encoding="utf-8")
            print("Generating module order: course_settings/module_order.toml")

        # Phase 7: course settings
        create_course_settings(
            imscc_dir, temp_manifest, output_dir, course_id, base_url,
            due_dates=due_dates, front_page=ctx.front_page,
            group_categories=ctx.group_categories,
        )

        # Phase 8: parameterize Canvas course URL via snippet
        if base_url:
            _replace_canvas_course_url_in_md_files(output_dir, base_url)
            _write_canvas_course_reference_snippet(base_url, output_dir)

        print(f"\nDone. Wrote course repo to: {output_dir}")
    finally:
        if tmp is not None:
            tmp.cleanup()
