# Telegram: telefondan Yaver (ağ dışarıdan erişime kapalıyken)

Bilgisayar dışarıdan bağlantı kabul etmeyen bir ağdaysa (yurt, okul, şirket; ör. Fortinet
güvenlik duvarı) telefon Yaver'e doğrudan ulaşamaz, Tailscale de çalışmaz. Telegram botu bunu
aşar: bilgisayar Telegram'a **kendisi** bağlanıp yeni mesajları sorar (giden HTTPS), dışarıdan
gelen bağlantı gerekmez.

## Ne yapar

- **Sohbet:** Telegram'da bota yazdığın her mesaj Yaver'e gider, cevap Telegram'a gelir. Web'deki
  ana sohbetle **aynı sohbet** (geçmiş ortak). Bir şey değiştiyse cevabın altında **↩️ Geri al**
  düğmesi olur (web'deki Geri al'ın aynısı).
- **Sesli mesaj:** yazıya çevrilir (Groq Whisper, web'deki mikrofonla aynı), önce ne anlaşıldığı
  gösterilir ("🎙️ yarın ne var"), sonra cevap gelir.
- **Bildirimler:** sabah brifingi, akşam check-in, takipler, gün sonu raporu, haftalık plan,
  toplantı hazırlığı, ders notları ve NEXA başvuruları Telegram'a da düşer. Uzun mesajlar
  Telegram'da **tamamıyla** gelir (tarayıcı bildirimi 180 karakterlik özettir).
- **NEXA başvuruları isimsiz gelir:** "Yeni başvuru 📨 · 1 Fellowship (ad NEXA kutusunda)".
  Telegram bot mesajları uçtan uca şifreli değildir, Telegram'ın sunucularında durur; sitedeki
  aydınlatma metni başvuru verisinin üçüncü kişilerle paylaşılmayacağını söyler. Ad yalnız
  bilgisayardaki tarayıcı bildiriminde (şifreli Web Push) ve NEXA kutusunda görünür.
- Şimdilik yalnız yazı ve ses; görsel / PDF / CSV web'den yüklenir.

Güvenlik: bot yalnız `TELEGRAM_CHAT_ID`'deki sohbete (sana) cevap verir; başkası yazarsa
sessizce yok sayılır (log'a sohbet kimliği düşer, mesaj içeriği düşmez). Bot token'ı log'a
yazılmaz. Sohbetin (takvimin, derslerin, notların) Telegram'dan geçtiğini bil: bu senin kendi
verin, tercih senin.

## Kurulum

1. **Bot oluştur:** Telegram'da [@BotFather](https://t.me/BotFather) → `/newbot` → bir ad
   (ör. `Yaver`) → bir kullanıcı adı (`bot` ile bitmeli, ör. `gorkem_yaver_bot`). BotFather bir
   **token** verir (`123456789:AA...`). Kimseyle paylaşma.
2. `.env`'e yaz:
   ```
   TELEGRAM_BOT_TOKEN=123456789:AA...
   ```
3. Dev'i yenile ve token'ı dene:
   ```powershell
   docker compose up -d api
   docker compose exec api python -m app.integrations.telegram check   # "tamam: @..._bot"
   ```
4. Telegram'da botunu aç (BotFather'ın verdiği `t.me/..._bot` linki) → **Başlat** → bir mesaj yaz
   (ör. `merhaba`). Sonra sohbet kimliğini al:
   ```powershell
   docker compose exec api python -m app.integrations.telegram chats   # TELEGRAM_CHAT_ID=...
   ```
   Çıkan satırı `.env`'e ekle.
5. Canlıya çık: `.\scripts\deploy-live.ps1`. Bot yalnız canlıda dinler (`SCHEDULER_ENABLED`);
   dev ve e2e asla dinlemez (iki dinleyici birbirinin mesajını çalar). Açılışta log'da
   `Telegram bot polling (chat ...)` görünür.
6. Telegram'da bota `yarın ne var?` yaz. Bekleyen eski mesajlar (4. adımdaki `merhaba`) da o an
   cevaplanır.

## Sorunlar

| Belirti | Çözüm |
|---|---|
| `check`: "EKSIK: TELEGRAM_BOT_TOKEN" | `.env`'e yazdıktan sonra `docker compose up -d api` (container yeni `.env`'i ancak yeniden oluşturulunca alır). |
| `check`: "Unauthorized" | Token yanlış ya da BotFather'da `/revoke` edildi; yenisini yaz. |
| Bot "Bu bot özel bir asistana bağlı. Bu sohbetin kimliği: ..." diyor | `TELEGRAM_CHAT_ID` boş: söylediği kimliği `.env`'e yaz, `.\scripts\deploy-live.ps1`. |
| Bot hiç cevap vermiyor | Canlı çalışıyor mu? Bilgisayar uyanık mı (uyku kapalı olmalı)? `TELEGRAM_CHAT_ID` senin sohbetin mi (`chats` ile kontrol)? |
| Log'da "Telegram poll failed (Conflict)" | Başka bir süreç aynı botu dinliyor (deploy geçişinde birkaç saniye normal; sürüyorsa `DEV_SCHEDULER_ENABLED=true` ile açık bir dev var mı?). |
| Sesli mesaj "yazıya çeviremedim" | Groq anahtarı (`providers.yaml` STT) çalışıyor mu? Web'deki mikrofon çalışıyorsa bu da çalışır. |
