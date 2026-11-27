# Mimari Kararlar (Decisions)

Bu sayfa projede alınan teknik kararları, gerekçelerini ve reddedilen seçenekleri kayıt altına alır. Genel yapı için [[index]] ve [[architecture]], tarihçe için [[log]] sayfasına bakın.

## Karar 1: Üçüncü Taraf Hazır Yazılımlar (Spacedesk / Scrcpy) Yerine Özel Yerel Yazılım
- **Seçilen:** Kendi özel, %100 yerel (`127.0.0.1`) açık kaynaklı Windows Host + Android İstemci yazılımımız.
- **Neden:** Üçüncü taraf kapalı kaynaklı ekran paylaşım yazılımlarının (örn. Spacedesk) ekran verilerini kaydetme/telemetri riski taşıması.
- **Reddedilen Seçenek:** Kapalı kaynaklı ticari ekran aktarım sürücüleri.

## Karar 2: İletişim Katmanı Olarak USB + ADB Reverse TCP Tüneli
- **Seçilen:** USB kablosu üzerinden `adb reverse tcp:8765 tcp:8765` ile `127.0.0.1` loopback tüneli.
- **Neden:** Wi-Fi ağına çıkmadan kablo hızında düşük gecikme sağlar, yerel ağdaki diğer cihazların ekran akışına erişmesini fiziksel ve yazılımsal olarak engeller, özel USB sürücüsü imzalama maliyetini ortadan kaldırır.
- **Reddedilen Seçenek:** Wi-Fi (`0.0.0.0`) üzerinden açık port yayını (hem gecikme/parazit hem de yerel ağ gizlilik riski nedeniyle reddedildi).

## Karar 3: Seçenek 1 Mimarisi (Python Host + Binary WebSocket + Tam Ekran HTML5 Canvas/Touch İstemcisi)
- **Seçilen:** Windows tarafında Python (`mss` + `Pillow` + `aiohttp` + Win32 `SendInput`), Android tablet tarafında USB tünelinden beslenen sıfır kurulumlu Tam Ekran HTML5 Canvas + Pointer Events istemcisi.
- **Neden:** Yan ekran, terminal izleme, kod/doküman okuma ve video izleme senaryoları için Android Studio/SDK derleme yükü olmadan hızlı, şeffaf ve dokunmatik destekli çözüm sunar. Durağan ekranlarda kare farkı (delta) kontrolü ile CPU tüketimi sıfıra yakın tutulur.
- **Reddedilen Seçenek:** C++/Rust UMDF sıfırdan sürücü + Native Kotlin APK (ilk aşamada EV Code Signing ve ağır Android SDK bağımlılığı getirdiği için reddedildi; 3. sanal ekran için açık kaynaklı imzalı VDD kullanılmasına karar verildi).

## Karar 5: İki Aşamalı Thread Hattı, Host/Origin Bekçisi ve Tek İstemci
- **Seçilen:** `StreamServer` yakalamayı (GDI, thread'e bağlı `mss`) ve JPEG kodlamayı iki ayrı tek-işçili `ThreadPoolExecutor`'da çalıştırır; event loop yalnızca WebSocket G/Ç ve dokunmatik mesajlarını işler. Her HTTP/WS isteğinde `Host` ve (varsa) `Origin` başlığı loopback olmalıdır. Aynı anda tek tablet istemcisi tutulur.
- **Neden:** Ölçüm (1920x1200): yakalama ≈20 ms, kodlama 7-10 ms; seri hat ≈28 FPS tavanı ve event loop bloke olduğu için 40-70 ms ping gecikmesi veriyordu. Tarayıcılar `ws://127.0.0.1` adresine same-origin kısıtı olmadan bağlanabildiğinden, kötü niyetli bir web sayfası ekran akışını okuyup fare enjekte edebilirdi. Çift istemci her kareyi iki kez gönderiyordu.
- **Reddedilen Seçenek:** DXGI Desktop Duplication (`dxcam`) — yakalamayı ≈5 ms'ye indirebilir ama `numpy` + yeni sürücü bağımlılığı getirir; yalnızca ölçüm yetersiz kalırsa değerlendirilecek. Oturum token'ı — Origin/Host kontrolü tarayıcı tabanlı saldırıyı kapattığı ve yerel süreçler zaten `SendInput` kullanabildiği için gereksiz bulundu (YAGNI).
- **Tablet çözme tavanı (TB330FU ölçümü):** JPEG çözme 1920x1200'de ≈47-51 ms (≈20 FPS), 1280x800'de ≈30 ms (≈30 FPS). Bu yüzden video modu 1280x800'e küçültülür (`MODE_PRESETS`), okuma modu keskinlik için tam çözünürlükte kalır. 20 FPS üstünde tam çözünürlük için seçenekler: H.264 + WebCodecs `VideoDecoder` (donanım çözme; PC tarafında kodlayıcı bağımlılığı gerekir, XL iş) veya yalnızca değişen bölgeleri gönderen dirty-rect protokolü (bayat kare atma ile çakışır, yeniden tasarım gerekir).
- İlgili: [[architecture]], [[log]].

## Karar 6: Otomatik Kip — Tam Çözünürlük + Durulunca Tek Yüksek Kalite Kare (Paralel Çözme ile)
- **Güncelleme (aynı gün, ölçümle):** İlk sürüm hareket varken 1280x800 gönderiyordu; video izlerken tüm ekran bulanık kalıyor ve kalite dalgalanıyordu. Tablet deneyi darboğazın tabletin gücü değil, istemcinin kareleri tek tek `await` etmesi olduğunu gösterdi: 4 karenin paralel çözülmesiyle 1920x1200 4:4:4 q88 19 → 44 FPS. Bu yüzden **tüm kipler tam çözünürlük** gönderir; küçültülmüş kademe kalktı. Kalan sınır USB 2.0 bant genişliği (≈16-26 MB/sn) olduğundan sunucu kalite denetimi (`next_quality_penalty`) ile atılan kare oranı yüksekse JPEG kalitesini en fazla 15 birim düşürür.
- **Seçilen:** Varsayılan kip `auto`: tam çözünürlük 4:4:4 q85 (40 FPS hedefi); ekran 0,2 sn değişmeyince tek q92 kare. Durağan ekranda sıfır trafik. Okuma q92/30 FPS, Video 4:2:0 q70/45 FPS.
- **Neden:** Tablet (TB330FU) 1920x1200 JPEG'i en fazla ≈20 FPS çözer; sürekli tam çözünürlük akıcılığı, sürekli küçültme keskinliği öldürür. İnsan gözü hareket sırasında ayrıntıyı seçemez, durulunca keskinlik ister; iki kademe ikisini birlikte verir.
- **Reddedilen Seçenekler:** (0) Hareket sırasında küçültme (ilk sürüm) — paralel çözme ile gereksizleşti. (1) Video kipini 1440x900 q85'e çıkarmak — ≈28 FPS tavanı ve hâlâ bulanık. (2) Dirty-rect/yama protokolü (bant genişliği tavanına çarpılırsa yeniden değerlendirilebilir: bant genişliği değişen alanla orantılı düşer) — "yalnızca en son kareyi çöz" bayat kare atma ile çakışır (atılan yama içeriği bozar), yeniden tasarım gerekir. (3) H.264 + WebCodecs donanım çözme — yalnızca sürekli tam çözünürlük video gerekirse (PC tarafı kodlayıcı bağımlılığı, XL).
- İlgili: [[architecture]], [[log]].

## Karar 4: İlk Gün Altyapı ve Bekçi Testleri
- **Seçilen:** `ruff` (`E9`, `F`), `pytest` (`EncodingWarning` hata modunda), kullanıcı verisi yalıtımı (`conftest.py`) ve AST tabanlı bekçi testler ([[testing]]).
- **Neden:** Geç eklenen lint, kodlama ve katman kurallarının sonradan toplu temizlik ve veri bozulması maliyeti yaratmasını ilk günden önlemek ([[rules]]).

## Karar 7: Masaüstü Kontrol Paneli İçin Tkinter Yerine PySide6 + QML
- **Seçilen:** `PySide6-Essentials==6.12.0` (`QGuiApplication` + `QQmlApplicationEngine` + `ControllerViewModel(QObject)` + `src/ui/qml/Main.qml`) ve LGPLv3 uyumu için `THIRD_PARTY_NOTICES.md`. (`PySide6-Addons`, `PySide6-WebEngine`, `PySide6-Pdf` gibi kullanılmayan ~250 MB eklentiler dışarıda bırakıldı.)
- **Neden:** Farklı monitör çözünürlüklerinde (`2560x1600`, `1920x1080`, dar pencereler) kesilme/kırpılma olmadan esnek (`GridLayout` + `Flickable`) çalışması, donanım hızlandırmalı modern koyu tema, `QAccessible` ekran okuyucu uyumu, klavye odak halkası (`activeFocusOnTab`) ve `QT_QPA_PLATFORM=offscreen` ile deterministik birim testi desteği.
- **Reddedilen Seçenek:** Eski `tkinter` arayüzü — çoklu monitör DPI ve dinamik metin sarmalama geçişlerinde kırpılma sorunları yaşattığı için tamamen kaldırıldı ve `test_no_legacy_tkinter_imports` AST bekçi testiyle kalıcı olarak engellendi.
- İlgili: [[architecture]], [[testing]], [[log]].

## Karar 8: İmzasız Dağıtım — Kararlı Exe, Inno Kurulum Dosyası ve GitHub Releases ile Güncelleme
- **Seçilen:** PyInstaller `--onedir` + sabit başlatıcı (`packaging/launcher.py`) ile her sürümde bayt bayt aynı exe; uygulama kodu `.pyc` olarak exe dışında. Derleme, onaylı SHA-256 (`packaging/launcher.sha256`) ile karşılaştırılır, farklıysa yayın durur. Kurulum Inno Setup 6 (`PrivilegesRequired=lowest`), yayın `vX.Y.Z` etiketiyle GitHub Actions + GitHub Releases, güncelleme uygulama içinden (`update_service`, GitHub `releases/latest`, zorunlu SHA-256).
- **Neden:** Kod imzalama yok (kullanıcı kararı); Windows 11 Akıllı Uygulama Denetimi imzasız her yeni exe özetini bulut itibarına bırakır ve öngörülemez biçimde engelleyebilir. Exe sabit kalırsa yalnızca kurulum dosyası her sürümde yenidir. Ölçüm: farklı kök + değişen `__version__` ile aynı exe özeti ([[exe-dagitim-rehberi]]).
- **adb ve VDD dosyaları repoda (`third_party/`):** CI ve yerel derleme aynı girdiyle çalışsın, kurulum sonrası elle iş gerekmesin diye minimum dosyalar (≈11 MB, lisans metinleriyle) commit edildi. Reddedilen: CI'da "latest" adresinden indirme (sabit sürüm/özet yok, ağ bağımlılığı), kuruluma dahil etmeme (kullanıcı elle kurmalı).
- **Reddedilenler:** her sürümde yeni exe; kendi kendini kuran tek exe; yeniden açma için ek PowerShell/exe (yeni engel riski); SAC'ı kapatma önerisi; kod imzalama/SignPath (kapsam dışı).
- **Bilinen sınır:** SAC'lı makinede açılma ve CI özetinin yerelle eşitliği ilk Release'te elle doğrulanacak ([[surum-yayinlama]]); özet GitHub'dan geldiği için GitHub hesabı ele geçirilirse sahte güncelleme yayınlanabilir ([[guncelleme-sistemi]]).
- İlgili: [[roadmap]], [[log]].

## Karar 9: Kullanılmadığında Sanal 3. Ekranın (`VDD by MTT`) Tamamen Kaldırılması (Seçenek A) ve Strict USB Kapısı
- **Seçilen:**
  1. **Seçenek A (`Root\MttVDD` cihaz düğümünün kaldırılması):** Yayın durdurulduğunda, uygulama kapatıldığında (`shutdown` / CLI `finally`) veya son/hiç bağlanmamış tablet için `idle_disconnect_sec` (30 sn) dolduğunda, `disconnect_virtual_display_windows()` önce `3_ekran_kaldir.bat` (`nefconc.exe --remove-device-node`) ile `Root\MttVDD` cihaz düğümünü Windows'tan tamamen kaldırır; UAC reddedilirse veya kaldırılamazsa UAC'siz `SetDisplayConfig` CCD API ile yolu pasifleştirmeye düşer. Yayın başlatıldığında kapalıysa `ensure_virtual_display_windows()` otomatik kurup açar.
  2. **Strict USB Kapısı ve Başlangıç Zaman Aşımı:** `toggleStreaming()` ve `run_cli()` önce `setup_usb_tunnel()` ile hazır USB tablet doğrular; tablet bağlı değilse sanal ekranı açmaz ve yayın sunucusunu başlatmaz. `StreamServer.start()` ilk bağlantıyı beklerken de `idle_disconnect_sec` zamanlayıcısını kurar.
  3. **Sıfır Arka Plan İzi (`adb kill-server` + Boşta Polling'in Durdurulması):** Yayın durdurulduğunda ve uygulama kapandığında `AdbManager.stop_server()` (`adb kill-server`) çalıştırılır. `ControllerWindow` 1 sn metrik/topoloji zamanlayıcısı yalnızca yayın aktifken çalışır (`_sync_metrics_timer`); aynı topoloji uyarısı loga yalnızca durum değiştiğinde bir kez yazılır.
- **Neden:** Yalnızca `SetDisplayConfig` ile yolu pasifleştirmek (`active=False`), `ROOT\DISPLAY\0001` (`targetAvail=1`) aygıtını ve `WUDFHost.exe` sürücüsünü sistemde bırakıyor ve monitör tak-çıkar/uyku dönüşlerinde Windows'un `1920x1200` sanal ekranı masaüstüne kendiliğinden geri eklemesine yol açabiliyordu. Ayrıca tablet yokken açılan sanal ekran, kapanmayan `adb.exe` arka plan süreci ve boşta 1 sn'lik `mss.MSS()` taraması uygulama kapalı/boşta iken gereksiz sistem yükü oluşturuyordu.
- **Reddedilen Seçenek:** `DisplaySwitch.exe /internal` (harici monitörü kapatır) ve yalnızca UAC'siz `SetDisplayConfig` pasifleştirmeyi birincil yol tutmak (aygıt düğümünü sistemde bıraktığı için reddedildi; yalnızca UAC reddi için yedek olarak korundu).
- İlgili: [[architecture]], [[testing]], [[log]].

## Karar 10: 2/3 Ekran Bağımsız Sanal Ekran Seçimi, Dikey (Portrait) Yön ve Canlı Çözünürlük Senkronizasyonu
- **Seçilen:**
  1. `display_manager` sanal ekranı (`Root\MttVDD` / `VDD by MTT`) sıra numarasından bağımsız olarak cihaz kimliği ve masaüstü koordinatlarıyla (`find_virtual_display_device_name`, `get_virtual_display_rect`, `find_virtual_display_monitor`) tespit eder; 2 ekranlı (yalnızca laptop + tablet) veya 3 ekranlı kurulumlarda `ProjectService.select_virtual_display_if_active()` aktif sanal ekranı otomatik seçer ve gereksiz 3. ekran uyarılarını bastırır.
  2. `set_display_orientation_windows()` yalnızca sanal ekran (veya ikincil ekran; ana ekran korunur) üzerinde `ChangeDisplaySettingsExW` ile önce doğal çözünürlük kipinde (`1920x1200` ↔ `1200x1920`, `DMDO_DEFAULT`), gerekirse `DMDO_90` döndürme kipinde Yatay/Dikey geçiş yapar ve tercih `settings.json` (`orientation`) içinde saklanır.
  3. `StreamServer` `meta` mesajına `orientation` ekler, `"config"` içinden `orientation` değişimini destekler ve canlı yayında çözünürlük/yön değiştiğinde otomatik yeni `meta` yayınlar; `index.html` gelen karenin gerçek en-boy oranına göre `<canvas>` boyutunu anında günceller.
- **Neden:** Harici monitör olmadan yalnızca laptop + tablet kullanıldığında `monitor_index` kayması ve uyarı logu oluşmaması, tableti dikey kullanabilmek ve canlı yön değişiminde `<canvas>` sündürme hatasını önlemek için.
- İlgili: [[architecture]], [[testing]], [[log]].
