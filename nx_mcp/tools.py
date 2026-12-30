"""Local-LLM-optimized tool catalog and dispatcher for Siemens NX 11.0.

Design principles for local models (Qwen, Llama, Mistral, DeepSeek, Gemma, Phi):
- Flat, predictable parameter names with clear defaults (mm, Z-up, origin [0,0,0]).
- Concise descriptions that minimize prompt-token overhead.
- Smart edge/face filters (e.g. 'top', 'vertical', 'circular') so models don't
  have to guess low-level B-rep tags.
- Full OpenAI/Ollama tool-schema export via export_openai_tools().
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
        "description": "Check live Siemens NX 11.0 connection, version, active work part, and open parts.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "nx_launch",
        "description": "Launch Siemens NX 11.0 GUI with the MCP bridge active (no-op if already running).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait_timeout": {"type": "number", "default": 45, "description": "Max seconds to wait for NX startup."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_new_part",
        "description": "Create a new NX 11.0 .prt file and make it the active work/display part.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full output path ending in .prt."},
                "units": {"type": "string", "enum": ["mm", "inch"], "default": "mm"},
                "overwrite": {"type": "boolean", "default": True},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_open_part",
        "description": "Open an existing Siemens NX .prt file in live NX 11.0.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path to existing .prt file."},
                "fit_view": {"type": "boolean", "default": True},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_save_part",
        "description": "Save the active work part, or Save As to a new .prt path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "save_as": {"type": "string", "description": "Optional new .prt path for Save As."},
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
                "save": {"type": "boolean", "default": False, "description": "Save before closing."},
                "all": {"type": "boolean", "default": False, "description": "Close all open parts."},
            },
            "additionalProperties": False,
        },
    },

    # --- B. Inspection, Measurement & Viewport ---
    {
        "name": "nx_inspect_part",
        "description": "Get compact summary of active part: units, bodies (bbox/faces/edges), feature tree, sketches, expressions, and assembly components.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_items": {"type": "integer", "default": 60, "description": "Max features/expressions to list."},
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
                "density_kg_m3": {"type": "number", "description": "Material density in kg/m^3 (e.g. 7850 steel, 2700 Al, 1240 PLA)."},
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
        "description": "Undo the last N operations in NX 11.0.",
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
                "prefix": {"type": "string", "description": "Optional case-insensitive name prefix filter."},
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
                "name": {"type": "string", "description": "Expression name (single update)."},
                "value": _num_or_expr("Numeric value or formula string (e.g. 50 or 'length/2')."),
                "expressions": {
                    "type": "object",
                    "description": "Batch map of {name: value_or_formula}.",
                    "additionalProperties": True,
                },
                "unit": {"type": "string", "description": "Optional NX unit name (e.g. MilliMeter, Degrees)."},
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
                "feature_name": {"type": "string", "description": "Exact feature name (e.g. 'Block(0)')."},
                "feature_index": {"type": "integer", "description": "0-based index from nx_inspect_part."},
                "new_name": {"type": "string", "description": "New name when operation='rename'."},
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
                "length": _num_or_expr("X dimension (number or expression)."),
                "width": _num_or_expr("Y dimension (number or expression)."),
                "height": _num_or_expr("Z dimension (number or expression)."),
                "boolean": _bool_enum(),
                "target_body_index": {"type": "integer", "description": "Target body index for unite/subtract/intersect."},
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
                "tool_body_indices": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "List of tool body indices (e.g. [1]).",
                },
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
            "rectangle {type:'rectangle',x,y,width,height,centered}, circle {type:'circle',cx,cy,radius}, "
            "line {type:'line',x1,y1,x2,y2}, arc {type:'arc',cx,cy,radius,start_angle,end_angle}, "
            "polygon {type:'polygon',cx,cy,radius,sides,rotation_deg}, or polyline {type:'polyline',points:[[x,y],...],closed}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Optional sketch name."},
                "plane": {"type": "string", "enum": ["XY", "XZ", "YZ"], "default": "XY"},
                "offset": {"type": "number", "default": 0, "description": "Offset distance along plane normal."},
                "origin": _vec3("Optional custom plane origin [x, y, z]."),
                "normal": _vec3("Optional custom plane normal [nx, ny, nz]."),
                "x_axis": _vec3("Optional custom sketch X axis."),
                "entities": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of 2D curve entity dicts.",
                },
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
                "sketch_name": {"type": "string", "description": "Sketch name (omit to use most recent sketch)."},
                "start_distance": _num_or_expr("Start limit distance (default 0)."),
                "end_distance": _num_or_expr("End limit distance (default 25)."),
                "symmetric": {"type": "boolean", "default": False, "description": "Extrude symmetrically by end_distance in both directions."},
                "direction": _vec3("Optional custom extrusion vector (default: sketch normal)."),
                "draft_angle": {"type": "number", "default": 0, "description": "Optional draft angle in degrees."},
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
                "sketch_name": {"type": "string", "description": "Sketch name (omit for most recent)."},
                "axis_origin": _vec3("Point on revolve axis [x, y, z].", [0, 0, 0]),
                "axis_direction": _vec3("Axis direction vector [dx, dy, dz].", [0, 0, 1]),
                "axis_preset": {"type": "string", "enum": ["X", "Y", "Z"], "description": "Shortcut for world X/Y/Z axis."},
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
        "description": "Apply fillets (edge blends) to a body using edge_indices or smart edge_filter ('all','top','bottom','vertical','horizontal','circular','linear').",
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
                "edge_indices": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Explicit edge indices from nx_inspect_body_topology (overrides edge_filter).",
                },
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
                "distance2": _num_or_expr("Optional second offset for asymmetric chamfer."),
                "angle": _num_or_expr("Optional angle in degrees for offset+angle chamfer."),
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
        "description": "Hollow out a solid body with constant wall thickness, piercing faces via face_filter or face_indices.",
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
                "outward": {"type": "boolean", "default": False, "description": "Thicken outward instead of inward."},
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
                "position": _vec3("Entry center point [x, y, z] on the surface."),
                "direction": _vec3("Drilling direction vector into the part.", [0, 0, -1]),
                "diameter": _num_or_expr("Main hole diameter."),
                "depth": {"type": "number", "default": 20, "description": "Hole depth (ignored if through_all=true)."},
                "through_all": {"type": "boolean", "default": False},
                "counterbore_diameter": {"type": "number", "description": "Optional counterbore diameter."},
                "counterbore_depth": {"type": "number", "description": "Optional counterbore depth."},
                "countersink_diameter": {"type": "number", "description": "Optional countersink top diameter."},
                "countersink_angle": {"type": "number", "default": 90, "description": "Countersink included angle in degrees."},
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
                "copy": {"type": "boolean", "default": False, "description": "Copy instead of moving original (always true for patterns)."},
                "copies": {"type": "integer", "default": 1, "description": "Number of copies for copy/pattern modes."},
                "delta": _vec3("Translation step [dx, dy, dz] for translate/linear_pattern."),
                "axis_origin": _vec3("Axis point [x, y, z] for rotate/circular_pattern.", [0, 0, 0]),
                "axis_direction": _vec3("Axis vector [dx, dy, dz] for rotate/circular_pattern.", [0, 0, 1]),
                "angle_deg": _num_or_expr("Rotation step in degrees for rotate/circular_pattern."),
                "plane_origin": _vec3("Mirror plane point [x, y, z] for mirror.", [0, 0, 0]),
                "plane_normal": _vec3("Mirror plane normal [nx, ny, nz] for mirror.", [1, 0, 0]),
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
    },

    # --- G. Exchange, Assemblies & Custom NXOpen Scripting ---
    {
        "name": "nx_export",
        "description": "Export the active NX 11.0 part to STL (3D printing), STEP (AP214/AP203), IGES, DXF, DWG, or Parasolid (.x_t).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "format": {"type": "string", "enum": ["stl", "step", "step214", "step203", "iges", "dxf", "dwg", "parasolid"]},
                "output_path": {"type": "string", "description": "Full output file path."},
                "body_index": {"type": "integer", "description": "Optional specific body index (STL only)."},
                "triangle_tol": {"type": "number", "default": 0.025, "description": "STL triangle chord tolerance."},
                "adjacency_tol": {"type": "number", "default": 0.025, "description": "STL adjacency tolerance."},
            },
            "required": ["format", "output_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_import",
        "description": "Import STEP, IGES, or Parasolid geometry into active part, OR add an existing .prt file as an Assembly Component.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "Full path to file to import (.prt/.stp/.igs/.x_t)."},
                "format": {"type": "string", "enum": ["component", "step", "iges", "parasolid"], "description": "Auto-detected from extension if omitted."},
                "component_name": {"type": "string", "description": "Component name when adding a .prt assembly component."},
                "position": _vec3("Assembly component placement [x, y, z].", [0, 0, 0]),
                "rotation_deg": _vec3("Assembly component Euler ZYX angles [rx, ry, rz] in deg.", [0, 0, 0]),
                "reference_set": {"type": "string", "default": "MODEL"},
            },
            "required": ["input_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_run_nxopen_python",
        "description": (
            "Advanced: Execute custom Python 3.4 NXOpen code directly inside the live NX 11.0 session. "
            "Pre-bound variables: session, uf, work_part. Assign JSON-serializable output to 'result' or print to stdout."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python 3.4 compatible NXOpen code (no f-strings)."},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
    },

    # --- H. Native NX 11.0 Assembly Management, Constraints & Kinematics ---
    {
        "name": "nx_assembly_list",
        "description": "Inspect the full assembly tree (components, paths, positions, orientation matrices) and all assembly constraints with solver status.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "nx_assembly_add_component",
        "description": "Add a .prt file as a component in the active NX assembly at position [x,y,z] and orientation (rotation_deg or matrix_3x3), optionally applying a Fix constraint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "part_path": {"type": "string", "description": "Full path to component .prt file."},
                "component_name": {"type": "string", "description": "Unique name for this component instance."},
                "position": _vec3("Placement origin [x, y, z].", [0, 0, 0]),
                "rotation_deg": _vec3("Euler ZYX rotation [rx, ry, rz] in degrees.", [0, 0, 0]),
                "matrix_3x3": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 9,
                    "maxItems": 9,
                    "description": "Optional exact 3x3 orientation matrix [Xx,Xy,Xz,Yx,Yy,Yz,Zx,Zy,Zz] (overrides rotation_deg).",
                },
                "reference_set": {"type": "string", "default": "Entire Part"},
                "fix": {"type": "boolean", "default": False, "description": "Lock component with a native NX Fix assembly constraint."},
            },
            "required": ["part_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_move_component",
        "description": "Move or rotate one or more assembly components (supports translation delta or exact 3D joint rotation around axis_origin + axis_direction by angle_deg).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "component_name": {"type": "string", "description": "Single component name to move."},
                "component_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Multiple components to move/rotate together (e.g. kinematic robot link chain).",
                },
                "delta": _vec3("Translation vector [dx, dy, dz]."),
                "axis_origin": _vec3("Joint rotation axis origin [x, y, z]."),
                "axis_direction": _vec3("Joint rotation axis direction [dx, dy, dz]."),
                "angle_deg": {"type": "number", "description": "Rotation angle in degrees around axis."},
                "rotation_deg": _vec3("Euler ZYX rotation [rx, ry, rz] around world origin."),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_constrain",
        "description": "Create a native NX 11.0 Assembly Constraint (fix, touch, align, concentric, distance, parallel, perpendicular, angle, bond, align_lock, hinge) and solve.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "constraint_type": {
                    "type": "string",
                    "enum": ["fix", "touch", "align", "concentric", "distance", "parallel", "perpendicular", "angle", "bond", "align_lock", "hinge"],
                },
                "component1": {"type": "string", "description": "First component name."},
                "component2": {"type": "string", "description": "Second component name (required except for 'fix')."},
                "face_index1": {"type": "integer", "description": "Face index on component1 body."},
                "face_index2": {"type": "integer", "description": "Face index on component2 body."},
                "body_index1": {"type": "integer", "default": 0},
                "body_index2": {"type": "integer", "default": 0},
                "uses_axis1": {"type": "boolean", "description": "Use cylinder/cone axis of face1."},
                "uses_axis2": {"type": "boolean", "description": "Use cylinder/cone axis of face2."},
                "alignment": {"type": "string", "enum": ["infer", "co_align", "contra_align"]},
                "value": _num_or_expr("Distance (mm) or angle (deg) for distance/angle constraints."),
            },
            "required": ["constraint_type", "component1"],
            "additionalProperties": False,
        },
    },
    {
        "name": "nx_assembly_manage",
        "description": "Suppress, unsuppress, delete, rename a component, switch work component (in-context editing), or run pairwise solid interference detection across the assembly.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["suppress", "unsuppress", "delete", "rename", "set_work_component", "check_interference"],
                },
                "component_name": {"type": "string", "description": "Target component name (empty resets to top assembly for set_work_component)."},
                "new_name": {"type": "string", "description": "New name when operation='rename'."},
            },
            "required": ["operation"],
            "additionalProperties": False,
        },
    },
]


# Map MCP tool names -> NX bridge action names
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
}


def dispatch_tool(name, arguments, client):
    """Execute a tool call by name and return a JSON-serializable result dict."""
    args = dict(arguments or {})

    if name == "nx_launch":
        wait = float(args.get("wait_timeout", 45.0))
        return client.launch_nx(wait_timeout=wait)

    if name == "nx_status":
        if client.is_alive(timeout=1.5):
            return client.call("status", {}, timeout=5.0)
        return {
            "ok": True,
            "connected": False,
            "nx_running": False,
            "bridge_endpoint": "%s:%d" % (client.host, client.port),
            "hint": "NX 11.0 MCP bridge is not active yet. Call nx_launch to start NX 11.0.",
        }

    if name == "nx_transform_body":
        mode = str(args.get("mode", "")).lower()
        if mode in ("linear_pattern", "circular_pattern"):
            args["copy"] = True

    action = _ACTION_MAP.get(name)
    if not action:
        return {"ok": False, "error": "Unknown tool: %s" % name}

    return client.call(action, args)


def export_openai_tools():
    """Export all tools in OpenAI/Ollama/LM-Studio function-calling format."""
    out = []
    for t in TOOLS:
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
