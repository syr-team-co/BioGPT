from scripts.audit_english_copy import check


def test_application_copy_is_english_with_reviewed_input_exceptions():
    check()


def test_gene_evidence_parsing_accepts_english_and_historical_chinese():
    from backend.services.biolab.project_finding_summary_service import _extract_gene_group
    assert _extract_gene_group('TC 侧突出上调 SPINK1/ATF3；其他信息', 'TC 侧突出上调') == 'SPINK1/ATF3'
    assert _extract_gene_group('Prominent TC upregulation: SPINK1/ATF3; other details', 'TC 侧突出上调') == 'SPINK1/ATF3'
    assert _extract_gene_group('Prominent reference/adjacent signals: IGKC/CD74, supporting evidence', '参考/邻近侧突出') == 'IGKC/CD74'


def test_generated_status_is_english():
    from backend.services.session import specialist_chat_progress_service as progress
    text = progress.fallback({'receipts': []})
    assert 'No valid tool receipt' in text
    assert 'File history' in text
    assert '本轮' not in text
