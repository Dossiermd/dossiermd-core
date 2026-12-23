import pytest

from scripts.check_service_logs import problems

NORMAL = [
    "INFO:     Application startup complete.",
    "2026-12-23 19:21:47,009 INFO wrap aad=readyz caller=probe class=probe peer=127.0.0.1",
    "19:22:00:   1.43s → cron:ai_queue_sweep()",
    '{"request_id": "r", "method": "GET", "status": 200}',
    '{"level":"warn","ts":1.2,"logger":"admin","msg":"admin endpoint disabled"}',
    "ai job failed kind=parse_document id=5 try=1 error=ParserFailure frames=a.py:1 in b",
    "",
]


def test_a_healthy_first_use_is_quiet():
    assert problems(NORMAL) == []


@pytest.mark.parametrize(
    "line",
    [
        "2026-12-23 18:20:01,120 WARNING kms.config DM_TNO_MODE=enforce without "
        "DM_KMS_WORKER_TOKEN: worker tickets cannot be opened",
        "scan ticket refused for document 5",  # the API's and worker's warnings carry no level
        "ai job failed kind=parse_document id=5 try=2 error=ParserFailure frames=a.py:1 in b",
        "ai job failed kind=parse_document id=5 try=1 error=HTTPException frames=a.py:1 in b",
        "19:22:01:   0.46s ! cron:erasure_sweep failed, ValueError: x",
        '{"level":"error","ts":1.2,"logger":"tls.obtain","msg":"will retry"}',
        '{"broken',
    ],
)
def test_a_warning_or_error_is_a_problem(line):
    assert problems([*NORMAL, line]) == [line]
