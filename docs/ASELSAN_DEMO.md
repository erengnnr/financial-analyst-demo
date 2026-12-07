# ASELSAN demosu

Soru **“ASELSAN’ın 2026 ilk dokuz ayında finansal görünümü nasıl değişti?”**
Analyst, aynı raporda sunulan 2025 ve 2026 ilk dokuz ay verilerini karşılaştırır.

[39 saniyelik arayüz demosu](media/analyst-aselsan-demo.mp4)

## İki dakikada göster

| Süre | Gösterilecek işlem | Anlatılacak nokta |
| --- | --- | --- |
| 0:00–0:25 | **Şirket araştır** sekmesinde `ASELSAN 2026 9 aylık` yaz ve **KAP’tan güncelle** düğmesine bas. | Sistem resmî finansal ve faaliyet raporunu dönem bilgisiyle bulur. |
| 0:25–0:50 | **Finansalları incele** ile özet ve gösterge tablosunu aç. | Gelir **%28,50** artarken faaliyet nakit akışı **%26,42** azaldı. İkisi aynı satın alma gücü esasındaki karşılaştırmalı sütunlardan hesaplanır. |
| 0:50–1:10 | **Faaliyet nakit akışı** satırına tıkla ve kaynak alıntısını göster. Ardından **Borçluluk ve nakit** tablosuna geç. | Nakit akışı PDF sayfa 9’a dayanır. Net finansal borç, PDF sayfa 3–4’teki borçlanma ve nakit satırlarından hesaplanır. |
| 1:10–1:45 | **Fiyatı elle gir** ve ardından **Geçmiş F/K ile kıyasla** bölümlerini kullan. | 2025 yıllık kârıyla **21,67×**, 2024 yıllık kârıyla **37,26×** hesaplanır. Her fiyat için o tarihten önce yayımlanmış kâr bilgisi kullanılır. |
| 1:45–2:00 | F/K kaynaklarını aç. | Çarpanların üzerine kurulduğu kâr yılı, pay adedi ve KAP bildirimi denetlenebilir. |

### Fiyat girdileri

| Girdi | Tarih | Fiyat | Kaynak alanı |
| --- | --- | --- | --- |
| Ana fiyat | 02.12.2026 | 142,35 TL | Demo girdisi |
| Geçmiş fiyat | 20.02.2026 | 125,00 TL | Demo girdisi |

Fiyatlar örnek girdilerdir. Raporda görülen gelir, kâr, nakit ve borç
tutarları resmî PDF’lere dayanır. Video çekiminde rapor indekslemesi için
örnek embedding kullanıldı.

## Toplu kapanış kontrolü

Önce [README’deki kurulumla](../README.md#kurulum-ve-çalıştırma) FastAPI ve
Ollama’yı başlat. Proje kökünde ikinci bir PowerShell aç ve aşağıdaki komutları
sırayla çalıştır.

```powershell
uv run --locked pytest -q
uv run --locked python scripts/check_analyst_workflow.py
```

Koç ve Tüpraş referans raporları kayıtlıysa, **Raporlar** listesinden ya da
`GET /documents` çıktısından kimliklerini al. İki raporla soru-cevap
değerlendirmesini tamamla.

```powershell
$kocId = Read-Host "Koç 2025 faaliyet raporu belge kimliği"
$tuprasId = Read-Host "Tüpraş 2025 konsolide finansal tablo belge kimliği"
uv run --locked python scripts/evaluate_financial_qa.py --document-id $kocId --tupras-document-id $tuprasId --output "data/evaluations/portfolio-final.json"
```

Twelve Data ile canlı BIST kapanışını da sınamak için, FastAPI başlatılırken
`TWELVE_DATA_API_KEY` tanımlı olmalı. Uçtan uca komuta `--live-price` ekle.

[Mimari](ARCHITECTURE.md) · [README](../README.md)
