# nx_mcp — Siemens NX 2412 / 2414 & Teamcenter MCP Server (`2414` Branch)

**Sıfır dış Python bağımlılığına** (100% pure Python stdlib) sahip, dışa kapalı kurumsal ağlar, **Teamcenter Managed Mode** ve **yerel LLM'ler** (Ollama, LM Studio, llama.cpp, Open-WebUI, Cline, Cursor, Antigravity) için optimize edilmiş canlı **Siemens NX 2412 / 2414** (ve geriye dönük **NX 11.0**) Model Context Protocol (MCP) sunucusu.

> **Teamcenter & NX 2414 Kurulum / Sorun Giderme Rehberi:** Detaylı kurumsal kurulum, 4 bloklama çözümü, güvenli Teamcenter iş akışı ve test kontrol listesi için [README_NX2414_TEAMCENTER.md](README_NX2414_TEAMCENTER.md) dosyasına bakın.

---

## Mimari: Çift Köprü & Çift Taşıma (Dual-Bridge & Dual-Transport)

```
[Local LLM / MCP Client]  (--profile core | teamcenter | modeling | full)
    │  MCP JSON-RPC 2.0 (stdio veya HTTP /mcp)
    ▼
[server.py — Pure Python stdlib]
    │  Otomatik Taşıma Seçimi (--transport auto | tcp | file_ipc)
    ├── 1) Loopback TCP 127.0.0.1:19876 (düşük gecikme)
    └── 2) Sıfır-Soket Atomik File-IPC (%LOCALAPPDATA%\nx_mcp_ipc) — Firewall korumalı!
    ▼
[Seçenek A — ÖNERİLEN (Kurumsal/Teamcenter): bridge/nx_mcp_journal_bridge.py]
    │  NX içinde Alt+F8 (Journal -> Play) | Lisanssız, imzasız, derlemesiz, admin gerektirmez!
[Seçenek B — Opsiyonel (Yüksek Hız / Author Lisanslı): NxMcpBridge.dll]
    │  NX 2412/2414 (.NET 8 net8.0-windows) veya NX 11.0 (.NET Framework 4.x)
    ▼
[Siemens NX 2412 / 2414 (Teamcenter Managed Mode veya Native)]
```

---

## `2414` Branch Yenilikleri

1. **Sıfır-Lisans / Sıfır-İmza Python 3.11 Journal Köprüsü** (`bridge/nx_mcp_journal_bridge.py`):
   - Kurumsal makinelerde `dotnet_author` lisansı, DLL imzalama (`SignDotNet.exe`), `Program Files` yazma yetkisi veya admin hakları olmadan **resmi NX Journal oynatma (`Alt+F8`)** üzerinden 39 aracın tamamını canlı çalıştırır.
2. **Firewall Korumalı Sıfır-Soket File-IPC Taşıması** (`--transport auto | file_ipc`):
   - Kurumsal güvenlik duvarı `127.0.0.1:19876` yerel soketini engellese bile, `%LOCALAPPDATA%\nx_mcp_ipc` klasörü üzerinden atomik dosya değişimiyle kesintisiz iletişim kurar.
3. **Çift Runtime C# Köprüsü** (`bridge/NxMcpBridge.cs` + `bridge/NxMcpBridge.csproj` + `build_bridge.py`):
   - NX 2412/2414 (`NXBIN\managed_core` → `.NET 8`, `System.Text.Json`) ve NX 11.0 (`NXBIN\managed` → `.NET Framework 4.x`, `JavaScriptSerializer`) otomatik algılanıp derlenir; opsiyonel `--sign` bayrağı `SignDotNet.exe` ile imzalama desteği sunar.
4. **Tam Teamcenter Managed Mode Desteği** (`NXOpen.PDM` + `UFSession.UF.IsUgmanagerActive` + `UFSession.Ugmgr`):
   - 4 yeni Teamcenter PDM aracı: `nx_tc_status`, `nx_tc_search`, `nx_tc_create_item`, `nx_tc_export_native`.
   - `@DB/ItemID/Rev` ve `item_id` + `revision` desteği (`nx_open_part`, `nx_assembly_add_component`, `nx_import`).
   - `PartOperationCreateBuilder` + `FileNew.SetPartOperationCreateBuilder` ile BMIDE kurallarına uyumlu yeni parça oluşturma; `SmartSaveContext` + `SmartSaveBuilder` ile Teamcenter güvenli kaydetme.
   - Read-Only / Released / Check-Out kilitlerini **asla atlamaz**, açık yönlendirme mesajıyla kullanıcıya bildirir.
   - Teamcenter ortam değişkenleri (`TC_ROOT`, `TC_DATA`, `FMS_HOME`, `UGII_UGMGR_HTTP_URL` vb.) algılandığında `auto_launch` otomatik olarak kapanır; mevcut oturum açılmış Teamcenter NX penceresine bağlanır.
5. **Yerel LLM Araç Profilleri (`--profile`)**:
   - `core` (**14 araç**) — 7B–8B küçük modeller için minimum token tüketimi.
   - `teamcenter` (**26 araç**) — Teamcenter + modelleme + montaj için ideal profil (14B modeller).
   - `modeling` (**29 araç**) — Native CAD modelleme profili.
   - `full` (**39 araç**) — Tüm yetenekler (32B+ veya frontier modeller).

---

## Hızlı Başlangıç (NX 2414 + Teamcenter)

### Adım 1: NX 2414'ü Teamcenter üzerinden normal şekilde açın
Kurumsal başlatıcınız (Teamcenter Rich Client / Active Workspace) ile her zamanki gibi oturum açıp NX 2414'ü başlatın.

### Adım 2: Köprüyü NX içinde çalıştırın (1 tık, lisanssız)
1. NX menüsünden: **Menu → Tools → Automation → Journal → Play** (veya **`Alt+F8`**)
2. `nx_mcp\bridge\nx_mcp_journal_bridge.py` dosyasını seçip **Run** tıklayın.
3. Listing Window'da `[NX_MCP] Python Journal Bridge ACTIVE` mesajını gördüğünüzde NX hazırdır.

### Adım 3: Bağlantıyı test edin
```powershell
python cli.py status
python cli.py tc-status
```
Köprüyü NX içinden temizce durdurmak için:
```powershell
python cli.py stop-bridge
```

### Adım 4: Yerel LLM / MCP İstemcisini bağlayın
Hazır konfigürasyon: [`configs/nx2414_teamcenter_mcp.json`](configs/nx2414_teamcenter_mcp.json)
```powershell
# HTTP modu (Ollama / Open-WebUI / yerel GPU sunucusu):
python server.py --http --port 8765 --profile teamcenter --transport auto --no-auto-launch
```

---

## Çevrimdışı Doğrulama (NX 2414 Kurulu Olmadan)

```powershell
python tests/test_offline_2414.py
```

---

## Araç Kataloğu (39 Araç)

| Kategori | Araçlar |
|---|---|
| **Teamcenter PDM (4)** | `nx_tc_status`, `nx_tc_search`, `nx_tc_create_item`, `nx_tc_export_native` |
| **Oturum & Parça (6)** | `nx_status`, `nx_launch`, `nx_new_part`, `nx_open_part`, `nx_save_part`, `nx_close_part` |
| **İnceleme, Ölçüm & Görünüm (5)** | `nx_inspect_part`, `nx_measure_mass_properties`, `nx_inspect_body_topology`, `nx_view_control`, `nx_undo` |
| **Parametrik & Unsur Yönetimi (3)** | `nx_list_expressions`, `nx_set_expression`, `nx_manage_feature` |
| **Katı Primitifler & Boolean (5)** | `nx_create_block`, `nx_create_cylinder`, `nx_create_cone`, `nx_create_sphere`, `nx_boolean` |
| **2D Eskiz & 3D Modelleme (3)** | `nx_create_sketch`, `nx_extrude`, `nx_revolve` |
| **Mühendislik Detayları (5)** | `nx_edge_blend`, `nx_chamfer`, `nx_shell`, `nx_create_hole`, `nx_transform_body` |
| **Montaj (Assembly) & Kinematik (5)** | `nx_assembly_list`, `nx_assembly_add_component`, `nx_assembly_move_component`, `nx_assembly_constrain`, `nx_assembly_manage` |
| **Dışa/İçe Aktarım & Scripting (3)** | `nx_export`, `nx_import`, `nx_run_nxopen_python` (Python 3.11 / 3.4) |

Ayrıca 6 MCP **Resource** (`nx://session/status`, `nx://teamcenter/status`, `nx://part/summary`, `nx://part/expressions`, `nx://part/topology`, `nx://assembly/tree`) ve 4 MCP **Prompt** (`design_parametric_part`, `inspect_and_measure_part`, `prepare_for_3d_printing`, `teamcenter_edit_workflow`) dahildir.

---

## Ortam Değişkenleri

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `UGII_BASE_DIR` | Otomatik (`NX2414`/`NX2412`/…/`NX 11.0`) | NX kurulum dizini |
| `NX_MCP_TRANSPORT` | `auto` | `auto`, `tcp` veya `file_ipc` |
| `NX_MCP_IPC_DIR` | `%LOCALAPPDATA%\nx_mcp_ipc` | Sıfır-soket File-IPC klasörü |
| `NX_MCP_PROFILE` | `full` | Yerel LLM profili (`core`, `teamcenter`, `modeling`, `full`) |
| `NX_MCP_PORT` | `19876` | Köprü TCP portu |
| `NX_MCP_AUTO_LAUNCH` | Native: `1`, Teamcenter: `0` | Teamcenter algılandığında güvenli şekilde otomatik `0` olur |
| `NX_MCP_TIMEOUT` | `60` | Komut zaman aşımı (saniye) |
