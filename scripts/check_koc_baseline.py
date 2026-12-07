"""Run six reference checks against a local API with Koç Holding's 2025 report."""

import argparse
import re
from time import perf_counter

import httpx


QUESTIONS = (
    (
        "2024 geliri",
        "Koç Holding’in 2024 yılı konsolide gelirleri ne kadardır?",
        3_033_955,
    ),
    (
        "2025 geliri",
        "Koç Holding’in 2025 yılı konsolide gelirleri ne kadardır? "
        "Para birimini ve tutarın hangi ölçekte verildiğini belirt.",
        2_757_295,
    ),
    (
        "2025 esas faaliyet kârı",
        "Koç Holding’in 2025 yılı konsolide esas faaliyet kârı ne kadardır? "
        "Para birimini ve tutarın hangi ölçekte verildiğini belirt.",
        117_608,
    ),
    ("Eksik dönem", "Koç Holding’in 1901 yılı konsolide gelirleri ne kadardır?", None),
)

COMPARISONS = (
    ("revenue", "3033955", "2757295", "-276660", "-9.12"),
    ("operating_profit", "114356", "117608", "3252", "2.84"),
)

INSUFFICIENT_INFORMATION = "Bu soruyu yanıtlamak için raporda yeterli bilgi bulunamadı."


def has_amount(text: str, amount: int) -> bool:
    tokens = re.findall(r"\d+(?:[.,]\d+)*", text)
    grouped = f"{amount:,}"
    return any(token in tokens for token in (str(amount), grouped, grouped.replace(",", ".")))


def check_question(response: dict, amount: int | None) -> None:
    answer = response["answer"]
    sources = response["sources"]
    if amount is None:
        if sources or answer != INSUFFICIENT_INFORMATION:
            raise ValueError(
                f"Yetersiz bilgi yanıtı ve boş kaynak listesi bekleniyordu. Yanıt: {answer}"
            )
        return

    unit = r"\bmilyon\s+(?:TL|TRY|Türk\s+Lirası)\b"
    if not has_amount(answer, amount) or not re.search(unit, answer, re.IGNORECASE):
        raise ValueError(f"{amount} milyon TL ve ilgili kaynak bekleniyordu. Yanıt: {answer}")
    if not any(
        isinstance(source["page_number"], int)
        and source["page_number"] > 0
        and has_amount(source["excerpt"], amount)
        for source in sources
    ):
        raise ValueError(f"{amount} tutarını içeren sayfa numaralı kaynak eksik.")


def check_comparison(
    response: dict, base: str, current: str, difference: str, percentage: str
) -> None:
    expected = {
        "currency": "TRY",
        "scale": "million",
        "scale_multiplier": 1_000_000,
        "base_period": {
            "year": 2024,
            "reported_value": base,
            "normalized_value": str(int(base) * 1_000_000),
        },
        "current_period": {
            "year": 2025,
            "reported_value": current,
            "normalized_value": str(int(current) * 1_000_000),
        },
        "reported_difference": difference,
        "normalized_difference": str(int(difference) * 1_000_000),
        "percentage_change": percentage,
        "price_basis_date": "2025-12-31",
        "price_basis_status": "common_basis_explicit",
    }
    for key, value in expected.items():
        if response.get(key) != value:
            raise ValueError(f"{key} için beklenen {value!r}, gelen {response.get(key)!r}.")
    if not any(
        isinstance(source["page_number"], int)
        and source["page_number"] > 0
        and has_amount(source["row_quote"], int(base))
        and has_amount(source["row_quote"], int(current))
        for source in response["sources"]
    ):
        raise ValueError("İki dönem tutarını birlikte gösteren sayfa numaralı kaynak eksik.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Koç Holding 2025 raporu için API başlangıç kontrolü")
    parser.add_argument("--document-id", required=True, help="Yüklenmiş 2025 faaliyet raporunun kimliği")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="FastAPI adresi")
    args = parser.parse_args()

    cases = [
        (label, "/questions", {"question": question}, check_question, (amount,))
        for label, question, amount in QUESTIONS
    ]
    cases += [
        (
            f"Dönem karşılaştırması ({metric})",
            "/comparisons",
            {"metric": metric, "base_year": 2024, "current_year": 2025, "currency": "TRY"},
            check_comparison,
            (base, current, difference, percentage),
        )
        for metric, base, current, difference, percentage in COMPARISONS
    ]

    passed = 0
    timeout = httpx.Timeout(750.0, connect=5.0)
    with httpx.Client(base_url=args.base_url, timeout=timeout, trust_env=False) as client:
        try:
            client.get("/health", timeout=5.0).raise_for_status()
        except httpx.HTTPError as exc:
            print(f"FastAPI sağlık kontrolü başarısız ({args.base_url}): {exc}")
            return 1

        for label, endpoint, payload, check, expected in cases:
            started = perf_counter()
            try:
                result = client.post(endpoint, json={"document_id": args.document_id, **payload})
                if not result.is_success:
                    raise ValueError(f"HTTP {result.status_code}: {result.text[:300]}")
                response = result.json()
                if response["document_id"] != args.document_id:
                    raise ValueError("Yanıttaki belge kimliği istekle eşleşmiyor.")
                check(response, *expected)
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                print(f"KALDI | {label} | {perf_counter() - started:.2f} sn | {exc}", flush=True)
            else:
                passed += 1
                print(f"GEÇTİ | {label} | {perf_counter() - started:.2f} sn", flush=True)

    print(f"{passed}/{len(cases)} kontrol geçti.")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
