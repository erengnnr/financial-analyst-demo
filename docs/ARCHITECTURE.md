# Analyst mimarisi

Analyst, FastAPI üzerinden web arayüzüne ve yerel `stdio` üzerinden MCP
istemcisine hizmet verir. İki arayüz aynı rapor deposunu, arama işlevini
ve finansal hesapları kullanır. İşlem adımlarını izlemek için web
arayüzü soru-cevap akışından gelen ilerleme olaylarını gösterir.

## Uygulama bileşenleri

```mermaid
flowchart TD
    Web["Web arayüzü"] --> API["FastAPI"]
    Client["MCP istemcisi"] --> MCP["Yerel MCP sunucusu"]
    API --> Queries["Rapor sorguları ve hesaplar"]
    MCP --> Queries
    API --> Import["Rapor keşfi ve içe aktarma"]
    Import --> KAP["KAP ve şirket arşivi"]
    Import --> Store[("SQLite")]
    Queries --> Store
    API --> Research["Şirket incelemesi ve değerleme"]
    Research --> Import
    Research --> Queries
    Research --> Price["Tarihsel fiyat veya elle giriş"]
```

| Bileşen | Sorumluluk |
| --- | --- |
| FastAPI ve web | PDF yükleme, rapor seçme, kaynaklı soru-cevap, dönem karşılaştırması ve şirket araştırması. |
| LangGraph | Resmî PDF içe aktarma ve rapor soru-cevap akışlarını ayrı graflarla yönetir. |
| Rapor deposu | SQLite içinde belge, sayfa metni, embedding ve resmî kaynak bilgisi tutar. Aynı rapor tekrar kullanılabilir. |
| Python hesapları | Aynı kapsam ve dönemdeki tutarları doğrular. Birim, ölçek, satın alma gücü ve kaynak satırını sonuca ekler. |
| Ollama | `embeddinggemma` ile rapor ve soru vektörlerini oluşturur. Qwen ile genel sorular için kaynak seçer ve yanıt üretir. |
| MCP | Kayıtlı raporlarda listeleme, arama, soru-cevap ve eşit dönem karşılaştırması araçlarını sunar. |

## Rapora soru sorma

```mermaid
flowchart TD
    Question["Soru ve belge kimliği"] --> Table{"Doğrulanmış tablo sonucu var mı?"}
    Table -->|Evet| Answer["Kaynaklı yanıt"]
    Table -->|Hayır| Search["Hibrit arama"]
    Search --> Model["Kaynak seçimi ve yanıt üretimi"]
    Model --> Verify{"Alıntılar ve atıflar geçerli mi?"}
    Verify -->|Geçerli ve kanıtlı| Answer
    Verify -->|Yeterli kanıt yok| Insufficient["Yetersiz bilgi yanıtı"]
    Verify -->|İlk doğrulama hatası| Repair["Bir kez düzelt"]
    Repair --> Verify
    Verify -->|Düzeltme başarısız| Error["İşlem hatası"]
```

Desteklenen tablo sorularında Python, tutarı ve kaynak satırını model
çağrısı olmadan verir. Genel sorularda hibrit arama, embedding benzerliğini
finansal terim ve yıl eşleşmeleriyle birleştirir. Her yanıt seçili
`document_id` kapsamındadır. İşlem izi, hangi yolun çalıştığını, adım
sürelerini ve model çağrılarını kaydeder.

## Şirket araştırması ve fiyat

**KAP’tan güncelle** şirketin bildirimlerini tarar ve doğrulanan PDF kayıtlarını
yerel kataloğa ekler. **Finansalları incele**, seçilen dönem için konsolide
PDF’yi LangGraph ile içeri aktarır. Python, rapordaki karşılaştırmalı
sütunlardan gelir, faaliyet kârı, faaliyet nakit akışı ve marjları çıkarır.
Borç ve nakit analizi bilanço kapanış tarihlerini kullanır.

**Soruyu yanıtla**, önce şirket ve dönemle eşleşen doğrulanmış yerel raporu
arar. Uygun rapor kayıtlıysa onu kullanır. Eksikse KAP’ın BIST şirket dizini,
rapor keşfi ve içe aktarma işlevleri devreye girer. Yanıt, seçilen rapor
kapsamından üretilir.

Selamlaşma ve temel finans terimleri kısa yanıt kurallarından döner. Hava
durumu sorusu, şehir adı verildiğinde Open-Meteo’ya yönlendirilir.

F/K hesabında fiyat tarihi, o tarihten önce yayımlanmış raporları belirler.
Piyasa değeri fiyat × ihraç edilmiş pay adedi olarak, F/K ise piyasa değeri ÷
yıllık ana ortaklık kârı olarak hesaplanır. Geçmiş kıyasta ikinci tarih için
aynı kurallar uygulanır. Fiyat, pay adedi veya yıllık kâr eksikse ilgili
hesap için neden gösterilir.

[Dosya ve fonksiyon haritası](CODE_MAP.md) · [ASELSAN demosu](ASELSAN_DEMO.md)
