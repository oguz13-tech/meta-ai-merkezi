# Meta AI Merkezi — uygulama planı

## Kabul ölçütleri

- Mevcut v2.1 Chrome indiricisi kullanılacak; eski V2 kuyrukları değiştirilmeyecek.
- Tek panel: hesap havuzu, referans, üç başlangıç promptu, tekrar promptu, başlat/duraklat/devam, indirme raporu.
- Üçüncü promptun ilk üretimi arşivlenmeden tekrar promptu gönderilmeyecek.
- Her komut diske yazıldıktan sonra tarayıcıya verilecek. Gönderimi belirsiz mesaj otomatik tekrarlanmayacak.
- Başarı sayacı gerçek, açılabilir ve diskte doğrulanmış dosyalara dayanacak.
- Merkezi geçmiş bütün hesap ve günlerde korunacak. Kayıp/bozuk dosya yeniden alınabilecek.
- Kota, oturum kaybı, bağlantı kesilmesi, eksik tarama ve eksik üretim ayrı durumlar olacak.
- Ana posta sağlayıcısı GrabMail API’sidir.
- CAPTCHA/ek kimlik doğrulaması başarı sayılmayacak; ilgili hesap müdahale bekleyecek.

## Uygulama sırası

1. Ayrı SQLite veri modeli, komut günlüğü, kurtarma ve doğrulanmış arşiv.
2. Yerel kontrol paneli ve yalnız döngüsel adrese bağlı, kimlik doğrulamalı eklenti köprüsü.
3. Mevcut indiriciye isteğe bağlı merkez bağlantısı ve hesaplar arası dosya doğrulaması.
4. Sohbet/ref/prompt sıralaması, gerçek yanıt tamamlanması ve seri sonrası arşivleme.
5. GrabMail adaptörü, ayrı profil ve hesap hazırlama işleri. Canlı Meta kayıt adımları doğrulanmadan hazır hesabı ilan etme.
6. Kesinti, çift komut, eksik dosya, sahte başarı ve yinelenen indirme testleri; yerel arayüz kabulü.

## Performans

Ek sunucu paketi gerektirmeyen Python HTTP sunucusu; SQLite WAL ve indeksler;
değişen kayıtları yazma; yalnız etkin hesapta üretim; en fazla iki eşzamanlı indirme;
dosya özeti kontrolünde boyut/değiştirme zamanı önbelleği; sabit uzun beklemeler yerine gözlemlenen işlem durumu.

## Kanıt sınırı

Yerel testler, gerçek Meta hesap açma/üretim kabulü yerine geçmez. Canlı denenen ve
denenemeyen akışlar SONUC raporunda ayrı yazılacak. Eski hesaplar, indirmeler ve V2 veritabanı korunacak.

## Uygulanan ve doğrulanan

- [x] Ayrı merkez veritabanı, hesap havuzu, referans ve dört prompt paneli.
- [x] Mevcut indiricinin 2.2 bağlantısı, merkezi arşiv ve kayıp dosya kontrolü.
- [x] Gönderim günlüğü, gecikmiş yanıt, kesinti, kota sonrası devam ve havuzun kilitlenmesini önleme.
- [x] GrabMail adaptörü ve hazırlanmakta olan aynı hesaptan devam.
- [x] Kontrollü iki seri: 40 dosya; yeniden taramada 0 ek indirme; eklenti yeniden yükleme kurtarması.
- [x] Parola izni kapalıyken alanlara dokunulmaması; izinli sentetik kayıtta şifreli saklama.
- [x] Kayıt formunu yenilemeden eklenti bağlantısının geri kurulması; aynı hesapta kullanıcı tarafından devam ettirilen kayıt hataları.
- [x] Kayıtlı promptun gönderim öncesi birebir metin doğrulaması; referansın ilk promptla birlikte hazırlanması.
- [x] Hedef görsel adedi, yanıtın tamamlanması ve seri arşivi birlikte bitmeden sonraki promptun engellenmesi.
- [x] Gecikmeli son görsel, görünür olunca yüklenen bağlantı ve aynı metnin tekrar gönderilmesi için iki serilik sentetik kontrol.
- [ ] Kullanıcının referansı ve promptlarıyla gerçek üretim, indirme ve kullanım sınırı geçişi.
