"""MCP Resources and Prompts for Siemens NX 11.0 workflows."""

import json


RESOURCES = [
    {
        "uri": "nx://session/status",
        "name": "NX 11.0 Session Status",
        "description": "Live connection status, NX version, active work/display part, and open parts.",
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
        "description": "Step-by-step workflow to design a clean parametric 3D part in Siemens NX 11.0.",
        "arguments": [
            {"name": "part_description", "description": "What part to model and key dimensions in mm", "required": True},
            {"name": "output_path", "description": "Target .prt file path", "required": True},
        ],
    },
    {
        "name": "inspect_and_measure_part",
        "description": "Inspect an existing NX 11.0 .prt file and report geometry, features, expressions, and mass.",
        "arguments": [
            {"name": "part_path", "description": "Path to existing .prt file", "required": True},
            {"name": "density_kg_m3", "description": "Optional material density in kg/m^3 (e.g. 7850 steel, 2700 Al, 1240 PLA)", "required": False},
        ],
    },
    {
        "name": "prepare_for_3d_printing",
        "description": "Check dimensions, wall thickness/volume, orient view, capture preview, and export high-res STL.",
        "arguments": [
            {"name": "part_path", "description": "Path to .prt file", "required": True},
            {"name": "stl_path", "description": "Target .stl output path", "required": True},
        ],
    },
    {
        "name": "modify_part_parameters",
        "description": "Safely read expressions, modify target parameters, verify regeneration, and save.",
        "arguments": [
            {"name": "part_path", "description": "Path to .prt file", "required": True},
            {"name": "changes", "description": "Requested dimensional/parameter changes", "required": True},
        ],
    },
]


def read_resource(uri, client):
    if uri == "nx://session/status":
        if client.is_alive():
            data = client.call("status", {})
        else:
            data = {"ok": False, "connected": False, "hint": "NX 11.0 is not running. Call nx_launch."}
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
        out = args.get("output_path", r"C:\Users\Cinab\Desktop\Projeler\nx_mcp\part.prt")
        text = (
            "Design the following part in Siemens NX 11.0:\n"
            "Specification: %s\nTarget .prt path: %s\n\n"
            "Recommended workflow:\n"
            "1. Call nx_new_part(path=%r, units='mm').\n"
            "2. Define key design dimensions as parametric expressions with nx_set_expression.\n"
            "3. Build the base solid using nx_create_block/cylinder/cone/sphere or nx_create_sketch + nx_extrude/nx_revolve.\n"
            "4. Add cutouts/holes (nx_create_hole or boolean subtract) and detail features (nx_edge_blend, nx_chamfer, nx_shell).\n"
            "5. Verify geometry with nx_measure_mass_properties and nx_inspect_part.\n"
            "6. Save with nx_save_part."
        ) % (desc, out, out)
    elif name == "inspect_and_measure_part":
        path = args.get("part_path", "")
        dens = args.get("density_kg_m3", "7850")
        text = (
            "Inspect the Siemens NX 11.0 part at %r:\n"
            "1. Open it using nx_open_part.\n"
            "2. Call nx_inspect_part to list bodies, features, sketches, and expressions.\n"
            "3. Call nx_measure_mass_properties(density_kg_m3=%s) for volume, surface area, bounding box, and mass.\n"
            "4. Summarize key findings concisely."
        ) % (path, dens)
    elif name == "prepare_for_3d_printing":
        path = args.get("part_path", "")
        stl = args.get("stl_path", "")
        text = (
            "Prepare %r for 3D printing and export to %r:\n"
            "1. Open the part with nx_open_part.\n"
            "2. Measure bounding box and volume with nx_measure_mass_properties(density_kg_m3=1240) (PLA estimate).\n"
            "3. Orient view with nx_view_control(orient='isometric', style='shaded_with_edges', fit=true).\n"
            "4. Export high-resolution STL via nx_export(format='stl', output_path=%r, triangle_tol=0.02, adjacency_tol=0.02)."
        ) % (path, stl, stl)
    elif name == "modify_part_parameters":
        path = args.get("part_path", "")
        changes = args.get("changes", "")
        text = (
            "Modify parameters of %r:\nRequested changes: %s\n\n"
            "1. Open with nx_open_part.\n"
            "2. Inspect existing parameters with nx_list_expressions.\n"
            "3. Apply updates via nx_set_expression and verify update_errors == 0.\n"
            "4. Check updated dimensions with nx_measure_mass_properties and save with nx_save_part."
        ) % (path, changes)
    else:
        raise KeyError("Unknown prompt: %s" % name)

    return {
        "description": next((p["description"] for p in PROMPTS if p["name"] == name), ""),
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }
