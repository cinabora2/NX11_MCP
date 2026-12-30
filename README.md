# nx_mcp — Siemens NX 11.0 MCP Server

**Sıfır dış Python bağımlılığına** (pure Python stdlib) sahip, **yerel LLM'ler** (Ollama, LM Studio, llama.cpp, Open-WebUI, Cursor, Claude Desktop, Antigravity) için özel olarak optimize edilmiş canlı **Siemens NX 11.0** Model Context Protocol (MCP) sunucusu.

---

## Mimari & Neden Hızlı?

```
[Local LLM / MCP Client]
    │  MCP JSON-RPC 2.0 (stdio veya HTTP /mcp)
    ▼
[server.py — Pure Python stdlib]
    │  TCP 127.0.0.1:19876 (NDJSON, ~2–30 ms gecikme)
    ▼
[NxMcpBridge.dll — Canlı NX 11.0 UI-Thread Köprüsü]
    │  Control.Invoke -> NX 11.0 Ana UI Thread (NXOpen + NXOpen.UF)
    ▼
[Siemens NX 11.0 (ugraf.exe) — Canlı 3D Viewport]
```

- **Sıfır pip paketi**: Sunucu tamamen Python standart kütüphaneleri (`os`, `sys`, `json`, `socket`, `subprocess`, `http.server`, `threading`) ile çalışır.
- **Canlı 3D Viewport**: Model oluşturulurken NX 11.0 penceresinde anlık olarak görünür; her işlem NX `UndoMark` ile kaydedildiği için NX içinde `Ctrl+Z` ile geri alınabilir.
- **Çok Düşük Gecikme**: Her komutta `run_journal.exe` başlatmak (~10 sn) yerine NX 11.0 içinde sürekli çalışan yerli `.NET` UI-thread köprüsü kullanılır (uçtan uca MCP `stdio` ping: **min 2.2 ms, medyan ~30 ms**).
- **Yerel Modeller İçin Optimize Edilmiş Şemalar**:
  - Düz (flat) parametre yapısı, varsayılan milimetre (`mm`) ve Z-yukarı ekseni.
  - Akıllı kenar/yüzey seçicileri (`edge_filter: "vertical" | "top" | "bottom" | "circular"`, `face_filter: "top" | "largest_planar"`), böylece küçük yerel modeller B-rep ID tahmini yapmak zorunda kalmaz.
  - Kompakt JSON yanıtları ile bağlam penceresi (context window) tasarrufu.
  - Hem `stdio` hem `HTTP` (`/mcp`, `/tools`, `/health`) desteği.

---

## Hızlı Başlangıç

### 1. Köprüyü Derle (otomatik de yapılır)
Windows'un dahili 64-bit C# derleyicisini (`csc.exe`) ve NX 11.0'ın `NXBIN\managed\NXOpen*.dll` dosyalarını kullanır:
```powershell
python build_bridge.py
```

### 2. Doğrudan CLI ile Test Et
```powershell
python cli.py tools          # Tüm 30 aracı listele
python cli.py launch         # NX 11.0'ı MCP köprüsüyle başlat
python cli.py status         # Canlı bağlantı durumunu gör
python cli.py benchmark      # Gecikme testi yap
python cli.py call nx_new_part '{"path": "C:\\temp\\test.prt", "units": "mm"}'
python cli.py call nx_create_block '{"length": 100, "width": 50, "height": 25}'
```

### 3. Uçtan Uca Otomatik Test Paketi
Canlı NX 11.0'ı açar, MCP protokolünü (`stdio` + `HTTP`) ve tüm CAD araçlarını test edip temizler:
```powershell
python tests/test_end_to_end.py
```

### 4. (Opsiyonel) Masaüstü NX 11.0 İkonundan Otomatik Yükleme
NX 11.0'ı her zaman masaüstü kısayolundan açtığınızda MCP köprüsünün otomatik başlamasını isterseniz:
```powershell
python install_nx_startup.py install
# Kontrol:
python install_nx_startup.py status
# Geri almak için:
python install_nx_startup.py uninstall
```
> Not: `install_nx_startup.py` dosyasını çalıştırmasanız bile `server.py` (varsayılan `NX_MCP_AUTO_LAUNCH=1` ile) NX 11.0'ı proje içindeki izole `nx_startup` klasörüyle otomatik başlatabilir.

---

## Yerel Modeller & MCP İstemcileriyle Bağlantı

### A. LM Studio / Claude Desktop / Cursor / Antigravity (`stdio`)
`configs/lm_studio_mcp.json` veya `configs/claude_desktop.json` dosyasını istemcinizin MCP ayarına yapıştırın:
```json
{
  "mcpServers": {
    "nx11-mcp": {
      "command": "python",
      "args": ["C:\\Users\\Cinab\\Desktop\\Projeler\\nx_mcp\\server.py"],
      "env": {
        "NX_MCP_PORT": "19876",
        "NX_MCP_AUTO_LAUNCH": "1"
      }
    }
  }
}
```

### B. HTTP Sunucu Modu (Open-WebUI, Ollama, llama.cpp, Özel Python Agent'ları)
```powershell
python server.py --http --host 127.0.0.1 --port 8765
```
Sunulan uç noktalar:
- `POST http://127.0.0.1:8765/mcp` — Standart MCP JSON-RPC 2.0
- `GET  http://127.0.0.1:8765/tools` — OpenAI / Ollama uyumlu tool şemaları
- `GET  http://127.0.0.1:8765/health` — Sunucu & NX 11.0 bağlantı durumu

### C. Ollama ile Doğrudan Çalıştırma Örneği
```powershell
# Terminal 1:
python server.py --http --port 8765

# Terminal 2:
python configs/ollama_bridge_example.py --model qwen2.5-coder:7b "C:\temp\flans.prt dosyasini olustur, 80mm capinda 15mm yuksekliginde silindir yap, ortasina 30mm boydan boya delik ac ve STL olarak kaydet"
```

---

## Araç Kataloğu (35 Araç)

| Kategori | Araçlar |
|---|---|
| **Oturum & Parça (6)** | `nx_status`, `nx_launch`, `nx_new_part`, `nx_open_part`, `nx_save_part`, `nx_close_part` |
| **İnceleme, Ölçüm & Görünüm (5)** | `nx_inspect_part`, `nx_measure_mass_properties`, `nx_inspect_body_topology`, `nx_view_control` (PNG/JPEG ekran görüntüsü dahil), `nx_undo` |
| **Parametrik & Unsur Yönetimi (3)** | `nx_list_expressions`, `nx_set_expression` (tekli/toplu + otomatik güncelleme), `nx_manage_feature` (suppress/unsuppress/delete/rename) |
| **Katı Primitifler & Boolean (5)** | `nx_create_block`, `nx_create_cylinder`, `nx_create_cone`, `nx_create_sphere`, `nx_boolean` |
| **2D Eskiz & 3D Modelleme (3)** | `nx_create_sketch` (rect, circle, line, arc, polygon, polyline), `nx_extrude` (draft & symmetric), `nx_revolve` |
| **Mühendislik Detayları (5)** | `nx_edge_blend` (akıllı kenar filtreli), `nx_chamfer`, `nx_shell` (akıllı yüzey filtreli), `nx_create_hole` (basit, counterbore, countersink), `nx_transform_body` (translate, rotate, mirror, linear/circular pattern) |
| **Montaj (Assembly) & Kinematik (5)** | `nx_assembly_list`, `nx_assembly_add_component` (`position`, `rotation_deg`, `matrix_3x3`, `fix`), `nx_assembly_move_component` (çoklu bileşen 3B eksen/eklem döndürme), `nx_assembly_constrain` (`fix`, `touch`, `align`, `concentric`, `distance`, `parallel`, `perpendicular`, `angle`, `bond`, `align_lock`, `hinge`), `nx_assembly_manage` (`suppress`, `unsuppress`, `delete`, `rename`, `set_work_component`, `check_interference`) |
| **Dışa/İçe Aktarım & Scripting (3)** | `nx_export` (STL, STEP AP214/AP203, IGES, DXF, DWG, Parasolid `.x_t`), `nx_import` (STEP, IGES, Parasolid, `.prt` bileşen), `nx_run_nxopen_python` (canlı NX 11.0 içinde Python 3.4 NXOpen kodu çalıştırma) |

Ayrıca 5 MCP **Resource** (`nx://session/status`, `nx://part/summary`, `nx://part/expressions`, `nx://part/topology`, `nx://assembly/tree`) ve 4 MCP **Prompt** (`design_parametric_part`, `inspect_and_measure_part`, `prepare_for_3d_printing`, `modify_part_parameters`) dahildir.

---

## Ortam Değişkenleri

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `UGII_BASE_DIR` | `C:\Program Files\Siemens\NX 11.0` | NX 11.0 kurulum klasörü |
| `NX_MCP_HOST` | `127.0.0.1` | Köprü IP adresi |
| `NX_MCP_PORT` | `19876` | Köprü TCP portu |
| `NX_MCP_AUTO_LAUNCH` | `1` | NX kapalıysa ilk CAD çağrısında otomatik başlat (`0` ile kapatılır) |
| `NX_MCP_TIMEOUT` | `60` | Komut zaman aşımı (saniye) |
