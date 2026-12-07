# Financial Analyst

**BIST şirketleri için kaynaklı finansal rapor analizi.** Şirket adını veya BIST kodunu yaz, raporu bul ve sonuçtan ilgili **PDF sayfasına ve tablo satırına** git. Analyst, finansal tablo verilerini Python ile doğrular ve genel rapor sorularını yerel Ollama ile yanıtlar.

[39 saniyelik demoyu izle](docs/media/analyst-aselsan-demo.mp4) · [Kullanılan teknolojiler](#kullanılan-teknolojiler) · [Yerelde çalıştır](#kurulum-ve-çalıştırma)

[![ASELSAN finansal inceleme demosu. 2025 ve 2026 ilk dokuz ay göstergeleri ve kaynaklı değerlendirme.](docs/media/analyst-demo-preview.webp)](docs/media/analyst-aselsan-demo.mp4)

## Örnek çıktı

> ASELSAN’ın 2026 ilk dokuz ayında finansal görünümü nasıl değişti?

| Gösterge | İlk 9 ay 2025 | İlk 9 ay 2026 | Değişim | Kaynak |
| --- | ---: | ---: | ---: | --- |
| Konsolide gelir | 117.890.283 bin TL | 151.486.106 bin TL | **+%28,50** | PDF s. 6 |
| Esas faaliyet kârı | 34.085.260 bin TL | 39.308.750 bin TL | **+%15,32** | PDF s. 6 |
| Faaliyet nakit akışı | 31.258.043 bin TL | 22.998.149 bin TL | **−%26,42** | PDF s. 9 |

Karşılaştırma, aynı rapordaki iki dokuz aylık sütunu 30 Eylül 2026 satın alma gücü esasına göre kullanır. Her kaynak bağlantısı arayüzde ilgili PDF sayfasına açılır. [KAP bildirimi](https://www.kap.org.tr/tr/Bildirim/1688432) · [Demo senaryosu](docs/ASELSAN_DEMO.md)

## Nasıl çalışır?

1. **Raporu bul.** Analyst önce şirket ve dönemle eşleşen kayıtlı PDF’yi kontrol eder. Uygun kayıt bulunamazsa KAP’ta arar. Elle PDF yüklemek de mümkün.
2. **Kaynağı doğrula.** Python desteklenen finansal tablolardan değerleri, dönemi ve birimi doğrular. Genel sorularda LangGraph, rapor içi aramayı, Qwen yanıtını ve alıntı denetimini yönetir.
3. **Sonucu incele.** FastAPI arayüzünde göstergeleri karşılaştır, kaynak satırlarını aç, borç ve nakdi incele veya karşılaştırmayı CSV olarak indir. Yerel MCP istemcisinden de kayıtlı raporları listeleyebilir, arayabilir ve sorgulayabilirsin.

[Mimari](docs/ARCHITECTURE.md) · [Dosya ve fonksiyon haritası](docs/CODE_MAP.md)

## Kullanılan teknolojiler

| Teknoloji | Projedeki görevi |
| --- | --- |
| **RAG ve Ollama** | `embeddinggemma` ile üretilen vektörlerin benzerliğini finansal terim ve yıl eşleşmeleriyle birleştirir. Bulunan rapor pasajları yerel `Qwen3 4B Instruct` modeline bağlam olarak verilir. |
| **LangGraph** | PDF içe aktarma ve soru-cevap için iki ayrı akış yönetir. Soru akışı tabloyu kontrol eder, gerekirse kaynak arayıp yanıt üretir, alıntıyı doğrular ve hatada tek düzeltme dener. |
| **FastAPI ve Pydantic** | Rapor yükleme, soru-cevap ve dönem karşılaştırması API’lerini sunar. İstek ve yanıt şemalarını doğrular, işlem adımlarını web arayüzüne aktarır. |
| **Python, pypdf ve Decimal** | PDF metnini sayfa numarasıyla çıkarır. Dönem, para birimi ve ölçek doğrulandıktan sonra tutar ve marj farklarını `Decimal` ile hesaplar. |
| **SQLite ve MCP** | SQLite rapor parçalarını, vektörlerini ve resmî kaynak bilgisini yerelde saklar. MCP aynı kayıtlar üzerinde listeleme, arama, soru-cevap ve karşılaştırma araçları sunar. |
| **HTML, CSS ve JavaScript** | Rapor seçimi, kaynak alıntıları, PDF sayfa bağlantıları ve CSV çıktısı için web arayüzünü oluşturur. |

## Bu projede öğrendiklerim

- **RAG aramasını ölçerek iyileştirmek.** Finansal bir terimin ve yılın doğru sayfada birlikte geçmesi, yalnızca vektör benzerliğine göre geride kalan tabloyu öne çıkarabiliyor. Arama ve kaynak seçimini ayrı adımlar olarak gözlemlemeyi öğrendim.
- **Model yanıtını kaynakla denetlemek.** Alıntıyı seçilen PDF pasajında aramayı, kanıt yetersizse bunu kullanıcıya belirtmeyi ve doğrulama adımını LangGraph’ta koşullu yönlendirmeyle yönetmeyi öğrendim.
- **Finansal değerleri karşılaştırılabilir tutmak.** Aynı tablodaki 2025 ve 2026 ilk dokuz ay sütunlarını eşleştirip para birimi, ölçek ve satın alma gücü bilgisini sonuçla birlikte taşımayı öğrendim.
- **Bir analiz işlevini birden fazla arayüze açmak.** Arama ve hesaplama katmanını FastAPI ve MCP üzerinden yeniden kullanmayı, açık API şemaları ve referans tutarlarla bu davranışı test etmeyi öğrendim.

## Kurulum ve çalıştırma

Gereksinimler **Python 3.13+, uv ve çalışan bir Ollama kurulumu**.

```sh
git clone https://github.com/erengnnr/financial-analyst-demo.git
cd financial-analyst-demo
uv sync --locked --group dev
ollama pull embeddinggemma
ollama pull qwen3:4b-instruct-2507-q4_K_M
uv run --locked fastapi dev src/financial_analyst/api.py
```

[Yerel arayüzü](http://127.0.0.1:8000/) aç. **Şirket araştır** alanına `ASELSAN 2026 ilk 9 ay finansal görünümü` yaz ve **Soruyu yanıtla** düğmesine bas. API uçlarını [Swagger](http://127.0.0.1:8000/docs) üzerinden de inceleyebilirsin.

Tarihli fiyatları elle girebilirsin. Canlı Twelve Data fiyatı isteğe bağlıdır ve `TWELVE_DATA_API_KEY` ortam değişkenini kullanır. Demo videosundaki fiyatlar örnek girdilerdir.

## Doğrulama ve MCP

```sh
uv run --locked pytest -q
uv run --locked financial-analyst-mcp
```

İlk komut otomatik testleri çalıştırır. İkinci komut MCP istemcisinin yerel `stdio` sunucusunu başlatır. [Uçtan uca kontrol](docs/ASELSAN_DEMO.md#toplu-kapanış-kontrolü), ASELSAN örneğindeki dönem değerlerini, PDF kaynaklarını ve MCP araçlarını denetler.

Uygulama rapor indeksini yerelde `data/` klasörüne yazar. Otomatik tablo okumanın kapsamı PDF düzenine ve doğrulanabilen sütun başlıklarına bağlıdır.
