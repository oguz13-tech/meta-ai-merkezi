# Meta AI Üretim Merkezi

[Ana kılavuzdaki](../README.md) kurulumdan sonra `META_AI_MERKEZ.bat` dosyasını açın.
Python, Pillow, Playwright ve uygulamaya özel Chromium gerekir.
Python bağımlılıkları ana klasördeki `requirements.txt` dosyasında sabitlenmiştir.
Eski `META_AI_V2.bat`, V2 iş veritabanı ve önceki indirilen dosyalar ayrı tutulur.

## Kullanım

### Ürün arka planı

**Ürün arka planı · Excel** bölümünde tedarikçi Excel’ini seçip listeyi hazırlayın.
Hesabı ve düzenleme talimatını seçerek işi başlatın. Her dolu görsel hücresi
kendi ürünü, Excel konumu ve Meta AI sohbetiyle takip edilir.

Kaliteyi geçen görseller Link Merkezi’ne otomatik gönderilir. Doğrulanan bağlantı
kendi hücresine kaydedilir. Kaliteyi geçemeyen görsel yeni bir sohbette yeniden
denenir. Deneme hakkı tükenen görsel, hata nedenleriyle rapora girer ve sıradaki
görseller işlenmeye devam eder.

İş sonunda sistem kaynak Excel’i koruyarak çıktı Excel’ini ve hata raporunu kaydeder.
Tamamlanan işi isterseniz **Karşılaştır** ile kontrol edebilirsiniz. İş sürerken de
o ana kadar doğrulanmış bağlantıları içeren bir Excel kopyası indirebilirsiniz.

### Kayıtlı akışlar ve ertesi gün devam

Üretim bölümünün üstündeki **Kayıtlı akışlar** alanında akış seçilir. Yeni akış
hazırlamak için **Yeni akış hazırla**, isim verip saklamak için **Akışı kaydet**
kullanılır. Referans, dört prompt ve seri ayarları ayrı ayrı her akışta tutulur.
Henüz tamamlanmamış akışlar da kaydedilebilir; başlatma sırasında eksik alanlar
kontrol edilir. **Kopyasını kaydet** mevcut kaydı değiştirmeden ayrı akış oluşturur.
Alanlar yazılırken geçici taslak korunur; kayıtlı akışı güncellemek için Kaydet gerekir.

Başlatırken kayıtlı akışı ve hazır hesapları seçin. Varsayılan başlatma biçimi aynı
hesapta aynı akışın mevcut işini ve sohbetini sürdürür. Tarihin değişmesi tek başına
yeni sohbet açmaz. Kullanım sınırındaki hesabın önce oturum kontrolüyle yeniden
hazır olduğu doğrulanmalıdır; kota kendiliğinden sıfırlanmış sayılmaz.

Yeni akış, değişen referans veya değişen promptlar yeni sohbet oluşturur. Aynı
akış için de **Bu kez yeni sohbet aç** seçilebilir. Kayıtlı akışı düzenlemek devam
eden işin komutlarını değiştirmez. Başka bir akış çalışıyorsa önce duraklatılmalıdır;
gönderilmekte olan komutun tamamlanması beklenir. Belirsiz gönderimli iş aynı
akışta otomatik sürdürülmez; Üretim oturumlarında kontrol edilir.

Tamamlanmış bir akış yeniden başlatılırken seri sınırı yeni devam dönemine uygulanır:
önceki iş iki seri üretmişse ve sınır 1 ise aynı sohbette bir seri daha üretilir.
Sınır 0 ise kota görülene kadar devam eder. Her yeni kayıtlı akış ayrı kategoridir;
referans ve promptları aynı olsa bile eski bir kategoriye veya akışsız işe bağlanmaz.

1. **Yeni hesap aç:** Adet ve GrabMail alan adı seçin. Ad ve yetişkin doğum tarihi
   otomatik oluşturulabilir. İş duraklatılabilir; aynı hesap ve komutla devam edilir.
2. **Hesap havuzu:** Hazır hesapların oturumunu kontrol edin. Mevcut hesaplar da
   eklenebilir. Her uygulama profili ayrı oturuma sahiptir. Mevcut Chrome profilini
   kullanacaksanız eklenti menüsüne tek kullanımlık eşleştirme kodunu girin.
3. **Üretim:** Referans ve dört promptu doldurun. Üçüncü prompt ilk seriyi oluşturur;
   arşiv kontrolünden sonra dördüncü prompt tekrar edilir. İlk denemede seri sınırı 1'dir.
   Sınır 0 seçilirse hesapta kullanım sınırı görülene kadar devam edilir.
4. **Arşiv:** Chrome'un gerçek indirme klasörünü belirtin. Dosyalar açılıp SHA-256
   ile doğrulandıktan sonra doğrudan akış adı klasörüne alınır. Aynı akışın farklı
   hesap ve oturumlarda üretilen yeni görselleri burada birlikte toplanır. Akış
   bilgisi olmayan kayıtlar `Akışsız` klasörüne alınır. Önceki arşivler taşınmaz;
   mevcut dosyaları tanıma ve tekrar indirmeyi önleme davranışı korunur.
   Medyadan alınan Chrome kopyaları da `MetaAI_Akislar/<akış adı>` altında tutulur.
   Aynı içerik başka kategoride önceden varsa yeni kategorinin klasörüne yerel,
   doğrulanmış kopyası konur; eski kategorinin klasörüyle karıştırılmaz. Aynı ya da
   Windows'ta aynı klasör adına dönüşen iki ayrı akış varsa ikinci ada kimlik eklenir.
   Akışın ilk kullandığı klasör sabittir; akış adını sonradan değiştirmek geçmiş
   dosyaları taşımaz veya kategorileri birleştirmez.

## Korunan durumlar

- Aynı portta tek sunucu çalışır; kısayolu yeniden açmak mevcut merkeze bağlanır.
- Her komut önce kalıcı günlüğe yazılır; eklenti aynı komutun sonucunu tekrar
  bildirir, aynı mesajı yeniden göndermez. Belirsiz gönderimde kullanıcı kararı gerekir.
- Üretim öncesi kütüphanedeki eski kaynaklar yalnız listelenir; dosya indirilmez.
  Her seri sonunda yalnız başlangıç listesinden sonra oluşan görseller indirilir.
  Her üretim işinin indirme kuyruğu ayrıdır; eski akışın bekleyenleri yeni akışa taşınmaz.
- Eksik üretim, eksik indirme ve kullanım sınırı birbirinden ayrıdır.
- Aynı dosya farklı hesapta da tanınır. Kayıp/bozuk arşiv dosyası yeniden alınabilir.
- Doğrulanan eski dosyalarda boyut ve değiştirme zamanı önbelleği kullanılır;
  “Kayıp dosyaları kontrol et” işlemi dosyaları yeniden açıp özetlerini hesaplar.
- Eklentinin bağımsız indirme paneli korunmuştur. Merkez bağlantısı isteğe bağlıdır.
- Eklenti yenilenirse gönderilmemiş form ve referans korunur; bağlantı sayfa
  yenilenmeden geri kurulur. Başlamış ve sonucu belirsiz prompt tekrarlanmaz.
- Prompt metni göndermeden önce kayıtlı metinle karşılaştırılır. Referans, satır
  sonları ve metin editörün yapıştırma akışıyla korunur.
- Üçüncü ve tekrar promptlarında yanıt bittikten sonra kütüphane kontrol edilir.
  İlgili serinin hedef adedi eksikse kütüphane en fazla üç kez kontrol edilir.
  Eksik giderilemezse uyarı kaydedilir ve seri sınırı dolmadıysa sonraki prompta
  geçilir. Eksik dosyalar doğrulanmış sayılmaz; sonraki taramalar yeniden deneyebilir.
  Arşiv komutu hata verirse ilk denemeden sonra en fazla üç kez yeniden denenir;
  üretim serisinde yine başarısızsa eksiklik kaydedilip devam edilir. Kota sonrası
  son arşiv başarısız olsa da sıradaki hesap engellenmez. Başlangıç kütüphanesi ve
  sonucu belirsiz mesajlar bu devam kuralına dahil değildir.
  Sohbetin kaydırmayla yüklenen önizlemeleri birikimli sayılır; kesin adet diskteki
  doğrulanmış kütüphane farkından alınır. Başlangıç promptlarının görselleri ayrı tutulur.
- Belirsiz bir gönderimde “Mevcut yanıtı kontrol et” yalnız son eşleşen mesajın
  yanıtını okur. Yeni mesaj göndermez. Yeni mesaj eklenmişse eski yanıtı sahiplenmez.

## Açık sınırlar

- Meta'nın CAPTCHA/insan doğrulaması otomatik aşılmaz. Hesap hazır sayılmaz;
  ilgili profil kullanıcı müdahalesi için korunur.
- Yeni kayıt için otomatik parola oluşturma varsayılan olarak kapalıdır. Kullanıcı
  izin verirse yalnız yeni parola oluşturma ekranında çalışır; mevcut hesabın giriş
  parolası otomatik doldurulmaz. Parola Windows kullanıcısına bağlı şifrelenir;
  komut günlüğüne, CSV'ye veya düz metin dosyasına yazılmaz.
- GrabMail'in ücretsiz API sınırları ve Retry-After beklemeleri uygulanır. Kodlar
  yalnız kayıtlı kutudan, Meta göndereninden ve güncel istek zamanından sonra alınır.
  Genel kutuyu adresi bilen herkes okuyabilir; mesajlar 5 gün tutulur.
- Kullanım hakkının gece yarısı açıldığı varsayılmaz. Kota görülen hesap yeni bir
  oturum kontrolüyle tekrar hazır duruma alınabilir.
- Galeride sunulan en büyük aday indirilir. Meta'nın sunduğu dosyanın orijinal
  çözünürlük olduğuna ilişkin garanti verilmez. Hesabın sunmadığı bir kaynak
  kurtarılmış sayılmaz; tarama sonunun gözlenmesi sunucu toplamını kanıtlamaz.
- Chrome'un ilk indirdiği dosya ile merkezi arşiv kopyası ayrı kalabilir. İlk
  dosyalar otomatik silinmez; yeni tarama doğrulanmış merkezi kopyayı kullanır.

## Eklenti güncellemesi

Eklenti klasörü `MetaAI_Toplu_Indirici_v2_1`; güncel sürüm `manifest.json` içindedir.
Uygulamaya ait profiller bu eklentiyle açılır. Chrome, elle yeniden yükleme sonrasında
geliştirici modu isteyebilir. Kullanıcının mevcut Chrome ayarları otomatik değiştirilmez.
Güncel akış yeni profili kısa bir çevrimdışı aşamada Chrome'un kendi profil ayar
API'siyle hazırlar; bu sırada eklentiler kapalıdır ve hesap komutları çalışmaz.
İzin diske kaydedildiği doğrulanınca normal uygulama Chrome'u ve eklenti açılır.
Korunan profil dosyalarının doğrulama özetleri kopyalanmaz veya değiştirilmez.
Hazırlık yalnız `meta_ai_center_data/profiles/<hesap kimliği>` altında yapılır.
Bağlantı başlangıcı tamamlanmadan kayıt/üretim komutu gönderilmez; ilk sayfanın
açılmaması otomatik toparlanır. Başlamış bir Meta kayıt formu bu amaçla yenilenmez.

## Testler

`python -m pytest -q`

`python tests/profile_browser_acceptance.py`

Bu yerel Chrome testi gerçek hesap açmaz; dış ağ engellidir. Yeni profil hazırlığı,
geciken bağlantının otomatik toparlanması ve kayıtlı profilin yeniden açılması
uygulamanın gerçek başlatma yoluyla sınanır.

`node --test MetaAI_Toplu_Indirici_v2_1/tests/queue.test.cjs MetaAI_Toplu_Indirici_v2_1/tests/bridge.test.cjs`

`node MetaAI_Toplu_Indirici_v2_1/tests/production-dom.cjs`

`node MetaAI_Toplu_Indirici_v2_1/tests/signup-dom.cjs`

`node MetaAI_Toplu_Indirici_v2_1/tests/password-gate.cjs`

Kontrollü bütünleşme testi, ayrı Chromium ve sahte Meta sayfalarıyla gerçek eklentiyi,
yerel sunucuyu ve diske indirmeyi birlikte kullanır. İki seride 40 dosya doğrulanmış;
ikinci tam taramada yeni indirme sayısı sıfır bulunmuştur. Eklentinin yeniden
yüklenmesinden sonra bağlantının toparlanması da sınanmıştır. Bu, canlı Meta üretim testi değildir.

## Arka planda çalışma, duraklatma ve kapanış

Üretim işçisi Windows kullanıcı oturumunda çalışır. Panel kapatıldığında,
küçültüldüğünde veya yenilendiğinde sıra devam eder. Kısayolu yeniden açınca
aynı işçi, işler ve çalışma adımları görünür. **Arşiv ve ayarlar** bölümünde
**Windows oturumu açıldığında arka planda başlat** seçeneği başlangıçta kapalıdır.
Açıldığında Windows oturumu ile işçi başlar ve panel kısayoldan açılır.

**Tüm işleri duraklat** seçildiğinde yeni adımlar bekler. Açık işlemlerin
sonuçları kaydedilir. **Güvenle kapat** işçinin yeni komutlarını durdurur,
sürmekte olan işlemlere 30 saniyeye kadar süre verir ve uygulamanın kendi
profillerini kapatır. Bir sonraki başlangıçta etkin işler son kayıtlı
adımdan sürer. Kullanıcının duraklattığı işler Devam et seçilince sürer.

Sohbetin doğrulanmış mesaj kaydı, yerel arşiv, kalite kararı, Medya temizliği,
bağlantı ve Excel çıktısı ayrı ayrı kaydedilir. Kesinti sonrası önce mevcut
sohbet, yerel dosya veya yükleme kaydı kontrol edilir. Sonucu doğrulanamayan
gönderim ya da yükleme inceleme bekler. Geçici hatalar kayıtlı bekleme süresiyle
yeniden denenir. Bekleyen Medya temizliği yalnız ilgili hesabın yeni işini
bekletir ve silmeden önce o işe ait arşiv dosyasının içeriği doğrulanır.
Doğrulanmış bağlantılar hücre adresleriyle kaydedilir. Deneme sırasında güncel
çıktı istenebilir. Son Excel, kuyruk ve bekleyen Medya temizliği tamamlandığında
otomatik oluşturulur.

24.11.2026 / 2.2.5 — İndirme sonrası Medya temizliği
Merkezde tüm üretim işi ve son arşiv doğrulaması bittikten sonra, bağımsız indiricide tüm kuyruk tamamlanınca doğrulanmış görseller Meta AI Medya sekmesinden silinir. Her seri arasında silinmez. Yerel dosyalar ve kalıcı indirme geçmişi korunur. Silmeden hemen önce fiziksel kopya yeniden denetlenir. Eksik kopya, duraklatma ve etkin indirme silmeyi engeller. Yalnız tara ve 3 görsel dene temizlik yapmaz. Merkezde eski başlangıç görselleri korunur. Silme başarısızsa merkez işi kontrol bekler; Devam et ile yalnız temizlik yeniden denenir. Test: 115 Python, 56 Node; iki sentetik görselde gerçek eklentiyle indirme/silme/yenileme geçti. Gerçek hesapta toplu silme denenmedi.
