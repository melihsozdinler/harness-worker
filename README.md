<p align="center"><img src="assets/logo.svg" width="128" alt="harness-worker logo"></p>

# harness-worker

Claude Code, Kiro ve Cursor gibi kod geliştirme araçlarına yazılan her prompt'u, modele
ulaşmadan önce yerelde değerlendiren bir harness aracı. Araç başına neyin çalıştığı
[Kurulum](#kurulum) bölümündeki tabloda.

- **Belirsizse araya girer:** hedef, kapsam ya da kabul kriteri yoksa modele "önce sor" talimatı
  eklenir; soru kullanıcının yazdığı dilde sorulur.
- **Projenin tümünü hesaba katar:** oturum başında sınırlı boyutlu bir proje haritası, her
  prompt'ta o prompt'la ilgili dosya yolları ve son turdan beri değişen dosyalar eklenir.
- **Hatırlar:** verdiğiniz kararlar ve "fatura → invoice" gibi terim eşleşmeleri repoda saklanır;
  yalnızca ilgili olan eklenir, bayatlayan eklenmez.
- **Token bütçelidir:** analiz yerelde yapılır (model çağrısı yok). Oturum başında bir kez
  ~280–450 token (protokol + proje haritası). Prompt başına: onaylar ve dosyası belirtilmiş net
  istekler 0, dosya ipucu ~15–50, araya girme talimatı ~105–140 token.

## Kurulum

### Claude Code: tek komutla

Claude Code içinde (2.1.275 ve sonrası):

```
/plugin install harness-worker --marketplace melihsozdinler/harness-worker
```

Daha eski sürümlerde iki adım: `/plugin marketplace add melihsozdinler/harness-worker`, ardından
`/plugin install harness-worker@harness-worker`. Gereken tek şey `python3` (3.9+); başka bağımlılık
yok. Güncellemek için `/plugin marketplace update harness-worker`.

### Cursor, Kiro ya da plugin'siz Claude Code

Repoyu klonlayın; aynı çekirdek üç araca bağlanır. Hangisini kullanıyorsanız onun satırını proje
klasöründe çalıştırın:

```sh
# önce CLI'ı yola ekleyin (isteğe bağlı; yoksa /path/to/harness-worker/bin/harness yazın)
ln -s /path/to/harness-worker/bin/harness ~/.local/bin/harness

harness install claude     # .claude/settings.json içine hook'ları ekler
harness install cursor     # .cursor/hooks.json içine hook'ları ekler
harness install kiro       # .kiro/hooks/harness-worker.json dosyasını yazar

harness install cursor --global   # proje yerine ev dizinine (~/.cursor, ~/.kiro, ~/.claude)
harness uninstall cursor          # yalnızca harness'ın eklediği satırları kaldırır
```

`install` var olan ayar dosyasını bozmaz: başka hook'lar ve ayarlar yerinde kalır, komut ikinci
kez çalıştırılırsa kayıt çoğalmaz, bozuk bir JSON dosyasına dokunmaz. Yazılan komutlar bu klasörün
tam yolunu içerir; dosyayı repoya commit ederseniz yol başka makinede geçersiz olur (ekipçe
kullanılacaksa herkes kendi makinesinde `install` çalıştırmalı ya da `--global` kullanmalı).

Claude Code'da kurmadan denemek için: `claude --plugin-dir /path/to/harness-worker`.

### Hangi araçta ne çalışır

| Özellik | Claude Code | Kiro | Cursor |
|---|---|---|---|
| Oturum başında protokol + proje haritası | var | var (3000 karakter sınırına göre kısaltılır) | var |
| Her prompt'ta ilgili dosyalar, etki alanı, hafıza, delta | var | var | **yok** |
| Belirsiz istekte "önce sor" yönergesi | var | var | yalnızca oturum başındaki protokol üzerinden |
| Sıkı mod (istek modele gitmeden durdurulur) | var | var | var |
| Tur sonu: devir notu, doküman yenileme | var | var | var |
| Rol ajanları (planner, implementer, reviewer, doc-writer) | var | var (`.kiro/agents/`) | yok |
| Rol brifinginin ajana kendiliğinden eklenmesi, şerit koruması | var | yok | yok |

> **Not — Cursor:** Cursor'ın `beforeSubmitPrompt` hook'u isteği yalnızca durdurabilir, modele
> bağlam ekleyemez. Bu yüzden Cursor'da prompt başına ilgili dosya listesi gönderilemez; harita
> ve protokol oturum başında bir kez verilir. Belirsiz istekleri gerçekten yakalamak için
> Cursor'da sıkı modu açmanız önerilir: `harness config strict true`.
> Cursor, "Third-Party Imports" ayarı açıkken (varsayılan) `.claude/settings.json` içindeki
> hook'ları da çalıştırır; aynı projede hem `install claude` hem `install cursor` varsa
> Cursor içinde harness iki kez çalışır. Cursor için yalnızca `install cursor` kullanın ya da
> o ayarı kapatın.

> **Not — Kiro:** Kiro hook çıktısı 3000 karakteri aşarsa dosyaya taşır; harness oturum
> mesajını bu sınırın altında tutmak için haritayı kısaltır. Prompt metni `USER_PROMPT` ortam
> değişkeninden okunur. Sıkı modda istek, sıfırdan farklı çıkış koduyla durdurulur.

> **Not — doğrulama durumu:** Claude Code entegrasyonu gerçek oturumlarda denendi. Cursor ve
> Kiro adaptörleri bu araçların yayımlanmış hook belgelerine göre yazıldı ve olay girdileri
> taklit edilerek test edildi; araçların kendi içinde henüz denenmedi. Kiro belgeleri
> `UserPromptSubmit` ve `Stop` olaylarının stdin alanlarını tanımlamıyor; harness bu alanlar
> yoksa çalışma dizinini ve `USER_PROMPT` değişkenini kullanır.

Hook'u olmayan araçlar (Codex vb.) için `harness sync` protokolü ve haritayı `AGENTS.md`
içine yazar; bu durağan bir kopyadır, prompt başına değerlendirme yapmaz.

## Komutlar

| Komut | Ne yapar |
|---|---|
| `harness check "<prompt>"` | Prompt'u bulunduğun projeye göre değerlendirir (çıkış kodu 1 = netleştirme gerekir) |
| `harness docs [dizin]` | Doküman eksiklerini bulur ve doldurur; `--check` yalnızca raporlar (çıkış kodu 1 = eksik var) |
| `harness remember "<karar>" [--for terim1,terim2]` | Proje kararı kaydeder |
| `harness alias <terim> <kod-adı-ya-da-yol>...` | Kullanıcı terimini koddaki ada bağlar |
| `harness memory [--prune]` | Hafızayı listeler; `--prune` bayat kayıtları siler |
| `harness forget <id>` | Tek kaydı siler |
| `harness stats` | Bu projedeki kullanım raporu: karar dağılımı, eklenen token, sözlük adayları |
| `harness config [anahtar değer]` | Proje ayarlarını gösterir ya da değiştirir |
| `harness prove` | `examples/cases.json` içindeki doğru/yanlış örnekleri çalıştırır |
| `harness map [dizin]` | Modele gönderilen proje haritasını gösterir |
| `harness install <claude\|cursor\|kiro> [dizin] [--global]` | Hook'ları ilgili aracın ayar dosyasına ekler; `uninstall` geri alır |
| `harness brief <rol> "<görev>"` | Bir rolün işe başlamadan bilmesi gerekenleri yazdırır |
| `harness lane [<rol> <glob>... \| <rol> --none \| <rol> --clear]` | Rollerin düzenleyebileceği dosyaları listeler ya da ayarlar |
| `harness sync [dizin]` | Protokol + haritayı `AGENTS.md` içine yazar (hook'u olmayan araçlar için) |
| `harness session` / `prompt` / `stop` / `guard` / `substart` `[--host claude\|cursor\|kiro]` | Hook giriş noktaları (stdin'den olay JSON'u okur) |

`HARNESS_OFF=1` hook'ları geçici olarak kapatır.

## Ayarlar

Proje başına, `.harness/config.json` içinde durur; `harness config` ile değiştirilir.

| Anahtar | Varsayılan | Ne yapar |
|---|---|---|
| `strict` | kapalı | Belirsiz istekleri modele göndermeden yerelde engeller (`HARNESS_STRICT=1` de açar) |
| `threshold` | 3 | Araya girme eşiği; yükseltmek harness'ı daha toleranslı yapar |
| `impact` | açık | İlgili dosyaların testlerini ve onları kullanan dosyaları ekler |
| `handoff` | açık | Yeni oturuma bir önceki oturumun özet satırını ekler |
| `autodocs` | kapalı | Eksik dokümanları oturum başında kendiliğinden üretir (`HARNESS_AUTODOCS=1` de açar) |

## Sıkı mod: belirsiz istek modele hiç gitmez

`harness config strict on` sonrasında belirsiz bir istek gönderildiğinde hook isteği engeller ve
nedenini kullanıcının dilinde (Türkçe ya da İngilizce) gösterir: neyin eksik olduğu, projedeki
bölümler ve nasıl yeniden gönderileceği. Model çağrılmaz, token harcanmaz. İsteği olduğu gibi
göndermek için sonuna `!!` eklenir. Kayıtlı bir kararla örtüşen istekler engellenmez.

## Etki alanı: değişiklik başka neye dokunur

Harness bir istek için dosya bulduğunda, o dosyaların testlerini ve onları import eden dosyaları
da tek satırda ekler:

```
impact: exporter.ts → tests src/state/exporter.test.ts; used by src/ui/App.svelte
```

Import dizini dosya başına önbelleklenir; yalnızca değişen dosyalar yeniden okunur.

## Tur sonu: kendi kendini güncelleyen bağlam

Her turun sonunda çalışan hook üç iş yapar:

- **Kendi değişikliklerini sindirir:** modelin o turda yaptığı düzenlemeler sonraki prompt'ta
  "proje değişti" diye geri bildirilmez; yalnızca dışarıdan gelen değişiklikler bildirilir.
- **Dokümanı taze tutar:** projede `docs/harness/` zaten varsa, değişen modülün parçası yeniden
  yazılır. Doküman hiç üretilmemiş bir projede kendiliğinden doküman oluşturmaz.
- **Devir kaydı tutar:** dokunulan dosyalar ve son istek kaydedilir. Aynı projede açılan yeni
  oturum tek satırla başlar: `previous session (2h ago): changed …; last request: "…"`. Devam
  ettirilen ya da özetlenen oturumda bu satır tekrar eklenmez; 7 günden eski kayıt kullanılmaz.

## Roller: birden fazla ajanla çalışma

Alt ajanlar sıfır bağlamla başlar ve projeyi baştan keşfederken token harcar. Harness her role,
işe başlarken ihtiyaç duyduğu kadarını yerelde hesaplayıp verir ve hangi dosyalara
dokunabileceğini sınırlar.

Plugin dört rol ajanıyla gelir:

| Rol | Ne yapar | Düzenleyebildiği dosyalar | Brifinginde ne var |
|---|---|---|---|
| `planner` | Değişikliği planlar, kod yazmaz | hiçbiri | proje haritası, ilgili dosyalar, kararlar |
| `implementer` | Kapsamı belli değişikliği yapar, testleri çalıştırır | tüm proje | ilgili dosyalar, etki alanı, kararlar |
| `reviewer` | Commit edilmemiş değişiklikleri inceler, düzeltmez | hiçbiri | değişen dosyalar, her biri için bakılacak testler ve bağımlılar |
| `doc-writer` | README ve doküman notlarını yazar | `docs/**`, `**/*.md` | belgesiz ya da bayat modüller, doküman parçaları |

Kullanım: Claude Code'da "önce planner ile planla, sonra implementer uygulasın, reviewer
incelesin" demeniz ya da ajanı adıyla çağırmanız yeterli (`@agent-harness-worker:reviewer`).

**Brifing kendiliğinden gelir.** Ana ajan bir rol ajanı başlattığında harness görevi not eder ve
ajan açılırken brifingi bağlamının başına ekler; ajanın komut çalıştırması ya da izin istemesi
gerekmez. Brifing en çok ~400 token'dır. Aynı metni elle görmek için:

```
$ harness brief implementer "invoice toplamındaki yuvarlama hatasını düzelt"
[harness brief] role: implementer — may edit: any project file
relevant (by path): tests/invoice.service.test.ts, src/billing/invoice.service.ts
```

**Şeritler.** Bir rol kendi şeridi dışındaki dosyayı düzenlemeye kalkarsa işlem durdurulur ve
ajana "bunu seni başlatan ajana bildir" denir. Kendi rollerinizi ve şeritlerinizi
tanımlayabilirsiniz; rol adı, ajanın adıyla aynı olmalıdır:

```
$ harness lane frontend "src/web/**"
$ harness lane backend src/api src/db
$ harness lane reviewer "tests/**"     # hazır bir rolün şeridini değiştirir
$ harness lane backend --clear         # tanımı kaldırır
$ harness lane                         # rolleri, dosya sayılarını ve çakışmaları listeler
overlap     backend / frontend: 2 file(s), e.g. src/shared/types.ts — two agents can edit the same file
```

Şeritler `.harness/config.json` içinde saklanır; repoya commit edilirse ekip aynı şeritleri
kullanır. Rolü olmayan ajanlar ve ana ajan sınırlanmaz.

> **Not:** Şerit koruması düzenleme araçlarını (Edit, Write) denetler; kabuk komutuyla yazılan
> dosyaları göremez. Salt-okunur rollerde düzenleme aracı zaten yoktur, ama Bash açıktır
> (testleri ve `git diff` komutunu çalıştırabilmeleri için). Koruma bir güvenlik sınırı değil,
> ajanların birbirinin işine girmesini önleyen bir çalışma kuralıdır.
> Brifing ve şerit koruması yalnızca Claude Code'da çalışır. Kiro'da roller `harness install kiro`
> ile `.kiro/agents/` altına yazılır ve brifingi kendileri `harness brief` ile alır; Cursor için
> rol desteği yok.

## Kullanım raporu

`harness stats` bu projede kaç isteğin geçtiğini, kaçında araya girildiğini ya da engellendiğini,
toplam ve istek başına eklenen token'ı gösterir. Ayrıca dosya bulunamayan isteklerde tekrar eden
kelimeleri sözlük adayı olarak listeler (`odeme×4` gibi): bunlar `harness alias` ile bağlanınca
o istekler artık dosya bulur.

Kayıt yalnızca bu bilgisayarda, `~/.claude/harness-worker/` altında tutulur. İstek metni
saklanmaz; yalnızca karar, token sayısı ve dosya bulunamayan isteklerden en çok 8 kelime saklanır.
Devir kaydı son isteğin ilk 120 karakterini içerir.

## Doküman üretimi

`harness docs`, `docs/harness/` altına parçalı doküman yazar:

- **Küçük repo (≤40 dosya):** tek parça, `overview.md`.
- **Büyük repo:** her üst dizin bir parça; 40 dosyayı aşan dizin alt dizinlerine bölünür
  (`web/pages` → `web-pages.md`). Bölünemeyen düz dizinler ve ~1500 token'ı aşan parçalar
  sayfalanır (`api-1.md`, `api-2.md`).
- **Küçük gruplar:** 3 dosyadan az içeren dizinler tek bir `misc.md` parçasında toplanır.
- **Artımlı:** yalnızca dosyaları değişen modülün parçası yeniden yazılır.
- **Notlar korunur:** her parçanın `## Notes` bölümüne harness dokunmaz; model ve insanlar
  modülün neden var olduğunu, kurallarını buraya yazar.
- **README yoksa** `INDEX.md`'ye bağlanan bir iskelet oluşturulur; var olan README'ye dokunulmaz.

Parçalar aynı zamanda token tasarrufudur: prompt bir modüle dokunuyorsa hook o modülün
parçasını işaret eder (`docs: docs/harness/src-auth.md`), model tüm dosyaları açmak yerine
önce onu okur.

## Proje hafızası

Kayıtlar repoda, `.harness/memory.jsonl` içinde durur (commit edilebilir, ekipçe paylaşılır).
İki tür kayıt vardır:

- **Sözlük (`alias`):** `harness alias fatura invoice`. Prompt'ta "faturadaki", "faturayı" geçtiğinde
  dosya araması `invoice` için de yapılır. Hedef bir dosya yolu da olabilir. Sözlük yalnızca yerelde
  kullanılır, modele gönderilmez: 0 token.
- **Karar (`decision`):** `harness remember "Performans = /orders p95 süresi, hedef 200 ms"`.
  Sonraki bir prompt bu kararla örtüşürse karar eklenir (prompt başına en çok 2 karar, her biri
  160 karakter). Prompt tek başına belirsizse "sor" talimatı yerine "karar yetiyorsa uygula,
  yetmiyorsa sor" talimatı gider.

Kayıtları model yazar; talimat yalnızca gerektiği prompt'a eklenir. Harness bir prompt için dosya
bulamadığında "kodu bulunca `harness alias` ile kaydet", araya girdiğinde "cevap gelince
`harness remember` ile kaydet" der. Elle de yazabilirsiniz. Sözlük anahtarı birden çok kelime
olabilir (`harness alias "sipariş iptali" src/orders/order.controller.ts`).

**Unutma:** yalnızca artık var olmayan dosyalara bağlı kayıtlar bayat sayılır ve eklenmez. Diskten
ise ancak `harness memory --prune` ile silinir; böylece dal değiştirmek hafızayı yok etmez. Aynı
karar iki kez kaydedilmez, aynı terimin hedefleri birleştirilir, en çok 200 kayıt tutulur.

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

### 14. Türkçe prompt, İngilizce kod
`faturadaki yuvarlama sorununu … düzelt` hafıza yokken dosya bulamaz ve araya girer.
`fatura → invoice` kaydından sonra aynı prompt `invoice.service.ts` dosyasını bulur ve geçer.

### 15. Aynı soru ikinci kez sorulmaz
`performansı iyileştir` ilk seferde soru sordurur. Cevap `harness remember` ile kaydedildikten
sonra aynı istek kayıtlı kararla birlikte gider.

### 16. Belirsiz isteğe hiç token harcamamak
Sıkı modda `bunu düzelt` modele gitmez; kullanıcı neyin eksik olduğunu anında görür ve isteği
tamamlayıp yeniden gönderir.

### 17. "Bunu değiştirirsem ne kırılır?"
`export menüsüne docx seçeneği ekle` isteğinde harness menü bileşenini kullanan dosyayı ve
dışa aktarma modülünün testini de gösterir; model bağımlıları aramak için tur harcamaz.

### 18. Dün kaldığım yerden devam
Yeni oturum, önceki oturumda değişen dosyaları ve son isteği bilerek başlar; "nerede kalmıştık"
diye anlatmak gerekmez.

### 19. Harness'ı projeye göre ayarlamak
`harness stats` araya girme oranı yüksek çıkıyorsa `harness config threshold 4` ile eşik
gevşetilir; sözlük adayları `harness alias` ile bağlanır.

## Kanıt: doğru / yanlış örnekler

`harness prove`, `examples/cases.json` içindeki 33 prompt'u `examples/shop-api` örnek projesine
karşı çalıştırır ve her biri için kararı, nedeni, bulunan dosyaları ve token maliyetini yazar.
Seçme örnekler:

| | Prompt | Harness | Maliyet |
|---|---|---|---|
| Yanlış | `bunu düzelt` | araya girer: hedef yok | ~140 tok |
| Yanlış | `performansı iyileştir` | araya girer: ölçüt yok | ~128 tok |
| Yanlış | `add caching` | araya girer: neye, nerede? | ~105 tok |
| Yanlış | `ödeme kısmında bir şeyler ters gidiyor` | araya girer: belirti yok | ~125 tok |
| Yanlış | `Sistemi genel olarak daha iyi hale getirmek istiyorum…` | araya girer: uzun ama boş | ~125 tok |
| Doğru | `src/auth/token.util.ts içindeki verifyToken … 401 dönmeli` | geçer | 0 tok |
| Doğru | `fatura oluştururken KDV … invoice ve tax tarafına bakıp düzelt` | geçer, iki billing dosyası bulunur | ~28 tok |
| Doğru | `add rate limiting to the login endpoint: max 5 … return 429` | geçer, `login.service.ts` bulunur | ~19 tok |
| Doğru | `payment gateway timeout'u 10 saniyeden 30 saniyeye çıkar` | geçer, `payment.gateway.ts` bulunur | ~13 tok |
| Doğru | `fix the bug where users get logged out after 5 minutes … 24 hours` | geçer: ölçüt net; dosya bulunamadığı için sözlük hatırlatması eklenir | ~50 tok |
| Sınır | `login çalışmıyor` | geçer, login dosyaları verilir | ~19 tok |
| Onay | `evet devam et`, `tamam`, `/code-review` | atlanır | 0 tok |
| Hafızasız | `faturadaki yuvarlama sorununu kuruş hassasiyetinde düzelt` | araya girer: dosya bulunamadı | ~125 tok |
| Hafızalı | aynı prompt + `fatura → invoice` | geçer, `invoice.service.ts` bulunur | ~21 tok |
| Hafızalı | `performansı iyileştir` + kayıtlı karar | karar eklenir, soru koşullu | ~122 tok |
| Hafızalı | `kupon indirimini iyileştir` + silinmiş dosyaya bağlı karar | karar eklenmez, araya girer | ~128 tok |

Maliyetler yaklaşıktır (karakter sayısı / 4); güncel değerler için `harness prove` çalıştırın.
Yeni örnek eklemek için `examples/cases.json` dosyasına satır ekleyin; `python3 tests/test_harness.py`
bu örneklerin hepsini de doğrular.

## Gerçek projede deneme

İki gerçek repo üzerinde (kopyalarında) denendi; aşağıda Proje A ve Proje B olarak geçiyorlar.

| | Proje A (177 dosya) | Proje B (308 dosya) |
|---|---|---|
| Oturum hook'u | 109 ms, ~404 token | 150 ms, ~383 token |
| Prompt hook'u | 93 ms | 105 ms |
| `harness docs` | 14 parça | 19 parça |

Plugin yüklü gerçek Claude Code oturumlarında (`claude -p --plugin-dir`) gözlenenler:

- **Hedefsiz istek** (`bunu düzelt`) → model düzenleme yapmadı, Türkçe ve projeden türetilmiş
  seçeneklerle sordu.
- **Dosya adı verilmemiş net istek** → model önce ilgili `docs/harness` parçasını, sonra harness'ın
  gösterdiği iki dosyayı okudu.
- **Türkçe terim, İngilizce kod** → dosya eşleşmedi; model kodu bulduktan sonra terimi
  `harness alias` ile kaydetti. Sonraki denemede aynı prompt dosyayı doğrudan buldu.
- **Ölçütsüz istek** (`performansı iyileştir`) → soru sordu; cevap gelince kararı
  `harness remember` ile kaydetti. Aynı istek yeniden verildiğinde karar eklendi.

- **Sıkı mod** → `bunu düzelt` engellendi: 0 tur, 0 dolar; neden Türkçe gösterildi.
- **Tur sonu hook'u** → model bir dosyayı düzenledikten sonra ilgili doküman parçası kendiliğinden
  yenilendi ve devir kaydı oluştu; sonraki oturum başlangıcında "previous session" satırı geldi.

Etki alanı ve kullanım kaydı eklendikten sonra Proje A'da prompt hook'u ~180 ms, tur sonu hook'u
~150 ms, ilk oturum hook'u (import dizini kurulurken) ~300 ms sürdü.

Bu deneme şu hataları ortaya çıkardı ve hepsi düzeltildi: "son" kelimesinin `package.json` ile
eşleşmesi, uzun İngilizce cümlede "that" bağlacının yanlış alarm vermesi, ses dosyalarının dizine
girmesi, haritanın en kalabalık dizini tek satırda bırakması, doküman özetinin dosya yerine bir alanın
yorumunu alması ve modelin genel talimatla sözlüğe hiç yazmaması.

## Sınırlar

- Belirsizlik tespiti sezgiseldir (uzunluk, işaret zamirleri, ölçütsüz fiiller, dosya/sembol
  çapası). Sözcük listeleri Türkçe ve İngilizce; diğer dillerde yalnızca yapısal sinyaller çalışır.
- İlgili dosyalar dosya **yolu** üzerinden eşleştirilir, içerik okunmaz. `fatura` → `invoice`
  gibi diller arası eşleşme ancak sözlüğe kaydedildikten sonra çalışır.
- Hafızaya neyin yazılacağına model karar verir; harness talimat verir ama yazmayı zorlayamaz.
  Denemede model aynı kavram için üç ayrı sözlük kaydı açtı ve bir karara o tura özgü bir talimatı
  da ekledi; `harness memory` ile ara sıra gözden geçirmek gerekir.
  Karar eşleşmesi ortak sözcüğe dayanır: ilgisiz ama aynı sözcüğü taşıyan bir karar da eklenebilir.
- Dosyaya bağlı olmayan kararlar hiç bayatlamaz; yanlışsa `harness forget <id>` ile silinir.
- Üretilen doküman iskelettir: dosya listesi, dosya başındaki ilk yorum satırı ve sembol adları
  (regex ile). Açıklayıcı metni harness yazmaz; `Notes` bölümünü model ya da siz doldurursunuz.
- Bayatlık kontrolü dosya yolu + boyutuna bakar; boyutu değiştirmeyen bir düzenleme fark edilmez.
- Etki alanı ada göre eşleşir: aynı adı taşıyan iki dosya (`utils.ts` gibi) birbirine karışabilir.
  Swift ve Go gibi dosya yerine modül/paket import eden dillerde "kullananlar" listesi çıkmaz.
- Sıkı modun mesajı yalnızca Türkçe ve İngilizce; diğer dillerde İngilizce gösterilir.
- Varsayılan modda harness modele talimat ekler, modeli engellemez; son kararı model verir.
  Engelleme yalnızca sıkı modda ve yalnızca belirsiz isteklerde olur.
