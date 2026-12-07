"use strict";

const byId = (id) => document.getElementById(id);
const reportList = byId("report-list");
const uploadForm = byId("upload-form");
const officialForm = byId("official-form");
const officialResults = byId("official-results");
const questionForm = byId("question-form");
const comparisonForm = byId("comparison-form");
const researchForm = byId("research-form");
const questionResult = byId("question-result");
const comparisonResult = byId("comparison-result");
const researchResult = byId("research-result");
const modeButtons = [...document.querySelectorAll("[data-mode]")];
const numberFormat = new Intl.NumberFormat("tr-TR", {maximumFractionDigits: 20});
const scales = {ones: "", thousand: "bin", million: "milyon", billion: "milyar"};
const metrics = {
    revenue: "Konsolide gelir",
    operating_profit: "Esas faaliyet kârı",
    operating_cash_flow: "Faaliyet nakit akışı",
    gross_margin: "Brüt kâr marjı",
    operating_margin: "Esas faaliyet kâr marjı",
    net_margin: "Net kâr marjı",
};
const debtMetrics = {
    cash_and_equivalents: "Nakit ve nakit benzerleri",
    gross_financial_debt: "Brüt finansal borç",
    net_financial_debt: "Net finansal borç",
};
const marginFormat = new Intl.NumberFormat("tr-TR", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const questionSteps = {
    verified_table_answer: "Finansal tablo doğrulaması",
    verified_accounting_basis: "Muhasebe standardı doğrulaması",
    retrieve_sources: "Raporda arama",
    select_source: "Kaynak seçimi",
    generate_answer: "Yanıt üretimi",
    validate_answer: "Kanıt doğrulama",
    repair_answer: "Yanıtı düzeltme",
};
const durationFormat = new Intl.NumberFormat("tr-TR", {maximumFractionDigits: 2});
let reports = [];
let selectedReport = null;
let researchContext = null;
let busy = false;

function element(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
}

function sourceLink(label, url) {
    const link = element("a", label, "source-link");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
}

function message(id, text) {
    const node = byId(id);
    node.textContent = text;
    node.hidden = !text;
}

function userFacingError(detail) {
    if (detail.startsWith("ConnectError:")) {
        return "Ollama’ya ulaşılamadı. Ollama’yı başlatıp tekrar dene.";
    }
    if (/^(?:Connect|Read|Write|Pool)Timeout:/.test(detail)) {
        return "Ollama zamanında yanıt vermedi. Biraz sonra tekrar dene.";
    }
    return detail;
}

async function fetchResponse(endpoint, options) {
    let response;
    try {
        response = await fetch(endpoint, options);
    } catch {
        throw new Error("API’ye ulaşılamadı. FastAPI’nin çalıştığını kontrol et.");
    }
    if (!response.ok) {
        const data = await response.json().catch(() => null);
        const detail = data?.detail;
        const description = typeof detail === "string"
            ? detail
            : Array.isArray(detail) ? detail.map((item) => item.msg).join(" ") : "";
        throw new Error(userFacingError(description) || `İşlem tamamlanamadı (HTTP ${response.status}).`);
    }
    return response;
}

async function request(endpoint, options) {
    return (await fetchResponse(endpoint, options)).json();
}

function jsonOptions(data) {
    return {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(data),
    };
}

function postJson(endpoint, data) {
    return request(endpoint, jsonOptions(data));
}

function updateControls() {
    byId("refresh-reports").disabled = busy;
    for (const control of uploadForm.elements) control.disabled = busy;
    for (const control of officialForm.elements) control.disabled = busy;
    for (const container of [officialResults, researchResult, comparisonResult]) {
        for (const button of container.querySelectorAll("button")) {
            const documentId = button.dataset.reportActionId;
            button.disabled = busy || Boolean(documentId && !reports.some((report) => report.document_id === documentId));
        }
    }
    for (const button of reportList.querySelectorAll("button")) {
        button.disabled = busy;
        if (button.matches(".report-option")) {
            button.setAttribute("aria-pressed", String(button.dataset.documentId === selectedReport?.document_id));
        }
    }
    for (const button of modeButtons) button.disabled = busy;
    byId("question-controls").disabled = busy || !selectedReport;
    byId("comparison-controls").disabled = busy || !selectedReport;
    byId("research-controls").disabled = busy;
}

async function perform(status, task) {
    if (busy) return;
    busy = true;
    message("action-error", "");
    message("action-status", status);
    updateControls();
    try {
        const completedMessage = await task();
        message("action-status", completedMessage || "");
    } catch (error) {
        message("action-status", "");
        message("action-error", error.message);
    } finally {
        busy = false;
        updateControls();
    }
}

function selectReport(report) {
    const changed = report?.document_id !== selectedReport?.document_id
        || report?.official_source?.candidate_id !== selectedReport?.official_source?.candidate_id;
    if (changed) {
        questionResult.replaceChildren();
        comparisonResult.replaceChildren();
        message("action-status", "");
        message("action-error", "");
    }
    selectedReport = report;
    byId("selected-report").textContent = report?.filename || "Henüz rapor seçilmedi";
    const source = report?.official_source;
    const periodMonths = officialPeriodMonths(source?.report_type);
    message("comparison-period", source
        ? periodMonths === 12 ? "Her iki yılın tam yılı karşılaştırılır." : `Her iki yılın ilk ${periodMonths} ayı karşılaştırılır.`
        : "");
    byId("comparison-manual-period").hidden = !report || Boolean(source);
    if (changed) {
        byId("base-year").value = source ? source.year - 1 : "";
        byId("current-year").value = source ? source.year : "";
        byId("period-end-month").value = "12";
    }
    const selectedSource = byId("selected-source");
    selectedSource.replaceChildren();
    selectedSource.hidden = !source;
    if (source) {
        const pdfLink = source.provider === "KAP"
            ? `official-reports/${encodeURIComponent(source.candidate_id)}/pdf`
            : source.pdf_url;
        selectedSource.append(
            element("span", source.provider, "muted"),
            sourceLink("Resmî kaynak", source.source_url),
            sourceLink("PDF’yi aç", pdfLink),
        );
    }
    updateControls();
}

function renderReports(preferredId) {
    reportList.replaceChildren();
    if (!reports.length) {
        reportList.append(element("p", "Henüz kayıtlı rapor yok. Şirket araştır sekmesinde doğrudan soru sorabilir veya PDF yükleyebilirsin.", "muted"));
    }
    const nameCounts = new Map();
    for (const {filename} of reports) nameCounts.set(filename, (nameCounts.get(filename) || 0) + 1);
    for (const report of reports) {
        const entry = element("div", "", "report-entry");
        const button = element("button", "", "report-option");
        button.type = "button";
        button.dataset.documentId = report.document_id;
        const record = nameCounts.get(report.filename) > 1 ? ` · ${report.document_id.slice(0, 8)}` : "";
        const detail = `${numberFormat.format(report.page_count)} sayfa · ${numberFormat.format(report.chunk_count)} parça${record}`;
        button.append(element("strong", report.filename), element("small", detail));
        button.addEventListener("click", () => selectReport(report));
        const deleteButton = element("button", "", "report-delete");
        deleteButton.type = "button";
        deleteButton.title = "Raporu sil";
        deleteButton.setAttribute("aria-label", `Raporu sil ${report.filename} · ${detail}`);
        deleteButton.innerHTML = '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7m4-7v7"/></svg>';
        deleteButton.addEventListener("click", () => confirmReportDeletion(report, detail));
        entry.append(button, deleteButton);
        reportList.append(entry);
    }
    selectReport(reports.find((report) => report.document_id === preferredId) || reports[0] || null);
}

function confirmReportDeletion(report, detail) {
    const dialog = byId("delete-report-dialog");
    if (busy || dialog.open) return;
    byId("delete-report-name").textContent = `${report.filename} · ${detail}`;
    dialog.returnValue = "cancel";
    dialog.addEventListener("close", async () => {
        if (dialog.returnValue !== "delete") return;
        let deleted = false;
        await perform("Rapor siliniyor…", async () => {
            await fetchResponse(`documents/${encodeURIComponent(report.document_id)}`, {method: "DELETE"});
            const index = reports.findIndex((item) => item.document_id === report.document_id);
            reports = reports.filter((item) => item.document_id !== report.document_id);
            if (researchContext?.documentId === report.document_id) researchContext = null;
            const preferredId = selectedReport?.document_id === report.document_id
                ? (reports[index] || reports[index - 1])?.document_id
                : selectedReport?.document_id;
            renderReports(preferredId);
            if (!reports.length) selectMode("research");
            deleted = true;
            return "Rapor silindi.";
        });
        if (deleted) (reportList.querySelector('.report-option[aria-pressed="true"]') || byId("report-file")).focus();
    }, {once: true});
    dialog.showModal();
}

async function loadReports() {
    try {
        reports = await request("documents");
    } catch (error) {
        if (!reports.length) {
            reportList.replaceChildren(element("p", "Rapor listesi alınamadı.", "muted"));
        }
        throw error;
    }
    renderReports(selectedReport?.document_id);
}

function addReportToList(report) {
    reports = [report, ...reports.filter((item) => item.document_id !== report.document_id)];
    renderReports(report.document_id);
}

function officialPeriodMonths(reportType) {
    const quarter = reportType?.match(/^q([123])_/)?.[1];
    return quarter ? Number(quarter) * 3 : 12;
}

function importOfficialReport(candidate) {
    return postJson("official-reports/import", {
        company: candidate.company,
        year: candidate.year,
        report_type: candidate.report_type,
        candidate_id: candidate.candidate_id,
    });
}

function reportActions(report) {
    const actions = element("div", "", "comparison-export-actions");
    for (const [mode, label] of [["question", "Bu rapora soru sor"], ["comparison", "Bu raporu karşılaştır"]]) {
        const button = element("button", label, "secondary-button");
        button.type = "button";
        button.dataset.reportActionId = report.document_id;
        button.addEventListener("click", () => {
            selectReport(report);
            selectMode(mode);
            byId(mode === "question" ? "question" : "metric").focus();
        });
        actions.append(button);
    }
    return actions;
}

function appendOfficialCards(container, candidates, onImport) {
    for (const candidate of candidates) {
        const card = element("div", "", "official-card");
        const button = element("button", "Rapora ekle", "secondary-button");
        button.type = "button";
        button.addEventListener("click", () => perform("Resmî PDF getiriliyor ve kontrol ediliyor…", async () => {
            const report = await importOfficialReport(candidate);
            addReportToList(report);
            if (onImport) onImport(report);
            button.replaceWith(reportActions(report));
            return report.reused ? "Kayıtlı rapor seçildi." : "Resmî rapor eklendi ve seçildi.";
        }));
        const label = [candidate.provider, candidate.publication_date?.split("-").reverse().join(".")]
            .filter(Boolean).join(" · ");
        card.append(
            element("strong", candidate.title),
            element("span", label, "muted"),
            sourceLink("Yayını aç", candidate.source_url),
            button,
        );
        container.append(card);
    }
}

function showResearchResult(data, question) {
    const period = data.period_end_month === 12 ? "Yıllık" : `${data.period_end_month} aylık`;
    researchResult.append(element("h2", `${data.company} · ${data.year} · ${period}`));
    if (data.document) {
        if (data.reused) researchResult.append(element("p", "Kayıtlı PDF kullanıldı.", "muted"));
        researchResult.append(reportActions(data.document));
        showFinancialReview(data);
    }

    const cards = element("div", "", "official-results");
    appendOfficialCards(cards, data.reports, (report) => {
        researchContext = {question, documentId: report.document_id, candidateId: report.official_source.candidate_id};
    });
    researchResult.append(
        element("p", "Doğrulanmış KAP kataloğundaki raporlar.", "muted"),
        cards,
    );
}

function showAssistantAnswer(data, question) {
    if (data.kind) {
        researchResult.append(element("h2", "Yanıt"), element("p", data.answer, "answer"));
        if (data.source_url) researchResult.append(sourceLink("Open-Meteo", data.source_url));
        if (data.kind === "weather_city") {
            const form = element("form", "", "fields");
            const label = element("label", "Şehir");
            const city = element("input", "");
            city.required = true;
            city.maxLength = 64;
            city.placeholder = "Örn. Ankara";
            label.append(city);
            const button = element("button", "Hava durumuna bak", "secondary-button");
            button.type = "submit";
            form.append(label, button);
            form.addEventListener("submit", (event) => {
                event.preventDefault();
                const name = city.value.trim();
                if (name) submitAssistantQuestion(`Hava durumu ${name}`);
            });
            researchResult.append(form);
            city.focus();
        }
        return;
    }
    if (data.review) {
        showResearchResult(data.review, question);
        return;
    }
    const period = data.period_end_month === 12 ? "Yıllık" : `İlk ${data.period_end_month} ay`;
    const official = data.document.official_source;
    researchResult.append(
        element("h2", `${data.company} · ${data.year} · ${period}`),
        element("p", data.answer, "answer"),
        sourceLink("KAP bildirimini aç", official.source_url),
        reportActions(data.document),
    );
    const pdf = `official-reports/${encodeURIComponent(official.candidate_id)}/pdf`;
    if (data.reused) researchResult.append(element("p", "Kayıtlı PDF kullanıldı.", "muted"));
    renderSources(researchResult, data.sources, (source) => source.excerpt, pdf);
}

function submitAssistantQuestion(question) {
    return perform("Yanıt hazırlanıyor…", async () => {
        researchResult.replaceChildren();
        const result = await postJson("research/answer", {question});
        researchContext = null;
        if (result.document) {
            addReportToList(result.document);
            researchContext = {question, documentId: result.document.document_id, candidateId: result.document.official_source.candidate_id};
        }
        showAssistantAnswer(result, question);
    });
}

function researchPercent(value, showPlus = false) {
    const text = String(value);
    const sign = text.startsWith("-") ? "-" : showPlus && value > 0 ? "+" : "";
    return `${sign}%${marginFormat.format(text.replace(/^-/, ""))}`;
}

function researchTable(labels) {
    const table = element("table", "");
    const header = table.createTHead().insertRow();
    for (const label of labels) {
        const cell = element("th", label);
        cell.scope = "col";
        header.append(cell);
    }
    return table;
}

function appendResearchEvidence(container, document, sources) {
    const pdf = `official-reports/${encodeURIComponent(document.official_source.candidate_id)}/pdf`;
    const compact = (quote) => (quote || "").replace(/\s+/g, " ").trim();
    const pages = new Map();
    for (const source of sources) {
        if (!pages.has(source.page_number)) pages.set(source.page_number, {tables: new Map(), notes: new Set()});
        const {tables, notes} = pages.get(source.page_number);
        const header = compact(source.header_quote);
        if (!tables.has(header)) tables.set(header, new Set());
        const rows = tables.get(header);
        for (const quote of [source.metric_quote, source.row_quote]) {
            if (compact(quote) === header) continue;
            for (const line of (quote || "").split("\n").map(compact).filter(Boolean)) rows.add(line);
        }
        const unit = compact(source.unit_quote);
        const basis = compact(source.basis_quote);
        if (unit && !basis.includes(unit)) notes.add(unit);
        if (basis) notes.add(basis);
    }

    for (const [page, {tables, notes}] of pages) {
        const block = element("div", "", "research-evidence-page");
        block.append(sourceLink(`PDF sayfa ${page}`, `${pdf}#page=${page}`));
        for (const [header, rows] of tables) {
            if (header) block.append(element("p", header, "source-text"));
            if (rows.size) {
                const list = element("ul", "", "research-evidence-rows");
                for (const row of rows) list.append(element("li", row));
                block.append(list);
            }
        }
        for (const note of notes) block.append(element("p", note, "source-text"));
        container.append(block);
    }
}

function jumpToEvidence(label, id) {
    const link = element("a", label, "source-link");
    link.href = `#${id}`;
    link.addEventListener("click", () => { byId(id).open = true; });
    return link;
}

function showDebtReview(document, debt) {
    const unit = [scales[debt.scale], debt.currency].filter(Boolean).join(" ");
    const displayDate = (date) => date.split("-").reverse().join(".");
    const section = element("section", "", "sources");
    section.append(
        element("h3", "Borçluluk ve nakit"),
        element("p", `Bilanço tarihleri itibarıyla bakiyeler · ${unit}`, "muted"),
    );
    const table = researchTable(["Gösterge", displayDate(debt.base_date), displayDate(debt.current_date), "Fark"]);
    const rows = table.createTBody();
    for (const row of debt.indicators) {
        const difference = numberFormat.format(row.difference);
        rows.insertRow().append(
            element("td", debtMetrics[row.metric]),
            element("td", numberFormat.format(row.base_value)),
            element("td", numberFormat.format(row.current_value)),
            element("td", `${row.difference > 0 ? "+" : ""}${difference}`),
        );
    }
    const evidence = element("details", "");
    evidence.id = "research-evidence-net_financial_debt";
    evidence.append(element("summary", "Borç ve nakit için PDF kaynakları"));
    appendResearchEvidence(evidence, document, debt.sources);
    section.append(
        table,
        element("p",
            "Brüt finansal borç, kısa ve uzun vadeli borçlanmalarla uzun vadeli borçların kısa vadeli kısımlarının toplamı. Net finansal borç bu toplamdan nakit ve nakit benzerleri çıkarılarak hesaplanır.",
            "muted",
        ),
        element("p", `Tutarlar ${displayDate(debt.price_basis_date)} satın alma gücüyle raporlandı.`, "muted"),
        evidence,
    );
    researchResult.append(section);
}

function appendValuationEvidence(container, title, source) {
    const details = element("details", "");
    details.append(
        element("summary", title),
        sourceLink(`KAP bildirimi · PDF sayfa ${source.page_number}`, source.publication_url),
        element("p", source.excerpt, "source-text"),
    );
    container.append(details);
}

function appendValuation(container, data) {
    if (data.market_cap) {
        const cap = data.market_cap;
        const shareDate = cap.share_count_date.split("-").reverse().join(".");
        container.append(
            element("p", `Rapor pay adediyle yaklaşık piyasa değeri ${numberFormat.format(cap.value_try)} TRY`, "answer"),
            element("p", `${numberFormat.format(cap.issued_shares)} pay · ${shareDate} sermaye bilgisi`, "muted"),
            element("p", "Girilen veya getirilen borsa fiyatı, rapordaki tüm ihraç edilmiş paylara uygulanır.", "muted"),
        );
        appendValuationEvidence(container, "Pay adedinin kaynağı", cap.source);
    } else if (data.market_cap_unavailable_reason) {
        container.append(element("p", `Piyasa değeri · ${data.market_cap_unavailable_reason}`, "muted"));
    }
    if (data.annual_pe) {
        const pe = data.annual_pe;
        container.append(
            element("p", `${pe.earnings_year} yıllık rapor kârına göre F/K ${marginFormat.format(pe.multiple)}×`, "answer"),
            element("p", `Ana ortaklığa ait yıllık kâr ${numberFormat.format(pe.parent_profit_try)} TRY · ${pe.earnings_year} yıl sonu satın alma gücü`, "muted"),
        );
        appendValuationEvidence(container, "Yıllık ana ortaklık kârının kaynağı", pe.source);
    } else if (data.annual_pe_unavailable_reason) {
        container.append(element("p", `F/K · ${data.annual_pe_unavailable_reason}`, "muted"));
    }
}

function priceContext(price) {
    const kind = price.kind === "closing_price" ? "Gün sonu kapanışı" : "Elle girilen fiyat";
    const date = price.price_date.split("-").reverse().join(".");
    const context = element("p", `${kind} · ${date} · ${price.source}`, "muted");
    if (price.source_url) context.append(" · ", sourceLink("Veri kaynağı", price.source_url));
    return context;
}

function appendHistoricalValuation(container, data) {
    if (!data.historical) return;
    const historical = data.historical;
    const section = element("section", "", "sources");
    section.append(element("h3", "Geçmiş F/K kıyası"));
    if (historical.price) {
        const price = historical.price;
        section.append(element("strong", `${numberFormat.format(price.amount)} ${price.currency}`), priceContext(price));
        appendValuation(section, historical);
    }
    if (data.historical_unavailable_reason && !historical.market_cap_unavailable_reason && !historical.annual_pe_unavailable_reason) {
        section.append(element("p", data.historical_unavailable_reason, "muted"));
    }
    if (data.annual_pe_change != null) {
        const change = marginFormat.format(data.annual_pe_change);
        section.append(
            element("p", `F/K farkı ${Number(data.annual_pe_change) > 0 ? "+" : ""}${change}×`, "answer"),
            element("p", "Her fiyat için, o tarihten önce yayımlanan yıllık raporun kârı kullanıldı.", "muted"),
        );
    }
    container.append(section);
}

function updateAssessmentPrice(note, data, publicationDate) {
    if (!data.price) {
        note.textContent = "Fiyat bilgisi bulunamadı. Değerlendirme rapordaki finansal verilerle sınırlı.";
        return;
    }
    if (publicationDate && data.price.price_date <= publicationDate) {
        const date = publicationDate.split("-").reverse().join(".");
        note.textContent = `Fiyat tarihi, incelenen raporun yayımlandığı gün (${date}) veya daha öncesi. Değerleme, fiyat tarihinden önce yayımlanan raporlara dayanıyor.`;
        return;
    }
    if (!data.annual_pe) {
        note.textContent = "Fiyat mevcut. F/K için uygun yıllık kâr ve pay adedi birlikte doğrulanamadı.";
        return;
    }
    const pe = data.annual_pe;
    const multiple = `${pe.earnings_year} yıllık kârına göre F/K ${marginFormat.format(pe.multiple)}×.`;
    note.textContent = data.annual_pe_change != null
        ? `${multiple} Geçmiş tarih için hesaplanan F/K ${marginFormat.format(data.historical.annual_pe.multiple)}×.`
        : `${multiple} Geçmiş bir tarihle kıyaslamak için aşağıdaki değerleme bölümünü kullan.`;
}

function showMarketPrice(review, assessmentPrice) {
    const section = element("section", "", "sources");
    const automatic = element("button", "Kapanış fiyatını getir", "secondary-button");
    automatic.id = "fetch-market-price";
    automatic.type = "button";
    const result = element("div", "");
    result.setAttribute("aria-live", "polite");
    const historical = element("details", "");
    historical.hidden = true;
    let currentManualPrice = null;
    const lookup = (manualPrice, reference = {}) => perform("Tarihli fiyat ve değerleme girdileri hazırlanıyor…", async () => {
        const data = await postJson("research/valuation", {company: review.company, manual_price: manualPrice, ...reference});
        result.replaceChildren();
        currentManualPrice = manualPrice;
        historical.hidden = !data.annual_pe;
        if (!reference.reference_date) historical.open = false;
        updateAssessmentPrice(assessmentPrice, data, review.document.official_source.publication_date);
        if (!data.price) {
            result.append(element("p", data.unavailable_reason, "muted"));
            return;
        }
        const price = data.price;
        result.append(element("strong", `${numberFormat.format(price.amount)} ${price.currency}`), priceContext(price));
        if (price.retrieved_at) {
            const received = new Intl.DateTimeFormat("tr-TR", {
                dateStyle: "short", timeStyle: "short", timeZone: "Europe/Istanbul",
            }).format(new Date(price.retrieved_at));
            result.append(element("p", `Alınma zamanı ${received} (TSİ)`, "muted"));
        }
        appendValuation(result, data);
        appendHistoricalValuation(result, data);
    });
    automatic.addEventListener("click", () => lookup(null));

    const detail = element("details", "");
    const form = element("form", "");
    form.id = "manual-market-price";
    const fields = element("fieldset", "", "fields");
    const amount = element("input", "");
    amount.id = "manual-price-amount";
    amount.inputMode = "decimal";
    amount.pattern = "[0-9]+([,.][0-9]{1,6})?";
    amount.maxLength = 17;
    amount.required = true;
    const date = element("input", "");
    date.id = "manual-price-date";
    date.type = "date";
    date.required = true;
    const source = element("input", "");
    source.id = "manual-price-source";
    source.maxLength = 100;
    source.required = true;
    const submit = element("button", "Fiyatı göster", "secondary-button");
    submit.type = "submit";
    for (const [label, field] of [["Fiyat (TL)", amount], ["Fiyat tarihi", date], ["Kaynak", source]]) {
        const wrapper = element("label", label);
        wrapper.append(field);
        fields.append(wrapper);
    }
    form.append(fields, submit);
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        lookup({
            amount: amount.value.replace(",", "."), price_date: date.value, source: source.value.trim(),
        });
    });
    detail.append(element("summary", "Fiyatı elle gir"), form);

    const historyForm = element("form", "");
    historyForm.id = "historical-market-price";
    const historyFields = element("fieldset", "", "fields");
    const historyDate = element("input", "");
    historyDate.type = "date";
    historyDate.required = true;
    const historyAmount = element("input", "");
    historyAmount.inputMode = "decimal";
    historyAmount.pattern = amount.pattern;
    historyAmount.maxLength = amount.maxLength;
    const historySource = element("input", "");
    historySource.maxLength = source.maxLength;
    for (const [label, field] of [["Kıyas tarihi", historyDate], ["Geçmiş fiyat (TL, isteğe bağlı)", historyAmount], ["Fiyat kaynağı", historySource]]) {
        const wrapper = element("label", label);
        wrapper.append(field);
        historyFields.append(wrapper);
    }
    const historySubmit = element("button", "F/K kıyasla", "secondary-button");
    historySubmit.type = "submit";
    historyForm.append(
        historyFields,
        element("p", "Fiyatı boş bırakırsan seçilen günün veya önceki en yakın işlem gününün kapanışı aranır.", "muted"),
        historySubmit,
    );
    historyForm.addEventListener("submit", (event) => {
        event.preventDefault();
        const price = historyAmount.value.trim();
        const sourceName = historySource.value.trim();
        if (Boolean(price) !== Boolean(sourceName)) {
            message("action-error", "Geçmiş fiyatı elle giriyorsan fiyatı ve kaynağını birlikte yaz.");
            return;
        }
        lookup(currentManualPrice, {
            reference_date: historyDate.value,
            reference_price: price ? {amount: price.replace(",", "."), price_date: historyDate.value, source: sourceName} : null,
        });
    });
    historical.append(element("summary", "Geçmiş F/K ile kıyasla"), historyForm);
    section.append(element("h3", "Hisse fiyatı ve değerleme"), automatic, detail, historical, result);
    researchResult.append(section);
}

function findingChange(finding, review) {
    const verb = finding.direction === "increase" ? "arttı" : "azaldı";
    if (finding.metric === "net_financial_debt") {
        const debt = review.debt;
        const row = debt.indicators.find((item) => item.metric === finding.metric);
        const unit = [scales[debt.scale], debt.currency].filter(Boolean).join(" ");
        const localDate = (date) => date.split("-").reverse().join(".");
        return ` ${numberFormat.format(String(row.difference).replace(/^-/, ""))} ${unit} ${verb} (${localDate(debt.base_date)} → ${localDate(debt.current_date)}).`;
    }
    const item = review.indicators.find((item) => item.metric === finding.metric);
    if ("percentage_point_change" in item) {
        return ` ${marginFormat.format(String(item.percentage_point_change).replace(/^-/, ""))} yüzde puan ${verb}.`;
    }
    if (item.percentage_change !== null && Number(item.percentage_change) !== 0) {
        return ` ${researchPercent(String(item.percentage_change).replace(/^-/, ""))} ${verb}.`;
    }
    const unit = [scales[item.scale], item.currency].filter(Boolean).join(" ");
    return ` ${numberFormat.format(String(item.reported_difference).replace(/^-/, ""))} ${unit} ${verb}.`;
}

function showResearchAssessment(review) {
    const assessment = review.assessment;
    const conclusions = {
        mixed: "Finansal görünüm karışık. Olumlu gelişmelerin yanında izlenmesi gereken değişimler var.",
        supportive: "Doğrulanabilen değişimlerin yönü olumlu.",
        watch: "Doğrulanabilen değişimler izlenmesi gereken bir görünüm çiziyor.",
        unchanged: "Doğrulanan göstergelerde değişim görülmedi.",
        insufficient: "Finansal görünümü özetlemek için yeterli gösterge doğrulanamadı.",
    };
    const section = element("section", "", "research-assessment");
    section.append(element("h3", "Kaynaklı değerlendirme"), element("p", conclusions[assessment.outlook], "answer"));
    for (const [effect, heading] of [["supportive", "Olumlu gelişmeler"], ["watch", "İzlenecek gelişmeler"]]) {
        const findings = assessment.findings.filter((item) => item.effect === effect);
        if (!findings.length) continue;
        const list = element("ul", "");
        for (const finding of findings) {
            const label = metrics[finding.metric] || debtMetrics[finding.metric];
            const item = element("li", "");
            item.append(jumpToEvidence(label, `research-evidence-${finding.metric}`), findingChange(finding, review));
            list.append(item);
        }
        section.append(element("h4", heading), list);
    }
    const missing = review.unavailable.map((item) => metrics[item.metric]);
    if (review.debt_unavailable_reason) missing.push("borçluluk");
    if (missing.length) {
        section.append(element("p", `Doğrulanamayan göstergeler · ${missing.join(", ")}.`, "muted"));
    }
    const followUp = {
        operating_cash_flow: "faaliyet nakit akışının toparlanması",
        net_financial_debt: "net finansal borç artışının durması",
    };
    const checks = assessment.findings
        .filter((item) => item.effect === "watch" && followUp[item.metric])
        .map((item) => followUp[item.metric]);
    if (checks.length) {
        section.append(element("p", `Sonraki raporda görünümü değiştirebilecek gelişmeler · ${checks.join(" ve ")}.`, "muted"));
    }
    const price = element("p", "Fiyat bilgisi bekleniyor. Bu değerlendirme rapordaki finansal verilerle sınırlı.", "muted");
    price.setAttribute("aria-live", "polite");
    section.append(price);
    researchResult.append(section);
    return price;
}

function showFinancialReview(data) {
    const assessmentPrice = showResearchAssessment(data);
    const yearLabel = (year) => data.period_end_month === 12 ? String(year) : `${year} · İlk ${data.period_end_month} ay`;
    if (data.indicators.length) {
        const table = researchTable(["Gösterge", yearLabel(data.year - 1), yearLabel(data.year), "Değişim"]);
        const rows = table.createTBody();
        const evidenceGroup = element("section", "", "sources");
        evidenceGroup.append(element("h3", "Gösterge kaynakları"));
        for (const result of data.indicators) {
            const isMargin = "percentage_point_change" in result;
            const unit = [scales[result.scale], result.currency].filter(Boolean).join(" ");
            const value = (period) => isMargin
                ? researchPercent(period.margin_percent)
                : `${numberFormat.format(period.reported_value)} ${unit}`;
            const change = isMargin
                ? `${result.percentage_point_change > 0 ? "+" : ""}${marginFormat.format(result.percentage_point_change)} yüzde puan`
                : result.percentage_change === null ? "—" : researchPercent(result.percentage_change, true);
            const evidence = element("details", "");
            evidence.id = `research-evidence-${result.metric}`;
            evidence.append(element("summary", metrics[result.metric]));
            appendResearchEvidence(evidence, data.document, result.sources);
            evidenceGroup.append(evidence);
            const metricCell = element("td", "");
            metricCell.append(jumpToEvidence(metrics[result.metric], evidence.id));
            rows.insertRow().append(
                metricCell, element("td", value(result.base_period)), element("td", value(result.current_period)),
                element("td", change),
            );
        }
        researchResult.append(table);
        const basisDates = new Set(data.indicators.map((result) => result.price_basis_date));
        const [basisDate] = basisDates;
        if (basisDates.size === 1 && basisDate && data.indicators.every((result) => result.price_basis_status === "common_basis_explicit")) {
            researchResult.append(element("p",
                `Tutarlar ${basisDate.split("-").reverse().join(".")} satın alma gücüyle raporlandı.`, "muted",
            ));
        }
        researchResult.append(evidenceGroup);
    }
    if (data.unavailable.length) {
        const gaps = element("ul", "", "muted");
        for (const item of data.unavailable) {
            gaps.append(element("li", `${metrics[item.metric]} · ${item.reason}`));
        }
        const details = element("details", "");
        details.append(element("summary", "Doğrulanamayan göstergeler"), gaps);
        researchResult.append(details);
    }
    if (data.debt) {
        showDebtReview(data.document, data.debt);
    } else if (data.debt_unavailable_reason) {
        researchResult.append(element("p", `Borçluluk · ${data.debt_unavailable_reason}`, "muted"));
    }
    if (["ASELS", "KCHOL"].includes(data.company)) {
        showMarketPrice(data, assessmentPrice);
    } else {
        assessmentPrice.remove();
    }
}

function renderSources(result, sources, quoteForSource, pdf) {
    if (!sources.length) return;
    const group = element("section", "", "sources");
    group.append(element("h3", "Kaynaklar"));
    for (const source of sources) {
        const details = element("details", "");
        details.append(element("summary", `[${source.source_id}] ${source.filename} · PDF sayfa ${source.page_number}`));
        if (pdf) details.append(sourceLink(`PDF sayfa ${source.page_number}`, `${pdf}#page=${source.page_number}`));
        details.append(element("p", quoteForSource(source), "source-text"));
        group.append(details);
    }
    result.append(group);
}

function selectedReportPdf() {
    const source = selectedReport?.official_source;
    return source && `official-reports/${encodeURIComponent(source.candidate_id)}/pdf`;
}

function showAnswer(data) {
    questionResult.append(element("h2", "Yanıt"), element("p", data.answer, "answer"));
    renderSources(questionResult, data.sources, (source) => source.excerpt, selectedReportPdf());
}

function displayDuration(ms) {
    return ms < 1000 ? `${durationFormat.format(ms)} ms` : `${durationFormat.format(ms / 1000)} sn`;
}

function showTrace(trace) {
    const details = element("details", "", "question-trace");
    const elapsed = displayDuration(trace.elapsed_ms);
    details.open = trace.outcome === "error";
    details.append(
        element("summary", `İşlem ayrıntıları · ${elapsed}`),
        element("p", `İşlem kimliği ${trace.run_id}`, "trace-id"),
        element("p", `Model isteği ${trace.model_call_count} · Düzeltme ${trace.repair_attempts}`, "muted"),
    );
    const list = element("ol", "", "trace-steps");
    for (const step of trace.steps) {
        const item = element("li", "");
        const phase = questionSteps[step.node] || step.node;
        const time = displayDuration(step.elapsed_ms);
        const statuses = {ok: "Tamamlandı", needs_repair: "Düzeltme gerekli", error: "Hata"};
        item.append(element("strong", `${phase} · ${time}`), element("span", statuses[step.status], "trace-status"));
        if (step.source_pages.length) {
            item.append(element("p", `PDF sayfaları ${step.source_pages.join(", ")}`, "muted"));
        }
        for (const call of step.model_calls) {
            const usage = [];
            if (call.input_tokens !== null) usage.push(`giriş ${numberFormat.format(call.input_tokens)} token`);
            if (call.output_tokens !== null) usage.push(`çıkış ${numberFormat.format(call.output_tokens)} token`);
            item.append(element("p", [call.model, ...usage].join(" · "), "muted"));
        }
        list.append(item);
    }
    details.append(list);
    questionResult.append(details);
}

async function askWithProgress(payload) {
    const response = await fetchResponse("questions/stream", jsonOptions(payload));
    if (!response.body) throw new Error("İşlem akışı alınamadı.");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let runId = response.headers.get("X-Run-ID");
    let finished = false;
    try {
        while (true) {
            const {done, value} = await reader.read();
            buffer += done ? decoder.decode() : decoder.decode(value, {stream: true});
            const lines = buffer.split("\n");
            buffer = lines.pop();
            for (const line of lines) {
                if (!line.trim()) continue;
                const event = JSON.parse(line);
                if (event.type === "run_started") {
                    runId = event.run_id;
                } else if (event.type === "step_started") {
                    message("action-status", `${questionSteps[event.node] || "İşlem"} sürüyor…`);
                } else if (event.type === "completed") {
                    showAnswer(event.response);
                    showTrace(event.trace);
                    finished = true;
                } else if (event.type === "error") {
                    showTrace(event.trace);
                    throw new Error(userFacingError(event.detail));
                }
            }
            if (done) break;
        }
    } finally {
        reader.releaseLock();
    }
    if (!finished) {
        const suffix = runId ? ` İşlem kimliği ${runId}.` : "";
        throw new Error(`İşlem akışı tamamlanamadı.${suffix}`);
    }
}

function createComparisonChart(periods) {
    const values = periods.map(({value}) => Number(value));
    if (!values.every(Number.isFinite)) return null;

    const minimum = Math.min(0, ...values);
    const span = Math.max(0, ...values) - minimum || 1;
    const position = (value) => (value - minimum) / span * 100;
    const zero = position(0);
    const chart = element("div", "", "comparison-chart");
    chart.setAttribute("aria-hidden", "true");
    chart.style.setProperty("--zero-position", `${zero}%`);
    chart.append(element("span", "0", "comparison-chart-zero"));

    for (const [index, value] of values.entries()) {
        const track = element("div", "", "comparison-chart-track");
        const edge = position(value);
        const bar = element("span", "", "comparison-chart-bar");
        bar.dataset.sign = Math.sign(value);
        bar.style.insetInlineStart = `${Math.min(zero, edge)}%`;
        bar.style.width = `${Math.abs(edge - zero)}%`;
        track.append(bar);
        chart.append(element("span", String(periods[index].year), "comparison-chart-year"), track);
    }
    return chart;
}

function comparisonQuote(source) {
    return [...new Set([source.header_quote, source.metric_quote, source.row_quote, source.unit_quote, source.basis_quote])]
        .filter(Boolean).join("\n");
}

function comparisonCsvCell(value) {
    const text = String(value ?? "");
    const safeText = /^[\t\r\n]|^\s*[=+@-]/u.test(text) ? `'${text}` : text;
    return `"${safeText.replaceAll('"', '""')}"`;
}

function comparisonCsvNumber(value) {
    const text = String(value ?? "");
    return /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(text) ? text.replace(".", ",") : "";
}

function comparisonCsv(data, periods, unit, isMargin) {
    const columns = ["Gösterge", "Başlangıç yılı", "Başlangıç değeri", "Sonraki yıl", "Sonraki değer", "Birim", "Dönem kapsamı"];
    const row = [
        comparisonCsvCell(metrics[data.metric]),
        periods[0].year, comparisonCsvNumber(periods[0].value),
        periods[1].year, comparisonCsvNumber(periods[1].value),
        comparisonCsvCell(isMargin ? "%" : unit),
        comparisonCsvCell(data.period_end_month < 12 ? `İlk ${data.period_end_month} ay` : "Tam yıl"),
    ];
    if (isMargin) {
        columns.push("Marj farkı (yüzde puan)");
        row.push(comparisonCsvNumber(data.percentage_point_change));
    } else {
        const unavailableReasons = {
            zero_base: "Başlangıç değeri sıfır.",
            negative_base: "Başlangıç değeri negatif.",
        };
        columns.push("Tutar farkı", "Yüzde değişim (%)", "Yüzde değişim açıklaması");
        row.push(
            comparisonCsvNumber(data.reported_difference),
            comparisonCsvNumber(data.percentage_change),
            comparisonCsvCell(unavailableReasons[data.percentage_unavailable_reason]),
        );
    }
    columns.push("Satın alma gücü tarihi", "Satın alma gücü notu", "PDF kaynakları", "Kaynak alıntıları");
    row.push(
        comparisonCsvCell(data.price_basis_date),
        comparisonCsvCell(data.price_basis_note),
        comparisonCsvCell(data.sources.map((source) =>
            `[${source.source_id}] ${source.filename} · PDF sayfa ${source.page_number}`,
        ).join("\n")),
        comparisonCsvCell(data.sources.map((source) =>
            `[${source.source_id}]\n${comparisonQuote(source)}`,
        ).join("\n\n")),
    );
    return `\ufeff${columns.map(comparisonCsvCell).join(";")}\r\n${row.join(";")}\r\n`;
}

function comparisonExportName(data) {
    const reportName = data.sources[0]?.filename.replace(/\.pdf$/i, "").replace(/[^\p{L}\p{N}._-]+/gu, "-");
    return `${reportName || "analyst"}-${data.metric}-${data.base_period.year}-${data.current_period.year}`;
}

function downloadComparisonCsv(data, periods, unit, isMargin) {
    const csv = comparisonCsv(data, periods, unit, isMargin);
    const url = URL.createObjectURL(new Blob([csv], {type: "text/csv;charset=utf-8"}));
    const link = element("a", "");
    link.download = `${comparisonExportName(data)}.csv`;
    link.href = url;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function printComparison(data) {
    if (document.body.classList.contains("printing-comparison")) return;

    const report = comparisonResult.cloneNode(true);
    report.removeAttribute("id");
    report.removeAttribute("aria-live");
    report.classList.add("comparison-print");
    report.querySelector(".comparison-export-actions").remove();
    for (const source of report.querySelectorAll(".sources details")) source.open = true;

    const header = element("header", "", "comparison-print-header");
    header.append(element("h1", "Dönem karşılaştırması"));
    const filename = data.sources[0]?.filename;
    if (filename) header.append(element("p", filename));
    report.prepend(header);

    const previousTitle = document.title;
    document.title = comparisonExportName(data);
    document.body.append(report);
    document.body.classList.add("printing-comparison");
    const cleanup = () => {
        report.remove();
        document.body.classList.remove("printing-comparison");
        document.title = previousTitle;
        window.removeEventListener("afterprint", cleanup);
    };
    window.addEventListener("afterprint", cleanup, {once: true});
    try {
        window.print();
    } catch (error) {
        cleanup();
        throw error;
    }
}

function showComparison(data) {
    const isMargin = "percentage_point_change" in data;
    const unit = [scales[data.scale], data.currency].filter(Boolean).join(" ");
    const periods = [data.base_period, data.current_period].map((period) => ({
        year: period.year,
        value: isMargin ? period.margin_percent : period.reported_value,
    }));
    const valueFormat = isMargin ? marginFormat : numberFormat;
    const table = element("table", "");
    const header = table.createTHead().insertRow();
    for (const title of ["Dönem", isMargin ? "Marj (%)" : `Rapordaki değer (${unit})`]) {
        const cell = element("th", title);
        cell.scope = "col";
        header.append(cell);
    }
    const body = table.createTBody();
    for (const period of periods) {
        const row = body.insertRow();
        row.append(
            element("td", data.period_end_month < 12 ? `${period.year} · İlk ${data.period_end_month} ay` : String(period.year)),
            element("td", valueFormat.format(period.value)),
        );
    }
    let change;
    if (isMargin) {
        const difference = data.percentage_point_change;
        const sign = difference > 0 ? "+" : "";
        change = `Fark ${sign}${marginFormat.format(difference)} yüzde puan`;
    } else {
        change = `Fark ${numberFormat.format(data.reported_difference)} ${unit}`;
        if (data.percentage_change !== null) {
            const percentage = numberFormat.format(data.percentage_change);
            const formatted = percentage.startsWith("-") ? `-%${percentage.slice(1)}` : `%${percentage}`;
            change += ` · Yüzde değişim ${formatted}`;
        }
    }
    const heading = element("div", "", "comparison-result-heading");
    const downloadButton = element("button", "CSV indir", "secondary-button");
    downloadButton.type = "button";
    downloadButton.addEventListener("click", () => downloadComparisonCsv(data, periods, unit, isMargin));
    const printButton = element("button", "PDF / Yazdır", "secondary-button");
    printButton.type = "button";
    printButton.addEventListener("click", () => printComparison(data));
    const actions = element("div", "", "comparison-export-actions");
    actions.append(downloadButton, printButton);
    heading.append(element("h2", metrics[data.metric]), actions);
    comparisonResult.append(heading);
    const chart = createComparisonChart(periods);
    if (chart) comparisonResult.append(chart);
    comparisonResult.append(table, element("p", change, "change"));
    comparisonResult.append(element("p", data.explanation, "answer"));
    if (data.price_basis_note) {
        comparisonResult.append(element("p", data.price_basis_note, "muted"));
    }
    renderSources(comparisonResult, data.sources, comparisonQuote, selectedReportPdf());
}

async function showComparisonReportOption(payload) {
    const query = new URLSearchParams({document_id: payload.document_id, current_year: payload.current_year});
    const candidate = await request(`comparisons/report?${query}`);
    const months = officialPeriodMonths(candidate.report_type);
    const period = months < 12 ? `İlk ${months} ay` : "Tam yıl";
    const button = element("button", `${period} ile karşılaştır`, "secondary-button");
    button.type = "button";
    button.addEventListener("click", () => perform("Karşılaştırma raporu hazırlanıyor…", async () => {
        const report = await importOfficialReport(candidate);
        addReportToList(report);
        byId("base-year").value = payload.base_year;
        byId("current-year").value = payload.current_year;
        comparisonResult.replaceChildren();
        showComparison(await postJson("comparisons", {...payload, document_id: report.document_id}));
    }));
    comparisonResult.append(
        element("p", `${payload.current_year} için uygun finansal rapor · ${period}.`, "answer"),
        element("p", candidate.title, "muted"),
        sourceLink("Resmî yayını aç", candidate.source_url),
        button,
    );
}

function selectMode(mode) {
    for (const item of modeButtons) {
        const selected = item.dataset.mode === mode;
        item.setAttribute("aria-pressed", String(selected));
        byId(item.getAttribute("aria-controls")).hidden = !selected;
    }
    byId("report-context").hidden = mode === "research";
    message("action-status", "");
    message("action-error", "");
}

for (const button of modeButtons) {
    button.addEventListener("click", () => selectMode(button.dataset.mode));
}

byId("refresh-reports").addEventListener("click", () => perform("Raporlar yükleniyor…", loadReports));

uploadForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const file = byId("report-file").files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    perform("PDF işleniyor ve arama dizinine ekleniyor…", async () => {
        const uploaded = await request("documents", {method: "POST", body: form});
        uploadForm.reset();
        addReportToList(uploaded);
        return "Rapor hazır. Rapora soru sor sekmesinden devam edebilirsin.";
    });
});

byId("official-year").value = new Date().getFullYear() - 1;
async function loadOfficialCompanies() {
    message("official-company-status", "KAP şirket listesi yükleniyor…");
    try {
        const companies = await request("official-companies");
        const select = byId("official-company");
        const existing = new Map([...select.options].map((option) => [option.value, option.textContent]));
        for (const {code, title} of companies) existing.set(code, `${title} · ${code}`);
        const selected = select.value;
        const options = [...existing].sort(([a], [b]) => a.localeCompare(b, "tr")).map(([code, title]) => {
            const option = element("option", title);
            option.value = code;
            return option;
        });
        select.replaceChildren(...options);
        select.value = selected;
        message("official-company-status", "");
    } catch {
        message("official-company-status", "KAP şirket listesi alınamadı. Sayfayı yenileyip tekrar deneyebilirsin.");
    }
}

officialForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const fields = new FormData(officialForm);
    const query = {
        company: fields.get("company"),
        year: Number(fields.get("year")),
        report_type: fields.get("report_type"),
        discover: true,
    };
    perform("Resmî yayımlar aranıyor…", async () => {
        officialResults.replaceChildren();
        const candidates = await request(`official-reports?${new URLSearchParams(query)}`);
        if (candidates.length) {
            appendOfficialCards(officialResults, candidates);
        } else {
            officialResults.append(element("p", "Bu dönem ve türde resmî rapor bulunamadı.", "muted"));
        }
    });
});

researchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (busy) return;
    const question = byId("research-question").value.trim();
    if (event.submitter === byId("research-answer")) {
        submitAssistantQuestion(question);
        return;
    }
    const sourcesOnly = event.submitter === byId("research-sources-only");
    const discover = event.submitter === byId("research-discover");
    const endpoint = discover ? "research/discover" : sourcesOnly ? "research/sources" : "research/financial-review";
    const status = discover ? "KAP bildirimleri ve ekleri kontrol ediliyor…"
        : sourcesOnly ? "Şirket ve rapor dönemi belirleniyor…"
            : "Resmî finansal rapor hazırlanıyor ve göstergeler hesaplanıyor…";
    perform(status, async () => {
        researchResult.replaceChildren();
        const payload = {question};
        if (!discover && researchContext?.question === question) payload.candidate_id = researchContext.candidateId;
        const result = await postJson(endpoint, payload);
        if (result.document) {
            addReportToList(result.document);
            researchContext = {question, documentId: result.document.document_id, candidateId: result.document.official_source.candidate_id};
        }
        showResearchResult(result, question);
        if (discover) {
            researchResult.append(element("p", `Kataloğa ${result.added} yeni rapor eklendi.`, "muted"));
            if (result.skipped) {
                researchResult.append(element("p", `${result.skipped} bildirim bu taramada doğrulanıp eklenemedi.`, "muted"));
            }
        }
    });
});

questionForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!selectedReport || busy) return;
    const question = byId("question").value.trim();
    if (!question) {
        message("action-error", "Önce bir soru yaz.");
        return;
    }
    const payload = {document_id: selectedReport.document_id, question};
    perform("Seçili rapor yükleniyor…", async () => {
        questionResult.replaceChildren();
        await askWithProgress(payload);
    });
});

comparisonForm.addEventListener("input", () => comparisonResult.replaceChildren());
comparisonForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!selectedReport || busy) return;
    const fields = new FormData(comparisonForm);
    const baseYear = Number(fields.get("base_year"));
    const currentYear = Number(fields.get("current_year"));
    if (baseYear >= currentYear) {
        message("action-error", "Başlangıç yılı, sonraki yıldan önce olmalı.");
        return;
    }
    const payload = {
        document_id: selectedReport.document_id,
        metric: fields.get("metric"),
        base_year: baseYear,
        current_year: currentYear,
        number_format: fields.get("number_format"),
        currency: fields.get("currency") || null,
    };
    const official = selectedReport.official_source;
    if (!official) payload.period_end_month = Number(fields.get("period_end_month"));
    if (official && currentYear > official.year) {
        perform("Karşılaştırma için uygun finansal rapor aranıyor…", async () => {
            comparisonResult.replaceChildren();
            await showComparisonReportOption(payload);
        });
        return;
    }
    perform("Rapor tablosu okunuyor ve fark hesaplanıyor…", async () => {
        comparisonResult.replaceChildren();
        showComparison(await postJson("comparisons", payload));
    });
});

async function updateHealth(endpoint, id, success, failure) {
    const indicator = byId(id);
    try {
        await request(endpoint);
        indicator.textContent = success;
        indicator.dataset.state = "ready";
    } catch {
        indicator.textContent = failure;
        indicator.dataset.state = "error";
    }
}

updateHealth("health", "api-status", "API hazır", "API bağlantı hatası");
updateHealth("health/ollama", "ollama-status", "Ollama erişilebilir", "Ollama’ya ulaşılamadı");
loadOfficialCompanies();
perform("Raporlar yükleniyor…", async () => {
    await loadReports();
    if (!reports.length) selectMode("research");
});
