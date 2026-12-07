# Financial Analyst kod haritası

Uygulama modülleri `src/financial_analyst/` altında. Bu harita,
değişiklik veya hata için ilk okunacak fonksiyonları gösterir.

## Soru-cevap

```mermaid
flowchart TD
    Q["FastAPI soru isteği"] --> T{"Tablo yanıtı doğrulandı mı?"}
    T -->|Evet| A["Kaynaklı yanıt"]
    T -->|"Hayır veya genel soru"| R["RAG arama ve cevap üretimi"]
    R --> V["Alıntı ve atıf doğrulama"]
    V -->|Geçerli| A
    V -->|"İlk doğrulama hatası"| C["Tek düzeltme isteği"]
    C --> V
```

| Sorun veya görev | İlk okunacak bağlantılar |
| --- | --- |
| Arayüzde cevap ya da işlem adımları görünmüyor | `web/assets/analyst.js::askWithProgress` → `POST /questions/stream` → `api.py::question_document_stream` → `rag.py::stream_report_question`. |
| PDF yükleme veya yanlış sayfa metni | `POST /documents` → `api.py::upload_document` → `rag.py::index_report` → `documents.py::extract_pdf_chunks` → embedding → `documents.py::ReportStore.save`. |
| Resmî rapor bulunamadı veya yanlış belge geldi | `GET /official-reports` → `official_reports.py::find_official_reports`. İçe aktarma `POST /official-reports/import` → `official_reports.py::import_official_report` → kayıt kontrolü → PDF indirme → mevcut belgeyi kullanma veya indeksleme. |
| KAP keşfi veya şirket araştırması | `POST /research/discover` → `kap_discovery.py::refresh_kap_catalog`. Finansal inceleme `research.py::review_company_financials`, nakit ve borç hesabı `balance_sheet.py::review_balance_sheet` içinde. |
| Fiyat tarihi, yıllık kâr veya F/K farkı | `POST /research/valuation` → `valuation.py::calculate_market_valuation` → `market_price.py::lookup_market_price`. Pay adedi ve yıllık kâr, her fiyat için ayrı rapor tarihine göre seçilir. |
| FastAPI ve MCP arama sonucu farklı | `api.py::search_document` ve `mcp_server.py::search_report` aynı `report_queries.py::search_report_sources` işlevini kullanır. İki uygulamanın veri klasörünü karşılaştır. |
| Tutar, yıl veya birim yanlış | `rag.py::_try_table_answer` → `verified_answers.py::answer_from_table` → `comparisons.py::verified_report_value` → `_tables`. Sorunun tanınması `verified_answers.py::table_question` içinde. |
| RAG doğru sayfayı bulamıyor | `rag.py::retrieve_chunks` → `search_ranking.py::rank_anchors` → `rag.py::_expand_context`. Vektör sırasına finansal terim ve yıl eşleşmeleri eklenir. |
| Doğru sayfa bulundu ama yanlış kaynak veya cevap geldi | `rag.py::_select_answer_sources` → `llm.py::select_report_sources`. Ardından `llm.py::answer_report_question` ve `rag.py::_validate_grounded_answer`. Geçersiz alıntı veya atıfta bir düzeltme denenir. |
| Dönem farkı veya yüzde yanlış | `POST /comparisons` → `api.py::compare_document` → `comparisons.py::compare_report_periods` → `metrics.py::calculate_period_change`. |
| İşlem izi boş veya model çağrısı görünmüyor | `rag.py::_observe_node` adımı kaydeder, `llm.py::_request_chat` model çağrısını kaydeder. `api.py`, `question_trace.py::QuestionTrace.finish` ile kaydı tamamlar. İstemci `X-Run-ID` ile `GET /question-runs/{run_id}` çağırır. |
| Değerlendirme beklenmeyen sonuç veriyor | `scripts/evaluate_financial_qa.py::evaluate_case`, `POST /questions` yanıtını `evaluation.py::assess_answer` ile değerlendirir ve işlem izini `measure_trace` ile ölçer. Beklenen değerler proje kökündeki `evals/financial_qa.json` dosyasında. |

## Veri ilişkileri

| Veri | Anahtar ve ilişki |
| --- | --- |
| `reports.sqlite3` → `reports` | `document_id` birincil anahtar. JSON `payload` alanı rapor bilgilerini ve sayfa numarası, metin, embedding içeren parçaları tutar. |
| `reports.sqlite3` → `official_report_sources` | `candidate_id` birincil anahtar. `document_id` → `reports.document_id`. Bir belge birden fazla resmî kaynak kaydıyla eşleşebilir. |
| `reports.sqlite3` → `official_report_catalog` | KAP keşfinin eklediği `candidate_id`, şirket ve kaynak bilgisi. Rapor içe aktarıldığında aynı aday kimliği kaynak kaydına bağlanır. |
| `question-runs.sqlite3` → `question_runs` | `run_id` birincil anahtar. Soru isteğinin `X-Run-ID` değeriyle eşleşir. Adım süreleri, sayfalar ve model çağrıları JSON `payload` alanında tutulur. |

## Hata inceleme örneği

Brüt kâr sorusu yanlışsa önce işlem izinden `verified_table_answer` ya da
`retrieve_sources` adımına bak. Tablo yolunda soru kalıbını ve finansal
satırın seçimini kontrol et. RAG yolunda arama adayları ile modelin
seçtiği sayfayı karşılaştır. Düzelttikten sonra aynı belge ve referans
soruyla tekrar ölç. Komutlar `README.md` dosyasında.
