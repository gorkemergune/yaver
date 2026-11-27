# Rapor — 28 Kasım 2026 (Projeler, web arama, Google + gece kuyruğu)

Her şey `main`'de (son commit `4c34612`). Push yok, deploy yok.

- Yalnız `yaver-dev` ve geçici `yaver-e2e` kullanıldı.
- `yaver-live`'a ve gerçek DB'ye dokunulmadı.
- `.env`'i okumadım. Dev api'yi yeniden oluşturdum, Tavily anahtarı dev'e öyle geçti.
- `scripts/seed-projects.ps1` ve `scripts/google-login.ps1` canlıda **çalıştırılmadı**; yalnız `-Project yaver-dev` ile denendi.
- Önceki rapor: `git show 0b9df9d:REPORT.md`.

Her maddeden sonra çalıştırılan kontroller (son durumda hepsi yeşil):

| Kontrol | Son durum |
|---|---|
| pytest | **1284** test |
| smoke + her modül tek başına import | **180** |
| LLM'siz e2e | **26/26** (22'ydi; +projeler, araştırma, sağlık, sohbet bildirimi) |
| web `npm run check` | 72 test |
| dev `/api/health/ready` | 200 |

Her madde ayrı dalda yapıldı, bitince `main`'e fast-forward ile alındı.

## Özet

| # | İş | Durum | Commit |
|---|---|---|---|
| 1 | Projeler: tablo, araçlar, Projeler sekmesi, Pazar gözden geçirmesi, seed betiği | ✅ | `f424ba0` |
| 2 | Web arama: Tavily, günlük sınır, kaynaklı cevap | ✅ | `080dc96` |
| 3 | Google: Gmail salt okuma + Takvim iki yönlü, tek seferlik giriş | ⚠️ kod + sahte Google testleri tamam; gerçek Google'la denenmedi (senin kurulumun gerekli) | `d903220` |
| E1 | Web arama gerçek deneme (Venture + Creator) | ✅ 2 hata bulundu, düzeltildi | `0910d1f` |
| E2 | Araştırma özeti (Scholar / Venture, projeye bağlı) | ✅ | `e2f11ea` |
| E3 | Sabah brifingi v2 + check-in'de "yarın için hazırlık" | ✅ | `ff9d647` |
| E4 | Canlı sağlık bekçisi (gece) | ✅ dev'de gerçek yedek + geri yükleme denendi | `27a95b9` |
| E5a | Backlog: spor kaydı `log_workout` | ✅ | `68f93d7` |
| E5b | Backlog: arka plan mesajı sohbete anında | ✅ | `4c34612` |

**Harcama (bütçe: $2 LLM, 60 Tavily):**
- LLM ≈ **$0.05**
  - dev'de $0.047: bunun $0.0325'i tek Sonnet araştırma özeti, kalanı Groq/Haiku sohbet
  - test DB'sindeki canlı proje testi ≈ $0.005 (test DB her koşuda sıfırlandığı için kesin sayı yok)
- Tavily: **12 çağrı**
  - 9'u web arama denemesi
  - 3'ü araştırma özeti
  - testler gerçek API'ye hiç gitmez: `tests/conftest.py` anahtarları her testte siler

## 1. Projeler

- **Veri:** `projects` tablosu: ad, alan, sahip çalışan, durum, sonraki teslim (tarih + ne), bağlantılar, notlar.
  - Alan: startup / iş-staj / araştırma / etkinlik / okul / kişisel / diğer.
  - Durum: aktif / beklemede / bitti / bırakıldı.
  - `tasks`, `followups`, `events` tablolarına `project_id` eklendi.
- **Sohbet:**
  - Yeni niyet `project` koordinatörün. Yaver şu araçları kullanır: `add_project`, `update_project`, `close_project`, `get_projects`, `link_to_project`.
  - `add_task` / `add_event` / `add_followup` bir `project` adı alır: "Nexa Lab için perşembe pitch deck görevi" görevi projeye bağlar.
  - Uzmanlar (Venture, Mentor, Scholar, Chrono, Creator) yalnız `get_projects` ile okur.
  - Her yazma `change_log`'a gider; "Geri al" çalışır.
- **Projeler sekmesi:** her proje bir kart.
  - Kartta: sahibin rengi, alan, yaklaşan teslim ("3 gün sonra", yakınsa kırmızı/turuncu), açık görev ve takip sayısı, "7 gündür hareket yok".
  - Karta tıklayınca ayrıntı açılır: bağlantılar, açık ve biten görevler, takipler, etkinlikler, notlar, araştırma özetleri.
  - Telefonda alt menü 7 sütun oldu.
- **Pazar toplantısı** (haftalık plan mesajı): kodda, LLM'siz bir "Projeler" bölümü.
  - 14 gün içindeki teslimler.
  - 7 gündür hareketsiz aktif projeler.
  - Bu projelerin sahipleri toplantıya katılır (ofiste görünür).
- **Canlı model denemesi** (test DB, 4 mesaj, hepsi doğru):
  - "Yeni proje: Medipol MRgFUS…, sahibi Mentor" → `add_project`
  - "Nexa Lab için perşembe pitch deck görevi" → Chrono görevi projeye bağladı
  - "projelerim neler" → liste
  - "Medipol projesini kapat" → kapatıldı
- **`scripts/seed-projects.ps1`:**
  - Sırası: önce deneme (`--dry-run`), sonra canlı DB yedeği (`backups\preseed\`), sonra ekleme.
  - Idempotent: aynı adda proje varsa eklenmez, yalnız boş alanları doldurulur (senin sonradan değiştirdiğin bir şeyin üstüne yazılmaz).
  - Dev'de iki kez çalıştırıldı; ikinci koşu "zaten var, değişiklik yok" dedi.
- karar: **senin proje listen repoda değil.** `data/projects.seed.yaml` dosyasında duruyor (gitignore'da, CLAUDE.md ilke 6). Betik bu dosyayı okur. Repodaki örnek uydurma verili: `examples/projects.example.yaml`.
  - Nexa Lab'in bağlantısı `.env`'deki `GITHUB_STARTUP_REPO`'dan gelir. Ayarsızsa betik "eklenmedi" der; ayarlayıp tekrar çalıştırınca bağlantı eklenir.
  - Münazara'nın teslimi "betiğin çalıştığı günden 21 gün sonra" olarak yazılır.
  - Sahipler: Nexa Lab → Venture; Iceberg ve Medipol → Mentor; TÜBİTAK ve Münazara → Scholar; YTÜ Hackathon → Chrono; Yaver → Yaver.
- karar: yeni projenin sahibi verilmezse alana göre seçilir (startup → Venture, iş → Mentor, araştırma/okul → Scholar, etkinlik → Chrono, kişisel → Yaver). Bir uzman kendi sohbetinde proje açarsa sahibi o olur.
- karar: prompt boyutu ölçüldü. Yaver'in prompt'u +1033 token (5 araç). Uzmanlarınki yalnız `get_projects` olduğu için +~200. İlk taslakta uzmanlara `update_project` da veriyordum; Groq kotası için çıkardım.

## 2. Web arama

- **Tavily:** anahtar artık `Authorization: Bearer` başlığında gidiyor, istek gövdesinde değil.
  - `search_depth: basic`: arama başına 1 kredi.
  - Yayın tarihi alınıyor.
  - Hatalar adıyla söyleniyor: anahtar reddedildi (401/403), sağlayıcı sınırı (429/432/433).
- **Günlük sınır:** `WEB_SEARCH_DAILY_LIMIT` (`.env`, varsayılan 30, 0 = kapalı).
  - Sohbet, sabah taraması (`web_scan`), içerik takvimi ve araştırma özeti hepsi birlikte sayılır.
  - Her çağrı `integration_calls` tablosuna yazılır: kim, neden, sonuç (ok / hata / sınır).
  - Sınır dolunca çalışan bunu defterine günde bir kez yazar.
- **Kaynak:**
  - Sonuçlar numaralı geliyor: site, URL, tarih.
  - Cevap hiçbir kaynağı anmıyorsa kod sona "Kaynaklar:" ekler.
  - Bir iddia yanlış siteye atfedilmişse kod o atfı doğru siteye taşır (aşağıdaki E1).
- Anahtar yokken davranış aynı: "entegrasyon bekliyor".

## 3. Google (Gmail salt okuma + Takvim)

- **Giriş:**
  - OAuth masaüstü istemcisi + PKCE.
  - `scripts/google-login.ps1` tarayıcıda Google'ın onay sayfasını açar.
  - Google tarayıcıyı `GET /api/google/callback`'e geri yollar. Bu adres oturumsuzdur; tek kullanımlık `state` ile korunur.
  - Token gerçek DB'de (`oauth_tokens`) **şifreli** durur: Fernet, anahtar `GOOGLE_TOKEN_KEY`. Veritabanı tek başına hesabı vermez.
  - Token süresi dolunca kendiliğinden yenilenir. Yenileme reddedilirse (izin geri alındı / Test modunda 7 gün doldu) "yeniden giriş yap" der.
- **Gmail:**
  - Takiplere "kimden yanıt bekleniyor" alanı (`contact`) eklendi: adres, alan adı ya da şirket adı.
  - Her gün 12:00'deki takip mesajında yanıt gelen takip için bir satır: "📬 yanıt geldi: gönderen, tarih, konu - 160 karakterlik özet". Aynı mail ikinci kez söylenmez.
  - Mentor'un sabah defterinde de görünür.
  - Mentor ve Chrono'ya `check_mail` aracı eklendi ("Iceberg'ten mail geldi mi?").
  - Yalnız `format=metadata` istenir; mailin gövdesi hiç çekilmez. Testte gövdenin istenmediği ölçülüyor.
  - karar: mail log'a girmesin diye Google URL'leri httpx log'undan filtreleniyor. Gmail arama URL'si kişinin adresini içeriyordu ve INFO seviyesinde log'a düşüyordu; testte yakaladım. Callback'in `code`/`state` parametreleri de erişim log'unda maskeleniyor.
- **Takvim:**
  - Yaver'in `events` tablosu ile Google Takvim (`primary`) arasında iki yönlü eşitleme. Pencere: 7 gün geri, 60 gün ileri.
  - 10 dakikada bir çalışır. Sohbette bir etkinlik değişince de hemen tetiklenir.
  - Bir taraf değiştiyse öbürüne kopyalanır; silme de dahil.
  - İki taraf da değiştiyse **etkinliği oluşturan taraf kazanır**.
  - Haftalık ders programı Google'a gitmez.
- **Testler:** sahte Google API'siyle (`tests/google_fake.py`) şunlar deneniyor:
  - giriş, şifreli saklama, yenileme ve reddedilen yenileme
  - mail meta verisi, yanıtın bir kez söylenmesi, hiçbir mail bilgisinin log'a düşmemesi
  - takvimde iki yönlü ekleme / değiştirme / silme, iki taraflı çakışma
- ⚠️ **Gerçek Google ile denenmedi.** Benim Google projem ve hesabım yok.
  - En büyük risk: Google'ın `http://127.0.0.1:8080/api/google/callback` dönüş adresini kabul etmesi.
  - Masaüstü istemcisinde loopback adresine izin var, yolu da kabul etmesi beklenir. `redirect_uri_mismatch` çıkarsa ilk bakılacak yer burası: `docs/tr/google-kurulum.md` → Sorunlar.
- Kurulum rehberi: `docs/tr/google-kurulum.md`. İçinde: proje, iki API, OAuth izin ekranı, test kullanıcısı olarak senin hesabın, Masaüstü istemcisi, `.env`, giriş, sorunlar.

## Gece kuyruğu

### E1. Web arama gerçek deneme (dev, gerçek Tavily)

**Venture — "Türkiye'de AI eğitim/bootcamp alanındaki rakipleri araştır"** (2 arama). Çıktıdan:

> **Öne çıkan oyuncular**
> - **Patika.dev (Skillcamp):** Ücretsiz bootcamp'ler sunuyor; "KOD:2026" programı yapay zeka destekli kodlamayı kapsıyor. Başvurular kapanmış görünüyor. (patika.dev)
> - **Kodluyoruz:** AI4Change gibi programlarla 18-35 yaş arası gençlere yapay zeka farkındalığı ve kariyer atölyeleri veriyor. (kodluyoruz.org)
> - **Yapay Zeka ve Teknoloji Akademisi:** 500+ saat, kendi hızında eğitim; hackathon, bootcamp ve proje yarışmaları… (yapayzekaveteknolojiakademisi.com)
> - **Google AI Tech Academy (Türkiye):** Ücretsiz, sertifikalı, çevrimiçi programlar… (grow.google)
> - **EPAM Türkiye A!Tech Bootcamp:** 2 haftalık AI Engineering programı… (campus.epam.com)
> - **Tech Istanbul – Chatbot ve Konuşma AI Geliştirme Bootcamp:** 40 saat, çevrimiçi, salı ve perşembe 16.00–20.00 arası; bitiş tarihi kaynakta tutarsız görünüyor. (bilimsenligi.com)
> - **TRAI Akademi:** Türkiye Yapay Zeka Zirvesi 2026 kapsamında ücretsiz online eğitimler (ChatGPT/Claude giriş dersi dahil). (bilimsenligi.com)
>
> **Eksikler:** Ücretli Türk bootcamp'lerinin fiyatları, öğrenci sayıları ve gelirleri bu aramalarda çıkmadı.
> Kaynaklar: 9 URL

- Kontrol: 9 URL'nin hepsi gerçek arama sonuçlarından.
- Her iddiayı kaynak özetinde tek tek buldum: KOD:2026, 18-35, 500+ saat, salı-perşembe 16-20, ChatGPT/Claude dersi.
- Uydurma kaynak yok.
- Tek yorum payı: "ücretli tarafta PromptXP/Coddy rekabet ediyor" bir çıkarım; kaynak yalnız Türkçe içerik sunduklarını söylüyor.

**Creator — "bu hafta Nexa Lab için trend bazlı 5 post fikri"**, üç tur:

1. **İlk tur:**
   - Nexa Lab'in ne olduğunu bilmeden "teknoloji laboratuvar trendler" aradı, genel teknoloji haberlerinden fikir çıkardı (GTA VI, Kızılelma…).
   - **Hata:** Xiaomi fikri donanimhaber.com'a atfedildi; haber aslında Instagram sonucunun özetindeydi.
2. **Düzeltme (`0910d1f`):**
   - Kodda `fix_citations`: bir satırın adını/sayısını içermeyen bir siteye atıf varsa, onları içeren siteye taşınır. Bu vakayla test edildi.
   - Kural: proje/marka için aramadan önce `get_projects` ile ne yaptığına bak, o alanda ara. Creator'a `get_projects` verildi.
   - Dev DB'ye "Nexa Lab: üniversite öğrencilerine AI eğitimi/bootcamp" notlu proje eklendi (uydurma dev verisi).
3. **İkinci tur:**
   - Doğru alanda aradı ("yapay zeka eğitimi üniversite öğrencileri Instagram trendleri"). 4/5 fikir kaynağa sadık.
   - **Hata:** 5. fikir leadiq.com'a atfedildi; o kaynak bir B2B satış webinarı, iddiayı desteklemiyor.
   - Kural eklendi: kendi fikrine kaynak yazma; yalnız özetin söylediğine atıf yap.
4. **Son tur:** kendi fikirleri kaynaksız. Atıf yaptığı iki trend özetlerde birebir var:
   > Trend kaynaklarından net olarak desteklenenler: kişisel marka + yapay zeka (Instagram, Yücel Kelci), 2026 AI trendleri olarak LLM, MCP ve LLM orchestration (Ömer Çolakoğlu)…
   > 2. **"2026'da bir öğrencinin bilmesi gereken 4 AI terimi: LLM, vektör, MCP, orchestration"**: Carousel…
   > 3. **"Bootcamp'te 1 haftada ne öğreniyorsun?"**: Gerçek bir ders kesitini gösteren kısa video…

- karar: kodda yalnız *yanlış siteye taşınmış* atıf düzeltiliyor. "Hiçbir kaynağın desteklemediği atıf" kodla güvenilir ayırt edilemiyor; çok yanlış alarm verir. O yüzden prompt kuralıyla çözüldü, son turda tuttu.
- karar: canlıda Creator'ın Nexa Lab'i bilmesi için Nexa Lab projesine ne yaptığını not et ("Nexa projesine not: …"). Seed bunu yazmaz, çünkü ne yaptığını bilmiyorum.
- Denemeyi tekrarlamak için: `docker compose exec api python scripts/live_trial.py "<mesaj>"`. Cevabın yanında gelen tüm sonuçları ve sonuçlarda olmayan URL'leri basar.

### E2. Araştırma özeti

- **Araç:** `research_summary`, Scholar ve Venture'da. Yeni niyet `research` Scholar'a gider; startup araştırması Venture'da kalır.
- **Akış:**
  - 2-3 web araması. Biri karşı görüş için; ajan unutursa kod ekler.
  - Varsa yüklü materyallerden yakın pasajlar.
  - Tek Sonnet çağrısı başlıklı Markdown yazar: Kısa özet, temalar, **Karşı görüşler**, Açık sorular.
  - Her iddianın yanında [n].
- **Kod tarafı:**
  - Var olmayan numaraları siler.
  - Modelin kendi kaynak listesini atar.
  - "Kaynaklar" listesini yalnız atıf yapılan pasajlardan kurar.
  - "Karşı görüşler" bölümü yoksa "kaynaklarda bulunamadı" diye ekler.
- **Kayıt:** `research_notes` tablosu; projeye bağlanır. Sayfası `#/research?id=N` (indirme: .md). Projenin ayrıntısında "Araştırma özetleri" listesinde görünür. Çalışanın defterine bir satır düşer.
- **Dev denemesi:** "Münazara projesi için yapay zekanın kısıtlanması lehine ve aleyhine argümanlarla kaynaklı bir araştırma özeti çıkar".
  - Scholar 3 sorguyla çağırdı: TR lehine, EN, TR karşıt. 11 sonuçtan 8'ine atıf yaptı.
  - Projeye bağlandı.
- **Kalite notu: iyi (4/5).**
  - İki taraf dengeli. "Karşı görüşler" gerçekten karşı argüman içeriyor; "yeniliği yavaşlatır" iddiasının kanıtsız olduğu bir kaynaktan.
  - Kontrol ettiğim her iddia pasajında birebir var: TCK 243-245, Trump'ın Biden kararlarını iptali ve "AI Action Plan", "tamamen kısıtlamak pratik değil", "pazarlık konusu değil".
  - Zayıf yanlar:
    - Kaynak kalitesi karışık: Reddit, kişisel blog ve wisevoter, CFR ve barolarla yan yana.
    - [n] bazen noktadan sonra geliyor.
    - Dev'de materyal yok; materyal yolu yalnız testle denendi.
  - Maliyet: $0.035 (Sonnet $0.0325).

### E3. Sabah brifingi v2

- Tek mesaj, **en fazla 12 satır**, önemli olan en üstte. Sıra:
  1. 🔴 sağlık uyarıları
  2. bugün/yarın sınav ve aşılmış devamsızlık
  3. bugünün dersleri
  4. ajanda
  5. bugün/yarın proje teslimi
  6. diğer sınavlar
  7. bu hafta teslimler
  8. açık takipler
  9. spor
  10. görevler
  11. Venture'ın sabah repo notu
  12. 7 gündür hareketsiz projeler
  13. haberi olan çalışanların standup'ı
- Sığmayan maddeler tek satırda sayılır: "… ve N madde daha".
- karar: standup artık ayrı bir "Standup" bölümü değil. Yalnız söyleyecek bir şeyi olan çalışanlar (en fazla 3) brifingin satırı oluyor; "yeni bir şey yok" diyenler yazılmıyor. Eskiden 9 satırlık bölüm, 12 satır hedefini tek başına aşıyordu. Ofiste herkes yine toplantıya katılıyor.
- **Akşam check-in:** "Yarın için hazırlık" satırı eklendi: yarınki sınav, ilk ders saati ve sınıfı, toplantı/teslimler, proje teslimi.

### E4. Canlı sağlık bekçisi

- `app/jobs/health.py`, her gece 04:30 (`HEALTH_CHECK_TIME`). Sırayla:
  1. Son yedek 24 saatten eskiyse **yeni yedek alır**.
     - karar: API önceden yalnız açılışta yedek alıyordu. Uzun süre açık kalan canlıda yedek hiç alınmıyordu; artık gece alınıyor.
  2. Yedeğin kopyasını `BACKUP_COPY_DIR`'e yazar (OneDrive).
  3. Kontroller:
     - son yedek < 26 saat
     - boş disk ≥ 5 GB
     - son 24 saatte başarısız istek oranı < %20 (en az 5 istekte)
     - Pazar günleri: son yedeği geçici `yaver_restore_check` veritabanına açar, şema sürümünü okur, veritabanını siler
- **Sorun olursa:** sabah brifinginin ilk satırı kırmızı ("🔴 Sağlık: Son yedek 30 saat önce"). Raporlar sekmesinde kırmızı **Sağlık** kartı çıkar.
- **Dev'de gerçek deneme:** yedek alındı, kopyalandı, 47 tablo geri açıldı, geçici DB silindi. Toplam 3 sn.
- karar: `BACKUP_DIR` zaten birincil yedek klasörü. OneDrive kopyası için ayrı bir `BACKUP_COPY_DIR` ekledim. `docker-compose.live.yml` bu klasörü `/backup-copy` olarak bağlıyor; ayarsızsa kopya yazılmaz. Not: `docs/tr/yedek-kopya.md`.

### E5. Backlog'dan iki madde

- **`log_workout`** (TASKS 1.1'de açıktı).
  - Neden: akşam check-in'i her gün sporu soruyordu ama cevabı kaydedecek araç yoktu; koordinatörün prompt'u bile "henüz araç yok" diyordu.
  - Yapılan:
    - `workouts` tablosu.
    - Coach bir spor bloğunu "yapıldı/atlandı" ya da kendi başına bir antrenmanı ("45 dakika koştum") kaydediyor.
    - Haftalık sayım dönüyor ("bu hafta 2/3").
    - Check-in kaydedilmiş sporu ✓/✗ ile gösteriyor, bir daha sormuyor.
    - "✓ Hepsi tamam" sporu da kaydediyor.
  - Dev'de gerçek model: "bugün 45 dakika koştum" → `log_workout(koşu, 45)`.
- **Arka plan mesajı anında.**
  - Neden: sınav eklenince arka planda yazılan tekrar planı (ve brifing, takip mesajı) açık sohbete ancak dakikalık yoklamada düşüyordu.
  - Yapılan: iş mesajı ofis akışında `message` olayı olarak yayınlanıyor, açık sohbet hemen yeniliyor.
  - e2e: takip işini tetikle → mesaj saniyeler içinde sohbette.
- karar: ROADMAP backlog'undaki Gmail maddesi Google maddesiyle zaten bitti; "ICS export" zaten vardı (`/api/calendar.ics`).

## Sabah senin yapacakların (sırayla)

1. **`.env` (deploy'dan önce):**
   - `TAVILY_API_KEY` zaten var. İstersen `WEB_SEARCH_DAILY_LIMIT=30` (varsayılan bu).
   - OneDrive kopyası istersen: `BACKUP_COPY_DIR=C:/Users/<sen>/OneDrive/YaverYedek`.
   - Google'ı bu sabah kuracaksan 4. adımın 1-5. maddelerini şimdi yap, satırları ekle.
2. **`.\scripts\deploy-live.ps1`**
   - 6 migration: projeler, `integration_calls`, Google tabloları + takip `contact`, `research_notes`, `health_checks`, `workouts`.
   - Deploy önce yedek alıp provasını yapıyor.
3. **Projeler:**
   - `.\scripts\seed-projects.ps1 -DryRun` → listeyi gör.
   - `.\scripts\seed-projects.ps1` → yedek alır, ekler.
   - Projeler sekmesinde 7 kart.
   - Nexa Lab'in GitHub bağlantısı için `GITHUB_STARTUP_REPO` doğru olmalı. Değilse düzeltip betiği tekrar çalıştır; yalnız bağlantıyı ekler.
4. **Google:** `docs/tr/google-kurulum.md` adım adım.
   - Kısaca:
     1. Cloud projesi aç.
     2. Gmail + Calendar API'lerini aç.
     3. İzin ekranı: Harici, test kullanıcısı = senin adresin.
     4. **Masaüstü uygulaması** türünde OAuth istemcisi oluştur.
     5. `.\scripts\google-login.ps1 -NewKey` ile anahtar üret; `.env`'e 4 satır ekle; gerekirse yeniden deploy.
     6. `.\scripts\google-login.ps1` → tarayıcıda izin ver → "Google bağlı" + ilk eşitleme.
   - "Test" modunda giriş 7 günde bir düşer. Rehberde "yayınla" seçeneği anlatılıyor.
5. **Canlıda dene:**
   - "Nexa projesine not: üniversite öğrencilerine AI eğitimi veren girişim" (Creator/Venture aramaları bunu kullanır).
   - "Venture, Türkiye'de AI eğitim/bootcamp alanındaki rakipleri araştır" → kaynaklar gerçek mi bak.
   - "Münazara için yapay zekanın kısıtlanması lehine ve aleyhine argümanlarla kaynaklı araştırma özeti çıkar" → linke tıkla.
   - "Iceberg staj takibinin göndereni iceberg.com" (Google bağlıysa ertesi gün 12:00 mesajında yanıt satırı).
   - Google Takvim'e bir etkinlik ekle → ≤10 dk içinde Yaver'in Takvim sekmesinde görünür.
   - "bugün 45 dakika koştum".
   - Ertesi sabah: brifing ≤12 satır; Raporlar → Sağlık kartı (ilk gece 04:30'dan sonra).

## Bilinen sınırlar

- Google gerçek hesapla denenmedi (yukarıda).
- Takvim eşitlemesi tek takvimle çalışır (`GOOGLE_CALENDAR_ID`).
  - Google'da tekrarlayan bir etkinlik pencere içindeki her tekrarı için ayrı Yaver etkinliği olur.
  - Yaver'deki haftalık bloklar Google'a gitmez.
- Araştırma özetinin kaynak kalitesi Tavily'nin bulduğuna bağlı. Akademik kaynak süzme yok.
- Dev DB'ye deneme için "Nexa Lab" ve "Münazara" projeleri eklendi (uydurma notlarla); canlıyı etkilemez.
