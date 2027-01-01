"""Local-LLM-optimized tool catalog (39 tools) for Siemens NX 2412/2414 & Teamcenter.

Includes:
- Native CAD modeling, sketching, features, measurements, viewport, import/export
- Full NX Assembly management, constraints, kinematic joint rotation & interference check
- Sanctioned Teamcenter Managed Mode (NXOpen.PDM / UFUgmgr / @DB/) tools
- Tool-profile filtering ('core', 'modeling', 'teamcenter', 'full') to keep prompt
  token overhead minimal for smaller 7B-14B local LLMs (Qwen, Llama, DeepSeek, Mistral).
"""


def _vec3(desc, default=None):
    schema = {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 3,
        "maxItems": 3,
        "description": desc,
    }
    if default is not None:
        schema["default"] = default
    return schema


def _num_or_expr(desc):
    return {
        "oneOf": [{"type": "number"}, {"type": "string"}],
        "description": desc,
    }


def _bool_enum():
    return {
        "type": "string",
        "enum": ["create", "unite", "subtract", "intersect"],
        "default": "create",
        "description": "Boolean mode: create new body, unite, subtract, or intersect with target.",
    }


TOOLS = [
    # --- A. Session & Part Lifecycle ---
    {
        "name": "nx_status",
        "description": "Check live Siemens NX connection, version, transport (TCP/File-IPC), Teamcenter mode, active work part, and open parts.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "nx_launch",
        "description": "Attach to active NX session, or launch native NX GUI with MCP bridge (in Teamcenter mode, open NX via Teamcenter and play bridge/nx_mcp_journal_bridge.py).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait_timeout": {"type": "number", "default": 60, "description": "Max seconds to wait for NX startup."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_new_part",
        "description": "Create a new NX part (Native mode: .prt path; Teamcenter Managed mode: auto-routes to Teamcenter Item creation using item_type/item_id/revision/folder).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full .prt path (Native mode) or item name fallback."},
                "units": {"type": "string", "enum": ["mm", "inch"], "default": "mm"},
                "overwrite": {"type": "boolean", "default": True},
                "item_type": {"type": "string", "default": "Item", "description": "Teamcenter Item Type (e.g. 'Item', 'Design')."},
                "item_id": {"type": "string", "description": "Optional Teamcenter Item ID (auto-assigned if omitted)."},
                "revision": {"type": "string", "description": "Optional Teamcenter Revision (e.g. 'A' or '00')."},
                "folder": {"type": "string", "default": ":Newstuff", "description": "Teamcenter destination folder."},
                "template": {"type": "string", "description": "Optional template path or @DB/TemplateID/Rev."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_open_part",
        "description": "Open an existing NX part from local disk (.prt) OR Teamcenter (@DB/ItemID/Rev or item_id + revision).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full local .prt path OR Teamcenter @DB/ItemID/Rev spec."},
                "item_id": {"type": "string", "description": "Teamcenter Item ID (alternative to path)."},
                "revision": {"type": "string", "default": "A", "description": "Teamcenter Revision ID when item_id is given."},
                "fit_view": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_save_part",
        "description": "Save the active work part (uses Teamcenter SmartSave automatically in Managed mode, or disk Save/SaveAs in Native mode).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "save_as": {"type": "string", "description": "Optional new .prt path (Native mode Save As)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_close_part",
        "description": "Close the active part (or all open parts), optionally saving first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "save": {"type": "boolean", "default": False},
                "all": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },

    # --- B. Inspection, Measurement & Viewport ---
    {
        "name": "nx_inspect_part",
        "description": "Get compact summary of active part: units, Teamcenter metadata, bodies (bbox/faces/edges), features, sketches, expressions, and assembly components.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_items": {"type": "integer", "default": 60},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_measure_mass_properties",
        "description": "Compute exact Parasolid volume, surface area, centroid, bounding box, extents, and mass.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "description": "Specific body index; omit for all solid bodies."},
                "density_kg_m3": {"type": "number", "description": "Material density in kg/m^3 (7850 steel, 2700 Al, 1020 ABS, 1240 PLA)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_inspect_body_topology",
        "description": "List faces (type, point, normal, radius, bbox) and edges (type, length, start, end) with indices for blends, chamfers, and shells.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "default": 0},
                "include_faces": {"type": "boolean", "default": True},
                "include_edges": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 80},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_view_control",
        "description": "Orient 3D viewport, change shading style, fit view, and optionally capture a PNG/JPEG screenshot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "orient": {
                    "type": "string",
                    "enum": ["isometric", "trimetric", "top", "bottom", "front", "back", "left", "right"],
                },
                "style": {
                    "type": "string",
                    "enum": ["shaded_with_edges", "shaded", "wireframe", "hidden_edges", "studio"],
                },
                "fit": {"type": "boolean", "default": True},
                "screenshot_path": {"type": "string", "description": "Optional .png or .jpg output path."},
                "background": {"type": "string", "enum": ["original", "white"], "default": "original"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_undo",
        "description": "Undo the last N operations in NX.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {"type": "integer", "default": 1, "minimum": 1},
            },
            "additionalProperties": False,
        },
    },

    # --- C. Parametric Expressions & Feature Management ---
    {
        "name": "nx_list_expressions",
        "description": "List parametric expressions (name, formula/RHS, value, units) in active part.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prefix": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_set_expression",
        "description": "Create or update one or more parametric expressions and regenerate the 3D model.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "value": _num_or_expr("Numeric value or formula string."),
                "expressions": {"type": "object", "additionalProperties": True},
                "unit": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_manage_feature",
        "description": "Suppress, unsuppress, delete, or rename a feature by name or index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["suppress", "unsuppress", "delete", "rename"]},
                "feature_name": {"type": "string"},
                "feature_index": {"type": "integer"},
                "new_name": {"type": "string"},
            },
            "required": ["operation"],
            "additionalProperties": False,
        },
    },

    # --- D. Solid Primitives & Booleans ---
    {
        "name": "nx_create_block",
        "description": "Create a parametric rectangular block (length=X, width=Y, height=Z) with optional boolean.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": _vec3("Corner origin [x, y, z].", [0, 0, 0]),
                "length": _num_or_expr("X dimension."),
                "width": _num_or_expr("Y dimension."),
                "height": _num_or_expr("Z dimension."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "required": ["length", "width", "height"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_create_cylinder",
        "description": "Create a parametric cylinder along an axis with optional boolean.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": _vec3("Base center [x, y, z].", [0, 0, 0]),
                "axis": _vec3("Axis direction [dx, dy, dz].", [0, 0, 1]),
                "diameter": _num_or_expr("Cylinder diameter."),
                "height": _num_or_expr("Cylinder height."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "required": ["diameter", "height"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_create_cone",
        "description": "Create a parametric cone or frustum (set top_diameter=0 for pointed cone).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "origin": _vec3("Base center [x, y, z].", [0, 0, 0]),
                "axis": _vec3("Axis direction [dx, dy, dz].", [0, 0, 1]),
                "base_diameter": _num_or_expr("Base diameter."),
                "top_diameter": _num_or_expr("Top diameter (0 for cone)."),
                "height": _num_or_expr("Height along axis."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "required": ["base_diameter", "height"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_create_sphere",
        "description": "Create a parametric sphere at center with diameter and optional boolean.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "center": _vec3("Center [x, y, z].", [0, 0, 0]),
                "diameter": _num_or_expr("Sphere diameter."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "required": ["diameter"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_boolean",
        "description": "Perform boolean unite, subtract, or intersect between existing solid bodies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["unite", "subtract", "intersect"]},
                "target_body_index": {"type": "integer", "default": 0},
                "tool_body_indices": {"type": "array", "items": {"type": "integer"}},
                "keep_target": {"type": "boolean", "default": False},
                "keep_tool": {"type": "boolean", "default": False},
            },
            "required": ["operation", "tool_body_indices"],
            "additionalProperties": False,
        },
    },

    # --- E. 2D Sketching & Sketch-Based 3D Modeling ---
    {
        "name": "nx_create_sketch",
        "description": (
            "Create a 2D sketch on XY/XZ/YZ (with optional offset or custom normal) containing entities: "
            "rectangle, circle, line, arc, polygon, or polyline."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "plane": {"type": "string", "enum": ["XY", "XZ", "YZ"], "default": "XY"},
                "offset": {"type": "number", "default": 0},
                "origin": _vec3("Optional custom plane origin."),
                "normal": _vec3("Optional custom plane normal."),
                "x_axis": _vec3("Optional custom sketch X axis."),
                "entities": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["entities"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_extrude",
        "description": "Extrude a sketch into a solid body with optional draft angle, symmetric mode, and boolean.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sketch_name": {"type": "string"},
                "start_distance": _num_or_expr("Start limit distance (default 0)."),
                "end_distance": _num_or_expr("End limit distance (default 25)."),
                "symmetric": {"type": "boolean", "default": False},
                "direction": _vec3("Optional custom extrusion vector."),
                "draft_angle": {"type": "number", "default": 0},
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_revolve",
        "description": "Revolve a 2D sketch around an axis to create a rotational solid.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sketch_name": {"type": "string"},
                "axis_origin": _vec3("Point on revolve axis.", [0, 0, 0]),
                "axis_direction": _vec3("Axis direction vector.", [0, 0, 1]),
                "axis_preset": {"type": "string", "enum": ["X", "Y", "Z"]},
                "start_angle": _num_or_expr("Start angle in degrees (default 0)."),
                "end_angle": _num_or_expr("End angle in degrees (default 360)."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },

    # --- F. Engineering Detail Features ---
    {
        "name": "nx_edge_blend",
        "description": "Apply fillets (edge blends) using edge_indices or smart edge_filter ('all','top','bottom','vertical','horizontal','circular','linear').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "default": 0},
                "radius": _num_or_expr("Fillet radius."),
                "edge_filter": {
                    "type": "string",
                    "enum": ["all", "top", "bottom", "vertical", "horizontal", "circular", "linear"],
                    "default": "all",
                },
                "edge_indices": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["radius"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_chamfer",
        "description": "Apply symmetric, asymmetric (distance + distance2), or offset+angle chamfers to edges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "default": 0},
                "distance": _num_or_expr("Primary chamfer offset."),
                "distance2": _num_or_expr("Optional second offset."),
                "angle": _num_or_expr("Optional angle in degrees."),
                "edge_filter": {
                    "type": "string",
                    "enum": ["all", "top", "bottom", "vertical", "horizontal", "circular", "linear"],
                    "default": "top",
                },
                "edge_indices": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["distance"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_shell",
        "description": "Hollow out a solid body with wall thickness, piercing faces via face_filter or face_indices.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "default": 0},
                "thickness": _num_or_expr("Wall thickness."),
                "face_filter": {
                    "type": "string",
                    "enum": ["top", "bottom", "front", "back", "largest_planar", "cylindrical"],
                    "default": "top",
                },
                "face_indices": {"type": "array", "items": {"type": "integer"}},
                "outward": {"type": "boolean", "default": False},
            },
            "required": ["thickness"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_create_hole",
        "description": "Drill a simple, counterbored, or countersunk hole into a body at position along direction.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_body_index": {"type": "integer", "default": 0},
                "position": _vec3("Entry center point [x, y, z]."),
                "direction": _vec3("Drilling direction vector.", [0, 0, -1]),
                "diameter": _num_or_expr("Main hole diameter."),
                "depth": {"type": "number", "default": 20},
                "through_all": {"type": "boolean", "default": False},
                "counterbore_diameter": {"type": "number"},
                "counterbore_depth": {"type": "number"},
                "countersink_diameter": {"type": "number"},
                "countersink_angle": {"type": "number", "default": 90},
            },
            "required": ["position", "diameter"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_transform_body",
        "description": "Translate, rotate, mirror, copy, or pattern (linear/circular) a body.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "body_index": {"type": "integer", "default": 0},
                "mode": {"type": "string", "enum": ["translate", "rotate", "mirror", "linear_pattern", "circular_pattern"]},
                "copy": {"type": "boolean", "default": False},
                "copies": {"type": "integer", "default": 1},
                "delta": _vec3("Translation step [dx, dy, dz]."),
                "axis_origin": _vec3("Axis point.", [0, 0, 0]),
                "axis_direction": _vec3("Axis vector.", [0, 0, 1]),
                "angle_deg": _num_or_expr("Rotation step in degrees."),
                "plane_origin": _vec3("Mirror plane point.", [0, 0, 0]),
                "plane_normal": _vec3("Mirror plane normal.", [1, 0, 0]),
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },

    # --- G. Exchange & Custom NXOpen Python Scripting ---
    {
        "name": "nx_export",
        "description": "Export active part to local disk as STL, STEP (AP214/AP203), IGES, DXF, DWG, or Parasolid (.x_t).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": ["stl", "step", "step214", "step203", "iges", "dxf", "dwg", "parasolid"]},
                "output_path": {"type": "string"},
                "body_index": {"type": "integer"},
                "triangle_tol": {"type": "number", "default": 0.025},
                "adjacency_tol": {"type": "number", "default": 0.025},
            },
            "required": ["format", "output_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_import",
        "description": "Import STEP, IGES, or Parasolid into active part, OR add a .prt / @DB/Item/Rev as an Assembly Component.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "Local file path or @DB/ItemID/Rev."},
                "format": {"type": "string", "enum": ["component", "step", "iges", "parasolid"]},
                "component_name": {"type": "string"},
                "position": _vec3("Component placement [x, y, z].", [0, 0, 0]),
                "rotation_deg": _vec3("Component Euler ZYX angles.", [0, 0, 0]),
                "reference_set": {"type": "string", "default": "MODEL"},
            },
            "required": ["input_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_run_nxopen_python",
        "description": (
            "Advanced: Execute custom NXOpen Python code inside the live NX session (Python 3.11 in NX 2412/2414). "
            "Pre-bound variables: session, uf, work_part. Assign JSON-serializable output to 'result' or print to stdout."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "NXOpen Python code."},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },

    # --- H. Native NX Assembly Management, Constraints & Kinematics ---
    {
        "name": "nx_assembly_list",
        "description": "Inspect the full assembly tree (components, paths, positions, matrices) and all assembly constraints with solver status.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "nx_assembly_add_component",
        "description": "Add a .prt file or Teamcenter @DB/ItemID/Rev as a component in the active NX assembly with optional Fix constraint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_path": {"type": "string", "description": "Local .prt path OR Teamcenter @DB/ItemID/Rev."},
                "item_id": {"type": "string", "description": "Teamcenter Item ID (alternative to part_path)."},
                "revision": {"type": "string", "default": "A"},
                "component_name": {"type": "string"},
                "position": _vec3("Placement origin [x, y, z].", [0, 0, 0]),
                "rotation_deg": _vec3("Euler ZYX rotation [rx, ry, rz] in deg.", [0, 0, 0]),
                "matrix_3x3": {"type": "array", "items": {"type": "number"}, "minItems": 9, "maxItems": 9},
                "reference_set": {"type": "string", "default": "Entire Part"},
                "fix": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_move_component",
        "description": "Move or rotate one or more assembly components (supports translation delta or exact 3D joint rotation around axis_origin + axis_direction by angle_deg).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "component_name": {"type": "string"},
                "component_names": {"type": "array", "items": {"type": "string"}},
                "delta": _vec3("Translation vector [dx, dy, dz]."),
                "axis_origin": _vec3("Joint rotation axis origin [x, y, z]."),
                "axis_direction": _vec3("Joint rotation axis direction [dx, dy, dz]."),
                "angle_deg": {"type": "number"},
                "rotation_deg": _vec3("Euler ZYX rotation [rx, ry, rz]."),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_constrain",
        "description": "Create a native NX Assembly Constraint (fix, touch, align, concentric, distance, parallel, perpendicular, angle, bond, align_lock, hinge) and solve.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "constraint_type": {
                    "type": "string",
                    "enum": ["fix", "touch", "align", "concentric", "distance", "parallel", "perpendicular", "angle", "bond", "align_lock", "hinge"],
                },
                "component1": {"type": "string"},
                "component2": {"type": "string"},
                "face_index1": {"type": "integer"},
                "face_index2": {"type": "integer"},
                "body_index1": {"type": "integer", "default": 0},
                "body_index2": {"type": "integer", "default": 0},
                "uses_axis1": {"type": "boolean"},
                "uses_axis2": {"type": "boolean"},
                "alignment": {"type": "string", "enum": ["infer", "co_align", "contra_align"]},
                "value": _num_or_expr("Distance (mm) or angle (deg)."),
            },
            "required": ["constraint_type", "component1"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_manage",
        "description": "Suppress, unsuppress, delete, rename a component, switch work component, or run pairwise solid interference detection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["suppress", "unsuppress", "delete", "rename", "set_work_component", "check_interference"],
                },
                "component_name": {"type": "string"},
                "new_name": {"type": "string"},
            },
            "required": ["operation"],
            "additionalProperties": False,
        },
    },

    # --- I. Teamcenter Managed Mode (NXOpen.PDM / UFUgmgr) ---
    {
        "name": "nx_tc_status",
        "description": "Inspect Teamcenter Managed Mode state, active part Item ID / Revision / Dataset / PDM attributes, and whether the part is writable or read-only/released.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "nx_tc_search",
        "description": "Query Teamcenter revisions for a known Item ID, or list all currently loaded Teamcenter-managed parts in the NX session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "Teamcenter Item ID to query revisions for (omit to list loaded TC parts)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_tc_create_item",
        "description": "Create a new Teamcenter-managed NX part using official NXOpen.PDM PartOperationCreateBuilder + FileNew (respects BMIDE naming rules & permissions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "item_type": {"type": "string", "default": "Item", "description": "Teamcenter Item Type (e.g. 'Item', 'Design')."},
                "item_id": {"type": "string", "description": "Optional Item ID (auto-generated by Teamcenter if omitted)."},
                "revision": {"type": "string", "description": "Optional Revision ID (e.g. 'A' or '00')."},
                "name": {"type": "string", "description": "Optional Item Name / Description."},
                "folder": {"type": "string", "default": ":Newstuff", "description": "Teamcenter destination folder."},
                "units": {"type": "string", "enum": ["mm", "inch"], "default": "mm"},
                "template": {"type": "string", "description": "Optional Teamcenter template spec (e.g. '@DB/model-plain-1-mm-template/A')."},
                "application": {"type": "string", "default": "ModelTemplate", "description": "ModelTemplate or AssemblyTemplate."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_tc_export_native",
        "description": "Export the active Teamcenter-managed part to a local neutral CAD file (STEP, STL, Parasolid, IGES) for offline analysis or 3D printing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": ["step", "step214", "stl", "parasolid", "iges"], "default": "step"},
                "output_path": {"type": "string", "description": "Local destination path (e.g. C:\\temp\\part.stp)."},
                "triangle_tol": {"type": "number", "default": 0.025},
            },
            "required": ["output_path"],
            "additionalProperties": False,
        },
    },
]


# Local-LLM curated tool profiles to reduce prompt tokens for smaller 7B-14B models
_PROFILES = {
    "core": {
        "nx_status", "nx_tc_status", "nx_new_part", "nx_open_part", "nx_save_part",
        "nx_inspect_part", "nx_measure_mass_properties", "nx_view_control",
        "nx_create_block", "nx_create_cylinder", "nx_create_sketch", "nx_extrude",
        "nx_create_hole", "nx_export",
    },
    "modeling": {
        "nx_status", "nx_launch", "nx_new_part", "nx_open_part", "nx_save_part", "nx_close_part",
        "nx_inspect_part", "nx_measure_mass_properties", "nx_inspect_body_topology", "nx_view_control", "nx_undo",
        "nx_list_expressions", "nx_set_expression", "nx_manage_feature",
        "nx_create_block", "nx_create_cylinder", "nx_create_cone", "nx_create_sphere", "nx_boolean",
        "nx_create_sketch", "nx_extrude", "nx_revolve",
        "nx_edge_blend", "nx_chamfer", "nx_shell", "nx_create_hole", "nx_transform_body",
        "nx_export", "nx_import",
    },
    "teamcenter": {
        "nx_status", "nx_tc_status", "nx_tc_search", "nx_tc_create_item", "nx_tc_export_native",
        "nx_open_part", "nx_save_part", "nx_close_part",
        "nx_inspect_part", "nx_measure_mass_properties", "nx_inspect_body_topology", "nx_view_control", "nx_undo",
        "nx_list_expressions", "nx_set_expression", "nx_manage_feature",
        "nx_create_block", "nx_create_cylinder", "nx_create_sketch", "nx_extrude",
        "nx_edge_blend", "nx_chamfer", "nx_create_hole",
        "nx_assembly_list", "nx_assembly_add_component", "nx_assembly_manage",
    },
}


def get_tools_for_profile(profile="full"):
    p = (profile or "full").strip().lower()
    allowed = _PROFILES.get(p)
    if not allowed:
        return list(TOOLS)
    return [t for t in TOOLS if t["name"] in allowed]


_ACTION_MAP = {
    "nx_status": "status",
    "nx_new_part": "new_part",
    "nx_open_part": "open_part",
    "nx_save_part": "save_part",
    "nx_close_part": "close_part",
    "nx_inspect_part": "inspect_part",
    "nx_measure_mass_properties": "mass_properties",
    "nx_inspect_body_topology": "inspect_topology",
    "nx_view_control": "view_control",
    "nx_undo": "undo",
    "nx_list_expressions": "list_expressions",
    "nx_set_expression": "set_expression",
    "nx_manage_feature": "manage_feature",
    "nx_create_block": "create_block",
    "nx_create_cylinder": "create_cylinder",
    "nx_create_cone": "create_cone",
    "nx_create_sphere": "create_sphere",
    "nx_boolean": "boolean",
    "nx_create_sketch": "create_sketch",
    "nx_extrude": "extrude",
    "nx_revolve": "revolve",
    "nx_edge_blend": "edge_blend",
    "nx_chamfer": "chamfer",
    "nx_shell": "shell",
    "nx_create_hole": "create_hole",
    "nx_transform_body": "transform_body",
    "nx_export": "export",
    "nx_import": "import",
    "nx_run_nxopen_python": "run_nxopen_python",
    "nx_assembly_list": "assembly_list",
    "nx_assembly_add_component": "assembly_add",
    "nx_assembly_move_component": "assembly_move",
    "nx_assembly_constrain": "assembly_constrain",
    "nx_assembly_manage": "assembly_manage",
    "nx_tc_status": "tc_status",
    "nx_tc_search": "tc_search",
    "nx_tc_create_item": "tc_create_item",
    "nx_tc_export_native": "export",
}


def dispatch_tool(name, arguments, client):
    """Execute a tool call by name and return a JSON-serializable result dict."""
    args = dict(arguments or {})

    if name == "nx_launch":
        wait = float(args.get("wait_timeout", 60.0))
        return client.launch_nx(wait_timeout=wait)

    if name == "nx_status":
        if client.is_alive(timeout=1.5):
            res = client.call("status", {}, timeout=5.0)
            res["transport"] = client.active_transport()
            return res
        return {
            "ok": True,
            "connected": False,
            "nx_running": False,
            "bridge_endpoint": "%s:%d" % (client.host, client.port),
            "ipc_dir": client.ipc_dir,
            "hint": (
                "NX bridge is not connected yet. In Native mode call nx_launch; "
                "in Teamcenter mode open NX via Teamcenter and play bridge/nx_mcp_journal_bridge.py (Alt+F8)."
            ),
        }

    if name == "nx_open_part" and not args.get("path") and args.get("item_id"):
        rev = args.get("revision", "A")
        args["path"] = "@DB/%s/%s" % (args["item_id"], rev)

    if name == "nx_assembly_add_component" and not args.get("part_path") and args.get("item_id"):
        rev = args.get("revision", "A")
        args["part_path"] = "@DB/%s/%s" % (args["item_id"], rev)

    if name == "nx_transform_body":
        mode = str(args.get("mode", "")).lower()
        if mode in ("linear_pattern", "circular_pattern"):
            args["copy"] = True

    action = _ACTION_MAP.get(name)
    if not action:
        return {"ok": False, "error": "Unknown tool: %s" % name}

    return client.call(action, args)


def export_openai_tools(profile="full"):
    """Export tools in OpenAI/Ollama/LM-Studio function-calling format."""
    out = []
    for t in get_tools_for_profile(profile):
        out.append(
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
        )
    return out
