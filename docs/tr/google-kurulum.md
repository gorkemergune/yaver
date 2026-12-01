# Google kurulumu (Gmail salt okuma + Takvim)

Yaver, Google hesabınla iki şey yapar:

- **Gmail (salt okuma):** Mentor ve Chrono'nun takiplerinde, beklediğin kişiden (adres, alan adı ya da şirket adı) yanıt geldi mi bakar. Yalnızca **gönderen, konu, tarih ve Google'ın kısa özeti** okunur; mailin gövdesi hiç istenmez, hiçbir mail bilgisi log'a yazılmaz.
- **Takvim (iki yönlü):** Yaver'deki etkinlikler (toplantı, sınav, teslim…) Google Takvim'e yazılır, Google'dakiler Yaver'e gelir. Haftalık ders programı Yaver'de kalır. Aynı etkinlik iki tarafta da değişmişse **etkinliği kim oluşturduysa onun sürümü kalır**.

Bir kez kurarsın; token gerçek veritabanında **şifreli** durur (`GOOGLE_TOKEN_KEY`).

## 1. Google Cloud projesi

1. https://console.cloud.google.com adresine kendi hesabınla gir.
2. Üstteki proje seçiciden **Yeni proje** → ad: `Yaver` → **Oluştur**. Proje seçili olsun.

## 2. API'leri aç

**API'ler ve Hizmetler → Kitaplık**:

1. `Gmail API` → **Etkinleştir**
2. `Google Calendar API` → **Etkinleştir**

## 3. OAuth izin ekranı

**API'ler ve Hizmetler → OAuth izin ekranı** (yeni arayüzde **Google Auth Platform**):

1. Kullanıcı türü: **Harici (External)** → Oluştur.
2. Uygulama adı `Yaver`, destek e-postası ve geliştirici e-postası: kendi adresin. Logo gerekmez.
3. **Kapsamlar (Data access)** → *Kapsam ekle*:
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/calendar.events`
4. **Test kullanıcıları (Audience → Test users)** → *Kullanıcı ekle* → **kendi Gmail adresin**. Başka kimseyi ekleme.
5. Yayınlama durumu **Test** olarak kalabilir.
   - Dikkat: Test durumundaki bir uygulamada giriş **7 günde bir** sona erer (Google'ın kuralı). Bitince Yaver Chrono'nun defterine "Google bağlantısı sona erdi" yazar; betiği yeniden çalıştırırsın.
   - Haftalık girişten kurtulmak istersen **Uygulamayı yayınla (In production)** de. Doğrulama yaptırmazsın; girişte "Google bu uygulamayı doğrulamadı" uyarısı çıkar, *Gelişmiş → Yaver'e git* ile geçersin. Uygulamayı yalnız sen kullandığın için sorun değil.

## 4. OAuth istemcisi

**API'ler ve Hizmetler → Kimlik bilgileri → Kimlik bilgisi oluştur → OAuth istemci kimliği**:

1. Uygulama türü: **Masaüstü uygulaması (Desktop app)**, ad: `Yaver`.
2. **Oluştur** → çıkan **İstemci kimliği** ve **İstemci gizli anahtarı**nı kopyala (ya da JSON'u indir).

Masaüstü istemcisinde yönlendirme adresi tanımlanmaz: Google `http://127.0.0.1:<port>/...` adreslerine her zaman izin verir.

## 5. `.env`

Repo klasöründeki `.env`'e ekle:

```
GOOGLE_CLIENT_ID=1234567890-xxxx.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-xxxx
GOOGLE_TOKEN_KEY=<aşağıdaki komutun çıktısı>
# canlı web portu 8080 değilse onu yaz (LIVE_WEB_PORT)
GOOGLE_REDIRECT_URI=http://127.0.0.1:8080/api/google/callback
```

`GOOGLE_TOKEN_KEY` için (deploy'dan önce, canlı api çalışırken):

```powershell
.\scripts\google-login.ps1 -NewKey
```

Bu anahtarı kaybedersen ya da değiştirirsen yalnızca yeniden giriş yaparsın; başka bir şey kaybolmaz. Opsiyonel: `GOOGLE_CALENDAR_ID` (varsayılan `primary`), `GOOGLE_SYNC_MINUTES` (10), `GOOGLE_SYNC_DAYS` (60).

## 6. Deploy ve giriş

```powershell
.\scripts\deploy-live.ps1          # yeni .env satırları ve migration
.\scripts\google-login.ps1         # tarayıcı açılır: hesabını seç, Gmail ve Takvim'e izin ver
```

- Tarayıcıda **Google bağlandı ✓** görünce sekmeyi kapat.
- Betik "Google bağlı: ..." yazar ve ilk takvim eşitlemesini yapar.
- Sonra her 10 dakikada bir ve sohbette bir etkinlik değişince eşitlenir.

Kontrol ve yönetim:

```powershell
.\scripts\google-login.ps1 -Status    # bağlı mı
.\scripts\google-login.ps1 -Sync      # şimdi eşitle
.\scripts\google-login.ps1 -Logout    # bağlantıyı kaldır (token Google'da da iptal edilir)
```

## 7. Kullanım

- Takiplere "kimden yanıt beklendiğini" söyle:
  > Iceberg staj başvuruma dönüş bekliyorum, ik@iceberg.com'dan gelir, her gün sor
  - Kişi bir adres, bir alan adı (`iceberg.com`) ya da şirket adı (`Iceberg`) olabilir.
  - Eski bir takibe sonradan: "Iceberg takibinin göndereni iceberg.com".
- Her gün 12:00'deki takip mesajında yanıt gelen takip için "📬 yanıt geldi: gönderen, tarih, konu - kısa özet" satırı çıkar; aynı mail ikinci kez söylenmez. Mentor'un sabah defterinde de görünür.
- Sohbette: "Iceberg'ten mail geldi mi?" → Mentor / Chrono Gmail'e bakar.
- Takvim: Google'da eklediğin etkinlik Yaver'in Takvim sekmesinde görünür; Yaver'e eklediğin toplantı Google Takvim'e düşer.

## 8. NEXA kutusu (ikinci hesap: başvuru bildirimleri)

nexacampus.tech'teki fellowship / staj formu Web3Forms üzerinden NEXA'nın Gmail'ine düşer. Yaver bu kutuyu **ikinci bir Google hesabı** olarak, yalnız **Gmail okuma** izniyle bağlar; Campus her 5 dakikada bir bakar (`CAMPUS_INBOX_MINUTES`) ve her yeni başvuru için telefona **push bildirimi** gönderir: "Yeni başvuru 📨 · Ayşe Yılmaz · Fellowship".

- Yalnız mail **başlıkları** okunur (konu, gönderen, tarih); başvurunun gövdesi hiç istenmez. Ad ve program konudan kodda çıkarılır.
- Başvuranın adı **yalnız push bildiriminde** geçer: sohbete yazılmaz (sohbet geçmişi modele gider), Campus'un defterine yalnız sayı yazılır ("📨 2 yeni başvuru (1 Fellowship, 1 Staj)"), veritabanında yalnız mail kimliği + program + tarih tutulur ve **6 ay sonra silinir** (sitedeki aydınlatma metni). Hiçbir model başvuru içeriği görmez.
- İlk bağlantıda son 30 günün başvuruları isimsiz tek bir bildirimle sayılır; sonrakiler tek tek isimleriyle gelir.
- Push bildirimi için VAPID anahtarları (`.env`) ve telefonda bildirim izni gerekir; yoksa sayı yalnız deftere düşer.

Kurulum:

1. **Aynı Google Cloud projesi (önerilen):** Yaver projesinde **Audience → Test users**'a NEXA adresini ekle. Yeni anahtar gerekmez; `.env`'de değişiklik yok.
2. **NEXA için ayrı bir OAuth istemcisi (JSON) indirdiysen:** dosyayı `data/google/nexa-client.json` olarak koy (`data/` hiçbir zaman commit edilmez). İçindeki `"installed"` bölümünden iki satırı `.env`'e yaz:
   ```
   NEXA_GOOGLE_CLIENT_ID=<installed.client_id>
   NEXA_GOOGLE_CLIENT_SECRET=<installed.client_secret>
   ```
   İstemci türü **Masaüstü uygulaması** olmalı. `"type": "service_account"` yazan bir JSON işe yaramaz: Google normal bir @gmail.com kutusunu servis hesabına açmaz. O projede de Gmail API açık ve NEXA adresi test kullanıcısı olmalı.
3. Deploy, sonra giriş:
   ```powershell
   .\scripts\deploy-live.ps1
   .\scripts\google-login.ps1 -Account nexa     # tarayıcıda NEXA hesabını seç (kendi hesabını değil)
   .\scripts\google-login.ps1 -Account nexa -Status
   ```
   Kendi hesabını seçersen Yaver reddeder ("zaten Google olarak bağlı"). Test durumundaki uygulamada bu giriş de 7 günde bir yenilenir.

## Sorunlar

| Belirti | Çözüm |
|---|---|
| `redirect_uri_mismatch` | İstemci türü **Masaüstü uygulaması** mı? Web uygulaması istemcisi bu adresi kabul etmez. |
| "Erişim engellendi: Yaver, Google doğrulama sürecini tamamlamadı" | Hesabın **Test kullanıcıları**nda yok (adım 3.4). |
| Tarayıcı `127.0.0.1:8080`'e bağlanamıyor | Canlı stack çalışıyor mu, port `LIVE_WEB_PORT` mı? `GOOGLE_REDIRECT_URI` aynı portu göstermeli. |
| "izin verilmedi: gmail.readonly" | Onay ekranındaki kutuları işaretlemeden geçtin; betiği yeniden çalıştır. |
| "Google bağlantısı sona erdi" | Test durumunda 7 gün doldu ya da izin geri alındı: `.\scripts\google-login.ps1`. |
| "Google anahtarı çözülemedi" | `GOOGLE_TOKEN_KEY` değişti: yeniden giriş yap. |
| Google'daki etkinlik gelmiyor | `-Sync` çıktısına bak; yalnız 7 gün geri ve `GOOGLE_SYNC_DAYS` ileri eşitlenir. |
