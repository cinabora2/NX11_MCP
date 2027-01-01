# =============================================================================
# Siemens NX 2412 / 2414 & Teamcenter Zero-License Live Python Journal Bridge
# =============================================================================
# How to run inside Teamcenter-managed (or Native) Siemens NX 2412 / 2414:
#   1. Open NX normally (e.g., from Teamcenter Rich Client / Active Workspace).
#   2. Menu -> Tools -> Automation -> Journal -> Play (Alt+F8)
#   3. Select this file: bridge\nx_mcp_journal_bridge.py
#
# Why this works on locked-down corporate Teamcenter workstations:
#   - Plain Python journal: ZERO compilation, ZERO DLL signing, ZERO NXOpen Author
#     license required, ZERO admin rights needed.
#   - Dual transport: listens on BOTH loopback TCP (127.0.0.1:19876) AND
#     zero-socket File-IPC (%LOCALAPPDATA%\nx_mcp_ipc) so even strict firewalls
#     that block localhost sockets cannot block MCP communication.
#   - Full Teamcenter Managed Mode awareness via NXOpen.PDM & NXOpen.UF.Ugmgr.
#   - Keeps NX UI responsive via Win32 PeekMessageW/DispatchMessageW pump.
#   - Stop cleanly anytime via:
#       python cli.py stop-bridge
#     or by creating a file named STOP inside %LOCALAPPDATA%\nx_mcp_ipc\
# =============================================================================

import ctypes
import glob
import io
import json
import math
import os
import select
import socket
import sys
import time
import traceback

if not hasattr(sys, "argv"):
    sys.argv = [""]

import NXOpen
import NXOpen.Assemblies
import NXOpen.Features
import NXOpen.GeometricUtilities
import NXOpen.Positioning
import NXOpen.UF

try:
    import NXOpen.PDM
    HAS_PDM = True
except Exception:
    HAS_PDM = False


# -----------------------------------------------------------------------------
# Win32 UI Message Pump (keeps NX 2412/2414 GUI responsive while journal runs)
# -----------------------------------------------------------------------------
class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _POINT),
    ]


_user32 = ctypes.windll.user32
_PM_REMOVE = 0x0001
_WM_QUIT = 0x0012


def _pump_ui_messages():
    """Process pending Win32 UI messages without blocking; returns False on WM_QUIT."""
    msg = _MSG()
    count = 0
    while count < 64 and _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
        if msg.message == _WM_QUIT:
            return False
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
        count += 1
    return True


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
_STATE = {
    "running": True,
    "commands": 0,
    "started": time.time(),
    "port": int(os.environ.get("NX_MCP_PORT", "19876")),
    "ipc_dir": os.environ.get("NX_MCP_IPC_DIR")
    or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or os.path.expanduser("~"),
        "nx_mcp_ipc",
    ),
    "tcp_active": False,
}


def _ok(data=None):
    d = dict(data or {})
    d["ok"] = True
    return d


def _err(msg, kind=None, hint=None):
    d = {"ok": False, "error": str(msg)}
    if kind:
        d["error_type"] = kind
    if hint:
        d["hint"] = hint
    return d


def _session():
    return NXOpen.Session.GetSession()


def _uf():
    return NXOpen.UF.UFSession.GetUFSession()


def _is_tc_active():
    try:
        return bool(_uf().UF.IsUgmanagerActive())
    except Exception:
        try:
            return bool(_uf().Ugmgr.IsUgmanagerActive())
        except Exception:
            return False


def _work_part():
    p = _session().Parts.Work
    if p is None:
        raise RuntimeError(
            "No active work part in NX. Call nx_open_part, nx_new_part, or nx_tc_create_item first."
        )
    return p


def _all_bodies(p):
    return list(p.Bodies)


def _solid_bodies(p):
    return [b for b in p.Bodies if b.IsSolidBody]


def _body_at(p, idx):
    bodies = _all_bodies(p)
    if not bodies:
        raise RuntimeError("Active part has no bodies.")
    if idx < 0 or idx >= len(bodies):
        raise IndexError("Body index %d out of range (0..%d)." % (idx, len(bodies) - 1))
    return bodies[idx]


def _vec3(prm, key, default):
    val = prm.get(key)
    if isinstance(val, (list, tuple)) and len(val) >= 3:
        return [float(val[0]), float(val[1]), float(val[2])]
    return list(default)


def _norm(v):
    ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if ln < 1e-12:
        raise ValueError("Direction vector cannot be zero.")
    return NXOpen.Vector3d(v[0] / ln, v[1] / ln, v[2] / ln)


def _bool_op(name):
    m = {
        "create": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create,
        "unite": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite,
        "add": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Unite,
        "subtract": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract,
        "cut": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract,
        "intersect": NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Intersect,
    }
    return m.get(str(name or "create").lower(), m["create"])


def _feat_bool_op(name):
    m = {
        "create": NXOpen.Features.Feature.BooleanType.Create,
        "unite": NXOpen.Features.Feature.BooleanType.Unite,
        "add": NXOpen.Features.Feature.BooleanType.Unite,
        "subtract": NXOpen.Features.Feature.BooleanType.Subtract,
        "cut": NXOpen.Features.Feature.BooleanType.Subtract,
        "intersect": NXOpen.Features.Feature.BooleanType.Intersect,
    }
    return m.get(str(name or "create").lower(), m["create"])


def _resolve_targets(p, prm, btype):
    if btype == NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
        return []
    if prm.get("target_body_index") is not None:
        return [_body_at(p, int(prm["target_body_index"]))]
    solids = _solid_bodies(p)
    if not solids:
        raise RuntimeError("Boolean operation requires an existing solid target body.")
    return [solids[0]]


def _fit_safe(p):
    try:
        if p is not None and p.ModelingViews.WorkView is not None:
            p.ModelingViews.WorkView.Fit()
        _uf().Disp.Refresh()
    except Exception:
        pass


def _bbox(tag):
    box = _uf().Modl.AskBoundingBox(tag)
    return [round(float(x), 4) for x in box]


def _euler_zyx(rx_d, ry_d, rz_d):
    rx, ry, rz = math.radians(rx_d), math.radians(ry_d), math.radians(rz_d)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    m = NXOpen.Matrix3x3()
    m.Xx = cz * cy
    m.Xy = cz * sy * sx - sz * cx
    m.Xz = cz * sy * cx + sz * sx
    m.Yx = sz * cy
    m.Yy = sz * sy * sx + cz * cx
    m.Yz = sz * sy * cx - cz * sx
    m.Zx = -sy
    m.Zy = cy * sx
    m.Zz = cy * cx
    return m


def _axis_angle_col(axis, ang_deg):
    u = _norm(axis)
    rad = math.radians(ang_deg)
    c, s = math.cos(rad), math.sin(rad)
    t = 1.0 - c
    m = NXOpen.Matrix3x3()
    m.Xx = t * u.X * u.X + c
    m.Xy = t * u.X * u.Y - s * u.Z
    m.Xz = t * u.X * u.Z + s * u.Y
    m.Yx = t * u.X * u.Y + s * u.Z
    m.Yy = t * u.Y * u.Y + c
    m.Yz = t * u.Y * u.Z - s * u.X
    m.Zx = t * u.X * u.Z - s * u.Y
    m.Zy = t * u.Y * u.Z + s * u.X
    m.Zz = t * u.Z * u.Z + c
    return m


def _transpose(m):
    t = NXOpen.Matrix3x3()
    t.Xx, t.Xy, t.Xz = m.Xx, m.Yx, m.Zx
    t.Yx, t.Yy, t.Yz = m.Xy, m.Yy, m.Zy
    t.Zx, t.Zy, t.Zz = m.Xz, m.Yz, m.Zz
    return t


def _units_name(p):
    return "mm" if p.PartUnits == NXOpen.BasePart.Units.Millimeters else "inch"


def _find_unit(p, preferred, base_measure):
    try:
        u = p.UnitCollection.FindObject(preferred)
        if u is not None:
            return u
    except Exception:
        pass
    return p.UnitCollection.GetBase(base_measure)


# -----------------------------------------------------------------------------
# Command Handlers (All 39 MCP Actions + shutdown_bridge)
# -----------------------------------------------------------------------------
def _cmd_status(_prm):
    s = _session()
    tc = _is_tc_active()
    open_parts = [
        {"name": bp.Name, "full_path": bp.FullPath, "units": _units_name(bp)}
        for bp in s.Parts
    ]
    return _ok(
        {
            "bridge_kind": "python_journal",
            "python_version": sys.version.split()[0],
            "nx_version": s.GetEnvironmentVariableValue("UGII_FULL_VERSION") or "NX",
            "is_teamcenter_managed": tc,
            "tcp_active": _STATE["tcp_active"],
            "bridge_port": _STATE["port"],
            "ipc_dir": _STATE["ipc_dir"],
            "commands_executed": _STATE["commands"],
            "uptime_sec": round(time.time() - _STATE["started"], 1),
            "work_part": s.Parts.Work.FullPath if s.Parts.Work else None,
            "display_part": s.Parts.Display.FullPath if s.Parts.Display else None,
            "open_parts": open_parts,
        }
    )


def _cmd_tc_status(_prm):
    s = _session()
    uf = _uf()
    tc = _is_tc_active()
    info = {
        "is_teamcenter_managed": tc,
        "nx_version": s.GetEnvironmentVariableValue("UGII_FULL_VERSION") or "NX",
    }
    p = s.Parts.Work
    if p is not None:
        info["work_part_name"] = p.Name
        info["work_part_path"] = p.FullPath
        info["is_read_only"] = bool(getattr(p, "IsReadOnly", False))
        # Try reading standard Teamcenter DB attributes (DB_PART_NO, DB_PART_REV, DB_PART_NAME, DB_PART_TYPE)
        tc_attrs = {}
        for attr in ("DB_PART_NO", "DB_PART_REV", "DB_PART_NAME", "DB_PART_TYPE", "DB_SEED_PART_USED"):
            try:
                if p.HasUserAttribute(attr, NXOpen.NXObject.AttributeType.String, -1):
                    tc_attrs[attr] = p.GetUserAttributeAsString(attr, NXOpen.NXObject.AttributeType.String, -1)
            except Exception:
                pass
        info["tc_attributes"] = tc_attrs
        if tc:
            try:
                item_id, rev_id, ptype, pname = uf.Ugmgr.DecodePartFileName(p.FullPath)
                info["item_id"] = item_id
                info["revision"] = rev_id
                info["dataset_type"] = ptype
                info["dataset_name"] = pname
            except Exception:
                pass
            try:
                pdm_part = p.PDMPart if hasattr(p, "PDMPart") else None
                info["has_pdm_part"] = pdm_part is not None
            except Exception:
                pass
    return _ok(info)


def _cmd_tc_search(prm):
    s = _session()
    uf = _uf()
    tc = _is_tc_active()
    item_id = str(prm.get("item_id") or "").strip()

    if not tc:
        return _err(
            "NX is running in Native (unmanaged) mode, not Teamcenter Managed Mode.",
            hint="Use nx_open_part with a local .prt path, or launch NX via Teamcenter.",
        )

    if not item_id:
        loaded = []
        for bp in s.Parts:
            entry = {"name": bp.Name, "full_path": bp.FullPath}
            try:
                iid, rid, ptype, pname = uf.Ugmgr.DecodePartFileName(bp.FullPath)
                entry.update({"item_id": iid, "revision": rid, "dataset_type": ptype})
            except Exception:
                pass
            loaded.append(entry)
        return _ok({"mode": "loaded_tc_parts", "count": len(loaded), "parts": loaded})

    part_tag = uf.Ugmgr.AskPartTag(item_id)
    if not part_tag:
        return _err("Teamcenter Item ID not found: %s" % item_id)
    rev_count, rev_tags = uf.Ugmgr.ListPartRevisions(part_tag)
    revisions = []
    for rt in rev_tags[: rev_count]:
        rev_id = uf.Ugmgr.AskPartRevisionId(rt)
        revisions.append({"revision": rev_id, "spec": "@DB/%s/%s" % (item_id, rev_id)})
    return _ok({"item_id": item_id, "revision_count": len(revisions), "revisions": revisions})


def _cmd_tc_create_item(prm):
    s = _session()
    if not _is_tc_active():
        return _err(
            "NX is not in Teamcenter Managed Mode.",
            hint="Use nx_new_part(path=...) in Native mode.",
        )
    if not HAS_PDM:
        return _err("NXOpen.PDM module is unavailable in this NX session.")

    pdm = s.PdmSession
    fn = s.Parts.FileNew()
    op = pdm.CreateCreateOperationBuilder(NXOpen.PDM.PartOperationBuilder.OperationType.Create)
    try:
        fn.SetPartOperationCreateBuilder(op)
        op.SetOperationSubType(NXOpen.PDM.PartOperationCreateBuilder.OperationSubType.FromTemplate)
        op.SetModelType("master")
        op.SetItemType(str(prm.get("item_type") or "Item"))
        op.DefaultDestinationFolder = str(prm.get("folder") or ":Newstuff")

        item_id = str(prm.get("item_id") or "").strip()
        rev = str(prm.get("revision") or "").strip()
        name = str(prm.get("name") or "").strip()
        if item_id or rev or name:
            try:
                objs = op.CreateLogicalObjects()
                for lo in objs:
                    if item_id:
                        lo.SetUserAttribute("DB_PART_NO", -1, item_id, NXOpen.Update.Option.Later)
                    if rev:
                        lo.SetUserAttribute("DB_PART_REV", -1, rev, NXOpen.Update.Option.Later)
                    if name:
                        lo.SetUserAttribute("DB_PART_NAME", -1, name, NXOpen.Update.Option.Later)
            except Exception:
                pass

        tmpl = str(prm.get("template") or "").strip()
        fn.ApplicationName = str(prm.get("application") or "ModelTemplate")
        u_str = str(prm.get("units") or "mm").lower()
        fn.Units = (
            NXOpen.Part.Units.Inches
            if u_str in ("in", "inch", "inches")
            else NXOpen.Part.Units.Millimeters
        )
        if tmpl:
            fn.UseBlankTemplate = False
            fn.TemplateFileName = tmpl
        else:
            fn.UseBlankTemplate = True
            fn.TemplateFileName = "Blank"
        fn.MakeDisplayedPart = True
        fn.Commit()
    finally:
        fn.Destroy()
        op.Destroy()

    p = s.Parts.Work
    try:
        s.ApplicationSwitchImmediate("UG_APP_MODELING")
    except Exception:
        pass
    return _ok(
        {
            "name": p.Name if p else None,
            "full_path": p.FullPath if p else None,
            "units": _units_name(p) if p else u_str,
            "teamcenter_managed": True,
        }
    )


def _cmd_new_part(prm):
    if _is_tc_active():
        return _cmd_tc_create_item(prm)

    s = _session()
    path = str(prm.get("path") or "").strip()
    if not path:
        raise ValueError("Parameter 'path' is required in Native mode.")
    if not path.lower().endswith(".prt"):
        path += ".prt"
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if os.path.isfile(path):
        for bp in list(s.Parts):
            if os.path.normcase(bp.FullPath) == os.path.normcase(path):
                bp.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
                break
        if prm.get("overwrite", True):
            os.remove(path)
        else:
            raise FileExistsError("Part file exists and overwrite=false: %s" % path)

    u_str = str(prm.get("units") or "mm").lower()
    units = NXOpen.Part.Units.Inches if u_str in ("in", "inch", "inches") else NXOpen.Part.Units.Millimeters
    p = s.Parts.NewDisplay(path, units)
    try:
        s.ApplicationSwitchImmediate("UG_APP_MODELING")
        p.ModelingViews.WorkView.Orient(NXOpen.View.Canned.Isometric, NXOpen.View.ScaleAdjustment.Fit)
        p.ModelingViews.WorkView.RenderingStyle = NXOpen.View.RenderingStyleType.ShadedWithEdges
    except Exception:
        pass
    return _ok({"name": p.Name, "full_path": p.FullPath, "units": _units_name(p)})


def _cmd_open_part(prm):
    s = _session()
    path = str(prm.get("path") or "").strip()
    if not path and prm.get("item_id"):
        path = "@DB/%s/%s" % (prm["item_id"], prm.get("revision", "A"))
    if not path:
        raise ValueError("Specify 'path' (local .prt or @DB/ItemID/Rev) or 'item_id'.")
    if not path.startswith("@DB/") and not os.path.isfile(path):
        raise FileNotFoundError("Part file not found: %s" % path)

    bp, ls = s.Parts.OpenBaseDisplay(path)
    unloaded = ls.NumberUnloadedParts if ls else 0
    if ls:
        ls.Dispose()
    if bp is None:
        raise RuntimeError("NX failed to open part: %s" % path)
    try:
        s.ApplicationSwitchImmediate("UG_APP_MODELING")
    except Exception:
        pass
    if prm.get("fit_view", True):
        _fit_safe(bp)
    return _ok(
        {
            "name": bp.Name,
            "full_path": bp.FullPath,
            "units": _units_name(bp),
            "bodies": len(list(bp.Bodies)),
            "features": len(list(bp.Features)),
            "unloaded_components": unloaded,
            "is_teamcenter_managed": _is_tc_active(),
        }
    )


def _cmd_save_part(prm):
    s = _session()
    p = _work_part()
    save_as = str(prm.get("save_as") or "").strip()

    if _is_tc_active() and HAS_PDM and not save_as:
        try:
            pdm = s.PdmSession
            save_type = NXOpen.PDM.SmartSaveBuilder.SaveType.SaveWorkPartOnly
            if hasattr(pdm, "CreateSmartSaveContext") and hasattr(pdm, "CreateSmartSaveBuilderWithContext"):
                ctx = pdm.CreateSmartSaveContext(save_type)
                sb = pdm.CreateSmartSaveBuilderWithContext(ctx)
                try:
                    sb.Commit()
                finally:
                    sb.Destroy()
                    ctx.Dispose()
            else:
                sb = pdm.CreateSmartSaveBuilder(save_type)
                try:
                    sb.Commit()
                finally:
                    sb.Destroy()
            return _ok({"full_path": p.FullPath, "saved_via": "teamcenter_smart_save"})
        except Exception as exc:
            return _err(
                "Teamcenter SmartSave failed: %s" % exc,
                hint="Check whether this item is Checked Out and Writable (not Released/Locked) in Teamcenter.",
            )

    if save_as:
        if not save_as.lower().endswith(".prt") and not save_as.startswith("@DB/"):
            save_as += ".prt"
        st = p.SaveAs(save_as)
    else:
        st = p.Save(NXOpen.BasePart.SaveComponents.TrueValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
    errs = st.NumberUnsavedParts if st else 0
    if st:
        st.Dispose()
    sz = os.path.getsize(p.FullPath) if os.path.isfile(p.FullPath) else 0
    return _ok({"full_path": p.FullPath, "size_bytes": sz, "unsaved_parts": errs})


def _cmd_close_part(prm):
    s = _session()
    save_first = bool(prm.get("save", False))
    if prm.get("all", False):
        if save_first:
            _, st = s.Parts.SaveAll()
            if st:
                st.Dispose()
        s.Parts.CloseAll(NXOpen.BasePart.CloseModified.CloseModified, None)
        return _ok({"closed": "all"})
    p = _work_part()
    cpath = p.FullPath
    if save_first:
        st = p.Save(NXOpen.BasePart.SaveComponents.TrueValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
        if st:
            st.Dispose()
    p.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)
    return _ok({"closed": cpath})


def _cmd_inspect_part(prm):
    p = _work_part()
    limit = int(prm.get("max_items", 60))
    bodies = _all_bodies(p)
    b_list = [
        {
            "index": i,
            "name": b.Name or ("Body_%d" % i),
            "is_solid": b.IsSolidBody,
            "faces": len(list(b.GetFaces())),
            "edges": len(list(b.GetEdges())),
            "bbox": _bbox(b.Tag),
        }
        for i, b in enumerate(bodies)
    ]
    feats = list(p.Features)
    f_list = [
        {"index": i, "name": f.GetFeatureName(), "type": f.FeatureType, "suppressed": f.Suppressed}
        for i, f in enumerate(feats[:limit])
    ]
    sk_list = [sk.Name for sk in p.Sketches]
    exps = list(p.Expressions)
    e_list = []
    for e in exps[:limit]:
        item = {"name": e.Name, "rhs": e.RightHandSide}
        try:
            item["value"] = round(float(e.Value), 6)
        except Exception:
            pass
        e_list.append(item)

    comps = []
    if p.ComponentAssembly and p.ComponentAssembly.RootComponent:
        for c in p.ComponentAssembly.RootComponent.GetChildren():
            pos, _ = c.GetPosition()
            comps.append(
                {
                    "name": c.Name,
                    "display_name": c.DisplayName,
                    "suppressed": c.IsSuppressed,
                    "position": [round(pos.X, 3), round(pos.Y, 3), round(pos.Z, 3)],
                }
            )
    return _ok(
        {
            "name": p.Name,
            "full_path": p.FullPath,
            "units": _units_name(p),
            "is_teamcenter_managed": _is_tc_active(),
            "body_count": len(bodies),
            "bodies": b_list,
            "feature_count": len(feats),
            "features": f_list,
            "sketches": sk_list,
            "expression_count": len(exps),
            "expressions": e_list,
            "components": comps,
        }
    )


def _cmd_mass_properties(prm):
    p = _work_part()
    if prm.get("body_index") is not None:
        bodies = [_body_at(p, int(prm["body_index"]))]
    else:
        bodies = _solid_bodies(p)
    if not bodies:
        raise RuntimeError("No solid bodies available for mass property calculation.")

    is_mm = p.PartUnits == NXOpen.BasePart.Units.Millimeters
    units = [
        _find_unit(p, "SquareMilliMeter" if is_mm else "SquareInch", "Area"),
        _find_unit(p, "CubicMilliMeter" if is_mm else "CubicInch", "Volume"),
        _find_unit(p, "Kilogram", "Mass"),
        _find_unit(p, "MilliMeter" if is_mm else "Inch", "Length"),
    ]
    mb = p.MeasureManager.NewMassProperties(units, 0.99, bodies)
    try:
        vol, area, cg, rog, nx_mass = mb.Volume, mb.Area, mb.Centroid, mb.RadiusOfGyration, mb.Mass
    finally:
        mb.Dispose()

    dens = float(prm.get("density_kg_m3") or 0.0)
    mass_kg = (vol * (1e-9 if is_mm else 1.6387064e-5) * dens) if dens > 0 else nx_mass
    boxes = [_bbox(b.Tag) for b in bodies]
    bbox = [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        min(b[2] for b in boxes),
        max(b[3] for b in boxes),
        max(b[4] for b in boxes),
        max(b[5] for b in boxes),
    ]
    return _ok(
        {
            "body_count": len(bodies),
            "units": "mm" if is_mm else "inch",
            "volume": round(vol, 4),
            "volume_unit": "mm^3" if is_mm else "in^3",
            "surface_area": round(area, 4),
            "area_unit": "mm^2" if is_mm else "in^2",
            "mass_kg": round(mass_kg, 6),
            "density_kg_m3": dens if dens > 0 else "nx_default",
            "centroid": [round(cg.X, 4), round(cg.Y, 4), round(cg.Z, 4)],
            "bbox": bbox,
            "extents": [round(bbox[3] - bbox[0], 4), round(bbox[4] - bbox[1], 4), round(bbox[5] - bbox[2], 4)],
            "radius_of_gyration": round(rog, 4),
        }
    )


_FACE_TYPES = {
    16: "cylindrical", 17: "conical", 18: "spherical", 19: "toroidal",
    20: "extruded", 21: "revolved", 22: "planar", 23: "blend", 43: "b_surface",
}
_EDGE_TYPES = {
    3001: "linear", 3002: "circular", 3003: "elliptical",
    3004: "intersection", 3005: "spline", 3006: "sp_curve",
}


def _cmd_inspect_topology(prm):
    p = _work_part()
    uf = _uf()
    b_idx = int(prm.get("body_index", 0))
    limit = int(prm.get("limit", 80))
    b = _body_at(p, b_idx)
    res = {"body_index": b_idx, "bbox": _bbox(b.Tag)}

    if prm.get("include_faces", True):
        faces = list(b.GetFaces())
        fl = []
        for i, f in enumerate(faces[:limit]):
            ftype, pt, fdir, fbox, rad, _rd, _nd = uf.Modl.AskFaceData(f.Tag)
            fl.append(
                {
                    "index": i,
                    "type": _FACE_TYPES.get(ftype, "other_%d" % ftype),
                    "point": [round(pt[0], 3), round(pt[1], 3), round(pt[2], 3)],
                    "normal": [round(fdir[0], 4), round(fdir[1], 4), round(fdir[2], 4)],
                    "radius": round(rad, 4),
                    "bbox": [round(x, 2) for x in fbox],
                }
            )
        res["face_count"] = len(faces)
        res["faces"] = fl

    if prm.get("include_edges", True):
        edges = list(b.GetEdges())
        el = []
        for i, e in enumerate(edges[:limit]):
            etype = uf.Modl.AskEdgeType(e.Tag)
            v1, v2 = e.GetVertices()
            el.append(
                {
                    "index": i,
                    "type": _EDGE_TYPES.get(etype, "other_%d" % etype),
                    "length": round(e.GetLength(), 4),
                    "start": [round(v1.X, 3), round(v1.Y, 3), round(v1.Z, 3)],
                    "end": [round(v2.X, 3), round(v2.Y, 3), round(v2.Z, 3)],
                }
            )
        res["edge_count"] = len(edges)
        res["edges"] = el
    return _ok(res)


def _cmd_view_control(prm):
    p = _work_part()
    v = p.ModelingViews.WorkView
    res = {}
    orient = str(prm.get("orient") or "").lower()
    if orient:
        cmap = {
            "top": NXOpen.View.Canned.Top,
            "bottom": NXOpen.View.Canned.Bottom,
            "front": NXOpen.View.Canned.Front,
            "back": NXOpen.View.Canned.Back,
            "left": NXOpen.View.Canned.Left,
            "right": NXOpen.View.Canned.Right,
            "trimetric": NXOpen.View.Canned.Trimetric,
            "isometric": NXOpen.View.Canned.Isometric,
        }
        v.Orient(cmap.get(orient, NXOpen.View.Canned.Isometric), NXOpen.View.ScaleAdjustment.Fit)
        res["oriented"] = orient

    style = str(prm.get("style") or "").lower()
    if style:
        smap = {
            "shaded": NXOpen.View.RenderingStyleType.Shaded,
            "shaded_edges": NXOpen.View.RenderingStyleType.ShadedWithEdges,
            "shaded_with_edges": NXOpen.View.RenderingStyleType.ShadedWithEdges,
            "wireframe": NXOpen.View.RenderingStyleType.StaticWireframe,
            "hidden_edges": NXOpen.View.RenderingStyleType.WireframeWithHiddenEdges,
            "studio": NXOpen.View.RenderingStyleType.Studio,
        }
        if style in smap:
            v.RenderingStyle = smap[style]
            res["style"] = style

    if prm.get("fit", True):
        v.Fit()
        res["fitted"] = True
    _uf().Disp.Refresh()

    shot = str(prm.get("screenshot_path") or "").strip()
    if shot:
        parent = os.path.dirname(shot)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        is_jpg = shot.lower().endswith((".jpg", ".jpeg"))
        fmt = NXOpen.UF.Disp.ImageFormat.JPEG if is_jpg else NXOpen.UF.Disp.ImageFormat.PNG
        bg = (
            NXOpen.UF.Disp.BackgroundColor.WHITE
            if str(prm.get("background") or "").lower() == "white"
            else NXOpen.UF.Disp.BackgroundColor.ORIGINAL
        )
        base, _ = os.path.splitext(shot)
        _uf().Disp.CreateImage(base, fmt, bg)
        actual = base + (".jpg" if is_jpg else ".png")
        res["screenshot"] = actual
        res["screenshot_exists"] = os.path.isfile(actual)
        if res["screenshot_exists"]:
            res["screenshot_bytes"] = os.path.getsize(actual)
    return _ok(res)


def _cmd_undo(prm):
    s = _session()
    steps = max(1, int(prm.get("steps", 1)))
    _rec, unavail = s.UndoLastNVisibleMarks(steps)
    if s.Parts.Work:
        _fit_safe(s.Parts.Work)
    return _ok({"undone_steps": steps, "undo_unavailable": bool(unavail)})


def _cmd_list_expressions(prm):
    p = _work_part()
    pref = str(prm.get("prefix") or "").lower()
    out = []
    for e in p.Expressions:
        if pref and not e.Name.lower().startswith(pref):
            continue
        item = {"name": e.Name, "rhs": e.RightHandSide, "type": e.Type}
        try:
            item["value"] = round(float(e.Value), 6)
        except Exception:
            pass
        out.append(item)
    return _ok({"count": len(out), "expressions": out})


def _cmd_set_expression(prm):
    s = _session()
    p = _work_part()
    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Set Expression")
    updates = {}
    if isinstance(prm.get("expressions"), dict):
        for k, v in prm["expressions"].items():
            updates[str(k)] = str(v)
    if prm.get("name"):
        updates[str(prm["name"])] = str(prm.get("value", "0"))
    if not updates:
        raise ValueError("Provide 'name'+'value' or 'expressions' dict.")

    unit_obj = None
    if prm.get("unit"):
        unit_obj = p.UnitCollection.FindObject(str(prm["unit"]))

    results = []
    for k, v in updates.items():
        exp = None
        try:
            exp = p.Expressions.FindObject(k)
        except Exception:
            exp = None
        if exp is not None:
            p.Expressions.EditWithUnits(exp, unit_obj or exp.Units, v)
        else:
            eq = "%s=%s" % (k, v)
            exp = p.Expressions.CreateWithUnits(eq, unit_obj) if unit_obj else p.Expressions.CreateExpression("Number", eq)
        results.append({"name": exp.Name, "rhs": exp.RightHandSide})

    n_errs = s.UpdateManager.DoUpdate(mark)
    for r in results:
        try:
            r["value"] = round(float(p.Expressions.FindObject(r["name"]).Value), 6)
        except Exception:
            pass
    _fit_safe(p)
    return _ok({"updated": results, "update_errors": n_errs})


def _cmd_manage_feature(prm):
    s = _session()
    p = _work_part()
    op = str(prm.get("operation") or "").lower()
    fname = str(prm.get("feature_name") or "")
    fidx = int(prm.get("feature_index", -1))
    feats = list(p.Features)
    target = None
    if fname:
        for f in feats:
            if f.GetFeatureName().lower() == fname.lower() or f.Name.lower() == fname.lower():
                target = f
                break
    elif 0 <= fidx < len(feats):
        target = feats[fidx]
    if target is None:
        raise ValueError("Feature not found.")

    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Manage Feature")
    old_name = target.GetFeatureName()
    if op == "suppress":
        target.Suppress()
    elif op == "unsuppress":
        target.Unsuppress()
    elif op == "delete":
        s.UpdateManager.ClearErrorList()
        s.UpdateManager.AddToDeleteList(target)
    elif op == "rename":
        target.SetName(str(prm["new_name"]))
    else:
        raise ValueError("Unsupported operation: %s" % op)
    n_errs = s.UpdateManager.DoUpdate(mark)
    _fit_safe(p)
    return _ok({"feature": old_name, "operation": op, "update_errors": n_errs})


def _cmd_create_block(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Block")
    o = _vec3(prm, "origin", [0, 0, 0])
    btype = _bool_op(prm.get("boolean", "create"))
    bb = p.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
    try:
        bb.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths
        bb.SetOriginAndLengths(
            NXOpen.Point3d(o[0], o[1], o[2]),
            str(prm.get("length", "50")),
            str(prm.get("width", "50")),
            str(prm.get("height", "50")),
        )
        bb.BooleanOption.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            tgts = _resolve_targets(p, prm, btype)
            bb.BooleanOption.SetTargetBodies(tgts)
            bb.SetBooleanOperationAndTarget(_feat_bool_op(prm.get("boolean", "create")), tgts[0])
        feat = bb.CommitFeature()
    finally:
        bb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "body_count": len(_solid_bodies(p))})


def _cmd_create_cylinder(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Cylinder")
    o = _vec3(prm, "origin", [0, 0, 0])
    ax = _vec3(prm, "axis", [0, 0, 1])
    btype = _bool_op(prm.get("boolean", "create"))
    cb = p.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
    try:
        cb.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
        cb.BooleanOption.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            cb.BooleanOption.SetTargetBodies(_resolve_targets(p, prm, btype))
        cb.Origin = NXOpen.Point3d(o[0], o[1], o[2])
        cb.Direction = _norm(ax)
        cb.Diameter.RightHandSide = str(prm.get("diameter", "30"))
        cb.Height.RightHandSide = str(prm.get("height", "50"))
        feat = cb.CommitFeature()
    finally:
        cb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "body_count": len(_solid_bodies(p))})


def _cmd_create_cone(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Cone")
    o = _vec3(prm, "origin", [0, 0, 0])
    ax = _vec3(prm, "axis", [0, 0, 1])
    btype = _bool_op(prm.get("boolean", "create"))
    cb = p.Features.CreateConeBuilder(NXOpen.Features.Feature.Null)
    try:
        cb.Type = NXOpen.Features.ConeBuilder.Types.DiametersAndHeight
        cb.BooleanOption.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            cb.BooleanOption.SetTargetBodies(_resolve_targets(p, prm, btype))
        pt = p.Points.CreatePoint(NXOpen.Point3d(o[0], o[1], o[2]))
        dr = p.Directions.CreateDirection(NXOpen.Point3d(o[0], o[1], o[2]), _norm(ax), NXOpen.SmartObject.UpdateOption.WithinModeling)
        cb.Axis = p.Axes.CreateAxis(pt, dr, NXOpen.SmartObject.UpdateOption.WithinModeling)
        cb.BaseDiameter.RightHandSide = str(prm.get("base_diameter", "40"))
        cb.TopDiameter.RightHandSide = str(prm.get("top_diameter", "0"))
        cb.Height.RightHandSide = str(prm.get("height", "50"))
        feat = cb.CommitFeature()
    finally:
        cb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "body_count": len(_solid_bodies(p))})


def _cmd_create_sphere(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Sphere")
    c = _vec3(prm, "center", [0, 0, 0])
    btype = _bool_op(prm.get("boolean", "create"))
    sb = p.Features.CreateSphereBuilder(NXOpen.Features.Feature.Null)
    try:
        sb.Type = NXOpen.Features.SphereBuilder.Types.CenterPointAndDiameter
        sb.BooleanOption.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            sb.BooleanOption.SetTargetBodies(_resolve_targets(p, prm, btype))
        sb.CenterPoint = p.Points.CreatePoint(NXOpen.Point3d(c[0], c[1], c[2]))
        sb.Diameter.RightHandSide = str(prm.get("diameter", "40"))
        feat = sb.CommitFeature()
    finally:
        sb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "body_count": len(_solid_bodies(p))})


def _cmd_boolean(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Boolean")
    op = str(prm.get("operation", "unite")).lower()
    tgt = _body_at(p, int(prm.get("target_body_index", 0)))
    tools = [_body_at(p, int(i)) for i in (prm.get("tool_body_indices") or [])]
    if not tools:
        raise ValueError("Specify 'tool_body_indices'.")
    bb = p.Features.CreateBooleanBuilderUsingCollector(NXOpen.Features.BooleanFeature.Null)
    try:
        bb.Operation = _feat_bool_op(op)
        bb.CopyTargets = bool(prm.get("keep_target", False))
        bb.CopyTools = bool(prm.get("keep_tool", False))
        bb.Tolerance = 0.01
        bb.Target = tgt
        coll = p.ScCollectors.CreateCollector()
        coll.ReplaceRules([p.ScRuleFactory.CreateRuleBodyDumb(tools, True)], False)
        bb.ToolBodyCollector = coll
        feat = bb.CommitFeature()
    finally:
        bb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "operation": op, "body_count": len(_solid_bodies(p))})


def _sketch_frame(prm):
    plane = str(prm.get("plane", "XY")).upper()
    off = float(prm.get("offset", 0.0))
    if prm.get("normal") is not None:
        o = _vec3(prm, "origin", [0, 0, 0])
        nv = _norm(_vec3(prm, "normal", [0, 0, 1]))
        if prm.get("x_axis") is not None:
            xv = _norm(_vec3(prm, "x_axis", [1, 0, 0]))
        else:
            ref = (0.0, 0.0, 1.0) if abs(nv.Z) < 0.9 else (1.0, 0.0, 0.0)
            xv = _norm([ref[1] * nv.Z - ref[2] * nv.Y, ref[2] * nv.X - ref[0] * nv.Z, ref[0] * nv.Y - ref[1] * nv.X])
        yv = _norm([nv.Y * xv.Z - nv.Z * xv.Y, nv.Z * xv.X - nv.X * xv.Z, nv.X * xv.Y - nv.Y * xv.X])
        orig = NXOpen.Point3d(o[0] + nv.X * off, o[1] + nv.Y * off, o[2] + nv.Z * off)
        return orig, xv, yv, nv
    o = _vec3(prm, "origin", [0, 0, 0])
    if plane in ("XZ", "ZX"):
        return NXOpen.Point3d(o[0], o[1] + off, o[2]), NXOpen.Vector3d(1, 0, 0), NXOpen.Vector3d(0, 0, 1), NXOpen.Vector3d(0, -1, 0)
    if plane in ("YZ", "ZY"):
        return NXOpen.Point3d(o[0] + off, o[1], o[2]), NXOpen.Vector3d(0, 1, 0), NXOpen.Vector3d(0, 0, 1), NXOpen.Vector3d(1, 0, 0)
    return NXOpen.Point3d(o[0], o[1], o[2] + off), NXOpen.Vector3d(1, 0, 0), NXOpen.Vector3d(0, 1, 0), NXOpen.Vector3d(0, 0, 1)


def _sk2w(u, v, o, xa, ya):
    return NXOpen.Point3d(o.X + u * xa.X + v * ya.X, o.Y + u * xa.Y + v * ya.Y, o.Z + u * xa.Z + v * ya.Z)


def _cmd_create_sketch(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Sketch")
    orig, xa, ya, nv = _sketch_frame(prm)
    skb = p.Sketches.CreateSketchInPlaceBuilder2(NXOpen.Sketch.Null)
    try:
        skb.PlaneReference = p.Planes.CreatePlane(orig, nv, NXOpen.SmartObject.UpdateOption.WithinModeling)
        skb.AxisReference = p.Directions.CreateDirection(orig, xa, NXOpen.SmartObject.UpdateOption.WithinModeling)
        skb.SketchOrigin = p.Points.CreatePoint(orig)
        skb.PlaneOption = NXOpen.Sketch.PlaneOption.Inferred
        sk = skb.Commit()
    finally:
        skb.Destroy()

    if prm.get("name"):
        try:
            sk.SetName(str(prm["name"]))
        except Exception:
            pass

    sk.Activate(NXOpen.Sketch.ViewReorient.FalseValue)
    cnt = 0
    try:
        for ent in prm.get("entities") or []:
            kind = str(ent.get("type") or "").lower()
            if kind == "line":
                l = p.Curves.CreateLine(_sk2w(ent["x1"], ent["y1"], orig, xa, ya), _sk2w(ent["x2"], ent["y2"], orig, xa, ya))
                sk.AddGeometry(l, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                cnt += 1
            elif kind in ("rectangle", "rect"):
                x, y, w, h = float(ent.get("x", 0)), float(ent.get("y", 0)), float(ent.get("width", 50)), float(ent.get("height", 50))
                if ent.get("centered"):
                    x -= w / 2.0
                    y -= h / 2.0
                pts = [_sk2w(x, y, orig, xa, ya), _sk2w(x + w, y, orig, xa, ya), _sk2w(x + w, y + h, orig, xa, ya), _sk2w(x, y + h, orig, xa, ya)]
                for i in range(4):
                    sk.AddGeometry(p.Curves.CreateLine(pts[i], pts[(i + 1) % 4]), NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                    cnt += 1
            elif kind == "circle":
                cx, cy = float(ent.get("cx", ent.get("x", 0))), float(ent.get("cy", ent.get("y", 0)))
                r = float(ent["radius"]) if "radius" in ent else float(ent.get("diameter", 20)) / 2.0
                arc = p.Curves.CreateArc(_sk2w(cx, cy, orig, xa, ya), xa, ya, r, 0.0, 2.0 * math.pi)
                sk.AddGeometry(arc, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                cnt += 1
            elif kind == "arc":
                cx, cy, r = float(ent.get("cx", 0)), float(ent.get("cy", 0)), float(ent.get("radius", 10))
                a1, a2 = math.radians(float(ent.get("start_angle", 0))), math.radians(float(ent.get("end_angle", 180)))
                arc = p.Curves.CreateArc(_sk2w(cx, cy, orig, xa, ya), xa, ya, r, a1, a2)
                sk.AddGeometry(arc, NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                cnt += 1
            elif kind == "polygon":
                cx, cy, r = float(ent.get("cx", 0)), float(ent.get("cy", 0)), float(ent.get("radius", 20))
                sides = max(3, int(ent.get("sides", 6)))
                rot = math.radians(float(ent.get("rotation_deg", 0)))
                pts = [_sk2w(cx + r * math.cos(rot + 2 * math.pi * i / sides), cy + r * math.sin(rot + 2 * math.pi * i / sides), orig, xa, ya) for i in range(sides)]
                for i in range(sides):
                    sk.AddGeometry(p.Curves.CreateLine(pts[i], pts[(i + 1) % sides]), NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                    cnt += 1
            elif kind in ("polyline", "points"):
                pts = [_sk2w(float(pt[0]), float(pt[1]), orig, xa, ya) for pt in (ent.get("points") or [])]
                closed = bool(ent.get("closed", True))
                n = len(pts) if closed else len(pts) - 1
                for i in range(n):
                    sk.AddGeometry(p.Curves.CreateLine(pts[i], pts[(i + 1) % len(pts)]), NXOpen.Sketch.InferConstraintsOption.InferNoConstraints)
                    cnt += 1
        try:
            sk.Update()
        except Exception:
            pass
    finally:
        sk.Deactivate(NXOpen.Sketch.ViewReorient.FalseValue, NXOpen.Sketch.UpdateLevel.Model)
    _fit_safe(p)
    return _ok({"sketch_name": sk.Name, "feature_name": sk.Feature.GetFeatureName() if sk.Feature else sk.Name, "curves_created": cnt})


def _find_sketch(p, name):
    sks = list(p.Sketches)
    if not name and sks:
        return sks[-1]
    for sk in sks:
        if sk.Name.lower() == name.lower() or (sk.Feature and sk.Feature.GetFeatureName().lower() == name.lower()):
            return sk
    raise ValueError("Sketch not found: %s" % name)


def _sketch_section(p, sk):
    sec = p.Sections.CreateSection(0.0095, 0.01, 0.5)
    sec.SetAllowedEntityTypes(NXOpen.Section.AllowTypes.OnlyCurves)
    rule = p.ScRuleFactory.CreateRuleCurveFeature([sk.Feature])
    geom = list(sk.GetAllGeometry())
    seed = geom[0] if geom else NXOpen.NXObject.Null
    sec.AddToSection([rule], seed, NXOpen.NXObject.Null, NXOpen.NXObject.Null, NXOpen.Point3d(0, 0, 0), NXOpen.Section.Mode.Create, False)
    return sec


def _cmd_extrude(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Extrude")
    sk = _find_sketch(p, str(prm.get("sketch_name") or ""))
    eb = p.Features.CreateExtrudeBuilder(NXOpen.Features.Feature.Null)
    try:
        eb.Section = _sketch_section(p, sk)
        if prm.get("direction") is not None:
            eb.Direction = p.Directions.CreateDirection(NXOpen.Point3d(0, 0, 0), _norm(_vec3(prm, "direction", [0, 0, 1])), NXOpen.SmartObject.UpdateOption.WithinModeling)
        else:
            eb.Direction = p.Directions.CreateDirection(sk, NXOpen.Sense.Forward, NXOpen.SmartObject.UpdateOption.WithinModeling)
        if prm.get("symmetric"):
            eb.Limits.SymmetricOption = True
            eb.Limits.StartExtend.Value.RightHandSide = str(prm.get("end_distance", prm.get("distance", "25")))
        else:
            eb.Limits.StartExtend.Value.RightHandSide = str(prm.get("start_distance", "0"))
            eb.Limits.EndExtend.Value.RightHandSide = str(prm.get("end_distance", prm.get("distance", "25")))
        draft = float(prm.get("draft_angle", 0.0))
        if abs(draft) > 1e-6:
            eb.Draft.DraftOption = NXOpen.GeometricUtilities.SimpleDraft.SimpleDraftType.SimpleFromStart
            eb.Draft.FrontDraftAngle.RightHandSide = str(draft)
        btype = _bool_op(prm.get("boolean", "create"))
        eb.BooleanOperation.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            eb.BooleanOperation.SetTargetBodies(_resolve_targets(p, prm, btype))
        feat = eb.CommitFeature()
    finally:
        eb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "sketch": sk.Name, "body_count": len(_solid_bodies(p))})


def _cmd_revolve(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Revolve")
    sk = _find_sketch(p, str(prm.get("sketch_name") or ""))
    o = _vec3(prm, "axis_origin", [0, 0, 0])
    preset = str(prm.get("axis_preset") or "").upper()
    if preset == "X":
        dv = NXOpen.Vector3d(1, 0, 0)
    elif preset == "Y":
        dv = NXOpen.Vector3d(0, 1, 0)
    elif preset == "Z":
        dv = NXOpen.Vector3d(0, 0, 1)
    else:
        dv = _norm(_vec3(prm, "axis_direction", [0, 0, 1]))

    rb = p.Features.CreateRevolveBuilder(NXOpen.Features.Feature.Null)
    try:
        rb.Section = _sketch_section(p, sk)
        pt = p.Points.CreatePoint(NXOpen.Point3d(o[0], o[1], o[2]))
        dr = p.Directions.CreateDirection(NXOpen.Point3d(o[0], o[1], o[2]), dv, NXOpen.SmartObject.UpdateOption.WithinModeling)
        rb.Axis = p.Axes.CreateAxis(pt, dr, NXOpen.SmartObject.UpdateOption.WithinModeling)
        rb.Limits.StartExtend.Value.RightHandSide = str(prm.get("start_angle", "0"))
        rb.Limits.EndExtend.Value.RightHandSide = str(prm.get("end_angle", "360"))
        btype = _bool_op(prm.get("boolean", "create"))
        rb.BooleanOperation.Type = btype
        if btype != NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create:
            rb.BooleanOperation.SetTargetBodies(_resolve_targets(p, prm, btype))
        feat = rb.CommitFeature()
    finally:
        rb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "sketch": sk.Name, "body_count": len(_solid_bodies(p))})


def _select_edges(p, prm):
    uf = _uf()
    b = _body_at(p, int(prm.get("body_index", 0)))
    all_e = list(b.GetEdges())
    idxs = prm.get("edge_indices")
    if idxs:
        return [all_e[int(i)] for i in idxs if 0 <= int(i) < len(all_e)]
    flt = str(prm.get("edge_filter", "all")).lower()
    if flt in ("all", "all_edges"):
        return all_e
    bb = _bbox(b.Tag)
    tol = 1e-2
    out = []
    for e in all_e:
        et = uf.Modl.AskEdgeType(e.Tag)
        v1, v2 = e.GetVertices()
        dx, dy, dz = abs(v2.X - v1.X), abs(v2.Y - v1.Y), abs(v2.Z - v1.Z)
        if flt in ("top", "top_edges") and abs(v1.Z - bb[5]) < tol and abs(v2.Z - bb[5]) < tol:
            out.append(e)
        elif flt in ("bottom", "bottom_edges") and abs(v1.Z - bb[2]) < tol and abs(v2.Z - bb[2]) < tol:
            out.append(e)
        elif flt in ("vertical", "vertical_edges") and et == 3001 and dx < tol and dy < tol and dz > tol:
            out.append(e)
        elif flt in ("horizontal", "horizontal_edges") and dz < tol:
            out.append(e)
        elif flt in ("circular", "circular_edges") and et == 3002:
            out.append(e)
        elif flt in ("linear", "linear_edges") and et == 3001:
            out.append(e)
    return out


def _select_faces(p, prm):
    uf = _uf()
    b = _body_at(p, int(prm.get("body_index", 0)))
    all_f = list(b.GetFaces())
    idxs = prm.get("face_indices")
    if idxs:
        return [all_f[int(i)] for i in idxs if 0 <= int(i) < len(all_f)]
    flt = str(prm.get("face_filter", "top")).lower()
    bb = _bbox(b.Tag)
    tol = 1e-2
    out = []
    best, best_span = None, -1.0
    for f in all_f:
        ft, _pt, _dir, fbox, _r, _rd, _nd = uf.Modl.AskFaceData(f.Tag)
        if flt in ("top", "top_face") and ft == 22 and abs(fbox[2] - bb[5]) < tol and abs(fbox[5] - bb[5]) < tol:
            out.append(f)
        elif flt in ("bottom", "bottom_face") and ft == 22 and abs(fbox[2] - bb[2]) < tol and abs(fbox[5] - bb[2]) < tol:
            out.append(f)
        elif flt in ("front", "front_face") and ft == 22 and abs(fbox[1] - bb[1]) < tol and abs(fbox[4] - bb[1]) < tol:
            out.append(f)
        elif flt in ("back", "back_face") and ft == 22 and abs(fbox[1] - bb[4]) < tol and abs(fbox[4] - bb[4]) < tol:
            out.append(f)
        elif flt == "cylindrical" and ft == 16:
            out.append(f)
        elif flt == "largest_planar" and ft == 22:
            span = (fbox[3] - fbox[0]) * (fbox[4] - fbox[1]) + (fbox[4] - fbox[1]) * (fbox[5] - fbox[2]) + (fbox[3] - fbox[0]) * (fbox[5] - fbox[2])
            if span > best_span:
                best, best_span = f, span
    if flt == "largest_planar" and best is not None:
        out.append(best)
    return out


def _cmd_edge_blend(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Edge Blend")
    edges = _select_edges(p, prm)
    if not edges:
        raise ValueError("No matching edges found for edge blend.")
    rad = str(prm.get("radius", "2"))
    eb = p.Features.CreateEdgeBlendBuilder(NXOpen.Features.Feature.Null)
    try:
        eb.Tolerance = 0.01
        eb.AllInstancesOption = False
        eb.RemoveSelfIntersection = True
        coll = p.ScCollectors.CreateCollector()
        coll.ReplaceRules([p.ScRuleFactory.CreateRuleEdgeDumb(edges)], False)
        eb.AddChainset(coll, rad)
        feat = eb.CommitFeature()
    finally:
        eb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "edges_blended": len(edges), "radius": rad})


def _cmd_chamfer(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Chamfer")
    edges = _select_edges(p, prm)
    if not edges:
        raise ValueError("No matching edges found for chamfer.")
    d1 = str(prm.get("distance", "2"))
    d2 = str(prm.get("distance2") or "")
    ang = str(prm.get("angle") or "")
    cb = p.Features.CreateChamferBuilder(NXOpen.Features.Feature.Null)
    try:
        cb.Tolerance = 0.01
        cb.Method = NXOpen.Features.ChamferBuilder.OffsetMethod.EdgesAlongFaces
        coll = p.ScCollectors.CreateCollector()
        coll.ReplaceRules([p.ScRuleFactory.CreateRuleEdgeDumb(edges)], False)
        cb.SmartCollector = coll
        if ang:
            cb.Option = NXOpen.Features.ChamferBuilder.ChamferOption.OffsetAndAngle
            cb.FirstOffset = d1
            cb.Angle = ang
        elif d2:
            cb.Option = NXOpen.Features.ChamferBuilder.ChamferOption.TwoOffsets
            cb.FirstOffset = d1
            cb.SecondOffset = d2
        else:
            cb.Option = NXOpen.Features.ChamferBuilder.ChamferOption.SymmetricOffsets
            cb.FirstOffset = d1
        feat = cb.CommitFeature()
    finally:
        cb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "edges_chamfered": len(edges), "distance": d1})


def _cmd_shell(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Shell")
    b = _body_at(p, int(prm.get("body_index", 0)))
    faces = _select_faces(p, prm)
    thk = str(prm.get("thickness", "2"))
    sb = p.Features.CreateShellBuilder(NXOpen.Features.Feature.Null)
    try:
        sb.Tolerance = 0.01
        sb.Body = b
        sb.SetDefaultThickness(thk)
        sb.DefaultThicknessFlip = bool(prm.get("outward", False))
        if faces:
            coll = sb.RemovedFacesCollector or p.ScCollectors.CreateCollector()
            coll.ReplaceRules([p.ScRuleFactory.CreateRuleFaceDumb(faces)], False)
            sb.RemovedFacesCollector = coll
        feat = sb.CommitFeature()
    finally:
        sb.Destroy()
    _fit_safe(p)
    return _ok({"feature": feat.GetFeatureName(), "thickness": thk, "pierced_faces": len(faces)})


def _cmd_create_hole(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Create Hole")
    tgt = _body_at(p, int(prm.get("target_body_index", 0)))
    pos = _vec3(prm, "position", [0, 0, 0])
    dv = _norm(_vec3(prm, "direction", [0, 0, -1]))
    dia = str(prm.get("diameter", "10"))
    thru = bool(prm.get("through_all", False))
    depth = float(prm.get("depth", 20.0))
    if thru:
        bb = _bbox(tgt.Tag)
        depth = max(math.sqrt((bb[3] - bb[0]) ** 2 + (bb[4] - bb[1]) ** 2 + (bb[5] - bb[2]) ** 2) + 20.0, 100.0)
    lead = 0.5
    st_pt = NXOpen.Point3d(pos[0] - dv.X * lead, pos[1] - dv.Y * lead, pos[2] - dv.Z * lead)
    feats = []

    cb = p.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
    try:
        cb.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
        cb.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
        cb.BooleanOption.SetTargetBodies([tgt])
        cb.Origin = st_pt
        cb.Direction = dv
        cb.Diameter.RightHandSide = dia
        cb.Height.RightHandSide = str(depth + lead)
        feats.append(cb.CommitFeature().GetFeatureName())
    finally:
        cb.Destroy()

    cb_d = float(prm.get("counterbore_diameter") or 0.0)
    cb_h = float(prm.get("counterbore_depth") or 0.0)
    if cb_d > 0 and cb_h > 0:
        cb2 = p.Features.CreateCylinderBuilder(NXOpen.Features.Feature.Null)
        try:
            cb2.Type = NXOpen.Features.CylinderBuilder.Types.AxisDiameterAndHeight
            cb2.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
            cb2.BooleanOption.SetTargetBodies([tgt])
            cb2.Origin = st_pt
            cb2.Direction = dv
            cb2.Diameter.RightHandSide = str(cb_d)
            cb2.Height.RightHandSide = str(cb_h + lead)
            feats.append(cb2.CommitFeature().GetFeatureName())
        finally:
            cb2.Destroy()

    cs_d = float(prm.get("countersink_diameter") or 0.0)
    cs_ang = float(prm.get("countersink_angle", 90.0))
    if cs_d > 0:
        main_d = float(prm.get("diameter", 10.0))
        if cs_d > main_d:
            cs_h = ((cs_d - main_d) * 0.5) / math.tan(math.radians(cs_ang * 0.5))
            cn = p.Features.CreateConeBuilder(NXOpen.Features.Feature.Null)
            try:
                cn.Type = NXOpen.Features.ConeBuilder.Types.DiametersAndHeight
                cn.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Subtract
                cn.BooleanOption.SetTargetBodies([tgt])
                pt = p.Points.CreatePoint(NXOpen.Point3d(pos[0], pos[1], pos[2]))
                dr = p.Directions.CreateDirection(NXOpen.Point3d(pos[0], pos[1], pos[2]), dv, NXOpen.SmartObject.UpdateOption.WithinModeling)
                cn.Axis = p.Axes.CreateAxis(pt, dr, NXOpen.SmartObject.UpdateOption.WithinModeling)
                cn.BaseDiameter.RightHandSide = str(cs_d)
                cn.TopDiameter.RightHandSide = str(main_d)
                cn.Height.RightHandSide = str(cs_h)
                feats.append(cn.CommitFeature().GetFeatureName())
            finally:
                cn.Destroy()
    _fit_safe(p)
    return _ok({"features": feats, "diameter": dia, "depth": "through_all" if thru else depth})


def _cmd_transform_body(prm):
    s = _session()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Transform Body")
    b = _body_at(p, int(prm.get("body_index", 0)))
    mode = str(prm.get("mode", "translate")).lower()
    copy = bool(prm.get("copy", False))
    copies = max(1, int(prm.get("copies", 1)))

    if mode == "mirror":
        o = _vec3(prm, "plane_origin", [0, 0, 0])
        nv = _norm(_vec3(prm, "plane_normal", [1, 0, 0]))
        ref = (0, 0, 1) if abs(nv.Z) < 0.9 else (1, 0, 0)
        xv = _norm([ref[1] * nv.Z - ref[2] * nv.Y, ref[2] * nv.X - ref[0] * nv.Z, ref[0] * nv.Y - ref[1] * nv.X])
        yv = _norm([nv.Y * xv.Z - nv.Z * xv.Y, nv.Z * xv.X - nv.X * xv.Z, nv.X * xv.Y - nv.Y * xv.X])
        m = NXOpen.Matrix3x3()
        m.Xx, m.Xy, m.Xz = xv.X, xv.Y, xv.Z
        m.Yx, m.Yy, m.Yz = yv.X, yv.Y, yv.Z
        m.Zx, m.Zy, m.Zz = nv.X, nv.Y, nv.Z
        dp = p.Datums.CreateFixedDatumPlane(NXOpen.Point3d(o[0], o[1], o[2]), m)
        mb = p.Features.CreateMirrorBodyBuilder(NXOpen.Features.Feature.Null)
        try:
            mb.Plane.Value = dp
            mb.Associative = True
            mb.MirrorBodyCollector.ReplaceRules([p.ScRuleFactory.CreateRuleBodyDumb([b], True)], False)
            feat = mb.CommitFeature()
        finally:
            mb.Destroy()
        _fit_safe(p)
        return _ok({"feature": feat.GetFeatureName(), "mode": "mirror", "body_count": len(_solid_bodies(p))})

    mv = p.BaseFeatures.CreateMoveObjectBuilder(NXOpen.Features.MoveObject.Null)
    try:
        mv.ObjectToMoveObject.Add(b)
        mv.MoveObjectResult = (
            NXOpen.Features.MoveObjectBuilder.MoveObjectResultOptions.CopyOriginal
            if copy
            else NXOpen.Features.MoveObjectBuilder.MoveObjectResultOptions.MoveOriginal
        )
        mv.NumberOfCopies = copies
        mv.Associative = False
        if mode in ("translate", "linear_pattern"):
            d = _vec3(prm, "delta", [0, 0, 0])
            mv.TransformMotion.Option = NXOpen.GeometricUtilities.ModlMotion.Options.DeltaXyz
            mv.TransformMotion.DeltaXc.RightHandSide = str(d[0])
            mv.TransformMotion.DeltaYc.RightHandSide = str(d[1])
            mv.TransformMotion.DeltaZc.RightHandSide = str(d[2])
        elif mode in ("rotate", "circular_pattern"):
            o = _vec3(prm, "axis_origin", [0, 0, 0])
            ax = _vec3(prm, "axis_direction", [0, 0, 1])
            mv.TransformMotion.Option = NXOpen.GeometricUtilities.ModlMotion.Options.Angle
            pt = p.Points.CreatePoint(NXOpen.Point3d(o[0], o[1], o[2]))
            dr = p.Directions.CreateDirection(NXOpen.Point3d(o[0], o[1], o[2]), _norm(ax), NXOpen.SmartObject.UpdateOption.WithinModeling)
            mv.TransformMotion.AngularAxis = p.Axes.CreateAxis(pt, dr, NXOpen.SmartObject.UpdateOption.WithinModeling)
            mv.TransformMotion.Angle.RightHandSide = str(prm.get("angle_deg", "90"))
        else:
            raise ValueError("Unknown transform mode: %s" % mode)
        mv.Commit()
    finally:
        mv.Destroy()
    _fit_safe(p)
    return _ok({"mode": mode, "copied": copy, "copies": copies if copy else 0, "body_count": len(_solid_bodies(p))})


def _cmd_export(prm):
    s = _session()
    uf = _uf()
    p = _work_part()
    fmt = str(prm.get("format", "stl")).lower()
    out_path = str(prm.get("output_path") or "").strip()
    if not out_path:
        raise ValueError("Parameter 'output_path' is required.")
    parent = os.path.dirname(out_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if os.path.isfile(out_path):
        os.remove(out_path)

    base_dir = os.environ.get("UGII_BASE_DIR", "")
    if fmt == "stl":
        bodies = [_body_at(p, int(prm["body_index"]))] if prm.get("body_index") is not None else _solid_bodies(p)
        stl = s.DexManager.CreateStlCreator()
        try:
            stl.OutputFile = out_path
            stl.AutoNormalGen = True
            stl.TriangleTol = float(prm.get("triangle_tol", 0.025))
            stl.AdjacencyTol = float(prm.get("adjacency_tol", 0.025))
            for b in bodies:
                stl.ExportSelectionBlock.Add(b)
            stl.Commit()
        finally:
            stl.Destroy()
    elif fmt in ("step", "stp", "step214", "step203"):
        stp = s.DexManager.CreateStepCreator()
        try:
            stp.ExportAs = NXOpen.StepCreator.ExportAsOption.Ap203 if fmt == "step203" else NXOpen.StepCreator.ExportAsOption.Ap214
            stp.ExportFrom = NXOpen.StepCreator.ExportFromOption.DisplayPart
            stp.ExportSelectionBlock.SelectionScope = NXOpen.ObjectSelector.Scope.EntirePart
            stp.InputFile = p.FullPath
            stp.OutputFile = out_path
            for rel in (os.path.join("STEP214UG", "ugstep214.def"), os.path.join("TRANSLATORS", "step214", "ugstep214.def")):
                df = os.path.join(base_dir, rel)
                if os.path.isfile(df):
                    stp.SettingsFile = df
                    break
            stp.ObjectTypes.Solids = True
            stp.ObjectTypes.Surfaces = True
            stp.ObjectTypes.Curves = True
            stp.FileSaveFlag = False
            stp.LayerMask = "1-256"
            stp.ProcessHoldFlag = True
            stp.Commit()
        finally:
            stp.Destroy()
    elif fmt in ("iges", "igs"):
        ig = s.DexManager.CreateIgesCreator()
        try:
            ig.ExportFrom = NXOpen.IgesCreator.ExportFromOption.DisplayPart
            ig.ExportSelectionBlock.SelectionScope = NXOpen.ObjectSelector.Scope.EntirePart
            ig.InputFile = p.FullPath
            ig.OutputFile = out_path
            ig.ObjectTypes.Solids = True
            ig.ObjectTypes.Surfaces = True
            ig.ObjectTypes.Curves = True
            ig.FileSaveFlag = False
            ig.LayerMask = "1-256"
            ig.ProcessHoldFlag = True
            ig.Commit()
        finally:
            ig.Destroy()
    elif fmt in ("dxf", "dwg"):
        dx = s.DexManager.CreateDxfdwgCreator()
        try:
            dx.ExportFrom = NXOpen.DxfdwgCreator.ExportFromOption.DisplayPart
            dx.ExportSelectionBlock.SelectionScope = NXOpen.ObjectSelector.Scope.EntirePart
            dx.InputFile = p.FullPath
            dx.OutputFileType = NXOpen.DxfdwgCreator.OutputFileTypeOption.Dwg if fmt == "dwg" else NXOpen.DxfdwgCreator.OutputFileTypeOption.Dxf
            dx.OutputFile = out_path
            dx.ObjectTypes.Curves = True
            dx.ObjectTypes.Surfaces = True
            dx.ObjectTypes.Solids = True
            dx.FileSaveFlag = False
            dx.LayerMask = "1-256"
            dx.ProcessHoldFlag = True
            dx.Commit()
        finally:
            dx.Destroy()
    elif fmt in ("parasolid", "x_t"):
        tags = [b.Tag for b in _solid_bodies(p)]
        uf.Ps.ExportData(tags, out_path)
    else:
        raise ValueError("Unsupported export format: %s" % fmt)

    for _ in range(75):
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            break
        time.sleep(0.2)
    return _ok({"format": fmt, "output_path": out_path, "exists": os.path.isfile(out_path), "size_bytes": os.path.getsize(out_path) if os.path.isfile(out_path) else 0})


def _cmd_import(prm):
    s = _session()
    uf = _uf()
    p = _work_part()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Import")
    path = str(prm.get("input_path") or "").strip()
    fmt = str(prm.get("format") or "").lower()
    if not fmt:
        if path.startswith("@DB/") or path.lower().endswith(".prt"):
            fmt = "component"
        elif path.lower().endswith((".stp", ".step")):
            fmt = "step"
        elif path.lower().endswith((".igs", ".iges")):
            fmt = "iges"
        elif path.lower().endswith((".x_t", ".xmt_txt")):
            fmt = "parasolid"

    if fmt in ("component", "prt", "assembly"):
        pos = _vec3(prm, "position", [0, 0, 0])
        rot = _vec3(prm, "rotation_deg", [0, 0, 0])
        cname = str(prm.get("component_name") or os.path.splitext(os.path.basename(path))[0])
        rset = str(prm.get("reference_set") or "MODEL")
        comp, ls = p.ComponentAssembly.AddComponent(path, rset, cname, NXOpen.Point3d(pos[0], pos[1], pos[2]), _euler_zyx(rot[0], rot[1], rot[2]), -1)
        if ls:
            ls.Dispose()
        _fit_safe(p)
        return _ok({"format": "component", "component_name": comp.DisplayName, "position": pos})
    if fmt in ("parasolid", "x_t"):
        tags = uf.Ps.ImportData(path)
        _fit_safe(p)
        return _ok({"format": "parasolid", "imported_bodies": len(tags) if tags else 0, "body_count": len(_solid_bodies(p))})
    if fmt in ("step", "stp"):
        imp = s.DexManager.CreateStep214Importer()
        try:
            imp.InputFile = path
            imp.ImportTo = NXOpen.Step214Importer.ImportToOption.WorkPart
            imp.ObjectTypes.Solids = True
            imp.ObjectTypes.Surfaces = True
            imp.ObjectTypes.Curves = True
            imp.FileOpenFlag = False
            imp.ProcessHoldFlag = True
            imp.Commit()
        finally:
            imp.Destroy()
        _fit_safe(p)
        return _ok({"format": "step", "body_count": len(_solid_bodies(p))})
    if fmt in ("iges", "igs"):
        imp = s.DexManager.CreateIgesImporter()
        try:
            imp.InputFile = path
            imp.ImportTo = NXOpen.IgesImporter.ImportToEnum.WorkPart
            imp.ObjectTypes.Solids = True
            imp.ObjectTypes.Surfaces = True
            imp.ObjectTypes.Curves = True
            imp.FileOpenFlag = False
            imp.ProcessHoldFlag = True
            imp.Commit()
        finally:
            imp.Destroy()
        _fit_safe(p)
        return _ok({"format": "iges", "body_count": len(_solid_bodies(p))})
    raise ValueError("Unsupported import format: %s" % fmt)


def _cmd_run_python(prm):
    code = str(prm.get("code") or "")
    if not code:
        raise ValueError("Parameter 'code' is required.")
    s = _session()
    s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Python Script")
    buf = io.StringIO()
    old_out = sys.stdout
    sys.stdout = buf
    ns = {"NXOpen": NXOpen, "session": s, "uf": _uf(), "work_part": s.Parts.Work, "result": None}
    try:
        exec(compile(code, "<nx_mcp_python>", "exec"), ns, ns)
        if s.Parts.Work:
            _fit_safe(s.Parts.Work)
        return _ok({"result": ns.get("result"), "stdout": buf.getvalue()})
    finally:
        sys.stdout = old_out


# --- Assembly Commands ---
def _find_comp(p, name):
    root = p.ComponentAssembly.RootComponent if p.ComponentAssembly else None
    if root is None:
        raise RuntimeError("Active part has no assembly components.")

    def _walk(parent):
        for c in parent.GetChildren():
            if c.Name.lower() == name.lower() or c.DisplayName.lower() == name.lower():
                return c
            sub = _walk(c)
            if sub:
                return sub
        return None

    found = _walk(root)
    if not found:
        raise ValueError("Component not found: %s" % name)
    return found


def _ser_comp(c):
    pos, m = c.GetPosition()
    ppath = None
    try:
        if hasattr(c.Prototype, "FullPath"):
            ppath = c.Prototype.FullPath
    except Exception:
        pass
    return {
        "name": c.Name,
        "display_name": c.DisplayName,
        "part_path": ppath,
        "suppressed": c.IsSuppressed,
        "position": [round(pos.X, 4), round(pos.Y, 4), round(pos.Z, 4)],
        "matrix": [
            round(m.Xx, 5), round(m.Xy, 5), round(m.Xz, 5),
            round(m.Yx, 5), round(m.Yy, 5), round(m.Yz, 5),
            round(m.Zx, 5), round(m.Zy, 5), round(m.Zz, 5),
        ],
        "children": [_ser_comp(ch) for ch in c.GetChildren()],
    }


def _cmd_assembly_list(_prm):
    p = _work_part()
    comps = []
    if p.ComponentAssembly and p.ComponentAssembly.RootComponent:
        comps = [_ser_comp(c) for c in p.ComponentAssembly.RootComponent.GetChildren()]
    cons = []
    try:
        for con in p.ComponentAssembly.Positioner.Constraints:
            refs = []
            try:
                for cr in con.GetReferences():
                    mo = cr.GetMovableObject()
                    if hasattr(mo, "DisplayName"):
                        refs.append(mo.DisplayName)
            except Exception:
                pass
            cons.append(
                {
                    "name": con.Name,
                    "type": str(con.ConstraintType),
                    "alignment": str(con.ConstraintAlignment),
                    "status": str(con.GetConstraintStatus()),
                    "components": refs,
                }
            )
    except Exception:
        pass
    return _ok({"assembly_part": p.FullPath, "component_count": len(comps), "components": comps, "constraint_count": len(cons), "constraints": cons})


def _cmd_assembly_add(prm):
    s = _session()
    p = _work_part()
    path = str(prm.get("part_path") or "").strip()
    if not path and prm.get("item_id"):
        path = "@DB/%s/%s" % (prm["item_id"], prm.get("revision", "A"))
    if not path.startswith("@DB/") and not os.path.isfile(path):
        raise FileNotFoundError("Component file not found: %s" % path)
    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Add Component")
    pos = _vec3(prm, "position", [0, 0, 0])
    if prm.get("matrix_3x3") and len(prm["matrix_3x3"]) >= 9:
        v = [float(x) for x in prm["matrix_3x3"]]
        m = NXOpen.Matrix3x3()
        m.Xx, m.Xy, m.Xz, m.Yx, m.Yy, m.Yz, m.Zx, m.Zy, m.Zz = v[:9]
    else:
        r = _vec3(prm, "rotation_deg", [0, 0, 0])
        m = _euler_zyx(r[0], r[1], r[2])
    cname = str(prm.get("component_name") or os.path.splitext(os.path.basename(path))[0])
    rset = str(prm.get("reference_set") or "Entire Part")
    comp, ls = p.ComponentAssembly.AddComponent(path, rset, cname, NXOpen.Point3d(pos[0], pos[1], pos[2]), m, -1)
    if ls:
        ls.Dispose()
    fixed = False
    if prm.get("fix"):
        posr = p.ComponentAssembly.Positioner
        posr.BeginAssemblyConstraints()
        net = posr.EstablishNetwork()
        cc = posr.CreateConstraint(True)
        cc.ConstraintType = NXOpen.Positioning.Constraint.Type.Fix
        cc.CreateConstraintReference(comp, comp, False, False, False)
        net.Solve()
        net.ApplyToModel()
        posr.ClearNetwork()
        posr.EndAssemblyConstraints()
        s.UpdateManager.DoUpdate(mark)
        fixed = True
    _fit_safe(p)
    return _ok({"name": comp.Name, "display_name": comp.DisplayName, "position": pos, "fixed": fixed})


def _cmd_assembly_move(prm):
    s = _session()
    p = _work_part()
    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Move Component")
    names = list(prm.get("component_names") or [])
    if prm.get("component_name"):
        names.append(str(prm["component_name"]))
    targets = [_find_comp(p, n) for n in names]
    if not targets:
        raise ValueError("Specify 'component_name' or 'component_names'.")

    extra = _vec3(prm, "delta", [0, 0, 0])
    trans = NXOpen.Vector3d(extra[0], extra[1], extra[2])
    rot_nx = NXOpen.Matrix3x3()
    rot_nx.Xx = rot_nx.Yy = rot_nx.Zz = 1.0

    if prm.get("angle_deg") is not None:
        ao = _vec3(prm, "axis_origin", [0, 0, 0])
        ad = _vec3(prm, "axis_direction", [0, 0, 1])
        rcol = _axis_angle_col(ad, float(prm["angle_deg"]))
        rot_nx = _transpose(rcol)
        rox = rcol.Xx * ao[0] + rcol.Xy * ao[1] + rcol.Xz * ao[2]
        roy = rcol.Yx * ao[0] + rcol.Yy * ao[1] + rcol.Yz * ao[2]
        roz = rcol.Zx * ao[0] + rcol.Zy * ao[1] + rcol.Zz * ao[2]
        trans = NXOpen.Vector3d(ao[0] - rox + extra[0], ao[1] - roy + extra[1], ao[2] - roz + extra[2])
    elif prm.get("rotation_deg") is not None:
        r = _vec3(prm, "rotation_deg", [0, 0, 0])
        rot_nx = _transpose(_euler_zyx(r[0], r[1], r[2]))

    moved = []
    for c in targets:
        p.ComponentAssembly.MoveComponent(c, trans, rot_nx)
        moved.append(c.DisplayName)
    s.UpdateManager.DoUpdate(mark)
    _fit_safe(p)
    return _ok({"moved": moved, "translation": [round(trans.X, 4), round(trans.Y, 4), round(trans.Z, 4)]})


def _cmd_assembly_constrain(prm):
    s = _session()
    p = _work_part()
    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Assembly Constrain")
    ct_str = str(prm.get("constraint_type", "fix")).lower()
    c1 = _find_comp(p, str(prm.get("component1") or ""))

    tmap = {
        "fix": (NXOpen.Positioning.Constraint.Type.Fix, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "touch": (NXOpen.Positioning.Constraint.Type.Touch, NXOpen.Positioning.Constraint.Alignment.ContraAlign),
        "align": (NXOpen.Positioning.Constraint.Type.Touch, NXOpen.Positioning.Constraint.Alignment.CoAlign),
        "concentric": (NXOpen.Positioning.Constraint.Type.Concentric, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "distance": (NXOpen.Positioning.Constraint.Type.Distance, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "parallel": (NXOpen.Positioning.Constraint.Type.Parallel, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "perpendicular": (NXOpen.Positioning.Constraint.Type.Perpendicular, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "angle": (NXOpen.Positioning.Constraint.Type.Angle, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "bond": (NXOpen.Positioning.Constraint.Type.Bond, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "align_lock": (NXOpen.Positioning.Constraint.Type.AlignLock, NXOpen.Positioning.Constraint.Alignment.InferAlign),
        "hinge": (NXOpen.Positioning.Constraint.Type.Hinge, NXOpen.Positioning.Constraint.Alignment.InferAlign),
    }
    if ct_str not in tmap:
        raise ValueError("Unsupported constraint_type: %s" % ct_str)
    ctype, align = tmap[ct_str]
    posr = p.ComponentAssembly.Positioner
    posr.BeginAssemblyConstraints()
    try:
        net = posr.EstablishNetwork()
        cc = posr.CreateConstraint(True)
        cc.ConstraintType = ctype
        if ctype not in (NXOpen.Positioning.Constraint.Type.Fix, NXOpen.Positioning.Constraint.Type.Bond):
            cc.ConstraintAlignment = align
        if ctype == NXOpen.Positioning.Constraint.Type.Fix:
            cc.CreateConstraintReference(c1, c1, False, False, False)
        else:
            c2 = _find_comp(p, str(prm.get("component2") or ""))
            if ctype == NXOpen.Positioning.Constraint.Type.Bond:
                cc.CreateConstraintReference(c1, c1, False, False, False)
                cc.CreateConstraintReference(c2, c2, False, False, False)
            else:
                def _geom(comp, fkey, bkey):
                    if prm.get(fkey) is None:
                        return comp
                    proto = comp.Prototype
                    b = _body_at(proto, int(prm.get(bkey, 0)))
                    face = list(b.GetFaces())[int(prm[fkey])]
                    return comp.FindOccurrence(face) or face

                ax1 = bool(prm.get("uses_axis1", ctype in (NXOpen.Positioning.Constraint.Type.Concentric, NXOpen.Positioning.Constraint.Type.AlignLock)))
                ax2 = bool(prm.get("uses_axis2", ctype in (NXOpen.Positioning.Constraint.Type.Concentric, NXOpen.Positioning.Constraint.Type.AlignLock)))
                cc.CreateConstraintReference(c1, _geom(c1, "face_index1", "body_index1"), ax1, False, False)
                cc.CreateConstraintReference(c2, _geom(c2, "face_index2", "body_index2"), ax2, False, False)
            if prm.get("value") is not None and ctype in (NXOpen.Positioning.Constraint.Type.Distance, NXOpen.Positioning.Constraint.Type.Angle):
                cc.SetExpression(str(prm["value"]))
        net.Solve()
        net.ApplyToModel()
        status = str(cc.GetConstraintStatus())
        posr.ClearNetwork()
        posr.EndAssemblyConstraints()
        s.UpdateManager.DoUpdate(mark)
        _fit_safe(p)
        return _ok({"constraint_name": cc.Name, "constraint_type": str(ctype), "status": status})
    except Exception:
        try:
            posr.ClearNetwork()
            posr.EndAssemblyConstraints()
        except Exception:
            pass
        raise


def _cmd_assembly_manage(prm):
    s = _session()
    uf = _uf()
    p = _work_part()
    op = str(prm.get("operation") or "").lower()
    cname = str(prm.get("component_name") or "")

    if op == "set_work_component":
        comp = _find_comp(p, cname) if cname else NXOpen.Assemblies.Component.Null
        ls = s.Parts.SetWorkComponent(comp)
        if ls:
            ls.Dispose()
        return _ok({"operation": op, "work_part": s.Parts.Work.FullPath if s.Parts.Work else None})

    if op == "check_interference":
        root = p.ComponentAssembly.RootComponent if p.ComponentAssembly else None
        if root is None:
            return _ok({"checked_bodies": 0, "interference_count": 0, "interferences": []})
        btags = []
        for c in root.GetChildren():
            if c.IsSuppressed:
                continue
            for b in _solid_bodies(c.Prototype):
                occ = c.FindOccurrence(b)
                if occ:
                    btags.append((c.DisplayName, occ.Tag))
        hits = []
        for i in range(len(btags)):
            for j in range(i + 1, len(btags)):
                if btags[i][0] == btags[j][0]:
                    continue
                res = uf.Modl.CheckInterference(btags[i][1], 1, [btags[j][1]])
                if res and res[0] == 1:
                    hits.append({"component_a": btags[i][0], "component_b": btags[j][0], "result": "interference"})
        return _ok({"checked_bodies": len(btags), "interference_count": len(hits), "interferences": hits})

    mark = s.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "MCP Assembly Manage")
    tgt = _find_comp(p, cname)
    if op == "suppress":
        tgt.Suppress()
    elif op == "unsuppress":
        tgt.Unsuppress()
    elif op == "delete":
        p.ComponentAssembly.RemoveComponent(tgt)
    elif op == "rename":
        tgt.SetName(str(prm["new_name"]))
    else:
        raise ValueError("Unsupported operation: %s" % op)
    s.UpdateManager.DoUpdate(mark)
    _fit_safe(p)
    return _ok({"operation": op, "component": cname})


def _cmd_shutdown(_prm):
    _STATE["running"] = False
    return _ok({"message": "Python journal bridge shutting down cleanly."})


_HANDLERS = {
    "ping": _cmd_status,
    "status": _cmd_status,
    "new_part": _cmd_new_part,
    "open_part": _cmd_open_part,
    "save_part": _cmd_save_part,
    "close_part": _cmd_close_part,
    "inspect_part": _cmd_inspect_part,
    "mass_properties": _cmd_mass_properties,
    "inspect_topology": _cmd_inspect_topology,
    "view_control": _cmd_view_control,
    "undo": _cmd_undo,
    "list_expressions": _cmd_list_expressions,
    "set_expression": _cmd_set_expression,
    "manage_feature": _cmd_manage_feature,
    "create_block": _cmd_create_block,
    "create_cylinder": _cmd_create_cylinder,
    "create_cone": _cmd_create_cone,
    "create_sphere": _cmd_create_sphere,
    "boolean": _cmd_boolean,
    "create_sketch": _cmd_create_sketch,
    "extrude": _cmd_extrude,
    "revolve": _cmd_revolve,
    "edge_blend": _cmd_edge_blend,
    "chamfer": _cmd_chamfer,
    "shell": _cmd_shell,
    "create_hole": _cmd_create_hole,
    "transform_body": _cmd_transform_body,
    "export": _cmd_export,
    "import": _cmd_import,
    "run_nxopen_python": _cmd_run_python,
    "assembly_list": _cmd_assembly_list,
    "assembly_add": _cmd_assembly_add,
    "assembly_move": _cmd_assembly_move,
    "assembly_constrain": _cmd_assembly_constrain,
    "assembly_manage": _cmd_assembly_manage,
    "tc_status": _cmd_tc_status,
    "tc_search": _cmd_tc_search,
    "tc_create_item": _cmd_tc_create_item,
    "shutdown_bridge": _cmd_shutdown,
}


def _dispatch(req):
    _STATE["commands"] += 1
    action = str(req.get("action") or "")
    params = req.get("params") or {}
    fn = _HANDLERS.get(action)
    if not fn:
        return _err("Unknown bridge action: %s" % action)
    try:
        return fn(params)
    except Exception as exc:
        hint = None
        msg = str(exc)
        if "read only" in msg.lower() or "released" in msg.lower() or "check" in msg.lower():
            hint = "Part may be Read-Only or Released in Teamcenter. Ask user to check out or revise the item."
        return _err(msg, kind=type(exc).__name__, hint=hint)


# -----------------------------------------------------------------------------
# Main Non-Blocking Dual-Transport Loop (TCP + File-IPC + Win32 UI Pump)
# -----------------------------------------------------------------------------
def main(*args):
    ipc_dir = _STATE["ipc_dir"]
    req_dir = os.path.join(ipc_dir, "requests")
    res_dir = os.path.join(ipc_dir, "responses")
    hb_path = os.path.join(ipc_dir, "bridge_heartbeat.json")
    stop_path = os.path.join(ipc_dir, "STOP")
    os.makedirs(req_dir, exist_ok=True)
    os.makedirs(res_dir, exist_ok=True)
    if os.path.isfile(stop_path):
        try:
            os.remove(stop_path)
        except OSError:
            pass

    srv_sock = None
    try:
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", _STATE["port"]))
        srv_sock.listen(8)
        srv_sock.setblocking(False)
        _STATE["tcp_active"] = True
    except Exception:
        # Strict corporate firewall blocked TCP bind — File-IPC continues seamlessly!
        srv_sock = None
        _STATE["tcp_active"] = False

    try:
        lw = _session().ListingWindow
        lw.Open()
        lw.WriteLine("============================================================")
        lw.WriteLine("[NX_MCP] Python Journal Bridge ACTIVE (Zero-License Mode)")
        lw.WriteLine("  Python      : %s" % sys.version.split()[0])
        lw.WriteLine("  Teamcenter  : %s" % ("MANAGED MODE" if _is_tc_active() else "Native Mode"))
        lw.WriteLine("  TCP         : %s" % ("127.0.0.1:%d" % _STATE["port"] if _STATE["tcp_active"] else "disabled (using File-IPC)"))
        lw.WriteLine("  File-IPC    : %s" % ipc_dir)
        lw.WriteLine("  To stop     : run `python cli.py stop-bridge` or create %s" % stop_path)
        lw.WriteLine("============================================================")
    except Exception:
        pass

    last_hb = 0.0
    try:
        while _STATE["running"]:
            if not _pump_ui_messages():
                break
            if os.path.isfile(stop_path):
                try:
                    os.remove(stop_path)
                except OSError:
                    pass
                break

            # Refresh File-IPC heartbeat every 3s
            now = time.time()
            if now - last_hb >= 3.0:
                last_hb = now
                try:
                    tmp_hb = hb_path + ".tmp"
                    with open(tmp_hb, "w", encoding="utf-8") as f:
                        json.dump({"ts": now, "pid": os.getpid(), "tc": _is_tc_active(), "tcp": _STATE["tcp_active"]}, f)
                    os.replace(tmp_hb, hb_path)
                except Exception:
                    pass

            # 1. Poll non-blocking TCP socket
            if srv_sock is not None:
                try:
                    r, _, _ = select.select([srv_sock], [], [], 0.0)
                    if r:
                        conn, _ = srv_sock.accept()
                        try:
                            conn.settimeout(5.0)
                            buf = b""
                            while not buf.endswith(b"\n"):
                                chunk = conn.recv(65536)
                                if not chunk:
                                    break
                                buf += chunk
                            if buf:
                                req = json.loads(buf.decode("utf-8-sig"))
                                resp = _dispatch(req)
                                conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                        finally:
                            conn.close()
                except Exception:
                    pass

            # 2. Poll zero-socket File-IPC mailbox
            for req_file in sorted(glob.glob(os.path.join(req_dir, "*.json"))):
                try:
                    with open(req_file, "r", encoding="utf-8-sig") as f:
                        env = json.load(f)
                    try:
                        os.remove(req_file)
                    except OSError:
                        pass
                    req_id = env.get("id") or os.path.splitext(os.path.basename(req_file))[0]
                    resp = _dispatch(env)
                    tmp_res = os.path.join(res_dir, "%s.tmp" % req_id)
                    final_res = os.path.join(res_dir, "%s.json" % req_id)
                    with open(tmp_res, "w", encoding="utf-8") as f:
                        json.dump(resp, f, ensure_ascii=False)
                    os.replace(tmp_res, final_res)
                except Exception:
                    pass

            time.sleep(0.015)
    finally:
        if srv_sock is not None:
            try:
                srv_sock.close()
            except Exception:
                pass
        try:
            if os.path.isfile(hb_path):
                os.remove(hb_path)
        except OSError:
            pass


if __name__ == "__main__":
    main()
