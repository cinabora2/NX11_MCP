# nx_mcp — Siemens NX 2412 / 2414 & Teamcenter MCP Server (`2414` Branch)

**Sıfır dış Python bağımlılığına** (100% pure Python stdlib) sahip, dışa kapalı kurumsal ağlar, **Teamcenter Managed Mode** ve **yerel LLM'ler** (Ollama, LM Studio, llama.cpp, Open-WebUI, Cline, Cursor, Antigravity) için optimize edilmiş canlı **Siemens NX 2412 / 2414** (ve geriye dönük **NX 11.0**) Model Context Protocol (MCP) sunucusu.

> **Teamcenter & NX 2414 Kurulum / Sorun Giderme Rehberi:** Detaylı kurumsal kurulum, 4 bloklama çözümü, güvenli Teamcenter iş akışı ve test kontrol listesi için [README_NX2414_TEAMCENTER.md](README_NX2414_TEAMCENTER.md) dosyasına bakın.

---

## Yerel LLM / Coding Agent İçin Otomatik Kurulum Talimatı

> **Kullanıcıya Not:** Başka bir bilgisayarda bu klasörü açıp yerel LLM'e / ajana *"README.md dosyasını oku ve nx_mcp kurulumunu yap"* demeniz yeterlidir. Aşağıdaki blok, ajanın tek başına yapabileceği adımları ve sizden isteyeceği tek GUI adımını açıkça tarif eder.

```text
[AGENT KURULUM PROTOKOLU — BU ADIMLARI SIRAYLA UYGULA]
1. Bu proje %100 Python standart kutuphanesidir (pip install YAPMA, internet gerekmez).
2. Proje kok dizinini tespit et (<ROOT>) ve Python 3.8+ yolunu bul:
   - Once `python --version` dene.
   - Yoksa `%UGII_BASE_DIR%\NXBIN\python\python.exe` (veya `C:\Program Files\Siemens\NX2414\NXBIN\python\python.exe` / `NX2412`) kullan.
3. Cevrimdisi saglik testini calistir:
   `python "<ROOT>\tests\test_offline_2414.py"`
   -> "ALL 5 NX 2414 + TEAMCENTER OFFLINE VERIFICATION SUITES PASSED!" cikmalidir.
4. Kullanicinin MCP istemcisi (LM Studio / Cline / Cursor / Claude Desktop) icin
   `<ROOT>\configs\nx2414_teamcenter_mcp.json` dosyasindaki `server.py` yolunu `<ROOT>\server.py`
   ile guncelle (veya Ollama / Open-WebUI kullaniliyorsa HTTP sunucusunu su komutla baslat:
   `python "<ROOT>\server.py" --http --host 127.0.0.1 --port 8765 --profile teamcenter --transport auto --no-auto-launch`).
5. Kullaniciya SADECE su tek GUI adimini yapmasini soyle ve onayini bekle:
   - Teamcenter uzerinden NX 2414'u normal ac.
   - NX icinde `Alt+F8` (Menu -> Tools -> Automation -> Journal -> Play) tuslarina bas.
   - `<ROOT>\bridge\nx_mcp_journal_bridge.py` dosyasini secip Run tikla.
   - Listing Window'da `[NX_MCP] Python Journal Bridge ACTIVE` yazisini gorunce haber ver.
6. Kullanici hazir dediginde canli baglantiyi dogrula:
   - `python "<ROOT>\cli.py" status`
   - `python "<ROOT>\cli.py" tc-status`
   - Eger TCP baglantisi firewall tarafindan engellenirse HIC TAKILMA, dogrudan
     `--transport file_ipc` ile tekrarla ve MCP config'te `--transport` degerini `file_ipc` yap.
7. Kurallar:
   - Teamcenter Managed Mode aktifse her zaman once `nx_tc_status` kontrol et.
   - `is_read_only: true` veya Released parcalarda zorlama yapma; kullanicidan Teamcenter'da
     Check-Out veya Revise yapmasini iste.
   - Is bitince kopruyu `python "<ROOT>\cli.py" stop-bridge` ile temizce kapat.
```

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

## Gereksinimler

- **Python 3.8 veya üstü** (sıfır dış paket — `pip install` gerekmez, internetsiz iç ağda doğrudan çalışır).
  - *İpucu:* Hedef PC'de sistem Python'u hiç kurulu değilse, NX 2414'ün kendi gömülü Python'u (`%UGII_BASE_DIR%\NXBIN\python\python.exe`) doğrudan kullanılabilir.
- **Siemens NX 2412 / 2414** (Teamcenter Managed Mode veya Native) — veya **NX 11.0** (Native).
- **Yerel LLM İstemcisi:** Tool-calling (function calling) destekleyen bir model (örn. `qwen2.5-coder:14b/32b`, `qwen3`, `llama3.1:8b+`) + LM Studio / Ollama / Open-WebUI / Cline / Cursor.

---

## Adım Adım Çalıştırma Rehberi (NX 2414 + Teamcenter)

### Adım 1: Projeyi Hedef Bilgisayara Alın
Projeyi (`2414` branch'i) USB / iç ağ / git üzerinden hedef bilgisayarda kullanıcı klasörünüze veya Masaüstüne koyun (admin yetkisi veya `Program Files` izni **gerekmez**):
```powershell
# Git ile çekiyorsanız:
git clone <repo_url> C:\Users\<kullanici>\Desktop\nx_mcp
cd C:\Users\<kullanici>\Desktop\nx_mcp
git checkout 2414
```
*(Klasörü doğrudan kopyaladıysanız sadece o klasöre `cd` ile girmeniz yeterli.)*

### Adım 2: Çevrimdışı Sağlık Testini Çalıştırın (Opsiyonel ama Önerilir)
NX'i açmadan önce Python ve tüm bileşenlerin sorunsuz çalıştığını doğrulayın:
```powershell
python tests\test_offline_2414.py
```
`ALL 5 NX 2414 + TEAMCENTER OFFLINE VERIFICATION SUITES PASSED!` çıktısını görmelisiniz.

### Adım 3: NX 2414'ü Teamcenter Üzerinden Normal Şekilde Açın
Kurumsal başlatıcınız (Teamcenter Rich Client / Active Workspace) ile her zamanki gibi oturum açıp NX 2414'ü başlatın.
- Mevcut bir parçayı düzenleyecekseniz Teamcenter'da **Check-Out** (yazılabilir) durumda olduğundan emin olun.

### Adım 4: NX İçinde MCP Köprüsünü Başlatın (1 Tık, Lisanssız / İmzasız)
1. NX 2414 penceresinde **`Alt+F8`** tuşlarına basın (veya **Menu → Tools → Automation → Journal → Play**).
2. `nx_mcp\bridge\nx_mcp_journal_bridge.py` dosyasını seçip **Run** butonuna tıklayın.
3. Açılan **Listing Window** penceresinde şu bilgiyi gördüğünüzde köprü hazırdır:
   ```text
   [NX_MCP] Python Journal Bridge ACTIVE (Zero-License Mode)
     Teamcenter : MANAGED MODE
     TCP        : 127.0.0.1:19876  (veya firewall engellediyse: disabled (using File-IPC))
     File-IPC   : C:\Users\<kullanici>\AppData\Local\nx_mcp_ipc
   ```

### Adım 5: Bağlantıyı CLI ile Doğrulayın
Yeni bir PowerShell penceresinde proje klasörüne girip test edin:
```powershell
python cli.py status
python cli.py tc-status
```
- Kurumsal güvenlik duvarı yerel TCP portunu engelliyorsa `auto` mod otomatik olarak **File-IPC**'ye düşer. Doğrudan soketsiz modu zorlamak için:
  ```powershell
  python cli.py --transport file_ipc status
  python cli.py --transport file_ipc tc-status
  ```

### Adım 6: Yerel LLM / MCP İstemcisini Bağlayın

#### Seçenek A — LM Studio / Cline / Cursor / Antigravity (`stdio` Modu)
[`configs/nx2414_teamcenter_mcp.json`](configs/nx2414_teamcenter_mcp.json) dosyasındaki `server.py` yolunu hedef PC'deki gerçek yola göre güncelleyip istemcinizin MCP ayarlarına yapıştırın:
```json
{
  "mcpServers": {
    "nx2414-teamcenter": {
      "command": "python",
      "args": [
        "C:\\Users\\<kullanici>\\Desktop\\nx_mcp\\server.py",
        "--profile", "teamcenter",
        "--transport", "auto",
        "--no-auto-launch"
      ]
    }
  }
}
```
> **Firewall TCP'yi tamamen kapatıyorsa:** `"--transport", "file_ipc"` kullanın.
> **Sistem Python'u yoksa:** `"command"` alanına `"C:\\Program Files\\Siemens\\NX2414\\NXBIN\\python\\python.exe"` yazabilirsiniz.

#### Seçenek B — Ollama / Open-WebUI / Yerel GPU Sunucusu (`HTTP` Modu)
Terminal 1 — MCP HTTP sunucusunu başlatın:
```powershell
python server.py --http --host 127.0.0.1 --port 8765 --profile teamcenter --transport auto --no-auto-launch
```
Sunulan uç noktalar:
- `POST http://127.0.0.1:8765/mcp` — Standart MCP JSON-RPC 2.0
- `GET  http://127.0.0.1:8765/tools` — OpenAI / Ollama uyumlu araç şemaları
- `GET  http://127.0.0.1:8765/health` — Sunucu, profil, taşıma ve NX bağlantı durumu

Terminal 2 — Örnek Ollama ajanı ile doğrudan komut gönderme:
```powershell
python configs\ollama_bridge_example.py --model qwen2.5-coder:14b "Aktif Teamcenter parcasini incele, kutle ozelliklerini raporla ve C:\temp\parca.stp olarak disa aktar"
```

#### Model Boyutuna Göre Önerilen `--profile` Seçimi
- **7B – 8B modeller:** `--profile core` (14 temel araç — minimum token)
- **14B modeller (Teamcenter):** `--profile teamcenter` (26 araç — önerilen)
- **14B – 32B (Native CAD):** `--profile modeling` (29 araç)
- **32B+ / büyük modeller:** `--profile full` (39 araç)

### Adım 7: İşiniz Bitince Köprüyü Temizce Durdurun
NX 2414'ü kapatmadan önce veya işiniz bittiğinde köprüyü durdurmak için:
```powershell
python cli.py stop-bridge
```
*(Alternatif: `%LOCALAPPDATA%\nx_mcp_ipc` içine `STOP` adında boş bir dosya oluşturmanız da köprüyü anında temizce kapatır.)*

---

## Native Mod Çalıştırma (Teamcenter'sız NX 11.0 / 2414)

Teamcenter olmayan yerel bir iş istasyonunda (ör. NX 11.0 veya Native NX 2414) hem `Alt+F8` Python Journal köprüsünü hem de derlenmiş `.NET` DLL köprüsünü kullanabilirsiniz:
```powershell
# 1. C# köprüsünü kurulu NX sürümüne göre otomatik derle (.NET 8 veya .NET 4.x):
python build_bridge.py --force
# (Author lisansınız varsa imzalamak için: python build_bridge.py --force --sign)

# 2. NX'i MCP köprüsüyle başlat ve kontrol et:
python cli.py launch
python cli.py status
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
