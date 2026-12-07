# Financial Analyst

**BIST şirketleri için kaynaklı finansal rapor analizi.** Şirket adını veya BIST kodunu yaz, raporu bul ve sonuçtan ilgili **PDF sayfasına ve tablo satırına** git. Analyst, finansal tablo verilerini Python ile doğrular ve genel rapor sorularını yerel Ollama ile yanıtlar.

[39 saniyelik demoyu izle](docs/media/analyst-aselsan-demo.mp4) · [Yerelde çalıştır](#kurulum-ve-çalıştırma) · [Mimariyi incele](docs/ARCHITECTURE.md)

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
