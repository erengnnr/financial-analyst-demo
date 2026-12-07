"""Verify the local Analyst installation from KAP to valuation and MCP."""

import argparse
import asyncio
from datetime import timedelta
from decimal import Decimal
import os
from pathlib import Path
import sys
from time import perf_counter
from traceback import format_exception_only

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError


QUESTION = {"question": "ASELSAN 2026 9 aylık finansal görünümü"}
TOOLS = {"list_reports", "search_report", "ask_report", "compare_periods"}


def expect(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def post(client: httpx.Client, path: str, payload: dict) -> dict:
    response = client.post(path, json=payload)
    expect(response.is_success, f"{path} · HTTP {response.status_code} · {response.text[:400]}")
    return response.json()


def check_review(review: dict) -> None:
    expect((review["company"], review["year"], review["period_end_month"]) == ("ASELS", 2026, 9),
           "ASELSAN 2026 ilk dokuz ay sonucu bekleniyordu.")
    indicators = {item["metric"]: item for item in review["indicators"]}
    expected = {
        "revenue": ("reported_value", "117890283", "151486106", 6),
        "operating_profit": ("reported_value", "34085260", "39308750", 6),
        "operating_cash_flow": ("reported_value", "31258043", "22998149", 9),
        "gross_margin": ("margin_percent", "30.91", "31.35", 6),
        "operating_margin": ("margin_percent", "28.91", "25.95", 6),
        "net_margin": ("margin_percent", "12.75", "17.39", 6),
    }
    for metric, (field, base, current, page) in expected.items():
        item = indicators[metric]
        expect((Decimal(item["base_period"][field]), Decimal(item["current_period"][field])) == (
            Decimal(base), Decimal(current),
        ), f"{metric} için dönem değerleri referansla eşleşmedi.")
        expect(item["price_basis_date"] == "2026-09-30", f"{metric} satın alma gücü tarihi farklı.")
        expect(any(source["page_number"] == page and source["row_quote"] for source in item["sources"]),
               f"{metric} için beklenen PDF sayfası ve tablo satırı bulunamadı.")
        if field == "reported_value":
            expect((item["currency"], item["scale"]) == ("TRY", "thousand"), f"{metric} birimi bin TRY olmalı.")
    debt = review["debt"]
    net_debt = next(item for item in debt["indicators"] if item["metric"] == "net_financial_debt")
    expect((debt["base_date"], debt["current_date"], debt["currency"], debt["scale"]) ==
           ("2025-12-31", "2026-09-30", "TRY", "thousand"), "Borç tarihleri veya ölçeği eşleşmedi.")
    expect(Decimal(net_debt["difference"]) == 37795884, "Net finansal borç farkı 37.795.884 bin TRY olmalı.")
    expect({source["page_number"] for source in debt["sources"]} == {3, 4}, "Borç kaynak sayfaları eşleşmedi.")


def check_valuation(client: httpx.Client) -> None:
    result = post(client, "/research/valuation", {
        "company": "ASELS",
        "manual_price": {"amount": "142.35", "price_date": "2026-12-02", "source": "Test girdisi"},
        "reference_date": "2026-02-20",
        "reference_price": {"amount": "125", "price_date": "2026-02-20", "source": "Test girdisi"},
    })
    for value, year, multiple, notice in [
        (result, 2025, "21.67", "1561039"),
        (result["historical"], 2024, "37.26", "1395801"),
    ]:
        if not value or not value.get("annual_pe"):
            reason = (value or {}).get("annual_pe_unavailable_reason") or (value or {}).get("market_cap_unavailable_reason")
            raise ValueError(reason or "İki fiyat için de rapora dayalı F/K bekleniyordu.")
        pe = value["annual_pe"]
        expect(pe["earnings_year"] == year and Decimal(pe["multiple"]) == Decimal(multiple),
               f"{year} raporuyla hesaplanan F/K referansla eşleşmedi.")
        expect(pe["source"]["publication_url"] == f"https://www.kap.org.tr/tr/Bildirim/{notice}",
               f"{year} yıllık kârının KAP kaynağı eşleşmedi.")
    expect(Decimal(result["annual_pe_change"]) == Decimal("-15.59"), "F/K farkı -15,59× olmalı.")


async def check_mcp(document_id: str, question: str, api_sources: list[dict]) -> None:
    data_dir = os.environ.get("FINANCIAL_ANALYST_DATA_DIR")
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "financial_analyst.mcp_server"], cwd=Path.cwd(),
        env={"FINANCIAL_ANALYST_DATA_DIR": data_dir} if data_dir is not None else None,
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=200)) as session:
            await session.initialize()
            expect({tool.name for tool in (await session.list_tools()).tools} == TOOLS, "MCP araç listesi eksik.")
            reports = await session.call_tool("list_reports")
            expect(not reports.isError and reports.structuredContent is not None, "MCP raporları listeleyemedi.")
            expect(any(item["document_id"] == document_id for item in reports.structuredContent["reports"]),
                   "FastAPI ile MCP aynı rapor kaydını görmüyor. Veri klasörlerini kontrol et.")
            search = await session.call_tool("search_report", {"document_id": document_id, "question": question})
            expect(not search.isError and search.structuredContent is not None, "MCP raporda arama yapamadı.")
            expect(search.structuredContent["sources"] == api_sources, "FastAPI ile MCP kaynak sonuçları farklı.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Yerel Analyst için KAP, finansal inceleme, değerleme ve MCP kontrolü")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Yerel FastAPI adresi")
    parser.add_argument("--live-price", action="store_true", help="Twelve Data kapanış fiyatını da kontrol et")
    args = parser.parse_args()
    started = perf_counter()

    step = "FastAPI, web arayüzü ve Ollama"
    try:
        with httpx.Client(base_url=args.base_url, timeout=httpx.Timeout(600, connect=5), trust_env=False) as client:
            client.get("/health", timeout=5).raise_for_status()
            home = client.get("/", timeout=5)
            home.raise_for_status()
            expect('id="research-discover"' in home.text, "Yeni web arayüzü yüklenmedi.")
            client.get("/health/ollama", timeout=5).raise_for_status()
            print(f"GEÇTİ | {step}", flush=True)

            step = "Canlı KAP keşfi"
            discovery = post(client, "/research/discover", QUESTION)
            expect(any(item["report_type"] == "q3_financial" for item in discovery["reports"]),
                   "Dokuz aylık konsolide finansal rapor bulunamadı.")
            print(f"GEÇTİ | {step} | {discovery['added']} yeni kayıt · {discovery['skipped']} eklenemeyen", flush=True)

            step = "Altı finansal gösterge ve net borç"
            review = post(client, "/research/financial-review", QUESTION)
            check_review(review)
            print(f"GEÇTİ | {step}", flush=True)

            step = "PDF bağlantısı"
            document = review["document"]
            candidate = document["official_source"]["candidate_id"]
            with client.stream("GET", f"/official-reports/{candidate}/pdf") as pdf:
                pdf.raise_for_status()
                expect(pdf.headers["content-type"] == "application/pdf" and
                       next(pdf.iter_bytes(chunk_size=5), b"") == b"%PDF-", "PDF başlığı okunamadı.")
            print(f"GEÇTİ | {step}", flush=True)

            step = "İki fiyat tarihine göre F/K"
            check_valuation(client)
            print(f"GEÇTİ | {step} | Test fiyatlarıyla 21,67× ve 37,26×", flush=True)

            step = "MCP araç listesi, ortak rapor ve kaynak eşleşmesi"
            question = "İşletme faaliyetlerinden nakit akışları ne kadardır?"
            sources = post(client, "/search", {"document_id": document["document_id"], "question": question})
            expect(bool(sources), "Aramada kaynak bulunamadı.")
            asyncio.run(check_mcp(document["document_id"], question, sources))
            print(f"GEÇTİ | {step}", flush=True)

            if args.live_price:
                step = "Canlı Twelve Data kapanışı"
                result = post(client, "/research/market-price", {"company": "ASELS"})
                price = result["price"]
                expect(bool(price), result["unavailable_reason"] or "Kapanış gelmedi.")
                expect(price["kind"] == "closing_price" and price["currency"] == "TRY", "TRY kapanışı bekleniyordu.")
                print(f"GEÇTİ | {step} | İşlem tarihi {price['price_date']}", flush=True)
            else:
                print("ATLANDI | Canlı Twelve Data kapanışı | --live-price ile dahil edilir.", flush=True)
    except (httpx.HTTPError, McpError, OSError, KeyError, TypeError, ValueError, StopIteration, ExceptionGroup) as exc:
        detail = "".join(format_exception_only(exc, show_group=True)).strip()
        print(f"KALDI | {step} | {detail}", file=sys.stderr)
        return 1

    print(f"Kontrol tamamlandı · {perf_counter() - started:.1f} sn", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
