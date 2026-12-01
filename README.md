# Meta AI Üretim Merkezi

Windows’ta yerel çalışan üretim paneli ve Chrome için Meta AI kütüphane indiricisi. Panel kayıtlı akışları, üretim sırasını ve doğrulanmış görsel arşivini yönetir. Chrome eklentisi panelden bağımsız olarak da çalışır.

## Windows’ta kurulum

Python 3.11 veya üzeri ve Google Chrome gerekir. Proje klasöründe şu komutları çalıştırın.

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
.\META_AI_MERKEZ.bat
```

Panel varsayılan olarak `http://127.0.0.1:8766` adresinde açılır. Bağımsız indirici için Chrome’da `chrome://extensions` sayfasını açın, geliştirici modunu etkinleştirin ve **Paketlenmemiş öğe yükle** ile `MetaAI_Toplu_Indirici_v2_1` klasörünü seçin.

Panelin ayrıntılı kullanımını [merkez kılavuzundan](meta_ai_center/README.md), Chrome eklentisinin kullanımını [indirici kılavuzundan](MetaAI_Toplu_Indirici_v2_1/KURULUM_VE_KULLANIM.txt) okuyabilirsiniz. [Bakım kılavuzu](BASLATMA_BILGISI.txt) yedekleme ve güncelleme komutlarını içerir.

## Excel ve Link Merkezi

Excel görsel hücreleri, ürün maskesi ve bulut bağlantıları için ayrı Görsel Orjinleştirme projesi gerekir. Bu proje kuruluysa `GORSEL_ORJINLESTIRME_ROOT` ortam değişkenini onun klasörüne, `KATALOG_BULUT_AYARLARI` değişkenini bulut sağlayıcı ayarlarının bulunduğu klasöre yönlendirin. Bu ayarlar kendi kurulumunuza özeldir.

## Yerel testler

```powershell
python -m pip install pytest
python -m pytest -q
$tests = Get-ChildItem MetaAI_Toplu_Indirici_v2_1/tests -Filter '*.test.cjs' | Where-Object Name -ne 'browser.test.cjs'
node --test @($tests.FullName)
```

Python testlerinin bir bölümü Görsel Orjinleştirme bileşenlerini kullanır. Tarayıcı içeren Node testleri için Node.js 20 veya üzeri gerekir. Önce `npm ci`, ardından `npx playwright install chromium` çalıştırın. HTTPS kullanan sentetik testlerde, OpenSSL ile yalnız test amaçlı bir anahtar ve sertifika üretin.

```powershell
New-Item -ItemType Directory -Force MetaAI_v21_test_evidence | Out-Null
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=localhost' -keyout MetaAI_v21_test_evidence/fixture-key.pem -out MetaAI_v21_test_evidence/fixture-cert.pem
```

İlk çalıştırmada oluşturulan hesap veritabanı, Chrome profilleri, yerel çıktılar ve arşiv Git dışında tutulur.
