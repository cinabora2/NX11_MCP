# Siemens NX 2412 / 2414 & Teamcenter Kurumsal Kurulum ve Optimizasyon Rehberi

Bu doküman, `nx_mcp` projesinin **`2414` branch**'inde Siemens **NX 2412 / 2414** (Continuous Release) ve **Teamcenter Managed Mode** ortamlarında karşılaşılan kurumsal kısıtlamaları **%100 resmi ve izinli Siemens NX / Teamcenter yöntemleriyle** aşmak üzere yapılan mimari değişiklikleri, kurulum adımlarını ve saha test kontrol listesini özetler.

---

## 1. NX 11.0 → NX 2412 / 2414 Temel Teknik Farklar

| Bileşen | NX 11.0 (`main` branch) | NX 2412 / 2414 (`2414` branch) | `nx_mcp` Çözümü |
|---|---|---|---|
| **.NET Runtime** | `.NET Framework 4.x` (`NXBIN\managed`) | **`.NET 8`** (`net8.0-windows`, `NXBIN\managed_core`) | `NxMcpBridge.cs` içinde `#if NET8_0_OR_GREATER` ile `System.Text.Json`, `#else` ile `JavaScriptSerializer`. `build_bridge.py` kurulu NX klasörünü algılayıp doğru derleyiciyi (`dotnet build` vs `csc.exe`) seçer. |
| **Gömülü Python** | Python 3.4 | **Python 3.11** (`3.11.9`) | `bridge/nx_mcp_journal_bridge.py` saf Python 3.11 ile tam uyumlu; `nx_run_nxopen_python` aktif Python sürümünü raporlar. |
| **Birim Arama** | `UnitCollection.FindObject(...)` | `FindObject` + `UnitCollection.GetBase(...)` | `FindUnit` yardımcısı önce `FindObject`, gerekirse sürümden bağımsız `GetBase("Area"\|"Volume"\|"Mass"\|"Length")` kullanır. |
| **STEP/IGES `.def` Yolu** | `STEP214UG\ugstep214.def` | `STEP214UG\...` veya `TRANSLATORS\step214\...` | Her iki yol sırayla kontrol edilir. |
| **Parça Yönetimi** | Native dosya yolları (`C:\...\part.prt`) | Teamcenter Managed Mode (`@DB/ItemID/Rev`, `NXOpen.PDM`) | `UFSession.UF.IsUgmanagerActive()` algılaması + `PartOperationCreateBuilder` + `SmartSaveContext`/`SmartSaveBuilder` + `UFUgmgr`. |

---

## 2. Kurumsal Teamcenter Ortamındaki 4 Bloklama ve Resmi Çözümleri

Kurumsal Teamcenter iş istasyonlarında MCP sunucularının çalışmasını engelleyen 4 ana bloklama, hiçbir güvenlik politikasını veya lisans kontrolünü ihlal etmeden **Siemens'in resmi yollarıyla** çözülmüştür:

### Bloklama 1: İmzasız DLL / `dotnet_author` Lisansı Olmaması
- **Sorun:** NX 2412/2414'te derlenmiş `.NET` DLL eklentileri, makinede `dotnet_author` geliştirici lisansı veya `SignDotNet.exe` ile imzalanmış ikili dosya yoksa NX tarafından yüklenmez ("Failed to load unsigned image").
- **Resmi Çözüm:** **`bridge/nx_mcp_journal_bridge.py`** — Sıfır derleme, sıfır imzalama ve sıfır `dotnet_author` lisansı gerektiren saf Python 3.11 Journal Köprüsü. NX içinde **`Menu → Tools → Automation → Journal → Play` (`Alt+F8`)** ile çalıştırılır. Win32 `PeekMessageW`/`DispatchMessageW` döngüsü sayesinde NX arayüzünü kilitlemeden arka planda MCP isteklerini karşılar.
- **Opsiyonel DLL Yolu:** Eğer iş istasyonunda `dotnet_author` lisansınız varsa `python build_bridge.py --sign` komutu `.NET 8` DLL'ini derleyip Siemens `SignDotNet.exe` aracıyla imzalayabilir.

### Bloklama 2: Kurumsal Firewall / EDR'nin `127.0.0.1` TCP Portunu Engellemesi
- **Sorun:** Bazı kurumsal güvenlik yazılımları NX process'inin (`ugraf.exe`) yerel TCP portu açmasını (`bind`/`listen`) veya başka bir sürecin bu porta bağlanmasını engelleyebilir.
- **Resmi Çözüm:** **Sıfır-Soket Atomik File-IPC Taşıması (`--transport file_ipc` veya `auto`)**.
  - Her iki köprü (Python Journal ve C# DLL) hem TCP hem de `%LOCALAPPDATA%\nx_mcp_ipc` klasörünü aynı anda dinler.
  - TCP portu güvenlik duvarı tarafından engellenirse köprü çökmez, sessizce yalnızca File-IPC ile çalışmaya devam eder.
  - `nx_mcp/client.py` varsayılan `auto` modunda TCP kapalıysa `bridge_heartbeat.json` dosyasını görüp otomatik olarak File-IPC'ye geçer.
  - Tüm dosya yazımları `.tmp` → `os.replace()` atomik taşıma ile yapılır; kısmi okuma veya yarış durumu oluşmaz.

### Bloklama 3: `Program Files` Yazma Koruması & Teamcenter Başlatıcısının `UGII_USER_DIR` Üzerine Yazması
- **Sorun:** Admin yetkisi olmadan `C:\Program Files\Siemens\...` içine dosya kopyalanamaz ve Teamcenter Rich Client / Active Workspace kendi ortam değişkenleriyle NX'i açtığı için dışarıdan `ugraf.exe` başlatmak Teamcenter oturumunu bozar.
- **Resmi Çözüm:**
  - `nx_mcp` klasörü tamamen kullanıcının kendi klasöründe (ör. `C:\Users\<kullanici>\nx_mcp`) durur; admin yetkisi veya `Program Files` değişikliği gerekmez.
  - `nx_mcp/config.py`, `TC_ROOT`, `TC_DATA`, `FMS_HOME`, `UGII_UGMGR_HTTP_URL`, `UGII_UGMGR_COMMUNICATION` veya `TCCS_ENV_NAME` değişkenlerinden herhangi biri mevcutsa `auto_launch` özelliğini otomatik olarak **kapatır (`False`)**.
  - Kullanıcı NX'i her zamanki Teamcenter başlatıcısından açar, ardından `Alt+F8` ile journal köprüsünü çalıştırarak mevcut doğrulanmış Teamcenter oturumuna bağlanır.

### Bloklama 4: Teamcenter Managed Mode'da Yerel Yolların Reddedilmesi & Read-Only/Released Kilitleri
- **Sorun:** Managed Mode aktifken `s.Parts.NewDisplay("C:\temp\a.prt")` veya doğrudan `p.Save()` çağrıları Teamcenter kurallarına takılır; ayrıca serbest bırakılmış (Released) veya başkası tarafından Check-Out yapılmış parçalar değiştirilemez.
- **Resmi Çözüm:**
  - Köprü `UFSession.UF.IsUgmanagerActive()` ile Managed Mode'u algılar.
  - **Parça açma / montaja ekleme:** `@DB/ItemID/Rev` formatı ve doğrudan `item_id` + `revision` parametreleri desteklenir (`nx_open_part`, `nx_assembly_add_component`, `nx_import`).
  - **Yeni parça oluşturma:** `nx_tc_create_item` (ve Teamcenter modundayken `nx_new_part`) resmi `NXOpen.PDM.PartOperationCreateBuilder` + `FileNew.SetPartOperationCreateBuilder(...)` zincirini kullanır; şirketin BMIDE isimlendirme ve otomatik ID kurallarına uyar.
  - **Kaydetme:** `nx_save_part` Teamcenter modunda `NXOpen.PDM.SmartSaveContext` + `CreateSmartSaveBuilderWithContext` (eski sürümlerde `CreateSmartSaveBuilder`) kullanır.
  - **Kilit / Yetki Saygısı:** `nx_tc_status` parçanın `is_read_only` durumunu ve `DB_PART_NO`, `DB_PART_REV`, `DB_PART_NAME`, `DB_PART_TYPE` özniteliklerini raporlar. Parça Read-Only/Released ise LLM'ye kullanıcıdan Teamcenter'da **Check-Out** veya **Revise** yapmasını istemesi için açık `hint` döner.

---

## 3. Yerel LLM İçin Profil Seçimi (Token & Doğruluk Optimizasyonu)

Küçük/orta boyutlu yerel modellerde 39 aracın tamamını göndermek bağlam penceresini doldurup yanlış tool seçimine yol açabilir. `--profile` bayrağıyla model boyutunuza göre optimize edin:

| Model Boyutu (Örnekler) | Önerilen `--profile` | Araç Sayısı | Açıklama |
|---|---|---|---|
| **7B – 8B** (`qwen2.5-coder:7b`, `llama3.1:8b`) | `core` | **14** | Temel inceleme, kütle ölçümü, basit modelleme, STL/STEP dışa aktarım |
| **14B** (`qwen2.5-coder:14b`, `mistral-nemo`) | `teamcenter` | **26** | Teamcenter PDM (4) + inceleme + modelleme + montaj temelleri |
| **14B – 32B** (Native modelleme) | `modeling` | **29** | Tüm 2D/3D katı modelleme ve mühendislik detay araçları |
| **32B+** (`qwen2.5-coder:32b`, `deepseek`, frontier) | `full` | **39** | Tüm Teamcenter + Modelleme + Montaj + NXOpen Python 3.11 |

---

## 4. Kurumsal Makinede Adım Adım İlk Test Kontrol Listesi

Bu projeyi (tüm `nx_mcp` klasörünü) internet olmayan iç ağdaki NX 2414 + Teamcenter makinesine taşıdığınızda sırasıyla şu adımları uygulayın:

1. **Çevrimdışı sağlık testi (NX açmadan):**
   ```powershell
   cd <nx_mcp_klasoru>
   python tests\test_offline_2414.py
   ```
   Beklenen çıktı: `ALL 5 NX 2414 + TEAMCENTER OFFLINE VERIFICATION SUITES PASSED!`

2. **NX 2414'ü Teamcenter üzerinden normal açın**, test için kendi `:Newstuff` klasörünüzde bir parçayı açın (veya boş oturumda bırakın).

3. **Python Journal Köprüsünü başlatın:**
   - NX içinde **`Alt+F8`** → `bridge\nx_mcp_journal_bridge.py` → **Run**.
   - Listing Window'da şunları doğrulayın:
     - `Python : 3.11.x`
     - `Teamcenter : MANAGED MODE`
     - `TCP : 127.0.0.1:19876` (veya firewall engellediyse `disabled (using File-IPC)`)
     - `File-IPC : C:\Users\<siz>\AppData\Local\nx_mcp_ipc`

4. **CLI ile canlı doğrulama (yeni bir PowerShell penceresinde):**
   ```powershell
   python cli.py status
   python cli.py tc-status
   python cli.py call nx_tc_search "{}"
   ```
   - Eğer firewall uyarısı veya TCP zaman aşımı görürseniz doğrudan File-IPC'yi zorlayın:
     ```powershell
     python cli.py --transport file_ipc status
     python cli.py --transport file_ipc tc-status
     ```

5. **Güvenli okuma & ölçüm testi (Teamcenter verisine yazmadan):**
   ```powershell
   python cli.py call nx_inspect_part "{}"
   python cli.py call nx_measure_mass_properties "{}"
   python cli.py call nx_tc_export_native '{"format": "step", "output_path": "C:\\temp\\tc_test.stp"}'
   ```

6. **Yeni Teamcenter parça oluşturma & SmartSave testi (isteğe bağlı, `:Newstuff` klasöründe):**
   ```powershell
   python cli.py call nx_tc_create_item '{"item_type": "Item", "folder": ":Newstuff", "units": "mm"}'
   python cli.py call nx_create_block '{"length": 50, "width": 40, "height": 20}'
   python cli.py call nx_save_part "{}"
   ```
   > **Not:** Şirketinizin BMIDE kurallarına göre `item_type` (`Item`, `Design`, şirket özel tipi) veya `template` (`@DB/model-plain-1-mm-template/A` gibi) adını belirtmeniz gerekebilir.

7. **Yerel LLM'i bağlayın:**
   - **LM Studio / Cline / Cursor (`stdio`):** `configs\nx2414_teamcenter_mcp.json` içindeki yolu kendi `nx_mcp` klasörünüze göre güncelleyin.
   - **Ollama / Open-WebUI (`HTTP`):**
     ```powershell
     python server.py --http --port 8765 --profile teamcenter --transport auto --no-auto-launch
     ```

8. **İşiniz bitince köprüyü temizce durdurun:**
   ```powershell
   python cli.py stop-bridge
   ```
   *(Alternatif olarak `%LOCALAPPDATA%\nx_mcp_ipc\STOP` adında boş bir dosya oluşturmanız da köprüyü anında temizce kapatır.)*

---

## 5. Sık Karşılaşılan Durumlar & Çözümleri

- **`nx_tc_create_item` "Mandatory attribute missing" hatası verirse:** Kurumunuzun BMIDE yapılandırmasında ek zorunlu öznitelikler (ör. proje kodu, malzeme) olabilir. Bu durumda kullanıcı parçayı NX arayüzünden normal `File → New` ile açıp, modelleme/inceleme işlemlerini MCP üzerinden sürdürebilir.
- **NX arayüzü journal çalışırken hafif yavaşlarsa:** `bridge/nx_mcp_journal_bridge.py` içindeki `time.sleep(0.015)` değerini `0.025` yapabilirsiniz; etkileşim hızı ile CPU kullanımı dengelenir.
- **`dotnet_author` lisansınız varsa ve DLL köprüsüne geçmek isterseniz:**
  ```powershell
  python build_bridge.py --force --sign
  ```
  Derlenen `.NET 8` `NxMcpBridge.dll` dosyası hem TCP hem File-IPC hem de Teamcenter PDM araçlarını aynı şekilde destekler.
