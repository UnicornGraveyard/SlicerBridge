"""Remove plate data created by a previous slice from a retargeted project."""
from __future__ import annotations

import posixpath
import re
from zipfile import ZipFile

from lxml import etree as ET

_SLICE = re.compile(r"Metadata/(?:plate_\d+\.(?:json|gcode(?:\.md5)?)|filament_sequence\.json)", re.I)


def is_slice(name: str) -> bool:
    return bool(_SLICE.fullmatch(posixpath.normpath(name.replace("\\", "/")).lstrip("/")))


def references(name: str) -> bool:
    return name.endswith(".rels") or name in ("[Content_Types].xml", "Metadata/model_settings.config",
                                             "Metadata/slice_info.config")


def clean(name: str, data: bytes) -> bytes:
    """Keep unrelated XML byte-identical. Relationship targets are relative to the owning part."""
    if not references(name):
        return data
    root = ET.fromstring(data, ET.XMLParser(resolve_entities=False, no_network=True))
    base = posixpath.dirname(posixpath.dirname(name)) if name.endswith(".rels") else ""
    changed = False
    for node in root.iter("*"):
        tag = ET.QName(node).localname
        target = node.get("Target") if tag == "Relationship" else node.get("PartName") if tag == "Override" else None
        if tag == "metadata" and node.get("key") in ("gcode_file", "gcode_file_path", "gcode_file_md5"):
            target = node.get("value")
        if target and is_slice(posixpath.join(base, target)):
            node.getparent().remove(node)
            changed = True
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) if changed else data


def leftovers(z: ZipFile) -> list[str]:
    found = []
    for name in z.namelist():
        if is_slice(name):
            found.append(name)
        elif references(name):
            data = z.read(name)
            if clean(name, data) != data:
                found.append(name)
    return found
