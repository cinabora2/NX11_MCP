"""MCP Resources and Prompts for Siemens NX 2412/2414 & Teamcenter workflows."""

import json


RESOURCES = [
    {
        "uri": "nx://session/status",
        "name": "NX Session Status",
        "description": "Live connection status, NX version, transport (TCP/File-IPC), Teamcenter mode, active work/display part, and open parts.",
        "mimeType": "application/json",
    },
    {
        "uri": "nx://teamcenter/status",
        "name": "Teamcenter PDM Status",
        "description": "Teamcenter Managed Mode state, active part Item ID / Revision / Dataset / PDM attributes / write lock status.",
        "mimeType": "application/json",
    },
    {
        "uri": "nx://part/summary",
        "name": "Active Part Summary",
        "description": "Compact inspection of the active work part: units, bodies, features, sketches, expressions, components.",
        "mimeType": "application/json",
    },
    {
        "uri": "nx://part/expressions",
        "name": "Active Part Expressions",
        "description": "All parametric expressions (formulas and evaluated values) in the active NX part.",
        "mimeType": "application/json",
    },
    {
        "uri": "nx://part/topology",
        "name": "Primary Body Topology",
        "description": "Faces and edges of body 0 with types, normals, lengths, and indices for blends/chamfers/shells.",
        "mimeType": "application/json",
    },
    {
        "uri": "nx://assembly/tree",
        "name": "Assembly Tree & Constraints",
        "description": "Recursive component hierarchy, placement poses, and native NX assembly constraints.",
        "mimeType": "application/json",
    },
]


PROMPTS = [
    {
        "name": "design_parametric_part",
        "description": "Step-by-step workflow to design a clean parametric 3D part in Siemens NX (Native or Teamcenter).",
        "arguments": [
            {"name": "part_description", "description": "What part to model and key dimensions in mm", "required": True},
            {"name": "output_path", "description": "Target .prt path (Native) or Teamcenter item name (Managed)", "required": True},
        ],
    },
    {
        "name": "teamcenter_edit_workflow",
        "description": "Safe workflow for inspecting and editing a Teamcenter-managed NX part respecting PDM permissions.",
        "arguments": [
            {"name": "item_id", "description": "Teamcenter Item ID (e.g. 000123)", "required": True},
            {"name": "revision", "description": "Revision ID (e.g. A or 00)", "required": True},
            {"name": "changes", "description": "Requested CAD modifications", "required": True},
        ],
    },
    {
        "name": "inspect_and_measure_part",
        "description": "Inspect an existing NX part and report geometry, features, expressions, and mass.",
        "arguments": [
            {"name": "part_path", "description": "Path to .prt file or @DB/ItemID/Rev", "required": True},
            {"name": "density_kg_m3", "description": "Material density in kg/m^3 (e.g. 7850 steel, 2700 Al, 1240 PLA)", "required": False},
        ],
    },
    {
        "name": "prepare_for_3d_printing",
        "description": "Check dimensions, volume, orient view, capture preview, and export high-res STL.",
        "arguments": [
            {"name": "part_path", "description": "Path to .prt file or @DB/ItemID/Rev", "required": True},
            {"name": "stl_path", "description": "Target local .stl output path", "required": True},
        ],
    },
]


def read_resource(uri, client):
    if uri == "nx://session/status":
        if client.is_alive():
            data = client.call("status", {})
        else:
            data = {"ok": False, "connected": False, "hint": "NX bridge not running. Call nx_launch or run bridge/nx_mcp_journal_bridge.py in NX."}
    elif uri == "nx://teamcenter/status":
        data = client.call("tc_status", {})
    elif uri == "nx://part/summary":
        data = client.call("inspect_part", {"max_items": 60})
    elif uri == "nx://part/expressions":
        data = client.call("list_expressions", {})
    elif uri == "nx://part/topology":
        data = client.call("inspect_topology", {"body_index": 0, "limit": 80})
    elif uri == "nx://assembly/tree":
        data = client.call("assembly_list", {})
    else:
        raise KeyError("Unknown resource URI: %s" % uri)

    return [
        {
            "uri": uri,
            "mimeType": "application/json",
            "text": json.dumps(data, ensure_ascii=False, indent=2),
        }
    ]


def get_prompt(name, arguments=None):
    args = arguments or {}
    if name == "design_parametric_part":
        desc = args.get("part_description", "a mechanical bracket")
        out = args.get("output_path", "part.prt")
        text = (
            "Design the following part in Siemens NX:\n"
            "Specification: %s\nTarget: %s\n\n"
            "Workflow:\n"
            "1. Call nx_tc_status to see whether NX is in Native or Teamcenter Managed Mode.\n"
            "2. In Native mode call nx_new_part(path=%r, units='mm'); in Teamcenter mode call nx_tc_create_item.\n"
            "3. Define key parameters with nx_set_expression.\n"
            "4. Build solid geometry (primitives, sketches + extrude/revolve, holes, blends, chamfers, shell).\n"
            "5. Verify with nx_measure_mass_properties and nx_inspect_part, then save with nx_save_part."
        ) % (desc, out, out)
    elif name == "teamcenter_edit_workflow":
        item_id = args.get("item_id", "")
        rev = args.get("revision", "A")
        changes = args.get("changes", "")
        text = (
            "Safely edit Teamcenter item @DB/%s/%s:\nRequested changes: %s\n\n"
            "1. Call nx_tc_status to verify Teamcenter Managed Mode is active.\n"
            "2. Call nx_open_part(item_id=%r, revision=%r).\n"
            "3. Call nx_tc_status again to verify the part is writable (not Released/Locked).\n"
            "4. Inspect parameters via nx_list_expressions and apply changes.\n"
            "5. Verify mass/topology and save via nx_save_part (uses Teamcenter SmartSave)."
        ) % (item_id, rev, changes, item_id, rev)
    elif name == "inspect_and_measure_part":
        path = args.get("part_path", "")
        dens = args.get("density_kg_m3", "7850")
        text = (
            "Inspect the Siemens NX part %r:\n"
            "1. Open via nx_open_part.\n"
            "2. Call nx_inspect_part and nx_measure_mass_properties(density_kg_m3=%s).\n"
            "3. Summarize bodies, features, expressions, bounding box, and mass."
        ) % (path, dens)
    elif name == "prepare_for_3d_printing":
        path = args.get("part_path", "")
        stl = args.get("stl_path", "")
        text = (
            "Prepare %r for 3D printing and export STL to %r:\n"
            "1. Open via nx_open_part.\n"
            "2. Check dimensions via nx_measure_mass_properties(density_kg_m3=1240).\n"
            "3. Export high-res STL via nx_export(format='stl', output_path=%r, triangle_tol=0.02, adjacency_tol=0.02)."
        ) % (path, stl, stl)
    else:
        raise KeyError("Unknown prompt: %s" % name)

    return {
        "description": next((p["description"] for p in PROMPTS if p["name"] == name), ""),
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }
