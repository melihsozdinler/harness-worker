# harness-worker

Claude Code'a (ve AGENTS.md okuyan her araca) yazılan her prompt'u, modele ulaşmadan önce
yerelde değerlendiren bir harness aracı.

- **Belirsizse araya girer:** hedef, kapsam ya da kabul kriteri yoksa modele "önce sor" talimatı
  eklenir; soru kullanıcının yazdığı dilde sorulur.
- **Projenin tümünü hesaba katar:** oturum başında sınırlı boyutlu bir proje haritası, her
  prompt'ta o prompt'la ilgili dosya yolları ve son turdan beri değişen dosyalar eklenir.
- **Token bütçelidir:** analiz yerelde yapılır (model çağrısı yok). Harita oturumda bir kez
  (~250–450 token), örnek setinde prompt başına ortalama ~46 token; onaylar ve dosyası zaten belirtilmiş net prompt'lar 0 token.

## Kurulum

```sh
# Claude Code — tek oturum için dene
claude --plugin-dir /path/to/harness-worker

# CLI olarak (isteğe bağlı)
ln -s /path/to/harness-worker/bin/harness ~/.local/bin/harness
```

Kalıcı kurulum için `hooks/hooks.json` içeriğini `~/.claude/settings.json` içindeki `hooks`
alanına, `${CLAUDE_PLUGIN_ROOT}` yerine bu klasörün tam yolunu yazarak ekleyin.

## Komutlar

| Komut | Ne yapar |
|---|---|
| `harness check "<prompt>"` | Prompt'u bulunduğun projeye göre değerlendirir (çıkış kodu 1 = netleştirme gerekir) |
| `harness docs [dizin]` | Doküman eksiklerini bulur ve doldurur; `--check` yalnızca raporlar (çıkış kodu 1 = eksik var) |
| `harness prove` | `examples/cases.json` içindeki doğru/yanlış örnekleri çalıştırır |
| `harness map [dizin]` | Modele gönderilen proje haritasını gösterir |
| `harness sync [dizin]` | Protokol + haritayı `AGENTS.md` içine yazar (Codex, Cursor vb. için) |
| `harness session` / `prompt` | Hook giriş noktaları (stdin'den olay JSON'u okur) |

`HARNESS_OFF=1` hook'u geçici olarak kapatır. `HARNESS_AUTODOCS=1` verilirse eksik dokümanlar
oturum başında kendiliğinden üretilir (varsayılan: yalnızca eksik olduğu bildirilir).

## Doküman üretimi

`harness docs`, `docs/harness/` altına parçalı doküman yazar:

- **Küçük repo (≤40 dosya):** tek parça, `overview.md`.
- **Büyük repo:** her üst dizin bir parça; 40 dosyayı aşan dizin alt dizinlerine bölünür
  (`web/pages` → `web-pages.md`). Bölünemeyen düz dizinler ve ~1500 token'ı aşan parçalar
  sayfalanır (`api-1.md`, `api-2.md`).
- **Artımlı:** yalnızca dosyaları değişen modülün parçası yeniden yazılır.
- **Notlar korunur:** her parçanın `## Notes` bölümüne harness dokunmaz; model ve insanlar
  modülün neden var olduğunu, kurallarını buraya yazar.
- **README yoksa** `INDEX.md`'ye bağlanan bir iskelet oluşturulur; var olan README'ye dokunulmaz.

Parçalar aynı zamanda token tasarrufudur: prompt bir modüle dokunuyorsa hook o modülün
parçasını işaret eder (`docs: docs/harness/src-auth.md`), model tüm dosyaları açmak yerine
önce onu okur.

## Kullanım senaryoları

### 1. Belirsiz istek → önce soru
`bunu düzelt`, `add caching`, `şu endpoint'i hızlandır` gibi isteklerde hedef, kapsam ya da
ölçüt yoktur. Harness modele "düzenleme yapma; konuşmaya ve dosyalara bak, yetmiyorsa kullanıcının
dilinde en fazla 3 soru sor" talimatını ekler. Harness olmadan model tahmin eder ve yanlış
dosyayı düzenler.

### 2. Dosya adı verilmemiş ama net istek → bağlam eklenir, soru sorulmaz
`payment gateway timeout'u 10 saniyeden 30 saniyeye çıkar` isteğinde dosya yolu yok; harness
`src/billing/payment.gateway.ts` dosyasını bulup modele verir. Model tüm repoyu taramaz.

### 3. Uzun ama boş istek
`Sistemi genel olarak daha iyi hale getirmek istiyorum, her şey daha hızlı ve daha temiz olsun…`
Uzunluk netlik değildir: dosya, sembol ve ölçüt yoksa yine araya girilir.

### 4. Dosya eşleşmedi ama ölçüt net → kesilmez
`fix the bug where users get logged out after 5 minutes …; they should stay signed in for 24 hours`
Sayı ve beklenti (`should`, `olmalı`, `yerine`) içeren istekler gereksiz yere durdurulmaz.

### 5. Birden çok modülü kesen iş
`sipariş iptal edilince müşteriye email gönder, order controller'daki cancel akışına bağla`
Harness hem `order.controller.ts` hem `email.sender.ts` dosyasını gösterir; model var olan
göndericiyi yeniden yazmak yerine kullanır.

### 6. Takip mesajları ve onaylar
`tamam`, `evet devam et`, `teşekkürler, süper`, `/code-review` hiç işlenmez: 0 token.
`aynı şeyi billing için de yap` gibi önceki tura atıf yapan mesajlarda harness konuşmayı
göremediği için talimat "konuşmadan anlaşılıyorsa devam et" koşulunu taşır.

### 7. Sınır durumu: hedef belli, belirti eksik
`login çalışmıyor` isteğinde harness kesmez, login dosyalarını verir; sormak gerekip
gerekmediğine model protokole göre karar verir.

### 8. Oturum dışında değişen proje
`git pull`, başka bir editör ya da başka bir araç dosyaları değiştirdiyse sonraki prompt'ta
tek satır eklenir: `project delta since last turn — new: …; changed: …`. Model eski bilgisiyle
çalışmaz. Değişiklik yoksa hiçbir şey eklenmez.

### 9. Uzun oturum ve compaction
Bağlam özetlendiğinde oturum hook'u yeniden çalışır ve proje haritası tekrar gelir; model
proje yapısını yeniden keşfetmek için dosya okumaz.

### 10. Dokümansız ya da devralınmış repo
`harness docs --check` neyin eksik olduğunu söyler, `harness docs` parçaları üretir. Oturum
başında model eksikliği tek satır olarak görür; dokümanlar varsa dosyalardan önce ilgili parçayı okur.

### 11. Büyük repo / monorepo
Dizin başına parça, 40 dosyayı aşan dizinler alt dizinlere, çok büyük parçalar sayfalara bölünür.
Bir modül değiştiğinde yalnızca o modülün parçası yeniden yazılır.

### 12. Göndermeden önce kontrol ve CI
```sh
harness check "performansı iyileştir"   # çıkış kodu 1: netleştirme gerekir
harness docs --check                     # çıkış kodu 1: doküman eksik ya da bayat
```
İkisi de çıkış koduyla sonuç verdiği için pre-commit ya da CI adımı olarak kullanılabilir.

### 13. Başka araçlar
`harness sync` protokolü ve haritayı `AGENTS.md` içine yazar; Codex, Cursor gibi bu dosyayı
okuyan araçlar aynı kurallarla çalışır. Tekrar çalıştırıldığında yalnızca kendi bloğunu günceller.

## Kanıt: doğru / yanlış örnekler

`harness prove`, `examples/cases.json` içindeki 26 prompt'u `examples/shop-api` örnek projesine
karşı çalıştırır ve her biri için kararı, nedeni, bulunan dosyaları ve token maliyetini yazar.
Seçme örnekler:

| | Prompt | Harness | Maliyet |
|---|---|---|---|
| Yanlış | `bunu düzelt` | araya girer: hedef yok | ~111 tok |
| Yanlış | `performansı iyileştir` | araya girer: ölçüt yok | ~99 tok |
| Yanlış | `add caching` | araya girer: neye, nerede? | ~76 tok |
| Yanlış | `ödeme kısmında bir şeyler ters gidiyor` | araya girer: belirti yok | ~96 tok |
| Yanlış | `Sistemi genel olarak daha iyi hale getirmek istiyorum…` | araya girer: uzun ama boş | ~96 tok |
| Doğru | `src/auth/token.util.ts içindeki verifyToken … 401 dönmeli` | geçer | 0 tok |
| Doğru | `fatura oluştururken KDV … invoice ve tax tarafına bakıp düzelt` | geçer, iki billing dosyası bulunur | ~28 tok |
| Doğru | `add rate limiting to the login endpoint: max 5 … return 429` | geçer, `login.service.ts` bulunur | ~19 tok |
| Doğru | `payment gateway timeout'u 10 saniyeden 30 saniyeye çıkar` | geçer, `payment.gateway.ts` bulunur | ~13 tok |
| Doğru | `fix the bug where users get logged out after 5 minutes … 24 hours` | geçer: ölçüt net | 0 tok |
| Sınır | `login çalışmıyor` | geçer, login dosyaları verilir | ~19 tok |
| Onay | `evet devam et`, `tamam`, `/code-review` | atlanır | 0 tok |

Maliyetler yaklaşıktır (karakter sayısı / 4); güncel değerler için `harness prove` çalıştırın.
Yeni örnek eklemek için `examples/cases.json` dosyasına satır ekleyin; `python3 tests/test_harness.py`
bu örneklerin hepsini de doğrular.

## Sınırlar

- Belirsizlik tespiti sezgiseldir (uzunluk, işaret zamirleri, ölçütsüz fiiller, dosya/sembol
  çapası). Sözcük listeleri Türkçe ve İngilizce; diğer dillerde yalnızca yapısal sinyaller çalışır.
- İlgili dosyalar dosya **yolu** üzerinden eşleştirilir, içerik okunmaz. `fatura` → `invoice`
  gibi diller arası eşleşme yoktur; prompt'ta kod tarafındaki ad geçmelidir.
- Üretilen doküman iskelettir: dosya listesi, dosya başındaki ilk yorum satırı ve sembol adları
  (regex ile). Açıklayıcı metni harness yazmaz; `Notes` bölümünü model ya da siz doldurursunuz.
- Bayatlık kontrolü dosya yolu + boyutuna bakar; boyutu değiştirmeyen bir düzenleme fark edilmez.
- Harness modele talimat ekler, modeli engellemez; son kararı model verir.
