# Yedeğin ikinci kopyası (OneDrive)

Canlı stack her gece (`HEALTH_CHECK_TIME`, varsayılan 04:30) şunları yapar:

- Son yedek 24 saatten eskiyse yeni yedek alır.
- Yedeğin bir kopyasını `BACKUP_COPY_DIR`'e yazar.
- Sağlık kontrollerini çalıştırır. Bir sorun varsa sabah brifinginin en üstünde kırmızı satır, Raporlar sekmesinde uyarı çıkar.

Kopya klasörü bir OneDrive klasörü olursa yedek bilgisayarın dışına da çıkar.

## Kurulum

1. OneDrive'da bir klasör aç, ör. `C:\Users\<sen>\OneDrive\YaverYedek`.
2. `.env`'e ekle (eğik çizgi `/` kullan):
   ```
   BACKUP_COPY_DIR=C:/Users/<sen>/OneDrive/YaverYedek
   ```
3. `.\scripts\deploy-live.ps1` (klasör canlı api'ye `/backup-copy` olarak bağlanır).
4. Ertesi sabah: Raporlar → **Sağlık** kartında `backup_copy ✓` görünür.

## Notlar

- Kopyalar da `BACKUP_KEEP` (14) kadar tutulur; eskileri silinir. 14 yedek tipik olarak birkaç MB.
- OneDrive klasörü "Yalnız çevrimiçi" (Files On-Demand) olabilir; yazma sorun değil.
- Docker Desktop'ta klasörün bulunduğu sürücü paylaşılmış olmalı (WSL2'de C: zaten açık).
- Kopyadan geri yükleme: dosyayı `backups\` klasörüne kopyala, sonra `.\scripts\backup.ps1 restore <dosya> yaver -Yes` (önce api'yi durdur).
- Yedeğin açılıp açılmadığı haftada bir (Pazar, `HEALTH_RESTORE_WEEKDAY=6`) denenir. Yedek geçici bir veritabanına (`yaver_restore_check`) yüklenir, şema sürümü okunur, sonra veritabanı silinir. Gerçek veriye dokunulmaz.
