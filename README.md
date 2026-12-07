# Financial Analyst

Analyst, şirket finansal raporlarına sorulan soruları **PDF sayfası ve tablo satırıyla** yanıtlayan yerel bir Python uygulaması. Kayıtlı resmî raporları yeniden kullanır ve uygun rapor bulunamazsa KAP üzerinden arar.

[39 saniyelik ASELSAN demosu](docs/media/analyst-aselsan-demo.mp4) · [Demo senaryosu](docs/ASELSAN_DEMO.md) · [Mimari](docs/ARCHITECTURE.md) · [Kod haritası](docs/CODE_MAP.md)

## Neler yapabiliyor?

- **Şirket araştırma.** Şirket adı veya BIST koduyla rapor bulur, gelir, marj, borç ve nakit göstergelerini kaynaklarıyla gösterir.
- **Raporla soru-cevap.** Doğrulanabilen tablo tutarlarını Python ile okur. Genel sorularda LangGraph, arama, kaynak seçimi ve yerel Ollama yanıtını yönetir.
- **Dönem karşılaştırması.** Aynı rapordaki eşit dönemleri kullanır. Örneğin 2025 ve 2026’nın ilk dokuz ayını karşılaştırır ve dönem bilgisini CSV çıktısına ekler.
- **Web ve MCP.** FastAPI arayüzü, rapor listesini, aramayı, soru-cevabı ve karşılaştırmayı sunar. Yerel MCP istemcileri aynı analiz işlevlerini çağırabilir.

## Kurulum ve çalıştırma

Python 3.13+, uv ve çalışan bir Ollama kurulumu gerekir. Komutları proje kökünden çalıştır.

```sh
uv sync --locked --group dev
ollama pull embeddinggemma
ollama pull qwen3:4b-instruct-2507-q4_K_M
uv run --locked fastapi dev src/financial_analyst/api.py
```

[Yerel arayüzü](http://127.0.0.1:8000/) aç. **Şirket araştır** alanına `ASELSAN 2026 ilk 9 ay finansal görünümü` yazıp **Soruyu yanıtla** düğmesine bas. Gelir karşılaştırmasını ve PDF kaynaklarını açabilir ya da **Raporlar** bölümünden kendi PDF’ni ekleyebilirsin.

Tarihli fiyatları elle girebilirsin. Canlı Twelve Data fiyatı isteğe bağlıdır ve `TWELVE_DATA_API_KEY` ortam değişkenini kullanır. Demo videosundaki fiyatlar örnek girdilerdir.

## Test ve MCP

```sh
uv run --locked pytest -q
uv run --locked financial-analyst-mcp
```

İlk komut otomatik testleri çalıştırır. İkinci komutu MCP istemcinde yerel `stdio` sunucu komutu olarak kullan. Uçtan uca kontrol ve referans sorular için [demo senaryosuna](docs/ASELSAN_DEMO.md#toplu-kapanış-kontrolü) bak.

Uygulama rapor dizinini yerelde `data/` klasörüne yazar. Kaynak sayfaları değerlendirmeyi denetlenebilir kılar. Ayrıştırma kapsamı raporun düzenine ve doğrulanabilen tablo başlıklarına bağlıdır.
