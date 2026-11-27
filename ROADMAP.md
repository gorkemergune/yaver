# ROADMAP — Yaver

Her faz bitince kullanılabilir bir şey bırakır. Bir faz, "Bitti sayılır" maddeleri gerçekten çalışınca kapanır.

---

## Yön değişikliği (2026-11-20): Ofis — O1–O5
Ana ekran artık izometrik ofis (`docs/OFFICE.md`, onaylı prototip `design/office-prototype/`). Her ajan bir **çalışan**: masası, defteri (notlar), gelen kutusu (görevler) ve mesai planı var. Ofiste hiçbir şey sahte değil: working / meeting / needs_user yalnızca backend'den gelir.

Mevcut backend (araçlar, change_set/undo, scheduler, router, bütçe) aynen kalıyor. 3 yaver → 10 çalışan: academic → Atlas, agenda → Deniz, discipline → Kaan (örnek isimler; yerel `agents.yaml` kendi isimlerini korur), koordinatör = Yaver (Genel Müdür). Aşağıdaki Faz 1–5 maddeleri geçerli; ofis fazları onlarla paralel ilerler.

### O1 — Ofis motoru
- `employees` (agents.yaml'dan senkron: ad, rol, renk, masa, kişilik, araçlar, `daily_budget_usd`), `employee_state`, `employee_notes` (defter), `employee_tasks` (gelen kutusu)
- `office/state.py` → `set_state(...)`: tek yazma noktası, her değişiklikte olay yayınlar
- `GET /api/office/stream` (SSE) + `GET /api/office/snapshot`
- Koordinatör ve araç çağrıları durum yayınlar; delegasyonda iki taraf `meeting`
- Doğrudan sohbet `POST /api/employees/{id}/chat` (aynı change_set/undo), `add_note` aracı
- Çalışan başına günlük bütçe: aşılınca mesai işleri durur, `needs_user` ile bildirir

**Durum: kod tamam (2026-11-20).** Gerçek DB'ye migration (`7e9c24fbab16`) Görkem'in uygulaması bekleniyor. Ek bulgu: `.gitignore`'daki `models/` kuralı `app/db/models/` altındaki yeni dosyaları yutuyordu (materials, secrets, study hiç commit'lenmemişti), düzeltildi.

**Bitti sayılır:**
- [x] Sohbette bir istek verince SSE'de ilgili çalışanın `working` → `break` geçişi görülüyor — canlı deneme (test DB'sine bağlı geçici API, gerçek LLM, $0.002): "Friday defterine not alsın…" → Yaver `working` → Yaver + Friday `meeting` → Friday `working` (add_note) → `break` → Yaver `break` + `note` olayı; fake-LLM testleri `tests/db/test_office.py`
- [x] Defter API'den okunuyor — `GET /api/employees/{id}/notes` (testte yazma, okuma, geri alma)

### O2 — Ofis sahnesi
- Prototipin React'e taşınması: statik SVG katmanları (`scripts/office_scene.py` → `web/src/office/scene/`), A* hareket, oturma/yaklaşma noktaları, z-sırası
- Sol altta çalışan listesi, sağda detay paneli (Şu an, Defter, Mesai planı, Sohbet), altta "Yaver'e yaz" + mikrofon
- Canlı SSE bağlantısı; Bugün/Hafta görünümleri Takvim sekmesine taşınır; gece/gündüz gerçek saate göre; mobilde yatay kaydırma

**Durum: kod tamam (2026-11-21).** Ofis ana sekme; Bugün/Yarın/Hafta Takvim altında. Karar: backend durumları yürüyüşten kısa (devir ~1 sn, ofisi geçmek 10-20 sn), bu yüzden backend'in gönderdiği toplantı / masa ziyareti tamamlanır ve 4 / 2,5 sn sürer, sonra son duruma geçilir: ofis birkaç saniye geriden gelir ama olan her şeyi gösterir. Güncelleme (2026-11-21): hız 2 katı (0,55 karo / 0,45 sn), yürürken yeni durum gelince figür hemen döner, varışta 3 / 2 sn kalır: gecikme en fazla ~5 sn; çok kısa bir devirde odaya hiç varılmayabilir.

**Bitti sayılır:**
- [x] Ekranda gerçek isteklerle çalışanlar masaya dönüp çalışıyor, delegasyonda toplantı odasına gidiyor — canlı deneme (test DB'sine bağlı geçici API, gerçek LLM): "Cuma 10:00 hackathon toplantısı ekle, bir de bugün spora gidemeyeceğim" → Yaver, Jarvis ve Karen toplantı odasına yürüyüp aynı masada oturdu (Yaver bize dönük, diğerleri karşısında), sonra masalarına / molaya döndü; panelden doğrudan sohbet defteri canlı güncelledi
- [x] Yürüyen figürler hiçbir engel karesine girmiyor (tüm nokta çiftleri için test) — `web/src/office/geometry.test.ts`: 35 nokta, 1190 rota, 0 ihlal

### O3 — Yeni çalışanlar
- Orion (startup), Lyra (reklam), Mira (içerik), Ece (sosyal çevre), Nova (kariyer), Arda (araştırma) + `office/shifts.py` mesai işleri
- Web arama ve diğer entegrasyonlar; anahtar yoksa çalışan "entegrasyon bekliyor" durumunda

**Durum: kod tamam (2026-11-21).** Web arama (Tavily/Brave) ve Meta reklam anahtarları yok: Orion, Mira ve Lyra "entegrasyon bekliyor" notu yazıyor (kırmızı nokta değil). Mesai işleri kodla yazılıyor (LLM yok). Canlı yönlendirme seti (`pytest -m live -k routing`): 8/9.

**Bitti sayılır:**
- [x] Her çalışan en az bir gerçek mesai işini yapıp defterine yazıyor — canlı (test DB'si, `POST /api/jobs/shift:<çalışan>:<iş>/run`): Nova "Dönüş bekleniyor: Iceberg staj başvurusu dönüşü (2 gündür)", Arda "Yaklaşan teslimler: TÜBİTAK ara rapor teslimi", Ece "Ali'nin doğum günü", Orion / Mira "Web arama anahtarı bekleniyor", Lyra "Meta reklam hesabı bağlı değil"

### O4 — Ritüeller
- 09:00 standup (herkes toplantı odasında, brifing), 21:00 gün sonu raporu, Pazar haftalık toplantı, görev panosu (kanban)

**Durum: kod tamam (2026-11-21).** Standup brifing işinin içinde (`BRIEFING_TIME`, varsayılan artık 09:00), gün sonu raporu 21:15 (check-in'den sonra), Pazar planı toplantı odasında, görev panosu sekmesi; dev modda ritüel düğmeleri.

**Bitti sayılır:**
- [x] Standup sahnede görünüyor ve brifing sohbete düşüyor — canlı (test DB'si): 10 kişi toplantı odasında birlikte (9 koltuk + 3 ayakta yer), her çalışanın 1-2 cümlesi brifingin "Standup" bölümünde; sabah gerçek kurulumda denenecek

### O5 — Cila
- Mesai dışı (`off`) durumu, ses efektleri (kapatılabilir), masaya tıklayınca yakınlaştırma, performans

**Durum: kod tamam (2026-11-21), performans ayrı ele alınmadı.** Mesai saatleri `agents.yaml` `office.open_at` / `close_at` (varsayılan 08:00-23:00). Dışında boştaki çalışan `off`: kapıdan çıkar, masası sönük; gece gelen istek ilgili çalışanı "gece mesaisi"ne getirir, iş bitince yine gider (backend `Office.set_state` saate göre `break`/`off` seçer, geçişler snapshot ve 15 sn'lik ping'de). Masaya tıklayınca (ya da paneldeki *Ekranına bak*) ekran yakınlaşır: durum, araç, başlangıç saati, elindeki / son iş, defterden iki satır. Ses: Web Audio ile üretilen dört hafif ses (iş, toplantı, seni bekliyor, bitti), varsayılan kapalı, tarayıcıda hatırlanır.

**Bitti sayılır:**
- [x] Gece masalar boş ve sönük, bir istek gelince ilgili çalışan gece mesaisine geliyor — backend testleri (`test_office_hours_*`, sabit saatle) + e2e `office-hours.spec.ts` (gece snapshot'ı: sönük masalar, Chrono "Gece mesaisi: ..." ve yanan masası, ekran yakınlaştırma, ses anahtarı)
- [ ] Gerçek gecede canlıda görmek (Görkem; 23:00 sonrası bir mesaj)

---

## Faz 0 — Çekirdek: konuşarak program yönetimi
**Hedef:** Tarayıcıdan sohbetle ders programı, devamsızlık, sınav, spor ve görevleri yönetebilmek.

- Repo iskeleti, docker compose (`db`, `api`, `web`), Alembic
- Veri modeli: terms, courses, recurring_blocks, block_overrides, events, attendance, tasks, followups, memories, change_log, llm_usage, conversations/messages
- `time_resolver` + testleri ("yarın", "gelecek cuma", "bu hafta sonu", "28-29 kasım")
- LLM router: Groq + Anthropic provider'ları, failover, budget guard, usage kaydı
- Yaver ekibi: koordinatör + 3 uzman yaver (`config/agents.yaml`; varsayılan: Friday = dersler, Jarvis = ajanda, Karen = disiplin)
- Ajan döngüsü + ilk araç seti + undo (bir mesajdaki tüm yaver değişiklikleri tek geri al)
- Web: sohbet ekranı + salt-okunur günlük/haftalık görünüm (Dayframe tarzı) + değişiklik kartı ve "Geri al"
- İlk kurulum sohbeti: "Ders programını yaz/yapıştır" → ajan tüm blokları oluşturur

**Durum: bitti (2026-11-19).** Kanıt: canlı senaryolar (`pytest -m live -k scenarios`, gerçek DB'de 5 mesaj; fast = Groq ve fast = Haiku düzenlerinde) + fake-LLM testleri.

**Bitti sayılır:**
- [x] "Pazartesi 9-11 Linear Algebra, Çarşamba 13-15 EE211 lab..." yazınca haftalık program oluşuyor — canlı senaryo 1: 4 blok (ders, lab, 2 spor) + EE211 dersi DB'de; ilk kurulumda yapıştırılan tablo da (Sonnet, 9/9 satır)
- [x] "Bugün linear iptal" → sadece bugünkü blok iptal, diff + geri al çalışıyor — canlı senaryo 2: yalnız 23 Kasım için `cancel` override'ı, diğer haftalar etkilenmedi; değişiklik kartı + "Geri al" (`POST /api/changes/{id}/undo`); mesajın tamamının tek adımda geri alınması `test_full_week_story`'de
- [x] "Bugün EE211'e gitmedim" → devamsızlık sayılıyor, limit soruluyor/gösteriliyor — canlı senaryo 3 ("Geçen salı EE211'e gitmedim"): devamsızlık 1 olarak kaydedildi, limit bilinmediği için soruldu, o gün ders olmadığı da söylendi; limit biliniyorsa kalan hak gösteriliyor (`test_attendance_with_limit`), Durum sayfasında devamsızlık kartı
- [x] "Yarın ne var?" doğru cevaplanıyor (override'lar ve event'ler dahil) — canlı senaryo 4: toplantı + spor; iptal/taşıma override'ları ve sınavlar `test_day_plan_from_database`, `test_tomorrow_quiz`'de
- [x] Claude harcaması `llm_usage`'da görünüyor — her deneme (hatalılar dahil) maliyetiyle yazılıyor; `/api/usage/month` + üst çubuktaki harcama göstergesi; 0.4 canlı testleri
- [x] Karışık bir mesaj doğru yaverlere bölünüyor, cevapta kimin ne yaptığı görünüyor — canlı senaryo 2: Friday (iptal), Jarvis (toplantı), Karen (spor: gün belirsiz, sordu); arayüzde yaver etiketleri ve adımlar

## Faz 1 — Proaktif asistan
**Hedef:** Sen sormadan konuşması.

- Scheduler: sabah brifingi (ilk açılışta catch-up), akşam yarın önizlemesi, followup kontrolü, devamsızlık limiti uyarısı, sınav geri sayımı
- Pazar akşamı haftalık planlama seansı (`smart` tier): taslak hafta önerir, onaylanınca task'lara yazar
- Akşam check-in: her akşam 21:00'de (config: `CHECKIN_TIME`) tek bir özet mesajı - günün dersleri, sporu, görevleri
  - Dersler varsayılan "katıldı" sayılır; kullanıcı "EE211'e gitmedim" derse devamsızlık yazılır (`log_attendance`, `direction="past"`)
  - Spor ve görevler için durum sorulur; tek cümleyle cevaplanabilir ("spor hariç hepsi tamam")
  - Mesajda hızlı cevap butonları: "✓ Hepsi tamam" ve "Düzenle" (UI'deki "Geri al" dışındaki tek buton istisnası; ikisi de sohbete mesaj olarak gider)
  - Cevapsız kalırsa ertesi sabah brifinginde bir kez hatırlatılır, ısrar edilmez
- PWA + Web Push (iPhone'da ana ekrana ekle, iOS push)
- Tailscale ile telefondan erişim + HTTPS (`tailscale serve`)
- Basit auth: tek kullanıcı parolası + httpOnly session cookie

**Durum (2026-11-20):** zamanlayıcı, brifing, check-in, takip, haftalık plan ve sınav hazırlığı sohbette çalışıyor; Web Push (Chrome'da uçtan uca denendi) ve parola + oturum (web, masaüstü) kodda hazır. Kalan: Tailscale + HTTPS ve iPhone'da push denemesi (Görkem). Rehber ve telefon kontrol listesi (canlı / geliştirme ayrımıyla): `docs/tr/telefon.md` (2026-11-21).

**Bitti sayılır:**
- [ ] Windows açılınca o günün brifingi geliyor ("Günaydın Görkem, bugün...")
- [ ] Hackathon followup'ı her gün soruluyor, "kabul geldi" deyince kapanıyor ve event'e dönüşüyor
- [ ] iPhone'a push bildirimi düşüyor
- [ ] 21:00'de check-in geliyor; "✓ Hepsi tamam" dersler + spor + görevleri tek change_set ile işaretliyor, "spor hariç hepsi tamam" sporu açık bırakıyor
- [ ] Check-in'e cevap verilmezse ertesi sabah brifinginde tek satırla hatırlatılıyor, ikinci gün tekrar edilmiyor

## Faz 2 — Ses
- Mikrofon butonu (web) → Groq Whisper → ajan
- Sesli cevap: tarayıcı `speechSynthesis` (sonra Piper opsiyonel)
- iPhone Siri Kısayolu: ses kaydı → `POST /api/voice` (Tailscale üzerinden, token ile)

**Bitti sayılır:**
- [ ] "Hey Siri, Yaver'e söyle: yarın quiz var" çalışıyor

## Faz 3 — Ders materyali ve çalışma
- Syllabus PDF yükleme → haftalık konu çıkarma → `courses`'a bağlama
- Not/slayt yükleme (PDF, görsel, md) → chunk + embed (pgvector)
- "Bu hafta ne işlendi?" → syllabus + yüklenen notlar
- Çalışma kağıdı / özet / soru üretimi (`smart` tier), `study_sheets`'e kayıt, PDF/MD indir
- Sınav öncesi otomatik "son hafta tekrar planı"

**Durum: kod tamam (2026-11-20), gerçek ders materyaliyle denenmesi bekleniyor.** Embedding yerel (fastembed, çok dilli MiniLM); ayrıntı `DAY_REPORT.md` 5-8.

**Bitti sayılır:**
- [x] EE211 syllabus'u yükleyince haftalar oluşuyor — canlı test (uydurma `examples/syllabus/ee211_syllabus.pdf`): Sonnet 14 haftayı tablo olarak önerdi, "evet" ile `syllabus_weeks` + aranabilir parçalar yazıldı
- [x] "Bu haftanın devreler notlarından çalışma kağıdı" → kaynak gösteren bir kağıt geliyor — canlı test: kağıt yalnızca notlardan, her bilgi [n] ile, "Kaynaklar" (dosya + sayfa) kodla ekleniyor; web'de Markdown, .md indir, PDF olarak kaydet
- [x] Not yükleme (PDF / fotoğraf) → ders + hafta (syllabus'tan öneri) → aranabilir; "bu hafta ne işlendi?" (`get_syllabus`)
- [x] Sınava ~1 hafta kala tekrar planı önerisi (konular + notlar + boş saatler), "evet" ile görevlere

## Faz 4 — Masaüstü arkadaşı + ekran süresi
- Tauri v2 uygulaması: hep üstte, sürüklenebilir yuvarlak logo; tıklayınca mini sohbet
- Ara ara proaktif balon mesajları (brifing, hatırlatma)
- Windows: ön plandaki pencere/process'i 5 sn'de bir örnekle → `screen_sessions`
- macOS: frontmost app (NSWorkspace)
- `app_limits`: ör. VALORANT günlük 90 dk. %80'de uyarı, %100'de 2 dk geri sayım → process kapatma
- Limit aşımı için "pazarlık": ajana gerekçe söylenir, loglanır, ertesi gün özetlenir
- Windows'ta oturum açılışında otomatik başlatma

**Durum: kısmen (2026-11-20, `desktop/`, ayrıntı `desktop/RAPOR.md`).** Yapılanlar:
- [x] Tauri v2 uygulaması: şeffaf, hep üstte, sürüklenebilir logo (konum hatırlanıyor); tıklayınca mini sohbet (`POST /api/chat`, yaver etiketi + renk, Geri al)
- [x] Windows ön plan örneklemesi 5 sn'de bir → yerel SQLite `screen_sessions` (boşta kalma kuralı, pencere başlığı tutulmaz)
- [x] `app_limits` (config.json): %80 ve %100'de balon + Windows bildirimi, günde bir kez
- [x] Windows oturum açılışında otomatik başlatma (varsayılan kapalı) + tepsi menüsü + tek instance
- [ ] %100'de geri sayım → process kapatma, "pazarlık" akışı
- [ ] Proaktif balon mesajları (balon penceresi hazır, içerik kaynağı yok)
- [ ] macOS frontmost app

**Bitti sayılır:**
- [ ] Logo masaüstünde duruyor, sohbet açılıyor — kod hazır, Görkem'in kurulu uygulamayla denemesi bekleniyor (`desktop/RAPOR.md` → Sabah denemen gerekenler)
- [x] Günlük ekran süresi raporu — masaüstü 10 dk'da bir ve kapanışta günlük özeti gönderiyor (backend kapalıyken yerelde bekliyor), Karen `get_screen_time` ile cevaplıyor, akşam check-in'de "bugün X saat ekran, Y dk VALORANT" satırı (2026-11-20)
- [ ] Valorant limiti uygulanıyor — %80/%100 uyarısı var, kapatma yok

## Faz 5 — Open source cilası
- `examples/` ile demo verisi, tek komut kurulum, ekran görüntüleri / GIF
- README: Windows / Mac kurulum, Tailscale, iPhone PWA + Siri Kısayolu rehberi
- Provider rehberi (Groq ücretsiz key alma, Claude, Ollama)
- CI: lint + test (GitHub Actions)
- v0.1.0 release

## Backlog (sonra)
- Yeni çalışanlar O3'te (kariyer, startup, reklam, içerik, sosyal çevre, araştırma); finans gibi diğerleri `agents.yaml`'a ekleyerek
- Yaver başına farklı ses (TTS) ve masaüstünde farklı logo/renk
- ~~Gmail read-only entegrasyonu: followup'lar için "dönüş maili geldi mi?" otomatik kontrol~~ bitti (28 Kasım, `integrations/google/`, kurulum `docs/tr/google-kurulum.md`)
- Yeditepe ders programı / akademik takvim içe aktarma (PDF/ICS)
- ICS export → iPhone Takvim'e abonelik
- Spor takibi detayları (set/tekrar, streak) — Dayframe metrikleri
- VPS'e taşıma rehberi (7/24 erişim)
- QA raporundan kalanlar (`docs/QA_REPORT.md`, 21 Kasım):
  - ~~**O5**~~ bitti (`31e093e`): ana sohbet bir çalışanın konuşmasına 422 `not_the_main_chat`, koordinatör de başkasının konuşmasını reddediyor; bilinmeyen id bilerek yeni konuşma açıyor (istemci cevaptaki id'yi saklıyor).
  - ~~**D6**~~ bitti (`694f7ff`): `core/localtime` (atlanan saat ileri, iki kez yaşanan ilki), süreler gerçek geçen zaman; Europe/Berlin testleri.
  - ~~**Y2 / O3 nginx tarafı**~~ `feat/live-deploy` ile `main`'de.
  - **Y1 ek**: `office_events` döngüsünde `request.is_disconnected()` (kopan sekmenin akışı ping'i beklemeden kapanır). Bağlantı sızıntısı düzeldi; bu yalnız temizlik.
  - Giriş için global deneme sınırı (QA önerisi) bilerek yapılmadı: başkası sahibini dışarıda bırakabilir; adres bazlı sınır + güvenilen proxy yeterli sayıldı.
- ~~Sınav eklenince arka planda gelen tekrar planı sohbete en geç 1 dk'da düşer~~ bitti (28 Kasım): iş mesajı ofis akışında `message` olayı, açık sohbet hemen yeniler (dakikalık yoklama yedek).
- ~~Canlı yönlendirme setinde staj takibi Chrono'ya gidiyordu~~ bitti (`7b50887`): kariyer takipleri Mentor'un (`followups.owner_id`), set 18/18.
