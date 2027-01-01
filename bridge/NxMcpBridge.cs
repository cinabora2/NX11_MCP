// =============================================================================
// Siemens NX (11.0 / 2412 / 2414) Native Live UI-Thread Bridge for nx_mcp
// Dual-runtime C# source:
//   - .NET 8 (net8.0-windows) for NX 2412 / 2414 (NXBIN\managed_core) via dotnet build
//   - .NET Framework 4.x for NX 11.0 - 2312 (NXBIN\managed) via csc.exe
// Dual-transport:
//   - Loopback TCP JSON-RPC (127.0.0.1:19876, gracefully disabled if firewall blocks)
//   - Zero-socket atomic File-IPC mailbox (%LOCALAPPDATA%\nx_mcp_ipc)
// Full Teamcenter Managed Mode awareness via NXOpen.PDM & NXOpen.UF.
// Executes all NXOpen / UF operations safely on NX's main UI thread.
// =============================================================================

using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Collections;
using System.Collections.Generic;
#if NET8_0_OR_GREATER
using System.Text.Json;
#else
using System.Web.Script.Serialization;
#endif
using NXOpen;
using NXOpen.UF;
using NXOpen.PDM;
using NXOpen.Features;
using NXOpen.GeometricUtilities;
using NXOpen.Assemblies;
using NXOpen.Positioning;
using NXOpen.MenuBar;

public class NxMcpBridge
{
    private static Control _uiMarshaler;
    private static TcpListener _listener;
    private static Thread _serverThread;
    private static Thread _ipcThread;
    private static volatile bool _running = false;
    private static volatile bool _tcpActive = false;
    private static int _port = 19876;
    private static string _ipcDir = "";
    private static int _uiThreadId = 0;
    private static int _commandsExecuted = 0;
    private static DateTime _startedUtc = DateTime.UtcNow;
    private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

    // -------------------------------------------------------------------------
    // Dual-Runtime JSON Codec (.NET 8 System.Text.Json / .NET 4.x JavaScriptSerializer)
    // -------------------------------------------------------------------------
    private static class JsonCodec
    {
#if NET8_0_OR_GREATER
        private static readonly JsonSerializerOptions WriteOpts = new JsonSerializerOptions
        {
            WriteIndented = false
        };

        public static string Serialize(object obj)
        {
            return JsonSerializer.Serialize(obj, WriteOpts);
        }

        public static Dictionary<string, object> DeserializeDict(string json)
        {
            if (string.IsNullOrWhiteSpace(json))
                return new Dictionary<string, object>();
            using (JsonDocument doc = JsonDocument.Parse(json))
            {
                object converted = ConvertElement(doc.RootElement);
                return converted as Dictionary<string, object> ?? new Dictionary<string, object>();
            }
        }

        private static object ConvertElement(JsonElement el)
        {
            switch (el.ValueKind)
            {
                case JsonValueKind.Object:
                    var d = new Dictionary<string, object>();
                    foreach (JsonProperty prop in el.EnumerateObject())
                        d[prop.Name] = ConvertElement(prop.Value);
                    return d;
                case JsonValueKind.Array:
                    var list = new List<object>();
                    foreach (JsonElement item in el.EnumerateArray())
                        list.Add(ConvertElement(item));
                    return list;
                case JsonValueKind.String:
                    return el.GetString();
                case JsonValueKind.Number:
                    long lval;
                    if (el.TryGetInt64(out lval)) return lval;
                    return el.GetDouble();
                case JsonValueKind.True:
                    return true;
                case JsonValueKind.False:
                    return false;
                default:
                    return null;
            }
        }
#else
        private static JavaScriptSerializer CreateSer()
        {
            var ser = new JavaScriptSerializer();
            ser.MaxJsonLength = 64 * 1024 * 1024;
            return ser;
        }

        public static string Serialize(object obj)
        {
            return CreateSer().Serialize(obj);
        }

        public static Dictionary<string, object> DeserializeDict(string json)
        {
            if (string.IsNullOrWhiteSpace(json))
                return new Dictionary<string, object>();
            return CreateSer().Deserialize<Dictionary<string, object>>(json) ?? new Dictionary<string, object>();
        }
#endif
    }

    private static string ResolveIpcDir()
    {
        string env = Environment.GetEnvironmentVariable("NX_MCP_IPC_DIR");
        if (!string.IsNullOrEmpty(env)) return env;
        string baseDir = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (string.IsNullOrEmpty(baseDir)) baseDir = Path.GetTempPath();
        return Path.Combine(baseDir, "nx_mcp_ipc");
    }

    private static bool IsTeamcenterManaged()
    {
        try
        {
            bool active = false;
            UFSession.GetUFSession().UF.IsUgmanagerActive(out active);
            return active;
        }
        catch
        {
            return false;
        }
    }

    // -------------------------------------------------------------------------
    // NX Startup & Lifecycle Hooks
    // -------------------------------------------------------------------------
    public static int Startup()
    {
        try
        {
            string portEnv = Environment.GetEnvironmentVariable("NX_MCP_PORT");
            int parsed;
            if (!string.IsNullOrEmpty(portEnv) && int.TryParse(portEnv, out parsed) && parsed > 0 && parsed < 65536)
                _port = parsed;

            _ipcDir = ResolveIpcDir();
            _uiThreadId = Thread.CurrentThread.ManagedThreadId;
            _uiMarshaler = new Control();
            IntPtr h = _uiMarshaler.Handle; // Create HWND on NX's main UI thread

            try
            {
                UI.GetUI().MenuBarManager.AddMenuAction("NX_MCP_STATUS_ACTION", OnStatusMenuClick);
            }
            catch { /* MenuScript file optional */ }

            _running = true;
            _startedUtc = DateTime.UtcNow;

            // Start TCP listener (gracefully disabled if corporate firewall blocks localhost sockets)
            try
            {
                _listener = new TcpListener(IPAddress.Loopback, _port);
                _listener.Start();
                _tcpActive = true;
                _serverThread = new Thread(ServerLoop);
                _serverThread.IsBackground = true;
                _serverThread.Start();
            }
            catch (Exception tcpEx)
            {
                _tcpActive = false;
                try { Session.GetSession().LogFile.WriteLine("[NX_MCP] TCP disabled (falling back to File-IPC): " + tcpEx.Message); } catch { }
            }

            // Always start zero-socket File-IPC mailbox thread
            _ipcThread = new Thread(FileIpcLoop);
            _ipcThread.IsBackground = true;
            _ipcThread.Start();

            Session.GetSession().LogFile.WriteLine(
                "[NX_MCP] Bridge active (tcp=" + (_tcpActive ? ("127.0.0.1:" + _port) : "disabled") +
                ", ipc=" + _ipcDir + ", tc=" + IsTeamcenterManaged() +
                ", ui_tid=" + _uiThreadId + ", hwnd=" + h.ToInt64() + ")");
        }
        catch (Exception ex)
        {
            try { Session.GetSession().LogFile.WriteLine("[NX_MCP] Startup error: " + ex.ToString()); } catch { }
        }
        return 0;
    }

    public static int GetUnloadOption(string arg)
    {
        return (int)Session.LibraryUnloadOption.Explicitly;
    }

    public static void UnloadLibrary(string arg)
    {
        _running = false;
        _tcpActive = false;
        try { if (_listener != null) _listener.Stop(); } catch { }
        try
        {
            string hb = Path.Combine(_ipcDir, "bridge_heartbeat.json");
            if (File.Exists(hb)) File.Delete(hb);
        }
        catch { }
    }

    private static MenuBarManager.CallbackStatus OnStatusMenuClick(MenuButtonEvent buttonEvent)
    {
        string msg = string.Format(
            "NX MCP Bridge is ACTIVE\n\nTeamcenter: {0}\nTCP: {1}\nFile-IPC: {2}\nCommands executed: {3}\nUptime: {4:F0}s",
            IsTeamcenterManaged() ? "MANAGED MODE" : "Native Mode",
            _tcpActive ? ("127.0.0.1:" + _port) : "Disabled (File-IPC active)",
            _ipcDir,
            _commandsExecuted,
            (DateTime.UtcNow - _startedUtc).TotalSeconds);
        UI.GetUI().NXMessageBox.Show("NX MCP Bridge", NXMessageBox.DialogType.Information, msg);
        return MenuBarManager.CallbackStatus.Continue;
    }

    private static string ExecuteOnUiThread(Dictionary<string, object> req)
    {
        string respJson = null;
        _uiMarshaler.Invoke((MethodInvoker)delegate
        {
            try
            {
                _commandsExecuted++;
                var result = Dispatch(req);
                respJson = JsonCodec.Serialize(result);
            }
            catch (NXException nxex)
            {
                string hint = BuildTcHint(nxex.Message);
                respJson = JsonCodec.Serialize(Err("NX Error [" + nxex.ErrorCode + "]: " + nxex.Message, "NXException", hint));
            }
            catch (Exception ex)
            {
                string hint = BuildTcHint(ex.Message);
                respJson = JsonCodec.Serialize(Err(ex.Message, ex.GetType().Name, hint));
            }
        });
        return respJson;
    }

    private static string BuildTcHint(string msg)
    {
        if (string.IsNullOrEmpty(msg)) return null;
        string lower = msg.ToLowerInvariant();
        if (lower.Contains("read only") || lower.Contains("read-only") || lower.Contains("released") || lower.Contains("check out") || lower.Contains("checked out"))
            return "Part may be Read-Only or Released in Teamcenter. Ask user to check out or revise the item in Teamcenter.";
        return null;
    }

    // -------------------------------------------------------------------------
    // TCP Server Loop (1 line JSON request -> 1 line JSON response)
    // -------------------------------------------------------------------------
    private static void ServerLoop()
    {
        while (_running)
        {
            try
            {
                using (var client = _listener.AcceptTcpClient())
                {
                    client.NoDelay = true;
                    using (var stream = client.GetStream())
                    using (var reader = new StreamReader(stream, Utf8NoBom))
                    using (var writer = new StreamWriter(stream, Utf8NoBom) { AutoFlush = true })
                    {
                        string line = reader.ReadLine();
                        if (string.IsNullOrEmpty(line)) continue;

                        Dictionary<string, object> req;
                        try
                        {
                            req = JsonCodec.DeserializeDict(line.TrimStart('\uFEFF'));
                        }
                        catch (Exception pex)
                        {
                            writer.WriteLine(JsonCodec.Serialize(Err("Invalid JSON request: " + pex.Message)));
                            continue;
                        }

                        writer.WriteLine(ExecuteOnUiThread(req));
                    }
                }
            }
            catch (SocketException)
            {
                if (!_running) break;
            }
            catch (Exception)
            {
                if (!_running) break;
            }
        }
    }

    // -------------------------------------------------------------------------
    // Zero-Socket File-IPC Mailbox Loop (Firewall-Proof Corporate Transport)
    // -------------------------------------------------------------------------
    private static void FileIpcLoop()
    {
        string reqDir = Path.Combine(_ipcDir, "requests");
        string resDir = Path.Combine(_ipcDir, "responses");
        string hbPath = Path.Combine(_ipcDir, "bridge_heartbeat.json");
        string stopPath = Path.Combine(_ipcDir, "STOP");

        try
        {
            Directory.CreateDirectory(reqDir);
            Directory.CreateDirectory(resDir);
            if (File.Exists(stopPath)) File.Delete(stopPath);
        }
        catch { return; }

        DateTime lastHb = DateTime.MinValue;
        while (_running)
        {
            try
            {
                if (File.Exists(stopPath))
                {
                    try { File.Delete(stopPath); } catch { }
                    UnloadLibrary("stop_file");
                    break;
                }

                DateTime now = DateTime.UtcNow;
                if ((now - lastHb).TotalSeconds >= 3.0)
                {
                    lastHb = now;
                    try
                    {
                        double unixTs = (now - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
                        var hb = new Dictionary<string, object> {
                            { "ts", unixTs },
                            { "pid", System.Diagnostics.Process.GetCurrentProcess().Id },
                            { "tcp", _tcpActive }
                        };
                        string tmpHb = hbPath + ".tmp";
                        File.WriteAllText(tmpHb, JsonCodec.Serialize(hb), Utf8NoBom);
                        if (File.Exists(hbPath)) File.Delete(hbPath);
                        File.Move(tmpHb, hbPath);
                    }
                    catch { }
                }

                string[] files = Directory.GetFiles(reqDir, "*.json");
                Array.Sort(files, StringComparer.OrdinalIgnoreCase);
                foreach (string reqFile in files)
                {
                    if (!_running) break;
                    try
                    {
                        string raw = File.ReadAllText(reqFile, Utf8NoBom).TrimStart('\uFEFF');
                        try { File.Delete(reqFile); } catch { }

                        Dictionary<string, object> env = JsonCodec.DeserializeDict(raw);
                        string reqId = Str(env, "id", Path.GetFileNameWithoutExtension(reqFile));
                        string respJson = ExecuteOnUiThread(env);

                        string tmpRes = Path.Combine(resDir, reqId + ".tmp");
                        string finalRes = Path.Combine(resDir, reqId + ".json");
                        File.WriteAllText(tmpRes, respJson, Utf8NoBom);
                        if (File.Exists(finalRes)) File.Delete(finalRes);
                        File.Move(tmpRes, finalRes);
                    }
                    catch { }
                }
            }
            catch { }

            Thread.Sleep(20);
        }
    }

    // -------------------------------------------------------------------------
    // Command Dispatcher
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> Dispatch(Dictionary<string, object> req)
    {
        string action = Str(req, "action", "");
        var p = Dict(req, "params");

        switch (action)
        {
            case "ping":
            case "status":              return CmdStatus();
            case "new_part":            return CmdNewPart(p);
            case "open_part":           return CmdOpenPart(p);
            case "save_part":           return CmdSavePart(p);
            case "close_part":          return CmdClosePart(p);
            case "inspect_part":        return CmdInspectPart(p);
            case "mass_properties":     return CmdMassProperties(p);
            case "inspect_topology":    return CmdInspectTopology(p);
            case "view_control":        return CmdViewControl(p);
            case "undo":                return CmdUndo(p);
            case "list_expressions":    return CmdListExpressions(p);
            case "set_expression":      return CmdSetExpression(p);
            case "manage_feature":      return CmdManageFeature(p);
            case "create_block":        return CmdCreateBlock(p);
            case "create_cylinder":     return CmdCreateCylinder(p);
            case "create_cone":         return CmdCreateCone(p);
            case "create_sphere":       return CmdCreateSphere(p);
            case "boolean":             return CmdBoolean(p);
            case "create_sketch":       return CmdCreateSketch(p);
            case "extrude":             return CmdExtrude(p);
            case "revolve":             return CmdRevolve(p);
            case "edge_blend":          return CmdEdgeBlend(p);
            case "chamfer":             return CmdChamfer(p);
            case "shell":               return CmdShell(p);
            case "create_hole":         return CmdCreateHole(p);
            case "transform_body":      return CmdTransformBody(p);
            case "export":              return CmdExport(p);
            case "import":              return CmdImport(p);
            case "run_nxopen_python":   return CmdRunNxOpenPython(p);
            case "assembly_list":       return CmdAssemblyList(p);
            case "assembly_add":        return CmdAssemblyAddComponent(p);
            case "assembly_move":       return CmdAssemblyMoveComponent(p);
            case "assembly_constrain":  return CmdAssemblyConstrain(p);
            case "assembly_manage":     return CmdAssemblyManage(p);
            case "tc_status":           return CmdTcStatus();
            case "tc_search":           return CmdTcSearch(p);
            case "tc_create_item":      return CmdTcCreateItem(p);
            case "shutdown_bridge":     return CmdShutdownBridge();
            default:
                return Err("Unknown bridge action: " + action);
        }
    }

    // -------------------------------------------------------------------------
    // Helper Utilities
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> Ok(Dictionary<string, object> data = null)
    {
        var d = data ?? new Dictionary<string, object>();
        d["ok"] = true;
        return d;
    }

    private static Dictionary<string, object> Err(string message, string kind = null, string hint = null)
    {
        var d = new Dictionary<string, object> { { "ok", false }, { "error", message } };
        if (!string.IsNullOrEmpty(kind)) d["error_type"] = kind;
        if (!string.IsNullOrEmpty(hint)) d["hint"] = hint;
        return d;
    }

    private static Dictionary<string, object> Dict(Dictionary<string, object> d, string key)
    {
        if (d != null && d.ContainsKey(key) && d[key] is Dictionary<string, object>)
            return (Dictionary<string, object>)d[key];
        return new Dictionary<string, object>();
    }

    private static string Str(Dictionary<string, object> d, string key, string def = "")
    {
        if (d != null && d.ContainsKey(key) && d[key] != null)
            return Convert.ToString(d[key], System.Globalization.CultureInfo.InvariantCulture);
        return def;
    }

    private static double Dbl(Dictionary<string, object> d, string key, double def = 0.0)
    {
        if (d != null && d.ContainsKey(key) && d[key] != null)
            return Convert.ToDouble(d[key], System.Globalization.CultureInfo.InvariantCulture);
        return def;
    }

    private static int Int(Dictionary<string, object> d, string key, int def = 0)
    {
        if (d != null && d.ContainsKey(key) && d[key] != null)
            return Convert.ToInt32(d[key], System.Globalization.CultureInfo.InvariantCulture);
        return def;
    }

    private static bool Bool(Dictionary<string, object> d, string key, bool def = false)
    {
        if (d != null && d.ContainsKey(key) && d[key] != null)
            return Convert.ToBoolean(d[key]);
        return def;
    }

    private static string ExprStr(Dictionary<string, object> d, string key, string def = "0")
    {
        if (d != null && d.ContainsKey(key) && d[key] != null)
            return Convert.ToString(d[key], System.Globalization.CultureInfo.InvariantCulture);
        return def;
    }

    private static double[] Vec3(Dictionary<string, object> d, string key, double dx, double dy, double dz)
    {
        if (d != null && d.ContainsKey(key) && d[key] is IEnumerable)
        {
            var list = new List<double>();
            foreach (var item in (IEnumerable)d[key])
                list.Add(Convert.ToDouble(item, System.Globalization.CultureInfo.InvariantCulture));
            if (list.Count >= 3) return new double[] { list[0], list[1], list[2] };
        }
        return new double[] { dx, dy, dz };
    }

    private static List<int> IntList(Dictionary<string, object> d, string key)
    {
        var res = new List<int>();
        if (d != null && d.ContainsKey(key) && d[key] is IEnumerable && !(d[key] is string))
        {
            foreach (var item in (IEnumerable)d[key])
                res.Add(Convert.ToInt32(item, System.Globalization.CultureInfo.InvariantCulture));
        }
        return res;
    }

    private static Part RequireWorkPart()
    {
        var s = Session.GetSession();
        Part p = s.Parts.Work;
        if (p == null)
            throw new InvalidOperationException("No active work part in NX 11.0. Call nx_new_part or nx_open_part first.");
        return p;
    }

    private static Body[] GetSolidBodies(Part p)
    {
        var list = new List<Body>();
        foreach (Body b in p.Bodies)
        {
            if (b.IsSolidBody) list.Add(b);
        }
        return list.ToArray();
    }

    private static Body[] GetAllBodies(Part p)
    {
        var list = new List<Body>();
        foreach (Body b in p.Bodies) list.Add(b);
        return list.ToArray();
    }

    private static Body GetBodyByIndex(Part p, int index)
    {
        Body[] bodies = GetAllBodies(p);
        if (bodies.Length == 0)
            throw new InvalidOperationException("Active part has no bodies.");
        if (index < 0 || index >= bodies.Length)
            throw new ArgumentOutOfRangeException("body_index", "Body index " + index + " out of range (0.." + (bodies.Length - 1) + ").");
        return bodies[index];
    }

    private static BooleanOperation.BooleanType ParseBoolOp(string op)
    {
        switch ((op ?? "create").Trim().ToLowerInvariant())
        {
            case "unite":
            case "add":       return BooleanOperation.BooleanType.Unite;
            case "subtract":
            case "cut":       return BooleanOperation.BooleanType.Subtract;
            case "intersect": return BooleanOperation.BooleanType.Intersect;
            default:          return BooleanOperation.BooleanType.Create;
        }
    }

    private static Feature.BooleanType ParseFeatBoolOp(string op)
    {
        switch ((op ?? "create").Trim().ToLowerInvariant())
        {
            case "unite":
            case "add":       return Feature.BooleanType.Unite;
            case "subtract":
            case "cut":       return Feature.BooleanType.Subtract;
            case "intersect": return Feature.BooleanType.Intersect;
            default:          return Feature.BooleanType.Create;
        }
    }

    private static Body[] ResolveTargetBodies(Part p, Dictionary<string, object> prm, BooleanOperation.BooleanType btype)
    {
        if (btype == BooleanOperation.BooleanType.Create)
            return new Body[0];
        if (prm.ContainsKey("target_body_index") && prm["target_body_index"] != null)
            return new Body[] { GetBodyByIndex(p, Int(prm, "target_body_index", 0)) };
        Body[] solids = GetSolidBodies(p);
        if (solids.Length == 0)
            throw new InvalidOperationException("Boolean '" + btype + "' requires an existing solid target body.");
        return new Body[] { solids[0] };
    }

    private static void FitViewSafe(Part p)
    {
        try
        {
            if (p != null && p.ModelingViews != null && p.ModelingViews.WorkView != null)
                p.ModelingViews.WorkView.Fit();
            UFSession.GetUFSession().Disp.Refresh();
        }
        catch { }
    }

    private static double[] GetBBox(Tag tag)
    {
        double[] box = new double[6];
        UFSession.GetUFSession().Modl.AskBoundingBox(tag, box);
        for (int i = 0; i < 6; i++) box[i] = Math.Round(box[i], 4);
        return box;
    }

    private static Vector3d Normalize(double x, double y, double z)
    {
        double len = Math.Sqrt(x * x + y * y + z * z);
        if (len < 1e-12) throw new ArgumentException("Direction vector cannot be zero.");
        return new Vector3d(x / len, y / len, z / len);
    }

    private static Matrix3x3 EulerZyxMatrix(double rxDeg, double ryDeg, double rzDeg)
    {
        double rx = rxDeg * Math.PI / 180.0;
        double ry = ryDeg * Math.PI / 180.0;
        double rz = rzDeg * Math.PI / 180.0;
        double cx = Math.Cos(rx), sx = Math.Sin(rx);
        double cy = Math.Cos(ry), sy = Math.Sin(ry);
        double cz = Math.Cos(rz), sz = Math.Sin(rz);

        Matrix3x3 m = new Matrix3x3();
        m.Xx = cz * cy;
        m.Xy = cz * sy * sx - sz * cx;
        m.Xz = cz * sy * cx + sz * sx;
        m.Yx = sz * cy;
        m.Yy = sz * sy * sx + cz * cx;
        m.Yz = sz * sy * cx - cz * sx;
        m.Zx = -sy;
        m.Zy = cy * sx;
        m.Zz = cy * cx;
        return m;
    }

    private static string UnitsName(Part p)
    {
        return (p.PartUnits == BasePart.Units.Millimeters) ? "mm" : "inch";
    }

    private static Unit FindUnit(Part p, string preferred, string baseMeasure)
    {
        try
        {
            Unit u = (Unit)p.UnitCollection.FindObject(preferred);
            if (u != null) return u;
        }
        catch { }
        return p.UnitCollection.GetBase(baseMeasure);
    }

    // -------------------------------------------------------------------------
    // A. Session, Teamcenter & Part Lifecycle
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> CmdShutdownBridge()
    {
        UnloadLibrary("rpc_shutdown");
        return Ok(new Dictionary<string, object> { { "message", "C# NX bridge stopping cleanly." } });
    }

    private static Dictionary<string, object> CmdStatus()
    {
        var s = Session.GetSession();
        bool tc = IsTeamcenterManaged();
        var openParts = new List<Dictionary<string, object>>();
        foreach (BasePart bp in s.Parts)
        {
            var info = new Dictionary<string, object> {
                { "name", bp.Name },
                { "full_path", bp.FullPath },
                { "units", (bp.PartUnits == BasePart.Units.Millimeters) ? "mm" : "inch" }
            };
            openParts.Add(info);
        }
        return Ok(new Dictionary<string, object> {
            { "bridge_kind", "dotnet_dll" },
#if NET8_0_OR_GREATER
            { "dotnet_runtime", "net8.0-windows" },
#else
            { "dotnet_runtime", "net4x" },
#endif
            { "nx_version", s.GetEnvironmentVariableValue("UGII_FULL_VERSION") ?? "NX" },
            { "is_teamcenter_managed", tc },
            { "tcp_active", _tcpActive },
            { "bridge_port", _port },
            { "ipc_dir", _ipcDir },
            { "on_ui_thread", Thread.CurrentThread.ManagedThreadId == _uiThreadId },
            { "commands_executed", _commandsExecuted },
            { "uptime_sec", Math.Round((DateTime.UtcNow - _startedUtc).TotalSeconds, 1) },
            { "work_part", s.Parts.Work != null ? s.Parts.Work.FullPath : null },
            { "display_part", s.Parts.Display != null ? s.Parts.Display.FullPath : null },
            { "open_parts", openParts }
        });
    }

    private static Dictionary<string, object> CmdTcStatus()
    {
        var s = Session.GetSession();
        var uf = UFSession.GetUFSession();
        bool tc = IsTeamcenterManaged();
        var info = new Dictionary<string, object> {
            { "is_teamcenter_managed", tc },
            { "nx_version", s.GetEnvironmentVariableValue("UGII_FULL_VERSION") ?? "NX" }
        };

        Part p = s.Parts.Work;
        if (p != null)
        {
            info["work_part_name"] = p.Name;
            info["work_part_path"] = p.FullPath;
            info["is_read_only"] = p.IsReadOnly;

            var tcAttrs = new Dictionary<string, string>();
            string[] attrNames = new string[] { "DB_PART_NO", "DB_PART_REV", "DB_PART_NAME", "DB_PART_TYPE", "DB_SEED_PART_USED" };
            foreach (string attr in attrNames)
            {
                try
                {
                    if (p.HasUserAttribute(attr, NXObject.AttributeType.String, -1))
                        tcAttrs[attr] = p.GetUserAttributeAsString(attr, NXObject.AttributeType.String, -1);
                }
                catch { }
            }
            info["tc_attributes"] = tcAttrs;

            if (tc)
            {
                try
                {
                    string itemId, revId, ptype, pname;
                    uf.Ugmgr.DecodePartFileName(p.FullPath, out itemId, out revId, out ptype, out pname);
                    info["item_id"] = itemId;
                    info["revision"] = revId;
                    info["dataset_type"] = ptype;
                    info["dataset_name"] = pname;
                }
                catch { }
                try { info["has_pdm_part"] = (p.PDMPart != null); } catch { }
            }
        }
        return Ok(info);
    }

    private static Dictionary<string, object> CmdTcSearch(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        var uf = UFSession.GetUFSession();
        if (!IsTeamcenterManaged())
        {
            return Err(
                "NX is running in Native (unmanaged) mode, not Teamcenter Managed Mode.",
                null,
                "Use nx_open_part with a local .prt path, or launch NX via Teamcenter.");
        }

        string itemId = Str(prm, "item_id", "").Trim();
        if (string.IsNullOrEmpty(itemId))
        {
            var loaded = new List<Dictionary<string, object>>();
            foreach (BasePart bp in s.Parts)
            {
                var entry = new Dictionary<string, object> {
                    { "name", bp.Name },
                    { "full_path", bp.FullPath }
                };
                try
                {
                    string iid, rid, ptype, pname;
                    uf.Ugmgr.DecodePartFileName(bp.FullPath, out iid, out rid, out ptype, out pname);
                    entry["item_id"] = iid;
                    entry["revision"] = rid;
                    entry["dataset_type"] = ptype;
                }
                catch { }
                loaded.Add(entry);
            }
            return Ok(new Dictionary<string, object> {
                { "mode", "loaded_tc_parts" },
                { "count", loaded.Count },
                { "parts", loaded }
            });
        }

        Tag partTag;
        uf.Ugmgr.AskPartTag(itemId, out partTag);
        if (partTag == Tag.Null)
            return Err("Teamcenter Item ID not found: " + itemId);

        int revCount;
        Tag[] revTags;
        uf.Ugmgr.ListPartRevisions(partTag, out revCount, out revTags);
        var revisions = new List<Dictionary<string, object>>();
        for (int i = 0; i < revCount && revTags != null && i < revTags.Length; i++)
        {
            string revId;
            uf.Ugmgr.AskPartRevisionId(revTags[i], out revId);
            revisions.Add(new Dictionary<string, object> {
                { "revision", revId },
                { "spec", "@DB/" + itemId + "/" + revId }
            });
        }
        return Ok(new Dictionary<string, object> {
            { "item_id", itemId },
            { "revision_count", revisions.Count },
            { "revisions", revisions }
        });
    }

    private static Dictionary<string, object> CmdTcCreateItem(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        if (!IsTeamcenterManaged())
            return Err("NX is not in Teamcenter Managed Mode.", null, "Use nx_new_part(path=...) in Native mode.");

        var pdm = s.PdmSession;
        var fn = s.Parts.FileNew();
        var op = pdm.CreateCreateOperationBuilder(PartOperationBuilder.OperationType.Create);
        string unitStr = Str(prm, "units", "mm").ToLowerInvariant();
        try
        {
            fn.SetPartOperationCreateBuilder(op);
            op.SetOperationSubType(PartOperationCreateBuilder.OperationSubType.FromTemplate);
            op.SetModelType("master");
            op.SetItemType(Str(prm, "item_type", "Item"));
            op.DefaultDestinationFolder = Str(prm, "folder", ":Newstuff");

            string itemId = Str(prm, "item_id", "").Trim();
            string rev = Str(prm, "revision", "").Trim();
            string name = Str(prm, "name", "").Trim();
            if (!string.IsNullOrEmpty(itemId) || !string.IsNullOrEmpty(rev) || !string.IsNullOrEmpty(name))
            {
                try
                {
                    LogicalObject[] objs;
                    op.CreateLogicalObjects(out objs);
                    if (objs != null)
                    {
                        foreach (LogicalObject lo in objs)
                        {
                            if (!string.IsNullOrEmpty(itemId))
                                lo.SetUserAttribute("DB_PART_NO", -1, itemId, Update.Option.Later);
                            if (!string.IsNullOrEmpty(rev))
                                lo.SetUserAttribute("DB_PART_REV", -1, rev, Update.Option.Later);
                            if (!string.IsNullOrEmpty(name))
                                lo.SetUserAttribute("DB_PART_NAME", -1, name, Update.Option.Later);
                        }
                    }
                }
                catch { }
            }

            string tmpl = Str(prm, "template", "").Trim();
            fn.ApplicationName = Str(prm, "application", "ModelTemplate");
            fn.Units = (unitStr == "in" || unitStr == "inch" || unitStr == "inches")
                ? Part.Units.Inches : Part.Units.Millimeters;
            if (!string.IsNullOrEmpty(tmpl))
            {
                fn.UseBlankTemplate = false;
                fn.TemplateFileName = tmpl;
            }
            else
            {
                fn.UseBlankTemplate = true;
                fn.TemplateFileName = "Blank";
            }
            fn.MakeDisplayedPart = true;
            fn.Commit();
        }
        finally
        {
            fn.Destroy();
            op.Destroy();
        }

        Part p = s.Parts.Work;
        try { s.ApplicationSwitchImmediate("UG_APP_MODELING"); } catch { }
        return Ok(new Dictionary<string, object> {
            { "name", p != null ? p.Name : null },
            { "full_path", p != null ? p.FullPath : null },
            { "units", p != null ? UnitsName(p) : unitStr },
            { "teamcenter_managed", true }
        });
    }

    private static Dictionary<string, object> CmdNewPart(Dictionary<string, object> prm)
    {
        if (IsTeamcenterManaged())
            return CmdTcCreateItem(prm);

        var s = Session.GetSession();
        string path = Str(prm, "path", "");
        if (string.IsNullOrEmpty(path))
            throw new ArgumentException("Parameter 'path' is required in Native mode (e.g. C:\\path\\to\\part.prt).");
        if (!path.EndsWith(".prt", StringComparison.OrdinalIgnoreCase))
            path += ".prt";

        string dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
            Directory.CreateDirectory(dir);

        bool overwrite = Bool(prm, "overwrite", true);
        if (File.Exists(path))
        {
            foreach (BasePart bp in s.Parts)
            {
                if (string.Equals(bp.FullPath, path, StringComparison.OrdinalIgnoreCase))
                {
                    bp.Close(BasePart.CloseWholeTree.True, BasePart.CloseModified.CloseModified, null);
                    break;
                }
            }
            if (overwrite) File.Delete(path);
            else throw new IOException("Part file already exists and overwrite=false: " + path);
        }

        string unitStr = Str(prm, "units", "mm").ToLowerInvariant();
        Part.Units units = (unitStr == "in" || unitStr == "inch" || unitStr == "inches")
            ? Part.Units.Inches : Part.Units.Millimeters;

        Part p = s.Parts.NewDisplay(path, units);
        try { s.ApplicationSwitchImmediate("UG_APP_MODELING"); } catch { }
        try
        {
            p.ModelingViews.WorkView.Orient(NXOpen.View.Canned.Isometric, NXOpen.View.ScaleAdjustment.Fit);
            p.ModelingViews.WorkView.RenderingStyle = NXOpen.View.RenderingStyleType.ShadedWithEdges;
        }
        catch { }

        return Ok(new Dictionary<string, object> {
            { "name", p.Name },
            { "full_path", p.FullPath },
            { "units", UnitsName(p) }
        });
    }

    private static Dictionary<string, object> CmdOpenPart(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        string path = Str(prm, "path", "").Trim();
        if (string.IsNullOrEmpty(path))
        {
            string itemId = Str(prm, "item_id", "").Trim();
            if (!string.IsNullOrEmpty(itemId))
                path = "@DB/" + itemId + "/" + Str(prm, "revision", "A");
        }
        if (string.IsNullOrEmpty(path))
            throw new ArgumentException("Specify 'path' (local .prt or @DB/ItemID/Rev) or 'item_id'.");
        if (!path.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase) && !File.Exists(path))
            throw new FileNotFoundException("Part file not found: " + path);

        PartLoadStatus ls;
        BasePart bp = s.Parts.OpenBaseDisplay(path, out ls);
        int unloaded = ls != null ? ls.NumberUnloadedParts : 0;
        if (ls != null) ls.Dispose();
        if (bp == null)
            throw new InvalidOperationException("NX failed to open part: " + path);

        Part p = bp as Part;
        try { s.ApplicationSwitchImmediate("UG_APP_MODELING"); } catch { }
        if (Bool(prm, "fit_view", true)) FitViewSafe(p);

        return Ok(new Dictionary<string, object> {
            { "name", bp.Name },
            { "full_path", bp.FullPath },
            { "units", (bp.PartUnits == BasePart.Units.Millimeters) ? "mm" : "inch" },
            { "bodies", p != null ? GetAllBodies(p).Length : 0 },
            { "features", p != null ? p.Features.ToArray().Length : 0 },
            { "unloaded_components", unloaded },
            { "is_teamcenter_managed", IsTeamcenterManaged() }
        });
    }

    private static Dictionary<string, object> CmdSavePart(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        string saveAs = Str(prm, "save_as", "").Trim();

        if (IsTeamcenterManaged() && string.IsNullOrEmpty(saveAs))
        {
            try
            {
                var pdm = s.PdmSession;
                var saveType = SmartSaveBuilder.SaveType.SaveWorkPartOnly;
                MethodInfo mCtx = pdm.GetType().GetMethod("CreateSmartSaveContext");
                MethodInfo mWithCtx = pdm.GetType().GetMethod("CreateSmartSaveBuilderWithContext");
                if (mCtx != null && mWithCtx != null)
                {
                    object ctx = mCtx.Invoke(pdm, new object[] { saveType });
                    SmartSaveBuilder sb = (SmartSaveBuilder)mWithCtx.Invoke(pdm, new object[] { ctx });
                    try { sb.Commit(); }
                    finally
                    {
                        sb.Destroy();
                        var disp = ctx as IDisposable;
                        if (disp != null) disp.Dispose();
                    }
                }
                else
                {
                    SmartSaveBuilder sb = pdm.CreateSmartSaveBuilder(saveType);
                    try { sb.Commit(); }
                    finally { sb.Destroy(); }
                }
                return Ok(new Dictionary<string, object> {
                    { "full_path", p.FullPath },
                    { "saved_via", "teamcenter_smart_save" }
                });
            }
            catch (Exception ex)
            {
                return Err(
                    "Teamcenter SmartSave failed: " + ex.Message,
                    ex.GetType().Name,
                    "Check whether this item is Checked Out and Writable (not Released/Locked) in Teamcenter.");
            }
        }

        PartSaveStatus st;
        if (!string.IsNullOrEmpty(saveAs))
        {
            if (!saveAs.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase) && !saveAs.EndsWith(".prt", StringComparison.OrdinalIgnoreCase))
                saveAs += ".prt";
            if (!saveAs.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase))
            {
                string dir = Path.GetDirectoryName(saveAs);
                if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                    Directory.CreateDirectory(dir);
            }
            st = p.SaveAs(saveAs);
        }
        else
        {
            st = p.Save(BasePart.SaveComponents.True, BasePart.CloseAfterSave.False);
        }
        int errs = st != null ? st.NumberUnsavedParts : 0;
        if (st != null) st.Dispose();

        long size = File.Exists(p.FullPath) ? new FileInfo(p.FullPath).Length : 0;
        return Ok(new Dictionary<string, object> {
            { "full_path", p.FullPath },
            { "size_bytes", size },
            { "unsaved_parts", errs }
        });
    }

    private static Dictionary<string, object> CmdClosePart(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        bool saveFirst = Bool(prm, "save", false);
        bool closeAll = Bool(prm, "all", false);

        if (closeAll)
        {
            if (saveFirst)
            {
                bool anyMod;
                PartSaveStatus st;
                s.Parts.SaveAll(out anyMod, out st);
                if (st != null) st.Dispose();
            }
            s.Parts.CloseAll(BasePart.CloseModified.CloseModified, null);
            return Ok(new Dictionary<string, object> { { "closed", "all" } });
        }

        Part p = RequireWorkPart();
        string closedPath = p.FullPath;
        if (saveFirst)
        {
            PartSaveStatus st = p.Save(BasePart.SaveComponents.True, BasePart.CloseAfterSave.False);
            if (st != null) st.Dispose();
        }
        p.Close(BasePart.CloseWholeTree.True, BasePart.CloseModified.CloseModified, null);
        return Ok(new Dictionary<string, object> { { "closed", closedPath } });
    }

    // -------------------------------------------------------------------------
    // B. Inspection, Measurement & Viewport
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> CmdInspectPart(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        int maxItems = Int(prm, "max_items", 60);

        // Bodies
        var bodiesList = new List<Dictionary<string, object>>();
        Body[] bodies = GetAllBodies(p);
        for (int i = 0; i < bodies.Length; i++)
        {
            Body b = bodies[i];
            bodiesList.Add(new Dictionary<string, object> {
                { "index", i },
                { "name", string.IsNullOrEmpty(b.Name) ? ("Body_" + i) : b.Name },
                { "is_solid", b.IsSolidBody },
                { "faces", b.GetFaces().Length },
                { "edges", b.GetEdges().Length },
                { "bbox", GetBBox(b.Tag) }
            });
        }

        // Features
        var featList = new List<Dictionary<string, object>>();
        Feature[] feats = p.Features.ToArray();
        for (int i = 0; i < Math.Min(feats.Length, maxItems); i++)
        {
            Feature f = feats[i];
            featList.Add(new Dictionary<string, object> {
                { "index", i },
                { "name", f.GetFeatureName() },
                { "type", f.FeatureType },
                { "suppressed", f.Suppressed }
            });
        }

        // Sketches
        var sketchList = new List<string>();
        foreach (Sketch sk in p.Sketches) sketchList.Add(sk.Name);

        // Expressions (compact)
        var exprList = new List<Dictionary<string, object>>();
        int ec = 0;
        foreach (Expression e in p.Expressions)
        {
            if (ec >= maxItems) break;
            var ed = new Dictionary<string, object> {
                { "name", e.Name },
                { "rhs", e.RightHandSide }
            };
            try { ed["value"] = Math.Round(e.Value, 6); } catch { }
            exprList.Add(ed);
            ec++;
        }

        // Assembly components
        var compList = new List<Dictionary<string, object>>();
        if (p.ComponentAssembly != null && p.ComponentAssembly.RootComponent != null)
        {
            foreach (Component c in p.ComponentAssembly.RootComponent.GetChildren())
            {
                Point3d pos;
                Matrix3x3 orient;
                c.GetPosition(out pos, out orient);
                compList.Add(new Dictionary<string, object> {
                    { "name", c.Name },
                    { "display_name", c.DisplayName },
                    { "suppressed", c.IsSuppressed },
                    { "position", new double[] { Math.Round(pos.X, 3), Math.Round(pos.Y, 3), Math.Round(pos.Z, 3) } }
                });
            }
        }

        return Ok(new Dictionary<string, object> {
            { "name", p.Name },
            { "full_path", p.FullPath },
            { "units", UnitsName(p) },
            { "is_teamcenter_managed", IsTeamcenterManaged() },
            { "body_count", bodies.Length },
            { "bodies", bodiesList },
            { "feature_count", feats.Length },
            { "features", featList },
            { "sketches", sketchList },
            { "expression_count", p.Expressions.ToArray().Length },
            { "expressions", exprList },
            { "components", compList }
        });
    }

    private static Dictionary<string, object> CmdMassProperties(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        Body[] targetBodies;
        if (prm.ContainsKey("body_index") && prm["body_index"] != null)
            targetBodies = new Body[] { GetBodyByIndex(p, Int(prm, "body_index", 0)) };
        else
            targetBodies = GetSolidBodies(p);

        if (targetBodies.Length == 0)
            throw new InvalidOperationException("No solid bodies available for mass property calculation.");

        bool isMm = (p.PartUnits == BasePart.Units.Millimeters);
        Unit[] units = new Unit[] {
            FindUnit(p, isMm ? "SquareMilliMeter" : "SquareInch", "Area"),
            FindUnit(p, isMm ? "CubicMilliMeter" : "CubicInch", "Volume"),
            FindUnit(p, "Kilogram", "Mass"),
            FindUnit(p, isMm ? "MilliMeter" : "Inch", "Length")
        };

        var mb = p.MeasureManager.NewMassProperties(units, 0.99, targetBodies);
        double vol = mb.Volume;
        double area = mb.Area;
        Point3d cg = mb.Centroid;
        double rog = mb.RadiusOfGyration;
        double nxMass = mb.Mass;
        mb.Dispose();

        // Compute mass with custom density (kg/m^3) if provided
        double densityKgM3 = Dbl(prm, "density_kg_m3", 0.0);
        double massKg = nxMass;
        if (densityKgM3 > 0)
        {
            double volM3 = isMm ? (vol * 1e-9) : (vol * 1.6387064e-5);
            massKg = volM3 * densityKgM3;
        }

        // Combined bounding box
        double[] bbox = new double[] { double.MaxValue, double.MaxValue, double.MaxValue, double.MinValue, double.MinValue, double.MinValue };
        foreach (Body b in targetBodies)
        {
            double[] bb = GetBBox(b.Tag);
            bbox[0] = Math.Min(bbox[0], bb[0]); bbox[1] = Math.Min(bbox[1], bb[1]); bbox[2] = Math.Min(bbox[2], bb[2]);
            bbox[3] = Math.Max(bbox[3], bb[3]); bbox[4] = Math.Max(bbox[4], bb[4]); bbox[5] = Math.Max(bbox[5], bb[5]);
        }

        return Ok(new Dictionary<string, object> {
            { "body_count", targetBodies.Length },
            { "units", isMm ? "mm" : "inch" },
            { "volume", Math.Round(vol, 4) },
            { "volume_unit", isMm ? "mm^3" : "in^3" },
            { "surface_area", Math.Round(area, 4) },
            { "area_unit", isMm ? "mm^2" : "in^2" },
            { "mass_kg", Math.Round(massKg, 6) },
            { "density_kg_m3", densityKgM3 > 0 ? densityKgM3 : (object)"nx_default" },
            { "centroid", new double[] { Math.Round(cg.X, 4), Math.Round(cg.Y, 4), Math.Round(cg.Z, 4) } },
            { "bbox", bbox },
            { "extents", new double[] { Math.Round(bbox[3] - bbox[0], 4), Math.Round(bbox[4] - bbox[1], 4), Math.Round(bbox[5] - bbox[2], 4) } },
            { "radius_of_gyration", Math.Round(rog, 4) }
        });
    }

    private static string FaceTypeName(int ufType)
    {
        switch (ufType)
        {
            case 16: return "cylindrical";
            case 17: return "conical";
            case 18: return "spherical";
            case 19: return "toroidal";
            case 20: return "extruded";
            case 21: return "revolved";
            case 22: return "planar";
            case 23: return "blend";
            case 43: return "b_surface";
            default: return "other_" + ufType;
        }
    }

    private static string EdgeTypeName(int ufType)
    {
        switch (ufType)
        {
            case 3001: return "linear";
            case 3002: return "circular";
            case 3003: return "elliptical";
            case 3004: return "intersection";
            case 3005: return "spline";
            case 3006: return "sp_curve";
            default:   return "other_" + ufType;
        }
    }

    private static Dictionary<string, object> CmdInspectTopology(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        var uf = UFSession.GetUFSession();
        int bodyIdx = Int(prm, "body_index", 0);
        bool includeFaces = Bool(prm, "include_faces", true);
        bool includeEdges = Bool(prm, "include_edges", true);
        int limit = Int(prm, "limit", 80);

        Body b = GetBodyByIndex(p, bodyIdx);
        var res = new Dictionary<string, object> {
            { "body_index", bodyIdx },
            { "bbox", GetBBox(b.Tag) }
        };

        if (includeFaces)
        {
            Face[] faces = b.GetFaces();
            var fList = new List<Dictionary<string, object>>();
            for (int i = 0; i < Math.Min(faces.Length, limit); i++)
            {
                int ftype, normDir;
                double[] pt = new double[3], dir = new double[3], box = new double[6];
                double rad, radData;
                uf.Modl.AskFaceData(faces[i].Tag, out ftype, pt, dir, box, out rad, out radData, out normDir);
                fList.Add(new Dictionary<string, object> {
                    { "index", i },
                    { "type", FaceTypeName(ftype) },
                    { "point", new double[] { Math.Round(pt[0], 3), Math.Round(pt[1], 3), Math.Round(pt[2], 3) } },
                    { "normal", new double[] { Math.Round(dir[0], 4), Math.Round(dir[1], 4), Math.Round(dir[2], 4) } },
                    { "radius", Math.Round(rad, 4) },
                    { "bbox", new double[] { Math.Round(box[0], 2), Math.Round(box[1], 2), Math.Round(box[2], 2), Math.Round(box[3], 2), Math.Round(box[4], 2), Math.Round(box[5], 2) } }
                });
            }
            res["face_count"] = faces.Length;
            res["faces"] = fList;
        }

        if (includeEdges)
        {
            Edge[] edges = b.GetEdges();
            var eList = new List<Dictionary<string, object>>();
            for (int i = 0; i < Math.Min(edges.Length, limit); i++)
            {
                int etype;
                uf.Modl.AskEdgeType(edges[i].Tag, out etype);
                Point3d v1, v2;
                edges[i].GetVertices(out v1, out v2);
                double len = edges[i].GetLength();
                eList.Add(new Dictionary<string, object> {
                    { "index", i },
                    { "type", EdgeTypeName(etype) },
                    { "length", Math.Round(len, 4) },
                    { "start", new double[] { Math.Round(v1.X, 3), Math.Round(v1.Y, 3), Math.Round(v1.Z, 3) } },
                    { "end", new double[] { Math.Round(v2.X, 3), Math.Round(v2.Y, 3), Math.Round(v2.Z, 3) } }
                });
            }
            res["edge_count"] = edges.Length;
            res["edges"] = eList;
        }

        return Ok(res);
    }

    private static Dictionary<string, object> CmdViewControl(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        var view = p.ModelingViews.WorkView;
        var res = new Dictionary<string, object>();

        string orient = Str(prm, "orient", "").ToLowerInvariant();
        if (!string.IsNullOrEmpty(orient))
        {
            NXOpen.View.Canned canned = NXOpen.View.Canned.Isometric;
            switch (orient)
            {
                case "top":       canned = NXOpen.View.Canned.Top; break;
                case "bottom":    canned = NXOpen.View.Canned.Bottom; break;
                case "front":     canned = NXOpen.View.Canned.Front; break;
                case "back":      canned = NXOpen.View.Canned.Back; break;
                case "left":      canned = NXOpen.View.Canned.Left; break;
                case "right":     canned = NXOpen.View.Canned.Right; break;
                case "trimetric": canned = NXOpen.View.Canned.Trimetric; break;
                default:          canned = NXOpen.View.Canned.Isometric; break;
            }
            view.Orient(canned, NXOpen.View.ScaleAdjustment.Fit);
            res["oriented"] = orient;
        }

        string style = Str(prm, "style", "").ToLowerInvariant();
        if (!string.IsNullOrEmpty(style))
        {
            switch (style)
            {
                case "shaded":        view.RenderingStyle = NXOpen.View.RenderingStyleType.Shaded; break;
                case "shaded_edges":
                case "shaded_with_edges": view.RenderingStyle = NXOpen.View.RenderingStyleType.ShadedWithEdges; break;
                case "wireframe":     view.RenderingStyle = NXOpen.View.RenderingStyleType.StaticWireframe; break;
                case "hidden_edges":  view.RenderingStyle = NXOpen.View.RenderingStyleType.WireframeWithHiddenEdges; break;
                case "studio":        view.RenderingStyle = NXOpen.View.RenderingStyleType.Studio; break;
            }
            res["style"] = style;
        }

        if (Bool(prm, "fit", true))
        {
            view.Fit();
            res["fitted"] = true;
        }
        UFSession.GetUFSession().Disp.Refresh();

        string screenshotPath = Str(prm, "screenshot_path", "");
        if (!string.IsNullOrEmpty(screenshotPath))
        {
            string dir = Path.GetDirectoryName(screenshotPath);
            if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                Directory.CreateDirectory(dir);
            UFDisp.ImageFormat fmt = screenshotPath.EndsWith(".jpg", StringComparison.OrdinalIgnoreCase) ||
                                     screenshotPath.EndsWith(".jpeg", StringComparison.OrdinalIgnoreCase)
                ? UFDisp.ImageFormat.Jpeg : UFDisp.ImageFormat.Png;
            UFDisp.BackgroundColor bg = Str(prm, "background", "original").ToLowerInvariant() == "white"
                ? UFDisp.BackgroundColor.White : UFDisp.BackgroundColor.Original;

            // Note: UFDisp.CreateImage appends extension if omitted; remove extension when passing
            string ext = Path.GetExtension(screenshotPath);
            string basePath = string.IsNullOrEmpty(ext) ? screenshotPath : screenshotPath.Substring(0, screenshotPath.Length - ext.Length);
            UFSession.GetUFSession().Disp.CreateImage(basePath, fmt, bg);

            string actualPath = basePath + (fmt == UFDisp.ImageFormat.Jpeg ? ".jpg" : ".png");
            res["screenshot"] = actualPath;
            res["screenshot_exists"] = File.Exists(actualPath);
            if (File.Exists(actualPath)) res["screenshot_bytes"] = new FileInfo(actualPath).Length;
        }

        return Ok(res);
    }

    private static Dictionary<string, object> CmdUndo(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        int steps = Math.Max(1, Int(prm, "steps", 1));
        bool marksRecycled, undoUnavailable;
        s.UndoLastNVisibleMarks(steps, out marksRecycled, out undoUnavailable);
        if (s.Parts.Work != null) FitViewSafe(s.Parts.Work);
        return Ok(new Dictionary<string, object> {
            { "undone_steps", steps },
            { "undo_unavailable", undoUnavailable }
        });
    }

    // -------------------------------------------------------------------------
    // C. Expressions & Feature Management
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> CmdListExpressions(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        string prefix = Str(prm, "prefix", "");
        var list = new List<Dictionary<string, object>>();
        foreach (Expression e in p.Expressions)
        {
            if (!string.IsNullOrEmpty(prefix) && !e.Name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                continue;
            var item = new Dictionary<string, object> {
                { "name", e.Name },
                { "rhs", e.RightHandSide },
                { "type", e.Type }
            };
            try { item["value"] = Math.Round(e.Value, 6); } catch { }
            try { if (e.Units != null) item["units"] = e.Units.Abbreviation; } catch { }
            list.Add(item);
        }
        return Ok(new Dictionary<string, object> {
            { "count", list.Count },
            { "expressions", list }
        });
    }

    private static Dictionary<string, object> CmdSetExpression(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Set Expression");

        var updates = new Dictionary<string, string>();
        if (prm.ContainsKey("expressions") && prm["expressions"] is Dictionary<string, object>)
        {
            foreach (var kv in (Dictionary<string, object>)prm["expressions"])
                updates[kv.Key] = Convert.ToString(kv.Value, System.Globalization.CultureInfo.InvariantCulture);
        }
        string singleName = Str(prm, "name", "");
        if (!string.IsNullOrEmpty(singleName))
            updates[singleName] = ExprStr(prm, "value", "0");

        if (updates.Count == 0)
            throw new ArgumentException("Provide 'name'+'value' or 'expressions' dictionary.");

        string unitName = Str(prm, "unit", "");
        Unit unitObj = null;
        if (!string.IsNullOrEmpty(unitName))
            unitObj = (Unit)p.UnitCollection.FindObject(unitName);

        var results = new List<Dictionary<string, object>>();
        foreach (var kv in updates)
        {
            Expression exp = null;
            try { exp = p.Expressions.FindObject(kv.Key); } catch { exp = null; }

            if (exp != null)
            {
                p.Expressions.EditWithUnits(exp, unitObj ?? exp.Units, kv.Value);
            }
            else
            {
                string eq = kv.Key + "=" + kv.Value;
                exp = (unitObj != null)
                    ? p.Expressions.CreateWithUnits(eq, unitObj)
                    : p.Expressions.CreateExpression("Number", eq);
            }
            var r = new Dictionary<string, object> { { "name", exp.Name }, { "rhs", exp.RightHandSide } };
            results.Add(r);
        }

        int nErrs = s.UpdateManager.DoUpdate(mark);
        // Read evaluated values after update
        foreach (var r in results)
        {
            try
            {
                Expression e = p.Expressions.FindObject((string)r["name"]);
                r["value"] = Math.Round(e.Value, 6);
            }
            catch { }
        }
        FitViewSafe(p);

        return Ok(new Dictionary<string, object> {
            { "updated", results },
            { "update_errors", nErrs }
        });
    }

    private static Dictionary<string, object> CmdManageFeature(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        string op = Str(prm, "operation", "").ToLowerInvariant();
        string name = Str(prm, "feature_name", "");
        int idx = Int(prm, "feature_index", -1);

        Feature target = null;
        Feature[] feats = p.Features.ToArray();
        if (!string.IsNullOrEmpty(name))
        {
            foreach (Feature f in feats)
            {
                if (string.Equals(f.GetFeatureName(), name, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(f.Name, name, StringComparison.OrdinalIgnoreCase))
                {
                    target = f;
                    break;
                }
            }
        }
        else if (idx >= 0 && idx < feats.Length)
        {
            target = feats[idx];
        }

        if (target == null)
            throw new ArgumentException("Feature not found. Specify valid 'feature_name' or 'feature_index'.");

        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Manage Feature: " + op);
        string fname = target.GetFeatureName();

        switch (op)
        {
            case "suppress":
                target.Suppress();
                break;
            case "unsuppress":
                target.Unsuppress();
                break;
            case "delete":
                s.UpdateManager.ClearErrorList();
                s.UpdateManager.AddToDeleteList(target);
                break;
            case "rename":
                string newName = Str(prm, "new_name", "");
                if (string.IsNullOrEmpty(newName)) throw new ArgumentException("'new_name' required for rename.");
                target.SetName(newName);
                break;
            default:
                throw new ArgumentException("Unsupported operation: " + op + " (use suppress, unsuppress, delete, rename).");
        }

        int nErrs = s.UpdateManager.DoUpdate(mark);
        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "feature", fname },
            { "operation", op },
            { "update_errors", nErrs }
        });
    }

    // -------------------------------------------------------------------------
    // D. Solid Primitives & Booleans
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> CmdCreateBlock(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Block");

        double[] o = Vec3(prm, "origin", 0, 0, 0);
        string len = ExprStr(prm, "length", "50");
        string wid = ExprStr(prm, "width", "50");
        string hgt = ExprStr(prm, "height", "50");
        var btype = ParseBoolOp(Str(prm, "boolean", "create"));

        var bb = p.Features.CreateBlockFeatureBuilder(null);
        try
        {
            bb.Type = BlockFeatureBuilder.Types.OriginAndEdgeLengths;
            bb.SetOriginAndLengths(new Point3d(o[0], o[1], o[2]), len, wid, hgt);
            bb.BooleanOption.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
            {
                Body[] targets = ResolveTargetBodies(p, prm, btype);
                bb.BooleanOption.SetTargetBodies(targets);
                bb.SetBooleanOperationAndTarget(ParseFeatBoolOp(Str(prm, "boolean", "create")), targets[0]);
            }
            Feature f = bb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { bb.Destroy(); }
    }

    private static Dictionary<string, object> CmdCreateCylinder(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Cylinder");

        double[] o = Vec3(prm, "origin", 0, 0, 0);
        double[] ax = Vec3(prm, "axis", 0, 0, 1);
        string dia = ExprStr(prm, "diameter", "30");
        string hgt = ExprStr(prm, "height", "50");
        var btype = ParseBoolOp(Str(prm, "boolean", "create"));

        var cb = p.Features.CreateCylinderBuilder(null);
        try
        {
            cb.Type = CylinderBuilder.Types.AxisDiameterAndHeight;
            cb.BooleanOption.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
                cb.BooleanOption.SetTargetBodies(ResolveTargetBodies(p, prm, btype));
            cb.Origin = new Point3d(o[0], o[1], o[2]);
            cb.Direction = Normalize(ax[0], ax[1], ax[2]);
            cb.Diameter.RightHandSide = dia;
            cb.Height.RightHandSide = hgt;
            Feature f = cb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { cb.Destroy(); }
    }

    private static Dictionary<string, object> CmdCreateCone(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Cone");

        double[] o = Vec3(prm, "origin", 0, 0, 0);
        double[] ax = Vec3(prm, "axis", 0, 0, 1);
        string baseDia = ExprStr(prm, "base_diameter", "40");
        string topDia = ExprStr(prm, "top_diameter", "0");
        string hgt = ExprStr(prm, "height", "50");
        var btype = ParseBoolOp(Str(prm, "boolean", "create"));

        var cb = p.Features.CreateConeBuilder(null);
        try
        {
            cb.Type = ConeBuilder.Types.DiametersAndHeight;
            cb.BooleanOption.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
                cb.BooleanOption.SetTargetBodies(ResolveTargetBodies(p, prm, btype));
            Point pt = p.Points.CreatePoint(new Point3d(o[0], o[1], o[2]));
            Direction dir = p.Directions.CreateDirection(new Point3d(o[0], o[1], o[2]), Normalize(ax[0], ax[1], ax[2]), SmartObject.UpdateOption.WithinModeling);
            cb.Axis = p.Axes.CreateAxis(pt, dir, SmartObject.UpdateOption.WithinModeling);
            cb.BaseDiameter.RightHandSide = baseDia;
            cb.TopDiameter.RightHandSide = topDia;
            cb.Height.RightHandSide = hgt;
            Feature f = cb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { cb.Destroy(); }
    }

    private static Dictionary<string, object> CmdCreateSphere(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Sphere");

        double[] c = Vec3(prm, "center", 0, 0, 0);
        string dia = ExprStr(prm, "diameter", "40");
        var btype = ParseBoolOp(Str(prm, "boolean", "create"));

        var sb = p.Features.CreateSphereBuilder(null);
        try
        {
            sb.Type = SphereBuilder.Types.CenterPointAndDiameter;
            sb.BooleanOption.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
                sb.BooleanOption.SetTargetBodies(ResolveTargetBodies(p, prm, btype));
            sb.CenterPoint = p.Points.CreatePoint(new Point3d(c[0], c[1], c[2]));
            sb.Diameter.RightHandSide = dia;
            Feature f = sb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { sb.Destroy(); }
    }

    private static Dictionary<string, object> CmdBoolean(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Boolean");

        string op = Str(prm, "operation", "unite").ToLowerInvariant();
        int targetIdx = Int(prm, "target_body_index", 0);
        var toolIndices = IntList(prm, "tool_body_indices");
        if (toolIndices.Count == 0 && prm.ContainsKey("tool_body_index"))
            toolIndices.Add(Int(prm, "tool_body_index", 1));
        if (toolIndices.Count == 0)
            throw new ArgumentException("Specify 'tool_body_indices' (e.g. [1]).");

        Body target = GetBodyByIndex(p, targetIdx);
        var tools = new List<Body>();
        foreach (int ti in toolIndices) tools.Add(GetBodyByIndex(p, ti));

        var bb = p.Features.CreateBooleanBuilderUsingCollector(null);
        try
        {
            bb.Operation = ParseFeatBoolOp(op);
            bb.CopyTargets = Bool(prm, "keep_target", false);
            bb.CopyTools = Bool(prm, "keep_tool", false);
            bb.Tolerance = 0.01;
            bb.Target = target;
            ScCollector toolColl = p.ScCollectors.CreateCollector();
            BodyDumbRule rule = p.ScRuleFactory.CreateRuleBodyDumb(tools.ToArray(), true);
            toolColl.ReplaceRules(new SelectionIntentRule[] { rule }, false);
            bb.ToolBodyCollector = toolColl;
            Feature f = bb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "operation", op },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { bb.Destroy(); }
    }

    // -------------------------------------------------------------------------
    // E. 2D Sketching & Sketch-Based 3D Features (Extrude / Revolve)
    // -------------------------------------------------------------------------
    private static void GetSketchFrame(Dictionary<string, object> prm, out Point3d origin, out Vector3d xAxis, out Vector3d yAxis, out Vector3d normal)
    {
        string plane = Str(prm, "plane", "XY").ToUpperInvariant();
        double offset = Dbl(prm, "offset", 0.0);

        if (prm.ContainsKey("normal") && prm["normal"] != null)
        {
            double[] o = Vec3(prm, "origin", 0, 0, 0);
            double[] n = Vec3(prm, "normal", 0, 0, 1);
            normal = Normalize(n[0], n[1], n[2]);
            if (prm.ContainsKey("x_axis") && prm["x_axis"] != null)
            {
                double[] xa = Vec3(prm, "x_axis", 1, 0, 0);
                xAxis = Normalize(xa[0], xa[1], xa[2]);
            }
            else
            {
                Vector3d refV = (Math.Abs(normal.Z) < 0.9) ? new Vector3d(0, 0, 1) : new Vector3d(1, 0, 0);
                xAxis = Normalize(
                    refV.Y * normal.Z - refV.Z * normal.Y,
                    refV.Z * normal.X - refV.X * normal.Z,
                    refV.X * normal.Y - refV.Y * normal.X);
            }
            yAxis = Normalize(
                normal.Y * xAxis.Z - normal.Z * xAxis.Y,
                normal.Z * xAxis.X - normal.X * xAxis.Z,
                normal.X * xAxis.Y - normal.Y * xAxis.X);
            origin = new Point3d(o[0] + normal.X * offset, o[1] + normal.Y * offset, o[2] + normal.Z * offset);
            return;
        }

        double[] baseO = Vec3(prm, "origin", 0, 0, 0);
        if (plane == "XZ" || plane == "ZX")
        {
            xAxis = new Vector3d(1, 0, 0);
            yAxis = new Vector3d(0, 0, 1);
            normal = new Vector3d(0, -1, 0);
            origin = new Point3d(baseO[0], baseO[1] + offset, baseO[2]);
        }
        else if (plane == "YZ" || plane == "ZY")
        {
            xAxis = new Vector3d(0, 1, 0);
            yAxis = new Vector3d(0, 0, 1);
            normal = new Vector3d(1, 0, 0);
            origin = new Point3d(baseO[0] + offset, baseO[1], baseO[2]);
        }
        else // XY default
        {
            xAxis = new Vector3d(1, 0, 0);
            yAxis = new Vector3d(0, 1, 0);
            normal = new Vector3d(0, 0, 1);
            origin = new Point3d(baseO[0], baseO[1], baseO[2] + offset);
        }
    }

    private static Point3d SketchToWorld(double u, double v, Point3d origin, Vector3d xAxis, Vector3d yAxis)
    {
        return new Point3d(
            origin.X + u * xAxis.X + v * yAxis.X,
            origin.Y + u * xAxis.Y + v * yAxis.Y,
            origin.Z + u * xAxis.Z + v * yAxis.Z);
    }

    private static Dictionary<string, object> CmdCreateSketch(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Sketch");

        Point3d origin;
        Vector3d xAxis, yAxis, normal;
        GetSketchFrame(prm, out origin, out xAxis, out yAxis, out normal);

        var skBuilder = p.Sketches.CreateSketchInPlaceBuilder2(null);
        Sketch sketch = null;
        try
        {
            Plane pln = p.Planes.CreatePlane(origin, normal, SmartObject.UpdateOption.WithinModeling);
            skBuilder.PlaneReference = pln;
            skBuilder.AxisReference = p.Directions.CreateDirection(origin, xAxis, SmartObject.UpdateOption.WithinModeling);
            skBuilder.SketchOrigin = p.Points.CreatePoint(origin);
            skBuilder.PlaneOption = Sketch.PlaneOption.Inferred;
            sketch = (Sketch)skBuilder.Commit();
        }
        finally { skBuilder.Destroy(); }

        string skName = Str(prm, "name", "");
        if (!string.IsNullOrEmpty(skName))
        {
            try { sketch.SetName(skName); } catch { }
        }

        sketch.Activate(Sketch.ViewReorient.False);
        int geomCount = 0;
        try
        {
            if (prm.ContainsKey("entities") && prm["entities"] is IEnumerable)
            {
                foreach (var obj in (IEnumerable)prm["entities"])
                {
                    var ent = obj as Dictionary<string, object>;
                    if (ent == null) continue;
                    string kind = Str(ent, "type", "").ToLowerInvariant();

                    if (kind == "line")
                    {
                        Point3d p1 = SketchToWorld(Dbl(ent, "x1", 0), Dbl(ent, "y1", 0), origin, xAxis, yAxis);
                        Point3d p2 = SketchToWorld(Dbl(ent, "x2", 10), Dbl(ent, "y2", 0), origin, xAxis, yAxis);
                        Line l = p.Curves.CreateLine(p1, p2);
                        sketch.AddGeometry(l, Sketch.InferConstraintsOption.InferNoConstraints);
                        geomCount++;
                    }
                    else if (kind == "rectangle" || kind == "rect")
                    {
                        double x = Dbl(ent, "x", 0), y = Dbl(ent, "y", 0);
                        double w = Dbl(ent, "width", 50), h = Dbl(ent, "height", 50);
                        if (Bool(ent, "centered", false)) { x -= w / 2.0; y -= h / 2.0; }
                        Point3d[] pts = new Point3d[] {
                            SketchToWorld(x, y, origin, xAxis, yAxis),
                            SketchToWorld(x + w, y, origin, xAxis, yAxis),
                            SketchToWorld(x + w, y + h, origin, xAxis, yAxis),
                            SketchToWorld(x, y + h, origin, xAxis, yAxis)
                        };
                        for (int i = 0; i < 4; i++)
                        {
                            Line l = p.Curves.CreateLine(pts[i], pts[(i + 1) % 4]);
                            sketch.AddGeometry(l, Sketch.InferConstraintsOption.InferNoConstraints);
                            geomCount++;
                        }
                    }
                    else if (kind == "circle")
                    {
                        double cx = Dbl(ent, "cx", Dbl(ent, "x", 0));
                        double cy = Dbl(ent, "cy", Dbl(ent, "y", 0));
                        double r = ent.ContainsKey("radius") ? Dbl(ent, "radius", 10) : Dbl(ent, "diameter", 20) / 2.0;
                        Point3d center = SketchToWorld(cx, cy, origin, xAxis, yAxis);
                        Arc arc = p.Curves.CreateArc(center, xAxis, yAxis, r, 0.0, 2.0 * Math.PI);
                        sketch.AddGeometry(arc, Sketch.InferConstraintsOption.InferNoConstraints);
                        geomCount++;
                    }
                    else if (kind == "arc")
                    {
                        double cx = Dbl(ent, "cx", 0), cy = Dbl(ent, "cy", 0);
                        double r = Dbl(ent, "radius", 10);
                        double a1 = Dbl(ent, "start_angle", 0) * Math.PI / 180.0;
                        double a2 = Dbl(ent, "end_angle", 180) * Math.PI / 180.0;
                        Point3d center = SketchToWorld(cx, cy, origin, xAxis, yAxis);
                        Arc arc = p.Curves.CreateArc(center, xAxis, yAxis, r, a1, a2);
                        sketch.AddGeometry(arc, Sketch.InferConstraintsOption.InferNoConstraints);
                        geomCount++;
                    }
                    else if (kind == "polygon")
                    {
                        double cx = Dbl(ent, "cx", 0), cy = Dbl(ent, "cy", 0);
                        double r = Dbl(ent, "radius", 20);
                        int sides = Math.Max(3, Int(ent, "sides", 6));
                        double rotRad = Dbl(ent, "rotation_deg", 0) * Math.PI / 180.0;
                        Point3d[] pts = new Point3d[sides];
                        for (int i = 0; i < sides; i++)
                        {
                            double a = rotRad + 2.0 * Math.PI * i / sides;
                            pts[i] = SketchToWorld(cx + r * Math.Cos(a), cy + r * Math.Sin(a), origin, xAxis, yAxis);
                        }
                        for (int i = 0; i < sides; i++)
                        {
                            Line l = p.Curves.CreateLine(pts[i], pts[(i + 1) % sides]);
                            sketch.AddGeometry(l, Sketch.InferConstraintsOption.InferNoConstraints);
                            geomCount++;
                        }
                    }
                    else if (kind == "polyline" || kind == "points")
                    {
                        var rawPts = new List<Point3d>();
                        if (ent.ContainsKey("points") && ent["points"] is IEnumerable)
                        {
                            foreach (var ptObj in (IEnumerable)ent["points"])
                            {
                                var coords = new List<double>();
                                foreach (var c in (IEnumerable)ptObj)
                                    coords.Add(Convert.ToDouble(c, System.Globalization.CultureInfo.InvariantCulture));
                                if (coords.Count >= 2)
                                    rawPts.Add(SketchToWorld(coords[0], coords[1], origin, xAxis, yAxis));
                            }
                        }
                        bool closed = Bool(ent, "closed", true);
                        int count = closed ? rawPts.Count : rawPts.Count - 1;
                        for (int i = 0; i < count; i++)
                        {
                            Line l = p.Curves.CreateLine(rawPts[i], rawPts[(i + 1) % rawPts.Count]);
                            sketch.AddGeometry(l, Sketch.InferConstraintsOption.InferNoConstraints);
                            geomCount++;
                        }
                    }
                }
            }
            sketch.Update();
        }
        finally
        {
            sketch.Deactivate(Sketch.ViewReorient.False, Sketch.UpdateLevel.Model);
        }

        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "sketch_name", sketch.Name },
            { "feature_name", sketch.Feature != null ? sketch.Feature.GetFeatureName() : sketch.Name },
            { "curves_created", geomCount }
        });
    }

    private static Sketch FindSketch(Part p, string name)
    {
        Sketch last = null;
        foreach (Sketch sk in p.Sketches)
        {
            last = sk;
            if (!string.IsNullOrEmpty(name) &&
                (string.Equals(sk.Name, name, StringComparison.OrdinalIgnoreCase) ||
                 (sk.Feature != null && string.Equals(sk.Feature.GetFeatureName(), name, StringComparison.OrdinalIgnoreCase))))
                return sk;
        }
        if (string.IsNullOrEmpty(name) && last != null) return last;
        throw new ArgumentException("Sketch not found: " + name);
    }

    private static Section BuildSketchSection(Part p, Sketch sk)
    {
        Section sec = p.Sections.CreateSection(0.0095, 0.01, 0.5);
        sec.SetAllowedEntityTypes(Section.AllowTypes.OnlyCurves);
        CurveFeatureRule rule = p.ScRuleFactory.CreateRuleCurveFeature(new Feature[] { sk.Feature });
        NXObject[] geom = sk.GetAllGeometry();
        NXObject seed = (geom != null && geom.Length > 0) ? geom[0] : null;
        sec.AddToSection(new SelectionIntentRule[] { rule }, seed, null, null, new Point3d(0, 0, 0), Section.Mode.Create, false);
        return sec;
    }

    private static Dictionary<string, object> CmdExtrude(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Extrude");

        Sketch sk = FindSketch(p, Str(prm, "sketch_name", ""));
        var eb = p.Features.CreateExtrudeBuilder(null);
        try
        {
            eb.Section = BuildSketchSection(p, sk);

            if (prm.ContainsKey("direction") && prm["direction"] != null)
            {
                double[] d = Vec3(prm, "direction", 0, 0, 1);
                eb.Direction = p.Directions.CreateDirection(new Point3d(0, 0, 0), Normalize(d[0], d[1], d[2]), SmartObject.UpdateOption.WithinModeling);
            }
            else
            {
                eb.Direction = p.Directions.CreateDirection(sk, Sense.Forward, SmartObject.UpdateOption.WithinModeling);
            }

            bool symmetric = Bool(prm, "symmetric", false);
            if (symmetric)
            {
                eb.Limits.SymmetricOption = true;
                eb.Limits.StartExtend.Value.RightHandSide = ExprStr(prm, "end_distance", ExprStr(prm, "distance", "25"));
            }
            else
            {
                eb.Limits.StartExtend.Value.RightHandSide = ExprStr(prm, "start_distance", "0");
                eb.Limits.EndExtend.Value.RightHandSide = ExprStr(prm, "end_distance", ExprStr(prm, "distance", "25"));
            }

            double draftDeg = Dbl(prm, "draft_angle", 0.0);
            if (Math.Abs(draftDeg) > 1e-6)
            {
                eb.Draft.DraftOption = SimpleDraft.SimpleDraftType.SimpleFromStart;
                eb.Draft.FrontDraftAngle.RightHandSide = draftDeg.ToString(System.Globalization.CultureInfo.InvariantCulture);
            }

            var btype = ParseBoolOp(Str(prm, "boolean", "create"));
            eb.BooleanOperation.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
                eb.BooleanOperation.SetTargetBodies(ResolveTargetBodies(p, prm, btype));

            Feature f = eb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "sketch", sk.Name },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { eb.Destroy(); }
    }

    private static Dictionary<string, object> CmdRevolve(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Revolve");

        Sketch sk = FindSketch(p, Str(prm, "sketch_name", ""));
        double[] o = Vec3(prm, "axis_origin", 0, 0, 0);
        Vector3d dirVec;
        string axisPreset = Str(prm, "axis_preset", "").ToUpperInvariant();
        if (axisPreset == "X") dirVec = new Vector3d(1, 0, 0);
        else if (axisPreset == "Y") dirVec = new Vector3d(0, 1, 0);
        else if (axisPreset == "Z") dirVec = new Vector3d(0, 0, 1);
        else
        {
            double[] d = Vec3(prm, "axis_direction", 0, 0, 1);
            dirVec = Normalize(d[0], d[1], d[2]);
        }

        var rb = p.Features.CreateRevolveBuilder(null);
        try
        {
            rb.Section = BuildSketchSection(p, sk);
            Point pt = p.Points.CreatePoint(new Point3d(o[0], o[1], o[2]));
            Direction dir = p.Directions.CreateDirection(new Point3d(o[0], o[1], o[2]), dirVec, SmartObject.UpdateOption.WithinModeling);
            rb.Axis = p.Axes.CreateAxis(pt, dir, SmartObject.UpdateOption.WithinModeling);
            rb.Limits.StartExtend.Value.RightHandSide = ExprStr(prm, "start_angle", "0");
            rb.Limits.EndExtend.Value.RightHandSide = ExprStr(prm, "end_angle", "360");

            var btype = ParseBoolOp(Str(prm, "boolean", "create"));
            rb.BooleanOperation.Type = btype;
            if (btype != BooleanOperation.BooleanType.Create)
                rb.BooleanOperation.SetTargetBodies(ResolveTargetBodies(p, prm, btype));

            Feature f = rb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "sketch", sk.Name },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { rb.Destroy(); }
    }

    // -------------------------------------------------------------------------
    // F. Engineering Details (Blend, Chamfer, Shell, Hole, Transform/Pattern)
    // -------------------------------------------------------------------------
    private static Edge[] SelectEdges(Part p, Dictionary<string, object> prm)
    {
        var uf = UFSession.GetUFSession();
        Body b = GetBodyByIndex(p, Int(prm, "body_index", 0));
        Edge[] all = b.GetEdges();
        var explicitIdx = IntList(prm, "edge_indices");
        if (explicitIdx.Count > 0)
        {
            var chosen = new List<Edge>();
            foreach (int i in explicitIdx)
            {
                if (i >= 0 && i < all.Length) chosen.Add(all[i]);
            }
            return chosen.ToArray();
        }

        string filter = Str(prm, "edge_filter", "all").ToLowerInvariant();
        if (filter == "all" || filter == "all_edges") return all;

        double[] bb = GetBBox(b.Tag);
        double tol = 1e-2;
        var res = new List<Edge>();
        foreach (Edge e in all)
        {
            int etype;
            uf.Modl.AskEdgeType(e.Tag, out etype);
            Point3d v1, v2;
            e.GetVertices(out v1, out v2);
            double dx = Math.Abs(v2.X - v1.X), dy = Math.Abs(v2.Y - v1.Y), dz = Math.Abs(v2.Z - v1.Z);

            if ((filter == "top" || filter == "top_edges") && Math.Abs(v1.Z - bb[5]) < tol && Math.Abs(v2.Z - bb[5]) < tol)
                res.Add(e);
            else if ((filter == "bottom" || filter == "bottom_edges") && Math.Abs(v1.Z - bb[2]) < tol && Math.Abs(v2.Z - bb[2]) < tol)
                res.Add(e);
            else if ((filter == "vertical" || filter == "vertical_edges") && etype == 3001 && dx < tol && dy < tol && dz > tol)
                res.Add(e);
            else if ((filter == "horizontal" || filter == "horizontal_edges") && dz < tol)
                res.Add(e);
            else if ((filter == "circular" || filter == "circular_edges") && etype == 3002)
                res.Add(e);
            else if ((filter == "linear" || filter == "linear_edges") && etype == 3001)
                res.Add(e);
        }
        return res.ToArray();
    }

    private static Face[] SelectFaces(Part p, Dictionary<string, object> prm)
    {
        var uf = UFSession.GetUFSession();
        Body b = GetBodyByIndex(p, Int(prm, "body_index", 0));
        Face[] all = b.GetFaces();
        var explicitIdx = IntList(prm, "face_indices");
        if (explicitIdx.Count > 0)
        {
            var chosen = new List<Face>();
            foreach (int i in explicitIdx)
            {
                if (i >= 0 && i < all.Length) chosen.Add(all[i]);
            }
            return chosen.ToArray();
        }

        string filter = Str(prm, "face_filter", "top").ToLowerInvariant();
        double[] bb = GetBBox(b.Tag);
        double tol = 1e-2;
        var res = new List<Face>();
        Face bestPlanar = null;
        double bestSpan = -1;

        foreach (Face f in all)
        {
            int ftype, normDir;
            double[] pt = new double[3], dir = new double[3], fbox = new double[6];
            double rad, radData;
            uf.Modl.AskFaceData(f.Tag, out ftype, pt, dir, fbox, out rad, out radData, out normDir);

            if ((filter == "top" || filter == "top_face") && ftype == 22 && Math.Abs(fbox[2] - bb[5]) < tol && Math.Abs(fbox[5] - bb[5]) < tol)
                res.Add(f);
            else if ((filter == "bottom" || filter == "bottom_face") && ftype == 22 && Math.Abs(fbox[2] - bb[2]) < tol && Math.Abs(fbox[5] - bb[2]) < tol)
                res.Add(f);
            else if ((filter == "front" || filter == "front_face") && ftype == 22 && Math.Abs(fbox[1] - bb[1]) < tol && Math.Abs(fbox[4] - bb[1]) < tol)
                res.Add(f);
            else if ((filter == "back" || filter == "back_face") && ftype == 22 && Math.Abs(fbox[1] - bb[4]) < tol && Math.Abs(fbox[4] - bb[4]) < tol)
                res.Add(f);
            else if (filter == "cylindrical" && ftype == 16)
                res.Add(f);
            else if (filter == "largest_planar" && ftype == 22)
            {
                double span = (fbox[3] - fbox[0]) * (fbox[4] - fbox[1]) +
                              (fbox[4] - fbox[1]) * (fbox[5] - fbox[2]) +
                              (fbox[3] - fbox[0]) * (fbox[5] - fbox[2]);
                if (span > bestSpan) { bestSpan = span; bestPlanar = f; }
            }
        }
        if (filter == "largest_planar" && bestPlanar != null) res.Add(bestPlanar);
        return res.ToArray();
    }

    private static Dictionary<string, object> CmdEdgeBlend(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Edge Blend");

        Edge[] edges = SelectEdges(p, prm);
        if (edges.Length == 0)
            throw new ArgumentException("No matching edges found for edge blend.");

        string radius = ExprStr(prm, "radius", "2");
        var eb = p.Features.CreateEdgeBlendBuilder(null);
        try
        {
            eb.Tolerance = 0.01;
            eb.AllInstancesOption = false;
            eb.RemoveSelfIntersection = true;
            ScCollector coll = p.ScCollectors.CreateCollector();
            EdgeDumbRule rule = p.ScRuleFactory.CreateRuleEdgeDumb(edges);
            coll.ReplaceRules(new SelectionIntentRule[] { rule }, false);
            eb.AddChainset(coll, radius);
            Feature f = eb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "edges_blended", edges.Length },
                { "radius", radius }
            });
        }
        finally { eb.Destroy(); }
    }

    private static Dictionary<string, object> CmdChamfer(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Chamfer");

        Edge[] edges = SelectEdges(p, prm);
        if (edges.Length == 0)
            throw new ArgumentException("No matching edges found for chamfer.");

        string d1 = ExprStr(prm, "distance", "2");
        string d2 = Str(prm, "distance2", "");
        string angle = Str(prm, "angle", "");

        var cb = p.Features.CreateChamferBuilder(null);
        try
        {
            cb.Tolerance = 0.01;
            cb.Method = ChamferBuilder.OffsetMethod.EdgesAlongFaces;
            ScCollector coll = p.ScCollectors.CreateCollector();
            EdgeDumbRule rule = p.ScRuleFactory.CreateRuleEdgeDumb(edges);
            coll.ReplaceRules(new SelectionIntentRule[] { rule }, false);
            cb.SmartCollector = coll;

            if (!string.IsNullOrEmpty(angle))
            {
                cb.Option = ChamferBuilder.ChamferOption.OffsetAndAngle;
                cb.FirstOffset = d1;
                cb.Angle = angle;
            }
            else if (!string.IsNullOrEmpty(d2))
            {
                cb.Option = ChamferBuilder.ChamferOption.TwoOffsets;
                cb.FirstOffset = d1;
                cb.SecondOffset = d2;
            }
            else
            {
                cb.Option = ChamferBuilder.ChamferOption.SymmetricOffsets;
                cb.FirstOffset = d1;
            }

            Feature f = cb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "edges_chamfered", edges.Length },
                { "distance", d1 }
            });
        }
        finally { cb.Destroy(); }
    }

    private static Dictionary<string, object> CmdShell(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Shell");

        Body b = GetBodyByIndex(p, Int(prm, "body_index", 0));
        Face[] pierceFaces = SelectFaces(p, prm);
        string thickness = ExprStr(prm, "thickness", "2");

        var sb = p.Features.CreateShellBuilder(null);
        try
        {
            sb.Tolerance = 0.01;
            sb.Body = b;
            sb.SetDefaultThickness(thickness);
            sb.DefaultThicknessFlip = Bool(prm, "outward", false);
            if (pierceFaces.Length > 0)
            {
                ScCollector fcoll = sb.RemovedFacesCollector ?? p.ScCollectors.CreateCollector();
                FaceDumbRule rule = p.ScRuleFactory.CreateRuleFaceDumb(pierceFaces);
                fcoll.ReplaceRules(new SelectionIntentRule[] { rule }, false);
                sb.RemovedFacesCollector = fcoll;
            }
            Feature f = sb.CommitFeature();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "feature", f.GetFeatureName() },
                { "thickness", thickness },
                { "pierced_faces", pierceFaces.Length }
            });
        }
        finally { sb.Destroy(); }
    }

    private static Dictionary<string, object> CmdCreateHole(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Create Hole");

        Body target = GetBodyByIndex(p, Int(prm, "target_body_index", 0));
        double[] pos = Vec3(prm, "position", 0, 0, 0);
        double[] dirRaw = Vec3(prm, "direction", 0, 0, -1);
        Vector3d dir = Normalize(dirRaw[0], dirRaw[1], dirRaw[2]);

        string dia = ExprStr(prm, "diameter", "10");
        bool throughAll = Bool(prm, "through_all", false);
        double depthVal = Dbl(prm, "depth", 20.0);
        if (throughAll)
        {
            double[] bb = GetBBox(target.Tag);
            double diag = Math.Sqrt(
                Math.Pow(bb[3] - bb[0], 2) +
                Math.Pow(bb[4] - bb[1], 2) +
                Math.Pow(bb[5] - bb[2], 2));
            depthVal = Math.Max(diag + 20.0, 100.0);
        }

        // Slight 0.5mm lead-in behind entry point ensures clean coplanar boolean cut
        double leadIn = 0.5;
        Point3d startPt = new Point3d(
            pos[0] - dir.X * leadIn,
            pos[1] - dir.Y * leadIn,
            pos[2] - dir.Z * leadIn);

        var createdFeats = new List<string>();

        // 1. Main hole cylinder (subtract)
        var cb = p.Features.CreateCylinderBuilder(null);
        try
        {
            cb.Type = CylinderBuilder.Types.AxisDiameterAndHeight;
            cb.BooleanOption.Type = BooleanOperation.BooleanType.Subtract;
            cb.BooleanOption.SetTargetBodies(new Body[] { target });
            cb.Origin = startPt;
            cb.Direction = dir;
            cb.Diameter.RightHandSide = dia;
            cb.Height.RightHandSide = (depthVal + leadIn).ToString(System.Globalization.CultureInfo.InvariantCulture);
            createdFeats.Add(cb.CommitFeature().GetFeatureName());
        }
        finally { cb.Destroy(); }

        // 2. Optional counterbore
        double cbDia = Dbl(prm, "counterbore_diameter", 0.0);
        double cbDepth = Dbl(prm, "counterbore_depth", 0.0);
        if (cbDia > 0 && cbDepth > 0)
        {
            var cb2 = p.Features.CreateCylinderBuilder(null);
            try
            {
                cb2.Type = CylinderBuilder.Types.AxisDiameterAndHeight;
                cb2.BooleanOption.Type = BooleanOperation.BooleanType.Subtract;
                cb2.BooleanOption.SetTargetBodies(new Body[] { target });
                cb2.Origin = startPt;
                cb2.Direction = dir;
                cb2.Diameter.RightHandSide = cbDia.ToString(System.Globalization.CultureInfo.InvariantCulture);
                cb2.Height.RightHandSide = (cbDepth + leadIn).ToString(System.Globalization.CultureInfo.InvariantCulture);
                createdFeats.Add(cb2.CommitFeature().GetFeatureName());
            }
            finally { cb2.Destroy(); }
        }

        // 3. Optional countersink (cone from cs_diameter at surface down to main diameter)
        double csDia = Dbl(prm, "countersink_diameter", 0.0);
        double csAngleDeg = Dbl(prm, "countersink_angle", 90.0);
        if (csDia > 0)
        {
            double mainDiaVal = Dbl(prm, "diameter", 10.0);
            if (csDia > mainDiaVal)
            {
                double halfRad = (csAngleDeg * 0.5) * Math.PI / 180.0;
                double csDepth = ((csDia - mainDiaVal) * 0.5) / Math.Tan(halfRad);
                var cone = p.Features.CreateConeBuilder(null);
                try
                {
                    cone.Type = ConeBuilder.Types.DiametersAndHeight;
                    cone.BooleanOption.Type = BooleanOperation.BooleanType.Subtract;
                    cone.BooleanOption.SetTargetBodies(new Body[] { target });
                    Point pt = p.Points.CreatePoint(new Point3d(pos[0], pos[1], pos[2]));
                    Direction dObj = p.Directions.CreateDirection(new Point3d(pos[0], pos[1], pos[2]), dir, SmartObject.UpdateOption.WithinModeling);
                    cone.Axis = p.Axes.CreateAxis(pt, dObj, SmartObject.UpdateOption.WithinModeling);
                    cone.BaseDiameter.RightHandSide = csDia.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    cone.TopDiameter.RightHandSide = mainDiaVal.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    cone.Height.RightHandSide = csDepth.ToString(System.Globalization.CultureInfo.InvariantCulture);
                    createdFeats.Add(cone.CommitFeature().GetFeatureName());
                }
                finally { cone.Destroy(); }
            }
        }

        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "features", createdFeats },
            { "diameter", dia },
            { "depth", throughAll ? (object)"through_all" : depthVal }
        });
    }

    private static Dictionary<string, object> CmdTransformBody(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Transform Body");

        Body b = GetBodyByIndex(p, Int(prm, "body_index", 0));
        string mode = Str(prm, "mode", "translate").ToLowerInvariant();
        bool copy = Bool(prm, "copy", false);
        int copies = Math.Max(1, Int(prm, "copies", 1));

        if (mode == "mirror")
        {
            double[] o = Vec3(prm, "plane_origin", 0, 0, 0);
            double[] n = Vec3(prm, "plane_normal", 1, 0, 0);
            Vector3d nv = Normalize(n[0], n[1], n[2]);
            Vector3d refV = (Math.Abs(nv.Z) < 0.9) ? new Vector3d(0, 0, 1) : new Vector3d(1, 0, 0);
            Vector3d xv = Normalize(refV.Y * nv.Z - refV.Z * nv.Y, refV.Z * nv.X - refV.X * nv.Z, refV.X * nv.Y - refV.Y * nv.X);
            Vector3d yv = Normalize(nv.Y * xv.Z - nv.Z * xv.Y, nv.Z * xv.X - nv.X * xv.Z, nv.X * xv.Y - nv.Y * xv.X);
            Matrix3x3 m = new Matrix3x3 {
                Xx = xv.X, Xy = xv.Y, Xz = xv.Z,
                Yx = yv.X, Yy = yv.Y, Yz = yv.Z,
                Zx = nv.X, Zy = nv.Y, Zz = nv.Z
            };
            DatumPlane dp = p.Datums.CreateFixedDatumPlane(new Point3d(o[0], o[1], o[2]), m);
            var mb = p.Features.CreateMirrorBodyBuilder(null);
            try
            {
                mb.Plane.Value = dp;
                mb.Associative = true;
                BodyDumbRule rule = p.ScRuleFactory.CreateRuleBodyDumb(new Body[] { b }, true);
                mb.MirrorBodyCollector.ReplaceRules(new SelectionIntentRule[] { rule }, false);
                Feature f = mb.CommitFeature();
                FitViewSafe(p);
                return Ok(new Dictionary<string, object> {
                    { "feature", f.GetFeatureName() },
                    { "mode", "mirror" },
                    { "body_count", GetSolidBodies(p).Length }
                });
            }
            finally { mb.Destroy(); }
        }

        var move = p.BaseFeatures.CreateMoveObjectBuilder(null);
        try
        {
            move.ObjectToMoveObject.Add(b);
            move.MoveObjectResult = copy
                ? MoveObjectBuilder.MoveObjectResultOptions.CopyOriginal
                : MoveObjectBuilder.MoveObjectResultOptions.MoveOriginal;
            move.NumberOfCopies = copies;
            move.Associative = false;

            if (mode == "translate" || mode == "linear_pattern")
            {
                double[] delta = Vec3(prm, "delta", 0, 0, 0);
                move.TransformMotion.Option = ModlMotion.Options.DeltaXyz;
                move.TransformMotion.DeltaXc.RightHandSide = delta[0].ToString(System.Globalization.CultureInfo.InvariantCulture);
                move.TransformMotion.DeltaYc.RightHandSide = delta[1].ToString(System.Globalization.CultureInfo.InvariantCulture);
                move.TransformMotion.DeltaZc.RightHandSide = delta[2].ToString(System.Globalization.CultureInfo.InvariantCulture);
            }
            else if (mode == "rotate" || mode == "circular_pattern")
            {
                double[] o = Vec3(prm, "axis_origin", 0, 0, 0);
                double[] ax = Vec3(prm, "axis_direction", 0, 0, 1);
                string angle = ExprStr(prm, "angle_deg", "90");
                move.TransformMotion.Option = ModlMotion.Options.Angle;
                Point pt = p.Points.CreatePoint(new Point3d(o[0], o[1], o[2]));
                Direction dir = p.Directions.CreateDirection(new Point3d(o[0], o[1], o[2]), Normalize(ax[0], ax[1], ax[2]), SmartObject.UpdateOption.WithinModeling);
                move.TransformMotion.AngularAxis = p.Axes.CreateAxis(pt, dir, SmartObject.UpdateOption.WithinModeling);
                move.TransformMotion.Angle.RightHandSide = angle;
            }
            else
            {
                throw new ArgumentException("Unknown mode '" + mode + "'. Use translate, rotate, mirror, linear_pattern, or circular_pattern.");
            }

            move.Commit();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "mode", mode },
                { "copied", copy },
                { "copies", copy ? copies : 0 },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        finally { move.Destroy(); }
    }

    // -------------------------------------------------------------------------
    // G. Export, Import, Assemblies & Live Python Execution
    // -------------------------------------------------------------------------
    private static Dictionary<string, object> CmdExport(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        var uf = UFSession.GetUFSession();
        Part p = RequireWorkPart();

        string format = Str(prm, "format", "stl").ToLowerInvariant();
        string outPath = Str(prm, "output_path", "");
        if (string.IsNullOrEmpty(outPath))
            throw new ArgumentException("Parameter 'output_path' is required.");

        string dir = Path.GetDirectoryName(outPath);
        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
            Directory.CreateDirectory(dir);
        if (File.Exists(outPath)) File.Delete(outPath);

        if (format == "stl")
        {
            Body[] bodies = prm.ContainsKey("body_index") && prm["body_index"] != null
                ? new Body[] { GetBodyByIndex(p, Int(prm, "body_index", 0)) }
                : GetSolidBodies(p);
            if (bodies.Length == 0) throw new InvalidOperationException("No solid bodies to export to STL.");

            var stl = s.DexManager.CreateStlCreator();
            try
            {
                stl.OutputFile = outPath;
                stl.AutoNormalGen = true;
                stl.TriangleTol = Dbl(prm, "triangle_tol", 0.025);
                stl.AdjacencyTol = Dbl(prm, "adjacency_tol", 0.025);
                foreach (Body b in bodies) stl.ExportSelectionBlock.Add(b);
                stl.Commit();
            }
            finally { stl.Destroy(); }
        }
        else if (format == "step" || format == "stp" || format == "step214" || format == "step203")
        {
            string baseDir = Environment.GetEnvironmentVariable("UGII_BASE_DIR") ?? @"C:\Program Files\Siemens\NX 11.0";
            var stp = s.DexManager.CreateStepCreator();
            try
            {
                stp.ExportAs = (format == "step203")
                    ? StepCreator.ExportAsOption.Ap203
                    : StepCreator.ExportAsOption.Ap214;
                stp.ExportFrom = StepCreator.ExportFromOption.DisplayPart;
                stp.ExportSelectionBlock.SelectionScope = ObjectSelector.Scope.EntirePart;
                stp.InputFile = p.FullPath;
                stp.OutputFile = outPath;
                string defFile = Path.Combine(baseDir, "STEP214UG", "ugstep214.def");
                if (!File.Exists(defFile)) defFile = Path.Combine(baseDir, "TRANSLATORS", "step214", "ugstep214.def");
                if (File.Exists(defFile)) stp.SettingsFile = defFile;
                stp.ObjectTypes.Solids = true;
                stp.ObjectTypes.Surfaces = true;
                stp.ObjectTypes.Curves = true;
                stp.FileSaveFlag = false;
                stp.LayerMask = "1-256";
                stp.ProcessHoldFlag = true;
                stp.Commit();
            }
            finally { stp.Destroy(); }
        }
        else if (format == "iges" || format == "igs")
        {
            string baseDir = Environment.GetEnvironmentVariable("UGII_BASE_DIR") ?? @"C:\Program Files\Siemens\NX 11.0";
            var iges = s.DexManager.CreateIgesCreator();
            try
            {
                iges.ExportFrom = IgesCreator.ExportFromOption.DisplayPart;
                iges.ExportSelectionBlock.SelectionScope = ObjectSelector.Scope.EntirePart;
                iges.InputFile = p.FullPath;
                iges.OutputFile = outPath;
                string defFile = Path.Combine(baseDir, "IGES", "igesexport.def");
                if (File.Exists(defFile)) iges.SettingsFile = defFile;
                iges.ObjectTypes.Solids = true;
                iges.ObjectTypes.Surfaces = true;
                iges.ObjectTypes.Curves = true;
                iges.FileSaveFlag = false;
                iges.LayerMask = "1-256";
                iges.ProcessHoldFlag = true;
                iges.Commit();
            }
            finally { iges.Destroy(); }
        }
        else if (format == "dxf" || format == "dwg")
        {
            string baseDir = Environment.GetEnvironmentVariable("UGII_BASE_DIR") ?? @"C:\Program Files\Siemens\NX 11.0";
            var dxf = s.DexManager.CreateDxfdwgCreator();
            try
            {
                dxf.ExportFrom = DxfdwgCreator.ExportFromOption.DisplayPart;
                dxf.ExportSelectionBlock.SelectionScope = ObjectSelector.Scope.EntirePart;
                dxf.InputFile = p.FullPath;
                dxf.OutputFileType = (format == "dwg")
                    ? DxfdwgCreator.OutputFileTypeOption.Dwg
                    : DxfdwgCreator.OutputFileTypeOption.Dxf;
                dxf.OutputFile = outPath;
                string defFile = Path.Combine(baseDir, "DXFDWG", "dxfdwg.def");
                if (File.Exists(defFile)) dxf.SettingsFile = defFile;
                dxf.ObjectTypes.Curves = true;
                dxf.ObjectTypes.Surfaces = true;
                dxf.ObjectTypes.Solids = true;
                dxf.FileSaveFlag = false;
                dxf.LayerMask = "1-256";
                dxf.ProcessHoldFlag = true;
                dxf.Commit();
            }
            finally { dxf.Destroy(); }
        }
        else if (format == "parasolid" || format == "x_t")
        {
            Body[] bodies = GetSolidBodies(p);
            if (bodies.Length == 0) throw new InvalidOperationException("No solid bodies to export to Parasolid.");
            Tag[] tags = new Tag[bodies.Length];
            for (int i = 0; i < bodies.Length; i++) tags[i] = bodies[i].Tag;
            uf.Ps.ExportData(tags, outPath);
        }
        else
        {
            throw new ArgumentException("Unsupported export format: " + format + " (use stl, step, iges, dxf, dwg, parasolid).");
        }

        // Wait for external translator (STEP/IGES/DXF) to finish writing output file
        for (int w = 0; w < 75; w++)
        {
            if (File.Exists(outPath) && new FileInfo(outPath).Length > 0) break;
            Thread.Sleep(200);
        }
        long sz = File.Exists(outPath) ? new FileInfo(outPath).Length : 0;

        return Ok(new Dictionary<string, object> {
            { "format", format },
            { "output_path", outPath },
            { "exists", File.Exists(outPath) },
            { "size_bytes", sz }
        });
    }

    private static Dictionary<string, object> CmdImport(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        var uf = UFSession.GetUFSession();
        Part p = RequireWorkPart();
        s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Import");

        string path = Str(prm, "input_path", "").Trim();
        if (string.IsNullOrEmpty(path) || (!path.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase) && !File.Exists(path)))
            throw new FileNotFoundException("Input file not found: " + path);

        string format = Str(prm, "format", "").ToLowerInvariant();
        if (string.IsNullOrEmpty(format))
        {
            if (path.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase)) format = "component";
            else
            {
                string ext = Path.GetExtension(path).TrimStart('.').ToLowerInvariant();
                if (ext == "prt") format = "component";
                else if (ext == "stp" || ext == "step") format = "step";
                else if (ext == "igs" || ext == "iges") format = "iges";
                else if (ext == "x_t" || ext == "xmt_txt") format = "parasolid";
                else format = ext;
            }
        }

        if (format == "component" || format == "prt" || format == "assembly")
        {
            double[] pos = Vec3(prm, "position", 0, 0, 0);
            double[] rot = Vec3(prm, "rotation_deg", 0, 0, 0);
            string compName = Str(prm, "component_name", Path.GetFileNameWithoutExtension(path));
            string refSet = Str(prm, "reference_set", "MODEL");
            PartLoadStatus ls;
            Component comp = p.ComponentAssembly.AddComponent(
                path, refSet, compName,
                new Point3d(pos[0], pos[1], pos[2]),
                EulerZyxMatrix(rot[0], rot[1], rot[2]),
                -1, out ls);
            if (ls != null) ls.Dispose();
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "format", "component" },
                { "component_name", comp.DisplayName },
                { "position", pos }
            });
        }
        else if (format == "parasolid" || format == "x_t")
        {
            Tag[] imported;
            uf.Ps.ImportData(path, out imported);
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "format", "parasolid" },
                { "imported_bodies", imported != null ? imported.Length : 0 },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        else if (format == "step" || format == "stp")
        {
            string baseDir = Environment.GetEnvironmentVariable("UGII_BASE_DIR") ?? @"C:\Program Files\Siemens\NX 11.0";
            var imp = s.DexManager.CreateStep214Importer();
            try
            {
                imp.InputFile = path;
                imp.ImportTo = Step214Importer.ImportToOption.WorkPart;
                string defFile = Path.Combine(baseDir, "STEP214UG", "step214ug.def");
                if (File.Exists(defFile)) imp.SettingsFile = defFile;
                imp.ObjectTypes.Solids = true;
                imp.ObjectTypes.Surfaces = true;
                imp.ObjectTypes.Curves = true;
                imp.FileOpenFlag = false;
                imp.ProcessHoldFlag = true;
                imp.Commit();
            }
            finally { imp.Destroy(); }
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "format", "step" },
                { "body_count", GetSolidBodies(p).Length }
            });
        }
        else if (format == "iges" || format == "igs")
        {
            string baseDir = Environment.GetEnvironmentVariable("UGII_BASE_DIR") ?? @"C:\Program Files\Siemens\NX 11.0";
            var imp = s.DexManager.CreateIgesImporter();
            try
            {
                imp.InputFile = path;
                imp.ImportTo = IgesImporter.ImportToEnum.WorkPart;
                string defFile = Path.Combine(baseDir, "IGES", "igesimport.def");
                if (File.Exists(defFile)) imp.SettingsFile = defFile;
                imp.ObjectTypes.Solids = true;
                imp.ObjectTypes.Surfaces = true;
                imp.ObjectTypes.Curves = true;
                imp.FileOpenFlag = false;
                imp.ProcessHoldFlag = true;
                imp.Commit();
            }
            finally { imp.Destroy(); }
            FitViewSafe(p);
            return Ok(new Dictionary<string, object> {
                { "format", "iges" },
                { "body_count", GetSolidBodies(p).Length }
            });
        }

        throw new ArgumentException("Unsupported import format: " + format + " (use component/prt, step, iges, parasolid).");
    }

    private static Dictionary<string, object> CmdRunNxOpenPython(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        string code = Str(prm, "code", "");
        if (string.IsNullOrEmpty(code))
            throw new ArgumentException("Parameter 'code' (NXOpen Python script) is required.");

        string tmpDir = Path.Combine(Path.GetTempPath(), "nx_mcp_py");
        if (!Directory.Exists(tmpDir)) Directory.CreateDirectory(tmpDir);
        string uid = Guid.NewGuid().ToString("N");
        string scriptPath = Path.Combine(tmpDir, "nx_run_" + uid + ".py");
        string outPath = Path.Combine(tmpDir, "nx_out_" + uid + ".json");

        // Wrap user code so stdout, exceptions, and optional `result` variable are captured cleanly
        var sb = new StringBuilder();
        sb.AppendLine("import sys, io, json, traceback");
        sb.AppendLine("import NXOpen");
        sb.AppendLine("import NXOpen.UF");
        sb.AppendLine("import NXOpen.Features");
        sb.AppendLine("import NXOpen.GeometricUtilities");
        sb.AppendLine("def main(*args):");
        sb.AppendLine("    _buf = io.StringIO()");
        sb.AppendLine("    _old_out = sys.stdout");
        sb.AppendLine("    sys.stdout = _buf");
        sb.AppendLine("    _payload = {'ok': True, 'python_version': sys.version.split()[0]}");
        sb.AppendLine("    try:");
        sb.AppendLine("        session = NXOpen.Session.GetSession()");
        sb.AppendLine("        uf = NXOpen.UF.UFSession.GetUFSession()");
        sb.AppendLine("        work_part = session.Parts.Work");
        sb.AppendLine("        result = None");
        foreach (string line in code.Replace("\r\n", "\n").Split('\n'))
        {
            sb.AppendLine("        " + line);
        }
        sb.AppendLine("        _payload['result'] = result");
        sb.AppendLine("    except Exception as _ex:");
        sb.AppendLine("        _payload['ok'] = False");
        sb.AppendLine("        _payload['error'] = str(_ex)");
        sb.AppendLine("        _payload['traceback'] = traceback.format_exc()");
        sb.AppendLine("    finally:");
        sb.AppendLine("        sys.stdout = _old_out");
        sb.AppendLine("        _payload['stdout'] = _buf.getvalue()");
        sb.AppendLine("        with open(r'" + outPath + "', 'w') as _f:");
        sb.AppendLine("            json.dump(_payload, _f, default=str)");

        File.WriteAllText(scriptPath, sb.ToString(), Utf8NoBom);
        try
        {
            s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Python Script");
            s.Execute(scriptPath, null, "main", new object[0]);
            if (s.Parts.Work != null) FitViewSafe(s.Parts.Work);

            if (File.Exists(outPath))
            {
                return JsonCodec.DeserializeDict(File.ReadAllText(outPath, Utf8NoBom).TrimStart('\uFEFF'));
            }
            return Err("Python script executed but produced no output file.");
        }
        finally
        {
            try { if (File.Exists(scriptPath)) File.Delete(scriptPath); } catch { }
            try { if (File.Exists(outPath)) File.Delete(outPath); } catch { }
        }
    }

    // -------------------------------------------------------------------------
    // H. Native NX 11.0 Assembly Management, Kinematics & Constraints
    // -------------------------------------------------------------------------
    private static Component FindComponentByName(Part p, string name)
    {
        if (p.ComponentAssembly == null || p.ComponentAssembly.RootComponent == null)
            throw new InvalidOperationException("Active part has no assembly components yet.");
        Component found = FindCompRecursive(p.ComponentAssembly.RootComponent, name);
        if (found == null)
            throw new ArgumentException("Assembly component not found: " + name);
        return found;
    }

    private static Component FindCompRecursive(Component parent, string name)
    {
        foreach (Component c in parent.GetChildren())
        {
            if (string.Equals(c.Name, name, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(c.DisplayName, name, StringComparison.OrdinalIgnoreCase))
                return c;
            Component child = FindCompRecursive(c, name);
            if (child != null) return child;
        }
        return null;
    }

    private static Dictionary<string, object> SerializeComponent(Component c)
    {
        Point3d pos;
        Matrix3x3 orient;
        c.GetPosition(out pos, out orient);
        var children = new List<Dictionary<string, object>>();
        foreach (Component ch in c.GetChildren()) children.Add(SerializeComponent(ch));

        string partPath = null;
        try
        {
            Part proto = c.Prototype as Part;
            if (proto != null) partPath = proto.FullPath;
        }
        catch { }

        return new Dictionary<string, object> {
            { "name", c.Name },
            { "display_name", c.DisplayName },
            { "part_path", partPath },
            { "suppressed", c.IsSuppressed },
            { "position", new double[] { Math.Round(pos.X, 4), Math.Round(pos.Y, 4), Math.Round(pos.Z, 4) } },
            { "matrix", new double[] {
                Math.Round(orient.Xx, 5), Math.Round(orient.Xy, 5), Math.Round(orient.Xz, 5),
                Math.Round(orient.Yx, 5), Math.Round(orient.Yy, 5), Math.Round(orient.Yz, 5),
                Math.Round(orient.Zx, 5), Math.Round(orient.Zy, 5), Math.Round(orient.Zz, 5)
            }},
            { "children", children }
        };
    }

    private static Matrix3x3 AxisAngleMatrix(Vector3d axis, double angleDeg)
    {
        Vector3d u = Normalize(axis.X, axis.Y, axis.Z);
        double rad = angleDeg * Math.PI / 180.0;
        double c = Math.Cos(rad), s = Math.Sin(rad), t = 1.0 - c;
        return new Matrix3x3 {
            Xx = t * u.X * u.X + c,       Xy = t * u.X * u.Y - s * u.Z, Xz = t * u.X * u.Z + s * u.Y,
            Yx = t * u.X * u.Y + s * u.Z, Yy = t * u.Y * u.Y + c,       Yz = t * u.Y * u.Z - s * u.X,
            Zx = t * u.X * u.Z - s * u.Y, Zy = t * u.Y * u.Z + s * u.X, Zz = t * u.Z * u.Z + c
        };
    }

    private static Matrix3x3 ParseOrientation(Dictionary<string, object> prm)
    {
        if (prm.ContainsKey("matrix_3x3") && prm["matrix_3x3"] is IEnumerable)
        {
            var vals = new List<double>();
            foreach (var v in (IEnumerable)prm["matrix_3x3"])
                vals.Add(Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture));
            if (vals.Count >= 9)
            {
                return new Matrix3x3 {
                    Xx = vals[0], Xy = vals[1], Xz = vals[2],
                    Yx = vals[3], Yy = vals[4], Yz = vals[5],
                    Zx = vals[6], Zy = vals[7], Zz = vals[8]
                };
            }
        }
        double[] rot = Vec3(prm, "rotation_deg", 0, 0, 0);
        return EulerZyxMatrix(rot[0], rot[1], rot[2]);
    }

    private static Dictionary<string, object> CmdAssemblyList(Dictionary<string, object> prm)
    {
        Part p = RequireWorkPart();
        var compList = new List<Dictionary<string, object>>();
        if (p.ComponentAssembly != null && p.ComponentAssembly.RootComponent != null)
        {
            foreach (Component c in p.ComponentAssembly.RootComponent.GetChildren())
                compList.Add(SerializeComponent(c));
        }

        var constraintList = new List<Dictionary<string, object>>();
        try
        {
            if (p.ComponentAssembly != null && p.ComponentAssembly.Positioner != null)
            {
                foreach (Constraint con in p.ComponentAssembly.Positioner.Constraints)
                {
                    ComponentConstraint cc = con as ComponentConstraint;
                    var refs = new List<string>();
                    if (cc != null)
                    {
                        foreach (ConstraintReference cr in cc.GetReferences())
                        {
                            Component mc = cr.GetMovableObject() as Component;
                            if (mc != null) refs.Add(mc.DisplayName);
                        }
                    }
                    constraintList.Add(new Dictionary<string, object> {
                        { "name", con.Name },
                        { "type", con.ConstraintType.ToString() },
                        { "alignment", con.ConstraintAlignment.ToString() },
                        { "status", con.GetConstraintStatus().ToString() },
                        { "components", refs }
                    });
                }
            }
        }
        catch { }

        return Ok(new Dictionary<string, object> {
            { "assembly_part", p.FullPath },
            { "component_count", compList.Count },
            { "components", compList },
            { "constraint_count", constraintList.Count },
            { "constraints", constraintList }
        });
    }

    private static Dictionary<string, object> CmdAssemblyAddComponent(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        string path = Str(prm, "part_path", "").Trim();
        if (string.IsNullOrEmpty(path))
        {
            string itemId = Str(prm, "item_id", "").Trim();
            if (!string.IsNullOrEmpty(itemId))
                path = "@DB/" + itemId + "/" + Str(prm, "revision", "A");
        }
        if (string.IsNullOrEmpty(path) || (!path.StartsWith("@DB/", StringComparison.OrdinalIgnoreCase) && !File.Exists(path)))
            throw new FileNotFoundException("Component .prt file not found: " + path);

        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Add Component");
        double[] pos = Vec3(prm, "position", 0, 0, 0);
        Matrix3x3 orient = ParseOrientation(prm);
        string compName = Str(prm, "component_name", Path.GetFileNameWithoutExtension(path));
        string refSet = Str(prm, "reference_set", "Entire Part");

        PartLoadStatus ls;
        Component comp = p.ComponentAssembly.AddComponent(
            path, refSet, compName,
            new Point3d(pos[0], pos[1], pos[2]),
            orient, -1, out ls);
        if (ls != null) ls.Dispose();

        bool fixedApplied = false;
        if (Bool(prm, "fix", false))
        {
            var posr = p.ComponentAssembly.Positioner;
            posr.BeginAssemblyConstraints();
            var net = posr.EstablishNetwork();
            ComponentConstraint cc = (ComponentConstraint)posr.CreateConstraint(true);
            cc.ConstraintType = Constraint.Type.Fix;
            cc.CreateConstraintReference(comp, comp, false, false, false);
            net.Solve();
            net.ApplyToModel();
            posr.ClearNetwork();
            posr.EndAssemblyConstraints();
            s.UpdateManager.DoUpdate(mark);
            fixedApplied = true;
        }

        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "name", comp.Name },
            { "display_name", comp.DisplayName },
            { "position", pos },
            { "fixed", fixedApplied }
        });
    }

    private static Dictionary<string, object> CmdAssemblyMoveComponent(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Move Component");

        var targets = new List<Component>();
        if (prm.ContainsKey("component_names") && prm["component_names"] is IEnumerable && !(prm["component_names"] is string))
        {
            foreach (var item in (IEnumerable)prm["component_names"])
                targets.Add(FindComponentByName(p, Convert.ToString(item)));
        }
        string single = Str(prm, "component_name", "");
        if (!string.IsNullOrEmpty(single))
            targets.Add(FindComponentByName(p, single));
        if (targets.Count == 0)
            throw new ArgumentException("Specify 'component_name' or 'component_names'.");

        // NXOpen.Matrix3x3 uses row-vector convention: MoveComponent applies p' = R_nx^T * p + trans.
        // So to apply right-handed column-vector rotation R around axis_origin:
        //   p' = ao + R * (p - ao) = R * p + (ao - R * ao)
        // We pass R_nx = Transpose(R) and trans = ao - R * ao + extraDelta!
        Matrix3x3 rotMatNx = new Matrix3x3 { Xx = 1, Yy = 1, Zz = 1 };
        bool hasAxisRot = prm.ContainsKey("angle_deg") && prm["angle_deg"] != null;
        double[] ao = Vec3(prm, "axis_origin", 0, 0, 0);
        double[] extraDelta = (prm.ContainsKey("delta") && prm["delta"] != null)
            ? Vec3(prm, "delta", 0, 0, 0)
            : new double[] { 0, 0, 0 };

        Vector3d trans = new Vector3d(extraDelta[0], extraDelta[1], extraDelta[2]);
        if (hasAxisRot)
        {
            double[] ad = Vec3(prm, "axis_direction", 0, 0, 1);
            double ang = Dbl(prm, "angle_deg", 0.0);
            Matrix3x3 rCol = AxisAngleMatrix(new Vector3d(ad[0], ad[1], ad[2]), ang);
            // Transpose for NX row-vector MoveComponent convention
            rotMatNx = new Matrix3x3 {
                Xx = rCol.Xx, Xy = rCol.Yx, Xz = rCol.Zx,
                Yx = rCol.Xy, Yy = rCol.Yy, Yz = rCol.Zy,
                Zx = rCol.Xz, Zy = rCol.Yz, Zz = rCol.Zz
            };
            double rox = rCol.Xx * ao[0] + rCol.Xy * ao[1] + rCol.Xz * ao[2];
            double roy = rCol.Yx * ao[0] + rCol.Yy * ao[1] + rCol.Yz * ao[2];
            double roz = rCol.Zx * ao[0] + rCol.Zy * ao[1] + rCol.Zz * ao[2];
            trans = new Vector3d(
                ao[0] - rox + extraDelta[0],
                ao[1] - roy + extraDelta[1],
                ao[2] - roz + extraDelta[2]);
        }
        else if (prm.ContainsKey("rotation_deg") && prm["rotation_deg"] != null)
        {
            double[] r = Vec3(prm, "rotation_deg", 0, 0, 0);
            Matrix3x3 rCol = EulerZyxMatrix(r[0], r[1], r[2]);
            rotMatNx = new Matrix3x3 {
                Xx = rCol.Xx, Xy = rCol.Yx, Xz = rCol.Zx,
                Yx = rCol.Xy, Yy = rCol.Yy, Yz = rCol.Zy,
                Zx = rCol.Xz, Zy = rCol.Yz, Zz = rCol.Zz
            };
        }

        var movedNames = new List<string>();
        foreach (Component c in targets)
        {
            p.ComponentAssembly.MoveComponent(c, trans, rotMatNx);
            movedNames.Add(c.DisplayName);
        }

        s.UpdateManager.DoUpdate(mark);
        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "moved", movedNames },
            { "translation", new double[] { Math.Round(trans.X, 4), Math.Round(trans.Y, 4), Math.Round(trans.Z, 4) } }
        });
    }

    private static NXObject ResolveConstraintGeom(Component comp, Dictionary<string, object> prm, string faceKey, string bodyKey)
    {
        if (!prm.ContainsKey(faceKey) || prm[faceKey] == null)
            return comp;
        Part proto = comp.Prototype as Part;
        if (proto == null)
            throw new InvalidOperationException("Component prototype is not loaded: " + comp.DisplayName);
        Body b = GetBodyByIndex(proto, Int(prm, bodyKey, 0));
        Face[] faces = b.GetFaces();
        int fIdx = Int(prm, faceKey, 0);
        if (fIdx < 0 || fIdx >= faces.Length)
            throw new ArgumentOutOfRangeException(faceKey, "Face index " + fIdx + " out of range on " + comp.DisplayName);
        NXObject occ = comp.FindOccurrence(faces[fIdx]);
        return occ ?? (NXObject)faces[fIdx];
    }

    private static Dictionary<string, object> CmdAssemblyConstrain(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        Part p = RequireWorkPart();
        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Assembly Constrain");

        string ctypeStr = Str(prm, "constraint_type", "fix").ToLowerInvariant();
        Component c1 = FindComponentByName(p, Str(prm, "component1", ""));

        var posr = p.ComponentAssembly.Positioner;
        posr.BeginAssemblyConstraints();
        try
        {
            var net = posr.EstablishNetwork();
            ComponentConstraint cc = (ComponentConstraint)posr.CreateConstraint(true);

            Constraint.Type ctype = Constraint.Type.Fix;
            Constraint.Alignment align = Constraint.Alignment.InferAlign;
            switch (ctypeStr)
            {
                case "fix":           ctype = Constraint.Type.Fix; break;
                case "touch":         ctype = Constraint.Type.Touch; align = Constraint.Alignment.ContraAlign; break;
                case "align":         ctype = Constraint.Type.Touch; align = Constraint.Alignment.CoAlign; break;
                case "concentric":    ctype = Constraint.Type.Concentric; break;
                case "distance":      ctype = Constraint.Type.Distance; break;
                case "parallel":      ctype = Constraint.Type.Parallel; break;
                case "perpendicular": ctype = Constraint.Type.Perpendicular; break;
                case "angle":         ctype = Constraint.Type.Angle; break;
                case "bond":          ctype = Constraint.Type.Bond; break;
                case "align_lock":    ctype = Constraint.Type.AlignLock; break;
                case "hinge":         ctype = Constraint.Type.Hinge; break;
                default: throw new ArgumentException("Unsupported constraint_type: " + ctypeStr);
            }

            string alignOverride = Str(prm, "alignment", "").ToLowerInvariant();
            if (alignOverride == "co_align") align = Constraint.Alignment.CoAlign;
            else if (alignOverride == "contra_align") align = Constraint.Alignment.ContraAlign;
            else if (alignOverride == "infer") align = Constraint.Alignment.InferAlign;

            cc.ConstraintType = ctype;
            if (ctype != Constraint.Type.Fix && ctype != Constraint.Type.Bond)
                cc.ConstraintAlignment = align;

            if (ctype == Constraint.Type.Fix)
            {
                cc.CreateConstraintReference(c1, c1, false, false, false);
            }
            else
            {
                Component c2 = FindComponentByName(p, Str(prm, "component2", ""));
                if (ctype == Constraint.Type.Bond)
                {
                    cc.CreateConstraintReference(c1, c1, false, false, false);
                    cc.CreateConstraintReference(c2, c2, false, false, false);
                }
                else
                {
                    bool axis1 = Bool(prm, "uses_axis1", ctype == Constraint.Type.Concentric || ctype == Constraint.Type.AlignLock);
                    bool axis2 = Bool(prm, "uses_axis2", ctype == Constraint.Type.Concentric || ctype == Constraint.Type.AlignLock);
                    NXObject g1 = ResolveConstraintGeom(c1, prm, "face_index1", "body_index1");
                    NXObject g2 = ResolveConstraintGeom(c2, prm, "face_index2", "body_index2");
                    cc.CreateConstraintReference(c1, g1, axis1, false, false);
                    cc.CreateConstraintReference(c2, g2, axis2, false, false);
                }

                if ((ctype == Constraint.Type.Distance || ctype == Constraint.Type.Angle) && prm.ContainsKey("value") && prm["value"] != null)
                {
                    cc.SetExpression(ExprStr(prm, "value", "0"));
                }
            }

            net.Solve();
            net.ApplyToModel();
            string status = cc.GetConstraintStatus().ToString();
            posr.ClearNetwork();
            posr.EndAssemblyConstraints();
            s.UpdateManager.DoUpdate(mark);
            FitViewSafe(p);

            return Ok(new Dictionary<string, object> {
                { "constraint_name", cc.Name },
                { "constraint_type", ctype.ToString() },
                { "status", status }
            });
        }
        catch
        {
            try { posr.ClearNetwork(); posr.EndAssemblyConstraints(); } catch { }
            throw;
        }
    }

    private static Dictionary<string, object> CmdAssemblyManage(Dictionary<string, object> prm)
    {
        var s = Session.GetSession();
        var uf = UFSession.GetUFSession();
        Part p = RequireWorkPart();
        string op = Str(prm, "operation", "").ToLowerInvariant();
        string compName = Str(prm, "component_name", "");

        if (op == "set_work_component")
        {
            PartLoadStatus ls;
            if (string.IsNullOrEmpty(compName))
                s.Parts.SetWorkComponent(null, out ls);
            else
                s.Parts.SetWorkComponent(FindComponentByName(p, compName), out ls);
            if (ls != null) ls.Dispose();
            return Ok(new Dictionary<string, object> {
                { "operation", op },
                { "work_part", s.Parts.Work != null ? s.Parts.Work.FullPath : null }
            });
        }

        if (op == "check_interference")
        {
            if (p.ComponentAssembly == null || p.ComponentAssembly.RootComponent == null)
                return Ok(new Dictionary<string, object> { { "interferences", new List<object>() } });

            Component[] comps = p.ComponentAssembly.RootComponent.GetChildren();
            var bodyTags = new List<KeyValuePair<string, Tag>>();
            foreach (Component c in comps)
            {
                if (c.IsSuppressed) continue;
                Part proto = c.Prototype as Part;
                if (proto == null) continue;
                foreach (Body b in GetSolidBodies(proto))
                {
                    NXObject occ = c.FindOccurrence(b);
                    if (occ != null) bodyTags.Add(new KeyValuePair<string, Tag>(c.DisplayName, occ.Tag));
                }
            }

            var hits = new List<Dictionary<string, object>>();
            for (int i = 0; i < bodyTags.Count; i++)
            {
                for (int j = i + 1; j < bodyTags.Count; j++)
                {
                    if (bodyTags[i].Key == bodyTags[j].Key) continue;
                    int[] res = new int[1];
                    uf.Modl.CheckInterference(bodyTags[i].Value, 1, new Tag[] { bodyTags[j].Value }, res);
                    // 1 = interfere, 2 = do not interfere, 3 = touch
                    if (res[0] == 1)
                    {
                        hits.Add(new Dictionary<string, object> {
                            { "component_a", bodyTags[i].Key },
                            { "component_b", bodyTags[j].Key },
                            { "result", "interference" }
                        });
                    }
                }
            }
            return Ok(new Dictionary<string, object> {
                { "checked_bodies", bodyTags.Count },
                { "interference_count", hits.Count },
                { "interferences", hits }
            });
        }

        var mark = s.SetUndoMark(Session.MarkVisibility.Visible, "MCP Assembly Manage: " + op);
        Component target = FindComponentByName(p, compName);
        if (op == "suppress")
        {
            target.Suppress();
        }
        else if (op == "unsuppress")
        {
            target.Unsuppress();
        }
        else if (op == "delete")
        {
            p.ComponentAssembly.RemoveComponent(target);
        }
        else if (op == "rename")
        {
            string newName = Str(prm, "new_name", "");
            if (string.IsNullOrEmpty(newName)) throw new ArgumentException("'new_name' required for rename.");
            target.SetName(newName);
        }
        else
        {
            throw new ArgumentException("Unsupported operation: " + op + " (use suppress, unsuppress, delete, rename, set_work_component, check_interference).");
        }

        s.UpdateManager.DoUpdate(mark);
        FitViewSafe(p);
        return Ok(new Dictionary<string, object> {
            { "operation", op },
            { "component", compName }
        });
    }
}
