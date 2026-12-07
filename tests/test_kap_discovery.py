import json

import pytest
from fastapi.testclient import TestClient

from financial_analyst import kap_discovery
from financial_analyst.api import app
from financial_analyst.documents import ReportStore


def _page(payload):
    script = json.dumps([1, json.dumps(payload, ensure_ascii=False)])
    return f"<script>self.__next_f.push({script})</script>".encode()


def test_kap_refresh_persists_only_verified_reports(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    listings = [{
        "disclosureIndex": notice, "stockCode": "ASELS", "disclosureClass": "FR",
        "title": "Finansal Rapor", "year": 2026, "period": 2, "donem": "6 Aylık",
        "attachmentCount": 2, "publishDate": "11.08.2026 19:00:00",
    } for notice in (1688432, 1643141, 1643142, 1643143)]
    verified_attachment = "a" * 32
    fetched = []

    def fetch(url, purpose):
        fetched.append(url)
        if purpose == "kap_history":
            assert url.endswith(kap_discovery._MEMBERS["ASELS"])
            return _page({"data": [{"disclosureBasic": row} for row in listings]})
        assert purpose == "kap_notice"
        notice = int(url.split("/")[-1])
        assert notice != 1688432
        row = next(item for item in listings if item["disclosureIndex"] == notice)
        return _page({
            "disclosure": {
                "disclosureBasic": {
                    **row, "mkkMemberOid": kap_discovery._MEMBERS["KCHOL" if notice == 1643143 else "ASELS"],
                    "donem": 2, "isBlocked": False, "publishDate": "2026.08.11 19:00:00",
                },
                "disclosureDetail": {"ftNiteligi": "NC" if notice == 1643142 else "CS"},
                "attachments": [
                    {"objId": verified_attachment, "fileName": "ASELSAN_2026_SPK.pdf"},
                    {"objId": "b" * 32, "fileName": "ASELSAN_2026_SPK_ENG.pdf"},
                ],
            },
        })

    monkeypatch.setattr(kap_discovery, "_fetch_content", fetch)
    monkeypatch.setattr(kap_discovery, "list_issuers", lambda: (kap_discovery.issuer_by_code("ASELS"),))
    with TestClient(app) as client:
        payload = {"question": "ASELSAN 2026 altı aylık raporları"}
        response = client.post("/research/discover", json=payload)
        assert response.status_code == 200
        selection = response.json()
        assert (selection["added"], selection["skipped"], selection["period_end_month"]) == (1, 2, 6)
        source, = selection["reports"]
        assert source["report_type"] == "q2_financial"
        assert source["source_url"].endswith("/1643141")
        assert source["pdf_url"].endswith(verified_attachment)
        assert source["publication_date"] == "2026-08-11"
        assert client.post("/research/sources", json=payload).json()["reports"] == [source]
        query = {"company": "ASELS", "year": 2026, "report_type": "q2_financial"}
        assert client.get("/official-reports", params=query).json() == [source]
        assert client.post("/research/discover", json=payload).json()["added"] == 0
    assert sum(url.endswith("/1643141") for url in fetched) == 1
    assert len(ReportStore().list_discovered_sources("ASELS")) == 1


def test_changed_kap_list_format_does_not_claim_success(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIAL_ANALYST_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(kap_discovery, "_fetch_content", lambda *args: b"<html>unavailable</html>")
    with TestClient(app) as client:
        response = client.post("/research/discover", json={"question": "ASELSAN raporları"})
    assert response.status_code == 502


@pytest.mark.parametrize(("names", "consolidation", "should_find"), [
    (["PGSUS 30092026.pdf", "PGSUS 30092026 EN.pdf"], "CS", True),
    (["PGSUS 30092026.pdf", "PGSUS 30092026-ENG.pdf", "Sorumluluk Beyanı.pdf"], "CS", True),
    (["PGSUS 30092026.pdf", "Ek belge.pdf"], "CS", False),
    (["PGSUS 30092026 EN.pdf"], "CS", False),
    (["PGSUS 30092026.pdf"], "NC", False),
])
def test_financial_notice_with_unlabelled_attachments(monkeypatch, names, consolidation, should_find):
    issuer = kap_discovery.KapIssuer("PGSUS", "a" * 32, "PEGASUS HAVA TAŞIMACILIĞI A.Ş.")
    row = {
        "disclosureIndex": 1695827, "stockCode": issuer.code, "disclosureClass": "FR",
        "title": "Finansal Rapor", "year": 2026, "period": 3, "publishDate": "09.11.2026 19:35:21",
    }
    attachments = [{"objId": f"{index + 1:032x}", "fileName": name} for index, name in enumerate(names)]
    monkeypatch.setattr(kap_discovery, "_fetch_content", lambda *args: _page({
        "disclosure": {
            "disclosureBasic": {
                **row, "mkkMemberOid": issuer.member_id, "donem": 3, "isBlocked": False,
                "publishDate": "2026.11.09 19:35:21",
            },
            "disclosureDetail": {"ftNiteligi": consolidation},
            "attachments": attachments,
        },
    }))

    source = kap_discovery._discover_notice(row, issuer)
    if should_find:
        assert source is not None and source.report_type == "q3_financial"
        assert source.pdf_url.endswith(attachments[0]["objId"])
    else:
        assert source is None
